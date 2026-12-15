from __future__ import annotations

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, checkDataDirectories


class TestInputLayout(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.layout = InputLayout(self.root)

    def test_dir_standard(self) -> None:
        self.assertEqual(self.layout.dir(Domain.DATA), self.root / "data")
        self.assertEqual(
            self.layout.dir(Domain.DATA_COLLAB), self.root / "data" / "collab"
        )
        self.assertEqual(
            self.layout.dir(Domain.STATIC_DOC_INSERTS),
            self.root / "templates" / "static-doc-inserts",
        )
        self.assertEqual(
            self.layout.dir(Domain.GCLOUD), self.root / "software" / "gcloud"
        )
        self.assertEqual(self.layout.dir(Domain.ROOT), self.root)

    def test_dir_release_is_the_unversioned_archive(self) -> None:
        self.assertEqual(
            self.layout.dir(Domain.RELEASE), self.root / "data" / "releases"
        )

    def test_file(self) -> None:
        self.assertEqual(
            self.layout.file(Domain.DOCS, "index.html"),
            self.root / "docs" / "index.html",
        )

    def test_version_reads_fresh_versions_json(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.layout.version()

        versions_file = self.layout.file(Domain.ROOT, constants.VERSIONS_FILE)
        versions_file.write_text(
            json.dumps({
                "schemaversion": "1.0",
                "releaseLog": {"1.0": "2026-01-01"},
            }),
            encoding="utf-8",
        )
        self.assertEqual(self.layout.version().current().number(), "1.0")

        self.layout.version().add_version("2.0", "2026-02-01")
        self.assertEqual(self.layout.version().current().number(), "2.0")

    def test_relative_file(self) -> None:
        sub_file = self.root / "data" / "sub" / "file.txt"
        self.assertEqual(self.layout.relative_file(sub_file), Path("data/sub/file.txt"))

    def test_files_glob(self) -> None:
        data_dir = self.root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        f1 = data_dir / "a.ttl"
        f2 = data_dir / "b.ttl"
        f3 = data_dir / "c.txt"
        hidden = data_dir / ".hidden.ttl"
        f1.touch()
        f2.touch()
        f3.touch()
        hidden.touch()

        self.assertEqual(self.layout.files(Domain.DATA, "*.ttl"), [f1, f2])
        self.assertEqual(
            self.layout.files(Domain.DATA, ["*.ttl", "*.txt"]), [f1, f2, f3]
        )
        self.assertEqual(
            self.layout.files(Domain.DATA, ["*.txt", "*.ttl"]), [f3, f1, f2]
        )

    def test_is_complete(self) -> None:
        versions_file = self.layout.file(Domain.ROOT, constants.VERSIONS_FILE)
        with self.assertRaises(FileNotFoundError) as ctx:
            self.layout._is_complete()
        for dom in (Domain.DOCS, Domain.GCLOUD, Domain.DATA, Domain.TEMPLATES):
            self.assertIn(str(self.layout.dir(dom)), str(ctx.exception))
        self.assertIn(str(versions_file), str(ctx.exception))

        for dom in (Domain.DOCS, Domain.GCLOUD, Domain.DATA, Domain.TEMPLATES):
            self.layout.dir(dom).mkdir(parents=True, exist_ok=True)
        with self.assertRaises(FileNotFoundError) as ctx:
            self.layout._is_complete()
        self.assertIn(str(versions_file), str(ctx.exception))

        versions_file.touch()
        self.assertTrue(self.layout._is_complete())

    @patch("sys.stderr", new_callable=io.StringIO)
    @patch("schemaorg.layout.input_layout.InputLayout._is_complete")
    def test_check_data_directories_fails_on_exception(
        self, mock_is_complete, mock_stderr
    ) -> None:
        expected_msg = f'Required directory "{self.root / "docs"}" not found - Exiting\n'
        mock_is_complete.side_effect = FileNotFoundError(expected_msg)
        with self.assertRaises(SystemExit) as ctx:
            checkDataDirectories()
        self.assertEqual(ctx.exception.code, os.EX_CONFIG)
        self.assertIn(expected_msg, mock_stderr.getvalue())

    @patch("schemaorg.layout.input_layout.InputLayout._is_complete")
    def test_check_data_directories_succeeds_when_complete(
        self, mock_is_complete
    ) -> None:
        mock_is_complete.return_value = True
        checkDataDirectories()


if __name__ == "__main__":
    unittest.main()
