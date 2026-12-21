"""Floating task that discovers and runs the schema.org unittest suite."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
import copy
from dataclasses import dataclass
import fnmatch
import io
import itertools
import logging
import math
from pathlib import Path
import sys
from typing import Any
import unittest

from schemaorg.executor import (
    SEQUENTIAL,
    TaskExecutor,
    shard_sequence,
)
from schemaorg.progress import ProgressReporter, TaskProgress

_SHARD_SIZE: int = 4
_BASE_GROUP: str = "base"
_TEST_PATTERN: str = "test*.py"


@dataclass(frozen=True)
class TestSuiteSummary:
    """Structured summary returned by RunUnitTestsTask."""

    total_run: int
    failure_count: int
    error_count: int
    skipped_count: int
    expected_failure_count: int
    unexpected_success_count: int
    failures: tuple[tuple[str, str], ...]
    errors: tuple[tuple[str, str], ...]

    @property
    def ok(self) -> bool:
        return (
            self.total_run > 0
            and self.failure_count == 0
            and self.error_count == 0
            and self.unexpected_success_count == 0
        )


@dataclass(frozen=True)
class _ShardOutcome:
    total_run: int
    test_ids: tuple[str, ...]
    failures: tuple[tuple[str, str], ...]
    errors: tuple[tuple[str, str], ...]
    skipped_count: int
    expected_failure_count: int
    unexpected_success_ids: tuple[str, ...]


class _TestLogHandler(logging.Handler):
    """Buffers test logs for failures and forwards WARNING+ tagged with test ID."""

    def __init__(
        self,
        test_id: str,
        passthrough: list[logging.Handler],
        passthrough_level: int,
    ) -> None:
        super().__init__()
        self._test_id: str = test_id
        self._buffer: io.StringIO = io.StringIO()
        self._passthrough: list[logging.Handler] = passthrough
        self._passthrough_level: int = passthrough_level
        self._formatter: logging.Formatter = logging.Formatter(
            "%(levelname)s %(name)s: %(message)s"
        )

    def emit(self, record: logging.LogRecord) -> None:
        self._buffer.write(self._formatter.format(record) + "\n")
        if record.levelno >= self._passthrough_level:
            tagged = copy.copy(record)
            tagged.msg = f"[{self._test_id}] {record.getMessage()}"
            tagged.args = ()
            for handler in self._passthrough:
                handler.handle(tagged)

    def clear(self) -> None:
        self._buffer = io.StringIO()

    def take(self) -> str:
        logs = self._buffer.getvalue()
        self._buffer = io.StringIO()
        return logs


class _TestLogCapture:
    """Owns the active root-logger swap and handler for one running test."""

    def __init__(self, test_id: str) -> None:
        self._root: logging.Logger = logging.getLogger()
        self._saved_handlers: list[logging.Handler] = list(self._root.handlers)
        self._saved_level: int = self._root.level
        capture_level = min(self._saved_level, logging.INFO)
        passthrough = self._saved_handlers or (
            [logging.lastResort] if logging.lastResort is not None else []
        )
        self.handler: _TestLogHandler = _TestLogHandler(
            test_id=test_id,
            passthrough=passthrough,
            passthrough_level=max(logging.WARNING, self._saved_level),
        )
        self.handler.setLevel(capture_level)
        self._root.setLevel(capture_level)
        self._root.handlers = [self.handler]

    def stop(self) -> None:
        self._root.handlers = self._saved_handlers
        self._root.setLevel(self._saved_level)


class _CollectingTestResult(unittest.TestResult):
    """Collects picklable outcomes and tags WARNING+ logs with test ID."""

    def __init__(self) -> None:
        super().__init__()
        self.test_ids: list[str] = []
        self._active_capture: _TestLogCapture | None = None

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        test_id = test.id()
        self.test_ids.append(test_id)
        if self._active_capture is not None:
            self._active_capture.stop()
        self._active_capture = _TestLogCapture(test_id)

    def stopTest(self, test: unittest.TestCase) -> None:
        if self._active_capture is not None:
            self._active_capture.stop()
            self._active_capture = None
        super().stopTest(test)

    def _clear_log_buffer(self) -> None:
        if self._active_capture is not None:
            self._active_capture.handler.clear()

    def _append_captured_logs(
        self, entries: list[tuple[unittest.TestCase, str]]
    ) -> None:
        if self._active_capture is None:
            return
        logs = self._active_capture.handler.take()
        if logs and entries:
            case, tb = entries[-1]
            if not logs.endswith("\n"):
                logs += "\n"
            entries[-1] = (case, f"{tb}\nCaptured logs:\n{logs}")

    def addError(self, test: unittest.TestCase, err: Any) -> None:
        super().addError(test, err)
        self._append_captured_logs(self.errors)

    def addFailure(self, test: unittest.TestCase, err: Any) -> None:
        super().addFailure(test, err)
        self._append_captured_logs(self.failures)

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        super().addSkip(test, reason)
        self._clear_log_buffer()

    def addSubTest(
        self,
        test: unittest.TestCase,
        subtest: unittest.TestCase,
        err: Any,
    ) -> None:
        failures_before = len(self.failures)
        errors_before = len(self.errors)
        super().addSubTest(test, subtest, err)
        if len(self.failures) > failures_before:
            self._append_captured_logs(self.failures)
        elif len(self.errors) > errors_before:
            self._append_captured_logs(self.errors)
        else:
            self._clear_log_buffer()

def _iter_cases(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_cases(item)
        else:
            yield item


def _has_module_fixture(module_name: str) -> bool:
    mod = sys.modules.get(module_name)
    return mod is not None and (
        hasattr(mod, "setUpModule") or hasattr(mod, "tearDownModule")
    )


def _has_class_fixture(cls: type[unittest.TestCase]) -> bool:
    return (
        getattr(cls.setUpClass, "__func__", cls.setUpClass)
        is not getattr(
            unittest.TestCase.setUpClass, "__func__", unittest.TestCase.setUpClass
        )
        or getattr(cls.tearDownClass, "__func__", cls.tearDownClass)
        is not getattr(
            unittest.TestCase.tearDownClass,
            "__func__",
            unittest.TestCase.tearDownClass,
        )
    )


def _build_shards(
    suite: unittest.TestSuite, executor: TaskExecutor
) -> list[unittest.TestSuite]:
    if executor.effective_workers <= 1:
        return [suite] if suite.countTestCases() else []

    by_module: dict[str, list[unittest.TestCase]] = {}
    by_class: dict[type[unittest.TestCase], list[unittest.TestCase]] = {}
    for case in _iter_cases(suite):
        mod_name = type(case).__module__
        if _has_module_fixture(mod_name):
            by_module.setdefault(mod_name, []).append(case)
        else:
            by_class.setdefault(type(case), []).append(case)

    shards: list[unittest.TestSuite] = [
        unittest.TestSuite(cases) for cases in by_module.values()
    ]
    for cls, cases in by_class.items():
        if _has_class_fixture(cls):
            shards.append(unittest.TestSuite(cases))
            continue
        shard_count = max(1, math.ceil(len(cases) / _SHARD_SIZE))
        for group in shard_sequence(cases, shard_count):
            shards.append(unittest.TestSuite(group))
    return shards


def _run_shard(shard: unittest.TestSuite) -> _ShardOutcome:
    result = _CollectingTestResult()
    result.startTestRun()
    try:
        shard.run(result)
    finally:
        result.stopTestRun()
    return _ShardOutcome(
        total_run=result.testsRun,
        test_ids=tuple(result.test_ids),
        failures=tuple((t.id(), tb) for t, tb in result.failures),
        errors=tuple((t.id(), tb) for t, tb in result.errors),
        skipped_count=len(result.skipped),
        expected_failure_count=len(result.expectedFailures),
        unexpected_success_ids=tuple(
            t.id() for t in result.unexpectedSuccesses
        ),
    )


def _run_tagged_shard(
    item: tuple[int, unittest.TestSuite],
) -> tuple[int, _ShardOutcome]:
    suite_idx, shard = item
    return suite_idx, _run_shard(shard)


@dataclass(frozen=True)
class _TestGroup:
    name: str
    total: int
    shards: list[unittest.TestSuite]

    @property
    def label(self) -> str:
        return f"Running {self.name} tests"


@dataclass(frozen=True)
class RunUnitTestsTask:
    """Discovers and executes unittest suites in a directory via TaskExecutor."""

    tests_dir: Path
    progress: ProgressReporter
    executor: TaskExecutor = SEQUENTIAL

    def _test_group(
        self,
        directory: Path,
        name: str,
        *,
        recursive: bool = True,
    ) -> _TestGroup | None:
        """Discover tests in directory and return a _TestGroup, or None if empty."""
        files: list[Path] = []
        if not recursive:
            files = sorted(
                p
                for p in directory.iterdir()
                if p.is_file()
                and fnmatch.fnmatch(p.name, _TEST_PATTERN)
                and p.stem.isidentifier()
            )
            if not files:
                return None
        top_dir = str(directory.resolve())
        had_top_dir = top_dir in sys.path
        if not recursive and not had_top_dir:
            sys.path.insert(0, top_dir)
        try:
            loader = unittest.loader.TestLoader()
            if recursive:
                # Pass top_level_dir=top_dir so distinct test roots do not collide
                # unless module basenames overlap.
                suite = loader.discover(
                    start_dir=top_dir,
                    pattern=_TEST_PATTERN,
                    top_level_dir=top_dir,
                )
            else:
                suite = unittest.TestSuite(
                    loader.loadTestsFromName(path.stem) for path in files
                )
            total = suite.countTestCases()
            if total == 0:
                return None
            return _TestGroup(
                name=name,
                total=total,
                shards=_build_shards(suite, self.executor),
            )
        finally:
            if not had_top_dir and top_dir in sys.path:
                sys.path.remove(top_dir)

    def _discover_groups(self) -> list[_TestGroup]:
        """Discover 'base' root tests and each non-empty subdirectory group."""
        if not self.tests_dir.is_dir():
            return []
        candidates: list[tuple[Path, str, bool]] = [
            (self.tests_dir, _BASE_GROUP, False),
            *(
                (subdir, subdir.name, True)
                for subdir in sorted(self.tests_dir.iterdir())
                if subdir.is_dir()
                and not subdir.name.startswith(".")
                and subdir.name != "__pycache__"
            ),
        ]
        groups: list[_TestGroup] = []
        for directory, name, recursive in candidates:
            group = self._test_group(directory, name, recursive=recursive)
            if group is not None:
                groups.append(group)
        return groups

    def run(self) -> TestSuiteSummary:
        groups = self._discover_groups()
        if not groups:
            with self.progress.task(
                "Running unit tests", total=0, unit="tests"
            ) as p:
                p.log(
                    f"No unit tests in {self.tests_dir} ({_TEST_PATTERN})",
                    logging.ERROR,
                )
            return TestSuiteSummary(
                total_run=0,
                failure_count=0,
                error_count=0,
                skipped_count=0,
                expected_failure_count=0,
                unexpected_success_count=0,
                failures=(),
                errors=(),
            )

        total_run = 0
        skipped_count = 0
        expected_failure_count = 0
        unexpected_success_count = 0
        failures: list[tuple[str, str]] = []
        errors: list[tuple[str, str]] = []

        def _apply_outcome(outcome: _ShardOutcome, p: TaskProgress) -> None:
            nonlocal total_run, skipped_count, expected_failure_count, unexpected_success_count
            total_run += outcome.total_run
            skipped_count += outcome.skipped_count
            expected_failure_count += outcome.expected_failure_count
            unexpected_success_count += len(outcome.unexpected_success_ids)
            for test_id, tb in outcome.errors:
                errors.append((test_id, tb))
                p.log(f"ERROR in {test_id}:\n{tb}", logging.ERROR)
            for test_id, tb in outcome.failures:
                failures.append((test_id, tb))
                p.log(f"FAIL in {test_id}:\n{tb}", logging.ERROR)
            for test_id in outcome.unexpected_success_ids:
                p.log(f"UNEXPECTED SUCCESS in {test_id}", logging.ERROR)
            if outcome.test_ids:
                p.step(outcome.test_ids[-1])
            p.advance(outcome.total_run)

        if self.executor.effective_workers <= 1:
            for idx, group in enumerate(groups):
                with self.progress.task(
                    group.label, total=group.total, unit="tests"
                ) as p:
                    for _, outcome in self.executor.map(
                        _run_tagged_shard,
                        [(idx, shard) for shard in group.shards],
                    ):
                        _apply_outcome(outcome, p)
        else:
            per_suite_shards = [
                [(idx, shard) for shard in group.shards]
                for idx, group in enumerate(groups)
            ]
            # Round-robin interleave so every suite's progress bar advances together.
            all_shards: list[tuple[int, unittest.TestSuite]] = [
                entry
                for batch in itertools.zip_longest(*per_suite_shards)
                for entry in batch
                if entry is not None
            ]
            remaining = [len(group.shards) for group in groups]
            suite_stacks: list[ExitStack | None] = []
            handles: list[TaskProgress] = []

            def _close_suite(idx: int) -> None:
                open_stack = suite_stacks[idx]
                if open_stack is not None:
                    suite_stacks[idx] = None
                    open_stack.close()

            try:
                for group in groups:
                    child = ExitStack()
                    try:
                        handle = child.enter_context(
                            self.progress.task(
                                group.label,
                                total=group.total,
                                unit="tests",
                            )
                        )
                    except BaseException:
                        child.close()
                        raise
                    suite_stacks.append(child)
                    handles.append(handle)
                for idx, outcome in self.executor.map(_run_tagged_shard, all_shards):
                    _apply_outcome(outcome, handles[idx])
                    remaining[idx] -= 1
                    if remaining[idx] == 0:
                        _close_suite(idx)
            except BaseException:
                exc_info = sys.exc_info()
                for i in range(len(suite_stacks) - 1, -1, -1):
                    open_stack = suite_stacks[i]
                    if open_stack is not None:
                        suite_stacks[i] = None
                        open_stack.__exit__(*exc_info)
                raise

        failures.sort(key=lambda pair: pair[0])
        errors.sort(key=lambda pair: pair[0])

        return TestSuiteSummary(
            total_run=total_run,
            failure_count=len(failures),
            error_count=len(errors),
            skipped_count=skipped_count,
            expected_failure_count=expected_failure_count,
            unexpected_success_count=unexpected_success_count,
            failures=tuple(failures),
            errors=tuple(errors),
        )
