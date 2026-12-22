"""Human-readable Git command suggestions for dry-run previews and recovery hints."""

from __future__ import annotations

from collections.abc import Sequence
import shlex


def _quote_message(message: str) -> str:
    if any(ch in message for ch in '"$`\\\n!'):
        return shlex.quote(message)
    return f'"{message}"'


class GitTutor:
    """Formats copy-pasteable Git commands without running Git."""

    @staticmethod
    def commit(files: Sequence[str], message: str) -> tuple[str, str]:
        """Return human-readable git add / git commit commands for files."""
        if not files:
            raise ValueError("files must not be empty")
        paths = " ".join(shlex.quote(path) for path in files)
        return (
            f"git add -- {paths}",
            f"git commit -m {_quote_message(message)} --only -- {paths}",
        )

    @staticmethod
    def push_branch(branch: str, remote: str = "origin") -> str:
        """Return human-readable git push command for branch."""
        return f"git push {shlex.quote(remote)} {shlex.quote(branch)}"

    @staticmethod
    def tag(tag_name: str, message: str) -> str:
        """Return human-readable annotated git tag command."""
        return f"git tag -a {shlex.quote(tag_name)} -m {_quote_message(message)}"

    @staticmethod
    def push_tag(tag_name: str, remote: str = "origin") -> str:
        """Return human-readable git push command for a tag."""
        return (
            f"git push {shlex.quote(remote)} "
            f"{shlex.quote(f'refs/tags/{tag_name}')}"
        )

    @staticmethod
    def revert_tracked(
        files: Sequence[str], extra_unstage: Sequence[str] = ()
    ) -> str:
        """Return human-readable git reset && git checkout command."""
        if not files:
            raise ValueError("files must not be empty")
        unstage = " ".join(shlex.quote(path) for path in (*files, *extra_unstage))
        checkout = " ".join(shlex.quote(path) for path in files)
        return f"git reset --quiet HEAD -- {unstage} && git checkout -- {checkout}"

    @staticmethod
    def status() -> str:
        """Return human-readable git status command."""
        return "git status"

    @staticmethod
    def cherry_pick_recovery() -> tuple[str, str]:
        """Return manual continue/abort commands for an active cherry-pick."""
        return ("git cherry-pick --continue", "git cherry-pick --abort")

    @staticmethod
    def delete_branch(
        branch: str,
        fallback_branch: str = "main",
        remote: str | None = None,
    ) -> str:
        """Return manual commands to switch away from and delete branch."""
        cmd = (
            f"git checkout {shlex.quote(fallback_branch)} && "
            f"git branch -D {shlex.quote(branch)}"
        )
        if remote:
            cmd += (
                f" && git push --delete -- {shlex.quote(remote)} "
                f"{shlex.quote(f'refs/heads/{branch}')}"
            )
        return cmd
