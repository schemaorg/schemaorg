"""Release lifecycle domain: preconditions and release path helpers."""

from __future__ import annotations

from functools import cached_property

from schemaorg.layout import Domain, InputLayout, NEXT_VERSION, Releases
from schemaorg.release.git_repo import GitRepo


class ReleaseProcess:
    """Non-UI release workflow operating on a Schema.org Git checkout."""

    def __init__(self, repo: GitRepo, *, remote: str = "origin") -> None:
        self._repo: GitRepo = repo
        self.input_layout: InputLayout = InputLayout(repo.root)
        self.remote: str = remote

    @cached_property
    def releases(self) -> Releases:
        return Releases(self.input_layout)

    @staticmethod
    def tag_name(new_version: str) -> str:
        return f"v{new_version}"

    def release_dir_rel(self, new_version: str) -> str:
        return self.input_layout.relative_file(
            self.releases.dir(new_version, must_exist=False)
        ).as_posix()

    def untracked_release_dirs(self) -> list[str]:
        """Return untracked release paths and dirs under data/releases/ (excluding next)."""
        rel_dir = self.input_layout.dir(Domain.RELEASE)
        rel_root = self.input_layout.relative_file(rel_dir).as_posix()
        next_rel = f"{rel_root}/{NEXT_VERSION}"
        found = {
            path
            for path in self._repo.untracked_paths(rel_root)
            if path != next_rel and not path.startswith(f"{next_rel}/")
        }
        if rel_dir.is_dir():
            prefix = f"{rel_root}/"
            tracked_children = {
                path.removeprefix(prefix).split("/", 1)[0]
                for path in self._repo.tracked_paths(rel_root)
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
        self._repo.validate_new_tag(self.tag_name(new_version))
        if self.releases.dir(new_version, must_exist=False).exists():
            rel = self.release_dir_rel(new_version)
            if self._repo.tracked_paths(rel):
                raise ValueError(
                    f"release directory {rel} already exists and is tracked in Git "
                    "(missing local release tag?)"
                )
            raise ValueError(
                f"release directory {rel} already exists on disk "
                f"(leftover from an earlier run? Clear with: rm -rf {rel})"
            )
