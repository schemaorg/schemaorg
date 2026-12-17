"""Unit tests for IssueGraphTestCase per-issue test generation."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import rdflib

from schemaorg.layout import Domain, InputLayout, Issues
from schemaorg.issue_graph_test_case import IssueGraphTestCase


def _write_synthetic_issues_repo(root: Path) -> Issues:
    layout = InputLayout(root)
    data_dir = layout.dir(Domain.DATA)
    ext_dir = data_dir / "ext" / "pending"
    ext_dir.mkdir(parents=True)
    (data_dir / "schema.ttl").write_text(
        "@prefix : <https://schema.org/> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        ":Thing a rdfs:Class .\n",
        encoding="utf-8",
    )
    (ext_dir / "issue-1.ttl").write_text(
        "@prefix : <https://schema.org/> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        ":IssueOne a rdfs:Class ;\n"
        "    :isPartOf <https://pending.schema.org> .\n",
        encoding="utf-8",
    )
    (ext_dir / "issue-2-part.ttl").write_text(
        "@prefix : <https://schema.org/> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        ":IssueTwo a rdfs:Class ;\n"
        "    :isPartOf <https://pending.schema.org> .\n",
        encoding="utf-8",
    )
    (ext_dir / "issue-3-examples.txt").write_text("", encoding="utf-8")
    return Issues(layout)


def _run_case(cls: type[unittest.TestCase]) -> unittest.TestResult:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(cls)
    result = unittest.TestResult()
    suite.run(result)
    return result


class IssueGraphTestCaseTests(unittest.TestCase):
    def test_generates_one_test_per_ttl_issue_and_passes_delta(self) -> None:
        thing = rdflib.URIRef("https://schema.org/Thing")
        one = rdflib.URIRef("https://schema.org/IssueOne")
        with tempfile.TemporaryDirectory() as tmp:
            synthetic_issues = _write_synthetic_issues_repo(Path(tmp))
            seen: dict[str, tuple[rdflib.Graph, rdflib.Graph]] = {}

            class SyntheticIssueChecks(IssueGraphTestCase):
                _issues = synthetic_issues

                def check_delta(
                    self,
                    issue_id: str,
                    base_graph: rdflib.Graph,
                    delta_graph: rdflib.Graph,
                ) -> None:
                    seen[issue_id] = (base_graph, delta_graph)

            generated = sorted(
                name
                for name in dir(SyntheticIssueChecks)
                if name.startswith("test_")
            )
            self.assertEqual(
                generated, ["test_delta_issue_1", "test_delta_issue_2_part"]
            )

            result = _run_case(SyntheticIssueChecks)
            self.assertTrue(result.wasSuccessful(), result.errors)
            self.assertEqual(result.testsRun, 2)
            self.assertEqual(sorted(seen), ["1", "2-part"])
            base_1, delta_1 = seen["1"]
            self.assertIn((thing, rdflib.RDF.type, rdflib.RDFS.Class), base_1)
            self.assertNotIn((one, rdflib.RDF.type, rdflib.RDFS.Class), base_1)
            self.assertIn((one, rdflib.RDF.type, rdflib.RDFS.Class), delta_1)
            self.assertNotIn((thing, rdflib.RDF.type, rdflib.RDFS.Class), delta_1)

    def test_subclass_can_override_check_and_empty_cases_generate_none(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            synthetic_issues = _write_synthetic_issues_repo(root)
            calls: list[tuple[str, str]] = []

            class AbstractChecks(IssueGraphTestCase):
                _issues = synthetic_issues

            self.assertEqual(
                [n for n in dir(AbstractChecks) if n.startswith("test_")], []
            )

            class ParentChecks(IssueGraphTestCase):
                _issues = synthetic_issues

                def check_delta(
                    self,
                    issue_id: str,
                    base_graph: rdflib.Graph,
                    delta_graph: rdflib.Graph,
                ) -> None:
                    calls.append(("parent", issue_id))

            class ChildChecks(ParentChecks):
                def check_delta(
                    self,
                    issue_id: str,
                    base_graph: rdflib.Graph,
                    delta_graph: rdflib.Graph,
                ) -> None:
                    calls.append(("child", issue_id))

            result = _run_case(ChildChecks)
            self.assertTrue(result.wasSuccessful(), result.errors)
            self.assertEqual(calls, [("child", "1"), ("child", "2-part")])

            empty_root = root / "empty"
            (empty_root / "data/ext/pending").mkdir(parents=True)
            empty_issues = Issues(InputLayout(empty_root))

            class EmptyChecks(IssueGraphTestCase):
                _issues = empty_issues

                def check_delta(
                    self,
                    issue_id: str,
                    base_graph: rdflib.Graph,
                    delta_graph: rdflib.Graph,
                ) -> None:
                    pass

            self.assertEqual(
                [n for n in dir(EmptyChecks) if n.startswith("test_")], []
            )

    def test_raises_on_colliding_names_and_reserved_selector_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            synthetic_issues = _write_synthetic_issues_repo(root)
            (root / "data/ext/pending/issue-2_part.ttl").write_text(
                "@prefix : <https://schema.org/> .\n", encoding="utf-8"
            )

            with self.assertRaisesRegex(ValueError, "Duplicate generated test name"):

                class CollidingChecks(IssueGraphTestCase):
                    _issues = synthetic_issues

                    def check_delta(
                        self,
                        issue_id: str,
                        base_graph: rdflib.Graph,
                        delta_graph: rdflib.Graph,
                    ) -> None:
                        pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            synthetic_issues = _write_synthetic_issues_repo(root)
            (root / "data/ext/pending/issue-BASE.ttl").write_text(
                "@prefix : <https://schema.org/> .\n", encoding="utf-8"
            )

            with self.assertRaisesRegex(ValueError, "Reserved issue selector"):

                class ReservedChecks(IssueGraphTestCase):
                    _issues = synthetic_issues

                    def check_delta(
                        self,
                        issue_id: str,
                        base_graph: rdflib.Graph,
                        delta_graph: rdflib.Graph,
                    ) -> None:
                        pass


if __name__ == "__main__":
    unittest.main()
