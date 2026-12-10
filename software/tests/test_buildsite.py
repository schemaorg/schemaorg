from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from schemaorg.layout import InputLayout, OutputLayout
from schemaorg.tasks.run_unit_tests import TestSuiteSummary
import scripts.buildsite as buildsite


def _ok_summary() -> TestSuiteSummary:
    return TestSuiteSummary(
        total_run=1,
        failure_count=0,
        error_count=0,
        skipped_count=0,
        expected_failure_count=0,
        unexpected_success_count=0,
        failures=(),
        errors=(),
    )


class TestBuildsiteCli(unittest.TestCase):
    @contextmanager
    def _patched(
        self,
        *,
        test_summary: TestSuiteSummary | None = None,
    ) -> Iterator[dict[str, MagicMock]]:
        mocks: dict[str, MagicMock] = {
            "unit_tests": MagicMock(),
            "export_release": MagicMock(),
            "shacl": MagicMock(),
            "static": MagicMock(),
            "bundle": MagicMock(),
            "terms": MagicMock(),
            "docs": MagicMock(),
            "metadata": MagicMock(),
        }
        mocks["unit_tests"].return_value.run.return_value = (
            test_summary or _ok_summary()
        )
        mocks["bundle"].return_value.examples = MagicMock()
        with (
            patch.object(buildsite.pretty_logger, "MakeRootLogPretty"),
            patch.object(buildsite, "checkDataDirectories"),
            patch.object(buildsite, "RunUnitTestsTask", mocks["unit_tests"]),
            patch.object(
                buildsite, "ExportReleaseFilesTask", mocks["export_release"]
            ),
            patch.object(buildsite, "_run_shacl_validation", mocks["shacl"]),
            patch.object(buildsite, "PrepareSiteStaticTask", mocks["static"]),
            patch.object(
                buildsite.SiteBundle, "from_release", mocks["bundle"]
            ),
            patch.object(buildsite, "RenderTermPagesTask", mocks["terms"]),
            patch.object(buildsite, "RenderDocsPagesTask", mocks["docs"]),
            patch.object(
                buildsite, "ExportSiteMetadataTask", mocks["metadata"]
            ),
        ):
            yield mocks

    def _run_patched(
        self,
        argv: list[str],
        *,
        test_summary: TestSuiteSummary | None = None,
    ) -> dict[str, MagicMock]:
        with self._patched(test_summary=test_summary) as mocks:
            buildsite.main(argv)
        return mocks

    def test_buildsite_flag_renders_all_terms_docs_and_metadata(self) -> None:
        m = self._run_patched(["--buildsite"])
        m["static"].assert_called_once()
        m["bundle"].assert_called_once()
        self.assertEqual(m["terms"].call_args.kwargs["term_ids"], ("ALL",))
        self.assertEqual(m["docs"].call_args.kwargs["page_names"], ("ALL",))
        m["metadata"].assert_called_once()
        m["export_release"].assert_not_called()

    def test_shacltests_and_release_do_not_override_partial_term_scope(
        self,
    ) -> None:
        m = self._run_patched(["--release", "-t", "Person", "--shacltests"])
        m["export_release"].assert_called_once()
        m["shacl"].assert_called_once()
        self.assertEqual(m["terms"].call_args.kwargs["term_ids"], ("Person",))
        self.assertEqual(m["docs"].call_args.kwargs["page_names"], ())
        m["metadata"].assert_not_called()

    def test_shacltests_without_release_runs_after_stage2(self) -> None:
        m = self._run_patched(["-t", "Person", "--shacltests"])
        m["export_release"].assert_not_called()
        m["shacl"].assert_called_once()
        self.assertIs(
            m["shacl"].call_args.kwargs["examples"],
            m["bundle"].return_value.examples,
        )

    def test_static_only_skips_site_bundle_loading(self) -> None:
        m = self._run_patched(["-s"])
        m["static"].assert_called_once()
        m["bundle"].assert_not_called()
        m["terms"].assert_not_called()
        m["docs"].assert_not_called()
        m["metadata"].assert_not_called()

    def test_failing_unit_tests_abort_before_clearing_site(self) -> None:
        failing = TestSuiteSummary(
            total_run=1,
            failure_count=1,
            error_count=0,
            skipped_count=0,
            expected_failure_count=0,
            unexpected_success_count=0,
            failures=(("t", "tb"),),
            errors=(),
        )
        with self._patched(test_summary=failing) as m:
            with self.assertRaises(SystemExit) as cm:
                buildsite.main(["-a"])
        self.assertEqual(cm.exception.code, 1)
        m["static"].assert_not_called()

    def test_missing_release_aborts_before_clearing_site(self) -> None:
        with self._patched() as m:
            m["bundle"].side_effect = FileNotFoundError("missing release")
            with self.assertRaises(FileNotFoundError):
                buildsite.main(["--buildsite", "-c"])
        m["static"].assert_not_called()

    def test_run_shacl_validation_exits_config_when_shapes_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            versions_path = root / "versions.json"
            versions_path.write_text(
                json.dumps(
                    {"schemaversion": "1.0", "releaseLog": {"1.0": "2026-01-01"}}
                ),
                encoding="utf-8",
            )
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "examples.txt").write_text(
                'TYPES: #eg-1 Thing\nJSON:\n{"@type": "Thing"}\n',
                encoding="utf-8",
            )
            input_layout = InputLayout(root)
            version_registry = input_layout.version()
            with (
                self.assertLogs(
                    buildsite.validate_examples_shacl.log, level="ERROR"
                ) as logs,
                self.assertRaises(SystemExit) as cm,
            ):
                buildsite._run_shacl_validation(
                    input_layout=input_layout,
                    releases_layout=OutputLayout(root / "out"),
                    version_registry=version_registry,
                    target_version=version_registry.next(),
                    examples=None,
                )
            self.assertEqual(cm.exception.code, os.EX_CONFIG)
            self.assertIn("SHACL files not found", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
