"""Floating Google Cloud App Engine staging and deployment domain."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from schemaorg.layout import Domain, OutputLayout
from schemaorg.release.git_repo import CmdRunner
from schemaorg.sdo_uri import SdoUri

_AE_VERSION_RE: re.Pattern[str] = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII
)
_SKIPPED_YAMLS: frozenset[str] = frozenset({"handlers-template.yaml"})


@dataclass(frozen=True)
class AppEngineTarget:
    """App Engine deployment target metadata."""

    project: str
    yaml_file: str
    url: str
    appspot_domain: str = "uc.r.appspot.com"
    service: str = "default"


TARGETS: dict[str, AppEngineTarget] = {
    "staging": AppEngineTarget(
        project="schemaorg-staging",
        yaml_file="stagingschemaorg.yaml",
        url=str(SdoUri.for_layer("staging")),
    ),
    "prod": AppEngineTarget(
        project="schemaorgae",
        yaml_file="schemaorg.yaml",
        url=str(SdoUri.for_layer()),
    ),
}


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
    site = OutputLayout(site_dir, create=False)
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

    ae_version = appengine_version_id(version)

    def _gcloud(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return run_cmd(
            ["gcloud", *args, "--quiet", "--project", target.project],
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            **kwargs,
        )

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
    live_ids = {line.strip() for line in list_proc.stdout.splitlines() if line.strip()}
    if ae_version in live_ids and not confirm_overwrite(
        f"Version {ae_version} is already serving traffic on "
        f"{target.project}. Overwrite?"
    ):
        return False

    staged_yamls: list[Path] = []
    releases_staged = False
    try:
        for yaml_file in sorted(gcloud_dir.glob("*.yaml")):
            if yaml_file.name in _SKIPPED_YAMLS:
                continue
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
            _gcloud(
                "app",
                "services",
                "set-traffic",
                target.service,
                f"--splits={ae_version}=1",
                check=True,
            )
    finally:
        for dest in staged_yamls:
            dest.unlink(missing_ok=True)
        if releases_staged and staged_releases.exists():
            shutil.rmtree(staged_releases)

    return True
