"""Shared test fixtures, cached schema loaders, and SPARQL test base class."""

from __future__ import annotations

from collections.abc import Iterator
import functools
import json
from pathlib import Path
import unittest

import rdflib

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.layout import Domain, InputLayout, Issues, Releases
from schemaorg.model import Vocabulary, VocabularyLoader
from schemaorg.progress import NullProgressReporter
from schemaorg.site_bundle import SiteBundle
from schemaorg.term_view import TermViewCatalog
from schemaorg.version import Version, VersionItem
import SchemaExamples.schemaexamples as schemaexamples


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
        self, query: str, varnames: tuple[str, ...] = ()
    ) -> list[dict[str, rdflib.term.Node]]:
        """Run SPARQL query and return rows as dicts, restricted to varnames if given."""
        results = self.rdflib_data.query(query.strip())
        rows: list[dict[str, rdflib.term.Node]] = []
        for row in results:
            assert isinstance(row, rdflib.query.ResultRow)
            keys = varnames or tuple(row.asdict().keys())
            rows.append({key: row[key] for key in keys})
        return rows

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
    ) -> None:
        if isinstance(results, str):
            results = self.getResults(results)
        self.assertEqual(
            len(results),
            0,
            f"{error_message}! {self.formatResults(results, pattern=row_pattern)}",
        )
