"""Release metadata writers: versions.json, software/pyproject.toml, and docs/releases.html."""

from __future__ import annotations

from pathlib import Path
import re

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout

_PYPROJECT_REL: str = "software/pyproject.toml"
_RELEASES_HTML_REL: str = f"{Domain.DOCS}/releases.html"
METADATA_FILES: tuple[str, ...] = (
    constants.VERSIONS_FILE,
    _PYPROJECT_REL,
    _RELEASES_HTML_REL,
)

_TR_ROW_RE: re.Pattern[str] = re.compile(
    r"<tr(?:\s[^<>]*)?>(?:(?!</tr>).)*</tr>", re.IGNORECASE | re.DOTALL
)
_TBODY_INSERT_RE: re.Pattern[str] = re.compile(
    r'<tbody class="release-list">[ \t]*\n(?:\s*<!--.*?-->[ \t]*\n)*'
)
_TOML_SECTION_RE: re.Pattern[str] = re.compile(
    r"^\s*(\[{1,2})\s*([A-Za-z0-9_.-]+)\s*\]{1,2}\s*(?:#.*)?$"
)
_PYPROJECT_VERSION_RE: re.Pattern[str] = re.compile(
    r'^(\s*version\s*=\s*)(["\'])[^"\']*\2(\s*(?:#.*)?(?:\r?\n)?)$'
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


def insert_release_row_text(
    content: str, row_html: str, source: Path | str = "docs/releases.html"
) -> str:
    """Return releases.html content with a curated <tr> block prepended."""
    trimmed = validate_release_row(row_html)
    match = _TBODY_INSERT_RE.search(content)
    if match is None:
        raise ValueError(
            'Could not find <tbody class="release-list"> '
            f"insertion marker in {source}"
        )
    idx = match.end()
    return f"{content[:idx]}\n{trimmed}\n\n{content[idx:].lstrip()}"


def insert_release_row(releases_html_path: Path, row_html: str) -> None:
    """Prepend a curated <tr> release block to the table in docs/releases.html."""
    content = releases_html_path.read_text(encoding="utf-8")
    updated = insert_release_row_text(content, row_html, source=releases_html_path)
    releases_html_path.write_text(updated, encoding="utf-8")


def _replace_pyproject_version(
    text: str, new_version: str, source: Path | str
) -> str:
    """Return pyproject.toml text with [project] version replaced."""
    lines = text.splitlines(keepends=True)
    in_project = False
    for idx, line in enumerate(lines):
        section = _TOML_SECTION_RE.match(line)
        if section is not None:
            in_project = section.group(1) == "[" and section.group(2) == "project"
            continue
        if in_project and (match := _PYPROJECT_VERSION_RE.match(line)) is not None:
            quote = match.group(2)
            lines[idx] = f"{match.group(1)}{quote}{new_version}{quote}{match.group(3)}"
            return "".join(lines)
    raise ValueError(f"Could not find [project] version field in {source}")


def apply_metadata(
    input_layout: InputLayout,
    new_version: str,
    release_date: str,
    curated_row: str,
) -> None:
    """Update versions.json, software/pyproject.toml, and docs/releases.html."""
    pyproject_path = input_layout.root_dir / _PYPROJECT_REL
    releases_html_path = input_layout.root_dir / _RELEASES_HTML_REL
    # Validate and render text edits before mutating versions.json.
    updated_pyproject = _replace_pyproject_version(
        pyproject_path.read_text(encoding="utf-8"),
        new_version,
        pyproject_path,
    )
    updated_html = insert_release_row_text(
        releases_html_path.read_text(encoding="utf-8"),
        curated_row,
        source=releases_html_path,
    )
    input_layout.version().add_version(new_version, release_date)
    pyproject_path.write_text(updated_pyproject, encoding="utf-8")
    releases_html_path.write_text(updated_html, encoding="utf-8")
