"""Per-issue schema tests comparing base schema against each issue TTL delta."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import rdflib
from rdflib.plugins.sparql import prepareQuery

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.issue_graph_test_case import IssueGraphTestCase
from schemaorg.layout import BASE_SCHEMA, Domain, InputLayout, Issues
from schemaorg.sdo_uri import SdoUri
from schemaorg.testing import query_graph

_ALL_TERMS_QUERY = prepareQuery("""
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>

SELECT DISTINCT ?term WHERE {
    ?term rdf:type ?kind .
}
""")

_EXT_TERMS_QUERY = prepareQuery("""
PREFIX schema: <https://schema.org/>

SELECT ?term WHERE {
    ?term schema:isPartOf ?ext .
}
""")


def _typed_schema_terms(graph: rdflib.Graph) -> frozenset[rdflib.term.Node]:
    return frozenset(
        row["term"]
        for row in query_graph(graph, _ALL_TERMS_QUERY)
        if str(row["term"]).startswith(constants.SCHEMA_URI)
    )


def _ext_terms(
    graph: rdflib.Graph, ext_uri: rdflib.URIRef
) -> frozenset[rdflib.term.Node]:
    return frozenset(
        row["term"]
        for row in query_graph(
            graph, _EXT_TERMS_QUERY, init_bindings={"ext": ext_uri}
        )
    )


def issue_extension(
    issues: Issues, issue_id: str
) -> tuple[str, rdflib.URIRef]:
    """Return (ext_name, ext_uri) for an issue whose TTL files share one ext dir."""
    if issue_id in (BASE_SCHEMA, "*"):
        raise ValueError(f"Expected a single issue ID, got selector {issue_id!r}")
    ext_dirs = {path.parent.name for path in issues.get_ttl_files([issue_id])}
    if len(ext_dirs) != 1:
        raise ValueError(
            f"issue-{issue_id} spans unexpected extension dirs: {sorted(ext_dirs)}"
        )
    ext_name = next(iter(ext_dirs))
    return ext_name, SdoUri.for_layer(ext_name).uri


def find_extension_status_violations(
    base_typed: frozenset[rdflib.term.Node],
    base_in_ext: frozenset[rdflib.term.Node],
    delta_graph: rdflib.Graph,
    ext_uri: rdflib.URIRef,
) -> tuple[list[str], list[str]]:
    """Return (moved_existing, unmarked_new) term URIs introduced by delta_graph."""
    delta_typed = _typed_schema_terms(delta_graph)
    delta_in_ext = _ext_terms(delta_graph, ext_uri)
    base_non_ext = base_typed - base_in_ext
    moved = sorted(str(t) for t in (delta_in_ext & base_non_ext))
    unmarked = sorted(
        str(t) for t in (delta_typed - base_typed - base_in_ext - delta_in_ext)
    )
    return moved, unmarked


def find_misplaced_base_files(issues: Issues) -> list[Path]:
    """Return BASE_SCHEMA files under ext/pending/ or named issue-* under ext/*/."""
    ext_root = issues.input_layout.dir(Domain.DATA) / "ext"
    base_files = issues.get_ttl_files([BASE_SCHEMA]) + issues.get_example_files(
        [BASE_SCHEMA]
    )
    return [
        path
        for path in base_files
        if path.parent.parent == ext_root
        and (
            path.parent.name == "pending"
            or path.name.lower().startswith("issue-")
        )
    ]


class SchemaIssueExtensionStatusTests(IssueGraphTestCase):
    _repo_issues: Issues
    _base_typed: frozenset[rdflib.term.Node]
    _base_in_ext: dict[rdflib.URIRef, frozenset[rdflib.term.Node]]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._repo_issues = Issues(InputLayout(constants.PROJECT_ROOT))
        cls._base_typed = _typed_schema_terms(cls.base_graph)
        cls._base_in_ext = {}

    def check_extension_status(
        self,
        issue_id: str,
        base_graph: rdflib.Graph,
        delta_graph: rdflib.Graph,
    ) -> None:
        ext_name, ext_uri = issue_extension(self._repo_issues, issue_id)
        if ext_uri not in self._base_in_ext:
            self._base_in_ext[ext_uri] = _ext_terms(base_graph, ext_uri)
        moved, unmarked = find_extension_status_violations(
            self._base_typed,
            self._base_in_ext[ext_uri],
            delta_graph,
            ext_uri,
        )
        self.assertEqual(
            moved,
            [],
            f"issue-{issue_id} marked existing term(s) as {ext_name} (<{ext_uri}>): {moved}",
        )
        self.assertEqual(
            unmarked,
            [],
            f"issue-{issue_id} introduced term(s) without isPartOf <{ext_uri}>: {unmarked}",
        )

    def test_no_misplaced_base_files(self) -> None:
        misplaced = [
            str(self._repo_issues.input_layout.relative_file(path))
            for path in find_misplaced_base_files(self._repo_issues)
        ]
        self.assertEqual(
            misplaced,
            [],
            f"Misplaced or misnamed file(s) included in BASE_SCHEMA: {misplaced}",
        )


class SchemaIssueExtensionStatusUnitTests(unittest.TestCase):
    def test_checks_extension_matching_parent_dir_and_enum_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            layout = InputLayout(Path(tmp))
            data_dir = layout.dir(Domain.DATA)
            for ext in ("pending", "bib", "attic"):
                (data_dir / "ext" / ext).mkdir(parents=True)

            (data_dir / "schema.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":Thing a rdfs:Class .\n"
                ":BookFormatType a rdfs:Class .\n"
                ":Paperback a :BookFormatType .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/bib/bib.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":ComicStory a rdfs:Class ;\n"
                "    :isPartOf <https://bib.schema.org> .\n"
                ":UntypedBib :isPartOf <https://bib.schema.org> .\n",
                encoding="utf-8",
            )
            # Valid: pending enum value, bib class, attic class, existing/pre-marked bib terms.
            (data_dir / "ext/pending/issue-10.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                ":Pamphlet a :BookFormatType ;\n"
                "    :isPartOf <https://pending.schema.org> .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/bib/issue-11.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":BibWork a rdfs:Class ;\n"
                "    :isPartOf <https://bib.schema.org> .\n"
                ":ComicStory a rdfs:Class .\n"
                ":UntypedBib a rdfs:Class .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/attic/issue-12.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":OldThing a rdfs:Class ;\n"
                "    :isPartOf <https://attic.schema.org> .\n",
                encoding="utf-8",
            )
            # Invalid: GA class, GA enum value, wrong extension URI, demoted GA enum.
            (data_dir / "ext/pending/issue-20.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":LeakyClass a rdfs:Class .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/pending/issue-21.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                ":LeakyEnum a :BookFormatType .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/bib/issue-22.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":WrongExt a rdfs:Class ;\n"
                "    :isPartOf <https://pending.schema.org> .\n",
                encoding="utf-8",
            )
            (data_dir / "ext/pending/issue-23.ttl").write_text(
                "@prefix : <https://schema.org/> .\n"
                ":Paperback :isPartOf <https://pending.schema.org> .\n",
                encoding="utf-8",
            )
            # Invalid: one issue spanning two extension directories.
            (data_dir / "ext/pending/issue-50.ttl").write_text(
                "@prefix : <https://schema.org/> .\n", encoding="utf-8"
            )
            (data_dir / "ext/bib/issue-50.ttl").write_text(
                "@prefix : <https://schema.org/> .\n", encoding="utf-8"
            )

            issues = Issues(layout)
            base = GraphLoader.load(issues.get_ttl_files([BASE_SCHEMA]))
            base_typed = _typed_schema_terms(base)

            for good_id, expected_ext in (
                ("10", "pending"),
                ("11", "bib"),
                ("12", "attic"),
            ):
                ext_name, ext_uri = issue_extension(issues, good_id)
                self.assertEqual(ext_name, expected_ext)
                delta = GraphLoader.load(issues.get_ttl_files([good_id]))
                moved, unmarked = find_extension_status_violations(
                    base_typed, _ext_terms(base, ext_uri), delta, ext_uri
                )
                self.assertEqual((moved, unmarked), ([], []))

            for bad_id, expected_moved, expected_unmarked in (
                ("20", [], ["https://schema.org/LeakyClass"]),
                ("21", [], ["https://schema.org/LeakyEnum"]),
                ("22", [], ["https://schema.org/WrongExt"]),
                ("23", ["https://schema.org/Paperback"], []),
            ):
                with self.subTest(bad_id=bad_id):
                    _, ext_uri = issue_extension(issues, bad_id)
                    delta = GraphLoader.load(issues.get_ttl_files([bad_id]))
                    moved, unmarked = find_extension_status_violations(
                        base_typed, _ext_terms(base, ext_uri), delta, ext_uri
                    )
                    self.assertEqual(moved, expected_moved)
                    self.assertEqual(unmarked, expected_unmarked)

            with self.assertRaisesRegex(
                ValueError, "spans unexpected extension dirs"
            ):
                issue_extension(issues, "50")
            with self.assertRaisesRegex(
                ValueError, "spans unexpected extension dirs"
            ):
                issue_extension(issues, "999")
            for token in (BASE_SCHEMA, "*"):
                with self.assertRaisesRegex(ValueError, "got selector"):
                    issue_extension(issues, token)

    def test_find_misplaced_base_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            layout = InputLayout(Path(tmp))
            data_dir = layout.dir(Domain.DATA)
            for ext in ("pending", "bib"):
                (data_dir / "ext" / ext).mkdir(parents=True)

            allowed = (
                data_dir / "schema.ttl",
                data_dir / "issue-1-examples.txt",
                data_dir / "ext/bib/bib.ttl",
                data_dir / "ext/pending/Issue-5100.TTL",
                data_dir / "ext/pending/Issue-5100-Examples.TXT",
            )
            misplaced = (
                data_dir / "ext/pending/new-term.ttl",
                data_dir / "ext/pending/issue-.ttl",
                data_dir / "ext/pending/misc-examples.txt",
                data_dir / "ext/bib/Issue-examples.txt",
            )
            for path in allowed + misplaced:
                path.touch()

            self.assertEqual(
                set(find_misplaced_base_files(Issues(layout))), set(misplaced)
            )


if __name__ == "__main__":
    unittest.main()
