from collections.abc import Sequence
from pathlib import Path
import re

from schemaorg.layout.domain import Domain
from schemaorg.layout.input_layout import InputLayout

BASE_SCHEMA: str = "BASE"
ALL_ISSUES: tuple[str, ...] = (BASE_SCHEMA, "*")
_RESERVED_TOKENS: frozenset[str] = frozenset(ALL_ISSUES)
_ISSUE_RE: re.Pattern[str] = re.compile(
    r"^issue-(.+?)(?:-examples\.txt|\.ttl)$", re.IGNORECASE
)


def _issue_id(path: Path) -> str | None:
    match = _ISSUE_RE.match(path.name)
    if match is None:
        return None
    issue_id = match.group(1)
    if issue_id.upper() in _RESERVED_TOKENS:
        raise ValueError(
            f"Reserved issue selector token used as issue ID: {issue_id!r} ({path.name})"
        )
    return issue_id


class Issues:
    """
    Builder class for determining which files should be loaded to construct
    the schema.org graph and examples.
    """

    def __init__(self, input_layout: InputLayout) -> None:
        self.input_layout = input_layout

    def get_issue_numbers(self) -> list[str]:
        """Returns a sorted list of all existing issue numbers found in the data."""
        issue_files = self.input_layout.files(Domain.DATA, ["ext/*/*"])
        issue_numbers = {
            issue_id
            for f in issue_files
            if f.is_file() and (issue_id := _issue_id(f)) is not None
        }
        return sorted(issue_numbers)

    def get_ttl_files(self, issues: Sequence[str] = ALL_ISSUES) -> list[Path]:
        """Returns TTL files matching ``issues`` (case-insensitive filenames).

        Base files (``data/*.ttl`` and non-issue ``data/ext/*/*.ttl``) are only
        included when ``BASE_SCHEMA`` is in ``issues``. Pass ``"*"`` to select
        all issue files; the default ``ALL_ISSUES`` includes both.
        """
        return self._get_files(".ttl", issues)

    def get_example_files(
        self, issues: Sequence[str] = ALL_ISSUES
    ) -> list[Path]:
        """Returns ``*examples.txt`` files matching ``issues`` (case-insensitive filenames).

        Base files (``data/*examples.txt`` and non-issue
        ``data/ext/*/*examples.txt``) are only included when ``BASE_SCHEMA`` is
        in ``issues``. Pass ``"*"`` to select all issue files; the default
        ``ALL_ISSUES`` includes both.
        """
        return self._get_files("examples.txt", issues)

    def _get_files(self, suffix: str, issues: Sequence[str]) -> list[Path]:
        if isinstance(issues, str):
            raise TypeError("issues must be a sequence of issue IDs, not str")
        wanted = set(issues)
        include_base = BASE_SCHEMA in wanted
        include_all = "*" in wanted
        root_files = self._matching_files("*", suffix) if include_base else []
        ext_files = self._matching_files("ext/*/*", suffix)

        def _selected(path: Path) -> bool:
            if (issue_id := _issue_id(path)) is not None:
                return include_all or issue_id in wanted
            return include_base

        return root_files + [path for path in ext_files if _selected(path)]

    def _matching_files(self, pattern: str, suffix: str) -> list[Path]:
        return [
            f
            for f in self.input_layout.files(Domain.DATA, [pattern])
            if f.is_file() and f.name.lower().endswith(suffix)
        ]
