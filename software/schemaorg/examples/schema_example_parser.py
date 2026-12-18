from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import re

from schemaorg.examples.schema_examples import Example

_LDSCRIPT_OPEN_RE: re.Pattern[str] = re.compile(
    r'<\s*script\s+type="application/ld\+json"\s*>'
)
_EGID_RE: re.Pattern[str] = re.compile(r"#(\S+)\s+")
_BLOCK_RE: re.Pattern[str] = re.compile(
    r"(?m)^TYPES:(?P<header>[^\n]*)(?:\n(?P<body>.*?))?(?=^TYPES:|\Z)", re.S
)
_SECTION_RE: re.Pattern[str] = re.compile(
    r"(?m)^(PRE-MARKUP|MICRODATA|RDFA|JSON):"
)
_TRAILING_WS_RE: re.Pattern[str] = re.compile(r"(?m)[ \t]+$")
_MULTI_BLANK_RE: re.Pattern[str] = re.compile(r"\n{3,}")


class SchemaExampleParser(Iterator[Example]):
    """Iterator parsing Schema.org example blocks from text in two layers:
    file/block structure (_BLOCK_RE, _SECTION_RE) and per-language sections.
    """

    def __init__(self, content: str, *, source: str = "<string>") -> None:
        self._content: str = content
        self._source: str = source
        self._iter: Iterator[Example] = self._parse()

    @classmethod
    def from_file(
        cls, path: str | Path, *, source: str | None = None
    ) -> SchemaExampleParser:
        file_path = str(path).removeprefix("file://")
        return cls(
            Path(file_path).read_text(encoding="utf-8"),
            source=file_path if source is None else source,
        )

    def __iter__(self) -> Iterator[Example]:
        return self

    def __next__(self) -> Example:
        return next(self._iter)

    # -- Layer 1: overall file & block structure --------------------------

    def _parse_header(self, header: str, filepos: int) -> tuple[str, list[str]] | None:
        ids = _EGID_RE.findall(header)
        terms = [t.strip() for t in _EGID_RE.sub("", header).split(",") if t.strip()]
        if any("@@" in t or "FakeEntryNeeded" in t for t in terms):
            return None
        if not ids:
            raise ValueError(
                f"Example {filepos} in file {self._source} has no identifier "
                "(add a unique '#id' token after 'TYPES:', e.g. 'TYPES: #eg-1234 Person')"
            )
        return Example.normalize_id(ids[-1]), terms

    @staticmethod
    def _split_sections(body: str, body_line: int) -> dict[str, tuple[str, int]]:
        matches = list(_SECTION_RE.finditer(body))
        return {
            m.group(1): (
                body[m.end() : matches[i + 1].start() if i + 1 < len(matches) else len(body)],
                body_line + body.count("\n", 0, m.start()),
            )
            for i, m in enumerate(matches)
        }

    # -- Layer 2: individual representation languages ---------------------

    @staticmethod
    def _clean_section(section: tuple[str, int] | None) -> str:
        if section is None:
            return ""
        body = _MULTI_BLANK_RE.sub("\n\n", _TRAILING_WS_RE.sub("", section[0]).strip("\n"))
        return f"\n{body}\n" if body else "\n"

    @classmethod
    def _parse_jsonld(cls, section: tuple[str, int] | None) -> tuple[str, int | None]:
        if section is None:
            return "", None
        raw, start_line = section
        m = _LDSCRIPT_OPEN_RE.search(raw)
        offset = start_line + raw.count("\n", 0, m.start()) if m else None
        return cls._clean_section(section), offset

    def _parse(self) -> Iterator[Example]:
        seen_ids: set[str] = set()
        for filepos, match in enumerate(_BLOCK_RE.finditer(self._content), 1):
            parsed = self._parse_header(match.group("header").rstrip(), filepos)
            if parsed is None:
                continue
            keyvalue, terms = parsed
            if keyvalue in seen_ids:
                raise ValueError(
                    f"Example {filepos} in file {self._source} "
                    f"has duplicate identifier: '{keyvalue}'"
                )
            seen_ids.add(keyvalue)

            body = match.group("body") or ""
            body_line = self._content.count("\n", 0, match.start("body")) + 1 if body else 1
            sections = self._split_sections(body, body_line)
            jsonld, jsonld_offset = self._parse_jsonld(sections.get("JSON"))
            yield Example(
                terms=terms,
                original_html=self._clean_section(sections.get("PRE-MARKUP")),
                microdata=self._clean_section(sections.get("MICRODATA")),
                rdfa=self._clean_section(sections.get("RDFA")),
                jsonld=jsonld,
                keyvalue=keyvalue,
                file=self._source,
                filepos=filepos,
                jsonld_offset=jsonld_offset,
            )
