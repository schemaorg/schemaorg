from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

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
    def _run_patched(
        self,
        argv: list[str],
        *,
        test_summary: TestSuiteSummary | None = None,
    ) -> dict[str, MagicMock]:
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
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as cm:
                self._run_patched(["-a", "-o", tmp], test_summary=failing)
            self.assertEqual(cm.exception.code, 1)
            self.assertTrue(Path(tmp).is_dir())


if __name__ == "__main__":
    unittest.main()
