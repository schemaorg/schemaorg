from __future__ import annotations

import contextlib
from datetime import date
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

from schemaorg.executor import SEQUENTIAL
from schemaorg.progress import NullProgressReporter
from schemaorg.release.git_repo import GitRepo
import scripts.release as release_cli

try:
    from .test_build_cli import _MINI_TTL, _create_mini_repo
except ImportError:
    from test_build_cli import _MINI_TTL, _create_mini_repo  # type: ignore[import-not-found,no-redef]


def _create_mini_git_repo(repo_dir: Path) -> GitRepo:
    _create_mini_repo(repo_dir)
    repo = GitRepo(repo_dir)
    repo.run(["init"])
    repo.run(["config", "user.email", "test@example.com"])
    repo.run(["config", "user.name", "Tester"])

    (repo_dir / "software/pyproject.toml").write_text(
        '[project]\nname = "schemaorg"\nversion = "30.1"\n',
        encoding="utf-8",
    )
    (repo_dir / "data/releases/30.1").mkdir(parents=True)
    (repo_dir / "data/releases/30.1/schemaorg-all-https.ttl").write_text(
        _MINI_TTL, encoding="utf-8"
    )
    (repo_dir / "docs/releases.html").write_text(
        '<html><body><table><tbody class="release-list">\n'
        "<!-- note: please keep this file well-formed -->\n\n"
        "<tr><td>30.1</td></tr>\n"
        "</tbody></table></body></html>\n",
        encoding="utf-8",
    )
    (repo_dir / "software/gcloud/schemaorg.yaml").write_text(
        "service: default\n", encoding="utf-8"
    )
    (repo_dir / "software/gcloud/stagingschemaorg.yaml").write_text(
        "service: default\n", encoding="utf-8"
    )

    repo.run(["add", "."])
    repo.run(["commit", "-m", "Release 30.1"])
    repo.run(["tag", "-a", "v30.1", "-m", "Release 30.1"])

    # Add one schema, one infra, and one other commit after baseline.
    (repo_dir / "data/schema.ttl").write_text(
        _MINI_TTL
        + ':Widget a rdfs:Class ; rdfs:label "Widget" ; rdfs:subClassOf :Thing .\n',
        encoding="utf-8",
    )
    repo.run(["add", "data/schema.ttl"])
    repo.run(["commit", "-m", "Add Widget class for schema release (#5001)"])

    (repo_dir / "software/note.txt").write_text("infra tweak\n", encoding="utf-8")
    repo.run(["add", "software/note.txt"])
    repo.run(["commit", "-m", "Improve build script (#5002)"])

    (repo_dir / "data/public_stats/google").mkdir(parents=True)
    (repo_dir / "data/public_stats/google/2026_11.json").write_text(
        "{}\n", encoding="utf-8"
    )
    repo.run(["add", "data/public_stats"])
    repo.run(["commit", "-m", "Monthly stats update (#5003)"])
    return repo


def _identity(text: str) -> str:
    return text


def _run(
    repo_dir: Path,
    inputs: str,
    *,
    dry_run: bool = False,
    editor_fn: release_cli.EditorFn | None = _identity,
    run_cmd: Any = subprocess.run,
) -> tuple[int, str]:
    buf = io.StringIO()
    rc = release_cli.run_release(
        repo_root=repo_dir,
        dry_run=dry_run,
        release_date="2026-11-20",
        progress=NullProgressReporter(),
        cpu_executor=SEQUENTIAL,
        output_stream=buf,
        input_stream=io.StringIO(inputs),
        editor_fn=editor_fn,
        run_cmd=run_cmd,
    )
    return rc, buf.getvalue()


def _hybrid_runner(external_cmds: list[list[str]]):
    def runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "gcloud" or cmd[:2] == ["git", "push"]:
            external_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        kwargs.setdefault("capture_output", True)
        kwargs.setdefault("text", True)
        return subprocess.run(cmd, **kwargs)
    return runner


class TestReleaseCli(unittest.TestCase):
    def test_parse_args_defaults_normalizes_date_and_rejects_output_dir(self) -> None:
        defaults = release_cli.parse_args([])
        self.assertFalse(defaults.dry_run)
        self.assertEqual(defaults.date, date.today().isoformat())
        self.assertIsNone(defaults.jobs)

        args = release_cli.parse_args(["--dry-run", "--date", "2026-1-5", "-j", "2"])
        self.assertTrue(args.dry_run)
        self.assertEqual(args.date, "2026-01-05")
        self.assertEqual(args.jobs, 2)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                release_cli.parse_args(["-o", "/tmp/nope"])

    def test_dry_run_prints_plan_and_cleans_up_temp_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            # Inputs: [1] Minor (30.2), print brief? y
            rc, transcript = _run(repo_dir, "1\ny\n", dry_run=True)
            self.assertEqual(rc, 0)
            self.assertIn("1 schema/data, 1 infra/software, 1 other", transcript)
            # Printed brief must stay unwrapped for verbatim copy-paste.
            self.assertTrue(
                any(
                    "[PR #5001](https://github.com/schemaorg/schemaorg/pull/5001): "
                    "Add Widget class for schema release" in line
                    for line in transcript.splitlines()
                ),
                transcript,
            )
            self.assertIn('Would run: git commit -m "Release 30.2"', transcript)
            self.assertIn("Would run: git push origin HEAD refs/tags/v30.2", transcript)
            self.assertIn("as version 30-2", transcript)
            self.assertFalse((repo_dir / "data/releases/30.2").exists())
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )
            # Temp brief directory is removed on exit.
            brief_line = next(
                line for line in transcript.splitlines() if "brief.md" in line
            )
            brief_path = Path(brief_line.split(":", 1)[1].strip())
            self.assertFalse(brief_path.exists())

    def test_aborts_on_dirty_tracked_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            (repo_dir / "versions.json").write_text("dirty\n", encoding="utf-8")

            rc, transcript = _run(repo_dir, "1\n", dry_run=True)
            self.assertEqual(rc, 1)
            self.assertIn("not clean", transcript)

    def test_aborts_early_on_existing_tag_or_release_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            repo.run(["tag", "-a", "v30.2", "-m", "Existing"])
            editor_called = False

            def fail_if_called(text: str) -> str:
                nonlocal editor_called
                editor_called = True
                return text

            rc, transcript = _run(repo_dir, "1\n", editor_fn=fail_if_called)
            self.assertEqual(rc, 1)
            self.assertIn("git tag v30.2 already exists", transcript)
            self.assertFalse(editor_called)

            repo.run(["tag", "-d", "v30.2"])
            (repo_dir / "data/releases/30.2").mkdir(parents=True)
            rc2, transcript2 = _run(repo_dir, "1\n", editor_fn=fail_if_called)
            self.assertEqual(rc2, 1)
            self.assertIn("release directory", transcript2)
            self.assertIn("already exists", transcript2)
            self.assertFalse(editor_called)
            (repo_dir / "data/releases/30.2").rmdir()

            # Missing baseline release tag aborts cleanly instead of crashing.
            repo.run(["tag", "-d", "v30.1"])
            rc3, transcript3 = _run(repo_dir, "1\n", editor_fn=fail_if_called)
            self.assertEqual(rc3, 1)
            self.assertIn("Aborting:", transcript3)
            self.assertIn("v30.1", transcript3)
            self.assertFalse(editor_called)

    def test_unset_editor_warns_visual_fallback_and_editor_error_aborts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            for env_val in (None, "   "):
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("VISUAL", None)
                    if env_val is None:
                        os.environ.pop("EDITOR", None)
                    else:
                        os.environ["EDITOR"] = env_val
                    rc, transcript = _run(
                        repo_dir, "1\nn\n", dry_run=True, editor_fn=None
                    )
                self.assertEqual(rc, 0)
                self.assertIn("neither $VISUAL nor $EDITOR is set", transcript)

            # Whitespace-only VISUAL must fall back to EDITOR.
            with mock.patch.dict(
                os.environ, {"VISUAL": "   ", "EDITOR": "true"}, clear=False
            ):
                rc_vis, transcript_vis = _run(
                    repo_dir, "1\nn\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_vis, 0)
            self.assertNotIn("neither $VISUAL nor $EDITOR is set", transcript_vis)

            for bad_editor in ("false", "no-such-editor-binary-xyz", "vim 'unclosed"):
                with mock.patch.dict(os.environ, {"EDITOR": bad_editor}, clear=False):
                    os.environ.pop("VISUAL", None)
                    rc2, transcript2 = _run(
                        repo_dir, "1\nn\n", dry_run=True, editor_fn=None
                    )
                self.assertEqual(rc2, 1)
                self.assertIn("Editor failed", transcript2)

    def test_invalid_changelog_entry_aborts_or_reopens_preserving_edits(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            rc, transcript = _run(
                repo_dir, "1\nn\n", editor_fn=lambda _t: "<track>not a tr</tr>"
            )
            self.assertEqual(rc, 1)
            self.assertIn("Invalid changelog entry", transcript)
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )
            self.assertIn(
                'version = "30.1"',
                (repo_dir / "software/pyproject.toml").read_text(encoding="utf-8"),
            )

            # Interactive editor typo offers re-edit with previous edits preserved.
            editor_script = Path(tmp) / "fake_editor.py"
            editor_script.write_text(
                "import pathlib, sys\n"
                "p = pathlib.Path(sys.argv[1])\n"
                "text = p.read_text(encoding='utf-8')\n"
                "if 'MY-CUSTOM-EDIT' not in text:\n"
                "    p.write_text('<tr><td>MY-CUSTOM-EDIT</td>', encoding='utf-8')\n"
                "else:\n"
                "    p.write_text(text + '</tr>', encoding='utf-8')\n",
                encoding="utf-8",
            )
            editor_cmd = f"{sys.executable} {editor_script}"
            with mock.patch.dict(os.environ, {"EDITOR": editor_cmd}, clear=False):
                os.environ.pop("VISUAL", None)
                # Inputs: [1] Minor, print brief? n, re-open editor? (Enter -> default y)
                rc_fix, transcript_fix = _run(
                    repo_dir, "1\nn\n\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_fix, 0, transcript_fix)
            self.assertIn("Invalid changelog entry", transcript_fix)
            self.assertIn("<tr><td>MY-CUSTOM-EDIT</td></tr>", transcript_fix)

            with mock.patch.dict(os.environ, {"EDITOR": editor_cmd}, clear=False):
                os.environ.pop("VISUAL", None)
                # Declining re-edit aborts cleanly.
                rc_abort, transcript_abort = _run(
                    repo_dir, "1\nn\nn\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_abort, 1)
            self.assertIn("Invalid changelog entry", transcript_abort)

    def test_declining_pre_generation_confirmation_leaves_repo_untouched(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            # Inputs: [2] Major (31.0), print brief? n, proceed? n
            rc, transcript = _run(repo_dir, "2\nn\nn\n")
            self.assertEqual(rc, 0)
            self.assertIn("[1] Minor bump -> 30.2", transcript)
            self.assertIn("[2] Major bump -> 31.0", transcript)
            self.assertIn("30.1 -> 31.0 (major)", transcript)
            self.assertIn("Aborted before making any changes.", transcript)
            self.assertFalse((repo_dir / "data/releases/31.0").exists())
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )

    def test_failing_unit_tests_block_commit_and_print_revert_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            mod_name = f"test_rel_fail_{abs(hash(repo_dir))}"
            (repo_dir / "software/tests" / f"{mod_name}.py").write_text(
                "import unittest\n"
                "class Boom(unittest.TestCase):\n"
                "    def test_boom(self):\n        self.fail('boom')\n",
                encoding="utf-8",
            )
            repo.run(["add", f"software/tests/{mod_name}.py"])
            repo.run(["commit", "-m", "Add failing test"])
            head_before = repo.run(["rev-parse", "HEAD"]).stdout.strip()

            with self.assertLogs("scripts.build", level="ERROR") as logs:
                rc, transcript = _run(repo_dir, "1\nn\ny\n")
            self.assertEqual(rc, 1)
            self.assertTrue(any("Unit tests failed" in m for m in logs.output))
            self.assertIn("Build/verification failed", transcript)
            self.assertIn("git checkout --", transcript)
            self.assertEqual(
                repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before
            )

    def test_build_exception_prints_revert_hint_and_blocks_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            head_before = repo.run(["rev-parse", "HEAD"]).stdout.strip()

            with mock.patch.object(
                release_cli, "run_build", side_effect=RuntimeError("bad turtle")
            ):
                rc, transcript = _run(repo_dir, "1\nn\ny\n")
            self.assertEqual(rc, 1)
            self.assertIn("Release build failed: bad turtle", transcript)
            self.assertIn("git checkout --", transcript)
            self.assertEqual(
                repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before
            )

    def test_full_release_flow_commits_tags_pushes_and_deploys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            external_cmds: list[list[str]] = []

            # Inputs: [1] Minor (30.2), print brief? n, proceed build? y,
            # commit/tag? y, push? y, gcloud target [3] prod only, migrate? y
            rc, transcript = _run(
                repo_dir,
                "1\nn\ny\ny\ny\n3\ny\n",
                run_cmd=_hybrid_runner(external_cmds),
            )

            self.assertEqual(rc, 0, transcript)
            self.assertIn("Deployed 30-2 to schemaorgae (https://schema.org).", transcript)
            self.assertIn(
                '"schemaversion": "30.2"',
                (repo_dir / "versions.json").read_text(encoding="utf-8"),
            )
            self.assertIn(
                'version = "30.2"',
                (repo_dir / "software/pyproject.toml").read_text(encoding="utf-8"),
            )
            self.assertIn(
                '<span id="v30.2"></span>',
                (repo_dir / "docs/releases.html").read_text(encoding="utf-8"),
            )
            self.assertTrue(
                (repo_dir / "data/releases/30.2/schemaorg-all-https.ttl").is_file()
            )
            self.assertTrue(
                (repo_dir / "software/site/terms/types/W/Widget.html").is_file()
            )
            self.assertFalse((repo_dir / "software/site/releases").exists())
            self.assertFalse((repo_dir / "software/site/schemaorg.yaml").exists())

            head_msg = repo.run(["log", "-1", "--format=%s"]).stdout.strip()
            self.assertEqual(head_msg, "Release 30.2")
            tags = repo.run(["tag", "-l"]).stdout.splitlines()
            self.assertIn("v30.2", tags)

            self.assertEqual(
                external_cmds[0],
                ["git", "push", "--", "origin", "HEAD", "refs/tags/v30.2"],
            )
            self.assertTrue(
                any(
                    "deploy" in c and "--version=30-2" in c
                    for c in external_cmds
                )
            )
            self.assertTrue(
                any(
                    "set-traffic" in c and "--splits=30-2=1" in c
                    for c in external_cmds
                )
            )

    def test_failed_git_push_stops_before_deploy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            external_cmds: list[list[str]] = []

            def failing_push_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["git", "push"]:
                    external_cmds.append(cmd)
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="! [rejected] non-fast-forward\n"
                    )
                if cmd[0] == "gcloud":
                    external_cmds.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                kwargs.setdefault("capture_output", True)
                kwargs.setdefault("text", True)
                return subprocess.run(cmd, **kwargs)

            rc, transcript = _run(
                repo_dir, "1\nn\ny\ny\ny\n", run_cmd=failing_push_runner
            )
            self.assertEqual(rc, 1)
            self.assertIn("git push failed", transcript)
            self.assertIn("non-fast-forward", transcript)
            self.assertEqual(
                repo.run(["log", "-1", "--format=%s"]).stdout.strip(),
                "Release 30.2",
            )
            self.assertIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())
            self.assertFalse(any(c[0] == "gcloud" for c in external_cmds))

    def test_declining_push_preserves_local_commit_and_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            external_cmds: list[list[str]] = []

            # Inputs: [1] Minor (30.2), print brief? n, proceed build? y,
            # commit/tag? y, push? n, gcloud [4] skip
            rc, transcript = _run(
                repo_dir,
                "1\nn\ny\ny\nn\n4\n",
                run_cmd=_hybrid_runner(external_cmds),
            )
            self.assertEqual(rc, 0, transcript)
            self.assertEqual(external_cmds, [])
            self.assertIn("git push origin HEAD refs/tags/v30.2", transcript)
            self.assertEqual(
                repo.run(["log", "-1", "--format=%s"]).stdout.strip(),
                "Release 30.2",
            )
            self.assertIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

    def test_deploy_gates_handle_qa_pause_overwrite_decline_and_missing_gcloud(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            (repo_dir / "software/site/gcloud").mkdir(parents=True)
            (repo_dir / "software/site/gcloud/stagingschemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            (repo_dir / "software/site/gcloud/schemaorg.yaml").write_text(
                "service: default\n", encoding="utf-8"
            )
            layout = release_cli.InputLayout(repo_dir)

            # [1] Staging then Prod, bare Enter on migrate -> defaults False; QA? n -> stops before prod.
            cmds: list[list[str]] = []
            buf = io.StringIO()
            rc = release_cli._deploy_to_gcloud(
                layout, "30.2", "30-2", buf, io.StringIO("1\n\nn\n"),
                _hybrid_runner(cmds),
            )
            self.assertEqual(rc, 0)
            qa_out = buf.getvalue()
            self.assertIn(
                "https://30-2-dot-schemaorg-staging.uc.r.appspot.com/docs/qa.html",
                qa_out,
            )
            self.assertIn("Stopped before production upload.", qa_out)
            self.assertFalse(any("set-traffic" in c for c in cmds))
            self.assertFalse(any("schemaorgae" in c for c in cmds))

            # Declined live overwrite stops cleanly without reporting "Deployed".
            def conflict_runner(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout="30-2\n",
                    stderr="",
                )

            buf2 = io.StringIO()
            rc2 = release_cli._deploy_to_gcloud(
                layout, "30.2", "30-2", buf2, io.StringIO("3\ny\nn\n"),
                conflict_runner,
            )
            self.assertEqual(rc2, 0)
            self.assertIn("Skipped deploy to schemaorgae.", buf2.getvalue())
            self.assertNotIn("Deployed 30-2", buf2.getvalue())

            # Missing gcloud binary returns 1 cleanly via FileNotFoundError.
            def missing_gcloud(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                raise FileNotFoundError(2, "No such file", "gcloud")

            buf3 = io.StringIO()
            rc3 = release_cli._deploy_to_gcloud(
                layout, "30.2", "30-2", buf3, io.StringIO("3\ny\n"),
                missing_gcloud,
            )
            self.assertEqual(rc3, 1)
            self.assertIn("'gcloud' CLI not found on PATH", buf3.getvalue())

            # gcloud permission error preserves bracketed tokens cleanly.
            def perm_error(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout="",
                    stderr="ERROR: [user@example.com] denied on [schemaorg-staging] [/red]",
                )

            buf4 = io.StringIO()
            rc4 = release_cli._deploy_to_gcloud(
                layout, "30.2", "30-2", buf4, io.StringIO("2\nn\n"),
                perm_error,
            )
            self.assertEqual(rc4, 1)
            self.assertIn("[schemaorg-staging]", buf4.getvalue())
            self.assertIn("[/red]", buf4.getvalue())

            # Pre-existing software/site/releases returns 1 via FileExistsError.
            existing = repo_dir / "software/site/releases/keep.txt"
            existing.parent.mkdir(parents=True)
            existing.write_text("keep", encoding="utf-8")
            buf5 = io.StringIO()
            rc5 = release_cli._deploy_to_gcloud(
                layout, "30.2", "30-2", buf5, io.StringIO("2\nn\n"),
                _hybrid_runner([]),
            )
            self.assertEqual(rc5, 1)
            self.assertIn("Deploy failed:", buf5.getvalue())
            self.assertTrue(existing.is_file())


if __name__ == "__main__":
    unittest.main()
