"""Checks on the shipped schema.org example corpus (count, JSON-LD syntax, HTTPS)."""

from __future__ import annotations

import json
import logging
import unittest

from schemaorg.testing import load_examples
from schemaorg import constants
from schemaorg.layout import Domain, InputLayout
import SchemaExamples.schemaexamples as schemaexamples

log = logging.getLogger(__name__)


class SchemaExampleCorpusTests(unittest.TestCase):
    # Source example files only. Release archives under data/releases/ are
    # deliberately excluded: they are frozen historical artefacts and the
    # older ones legitimately predate the https migration.
    EXAMPLE_GLOBS: tuple[str, ...] = ("*example*.txt", "ext/*/*example*.txt")
    HTTP_SCHEMA_ORG: str = "http://schema.org"
    examples: schemaexamples.SchemaExamples

    @classmethod
    def setUpClass(cls) -> None:
        cls.examples = load_examples()

    def test_ExtractedPlausibleNumberOfExamples(self) -> None:
        example_count = len(self.examples)
        log.info("Extracted %d examples.", example_count)
        example_range = range(200, 600)
        self.assertIn(
            example_count,
            example_range,
            msg=f"Expected extraction of {example_range} examples, found {example_count}",
        )

    def testAllExamples(self) -> None:
        for example in self.examples.allExamples():
            source_filename = example.getMeta("file")
            with self.subTest(key=example.getKey(), file=source_filename):
                if not example.hasJsonld():
                    continue
                json_source = example.getJsonldRaw()
                try:
                    json.loads(json_source)
                except json.decoder.JSONDecodeError as json_error:
                    lines = json_error.doc.split("\n")
                    snippet = (
                        lines[json_error.lineno - 1]
                        + "\n"
                        + "^".rjust(json_error.colno)
                    )
                    if json_error.lineno > 2:
                        for i in range(2, min(json_error.lineno, 5)):
                            snippet = lines[json_error.lineno - i] + "\n" + snippet
                    lineno = json_error.lineno + (example.jsonld_offset or 0)
                    self.fail(
                        f"JSON parsing error: '{json_error.msg}' in file "
                        f"{source_filename}:{lineno}:{json_error.colno} \n{snippet}"
                    )
                except Exception as exception:
                    self.fail(
                        f"Could not parse JSON '{json_source}' error: "
                        f"{exception} file: {source_filename}"
                    )

    def testNoHttpExamples(self) -> None:
        """Examples must use https://schema.org, never http://schema.org."""
        layout = InputLayout(constants.PROJECT_ROOT)
        files = layout.files(Domain.DATA, self.EXAMPLE_GLOBS)

        self.assertTrue(
            files,
            f"No example files matched {self.EXAMPLE_GLOBS} under "
            f"{layout.dir(Domain.DATA)}",
        )

        offenders: list[str] = []
        for path in files:
            lines = path.read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines, start=1):
                if self.HTTP_SCHEMA_ORG in line:
                    offenders.append(
                        f"  {layout.relative_file(path)}:{number}: {line.strip()}"
                    )

        if offenders:
            joined = "\n".join(offenders)
            self.fail(
                f"{len(offenders)} line(s) in the example files reference "
                f"'{self.HTTP_SCHEMA_ORG}'. Replace them with "
                f"'https://schema.org' and rerun:\n{joined}"
            )


if __name__ == "__main__":
    unittest.main()
