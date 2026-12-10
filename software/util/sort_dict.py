from __future__ import annotations

from typing import Any
from xml.etree import ElementTree

KEY_ORDER: tuple[str, ...] = ("@context", "@id", "@type")
_KEY_RANK: dict[str, int] = {k: i for i, k in enumerate(KEY_ORDER)}
_RDF_ABOUT = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about"
_RDF_RESOURCE = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource"


def sort_xml(xml_input: str) -> str:
    """Sort children of an XML document for deterministic output."""
    root = ElementTree.fromstring(xml_input)

    def get_key(elem: ElementTree.Element) -> tuple[str, str, str]:
        if about := (elem.get(_RDF_ABOUT) or elem.get("about")):
            return (about, "", "")
        tag = elem.tag
        if resource := (elem.get(_RDF_RESOURCE) or elem.get("resource")):
            return (tag, resource, "")
        return (tag, "", ElementTree.tostring(elem, encoding="unicode"))

    def recursive_sort(element: ElementTree.Element) -> None:
        if not len(element):
            return
        element[:] = sorted(element, key=get_key)
        for child in element:
            recursive_sort(child)

    recursive_sort(root)
    ElementTree.indent(root, space="\t")
    return f"{ElementTree.tostring(root, encoding='unicode', xml_declaration=True)}\n"


def universal_sort_key(item: tuple[str, Any]) -> tuple[int, str]:
    """Sort key for dictionary items (k, v)."""
    k, v = item
    if (rank := _KEY_RANK.get(k)) is not None:
        return (rank, k)
    if k.startswith("@"):
        return (len(KEY_ORDER), k)
    if isinstance(v, (str, bytes, bool, int, float)) or v is None:
        return (len(KEY_ORDER) + 1, k)
    return (len(KEY_ORDER) + 2, k)


def list_sort_key(item: Any) -> str:
    """Sort key for list items."""
    if isinstance(item, dict):
        return str(item.get("@id", item.get("@type", str(item))))
    return str(item)


def sort_dict(data: Any) -> Any:
    """Recursively sort dictionary keys and list elements for predictability."""
    if isinstance(data, dict):
        return {
            k: sort_dict(v)
            for k, v in sorted(data.items(), key=universal_sort_key)
        }
    if isinstance(data, list):
        return [sort_dict(i) for i in sorted(data, key=list_sort_key)]
    return data
