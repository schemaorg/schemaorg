from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from schemaorg import constants
from schemaorg.version import LATEST_RELEASE, NEXT_VERSION, Version, VersionItem


class TestVersion(unittest.TestCase):
    def _write_versions(self, data: dict[str, Any]) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        tmp_file = Path(temp_dir.name) / constants.VERSIONS_FILE
        tmp_file.write_text(json.dumps(data), encoding="utf-8")
        return tmp_file

    def test_init_explicit_path(self) -> None:
        """The shipped versions.json parses into a non-empty Version."""
        v = Version(constants.PROJECT_ROOT / constants.VERSIONS_FILE)
        self.assertEqual(
            v.versions_path, constants.PROJECT_ROOT / constants.VERSIONS_FILE
        )
        self.assertTrue(v.versions_path.exists())
        self.assertTrue(v.versions())
        self.assertTrue(v.current().number())

    def test_init_missing_path_raises(self) -> None:
        with self.assertRaises(TypeError):
            Version()  # type: ignore[call-arg]

    def test_init_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                Version(Path(tmp_dir) / constants.VERSIONS_FILE)

    def test_init_custom_path(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "1.0",
                "releaseLog": {"1.0": "2020-01-01"},
            }
        )
        v = Version(tmp_file)
        self.assertEqual(v.versions_path, tmp_file)
        self.assertEqual(v.current().number(), "1.0")
        self.assertEqual(v.current().date(), "2020-01-01")
        self.assertEqual(str(v.current()), "1.0")

    def test_init_missing_schemaversion_in_releaselog_raises(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "2.0",
                "releaseLog": {"1.0": "2020-01-01"},
            }
        )
        with self.assertRaises(ValueError) as ctx:
            Version(tmp_file)
        self.assertIn("2.0", str(ctx.exception))

    def test_current(self) -> None:
        """current() is one of versions(), with a parseable date."""
        v = Version(constants.PROJECT_ROOT / constants.VERSIONS_FILE)
        curr = v.current()
        self.assertIn(curr, v.versions())
        self.assertTrue(curr.number())
        self.assertFalse(curr.is_next())
        self.assertEqual(str(curr), curr.number())
        curr_date = curr.date()
        assert curr_date is not None
        date.fromisoformat(curr_date)

    def test_versions(self) -> None:
        """Every entry in the shipped versions.json parses."""
        v = Version(constants.PROJECT_ROOT / constants.VERSIONS_FILE)
        all_vers = v.versions()
        self.assertIsInstance(all_vers, list)
        self.assertTrue(all_vers)
        for item in all_vers:
            self.assertIsInstance(item.number(), str)
            self.assertTrue(item.number())
            item_date = item.date()
            assert item_date is not None
            date.fromisoformat(item_date)
        parts_list = [item.parts for item in all_vers]
        self.assertEqual(parts_list, sorted(parts_list, reverse=True))
        self.assertEqual(len(parts_list), len(set(parts_list)))

    def test_version_item(self) -> None:
        item = VersionItem("30.0", "2026-03-19")
        self.assertEqual(item.number(), "30.0")
        self.assertEqual(item.date(), "2026-03-19")
        self.assertEqual(item.parts, (30, 0))
        self.assertFalse(item.is_next())
        self.assertEqual(str(item), "30.0")
        self.assertEqual(VersionItem("30.10", "2026-10-01").parts, (30, 10))

    def test_next_version_item(self) -> None:
        item = VersionItem(NEXT_VERSION)
        self.assertEqual(item.number(), "next")
        self.assertIsNone(item.date())
        self.assertTrue(item.is_next())
        self.assertEqual(str(item), "next")
        with self.assertRaises(ValueError):
            _ = item.parts
        for number, release_date in (
            (NEXT_VERSION, "2026-01-01"),
            ("30.0", None),
            ("", "2026-01-01"),
            ("bogus", "2026-01-01"),
            ("30", "2026-01-01"),
            ("30.1.2", "2026-01-01"),
            ("30.²", "2026-01-01"),
            ("٣٠.١", "2026-01-01"),
            ("30.1", "2026-1-5"),
            ("30.1", "20260101"),
        ):
            with self.subTest(number=number, release_date=release_date):
                with self.assertRaises(ValueError):
                    VersionItem(number, release_date)

    def test_resolve(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "2.0",
                "releaseLog": {
                    "2.0": "2022-01-01",
                    "1.0": "2020-01-01",
                },
            }
        )
        v = Version(tmp_file)
        self.assertEqual(v.resolve(), VersionItem("next"))
        self.assertEqual(v.resolve(None), VersionItem("next"))
        self.assertEqual(v.resolve("next"), VersionItem("next"))
        self.assertEqual(v.resolve(v.next()), VersionItem("next"))
        self.assertEqual(v.resolve(LATEST_RELEASE).number(), "2.0")
        self.assertEqual(v.resolve("1.0").number(), "1.0")
        with self.assertRaises(ValueError):
            v.resolve("9.9")

    def test_add_version_success(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "1.0",
                "releaseLog": {
                    "1.0": "2020-01-01",
                    "0.9": "2019-01-01",
                },
            }
        )
        v = Version(tmp_file)
        v.add_version("1.1", "2021-01-01")

        saved_data = json.loads(tmp_file.read_text(encoding="utf-8"))
        self.assertEqual(saved_data["schemaversion"], "1.1")
        self.assertEqual(saved_data["releaseLog"]["1.1"], "2021-01-01")

    def test_add_version_sorts_double_digit_minor_above_single_digit(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "30.9",
                "releaseLog": {"30.9": "2026-09-01", "30.1": "2026-01-01"},
            }
        )
        v = Version(tmp_file)
        v.add_version("30.10", "2026-10-01")

        saved_data = json.loads(tmp_file.read_text(encoding="utf-8"))
        self.assertEqual(saved_data["schemaversion"], "30.10")
        self.assertEqual(
            list(saved_data["releaseLog"].keys()), ["30.10", "30.9", "30.1"]
        )

    def test_add_older_version(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "2.0",
                "releaseLog": {"2.0": "2022-01-01"},
            }
        )
        v = Version(tmp_file)
        v.add_version("1.5", "2021-06-01")

        saved_data = json.loads(tmp_file.read_text(encoding="utf-8"))
        self.assertEqual(saved_data["schemaversion"], "2.0")
        self.assertEqual(saved_data["releaseLog"]["1.5"], "2021-06-01")

    def test_add_version_rejects_invalid_inputs_without_mutating(self) -> None:
        tmp_file = self._write_versions(
            {
                "schemaversion": "1.0",
                "releaseLog": {"1.0": "2020-01-01", "0.01": "2019-01-01"},
            }
        )
        before_disk = tmp_file.read_text(encoding="utf-8")
        v = Version(tmp_file)
        for number, release_date in (
            (NEXT_VERSION, "2026-01-01"),
            ("1.0", "2020-01-01"),
            ("0.1", "2021-01-01"),
            ("7.01", "2020-03-22"),
            ("01.0", "2021-01-01"),
            ("1.00", "2021-01-01"),
            ("", "2021-01-01"),
            ("30", "2026-10-01"),
            ("30.²", "2026-10-01"),
            ("٣٠.١", "2026-10-01"),
            ("1.2", "01-01-2021"),
            ("1.2", "2026-1-5"),
            ("1.2", "20260101"),
        ):
            with self.subTest(number=number, release_date=release_date):
                with self.assertRaises(ValueError):
                    v.add_version(number, release_date)
                self.assertEqual(
                    [str(item) for item in v.versions()], ["1.0", "0.01"]
                )
                self.assertEqual(
                    tmp_file.read_text(encoding="utf-8"), before_disk
                )


if __name__ == "__main__":
    unittest.main()
