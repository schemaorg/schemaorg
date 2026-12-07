"""Floating task that validates JSON-LD examples against generated SHACL shapes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
import re
from typing import Any, NamedTuple, Protocol
import warnings

from pyshacl.errors import (  # type: ignore[import-untyped]
    ShapeRecursionWarning,
    ValidationFailure,
)
from pyshacl.graph_abstraction import DataGraph  # type: ignore[import-untyped]
from pyshacl.shapes_graph import ShapesGraph  # type: ignore[import-untyped]
from pyshacl.validator import Validator  # type: ignore[import-untyped]
import rdflib
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF, RDFS, SH

from schemaorg import constants
from schemaorg.executor import SEQUENTIAL, TaskExecutor
from schemaorg.layout import Domain, NEXT_VERSION, OutputLayout, Releases
from schemaorg.layout.releases import VersionRef
from schemaorg.progress import ProgressReporter

_HTTPS_CONTEXT_URL: str = constants.SCHEMA_URI.rstrip("/")
_SDO_CONTEXT_URLS: frozenset[str] = frozenset({
    _HTTPS_CONTEXT_URL,
    _HTTPS_CONTEXT_URL.replace("https://", "http://", 1),
})


def load_local_context(
    releases: Releases, version: VersionRef = NEXT_VERSION
) -> Any | None:
    """Load the @context dict from a release's schemaorgcontext.jsonld if present."""
    ctx_file = releases.file(version, filename="schemaorgcontext.jsonld")
    if not ctx_file.is_file():
        return None
    return json.loads(ctx_file.read_text(encoding="utf-8")).get("@context")


def _inline_local_context(obj: Any, local_ctx: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "@context":
                if isinstance(v, str) and v.rstrip("/") in _SDO_CONTEXT_URLS:
                    out[k] = local_ctx
                elif isinstance(v, list):
                    out[k] = [
                        local_ctx
                        if isinstance(x, str)
                        and x.rstrip("/") in _SDO_CONTEXT_URLS
                        else x
                        for x in v
                    ]
                else:
                    out[k] = v
            else:
                out[k] = _inline_local_context(v, local_ctx)
        return out
    if isinstance(obj, list):
        return [_inline_local_context(x, local_ctx) for x in obj]
    return obj


class ValidatableExample(Protocol):
    """Structural interface needed to validate one JSON-LD example."""

    def getKey(self) -> str: ...

    def getJsonldRaw(self) -> str: ...


class ShaclConfigError(ValueError):
    """Raised when SHACL inputs or gates are missing or degenerate."""


class ExampleResult(NamedTuple):
    """Outcome of validating one example."""

    example: ValidatableExample
    targeted: bool
    conforms: bool
    report: str | None
    error: str | None

    @property
    def name(self) -> str:
        return self.example.getKey()


@dataclass(frozen=True)
class ValidationSummary:
    """Structured result returned by ValidateExamplesTask."""

    total_count: int
    targeted_count: int
    error_count: int
    failures: tuple[ExampleResult, ...]


class ExampleValidator:
    """Validates examples against one pre-indexed set of SHACL shapes."""

    def __init__(
        self,
        shacl_graph: rdflib.Graph,
        ont_graph: rdflib.Graph,
        local_context: Any | None = None,
    ) -> None:
        self.shacl_graph: rdflib.Graph = shacl_graph
        self.ont_graph: rdflib.Graph = ont_graph
        self.local_context: Any | None = local_context

        self.target_classes: frozenset[str] = frozenset(
            str(t) for t in self.shacl_graph.objects(None, SH.targetClass)
        )
        if not self.target_classes:
            raise ValueError(
                "the shapes declare no sh:targetClass, so they can never "
                "select a focus node. Regenerate the shapes."
            )

        # Compute transitive rdfs:subClassOf without mutating caller's ont_graph.
        self._superclasses: dict[
            rdflib.term.Node, tuple[rdflib.term.Node, ...]
        ] = {
            sub: tuple(
                sup
                for sup in self.ont_graph.transitive_objects(
                    sub, RDFS.subClassOf
                )
                if sup is not None and sup != sub
            )
            for sub in set(self.ont_graph.subjects(RDFS.subClassOf, None))
        }

        by_class: dict[rdflib.term.Node, list[rdflib.term.Node]] = {}
        for shape_node, cls_node in self.shacl_graph.subject_objects(
            SH.targetClass
        ):
            by_class.setdefault(cls_node, []).append(shape_node)
        self._shapes_by_class: dict[
            rdflib.term.Node, tuple[rdflib.term.Node, ...]
        ] = {k: tuple(v) for k, v in by_class.items()}

        # shortcut: precompiles pyshacl's internal ShapesGraph once and injects
        # it onto Validator.shacl_graph with options["use_shapes"] to avoid
        # rebuilding ~800 shapes per example; guarded by pyshacl<1.0 in pyproject.toml.
        self._compiled_shapes: ShapesGraph = ShapesGraph(self.shacl_graph)
        _ = self._compiled_shapes.shapes
        _ = self._compiled_shapes.custom_constraints

        # pyshacl's options["use_shapes"] wraps every entry in URIRef(), so
        # only targeted blank-node shapes force a full-graph fallback;
        # anonymous sh:property / sh:or helpers are still reached from their
        # parent NodeShape.
        self._has_targeted_bnode_shapes: bool = any(
            isinstance(s.node, rdflib.BNode)
            and (any(any(it) for it in s.target()) or bool(s.advanced_target()))
            for s in self._compiled_shapes.shapes
        )
        self._unconditional_shapes: tuple[rdflib.term.Node, ...] = tuple(
            s.node
            for s in self._compiled_shapes.shapes
            if isinstance(s.node, rdflib.URIRef)
            and not list(self.shacl_graph.objects(s.node, SH.targetClass))
        )

    def validate(self, example: ValidatableExample) -> ExampleResult:
        """Validate one example's JSON-LD against the shapes without raising."""
        try:
            raw_jsonld = example.getJsonldRaw()
            if self.local_context is not None:
                parsed_json = json.loads(raw_jsonld)
                raw_jsonld = json.dumps(
                    _inline_local_context(parsed_json, self.local_context)
                )

            ds = rdflib.Dataset(default_union=True)
            ds.parse(data=raw_jsonld, format="json-ld")

            # Materialize superclasses only for types present in this example.
            for graph in ds.graphs():
                for subj, typ in list(graph.subject_objects(RDF.type)):
                    for sup in self._superclasses.get(typ, ()):
                        graph.add((subj, RDF.type, sup))

            present_types = set(ds.objects(None, RDF.type))
            targeted = any(
                str(t) in self.target_classes for t in present_types
            )

            options: dict[str, Any] = {
                "inference": "none",
                "inplace": True,
                "abort_on_first": False,
                "max_validation_depth": 200,
            }
            if not self._has_targeted_bnode_shapes:
                used_shapes = list(
                    dict.fromkeys([
                        *self._unconditional_shapes,
                        *(
                            sh
                            for typ in present_types
                            for sh in self._shapes_by_class.get(typ, ())
                        ),
                    ])
                )
                if not used_shapes:
                    return ExampleResult(
                        example=example,
                        targeted=targeted,
                        conforms=True,
                        report=None,
                        error=None,
                    )
                options["use_shapes"] = used_shapes

            validator = Validator(
                DataGraph.from_rdflib(ds),
                shacl_graph=rdflib.Graph(),
                options=options,
            )
            validator.shacl_graph = self._compiled_shapes
            try:
                conforms, _, report = validator.run()
            except ValidationFailure as failure:
                conforms = False
                report = failure.message

            return ExampleResult(
                example=example,
                targeted=targeted,
                conforms=bool(conforms),
                report=None if conforms else str(report),
                error=None,
            )
        except Exception as exception:  # noqa: BLE001 - reported, not swallowed
            return ExampleResult(
                example=example,
                targeted=False,
                conforms=False,
                report=None,
                error=str(exception),
            )


_NODE_SHAPE_RE: re.Pattern[str] = re.compile(
    r"^<NodeShape\s+(https?://[^\s>]+)>$"
)


def _format_recursion_cycle(message: str) -> str:
    """Extract the innermost named NodeShape cycle from a pyshacl warning."""
    lines = message.splitlines()
    path_line = lines[1] if len(lines) > 1 else message
    nodes: list[str] = []
    for token in path_line.split("->"):
        match = _NODE_SHAPE_RE.match(token.strip())
        if match:
            uri = match.group(1)
            name = (
                uri.rsplit("#", 1)[-1]
                .rsplit("/", 1)[-1]
                .removeprefix("ValidSchema")
            )
            nodes.append(name)
    if not nodes:
        return lines[0] if lines else message
    if len(nodes) >= 2 and nodes[-1] in nodes[:-1]:
        start = len(nodes) - 2 - nodes[-2::-1].index(nodes[-1])
        nodes = nodes[start:]
    return " -> ".join(nodes)


def _summarize_cycles(example_name: str, cycles: Sequence[str]) -> str:
    unique = list(dict.fromkeys(cycles))
    if len(unique) == 1:
        suffix = f" ({len(cycles)}x)" if len(cycles) > 1 else ""
        return f"SHACL cycle in {example_name}: {unique[0]}{suffix}"
    return (
        f"SHACL cycles in {example_name}: {unique[0]} "
        f"(+{len(unique) - 1} more, {len(cycles)} total)"
    )


def format_numbered_source(raw_jsonld: str) -> str:
    return "\n".join(
        f"{i:4d}: {line.rstrip()}"
        for i, line in enumerate(raw_jsonld.splitlines(), start=1)
    )


@dataclass(frozen=True)
class ValidateExamplesTask:
    """Validates JSON-LD examples against release SHACL shapes via TaskExecutor."""

    releases: Releases
    version: VersionRef
    examples: Sequence[ValidatableExample]
    source_output: bool
    progress: ProgressReporter
    executor: TaskExecutor = SEQUENTIAL

    def run(self) -> ValidationSummary:
        if not self.examples:
            raise ShaclConfigError("No JSON-LD examples found to validate.")

        try:
            version = self.releases.resolve(self.version)
        except ValueError as exc:
            raise ShaclConfigError(str(exc)) from exc
        if isinstance(self.releases.layout, OutputLayout):
            release_dir = (
                self.releases.layout.output_dir
                / Domain.RELEASE.value
                / version.number()
            )
            if not release_dir.is_dir():
                raise ShaclConfigError(
                    f"SHACL files not found in {release_dir} – check site build"
                )

        shacl_file = self.releases.file(
            version, protocol="", scope="shapes", extension=".shacl"
        )
        subclass_file = self.releases.file(
            version, protocol="", scope="subclasses", extension=".shacl"
        )
        if not shacl_file.is_file() or not subclass_file.is_file():
            raise ShaclConfigError(
                f"SHACL files not found at {shacl_file} or {subclass_file} – check site build"
            )

        local_ctx = load_local_context(self.releases, version)

        with self.progress.task(
            f"Validating {len(self.examples)} JSON-LD examples",
            total=len(self.examples),
            unit="examples",
        ) as p:
            p.step("loading SHACL shapes")
            try:
                shacl_graph = rdflib.Graph(store="SimpleMemory").parse(
                    shacl_file, format="turtle"
                )
                ont_graph = rdflib.Graph(store="SimpleMemory").parse(
                    subclass_file, format="turtle"
                )
                engine = ExampleValidator(
                    shacl_graph=shacl_graph,
                    ont_graph=ont_graph,
                    local_context=local_ctx,
                )
            except (OSError, ParserError, SyntaxError, ValueError) as exc:
                raise ShaclConfigError(f"SHACL gate is dead: {exc}") from exc

            def _validate_idx(
                idx: int,
            ) -> tuple[
                int, bool, bool, str | None, str | None, tuple[str, ...]
            ]:
                cycles: list[str] = []
                prev_showwarning = warnings.showwarning

                def _capture_recursion(
                    message: Warning | str,
                    category: type[Warning],
                    filename: str,
                    lineno: int,
                    file: Any = None,
                    line: str | None = None,
                ) -> None:
                    if issubclass(category, ShapeRecursionWarning):
                        cycles.append(_format_recursion_cycle(str(message)))
                    else:
                        prev_showwarning(
                            message, category, filename, lineno, file, line
                        )

                warnings.showwarning = _capture_recursion
                try:
                    res = engine.validate(self.examples[idx])
                finally:
                    warnings.showwarning = prev_showwarning
                return (
                    idx,
                    res.targeted,
                    res.conforms,
                    res.report,
                    res.error,
                    tuple(cycles),
                )

            targeted_count = 0
            indexed_failures: list[tuple[int, ExampleResult]] = []

            with warnings.catch_warnings():
                warnings.simplefilter("always", ShapeRecursionWarning)
                for (
                    idx,
                    targeted,
                    conforms,
                    report,
                    error,
                    cycles,
                ) in self.executor.map(_validate_idx, range(len(self.examples))):
                    result = ExampleResult(
                        example=self.examples[idx],
                        targeted=targeted,
                        conforms=conforms,
                        report=report,
                        error=error,
                    )
                    p.step(result.name)
                    if result.targeted:
                        targeted_count += 1
                    if cycles:
                        p.log(
                            _summarize_cycles(result.name, cycles),
                            logging.WARNING,
                        )

                    failed = result.error is not None or not result.conforms
                    if result.error is not None:
                        indexed_failures.append((idx, result))
                        p.log(
                            f"Invalid JSON example {result.name}: {result.error}",
                            logging.ERROR,
                        )
                    elif not result.conforms:
                        indexed_failures.append((idx, result))
                        p.log(
                            f"Validation failed for example {result.name}:\n{result.report}",
                            logging.ERROR,
                        )
                    if self.source_output and failed:
                        p.log(
                            f"Source:\n{format_numbered_source(result.example.getJsonldRaw())}",
                            logging.INFO,
                        )
                    p.advance(1)

        indexed_failures.sort(key=lambda pair: pair[0])
        failures = tuple(res for _, res in indexed_failures)

        if not targeted_count and not failures:
            raise ShaclConfigError(
                f"SHACL gate inspected none of the {len(self.examples)} examples: "
                "no example declares a type that any shape targets."
            )

        return ValidationSummary(
            total_count=len(self.examples),
            targeted_count=targeted_count,
            error_count=len(failures),
            failures=failures,
        )
