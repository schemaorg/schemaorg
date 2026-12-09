from __future__ import annotations

import io
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import rdflib

from schemaorg.progress import NullProgressReporter
from schemaorg.sdo_uri import SDO, SdoUri
from schemaorg.tasks.turtle_tasks import (
    AnnotateTurtleTask,
    LintTurtleTask,
    MergeTurtleTask,
)
import scripts.reorg as reorg


class TestTurtleTasks(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)

    def test_lint_in_place_and_orders_classes_before_properties(self) -> None:
        src = self.root / "unordered.ttl"
        src.write_text(
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n\n"
            "schema:zeta a rdf:Property ;\n"
            '    rdfs:label "zeta" .\n\n'
            "schema:Alpha a rdfs:Class ;\n"
            '    rdfs:label "Alpha" .\n',
            encoding="utf-8",
        )
        written = LintTurtleTask(
            files=[src],
            output=None,
            progress=NullProgressReporter(),
        ).run()

        self.assertEqual(written, [src])
        text = src.read_text(encoding="utf-8")
        self.assertLess(text.index("schema:Alpha"), text.index("schema:zeta"))

    def test_lint_preserves_source_file_when_verification_fails(self) -> None:
        src = self.root / "keep.ttl"
        original = (
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Alpha a rdfs:Class ; rdfs:label "Alpha" .\n'
        )
        src.write_text(original, encoding="utf-8")

        with patch(
            "schemaorg.tasks.turtle_tasks._graphs_equal", return_value=False
        ):
            with self.assertRaises(ValueError):
                LintTurtleTask(
                    files=[src],
                    output=None,
                    progress=NullProgressReporter(),
                ).run()
        self.assertEqual(src.read_text(encoding="utf-8"), original)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_validation_guards_reject_empty_and_multi_file_output(self) -> None:
        a = self.root / "a.ttl"
        b = self.root / "b.ttl"
        a.write_text("", encoding="utf-8")
        b.write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            LintTurtleTask(
                files=[], output=None, progress=NullProgressReporter()
            )
        with self.assertRaises(ValueError):
            LintTurtleTask(
                files=[a, b],
                output=self.root / "out.ttl",
                progress=NullProgressReporter(),
            )
        with self.assertRaises(ValueError):
            MergeTurtleTask(
                files=[], output=a, progress=NullProgressReporter()
            )
        with self.assertRaises(ValueError):
            AnnotateTurtleTask(
                files=[a, b],
                output=self.root / "out.ttl",
                part_of="pending",
                progress=NullProgressReporter(),
            )

    def test_merge_combines_files_even_when_output_is_an_input(self) -> None:
        first = self.root / "first.ttl"
        second = self.root / "second.ttl"
        first.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Person a rdfs:Class ; rdfs:label "Person" .\n',
            encoding="utf-8",
        )
        second.write_text(
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:name a rdf:Property ; rdfs:label "name" .\n',
            encoding="utf-8",
        )
        result = MergeTurtleTask(
            files=[first, second],
            output=first,
            progress=NullProgressReporter(),
        ).run()

        self.assertEqual(result, first)
        parsed = rdflib.Graph().parse(first, format="turtle")
        self.assertIn((SDO.Person, rdflib.RDF.type, rdflib.RDFS.Class), parsed)
        self.assertIn((SDO.name, rdflib.RDF.type, rdflib.RDF.Property), parsed)

    def test_annotate_sets_replaces_and_clears_is_part_of(self) -> None:
        src = self.root / "terms.ttl"
        src.write_text(
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Widget a rdfs:Class ; rdfs:label "Widget" .\n'
            'schema:widgetCode a rdf:Property ; rdfs:label "widgetCode" .\n'
            'schema:JainDiet a schema:RestrictedDiet ; rdfs:label "JainDiet" .\n'
            '<https://example.org/foreign> a rdfs:Class ; rdfs:label "Foreign" .\n',
            encoding="utf-8",
        )

        AnnotateTurtleTask(
            files=[src],
            output=None,
            part_of="pending",
            progress=NullProgressReporter(),
        ).run()
        pending_uri = SdoUri.for_layer("pending").uri
        after_pending = rdflib.Graph().parse(src, format="turtle")
        self.assertIn((SDO.Widget, SDO.isPartOf, pending_uri), after_pending)
        self.assertIn(
            (SDO.widgetCode, SDO.isPartOf, pending_uri), after_pending
        )
        self.assertIn((SDO.JainDiet, SDO.isPartOf, pending_uri), after_pending)
        self.assertNotIn(
            (
                rdflib.URIRef("https://example.org/foreign"),
                SDO.isPartOf,
                pending_uri,
            ),
            after_pending,
        )

        AnnotateTurtleTask(
            files=[src],
            output=None,
            part_of="attic",
            progress=NullProgressReporter(),
        ).run()
        attic_uri = SdoUri.for_layer("attic").uri
        after_attic = rdflib.Graph().parse(src, format="turtle")
        self.assertIn((SDO.Widget, SDO.isPartOf, attic_uri), after_attic)
        self.assertIn((SDO.JainDiet, SDO.isPartOf, attic_uri), after_attic)
        self.assertNotIn((SDO.Widget, SDO.isPartOf, pending_uri), after_attic)

        AnnotateTurtleTask(
            files=[src],
            output=None,
            part_of="GA",
            progress=NullProgressReporter(),
        ).run()
        after_ga = rdflib.Graph().parse(src, format="turtle")
        self.assertEqual(list(after_ga.triples((None, SDO.isPartOf, None))), [])

        with self.assertRaises(ValueError):
            AnnotateTurtleTask(
                files=[src],
                output=None,
                part_of="bogus",
                progress=NullProgressReporter(),
            )

    def test_write_preserves_existing_mode_and_respects_umask_for_new_files(
        self,
    ) -> None:
        src = self.root / "mode.ttl"
        src.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "schema:Alpha a rdfs:Class .\n",
            encoding="utf-8",
        )
        src.chmod(0o644)

        LintTurtleTask(
            files=[src],
            output=None,
            progress=NullProgressReporter(),
        ).run()
        self.assertEqual(stat.S_IMODE(src.stat().st_mode), 0o644)

        baseline = self.root / "baseline.ttl"
        baseline.write_bytes(b"")
        expected_mode = stat.S_IMODE(baseline.stat().st_mode)

        merged_out = self.root / "merged.ttl"
        MergeTurtleTask(
            files=[src],
            output=merged_out,
            progress=NullProgressReporter(),
        ).run()
        self.assertEqual(stat.S_IMODE(merged_out.stat().st_mode), expected_mode)

        ro_dir = self.root / "ro"
        ro_dir.mkdir()
        ro_file = ro_dir / "existing.ttl"
        ro_file.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        ro_dir.chmod(0o555)
        self.addCleanup(ro_dir.chmod, 0o755)
        LintTurtleTask(
            files=[ro_file],
            output=None,
            progress=NullProgressReporter(),
        ).run()

    def test_lint_round_trips_graph_with_blank_nodes(self) -> None:
        src = self.root / "bnode.ttl"
        src.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Alpha a rdfs:Class ; rdfs:seeAlso [ rdfs:label "anon" ] .\n',
            encoding="utf-8",
        )

        LintTurtleTask(
            files=[src],
            output=None,
            progress=NullProgressReporter(),
        ).run()
        parsed = rdflib.Graph().parse(src, format="turtle")
        self.assertIn((SDO.Alpha, rdflib.RDF.type, rdflib.RDFS.Class), parsed)
        self.assertEqual(
            list(parsed.objects(None, rdflib.RDFS.label)),
            [rdflib.Literal("anon")],
        )

    def test_reorg_cli_dispatches_and_reports_errors(self) -> None:
        src = self.root / "cli.ttl"
        src.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "schema:Alpha a rdfs:Class .\n",
            encoding="utf-8",
        )
        out = self.root / "cli_out.ttl"

        reorg.main(["lint", "-o", str(out), str(src)])
        self.assertTrue(out.is_file())

        with patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as multi_ctx:
                reorg.main(["lint", "-o", str(out), str(src), str(out)])
        self.assertEqual(multi_ctx.exception.code, 2)

        with patch(
            "schemaorg.tasks.turtle_tasks._graphs_equal", return_value=False
        ):
            with self.assertLogs("scripts.reorg", level="ERROR"):
                with self.assertRaises(SystemExit) as err_ctx:
                    reorg.main(["lint", str(src)])
        self.assertEqual(err_ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
