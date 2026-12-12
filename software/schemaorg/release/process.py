"""Release lifecycle domain: preconditions, changelog prep, metadata writes, and git release."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
import re
import subprocess

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, Releases
from schemaorg.progress import ProgressReporter
from schemaorg.release.changelog import (
    ChangelogData,
    collect_changes,
    find_baseline,
)
from schemaorg.release.git_repo import CmdRunner, GitRepo
from schemaorg.release.releases_html import insert_release_row
from schemaorg.tasks.compare_vocabulary import (
    CompareVocabularyTask,
    VocabularyDiffReport,
)
from schemaorg.version import Version

_PYPROJECT_REL: str = "software/pyproject.toml"
_RELEASES_HTML_REL: str = f"{Domain.DOCS}/releases.html"


def update_pyproject_version(pyproject_path: Path, new_version: str) -> None:
    """Update the [project] version field in software/pyproject.toml in place."""
    lines = pyproject_path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_project = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        elif in_project and re.match(r'^version\s*=\s*"[^"]*"', stripped):
            lines[idx] = f'version = "{new_version}"\n'
            pyproject_path.write_text("".join(lines), encoding="utf-8")
            return
    raise ValueError(
        f"Could not find [project] version field in {pyproject_path}"
    )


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

    def check_target_available(self, new_version: str) -> None:
        """Raise ValueError if the target git tag or release directory exists."""
        self.repo.validate_new_tag(self.tag_name(new_version))
        release_dir = self.release_dir(new_version)
        if release_dir.exists():
            raise ValueError(f"release directory {release_dir} already exists")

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
        self.version_registry.add_version(new_version, release_date)
        update_pyproject_version(
            self.input_layout.root_dir / _PYPROJECT_REL, new_version
        )
        insert_release_row(
            self.input_layout.root_dir / _RELEASES_HTML_REL, curated_row
        )

    def commit_release(self, new_version: str) -> None:
        """Commit release files locally on the current branch (without tagging)."""
        self.repo.commit_files(
            self.release_files(new_version), f"Release {new_version}"
        )

    def push_branch(self) -> subprocess.CompletedProcess[str]:
        """Push HEAD to origin (without pushing any tag)."""
        return self.repo.push_branch()

    def tag_release(self, new_version: str) -> None:
        """Create an annotated v<ver> tag at HEAD locally (does not push)."""
        self.repo.create_tag(
            self.tag_name(new_version), f"Release {new_version}"
        )

    def push_tag(self, new_version: str) -> subprocess.CompletedProcess[str]:
        """Push annotated v<ver> tag to origin (triggers GitHub Release)."""
        return self.repo.push_tag(self.tag_name(new_version))
