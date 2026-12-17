from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import rdflib

from schemaorg import constants
from schemaorg.graph_loader import (
    GraphLoader,
    split_release_graphs,
    validate_schema_namespaces,
)
from schemaorg.layout import BASE_SCHEMA, Domain, InputLayout, Issues


class TestGraphLoader(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.layout = InputLayout(self.root)
        self.issues = Issues(self.layout)
        self.loader = GraphLoader()

    def test_load_no_files(self) -> None:
        self.assertEqual(len(self.loader.load([])), 0)

    def test_load_custom_namespaces_merged(self) -> None:
        data_dir = self.layout.dir(Domain.DATA)
        ext_dir = data_dir / "ext" / "pending"
        ext_dir.mkdir(parents=True, exist_ok=True)

        core_ttl = data_dir / "schema.ttl"
        core_ttl.write_text(
            "@prefix : <https://schema.org/> .\n"
            "@prefix custom1: <https://example.org/custom1#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ":Thing a rdfs:Class ;\n"
            '    custom1:prop "value1" .\n',
            encoding="utf-8",
        )

        issue_ttl = ext_dir / "issue-999.ttl"
        issue_ttl.write_text(
            "@prefix : <https://schema.org/> .\n"
            "@prefix custom2: <https://example.org/custom2#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ":SpecialThing a rdfs:Class ;\n"
            '    custom2:prop "value2" .\n',
            encoding="utf-8",
        )

        graph = self.loader.load(
            self.issues.get_ttl_files(issues=[BASE_SCHEMA, "999"])
        )
        ns = dict(graph.namespaces())
        self.assertEqual(set(ns), {"", "custom1", "custom2", "rdfs"})
        self.assertEqual(str(ns["custom1"]), "https://example.org/custom1#")
        self.assertEqual(str(ns["custom2"]), "https://example.org/custom2#")
        self.assertEqual(str(ns[""]), "https://schema.org/")

        thing_uri = rdflib.URIRef("https://schema.org/Thing")
        special_uri = rdflib.URIRef("https://schema.org/SpecialThing")
        self.assertIn((thing_uri, rdflib.RDF.type, rdflib.RDFS.Class), graph)
        self.assertIn((special_uri, rdflib.RDF.type, rdflib.RDFS.Class), graph)

    def test_load_issue_filtering(self) -> None:
        data_dir = self.layout.dir(Domain.DATA)
        ext_dir = data_dir / "ext" / "pending"
        ext_dir.mkdir(parents=True, exist_ok=True)

        core_ttl = data_dir / "schema.ttl"
        core_ttl.write_text(
            "@prefix : <https://schema.org/> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ":Core a rdfs:Class .\n",
            encoding="utf-8",
        )

        issue1 = ext_dir / "issue-1.ttl"
        issue1.write_text(
            "@prefix : <https://schema.org/> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ":Issue1Class a rdfs:Class .\n",
            encoding="utf-8",
        )

        issue2 = ext_dir / "issue-2.ttl"
        issue2.write_text(
            "@prefix : <https://schema.org/> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            ":Issue2Class a rdfs:Class .\n",
            encoding="utf-8",
        )

        g = self.loader.load(
            self.issues.get_ttl_files(issues=[BASE_SCHEMA, "1"])
        )
        core_uri = rdflib.URIRef("https://schema.org/Core")
        issue1_uri = rdflib.URIRef("https://schema.org/Issue1Class")
        issue2_uri = rdflib.URIRef("https://schema.org/Issue2Class")

        self.assertIn((core_uri, rdflib.RDF.type, rdflib.RDFS.Class), g)
        self.assertIn((issue1_uri, rdflib.RDF.type, rdflib.RDFS.Class), g)
        self.assertNotIn((issue2_uri, rdflib.RDF.type, rdflib.RDFS.Class), g)

        g_all = self.loader.load(self.issues.get_ttl_files())
        self.assertIn((core_uri, rdflib.RDF.type, rdflib.RDFS.Class), g_all)
        self.assertIn((issue1_uri, rdflib.RDF.type, rdflib.RDFS.Class), g_all)
        self.assertIn((issue2_uri, rdflib.RDF.type, rdflib.RDFS.Class), g_all)

    def test_load_parse_error_raises(self) -> None:
        data_dir = self.layout.dir(Domain.DATA)
        data_dir.mkdir(parents=True, exist_ok=True)
        bad_ttl = data_dir / "schema.ttl"
        bad_ttl.write_text("THIS IS NOT VALID TURTLE !!!", encoding="utf-8")

        with self.assertLogs(level="WARNING"):
            with self.assertRaises(Exception):
                self.loader.load(self.issues.get_ttl_files())

    def test_load_real_data_single_issue(self) -> None:
        real_issues = Issues(InputLayout(constants.PROJECT_ROOT))
        g = self.loader.load(
            real_issues.get_ttl_files(issues=[BASE_SCHEMA, "1062"])
        )

        self.assertGreater(len(g), 1000)
        ns = dict(g.namespaces())
        self.assertEqual(str(ns.get("")), "https://schema.org/")
        self.assertEqual(str(ns.get("dct")), "http://purl.org/dc/terms/")
        self.assertIn("cmns-cls", ns)
        self.assertIn("fibo-be-corp-corp", ns)

        plan_uri = rdflib.URIRef("https://schema.org/HealthInsurancePlan")
        self.assertIn((plan_uri, rdflib.RDF.type, rdflib.RDFS.Class), g)

    def test_rejects_schema_prefix_bound_to_other_uri(self) -> None:
        data_dir = self.layout.dir(Domain.DATA)
        data_dir.mkdir(parents=True, exist_ok=True)
        for wrong_uri in (
            "https://example.org/",
            "https://pending.schema.org/",
            "http://schema.org/",
        ):
            with self.subTest(wrong_uri=wrong_uri):
                ttl = data_dir / "bad_schema_prefix.ttl"
                ttl.write_text(
                    f"@prefix {constants.SCHEMA_PREFIX}: <{wrong_uri}> .\n"
                    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                    f"{constants.SCHEMA_PREFIX}:Thing a rdfs:Class .\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(
                    ValueError, "Invalid schema namespace binding"
                ):
                    self.loader.load([ttl])

    def test_rejects_schema_uri_bound_to_other_prefix(self) -> None:
        data_dir = self.layout.dir(Domain.DATA)
        data_dir.mkdir(parents=True, exist_ok=True)
        bad_ttl = data_dir / "bad_alias.ttl"
        bad_ttl.write_text(
            f"@prefix sdo: <{constants.SCHEMA_URI}> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "sdo:Thing a rdfs:Class .\n",
            encoding="utf-8",
        )
        good_ttl = data_dir / "good_schema.ttl"
        good_ttl.write_text(
            f"@prefix {constants.SCHEMA_PREFIX}: <{constants.SCHEMA_URI}> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            f"{constants.SCHEMA_PREFIX}:Person a rdfs:Class .\n",
            encoding="utf-8",
        )
        # Caught immediately even if a subsequent file binds schema: properly.
        with self.assertRaisesRegex(
            ValueError, "Invalid schema namespace binding"
        ):
            self.loader.load([bad_ttl, good_ttl])

    def test_split_release_graphs_promotes_default_prefix_to_schema(self) -> None:
        g = rdflib.Graph(bind_namespaces="none")
        g.parse(
            data=(
                f"@prefix : <{constants.SCHEMA_URI}> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":Thing a rdfs:Class .\n"
            ),
            format="turtle",
        )
        all_g, cur_g = split_release_graphs(g)
        self.assertEqual(
            str(dict(all_g.namespaces())[constants.SCHEMA_PREFIX]),
            constants.SCHEMA_URI,
        )
        self.assertNotIn("", dict(all_g.namespaces()))
        validate_schema_namespaces(all_g)
        validate_schema_namespaces(cur_g)


if __name__ == "__main__":
    unittest.main()
