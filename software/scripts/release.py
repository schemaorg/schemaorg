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
from collections.abc import Callable, Iterator, Sequence
import contextlib
from dataclasses import replace
from datetime import date, datetime
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import textwrap
import traceback

import pyperclip  # type: ignore[import-untyped]
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from gcloud import deploy as gcloud_deploy
from schemaorg import constants
from schemaorg.executor import TaskExecutor
from schemaorg.layout import Domain, InputLayout, NEXT_VERSION
from schemaorg.progress import ProgressReporter, make_progress_reporter
from schemaorg.release.changelog import (
    ChangelogData,
    ReleaseChanges,
    prepare_changelog,
    render_changelog_brief,
    render_default_row,
)
from schemaorg.release.git_repo import CmdRunner, GitRepo
from schemaorg.release.metadata import (
    METADATA_FILES,
    apply_metadata,
    validate_release_row,
)
from schemaorg.release.process import ReleaseProcess
from schemaorg.rich_ext import configure_rich_logging
from schemaorg.version import VersionItem
from scripts.build import BuildOptions, run_build

EditorFn = Callable[[str], str]
ClipboardFn = Callable[[str], None]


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
        default=gcloud_deploy.TARGETS["staging"].project,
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
        ns.staging_target = gcloud_deploy.staging_target(ns.staging_project)
    except ValueError as exc:
        parser.error(f"--staging-project: {exc}")
    return ns


def _prompt_version_choice(
    current: VersionItem, console: Console
) -> tuple[str, str]:
    major, minor = current.parts
    minor_ver, major_ver = f"{major}.{minor + 1}", f"{major + 1}.0"
    console.print(
        Panel(
            textwrap.dedent(
                f"""\
                Current published release: [bold]{current.number()}[/bold] ({current.date()})

                  [bold cyan][1][/bold cyan] Minor bump -> [bold green]{minor_ver}[/bold green]
                  [bold cyan][2][/bold cyan] Major bump -> [bold green]{major_ver}[/bold green]"""
            ),
            title="Select Next Release Version",
            border_style="cyan",
        )
    )
    choice = Prompt.ask("Choice", choices=["1", "2"], console=console)
    return (minor_ver, "minor") if choice == "1" else (major_ver, "major")


def _resolve_editor() -> str:
    return (
        (os.environ.get("VISUAL") or "").strip()
        or (os.environ.get("EDITOR") or "").strip()
    )


def _open_in_editor(path: Path, editor: str) -> None:
    subprocess.run([*shlex.split(editor), str(path)], check=True)


def _edit_text_in_editor(row_path: Path, console: Console) -> str:
    editor = _resolve_editor()
    if not editor:
        console.print(
            "[yellow]Warning: neither $VISUAL nor $EDITOR is set; "
            "using starter changelog row unedited.[/yellow]"
        )
        return row_path.read_text(encoding="utf-8")
    console.print(
        f"\nOpening starter [cyan]docs/releases.html[/cyan] <tr> entry in "
        f"{escape(editor)} ({escape(str(row_path))}; paste LLM-summarized "
        "<tr> or edit directly)...",
        soft_wrap=True,
    )
    _open_in_editor(row_path, editor)
    return row_path.read_text(encoding="utf-8")


def _present_changelog_brief(
    brief_path: Path,
    brief_text: str,
    console: Console,
    clipboard_fn: ClipboardFn,
) -> None:
    while True:
        choice = Prompt.ask(
            "Changelog brief (copy/print/edit/skip)",
            choices=["c", "p", "e", "s"],
            case_sensitive=False,
            console=console,
        )
        if choice == "c":
            # Intentional trade-off: keep pyperclip to avoid maintaining
            # platform-specific clipboard subprocess code (pbcopy/wl-copy/xclip/
            # xsel/clip.exe), accepting that pyperclip does not check non-zero
            # exit codes from underlying OS clipboard tools (e.g. stale DISPLAY).
            try:
                clipboard_fn(brief_text)
            except (pyperclip.PyperclipException, OSError) as exc:
                console.print(
                    f"[yellow]Could not copy to clipboard ({escape(str(exc))}); "
                    f"brief is saved at {escape(str(brief_path))}.[/yellow]",
                    soft_wrap=True,
                )
                continue
            console.print("[bold green]Copied changelog brief to clipboard.[/bold green]")
            return
        if choice == "p":
            # Print raw unwrapped text so it copy-pastes verbatim into an LLM.
            console.print()
            console.print(
                brief_text, markup=False, highlight=False, soft_wrap=True, emoji=False
            )
            return
        if choice == "e":
            editor = _resolve_editor()
            if not editor:
                console.print(
                    "[yellow]Neither $VISUAL nor $EDITOR is set; pick another option "
                    f"or read {escape(str(brief_path))}.[/yellow]",
                    soft_wrap=True,
                )
                continue
            try:
                _open_in_editor(brief_path, editor)
            except (subprocess.CalledProcessError, OSError, ValueError) as exc:
                console.print(
                    f"[yellow]Could not open brief in {escape(editor)} "
                    f"({escape(str(exc))}).[/yellow]"
                )
                continue
            return
        return


def _format_commit_counts(changes: ReleaseChanges) -> str:
    return (
        f"{len(changes.schema_commits)} schema/data, "
        f"{len(changes.infra_commits)} infra/software, "
        f"{len(changes.other_commits)} other"
    )


def _render_release_summary(
    console: Console,
    data: ChangelogData,
    bump_kind: str,
    tag_name: str,
    curated_row: str,
    release_dir_rel: str,
    *,
    release_mode: bool,
    staging_target: gcloud_deploy.AppEngineTarget,
) -> None:
    diff = data.vocab_diff
    vocab_line = (
        f"+{len(diff.added)} added, -{len(diff.dropped)} dropped, "
        f"{len(diff.changed)} changed"
        if diff is not None
        else "skipped"
    )
    ver = data.next_version
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column()
    mode_desc = Text(
        "OFFICIAL RELEASE (--release)"
        if release_mode
        else f"STAGING (default: {staging_target.project}; no prod/tag)"
    )
    table.add_row("Mode", mode_desc)
    table.add_row("Version", f"{data.previous_version} -> [bold green]{ver}[/bold green] ({bump_kind})")
    table.add_row("Release date", data.release_date)
    table.add_row(
        "Baseline commit",
        f"{data.changes.baseline_sha} ({_format_commit_counts(data.changes)})",
    )
    table.add_row("Vocab delta", vocab_line)
    table.add_row("Git tag", tag_name if release_mode else "(disabled without --release)")
    table.add_row("App Engine ID", gcloud_deploy.appengine_version_id(ver))
    table.add_row(
        "Will update",
        "\n".join(
            f'- {path} (version = "{ver}")' if path.endswith("pyproject.toml") else f"- {path}"
            for path in METADATA_FILES
        ),
    )
    table.add_row(
        "Will generate & verify",
        f"- {release_dir_rel}/\n"
        f"- Run unit tests + SHACL validation against {ver}\n"
        f"- software/site/ (full site targeting {ver})",
    )
    console.print()
    console.print(Panel(table, title="Release Summary", border_style="cyan"))
    console.print(
        Panel(
            Syntax(curated_row, "html", word_wrap=True),
            title="Changelog Preview",
            border_style="blue",
        )
    )


def _commit_and_push_branch(
    repo: GitRepo,
    process: ReleaseProcess,
    new_version: str,
    release_dir_rel: str,
    console: Console,
    mutated_dir: list[str],
) -> tuple[int, bool]:
    git_files = (*METADATA_FILES, release_dir_rel)
    console.print()
    console.print(
        Panel(
            Text(f"Files:  {', '.join(git_files)}\nCommit: Release {new_version}"),
            title="Git Release Commit & Push",
            border_style="cyan",
        )
    )
    if not Confirm.ask(Text(f"Commit Release {new_version} locally?"), console=console):
        console.print(
            "[yellow]Skipped git commit; stopping before push, deploy, and tagging.[/yellow]"
        )
        _print_recovery_hint(console, METADATA_FILES, release_dir_rel)
        return 0, False
    try:
        repo.commit_files(git_files, f"Release {new_version}")
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Git step failed:[/bold red] {escape(str(exc))}")
        _print_recovery_hint(console, METADATA_FILES, release_dir_rel)
        return 1, False
    mutated_dir.clear()
    if Confirm.ask(Text(f"Push main to {process.remote}?"), console=console):
        push_proc = repo.push_branch("main", remote=process.remote)
        if push_proc.returncode != 0:
            console.print(
                "[bold yellow]Warning: git push failed "
                "(local commit is preserved; no tag created):[/bold yellow]"
            )
            if push_proc.stderr:
                console.print(push_proc.stderr.strip(), markup=False)
            return 1, False
        return 0, True
    console.print(
        f"[yellow]Local commit created; push later with:[/yellow] git push {process.remote} main\n"
        "[yellow]Stopping before production deploy and tagging.[/yellow]"
    )
    return 0, False


def _print_tag_hint(
    console: Console, process: ReleaseProcess, new_version: str
) -> None:
    tag_name = process.tag_name(new_version)
    console.print(
        "[yellow]Publish the post-release tag later with:[/yellow]\n"
        f'  git tag -a {tag_name} -m "Release {new_version}" && '
        f"git push {process.remote} refs/tags/{tag_name}",
        soft_wrap=True,
    )


def _tag_and_push_release(
    repo: GitRepo,
    process: ReleaseProcess,
    new_version: str,
    console: Console,
) -> int:
    tag_name = process.tag_name(new_version)
    console.print()
    console.print(
        Panel(
            Text(f"Tag: {tag_name}"),
            title="Post-Release Tag & GitHub Release",
            border_style="cyan",
        )
    )
    if not Confirm.ask(
        Text(f"Create and push tag {tag_name} (triggers GitHub Release)?"),
        console=console,
    ):
        _print_tag_hint(console, process, new_version)
        return 0
    try:
        repo.create_tag(tag_name, f"Release {new_version}")
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Git tag failed:[/bold red] {escape(str(exc))}")
        return 1
    push_proc = repo.push_tag(tag_name, remote=process.remote)
    if push_proc.returncode != 0:
        console.print(
            f"[bold yellow]Warning: pushing tag {tag_name} failed "
            "(local tag is preserved):[/bold yellow]"
        )
        if push_proc.stderr:
            console.print(push_proc.stderr.strip(), markup=False)
        return 1
    console.print(
        f"[bold green]Published tag {tag_name} to {escape(process.remote)}.[/bold green]"
    )
    return 0


class _DropWarningsFilter(logging.Filter):
    """Filter out WARNING log records while leaving INFO and ERROR+ untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno != logging.WARNING


@contextlib.contextmanager
def _suppress_warnings() -> Iterator[None]:
    """Hide WARNING logs during Phase 2 release builds while preserving ERROR+."""
    root = logging.getLogger()
    previous_level = root.level
    drop = _DropWarningsFilter()
    handlers = list(root.handlers)
    if previous_level < logging.ERROR:
        # run_unit_tests.py reads max(WARNING, root.level) as its passthrough threshold;
        # the handler filter below covers loggers pinned to INFO (e.g. schemaorg.progress).
        root.setLevel(logging.ERROR)
    for handler in handlers:
        handler.addFilter(drop)
    try:
        yield
    finally:
        for handler in handlers:
            handler.removeFilter(drop)
        root.setLevel(previous_level)


def _print_recovery_hint(
    console: Console,
    metadata_files: Sequence[str],
    release_dir_rel: str,
    *,
    title: str = "Recovery Options",
    include_revert: bool = True,
    retry_deploy_cmd: str | None = None,
    qa_url: str | None = None,
) -> None:
    if not (include_revert or retry_deploy_cmd or qa_url):
        return
    console.print()
    console.rule(f"[bold yellow]{escape(title)}[/bold yellow]", style="yellow")
    if qa_url:
        console.print(
            f"[bold]QA staging site:[/bold]\n  {escape(qa_url)}",
            soft_wrap=True,
        )
    if retry_deploy_cmd:
        console.print(
            "[bold]Upload/re-upload without rebuilding:[/bold]\n"
            f"  {escape(retry_deploy_cmd)}",
            soft_wrap=True,
        )
    if include_revert:
        meta = " ".join(metadata_files)
        rel = escape(release_dir_rel)
        console.print(
            "[yellow]Working tree has uncommitted release edits; revert with:[/yellow]\n"
            f"  git reset --quiet HEAD -- {meta} {rel} && "
            f"git checkout -- {meta} && rm -rf {rel}",
            soft_wrap=True,
        )


def _full_build_options(version: str) -> BuildOptions:
    return BuildOptions(
        schema=True,
        site=True,
        tests=True,
        validate=True,
        output_dir=None,
        version=version,
        clean=True,
        terms=(),
        pages=(),
        jobs=None,
    )


def _run_preflight(
    repo: GitRepo,
    process: ReleaseProcess,
    *,
    repo_root: Path,
    dry_run: bool,
    release_mode: bool,
    staging_target: gcloud_deploy.AppEngineTarget,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    console: Console,
    run_cmd: CmdRunner,
) -> int:
    """Verify clean tree, GCloud readiness, and read-only next checks/site build."""
    next_rel = (
        process.input_layout.relative_file(process.input_layout.dir(Domain.RELEASE))
        / NEXT_VERSION
    ).as_posix()
    dirty = repo.dirty_tracked_files()
    untracked_releases = sorted({
        *process.untracked_release_dirs(),
        *repo.untracked_paths(next_rel),
    })
    if dirty or untracked_releases:
        console.print("[bold red]Aborting: working tree is not clean.[/bold red]")
        if dirty:
            console.print("Modified tracked files:")
            for line in dirty:
                console.print(f"  {line}", markup=False)
        if untracked_releases:
            console.print("Untracked release paths:")
            for rel in untracked_releases:
                suffix = "/" if (repo_root / rel).is_dir() else ""
                console.print(f"  {rel}{suffix}", markup=False)
        hints: list[str] = []
        if dirty:
            hints.append("git status  # inspect, commit, or discard tracked edits")
        if untracked_releases:
            quoted = " ".join(shlex.quote(rel) for rel in untracked_releases)
            hints.append(f"rm -rf {quoted}")
        console.print("[yellow]Clean up before retrying:[/yellow]")
        for hint in hints:
            console.print(f"  {hint}", markup=False, soft_wrap=True)
        return 1

    if release_mode:
        branch = repo.current_branch()
        if branch != "main":
            where = f"branch {branch!r}" if branch else "a detached HEAD"
            console.print(
                f"[bold red]Aborting: --release must run on 'main' "
                f"(currently on {escape(where)}).[/bold red]"
            )
            return 1

    if dry_run:
        return 0

    preflight_target = (
        gcloud_deploy.TARGETS["prod"] if release_mode else staging_target
    )
    if not gcloud_deploy.preflight_interactive(
        preflight_target,
        gcloud_dir=process.input_layout.dir(Domain.GCLOUD),
        console=console,
        run_cmd=run_cmd,
    ):
        console.print("[yellow]Aborted during preflight.[/yellow]")
        return 1

    # Reuse checked-in data/releases/next/ and render the site into a temp dir so
    # preflight never modifies the repository before confirmation.
    with tempfile.TemporaryDirectory(prefix="schemaorg-preflight-") as tmp:
        try:
            build_rc = run_build(
                options=replace(
                    _full_build_options(NEXT_VERSION), schema=False, clean=False
                ),
                input_layout=process.input_layout,
                default_site_dir=Path(tmp),
                tests_dir=repo_root / Domain.TESTS,
                progress=progress,
                cpu_executor=cpu_executor,
                label=f"Preflight build & checks ({NEXT_VERSION})",
            )
        except Exception as exc:
            console.print(f"[bold red]Preflight build failed:[/bold red] {escape(str(exc))}")
            console.print(
                traceback.format_exc().rstrip("\n"),
                markup=False, highlight=False, soft_wrap=True, emoji=False,
            )
            return 1
    if build_rc:
        console.print(
            "[bold red]Preflight build/verification failed; fix issues before releasing.[/bold red]"
        )
        return build_rc

    return 0


def run_release(
    repo_root: Path,
    dry_run: bool,
    release_date: str,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    console: Console | None = None,
    editor_fn: EditorFn | None = None,
    clipboard_fn: ClipboardFn = pyperclip.copy,
    run_cmd: CmdRunner = subprocess.run,
    *,
    release_mode: bool = False,
    staging_target: gcloud_deploy.AppEngineTarget = gcloud_deploy.TARGETS["staging"],
) -> int:
    """Execute the guided Schema.org staging or official release flow."""
    out = console or Console(emoji=False)
    if staging_target.is_production:
        out.print(
            f"[bold red]Aborting: refusing production target "
            f"{escape(staging_target.project)} as staging.[/bold red]"
        )
        return 1
    repo = GitRepo(repo_root, run_cmd=run_cmd)
    process = ReleaseProcess(repo)
    state: list[str] = []  # Holds release_dir_rel while uncommitted edits exist.
    try:
        return _run_release_body(
            repo, process, repo_root, dry_run, release_date, progress, cpu_executor,
            out, editor_fn, clipboard_fn, run_cmd, release_mode,
            staging_target, state,
        )
    except EOFError:
        out.print("\n[yellow]Aborted (end of input).[/yellow]")
        if state:
            _print_recovery_hint(out, METADATA_FILES, state[0])
        return 1
    except KeyboardInterrupt:
        out.print("\n[yellow]Aborted (interrupted).[/yellow]")
        if state:
            _print_recovery_hint(out, METADATA_FILES, state[0])
        return 130


def _run_release_body(
    repo: GitRepo,
    process: ReleaseProcess,
    repo_root: Path,
    dry_run: bool,
    release_date: str,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    out: Console,
    editor_fn: EditorFn | None,
    clipboard_fn: ClipboardFn,
    run_cmd: CmdRunner,
    release_mode: bool,
    staging_target: gcloud_deploy.AppEngineTarget,
    mutated_dir: list[str],
) -> int:
    preflight_rc = _run_preflight(
        repo,
        process,
        repo_root=repo_root,
        dry_run=dry_run,
        release_mode=release_mode,
        staging_target=staging_target,
        progress=progress,
        cpu_executor=cpu_executor,
        console=out,
        run_cmd=run_cmd,
    )
    if preflight_rc:
        return preflight_rc

    current = process.releases.current()
    new_version, bump_kind = _prompt_version_choice(current, out)
    tag_name = process.tag_name(new_version)
    try:
        process.check_target_available(new_version)
    except ValueError as exc:
        out.print(f"[bold red]Aborting: {escape(str(exc))}.[/bold red]", soft_wrap=True)
        return 1

    try:
        changelog_data, skipped_note = prepare_changelog(
            repo, process.input_layout, new_version, release_date, progress
        )
    except RuntimeError as exc:
        out.print(f"[bold red]Aborting: {escape(str(exc))}.[/bold red]", soft_wrap=True)
        return 1
    if skipped_note:
        out.print(
            f"[yellow]Note:[/yellow] skipping vocabulary diff ({escape(skipped_note)})",
            soft_wrap=True,
        )

    changes = changelog_data.changes
    brief_text = render_changelog_brief(changelog_data)
    release_dir_rel = process.release_dir_rel(new_version)
    git_files = (*METADATA_FILES, release_dir_rel)
    with tempfile.TemporaryDirectory(prefix=f"sdo-release-{new_version}-") as tmp:
        work_dir = Path(tmp)
        brief_path = work_dir / "brief.md"
        brief_path.write_text(brief_text, encoding="utf-8")

        out.print(
            f"\n[bold]Wrote LLM-ready changelog brief to:[/bold] {escape(str(brief_path))}",
            soft_wrap=True,
        )
        out.print(
            f"Commits since [cyan]{changes.baseline_sha}[/cyan]: "
            f"{_format_commit_counts(changes)}"
        )
        _present_changelog_brief(brief_path, brief_text, out, clipboard_fn)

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
                out.print(
                    f"[bold red]Editor failed ({escape(str(exc))}); "
                    "aborting before making any changes.[/bold red]"
                )
                return 1
            try:
                curated_row = validate_release_row(raw_row)
                break
            except ValueError as exc:
                out.print(
                    f"[bold red]Invalid changelog entry:[/bold red] {escape(str(exc))}"
                )
                if editor_fn is not None or not Confirm.ask(
                    Text("Re-open editor to fix it?"), console=out
                ):
                    return 1

        # Pre-generation summary & confirmation gate (zero mutations before this point).
        _render_release_summary(
            out,
            changelog_data,
            bump_kind,
            tag_name,
            curated_row,
            release_dir_rel,
            release_mode=release_mode,
            staging_target=staging_target,
        )
        if dry_run:
            lines = ["Skipping writes, builds, git push, and GCloud upload."]
            if release_mode:
                lines.extend([
                    f"Would run: git add {' '.join(git_files)}",
                    f'Would run: git commit -m "Release {new_version}"',
                    "Would run: git push origin main",
                ])
            lines.append(
                gcloud_deploy.describe_deploy(
                    new_version,
                    release_mode=release_mode,
                    staging=staging_target,
                )
            )
            if release_mode:
                lines.extend([
                    f'Would run: git tag -a {tag_name} -m "Release {new_version}"',
                    f"Would run: git push origin refs/tags/{tag_name}",
                ])
            out.print()
            out.print(Panel(Text("\n".join(lines)), title="Dry Run", border_style="yellow"))
            return 0

        if not Confirm.ask(
            Text("\nProceed with updating version and generating all release artifacts?"),
            console=out,
        ):
            out.print("[yellow]Aborted before making any changes.[/yellow]")
            return 0

    mutated_dir.append(release_dir_rel)
    try:
        apply_metadata(process.input_layout, new_version, release_date, curated_row)
        with _suppress_warnings():
            build_rc = run_build(
                options=_full_build_options(new_version),
                input_layout=process.input_layout,
                default_site_dir=repo_root / Domain.SITE,
                tests_dir=repo_root / Domain.TESTS,
                progress=progress,
                cpu_executor=cpu_executor,
                label=f"Releasing {constants.SITENAME} ({new_version})",
            )
    except Exception as exc:
        out.print(f"[bold red]Release build failed:[/bold red] {escape(str(exc))}")
        out.print(
            traceback.format_exc().rstrip("\n"),
            markup=False, highlight=False, soft_wrap=True, emoji=False,
        )
        _print_recovery_hint(out, METADATA_FILES, release_dir_rel)
        return 1
    if build_rc:
        out.print(
            "[bold red]Build/verification failed; stopping before commit/deploy.[/bold red]"
        )
        _print_recovery_hint(out, METADATA_FILES, release_dir_rel)
        return build_rc

    selected_target = gcloud_deploy.prompt_target(
        out, release_mode=release_mode, default_staging=staging_target
    )

    if release_mode:
        git_rc, pushed = _commit_and_push_branch(
            repo, process, new_version, release_dir_rel, out, mutated_dir
        )
        if git_rc or not pushed:
            return git_rc

    outcome = gcloud_deploy.DeployOutcome()
    if selected_target is not None:
        outcome = gcloud_deploy.deploy_interactive(
            selected_target,
            site_dir=repo_root / Domain.SITE,
            releases_src_dir=process.input_layout.dir(Domain.RELEASE),
            version=new_version,
            console=out,
            run_cmd=run_cmd,
            release_mode=release_mode,
        )
        if outcome.returncode:
            _print_recovery_hint(
                out,
                METADATA_FILES,
                release_dir_rel,
                include_revert=bool(mutated_dir),
                retry_deploy_cmd=(
                    None
                    if outcome.deployed
                    else gcloud_deploy.retry_command(selected_target, new_version)
                ),
            )
            return outcome.returncode

    if not release_mode:
        qa_url = (
            f"{outcome.url}/docs/qa.html"
            if outcome.deployed and outcome.url
            else None
        )
        _print_recovery_hint(
            out,
            METADATA_FILES,
            release_dir_rel,
            title="Staging Next Steps",
            include_revert=True,
            retry_deploy_cmd=gcloud_deploy.retry_command(
                selected_target or staging_target, new_version
            ),
            qa_url=qa_url,
        )
        return 0

    if not (outcome.is_production and outcome.deployed and outcome.live):
        out.print(
            f"[yellow]Holding post-release tag {tag_name} until production is live.[/yellow]"
        )
        _print_tag_hint(out, process, new_version)
        return 0

    return _tag_and_push_release(repo, process, new_version, out)


def main(argv: Sequence[str] | None = None) -> None:
    console = Console(emoji=False)
    configure_rich_logging(console, level=logging.WARNING)
    args = parse_args(argv)
    try:
        InputLayout(constants.PROJECT_ROOT).check_complete()
    except FileNotFoundError as exc:
        sys.stderr.write(f"{exc}\n")
        sys.exit(os.EX_CONFIG)

    try:
        exit_code = run_release(
            repo_root=constants.PROJECT_ROOT,
            dry_run=args.dry_run,
            release_date=args.date,
            progress=make_progress_reporter(console),
            cpu_executor=TaskExecutor(args.jobs),
            console=console,
            release_mode=args.release,
            staging_target=args.staging_target,
        )
    except KeyboardInterrupt:
        sys.exit(130)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
