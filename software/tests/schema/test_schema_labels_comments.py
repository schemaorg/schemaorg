"""Schema graph rdfs:label and rdfs:comment formatting and cardinality tests."""

from __future__ import annotations

import logging
import unittest

import rdflib

from schemaorg.testing import SchemaGraphTestCase
from schemaorg import constants

log = logging.getLogger(__name__)
VOCABURI = constants.SCHEMA_URI


class SchemaLabelsAndCommentsTests(SchemaGraphTestCase):
    def test_simpleLabels(self) -> None:
        # Whitespace is tolerated, for now.
        # Non-definitional uses of rdfs:label are also flagged:
        # https://github.com/schemaorg/schemaorg/issues/1136
        self.assertNoMatch(
            """
            SELECT DISTINCT ?term ?label WHERE {
                ?term rdfs:label ?label
                FILTER REGEX(?label, '[^a-zA-Z0-9_ ]','i') .
            }
            ORDER BY ?term
            """,
            error_message="Some terms have complex labels (alphanumeric only please!)",
            row_pattern="term %(term)s has complex label: %(label)s",
        )

    def test_labelMatchesTermId(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?label WHERE {
                ?term rdfs:label ?label .

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER (!STRENDS(STR(?term), STR(?label)))
            }
            ORDER BY ?term
            """,
            error_message="Term should have matching rdfs:label",
            row_pattern="Term '%(term)s' has non-matching label: '%(label)s'",
        )

    def test_typeLabelCase(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?label WHERE {
                ?term rdf:type rdfs:Class .
                ?term rdfs:label ?label .

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER (!REGEX(STR(?label), '^[0-9]*[A-Z].*'))
            }
            ORDER BY ?term
            """,
            error_message="Type label does not start with [A-Z] char",
        )

    def test_propertyLabelCase(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?label WHERE {
                ?term rdf:type rdf:Property .
                ?term rdfs:label ?label .

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER (!REGEX(STR(?label), '^[0-9]*[a-z].*'))
            }
            ORDER BY ?term
            """,
            error_message="Property label not starting with [a-z] char",
        )

    def test_commentEndWithPeriod(self) -> None:
        self.assertNoMatch(
            """
            SELECT ?term ?com WHERE {
                ?term rdfs:comment ?com .

                FILTER STRSTARTS(STR(?term), "https://schema.org/")
                FILTER (!(REGEX(STR(?com), '[\\\\.\\\\)\\\\?]\\\\s*$') || REGEX(STR(?com), 'n\\\\* .*')))
            }
            ORDER BY ?term
            """,
            error_message="Comment without ending '.', ')' or '?' ",
        )

    def test_zeroCommentCount(self) -> None:
        query = f"""
            SELECT ?term ?comment WHERE {{
                ?term a ?type.
                FILTER NOT EXISTS {{ ?term rdfs:comment ?comment. }}
                FILTER (strStarts(str(?term), "{VOCABURI}"))
            }}
            ORDER BY ?term
        """
        results = list(self.rdflib_data.query(query))
        for row in results:
            assert isinstance(row, rdflib.query.ResultRow)
            log.warning("Term %s has no rdfs:comment value", row["term"])
        self.assertEqual(
            len(results),
            0,
            f"Found: {len(results)} term(s) without comment value",
        )

    def test_multiCommentCount(self) -> None:
        query = f"""
            SELECT ?term ?comment WHERE {{
                ?term a ?type;
                  rdfs:comment ?comment.
                FILTER (strStarts(str(?term), "{VOCABURI}"))
            }}
            GROUP BY ?term
            HAVING (count(DISTINCT ?comment) > 1)
            ORDER BY ?term
        """
        results = list(self.rdflib_data.query(query))
        msg_lines: list[str] = []
        if results:
            log.warning("Query was: %s", query)
            for row in results:
                assert isinstance(row, rdflib.query.ResultRow)
                log.warning(
                    "Term %s has rdfs:comment value %s", row["term"], row["comment"]
                )
                msg_lines.append(f"{row['term']}: {row['comment']}")
        self.assertEqual(
            len(results),
            0,
            f"Found: {len(results)} term(s) with multiple comment values:\n"
            + "\n\t".join(msg_lines),
        )


if __name__ == "__main__":
    unittest.main()
