"""Schema graph property domainIncludes, rangeIncludes, inverseOf, and supersededBy tests."""

from __future__ import annotations

import unittest

from schemaorg.testing import SchemaGraphTestCase


class SchemaPropertyTests(SchemaGraphTestCase):
    def test_foundSixPlusInverseOf(self) -> None:
        results = self.getResults(
            "SELECT ?x ?y WHERE { ?x <https://schema.org/inverseOf> ?y }"
        )
        self.assertGreaterEqual(
            len(results),
            6,
            f"Six or more inverseOf expected. Found: {len(results)}",
        )

    def test_evenNumberOfInverseOf(self) -> None:
        results = self.getResults(
            "SELECT ?x ?y WHERE { ?x <https://schema.org/inverseOf> ?y }"
        )
        self.assertEqual(
            len(results) % 2,
            0,
            f"Even number of inverseOf triples expected. Found: {len(results)}",
        )

    def test_noSelfInverseOf(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?x ?y WHERE {
                ?x <https://schema.org/inverseOf> ?y .
                FILTER (?x = ?y) .
            }
            ORDER BY ?x
            """,
            error_message="inverseOf same property as itself",
            row_pattern="Term '%(x)s' is defined as inverseOf self",
        )

    def test_noSelfSupersededBy(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?x ?y WHERE {
                ?x <https://schema.org/supersededBy> ?y .
                FILTER (?x = ?y) .
            }
            """,
            error_message="Type should not be supersededBy itself",
        )

    def test_sameInverseAndSupersededByTarget(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?inverse ?super WHERE {
                ?term rdf:type rdf:Property .
                ?term <https://schema.org/inverseOf> ?inverse .
                ?term <https://schema.org/supersededBy> ?super .

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER(STR(?inverse) = STR(?super))
                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Types with inverseOf supersededBy shared target",
            row_pattern="Term '%(term)s' defined as inverseOf AND supersededBy %(inverse)s",
        )

    @unittest.expectedFailure  # autos
    def test_needlessDomainIncludes(self) -> None:
        # Check immediate subtypes don't declare same domainIncludes.
        self.assertNoMatch(
            """
            SELECT ?prop ?c1 ?c2 WHERE {
                ?prop <https://schema.org/domainIncludes> ?c1 .
                ?prop <https://schema.org/domainIncludes> ?c2 .
                ?c1 rdfs:subClassOf ?c2 .

                FILTER (?c1 != ?c2) .
                FILTER NOT EXISTS { ?prop <https://schema.org/isPartOf> <https://attic.schema.org> . }
                FILTER NOT EXISTS { ?c1 <https://schema.org/isPartOf> <https://attic.schema.org> . }
                FILTER NOT EXISTS { ?c2 <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?prop
            """,
            error_message="Subtype should not redeclare a domainIncludes of its parents",
            row_pattern="Property %(prop)s defining domain, %(c1)s, [which is subClassOf] %(c2)s unnecessarily",
        )

    @unittest.expectedFailure
    def test_needlessRangeIncludes(self) -> None:
        # Excuse URL as it is special, not best seen as a Text subtype.
        self.assertNoMatch(
            """
            SELECT ?prop ?c1 ?c2 WHERE {
                ?prop <https://schema.org/rangeIncludes> ?c1 .
                ?prop <https://schema.org/rangeIncludes> ?c2 .
                ?c1 rdfs:subClassOf ?c2 .

                FILTER (?c1 != ?c2) .
                FILTER (?c1 != <https://schema.org/URL>) .
                FILTER NOT EXISTS { ?prop <https://schema.org/isPartOf> <https://attic.schema.org> . }
                FILTER NOT EXISTS { ?c1 <https://schema.org/isPartOf> <https://attic.schema.org> . }
                FILTER NOT EXISTS { ?c2 <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?prop
            """,
            error_message="No subtype need redeclare a rangeIncludes of its parents",
            row_pattern="Property %(prop)s defining range, %(c1)s, [which is subclassOf] %(c2)s unnecessarily",
        )

    def test_validRangeIncludes(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?prop ?c1 WHERE {
                ?prop <https://schema.org/rangeIncludes> ?c1 .
                OPTIONAL {
                    ?c1 rdf:type ?c2 .
                    ?c1 rdf:type rdfs:Class .
                } .

                FILTER (!bound(?c2))
                FILTER NOT EXISTS { ?prop <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?prop
            """,
            error_message="RangeIncludes should define valid type",
            row_pattern="Property %(prop)s invalid rangeIncludes value: %(c1)s",
        )

    def test_validDomainIncludes(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?prop ?c1 WHERE {
                ?prop <https://schema.org/domainIncludes> ?c1 .
                OPTIONAL {
                    ?c1 rdf:type ?c2 .
                    ?c1 rdf:type rdfs:Class .
                } .

                FILTER (!BOUND(?c2))
                FILTER NOT EXISTS { ?prop <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?prop
            """,
            error_message="DomainIncludes should define valid type",
            row_pattern="Property %(prop)s invalid domainIncludes value: %(c1)s",
        )

    def test_propsWithoutDomain(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term WHERE {
                ?term a rdf:Property .
                FILTER NOT EXISTS { ?term <https://schema.org/domainIncludes> ?o . }
                FILTER NOT EXISTS { ?term <https://schema.org/supersededBy> ?o . }
            }
            ORDER BY ?term
            """,
            error_message="Property without domain extensions",
            row_pattern="Term '%(term)s' has no domainIncludes values",
        )

    def test_propsWithoutRange(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term WHERE {
                ?term a rdf:Property .
                FILTER NOT EXISTS { ?term <https://schema.org/rangeIncludes> ?o . }
                FILTER NOT EXISTS { ?term <https://schema.org/supersededBy> ?o . }
            }
            ORDER BY ?term
            """,
            error_message="Property without range extensions",
            row_pattern="Term '%(term)s' has no rangeIncludes values",
        )


if __name__ == "__main__":
    unittest.main()
