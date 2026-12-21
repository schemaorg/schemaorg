from __future__ import annotations

import unittest
from xml.etree import ElementTree

from util.sort_dict import sort_dict, sort_xml


class TestSortDictAndXml(unittest.TestCase):
    def test_sort_dict_is_deterministic_bottom_up_and_breaks_ties(self) -> None:
        doc_a = {
            "items": [
                {"@type": "Role", "b": 2, "a": 1},
                {"@type": "Role", "a": 1, "b": 1},
                {"z": [3, 1, 2], "a": "x"},
                {"a": "x", "z": [2, 3, 1]},
            ]
        }
        doc_b = {
            "items": [
                {"a": "x", "z": [1, 2, 3]},
                {"@type": "Role", "b": 1, "a": 1},
                {"z": [2, 1, 3], "a": "x"},
                {"@type": "Role", "a": 1, "b": 2},
            ]
        }
        self.assertEqual(sort_dict(doc_a), sort_dict(doc_b))
        sorted_items = sort_dict(doc_a)["items"]
        self.assertEqual(sorted_items[0]["b"], 1)
        self.assertEqual(sorted_items[1]["b"], 2)

    def test_sort_xml_preserves_namespace_prefixes_and_sorts_bottom_up(
        self,
    ) -> None:
        xml_a = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
            ' xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"'
            ' xmlns:schema="https://schema.org/">'
            '<rdfs:Class rdf:about="https://schema.org/B">'
            "<rdfs:label>B</rdfs:label>"
            "<schema:note><item>2</item><item>1</item></schema:note>"
            "</rdfs:Class>"
            '<rdfs:Class rdf:about="https://schema.org/A">'
            "<schema:note><item>1</item><item>2</item></schema:note>"
            "<rdfs:label>A</rdfs:label>"
            "</rdfs:Class>"
            "</rdf:RDF>"
        )
        xml_b = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
            ' xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"'
            ' xmlns:schema="https://schema.org/">'
            '<rdfs:Class rdf:about="https://schema.org/A">'
            "<rdfs:label>A</rdfs:label>"
            "<schema:note><item>2</item><item>1</item></schema:note>"
            "</rdfs:Class>"
            '<rdfs:Class rdf:about="https://schema.org/B">'
            "<schema:note><item>1</item><item>2</item></schema:note>"
            "<rdfs:label>B</rdfs:label>"
            "</rdfs:Class>"
            "</rdf:RDF>"
        )
        out_a = sort_xml(xml_a)
        out_b = sort_xml(xml_b)
        self.assertEqual(out_a, out_b)
        self.assertIn('xmlns:schema="https://schema.org/"', out_a)
        self.assertIn('xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"', out_a)
        self.assertNotIn("ns0:", out_a)
        self.assertNotIn("ns1:", out_a)
        leaked = ElementTree.tostring(
            ElementTree.Element("{https://schema.org/}Thing"), encoding="unicode"
        )
        self.assertNotIn("schema:", leaked)


if __name__ == "__main__":
    unittest.main()
