from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import threading
import unittest

import schemaorg
from schemaorg.executor import SEQUENTIAL, TaskExecutor, shard_sequence

_SOFTWARE_DIR = str(Path(schemaorg.__file__).resolve().parents[1])


class TestExecutors(unittest.TestCase):
    def test_default_workers_and_shard_sequence(self) -> None:
        self.assertGreaterEqual(TaskExecutor().max_workers, 1)
        self.assertEqual(shard_sequence([], 4), [])
        self.assertEqual(shard_sequence([1, 2], 5), [(1,), (2,)])
        self.assertEqual(
            shard_sequence(list(range(7)), 3),
            [(0, 1, 2), (3, 4), (5, 6)],
        )
        with self.assertRaises(ValueError):
            shard_sequence([1], 0)
        with self.assertRaises(ValueError):
            TaskExecutor(0)

    def test_sequential_and_parallel_map_closure_capture(self) -> None:
        factor = 7

        def _mul(x: int) -> int:
            return x * factor

        self.assertEqual(SEQUENTIAL.effective_workers, 1)
        self.assertEqual(TaskExecutor(1).effective_workers, 1)
        self.assertEqual(list(SEQUENTIAL.map(_mul, [1, 2, 3])), [7, 14, 21])
        self.assertEqual(list(TaskExecutor(2).map(_mul, [])), [])
        self.assertEqual(list(TaskExecutor(2).map(_mul, [3])), [21])
        self.assertEqual(list(TaskExecutor(1).map(_mul, [1, 2])), [7, 14])
        self.assertEqual(
            sorted(TaskExecutor(2).map(_mul, [1, 2, 3, 4])),
            [7, 14, 21, 28],
        )

    def test_fork_behavior_in_top_level_process(self) -> None:
        """Runs in a fresh process so fork paths are exercised under runtests.py."""
        if (
            sys.platform == "darwin"
            or "fork" not in multiprocessing.get_all_start_methods()
        ):
            self.skipTest("fork unavailable on this platform")

        script = textwrap.dedent("""\
            import os
            from schemaorg.executor import TaskExecutor

            ex = TaskExecutor(2)
            assert ex.effective_workers == 2, ex.effective_workers

            parent_pid = os.getpid()
            pids = list(ex.map(lambda _: os.getpid(), range(4)))
            assert len(pids) == 4 and all(p != parent_pid for p in pids), pids

            # Nested executor inside a forked worker falls back to sequential.
            def _nested(_: int) -> tuple[int, int, list[int]]:
                inner = TaskExecutor(2)
                worker_pid = os.getpid()
                return (
                    worker_pid,
                    inner.effective_workers,
                    list(inner.map(lambda _: os.getpid(), range(3))),
                )

            for worker_pid, eff, inner_pids in ex.map(_nested, range(2)):
                assert eff == 1, eff
                assert inner_pids == [worker_pid] * 3, (worker_pid, inner_pids)

            # Exception type and worker traceback are preserved.
            def _boom(x: int) -> int:
                if x == 2:
                    raise ValueError("bad item 2")
                return x

            try:
                list(ex.map(_boom, [1, 2, 3]))
                raise AssertionError("expected ValueError")
            except ValueError as err:
                assert "bad item 2" in str(err)
                assert any(
                    "Worker traceback:" in n
                    for n in getattr(err, "__notes__", ())
                )

            # Unpicklable return value surfaces as an error instead of hanging.
            try:
                list(ex.map(lambda _: (lambda: None), [1, 2]))
                raise AssertionError("expected pickling error")
            except Exception:
                pass

            # Hard worker crash raises RuntimeError.
            try:
                list(ex.map(lambda _: os._exit(1), [1, 2]))
                raise AssertionError("expected RuntimeError")
            except RuntimeError:
                pass

            # Early consumer close terminates workers cleanly.
            it = ex.map(lambda x: x * 2, range(10))
            first = next(it)
            assert first in range(0, 20, 2)
            it.close()
        """)
        env = dict(os.environ)
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{_SOFTWARE_DIR}{os.pathsep}{existing}"
            if existing
            else _SOFTWARE_DIR
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Fork subprocess check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_falls_back_sequentially_with_active_thread(self) -> None:
        ready = threading.Event()
        release = threading.Event()

        def _hold() -> None:
            ready.set()
            release.wait(timeout=5.0)

        t = threading.Thread(target=_hold)
        t.start()
        try:
            ready.wait(timeout=5.0)
            executor = TaskExecutor(2)
            self.assertEqual(executor.effective_workers, 1)
            parent_pid = os.getpid()
            pids = list(executor.map(lambda _: os.getpid(), range(3)))
            self.assertEqual(pids, [parent_pid, parent_pid, parent_pid])
        finally:
            release.set()
            t.join(timeout=5.0)

    def test_sequential_singleton(self) -> None:
        self.assertEqual(SEQUENTIAL.max_workers, 1)
        if sys.platform == "darwin":
            self.assertEqual(TaskExecutor(2).effective_workers, 1)


if __name__ == "__main__":
    unittest.main()
