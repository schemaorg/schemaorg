"""Post-processors applied to rendered text right before it is written."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import re

import rdflib

from schemaorg.sdo_uri import SDO, SdoUri

PostProcessor = Callable[[str], str]


def graph_layers(graph: rdflib.Graph) -> frozenset[str]:
    """Vocabulary layer names present in ``graph`` (always includes ``core``)."""
    return frozenset({
        "core",
        *(
            SdoUri(o).layer()
            for o in graph.objects(None, SDO.isPartOf)
            if isinstance(o, rdflib.URIRef) and SdoUri(o).is_sdo()
        ),
    })


def protocol_swap(
    layers: Iterable[str] = (),
    protocol: str = "https",
    altprotocol: str = "http",
) -> PostProcessor:
    """Returns a post-processor rewriting the scheme of vocabulary schema.org URIs.

    Rewrites the root schema.org host and subdomains listed in ``layers``;
    all other subdomains (such as website hosts) are left as authored.
    """
    allowed = frozenset({"core", *layers})
    pattern = re.compile(rf"{re.escape(protocol)}://([\w-]+(?:\.[\w-]+)*)")

    def swap_match(match: re.Match[str]) -> str:
        uri = SdoUri(match.group(0))
        if not uri.is_sdo() or uri.layer() not in allowed:
            return match.group(0)
        return f"{altprotocol}://{match.group(1)}"

    def swap(content: str) -> str:
        return pattern.sub(swap_match, content)

    return swap
