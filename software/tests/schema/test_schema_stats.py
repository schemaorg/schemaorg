from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
import tempfile
import unittest

from schemaorg import constants
from schemaorg.layout import InputLayout, StatsLayout

_DETAIL_FIELDS: frozenset[str] = frozenset({"Class", "Name", "Domain Bucket"})
_SUMMARY_FIELDS: frozenset[str] = frozenset({"Class", "Domain Bucket", "count"})
_REQUIRED_PROVIDER = "google"
_REQUIRED_TERM = f"{constants.SCHEMA_URI}Person"
_README_NAME = "README.md"
# Temporary transition: drop once legacy flat mirrors are removed (#5009).
_LEGACY_FLAT_MIRROR_PROVIDERS: frozenset[str] = frozenset({_REQUIRED_PROVIDER})


def _assert_regular_file(
    case: unittest.TestCase, path: Path, label: str
) -> None:
    case.assertFalse(path.is_symlink(), f"{label} must not be a symlink: {path}")
    case.assertTrue(path.is_file(), f"Missing {label}: {path}")


def _check_layout(case: unittest.TestCase, layout: StatsLayout) -> None:
    providers = layout.providers()
    case.assertIn(_REQUIRED_PROVIDER, providers)

    base_dir = layout.base_dir
    provider_dirs = {base_dir / p for p in providers}
    readme_dirs = provider_dirs | {base_dir}
    expected_dirs = set(provider_dirs)
    expected_files: set[Path] = set()
    for provider in providers:
        provider_dir = base_dir / provider
        csv_epochs = layout.epochs(provider, ext="csv")
        json_epochs = layout.epochs(provider, ext="json")
        case.assertTrue(json_epochs, f"{provider}: no JSON epochs found")
        case.assertEqual(
            set(csv_epochs),
            set(json_epochs),
            f"{provider}: CSV/JSON epoch mismatch",
        )
        for epoch in sorted(json_epochs):
            epoch_str = epoch.strftime("%Y_%m")
            data_stem = f"data_{epoch_str}"
            csv_path = csv_epochs[epoch]
            json_path = json_epochs[epoch]
            case.assertEqual(csv_path.stem, data_stem, str(csv_path))
            case.assertEqual(json_path.stem, data_stem, str(json_path))
            month_dir = json_path.parent
            summary_name = f"summary_{epoch_str}.json"
            summary_path = month_dir / summary_name
            canonical = (csv_path, json_path, summary_path)
            for path in canonical:
                _assert_regular_file(case, path, "canonical stats file")
            expected_dirs.update((month_dir.parent, month_dir))
            expected_files.update(canonical)

            if provider in _LEGACY_FLAT_MIRROR_PROVIDERS:
                mirrors = (
                    (csv_path, provider_dir / f"{epoch_str}.csv"),
                    (json_path, provider_dir / f"{epoch_str}.json"),
                    (summary_path, provider_dir / summary_name),
                )
                for src, flat in mirrors:
                    _assert_regular_file(case, flat, "legacy flat mirror")
                    # Avoid assertEqual's difflib dump on large snapshot files.
                    if flat.read_bytes() != src.read_bytes():
                        case.fail(f"Flat mirror differs from {src}: {flat}")
                    expected_files.add(flat)

    unexpected: list[str] = []
    for path in sorted(base_dir.rglob("*")):
        rel = path.relative_to(base_dir)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if path.is_symlink():
            unexpected.append(str(rel))
        elif path.is_dir():
            if path not in expected_dirs:
                unexpected.append(str(rel))
        elif path.name == _README_NAME and path.parent in readme_dirs:
            continue
        elif path not in expected_files:
            unexpected.append(str(rel))
    case.assertEqual(unexpected, [], f"Unexpected entries in {base_dir}")


class PublicStatsDataTests(unittest.TestCase):
    """Checked-in public stats must be non-empty, indexed, and consistent."""

    layout: StatsLayout

    @classmethod
    def setUpClass(cls) -> None:
        cls.layout = StatsLayout(InputLayout(constants.PROJECT_ROOT))

    def test_layout_has_no_unindexed_entries(self) -> None:
        _check_layout(self, self.layout)

    def test_epochs_are_valid_and_consistent(self) -> None:
        providers = self.layout.providers()
        self.assertIn(_REQUIRED_PROVIDER, providers)

        for provider in providers:
            csv_epochs = self.layout.epochs(provider, ext="csv")
            json_epochs = self.layout.epochs(provider, ext="json")
            self.assertTrue(json_epochs, f"{provider}: no JSON epochs found")
            for epoch, json_path in sorted(json_epochs.items()):
                epoch_str = epoch.strftime("%Y_%m")
                with self.subTest(provider=provider, epoch=epoch_str):
                    self.assertIn(epoch, csv_epochs, f"Missing CSV for {epoch_str}")
                    self._check_epoch(epoch_str, json_path, csv_epochs[epoch])

    def _check_epoch(
        self, epoch_str: str, json_path: Path, csv_path: Path
    ) -> None:
        json_rows = self.layout._read_json(json_path)
        self.assertIsInstance(json_rows, list, str(json_path))
        self.assertTrue(json_rows, f"{json_path}: empty snapshot")

        seen_names: set[str] = set()
        detail_counts: Counter[tuple[str, str]] = Counter()
        for idx, row in enumerate(json_rows):
            loc = f"{json_path} row {idx}"
            self.assertIsInstance(row, dict, loc)
            self.assertEqual(set(row), _DETAIL_FIELDS, loc)
            self.assertTrue(
                all(isinstance(v, str) and v.strip() for v in row.values()),
                f"{loc}: fields must be non-empty strings",
            )
            name = row["Name"]
            self.assertTrue(
                name.startswith(constants.SCHEMA_URI)
                and bool(name.removeprefix(constants.SCHEMA_URI).strip()),
                f"{loc}: Name {name!r} must start with {constants.SCHEMA_URI}<term>",
            )
            self.assertNotIn(name, seen_names, f"{loc}: duplicate Name {name!r}")
            seen_names.add(name)
            detail_counts[(row["Class"], row["Domain Bucket"])] += 1

        # Avoid assertEqual's difflib dump on multi-thousand-row files.
        if self.layout._read_csv(csv_path) != json_rows:
            self.fail(f"{csv_path} and {json_path} rows differ")

        summary_path = json_path.parent / f"summary_{epoch_str}.json"
        summary_rows = self.layout._read_json(summary_path)
        self.assertIsInstance(summary_rows, list, str(summary_path))
        summary_counts: dict[tuple[str, str], int] = {}
        for idx, row in enumerate(summary_rows):
            loc = f"{summary_path} row {idx}"
            self.assertIsInstance(row, dict, loc)
            self.assertEqual(set(row), _SUMMARY_FIELDS, loc)
            self.assertTrue(
                all(
                    isinstance(row[f], str) and row[f].strip()
                    for f in ("Class", "Domain Bucket")
                ),
                f"{loc}: Class and Domain Bucket must be non-empty strings",
            )
            count = row["count"]
            self.assertTrue(
                isinstance(count, int) and not isinstance(count, bool) and count >= 0,
                f"{loc}: invalid count {count!r}",
            )
            key = (row["Class"], row["Domain Bucket"])
            self.assertNotIn(key, summary_counts, f"{loc}: duplicate bucket {key!r}")
            summary_counts[key] = count
        self.assertEqual(
            {k: v for k, v in summary_counts.items() if v},
            dict(detail_counts),
            str(summary_path),
        )

    def test_get_stats_loads_required_provider(self) -> None:
        providers = self.layout.providers()
        loaded = self.layout.get_stats()
        self.assertEqual([sp.provider_id for sp in loaded], providers)
        by_id = {sp.provider_id: sp for sp in loaded}
        self.assertIn(_REQUIRED_PROVIDER, by_id)
        self.assertIn(_REQUIRED_TERM, by_id[_REQUIRED_PROVIDER].stats_map)


def _write_epoch(
    provider_dir: Path, epoch_str: str, *, flat_mirror: bool = False
) -> None:
    year, month = epoch_str.split("_")
    month_dir = provider_dir / year / month
    month_dir.mkdir(parents=True, exist_ok=True)
    for canonical_name, flat_name, content in (
        (f"data_{epoch_str}.csv", f"{epoch_str}.csv", b"csv\n"),
        (f"data_{epoch_str}.json", f"{epoch_str}.json", b"json\n"),
        (f"summary_{epoch_str}.json", f"summary_{epoch_str}.json", b"sum\n"),
    ):
        (month_dir / canonical_name).write_bytes(content)
        if flat_mirror:
            (provider_dir / flat_name).write_bytes(content)


def _replace_with_symlink(path: Path, target: Path) -> None:
    path.unlink()
    path.symlink_to(target)


class PublicStatsLayoutUnitTests(unittest.TestCase):
    def _make_valid_layout(self, root: Path) -> StatsLayout:
        layout = StatsLayout(InputLayout(root))
        base_dir = layout.base_dir
        _write_epoch(base_dir / _REQUIRED_PROVIDER, "2026_11", flat_mirror=True)
        _write_epoch(base_dir / "commoncrawl", "2026_09")
        (base_dir / _README_NAME).touch()
        (base_dir / _REQUIRED_PROVIDER / _README_NAME).touch()
        return layout

    def test_accepts_valid_date_tree_and_other_provider_without_flat(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _check_layout(self, self._make_valid_layout(Path(tmp)))

    def test_rejects_invalid_layout_entries(self) -> None:
        def write_flat_only(base: Path) -> None:
            google = base / _REQUIRED_PROVIDER
            for name in ("2026_12.csv", "2026_12.json", "summary_2026_12.json"):
                (google / name).write_bytes(b"x\n")

        cases: tuple[tuple[str, Callable[[Path], object], str], ...] = (
            (
                "bare_name_in_month_dir",
                lambda b: (
                    b / "google/2026/11/data_2026_11.json"
                ).rename(b / "google/2026/11/2026_11.json"),
                r"google/2026/11/2026_11\.json",
            ),
            (
                "missing_summary",
                lambda b: (b / "google/2026/11/summary_2026_11.json").unlink(),
                r"Missing canonical stats file.*summary_2026_11\.json",
            ),
            (
                "drifted_flat_mirror",
                lambda b: (b / "google/2026_11.json").write_bytes(b"json \n"),
                r"Flat mirror differs.*2026_11\.json",
            ),
            (
                "flat_only_epoch",
                write_flat_only,
                r"google/2026_12\.json",
            ),
            (
                "nested_only_epoch",
                lambda b: _write_epoch(b / _REQUIRED_PROVIDER, "2026_12"),
                r"Missing legacy flat mirror.*2026_12\.csv",
            ),
            (
                "partial_flat_mirror",
                lambda b: (b / "google/2026_11.csv").unlink(),
                r"Missing legacy flat mirror.*2026_11\.csv",
            ),
            (
                "symlink_flat_mirror",
                lambda b: _replace_with_symlink(
                    b / "google/2026_11.json",
                    b / "google/2026/11/data_2026_11.json",
                ),
                r"legacy flat mirror must not be a symlink",
            ),
            (
                "symlink_canonical_file",
                lambda b: _replace_with_symlink(
                    b / "google/2026/11/data_2026_11.json",
                    b / "google/2026/11/data_2026_11.csv",
                ),
                r"canonical stats file must not be a symlink",
            ),
            (
                "symlink_readme",
                lambda b: _replace_with_symlink(
                    b / _README_NAME, b / _REQUIRED_PROVIDER / _README_NAME
                ),
                r"README\.md",
            ),
            (
                "other_provider_flat_file",
                lambda b: (b / "commoncrawl/2026_09.json").write_bytes(b"json\n"),
                r"commoncrawl/2026_09\.json",
            ),
            (
                "unpadded_month_dir",
                lambda b: (b / "google/2026/9").mkdir(),
                r"google/2026/9",
            ),
            (
                "non_four_digit_year_dir",
                lambda b: (b / "google/26").mkdir(),
                r"google/26",
            ),
            (
                "invalid_month_dir",
                lambda b: (b / "google/2026/13").mkdir(),
                r"google/2026/13",
            ),
            (
                "empty_month_dir",
                lambda b: (b / "google/2026/09").mkdir(),
                r"google/2026/09",
            ),
            (
                "empty_year_dir",
                lambda b: (b / "google/2027").mkdir(),
                r"google/2027",
            ),
            (
                "deeper_dir",
                lambda b: (b / "google/2026/11/extra").mkdir(),
                r"google/2026/11/extra",
            ),
            (
                "readme_in_year_dir",
                lambda b: (b / "google/2026" / _README_NAME).touch(),
                r"google/2026/README\.md",
            ),
            (
                "readme_in_month_dir",
                lambda b: (b / "google/2026/11" / _README_NAME).touch(),
                r"google/2026/11/README\.md",
            ),
        )
        for name, mutate, pattern in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                layout = self._make_valid_layout(Path(tmp))
                mutate(layout.base_dir)
                with self.assertRaisesRegex(AssertionError, pattern):
                    _check_layout(self, layout)


if __name__ == "__main__":
    unittest.main()
