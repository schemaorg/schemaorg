from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from schemaorg import constants
from schemaorg.layout import InputLayout
from schemaorg.release.metadata import (
    _replace_pyproject_version,
    apply_metadata,
    insert_release_row,
    validate_release_row,
)


class TestReleaseMetadata(unittest.TestCase):
    def test_validate_and_insert_release_row(self) -> None:
        self.assertEqual(
            validate_release_row("  <TR><td>ok<br/>and<br>more</td></TR>\n"),
            "<TR><td>ok<br/>and<br>more</td></TR>",
        )
        for bad in (
            "<div>not a row</div>",
            "<track>not a row</tr>",
            "<tr </tr>",
            "<tr>unclosed",
            "<tr><td>a</td></tr><tr><td>b</td></tr>",
            "<tr><td>a</td></tr>junk<tr><td>b</td></tr>",
        ):
            with self.assertRaises(ValueError, msg=bad):
                validate_release_row(bad)

        with tempfile.TemporaryDirectory() as tmp:
            # Real docs/releases.html must accept a prepended row before the latest entry.
            releases_copy = Path(tmp) / "releases.html"
            shutil.copyfile(
                constants.PROJECT_ROOT / "docs/releases.html", releases_copy
            )
            insert_release_row(releases_copy, "<tr><td>99.9</td></tr>")
            updated = releases_copy.read_text(encoding="utf-8")
            marker_pos = updated.index('<tbody class="release-list">')
            new_row_pos = updated.index("<tr><td>99.9</td></tr>")
            next_row_pos = updated.index("<tr>", new_row_pos + 1)
            self.assertLess(marker_pos, new_row_pos)
            self.assertLess(new_row_pos, next_row_pos)

            plain_tbody = Path(tmp) / "plain_tbody.html"
            plain_tbody.write_text(
                "<table><tbody>\n<tr><td>30.1</td></tr>\n</tbody></table>\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                insert_release_row(plain_tbody, "<tr><td>30.2</td></tr>")

    def test_replace_pyproject_version(self) -> None:
        updated = _replace_pyproject_version(
            '[build-system]\nrequires = ["setuptools"]\n\n'
            '[project]\nname = "schemaorg"\nversion = "30.1"\n'
            'dependencies = ["rdflib>=7.0"]\n',
            "30.2",
            "pyproject.toml",
        )
        self.assertIn('version = "30.2"\n', updated)

        # Preserves single quotes, inline comments, and ignores array-of-tables headers.
        updated_single = _replace_pyproject_version(
            "[project]  # metadata\n"
            "name = 'schemaorg'\n"
            "version = '30.1'  # bumped by release\n"
            "[[tool.extra]]\n"
            "version = '0.0'\n",
            "30.2",
            "pyproject.toml",
        )
        self.assertIn("version = '30.2'  # bumped by release\n", updated_single)
        self.assertIn("version = '0.0'\n", updated_single)

        with self.assertRaises(ValueError):
            _replace_pyproject_version(
                "[tool.other]\nversion = '1.0'\n", "30.2", "pyproject.toml"
            )

    def test_apply_metadata_writes_all_and_validates_before_mutating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "versions.json").write_text(
                json.dumps(
                    {"schemaversion": "30.1", "releaseLog": {"30.1": "2026-09-16"}}
                ),
                encoding="utf-8",
            )
            (root / "software").mkdir()
            (root / "software/pyproject.toml").write_text(
                '[project]\nname = "schemaorg"\nversion = "30.1"\n',
                encoding="utf-8",
            )
            (root / "docs").mkdir()
            orig_versions = (root / "versions.json").read_text(encoding="utf-8")
            orig_pyproject = (root / "software/pyproject.toml").read_text(
                encoding="utf-8"
            )
            layout = InputLayout(root)

            # Broken releases.html must fail before mutating versions.json or pyproject.toml.
            (root / "docs/releases.html").write_text(
                "<table></table>\n", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                apply_metadata(layout, "30.2", "2026-11-20", "<tr><td>30.2</td></tr>")
            self.assertEqual(
                (root / "versions.json").read_text(encoding="utf-8"), orig_versions
            )
            self.assertEqual(
                (root / "software/pyproject.toml").read_text(encoding="utf-8"),
                orig_pyproject,
            )

            # Valid releases.html updates all three files together.
            (root / "docs/releases.html").write_text(
                '<table><tbody class="release-list">\n'
                "<tr><td>30.1</td></tr>\n</tbody></table>\n",
                encoding="utf-8",
            )
            apply_metadata(layout, "30.2", "2026-11-20", "<tr><td>30.2</td></tr>")
            self.assertEqual(layout.version().current().number(), "30.2")
            self.assertIn(
                'version = "30.2"\n',
                (root / "software/pyproject.toml").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "<tr><td>30.2</td></tr>",
                (root / "docs/releases.html").read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()
