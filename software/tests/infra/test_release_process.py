from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any
import unittest

from schemaorg.progress import NullProgressReporter
from schemaorg.release.git_repo import GitRepo
from schemaorg.release.process import ReleaseProcess, update_pyproject_version

_MINI_TTL = """
@prefix : <https://schema.org/> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
:Thing a rdfs:Class ; rdfs:label "Thing" .
"""


def _init_repo(root: Path) -> GitRepo:
    repo = GitRepo(root)
    repo.run(["init", "-b", "main"])
    repo.run(["config", "user.email", "test@example.com"])
    repo.run(["config", "user.name", "Tester"])

    (root / "versions.json").write_text(
        json.dumps({"schemaversion": "30.1", "releaseLog": {"30.1": "2026-09-16"}}),
        encoding="utf-8",
    )
    (root / "software").mkdir(parents=True)
    (root / "software/pyproject.toml").write_text(
        '[project]\nname = "schemaorg"\nversion = "30.1"\n', encoding="utf-8"
    )
    (root / "docs").mkdir(parents=True)
    (root / "docs/releases.html").write_text(
        '<table><tbody class="release-list">\n<tr><td>30.1</td></tr>\n</tbody></table>\n',
        encoding="utf-8",
    )
    (root / "data/releases/30.1").mkdir(parents=True)
    (root / "data/releases/30.1/schemaorg-all-https.ttl").write_text(
        _MINI_TTL, encoding="utf-8"
    )
    (root / "data/schema.ttl").write_text(_MINI_TTL, encoding="utf-8")

    repo.run(["add", "."])
    repo.run(["commit", "-m", "Release 30.1"])
    repo.run(["tag", "-a", "v30.1", "-m", "Release 30.1"])

    (root / "data/schema.ttl").write_text(
        _MINI_TTL + ':Widget a rdfs:Class ; rdfs:label "Widget" .\n',
        encoding="utf-8",
    )
    repo.run(["add", "data/schema.ttl"])
    repo.run(["commit", "-m", "Add Widget (#5001)"])
    return repo


class TestReleaseProcess(unittest.TestCase):
    def test_update_pyproject_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pyproject = Path(tmp) / "pyproject.toml"
            pyproject.write_text(
                '[build-system]\nrequires = ["setuptools"]\n\n'
                '[project]\nname = "schemaorg"\nversion = "30.1"\n'
                'dependencies = ["rdflib>=7.0"]\n',
                encoding="utf-8",
            )
            update_pyproject_version(pyproject, "30.2")
            self.assertIn(
                'version = "30.2"\n', pyproject.read_text(encoding="utf-8")
            )

            # Preserves single quotes, inline comments, and ignores array-of-tables headers.
            pyproject.write_text(
                "[project]  # metadata\n"
                "name = 'schemaorg'\n"
                "version = '30.1'  # bumped by release\n"
                "[[tool.extra]]\n"
                "version = '0.0'\n",
                encoding="utf-8",
            )
            update_pyproject_version(pyproject, "30.2")
            updated = pyproject.read_text(encoding="utf-8")
            self.assertIn("version = '30.2'  # bumped by release\n", updated)
            self.assertIn("version = '0.0'\n", updated)

            pyproject.write_text("[tool.other]\nversion = '1.0'\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                update_pyproject_version(pyproject, "30.2")

    def test_preconditions_changelog_metadata_commit_push_and_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root)
            pushed: list[list[str]] = []

            def runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["git", "push"]:
                    pushed.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.run(cmd, **kwargs)

            proc = ReleaseProcess(root, run_cmd=runner)
            self.assertEqual(proc.repo.dirty_tracked_files(), [])
            self.assertEqual(proc.releases.current().number(), "30.1")
            self.assertEqual(proc.release_dir_rel("30.2"), "data/releases/30.2")
            self.assertEqual(
                proc.release_files("30.2"),
                (*ReleaseProcess.METADATA_FILES, "data/releases/30.2"),
            )
            proc.check_target_available("30.2")

            # Existing tag or release directory is rejected.
            repo.run(["tag", "-a", "v30.2", "-m", "Existing"])
            with self.assertRaises(ValueError):
                proc.check_target_available("30.2")
            repo.run(["tag", "-d", "v30.2"])

            rel_dir = proc.release_dir("30.2")
            rel_dir.mkdir(parents=True)
            with self.assertRaises(ValueError) as dir_ctx:
                proc.check_target_available("30.2")
            self.assertIn("rm -rf data/releases/30.2", str(dir_ctx.exception))
            # Empty dir, populated dir, gitignored-only dir, nested empty dir,
            # and space/Unicode names are surfaced; next/ is excluded.
            self.assertEqual(proc.untracked_release_dirs(), ["data/releases/30.2"])
            (rel_dir / "leftover.ttl").write_text(_MINI_TTL, encoding="utf-8")
            space_dir = rel_dir.parent / "30.2 old café"
            space_dir.mkdir()
            (space_dir / "a.ttl").write_text(_MINI_TTL, encoding="utf-8")
            ignored_dir = rel_dir.parent / "30.3"
            ignored_dir.mkdir()
            (ignored_dir / ".DS_Store").write_text("x", encoding="utf-8")
            gitignore = proc.input_layout.root_dir / ".gitignore"
            gitignore.write_text(".DS_Store\n", encoding="utf-8")
            nested_empty = rel_dir.parent / "30.4" / "sub"
            nested_empty.mkdir(parents=True)
            next_dir = proc.release_dir("next")
            next_dir.mkdir(parents=True)
            (next_dir / "schemaorg-all-https.ttl").write_text(_MINI_TTL, encoding="utf-8")
            repo.run(["add", "data/releases/next/schemaorg-all-https.ttl"])
            (next_dir / "stray.txt").write_text("x", encoding="utf-8")
            self.assertEqual(
                proc.untracked_release_dirs(),
                [
                    "data/releases/30.2",
                    "data/releases/30.2 old café",
                    "data/releases/30.3",
                    "data/releases/30.4",
                ],
            )
            repo.run(["reset", "--quiet", "HEAD", "--", "data/releases/next"])
            (next_dir / "stray.txt").unlink()
            (next_dir / "schemaorg-all-https.ttl").unlink()
            next_dir.rmdir()
            nested_empty.rmdir()
            nested_empty.parent.rmdir()
            gitignore.unlink()
            (ignored_dir / ".DS_Store").unlink()
            ignored_dir.rmdir()
            (space_dir / "a.ttl").unlink()
            space_dir.rmdir()
            (rel_dir / "leftover.ttl").unlink()
            rel_dir.rmdir()

            data, note = proc.prepare_changelog(
                "30.2", "2026-11-20", NullProgressReporter()
            )
            self.assertIsNone(note)
            self.assertEqual(len(data.changes.schema_commits), 1)
            self.assertIsNotNone(data.vocab_diff)
            assert data.vocab_diff is not None
            self.assertIn("https://schema.org/Widget", data.vocab_diff.added)

            proc.apply_metadata("30.2", "2026-11-20", "<tr><td>30.2</td></tr>")
            rel_dir.mkdir(parents=True)
            (rel_dir / "schemaorg-all-https.ttl").write_text(_MINI_TTL, encoding="utf-8")

            # Commit without tagging, push branch only, then tag & push tag last.
            proc.commit_release("30.2")
            self.assertEqual(pushed, [])
            self.assertEqual(
                repo.run(["log", "-1", "--format=%s"]).stdout.strip(),
                "Release 30.2",
            )
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

            push_branch_proc = proc.push_branch()
            self.assertEqual(push_branch_proc.returncode, 0)
            self.assertEqual(pushed, [["git", "push", "--", "origin", "main"]])

            proc.tag_release("30.2")
            self.assertIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())
            push_tag_proc = proc.push_tag("30.2")
            self.assertEqual(push_tag_proc.returncode, 0)
            self.assertEqual(
                pushed[-1], ["git", "push", "--", "origin", "refs/tags/v30.2"]
            )

    def test_apply_metadata_validates_before_writing_and_missing_prev_release(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)
            proc = ReleaseProcess(root)
            orig_versions = (root / "versions.json").read_text(encoding="utf-8")
            orig_pyproject = (root / "software/pyproject.toml").read_text(
                encoding="utf-8"
            )

            # Broken releases.html must fail before mutating versions.json or pyproject.toml.
            (root / "docs/releases.html").write_text("<table></table>\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                proc.apply_metadata("30.2", "2026-11-20", "<tr><td>30.2</td></tr>")
            self.assertEqual(
                (root / "versions.json").read_text(encoding="utf-8"), orig_versions
            )
            self.assertEqual(
                (root / "software/pyproject.toml").read_text(encoding="utf-8"),
                orig_pyproject,
            )
            self.assertEqual(proc.releases.current().number(), "30.1")

            # Missing previous release TTL yields vocab_diff=None with a skipped note.
            (root / "data/releases/30.1/schemaorg-all-https.ttl").unlink()
            data, note = proc.prepare_changelog(
                "30.2", "2026-11-20", NullProgressReporter()
            )
            self.assertIsNone(data.vocab_diff)
            self.assertIsNotNone(note)


if __name__ == "__main__":
    unittest.main()
