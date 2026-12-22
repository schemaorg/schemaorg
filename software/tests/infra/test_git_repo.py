from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from typing import Any
from unittest import mock

from schemaorg.release.git_repo import GitRepo


class TestGitRepo(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(
            mock.patch.dict(
                os.environ,
                {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
            )
        )

    def test_init_checks_git_binary_and_logs_version(self) -> None:
        with mock.patch("schemaorg.release.git_repo.shutil.which", return_value=None):
            with self.assertRaises(FileNotFoundError) as ctx:
                GitRepo(Path("."))
        self.assertIn("not found on PATH", str(ctx.exception))

        # Does not invoke git --version when INFO logging is disabled.
        calls: list[list[str]] = []

        def spy_git(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        git_log = logging.getLogger("schemaorg.release.git_repo")
        prev_level = git_log.level
        git_log.setLevel(logging.WARNING)
        try:
            GitRepo(Path("."), run_cmd=spy_git)
        finally:
            git_log.setLevel(prev_level)
        self.assertEqual(calls, [])

        with self.assertLogs("schemaorg.release.git_repo", level="INFO") as logs:
            GitRepo(Path("."))
        self.assertTrue(any("Using git version" in line for line in logs.output))

        def broken_git(
            cmd: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="broken")

        with self.assertRaises(RuntimeError) as ctx2:
            GitRepo(Path("."), run_cmd=broken_git).run(["--version"])
        self.assertIn("broken", str(ctx2.exception))

    def test_repo_inspection_annotated_tags_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = GitRepo(root)
            repo.run(["init", "-b", "main"])
            repo.run(["config", "user.email", "test@example.com"])
            repo.run(["config", "user.name", "Tester"])

            (root / "versions.json").write_text('{"v": 1}\n', encoding="utf-8")
            repo.run(["add", "versions.json"])
            repo.run(["commit", "-m", "Release 1.0"])

            self.assertEqual(repo.current_branch(), "main")
            repo.run(["checkout", "--detach", "HEAD"])
            self.assertIsNone(repo.current_branch())
            repo.run(["checkout", "main"])

            self.assertEqual(repo.dirty_tracked_files(), [])
            base = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            self.assertIsNone(repo.resolve_tag("v1.0"))
            # Annotated tags must peel to the underlying commit SHA, not tag object.
            repo.run(["tag", "-a", "v1.0", "-m", "Release 1.0", base])
            self.assertEqual(repo.resolve_tag("v1.0"), base)
            self.assertTrue(base.startswith(repo.short_rev(base)))

            (root / "café.txt").write_text("hello\n", encoding="utf-8")
            repo.run(["add", "--", "café.txt"])
            repo.run(["commit", "-m", "Add café\n\nBody detail."])

            commits = repo.commits_since(base)
            self.assertEqual(len(commits), 1)
            self.assertEqual(commits[0].subject, "Add café")
            self.assertEqual(commits[0].body, "Body detail.")
            self.assertEqual(commits[0].files, ("café.txt",))

            # Flag-like revision must be rejected, not parsed as a git option.
            with self.assertRaises(RuntimeError):
                repo.short_rev("--all")

            # Tracked modification reported; untracked ignored.
            (root / "untracked.txt").write_text("u\n", encoding="utf-8")
            self.assertEqual(repo.dirty_tracked_files(), [])
            (root / "café.txt").write_text("changed\n", encoding="utf-8")
            self.assertEqual(len(repo.dirty_tracked_files()), 1)

            with self.assertRaises(RuntimeError) as ctx:
                repo.run(["rev-parse", "--verify", "does-not-exist"])
            self.assertIn("failed", str(ctx.exception))
            self.assertIn("Needed a single revision", str(ctx.exception))

    def test_commit_tag_and_push_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            init_repo = GitRepo(root)
            init_repo.run(["init"])
            init_repo.run(["config", "user.email", "test@example.com"])
            init_repo.run(["config", "user.name", "Tester"])
            (root / "f.txt").write_text("v1\n", encoding="utf-8")
            init_repo.run(["add", "f.txt"])
            init_repo.run(["commit", "-m", "init"])

            # Pre-stage an unrelated file to verify --only does not sweep it in.
            (root / "stray.txt").write_text("stray\n", encoding="utf-8")
            init_repo.run(["add", "--", "stray.txt"])

            (root / "f.txt").write_text("v2\n", encoding="utf-8")
            seen_cmds: list[list[str]] = []
            seen_kwargs: list[dict[str, Any]] = []

            def runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                seen_cmds.append(cmd)
                seen_kwargs.append(kwargs)
                return subprocess.run(cmd, **kwargs)

            repo = GitRepo(root, run_cmd=runner)
            repo.commit_files(["f.txt"], "Release 2.0")
            self.assertIsNone(repo.resolve_tag("v2.0"))
            repo.create_tag("v2.0", "Release 2.0")

            self.assertFalse(any(cmd[:2] == ["git", "push"] for cmd in seen_cmds))
            self.assertEqual(seen_kwargs[-1]["stdin"], subprocess.DEVNULL)
            self.assertEqual(seen_kwargs[-1]["encoding"], "utf-8")
            self.assertEqual(seen_kwargs[-1]["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(seen_kwargs[-1]["env"]["GIT_PAGER"], "")
            head_sha = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            self.assertEqual(repo.resolve_tag("v2.0"), head_sha)
            committed_files = repo.run(
                ["show", "--name-only", "--format=", "HEAD"]
            ).stdout.splitlines()
            self.assertEqual(committed_files, ["f.txt"])

            # Empty files, invalid tag, and duplicate tag must raise.
            (root / "f.txt").write_text("v3\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                repo.commit_files([], "Empty")
            with self.assertRaises(ValueError):
                repo.validate_new_tag("v 3.0")
            with self.assertRaises(ValueError):
                repo.create_tag("v 3.0", "Bad tag")
            with self.assertRaises(ValueError):
                repo.validate_new_tag("v2.0")
            with self.assertRaises(ValueError):
                repo.create_tag("v2.0", "Release 2.0 retry")
            self.assertEqual(repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_sha)

            pushed: list[list[str]] = []

            def push_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["git", "push"]:
                    pushed.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.run(cmd, **kwargs)

            push_repo = GitRepo(root, run_cmd=push_runner)
            self.assertIsNone(push_repo.push_branch())
            self.assertIsNone(push_repo.push_tag("v2.0"))
            self.assertEqual(
                pushed,
                [
                    ["git", "push", "--", "origin", "HEAD"],
                    ["git", "push", "--", "origin", "refs/tags/v2.0"],
                ],
            )

            def failing_push_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["git", "push"]:
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="rejected"
                    )
                return subprocess.run(cmd, **kwargs)

            fail_repo = GitRepo(root, run_cmd=failing_push_runner)
            with self.assertRaises(RuntimeError) as branch_err:
                fail_repo.push_branch("main")
            self.assertIn("rejected", str(branch_err.exception))
            with self.assertRaises(RuntimeError) as tag_err:
                fail_repo.push_tag("v2.0")
            self.assertIn("rejected", str(tag_err.exception))

    def test_state_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = GitRepo(root)
            repo.run(["init", "-b", "main"])
            repo.run(["config", "user.email", "test@example.com"])
            repo.run(["config", "user.name", "Tester"])
            (root / "f.txt").write_text("v1\n", encoding="utf-8")
            repo.run(["add", "f.txt"])
            repo.run(["commit", "-m", "init"])

            self.assertIsNone(repo.remote_url("origin"))
            repo.run(
                ["remote", "add", "origin", "https://github.com/schemaorg/schemaorg.git"]
            )
            self.assertEqual(
                repo.remote_url("origin"),
                "https://github.com/schemaorg/schemaorg.git",
            )

            repo.run(["branch", "release/30.2"])
            repo.run(["branch", "feature/demo"])
            self.assertEqual(repo.local_branches("release/*"), ("release/30.2",))
            self.assertEqual(
                repo.local_branches(), ("feature/demo", "main", "release/30.2")
            )
            self.assertEqual(repo.local_branches(""), ())

            repo.run(["tag", "-a", "v30.2-rc1", "-m", "RC1"])
            repo.run(["tag", "-a", "v30.1", "-m", "30.1"])
            repo.run(["config", "tag.sort", "-version:refname"])
            repo.run(["config", "column.tag", "always"])
            self.assertEqual(repo.local_tags(), ("v30.1", "v30.2-rc1"))
            self.assertEqual(repo.local_tags("v*-rc*"), ("v30.2-rc1",))
            self.assertEqual(repo.local_tags("v30.1"), ("v30.1",))
            self.assertEqual(repo.local_tags(""), ())

            # Same-named branch and tag return bare names without heads/ or tags/ prefixes.
            repo.run(["branch", "dup"])
            repo.run(["tag", "dup"])
            self.assertEqual(
                repo.local_branches(),
                ("dup", "feature/demo", "main", "release/30.2"),
            )
            self.assertEqual(repo.local_tags(), ("dup", "v30.1", "v30.2-rc1"))
            self.assertFalse(repo.has_cherry_pick_head())

            # Real conflicting cherry-pick works on both files and reftable backends.
            repo.run(["checkout", "-b", "side"])
            (root / "f.txt").write_text("side\n", encoding="utf-8")
            repo.run(["add", "f.txt"])
            repo.run(["commit", "-m", "side"])
            side_sha = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            repo.run(["checkout", "main"])
            (root / "f.txt").write_text("main\n", encoding="utf-8")
            repo.run(["add", "f.txt"])
            repo.run(["commit", "-m", "main"])
            self.assertNotEqual(repo.run(["cherry-pick", side_sha], check=False).returncode, 0)
            self.assertTrue(repo.has_cherry_pick_head())
            repo.run(["cherry-pick", "--abort"])
            self.assertFalse(repo.has_cherry_pick_head())


if __name__ == "__main__":
    unittest.main()
