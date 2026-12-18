from __future__ import annotations

import io
import json
import re
from typing import Any
from xml.etree import ElementTree

KEY_ORDER: tuple[str, ...] = ("@context", "@id", "@type")
_KEY_RANK: dict[str, int] = {k: i for i, k in enumerate(KEY_ORDER)}
_RDF_ABOUT = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about"
_RDF_RESOURCE = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource"
_GENERATED_NS_RE: re.Pattern[str] = re.compile(r"^ns\d+$")


def sort_xml(xml_input: str) -> str:
    """Sort children of an XML document bottom-up, preserving namespace prefixes."""
    root: ElementTree.Element | None = None
    # shortcut: xml.etree.ElementTree has no per-call namespace map; snapshot and
    # restore _namespace_map so prefixes from one document do not leak to later calls.
    ns_map: dict[str, str] = getattr(ElementTree, "_namespace_map")
    saved_ns_map = ns_map.copy()
    try:
        for event, payload in ElementTree.iterparse(
            io.StringIO(xml_input), events=("start", "start-ns")
        ):
            if event == "start-ns":
                prefix, uri = payload
                if not _GENERATED_NS_RE.fullmatch(prefix):
                    ElementTree.register_namespace(prefix, uri)
            elif root is None:
                root = payload
        assert root is not None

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
            for child in element:
                recursive_sort(child)
            element[:] = sorted(element, key=get_key)

        recursive_sort(root)
        ElementTree.indent(root, space="\t")
        return f"{ElementTree.tostring(root, encoding='unicode', xml_declaration=True)}\n"
    finally:
        ns_map.clear()
        ns_map.update(saved_ns_map)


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


def list_sort_key(item: Any) -> tuple[str, str]:
    """Deterministic sort key for already-canonicalized list items."""
    canonical = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    if isinstance(item, dict):
        primary = str(item.get("@id", item.get("@type", canonical)))
        return (primary, canonical)
    return (str(item), canonical)


def sort_dict(data: Any) -> Any:
    """Recursively sort dictionary keys and list elements bottom-up."""
    if isinstance(data, dict):
        return {
            k: sort_dict(v)
            for k, v in sorted(data.items(), key=universal_sort_key)
        }
    if isinstance(data, list):
        return sorted((sort_dict(i) for i in data), key=list_sort_key)
    return data
