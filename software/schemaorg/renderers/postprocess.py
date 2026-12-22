"""Post-processors applied to rendered text right before it is written."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import re

import rdflib

from schemaorg.sdo_uri import SCHEMA_URL, SDO, SdoUri

PostProcessor = Callable[[str], str]


def graph_layers(graph: rdflib.Graph) -> frozenset[str]:
    """Vocabulary layer names present in ``graph`` (always includes ``core``)."""
    return frozenset({
        "core",
        *(
            layer
            for o in graph.objects(None, SDO.isPartOf)
            if isinstance(o, rdflib.URIRef)
            and (layer := SdoUri(o).layer()) is not None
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
    host = SCHEMA_URL.hostname or ""
    allowed_hosts = frozenset({
        host,
        *(f"{layer}.{host}" for layer in layers if layer and layer != "core"),
    })
    pattern = re.compile(
        rf"(?<![A-Za-z0-9+.-]){re.escape(protocol)}://([\w-]+(?:\.[\w-]+)*)"
    )

    def swap_match(match: re.Match[str]) -> str:
        if match.group(1).lower() not in allowed_hosts:
            return match.group(0)
        return f"{altprotocol}://{match.group(1)}"

    def swap(content: str) -> str:
        return pattern.sub(swap_match, content)

    return swap
