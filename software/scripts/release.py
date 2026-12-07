#!/usr/bin/env python3
"""Guided interactive wizard for cutting and deploying a Schema.org release.

Runs against canonical repository paths (versions.json, software/pyproject.toml,
docs/releases.html, data/releases/<version>/, and software/site/) with
confirmation gates before mutating files, pushing to Git, or deploying to
Google App Engine.

Common usage:
    release                     # Interactive minor/major release wizard
    release --dry-run           # Preview changelog brief and plan without writes
    release --date 2026-11-20   # Override release date (default: today)
    release -j 1                # Run build and test steps sequentially
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import date, datetime
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from typing import TextIO

from schemaorg import constants
from schemaorg.executor import TaskExecutor
from schemaorg.layout import (
    Domain,
    InputLayout,
    checkDataDirectories,
)
from schemaorg.progress import LogProgressReporter, ProgressReporter
from schemaorg.release.changelog import (
    ChangelogData,
    ReleaseChanges,
    render_changelog_brief,
    render_default_row,
)
from schemaorg.release.gcloud_deploy import (
    AppEngineTarget,
    TARGETS,
    appengine_version_id,
    deploy,
    version_url,
)
from schemaorg.release.git_repo import CmdRunner
from schemaorg.release.process import ReleaseProcess
from schemaorg.release.releases_html import validate_release_row
from schemaorg.version import VersionItem
from scripts.build import BuildOptions, run_build
import util.pretty_logger as pretty_logger

log: logging.Logger = logging.getLogger(__name__)
EditorFn = Callable[[str], str]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="release",
        description=(
            f"Guided wizard to cut a {constants.SITENAME} release: selects minor/major "
            "bump, generates a three-group LLM changelog brief, builds and validates "
            "release artifacts, commits/tags/pushes after confirmation, and deploys."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run discovery, prompts, and summary without modifying files, git, or GCloud.",
    )
    parser.add_argument(
        "--date",
        default=date.today().isoformat(),
        metavar="YYYY-MM-DD",
        help="Release date in YYYY-MM-DD format (default: %(default)s).",
    )
    parser.add_argument(
        "-j", "--jobs",
        type=int,
        default=None,
        metavar="N",
        help="Parallel worker count for release/site builds (default: CPU count).",
    )
    ns = parser.parse_args(argv)
    try:
        ns.date = datetime.strptime(ns.date, "%Y-%m-%d").date().isoformat()
    except ValueError:
        parser.error("--date must be in YYYY-MM-DD format")
    if ns.jobs is not None and ns.jobs < 1:
        parser.error("--jobs must be >= 1")
    return ns


def _writeln(out: TextIO, text: str = "") -> None:
    out.write(f"{text}\n")
    out.flush()


def _prompt_choice(
    label: str, choices: Sequence[str], out: TextIO, inp: TextIO
) -> str:
    opts = "/".join(choices)
    while True:
        out.write(f"{label} [{opts}]: ")
        out.flush()
        raw = inp.readline()
        if not raw:
            raise EOFError(f"EOF while reading {label}")
        ans = raw.strip()
        if ans in choices:
            return ans
        _writeln(out, f"Please enter one of: {', '.join(choices)}.")


def _confirm(
    question: str, *, default: bool, out: TextIO, inp: TextIO
) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        out.write(f"{question} [{hint}]: ")
        out.flush()
        raw = inp.readline()
        if not raw:
            return default
        ans = raw.strip().lower()
        if not ans:
            return default
        if ans in ("y", "yes"):
            return True
        if ans in ("n", "no"):
            return False
        _writeln(out, "Please enter y or n.")


def _prompt_version_choice(
    current: VersionItem, out: TextIO, inp: TextIO
) -> tuple[str, str]:
    major, minor = current.parts
    minor_ver, major_ver = f"{major}.{minor + 1}", f"{major + 1}.0"
    _writeln(out, "\nSelect Next Release Version")
    _writeln(out, f"Current published release: {current.number()} ({current.date()})")
    _writeln(out, f"  [1] Minor bump -> {minor_ver}")
    _writeln(out, f"  [2] Major bump -> {major_ver}")
    choice = _prompt_choice("Choice", ("1", "2"), out, inp)
    return (minor_ver, "minor") if choice == "1" else (major_ver, "major")


def _edit_text_in_editor(row_path: Path, out: TextIO) -> str:
    editor = (
        (os.environ.get("VISUAL") or "").strip()
        or (os.environ.get("EDITOR") or "").strip()
    )
    if not editor:
        _writeln(
            out,
            "Warning: neither $VISUAL nor $EDITOR is set; "
            "using starter changelog row unedited.",
        )
        return row_path.read_text(encoding="utf-8")
    cmd = shlex.split(editor)
    _writeln(
        out,
        f"\nOpening starter docs/releases.html <tr> entry in {editor} "
        f"({row_path}; paste LLM-summarized <tr> or edit directly)...",
    )
    subprocess.run([*cmd, str(row_path)], check=True)
    return row_path.read_text(encoding="utf-8")


def _format_commit_counts(changes: ReleaseChanges) -> str:
    return (
        f"{len(changes.schema_commits)} schema/data, "
        f"{len(changes.infra_commits)} infra/software, "
        f"{len(changes.other_commits)} other"
    )


def _render_release_summary(
    out: TextIO,
    data: ChangelogData,
    bump_kind: str,
    tag_name: str,
    ae_version: str,
    curated_row: str,
    release_dir_rel: str,
) -> None:
    diff = data.vocab_diff
    vocab_line = (
        f"+{len(diff.added)} added, -{len(diff.dropped)} dropped, "
        f"{diff.changed_count} changed"
        if diff is not None
        else "skipped"
    )
    ver = data.next_version
    _writeln(out, "\n--- Release Summary ---")
    _writeln(out, f"Version:         {data.previous_version} -> {ver} ({bump_kind})")
    _writeln(out, f"Release date:    {data.release_date}")
    _writeln(
        out,
        f"Baseline commit: {data.changes.baseline_sha} "
        f"({_format_commit_counts(data.changes)})",
    )
    _writeln(out, f"Vocab delta:     {vocab_line}")
    _writeln(out, f"Git tag:         {tag_name}")
    _writeln(out, f"App Engine ID:   {ae_version}")
    _writeln(out, "Will update:")
    for path in ReleaseProcess.METADATA_FILES:
        suffix = f' (version = "{ver}")' if path.endswith("pyproject.toml") else ""
        _writeln(out, f"  - {path}{suffix}")
    _writeln(out, "Will generate & verify:")
    _writeln(out, f"  - {release_dir_rel}/")
    _writeln(out, f"  - Run unit tests + SHACL validation against {ver}")
    _writeln(out, f"  - software/site/ (full site targeting {ver})")
    _writeln(out, "\n--- Changelog Preview ---")
    _writeln(out, curated_row)


def _prompt_gcloud_targets(out: TextIO, inp: TextIO) -> list[AppEngineTarget]:
    _writeln(out, "\nSelect GCloud Deployment Target")
    _writeln(out, "  [1] Staging then Prod (with QA pause)")
    _writeln(out, f"  [2] Staging only ({TARGETS['staging'].url})")
    _writeln(out, f"  [3] Prod only ({TARGETS['prod'].url})")
    _writeln(out, "  [4] Skip GCloud upload")
    choice = _prompt_choice("Target", ("1", "2", "3", "4"), out, inp)
    return {
        "1": [TARGETS["staging"], TARGETS["prod"]],
        "2": [TARGETS["staging"]],
        "3": [TARGETS["prod"]],
        "4": [],
    }[choice]


def _deploy_to_gcloud(
    input_layout: InputLayout,
    new_version: str,
    ae_version: str,
    out: TextIO,
    inp: TextIO,
    run_cmd: CmdRunner,
) -> int:
    targets = _prompt_gcloud_targets(out, inp)
    if not targets:
        return 0
    migrate = _confirm(
        "Migrate live traffic immediately after upload?",
        default=False, out=out, inp=inp,
    )
    site_dir = input_layout.root_dir / "software/site"
    deployed_url = ""
    for idx, gcloud_target in enumerate(targets):
        if idx > 0 and not _confirm(
            f"Staging QA complete ({deployed_url}/docs/qa.html)? "
            f"Proceed to deploy {gcloud_target.url}?",
            default=False, out=out, inp=inp,
        ):
            _writeln(out, "Stopped before production upload.")
            break
        try:
            deployed = deploy(
                target=gcloud_target,
                site_dir=site_dir,
                releases_src_dir=input_layout.dir(Domain.RELEASE),
                version=new_version,
                migrate=migrate,
                confirm_overwrite=lambda msg: _confirm(
                    msg, default=False, out=out, inp=inp
                ),
                run_cmd=run_cmd,
            )
        except FileNotFoundError as exc:
            if exc.filename == "gcloud":
                _writeln(out, "Error: 'gcloud' CLI not found on PATH.")
            else:
                _writeln(out, f"Deploy error: {exc}")
            return 1
        except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
            _writeln(out, f"Deploy failed: {exc}")
            return 1
        if not deployed:
            _writeln(out, f"Skipped deploy to {gcloud_target.project}.")
            break
        deployed_url = (
            gcloud_target.url
            if migrate
            else version_url(gcloud_target, new_version)
        )
        _writeln(
            out,
            f"Deployed {ae_version} to {gcloud_target.project} ({deployed_url}).",
        )
    return 0


def _commit_and_push_release(
    process: ReleaseProcess,
    new_version: str,
    tag_name: str,
    git_files: Sequence[str],
    out: TextIO,
    inp: TextIO,
) -> int:
    _writeln(out, "\n--- Git Release Step ---")
    _writeln(out, f"Files:  {', '.join(git_files)}")
    _writeln(out, f"Commit: Release {new_version}")
    _writeln(out, f"Tag:    {tag_name}")
    if not _confirm(
        f"Commit and tag {tag_name} locally?",
        default=False, out=out, inp=inp,
    ):
        return 0
    try:
        process.commit_and_tag(new_version)
    except (ValueError, RuntimeError) as exc:
        _writeln(out, f"Git step failed: {exc}")
        return 1
    if _confirm(
        f"Push HEAD and {tag_name} to origin?",
        default=False, out=out, inp=inp,
    ):
        push_proc = process.push_release(new_version)
        if push_proc.returncode != 0:
            _writeln(
                out,
                "Warning: git push failed (local commit and tag are preserved):",
            )
            if push_proc.stderr:
                _writeln(out, push_proc.stderr.strip())
            return 1
    else:
        _writeln(
            out,
            f"Local commit and tag {tag_name} created; push later with: "
            f"git push origin HEAD refs/tags/{tag_name}",
        )
    return 0


def _print_revert_hint(
    out: TextIO, metadata_files: Sequence[str], release_dir_rel: str
) -> None:
    _writeln(
        out,
        "Working tree has uncommitted release edits; run "
        f"'git checkout -- {' '.join(metadata_files)} && "
        f"rm -rf {release_dir_rel}' to revert.",
    )


def run_release(
    repo_root: Path,
    dry_run: bool,
    release_date: str,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    output_stream: TextIO | None = None,
    input_stream: TextIO | None = None,
    editor_fn: EditorFn | None = None,
    run_cmd: CmdRunner = subprocess.run,
) -> int:
    """Execute the guided Schema.org release flow against canonical repo paths."""
    out = output_stream or sys.stdout
    inp = input_stream or sys.stdin
    process = ReleaseProcess(repo_root, run_cmd=run_cmd)

    dirty = process.repo.dirty_tracked_files()
    if dirty:
        _writeln(out, "Aborting: tracked working tree is not clean:")
        for line in dirty:
            _writeln(out, f"  {line}")
        return 1

    current = process.version_registry.current()
    new_version, bump_kind = _prompt_version_choice(current, out, inp)
    ae_version = appengine_version_id(new_version)
    tag_name = process.tag_name(new_version)
    try:
        process.check_target_available(new_version)
    except ValueError as exc:
        _writeln(out, f"Aborting: {exc}.")
        return 1

    try:
        changelog_data, skipped_note = process.prepare_changelog(
            new_version, release_date, progress
        )
    except RuntimeError as exc:
        _writeln(out, f"Aborting: {exc}.")
        return 1
    if skipped_note:
        _writeln(out, f"Note: skipping vocabulary diff ({skipped_note})")

    changes = changelog_data.changes
    brief_text = render_changelog_brief(changelog_data)
    release_dir_rel = process.release_dir_rel(new_version)
    git_files = process.release_files(new_version)
    with tempfile.TemporaryDirectory(prefix=f"sdo-release-{new_version}-") as tmp:
        work_dir = Path(tmp)
        brief_path = work_dir / "brief.md"
        brief_path.write_text(brief_text, encoding="utf-8")

        _writeln(out, f"\nWrote LLM-ready changelog brief to: {brief_path}")
        _writeln(
            out,
            f"Commits since {changes.baseline_sha}: {_format_commit_counts(changes)}",
        )
        if _confirm(
            "Print changelog brief to terminal now?",
            default=False, out=out, inp=inp,
        ):
            _writeln(out)
            _writeln(out, brief_text)

        starter_row = render_default_row(changelog_data)
        row_path = work_dir / "row.html"
        row_path.write_text(starter_row, encoding="utf-8")
        while True:
            try:
                raw_row = (
                    editor_fn(starter_row)
                    if editor_fn is not None
                    else _edit_text_in_editor(row_path, out)
                )
            except (subprocess.CalledProcessError, OSError, ValueError) as exc:
                _writeln(
                    out,
                    f"Editor failed ({exc}); aborting before making any changes.",
                )
                return 1
            try:
                curated_row = validate_release_row(raw_row)
                break
            except ValueError as exc:
                _writeln(out, f"Invalid changelog entry: {exc}")
                if editor_fn is not None or not _confirm(
                    "Re-open editor to fix it?", default=True, out=out, inp=inp
                ):
                    return 1

        # Pre-generation summary & confirmation gate (zero mutations before this point).
        _render_release_summary(
            out,
            changelog_data,
            bump_kind,
            tag_name,
            ae_version,
            curated_row,
            release_dir_rel,
        )
        if dry_run:
            _writeln(out, "\n--- Dry Run ---")
            _writeln(out, "Skipping writes, builds, git push, and GCloud upload.")
            _writeln(out, f"Would run: git add {' '.join(git_files)}")
            _writeln(out, f'Would run: git commit -m "Release {new_version}"')
            _writeln(out, f'Would run: git tag -a {tag_name} -m "Release {new_version}"')
            _writeln(out, f"Would run: git push origin HEAD refs/tags/{tag_name}")
            _writeln(
                out, f"Would deploy software/site/ to GCloud as version {ae_version}"
            )
            return 0

        if not _confirm(
            "\nProceed with updating version and generating all release artifacts?",
            default=False, out=out, inp=inp,
        ):
            _writeln(out, "Aborted before making any changes.")
            return 0

    try:
        process.apply_metadata(new_version, release_date, curated_row)
        build_rc = run_build(
            options=BuildOptions(
                schema=True,
                site=True,
                tests=True,
                validate=True,
                output_dir=None,
                version=new_version,
                clean=True,
                terms=(),
                pages=(),
                jobs=None,
            ),
            input_layout=process.input_layout,
            default_site_dir=repo_root / "software/site",
            tests_dir=repo_root / "software/tests",
            progress=progress,
            cpu_executor=cpu_executor,
        )
    except Exception as exc:
        _writeln(out, f"Release build failed: {exc}")
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return 1
    if build_rc:
        _writeln(out, "Build/verification failed; stopping before commit/deploy.")
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return build_rc

    git_rc = _commit_and_push_release(
        process, new_version, tag_name, git_files, out, inp
    )
    if git_rc:
        return git_rc

    return _deploy_to_gcloud(
        process.input_layout, new_version, ae_version, out, inp, run_cmd
    )


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    pretty_logger.MakeRootLogPretty()
    args = parse_args(argv)
    checkDataDirectories()

    exit_code = run_release(
        repo_root=constants.PROJECT_ROOT,
        dry_run=args.dry_run,
        release_date=args.date,
        progress=LogProgressReporter(logger=log, log_steps=False),
        cpu_executor=TaskExecutor(args.jobs),
    )
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
