"""Progress reporting protocol and logger/Rich implementations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
import logging
import time
from typing import Protocol

from rich.console import Console
from rich.markup import escape
from rich.progress import TaskID

from schemaorg.rich_ext import (
    PROGRESS_LOGGER_NAME,
    ForkSafeProgress,
    TaskStatus,
)


class TaskProgress(Protocol):
    """Active handle for one running task."""

    def step(self, label: str) -> None:
        """Update the current sub-step or item label."""
        ...

    def advance(self, n: int) -> None:
        """Increment completed work units by n."""
        ...

    def log(self, message: str, level: int) -> None:
        """Emit a diagnostic log line safely alongside active progress."""
        ...


class ProgressReporter(Protocol):
    """Factory for scoped task progress handles."""

    def task(
        self,
        description: str,
        total: int | None,
        unit: str,
    ) -> AbstractContextManager[TaskProgress]: ...


class _NullTaskProgress:
    def step(self, label: str) -> None:
        pass

    def advance(self, n: int) -> None:
        pass

    def log(self, message: str, level: int) -> None:
        pass


_NULL_PROGRESS: _NullTaskProgress = _NullTaskProgress()


class NullProgressReporter:
    """Silent no-op reporter for unit tests and non-interactive callers."""

    def task(
        self,
        description: str,
        total: int | None,
        unit: str,
    ) -> AbstractContextManager[TaskProgress]:
        return nullcontext(_NULL_PROGRESS)


class _LogTaskProgress:
    def __init__(
        self,
        logger: logging.Logger,
        description: str,
        log_steps: bool,
        message_logger: logging.Logger | None = None,
    ) -> None:
        self.logger = logger
        self.description = description
        self.log_steps = log_steps
        self.message_logger = (
            message_logger if message_logger is not None else logger
        )
        self.completed: int = 0

    def step(self, label: str) -> None:
        if self.log_steps:
            self.logger.info("%s: %s", self.description, label)

    def advance(self, n: int) -> None:
        self.completed += n

    def log(self, message: str, level: int) -> None:
        self.message_logger.log(level, "%s", message)


class LogProgressReporter:
    """Logger-backed reporter with start/done/failure timing logs."""

    def __init__(
        self,
        logger: logging.Logger,
        log_steps: bool = False,
        message_logger: logging.Logger | None = None,
    ) -> None:
        self.logger: logging.Logger = logger
        self.log_steps: bool = log_steps
        self.message_logger: logging.Logger = (
            message_logger if message_logger is not None else logger
        )

    @contextmanager
    def task(
        self,
        description: str,
        total: int | None,
        unit: str,
    ) -> Iterator[TaskProgress]:
        handle = _LogTaskProgress(
            self.logger, description, self.log_steps, self.message_logger
        )
        self.logger.info("Start: %s", description)
        start = time.perf_counter()
        try:
            yield handle
        except BaseException:
            self.logger.error("Failed: %s", description)
            raise
        elapsed = time.perf_counter() - start
        if total is not None:
            summary = f"{description} ({handle.completed}/{total} {unit})"
        elif handle.completed:
            summary = f"{description} ({handle.completed} {unit})"
        else:
            summary = description
        self.logger.info("Done: %s in %.2f seconds", summary, elapsed)


class _RichTaskProgress:
    def __init__(
        self,
        progress: ForkSafeProgress,
        task_id: TaskID,
        logger: logging.Logger,
    ) -> None:
        self._progress = progress
        self._task_id = task_id
        self._logger = logger
        self.completed: int = 0
        self.has_errors: bool = False

    def step(self, label: str) -> None:
        self._progress.update(self._task_id, step=escape(label))
        self._progress.throttled_refresh()

    def advance(self, n: int) -> None:
        self.completed += n
        self._progress.update(self._task_id, advance=n)
        self._progress.throttled_refresh()

    def log(self, message: str, level: int) -> None:
        if level >= logging.ERROR:
            self.has_errors = True
        self._logger.log(level, "%s", message)


class RichProgressReporter:
    """ProgressReporter adapter backed by ForkSafeProgress."""

    def __init__(
        self,
        console: Console | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.console: Console = console if console is not None else Console()
        self.logger: logging.Logger = (
            logger if logger is not None else logging.getLogger("schemaorg")
        )
        self._progress: ForkSafeProgress | None = None
        self._active_tasks: int = 0

    def _make_progress(self) -> ForkSafeProgress:
        return ForkSafeProgress(self.console)

    @contextmanager
    def _session(self) -> Iterator[ForkSafeProgress]:
        if self._progress is None:
            # Fresh Progress per top-level phase prevents Rich's LiveRender from
            # remembering prior height and erasing lines printed between phases.
            progress = self._make_progress()
            progress.start()
            self._progress = progress
        progress = self._progress
        self._active_tasks += 1
        try:
            yield progress
        finally:
            self._active_tasks -= 1
            if self._active_tasks == 0:
                self._progress = None
                progress.stop()

    @contextmanager
    def task(
        self,
        description: str,
        total: int | None,
        unit: str,
    ) -> Iterator[TaskProgress]:
        with self._session() as progress:
            task_id = progress.add_task(
                escape(description),
                total=total,
                unit=escape(unit),
            )
            handle = _RichTaskProgress(progress, task_id, self.logger)
            failed = False
            try:
                yield handle
            except BaseException:
                failed = True
                raise
            finally:
                succeeded = (
                    not failed
                    and not handle.has_errors
                    and (total is None or handle.completed >= total)
                )
                if succeeded:
                    progress.update(
                        task_id,
                        total=handle.completed if total is None else total,
                        completed=handle.completed,
                        step="",
                        status=TaskStatus.DONE,
                    )
                else:
                    progress.update(task_id, status=TaskStatus.FAILED)
                progress.stop_task(task_id)
                if self._active_tasks > 1:
                    progress.throttled_refresh(force=True)


def make_progress_reporter(console: Console) -> ProgressReporter:
    """Return Rich bars on interactive TTYs; stream Start/Done logs elsewhere."""
    if console.is_interactive:
        return RichProgressReporter(console=console)
    return LogProgressReporter(
        logger=logging.getLogger(PROGRESS_LOGGER_NAME),
        log_steps=False,
        message_logger=logging.getLogger("schemaorg"),
    )
