"""Release lifecycle domain: preconditions, changelog prep, metadata writes, and git release."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
import re
import subprocess

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, NEXT_VERSION, Releases
from schemaorg.progress import ProgressReporter
from schemaorg.release.changelog import (
    ChangelogData,
    collect_changes,
    find_baseline,
)
from schemaorg.release.git_repo import CmdRunner, GitRepo
from schemaorg.release.releases_html import insert_release_row_text
from schemaorg.tasks.compare_vocabulary import (
    CompareVocabularyTask,
    VocabularyDiffReport,
)
from schemaorg.version import Version

_PYPROJECT_REL: str = "software/pyproject.toml"
_RELEASES_HTML_REL: str = f"{Domain.DOCS}/releases.html"
_TOML_SECTION_RE: re.Pattern[str] = re.compile(
    r"^\s*(\[{1,2})\s*([A-Za-z0-9_.-]+)\s*\]{1,2}\s*(?:#.*)?$"
)
_PYPROJECT_VERSION_RE: re.Pattern[str] = re.compile(
    r'^(\s*version\s*=\s*)(["\'])[^"\']*\2(\s*(?:#.*)?(?:\r?\n)?)$'
)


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


def update_pyproject_version(pyproject_path: Path, new_version: str) -> None:
    """Update the [project] version field in software/pyproject.toml in place."""
    updated = _replace_pyproject_version(
        pyproject_path.read_text(encoding="utf-8"), new_version, pyproject_path
    )
    pyproject_path.write_text(updated, encoding="utf-8")


class ReleaseProcess:
    """Non-UI release workflow operating on a Schema.org Git checkout."""

    METADATA_FILES: tuple[str, ...] = (
        constants.VERSIONS_FILE,
        _PYPROJECT_REL,
        _RELEASES_HTML_REL,
    )

    def __init__(
        self,
        repo_root: Path,
        run_cmd: CmdRunner = subprocess.run,
    ) -> None:
        self.input_layout: InputLayout = InputLayout(repo_root)
        self.repo: GitRepo = GitRepo(repo_root, run_cmd=run_cmd)

    @cached_property
    def releases(self) -> Releases:
        return Releases(self.input_layout)

    @property
    def version_registry(self) -> Version:
        return self.releases.version

    @staticmethod
    def tag_name(new_version: str) -> str:
        return f"v{new_version}"

    def release_dir(self, new_version: str) -> Path:
        """Absolute path for new_version's release directory."""
        return self.releases.dir(new_version, must_exist=False)

    def release_dir_rel(self, new_version: str) -> str:
        return self.input_layout.relative_file(
            self.release_dir(new_version)
        ).as_posix()

    def release_files(self, new_version: str) -> tuple[str, ...]:
        return (*self.METADATA_FILES, self.release_dir_rel(new_version))

    def untracked_release_dirs(self) -> list[str]:
        """Return untracked release paths and dirs under data/releases/ (excluding next)."""
        rel_dir = self.input_layout.dir(Domain.RELEASE)
        rel_root = self.input_layout.relative_file(rel_dir).as_posix()
        next_rel = f"{rel_root}/{NEXT_VERSION}"
        found = {
            path
            for path in self.repo.untracked_paths(rel_root)
            if path != next_rel and not path.startswith(f"{next_rel}/")
        }
        if rel_dir.is_dir():
            prefix = f"{rel_root}/"
            tracked_children = {
                path.removeprefix(prefix).split("/", 1)[0]
                for path in self.repo.tracked_paths(rel_root)
                if path.startswith(prefix)
            }
            for child in rel_dir.iterdir():
                if (
                    child.is_dir()
                    and not child.is_symlink()
                    and child.name != NEXT_VERSION
                    and child.name not in tracked_children
                ):
                    found.add(f"{prefix}{child.name}")
        return sorted(found)

    def check_target_available(self, new_version: str) -> None:
        """Raise ValueError if the target git tag or release directory exists."""
        self.repo.validate_new_tag(self.tag_name(new_version))
        release_dir = self.release_dir(new_version)
        if release_dir.exists():
            rel = self.release_dir_rel(new_version)
            if self.repo.tracked_paths(rel):
                raise ValueError(
                    f"release directory {rel} already exists and is tracked in Git "
                    "(missing local release tag?)"
                )
            raise ValueError(
                f"release directory {rel} already exists on disk "
                f"(leftover from an earlier run? Clear with: rm -rf {rel})"
            )

    def prepare_changelog(
        self,
        new_version: str,
        release_date: str,
        progress: ProgressReporter,
    ) -> tuple[ChangelogData, str | None]:
        """Collect commits and vocabulary diff since the previous published release."""
        previous = self.releases.current().number()
        changes = collect_changes(self.repo, find_baseline(self.repo, previous))
        # Prefer checked-in 'next' release graph so external URI stubs match previous release.
        current_spec = "next" if self.releases.file().is_file() else "source"
        vocab_diff: VocabularyDiffReport | None = None
        skipped_note: str | None = None
        try:
            vocab_diff = CompareVocabularyTask(
                input_layout=self.input_layout,
                previous_spec=previous,
                current_spec=current_spec,
                exclude_layers=(),
                include_layers=(),
                show_names=True,
                show_triples=False,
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

    def apply_metadata(
        self, new_version: str, release_date: str, curated_row: str
    ) -> None:
        """Update versions.json, software/pyproject.toml, and docs/releases.html."""
        pyproject_path = self.input_layout.root_dir / _PYPROJECT_REL
        releases_html_path = self.input_layout.root_dir / _RELEASES_HTML_REL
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
        self.version_registry.add_version(new_version, release_date)
        pyproject_path.write_text(updated_pyproject, encoding="utf-8")
        releases_html_path.write_text(updated_html, encoding="utf-8")

    def commit_release(self, new_version: str) -> None:
        """Commit release files locally on the current branch (without tagging)."""
        self.repo.commit_files(
            self.release_files(new_version), f"Release {new_version}"
        )

    def push_branch(self, branch: str = "main") -> subprocess.CompletedProcess[str]:
        """Push branch (default main) to origin (without pushing any tag)."""
        return self.repo.push_branch(branch=branch)

    def tag_release(self, new_version: str) -> None:
        """Create an annotated v<ver> tag at HEAD locally (does not push)."""
        self.repo.create_tag(
            self.tag_name(new_version), f"Release {new_version}"
        )

    def push_tag(self, new_version: str) -> subprocess.CompletedProcess[str]:
        """Push annotated v<ver> tag to origin (triggers GitHub Release)."""
        return self.repo.push_tag(self.tag_name(new_version))
