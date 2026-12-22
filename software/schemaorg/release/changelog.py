"""Release changelog domain: Git commit classification and Jinja2 template rendering."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal

import jinja2

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, Releases
from schemaorg.progress import ProgressReporter
from schemaorg.release.git_repo import GitRepo
from schemaorg.tasks.compare_vocabulary import (
    CompareVocabularyTask,
    VocabularyDiffReport,
)

_PR_RE: re.Pattern[str] = re.compile(r"\s*\(#(\d+)\)\s*$")
_DATA_PREFIX: str = f"{Domain.DATA}/"
_RELEASES_PREFIX: str = f"{Domain.DATA}/{Domain.RELEASE}/"
_SEMANTIC_DATA_SUFFIXES: tuple[str, ...] = (".ttl", ".txt")
_CODE_PREFIXES: tuple[str, ...] = ("software/", f"{Domain.TEMPLATES}/", ".github/")

_JINJA_ENV: jinja2.Environment = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=jinja2.select_autoescape(["html.j2"]),
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
_JINJA_ENV.globals.update(
    repo_url="https://github.com/schemaorg/schemaorg",
    sitename=constants.SITENAME,
)


@dataclass(frozen=True)
class CommitChange:
    """Classified commit entry with precomputed display fields."""

    sha: str
    subject: str
    first_body_line: str
    pr_number: str | None
    data_files: tuple[str, ...]


@dataclass(frozen=True)
class ReleaseChanges:
    """Commits since the last release split into schema, infra, and docs/other."""

    baseline_sha: str
    head_sha: str
    schema_commits: tuple[CommitChange, ...]
    infra_commits: tuple[CommitChange, ...]
    other_commits: tuple[CommitChange, ...] = ()


@dataclass(frozen=True)
class ChangelogData:
    """Complete structured payload fed to release changelog templates."""

    previous_version: str
    next_version: str
    release_date: str
    changes: ReleaseChanges
    vocab_diff: VocabularyDiffReport | None = None


def find_baseline(repo: GitRepo, previous_version: str) -> str:
    """Locate baseline commit via v<prev> or legacy v<prev>-release tag."""
    sha = repo.resolve_tag(f"v{previous_version}") or repo.resolve_tag(
        f"v{previous_version}-release"
    )
    if sha is None:
        raise RuntimeError(
            f"Cannot locate baseline commit for release {previous_version} "
            f"(no v{previous_version} or v{previous_version}-release tag)"
        )
    return sha


def classify_commit(
    files: Sequence[str],
) -> tuple[Literal["schema", "infra", "other"], tuple[str, ...]]:
    """Classify paths into ('schema'|'infra'|'other', schema_files).

    Non-generated .ttl/.txt files under data/ win ('schema'); non-Markdown
    files under software/, templates/, or .github/ go to 'infra'; stats, docs,
    generated snapshots, and everything else go to 'other'.
    """
    data_files = tuple(
        path
        for path in files
        if path.startswith(_DATA_PREFIX)
        and not path.startswith(_RELEASES_PREFIX)
        and path.endswith(_SEMANTIC_DATA_SUFFIXES)
    )
    if data_files:
        return "schema", data_files
    if any(
        path.startswith(_CODE_PREFIXES) and not path.endswith(".md")
        for path in files
    ):
        return "infra", ()
    return "other", ()


def collect_changes(repo: GitRepo, baseline_sha: str) -> ReleaseChanges:
    """Collect and classify commits in <baseline_sha>..HEAD into three groups."""
    head_sha = repo.short_rev("HEAD")
    base_short = repo.short_rev(baseline_sha)

    buckets: dict[str, list[CommitChange]] = {
        "schema": [],
        "infra": [],
        "other": [],
    }

    for commit in repo.commits_since(baseline_sha):
        pr_match = _PR_RE.search(commit.subject)
        group, data_files = classify_commit(commit.files)
        first_line = commit.body.splitlines()[0].strip() if commit.body else ""
        buckets[group].append(
            CommitChange(
                sha=commit.sha,
                subject=_PR_RE.sub("", commit.subject).strip(),
                first_body_line=first_line,
                pr_number=pr_match.group(1) if pr_match else None,
                data_files=data_files,
            )
        )

    return ReleaseChanges(
        baseline_sha=base_short,
        head_sha=head_sha,
        schema_commits=tuple(buckets["schema"]),
        infra_commits=tuple(buckets["infra"]),
        other_commits=tuple(buckets["other"]),
    )


def prepare_changelog(
    repo: GitRepo,
    input_layout: InputLayout,
    new_version: str,
    release_date: str,
    progress: ProgressReporter,
) -> tuple[ChangelogData, str | None]:
    """Collect commits and vocabulary diff since the previous published release."""
    releases = Releases(input_layout)
    previous = releases.current().number()
    changes = collect_changes(repo, find_baseline(repo, previous))
    # Prefer checked-in 'next' release graph so external URI stubs match previous release.
    current_spec = "next" if releases.file().is_file() else "source"
    vocab_diff: VocabularyDiffReport | None = None
    skipped_note: str | None = None
    try:
        vocab_diff = CompareVocabularyTask(
            input_layout=input_layout,
            previous_spec=previous,
            current_spec=current_spec,
            exclude_layers=(),
            include_layers=(),
            progress=progress,
        ).run()
    except FileNotFoundError as exc:
        skipped_note = str(exc)

    data = ChangelogData(
        previous_version=previous,
        next_version=new_version,
        release_date=release_date,
        changes=changes,
        vocab_diff=vocab_diff,
    )
    return data, skipped_note


def render_changelog_brief(data: ChangelogData) -> str:
    """Render the frontier-model Markdown brief from ChangelogData."""
    return _JINJA_ENV.get_template("changelog_brief.md.j2").render(data=data)


def render_default_row(data: ChangelogData) -> str:
    """Render the starter docs/releases.html <tr> block from ChangelogData."""
    return _JINJA_ENV.get_template("changelog_row.html.j2").render(data=data)
