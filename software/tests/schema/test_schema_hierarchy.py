"""Schema graph type, property, enumeration, attic, and OWL hierarchy tests."""

from __future__ import annotations

import collections
import unittest

import rdflib

from schemaorg.testing import SchemaGraphTestCase


class SchemaHierarchyTests(SchemaGraphTestCase):
    def test_BaseTypeIsUnique(self) -> None:
        a_maps = self.getResults("SELECT ?term ?type WHERE { ?term a ?type . }")
        defined_types: dict[rdflib.term.Node, set[rdflib.term.Node]] = (
            collections.defaultdict(set)
        )

        datatype = rdflib.URIRef("http://www.w3.org/2000/01/rdf-schema#DataType")
        for a in a_maps:
            if a["type"] not in (rdflib.RDFS.Class, datatype):
                defined_types[a["term"]].add(a["type"])

        # Remove the single instance of (known) multiple inheritance.
        radiography = rdflib.URIRef("https://schema.org/Radiography")
        double_bases = [
            term
            for term, bases in defined_types.items()
            if len(bases) > 1 and term != radiography
        ]

        message = "\n" + "\n\t".join(
            f"{e} [{len(defined_types[e])} bases: {', '.join(str(b) for b in defined_types[e])}]"
            for e in double_bases
        )
        self.assertEqual(
            len(double_bases), 0, f"Types with multiple base types: {message}"
        )

    def test_BaseTypeExists(self) -> None:
        a_maps = self.getResults("SELECT ?term ?type WHERE { ?term a ?type . }")
        defined_types: dict[rdflib.term.Node, set[rdflib.term.Node]] = (
            collections.defaultdict(set)
        )
        for a in a_maps:
            defined_types[a["term"]].add(a["type"])

        # Establish the root of the tree at rdfs:DataType.
        datatype = rdflib.URIRef("http://www.w3.org/2000/01/rdf-schema#DataType")
        defined_types[rdflib.RDFS.Class].add(datatype)
        defined_types[rdflib.RDF.Property].add(datatype)

        def invalidRoots(
            t: rdflib.term.Node, seen: frozenset[rdflib.term.Node] = frozenset()
        ) -> list[str]:
            if t in seen:
                return [f"cycle at {t}"]
            if t not in defined_types:
                return [] if t == datatype else [str(t)]
            next_seen = seen | {t}
            return [
                bad
                for parent in sorted(defined_types[t], key=str)
                for bad in invalidRoots(parent, next_seen)
            ]

        non_datatype_derived = [
            f"{k} => {', '.join(bad)}"
            for k in sorted(defined_types, key=str)
            if (bad := invalidRoots(k))
        ]
        message = "\n" + "\n\t".join(non_datatype_derived)
        self.assertEqual(
            len(non_datatype_derived),
            0,
            f"Types that have an invalid base type: {message}",
        )

    def test_superTypesExist(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?super WHERE {
                ?term rdfs:subClassOf ?super .
                ?term rdf:type rdfs:Class .

                FILTER NOT EXISTS { ?super rdf:type rdfs:Class }

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER STRSTARTS(STR(?super), "https://schema.org/")

                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Types with nonexistent SuperTypes",
            row_pattern="Term '%(term)s' has nonexistent supertype: '%(super)s'",
        )

    def test_superPropertiesExist(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?super WHERE {
                ?term rdf:type rdf:Property .
                ?term rdfs:subPropertyOf ?super .

                FILTER NOT EXISTS { ?super rdf:type rdf:Property }

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER STRSTARTS(STR(?super), "https://schema.org/")

                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Property with non-existent SuperProperties",
            row_pattern="Term '%(term)s' has nonexistent super-property: '%(super)s'",
        )

    def test_superTypeInAttic(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?super WHERE {
                {
                    ?term rdfs:subClassOf ?super .
                }
                UNION
                {
                    ?term rdfs:subPropertyOf ?super .
                }
                ?super <https://schema.org/isPartOf> <https://attic.schema.org> .

                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Super-term in attic!",
            row_pattern="Term '%(term)s' is sub-term of %(super)s a term in attic",
        )

    def test_referenceTermInAttic(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?rel ?ref WHERE {
                VALUES ?rel {
                    <https://schema.org/domainIncludes>
                    <https://schema.org/rangeIncludes>
                    <https://schema.org/inverseOf>
                    <https://schema.org/supersededBy>
                }
                ?term ?rel ?ref .
                ?ref <https://schema.org/isPartOf> <https://attic.schema.org> .

                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Reference to attic term!",
            row_pattern="Term '%(term)s' makes a %(rel)s reference to %(ref)s, a term in attic",
        )

    @unittest.expectedFailure
    def test_EnumerationWithoutEnums(self) -> None:
        self.assertNoMatch(
            """
            PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

            SELECT ?term WHERE {
                ?term rdfs:subClassOf+ <https://schema.org/Enumeration> .

                FILTER NOT EXISTS { ?enum a ?term . }
                FILTER NOT EXISTS { ?term <https://schema.org/isPartOf> <https://attic.schema.org> . }
            }
            ORDER BY ?term
            """,
            error_message="Enumeration Type without Enumeration value",
            row_pattern="Enumeration '%(term)s' has no enumeration values",
        )

    def test_illegalOwlClassPropertyMixup(self) -> None:
        self.assertNoMatch(
            """
            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            SELECT ?term ?equivType WHERE {
                ?term owl:equivalentClass ?equivType .
                ?term owl:equivalentProperty ?equivType .
            }
            ORDER BY ?term
            """,
            error_message="Equivalence cannot hold for both Class and Property!",
            row_pattern="Term '%(term)s' is both equivalent Class and Property of %(equivType)s",
        )

        self.assertNoMatch(
            """
            PREFIX owl: <http://www.w3.org/2002/07/owl#>
            SELECT ?cls ?prop ?equivType WHERE {
                ?cls owl:equivalentClass ?equivType .
                ?prop owl:equivalentProperty ?equivType .
            }
            ORDER BY ?cls
            """,
            error_message="A type cannot be both equivalentClass and equivalentProperty!",
            row_pattern="Type '%(equivType)s' cannot be both an equivalent Class (with %(cls)s) and Property of (with %(prop)s)",
        )

    def test_properClassPropertyStructuring(self) -> None:
        self.assertNoMatch(
            """
            PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
            PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
            PREFIX owl: <http://www.w3.org/2002/07/owl#>

            SELECT ?term ?predicate ?target WHERE {
                VALUES (?type ?predicate) {
                    (rdfs:Class    rdfs:subPropertyOf)
                    (rdfs:Class    owl:equivalentProperty)
                    (rdf:Property  rdfs:subClassOf)
                    (rdf:Property  owl:equivalentClass)
                }

                {
                    ?term a ?type .
                    ?term ?predicate ?target .
                }
                UNION
                {
                    ?target a ?type .
                    ?term ?predicate ?target .
                }
            }
            ORDER BY ?term
            """,
            error_message="A type cannot be a Class (Property) and also be a subPropertyOf (subClassOf) or something!",
            row_pattern="'%(term)s' is %(predicate)s of %(target)s",
        )


if __name__ == "__main__":
    unittest.main()
