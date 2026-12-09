from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest

from schemaorg import constants
from schemaorg.release.releases_html import (
    insert_release_row,
    validate_release_row,
)


class TestReleasesHtml(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
