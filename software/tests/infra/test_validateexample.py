"""Unit tests for ExampleValidator and the SHACL validation entrypoints."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch
import warnings

from pyshacl.errors import ShapeRecursionWarning  # type: ignore[import-untyped]
import rdflib

from schemaorg import constants
from schemaorg.layout import InputLayout, OutputLayout, Releases
from schemaorg.progress import LogProgressReporter, NullProgressReporter
from schemaorg.tasks.validate_examples import (
    ExampleResult,
    ExampleValidator,
    ShaclConfigError,
    ValidateExamplesTask,
)
from schemaorg.version import Version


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
        for payload in ("{ this is not json", '{"@context": 123}'):
            with self.subTest(payload=payload):
                result = self.validate("malformed", payload)
                self.assertIsNotNone(result.error)
                self.assertFalse(result.conforms)

    def testInternalValidatorErrorPropagates(self) -> None:
        with patch(
            "schemaorg.tasks.validate_examples.Validator.run",
            side_effect=RuntimeError("pyshacl boom"),
        ):
            with self.assertRaisesRegex(RuntimeError, "pyshacl boom"):
                self.validate("good", self.GOOD)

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
        shapes.parent.mkdir(parents=True, exist_ok=True)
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

    def testTaskValidatesExamplesAndReportsFailures(self) -> None:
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
                    progress=reporter,
                ).run()

        joined = "\n".join(captured.output)
        self.assertEqual(summary.total_count, 2)
        self.assertEqual(summary.targeted_count, 2)
        self.assertEqual(summary.error_count, 1)
        self.assertEqual(summary.failures[0].name, "eg-bad")
        self.assertIn("(2/2 examples)", joined)
        self.assertIn("eg-good", joined)
        self.assertIn("Validation failed for example eg-bad", joined)

    def testTaskReportsMalformedJsonAsFailureNotConfigError(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            summary = ValidateExamplesTask(
                releases=releases,
                version=version.next(),
                examples=(FakeExample("eg-broken", "{ not json"),),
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
                        releases, version.next(), (example,), NullProgressReporter()
                    ).run()
            with self.assertRaises(ShaclConfigError):
                ValidateExamplesTask(
                    releases, "99.9", (good,), NullProgressReporter()
                ).run()

    def testTaskRaisesConfigErrorWhenLocalContextMissingOrInvalid(self) -> None:
        good = FakeExample("eg-good", self.GOOD)
        for content in (None, "{ invalid json", "[]", json.dumps({"@context": {}})):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                releases, version = self._write_temp_releases(Path(tmp))
                ctx_file = releases.file(
                    version.next(), filename="schemaorgcontext.jsonld"
                )
                if content is None:
                    ctx_file.unlink()
                else:
                    ctx_file.write_text(content, encoding="utf-8")
                with self.assertRaises(ShaclConfigError):
                    ValidateExamplesTask(
                        releases, version.next(), (good,), NullProgressReporter()
                    ).run()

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

    def testMissingShaclFilesRaisesConfigErrorWithoutMkdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_layout = InputLayout(constants.PROJECT_ROOT)
            version_registry = input_layout.version()
            fresh_out = Path(tmp) / "fresh"
            empty_releases = Releases(OutputLayout(fresh_out), version_registry)
            with self.assertRaisesRegex(
                ShaclConfigError, "SHACL files not found"
            ):
                ValidateExamplesTask(
                    releases=empty_releases,
                    version=version_registry.next(),
                    examples=(FakeExample("k", self.GOOD),),
                    progress=NullProgressReporter(),
                ).run()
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
                    progress=NullProgressReporter(),
                ).run()

        self.assertEqual(summary.error_count, 0)
        user_warnings = [
            w for w in caught
            if issubclass(w.category, UserWarning)
            and str(w.message) == "other-warning"
        ]
        self.assertEqual(len(user_warnings), 1)

    def testInternalValidatorErrorIncludesExampleKeyNote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            releases, version = self._write_temp_releases(Path(tmp))
            boom_example = FakeExample(
                "eg-boom",
                '{"@context": "http://schema.org/", "@type": "Person", "name": "A"}',
            )
            with (
                patch(
                    "schemaorg.tasks.validate_examples.Validator.run",
                    side_effect=RuntimeError("pyshacl boom"),
                ),
                self.assertRaises(RuntimeError) as ctx,
            ):
                ValidateExamplesTask(
                    releases=releases,
                    version=version.next(),
                    examples=(boom_example,),
                    progress=NullProgressReporter(),
                ).run()
        self.assertIn("While validating example eg-boom", ctx.exception.__notes__)


if __name__ == "__main__":
    unittest.main()
