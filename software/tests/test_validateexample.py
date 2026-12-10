"""Tests for example validation: the validator, and the shapes it runs on.

ValidateExampleTests drives ExampleValidator on a toy shapes graph, so it
needs no build. Payloads cover the four outcomes: valid, invalid,
untargeted, and unparseable.

ShaclGateLivenessTests feeds the committed data/releases/<version>/ shapes
a payload they are required to reject. Without it, shapes carrying no
constraints or targeting the wrong namespace still exit 0. Both have
happened here.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import tempfile
import textwrap
import unittest
import warnings

from pyshacl.errors import ShapeRecursionWarning  # type: ignore[import-untyped]
import rdflib
from rdflib.namespace import SH

from schemaorg import constants
from schemaorg.layout import InputLayout, OutputLayout, Releases
from schemaorg.progress import LogProgressReporter, NullProgressReporter
from schemaorg.tasks.validate_examples import (
    ExampleResult,
    ExampleValidator,
    ShaclConfigError,
    ValidateExamplesTask,
    load_local_context,
)
from schemaorg.version import Version
import scripts.validate_examples_shacl as validator


class FakeExample:
    """Stand-in for a SchemaExamples example. validate() needs these two."""

    def __init__(self, key: str, jsonld: str):
        self._key = key
        self._jsonld = jsonld

    def getKey(self) -> str:
        return self._key

    def getJsonldRaw(self) -> str:
        return self._jsonld


class ValidateExampleTests(unittest.TestCase):
    shapes: rdflib.Graph
    ontology: rdflib.Graph
    engine: ExampleValidator
    LOCAL_CONTEXT: dict[str, str] = {"@vocab": "http://schema.org/"}
    GOOD = '{"@context":"http://schema.org/","@type":"Person","name":"Jane"}'
    BAD = (
        '{"@context":"http://schema.org/","@type":"Person",'
        '"name":{"@type":"Person","name":"not a string"}}'
    )

    @classmethod
    def setUpClass(cls) -> None:
        shapes_turtle = textwrap.dedent("""\
            @prefix sh:     <http://www.w3.org/ns/shacl#> .
            @prefix schema: <http://schema.org/> .
            @prefix xsd:    <http://www.w3.org/2001/XMLSchema#> .
            @prefix ex:     <http://example.org/> .

            ex:PersonShape a sh:NodeShape ;
                sh:targetClass schema:Person ;
                sh:property [ sh:path schema:name ; sh:datatype xsd:string ] .
            """)
        cls.shapes = rdflib.Graph()
        cls.shapes.parse(data=shapes_turtle, format="turtle")
        cls.ontology = rdflib.Graph()
        cls.engine = ExampleValidator(
            shacl_graph=cls.shapes,
            ont_graph=cls.ontology,
            local_context=cls.LOCAL_CONTEXT,
        )

    def validate(self, name: str, jsonld: str) -> ExampleResult:
        return self.engine.validate(FakeExample(name, jsonld))

    def testResultCarriesItsExample(self) -> None:
        example = FakeExample("some-key", self.GOOD)

        result = self.engine.validate(example)
        self.assertIs(result.example, example)
        self.assertEqual(result.name, "some-key")

    def testTargetClassesAreIndexed(self) -> None:
        self.assertEqual(
            self.engine.target_classes, frozenset({"http://schema.org/Person"})
        )

    def testShapesWithoutTargetsCannotBuildAValidator(self) -> None:
        with self.assertRaises(ValueError):
            ExampleValidator(
                shacl_graph=rdflib.Graph(), ont_graph=rdflib.Graph()
            )

    def testValidExampleConforms(self) -> None:
        result = self.validate("good", self.GOOD)
        self.assertTrue(result.targeted)
        self.assertTrue(result.conforms)
        self.assertIsNone(result.error)
        self.assertIsNone(result.report, "clean examples carry no report")

    def testInvalidExampleIsRejectedWithAReport(self) -> None:
        result = self.validate("bad", self.BAD)
        self.assertTrue(result.targeted)
        self.assertFalse(result.conforms)
        self.assertIsNone(result.error, "a violation is not an error")
        self.assertTrue(result.report, "a failure must explain itself")

    def testUntargetedExampleConformsButIsNotTargeted(self) -> None:
        recipe = '{"@context":"http://schema.org/","@type":"Recipe","name":"Soup"}'

        result = self.validate("untargeted", recipe)
        self.assertFalse(result.targeted, "no shape targets Recipe")
        self.assertTrue(result.conforms, "vacuously true, not inspected")

    def testMalformedInputIsReportedNotRaised(self) -> None:
        result = self.validate("malformed", "{ this is not json")
        self.assertIsNotNone(result.error)
        self.assertFalse(result.conforms)

    def testNameIsCarriedThrough(self) -> None:
        self.assertEqual(self.validate("some-key", self.GOOD).name, "some-key")

    def testRepeatedValidationDoesNotGrowTheGraphs(self) -> None:
        """Shared graphs must converge, not accumulate.

        pyshacl injects two RDFS axioms into the shapes graph on first use.
        Idempotent, so reuse is safe, but it is a real write.
        """
        self.validate("warmup", self.GOOD)
        shapes_before = len(self.shapes)
        ontology_before = len(self.ontology)

        for name, payload in (
            ("good", self.GOOD),
            ("bad", self.BAD),
            ("good2", self.GOOD),
        ):
            self.validate(name, payload)

        self.assertEqual(len(self.shapes), shapes_before)
        self.assertEqual(len(self.ontology), ontology_before)

    def _write_temp_releases(self, root: Path) -> tuple[Releases, Version]:
        versions_path = root / "versions.json"
        versions_path.write_text(
            json.dumps({
                "schemaversion": "30.1",
                "releaseLog": {"30.1": "2026-09-16"},
            }),
            encoding="utf-8",
        )
        version = InputLayout(root).version()
        releases = Releases(OutputLayout(root / "out"), version)
        shapes = releases.file(
            version.next(), protocol="", scope="shapes", extension=".shacl"
        )
        shapes.write_text(self.shapes.serialize(format="turtle"), encoding="utf-8")
        releases.file(
            version.next(), protocol="", scope="subclasses", extension=".shacl"
        ).write_text("", encoding="utf-8")
        releases.file(
            version.next(), filename="schemaorgcontext.jsonld"
        ).write_text(
            json.dumps({"@context": self.LOCAL_CONTEXT}), encoding="utf-8"
        )
        return releases, version

    def testTaskValidatesExamplesAndSourceOutputOnlyLogsFailures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            logger = logging.getLogger("test.validate_task")
            reporter = LogProgressReporter(logger=logger, log_steps=True)
            with self.assertLogs(logger, level=logging.INFO) as captured:
                summary = ValidateExamplesTask(
                    releases=releases,
                    version=version.next(),
                    examples=(
                        FakeExample("eg-good", self.GOOD),
                        FakeExample("eg-bad", self.BAD),
                    ),
                    source_output=True,
                    progress=reporter,
                ).run()

        joined = "\n".join(captured.output)
        self.assertEqual(summary.total_count, 2)
        self.assertEqual(summary.targeted_count, 2)
        self.assertEqual(summary.error_count, 1)
        self.assertEqual(summary.failures[0].name, "eg-bad")
        self.assertIn("(2/2 examples)", joined)
        self.assertIn("eg-good", joined)
        self.assertNotIn("Jane", joined)
        self.assertIn("not a string", joined)

    def testTaskReportsMalformedJsonAsFailureNotConfigError(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            summary = ValidateExamplesTask(
                releases=releases,
                version=version.next(),
                examples=(FakeExample("eg-broken", "{ not json"),),
                source_output=False,
                progress=NullProgressReporter(),
            ).run()
        self.assertEqual(summary.error_count, 1)
        self.assertEqual(summary.targeted_count, 0)
        self.assertIsNotNone(summary.failures[0].error)

        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            with self.assertRaises(ShaclConfigError):
                ValidateExamplesTask(
                    releases=releases,
                    version=version.next(),
                    examples=(),
                    source_output=False,
                    progress=NullProgressReporter(),
                ).run()

    def testTaskRaisesConfigErrorForDeadOrCorruptGateAndBadVersion(self) -> None:
        recipe = '{"@context":"http://schema.org/","@type":"Recipe","name":"Soup"}'
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            shapes = releases.file(
                version.next(), protocol="", scope="shapes", extension=".shacl"
            )
            good = FakeExample("eg-good", self.GOOD)
            for example, shapes_text in (
                (FakeExample("eg-untargeted", recipe), None),
                (good, ""),
                (good, "NOT VALID TURTLE {{{"),
            ):
                if shapes_text is not None:
                    shapes.write_text(shapes_text, encoding="utf-8")
                with self.assertRaises(ShaclConfigError):
                    ValidateExamplesTask(
                        releases, version.next(), (example,), False, NullProgressReporter()
                    ).run()
            with (
                self.assertLogs(validator.log, level="ERROR"),
                self.assertRaises(SystemExit) as cm,
            ):
                validator.validate_examples(
                    [good], True, False, releases=releases, version="99.9"
                )
            self.assertEqual(cm.exception.code, os.EX_CONFIG)

    def testAnonymousPropertyShapesKeepShapeFilteringActive(self) -> None:
        self.assertFalse(self.engine._has_targeted_bnode_shapes)

    def testBnodeShapeValidatesWithoutCrashing(self) -> None:
        bnode_shapes = rdflib.Graph()
        bnode_shapes.parse(
            data=textwrap.dedent("""\
                @prefix sh: <http://www.w3.org/ns/shacl#> .
                @prefix schema: <http://schema.org/> .
                @prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
                [ a sh:NodeShape ;
                  sh:targetClass schema:Person ;
                  sh:property [ sh:path schema:name ; sh:datatype xsd:string ] ] .
            """),
            format="turtle",
        )
        engine = ExampleValidator(
            shacl_graph=bnode_shapes,
            ont_graph=rdflib.Graph(),
            local_context=self.LOCAL_CONTEXT,
        )
        self.assertTrue(engine._has_targeted_bnode_shapes)
        good_res = engine.validate(FakeExample("g", self.GOOD))
        bad_res = engine.validate(FakeExample("b", self.BAD))
        self.assertIsNone(good_res.error)
        self.assertTrue(good_res.conforms)
        self.assertIsNone(bad_res.error)
        self.assertFalse(bad_res.conforms)

    def testSubclassTargetedWithoutMutatingOntGraph(self) -> None:
        ont = rdflib.Graph()
        ont.parse(
            data=textwrap.dedent("""\
                @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
                @prefix schema: <http://schema.org/> .
                schema:Patient rdfs:subClassOf schema:Person .
            """),
            format="turtle",
        )
        triples_before = set(ont)
        engine = ExampleValidator(
            shacl_graph=self.shapes,
            ont_graph=ont,
            local_context=self.LOCAL_CONTEXT,
        )
        self.assertEqual(set(ont), triples_before)

        bad_sub = (
            '{"@context":"http://schema.org/","@type":"Patient",'
            '"name":{"@type":"Person","name":"not a string"}}'
        )
        res = engine.validate(FakeExample("sub-bad", bad_sub))
        self.assertTrue(res.targeted)
        self.assertFalse(res.conforms)
        self.assertIsNone(res.error)

    def testNamedGraphNodesAndSubclassesAreValidated(self) -> None:
        ont = rdflib.Graph()
        ont.parse(
            data=textwrap.dedent("""\
                @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
                @prefix schema: <http://schema.org/> .
                schema:Patient rdfs:subClassOf schema:Person .
            """),
            format="turtle",
        )
        engine = ExampleValidator(
            shacl_graph=self.shapes,
            ont_graph=ont,
            local_context=self.LOCAL_CONTEXT,
        )
        good_named = (
            '{"@context":"http://schema.org/","@id":"http://example.org/g1",'
            '"@graph":[{"@type":"Person","name":"Jane"}]}'
        )
        bad_named = (
            '{"@context":"http://schema.org/","@id":"http://example.org/g1",'
            '"@graph":[{"@type":"Person",'
            '"name":{"@type":"Person","name":"not a string"}}]}'
        )
        bad_named_sub = (
            '{"@context":"http://schema.org/","@id":"http://example.org/g1",'
            '"@graph":[{"@type":"Patient",'
            '"name":{"@type":"Person","name":"not a string"}}]}'
        )

        good_res = engine.validate(FakeExample("named-good", good_named))
        self.assertTrue(good_res.targeted)
        self.assertTrue(good_res.conforms)
        self.assertIsNone(good_res.error)

        for key, payload in (
            ("named-bad", bad_named),
            ("named-sub-bad", bad_named_sub),
        ):
            res = engine.validate(FakeExample(key, payload))
            self.assertTrue(res.targeted, key)
            self.assertFalse(res.conforms, key)
            self.assertIsNone(res.error, key)
            self.assertTrue(res.report, key)

    def testEmptyExamplesExitsConfigError(self) -> None:
        with (
            self.assertLogs(validator.log, level="ERROR") as logs,
            self.assertRaises(SystemExit) as cm,
        ):
            validator.validate_examples([], invalid_only=True, source_output=False)
        self.assertEqual(cm.exception.code, os.EX_CONFIG)
        self.assertIn("No JSON-LD examples found", "\n".join(logs.output))

    def testMissingShaclFilesExitsConfigErrorWithoutMkdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_layout = InputLayout(constants.PROJECT_ROOT)
            fresh_out = Path(tmp) / "fresh"
            empty_releases = Releases(
                OutputLayout(fresh_out), input_layout.version()
            )
            with (
                self.assertLogs(validator.log, level="ERROR") as logs,
                self.assertRaises(SystemExit) as cm,
            ):
                validator.validate_examples(
                    [FakeExample("k", self.GOOD)],
                    invalid_only=True,
                    source_output=False,
                    releases=empty_releases,
                )
            self.assertEqual(cm.exception.code, os.EX_CONFIG)
            self.assertIn("SHACL files not found", "\n".join(logs.output))
            self.assertFalse(fresh_out.exists())

    def testLogsShortWarningForShapeRecursionCycles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            shapes = releases.file(
                version.next(), protocol="", scope="shapes", extension=".shacl"
            )
            shapes.write_text(
                textwrap.dedent("""\
                    @prefix sh: <http://www.w3.org/ns/shacl#> .
                    @prefix schema: <http://schema.org/> .
                    @prefix ex: <http://example.org/> .
                    ex:ValidSchemaPerson a sh:NodeShape ;
                        sh:targetClass schema:Person ;
                        sh:property [ sh:path schema:knows ; sh:node ex:ValidSchemaPerson ] .
                """),
                encoding="utf-8",
            )
            cyclic = FakeExample(
                "eg-cycle",
                '{"@context": "http://schema.org/", "@id": "http://example.org/a", '
                '"@type": "Person", "knows": {"@id": "http://example.org/a"}}',
            )
            logger = logging.getLogger("test.validate_cycle")
            reporter = LogProgressReporter(logger=logger, log_steps=False)
            with (
                warnings.catch_warnings(record=True) as caught,
                self.assertLogs(logger, level=logging.WARNING) as captured,
            ):
                warnings.simplefilter("always")
                summary = ValidateExamplesTask(
                    releases=releases,
                    version=version.next(),
                    examples=(cyclic,),
                    source_output=False,
                    progress=reporter,
                ).run()

        self.assertEqual(summary.error_count, 0)
        recursion_warnings = [
            w for w in caught if issubclass(w.category, ShapeRecursionWarning)
        ]
        self.assertEqual(recursion_warnings, [])
        self.assertTrue(
            any(
                "SHACL cycle in eg-cycle: Person -> Person" in line
                and "\n" not in line
                for line in captured.output
            ),
            captured.output,
        )

    def testNonRecursionWarningsPassThroughWithDedupIntact(self) -> None:
        class _WarningExample(FakeExample):
            def getJsonldRaw(self) -> str:
                warnings.warn("other-warning", UserWarning, stacklevel=1)
                return super().getJsonldRaw()

        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            examples = (
                _WarningExample(
                    "eg-w1",
                    '{"@context": "http://schema.org/", "@type": "Person", "name": "A"}',
                ),
                _WarningExample(
                    "eg-w2",
                    '{"@context": "http://schema.org/", "@type": "Person", "name": "B"}',
                ),
            )
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("default", UserWarning)
                summary = ValidateExamplesTask(
                    releases=releases,
                    version=version.next(),
                    examples=examples,
                    source_output=False,
                    progress=NullProgressReporter(),
                ).run()

        self.assertEqual(summary.error_count, 0)
        user_warnings = [
            w for w in caught
            if issubclass(w.category, UserWarning)
            and str(w.message) == "other-warning"
        ]
        self.assertEqual(len(user_warnings), 1)


class ShaclGateLivenessTests(unittest.TestCase):
    """The shipped shapes must be able to reject something.

    Drives the real ExampleValidator: a canary validated under different
    settings than production proves nothing about production.
    """

    SHAPES_FILENAME = "schemaorg-shapes.shacl"
    SUBCLASSES_FILENAME = "schemaorg-subclasses.shacl"
    result: ExampleResult | None
    shapes: rdflib.Graph
    engine: ExampleValidator

    @classmethod
    def _releases(cls) -> Releases:
        return Releases(InputLayout(constants.PROJECT_ROOT))

    @classmethod
    def setUpClass(cls) -> None:
        releases = cls._releases()
        shapes = cls._load(releases, cls.SHAPES_FILENAME)
        ontology = cls._load(releases, cls.SUBCLASSES_FILENAME)

        cls.result = None
        if shapes is None or ontology is None:
            return

        cls.shapes = shapes
        cls.engine = ExampleValidator(
            shacl_graph=shapes,
            ont_graph=ontology,
            local_context=load_local_context(releases),
        )
        cls.result = cls.engine.validate(
            FakeExample("canary", cls.canary_payload())
        )

    @classmethod
    def _load(cls, releases: Releases, filename: str) -> rdflib.Graph | None:
        path = releases.file(filename=filename)
        if not path.is_file():
            return None
        graph = rdflib.Graph(store="SimpleMemory")
        graph.parse(source=path, format="turtle")
        return graph

    @staticmethod
    def canary_payload() -> str:
        """A payload the shapes are required to reject.

        schema:name ranges over Text, so a nested Person is a type error.
        https context, as the real examples write it: namespace drift shows
        up here as "the canary conformed".
        """
        return textwrap.dedent("""\
            {
              "@context": "https://schema.org",
              "@type": "Person",
              "name": { "@type": "Person", "name": "a Person is not a name" }
            }
            """)

    def setUp(self) -> None:
        if self.result is None:
            self.skipTest("release shapes not built")

    def testCanaryParses(self) -> None:
        """Usually fails when the schema.org context cannot be fetched."""
        assert self.result is not None
        self.assertIsNone(self.result.error)

    def testCanaryIsTargetedByTheShapes(self) -> None:
        assert self.result is not None
        targets = {str(t) for t in self.shapes.objects(None, SH.targetClass)}

        self.assertTrue(
            self.result.targeted,
            "no canary type matches any sh:targetClass, so nothing would be "
            "inspected. Signature of a namespace mismatch.\n"
            f"  sample targets: {sorted(targets)[:3]}",
        )

    def testCanaryIsRejected(self) -> None:
        assert self.result is not None
        self.assertFalse(
            self.result.conforms,
            "the canary is deliberately invalid (a Person used as a "
            "schema:name) yet it conformed. The shapes constrain nothing.",
        )

    def testReleaseShapesKeepShapeFilteringActive(self) -> None:
        self.assertFalse(self.engine._has_targeted_bnode_shapes)


if __name__ == "__main__":
    unittest.main()
