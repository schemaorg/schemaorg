"""Floating task that prepares static docs, inserts, and GCloud handlers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import random
import re
import shutil

import markdown2  # type: ignore[import-untyped]

from schemaorg import constants
from schemaorg.layout import Domain, InputLayout, OutputLayout
from schemaorg.progress import ProgressReporter
from schemaorg.version import VersionItem

_HANDLER_TEMPLATE: str = "handlers-template.yaml"
_HANDLER_FILE: str = "handlers.yaml"

_STATIC_INSERT_MARKER_RE: re.Pattern[str] = re.compile(
    r"<!-- #### Static Doc Insert", re.IGNORECASE
)
_EMPTY_DATE_SEP_RE: re.Pattern[str] = re.compile(
    r'\s*<span class="sep">\|</span>\s*\{\{versiondate\}\}'
)

_MD_DOC_BEGIN: str = """<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<title>{title} - {sitename}</title>

<!-- #### Static Doc Insert Head goes here -->
</head><body>
<!-- #### Static Doc Insert PageHead goes here -->
<div id="mainContent" class="faq">"""

_MD_DOC_END: str = (
    """</div>\n<!-- #### Static Doc Insert Footer goes here -->\n</body>\n</html>"""
)


def _load_static_inserts(
    input_layout: InputLayout, target_version: VersionItem
) -> list[tuple[re.Pattern[str], str]]:
    files = input_layout.files(Domain.STATIC_DOC_INSERTS, "*.html")
    if not files:
        raise FileNotFoundError(
            "No static doc insert templates (*.html) found in "
            f"{input_layout.dir(Domain.STATIC_DOC_INSERTS)}"
        )
    version_num = target_version.number()
    version_date = target_version.date()
    docs_dir = f"/{Domain.DOCS}"

    inserts: list[tuple[re.Pattern[str], str]] = []
    for f_path in files:
        sub = re.escape(f_path.stem.lower().removeprefix("sdi-"))
        pattern = re.compile(
            rf"<!-- #### Static Doc Insert {sub} .* -->", re.IGNORECASE
        )
        raw = f_path.read_text(encoding="utf-8")
        if version_date is None:
            raw = _EMPTY_DATE_SEP_RE.sub("", raw)
        indata = (
            raw.replace("{{version}}", version_num)
            .replace("{{versiondate}}", version_date or "")
            .replace("{{docsdir}}", docs_dir)
        )
        inserts.append((pattern, indata))
    return inserts


def wrap_markdown_doc(title: str, body_html: str) -> str:
    """Wrap rendered Markdown HTML in the static-doc page shell and insert markers."""
    header = _MD_DOC_BEGIN.format(title=title, sitename=constants.SITENAME)
    return f"{header}{body_html}{_MD_DOC_END}"


def _convert_md_docs(doc_dir: Path) -> None:
    for md_path in sorted(doc_dir.glob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        rng_state = random.getstate()
        try:
            # Deterministic markdown2 email obfuscation across releases.
            random.seed(42)
            md_html = str(markdown2.markdown(text))
        finally:
            random.setstate(rng_state)

        output_path = doc_dir / f"{md_path.stem}.html"
        output_path.write_text(
            wrap_markdown_doc(md_path.stem.title(), md_html),
            encoding="utf-8",
        )
        md_path.unlink()


def prepare_static_docs(
    input_layout: InputLayout,
    output_layout: OutputLayout,
    target_version: VersionItem,
) -> None:
    """Copy static docs, wrap Markdown files as HTML, and apply doc inserts."""
    docs_dest = output_layout.dir(Domain.DOCS)
    shutil.copytree(
        input_layout.dir(Domain.DOCS),
        docs_dest,
        dirs_exist_ok=True,
    )
    _convert_md_docs(docs_dest)
    inserts = _load_static_inserts(input_layout, target_version)
    for doc_path in sorted(docs_dest.glob("*.html")):
        data = doc_path.read_text(encoding="utf-8")
        if _STATIC_INSERT_MARKER_RE.search(data):
            for pattern, insert_content in inserts:
                data = pattern.sub(lambda _: insert_content, data)
            doc_path.write_text(data, encoding="utf-8")


def prepare_gcloud_configs(
    input_layout: InputLayout,
    output_layout: OutputLayout,
    current_version: VersionItem,
) -> None:
    """Copy App Engine YAML configs and render handlers.yaml for current_version."""
    gcloud_dest = output_layout.dir(Domain.GCLOUD)
    gcloud_dest.mkdir(parents=True, exist_ok=True)
    for path in input_layout.files(Domain.GCLOUD, "*.yaml"):
        if path.name != _HANDLER_TEMPLATE:
            shutil.copy(path, gcloud_dest)
    template_file = input_layout.file(Domain.GCLOUD, _HANDLER_TEMPLATE)
    handler_data = template_file.read_text(encoding="utf-8").replace(
        "{{ver}}", current_version.number()
    )
    output_layout.file(Domain.GCLOUD, _HANDLER_FILE).write_text(
        handler_data, encoding="utf-8"
    )


def validate_clear_target(out_dir: Path, input_root: Path) -> Path:
    """Validate that out_dir is safe to clear and return its resolved path.

    Refuses symlinks, ancestors of input_root, and any path inside input_root
    other than software/site (and its descendants).
    """
    if out_dir.is_symlink():
        raise ValueError(f"Refusing to clear symlink: {out_dir}")
    resolved_in = input_root.resolve()
    for parent in out_dir.parents:
        if parent.is_symlink() and parent.parent.resolve().is_relative_to(
            resolved_in
        ):
            raise ValueError(
                f"Refusing to clear through symlink {parent}: {out_dir}"
            )
    resolved_out = out_dir.resolve()
    if resolved_in.is_relative_to(resolved_out):
        raise ValueError(
            f"Refusing to clear {resolved_out}: contains input root "
            f"{resolved_in}"
        )
    allowed_site = (resolved_in / "software/site").resolve()
    if resolved_out.is_relative_to(
        resolved_in
    ) and not resolved_out.is_relative_to(allowed_site):
        raise ValueError(
            f"Refusing to clear {resolved_out}: inside input root "
            f"{resolved_in} outside {allowed_site}"
        )
    return resolved_out


def clear_output_dir(
    out_dir: Path,
    input_root: Path,
    *,
    preserve: Sequence[str] = (),
) -> None:
    """Empty out_dir (preserving .gitkeep and any named entries)."""
    resolved_out = validate_clear_target(out_dir, input_root)
    if not resolved_out.is_dir():
        return
    keep = {".gitkeep", *preserve}
    for item in resolved_out.iterdir():
        if item.name in keep:
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()


@dataclass(frozen=True)
class PrepareSiteStaticTask:
    """Clears site dir if requested, copies static docs, and renders GCloud config."""

    input_layout: InputLayout
    output_layout: OutputLayout
    target_version: VersionItem
    current_version: VersionItem
    clear_first: bool
    progress: ProgressReporter
    preserve_on_clear: tuple[str, ...] = ()

    def run(self) -> None:
        total_steps = 3 if self.clear_first else 2
        with self.progress.task(
            "Preparing static site files",
            total=total_steps,
            unit="steps",
        ) as p:
            if self.clear_first:
                p.step("clearing output directory")
                clear_output_dir(
                    self.output_layout.raw_output_dir,
                    self.input_layout.root_dir,
                    preserve=self.preserve_on_clear,
                )
                p.advance(1)

            self.output_layout.dir(Domain.EMPTY).mkdir(
                parents=True, exist_ok=True
            )

            p.step("preparing static docs")
            prepare_static_docs(
                self.input_layout, self.output_layout, self.target_version
            )
            p.advance(1)

            p.step("preparing GCloud configs")
            prepare_gcloud_configs(
                self.input_layout, self.output_layout, self.current_version
            )
            p.advance(1)
