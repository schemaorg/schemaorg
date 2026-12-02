#!/usr/bin/env python3
"""CLI orchestrator that builds the schema.org release files and website."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
from pathlib import Path
import sys

from schemaorg import constants
from schemaorg.executor import SEQUENTIAL, TaskExecutor
from schemaorg.layout import (
    Domain,
    InputLayout,
    NEXT_VERSION,
    OutputLayout,
    Releases,
    checkDataDirectories,
)
from schemaorg.progress import LogProgressReporter
from schemaorg.site_bundle import SiteBundle
from schemaorg.tasks.export_release_files import ExportReleaseFilesTask
from schemaorg.tasks.export_site_metadata import ExportSiteMetadataTask
from schemaorg.tasks.prepare_site_static import PrepareSiteStaticTask
from schemaorg.tasks.render_docs_pages import RenderDocsPagesTask
from schemaorg.tasks.render_term_pages import RenderTermPagesTask
from schemaorg.tasks.run_unit_tests import RunUnitTestsTask
from schemaorg.version import Version, VersionItem
from SchemaExamples.schemaexamples import SchemaExamples
import scripts.validate_examples_shacl as validate_examples_shacl
import util.pretty_logger as pretty_logger

log: logging.Logger = logging.getLogger(__name__)


def _parse_args(args_list: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-a",
        "--autobuild",
        action="store_true",
        help="clear output directory and build all components - overrides all other settings",
    )
    parser.add_argument(
        "-c",
        "--clearfirst",
        action="store_true",
        help="clear output directory before creating contents",
    )
    parser.add_argument(
        "-d",
        "--docspages",
        default=[],
        action="extend",
        nargs="*",
        help="create docs page(repeatable) - ALL = all pages",
    )
    parser.add_argument(
        "-f",
        "--files",
        default=[],
        action="extend",
        nargs="*",
        help="create the release files (always the complete set; any value such as ALL triggers it)",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="output site directory (default: ./software/site)",
    )
    parser.add_argument(
        "-r",
        "--runtests",
        action="store_true",
        help="run test scripts before creating contents",
    )
    parser.add_argument(
        "-s",
        "--static",
        action="store_true",
        help="Refresh static docs in site image",
    )
    parser.add_argument(
        "-t",
        "--terms",
        default=[],
        action="extend",
        nargs="*",
        help="create page for term (repeatable) - ALL = all terms",
    )
    parser.add_argument(
        "-b",
        "--buildoption",
        default=[],
        action="extend",
        nargs="*",
        help="build option(repeatable) - flags to be passed to build code",
    )
    parser.add_argument(
        "--shacltests",
        action="store_true",
        help="run the post generation SHACL tests",
    )
    parser.add_argument(
        "-release",
        "--release",
        "--buildrelease",
        dest="release",
        action="store_true",
        help="Build the release files into the releases data directory",
    )
    parser.add_argument(
        "--buildsite",
        action="store_true",
        help="Build the website from the releases directory + static content + stats",
    )
    parser.add_argument(
        "--version",
        default=NEXT_VERSION,
        help="Target release version ('next', 'latest', or declared X.Y)",
    )
    return parser.parse_args(args_list)


def _run_unit_tests(
    tests_dir: Path,
    progress: LogProgressReporter,
    executor: TaskExecutor = SEQUENTIAL,
) -> None:
    summary = RunUnitTestsTask(
        tests_dir=tests_dir,
        skip_basics=False,
        progress=progress,
        executor=executor,
    ).run()
    if not summary.ok:
        failures = (
            summary.failure_count
            + summary.error_count
            + summary.unexpected_success_count
        )
        log.error("Unit tests failed (%d errors/failures)", failures)
        sys.exit(1)


def _run_shacl_validation(
    input_layout: InputLayout,
    releases_layout: InputLayout | OutputLayout,
    version_registry: Version,
    target_version: VersionItem,
    examples: SchemaExamples | None,
    executor: TaskExecutor = SEQUENTIAL,
) -> None:
    loaded = (
        examples
        if examples is not None
        else SchemaExamples.from_layout(input_layout)
    )
    validate_examples_shacl.validate_examples(
        examples=[ex for ex in loaded.allExamples() if ex.hasJsonld()],
        invalid_only=True,
        source_output=False,
        releases=Releases(releases_layout, version_registry),
        version=target_version,
        executor=executor,
    )


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger().setLevel(logging.INFO)
    pretty_logger.MakeRootLogPretty()
    opts = _parse_args(argv)
    checkDataDirectories()

    input_layout = InputLayout(constants.PROJECT_ROOT)
    version_registry = Version(
        input_layout.file(Domain.ROOT, constants.VERSIONS_FILE)
    )
    target = version_registry.resolve(opts.version)
    tests_dir = constants.PROJECT_ROOT / "software/tests"
    progress = LogProgressReporter(logger=log, log_steps=False)
    cpu_executor = TaskExecutor()

    full_site = bool(opts.autobuild or opts.buildsite)
    term_ids = ("ALL",) if full_site else tuple(opts.terms)
    page_names = ("ALL",) if full_site else tuple(opts.docspages)
    want_files = bool(full_site or opts.files)
    build_opts = tuple(opts.buildoption)

    log.info(
        "Version: %s Released: %s",
        target.number(),
        target.date() or "unreleased",
    )

    if opts.runtests or opts.autobuild:
        _run_unit_tests(tests_dir, progress, cpu_executor)

    shacl_ran = False
    if opts.release:
        log.info("=== STAGE 1: BUILDING RELEASE VERSION ===")
        releases_out = OutputLayout(input_layout.dir(Domain.DATA))
        ExportReleaseFilesTask(
            input_layout=input_layout,
            output_layout=releases_out,
            version=target,
            progress=progress,
            executor=cpu_executor,
        ).run()

        _run_shacl_validation(
            input_layout=input_layout,
            releases_layout=releases_out,
            version_registry=version_registry,
            target_version=target,
            examples=None,
            executor=cpu_executor,
        )
        shacl_ran = True
        log.info("=== STAGE 1: RELEASE BUILD COMPLETED SUCCESSFULLY ===")

    bundle: SiteBundle | None = None
    build_site_requested = bool(
        full_site or opts.static or opts.files or opts.docspages or opts.terms
    )
    if build_site_requested:
        log.info("=== STAGE 2: BUILDING SITE ===")
        site_dir = (
            Path(opts.output)
            if opts.output
            else constants.PROJECT_ROOT / "software/site"
        )
        site_output = OutputLayout(site_dir)
        log.info('Building site in "%s" directory', site_dir)

        if term_ids or page_names or want_files:
            bundle = SiteBundle.from_release(
                input_layout=input_layout,
                releases_layout=input_layout,
                target_version=target,
                progress=progress,
            )

        PrepareSiteStaticTask(
            input_layout=input_layout,
            output_layout=site_output,
            target_version=target,
            current_version=version_registry.current(),
            clear_first=bool(opts.clearfirst or opts.autobuild),
            progress=progress,
        ).run()

        if bundle is not None:
            RenderTermPagesTask(
                bundle=bundle,
                output_layout=site_output,
                build_opts=build_opts,
                term_ids=term_ids,
                progress=progress,
                executor=cpu_executor,
            ).run()
            RenderDocsPagesTask(
                bundle=bundle,
                output_layout=site_output,
                build_opts=build_opts,
                page_names=page_names,
                progress=progress,
            ).run()
            if want_files:
                ExportSiteMetadataTask(
                    bundle=bundle,
                    output_layout=site_output,
                    progress=progress,
                ).run()

        log.info("=== STAGE 2: SITE BUILD COMPLETED SUCCESSFULLY ===")

    if opts.shacltests and not shacl_ran:
        _run_shacl_validation(
            input_layout=input_layout,
            releases_layout=input_layout,
            version_registry=version_registry,
            target_version=target,
            examples=bundle.examples if bundle is not None else None,
            executor=cpu_executor,
        )


if __name__ == "__main__":
    main()
