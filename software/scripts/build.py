#!/usr/bin/env python3
"""Unified development and CI builder for Schema.org artifacts, site, and checks.

Runs up to four stages in order, all enabled by default:
    1. schema   -- export release files into data/releases/<version>/
    2. tests    -- run the unit test suite in software/tests/
    3. validate -- validate JSON-LD examples against generated SHACL shapes
    4. site     -- render static docs, term pages, and site metadata into software/site/

Skip any stage with --no-schema, --no-tests, --no-validate, or --no-site.
When --no-schema is passed, downstream stages read existing release artifacts
from <output-dir>/releases/<version>/ (if present with -o) or from checked-in
data/releases/<version>/ (default 'next').

Common usage:
    build                                           # Full local build & check (next)
    build --no-site --no-tests --no-validate        # Regenerate data/releases/next/ only
    build --no-schema --no-site                     # CI checks: tests + SHACL validation
    build -o /tmp/sdo && dev_server --dir /tmp/sdo  # Isolated build + local preview
    build --no-schema --no-tests --no-validate --terms Person Event
                                                    # Partial rebuild of specific term pages
    build --version 30.1 --no-schema --no-tests --no-validate
                                                    # Render a published release
    build -j 1                                      # Run sequentially for debugging
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sys

from rich.console import Console

from schemaorg import constants
from schemaorg.examples import SchemaExamples
from schemaorg.executor import TaskExecutor
from schemaorg.layout import (
    Domain,
    InputLayout,
    NEXT_VERSION,
    OutputLayout,
    Releases,
)
from schemaorg.progress import ProgressReporter, make_progress_reporter
from schemaorg.rich_ext import configure_rich_logging
from schemaorg.site_bundle import SiteBundle
from schemaorg.tasks.export_release_files import ExportReleaseFilesTask
from schemaorg.tasks.export_site_metadata import ExportSiteMetadataTask
from schemaorg.tasks.prepare_site_static import (
    PrepareSiteStaticTask,
    validate_clear_target,
)
from schemaorg.tasks.render_docs_pages import RenderDocsPagesTask
from schemaorg.tasks.render_term_pages import RenderTermPagesTask
from schemaorg.tasks.run_unit_tests import RunUnitTestsTask
from schemaorg.tasks.validate_examples import (
    ShaclConfigError,
    ValidateExamplesTask,
)
from schemaorg.version import Version, VersionItem

log: logging.Logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BuildOptions:
    """Resolved flags driving a single build run."""

    schema: bool
    site: bool
    tests: bool
    validate: bool
    output_dir: Path | None
    version: str
    clean: bool
    terms: tuple[str, ...]
    pages: tuple[str, ...]
    jobs: int | None = None


@dataclass(frozen=True)
class BuildPlan:
    """Resolved release/site data flow and Stage-4 cleanup policy."""

    target: VersionItem
    releases_out: OutputLayout
    releases_in: InputLayout | OutputLayout
    site_out: OutputLayout
    clear_site: bool
    preserve_on_clear: tuple[str, ...]
    is_partial_site: bool


def parse_args(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "build",
    description: str | None = None,
    default_schema: bool = True,
    default_site: bool = True,
    default_tests: bool = True,
    default_validate: bool = True,
) -> BuildOptions:
    parser = argparse.ArgumentParser(
        prog=prog,
        allow_abbrev=False,
        description=description
        or (
            f"Build {constants.SITENAME} schema release files and static site, "
            "run unit tests, and validate JSON-LD examples. All four stages are "
            "enabled by default; pass --no-<stage> to skip any stage."
        ),
    )
    parser.add_argument(
        "--schema",
        action=argparse.BooleanOptionalAction,
        default=default_schema,
        help=(
            "Generate schema release artifacts (default: %(default)s; with "
            "--no-schema, reads existing artifacts from <output-dir>/releases/<ver>/ "
            "if present, else data/releases/<ver>/)."
        ),
    )
    parser.add_argument(
        "--site",
        action=argparse.BooleanOptionalAction,
        default=default_site,
        help="Build static site pages and metadata (default: %(default)s).",
    )
    parser.add_argument(
        "--tests",
        action=argparse.BooleanOptionalAction,
        default=default_tests,
        help="Run the unit test suite (default: %(default)s).",
    )
    parser.add_argument(
        "--validate",
        action=argparse.BooleanOptionalAction,
        default=default_validate,
        help="Validate JSON-LD examples against SHACL shapes (default: %(default)s).",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=str,
        default=None,
        metavar="PATH",
        help=(
            "Redirect all generated outputs (releases/ and site files) into "
            "PATH instead of the standard layout (data/releases/<ver>/ and "
            "software/site/)."
        ),
    )
    parser.add_argument(
        "--version",
        default=NEXT_VERSION,
        help="Target version: 'next', 'latest', or declared X.Y (default: %(default)s).",
    )
    parser.add_argument(
        "--clean",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Clear site output directory before full site builds "
            "(default: %(default)s; skipped for --terms/--pages; preserves "
            "releases/ when -o is used)."
        ),
    )
    parser.add_argument(
        "--terms",
        nargs="+",
        default=[],
        metavar="ID",
        help="Render only the specified term page IDs (implies partial site build).",
    )
    parser.add_argument(
        "--pages",
        nargs="+",
        default=[],
        metavar="NAME",
        help="Render only the specified docs page names (implies partial site build).",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        metavar="N",
        help="Number of parallel workers; 1 = sequential (default: CPU count).",
    )
    ns = parser.parse_args(argv)
    if ns.output_dir is not None and not ns.output_dir.strip():
        parser.error("--output-dir must not be empty")
    if ns.jobs is not None and ns.jobs < 1:
        parser.error("--jobs must be >= 1")
    return BuildOptions(
        schema=ns.schema,
        site=ns.site,
        tests=ns.tests,
        validate=ns.validate,
        output_dir=Path(ns.output_dir) if ns.output_dir is not None else None,
        version=ns.version,
        clean=ns.clean,
        terms=tuple(ns.terms),
        pages=tuple(ns.pages),
        jobs=ns.jobs,
    )


def _resolve_build_plan(
    options: BuildOptions,
    input_layout: InputLayout,
    version_registry: Version,
    default_site_dir: Path,
) -> BuildPlan:
    """Resolve release/site data flow and Stage-4 cleanup policy upfront."""
    target = version_registry.resolve(options.version)
    is_partial_site = bool(options.terms or options.pages)
    clear_site = options.clean and not is_partial_site

    def _check_not_overwriting_published(releases_out: OutputLayout) -> None:
        if (
            options.schema
            and not target.is_next()
            and releases_out.output_dir == input_layout.dir(Domain.DATA)
            and Releases(input_layout, version_registry).dir(target).is_dir()
        ):
            raise ValueError(
                f"Refusing to overwrite published release "
                f"data/releases/{target.number()}/ (pass --no-schema to render "
                "it, or -o <dir> to export elsewhere)"
            )

    if options.output_dir is None:
        releases_out = OutputLayout(input_layout.dir(Domain.DATA))
        _check_not_overwriting_published(releases_out)
        if options.site and clear_site:
            validate_clear_target(default_site_dir, input_layout.root_dir)
        return BuildPlan(
            target=target,
            releases_out=releases_out,
            releases_in=input_layout,
            site_out=OutputLayout(default_site_dir),
            clear_site=clear_site,
            preserve_on_clear=(),
            is_partial_site=is_partial_site,
        )

    if options.output_dir.is_symlink():
        raise ValueError(
            f"Refusing to use symlink as output directory: {options.output_dir}"
        )
    if options.site and clear_site:
        validate_clear_target(options.output_dir, input_layout.root_dir)

    unified_out = OutputLayout(options.output_dir)
    _check_not_overwriting_published(unified_out)
    has_staged_release = (
        Releases(unified_out, version_registry).dir(target).is_dir()
    )
    validate_only = options.validate and not (options.schema or options.site)
    # Read from -o/releases/<ver>/ if Stage 1 writes it, a prior -o run did, or
    # validation-only explicitly targets -o; otherwise fall back to data/releases/.
    releases_in: InputLayout | OutputLayout = (
        unified_out
        if (options.schema or has_staged_release or validate_only)
        else input_layout
    )
    return BuildPlan(
        target=target,
        releases_out=unified_out,
        releases_in=releases_in,
        site_out=unified_out,
        clear_site=clear_site,
        preserve_on_clear=(Domain.RELEASE.value,),
        is_partial_site=is_partial_site,
    )


def run_build(
    options: BuildOptions,
    input_layout: InputLayout,
    default_site_dir: Path,
    tests_dir: Path,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor | None = None,
    label: str | None = None,
) -> int:
    """Execute selected build stages; returns process exit code (0 on success)."""
    if cpu_executor is None:
        cpu_executor = TaskExecutor(options.jobs)
    elif options.jobs is not None:
        raise ValueError("Pass either options.jobs or cpu_executor, not both")
    version_registry = input_layout.version()
    plan = _resolve_build_plan(
        options, input_layout, version_registry, default_site_dir
    )

    log.info(
        "Version: %s Released: %s",
        plan.target.number(),
        plan.target.date() or "unreleased",
    )

    stage_count = sum(
        (options.schema, options.tests, options.validate, options.site)
    )
    if stage_count == 0:
        return 0

    with progress.task(
        label or f"Building {constants.SITENAME} ({plan.target.number()})",
        total=stage_count,
        unit="stages",
    ) as overall:
        if options.schema:
            overall.step("schema")
            ExportReleaseFilesTask(
                input_layout=input_layout,
                output_layout=plan.releases_out,
                version=plan.target,
                progress=progress,
                executor=cpu_executor,
            ).run()
            overall.advance(1)

        if options.tests:
            overall.step("tests")
            if options.output_dir is not None or not plan.target.is_next():
                log.warning(
                    "Unit tests inspect repository data/releases/next/, ignoring "
                    "-o/--version (Stage 3 validates the active target)."
                )
            summary = RunUnitTestsTask(
                tests_dir=tests_dir,
                progress=progress,
                executor=cpu_executor,
            ).run()
            if not summary.ok:
                failures = (
                    summary.failure_count
                    + summary.error_count
                    + summary.unexpected_success_count
                )
                log.error("Unit tests failed (%d errors/failures)", failures)
                return 1
            overall.advance(1)

        if options.validate:
            overall.step("validate")
            examples = SchemaExamples.from_layout(input_layout)
            jsonld_examples = [
                ex for ex in examples.allExamples() if ex.hasJsonld()
            ]
            try:
                val_summary = ValidateExamplesTask(
                    releases=Releases(plan.releases_in, version_registry),
                    version=plan.target,
                    examples=jsonld_examples,
                    progress=progress,
                    executor=cpu_executor,
                ).run()
            except ShaclConfigError as exc:
                log.error("SHACL validation configuration error: %s", exc)
                return os.EX_CONFIG
            if val_summary.error_count:
                log.error(
                    "SHACL validation failed (%d invalid examples)",
                    val_summary.error_count,
                )
                return 1
            overall.advance(1)

        if options.site:
            overall.step("site")
            bundle = SiteBundle.from_release(
                input_layout=input_layout,
                releases_layout=plan.releases_in,
                target_version=plan.target,
                progress=progress,
            )
            ExportSiteMetadataTask.check_required_release_files(
                bundle.release_file.parent
            )
            PrepareSiteStaticTask(
                input_layout=input_layout,
                output_layout=plan.site_out,
                target_version=plan.target,
                current_version=bundle.current_version,
                clear_first=plan.clear_site,
                progress=progress,
                preserve_on_clear=plan.preserve_on_clear,
            ).run()

            if plan.is_partial_site:
                term_ids = options.terms
                page_names = options.pages
            else:
                term_ids = ("ALL",)
                page_names = ("ALL",)

            RenderTermPagesTask(
                bundle=bundle,
                output_layout=plan.site_out,
                term_ids=term_ids,
                progress=progress,
                executor=cpu_executor,
            ).run()

            RenderDocsPagesTask(
                bundle=bundle,
                output_layout=plan.site_out,
                page_names=page_names,
                progress=progress,
            ).run()

            ExportSiteMetadataTask(
                bundle=bundle,
                output_layout=plan.site_out,
                progress=progress,
            ).run()
            overall.advance(1)

    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "build",
    description: str | None = None,
    default_schema: bool = True,
    default_site: bool = True,
    default_tests: bool = True,
    default_validate: bool = True,
) -> None:
    console = Console()
    configure_rich_logging(console, level=logging.WARNING)
    options = parse_args(
        argv,
        prog=prog,
        description=description,
        default_schema=default_schema,
        default_site=default_site,
        default_tests=default_tests,
        default_validate=default_validate,
    )
    input_layout = InputLayout(constants.PROJECT_ROOT)
    try:
        input_layout.check_complete()
    except FileNotFoundError as exc:
        sys.stderr.write(f"{exc}\n")
        sys.exit(os.EX_CONFIG)

    exit_code = run_build(
        options=options,
        input_layout=input_layout,
        default_site_dir=constants.PROJECT_ROOT / Domain.SITE,
        tests_dir=constants.PROJECT_ROOT / Domain.TESTS,
        progress=make_progress_reporter(console),
    )
    if exit_code:
        sys.exit(exit_code)


def _main_stage_alias(
    prog: str,
    argv: Sequence[str] | None = None,
    *,
    schema: bool = False,
    site: bool = False,
    tests: bool = False,
    validate: bool = False,
) -> None:
    disabled = [
        f"--no-{name}"
        for name, enabled in (
            ("schema", schema),
            ("site", site),
            ("tests", tests),
            ("validate", validate),
        )
        if not enabled
    ]
    desc = (
        f"Alias for `build {' '.join(disabled)}`. "
        "Pass any `--<stage>` flag to re-enable additional stages."
    )
    main(
        argv,
        prog=prog,
        description=desc,
        default_schema=schema,
        default_site=site,
        default_tests=tests,
        default_validate=validate,
    )


def main_schema(argv: Sequence[str] | None = None) -> None:
    """Console alias `build_schema`: regenerate release schema files only."""
    _main_stage_alias("build_schema", argv, schema=True)


def main_site(argv: Sequence[str] | None = None) -> None:
    """Console alias `build_site`: build static site pages and metadata only."""
    _main_stage_alias("build_site", argv, site=True)


def main_tests(argv: Sequence[str] | None = None) -> None:
    """Console alias `run_tests`: run the unit test suite only."""
    _main_stage_alias("run_tests", argv, tests=True)


def main_validate(argv: Sequence[str] | None = None) -> None:
    """Console alias `validate_examples`: run SHACL example validation only."""
    _main_stage_alias("validate_examples", argv, validate=True)


if __name__ == "__main__":
    main()
