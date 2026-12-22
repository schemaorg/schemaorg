from __future__ import annotations

from collections import Counter
from pathlib import Path
import unittest

from schemaorg import constants
from schemaorg.layout import InputLayout, StatsLayout

_DETAIL_FIELDS: frozenset[str] = frozenset({"Class", "Name", "Domain Bucket"})
_SUMMARY_FIELDS: frozenset[str] = frozenset({"Class", "Domain Bucket", "count"})
_REQUIRED_PROVIDER = "google"
_REQUIRED_TERM = f"{constants.SCHEMA_URI}Person"


class PublicStatsDataTests(unittest.TestCase):
    """Checked-in public stats must be non-empty, indexed, and consistent."""

    layout: StatsLayout

    @classmethod
    def setUpClass(cls) -> None:
        cls.layout = StatsLayout(InputLayout(constants.PROJECT_ROOT))

    def test_layout_has_no_unindexed_entries(self) -> None:
        providers = self.layout.providers()
        self.assertIn(_REQUIRED_PROVIDER, providers)

        base_dir = self.layout.base_dir
        expected_dirs = {base_dir / p for p in providers}
        expected_files: set[Path] = set()
        for provider in providers:
            csv_epochs = self.layout.epochs(provider, ext="csv")
            json_epochs = self.layout.epochs(provider, ext="json")
            self.assertTrue(json_epochs, f"{provider}: no JSON epochs found")
            self.assertEqual(
                set(csv_epochs),
                set(json_epochs),
                f"{provider}: CSV/JSON epoch mismatch",
            )
            for epoch in sorted(json_epochs):
                epoch_str = epoch.strftime("%Y_%m")
                csv_path = csv_epochs[epoch]
                json_path = json_epochs[epoch]
                self.assertEqual(csv_path.stem, epoch_str, str(csv_path))
                self.assertEqual(json_path.stem, epoch_str, str(json_path))
                summary_path = json_path.parent / f"summary_{epoch_str}.json"
                self.assertTrue(
                    summary_path.is_file(), f"Missing summary: {summary_path}"
                )
                expected_files.update((csv_path, json_path, summary_path))

        readme_dirs = expected_dirs | {base_dir}
        unexpected: list[str] = []
        for path in sorted(base_dir.rglob("*")):
            rel = path.relative_to(base_dir)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if path.is_dir():
                if path not in expected_dirs:
                    unexpected.append(str(rel))
            elif path.name == "README.md" and path.parent in readme_dirs:
                continue
            elif path not in expected_files:
                unexpected.append(str(rel))
        self.assertEqual(unexpected, [], f"Unexpected entries in {base_dir}")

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


if __name__ == "__main__":
    unittest.main()
