"""OWL/XML ontology renderer."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from xml.etree import ElementTree

from rdflib.term import URIRef

from schemaorg import constants
from schemaorg.markdown import Markdown
from schemaorg.model import SchemaProperty, SchemaTerm, SchemaType, Vocabulary
from schemaorg.sdo_uri import SDO, SdoUri
from schemaorg.version import VersionItem

NAMESPACES: dict[str, str] = {
    "xml:base": constants.SCHEMA_URI,
    "xmlns": constants.SCHEMA_URI,
    "xmlns:schema": constants.SCHEMA_URI,
    "xmlns:rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "xmlns:rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "xmlns:owl": "http://www.w3.org/2002/07/owl#",
    "xmlns:dcterms": "http://purl.org/dc/terms/",
    "xmlns:xsd": "http://www.w3.org/2001/XMLSchema#",
}

DEFAULTRANGES: frozenset[str] = frozenset(
    map(str, (SDO.Text, SDO.URL, SDO.Role))
)
DATATYPES: frozenset[str] = frozenset(
    map(
        str,
        (
            SDO.Boolean,
            SDO.Date,
            SDO.DateTime,
            SDO.Number,
            SDO.Float,
            SDO.Integer,
            SDO.Time,
        ),
    )
)


def _pretty_comment(text: str) -> ElementTree.Element[Any]:
    """XML comment framed with slash banners."""
    inner_text = f"/ {text}"
    bar = "/" * len(inner_text)
    return ElementTree.Comment(f"\n\t{bar}\n\t{inner_text}\n\t{bar}\n\n\t")


def _defined_by(uri: URIRef, layer: str) -> ElementTree.Element:
    root = SdoUri.for_layer(layer)
    return ElementTree.Element(
        "rdfs:isDefinedBy", {"rdf:resource": f"{root}/{SdoUri(uri).term_name()}"}
    )


def _append_label_comment(parent: ElementTree.Element, term: SchemaTerm) -> None:
    if term.comment is not None:
        parent.append(
            _text_element(
                "rdfs:comment",
                Markdown.parse(term.comment, wpre="/"),
                {"xml:lang": "en"},
            )
        )
    if term.label is not None:
        parent.append(_text_element("rdfs:label", term.label, {"xml:lang": "en"}))


def _text_element(
    tag: str, text: str, attrib: dict[str, str] | None = None
) -> ElementTree.Element:
    elem = ElementTree.Element(tag, attrib or {})
    elem.text = text
    return elem


def _union_element(tag: str, uris: Iterable[str]) -> ElementTree.Element:
    elem = ElementTree.Element(tag)
    cls_elem = ElementTree.SubElement(elem, "owl:Class")
    union = ElementTree.SubElement(
        cls_elem, "owl:unionOf", {"rdf:parseType": "Collection"}
    )
    for target in sorted(uris):
        ElementTree.SubElement(union, "owl:Class", {"rdf:about": target})
    return elem


class OwlRenderer:
    """OWL/XML ontology of the vocabulary."""

    def __init__(self, vocab: Vocabulary, version: VersionItem) -> None:
        self.vocab = vocab
        self.version = version

    def render(self) -> str:
        dom = self._create_dom()
        self._populate(dom)
        ElementTree.indent(dom, space="\t")
        return f"{ElementTree.tostring(dom, encoding='unicode', xml_declaration=True)}\n"

    def _create_dom(self) -> ElementTree.Element:
        dom = ElementTree.Element("rdf:RDF", dict(sorted(NAMESPACES.items())))

        version = self.version.number()
        version_date = self.version.date()
        banner = (
            f"Generated from Schema.org version: {version} released: {version_date}"
            if version_date
            else f"Generated from Schema.org version: {version}"
        )
        dom.append(_pretty_comment(banner))
        ont = ElementTree.SubElement(
            dom, "owl:Ontology", {"rdf:about": constants.SCHEMA_URI}
        )
        ont.append(
            _text_element(
                "owl:versionInfo",
                version,
                {"rdf:datatype": "http://www.w3.org/2001/XMLSchema#string"},
            )
        )
        ont.append(_text_element("rdfs:label", "Schema.org Vocabulary"))
        if version_date is not None:
            ont.append(
                _text_element(
                    "dcterms:modified",
                    version_date,
                    {"rdf:datatype": "http://www.w3.org/2001/XMLSchema#date"},
                )
            )
        dom.append(_pretty_comment("Definitions"))
        return dom

    def _populate(self, dom: ElementTree.Element) -> None:
        vocab = self.vocab

        dom.append(_pretty_comment("Class Definitions"))
        for uri in sorted(vocab.types, key=str):
            self._add_type(dom, vocab.types[uri])

        dom.append(_pretty_comment("Property Definitions"))
        for uri in sorted(vocab.properties, key=str):
            self._add_prop(dom, vocab.properties[uri])

        dom.append(_pretty_comment("Named Individuals Definitions"))
        for uri in sorted(vocab.enum_values, key=str):
            ev = vocab.enum_values[uri]
            self._add_named_individual(dom, ev, vocab.enumeration_parents(ev))
        for uri in sorted(vocab.datatypes.keys() - vocab.types.keys(), key=str):
            self._add_named_individual(dom, vocab.datatypes[uri])

    def _add_type(self, dom: ElementTree.Element, term: SchemaType) -> None:
        typ = ElementTree.SubElement(dom, "owl:Class", {"rdf:about": str(term.uri)})
        if SDO.DataType in term.rdf_types:
            ElementTree.SubElement(
                typ, "rdfs:subClassOf", {"rdf:resource": str(SDO.DataType)}
            )
        _append_label_comment(typ, term)
        for sup in term.supers:
            ElementTree.SubElement(typ, "rdfs:subClassOf", {"rdf:resource": str(sup)})
        typ.append(_defined_by(term.uri, self.vocab.layer(term.uri)))

    def _add_prop(self, dom: ElementTree.Element, term: SchemaProperty) -> None:
        ranges = [str(r) for r in term.rangeIncludes]
        datatype_only = bool(ranges) and all(r in DATATYPES for r in ranges)
        tag = "owl:DatatypeProperty" if datatype_only else "owl:ObjectProperty"
        prop = ElementTree.SubElement(dom, tag, {"rdf:about": str(term.uri)})
        _append_label_comment(prop, term)
        for sup in term.supers:
            ElementTree.SubElement(
                prop, "rdfs:subPropertyOf", {"rdf:resource": str(sup)}
            )
        for inv in term.inverseOf:
            ElementTree.SubElement(prop, "owl:inverseOf", {"rdf:resource": str(inv)})
        for rep in term.supersededBy:
            ElementTree.SubElement(
                prop, "schema:supersededBy", {"rdf:resource": str(rep)}
            )
        prop.append(_defined_by(term.uri, self.vocab.layer(term.uri)))

        if not datatype_only:
            ranges.extend(r for r in DEFAULTRANGES if r not in ranges)
        if term.domainIncludes:
            prop.append(
                _union_element("rdfs:domain", {str(d) for d in term.domainIncludes})
            )
        if ranges:
            prop.append(_union_element("rdfs:range", ranges))

    def _add_named_individual(
        self,
        dom: ElementTree.Element,
        term: SchemaTerm,
        rdf_types: Iterable[URIRef] = (),
    ) -> None:
        ind = ElementTree.SubElement(
            dom, "owl:NamedIndividual", {"rdf:about": str(term.uri)}
        )
        _append_label_comment(ind, term)
        ind.append(_defined_by(term.uri, self.vocab.layer(term.uri)))
        for parent in rdf_types:
            ElementTree.SubElement(ind, "rdf:type", {"rdf:resource": str(parent)})
