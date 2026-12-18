from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from schemaorg.examples import Example, SchemaExampleParser, SchemaExamples
from schemaorg.layout import InputLayout

THING_EXAMPLE = """TYPES: #eg-0999 Thing

PRE-MARKUP:
<p>This is a thing</p>

MICRODATA:
<p itemscope itemtype="https://schema.org/Thing">This is a thing</p>

RDFA:
<p vocab="https://schema.org/" typeof="Thing">This is a thing</p>

JSON:

{"@context": "https://schema.org/", "@type": "Thing", }

"""


class TestSchemaExampleParser(unittest.TestCase):
    def test_empty_example(self) -> None:
        self.assertEqual(list(SchemaExampleParser("")), [])

    def test_example_without_identifier_is_rejected(self) -> None:
        text = THING_EXAMPLE.replace("#eg-0999 ", "")
        with self.assertRaisesRegex(
            ValueError, "Example 1 in file .* has no identifier"
        ):
            list(SchemaExampleParser(text, source="examples.txt"))

    def test_duplicate_identifier_is_rejected_including_normalized_id(self) -> None:
        for second in (THING_EXAMPLE, THING_EXAMPLE.replace("#eg-0999", "#eg-999")):
            with self.assertRaisesRegex(
                ValueError,
                "Example 2 in file .* has duplicate identifier: 'eg-0999'",
            ):
                list(SchemaExampleParser(f"{THING_EXAMPLE}\n{second}", source="examples.txt"))

    def test_single_example_and_from_file_iterator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "examples.txt"
            path.write_text(THING_EXAMPLE, encoding="utf-8")
            parser = SchemaExampleParser.from_file(path)
            first = next(parser)
            with self.assertRaises(StopIteration):
                next(parser)
        self.assertEqual(first.getIdNum(), 999)
        self.assertEqual(first.file, str(path))
        self.assertCountEqual(first.terms, ["Thing"])
        self.assertEqual(first.getHtml().strip(), "<p>This is a thing</p>", first.serialize())
        self.assertEqual(
            first.getMicrodata().strip(),
            '<p itemscope itemtype="https://schema.org/Thing">This is a thing</p>',
            first.serialize(),
        )
        self.assertEqual(
            first.getRdfa().strip(),
            '<p vocab="https://schema.org/" typeof="Thing">This is a thing</p>',
            first.serialize(),
        )
        self.assertEqual(
            first.getJsonld().strip(),
            '{"@context": "https://schema.org/", "@type": "Thing", }',
            first.serialize(),
        )

    def test_two_examples(self) -> None:
        example = Example(
            terms=["Offer"],
            original_html="<b>Offer</b>",
            microdata="",
            rdfa="",
            jsonld="",
            keyvalue="eg-777",
            file="/bogus",
            filepos=-1,
        )
        result = list(SchemaExampleParser(f"{THING_EXAMPLE}\n{example.serialize()}"))
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].getIdNum(), 999)
        self.assertCountEqual(result[0].terms, ["Thing"])
        self.assertEqual(result[1].getIdNum(), 777)
        self.assertCountEqual(result[1].terms, ["Offer"])

    def test_boilerplate_does_not_poison_ids_and_jsonld_offset_scoped_to_json(self) -> None:
        text = (
            "TYPES: #eg-0001 FakeEntryNeeded\n"
            "PRE-MARKUP:\n<script type=\"application/ld+json\">{}</script>\n\n"
            "TYPES: #eg-0001 Thing\n"
            "PRE-MARKUP:\n<script type=\"application/ld+json\">ignored</script>\n"
            "JSON:\n<script  type=\"application/ld+json\" >\n{\"@type\": \"Thing\"}\n</script>\n"
        )
        result = list(SchemaExampleParser(text))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].keyvalue, "eg-0001")
        self.assertEqual(result[0].jsonld_offset, 9)

    def test_serialize(self) -> None:
        example = Example(
            terms=["Thing"],
            original_html="<b>Thing</b>",
            microdata="<b>Thing</b>",
            rdfa="",
            jsonld="<script>{}</script>",
            keyvalue="eg-999",
            file="/bogus",
            filepos=-1,
        )
        self.assertEqual(
            example.serialize(),
            """TYPES: #eg-0999 Thing

PRE-MARKUP:
<b>Thing</b>
MICRODATA:
<b>Thing</b>
RDFA:

JSON:
<script>{}</script>""",
        )

    def test_authored_ids_are_kept_as_is(self) -> None:
        text = "\n".join(
            [
                THING_EXAMPLE.replace("#eg-0999", "#eg-3617a"),
                THING_EXAMPLE.replace("#eg-0999", "#3548"),
                THING_EXAMPLE.replace("#eg-0999", "#eg-464"),
            ]
        )
        result = list(SchemaExampleParser(text))
        self.assertEqual(
            [ex.keyvalue for ex in result], ["eg-3617a", "3548", "eg-0464"]
        )
        self.assertEqual([ex.getIdNum() for ex in result], [-1, -1, 464])
        self.assertEqual([ex.filepos for ex in result], [1, 2, 3])
        self.assertIn("TYPES: #eg-3617a Thing", result[0].serialize())

    def test_example_requires_identifier(self) -> None:
        with self.assertRaises(ValueError):
            Example(
                terms=["Thing"],
                original_html="",
                microdata="",
                rdfa="",
                jsonld="",
                keyvalue="",
                file="/bogus",
                filepos=1,
            )


class TestSchemaExamples(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)

    def _write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_empty(self) -> None:
        examples = SchemaExamples.from_files([])
        self.assertEqual(len(examples), 0)
        self.assertEqual(list(examples.allExamples()), [])
        self.assertEqual(examples.examplesForTerm("Thing"), [])

    def test_from_files_indexes_by_term_and_sorts(self) -> None:
        f_b = self._write(
            "b-examples.txt",
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0020 Thing, Offer")
            + "\n"
            + THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0005 Thing"),
        )
        f_a = self._write(
            "a-examples.txt",
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0010 Offer"),
        )
        examples = SchemaExamples.from_files([f_b, f_a])

        self.assertEqual(len(examples), 3)
        self.assertEqual(
            [ex.keyvalue for ex in examples.examplesForTerm("Thing")],
            ["eg-0005", "eg-0020"],
        )
        self.assertEqual(
            [ex.keyvalue for ex in examples.examplesForTerm("Offer")],
            ["eg-0010", "eg-0020"],
        )
        self.assertEqual(
            [ex.keyvalue for ex in examples.allExamples()],
            ["eg-0020", "eg-0005", "eg-0010"],
        )

    def test_duplicate_identifier_across_files_is_rejected(self) -> None:
        first = self._write("first-examples.txt", THING_EXAMPLE)
        second = self._write("second-examples.txt", THING_EXAMPLE)
        with self.assertRaisesRegex(
            ValueError,
            r"Duplicate example identifier 'eg-0999' in .*second-examples\.txt, "
            r"already defined in .*first-examples\.txt",
        ):
            SchemaExamples.from_files([first, second])

    def test_instances_are_independent(self) -> None:
        first = self._write(
            "first-examples.txt",
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0001 Thing"),
        )
        second = self._write(
            "second-examples.txt",
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0002 Offer"),
        )
        ex_first = SchemaExamples.from_files([first])
        ex_second = SchemaExamples.from_files([second])

        self.assertEqual(
            [e.keyvalue for e in ex_first.examplesForTerm("Thing")], ["eg-0001"]
        )
        self.assertEqual(ex_first.examplesForTerm("Offer"), [])
        self.assertEqual(
            [e.keyvalue for e in ex_second.examplesForTerm("Offer")], ["eg-0002"]
        )
        self.assertEqual(ex_second.examplesForTerm("Thing"), [])

    def test_from_layout_normalizes_relative_file_meta(self) -> None:
        core = self.root / "data" / "examples.txt"
        ext = self.root / "data" / "ext" / "pending" / "issue-10-examples.txt"
        ext.parent.mkdir(parents=True)
        core.write_text(
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0001 Thing"),
            encoding="utf-8",
        )
        ext.write_text(
            THING_EXAMPLE.replace("#eg-0999 Thing", "#eg-0010 Offer"),
            encoding="utf-8",
        )
        loaded = SchemaExamples.from_layout(
            InputLayout(self.root)
        )
        self.assertEqual(
            [e.keyvalue for e in loaded.allExamples()],
            ["eg-0001", "eg-0010"],
        )
        self.assertEqual(
            loaded.examplesForTerm("Thing")[0].file,
            "data/examples.txt",
        )
        self.assertEqual(
            loaded.examplesForTerm("Offer")[0].file,
            "data/ext/pending/issue-10-examples.txt",
        )


if __name__ == "__main__":
    unittest.main()
