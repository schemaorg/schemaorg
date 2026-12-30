from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from rich.console import Console

from schemaorg import constants
from schemaorg.executor import SEQUENTIAL
from schemaorg.layout import InputLayout
from schemaorg.progress import NullProgressReporter, RichProgressReporter
from schemaorg.testing import (
    MINI_EXAMPLE as _MINI_EXAMPLE,
    MINI_TTL as _MINI_TTL,
    create_mini_repo as _create_mini_repo,
)
import scripts.build as build_cli


class TestBuildCliParsing(unittest.TestCase):
    def test_defaults_enable_all_four_stages(self) -> None:
        opts = build_cli.parse_args([])
        self.assertTrue(opts.schema)
        self.assertTrue(opts.site)
        self.assertTrue(opts.tests)
        self.assertTrue(opts.validate)
        self.assertIsNone(opts.output_dir)
        self.assertEqual(opts.version, "next")
        self.assertTrue(opts.clean)
        self.assertEqual(opts.terms, ())
        self.assertEqual(opts.pages, ())
        self.assertIsNone(opts.jobs)

    def test_boolean_toggles_and_custom_flags(self) -> None:
        opts = build_cli.parse_args([
            "--no-schema",
            "--no-site",
            "--no-tests",
            "--no-validate",
            "-o",
            "/tmp/custom-sdo",
            "--version",
            "30.1",
            "--no-clean",
            "--terms",
            "Person",
            "Event",
            "--pages",
            "Home",
            "-j",
            "2",
        ])
        self.assertFalse(opts.schema)
        self.assertFalse(opts.site)
        self.assertFalse(opts.tests)
        self.assertFalse(opts.validate)
        self.assertEqual(opts.output_dir, Path("/tmp/custom-sdo"))
        self.assertEqual(opts.version, "30.1")
        self.assertFalse(opts.clean)
        self.assertEqual(opts.terms, ("Person", "Event"))
        self.assertEqual(opts.pages, ("Home",))
        self.assertEqual(opts.jobs, 2)

    def test_rejects_empty_output_dir(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_cli.parse_args(["-o", ""])
            with self.assertRaises(SystemExit):
                build_cli.parse_args(["-o", "   "])

    def test_prepopulated_alias_entry_points_forward_and_allow_overrides(
        self,
    ) -> None:
        cases = (
            (build_cli.main_schema, "build_schema", (True, False, False, False)),
            (build_cli.main_site, "build_site", (False, True, False, False)),
            (build_cli.main_tests, "run_tests", (False, False, True, False)),
            (
                build_cli.main_validate,
                "validate_examples",
                (False, False, False, True),
            ),
        )
        for entry, expected_prog, expected_stages in cases:
            with patch.object(build_cli, "main") as mock_main:
                entry(["--version", "30.1"])
            kwargs = mock_main.call_args.kwargs
            self.assertEqual(kwargs["prog"], expected_prog)
            opts = build_cli.parse_args(
                mock_main.call_args.args[0],
                prog=expected_prog,
                default_schema=kwargs["default_schema"],
                default_site=kwargs["default_site"],
                default_tests=kwargs["default_tests"],
                default_validate=kwargs["default_validate"],
            )
            self.assertEqual(
                (opts.schema, opts.site, opts.tests, opts.validate),
                expected_stages,
            )
            self.assertEqual(opts.version, "30.1")

        # --help reflects each alias's actual stage defaults.
        help_buf = io.StringIO()
        with (
            contextlib.redirect_stdout(help_buf),
            self.assertRaises(SystemExit),
        ):
            build_cli.main_schema(["--help"])
        self.assertIn("Build static site pages and metadata (default: False).", help_buf.getvalue())
        self.assertIn("Run the unit test suite (default: False).", help_buf.getvalue())

        # Explicit user flags override alias defaults.
        with patch.object(build_cli, "main") as mock_main:
            build_cli.main_schema(["--validate"])
        kwargs = mock_main.call_args.kwargs
        opts = build_cli.parse_args(
            mock_main.call_args.args[0],
            default_schema=kwargs["default_schema"],
            default_site=kwargs["default_site"],
            default_tests=kwargs["default_tests"],
            default_validate=kwargs["default_validate"],
        )
        self.assertTrue(opts.schema)
        self.assertTrue(opts.validate)
        self.assertFalse(opts.site)
        self.assertFalse(opts.tests)

    def test_deprecated_script_shims_print_guidance_and_delegate(self) -> None:
        from scripts import (
            buildfiles,
            buildsite,
            runtests,
            schemaversion,
            validate_examples_shacl,
        )

        cases = (
            (buildfiles, build_cli, "main_schema", "build --no-site --no-tests --no-validate", ["--help"]),
            (buildsite, build_cli, "main_site", "build --no-schema --no-tests --no-validate", ["--no-clean", "--help"]),
            (runtests, build_cli, "main_tests", "build --no-schema --no-site --no-validate", ["--help"]),
            (validate_examples_shacl, build_cli, "main_validate", "build --no-schema --no-site --no-tests", ["--help"]),
        )
        for shim, target_mod, target_attr, expected_hint, expected_args in cases:
            buf = io.StringIO()
            with (
                self.subTest(shim=shim.__name__),
                contextlib.redirect_stderr(buf),
                patch.object(target_mod, target_attr) as mock_target,
            ):
                shim.main(["--help"])
            self.assertIn("deprecated", buf.getvalue())
            self.assertIn(expected_hint, buf.getvalue())
            mock_target.assert_called_once_with(expected_args)

        # allow_abbrev=False prevents legacy --output from silently matching --output-dir.
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as abbr_cm,
        ):
            build_cli.parse_args(["--output", "/tmp/work"])
        self.assertEqual(abbr_cm.exception.code, 2)

        # schemaversion.py prints the current version without launching release; flags fail cleanly.
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(out_buf),
            contextlib.redirect_stderr(err_buf),
        ):
            schemaversion.main([])
        self.assertIn("deprecated", err_buf.getvalue())
        self.assertRegex(out_buf.getvalue().strip(), r"^\d+\.\d+$")

        err_buf2 = io.StringIO()
        with (
            contextlib.redirect_stderr(err_buf2),
            self.assertRaises(SystemExit) as cm,
        ):
            schemaversion.main(["--add", "99.0"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("use `release`", err_buf2.getvalue())


class TestBuildCliExecution(unittest.TestCase):
    def tearDown(self) -> None:
        for name in [m for m in sys.modules if m.startswith("test_mini_")]:
            sys.modules.pop(name, None)

    def test_custom_output_dir_redirects_schema_and_site_without_self_wipe(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out_dir = Path(tmp) / "custom_out"
            default_site, tests_dir = _create_mini_repo(root)

            out_dir.mkdir()
            (out_dir / ".gitkeep").write_text("", encoding="utf-8")
            stale = out_dir / "stale.txt"
            stale.write_text("old", encoding="utf-8")

            opts = build_cli.parse_args(["-o", str(out_dir)])
            seq = SEQUENTIAL
            rc = build_cli.run_build(
                options=opts,
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=seq,
            )

            self.assertEqual(rc, 0)
            self.assertFalse(stale.exists())
            self.assertTrue((out_dir / ".gitkeep").is_file())
            # Schema artifacts landed in custom_out/releases/next/ and survived Stage 4.
            self.assertTrue(
                (out_dir / "releases/next/schemaorg-all-https.ttl").is_file()
            )
            self.assertTrue(
                (out_dir / "releases/next/schemaorgcontext.jsonld").is_file()
            )
            # Site artifacts landed in custom_out/ using fresh context/OWL.
            self.assertTrue((out_dir / "docs/home.html").is_file())
            self.assertTrue((out_dir / "docs/jsonldcontext.jsonld").is_file())
            self.assertTrue((out_dir / "terms/types/T/Thing.html").is_file())
            # Source repo data/releases and software/site stayed untouched.
            self.assertFalse((root / "data/releases").exists())
            self.assertFalse(default_site.exists())

    def test_default_layout_writes_data_releases_and_software_site(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)

            opts = build_cli.parse_args(["--no-tests"])
            seq = SEQUENTIAL
            rc = build_cli.run_build(
                options=opts,
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=seq,
            )

            self.assertEqual(rc, 0)
            self.assertTrue(
                (root / "data/releases/next/schemaorg-all-https.ttl").is_file()
            )
            self.assertTrue((default_site / "docs/home.html").is_file())
            self.assertTrue(
                (default_site / "terms/types/T/Thing.html").is_file()
            )

    def test_partial_terms_preserves_existing_site_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)
            seq = SEQUENTIAL

            # Build schema once into data/releases/next/.
            rc0 = build_cli.run_build(
                options=build_cli.parse_args(
                    ["--no-site", "--no-tests", "--no-validate"]
                ),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=seq,
            )
            self.assertEqual(rc0, 0)

            default_site.mkdir(parents=True)
            keep_file = default_site / "existing.html"
            keep_file.write_text("keep", encoding="utf-8")

            rc = build_cli.run_build(
                options=build_cli.parse_args([
                    "--no-schema",
                    "--no-tests",
                    "--no-validate",
                    "--terms",
                    "Thing",
                ]),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=seq,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(keep_file.is_file())
            self.assertTrue(
                (default_site / "terms/types/T/Thing.html").is_file()
            )
            self.assertFalse((default_site / "docs/home.html").exists())

    def test_output_dir_containing_repo_refuses_to_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)

            with self.assertRaisesRegex(ValueError, "contains input root"):
                build_cli.run_build(
                    options=build_cli.parse_args(
                        ["-o", str(root), "--no-tests", "--no-validate"]
                    ),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertTrue((root / "versions.json").is_file())

    def test_failing_unit_tests_stops_build_early(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root, test_passes=False)
            default_site.mkdir(parents=True)
            keep_file = default_site / "existing.html"
            keep_file.write_text("keep", encoding="utf-8")

            with self.assertLogs("scripts.build", level="ERROR"):
                rc = build_cli.run_build(
                    options=build_cli.parse_args(
                        ["--no-schema", "--no-validate"]
                    ),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertEqual(rc, 1)
            self.assertTrue(keep_file.is_file())
            self.assertFalse((default_site / "docs/home.html").exists())

    def test_missing_shacl_files_returns_ex_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)
            seq = SEQUENTIAL

            with self.assertLogs("scripts.build", level="ERROR"):
                rc = build_cli.run_build(
                    options=build_cli.parse_args(
                        ["--no-schema", "--no-site", "--no-tests"]
                    ),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=seq,
                )
            self.assertEqual(rc, os.EX_CONFIG)

    def test_refuses_overwriting_existing_declared_release_in_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)
            rel_30_1 = root / "data/releases/30.1"
            rel_30_1.mkdir(parents=True)
            (rel_30_1 / "schemaorg-all-https.ttl").write_text(
                _MINI_TTL, encoding="utf-8"
            )
            (rel_30_1 / "schemaorgcontext.jsonld").write_text(
                '{"@context":{}}', encoding="utf-8"
            )
            (rel_30_1 / "schemaorg-all-examples.txt").write_text(
                _MINI_EXAMPLE, encoding="utf-8"
            )
            (rel_30_1 / "schemaorg.owl").write_text("<owl/>", encoding="utf-8")
            schema_all = rel_30_1 / "schema-all.html"
            schema_all.write_text("<html>historical</html>", encoding="utf-8")

            for argv in (
                ["--version", "30.1", "--no-tests", "--no-validate"],
                [
                    "-o",
                    str(root / "data"),
                    "--version",
                    "30.1",
                    "--no-site",
                    "--no-tests",
                    "--no-validate",
                ],
            ):
                with self.subTest(argv=argv):
                    with self.assertRaisesRegex(ValueError, "published release"):
                        build_cli.run_build(
                            options=build_cli.parse_args(argv),
                            input_layout=InputLayout(root),
                            default_site_dir=default_site,
                            tests_dir=tests_dir,
                            progress=NullProgressReporter(),
                            cpu_executor=SEQUENTIAL,
                        )
                    self.assertTrue(schema_all.is_file())

            # --no-schema renders the published release cleanly without touching it.
            rc = build_cli.run_build(
                options=build_cli.parse_args([
                    "--version", "30.1", "--no-schema", "--no-tests",
                    "--no-validate",
                ]),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=SEQUENTIAL,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(schema_all.is_file())
            self.assertTrue((default_site / "docs/home.html").is_file())

    def test_two_step_output_dir_reads_staged_releases_and_preserves_site_on_no_site(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out_dir = Path(tmp) / "custom_out"
            default_site, tests_dir = _create_mini_repo(root)

            # Seed prior site file to confirm --no-site never wipes it.
            (out_dir / "docs").mkdir(parents=True)
            prior_doc = out_dir / "docs/prior.html"
            prior_doc.write_text("prior", encoding="utf-8")

            # Step 1: export schema into -o with --no-site.
            rc1 = build_cli.run_build(
                options=build_cli.parse_args([
                    "-o", str(out_dir), "--no-site", "--no-tests",
                    "--no-validate",
                ]),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=SEQUENTIAL,
            )
            self.assertEqual(rc1, 0)
            self.assertTrue(prior_doc.is_file())
            self.assertTrue((out_dir / "releases/next/schemaorg-shapes.shacl").is_file())

            # Step 2: --no-schema reads -o/releases/next/ and keeps releases/ on Stage 4 clean.
            rc2 = build_cli.run_build(
                options=build_cli.parse_args([
                    "-o", str(out_dir), "--no-schema", "--no-tests",
                ]),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=SEQUENTIAL,
            )
            self.assertEqual(rc2, 0)
            self.assertFalse(prior_doc.exists())
            self.assertTrue((out_dir / "releases/next/schemaorg-shapes.shacl").is_file())
            self.assertTrue((out_dir / "docs/home.html").is_file())
            self.assertFalse((root / "data/releases").exists())

    def test_output_dir_guards_no_schema_fallback_and_tests_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)

            # Repo subdir like -o data is rejected before Stage 1 writes anything.
            with self.assertRaisesRegex(ValueError, "inside input root"):
                build_cli.run_build(
                    options=build_cli.parse_args(
                        ["-o", str(root / "data"), "--no-tests", "--no-validate"]
                    ),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertFalse((root / "data/releases").exists())

            # Symlink -o is rejected before OutputLayout resolves or creates target.
            broken_link = Path(tmp) / "broken_out"
            broken_link.symlink_to(Path(tmp) / "missing_target")
            with self.assertRaisesRegex(ValueError, "symlink"):
                build_cli.run_build(
                    options=build_cli.parse_args(
                        ["-o", str(broken_link), "--no-tests", "--no-validate"]
                    ),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertFalse((Path(tmp) / "missing_target").exists())

            # Failing tests with -o leave prior site files intact (no pre-clean) and warn.
            fail_root = Path(tmp) / "fail_repo"
            fail_site, fail_tests = _create_mini_repo(fail_root, test_passes=False)
            out_dir = Path(tmp) / "fail_out"
            out_dir.mkdir()
            keep_site = out_dir / "existing.html"
            keep_site.write_text("keep", encoding="utf-8")
            with self.assertLogs("scripts.build", level="WARNING") as logs:
                rc = build_cli.run_build(
                    options=build_cli.parse_args(
                        ["-o", str(out_dir), "--no-validate"]
                    ),
                    input_layout=InputLayout(fail_root),
                    default_site_dir=fail_site,
                    tests_dir=fail_tests,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertEqual(rc, 1)
            self.assertTrue(keep_site.is_file())
            self.assertIn("ignoring -o/--version", "\n".join(logs.output))

            # Fresh -o with --no-schema falls back to checked-in data/releases/next/.
            build_cli.run_build(
                options=build_cli.parse_args(
                    ["--no-site", "--no-tests", "--no-validate"]
                ),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=SEQUENTIAL,
            )
            fresh_out = Path(tmp) / "fresh_out"
            rc_fb = build_cli.run_build(
                options=build_cli.parse_args(
                    ["-o", str(fresh_out), "--no-schema", "--no-tests"]
                ),
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=NullProgressReporter(),
                cpu_executor=SEQUENTIAL,
            )
            self.assertEqual(rc_fb, 0)
            self.assertTrue((fresh_out / "docs/home.html").is_file())
            self.assertFalse((fresh_out / "releases").exists())

            # Validation-only with -o pointing at an empty dir fails with EX_CONFIG (no silent fallback).
            empty_out = Path(tmp) / "empty_validate_out"
            with self.assertLogs("scripts.build", level="ERROR"):
                rc_val = build_cli.run_build(
                    options=build_cli.parse_args([
                        "-o", str(empty_out),
                        "--no-schema", "--no-site", "--no-tests",
                    ]),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertEqual(rc_val, os.EX_CONFIG)

            # Missing required metadata release files fail before clearing site_dir.
            partial_out = Path(tmp) / "partial_rel_out"
            partial_rel = partial_out / "releases" / "next"
            partial_rel.mkdir(parents=True)
            (partial_rel / "schemaorg-all-https.ttl").write_text(
                _MINI_TTL, encoding="utf-8"
            )
            preserved = partial_out / "existing.html"
            preserved.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(
                FileNotFoundError, "schemaorgcontext.jsonld"
            ):
                build_cli.run_build(
                    options=build_cli.parse_args([
                        "-o", str(partial_out),
                        "--no-schema", "--no-tests", "--no-validate",
                    ]),
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            self.assertTrue(preserved.is_file())

    def test_rich_progress_renders_stacked_stages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out_dir = Path(tmp) / "out"
            default_site, tests_dir = _create_mini_repo(root)
            schema_dir = tests_dir / "schema"
            schema_dir.mkdir()
            for existing in list(tests_dir.glob("test_*.py")):
                existing.rename(schema_dir / existing.name)
            infra_dir = tests_dir / "infra"
            infra_dir.mkdir()
            infra_mod = f"test_mini_infra_{abs(hash(root))}"
            (infra_dir / f"{infra_mod}.py").write_text(
                "import unittest\n"
                "class MiniInfraTest(unittest.TestCase):\n"
                "    def test_infra_ok(self):\n        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            console = Console(file=buf, force_terminal=False, width=110)

            opts = build_cli.parse_args(["-o", str(out_dir)])
            rc = build_cli.run_build(
                options=opts,
                input_layout=InputLayout(root),
                default_site_dir=default_site,
                tests_dir=tests_dir,
                progress=RichProgressReporter(console=console),
                cpu_executor=SEQUENTIAL,
            )

            self.assertEqual(rc, 0)
            rendered = buf.getvalue()
            self.assertIn(f"Building {constants.SITENAME} (next)", rendered)
            self.assertIn("4/4", rendered)
            self.assertIn("Exporting release files (next)", rendered)
            self.assertIn("Running schema tests", rendered)
            self.assertIn("Running infra tests", rendered)
            self.assertIn("Validating 1 JSON-LD examples", rendered)
            self.assertIn("Loading site bundle (next)", rendered)
            self.assertIn("Preparing static site files", rendered)
            self.assertIn("Rendering term pages", rendered)

    def test_run_build_uses_options_jobs_and_rejects_both(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            default_site, tests_dir = _create_mini_repo(root)
            opts = build_cli.parse_args(
                ["--no-schema", "--no-site", "--no-tests", "--no-validate", "-j", "3"]
            )
            with self.assertRaisesRegex(ValueError, "not both"):
                build_cli.run_build(
                    options=opts,
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                    cpu_executor=SEQUENTIAL,
                )
            with patch.object(build_cli, "TaskExecutor", wraps=build_cli.TaskExecutor) as mock_exec:
                rc = build_cli.run_build(
                    options=opts,
                    input_layout=InputLayout(root),
                    default_site_dir=default_site,
                    tests_dir=tests_dir,
                    progress=NullProgressReporter(),
                )
            self.assertEqual(rc, 0)
            mock_exec.assert_called_once_with(3)


if __name__ == "__main__":
    unittest.main()
