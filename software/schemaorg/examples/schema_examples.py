from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
import logging
from pathlib import Path
import re

from schemaorg.layout import InputLayout, Issues

IDPREFIX: str = "eg-"
NO_JSON_REGEXPS: tuple[re.Pattern[str], ...] = (
    re.compile("No JSON-?LD", re.I),
    re.compile("This example is in microdata only", re.I),
    re.compile("No Json example available", re.I),
    re.compile("microdata only", re.I),
)

ldscript_match: re.Pattern[str] = re.compile(
    r'[\s\S]*<\s*script\s+type="application\/ld\+json"\s*>(.*)<\s*\/script\s*>[\s\S]*',
    re.S,
)

log: logging.Logger = logging.getLogger(__name__)


class Example:
    """Representation of an example entry, with accessors for each format section.

    Every example carries the identifier authored in its file (``#eg-0487``,
    ``#eg-3617a``, ...); sequential ``eg-NNNN`` ones are zero-padded.
    """

    def __init__(
        self,
        terms: list[str],
        original_html: str,
        microdata: str,
        rdfa: str,
        jsonld: str,
        *,
        keyvalue: str,
        file: str = "<string>",
        filepos: int = 0,
        jsonld_offset: int | None = None,
    ) -> None:
        self.terms: list[str] = terms
        if not terms:
            log.info("No terms for ex: %s in file %s", filepos, file)
        self.original_html: str = original_html
        self.microdata: str = microdata
        self.rdfa: str = rdfa
        self.jsonld: str = jsonld
        self.jsonld_offset: int | None = jsonld_offset
        self.file: str = file
        self.filepos: int = filepos
        if not keyvalue:
            raise ValueError(
                f"Example {filepos} in file {file} "
                "has no identifier (add a unique '#id' token after 'TYPES:', "
                "e.g. 'TYPES: #eg-1234 Person')"
            )
        self.keyvalue: str = self.normalize_id(keyvalue)

    def __str__(self) -> str:
        terms_str = str(self.terms) if self.terms else "No Terms!"
        return (
            f"Example: \nTerms: {terms_str}"
            f"\nKeyvalue: {self.keyvalue}"
            f"\nOrigLen: {len(self.original_html)} MicroLen: {len(self.microdata)} "
            f"RdfaLen: {len(self.rdfa)} JsonLen: {len(self.jsonld)}"
            f"\nfile: {self.file}:{self.filepos}"
        )

    def getKey(self) -> str:
        return self.keyvalue

    def getHtml(self) -> str:
        return self.original_html

    def getMicrodata(self) -> str:
        return self.microdata

    def getRdfa(self) -> str:
        return self.rdfa

    def getJsonld(self) -> str:
        return self.jsonld

    def getJsonldRaw(self) -> str:
        jsondata: str = self.getJsonld().strip()
        if jsondata and (jsonmatch := ldscript_match.match(jsondata)):
            # extract json from within script tag
            jsondata = jsonmatch.group(1).strip()
        return jsondata

    def hasHtml(self) -> bool:
        return bool(self.original_html.strip())

    def hasMicrodata(self) -> bool:
        content: str = self.microdata.strip()
        return bool(content and "itemtype" in content and "itemprop" in content)

    def hasRdfa(self) -> bool:
        content: str = self.rdfa.strip()
        return bool(content and "typeof" in content and "property" in content)

    def hasJsonld(self) -> bool:
        """Return True if there is real JSON, and not a placehold comment in the JSON section."""
        json_content: str = self.getJsonldRaw()
        if not json_content:
            return False
        if any(reg.match(json_content) for reg in NO_JSON_REGEXPS):
            return False
        return "@type" in json_content

    def getIdNum(self) -> int:
        """Numeric part of a sequential ``eg-NNNN`` identifier, -1 for any other identifier."""
        idnum: int = -1
        if self.keyvalue.startswith(IDPREFIX):
            try:
                idnum = int(self.keyvalue.removeprefix(IDPREFIX))
            except (ValueError, TypeError):
                pass
        return idnum

    def serialize(self) -> str:
        termnames: str = ", ".join(self.terms)
        sections: list[str] = [
            f"TYPES: #{self.keyvalue} {termnames}\n",
            "PRE-MARKUP:",
            self.getHtml(),
            "MICRODATA:",
            self.getMicrodata(),
            "RDFA:",
            self.getRdfa(),
            "JSON:",
            self.getJsonld(),
        ]
        return "\n".join(sections)

    @staticmethod
    def formatId(val: int) -> str:
        return f"eg-{val:04d}"

    @classmethod
    def normalize_id(cls, raw_id: str) -> str:
        if raw_id.startswith(IDPREFIX):
            try:
                return cls.formatId(int(raw_id.removeprefix(IDPREFIX)))
            except ValueError:
                pass
        return raw_id


class SchemaExamples:
    """Immutable-by-convention collection of examples indexed by ID and term."""

    def __init__(self, examples: Iterable[Example]) -> None:
        self._examples: dict[str, Example] = {}
        self._by_term: dict[str, list[str]] = {}
        for example in examples:
            keyvalue: str = example.keyvalue
            previous: Example | None = self._examples.get(keyvalue)
            if previous is not None:
                raise ValueError(
                    f"Duplicate example identifier '{keyvalue}' in {example.file}, "
                    f"already defined in {previous.file}"
                )
            self._examples[keyvalue] = example
            for term in example.terms:
                mapped_ids = self._by_term.setdefault(term, [])
                if keyvalue not in mapped_ids:
                    mapped_ids.append(keyvalue)

    @classmethod
    def _load(
        cls, entries: Sequence[tuple[str | Path, str | None]]
    ) -> SchemaExamples:
        from schemaorg.examples.schema_example_parser import SchemaExampleParser

        if not entries:
            return cls(())
        log.info("Loading examples from %d files", len(entries))
        parsed = [
            example
            for path, source in entries
            for example in SchemaExampleParser.from_file(path, source=source)
        ]
        instance = cls(parsed)
        log.info("Loaded %d examples", len(instance))
        return instance

    @classmethod
    def from_files(cls, files: Iterable[str | Path]) -> SchemaExamples:
        return cls._load([(f, None) for f in files])

    @classmethod
    def from_layout(cls, input_layout: InputLayout) -> SchemaExamples:
        return cls._load([
            (f, input_layout.relative_file(f).as_posix())
            for f in Issues(input_layout).get_example_files()
        ])

    def __len__(self) -> int:
        return len(self._examples)

    def examplesForTerm(self, term: str) -> list[Example]:
        examples = [
            ex
            for e in self._by_term.get(term, ())
            if (ex := self._examples.get(e))
        ]
        return sorted(examples, key=lambda x: x.keyvalue)

    def allExamples(self) -> Collection[Example]:
        return self._examples.values()
