"""Google Cloud App Engine staging, target policy, and deployment CLI."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.text import Text

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, OutputLayout, Releases
from schemaorg.sdo_uri import SdoUri
from schemaorg.version import NEXT_VERSION

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]

_AE_VERSION_RE: re.Pattern[str] = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII
)
# GCP project IDs: 6-30 lowercase letters/digits/hyphens (optional legacy domain: prefix).
_GCP_PROJECT_RE: re.Pattern[str] = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9.-]{0,61}[a-z0-9])?:)?[a-z][a-z0-9-]{4,28}[a-z0-9]",
    re.ASCII,
)
_YAML_NAME_RE: re.Pattern[str] = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*\.yaml", re.ASCII
)
_AUTH_ERROR_MARKERS: tuple[str, ...] = (
    "reauth",
    "auth login",
    "credential",
    "token",
    "unauthenticated",
    "invalid_grant",
)


class TrafficMigrationError(RuntimeError):
    """Raised when version upload succeeded but traffic migration failed."""


@dataclass(frozen=True)
class AppEngineTarget:
    """App Engine deployment target metadata."""

    project: str
    yaml_file: str
    url: str
    is_production: bool = False
    appspot_domain: str = "uc.r.appspot.com"
    service: str = "default"


@dataclass(frozen=True)
class PreflightResult:
    """Result of a pre-release Google Cloud / App Engine readiness check."""

    ok: bool
    account: str | None = None
    error: str | None = None
    hint: str | None = None


@dataclass(frozen=True)
class DeployOutcome:
    """Outcome of an interactive App Engine deployment step."""

    returncode: int = 0
    deployed: bool = False
    live: bool = False
    is_production: bool = False
    url: str | None = None


TARGETS: dict[str, AppEngineTarget] = {
    "staging": AppEngineTarget(
        project="schemaorg-staging",
        yaml_file="stagingschemaorg.yaml",
        url=str(SdoUri.for_layer("staging")),
        is_production=False,
    ),
    "prod": AppEngineTarget(
        project="schemaorgae",
        yaml_file="schemaorg.yaml",
        url=str(SdoUri.for_layer()),
        is_production=True,
    ),
}


_KNOWN_PROJECTS: frozenset[str] = frozenset(t.project for t in TARGETS.values())
_OFFICIAL_REPO_RE: re.Pattern[str] = re.compile(
    r"(?:https://(?:[^/@\s]+@)?github\.com(?::443)?/"
    r"|ssh://(?:[^/@\s]+@)?(?:github\.com(?::22)?|ssh\.github\.com:443)/"
    r"|(?:[^/@:\s]+@)?github\.com:/?)"
    r"schemaorg/schemaorg(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)


def is_official_repo_url(url: str | None) -> bool:
    """Return True when a Git remote URL points to schemaorg/schemaorg."""
    return bool(url and _OFFICIAL_REPO_RE.fullmatch(url.strip()))


def _run_gcloud(
    args: Sequence[str],
    *,
    project: str | None = None,
    run_cmd: CmdRunner = subprocess.run,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    cmd = ["gcloud", *args, "--quiet"]
    if project is not None:
        cmd.extend(["--project", project])
    return run_cmd(
        cmd,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        **kwargs,
    )


def _migrate_command(target: AppEngineTarget, ae_version: str) -> str:
    return (
        f"gcloud --project {shlex.quote(target.project)} app services "
        f"set-traffic {shlex.quote(target.service)} "
        f"--splits={shlex.quote(ae_version)}=1"
    )


def _read_built_site_version(site_dir: Path) -> str | None:
    """Return schemaorgversion from site_dir/docs/jsoncounts.json, if readable."""
    counts_path = OutputLayout(site_dir).file(
        Domain.DOCS, "jsoncounts.json"
    )
    if not counts_path.is_file():
        return None
    try:
        data = json.loads(counts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ver = data.get("schemaorgversion") if isinstance(data, dict) else None
    return str(ver).strip() or None if ver is not None else None


def _resolve_target_hostname(
    target: AppEngineTarget, run_cmd: CmdRunner
) -> AppEngineTarget:
    """Resolve regional defaultHostname for custom GCP projects; fall back on error."""
    if target.project in _KNOWN_PROJECTS:
        return target
    try:
        proc = _run_gcloud(
            ("app", "describe", "--format=value(defaultHostname)"),
            project=target.project,
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
    except OSError:
        return target
    hostname = proc.stdout.strip() if proc.returncode == 0 else ""
    prefix = f"{target.project}."
    if not hostname.startswith(prefix) or len(hostname) <= len(prefix):
        return target
    return replace(
        target, url=f"https://{hostname}", appspot_domain=hostname[len(prefix) :]
    )


def staging_target(project: str) -> AppEngineTarget:
    """Build a staging AppEngineTarget for project, refusing the prod project."""
    cleaned = project.strip()
    if cleaned == TARGETS["prod"].project:
        raise ValueError(
            f"Refusing to use production project {cleaned!r} as a staging target "
            "(pass --release/--prod for production)"
        )
    if _GCP_PROJECT_RE.fullmatch(cleaned) is None:
        raise ValueError(
            f"Invalid staging GCP project {project!r} "
            "(expected 6-30 lowercase letters, digits, or hyphens)"
        )
    default = TARGETS["staging"]
    if cleaned == default.project:
        return default
    return replace(
        default,
        project=cleaned,
        yaml_file="other.yaml",
        url=f"https://{cleaned}.{default.appspot_domain}",
        is_production=False,
    )


def appengine_version_id(version: str) -> str:
    """Convert and validate a release version as an App Engine version ID."""
    ae_id = "".join(version.split()).replace(".", "-").lower()
    if _AE_VERSION_RE.fullmatch(ae_id) is None:
        raise ValueError(
            f"Invalid App Engine version ID {ae_id!r} (from {version!r})"
        )
    return ae_id


def version_url(target: AppEngineTarget, version: str) -> str:
    """Return the version-specific App Engine appspot URL for version on target."""
    return (
        f"https://{appengine_version_id(version)}-dot-"
        f"{target.project}.{target.appspot_domain}"
    )


def describe_deploy(
    version: str,
    *,
    release_mode: bool,
    staging: AppEngineTarget = TARGETS["staging"],
) -> str:
    """Describe the planned App Engine deployment for dry-run summaries."""
    target = TARGETS["prod"] if release_mode else staging
    return (
        f"Would deploy software/site/ to {target.project} "
        f"as version {appengine_version_id(version)}"
    )


def retry_command(target: AppEngineTarget, version: str) -> str:
    """Return a standalone gcloud_deploy CLI command to retry uploading version."""
    ver = shlex.quote(version)
    if target.is_production:
        return f"gcloud_deploy --prod --version {ver}"
    return f"gcloud_deploy --project {shlex.quote(target.project)} --version {ver}"


def _is_auth_error(detail: str) -> bool:
    lowered = detail.lower()
    return any(marker in lowered for marker in _AUTH_ERROR_MARKERS)


def preflight(
    target: AppEngineTarget,
    gcloud_dir: Path,
    run_cmd: CmdRunner = subprocess.run,
) -> PreflightResult:
    """Verify local GCloud config, active CLI auth, and App Engine access for target."""
    if not (gcloud_dir / target.yaml_file).is_file():
        return PreflightResult(
            ok=False,
            error=f"GCloud config {target.yaml_file} not found in {gcloud_dir}.",
            hint="Verify software/gcloud/ configs before deploying.",
        )

    account: str | None = None
    try:
        auth_proc = _run_gcloud(
            [
                "auth",
                "list",
                "--filter=status:ACTIVE",
                "--format=value(account)",
            ],
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
        if auth_proc.returncode != 0:
            detail = (auth_proc.stderr or auth_proc.stdout).strip()
            return PreflightResult(
                ok=False,
                error=(
                    f"gcloud auth check failed (exit {auth_proc.returncode})"
                    + (f": {detail}" if detail else "")
                ),
                hint="Run: gcloud auth login",
            )
        accounts = [
            line.strip() for line in auth_proc.stdout.splitlines() if line.strip()
        ]
        if not accounts:
            return PreflightResult(
                ok=False,
                error="No active gcloud account configured.",
                hint="Run: gcloud auth login",
            )
        account = accounts[0]

        # Exercise a lightweight App Engine API call to confirm live (non-expired)
        # credentials and project permissions before the releaser invests time.
        probe_proc = _run_gcloud(
            [
                "app",
                "versions",
                "list",
                f"--service={target.service}",
                "--limit=1",
                "--format=value(version.id)",
            ],
            project=target.project,
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            return PreflightResult(
                ok=False,
                account=account,
                error="'gcloud' CLI not found on PATH.",
                hint="Install the Google Cloud SDK and run: gcloud auth login",
            )
        return PreflightResult(
            ok=False,
            account=account,
            error=f"Failed to run 'gcloud': {exc}",
            hint="Check that 'gcloud' is executable on PATH.",
        )
    if probe_proc.returncode != 0:
        detail = (probe_proc.stderr or probe_proc.stdout).strip()
        if _is_auth_error(detail):
            hint = f"Credentials expired or invalid for {account}. Run: gcloud auth login"
        elif not target.is_production:
            hint = (
                f"Check access to {target.project} for {account}, "
                "or pass --staging-project <project>."
            )
        else:
            hint = (
                f"Check App Engine permissions on {target.project} for {account} "
                "(or run: gcloud auth login)."
            )
        return PreflightResult(
            ok=False,
            account=account,
            error=(
                f"Cannot access App Engine on {target.project} as {account} "
                f"(exit {probe_proc.returncode})"
                + (f": {detail}" if detail else "")
            ),
            hint=hint,
        )

    return PreflightResult(ok=True, account=account)


def preflight_interactive(
    target: AppEngineTarget,
    gcloud_dir: Path,
    console: Console,
    run_cmd: CmdRunner = subprocess.run,
) -> bool:
    """Run GCloud preflight, offering retry/continue/abort if it fails."""
    while True:
        result = preflight(target, gcloud_dir=gcloud_dir, run_cmd=run_cmd)
        if result.ok:
            resolved = _resolve_target_hostname(target, run_cmd)
            console.print(
                f"[green]GCloud preflight OK:[/green] "
                f"{escape(result.account or '')} -> "
                f"{escape(resolved.project)} ({escape(resolved.url)})",
                soft_wrap=True,
            )
            return True

        lines = [result.error or "GCloud preflight failed."]
        if result.hint:
            lines.append(f"Hint: {result.hint}")
        console.print(
            Panel(
                Text("\n".join(lines)),
                title="GCloud Preflight Failed",
                border_style="red",
            )
        )
        choice = Prompt.ask(
            Text(
                "GCloud preflight failed ([r]etry / [c]ontinue without GCloud check / [a]bort)"
            ),
            choices=["r", "c", "a"],
            case_sensitive=False,
            console=console,
        )
        if choice == "r":
            continue
        if choice == "c":
            console.print(
                "[yellow]Continuing without GCloud preflight verification.[/yellow]"
            )
            return True
        return False


def _link_or_copy(src: str, dst: str) -> str:
    """Hardlink src to dst when on the same filesystem, falling back to copy2."""
    try:
        os.link(src, dst)
        return dst
    except OSError:
        return shutil.copy2(src, dst)


def deploy(
    target: AppEngineTarget,
    site_dir: Path,
    releases_src_dir: Path,
    version: str,
    migrate: bool,
    confirm_overwrite: Callable[[str], bool],
    run_cmd: CmdRunner = subprocess.run,
) -> bool:
    """Stage YAML + releases into site_dir, deploy via gcloud, and always clean up.

    releases_src_dir is the parent releases/ directory (e.g. data/releases).
    Returns True if deployed, False if aborted at the live-overwrite confirmation.
    """
    site = OutputLayout(site_dir)
    gcloud_dir = site.dir(Domain.GCLOUD)
    if not (gcloud_dir / target.yaml_file).is_file():
        raise FileNotFoundError(
            f"GCloud config {target.yaml_file} not found in {gcloud_dir}"
        )
    if not releases_src_dir.is_dir():
        raise FileNotFoundError(
            f"Releases directory not found at {releases_src_dir}"
        )
    staged_releases = site.dir(Domain.RELEASE)
    src_releases = releases_src_dir.resolve()
    dst_releases = staged_releases.resolve()
    same_releases = src_releases == dst_releases
    if not same_releases:
        if src_releases.is_relative_to(
            dst_releases
        ) or dst_releases.is_relative_to(src_releases):
            raise ValueError(
                f"releases_src_dir ({src_releases}) must not overlap {dst_releases}"
            )
        if staged_releases.exists() or staged_releases.is_symlink():
            raise FileExistsError(
                f"Refusing to overwrite pre-existing {staged_releases}"
            )
    yaml_files = sorted(gcloud_dir.glob("*.yaml"))
    for yaml_file in yaml_files:
        dest = site.output_dir / yaml_file.name
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(f"Refusing to overwrite pre-existing {dest}")

    ae_version = appengine_version_id(version)

    def _gcloud(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _run_gcloud(args, project=target.project, run_cmd=run_cmd, **kwargs)

    list_proc = _gcloud(
        "app",
        "versions",
        "list",
        "--hide-no-traffic",
        f"--service={target.service}",
        "--format=value(version.id)",
        capture_output=True,
        check=False,
    )
    if list_proc.returncode != 0:
        detail = (list_proc.stderr or list_proc.stdout).strip()
        raise RuntimeError(
            f"gcloud versions list failed for {target.project} "
            f"(exit {list_proc.returncode})"
            + (f": {detail}" if detail else "")
        )
    live_ids = {
        line.strip() for line in list_proc.stdout.splitlines() if line.strip()
    }
    if ae_version in live_ids and not confirm_overwrite(
        f"Version {ae_version} is already serving traffic on "
        f"{target.project}. Overwrite?"
    ):
        return False

    staged_yamls: list[Path] = []
    releases_staged = False
    try:
        for yaml_file in yaml_files:
            dest = site.output_dir / yaml_file.name
            shutil.copy2(yaml_file, dest)
            staged_yamls.append(dest)
        if not same_releases:
            releases_staged = True
            shutil.copytree(
                releases_src_dir, staged_releases, copy_function=_link_or_copy
            )

        _gcloud(
            "app",
            "deploy",
            "--no-promote",
            f"--version={ae_version}",
            target.yaml_file,
            cwd=str(site.output_dir),
            check=True,
        )
        if migrate:
            try:
                _gcloud(
                    "app",
                    "services",
                    "set-traffic",
                    target.service,
                    f"--splits={ae_version}=1",
                    check=True,
                )
            except (OSError, subprocess.CalledProcessError) as exc:
                raise TrafficMigrationError(str(exc)) from exc
    finally:
        for dest in staged_yamls:
            dest.unlink(missing_ok=True)
        if releases_staged and staged_releases.exists():
            shutil.rmtree(staged_releases)

    return True


def prompt_staging_target(
    default: AppEngineTarget, console: Console
) -> AppEngineTarget:
    """Interactively prompt for a staging GCP project, defaulting to default."""
    while True:
        raw = Prompt.ask(
            Text("Staging GCP project"),
            default=default.project,
            console=console,
        )
        if not raw or raw == default.project:
            return default
        try:
            return staging_target(raw)
        except ValueError as exc:
            console.print(
                f"[bold red]Invalid staging project:[/bold red] {escape(str(exc))}"
            )


def prompt_target(
    console: Console,
    *,
    release_mode: bool,
    default_staging: AppEngineTarget = TARGETS["staging"],
) -> AppEngineTarget | None:
    """Prompt the user to pick a GCloud App Engine target or skip upload."""
    options: list[tuple[str, str]] = (
        [(f"Prod ({TARGETS['prod'].url})", "prod")] if release_mode else []
    )
    options.extend([
        (f"Staging ({escape(default_staging.project)}, editable)", "staging"),
        ("Skip GCloud upload", "skip"),
    ])
    body = "\n".join(
        f"  [bold cyan][{idx}][/bold cyan] {label}"
        for idx, (label, _) in enumerate(options, 1)
    )
    console.print()
    console.print(
        Panel(body, title="Select GCloud Deployment Target", border_style="cyan")
    )
    choices = [str(i) for i in range(1, len(options) + 1)]
    choice = Prompt.ask("Target", choices=choices, default="1", console=console)
    picked = options[int(choice) - 1][1]
    if picked == "prod":
        return TARGETS["prod"]
    if picked == "staging":
        return prompt_staging_target(default_staging, console)
    return None


def _print_not_live_hint(
    console: Console,
    target: AppEngineTarget,
    ae_version: str,
    preview_url: str,
    *,
    header: str,
    action_label: str,
) -> None:
    console.print(
        f"[yellow]{escape(header)}[/yellow]\n"
        f"  QA: {escape(preview_url)}/docs/qa.html\n"
        f"[yellow]{escape(action_label)}[/yellow]\n"
        f"  {escape(_migrate_command(target, ae_version))}",
        soft_wrap=True,
    )


def deploy_interactive(
    target: AppEngineTarget,
    site_dir: Path,
    releases_src_dir: Path,
    version: str,
    console: Console,
    run_cmd: CmdRunner = subprocess.run,
    *,
    release_mode: bool = False,
    migrate: bool | None = None,
    confirm_prod: bool = False,
) -> DeployOutcome:
    """Interactively deploy a built site to an App Engine target."""
    if target.is_production and not release_mode:
        raise RuntimeError(
            f"Refusing to deploy to production GCP project {target.project!r} "
            "without --release/--prod"
        )
    ae_version = appengine_version_id(version)
    built_version = _read_built_site_version(site_dir)
    if built_version == NEXT_VERSION and target.is_production:
        console.print(
            f"[bold red]Aborting: {escape(str(site_dir))} was built for unreleased "
            f"'{NEXT_VERSION}'; refusing to deploy to production "
            f"{escape(target.project)}. Run 'build_site --version latest' first.[/bold red]",
            soft_wrap=True,
        )
        return DeployOutcome(returncode=1, is_production=True)
    if (
        built_version is not None
        and "".join(built_version.split()).replace(".", "-").lower() != ae_version
    ):
        console.print(
            f"[yellow]Warning: {escape(str(site_dir))} was built for version "
            f"{escape(built_version)}, deploying as {escape(ae_version)}.[/yellow]",
            soft_wrap=True,
        )
    if confirm_prod and target.is_production:
        built_label = built_version or "unknown"
        if not Confirm.ask(
            Text(
                f"Deploy {site_dir} (built: {built_label}) to PRODUCTION "
                f"{target.project} as {ae_version} using {target.yaml_file}?"
            ),
            console=console,
        ):
            console.print(
                f"[yellow]Skipped deploy to {escape(target.project)}.[/yellow]"
            )
            return DeployOutcome(returncode=0, is_production=True)
    resolved: AppEngineTarget | None = None
    if migrate is None:
        resolved = _resolve_target_hostname(target, run_cmd)
        preview_url = version_url(resolved, version)
        migrate_prompt = (
            f"Switch LIVE {resolved.url} to {ae_version} immediately after upload? "
            f"(No = preview only at {preview_url})"
            if resolved.is_production
            else f"Point {resolved.url} to {ae_version} after upload? "
            f"(No = preview only at {preview_url})"
        )
        do_migrate = Confirm.ask(Text(migrate_prompt), console=console)
    else:
        do_migrate = migrate
    retried = False
    while True:
        try:
            deployed = deploy(
                target=target,
                site_dir=site_dir,
                releases_src_dir=releases_src_dir,
                version=version,
                migrate=do_migrate,
                confirm_overwrite=lambda msg: Confirm.ask(
                    Text(msg), console=console
                ),
                run_cmd=run_cmd,
            )
            break
        except TrafficMigrationError as exc:
            if resolved is None or retried:
                resolved = _resolve_target_hostname(target, run_cmd)
            preview = version_url(resolved, version)
            console.print(
                f"[bold red]Traffic migration failed:[/bold red] {escape(str(exc))}"
            )
            _print_not_live_hint(
                console,
                resolved,
                ae_version,
                preview,
                header=(
                    f"Version {ae_version} WAS uploaded to {resolved.project} "
                    "and is NOT LIVE yet."
                ),
                action_label="Retry traffic migration with:",
            )
            return DeployOutcome(
                returncode=1,
                deployed=True,
                live=False,
                is_production=target.is_production,
                url=preview,
            )
        except FileNotFoundError as exc:
            if exc.filename == "gcloud":
                console.print(
                    "[bold red]Error: 'gcloud' CLI not found on PATH.[/bold red]"
                )
            else:
                console.print(
                    f"[bold red]Deploy error:[/bold red] {escape(str(exc))}"
                )
        except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
            msg = str(exc)
            console.print(f"[bold red]Deploy failed:[/bold red] {escape(msg)}")
            if _is_auth_error(msg):
                console.print(
                    "[yellow]Hint: run 'gcloud auth login' in another terminal, then retry.[/yellow]"
                )
            elif isinstance(exc, subprocess.CalledProcessError) and not exc.stderr:
                console.print(
                    "[yellow]Hint: if this was an auth error, run 'gcloud auth login' "
                    "in another terminal, then retry.[/yellow]"
                )
        try:
            retry = Confirm.ask(
                Text(f"Retry upload to {target.project}?"),
                default=False,
                console=console,
            )
        except EOFError:
            retry = False
        if not retry:
            return DeployOutcome(returncode=1, is_production=target.is_production)
        retried = True

    if not deployed:
        console.print(
            f"[yellow]Skipped deploy to {escape(target.project)}.[/yellow]"
        )
        return DeployOutcome(returncode=0, is_production=target.is_production)

    if resolved is None or retried:
        resolved = _resolve_target_hostname(target, run_cmd)
    deployed_url = resolved.url if do_migrate else version_url(resolved, version)
    console.print(
        f"[bold green]Deployed {escape(ae_version)}[/bold green] to "
        f"{escape(resolved.project)} ({escape(deployed_url)}).",
        soft_wrap=True,
    )
    if not do_migrate:
        _print_not_live_hint(
            console,
            resolved,
            ae_version,
            deployed_url,
            header=f"Note: {ae_version} on {resolved.project} is NOT LIVE yet.",
            action_label="Migrate later with:",
        )
    return DeployOutcome(
        returncode=0,
        deployed=True,
        live=do_migrate,
        is_production=target.is_production,
        url=deployed_url,
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="gcloud_deploy",
        description=(
            "Deploy an already-built Schema.org static site (software/site/) "
            "to Google Cloud App Engine."
        ),
    )
    parser.add_argument(
        "--prod",
        action="store_true",
        help="Allow deploying to production (schemaorgae / schemaorg.yaml).",
    )
    parser.add_argument(
        "-p",
        "--project",
        default=None,
        metavar="PROJECT",
        help=(
            "Target GCP project ID (default: prompt interactively, or "
            "schemaorgae when --prod is set)."
        ),
    )
    parser.add_argument(
        "-v",
        "--version",
        default=None,
        metavar="VERSION",
        help="App Engine version ID (default: current version from versions.json).",
    )
    parser.add_argument(
        "-y",
        "--yaml",
        default=None,
        metavar="FILE",
        help="Override App Engine YAML config filename under gcloud/.",
    )
    parser.add_argument(
        "--site-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Built site directory to deploy (default: <repo>/software/site).",
    )
    parser.add_argument(
        "--releases-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Releases directory to stage (default: <repo>/data/releases).",
    )
    parser.add_argument(
        "--no-migrate",
        action="store_true",
        help="Upload with --no-promote without prompting to migrate live traffic.",
    )
    ns = parser.parse_args(argv)
    if ns.version is not None:
        try:
            appengine_version_id(ns.version)
        except ValueError as exc:
            parser.error(f"--version: {exc}")
    if ns.yaml is not None and _YAML_NAME_RE.fullmatch(ns.yaml) is None:
        parser.error("--yaml must be a plain .yaml filename under gcloud/")

    if ns.project is not None:
        if ns.prod and ns.project.strip() == TARGETS["prod"].project:
            ns.target = TARGETS["prod"]
        else:
            try:
                ns.target = staging_target(ns.project)
            except ValueError as exc:
                parser.error(f"--project: {exc}")
    elif ns.prod:
        ns.target = TARGETS["prod"]
    else:
        ns.target = None

    if ns.target is not None and ns.yaml is not None:
        ns.target = replace(ns.target, yaml_file=ns.yaml)
    return ns


def run_cli(
    args: argparse.Namespace,
    *,
    repo_root: Path = constants.PROJECT_ROOT,
    console: Console | None = None,
    run_cmd: CmdRunner = subprocess.run,
) -> int:
    """Execute the standalone gcloud_deploy CLI."""
    out = console or Console(emoji=False)
    layout = InputLayout(repo_root)
    version = args.version or Releases(layout).current().number()
    site_dir = args.site_dir or (repo_root / Domain.SITE)
    releases_dir = args.releases_dir or layout.dir(Domain.RELEASE)

    try:
        target: AppEngineTarget | None = args.target
        if target is None:
            target = prompt_target(out, release_mode=args.prod)
            if target is None:
                out.print("[yellow]Skipped GCloud upload.[/yellow]")
                return 0
            if args.yaml is not None:
                target = replace(target, yaml_file=args.yaml)
        outcome = deploy_interactive(
            target,
            site_dir=site_dir,
            releases_src_dir=releases_dir,
            version=version,
            console=out,
            run_cmd=run_cmd,
            release_mode=args.prod,
            migrate=False if args.no_migrate else None,
            confirm_prod=True,
        )
        return outcome.returncode
    except EOFError:
        out.print("\n[yellow]Aborted (end of input).[/yellow]")
        return 1
    except KeyboardInterrupt:
        out.print("\n[yellow]Aborted (interrupted).[/yellow]")
        return 130


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    exit_code = run_cli(args)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
