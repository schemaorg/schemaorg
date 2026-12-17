"""Shared test fixtures, cached schema loaders, and SPARQL test base class."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
import functools
import json
from pathlib import Path
import unittest

import rdflib
from rdflib.plugins.sparql.sparql import Query

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.layout import BASE_SCHEMA, Domain, InputLayout, Issues, Releases
from schemaorg.model import Vocabulary, VocabularyLoader
from schemaorg.progress import NullProgressReporter
from schemaorg.site_bundle import SiteBundle
from schemaorg.term_view import TermViewCatalog
from schemaorg.version import Version, VersionItem
import SchemaExamples.schemaexamples as schemaexamples


MINI_TTL: str = """
@prefix : <https://schema.org/> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Thing a rdfs:Class ; rdfs:label "Thing" ; rdfs:comment "Generic item." .
:DataType a rdfs:Class ; rdfs:label "DataType" ; rdfs:subClassOf rdfs:Class .
:Text a :DataType, rdfs:Class ; rdfs:label "Text" .
:name a rdf:Property ; rdfs:label "name" ; :domainIncludes :Thing ; :rangeIncludes :Text .
"""

MINI_EXAMPLE: str = """TYPES: #eg-1 Thing
PRE-MARKUP:
A thing.
JSON:
{
  "@context": "https://schema.org/",
  "@type": "Thing",
  "name": "Widget"
}
"""

_MINI_DOCS_TEMPLATES: tuple[str, ...] = (
    "Home.j2",
    "PendingHome.j2",
    "AtticHome.j2",
    "AutoHome.j2",
    "BibHome.j2",
    "Health-lifesciHome.j2",
    "MetaHome.j2",
    "Schemas.j2",
    "Full.j2",
    "FullRelease.j2",
    "Collabs.j2",
    "Collab.j2",
)


def create_mini_repo(
    root: Path, test_passes: bool = True
) -> tuple[Path, Path]:
    """Create a minimal Schema.org repository tree suitable for CLI build/release tests."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "versions.json").write_text(
        json.dumps({
            "schemaversion": "30.1",
            "releaseLog": {"30.1": "2026-09-16"},
        }),
        encoding="utf-8",
    )
    data_dir = root / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "schema.ttl").write_text(MINI_TTL, encoding="utf-8")
    (data_dir / "examples.txt").write_text(MINI_EXAMPLE, encoding="utf-8")

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "about.html").write_text("<html>about</html>", encoding="utf-8")

    gcloud_dir = root / "software/gcloud"
    gcloud_dir.mkdir(parents=True)
    (gcloud_dir / "handlers-template.yaml").write_text(
        "ver: {{ver}}\n", encoding="utf-8"
    )

    templates_dir = root / "templates"
    inserts_dir = templates_dir / "static-doc-inserts"
    inserts_dir.mkdir(parents=True)
    (inserts_dir / "sdi-head.html").write_text("", encoding="utf-8")
    (templates_dir / "terms").mkdir(parents=True)
    (templates_dir / "terms/TermPage.j2").write_text(
        "<h1>{{ term.id }}</h1>", encoding="utf-8"
    )
    docs_tpl = templates_dir / "docs"
    docs_tpl.mkdir(parents=True)
    for tpl_name in _MINI_DOCS_TEMPLATES:
        (docs_tpl / tpl_name).write_text(
            "<html>{{ title|default('') }}</html>", encoding="utf-8"
        )

    tests_dir = root / "software/tests"
    tests_dir.mkdir(parents=True)
    body = "self.assertTrue(True)" if test_passes else "self.fail('boom')"
    mod_name = f"test_mini_{'pass' if test_passes else 'fail'}_{abs(hash(root))}"
    (tests_dir / f"{mod_name}.py").write_text(
        "import unittest\n"
        "class MiniTest(unittest.TestCase):\n"
        f"    def test_one(self):\n        {body}\n",
        encoding="utf-8",
    )
    return root / "software/site", tests_dir


def build_site_fixture(
    root: Path,
    ttl: str,
    *,
    templates: dict[str, str] | None = None,
    use_real_templates: bool = False,
    examples_txt: str | None = None,
    stats_json: list[dict[str, str]] | None = None,
    version_ref: str = "next",
) -> tuple[InputLayout, SiteBundle, Version]:
    """Create a minimal InputLayout and load its SiteBundle under root/in."""
    in_dir = root / "in"
    in_dir.mkdir(parents=True, exist_ok=True)

    versions_path = in_dir / "versions.json"
    versions_path.write_text(
        json.dumps({
            "schemaversion": "30.1",
            "releaseLog": {"30.1": "2026-09-16"},
        }),
        encoding="utf-8",
    )
    input_layout = InputLayout(in_dir)
    version = input_layout.version()

    templates_dir = input_layout.dir(Domain.TEMPLATES)
    if use_real_templates:
        templates_dir.symlink_to(
            InputLayout(constants.PROJECT_ROOT).dir(Domain.TEMPLATES)
        )
    elif templates:
        for rel_path, content in templates.items():
            path = templates_dir / rel_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    data_dir = input_layout.dir(Domain.DATA)
    data_dir.mkdir(parents=True, exist_ok=True)
    if examples_txt is not None:
        (data_dir / "examples.txt").write_text(examples_txt, encoding="utf-8")

    if stats_json is not None:
        stats_dir = input_layout.dir(Domain.PUBLIC_STATS) / "commoncrawl"
        stats_dir.mkdir(parents=True, exist_ok=True)
        (stats_dir / "stats_2026_09.json").write_text(
            json.dumps(stats_json), encoding="utf-8"
        )

    target: VersionItem = version.resolve(version_ref)
    releases = Releases(input_layout, version)
    ttl_path = releases.file(target)
    ttl_path.parent.mkdir(parents=True, exist_ok=True)
    ttl_path.write_text(ttl, encoding="utf-8")

    bundle = SiteBundle.from_release(
        input_layout=input_layout,
        releases_layout=input_layout,
        target_version=target,
        progress=NullProgressReporter(),
    )
    return input_layout, bundle, version


@functools.cache
def load_graph() -> rdflib.Graph:
    files = Issues(InputLayout(constants.PROJECT_ROOT)).get_ttl_files()
    return GraphLoader.load(files)


@functools.cache
def load_base_graph() -> rdflib.Graph:
    files = Issues(InputLayout(constants.PROJECT_ROOT)).get_ttl_files(
        [BASE_SCHEMA]
    )
    return GraphLoader.load(files)


def query_graph(
    graph: rdflib.Graph,
    query: str | Query,
    varnames: tuple[str, ...] = (),
    *,
    init_bindings: Mapping[str, rdflib.term.Identifier] | None = None,
) -> list[dict[str, rdflib.term.Node]]:
    """Run a SPARQL query against graph and return rows as dicts."""
    compiled = query.strip() if isinstance(query, str) else query
    rows: list[dict[str, rdflib.term.Node]] = []
    for row in graph.query(compiled, initBindings=init_bindings):
        assert isinstance(row, rdflib.query.ResultRow)
        keys = varnames or tuple(row.asdict().keys())
        rows.append({key: row[key] for key in keys})
    return rows


@functools.cache
def load_vocab() -> Vocabulary:
    return VocabularyLoader(load_graph()).load()


@functools.cache
def load_catalog() -> TermViewCatalog:
    return TermViewCatalog.from_graph(load_graph(), load_vocab())


@functools.cache
def load_examples() -> schemaexamples.SchemaExamples:
    return schemaexamples.SchemaExamples.from_layout(
        InputLayout(constants.PROJECT_ROOT)
    )


class SchemaGraphTestCase(unittest.TestCase):
    """Base TestCase with cached schema RDF graph and SPARQL helpers."""

    rdflib_data: rdflib.Graph

    @classmethod
    def setUpClass(cls) -> None:
        cls.rdflib_data = load_graph()

    def getResults(
        self,
        query: str | Query,
        varnames: tuple[str, ...] = (),
        *,
        graph: rdflib.Graph | None = None,
        init_bindings: Mapping[str, rdflib.term.Identifier] | None = None,
    ) -> list[dict[str, rdflib.term.Node]]:
        """Run SPARQL query and return rows as dicts, restricted to varnames if given."""
        target = self.rdflib_data if graph is None else graph
        return query_graph(target, query, varnames, init_bindings=init_bindings)

    @staticmethod
    def formatResults(
        results: list[dict[str, rdflib.term.Node]],
        pattern: str = "",
        varnames: tuple[str, ...] = (),
        separator: str = " => ",
        row_separator: str = "\n\t",
    ) -> str:
        def formatLines() -> Iterator[str]:
            yield f"Found {len(results)} item{'' if len(results) == 1 else 's'}:"
            for row in results:
                if pattern:
                    yield pattern % row
                else:
                    yield separator.join(
                        str(row[key]) for key in (varnames or row.keys())
                    )

        return row_separator.join(formatLines())

    def assertNoMatch(
        self,
        results: str | list[dict[str, rdflib.term.Node]],
        error_message: str = "List should be empty",
        row_pattern: str = "",
        *,
        graph: rdflib.Graph | None = None,
        init_bindings: Mapping[str, rdflib.term.Identifier] | None = None,
    ) -> None:
        if isinstance(results, str):
            results = self.getResults(
                results, graph=graph, init_bindings=init_bindings
            )
        self.assertEqual(
            len(results),
            0,
            f"{error_message}! {self.formatResults(results, pattern=row_pattern)}",
        )
