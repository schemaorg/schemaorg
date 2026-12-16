"""Schema graph URI, HTTPS, namespace, and extension membership tests."""

from __future__ import annotations

import collections
from pathlib import Path
import unittest

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader, validate_schema_namespaces
from schemaorg.layout import Domain, InputLayout, Issues
from schemaorg.sdo_uri import SdoUri
from schemaorg.testing import SchemaGraphTestCase


class SchemaNamespaceTests(SchemaGraphTestCase):
    def test_graphsLoaded(self) -> None:
        self.assertGreater(
            len(self.rdflib_data),
            0,
            "Graph rdflib_data should have some triples in it.",
        )

    def test_schemaPrefixBinding(self) -> None:
        validate_schema_namespaces(self.rdflib_data)

    def test_termIn2PlusExtensions(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term (COUNT(?part) as ?count) WHERE {
                ?term <https://schema.org/isPartOf> ?part .
            }
            GROUP BY ?term
            HAVING (COUNT(?part) > 1)
            ORDER BY ?term
            """,
            error_message="Term partOf multiple extensions",
            row_pattern="Term %(term)s isPartOf %(count)s extensions",
        )

    def test_termIsHttps(self) -> None:
        self.assertNoMatch(
            """
            SELECT DISTINCT ?term WHERE {
                ?term ?p ?o .

                FILTER REGEX(STR(?term), "^http://([a-z0-9-]+\\\\.)?schema\\\\.org\\b")
            }
            ORDER BY ?term
            """,
            error_message="Term defined as http instead of https",
        )

    def test_targetNotHttps(self) -> None:
        self.assertNoMatch(
            """
            PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
            PREFIX schema: <https://schema.org/>

            SELECT ?term ?target WHERE {
                ?term schema:domainIncludes |
                      schema:rangeIncludes |
                      rdfs:subClassOf |
                      rdfs:subPropertyOf |
                      schema:supersededBy |
                      schema:inverseOf ?target .

                FILTER REGEX(STR(?target), "^http://([a-z0-9-]+\\\\.)?schema\\\\.org\\b")
            }
            ORDER BY ?term
            """,
            error_message="Term not defined as https://",
            row_pattern="Term '%(term)s' references term %(target)s as https",
        )

    def test_isPartOf(self) -> None:
        self.assertNoMatch(
            """
            PREFIX schema: <https://schema.org/>

            SELECT ?term ?partof WHERE {
                ?term schema:isPartOf ?partof .
                FILTER (?partof NOT IN (
                    <https://attic.schema.org>,
                    <https://auto.schema.org>,
                    <https://bib.schema.org>,
                    <https://health-lifesci.schema.org>,
                    <https://meta.schema.org>,
                    <https://pending.schema.org>
                ))
            }
            ORDER BY ?term
            """,
            error_message="Invalid isPartOf value errors",
            row_pattern="Term '%(term)s' has invalid isPartOf value '%(partof)s'",
        )

    def test_isPartOfMatchesFileDirectory(self) -> None:
        """Each TTL directory may only declare isPartOf matching its extension (none in core)."""
        layout = InputLayout(constants.PROJECT_ROOT)
        data_dir = layout.dir(Domain.DATA)
        files_by_dir: dict[str, list[Path]] = collections.defaultdict(list)
        for path in Issues(layout).get_ttl_files():
            files_by_dir[path.parent.name].append(path)

        self.assertTrue(files_by_dir, f"No TTL files found under {data_dir}")

        for subdir, dir_files in sorted(files_by_dir.items()):
            expected = (
                None
                if subdir == data_dir.name
                else SdoUri.for_layer(subdir).uri
            )
            with self.subTest(subdir=subdir):
                self.assertNoMatch(
                    """
                    PREFIX schema: <https://schema.org/>

                    SELECT ?term ?partof WHERE {
                        ?term schema:isPartOf ?partof .
                        FILTER (!BOUND(?expected) || ?partof != ?expected)
                    }
                    ORDER BY ?term ?partof
                    """,
                    graph=GraphLoader.load(dir_files),
                    init_bindings={"expected": expected} if expected else None,
                    error_message=f"Directory '{subdir}' has isPartOf not matching <{expected or ''}>",
                    row_pattern="Term '%(term)s' has isPartOf '<%(partof)s>'",
                )


if __name__ == "__main__":
    unittest.main()
