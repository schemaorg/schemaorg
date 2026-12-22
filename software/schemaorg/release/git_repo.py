"""Floating Git repository wrapper and commit-history helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import fnmatch
import logging
import os
from pathlib import Path
import shutil
import subprocess

log: logging.Logger = logging.getLogger(__name__)
CmdRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class GitCommit:
    """Raw metadata and changed file paths for one git commit."""

    sha: str
    subject: str
    body: str
    files: tuple[str, ...]


class GitRepo:
    """Floating interface to a local Git checkout."""

    def __init__(
        self,
        root: Path,
        run_cmd: CmdRunner = subprocess.run,
    ) -> None:
        if run_cmd is subprocess.run and shutil.which("git") is None:
            raise FileNotFoundError(
                "'git' executable not found on PATH; "
                "install Git and ensure it is on PATH"
            )
        self.root: Path = root
        self._run_cmd: CmdRunner = run_cmd
        if log.isEnabledFor(logging.INFO):
            log.info("Using %s", self.run(["--version"]).stdout.strip())

    def run(
        self, args: Sequence[str], check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        proc = self._run_cmd(
            ["git", *args],
            cwd=str(self.root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": ""},
            check=False,
        )
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(
                f"git {' '.join(args)} failed (exit {proc.returncode})"
                + (f": {detail}" if detail else "")
            )
        return proc

    def _stdout_or_none(self, args: Sequence[str]) -> str | None:
        proc = self.run(args, check=False)
        return proc.stdout.strip() or None if proc.returncode == 0 else None

    def resolve_tag(self, tag_name: str) -> str | None:
        """Return full commit SHA for a local tag (peeling annotated tags), or None."""
        return self._stdout_or_none(
            ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag_name}^{{commit}}"]
        )

    def short_rev(self, rev: str = "HEAD") -> str:
        """Return abbreviated commit SHA for rev."""
        return self.run(
            ["rev-parse", "--short", "--verify", "--end-of-options", rev]
        ).stdout.strip()

    def current_branch(self) -> str | None:
        """Return the current local branch name, or None when HEAD is detached."""
        return self._stdout_or_none(["symbolic-ref", "--short", "HEAD"])

    def remote_url(self, remote: str = "origin") -> str | None:
        """Return the configured URL for remote, or None if remote does not exist."""
        return self._stdout_or_none(["remote", "get-url", "--", remote])

    def _local_refs(
        self, prefix: str, pattern: str | None
    ) -> tuple[str, ...]:
        out = self.run([
            "for-each-ref",
            "--format=%(refname:lstrip=2)",
            "--sort=refname",
            "--",
            prefix,
        ]).stdout
        names = [line for line in out.split("\n") if line]
        if pattern is not None:
            names = [n for n in names if fnmatch.fnmatchcase(n, pattern)]
        return tuple(names)

    def local_branches(self, pattern: str | None = None) -> tuple[str, ...]:
        """Return lexicographically sorted local branch names matching glob."""
        return self._local_refs("refs/heads", pattern)

    def local_tags(self, pattern: str | None = None) -> tuple[str, ...]:
        """Return lexicographically sorted local tag names matching glob."""
        return self._local_refs("refs/tags", pattern)

    def has_cherry_pick_head(self) -> bool:
        """Return True when a cherry-pick is currently in progress."""
        return (
            self._stdout_or_none(
                ["rev-parse", "--verify", "--quiet", "CHERRY_PICK_HEAD"]
            )
            is not None
        )

    def dirty_tracked_files(self) -> list[str]:
        """Return git status porcelain lines for modified tracked files."""
        proc = self.run(["status", "--porcelain", "--untracked-files=no"])
        return [line for line in proc.stdout.splitlines() if line.strip()]

    def untracked_paths(self, pathspec: str) -> list[str]:
        """Return untracked relative paths under pathspec (trailing '/' stripped)."""
        proc = self.run([
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=normal",
            "--",
            pathspec,
        ])
        return [
            entry[3:].rstrip("/")
            for entry in proc.stdout.split("\x00")
            if entry.startswith("?? ")
        ]

    def tracked_paths(self, pathspec: str) -> list[str]:
        """Return tracked repository-relative paths under pathspec."""
        proc = self.run(["ls-files", "-z", "--", pathspec])
        return [entry for entry in proc.stdout.split("\x00") if entry]

    def commits_since(self, baseline_sha: str) -> tuple[GitCommit, ...]:
        """Return non-merge commits in <baseline_sha>..HEAD with touched paths."""
        log_out = self.run([
            "-c",
            "core.quotepath=false",
            "log",
            "--no-merges",
            "--format=%x1e%h%x1f%s%x1f%b%x1f",
            "--name-only",
            "--end-of-options",
            f"{baseline_sha}..HEAD",
            "--",
        ]).stdout

        commits: list[GitCommit] = []
        for record in log_out.split("\x1e"):
            record = record.strip("\n")
            if not record:
                continue
            sha, subject, body, files_blob = record.split("\x1f", maxsplit=3)
            files = tuple(
                line.strip()
                for line in files_blob.splitlines()
                if line.strip()
            )
            commits.append(
                GitCommit(
                    sha=sha.strip(),
                    subject=subject.strip(),
                    body=body.strip(),
                    files=files,
                )
            )
        return tuple(commits)

    def validate_new_tag(self, tag_name: str) -> None:
        """Raise ValueError if tag_name is invalid or already exists locally."""
        if (
            self.run(
                ["check-ref-format", f"refs/tags/{tag_name}"], check=False
            ).returncode
            != 0
        ):
            raise ValueError(f"Invalid git tag name: {tag_name!r}")
        if self.resolve_tag(tag_name) is not None:
            raise ValueError(f"git tag {tag_name} already exists")

    def commit_files(self, files: Sequence[str], message: str) -> None:
        """Stage files and create a local commit (without tagging or pushing)."""
        if not files:
            raise ValueError("files must not be empty")
        self.run(["add", "--", *files])
        self.run(["commit", "-m", message, "--only", "--", *files])

    def create_tag(self, tag_name: str, message: str) -> None:
        """Create an annotated local tag at HEAD (does not push)."""
        self.validate_new_tag(tag_name)
        self.run(["tag", "-a", "-m", message, "--", tag_name])

    def push_branch(
        self, branch: str = "HEAD", remote: str = "origin"
    ) -> subprocess.CompletedProcess[str]:
        """Push branch (default HEAD) to remote without raising on non-zero exit."""
        return self.run(["push", "--", remote, branch], check=False)

    def push_tag(
        self, tag_name: str, remote: str = "origin"
    ) -> subprocess.CompletedProcess[str]:
        """Push refs/tags/<tag_name> to remote without raising on non-zero exit."""
        return self.run(
            ["push", "--", remote, f"refs/tags/{tag_name}"], check=False
        )
