"""Floating fork-based task executor with automatic sequential fallback."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
import io
import logging
import multiprocessing
import os
import pickle
import queue
import sys
import threading
import traceback
from typing import Any, TypeVar

T = TypeVar("T")
R = TypeVar("R")


def shard_sequence(items: Sequence[T], shard_count: int) -> list[tuple[T, ...]]:
    """Partition items into up to shard_count balanced contiguous shards."""
    if shard_count < 1:
        raise ValueError(f"shard_count must be >= 1, got {shard_count}")
    total = len(items)
    if total == 0:
        return []
    count = min(total, shard_count)
    base, extra = divmod(total, count)
    shards: list[tuple[T, ...]] = []
    offset = 0
    for idx in range(count):
        size = base + (1 if idx < extra else 0)
        shards.append(tuple(items[offset : offset + size]))
        offset += size
    return shards


class _RecordCaptureHandler(logging.Handler):
    """Captures emitted log records in forked workers for parent replay."""

    def __init__(self, records: list[tuple[str, int, str]]) -> None:
        super().__init__()
        self._records: list[tuple[str, int, str]] = records
        self._formatter: logging.Formatter = logging.Formatter("%(message)s")

    def emit(self, record: logging.LogRecord) -> None:
        self._records.append(
            (record.name, record.levelno, self._formatter.format(record))
        )


def _replay_stream(stream: Any, text: str) -> None:
    if not text:
        return
    # Rich's FileProxy.flush() sends buffered partial lines to console.print()
    # with markup parsing enabled, crashing on stray "[/...]". Ending with "\n"
    # keeps every replayed chunk on FileProxy.write()'s markup-safe Text path.
    if hasattr(stream, "rich_proxied_file") and not text.endswith("\n"):
        text += "\n"
    stream.write(text)
    stream.flush()


def _replay_worker_output(
    logs: Sequence[tuple[str, int, str]],
    out_text: str,
    err_text: str,
) -> None:
    for logger_name, levelno, msg in logs:
        target = logging.getLogger(None if logger_name == "root" else logger_name)
        target.log(levelno, "%s", msg)
    _replay_stream(sys.stdout, out_text)
    _replay_stream(sys.stderr, err_text)


class TaskExecutor:
    """Fork-based executor with zero module globals or input pickling.

    Workers inherit lexical closures and read-only parent memory copy-on-write
    across os.fork(); only return values cross the result queue. Falls back to
    in-process sequential execution when max_workers == 1, fork is unavailable,
    on macOS, inside a worker process, or when multiple threads are active.

    shortcut: exists to bypass the Python 3.11 GIL for CPU-bound tasks without
    pickling inputs; on free-threaded (no-GIL) Python 3.13+, CPU-bound render
    and validation callers can move to a thread pool, while RunUnitTestsTask
    still requires process isolation for tests that monkey-patch globals.
    """

    def __init__(self, max_workers: int | None = None) -> None:
        workers = (
            max(1, os.cpu_count() or 1)
            if max_workers is None
            else max_workers
        )
        if workers < 1:
            raise ValueError(f"max_workers must be >= 1, got {workers}")
        self.max_workers: int = workers

    def _can_fork(self) -> bool:
        return (
            self.max_workers > 1
            and sys.platform != "darwin"
            and "fork" in multiprocessing.get_all_start_methods()
            and multiprocessing.parent_process() is None
            and threading.active_count() == 1
        )

    @property
    def effective_workers(self) -> int:
        return self.max_workers if self._can_fork() else 1

    def _run_forked(
        self,
        fn: Callable[[T], R],
        items: Sequence[T],
    ) -> Iterator[R]:
        total = len(items)
        ctx = multiprocessing.get_context("fork")
        worker_count = min(self.max_workers, total)
        counter: Any = ctx.Value("i", 0)
        result_queue: Any = ctx.Queue()

        def _worker() -> None:
            root = logging.getLogger()
            orig_root_level = root.level
            records: list[tuple[str, int, str]] = []
            capture_handler = _RecordCaptureHandler(records)
            # Detach worker logs/stdio from parent's TTY live display upfront so
            # even idle workers stay isolated. Leave capture_handler at NOTSET
            # so child loggers with explicit lower levels still forward; parent
            # handlers enforce their own levels on replay.
            root.handlers = [capture_handler]
            sys.stdout = io.StringIO()
            sys.stderr = io.StringIO()
            try:
                while True:
                    with counter.get_lock():
                        idx = int(counter.value)
                        counter.value = idx + 1
                    if idx >= total:
                        return
                    records.clear()
                    root.handlers = [capture_handler]
                    root.setLevel(orig_root_level)
                    out_buf = io.StringIO()
                    err_buf = io.StringIO()
                    sys.stdout = out_buf
                    sys.stderr = err_buf
                    try:
                        value = fn(items[idx])
                        # Pickle synchronously so pickling failures surface here
                        # rather than in QueueFeederThread, without pickling twice.
                        payload_bytes = pickle.dumps(value)
                    except BaseException as exc:
                        tb = traceback.format_exc()
                        try:
                            err_bytes = pickle.dumps(exc)
                            pickle.loads(err_bytes)
                        except Exception:
                            err_bytes = pickle.dumps(
                                RuntimeError(f"{type(exc).__name__}: {exc}")
                            )
                        result_queue.put((
                            False,
                            err_bytes,
                            tb,
                            list(records),
                            out_buf.getvalue(),
                            err_buf.getvalue(),
                        ))
                        return
                    result_queue.put((
                        True,
                        payload_bytes,
                        "",
                        list(records),
                        out_buf.getvalue(),
                        err_buf.getvalue(),
                    ))
            finally:
                result_queue.close()
                result_queue.join_thread()

        sys.stdout.flush()
        sys.stderr.flush()
        procs = [ctx.Process(target=_worker) for _ in range(worker_count)]
        for proc in procs:
            proc.start()

        try:
            completed = 0
            while completed < total:
                try:
                    ok, payload, tb, logs, out_text, err_text = (
                        result_queue.get(timeout=0.5)
                    )
                except queue.Empty:
                    if not any(proc.is_alive() for proc in procs):
                        try:
                            ok, payload, tb, logs, out_text, err_text = (
                                result_queue.get_nowait()
                            )
                        except queue.Empty:
                            raise RuntimeError(
                                "Worker process exited before completing all "
                                f"items ({completed}/{total} completed)."
                            ) from None
                    else:
                        continue
                _replay_worker_output(logs, out_text, err_text)
                if not ok:
                    exc: BaseException = pickle.loads(payload)
                    if tb:
                        exc.add_note(f"Worker traceback:\n{tb}")
                    raise exc
                completed += 1
                yield pickle.loads(payload)
        except BaseException:
            for proc in procs:
                if proc.is_alive():
                    proc.terminate()
            raise
        finally:
            for proc in procs:
                proc.join(timeout=5.0)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=2.0)
            result_queue.close()
            result_queue.cancel_join_thread()

    def map(
        self,
        fn: Callable[[T], R],
        items: Sequence[T],
    ) -> Iterator[R]:
        if len(items) <= 1 or self.effective_workers <= 1:
            for item in items:
                yield fn(item)
            return
        yield from self._run_forked(fn, items)


SEQUENTIAL: TaskExecutor = TaskExecutor(1)
