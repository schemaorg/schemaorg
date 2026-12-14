from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

from schemaorg.layout import Domain, InputLayout, StatsLayout, StatsProvider


class TestStatsLayout(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.input_layout = InputLayout(self.root)
        self.stats_dir = self.input_layout.dir(Domain.PUBLIC_STATS)
        self.layout = StatsLayout(self.input_layout)

    def test_providers_nonexistent_dir(self) -> None:
        self.assertEqual(self.layout.providers(), [])
        self.assertEqual(self.layout.get_stats(), [])

    def test_providers_discovery(self) -> None:
        self.stats_dir.mkdir(parents=True, exist_ok=True)
        (self.stats_dir / "google").mkdir()
        (self.stats_dir / "bing").mkdir()
        (self.stats_dir / ".git").mkdir()
        (self.stats_dir / ".DS_Store").write_bytes(b"junk")
        (self.stats_dir / "README.md").touch()

        self.assertEqual(self.layout.providers(), ["bing", "google"])

    def test_providers_rejects_bad_entries(self) -> None:
        self.stats_dir.mkdir(parents=True, exist_ok=True)
        (self.stats_dir / "google").mkdir()

        # Use BING (not GOOGLE) beside google/ so case-insensitive macOS APFS passes.
        for bad_name in ("google_old", "BING", "bad name", "-bad", "bad-", "1bad"):
            bad = self.stats_dir / bad_name
            bad.mkdir()
            with self.subTest(bad_name=bad_name):
                with self.assertRaisesRegex(ValueError, "Invalid stats provider"):
                    self.layout.providers()
            bad.rmdir()

        stray = self.stats_dir / "2026_11.json"
        stray.touch()
        with self.assertRaisesRegex(ValueError, "Unexpected entry"):
            self.layout.providers()
        stray.unlink()

        # Non-UTF-8 byte names surface as surrogates; ensure error stays encodable.
        bad_bytes = os.fsencode(self.stats_dir) + b"/bad\xff"
        try:
            os.mkdir(bad_bytes)
        except OSError:
            pass
        else:
            try:
                with self.assertRaisesRegex(ValueError, "Invalid stats provider") as cm:
                    self.layout.get_stats()
                str(cm.exception).encode("utf-8")
            finally:
                os.rmdir(bad_bytes)

    def test_list_files(self) -> None:
        self.assertEqual(self.layout._list_files("nonexistent"), [])
        with self.assertRaisesRegex(ValueError, "Invalid stats provider name"):
            self.layout._list_files("../etc")

        provider_dir = self.stats_dir / "google"
        provider_dir.mkdir(parents=True, exist_ok=True)
        f_json = provider_dir / "stats_2026_01.json"
        f_csv = provider_dir / "stats_2026_01.csv"
        f_hidden = provider_dir / ".2026_02.json"
        f_json.touch()
        f_csv.touch()
        f_hidden.touch()

        self.assertEqual(self.layout._list_files("google"), [f_csv, f_json])
        self.assertEqual(self.layout._list_files("google", ext="json"), [f_json])
        self.assertEqual(self.layout._list_files("google", ext="csv"), [f_csv])

        (provider_dir / "subdir").mkdir()
        with self.assertRaisesRegex(ValueError, "nested layouts are not supported"):
            self.layout._list_files("google")

    def test_epochs(self) -> None:
        provider_dir = self.stats_dir / "google"
        provider_dir.mkdir(parents=True, exist_ok=True)
        f1 = provider_dir / "stats_2025_12.json"
        f2 = provider_dir / "stats_2026_01.json"
        f_summary = provider_dir / "summary_2026_01.json"
        f_bare = provider_dir / "2026_03.json"
        f_data = provider_dir / "data_2026_04.json"
        for f in (f1, f2, f_summary, f_bare, f_data):
            f.touch()

        epochs = self.layout.epochs("google")
        self.assertEqual(
            epochs,
            {
                datetime.datetime(2025, 12, 1): f1,
                datetime.datetime(2026, 1, 1): f2,
                datetime.datetime(2026, 3, 1): f_bare,
                datetime.datetime(2026, 4, 1): f_data,
            },
        )

    def test_epochs_rejects_invalid_and_unrecognized_files(self) -> None:
        provider_dir = self.stats_dir / "google"
        provider_dir.mkdir(parents=True, exist_ok=True)
        for name, expected in (
            ("2026_13.json", "Invalid epoch"),
            ("0000_01.json", "Invalid epoch"),
            ("summary_2026_13.json", "Invalid epoch"),
            ("1999_12.json", "out of supported range"),
            ("3000_01.json", "out of supported range"),
            ("2026_01_to_2026_02.json", "Unrecognized stats file"),
            ("2026_11_30.json", "Unrecognized stats file"),
            ("2026_12.bak.json", "Unrecognized stats file"),
            ("2026_3000_01.json", "Unrecognized stats file"),
            ("2026-12.json", "Unrecognized stats file"),
            ("data-2026_04.json", "Unrecognized stats file"),
            ("random.json", "Unrecognized stats file"),
            ("12345_67.json", "Unrecognized stats file"),
            ("2026_11.JSON", "Unrecognized stats file"),
            ("Summary_2026_02.json", "Unrecognized stats file"),
            ("nosummary_2026_02.json", "Unrecognized stats file"),
            ("summary_2026_02.csv", "Unrecognized stats file"),
            ("\u06612026_11.json", "Unrecognized stats file"),
        ):
            bad = provider_dir / name
            bad.touch()
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                    ValueError, f"{expected}.*{re.escape(name)}"
                ):
                    self.layout.epochs("google")
            bad.unlink()

    def test_epochs_rejects_duplicate_epoch(self) -> None:
        provider_dir = self.stats_dir / "google"
        provider_dir.mkdir(parents=True, exist_ok=True)
        (provider_dir / "2026_11.json").touch()
        (provider_dir / "data_2026_11.json").touch()

        with self.assertRaisesRegex(
            ValueError,
            r"Duplicate epoch 2026_11.*2026_11\.json.*data_2026_11\.json",
        ):
            self.layout.epochs("google")

    def test_rejects_symlinks_at_all_levels(self) -> None:
        outside = self.root.resolve() / "outside"
        outside.mkdir()
        (outside / "2026_11.json").write_text("[]", encoding="utf-8")

        # Ancestor data/ symlink.
        data_dir = self.stats_dir.parent
        data_dir.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.providers()
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.get_stats()
        data_dir.unlink()

        # public_stats symlink.
        data_dir.mkdir()
        self.stats_dir.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.epochs("google")
        self.stats_dir.unlink()

        # Provider and file symlinks (including dangling).
        self.stats_dir.mkdir()
        google_link = self.stats_dir / "google"
        google_link.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.providers()
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout._read_json(google_link / "2026_11.json")
        google_link.unlink()

        google_link.mkdir()
        file_link = google_link / "2026_11.json"
        file_link.symlink_to(outside / "2026_11.json")
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.epochs("google")
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout._read_json(file_link)
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout._read_csv(file_link)
        with self.assertRaisesRegex(ValueError, "not under"):
            self.layout._read_json(outside / "2026_11.json")
        with self.assertRaisesRegex(ValueError, "not under"):
            self.layout._read_json("data/public_stats/google/2026_11.json")
        with self.assertRaisesRegex(ValueError, "Parent traversal"):
            self.layout._read_json(self.stats_dir / ".." / "public_stats" / "google" / "2026_11.json")
        file_link.unlink()

        (google_link / "dangling.json").symlink_to(outside / "missing.json")
        with self.assertRaisesRegex(ValueError, "Symlink not allowed"):
            self.layout.get_stats()

    def test_read_json_and_csv(self) -> None:
        provider_dir = self.stats_dir / "google"
        provider_dir.mkdir(parents=True, exist_ok=True)

        json_file = provider_dir / "data.json"
        json_file.write_text(json.dumps([{"key": "value"}]), encoding="utf-8")
        self.assertEqual(self.layout._read_json(json_file), [{"key": "value"}])

        csv_file = provider_dir / "data.csv"
        csv_file.write_text(
            " Name , Value \nhttps://schema.org/Thing,high\n", encoding="utf-8"
        )
        self.assertEqual(
            self.layout._read_csv(csv_file),
            [{"Name": "https://schema.org/Thing", "Value": "high"}],
        )

        dup_json = provider_dir / "dup.json"
        dup_json.write_text('{"a": 1, "a": 2}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"dup\.json.*Duplicate JSON"):
            self.layout._read_json(dup_json)

        nan_json = provider_dir / "nan.json"
        nan_json.write_text("[NaN]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Non-standard JSON constant"):
            self.layout._read_json(nan_json)

        bad_csv = provider_dir / "bad.csv"
        bad_csv.write_text("Name,Value\nonly_one\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"Malformed CSV row.*bad\.csv"):
            self.layout._read_csv(bad_csv)

        dup_header_csv = provider_dir / "dup_header.csv"
        dup_header_csv.write_text("Name, Name \na,b\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid CSV header"):
            self.layout._read_csv(dup_header_csv)

        for fname, content, expected in (
            ("empty.csv", "", "Invalid CSV header"),
            ("blank_only.csv", "\n", "Invalid CSV header"),
            ("leading_blank.csv", "\nName,Value\na,b\n", "Invalid CSV header"),
            ("mid_blank.csv", "Name,Value\n\na,b\n", "Malformed CSV row"),
            ("end_blank.csv", "Name,Value\na,b\n\n", "Malformed CSV row"),
        ):
            target = provider_dir / fname
            target.write_text(content, encoding="utf-8")
            with self.subTest(fname=fname):
                with self.assertRaisesRegex(ValueError, expected):
                    self.layout._read_csv(target)

        deep_json = provider_dir / "deep.json"
        deep_json.write_text("{}", encoding="utf-8")
        # Patch to exercise RecursionError wrapping deterministically regardless
        # of interpreter C-stack limits or iterative json decoders.
        with mock.patch(
            "schemaorg.layout.stats_layout._reject_duplicate_keys",
            side_effect=RecursionError("maximum recursion depth exceeded"),
        ):
            with self.assertRaisesRegex(
                ValueError, r"Invalid JSON in .*deep\.json"
            ) as cm:
                self.layout._read_json(deep_json)
        self.assertIsInstance(cm.exception.__cause__, RecursionError)

    def test_get_stats(self) -> None:
        self.stats_dir.mkdir(parents=True, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "No stats providers found"):
            self.layout.get_stats()

        google_dir = self.stats_dir / "google"
        google_dir.mkdir(parents=True, exist_ok=True)
        old_json = google_dir / "stats_2025_12.json"
        new_json = google_dir / "stats_2026_01.json"

        old_json.write_text(
            json.dumps([{"Name": "OldThing", "Domain Bucket": "low"}]),
            encoding="utf-8",
        )
        new_json.write_text(
            json.dumps(
                [
                    {"Class": "Itemtype", "Name": "Thing", "Domain Bucket": "high"},
                    {"Name": "Event", "Domain Bucket": "medium"},
                ]
            ),
            encoding="utf-8",
        )

        stats = self.layout.get_stats()
        self.assertEqual(len(stats), 1)
        self.assertIsInstance(stats[0], StatsProvider)
        self.assertEqual(stats[0].provider_id, "google")
        self.assertEqual(stats[0].name, "Google")
        self.assertEqual(
            stats[0].description,
            "Based on monthly aggregations from Google's web index.",
        )
        self.assertEqual(stats[0].date, "January 2026")
        self.assertEqual(
            stats[0].stats_map,
            {"Thing": "high", "Event": "medium"},
        )

        self.assertEqual(self.layout.get_stats(providers=[]), [])
        with self.assertRaisesRegex(ValueError, "'missing' not found"):
            self.layout.get_stats(providers=["missing"])
        with self.assertRaises(TypeError):
            self.layout.get_stats(providers="google")

        empty_dir = self.stats_dir / "empty"
        empty_dir.mkdir(parents=True, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "No JSON epochs found"):
            self.layout.get_stats()
        with self.assertRaisesRegex(ValueError, "No JSON epochs found"):
            self.layout.get_stats(providers=["empty"])

    def test_get_stats_rejects_partial_or_nested_updates(self) -> None:
        google_dir = self.stats_dir / "google"
        google_dir.mkdir(parents=True, exist_ok=True)
        (google_dir / "2026_11.json").write_text(
            '[{"Name": "Thing", "Domain Bucket": "< 1K"}]', encoding="utf-8"
        )

        for fname, expected in (
            ("2026_12.csv", "CSV stats missing paired JSON"),
            ("summary_2026_12.json", "Summary stats missing paired JSON"),
            ("2026-12.json", "Unrecognized stats file"),
        ):
            extra = google_dir / fname
            extra.touch()
            with self.subTest(fname=fname):
                with self.assertRaisesRegex(ValueError, expected):
                    self.layout.get_stats()
            extra.unlink()

        nested = google_dir / "2026" / "12"
        nested.mkdir(parents=True)
        (nested / "2026_12.json").touch()
        with self.assertRaisesRegex(ValueError, "nested layouts are not supported"):
            self.layout.get_stats()

    def test_get_stats_rejects_malformed_or_empty_payload(self) -> None:
        google_dir = self.stats_dir / "google"
        google_dir.mkdir(parents=True, exist_ok=True)
        payload_path = google_dir / "2026_01.json"

        cases: list[tuple[str, str]] = [
            ("not json", "Invalid JSON"),
            ("{}", "non-empty JSON array"),
            ("[]", "non-empty JSON array"),
            ('["bad"]', "must be an object"),
            ('[{"Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "   ", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": " Thing ", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "Thing\\n", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "Thing\\u2028", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "a\\u00a0b", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "a\\ue000b", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": 123, "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "\\ud800", "Domain Bucket": "< 1K"}]', "invalid 'Name'"),
            ('[{"Name": "Thing", "Domain Bucket": ""}]', "invalid 'Domain Bucket'"),
            ('[{"Name": "Thing", "Domain Bucket": "a\\u0000b"}]', "invalid 'Domain Bucket'"),
            ('[{"Name": "Thing", "Domain Bucket": "< 1K", "Extra": 1}]', "unexpected keys"),
            ('[{"Class": "Type", "Name": "Thing", "Domain Bucket": "< 1K"}]', "invalid 'Class'"),
            (
                json.dumps(
                    [
                        {"Name": "caf\u00e9", "Domain Bucket": "< 1K"},
                        {"Name": "cafe\u0301", "Domain Bucket": "10M+"},
                    ]
                ),
                "Duplicate Name",
            ),
        ]
        for body, expected in cases:
            payload_path.write_text(body, encoding="utf-8")
            with self.subTest(expected=expected, body=body[:24]):
                with self.assertRaisesRegex(
                    ValueError, rf"(?s)({expected}.*2026_01\.json|2026_01\.json.*{expected})"
                ):
                    self.layout.get_stats()


if __name__ == "__main__":
    unittest.main()
