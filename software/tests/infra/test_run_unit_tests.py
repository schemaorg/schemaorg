from __future__ import annotations

import contextlib
import io
import logging
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from schemaorg.executor import TaskExecutor
from schemaorg.progress import LogProgressReporter, NullProgressReporter
from schemaorg.tasks.run_unit_tests import (
    RunUnitTestsTask,
    _CollectingTestResult,
    _build_shards,
)


class TestRunUnitTestsTask(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.tests_dir = Path(temp_dir.name)
        self.addCleanup(
            lambda: [
                sys.modules.pop(m, None)
                for m in (
                    "test_sample_ok",
                    "test_sample_graphs",
                    "test_sample_schema",
                    "test_sample_infra",
                )
            ]
        )

        (self.tests_dir / "test_sample_ok.py").write_text(
            textwrap.dedent("""\
                import logging
                import unittest
                class SampleOkTests(unittest.TestCase):
                    def test_pass(self) -> None:
                        logging.getLogger("sample.pass").info("quiet-pass-info")
                        logging.getLogger("sample.pass").warning("visible-pass-warn")
                        self.assertEqual(1 + 1, 2)
                    def test_fail(self) -> None:
                        logging.getLogger("sample.fail").info("fail-info-detail")
                        logging.getLogger("sample.fail").warning("fail-warn-detail")
                        self.assertEqual(1, 2)
                    def test_error(self) -> None:
                        logging.getLogger("sample.err").info("error-info-detail")
                        raise RuntimeError("boom")
                    def test_subtest_fail(self) -> None:
                        with self.subTest(case="bad-case"):
                            logging.getLogger("sample.sub").info("subtest-info-detail")
                            self.assertEqual("a", "b")
                        with self.subTest(case="err-case"):
                            raise ValueError("subtest exploded")
                    @unittest.expectedFailure
                    def test_unexpected_pass(self) -> None:
                        self.assertEqual(1, 1)
            """),
            encoding="utf-8",
        )
        (self.tests_dir / "test_sample_graphs.py").write_text(
            textwrap.dedent("""\
                import unittest
                class SampleGraphsTests(unittest.TestCase):
                    def test_graph_check(self) -> None:
                        self.assertTrue(True)
            """),
            encoding="utf-8",
        )

    def test_runs_all_tests_and_logs_failures_errors_and_subtests(self) -> None:
        logger = logging.getLogger("test.run_unit_tests")
        reporter = LogProgressReporter(logger=logger, log_steps=True)
        with self.assertLogs(None, level=logging.INFO) as captured:
            summary = RunUnitTestsTask(
                tests_dir=self.tests_dir,
                progress=reporter,
            ).run()

        joined = "\n".join(captured.output)
        self.assertEqual(summary.total_run, 6)
        self.assertEqual(summary.failure_count, 2)
        self.assertEqual(summary.error_count, 2)
        self.assertEqual(summary.unexpected_success_count, 1)
        self.assertFalse(summary.ok)
        self.assertIn("(6/6 tests)", joined)
        self.assertIn("ERROR in", joined)
        self.assertIn("boom", joined)
        self.assertIn("case='bad-case'", joined)
        self.assertIn("subtest exploded", joined)
        self.assertIn("UNEXPECTED SUCCESS in", joined)
        self.assertNotIn("quiet-pass-info", joined)
        self.assertIn(
            "[test_sample_ok.SampleOkTests.test_pass] visible-pass-warn",
            joined,
        )
        self.assertIn("fail-info-detail", summary.failures[0][1])
        self.assertIn("fail-warn-detail", summary.failures[0][1])
        self.assertIn("subtest-info-detail", summary.failures[1][1])
        self.assertIn("error-info-detail", summary.errors[0][1])
        self.assertNotIn("subtest-info-detail", summary.errors[1][1])

    def test_forwards_passing_warnings_to_last_resort_when_root_has_no_handlers(
        self,
    ) -> None:
        root = logging.getLogger()
        saved_handlers = list(root.handlers)
        saved_level = root.level
        self.addCleanup(setattr, root, "handlers", saved_handlers)
        self.addCleanup(root.setLevel, saved_level)
        root.handlers = []
        root.setLevel(logging.WARNING)

        stderr_buf = io.StringIO()
        with contextlib.redirect_stderr(stderr_buf):
            RunUnitTestsTask(
                tests_dir=self.tests_dir,
                progress=NullProgressReporter(),
            ).run()

        err_out = stderr_buf.getvalue()
        self.assertNotIn("quiet-pass-info", err_out)
        self.assertIn(
            "[test_sample_ok.SampleOkTests.test_pass] visible-pass-warn",
            err_out,
        )

    def test_captures_info_under_warning_root_and_isolates_setup_class_errors(
        self,
    ) -> None:
        iso_dir = self.tests_dir / "iso"
        iso_dir.mkdir()
        self.addCleanup(sys.modules.pop, "test_iso_logs", None)
        (iso_dir / "test_iso_logs.py").write_text(
            textwrap.dedent("""\
                import logging
                import unittest
                class APassTests(unittest.TestCase):
                    def test_warn_pass(self) -> None:
                        logging.getLogger("iso.pass").info("pass-info-hidden")
                        logging.getLogger("iso.pass").warning("pass-warn-stale")
                class BFailTests(unittest.TestCase):
                    def test_fail_info(self) -> None:
                        logging.getLogger("iso.fail").info("fail-info-captured")
                        self.fail("expected")
                class CBrokenSetupTests(unittest.TestCase):
                    @classmethod
                    def setUpClass(cls) -> None:
                        raise RuntimeError("setup boom")
                    def test_never(self) -> None:
                        pass
            """),
            encoding="utf-8",
        )
        root = logging.getLogger()
        with self.assertLogs(None, level=logging.WARNING) as captured:
            summary = RunUnitTestsTask(
                tests_dir=iso_dir,
                progress=NullProgressReporter(),
            ).run()
            self.assertEqual(root.level, logging.WARNING)

        joined = "\n".join(captured.output)
        self.assertNotIn("pass-info-hidden", joined)
        self.assertIn("pass-warn-stale", joined)
        self.assertEqual(summary.failure_count, 1)
        self.assertIn("fail-info-captured", summary.failures[0][1])
        self.assertEqual(summary.error_count, 1)
        self.assertNotIn("pass-warn-stale", summary.errors[0][1])
        self.assertNotIn("fail-info-captured", summary.errors[0][1])

    def test_empty_directory_fails_and_restores_sys_path(self) -> None:
        empty_dir = self.tests_dir / "empty"
        empty_dir.mkdir()
        path_before = list(sys.path)
        logger = logging.getLogger("test.run_unit_tests.empty")
        with self.assertLogs(logger, level=logging.ERROR) as captured:
            summary = RunUnitTestsTask(
                tests_dir=empty_dir,
                progress=LogProgressReporter(logger=logger, log_steps=False),
            ).run()
        self.assertEqual((summary.total_run, summary.ok), (0, False))
        self.assertIn("No unit tests", "\n".join(captured.output))
        self.assertEqual(sys.path, path_before)

    def test_build_shards_respects_effective_workers_and_class_fixtures(
        self,
    ) -> None:
        class _FixtureCase(unittest.TestCase):
            @classmethod
            def setUpClass(cls) -> None:
                pass

            def test_1(self) -> None:
                pass

            def test_2(self) -> None:
                pass

            def test_3(self) -> None:
                pass

            def test_4(self) -> None:
                pass

            def test_5(self) -> None:
                pass

            def test_6(self) -> None:
                pass

            def test_7(self) -> None:
                pass

        class _PlainCase(unittest.TestCase):
            def test_1(self) -> None:
                pass

            def test_2(self) -> None:
                pass

            def test_3(self) -> None:
                pass

            def test_4(self) -> None:
                pass

            def test_5(self) -> None:
                pass

            def test_6(self) -> None:
                pass

            def test_7(self) -> None:
                pass

        loader = unittest.TestLoader()
        suite = unittest.TestSuite([
            loader.loadTestsFromTestCase(_FixtureCase),
            loader.loadTestsFromTestCase(_PlainCase),
        ])

        # Fallback (effective_workers == 1) keeps the whole suite in one shard.
        ex = TaskExecutor(4)
        with patch.object(TaskExecutor, "_can_fork", return_value=False):
            single = _build_shards(suite, ex)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].countTestCases(), 14)

        # Parallel mode keeps setUpClass classes intact and shards plain ones.
        with patch.object(TaskExecutor, "_can_fork", return_value=True):
            parallel = _build_shards(suite, ex)
        sizes = sorted(s.countTestCases() for s in parallel)
        self.assertEqual(sizes, [3, 4, 7])

    def test_discovers_dynamic_subdir_groups_and_base_without_double_discovery(
        self,
    ) -> None:
        split_root = self.tests_dir / "split"
        schema_dir = split_root / "schema"
        infra_dir = split_root / "infra"
        docs_dir = split_root / "docs"
        helpers_dir = split_root / "helpers"
        schema_dir.mkdir(parents=True)
        infra_dir.mkdir(parents=True)
        docs_dir.mkdir(parents=True)
        helpers_dir.mkdir(parents=True)
        (split_root / "__pycache__").mkdir()
        (split_root / "__pycache__/test_ignored.py").write_text("", encoding="utf-8")
        (helpers_dir / "utils.py").write_text("X = 1\n", encoding="utf-8")
        (split_root / "test_sample_base.py").write_text(
            textwrap.dedent("""\
                import unittest
                class SampleBaseTests(unittest.TestCase):
                    def test_base_ok(self) -> None:
                        self.assertTrue(True)
            """),
            encoding="utf-8",
        )
        (schema_dir / "test_sample_schema.py").write_text(
            textwrap.dedent("""\
                import unittest
                class SampleSchemaTests(unittest.TestCase):
                    def test_schema_ok(self) -> None:
                        self.assertTrue(True)
                    def test_schema_fail(self) -> None:
                        self.assertEqual(1, 2)
            """),
            encoding="utf-8",
        )
        # Even with __init__.py inside infra/, base discovery must never descend into it.
        (infra_dir / "__init__.py").write_text("", encoding="utf-8")
        (infra_dir / "test_sample_infra.py").write_text(
            textwrap.dedent("""\
                import unittest
                class SampleInfraTests(unittest.TestCase):
                    def test_infra_ok(self) -> None:
                        self.assertTrue(True)
            """),
            encoding="utf-8",
        )
        (docs_dir / "test_sample_docs.py").write_text(
            textwrap.dedent("""\
                import unittest
                class SampleDocsTests(unittest.TestCase):
                    def test_docs_ok(self) -> None:
                        self.assertTrue(True)
            """),
            encoding="utf-8",
        )
        self.addCleanup(sys.modules.pop, "test_sample_base", None)
        self.addCleanup(sys.modules.pop, "test_sample_docs", None)

        logger = logging.getLogger("test.run_split")
        reporter = LogProgressReporter(logger=logger, log_steps=False)
        with self.assertLogs(None, level=logging.INFO) as captured:
            summary = RunUnitTestsTask(
                tests_dir=split_root,
                progress=reporter,
                executor=TaskExecutor(max_workers=2),
            ).run()

        self.assertEqual(summary.total_run, 5)
        self.assertEqual(summary.failure_count, 1)
        self.assertEqual(summary.error_count, 0)
        self.assertFalse(summary.ok)
        joined = "\n".join(captured.output)
        self.assertIn("Running base tests", joined)
        self.assertIn("Running docs tests", joined)
        self.assertIn("Running infra tests", joined)
        self.assertIn("Running schema tests", joined)
        self.assertNotIn("Running helpers tests", joined)

    def test_suite_progress_closes_independently_in_sequential_and_parallel_modes(
        self,
    ) -> None:
        split_root = self.tests_dir / "progress_split"
        (split_root / "infra").mkdir(parents=True)
        (split_root / "schema").mkdir(parents=True)
        (split_root / "infra/test_prog_infra.py").write_text(
            "import unittest\nclass PI(unittest.TestCase):\n    def test_1(self): pass\n",
            encoding="utf-8",
        )
        (split_root / "schema/test_prog_schema.py").write_text(
            "import unittest\nclass PS(unittest.TestCase):\n    def test_1(self): pass\n",
            encoding="utf-8",
        )
        self.addCleanup(sys.modules.pop, "test_prog_infra", None)
        self.addCleanup(sys.modules.pop, "test_prog_schema", None)

        # Sequential mode finishes infra before starting schema (sorted group order).
        seq_log = logging.getLogger("test.progress_seq")
        with self.assertLogs(seq_log, level=logging.INFO) as seq_cap:
            seq_summary = RunUnitTestsTask(
                tests_dir=split_root,
                progress=LogProgressReporter(logger=seq_log, log_steps=False),
                executor=TaskExecutor(max_workers=1),
            ).run()
        self.assertTrue(seq_summary.ok)
        seq_lines = seq_cap.output
        idx_done_infra = next(i for i, l in enumerate(seq_lines) if "Done: Running infra tests" in l)
        idx_start_schema = next(i for i, l in enumerate(seq_lines) if "Start: Running schema tests" in l)
        self.assertLess(idx_done_infra, idx_start_schema)

        # Parallel mode closes infra as soon as its last shard finishes; a later
        # exception in schema marks only schema Failed, leaving infra Done.
        par_log = logging.getLogger("test.progress_par")
        ex = TaskExecutor(max_workers=2)

        def _interrupt_after_first(fn, items):
            yield fn(items[0])  # first group (infra) shard completes
            raise KeyboardInterrupt()

        with (
            patch.object(TaskExecutor, "_can_fork", return_value=True),
            patch.object(ex, "map", side_effect=_interrupt_after_first),
            self.assertLogs(par_log, level=logging.INFO) as par_cap,
            self.assertRaises(KeyboardInterrupt),
        ):
            RunUnitTestsTask(
                tests_dir=split_root,
                progress=LogProgressReporter(logger=par_log, log_steps=False),
                executor=ex,
            ).run()
        par_joined = "\n".join(par_cap.output)
        self.assertIn("Done: Running infra tests", par_joined)
        self.assertNotIn("Failed: Running infra tests", par_joined)
        self.assertIn("Failed: Running schema tests", par_joined)

    def test_skipped_subtest_clears_logs_and_idle_stop_test_is_noop(self) -> None:
        class _SkipSubTest(unittest.TestCase):
            def test_subtests(self) -> None:
                with self.subTest(case="skipped"):
                    logging.getLogger("sub.skip").info("skipped-subtest-log")
                    self.skipTest("not applicable")
                with self.subTest(case="failed"):
                    logging.getLogger("sub.fail").info("failed-subtest-log")
                    self.fail("boom")

        root = logging.getLogger()
        saved_handlers = list(root.handlers)
        saved_level = root.level
        self.addCleanup(setattr, root, "handlers", saved_handlers)
        self.addCleanup(root.setLevel, saved_level)

        result = _CollectingTestResult()
        case = _SkipSubTest("test_subtests")
        sentinel_handler = logging.NullHandler()
        root.handlers = [sentinel_handler]
        root.setLevel(logging.ERROR)

        # Idle stopTest before any startTest must not overwrite root logger state.
        result.stopTest(case)
        self.assertEqual(root.handlers, [sentinel_handler])
        self.assertEqual(root.level, logging.ERROR)

        case.run(result)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(len(result.failures), 1)
        tb = result.failures[0][1]
        self.assertNotIn("skipped-subtest-log", tb)
        self.assertIn("failed-subtest-log", tb)

        # Extra stopTest after teardown must not clobber subsequent root config.
        other_handler = logging.NullHandler()
        root.handlers = [other_handler]
        root.setLevel(logging.CRITICAL)
        result.stopTest(case)
        self.assertEqual(root.handlers, [other_handler])
        self.assertEqual(root.level, logging.CRITICAL)


if __name__ == "__main__":
    unittest.main()
