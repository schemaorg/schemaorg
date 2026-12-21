from __future__ import annotations

import contextlib
import io
import logging
import sys
import threading
import unittest

from rich.console import Console

from schemaorg.progress import (
    LogProgressReporter,
    NullProgressReporter,
    RichProgressReporter,
    make_progress_reporter,
)
from schemaorg.rich_ext import ForkSafeProgress, configure_rich_logging


def _make_console() -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=False, width=110), buf


class TestProgressReporter(unittest.TestCase):
    def test_null_progress_reporter_is_silent(self) -> None:
        reporter = NullProgressReporter()
        with reporter.task("Quiet work", total=2, unit="items") as p:
            p.step("first")
            p.advance(1)
            p.log("ignored", logging.INFO)
            p.advance(1)

    def test_log_progress_reporter_emits_block_and_steps(self) -> None:
        logger = logging.getLogger("test.progress")
        reporter = LogProgressReporter(logger=logger, log_steps=True)
        with self.assertLogs(logger, level=logging.INFO) as captured:
            with reporter.task("Exporting", total=2, unit="files") as p:
                p.step("a.ttl")
                p.advance(1)
                p.step("b.ttl")
                p.advance(1)
                p.log("extra detail", logging.WARNING)

        joined = "\n".join(captured.output)
        self.assertIn("Start: Exporting", joined)
        self.assertIn("Exporting: a.ttl", joined)
        self.assertIn("Exporting: b.ttl", joined)
        self.assertIn("WARNING:test.progress:extra detail", joined)
        self.assertIn("Done: Exporting (2/2 files)", joined)

    def test_log_progress_reporter_default_hides_steps_and_handles_unbounded(
        self,
    ) -> None:
        logger = logging.getLogger("test.progress.unbounded")
        reporter = LogProgressReporter(logger=logger)
        with self.assertLogs(logger, level=logging.INFO) as captured:
            with reporter.task("Scanning", total=None, unit="items") as p:
                p.step("hidden")
                p.advance(2)

        joined = "\n".join(captured.output)
        self.assertIn("Start: Scanning", joined)
        self.assertNotIn("hidden", joined)
        self.assertIn("Done: Scanning (2 items)", joined)

    def test_log_progress_reporter_logs_failure_on_exception(self) -> None:
        logger = logging.getLogger("test.progress.fail")
        reporter = LogProgressReporter(logger=logger)
        with self.assertLogs(logger, level=logging.INFO) as captured:
            with self.assertRaisesRegex(RuntimeError, "boom"):
                with reporter.task("Broken", total=1, unit="step"):
                    raise RuntimeError("boom")

        joined = "\n".join(captured.output)
        self.assertIn("Failed: Broken", joined)
        self.assertNotIn("Done: Broken", joined)

    def test_rich_progress_spawns_no_threads_and_renders_completed_bar(self) -> None:
        console, buf = _make_console()
        before_threads = threading.active_count()
        reporter = RichProgressReporter(console=console)
        with reporter.task("Exporting release", total=2, unit="files") as p:
            inside_threads = threading.active_count()
            p.step("a[0].ttl")
            p.advance(1)
            p.step("b.ttl")
            p.advance(1)

        self.assertEqual(inside_threads, before_threads)
        output = buf.getvalue()
        self.assertIn("Exporting release", output)
        self.assertIn("2/2", output)
        self.assertIn("files", output)
        self.assertIn("✓", output)

    def test_rich_progress_stacks_nested_tasks(self) -> None:
        console, buf = _make_console()
        reporter = RichProgressReporter(console=console)

        with reporter.task("Overall", total=2, unit="stages") as overall:
            with reporter.task("Alpha", total=3, unit="items") as alpha:
                for idx in range(3):
                    alpha.step(f"Alpha-{idx}")
                    alpha.advance(1)
            overall.advance(1)
            with reporter.task("Beta", total=4, unit="items") as beta:
                for idx in range(4):
                    beta.step(f"Beta-{idx}")
                    beta.advance(1)
            overall.advance(1)

        output = buf.getvalue()
        self.assertIn("Overall", output)
        self.assertIn("Alpha", output)
        self.assertIn("3/3", output)
        self.assertIn("Beta", output)
        self.assertIn("4/4", output)

    def test_rich_progress_leaves_failed_task_incomplete(self) -> None:
        console, buf = _make_console()
        reporter = RichProgressReporter(console=console)
        with self.assertRaises(RuntimeError):
            with reporter.task("Validating", total=5, unit="examples") as p:
                p.step("#eg-1")
                p.advance(2)
                raise RuntimeError("boom")

        output = buf.getvalue()
        self.assertIn("Validating", output)
        self.assertIn("2/5", output)
        self.assertNotIn("5/5", output)
        self.assertIn("✗", output)
        self.assertNotIn("✓", output)

    def test_rich_progress_marks_error_logged_and_incomplete_tasks_failed(self) -> None:
        console, buf = _make_console()
        reporter = RichProgressReporter(console=console)
        with self.assertLogs("schemaorg", level="ERROR") as logs:
            with reporter.task("Running unit tests", total=0, unit="tests") as p:
                p.log("No unit tests found", logging.ERROR)
        with reporter.task("Building", total=4, unit="stages") as p:
            p.advance(1)

        self.assertTrue(any("No unit tests found" in m for m in logs.output))
        output = buf.getvalue()
        self.assertIn("0/0", output)
        self.assertIn("1/4", output)
        self.assertEqual(output.count("✗"), 2)
        self.assertNotIn("✓", output)

    def test_rich_progress_reusable_across_phases_without_duplicating_rows(self) -> None:
        console, buf = _make_console()
        reporter = RichProgressReporter(console=console)

        with reporter.task("Phase One", total=None, unit="steps") as p:
            p.advance(2)
        console.print("--- prompt ---")
        with reporter.task("Phase Two", total=1, unit="files") as p:
            p.advance(1)

        output = buf.getvalue()
        self.assertEqual(output.count("Phase One"), 1)
        self.assertEqual(output.count("Phase Two"), 1)
        self.assertIn("2/2", output)
        self.assertIn("1/1", output)

    def test_rich_progress_handles_non_lifo_overlapping_tasks(self) -> None:
        console, buf = _make_console()
        reporter = RichProgressReporter(console=console)

        cm1 = reporter.task("Suite A", total=1, unit="tests")
        cm2 = reporter.task("Suite B", total=1, unit="tests")
        p1 = cm1.__enter__()
        p2 = cm2.__enter__()
        p1.advance(1)
        # Closing the first-entered task must keep the live session active for Suite B.
        cm1.__exit__(None, None, None)
        self.assertIsNotNone(reporter._progress)
        p2.advance(1)
        cm2.__exit__(None, None, None)
        self.assertIsNone(reporter._progress)

        output = buf.getvalue()
        self.assertIn("Suite A", output)
        self.assertIn("Suite B", output)
        self.assertEqual(output.count("✓"), 2)

    def test_configure_rich_logging_shows_warnings_and_hides_info(self) -> None:
        root = logging.getLogger()
        saved_handlers = list(root.handlers)
        saved_level = root.level
        prog_log = logging.getLogger("schemaorg.progress")
        saved_prog_level = prog_log.level
        try:
            console, buf = _make_console()
            configure_rich_logging(console, level=logging.WARNING)
            self.assertEqual(root.level, logging.WARNING)

            reporter = RichProgressReporter(
                console=console, logger=logging.getLogger("test.rich.log")
            )
            with reporter.task("Checking", total=1, unit="items") as p:
                p.log("quiet info message", logging.INFO)
                p.log("loud warning [0]", logging.WARNING)
                p.advance(1)

            output = buf.getvalue()
            self.assertNotIn("quiet info message", output)
            self.assertIn("test.rich.log: loud warning [0]", output)
        finally:
            root.handlers = saved_handlers
            root.setLevel(saved_level)
            prog_log.setLevel(saved_prog_level)

    def test_rich_progress_redirects_stdio_only_on_terminals(self) -> None:
        non_tty_buf = io.StringIO()
        non_tty = Console(file=non_tty_buf, force_terminal=False, width=100)
        captured_out = io.StringIO()
        with contextlib.redirect_stdout(captured_out):
            reporter = RichProgressReporter(console=non_tty)
            with reporter.task("Non-TTY", total=1, unit="items") as p:
                print("stays-on-stdout")
                p.advance(1)
        self.assertIn("stays-on-stdout", captured_out.getvalue())
        self.assertNotIn("stays-on-stdout", non_tty_buf.getvalue())

        tty_buf = io.StringIO()
        tty = Console(file=tty_buf, force_terminal=True, width=100)
        reporter = RichProgressReporter(console=tty)
        with reporter.task("TTY", total=1, unit="items") as p:
            print("routed-above-bar")
            print("stderr-above-bar", file=sys.stderr)
            p.advance(1)
        self.assertIn("routed-above-bar", tty_buf.getvalue())
        self.assertIn("stderr-above-bar", tty_buf.getvalue())

    def test_rich_progress_multi_phase_tty_does_not_erase_inter_phase_lines(self) -> None:
        buf = io.StringIO()
        console = Console(
            file=buf,
            force_terminal=True,
            width=100,
            _environ={"TERM": "xterm-256color"},
        )
        reporter = RichProgressReporter(console=console)
        with reporter.task("Phase 1", total=2, unit="stages") as outer:
            with reporter.task("Sub A", total=1, unit="items") as sub_a:
                sub_a.advance(1)
            outer.advance(1)
            with reporter.task("Sub B", total=1, unit="items") as sub_b:
                sub_b.advance(1)
            outer.advance(1)
        console.print("INTER-PHASE-LINE-1")
        console.print("INTER-PHASE-LINE-2")
        marker = len(buf.getvalue())
        with reporter.task("Phase 2", total=1, unit="items") as p2:
            p2.advance(1)
        phase2_out = buf.getvalue()[marker:]
        # A fresh Progress starts clean without cursor-up sequences that erase prior lines.
        first_phase2_row = phase2_out.find("Phase 2")
        self.assertGreaterEqual(first_phase2_row, 0, phase2_out)
        self.assertNotIn("\x1b[1A", phase2_out[:first_phase2_row])

    def test_rich_progress_interrupt_during_setup_or_teardown_restores_stdio(self) -> None:
        buf = io.StringIO()
        console = Console(
            file=buf,
            force_terminal=True,
            width=100,
            _environ={"TERM": "xterm-256color"},
        )
        reporter = RichProgressReporter(console=console)
        orig_out, orig_err = sys.stdout, sys.stderr

        # Interrupt inside ForkSafeProgress.start() after stdio redirection begins.
        orig_make = reporter._make_progress

        def _interrupt_on_start():
            prog = orig_make()
            orig_push = prog.live.console.push_render_hook

            def _boom(hook):
                prog.live.console.push_render_hook = orig_push  # type: ignore[method-assign]
                orig_push(hook)
                raise KeyboardInterrupt()

            prog.live.console.push_render_hook = _boom  # type: ignore[method-assign]
            return prog

        reporter._make_progress = _interrupt_on_start  # type: ignore[method-assign]
        with self.assertRaises(KeyboardInterrupt):
            with reporter.task("Interrupted", total=1, unit="item"):
                pass

        self.assertIs(sys.stdout, orig_out)
        self.assertIs(sys.stderr, orig_err)
        self.assertIsNone(reporter._progress)

        # Reporter remains usable after an interrupted phase.
        reporter._make_progress = orig_make  # type: ignore[method-assign]
        with reporter.task("Recovered", total=1, unit="item") as p:
            p.advance(1)
        self.assertIn("Recovered", buf.getvalue())

    def test_make_progress_reporter_streams_logs_when_non_interactive(self) -> None:
        root = logging.getLogger()
        saved_handlers = list(root.handlers)
        saved_level = root.level
        prog_log = logging.getLogger("schemaorg.progress")
        saved_prog_level = prog_log.level
        try:
            non_tty_buf = io.StringIO()
            non_tty = Console(file=non_tty_buf, force_terminal=False, width=100)
            prog_log.setLevel(logging.NOTSET)
            make_progress_reporter(non_tty)
            self.assertEqual(prog_log.level, logging.NOTSET)

            configure_rich_logging(non_tty, level=logging.WARNING)
            self.assertEqual(prog_log.level, logging.INFO)
            reporter = make_progress_reporter(non_tty)
            self.assertIsInstance(reporter, LogProgressReporter)
            with reporter.task("Stage 1", total=1, unit="files") as p:
                # Start line must already be flushed mid-task (not buffered until exit).
                self.assertIn("Start: Stage 1", non_tty_buf.getvalue())
                p.log("quiet info message", logging.INFO)
                p.advance(1)
            output = non_tty_buf.getvalue()
            self.assertIn("Done: Stage 1 (1/1 files)", output)
            self.assertNotIn("quiet info message", output)

            dumb = Console(
                file=io.StringIO(),
                force_terminal=True,
                width=100,
                _environ={"TERM": "dumb"},
            )
            self.assertIsInstance(make_progress_reporter(dumb), LogProgressReporter)

            tty = Console(
                file=io.StringIO(),
                force_terminal=True,
                width=100,
                _environ={"TERM": "xterm-256color"},
            )
            self.assertIsInstance(make_progress_reporter(tty), RichProgressReporter)
        finally:
            root.handlers = saved_handlers
            root.setLevel(saved_level)
            prog_log.setLevel(saved_prog_level)

    def test_rich_progress_preserves_status_and_elapsed_on_narrow_terminal(self) -> None:
        buf = io.StringIO()
        console = Console(file=buf, force_terminal=False, width=60)
        reporter = RichProgressReporter(console=console)
        with reporter.task("Validating 560 JSON-LD examples", total=560, unit="examples") as p:
            p.advance(560)
        output = buf.getvalue()
        self.assertIn("✓", output)
        self.assertIn("560/560", output)
        self.assertIn("0:00:00", output)

    def test_fork_safe_progress_add_task_defaults_fields(self) -> None:
        console, buf = _make_console()
        with ForkSafeProgress(console) as progress:
            progress.add_task("Bare", total=1)
        self.assertIn("Bare", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
