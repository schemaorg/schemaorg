"""Row insertion and basic wrapper check for docs/releases.html."""

from __future__ import annotations

from pathlib import Path
import re

_TR_ROW_RE: re.Pattern[str] = re.compile(
    r"<tr(?:\s[^<>]*)?>(?:(?!</tr>).)*</tr>", re.IGNORECASE | re.DOTALL
)
_TBODY_INSERT_RE: re.Pattern[str] = re.compile(
    r'<tbody class="release-list">[ \t]*\n(?:\s*<!--.*?-->[ \t]*\n)*'
)


# TODO: Replace this basic regex wrapper check with an html.parser.HTMLParser
# validator (enforcing balanced tags, safe tag/href allowlists, and rejecting
# comments/event handlers) for stronger robustness on edited rows.
def validate_release_row(row_html: str) -> str:
    """Return a stripped <tr>...</tr> block or raise ValueError."""
    trimmed = row_html.strip()
    if not _TR_ROW_RE.fullmatch(trimmed):
        raise ValueError("Changelog entry must be a <tr>...</tr> block")
    return trimmed


def insert_release_row(releases_html_path: Path, row_html: str) -> None:
    """Prepend a curated <tr> release block to the table in docs/releases.html."""
    trimmed = validate_release_row(row_html)
    content = releases_html_path.read_text(encoding="utf-8")
    match = _TBODY_INSERT_RE.search(content)
    if match is None:
        raise ValueError(
            'Could not find <tbody class="release-list"> '
            f"insertion marker in {releases_html_path}"
        )
    idx = match.end()
    updated = f"{content[:idx]}\n{trimmed}\n\n{content[idx:].lstrip()}"
    releases_html_path.write_text(updated, encoding="utf-8")
