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
import textwrap

import pyperclip  # type: ignore[import-untyped]
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from schemaorg import constants
from schemaorg.executor import TaskExecutor
from schemaorg.layout import Domain, InputLayout
from schemaorg.progress import ProgressReporter, make_progress_reporter
from schemaorg.rich_ext import configure_rich_logging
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
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column()
    mode_desc = Text(
        "OFFICIAL RELEASE (--release)"
        if release_mode
        else f"STAGING (default: {staging_project}; no prod/tag)"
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
    table.add_row("App Engine ID", ae_version)
    table.add_row(
        "Will update",
        "\n".join(
            f'- {path} (version = "{ver}")' if path.endswith("pyproject.toml") else f"- {path}"
            for path in ReleaseProcess.METADATA_FILES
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
    default_project: str, console: Console
) -> AppEngineTarget:
    while True:
        raw = Prompt.ask(
            Text("Staging GCP project"),
            default=default_project,
            console=console,
        )
        try:
            return _make_staging_target(raw or default_project)
        except ValueError as exc:
            console.print(f"[bold red]Invalid staging project:[/bold red] {escape(str(exc))}")


def _prompt_gcloud_target(
    console: Console,
    *,
    release_mode: bool,
    default_staging: str,
) -> AppEngineTarget | None:
    options: list[tuple[str, str]] = (
        [(f"Prod ({TARGETS['prod'].url})", "prod")] if release_mode else []
    )
    options.extend([
        (f"Staging ({escape(default_staging)}, editable)", "staging"),
        ("Skip GCloud upload", "skip"),
    ])
    body = "\n".join(
        f"  [bold cyan][{idx}][/bold cyan] {label}"
        for idx, (label, _) in enumerate(options, 1)
    )
    console.print()
    console.print(Panel(body, title="Select GCloud Deployment Target", border_style="cyan"))
    choices = [str(i) for i in range(1, len(options) + 1)]
    choice = Prompt.ask("Target", choices=choices, default="1", console=console)
    picked = options[int(choice) - 1][1]
    if picked == "prod":
        return TARGETS["prod"]
    if picked == "staging":
        return _prompt_staging_target(default_staging, console)
    return None


def _deploy_to_gcloud(
    gcloud_target: AppEngineTarget,
    input_layout: InputLayout,
    new_version: str,
    ae_version: str,
    console: Console,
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
    migrate = Confirm.ask(
        Text(f"Migrate live traffic on {gcloud_target.project} after upload?"),
        console=console,
    )
    site_dir = input_layout.root_dir / "software/site"
    try:
        deployed = deploy(
            target=gcloud_target,
            site_dir=site_dir,
            releases_src_dir=input_layout.dir(Domain.RELEASE),
            version=new_version,
            migrate=migrate,
            confirm_overwrite=lambda msg: Confirm.ask(Text(msg), console=console),
            run_cmd=run_cmd,
        )
    except FileNotFoundError as exc:
        if exc.filename == "gcloud":
            console.print("[bold red]Error: 'gcloud' CLI not found on PATH.[/bold red]")
        else:
            console.print(f"[bold red]Deploy error:[/bold red] {escape(str(exc))}")
        return 1, False, False
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        console.print(f"[bold red]Deploy failed:[/bold red] {escape(str(exc))}")
        return 1, False, False
    if not deployed:
        console.print(
            f"[yellow]Skipped deploy to {escape(gcloud_target.project)}.[/yellow]"
        )
        return 0, False, False
    deployed_url = (
        gcloud_target.url
        if migrate
        else version_url(gcloud_target, new_version)
    )
    console.print(
        f"[bold green]Deployed {escape(ae_version)}[/bold green] to "
        f"{escape(gcloud_target.project)} ({escape(deployed_url)}).",
        soft_wrap=True,
    )
    if not migrate:
        console.print(
            f"[yellow]Note: {escape(ae_version)} on {escape(gcloud_target.project)} "
            f"is NOT LIVE yet.[/yellow]\n"
            f"  QA: {escape(deployed_url)}/docs/qa.html\n"
            "[yellow]Migrate later with:[/yellow]\n"
            f"  gcloud --project {escape(gcloud_target.project)} app services set-traffic "
            f"{gcloud_target.service} --splits={ae_version}=1",
            soft_wrap=True,
        )
    return 0, True, migrate


def _commit_and_push_branch(
    process: ReleaseProcess,
    new_version: str,
    git_files: Sequence[str],
    release_dir_rel: str,
    console: Console,
    mutated_dir: list[str],
) -> tuple[int, bool]:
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
        _print_revert_hint(console, process.METADATA_FILES, release_dir_rel)
        return 0, False
    try:
        process.commit_release(new_version)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Git step failed:[/bold red] {escape(str(exc))}")
        _print_revert_hint(console, process.METADATA_FILES, release_dir_rel)
        return 1, False
    mutated_dir.clear()
    if Confirm.ask(Text("Push HEAD to origin?"), console=console):
        push_proc = process.push_branch()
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
        "[yellow]Local commit created; push later with:[/yellow] git push origin HEAD\n"
        "[yellow]Stopping before production deploy and tagging.[/yellow]"
    )
    return 0, False


def _tag_and_push_release(
    process: ReleaseProcess,
    new_version: str,
    tag_name: str,
    console: Console,
) -> int:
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
        console.print(
            "[yellow]Publish the post-release tag later with:[/yellow]\n"
            f'  git tag -a {tag_name} -m "Release {new_version}" && '
            f"git push origin refs/tags/{tag_name}",
            soft_wrap=True,
        )
        return 0
    try:
        process.tag_release(new_version)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Git tag failed:[/bold red] {escape(str(exc))}")
        return 1
    push_proc = process.push_tag(new_version)
    if push_proc.returncode != 0:
        console.print(
            f"[bold yellow]Warning: pushing tag {tag_name} failed "
            "(local tag is preserved):[/bold yellow]"
        )
        if push_proc.stderr:
            console.print(push_proc.stderr.strip(), markup=False)
        return 1
    console.print(f"[bold green]Published tag {tag_name} to origin.[/bold green]")
    return 0


def _print_revert_hint(
    console: Console, metadata_files: Sequence[str], release_dir_rel: str
) -> None:
    meta = " ".join(metadata_files)
    rel = escape(release_dir_rel)
    console.print(
        "[yellow]Working tree has uncommitted release edits; revert with:[/yellow]\n"
        f"  git reset --quiet HEAD -- {meta} {rel} && "
        f"git checkout -- {meta} && rm -rf {rel}",
        soft_wrap=True,
    )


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
    staging_project: str = TARGETS["staging"].project,
) -> int:
    """Execute the guided Schema.org staging or official release flow."""
    out = console or Console(emoji=False)
    try:
        default_staging = _make_staging_target(staging_project)
    except ValueError as exc:
        out.print(f"[bold red]Aborting: {escape(str(exc))}.[/bold red]")
        return 1
    state: list[str] = []  # Holds release_dir_rel while uncommitted edits exist.
    try:
        return _run_release_body(
            repo_root, dry_run, release_date, progress, cpu_executor,
            out, editor_fn, clipboard_fn, run_cmd, release_mode,
            default_staging.project, state,
        )
    except EOFError:
        out.print("\n[yellow]Aborted (end of input).[/yellow]")
        if state:
            _print_revert_hint(out, ReleaseProcess.METADATA_FILES, state[0])
        return 1
    except KeyboardInterrupt:
        out.print("\n[yellow]Aborted (interrupted).[/yellow]")
        if state:
            _print_revert_hint(out, ReleaseProcess.METADATA_FILES, state[0])
        return 130


def _run_release_body(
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
    staging_project: str,
    mutated_dir: list[str],
) -> int:
    process = ReleaseProcess(repo_root, run_cmd=run_cmd)

    dirty = process.repo.dirty_tracked_files()
    if dirty:
        out.print("[bold red]Aborting: tracked working tree is not clean:[/bold red]")
        for line in dirty:
            out.print(f"  {line}", markup=False)
        return 1

    current = process.releases.current()
    new_version, bump_kind = _prompt_version_choice(current, out)
    ae_version = appengine_version_id(new_version)
    tag_name = process.tag_name(new_version)
    try:
        process.check_target_available(new_version)
    except ValueError as exc:
        out.print(f"[bold red]Aborting: {escape(str(exc))}.[/bold red]", soft_wrap=True)
        return 1

    try:
        changelog_data, skipped_note = process.prepare_changelog(
            new_version, release_date, progress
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
    git_files = process.release_files(new_version)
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
            ae_version,
            curated_row,
            release_dir_rel,
            release_mode=release_mode,
            staging_project=staging_project,
        )
        if dry_run:
            lines = ["Skipping writes, builds, git push, and GCloud upload."]
            if release_mode:
                lines.extend([
                    f"Would run: git add {' '.join(git_files)}",
                    f'Would run: git commit -m "Release {new_version}"',
                    "Would run: git push origin HEAD",
                ])
            deploy_proj = (
                TARGETS["prod"].project if release_mode else staging_project
            )
            lines.append(
                f"Would deploy software/site/ to {deploy_proj} as version {ae_version}"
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
            label=f"Releasing {constants.SITENAME} ({new_version})",
        )
    except Exception as exc:
        out.print(f"[bold red]Release build failed:[/bold red] {escape(str(exc))}")
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return 1
    if build_rc:
        out.print(
            "[bold red]Build/verification failed; stopping before commit/deploy.[/bold red]"
        )
        _print_revert_hint(out, process.METADATA_FILES, release_dir_rel)
        return build_rc

    selected_target = _prompt_gcloud_target(
        out, release_mode=release_mode, default_staging=staging_project
    )

    if release_mode:
        git_rc, pushed = _commit_and_push_branch(
            process, new_version, git_files, release_dir_rel, out, mutated_dir
        )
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
    if not (is_prod and deployed and migrated):
        out.print(
            f"[yellow]Holding post-release tag {tag_name} until production is live.[/yellow]"
        )
        return 0

    return _tag_and_push_release(process, new_version, tag_name, out)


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
            staging_project=args.staging_project,
        )
    except KeyboardInterrupt:
        sys.exit(130)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
