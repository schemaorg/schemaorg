"""Vocabulary term-count renderer (JSON and JSONP)."""

from __future__ import annotations

from collections.abc import Mapping
import functools
import json
from types import MappingProxyType

from schemaorg.model import Vocabulary
from schemaorg.version import VersionItem


class CountsRenderer:
    """Term counts per kind, as JSON and as the JSONP snippet used by the docs."""

    def __init__(self, vocab: Vocabulary, version: VersionItem) -> None:
        self.vocab = vocab
        self.version = version

    @functools.cached_property
    def counts(self) -> Mapping[str, int | str]:
        return MappingProxyType({
            **self.vocab.term_counts(),
            "schemaorgversion": self.version.number(),
        })

    def json(self) -> str:
        return json.dumps(dict(self.counts), sort_keys=True)

    def jsonp(self) -> str:
        return f"\n    COUNTS = '{self.json()}';\n\n    insertschemacounts ( COUNTS );\n    "
