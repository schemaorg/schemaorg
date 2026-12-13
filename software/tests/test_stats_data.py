from __future__ import annotations

from collections import Counter
import csv
import datetime
import json
from pathlib import Path
import re
import tempfile
from typing import Any
import unittest
from unittest import mock

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, StatsLayout
from schemaorg.layout.stats_layout import _fmt_path

_ALLOWED_PROVIDERS: tuple[str, ...] = ("google",)
_IGNORED_LOCAL_FILES: frozenset[str] = frozenset({".DS_Store"})
_DETAIL_FIELDS: tuple[str, ...] = ("Class", "Name", "Domain Bucket")
_DETAIL_FIELD_SET: frozenset[str] = frozenset(_DETAIL_FIELDS)
_SUMMARY_FIELDS: tuple[str, ...] = ("Class", "Domain Bucket", "count")
_SUMMARY_FIELD_SET: frozenset[str] = frozenset(_SUMMARY_FIELDS)
_ALLOWED_CLASSES: frozenset[str] = frozenset({"Itemtype", "Predicate"})
_ALLOWED_BUCKETS: frozenset[str] = frozenset(
    {"< 1K", "1K - 10K", "10K - 100K", "100K - 1M", "1M - 10M", "10M+"}
)
_SCHEMA_ORG_PREFIX = "https://schema.org/"
_NAME_RE: re.Pattern[str] = re.compile(
    r"https://schema\.org/[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?"
)
_REQUIRED_TERM = "https://schema.org/Person"


def _epoch_str(epoch: datetime.datetime) -> str:
    # strftime("%Y") omits leading zeros for years < 1000 on glibc.
    return f"{epoch.year:04d}_{epoch.month:02d}"


def _safe_repr(val: Any) -> str:
    if isinstance(val, str):
        return repr(val if len(val) <= 200 else val[:200] + "...")
    if isinstance(val, (bool, float)) or val is None:
        return repr(val)
    if isinstance(val, int) and val.bit_length() <= 64:
        return repr(val)
    return f"<{type(val).__name__}>"


def _validate_detail_entries(
    entries: Any, file_path: Path
) -> tuple[list[str], Counter[tuple[str, str]] | None]:
    if not isinstance(entries, list) or not entries:
        return [f"{file_path}: expected non-empty list of detail rows"], None

    seen_names: set[str] = set()
    counts: Counter[tuple[str, str]] = Counter()
    for idx, entry in enumerate(entries):
        loc = f"{file_path} row {idx}"
        if not isinstance(entry, dict) or set(entry) != _DETAIL_FIELD_SET:
            return [f"{loc}: expected object with keys {list(_DETAIL_FIELDS)}"], None
        cls = entry["Class"]
        name = entry["Name"]
        bucket = entry["Domain Bucket"]
        if not isinstance(cls, str) or cls not in _ALLOWED_CLASSES:
            return [f"{loc}: invalid Class {_safe_repr(cls)}"], None
        if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
            return [
                f"{loc}: Name {_safe_repr(name)} must match "
                f"{_SCHEMA_ORG_PREFIX}<term> (ASCII alphanumeric, inner '_' or '-')"
            ], None
        if name in seen_names:
            return [f"{loc}: duplicate Name {name!r}"], None
        if not isinstance(bucket, str) or bucket not in _ALLOWED_BUCKETS:
            return [f"{loc}: invalid Domain Bucket {_safe_repr(bucket)}"], None
        seen_names.add(name)
        counts[(cls, bucket)] += 1

    return [], counts


def _validate_csv_raw(file_path: Path) -> list[str]:
    if file_path.is_symlink():
        return [f"{_fmt_path(file_path)}: unexpected symlink"]
    try:
        with file_path.open(encoding="utf-8", newline="") as f:
            reader = csv.reader(f, strict=True)
            header = next(reader, None)
            if header is None:
                return [f"{file_path}: CSV file is empty"]
            if tuple(header) != _DETAIL_FIELDS:
                preview = ", ".join(_safe_repr(col) for col in header[:5])
                if len(header) > 5:
                    preview += ", ..."
                return [
                    f"{file_path}: expected header {list(_DETAIL_FIELDS)}, "
                    f"got [{preview}]"
                ]
            data_rows = 0
            for idx, row in enumerate(reader):
                if len(row) != len(_DETAIL_FIELDS):
                    return [
                        f"{file_path} row {idx}: expected {len(_DETAIL_FIELDS)} "
                        f"columns, got {len(row)}"
                    ]
                data_rows += 1
            if data_rows == 0:
                return [f"{file_path}: CSV has header but no data rows"]
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        return [f"{file_path}: failed to read CSV: {exc}"]
    return []


def _validate_summary(
    summary: Any, file_path: Path, detail_counts: Counter[tuple[str, str]] | None
) -> list[str]:
    expected_pairs = {
        (cls, bucket) for cls in _ALLOWED_CLASSES for bucket in _ALLOWED_BUCKETS
    }
    if not isinstance(summary, list) or not summary:
        return [f"{file_path}: expected non-empty list of summary rows"]

    seen: dict[tuple[str, str], int] = {}
    for idx, entry in enumerate(summary):
        loc = f"{file_path} row {idx}"
        if not isinstance(entry, dict) or set(entry) != _SUMMARY_FIELD_SET:
            return [f"{loc}: expected object with keys {list(_SUMMARY_FIELDS)}"]
        cls = entry["Class"]
        bucket = entry["Domain Bucket"]
        count = entry["count"]
        if not isinstance(cls, str) or cls not in _ALLOWED_CLASSES:
            return [f"{loc}: invalid Class {_safe_repr(cls)}"]
        if not isinstance(bucket, str) or bucket not in _ALLOWED_BUCKETS:
            return [f"{loc}: invalid Domain Bucket {_safe_repr(bucket)}"]
        if type(count) is not int or count < 0:
            return [f"{loc}: count {_safe_repr(count)} must be a non-negative int"]
        key = (cls, bucket)
        if key in seen:
            return [f"{loc}: duplicate summary bucket {key!r}"]
        seen[key] = count

    if detail_counts is not None:
        for key in sorted(expected_pairs):
            reported = seen.get(key, 0)
            actual = detail_counts.get(key, 0)
            if reported != actual:
                return [
                    f"{file_path}: count mismatch for {key!r}: "
                    f"summary={_safe_repr(reported)}, detail={actual}"
                ]
    return []


def _validate_public_stats(layout: StatsLayout) -> list[str]:
    base_dir = layout.base_dir
    if base_dir.parent.is_symlink():
        return [f"{_fmt_path(base_dir.parent)}: data directory must not be a symlink"]
    if base_dir.is_symlink():
        return [f"{_fmt_path(base_dir)}: base stats directory must not be a symlink"]
    if not base_dir.is_dir():
        return [f"{_fmt_path(base_dir)}: public stats directory is missing"]

    # Reject any symlink before opening or parsing files so target contents cannot
    # leak into validation error messages.
    all_paths = sorted(base_dir.rglob("*"))
    symlink_errors = [
        f"{_fmt_path(path)}: unexpected symlink under public stats"
        for path in all_paths
        if path.is_symlink()
    ]
    if symlink_errors:
        return symlink_errors

    try:
        providers = layout.providers()
    except ValueError as exc:
        return [f"{_fmt_path(base_dir)}: provider error: {exc}"]

    errors: list[str] = []
    if not providers:
        errors.append(f"{_fmt_path(base_dir)}: no providers discovered")
    elif tuple(providers) != _ALLOWED_PROVIDERS:
        errors.append(
            f"{_fmt_path(base_dir)}: expected providers {list(_ALLOWED_PROVIDERS)!r}, "
            f"got {providers!r}"
        )

    expected_dirs: set[Path] = {base_dir / p for p in providers}
    expected_files: set[Path] = set()
    latest_json_by_provider: dict[str, Path] = {}
    failed_dirs: set[Path] = set()

    for provider in providers:
        provider_dir = base_dir / provider
        try:
            csv_epochs = layout.epochs(provider, ext="csv")
            json_epochs = layout.epochs(provider, ext="json")
        except ValueError as exc:
            errors.append(f"{provider_dir}: epoch error: {exc}")
            failed_dirs.add(provider_dir)
            continue

        if not csv_epochs:
            errors.append(f"{provider_dir}: no CSV epochs discovered")
        if not json_epochs:
            errors.append(f"{provider_dir}: no JSON epochs discovered")
        else:
            latest_json_by_provider[provider] = json_epochs[max(json_epochs)]

        if set(csv_epochs) != set(json_epochs):
            csv_only = sorted(_epoch_str(e) for e in set(csv_epochs) - set(json_epochs))
            json_only = sorted(_epoch_str(e) for e in set(json_epochs) - set(csv_epochs))
            errors.append(
                f"{provider_dir}: CSV/JSON epoch mismatch "
                f"(csv_only={csv_only}, json_only={json_only})"
            )

        for epoch in sorted(set(csv_epochs) | set(json_epochs)):
            epoch_str = _epoch_str(epoch)
            csv_path = csv_epochs.get(epoch)
            json_path = json_epochs.get(epoch)

            csv_rows: list[dict[str, str]] | None = None
            csv_counts: Counter[tuple[str, str]] | None = None
            if csv_path is not None:
                expected_files.add(csv_path)
                if csv_path.stem != epoch_str:
                    errors.append(
                        f"{csv_path}: expected stem {epoch_str!r}, got {csv_path.stem!r}"
                    )
                raw_errs = _validate_csv_raw(csv_path)
                if raw_errs:
                    errors.extend(raw_errs)
                else:
                    try:
                        csv_rows = layout._read_csv(csv_path)
                    except (OSError, ValueError) as exc:
                        errors.append(f"{csv_path}: failed to parse CSV: {exc}")
                    else:
                        errs, csv_counts = _validate_detail_entries(csv_rows, csv_path)
                        errors.extend(errs)

            json_rows: Any = None
            detail_counts: Counter[tuple[str, str]] | None = None
            if json_path is not None:
                expected_files.add(json_path)
                if json_path.stem != epoch_str:
                    errors.append(
                        f"{json_path}: expected stem {epoch_str!r}, got {json_path.stem!r}"
                    )
                try:
                    json_rows = layout._read_json(json_path)
                except (OSError, ValueError) as exc:
                    errors.append(f"{json_path}: failed to parse JSON: {exc}")
                else:
                    errs, detail_counts = _validate_detail_entries(json_rows, json_path)
                    errors.extend(errs)

            if (
                csv_path is not None
                and json_path is not None
                and csv_counts is not None
                and detail_counts is not None
                and csv_rows != json_rows
            ):
                errors.append(
                    f"{csv_path} vs {json_path}: CSV and JSON rows differ for "
                    f"provider {provider!r} epoch {epoch_str}"
                )

            anchor = json_path if json_path is not None else csv_path
            assert anchor is not None
            summary_path = anchor.parent / f"summary_{epoch_str}.json"
            if not summary_path.is_file() or summary_path.is_symlink():
                errors.append(f"{summary_path}: missing regular summary file")
            else:
                expected_files.add(summary_path)
                try:
                    summary_data = layout._read_json(summary_path)
                except (OSError, ValueError) as exc:
                    errors.append(f"{summary_path}: failed to parse summary JSON: {exc}")
                else:
                    errors.extend(
                        _validate_summary(
                            summary_data,
                            summary_path,
                            detail_counts if detail_counts is not None else csv_counts,
                        )
                    )

    for path in all_paths:
        if path.is_dir():
            if path not in expected_dirs:
                errors.append(
                    f"{_fmt_path(path)}: unexpected directory under public stats"
                )
        elif path.is_file() and path.name in _IGNORED_LOCAL_FILES:
            continue
        elif path not in expected_files and path.parent not in failed_dirs:
            errors.append(f"{_fmt_path(path)}: unindexed or unexpected stats file")

    if providers and not errors:
        try:
            loaded = layout.get_stats()
        except (OSError, ValueError) as exc:
            errors.append(f"{base_dir}: get_stats() failed: {exc}")
        else:
            loaded_ids = [sp.provider_id for sp in loaded]
            if loaded_ids != providers:
                errors.append(
                    f"{base_dir}: get_stats() providers {loaded_ids!r} != {providers!r}"
                )
            for sp in loaded:
                src = latest_json_by_provider.get(
                    sp.provider_id, base_dir / sp.provider_id
                )
                if _REQUIRED_TERM not in sp.stats_map:
                    errors.append(
                        f"{src}: {_REQUIRED_TERM} missing from latest stats_map "
                        f"for provider {sp.provider_id!r}"
                    )
                elif sp.stats_map[_REQUIRED_TERM] not in _ALLOWED_BUCKETS:
                    errors.append(
                        f"{src}: invalid bucket {sp.stats_map[_REQUIRED_TERM]!r} "
                        f"for {_REQUIRED_TERM} in provider {sp.provider_id!r}"
                    )

    return errors


class PublicStatsDataTests(unittest.TestCase):
    """Checked-in public stats must be non-empty, valid https://schema.org/, and consistent."""

    layout: StatsLayout

    @classmethod
    def setUpClass(cls) -> None:
        cls.layout = StatsLayout(InputLayout(constants.PROJECT_ROOT))

    def test_public_stats_integrity(self) -> None:
        errors = _validate_public_stats(self.layout)
        if errors:
            joined = "\n".join(f" - {err}" for err in errors[:50])
            suffix = "" if len(errors) <= 50 else f"\n ... and {len(errors) - 50} more"
            self.fail(
                f"Public stats validation failed ({len(errors)} issue(s)):\n"
                f"{joined}{suffix}"
            )


class PublicStatsDataGuardTests(unittest.TestCase):
    """Negative checks ensuring _validate_public_stats rejects broken layouts and data."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        input_layout = InputLayout(Path(temp_dir.name))
        self.base_dir = input_layout.dir(Domain.PUBLIC_STATS)
        self.layout = StatsLayout(input_layout)

    def _write_valid_epoch(self, provider: str = "google", epoch: str = "2026_11") -> Path:
        provider_dir = self.base_dir / provider
        provider_dir.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "Class": "Itemtype",
                "Name": _REQUIRED_TERM,
                "Domain Bucket": "10M+",
            },
            {
                "Class": "Predicate",
                "Name": "https://schema.org/name",
                "Domain Bucket": "10M+",
            },
        ]
        (provider_dir / f"{epoch}.json").write_text(json.dumps(rows), encoding="utf-8")
        (provider_dir / f"{epoch}.csv").write_text(
            "Class,Name,Domain Bucket\n"
            f"Itemtype,{_REQUIRED_TERM},10M+\n"
            "Predicate,https://schema.org/name,10M+\n",
            encoding="utf-8",
        )
        summary = [
            {
                "Class": cls,
                "Domain Bucket": bucket,
                "count": 1 if bucket == "10M+" else 0,
            }
            for cls in sorted(_ALLOWED_CLASSES)
            for bucket in sorted(_ALLOWED_BUCKETS)
        ]
        (provider_dir / f"summary_{epoch}.json").write_text(
            json.dumps(summary), encoding="utf-8"
        )
        return provider_dir

    def _assert_error(self, needle: str) -> None:
        errors = _validate_public_stats(self.layout)
        self.assertTrue(
            any(needle in err for err in errors),
            f"Expected {needle!r} in errors, got {errors!r}",
        )

    def test_valid_fixture_passes(self) -> None:
        self._write_valid_epoch()
        self.assertEqual(_validate_public_stats(self.layout), [])

    def test_rejects_empty_discovery(self) -> None:
        self._assert_error("directory is missing")

        self.base_dir.mkdir(parents=True)
        self._assert_error("no providers discovered")

        (self.base_dir / "google").mkdir()
        self._assert_error("no CSV epochs discovered")
        self._assert_error("no JSON epochs discovered")

    def test_rejects_nested_move_and_orphans(self) -> None:
        provider_dir = self._write_valid_epoch()
        (provider_dir / "12345_67.json").write_text("[]", encoding="utf-8")
        self._assert_error("Unrecognized stats file")
        self._assert_error("12345_67.json")
        (provider_dir / "12345_67.json").unlink()

        (provider_dir / ".2026_12.json").write_text("[]", encoding="utf-8")
        self._assert_error(".2026_12.json: unindexed or unexpected stats file")
        (provider_dir / ".2026_12.json").unlink()

        # Gitignored macOS finder metadata must not break local or release checks.
        (self.base_dir / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        (provider_dir / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        self.assertEqual(_validate_public_stats(self.layout), [])
        (self.base_dir / ".DS_Store").unlink()
        (provider_dir / ".DS_Store").unlink()

        (provider_dir / "latest.json").symlink_to("2026_11.json")
        self._assert_error("unexpected symlink")
        (provider_dir / "latest.json").unlink()

        (provider_dir / "data_2026_11.json").write_text("[]", encoding="utf-8")
        self._assert_error("Duplicate epoch 2026_11")
        (provider_dir / "data_2026_11.json").unlink()

        nested = provider_dir / "2026" / "11"
        nested.mkdir(parents=True)
        (nested / "2026_11.json").write_text("[]", encoding="utf-8")
        self._assert_error("nested layouts are not supported")
        self._assert_error("unexpected directory")
        self._assert_error("unindexed or unexpected stats file")

    def test_rejects_extra_or_bad_providers_and_symlinks_without_leaking(self) -> None:
        provider_dir = self._write_valid_epoch()

        self._write_valid_epoch(provider="google-old")
        self._assert_error("expected providers ['google']")
        for p in (self.base_dir / "google-old").iterdir():
            p.unlink()
        (self.base_dir / "google-old").rmdir()

        for bad_provider in ("google_old", "BING"):
            bad_dir = self.base_dir / bad_provider
            bad_dir.mkdir()
            self._assert_error("Invalid stats provider directory")
            bad_dir.rmdir()

        secret = self.base_dir.parent.parent / "outside.txt"
        secret.write_text("DO_NOT_LEAK_TOKEN\n", encoding="utf-8")
        csv_path = provider_dir / "2026_11.csv"
        csv_path.unlink()
        csv_path.symlink_to(secret)
        errors = _validate_public_stats(self.layout)
        joined = "\n".join(errors)
        self.assertIn("unexpected symlink", joined)
        self.assertNotIn("DO_NOT_LEAK_TOKEN", joined)
        self.assertNotIn("DO_NOT_LEAK_TOKEN", "\n".join(_validate_csv_raw(csv_path)))
        csv_path.unlink()
        self._write_valid_epoch()

        # Ancestor data/ symlink rejected.
        real_data = self.base_dir.parent.parent / "real_data"
        self.base_dir.parent.rename(real_data)
        self.base_dir.parent.symlink_to(real_data)
        self._assert_error("data directory must not be a symlink")

    def test_rejects_bad_uri_header_parity_and_summary(self) -> None:
        provider_dir = self._write_valid_epoch()
        bad_json = provider_dir / "2026_11.json"
        bad_json.write_text(
            json.dumps(
                [
                    {
                        "Class": "Itemtype",
                        "Name": "https://example.com/Person",
                        "Domain Bucket": "10M+",
                    }
                ]
            ),
            encoding="utf-8",
        )
        self._assert_error(str(bad_json))
        self._assert_error(_SCHEMA_ORG_PREFIX)

        self._write_valid_epoch()
        (provider_dir / "2026_11.csv").write_text(
            " Class ,Name,Domain Bucket\n"
            f"Itemtype,{_REQUIRED_TERM},10M+\n",
            encoding="utf-8",
        )
        self._assert_error("expected header")

        self._write_valid_epoch()
        (provider_dir / "2026_11.csv").write_text(
            "Class,Name,Domain Bucket\n"
            f"Itemtype,{_REQUIRED_TERM},< 1K\n"
            "Predicate,https://schema.org/name,10M+\n",
            encoding="utf-8",
        )
        self._assert_error("CSV and JSON rows differ")

        self._write_valid_epoch()
        summary_path = provider_dir / "summary_2026_11.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary[0]["count"] = True
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        self._assert_error("non-negative int")

        summary[0]["count"] = 99
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        self._assert_error("count mismatch")

        summary_path.unlink()
        self._assert_error("missing regular summary file")

        self._write_valid_epoch()
        dup_rows = [
            {"Class": "Itemtype", "Name": _REQUIRED_TERM, "Domain Bucket": "10M+"},
            {"Class": "Type", "Name": _REQUIRED_TERM, "Domain Bucket": "10M+"},
        ]
        bad_json.write_text(json.dumps(dup_rows), encoding="utf-8")
        self._assert_error("invalid Class 'Type'")

        dup_rows[1]["Class"] = "Predicate"
        bad_json.write_text(json.dumps(dup_rows), encoding="utf-8")
        self._assert_error("duplicate Name")

        (provider_dir / "2026_11.csv").unlink()
        self._assert_error("CSV/JSON epoch mismatch")

    def test_accepts_sorted_keys_and_sparse_summary(self) -> None:
        provider_dir = self._write_valid_epoch()
        json_path = provider_dir / "2026_11.json"
        rows = json.loads(json_path.read_text(encoding="utf-8"))
        json_path.write_text(json.dumps(rows, sort_keys=True), encoding="utf-8")
        summary_path = provider_dir / "summary_2026_11.json"
        sparse = [
            e for e in json.loads(summary_path.read_text(encoding="utf-8"))
            if e["count"] > 0
        ]
        summary_path.write_text(json.dumps(sparse, sort_keys=True), encoding="utf-8")
        self.assertEqual(_validate_public_stats(self.layout), [])

        summary_path.write_text(json.dumps(sparse[:1]), encoding="utf-8")
        self._assert_error("count mismatch")

    def test_rejects_invalid_suffix_deep_json_missing_person_and_old_year(self) -> None:
        provider_dir = self._write_valid_epoch()
        for bad_name in (
            "https://schema.org/\ufeff",
            "https://schema.org/Person\u200b",
            "https://schema.org/Person\x00",
            "https://schema.org/../Thing",
            "https://schema.org/Person?x=1",
            "https://schema.org/Person%20",
            "https://schema.org/-bad",
            "http://schema.org/Person",
        ):
            with self.subTest(bad_name=repr(bad_name)):
                (provider_dir / "2026_11.json").write_text(
                    json.dumps(
                        [
                            {"Class": "Itemtype", "Name": bad_name, "Domain Bucket": "10M+"},
                            {"Class": "Predicate", "Name": "https://schema.org/name", "Domain Bucket": "10M+"},
                        ]
                    ),
                    encoding="utf-8",
                )
                self._assert_error("must match https://schema.org/<term>")

        with mock.patch(
            "schemaorg.layout.stats_layout._reject_duplicate_keys",
            side_effect=RecursionError("maximum recursion depth exceeded"),
        ):
            self._assert_error("2026_11.json: failed to parse JSON")

        (provider_dir / "2026_11.json").write_text(
            "[" * 10000 + "]" * 10000, encoding="utf-8"
        )
        deep_errors = _validate_public_stats(self.layout)
        self.assertTrue(
            any(
                "2026_11.json" in err
                and ("failed to parse JSON" in err or "expected object with keys" in err)
                for err in deep_errors
            ),
            deep_errors,
        )

        # Valid schema/parity/summary but missing required Person term still names path.
        self._write_valid_epoch()
        for ext in ("json", "csv"):
            p = provider_dir / f"2026_11.{ext}"
            p.write_text(
                p.read_text(encoding="utf-8").replace("Person", "Thing"),
                encoding="utf-8",
            )
        errors = _validate_public_stats(self.layout)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("2026_11.json:", errors[0])
        self.assertIn("missing from latest stats_map", errors[0])

        for p in provider_dir.iterdir():
            p.unlink()
        self._write_valid_epoch(epoch="0001_01")
        errors = _validate_public_stats(self.layout)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Epoch year 0001 out of supported range", errors[0])


if __name__ == "__main__":
    unittest.main()
