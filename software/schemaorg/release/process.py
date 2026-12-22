"""Release lifecycle domain: preconditions and git release helpers."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
import subprocess

from schemaorg.layout import Domain, InputLayout, NEXT_VERSION, Releases
from schemaorg.release.git_repo import CmdRunner, GitRepo
from schemaorg.release.metadata import METADATA_FILES


class ReleaseProcess:
    """Non-UI release workflow operating on a Schema.org Git checkout."""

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
        return (*METADATA_FILES, self.release_dir_rel(new_version))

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
