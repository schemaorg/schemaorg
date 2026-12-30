from __future__ import annotations

import datetime
import json
from pathlib import Path
import tempfile
import unittest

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
        (self.stats_dir / "README.md").touch()

        self.assertEqual(self.layout.providers(), ["bing", "google"])

    def test_list_files(self) -> None:
        self.assertEqual(self.layout._list_files("nonexistent"), [])

        provider_dir = self.stats_dir / "google"
        month_dir = provider_dir / "2026/01"
        month_dir.mkdir(parents=True, exist_ok=True)
        f_json = month_dir / "stats_2026_01.json"
        f_csv = month_dir / "stats_2026_01.csv"
        f_json.touch()
        f_csv.touch()
        (month_dir / "subdir").mkdir()
        (month_dir / "data_2026_01.json").mkdir()
        for ignored in (
            provider_dir / "2026_01.json",
            month_dir / "extra/data_2026_01.json",
            provider_dir / "2026/1/data_2026_01.json",
            provider_dir / "26/01/data_2026_01.json",
            provider_dir / "\u0662\u0660\u0662\u0666/01/data_2026_01.json",
            provider_dir / "2026/\u0660\u0661/data_2026_01.json",
        ):
            ignored.parent.mkdir(parents=True, exist_ok=True)
            ignored.touch()

        self.assertEqual(self.layout._list_files("google"), [f_csv, f_json])
        self.assertEqual(self.layout._list_files("google", ext="json"), [f_json])
        self.assertEqual(self.layout._list_files("google", ext="csv"), [f_csv])

    def test_epochs(self) -> None:
        provider_dir = self.stats_dir / "google"
        f1 = provider_dir / "2025/12/stats_2025_12.json"
        f2 = provider_dir / "2026/01/stats_2026_01.json"
        f_bare = provider_dir / "2026/03/2026_03.json"
        f_data = provider_dir / "2026/04/data_2026_04.json"
        f_summary = provider_dir / "2026/01/summary_2026_01.json"
        f_invalid = provider_dir / "2026/01/random.json"
        f_extra_digits = provider_dir / "2026/01/12345_67.json"
        f_flat = provider_dir / "2026_04.json"
        f_flat_only = provider_dir / "2026_05.json"
        for f in (
            f1,
            f2,
            f_bare,
            f_data,
            f_summary,
            f_invalid,
            f_extra_digits,
            f_flat,
            f_flat_only,
        ):
            f.parent.mkdir(parents=True, exist_ok=True)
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

    def test_epochs_rejects_invalid_and_duplicate(self) -> None:
        provider_dir = self.stats_dir / "google"
        bad_cases = (
            (
                "2026/13/data_2026_13.json",
                r"Invalid epoch '2026_13'.*data_2026_13\.json",
            ),
            (
                "2026/00/data_2026_00.json",
                r"Invalid epoch '2026_00'.*data_2026_00\.json",
            ),
            (
                "2026/11/data_2026_10.json",
                r"Epoch '2026_10' does not match directory 2026/11.*data_2026_10\.json",
            ),
            (
                "2026/13/data_2026_11.json",
                r"Epoch '2026_11' does not match directory 2026/13.*data_2026_11\.json",
            ),
        )
        for rel, pattern in bad_cases:
            bad = provider_dir / rel
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.touch()
            with self.subTest(rel=rel):
                with self.assertRaisesRegex(ValueError, pattern):
                    self.layout.epochs("google")
            bad.unlink()

        nov_dir = provider_dir / "2026/11"
        nov_dir.mkdir(parents=True, exist_ok=True)
        (nov_dir / "2026_11.json").touch()
        (nov_dir / "data_2026_11.json").touch()
        with self.assertRaisesRegex(
            ValueError,
            r"Duplicate epoch 2026_11.*2026_11\.json.*data_2026_11\.json",
        ):
            self.layout.epochs("google")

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

    def test_get_stats(self) -> None:
        google_dir = self.stats_dir / "google"
        old_json = google_dir / "2025/12/stats_2025_12.json"
        new_json = google_dir / "2026/01/stats_2026_01.json"
        old_json.parent.mkdir(parents=True, exist_ok=True)
        new_json.parent.mkdir(parents=True, exist_ok=True)
        # Flat files at the provider root are ignored even when diverging or newer.
        (google_dir / "2026_01.json").write_text(
            json.dumps([{"Name": "Thing", "Domain Bucket": "stale"}]),
            encoding="utf-8",
        )
        (google_dir / "2026_02.json").write_text(
            json.dumps([{"Name": "FlatOnly", "Domain Bucket": "stale"}]),
            encoding="utf-8",
        )

        old_json.write_text(
            json.dumps([{"Name": "OldThing", "Domain Bucket": "low"}]),
            encoding="utf-8",
        )
        new_json.write_text(
            json.dumps(
                [
                    {"Name": "Thing", "Domain Bucket": "high"},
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

        empty_dir = self.stats_dir / "empty"
        empty_dir.mkdir(parents=True, exist_ok=True)
        self.assertEqual(
            [sp.provider_id for sp in self.layout.get_stats(providers=["google"])],
            ["google"],
        )
        self.assertEqual(self.layout.get_stats(providers=[]), [])
        with self.assertRaisesRegex(ValueError, "No JSON epochs found.*'empty'"):
            self.layout.get_stats()
        with self.assertRaisesRegex(ValueError, "No JSON epochs found.*'empty'"):
            self.layout.get_stats(providers=["empty"])

        flat_only_dir = self.stats_dir / "flat_only"
        flat_only_dir.mkdir()
        (flat_only_dir / "2026_11.json").write_text(
            json.dumps([{"Name": "Thing", "Domain Bucket": "high"}]),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(
            ValueError, "No JSON epochs found.*'flat_only'"
        ):
            self.layout.get_stats(providers=["flat_only"])

    def test_get_stats_rejects_empty_base_dir(self) -> None:
        self.stats_dir.mkdir(parents=True, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "No stats providers found"):
            self.layout.get_stats()

    def test_get_stats_rejects_invalid_payload(self) -> None:
        google_dir = self.stats_dir / "google/2026/01"
        google_dir.mkdir(parents=True, exist_ok=True)
        payload_path = google_dir / "2026_01.json"

        missing_field = "non-empty 'Name' and 'Domain Bucket'"
        cases = (
            ("not json", "Invalid JSON"),
            ("{}", "non-empty JSON array"),
            ("[]", "non-empty JSON array"),
            ('["bad"]', "must be an object"),
            ('[{"Domain Bucket": "< 1K"}]', missing_field),
            ('[{"Name": "   ", "Domain Bucket": "< 1K"}]', missing_field),
            ('[{"Name": 123, "Domain Bucket": "< 1K"}]', missing_field),
            ('[{"Name": "Thing", "Domain Bucket": ""}]', missing_field),
            (
                json.dumps(
                    [
                        {"Name": "caf\u00e9", "Domain Bucket": "< 1K"},
                        {"Name": "cafe\u0301", "Domain Bucket": "10M+"},
                    ]
                ),
                "Duplicate Name",
            ),
        )
        for body, expected in cases:
            payload_path.write_text(body, encoding="utf-8")
            with self.subTest(expected=expected, body=body[:24]):
                with self.assertRaises(ValueError) as cm:
                    self.layout.get_stats()
                msg = str(cm.exception)
                self.assertIn(expected, msg)
                self.assertIn("2026_01.json", msg)


if __name__ == "__main__":
    unittest.main()
