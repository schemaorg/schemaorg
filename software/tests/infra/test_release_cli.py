from __future__ import annotations

import contextlib
from datetime import date
import functools
import io
import logging
import multiprocessing.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

import pyperclip  # type: ignore[import-untyped]
from rich.console import Console

from gcloud.deploy import TARGETS, staging_target
from schemaorg import constants
from schemaorg.executor import SEQUENTIAL
from schemaorg.progress import (
    LogProgressReporter,
    NullProgressReporter,
    RichProgressReporter,
)
from schemaorg.release.git_repo import GitRepo
from schemaorg.rich_ext import configure_rich_logging
from schemaorg.testing import (
    MINI_TTL as _MINI_TTL,
    create_mini_repo as _create_mini_repo,
)
import scripts.release as release_cli


def _make_console(width: int = 120) -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=False, width=width), buf


def _build_mini_git_repo(repo_dir: Path) -> GitRepo:
    _create_mini_repo(repo_dir)
    repo = GitRepo(repo_dir)
    repo.run(["init", "-b", "main"])
    repo.run(["config", "user.email", "test@example.com"])
    repo.run(["config", "user.name", "Tester"])
    # Prevent detached git maintenance/gc from racing shutil.copytree on .git/objects/.
    repo.run(["config", "maintenance.auto", "false"])
    repo.run(["config", "gc.auto", "0"])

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
    (repo_dir / "software/gcloud/other.yaml").write_text(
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
    release_cli.run_build(
        options=release_cli.BuildOptions(
            schema=True,
            site=False,
            tests=False,
            validate=False,
            output_dir=None,
            version="next",
            clean=False,
            terms=(),
            pages=(),
            jobs=None,
        ),
        input_layout=release_cli.InputLayout(repo_dir),
        default_site_dir=repo_dir / "software/site",
        tests_dir=repo_dir / "software/tests",
        progress=NullProgressReporter(),
        cpu_executor=SEQUENTIAL,
    )
    repo.run(["add", "data/schema.ttl", "data/releases/next"])
    repo.run(["commit", "-m", "Add Widget class for schema release (#5001)"])

    (repo_dir / "software/note.txt").write_text("infra tweak\n", encoding="utf-8")
    repo.run(["add", "software/note.txt"])
    repo.run(["commit", "-m", "Improve build script (#5002)"])

    (repo_dir / "data/public_stats/google/2026/11").mkdir(parents=True)
    (repo_dir / "data/public_stats/google/2026/11/data_2026_11.json").write_text(
        '[{"Name": "https://schema.org/Widget", "Domain Bucket": "< 1K"}]\n',
        encoding="utf-8",
    )
    repo.run(["add", "data/public_stats"])
    repo.run(["commit", "-m", "Monthly stats update (#5003)"])
    return repo


@functools.cache
def _template_repo() -> Path:
    tmp = tempfile.TemporaryDirectory()
    tpl = Path(tmp.name) / "template"
    try:
        _build_mini_git_repo(tpl)
    except BaseException:
        tmp.cleanup()
        raise
    # Finalize runs on both main-process and forked-worker exit (atexit does not).
    multiprocessing.util.Finalize(None, tmp.cleanup, exitpriority=10)
    return tpl


def _create_mini_git_repo(repo_dir: Path) -> GitRepo:
    shutil.copytree(_template_repo(), repo_dir)
    return GitRepo(repo_dir)


def _evict_repo_test_modules(repo_dir: Path) -> None:
    tests_dir = repo_dir / "software/tests"
    if tests_dir.is_dir():
        for path in tests_dir.glob("test_*.py"):
            sys.modules.pop(path.stem, None)


def _identity(text: str) -> str:
    return text


def _run(
    repo_dir: Path,
    inputs: str,
    *,
    dry_run: bool = False,
    release_mode: bool = False,
    staging_project: str = TARGETS["staging"].project,
    width: int = 120,
    editor_fn: release_cli.EditorFn | None = _identity,
    clipboard_fn: release_cli.ClipboardFn | None = None,
    run_cmd: Any = None,
    rich_progress: bool = False,
) -> tuple[int, str]:
    console, buf = _make_console(width=width)
    effective_run_cmd = _hybrid_runner([]) if run_cmd is None else run_cmd
    _evict_repo_test_modules(repo_dir)
    try:
        with mock.patch("sys.stdin", io.StringIO(inputs)):
            rc = release_cli.run_release(
                repo_root=repo_dir,
                dry_run=dry_run,
                release_date="2026-11-20",
                progress=(
                    RichProgressReporter(console=console)
                    if rich_progress
                    else NullProgressReporter()
                ),
                cpu_executor=SEQUENTIAL,
                console=console,
                editor_fn=editor_fn,
                clipboard_fn=clipboard_fn or (lambda _text: None),
                run_cmd=effective_run_cmd,
                release_mode=release_mode,
                staging_target=staging_target(staging_project),
            )
    finally:
        _evict_repo_test_modules(repo_dir)
    return rc, buf.getvalue()


def _hybrid_runner(external_cmds: list[list[str]]):
    def runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "gcloud":
            external_cmds.append(cmd)
            stdout = "tester@example.com\n" if len(cmd) > 1 and cmd[1] == "auth" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if cmd[:2] == ["git", "push"]:
            external_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        kwargs.setdefault("capture_output", True)
        kwargs.setdefault("text", True)
        return subprocess.run(cmd, **kwargs)
    return runner


class TestReleaseCli(unittest.TestCase):
    def test_parse_args_defaults_normalizes_date_and_rejects_output_dir(self) -> None:
        defaults = release_cli.parse_args([])
        self.assertFalse(defaults.release)
        self.assertEqual(defaults.staging_target.project, "schemaorg-staging")
        self.assertFalse(defaults.staging_target.is_production)
        self.assertFalse(defaults.dry_run)
        self.assertEqual(defaults.date, date.today().isoformat())
        self.assertIsNone(defaults.jobs)

        args = release_cli.parse_args(
            ["--release", "--staging-project", "my-staging", "--dry-run", "--date", "2026-1-5", "-j", "2"]
        )
        self.assertTrue(args.release)
        self.assertEqual(args.staging_target.project, "my-staging")
        self.assertFalse(args.staging_target.is_production)
        self.assertTrue(args.dry_run)
        self.assertEqual(args.date, "2026-01-05")
        self.assertEqual(args.jobs, 2)
        for bad_argv in (["-o", "/tmp/nope"], ["--staging-project", "schemaorgae"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    release_cli.parse_args(bad_argv)

    def test_dry_run_prints_plan_and_cleans_up_temp_brief(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            # Inputs: [1] Minor (30.2), brief [p]rint (at 80 cols to verify soft_wrap)
            rc, transcript = _run(repo_dir, "1\np\n", dry_run=True, width=80)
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
            self.assertIn("Would deploy software/site/ to schemaorg-staging as version 30-2", transcript)
            self.assertNotIn("Would run: git commit", transcript)
            self.assertNotIn("Would run: git tag", transcript)
            self.assertFalse((repo_dir / "data/releases/30.2").exists())
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )
            # Temp brief directory is removed on exit (unwrapped even at narrow widths).
            brief_line = next(
                line for line in transcript.splitlines() if "brief.md" in line
            )
            brief_path = Path(brief_line.split(":", 1)[1].strip())
            self.assertEqual(brief_path.name, "brief.md")
            self.assertIn("sdo-release-", str(brief_path))
            self.assertFalse(brief_path.exists())

            # --release dry-run shows push branch -> prod deploy -> post-release tag.
            rc_rel, rel_out = _run(repo_dir, "1\ns\n", dry_run=True, release_mode=True)
            self.assertEqual(rc_rel, 0)
            self.assertIn('Would run: git commit -m "Release 30.2"', rel_out)
            self.assertIn("Would run: git push origin main", rel_out)
            self.assertIn("Would run: git push origin refs/tags/v30.2", rel_out)

    def test_brief_clipboard_and_editor_options_with_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            # [c] Copy brief to clipboard succeeds (case-insensitive).
            copied: list[str] = []
            rc, transcript = _run(
                repo_dir, "1\nC\n", dry_run=True, clipboard_fn=copied.append
            )
            self.assertEqual(rc, 0, transcript)
            self.assertIn("Copied changelog brief to clipboard.", transcript)
            self.assertEqual(len(copied), 1)
            self.assertIn("PR #5001", copied[0])

            # Clipboard error warns and re-prompts cleanly (c fails -> s skip).
            def broken_clip(_text: str) -> None:
                raise pyperclip.PyperclipException("no clipboard mechanism")

            rc2, transcript2 = _run(
                repo_dir, "1\nc\ns\n", dry_run=True, clipboard_fn=broken_clip
            )
            self.assertEqual(rc2, 0, transcript2)
            self.assertIn("Could not copy to clipboard", transcript2)

            # Clipboard OSError also warns and re-prompts cleanly.
            def os_err_clip(_text: str) -> None:
                raise OSError("xclip missing")

            rc_os, transcript_os = _run(
                repo_dir, "1\nc\ns\n", dry_run=True, clipboard_fn=os_err_clip
            )
            self.assertEqual(rc_os, 0, transcript_os)
            self.assertIn("Could not copy to clipboard (xclip missing)", transcript_os)

            # [e] Open brief in editor launches EDITOR on brief.md; unset or failing EDITOR warns & re-prompts.
            seen_file = Path(tmp) / "opened_brief.txt"
            viewer = Path(tmp) / "view_brief.py"
            viewer.write_text(
                f"import pathlib, sys\n"
                f"pathlib.Path({str(seen_file)!r}).write_text("
                "pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'), encoding='utf-8')\n",
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ, {"EDITOR": f"{sys.executable} {viewer}"}, clear=False
            ):
                os.environ.pop("VISUAL", None)
                rc3, transcript3 = _run(repo_dir, "1\ne\n", dry_run=True)
            self.assertEqual(rc3, 0, transcript3)
            self.assertIn("PR #5001", seen_file.read_text(encoding="utf-8"))

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("VISUAL", None)
                os.environ.pop("EDITOR", None)
                rc4, transcript4 = _run(repo_dir, "1\ne\ns\n", dry_run=True)
            self.assertEqual(rc4, 0, transcript4)
            self.assertIn("Neither $VISUAL nor $EDITOR is set", transcript4)

            with mock.patch.dict(
                os.environ,
                {"EDITOR": f"{sys.executable} -c 'import sys; sys.exit(2)'"},
                clear=False,
            ):
                os.environ.pop("VISUAL", None)
                rc5, transcript5 = _run(repo_dir, "1\ne\ns\n", dry_run=True)
            self.assertEqual(rc5, 0, transcript5)
            self.assertIn("Could not open brief in", transcript5)

    def test_aborts_on_dirty_tracked_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            (repo_dir / "versions.json").write_text("dirty\n", encoding="utf-8")

            rc, transcript = _run(repo_dir, "1\n", dry_run=True)
            self.assertEqual(rc, 1)
            self.assertIn("not clean", transcript)

    def test_release_mode_requires_main_branch_and_allows_staging_elsewhere(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            repo.run(["checkout", "-b", "feature"])

            rc_feat, out_feat = _run(repo_dir, "", release_mode=True)
            self.assertEqual(rc_feat, 1)
            self.assertIn("must run on 'main'", out_feat)
            self.assertIn("feature", out_feat)

            # Staging dry-run still works on a feature branch.
            rc_stage, out_stage = _run(repo_dir, "1\ns\n", dry_run=True)
            self.assertEqual(rc_stage, 0, out_stage)

            repo.run(["checkout", "--detach", "HEAD"])
            rc_det, out_det = _run(repo_dir, "", release_mode=True)
            self.assertEqual(rc_det, 1)
            self.assertIn("detached HEAD", out_det)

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
            # Tracked 30.2 directory passes preflight and is caught by check_target_available.
            existing_rel = repo_dir / "data/releases/30.2/schemaorg.owl"
            existing_rel.parent.mkdir(parents=True)
            existing_rel.write_text("<owl/>", encoding="utf-8")
            repo.run(["add", "data/releases/30.2"])
            repo.run(["commit", "-m", "Existing 30.2"])
            rc2, transcript2 = _run(repo_dir, "1\n", editor_fn=fail_if_called)
            self.assertEqual(rc2, 1)
            self.assertIn("release directory", transcript2)
            self.assertIn("already exists", transcript2)
            self.assertIn("tracked in Git", transcript2)
            self.assertNotIn("rm -rf", transcript2)
            self.assertFalse(editor_called)
            repo.run(["reset", "--hard", "HEAD~1"])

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
                        repo_dir, "1\ns\n", dry_run=True, editor_fn=None
                    )
                self.assertEqual(rc, 0)
                self.assertIn("neither $VISUAL nor $EDITOR is set", transcript)

            # Whitespace-only VISUAL must fall back to EDITOR.
            with mock.patch.dict(
                os.environ, {"VISUAL": "   ", "EDITOR": "true"}, clear=False
            ):
                rc_vis, transcript_vis = _run(
                    repo_dir, "1\ns\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_vis, 0)
            self.assertNotIn("neither $VISUAL nor $EDITOR is set", transcript_vis)

            for bad_editor in ("false", "no-such-editor-binary-xyz", "vim 'unclosed"):
                with mock.patch.dict(os.environ, {"EDITOR": bad_editor}, clear=False):
                    os.environ.pop("VISUAL", None)
                    rc2, transcript2 = _run(
                        repo_dir, "1\ns\n", dry_run=True, editor_fn=None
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
                repo_dir, "1\ns\n", editor_fn=lambda _t: "<track>not a tr</tr>"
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
                # Blank line is rejected (no default), then explicit 'y' re-opens editor.
                rc_fix, transcript_fix = _run(
                    repo_dir, "1\ns\n\ny\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_fix, 0, transcript_fix)
            self.assertIn("Please enter Y or N", transcript_fix)
            self.assertIn("Invalid changelog entry", transcript_fix)
            self.assertIn("<tr><td>MY-CUSTOM-EDIT</td></tr>", transcript_fix)

            with mock.patch.dict(os.environ, {"EDITOR": editor_cmd}, clear=False):
                os.environ.pop("VISUAL", None)
                # EOF at re-edit prompt aborts cleanly instead of looping.
                rc_eof, transcript_eof = _run(
                    repo_dir, "1\ns\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_eof, 1)
            self.assertIn("Aborted (end of input).", transcript_eof)

            with mock.patch.dict(os.environ, {"EDITOR": editor_cmd}, clear=False):
                os.environ.pop("VISUAL", None)
                # Declining re-edit aborts cleanly.
                rc_abort, transcript_abort = _run(
                    repo_dir, "1\ns\nn\n", dry_run=True, editor_fn=None
                )
            self.assertEqual(rc_abort, 1)
            self.assertIn("Invalid changelog entry", transcript_abort)

    def test_declining_pre_generation_confirmation_leaves_repo_untouched(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            # Inputs: [2] Major (31.0), brief [s]kip, proceed? n
            rc, transcript = _run(repo_dir, "2\ns\nn\n")
            self.assertEqual(rc, 0)
            self.assertIn("[1] Minor bump -> 30.2", transcript)
            self.assertIn("[2] Major bump -> 31.0", transcript)
            self.assertIn("30.1 -> 31.0 (major)", transcript)
            self.assertIn("Aborted before making any changes.", transcript)
            self.assertFalse((repo_dir / "data/releases/31.0").exists())
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )

    def test_preflight_failing_unit_tests_abort_before_prompts(self) -> None:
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
            editor_called = False

            def fail_if_called(text: str) -> str:
                nonlocal editor_called
                editor_called = True
                return text

            with self.assertLogs("scripts.build", level="ERROR") as logs:
                rc, transcript = _run(repo_dir, "", editor_fn=fail_if_called)
            self.assertEqual(rc, 1)
            self.assertTrue(any("Unit tests failed" in m for m in logs.output))
            self.assertIn("Preflight build/verification failed", transcript)
            self.assertFalse(editor_called)
            self.assertIn(
                '"30.1"', (repo_dir / "versions.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before
            )

    def test_build_exception_prints_revert_hint_and_blocks_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            head_before = repo.run(["rev-parse", "HEAD"]).stdout.strip()

            err = RuntimeError("bad turtle")
            err.add_note("While validating example eg-boom")
            with mock.patch.object(
                release_cli, "run_build", side_effect=[0, err]
            ):
                rc, transcript = _run(repo_dir, "1\ns\ny\n")
            self.assertEqual(rc, 1)
            self.assertIn("Release build failed: bad turtle", transcript)
            self.assertIn("Traceback (most recent call last):", transcript)
            self.assertIn("RuntimeError: bad turtle", transcript)
            self.assertIn("While validating example eg-boom", transcript)
            self.assertIn("git checkout --", transcript)
            self.assertEqual(
                repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before
            )

    def test_full_release_flow_commits_tags_pushes_and_deploys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            external_cmds: list[list[str]] = []

            # --release mode: [1] Minor (30.2), brief [s]kip, build? y,
            # target Enter (default [1] Prod), commit? y, push? y, migrate? y, tag? y
            rc, transcript = _run(
                repo_dir,
                "1\ns\ny\n\ny\ny\ny\ny\n",
                release_mode=True,
                run_cmd=_hybrid_runner(external_cmds),
                rich_progress=True,
            )

            self.assertEqual(rc, 0, transcript)
            self.assertIn("GCloud preflight OK: tester@example.com -> schemaorgae", transcript)
            self.assertIn("Preflight build & checks (next)", transcript)
            self.assertIn("Comparing vocabulary graphs", transcript)
            self.assertIn(f"Releasing {constants.SITENAME} (30.2)", transcript)
            self.assertIn("Exporting release files (30.2)", transcript)
            self.assertIn("Loading site bundle (30.2)", transcript)
            self.assertIn("Preparing static site files", transcript)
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

            # Ordering: preflight -> push branch -> prod deploy -> prod migrate -> post-release tag push.
            idx_preflight = next(
                i for i, c in enumerate(external_cmds) if "--limit=1" in c
            )
            idx_push = external_cmds.index(["git", "push", "--", "origin", "main"])
            idx_deploy = next(
                i for i, c in enumerate(external_cmds) if "deploy" in c and "--version=30-2" in c
            )
            idx_migrate = next(
                i for i, c in enumerate(external_cmds) if "set-traffic" in c and "--splits=30-2=1" in c
            )
            idx_tag = external_cmds.index(["git", "push", "--", "origin", "refs/tags/v30.2"])
            self.assertLess(idx_preflight, idx_push)
            self.assertLess(idx_push, idx_deploy)
            self.assertLess(idx_deploy, idx_migrate)
            self.assertLess(idx_migrate, idx_tag)

    def test_default_staging_mode_deploys_editable_staging_without_prod_or_tag(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            head_before = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            external_cmds: list[list[str]] = []

            # Default mode (release_mode=False): Enter selects [1] Staging,
            # schemaorgae is rejected, custom project accepted, migrate? n.
            rc, transcript = _run(
                repo_dir,
                "1\ns\ny\n\nschemaorgae\nmy-staging\nn\n",
                run_cmd=_hybrid_runner(external_cmds),
            )
            self.assertEqual(rc, 0, transcript)
            self.assertIn("Refusing to use production project 'schemaorgae'", transcript)
            self.assertIn("Deployed 30-2 to my-staging", transcript)
            self.assertIn("NOT LIVE", transcript)
            self.assertIn("Staging Next Steps", transcript)
            self.assertIn("gcloud_deploy --project my-staging --version 30.2", transcript)
            self.assertEqual(repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before)
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())
            self.assertFalse(any(c[:2] == ["git", "push"] for c in external_cmds))
            self.assertFalse(any("schemaorgae" in c for c in external_cmds))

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
                    stdout = "tester@example.com\n" if len(cmd) > 1 and cmd[1] == "auth" else ""
                    return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
                kwargs.setdefault("capture_output", True)
                kwargs.setdefault("text", True)
                return subprocess.run(cmd, **kwargs)

            rc, transcript = _run(
                repo_dir, "1\ns\ny\n1\ny\ny\n",
                release_mode=True,
                run_cmd=failing_push_runner,
            )
            self.assertEqual(rc, 1)
            self.assertIn("git push failed", transcript)
            self.assertIn("non-fast-forward", transcript)
            self.assertEqual(
                repo.run(["log", "-1", "--format=%s"]).stdout.strip(),
                "Release 30.2",
            )
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())
            self.assertFalse(any("deploy" in c for c in external_cmds))

    def test_declining_commit_or_push_blocks_prod_and_tag(self) -> None:
        # Declining commit prints revert hint and never pushes/deploys/tags.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            head_before = repo.run(["rev-parse", "HEAD"]).stdout.strip()
            external_cmds: list[list[str]] = []

            rc, transcript = _run(
                repo_dir, "1\ns\ny\n1\nn\n",
                release_mode=True,
                run_cmd=_hybrid_runner(external_cmds),
            )
            self.assertEqual(rc, 0, transcript)
            self.assertFalse(any(c[:2] == ["git", "push"] or "deploy" in c for c in external_cmds))
            self.assertIn("git checkout --", transcript)
            self.assertEqual(repo.run(["rev-parse", "HEAD"]).stdout.strip(), head_before)
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

        # Declining push preserves local commit and blocks prod deploy & tag.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            external_cmds = []

            rc2, transcript2 = _run(
                repo_dir, "1\ns\ny\n1\ny\nn\n",
                release_mode=True,
                run_cmd=_hybrid_runner(external_cmds),
            )
            self.assertEqual(rc2, 0, transcript2)
            self.assertFalse(any(c[:2] == ["git", "push"] or "deploy" in c for c in external_cmds))
            self.assertIn("git push origin main", transcript2)
            self.assertEqual(
                repo.run(["log", "-1", "--format=%s"]).stdout.strip(),
                "Release 30.2",
            )
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

    def test_eof_and_keyboard_interrupt_after_mutation_print_revert_hint(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            # Immediate EOF at the first prompt exits cleanly (no infinite loop).
            rc_eof, out_eof = _run(repo_dir, "")
            self.assertEqual(rc_eof, 1)
            self.assertIn("Aborted (end of input).", out_eof)

            # Skipping GCloud upload under --release holds the post-release tag.
            with tempfile.TemporaryDirectory() as tmp3:
                repo_dir3 = Path(tmp3) / "repo"
                repo3 = _create_mini_git_repo(repo_dir3)
                cmds3: list[list[str]] = []
                # [1] Minor, brief [s]kip, build? y, [3] Skip GCloud, commit? y, push? y
                rc3, out3 = _run(
                    repo_dir3, "1\ns\ny\n3\ny\ny\n",
                    release_mode=True,
                    run_cmd=_hybrid_runner(cmds3),
                )
                self.assertEqual(rc3, 0, out3)
                self.assertIn("Holding post-release tag v30.2", out3)
                self.assertIn('git tag -a v30.2 -m "Release 30.2"', out3)
                self.assertNotIn("v30.2", repo3.run(["tag", "-l"]).stdout.splitlines())

            # Post-commit EOF at push prompt must not print a destructive rm -rf revert hint.
            with tempfile.TemporaryDirectory() as tmp4:
                repo_dir4 = Path(tmp4) / "repo"
                _create_mini_git_repo(repo_dir4)
                rc4, out4 = _run(
                    repo_dir4, "1\ns\ny\n1\ny\n",
                    release_mode=True,
                    run_cmd=_hybrid_runner([]),
                )
                self.assertEqual(rc4, 1)
                self.assertIn("Aborted (end of input).", out4)
                self.assertNotIn("rm -rf", out4)

            with mock.patch.object(
                release_cli, "run_build", side_effect=[0, KeyboardInterrupt()]
            ):
                rc, out = _run(repo_dir, "1\ns\ny\n", width=55)
            self.assertEqual(rc, 130)
            self.assertIn("Aborted (interrupted).", out)
            self.assertTrue(
                any(
                    "git reset --quiet HEAD --" in line and "rm -rf data/releases/30.2" in line
                    for line in out.splitlines()
                ),
                out,
            )

    def test_post_deploy_tag_hold_decline_and_push_failure(self) -> None:
        # Unmigrated prod preview deploy holds v30.2 and prints the tag command.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            cmds: list[list[str]] = []
            # [1] Minor, brief [s]kip, build? y, target [1] Prod, commit? y, push? y, migrate? n
            rc, out = _run(
                repo_dir, "1\ns\ny\n1\ny\ny\nn\n",
                release_mode=True,
                run_cmd=_hybrid_runner(cmds),
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Holding post-release tag v30.2", out)
            self.assertIn(
                'git tag -a v30.2 -m "Release 30.2" && git push origin refs/tags/v30.2',
                out,
            )
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

        # Declining the post-release tag prompt prints the hint and leaves no tag.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            cmds = []
            rc, out = _run(
                repo_dir, "1\ns\ny\n1\ny\ny\ny\nn\n",
                release_mode=True,
                run_cmd=_hybrid_runner(cmds),
            )
            self.assertEqual(rc, 0, out)
            self.assertIn('git tag -a v30.2 -m "Release 30.2"', out)
            self.assertNotIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

        # Failed tag push preserves the local tag and exits 1 with stderr.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)

            def failing_tag_push(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd == ["git", "push", "--", "origin", "refs/tags/v30.2"]:
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="! [rejected] tag exists\n"
                    )
                if cmd[0] == "gcloud" or cmd[:2] == ["git", "push"]:
                    stdout = (
                        "tester@example.com\n"
                        if cmd[0] == "gcloud" and len(cmd) > 1 and cmd[1] == "auth"
                        else ""
                    )
                    return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
                kwargs.setdefault("capture_output", True)
                kwargs.setdefault("text", True)
                return subprocess.run(cmd, **kwargs)

            rc, out = _run(
                repo_dir, "1\ns\ny\n1\ny\ny\ny\ny\n",
                release_mode=True,
                run_cmd=failing_tag_push,
            )
            self.assertEqual(rc, 1)
            self.assertIn("pushing tag v30.2 failed", out)
            self.assertIn("tag exists", out)
            self.assertIn("v30.2", repo.run(["tag", "-l"]).stdout.splitlines())

    def test_preflight_blocks_untracked_release_dir_gcloud_abort_and_stays_readonly(
        self,
    ) -> None:
        # 1. Leftover untracked paths (populated, empty with space, stray file) fail before gcloud or build.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            leftover = repo_dir / "data/releases/30.2/schemaorg.owl"
            leftover.parent.mkdir(parents=True)
            leftover.write_text("<owl/>", encoding="utf-8")
            (repo_dir / "data/releases/30.2 old").mkdir()
            (repo_dir / "data/releases/notes.txt").write_text("hi", encoding="utf-8")

            with mock.patch.object(release_cli, "run_build") as mock_build:
                rc, out = _run(repo_dir, "")
            self.assertEqual(rc, 1)
            self.assertIn("Untracked release paths:", out)
            self.assertIn("  data/releases/notes.txt\n", out)
            self.assertIn(
                "rm -rf data/releases/30.2 'data/releases/30.2 old' data/releases/notes.txt",
                out,
            )
            mock_build.assert_not_called()

        # 1b. Untracked file inside data/releases/next/ aborts before gcloud or build and stays intact.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            stray_next = repo_dir / "data/releases/next/stray.txt"
            stray_next.write_text("keep me\n", encoding="utf-8")
            external_cmds: list[list[str]] = []
            with mock.patch.object(release_cli, "run_build") as mock_build:
                rc1b, out1b = _run(repo_dir, "", run_cmd=_hybrid_runner(external_cmds))
            self.assertEqual(rc1b, 1)
            self.assertIn("data/releases/next/stray.txt", out1b)
            self.assertEqual(stray_next.read_text(encoding="utf-8"), "keep me\n")
            self.assertEqual(external_cmds, [])
            mock_build.assert_not_called()

        # 2. GCloud auth failure aborts BEFORE running the preflight build on [a].
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            def expired_gcloud(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[0] == "gcloud":
                    if cmd[1] == "auth":
                        return subprocess.CompletedProcess(
                            cmd, 0, stdout="dev@example.com\n", stderr=""
                        )
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="ERROR: Reauthentication needed\n"
                    )
                kwargs.setdefault("capture_output", True)
                kwargs.setdefault("text", True)
                return subprocess.run(cmd, **kwargs)

            with mock.patch.object(release_cli, "run_build") as mock_build:
                rc2, out2 = _run(repo_dir, "a\n", run_cmd=expired_gcloud)
            self.assertEqual(rc2, 1)
            self.assertIn("GCloud Preflight Failed", out2)
            self.assertIn("gcloud auth login", out2)
            self.assertIn("Aborted during preflight.", out2)
            mock_build.assert_not_called()

        # 3. Preflight never modifies data/releases/next/ or wipes software/site/.
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            next_file = repo_dir / "data/releases/next/schemaorg-all-https.ttl"
            original_next = next_file.read_text(encoding="utf-8")
            site_keep = repo_dir / "software/site/keep.txt"
            site_keep.parent.mkdir(parents=True, exist_ok=True)
            site_keep.write_text("stay\n", encoding="utf-8")

            rc3, out3 = _run(repo_dir, "1\ns\nn\n")
            self.assertEqual(rc3, 0, out3)
            self.assertIn("Aborted before making any changes.", out3)
            self.assertEqual(next_file.read_text(encoding="utf-8"), original_next)
            self.assertEqual(repo.dirty_tracked_files(), [])
            self.assertEqual(site_keep.read_text(encoding="utf-8"), "stay\n")

    def test_phase2_build_suppresses_warnings_while_preserving_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)
            root = logging.getLogger()
            saved_handlers = list(root.handlers)
            saved_level = root.level
            progress_log = logging.getLogger("schemaorg.progress")
            saved_progress_level = progress_log.level
            try:
                console, buf = _make_console()
                configure_rich_logging(console, level=logging.WARNING)
                progress_log.setLevel(logging.INFO)
                progress = LogProgressReporter(logger=progress_log)

                real_run_build = release_cli.run_build
                call_num = 0

                def instrumented_build(*args: Any, **kwargs: Any) -> int:
                    nonlocal call_num
                    call_num += 1
                    logging.getLogger("scripts.build").warning(
                        "synthetic warning call %d", call_num
                    )
                    progress_log.warning("synthetic progress warning %d", call_num)
                    logging.getLogger("scripts.build").error(
                        "synthetic error call %d", call_num
                    )
                    return real_run_build(*args, **kwargs)

                with (
                    mock.patch.object(
                        release_cli, "run_build", side_effect=instrumented_build
                    ),
                    mock.patch("sys.stdin", io.StringIO("1\ns\ny\n2\n")),
                ):
                    rc = release_cli.run_release(
                        repo_root=repo_dir,
                        dry_run=False,
                        release_date="2026-11-20",
                        progress=progress,
                        cpu_executor=SEQUENTIAL,
                        console=console,
                        editor_fn=_identity,
                        clipboard_fn=lambda _t: None,
                        run_cmd=_hybrid_runner([]),
                        release_mode=False,
                        staging_target=TARGETS["staging"],
                    )
                transcript = buf.getvalue()
                self.assertEqual(rc, 0, transcript)
                # Phase 1 shows warnings; Phase 2 hides them (including build's -o/--version warning).
                self.assertIn("synthetic warning call 1", transcript)
                self.assertIn("synthetic progress warning 1", transcript)
                self.assertNotIn("synthetic warning call 2", transcript)
                self.assertNotIn("synthetic progress warning 2", transcript)
                self.assertNotIn("Unit tests inspect repository data/releases/next/", transcript)
                # ERROR logs and non-TTY Start/Done progress INFO still render in Phase 2.
                self.assertIn("synthetic error call 2", transcript)
                self.assertIn("Done: Releasing", transcript)
            finally:
                root.handlers = saved_handlers
                root.setLevel(saved_level)
                progress_log.setLevel(saved_progress_level)

    def test_failed_deploy_prints_standalone_retry_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            _create_mini_git_repo(repo_dir)

            def fail_on_deploy(
                cmd: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if cmd[0] == "gcloud":
                    if cmd[1] == "auth":
                        return subprocess.CompletedProcess(
                            cmd, 0, stdout="dev@example.com\n", stderr=""
                        )
                    if "--limit=1" in cmd:
                        return subprocess.CompletedProcess(
                            cmd, 0, stdout="30-1\n", stderr=""
                        )
                    return subprocess.CompletedProcess(
                        cmd, 1, stdout="", stderr="ERROR: credentials expired\n"
                    )
                kwargs.setdefault("capture_output", True)
                kwargs.setdefault("text", True)
                return subprocess.run(cmd, **kwargs)

            # [1] Minor, [s]kip brief, build? y, [1] Staging, Enter default, migrate? n, retry? n
            rc, out = _run(
                repo_dir,
                "1\ns\ny\n1\n\nn\nn\n",
                run_cmd=fail_on_deploy,
            )
            self.assertEqual(rc, 1)
            self.assertIn("Recovery Options", out)
            self.assertIn("gcloud_deploy --project schemaorg-staging --version 30.2", out)
            self.assertIn("rm -rf data/releases/30.2", out)

    def test_rich_prompts_and_outputs_preserve_colons(self) -> None:
        # Colon-delimited tokens in brief stay intact (not turned into Rich emoji).
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo = _create_mini_git_repo(repo_dir)
            (repo_dir / "software/note.txt").write_text("emoji check\n", encoding="utf-8")
            repo.run(["add", "software/note.txt"])
            repo.run(["commit", "-m", "Fix :bug: in schema:id:foo (#5004)"])

            rc, transcript = _run(
                repo_dir,
                "1\np\n",
                dry_run=True,
                staging_project="my-staging",
            )
            self.assertEqual(rc, 0, transcript)
            self.assertIn("Would deploy software/site/ to my-staging as version 30-2", transcript)
            self.assertIn("Fix :bug: in schema:id:foo", transcript)


if __name__ == "__main__":
    unittest.main()
