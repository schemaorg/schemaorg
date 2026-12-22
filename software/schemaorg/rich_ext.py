"""Thin Rich widget extensions and logging setup covering gaps in Rich defaults."""

from __future__ import annotations

from enum import StrEnum
import logging
import time
from typing import Any

from rich.console import Console, RenderableType
from rich.logging import RichHandler
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Column
from rich.text import Text

PROGRESS_LOGGER_NAME: str = "schemaorg.progress"
_REFRESH_INTERVAL_SECONDS: float = 1.0 / 25.0


class TaskStatus(StrEnum):
    """Lifecycle state rendered by TaskStatusColumn."""

    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


def configure_rich_logging(
    console: Console, level: int = logging.WARNING
) -> None:
    """Route root logging through RichHandler so logs print cleanly above bars."""
    logging.basicConfig(
        level=level,
        format="%(name)s: %(message)s",
        handlers=[
            RichHandler(
                console=console,
                show_time=False,
                show_path=False,
                markup=False,
            )
        ],
        force=True,
    )
    logging.getLogger(PROGRESS_LOGGER_NAME).setLevel(logging.INFO)


class TaskStatusColumn(SpinnerColumn):
    """Spinner while running; green check on success, red cross on failure/abort.

    Extends Rich's SpinnerColumn, which only distinguishes running vs finished.
    """

    def render(self, task: Task) -> RenderableType:
        status = task.fields.get("status", TaskStatus.RUNNING)
        if status == TaskStatus.DONE:
            return Text("✓", style="green")
        if status == TaskStatus.FAILED:
            return Text("✗", style="red")
        return super().render(task)


class ForkSafeProgress(Progress):
    """Rich Progress configured for POSIX fork() safety and narrow terminals.

    Disables Rich's background refresh thread (auto_refresh=False) so
    TaskExecutor can fork() safely, adds manual refresh throttling, avoids
    rendering an empty frame on start(), and restores cursor/stdio even if
    KeyboardInterrupt fires mid-start.
    """

    def __init__(self, console: Console) -> None:
        self._last_refresh: float = 0.0
        super().__init__(
            TaskStatusColumn(table_column=Column(no_wrap=True, min_width=1)),
            TextColumn(
                "[progress.description]{task.description}",
                table_column=Column(
                    no_wrap=True, overflow="ellipsis", max_width=34, ratio=3
                ),
            ),
            BarColumn(
                bar_width=None,
                table_column=Column(min_width=8, ratio=2),
            ),
            MofNCompleteColumn(
                table_column=Column(no_wrap=True, justify="right")
            ),
            TextColumn("{task.fields[unit]}", table_column=Column(no_wrap=True)),
            TimeElapsedColumn(table_column=Column(no_wrap=True)),
            TextColumn(
                "{task.fields[step]}",
                style="dim",
                table_column=Column(
                    no_wrap=True, overflow="ellipsis", min_width=0, ratio=1
                ),
            ),
            console=console,
            auto_refresh=False,
            transient=False,
            redirect_stdout=console.is_terminal,
            redirect_stderr=console.is_terminal,
            expand=True,
        )

    def add_task(
        self,
        description: str,
        start: bool = True,
        total: float | None = 100.0,
        completed: int = 0,
        visible: bool = True,
        *,
        unit: str = "",
        step: str = "",
        status: TaskStatus = TaskStatus.RUNNING,
        **fields: Any,
    ) -> TaskID:
        return super().add_task(
            description,
            start=start,
            total=total,
            completed=completed,
            visible=visible,
            unit=unit,
            step=step,
            status=status,
            **fields,
        )

    def start(self) -> None:
        if self.disable:
            return
        try:
            self.live.start(refresh=bool(self.tasks))
        except BaseException:
            self.stop()
            raise

    def refresh(self) -> None:
        super().refresh()
        self._last_refresh = time.monotonic()

    def throttled_refresh(self, *, force: bool = False) -> None:
        if force or (time.monotonic() - self._last_refresh) >= _REFRESH_INTERVAL_SECONDS:
            self.refresh()
