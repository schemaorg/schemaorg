#!/usr/bin/env python3
"""Guided interactive wizard for staging or cutting a Schema.org release.

Runs against canonical repository paths (versions.json, software/pyproject.toml,
docs/releases.html, data/releases/<version>/, and software/site/) with
confirmation gates before mutating files, pushing to Git, or deploying to
Google App Engine. Defaults to safe staging mode (editable 'schemaorg-staging'
project, no prod deploy, no git tag); pass --release for production and tagging.

Common usage:
    release                     # Safe staging wizard (default: schemaorg-staging)
    release --release           # Official production release & post-deploy tag
    release --dry-run           # Preview changelog brief and plan without writes
    release --date 2026-11-20   # Override release date (default: today)
    release -j 1                # Run build and test steps sequentially
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import replace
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
        "--release",
        action="store_true",
        help=(
            "Enable official production release mode (git commit/push, prod "
            "schemaorgae deploy, and post-deploy v<ver> tag). Without this flag, "
            "prod deploy and git tagging are disabled."
        ),
    )
    parser.add_argument(
        "--staging-project",
        default=TARGETS["staging"].project,
        metavar="PROJECT",
        help="Default staging GCP project ID (default: %(default)s; editable interactively).",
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
    try:
        ns.staging_project = _make_staging_target(ns.staging_project).project
    except ValueError as exc:
        parser.error(f"--staging-project: {exc}")
    return ns


def _writeln(out: TextIO, text: str = "") -> None:
    out.write(f"{text}\n")
    out.flush()


def _prompt_choice(
    label: str,
    choices: Sequence[str],
    out: TextIO,
    inp: TextIO,
    *,
    default: str | None = None,
) -> str:
    opts = "/".join(choices)
    suffix = f" (default: {default})" if default is not None else ""
    while True:
        out.write(f"{label} [{opts}]{suffix}: ")
        out.flush()
        raw = inp.readline()
        if not raw:
            raise EOFError(f"EOF while reading {label}")
        ans = raw.strip()
        if not ans and default is not None:
            return default
        if ans in choices:
            return ans
        _writeln(out, f"Please enter one of: {', '.join(choices)}.")


def _confirm(question: str, *, out: TextIO, inp: TextIO) -> bool:
    """Require an explicit y/n answer (no default on blank line; raises on EOF)."""
    while True:
        out.write(f"{question} [y/n]: ")
        out.flush()
        raw = inp.readline()
        if not raw:
            raise EOFError(f"EOF while reading confirmation: {question}")
        ans = raw.strip().lower()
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
    *,
    release_mode: bool,
    staging_project: str,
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
    _writeln(
        out,
        f"Mode:            {'OFFICIAL RELEASE (--release)' if release_mode else f'STAGING (default: {staging_project}; no prod/tag)'}",
    )
    _writeln(out, f"Version:         {data.previous_version} -> {ver} ({bump_kind})")
    _writeln(out, f"Release date:    {data.release_date}")
    _writeln(
        out,
        f"Baseline commit: {data.changes.baseline_sha} "
        f"({_format_commit_counts(data.changes)})",
    )
    _writeln(out, f"Vocab delta:     {vocab_line}")
    _writeln(
        out,
        f"Git tag:         {tag_name if release_mode else '(disabled without --release)'}",
    )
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


def _make_staging_target(project: str) -> AppEngineTarget:
    """Build a staging AppEngineTarget for project, refusing the prod project."""
    cleaned = project.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid staging GCP project: {project!r}")
    if cleaned == TARGETS["prod"].project:
        raise ValueError(
            f"Refusing to use production project {cleaned!r} as a staging target "
            "(pass --release for production)"
        )
    default = TARGETS["staging"]
    if cleaned == default.project:
        return default
    return replace(
        default,
        project=cleaned,
        url=f"https://{cleaned}.{default.appspot_domain}",
    )


def _prompt_staging_target(
    default_project: str, out: TextIO, inp: TextIO
) -> AppEngineTarget:
    while True:
        out.write(f"Staging GCP project [{default_project}]: ")
        out.flush()
        raw = inp.readline()
        if not raw:
            raise EOFError("EOF while reading staging GCP project")
        try:
            return _make_staging_target(raw.strip() or default_project)
        except ValueError as exc:
            _writeln(out, f"Invalid staging project: {exc}")


def _prompt_gcloud_target(
    out: TextIO,
    inp: TextIO,
    *,
    release_mode: bool,
    default_staging: str,
) -> AppEngineTarget | None:
    options: list[tuple[str, str]] = (
        [(f"Prod ({TARGETS['prod'].url})", "prod")] if release_mode else []
    )
    options.extend([
        (f"Staging ({default_staging}, editable)", "staging"),
        ("Skip GCloud upload", "skip"),
    ])
    _writeln(out, "\nSelect GCloud Deployment Target")
    for idx, (label, _) in enumerate(options, 1):
        _writeln(out, f"  [{idx}] {label}")
    choices = tuple(str(i) for i in range(1, len(options) + 1))
    picked = options[
        int(_prompt_choice("Target", choices, out, inp, default="1")) - 1
    ][1]
    if picked == "prod":
        return TARGETS["prod"]
    if picked == "staging":
        return _prompt_staging_target(default_staging, out, inp)
    return None


def _deploy_to_gcloud(
    gcloud_target: AppEngineTarget,
    input_layout: InputLayout,
    new_version: str,
    ae_version: str,
    out: TextIO,
    inp: TextIO,
    run_cmd: CmdRunner,
    *,
    release_mode: bool,
) -> tuple[int, bool, bool]:
    """Deploy built site to gcloud_target. Returns (rc, deployed, migrated)."""
    if gcloud_target.project == TARGETS["prod"].project and not release_mode:
        raise RuntimeError(
            f"Refusing to deploy to production GCP project {gcloud_target.project!r} "
            "without --release"
        )
    migrate = _confirm(
        f"Migrate live traffic on {gcloud_target.project} after upload?",
        out=out, inp=inp,
    )
    site_dir = input_layout.root_dir / "software/site"
    try:
        deployed = deploy(
            target=gcloud_target,
            site_dir=site_dir,
            releases_src_dir=input_layout.dir(Domain.RELEASE),
            version=new_version,
            migrate=migrate,
            confirm_overwrite=lambda msg: _confirm(msg, out=out, inp=inp),
            run_cmd=run_cmd,
        )
    except FileNotFoundError as exc:
        if exc.filename == "gcloud":
            _writeln(out, "Error: 'gcloud' CLI not found on PATH.")
        else:
            _writeln(out, f"Deploy error: {exc}")
        return 1, False, False
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        _writeln(out, f"Deploy failed: {exc}")
        return 1, False, False
    if not deployed:
        _writeln(out, f"Skipped deploy to {gcloud_target.project}.")
        return 0, False, False
    deployed_url = (
        gcloud_target.url
        if migrate
        else version_url(gcloud_target, new_version)
    )
    _writeln(
        out,
        f"Deployed {ae_version} to {gcloud_target.project} ({deployed_url}).",
    )
    if not migrate:
        _writeln(
            out,
            f"Note: {ae_version} on {gcloud_target.project} is NOT LIVE yet "
            f"(QA: {deployed_url}/docs/qa.html). Migrate later with:\n"
            f"  gcloud app services set-traffic {gcloud_target.service} "
            f"--splits={ae_version}=1 --project {gcloud_target.project}",
        )
    return 0, True, migrate


def _commit_and_push_branch(
    process: ReleaseProcess,
    new_version: str,
    git_files: Sequence[str],
    release_dir_rel: str,
    out: TextIO,
    inp: TextIO,
) -> tuple[int, bool, bool]:
    _writeln(out, "\n--- Git Release Commit & Push ---")
    _writeln(out, f"Files:  {', '.join(git_files)}")
    _writeln(out, f"Commit: Release {new_version}")
    if not _confirm(f"Commit Release {new_version} locally?", out=out, inp=inp):
        _writeln(out, "Skipped git commit; stopping before push, deploy, and tagging.")
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return 0, False, False
    try:
        process.commit_release(new_version)
    except (ValueError, RuntimeError) as exc:
        _writeln(out, f"Git step failed: {exc}")
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return 1, False, False
    if _confirm("Push HEAD to origin?", out=out, inp=inp):
        push_proc = process.push_branch()
        if push_proc.returncode != 0:
            _writeln(
                out,
                "Warning: git push failed (local commit is preserved; no tag created):",
            )
            if push_proc.stderr:
                _writeln(out, push_proc.stderr.strip())
            return 1, True, False
        return 0, True, True
    _writeln(
        out,
        "Local commit created; push later with: git push origin HEAD\n"
        "Stopping before production deploy and tagging.",
    )
    return 0, True, False


def _tag_and_push_release(
    process: ReleaseProcess,
    new_version: str,
    tag_name: str,
    out: TextIO,
    inp: TextIO,
) -> int:
    _writeln(out, "\n--- Post-Release Tag & GitHub Release ---")
    if not _confirm(
        f"Create and push tag {tag_name} (triggers GitHub Release)?",
        out=out, inp=inp,
    ):
        _writeln(
            out,
            "Publish the post-release tag later with: "
            f'git tag -a {tag_name} -m "Release {new_version}" && '
            f"git push origin refs/tags/{tag_name}",
        )
        return 0
    try:
        process.tag_release(new_version)
    except (ValueError, RuntimeError) as exc:
        _writeln(out, f"Git tag failed: {exc}")
        return 1
    push_proc = process.push_tag(new_version)
    if push_proc.returncode != 0:
        _writeln(
            out,
            f"Warning: pushing tag {tag_name} failed (local tag is preserved):",
        )
        if push_proc.stderr:
            _writeln(out, push_proc.stderr.strip())
        return 1
    _writeln(out, f"Published tag {tag_name} to origin.")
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
    *,
    release_mode: bool = False,
    staging_project: str = TARGETS["staging"].project,
) -> int:
    """Execute the guided Schema.org staging or official release flow."""
    out = output_stream or sys.stdout
    inp = input_stream or sys.stdin
    try:
        default_staging = _make_staging_target(staging_project)
    except ValueError as exc:
        _writeln(out, f"Aborting: {exc}.")
        return 1
    state: list[str] = []  # Holds release_dir_rel while uncommitted edits exist.
    try:
        return _run_release_body(
            repo_root, dry_run, release_date, progress, cpu_executor,
            out, inp, editor_fn, run_cmd, release_mode, default_staging.project,
            state,
        )
    except EOFError:
        _writeln(out, "\nAborted (end of input).")
        if state:
            _print_revert_hint(out, ReleaseProcess.METADATA_FILES, state[0])
        return 1
    except KeyboardInterrupt:
        _writeln(out, "\nAborted (interrupted).")
        if state:
            _print_revert_hint(out, ReleaseProcess.METADATA_FILES, state[0])
        return 130


def _run_release_body(
    repo_root: Path,
    dry_run: bool,
    release_date: str,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    out: TextIO,
    inp: TextIO,
    editor_fn: EditorFn | None,
    run_cmd: CmdRunner,
    release_mode: bool,
    staging_project: str,
    mutated_dir: list[str],
) -> int:
    process = ReleaseProcess(repo_root, run_cmd=run_cmd)

    dirty = process.repo.dirty_tracked_files()
    if dirty:
        _writeln(out, "Aborting: tracked working tree is not clean:")
        for line in dirty:
            _writeln(out, f"  {line}")
        return 1

    current = process.releases.current()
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
            out=out, inp=inp,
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
                    "Re-open editor to fix it?", out=out, inp=inp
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
            release_mode=release_mode,
            staging_project=staging_project,
        )
        if dry_run:
            _writeln(out, "\n--- Dry Run ---")
            _writeln(out, "Skipping writes, builds, git push, and GCloud upload.")
            if release_mode:
                _writeln(out, f"Would run: git add {' '.join(git_files)}")
                _writeln(out, f'Would run: git commit -m "Release {new_version}"')
                _writeln(out, "Would run: git push origin HEAD")
            deploy_proj = (
                TARGETS["prod"].project if release_mode else staging_project
            )
            _writeln(
                out,
                f"Would deploy software/site/ to {deploy_proj} as version {ae_version}",
            )
            if release_mode:
                _writeln(
                    out,
                    f'Would run: git tag -a {tag_name} -m "Release {new_version}"',
                )
                _writeln(out, f"Would run: git push origin refs/tags/{tag_name}")
            return 0

        if not _confirm(
            "\nProceed with updating version and generating all release artifacts?",
            out=out, inp=inp,
        ):
            _writeln(out, "Aborted before making any changes.")
            return 0

    mutated_dir.append(release_dir_rel)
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

    selected_target = _prompt_gcloud_target(
        out, inp, release_mode=release_mode, default_staging=staging_project
    )

    if release_mode:
        git_rc, committed, pushed = _commit_and_push_branch(
            process, new_version, git_files, release_dir_rel, out, inp
        )
        if committed:
            mutated_dir.clear()
        if git_rc or not pushed:
            return git_rc

    deployed, migrated = False, False
    if selected_target is not None:
        rc, deployed, migrated = _deploy_to_gcloud(
            selected_target,
            process.input_layout,
            new_version,
            ae_version,
            out,
            inp,
            run_cmd,
            release_mode=release_mode,
        )
        if rc:
            if mutated_dir:
                _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
            return rc

    if not release_mode:
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return 0

    is_prod = (
        selected_target is not None
        and selected_target.project == TARGETS["prod"].project
    )
    if selected_target is not None and (not is_prod or not deployed or not migrated):
        _writeln(out, f"Holding post-release tag {tag_name} until production is live.")
        return 0

    return _tag_and_push_release(process, new_version, tag_name, out, inp)


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    pretty_logger.MakeRootLogPretty()
    args = parse_args(argv)
    checkDataDirectories()

    try:
        exit_code = run_release(
            repo_root=constants.PROJECT_ROOT,
            dry_run=args.dry_run,
            release_date=args.date,
            progress=LogProgressReporter(logger=log, log_steps=False),
            cpu_executor=TaskExecutor(args.jobs),
            release_mode=args.release,
            staging_project=args.staging_project,
        )
    except KeyboardInterrupt:
        sys.exit(130)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
