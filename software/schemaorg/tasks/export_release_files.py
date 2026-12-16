"""Floating task that generates schema.org release artifacts."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import rdflib

from schemaorg.executor import SEQUENTIAL, TaskExecutor
from schemaorg.graph_loader import GraphLoader, split_release_graphs
from schemaorg.layout import (
    InputLayout,
    Issues,
    OutputLayout,
    Protocol,
    Releases,
    Scope,
)
from schemaorg.model import Vocabulary, VocabularyLoader
from schemaorg.progress import ProgressReporter
from schemaorg.renderers import (
    CsvRenderer,
    OwlRenderer,
    PostProcessor,
    RdfRenderer,
    ShapesRenderer,
    graph_layers,
    protocol_swap,
    render_examples,
    render_http_equivs,
    render_jsonld_context,
)
from schemaorg.sdo_uri import SDO
from schemaorg.version import VersionItem


@dataclass(frozen=True)
class Artifact:
    """One output file: its renderer, destination, and optional post-processor."""

    name: str
    path: Path
    render: Callable[[], str]
    post: PostProcessor | None = None

    def write(self, rendered: str | None = None) -> None:
        content = self.render() if rendered is None else rendered
        if self.post is not None:
            content = self.post(content)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(content, encoding="utf-8")


def write_artifacts(
    artifacts: Sequence[Artifact],
    progress: ProgressReporter,
    description: str,
    executor: TaskExecutor = SEQUENTIAL,
) -> list[Path]:
    """Write artifacts with progress, rendering each shared callable once."""
    grouped: dict[int, list[Artifact]] = {}
    for artifact in artifacts:
        grouped.setdefault(id(artifact.render), []).append(artifact)
    groups = list(grouped.values())

    def _write_group(group: list[Artifact]) -> list[tuple[str, str]]:
        rendered = group[0].render()
        done: list[tuple[str, str]] = []
        for artifact in group:
            artifact.write(rendered)
            done.append((artifact.name, artifact.path.name))
        return done

    with progress.task(description, total=len(artifacts), unit="files") as p:
        for finished in executor.map(_write_group, groups):
            for name, filename in finished:
                p.step(f"{name} ({filename})")
                p.advance(1)
    return [a.path for a in artifacts]


def plan_scoped(
    scope: Scope,
    graph: rdflib.Graph,
    csv: CsvRenderer,
    version: VersionItem,
    releases: Releases,
    *,
    rdf: RdfRenderer | None = None,
) -> list[Artifact]:
    """Plan RDF and CSV release artifacts for one scope."""
    rdf = rdf or RdfRenderer(graph)
    if version.is_next():
        return [
            Artifact(
                "RDFExport.turtle",
                releases.file(
                    version=version,
                    protocol=Protocol.HTTPS,
                    scope=scope,
                    extension=".ttl",
                ),
                partial(rdf.render, "turtle"),
            )
        ]
    # Each (https, http) file pair shares one render; only post-processing differs.
    protocol_variants: tuple[tuple[Protocol, PostProcessor | None], ...] = (
        (Protocol.HTTPS, None),
        (Protocol.HTTP, protocol_swap(layers=graph_layers(graph))),
    )
    scoped_renders: tuple[tuple[str, str, Callable[[], str]], ...] = (
        ("RDFExport.json-ld", ".jsonld", partial(rdf.render, "json-ld")),
        (
            "RDFExport.nquads",
            ".nq",
            partial(rdf.render, "nquads", SDO[version.number()]),
        ),
        ("RDFExport.nt", ".nt", partial(rdf.render, "nt")),
        ("RDFExport.rdf", ".rdf", partial(rdf.render, "rdf")),
        ("RDFExport.turtle", ".ttl", partial(rdf.render, "turtle")),
        ("CSVExports", "-types.csv", csv.types),
        ("CSVExports", "-properties.csv", csv.properties),
    )
    return [
        Artifact(
            name,
            releases.file(
                version=version,
                protocol=protocol,
                scope=scope,
                extension=ext,
            ),
            render,
            post,
        )
        for name, ext, render in scoped_renders
        for protocol, post in protocol_variants
    ]


def plan_release_unscoped(
    graph: rdflib.Graph,
    vocab: Vocabulary,
    version: VersionItem,
    releases: Releases,
    example_files: Sequence[Path],
    *,
    shapes: ShapesRenderer | None = None,
) -> list[Artifact]:
    """Plan vocabulary-wide schema release artifacts."""
    owl = OwlRenderer(vocab, version)
    shapes = shapes or ShapesRenderer(graph)
    rel_file = partial(releases.file, version=version, protocol="")
    examples_path = rel_file(filename="schemaorg-all-examples.txt")

    return [
        Artifact(
            "Context",
            rel_file(filename="schemaorgcontext.jsonld"),
            partial(render_jsonld_context, graph, vocab),
        ),
        Artifact("Owl", rel_file(filename="schemaorg.owl"), owl.render),
        Artifact(
            "Httpequivs",
            rel_file(filename="httpequivs.ttl"),
            partial(render_http_equivs, vocab),
        ),
        Artifact(
            "Shex_Shacl",
            rel_file(scope="shapes", extension=".shexj"),
            shapes.shex,
        ),
        Artifact(
            "Shex_Shacl",
            rel_file(scope="shapes", extension=".shacl"),
            shapes.shacl,
        ),
        Artifact(
            "Shex_Shacl",
            rel_file(scope="subclasses", extension=".shacl"),
            shapes.subclasses,
        ),
        Artifact(
            "Examples",
            examples_path,
            partial(render_examples, example_files, output_path=examples_path),
        ),
    ]


@dataclass(frozen=True)
class ExportReleaseFilesTask:
    """Loads source TTL/example files and writes schema release artifacts (9 for next, 35 for numbered)."""

    input_layout: InputLayout
    output_layout: OutputLayout
    version: VersionItem
    progress: ProgressReporter
    executor: TaskExecutor = SEQUENTIAL

    def run(self) -> list[Path]:
        releases = Releases(self.output_layout, self.input_layout.version())
        version = releases.resolve(self.version)
        issues = Issues(self.input_layout)

        with self.progress.task(
            f"Loading source graph ({version.number()})",
            total=3,
            unit="steps",
        ) as p:
            p.step("parsing Turtle files")
            source_graph = GraphLoader.load(issues.get_ttl_files())
            p.advance(1)
            p.step("preparing export graphs")
            all_graph, current_graph = split_release_graphs(source_graph)
            p.advance(1)
            p.step("loading vocabulary")
            vocab = VocabularyLoader(all_graph, version=version).load()
            p.advance(1)

        all_rdf = RdfRenderer(all_graph)
        current_rdf = RdfRenderer(current_graph)
        all_csv = CsvRenderer(vocab)
        current_csv = (
            all_csv
            if version.is_next()
            else CsvRenderer(
                VocabularyLoader(current_graph, version=version).load()
            )
        )
        shapes = ShapesRenderer(all_graph)
        if self.executor.effective_workers > 1:
            # Pre-warm caches in the parent so forked workers share them copy-on-write.
            _ = shapes.http_graph, shapes._index
            if not version.is_next():
                _ = all_rdf.canonical, current_rdf.canonical
                _ = all_csv._rows, current_csv._rows

        artifacts = [
            *plan_scoped(
                Scope.ALL, all_graph, all_csv, version, releases, rdf=all_rdf
            ),
            *plan_scoped(
                Scope.CURRENT,
                current_graph,
                current_csv,
                version,
                releases,
                rdf=current_rdf,
            ),
            *plan_release_unscoped(
                all_graph,
                vocab,
                version,
                releases,
                issues.get_example_files(),
                shapes=shapes,
            ),
        ]

        written = write_artifacts(
            artifacts,
            self.progress,
            f"Exporting release files ({version.number()})",
            self.executor,
        )

        expected_paths = set(written)
        for existing in releases.dir(version).iterdir():
            if existing.is_file() and existing not in expected_paths:
                existing.unlink()

        return written
