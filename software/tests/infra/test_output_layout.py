from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from schemaorg.layout import Domain, OutputLayout


class TestOutputLayout(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.output_root = Path(temp_dir.name) / "site"
        self.layout = OutputLayout(self.output_root)

    def test_dir_standard(self) -> None:
        docs_dir = self.layout.dir(Domain.DOCS)
        self.assertEqual(docs_dir, self.output_root / "docs")
        self.assertFalse(self.output_root.exists())

    def test_dir_gcloud(self) -> None:
        gcloud_dir = self.layout.dir(Domain.GCLOUD)
        self.assertEqual(gcloud_dir, self.output_root / "gcloud")
        self.assertFalse(self.output_root.exists())

    def test_dir_release_is_version_agnostic(self) -> None:
        release_dir = self.layout.dir(Domain.RELEASE)
        self.assertEqual(release_dir, self.output_root / "releases")
        self.assertFalse(self.output_root.exists())

    def test_file_resolves_without_creating_directories(self) -> None:
        f = self.layout.file(Domain.DOCS_COLLAB, "w3c.html")
        term_file = self.layout.file(Domain.TERMS, "types/T/Thing.html")
        self.assertEqual(f, self.output_root / "docs" / "collab" / "w3c.html")
        self.assertEqual(
            term_file, self.output_root / "terms" / "types" / "T" / "Thing.html"
        )
        self.assertFalse(self.output_root.exists())


if __name__ == "__main__":
    unittest.main()
