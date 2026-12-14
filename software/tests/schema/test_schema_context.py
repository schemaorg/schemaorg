"""Guards the generated JSON-LD context and SHACL shapes agreement and liveness.

Background
----------
schema.org is https-canonical, but its published JSON-LD context maps every
term into the **http** namespace:

    "@context": { "@vocab": "http://schema.org/", ... }

So an example written as `"@context": "https://schema.org"` expands into
http triples, and the generated SHACL shapes -- which target http class
IRIs -- match them. The whole example-validation gate rests on that
coincidence.

If the context ever starts expanding terms into https while the shapes keep
targeting http, nothing errors. The shapes simply select zero focus nodes,
every example trivially conforms, and the validator prints "All examples
validated successfully" having inspected precisely nothing. A green build,
a useless gate, and no way to tell from the output.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
import textwrap
from typing import Any
import unittest

import rdflib
from rdflib.namespace import SH

from schemaorg import constants
from schemaorg.layout import InputLayout, Releases
from schemaorg.tasks.validate_examples import (
    ExampleResult,
    ExampleValidator,
    load_local_context,
)

_CONTEXT_FILENAME = "schemaorgcontext.jsonld"
_SHAPES_FILENAME = "schemaorg-shapes.shacl"
_SUBCLASSES_FILENAME = "schemaorg-subclasses.shacl"
_TARGET_PREDS = (
    SH.targetClass,
    SH.targetNode,
    SH.targetSubjectsOf,
    SH.targetObjectsOf,
    SH.target,
)


def _releases() -> Releases:
    return Releases(InputLayout(constants.PROJECT_ROOT))


def _release_file(filename: str) -> Path:
    return _releases().file(filename=filename)


@functools.cache
def _load_turtle(filename: str) -> rdflib.Graph | None:
    path = _release_file(filename)
    if not path.is_file():
        return None
    graph = rdflib.Graph(store="SimpleMemory")
    graph.parse(source=path, format="turtle")
    return graph


class _CanaryExample:
    def __init__(self, key: str, jsonld: str) -> None:
        self._key = key
        self._jsonld = jsonld

    def getKey(self) -> str:
        return self._key

    def getJsonldRaw(self) -> str:
        return self._jsonld


class ContextShapesNamespaceTests(unittest.TestCase):
    """The generated context and the generated shapes must agree."""

    EXPECTED_VOCAB = "http://schema.org/"

    def _load_vocab(self) -> tuple[str | None, Path]:
        path = _release_file(_CONTEXT_FILENAME)
        if not path.is_file():
            self.skipTest(f"{path} not built")
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("@context", document, f"{path} has no @context")
        return document["@context"].get("@vocab"), path

    def testContextVocabIsHttp(self) -> None:
        """The generated context must expand terms into the http namespace."""
        vocab, path = self._load_vocab()
        self.assertEqual(
            vocab,
            self.EXPECTED_VOCAB,
            f"{path} declares @vocab {vocab!r}, expected "
            f"{self.EXPECTED_VOCAB!r}. The generated SHACL shapes target the "
            "http namespace, so changing this makes every shape match zero "
            "focus nodes and the example validation silently pass without "
            "checking anything.",
        )

    def testShapesTargetTheSameNamespaceAsTheContext(self) -> None:
        """schema.org shapes must target the namespace the context expands to."""
        vocab, _ = self._load_vocab()
        assert vocab is not None

        graph = _load_turtle(_SHAPES_FILENAME)
        if graph is None:
            self.skipTest(f"{_release_file(_SHAPES_FILENAME)} not built")

        shapes_path = _release_file(_SHAPES_FILENAME)
        targets = {str(t) for t in graph.objects(None, SH.targetClass)}
        self.assertTrue(
            targets,
            f"{shapes_path} declares no sh:targetClass at all, so it can "
            "never select a focus node.",
        )

        if vocab.startswith("http://"):
            twin = f"https://{vocab.removeprefix('http://')}"
        else:
            twin = f"http://{vocab.removeprefix('https://')}"

        agreeing = sorted(t for t in targets if t.startswith(vocab))
        conflicting = sorted(t for t in targets if t.startswith(twin))

        self.assertFalse(
            conflicting,
            f"{len(conflicting)} sh:targetClass IRIs are in {twin!r} while "
            f"the context expands terms into {vocab!r}. Examples resolve "
            "through the context, so these shapes can never match a focus "
            "node and the validation silently inspects nothing.\n"
            "  sample: " + ", ".join(conflicting[:5]),
        )

        self.assertGreater(
            len(agreeing),
            len(targets) // 2,
            f"only {len(agreeing)} of {len(targets)} sh:targetClass IRIs are "
            f"in the context namespace {vocab!r}. The shapes and the "
            "examples have drifted apart; most of the corpus is no longer "
            "being inspected.",
        )


class ShaclGateLivenessTests(unittest.TestCase):
    """The shipped shapes must be able to reject a deliberately invalid canary."""

    result: ExampleResult | None
    shapes: rdflib.Graph

    @classmethod
    def setUpClass(cls) -> None:
        shapes = _load_turtle(_SHAPES_FILENAME)
        ontology = _load_turtle(_SUBCLASSES_FILENAME)

        cls.result = None
        if shapes is None or ontology is None:
            return

        cls.shapes = shapes
        engine = ExampleValidator(
            shacl_graph=shapes,
            ont_graph=ontology,
            local_context=load_local_context(_releases()),
        )
        cls.result = engine.validate(
            _CanaryExample("canary", cls.canary_payload())
        )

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

    def testReleaseShapesHaveNoTargetedBlankNodeShapes(self) -> None:
        targeted_bnodes = [
            subj
            for pred in _TARGET_PREDS
            for subj in self.shapes.subjects(pred, None)
            if isinstance(subj, rdflib.BNode)
        ]
        self.assertEqual(targeted_bnodes, [])


class BasicJSONLDTests(unittest.TestCase):
    ctx: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        context_file = _release_file(_CONTEXT_FILENAME)
        try:
            cls.ctx = json.loads(context_file.read_text(encoding="utf-8"))
        except OSError as exc:
            raise unittest.SkipTest(
                f"{context_file} not built - bypassing tests"
            ) from exc

    def test_issuedBy_jsonld(self) -> None:
        self.assertIn(
            "issuedBy", self.ctx["@context"], "issuedBy should be defined."
        )

    def test_dateModified_jsonld(self) -> None:
        self.assertIn(
            "dateModified", self.ctx["@context"], "dateModified should be defined."
        )

    def test_sameas_jsonld(self) -> None:
        self.assertIn(
            "sameAs", self.ctx["@context"], msg="sameAs should be defined."
        )


if __name__ == "__main__":
    unittest.main()
