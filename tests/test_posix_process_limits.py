"""POSIX 进程内存限制回归：正常查询、限制生效、初始化失败关闭。

相对基线的 RLIMIT_AS 逻辑用注入的 resource 模块做单元级验证（Windows 本地
也能覆盖 POSIX 分支），真实系统限制只在独立 spawn 子进程中施加，避免影响测试进程。
"""

from contextlib import ExitStack
from dataclasses import replace
import multiprocessing as mp
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from src import process_limits as pl
from src.sql_analysis import QueryLimits, SQLAnalysisError, run_query

MB = 1024 * 1024


def _limit_probe(sender, megabytes):
    """在独立进程里确认限制生效；不把大对象传回主测试进程。"""
    try:
        handle = pl.limit_process_memory(megabytes)
        _ = handle
        try:
            allocation = bytearray((megabytes + 512) * MB)
            del allocation
            limited = False
        except MemoryError:
            limited = True
        soft = hard = baseline = None
        if os.name != "nt":
            import resource

            soft, hard = resource.getrlimit(resource.RLIMIT_AS)
            baseline = pl._virtual_memory_bytes()
        sender.send(("ok", limited, soft, hard, baseline))
    except Exception as exc:
        sender.send(("error", type(exc).__name__))
    finally:
        sender.close()


class PosixLimitLogicTests(unittest.TestCase):
    """模拟 POSIX 平台与 /proc/self/statm，锁定限制语义与失败关闭。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.statm = Path(self.temp.name) / "statm"
        self.statm.write_text("4096 100 100 1 0 0 0\n", encoding="ascii")
        self.page_size = 4096
        self.baseline = 4096 * self.page_size

    def tearDown(self):
        self.temp.cleanup()

    def _posix_stack(self, hard=-1, statm=None, setrlimit_error=None):
        """返回 (ExitStack, setrlimit 调用记录)，进入后 POSIX 分支被完整模拟。"""
        stack = ExitStack()
        calls = []

        def fake_setrlimit(key, value):
            if setrlimit_error is not None:
                raise setrlimit_error
            calls.append((key, value))

        fake = types.SimpleNamespace(
            RLIMIT_AS=9, RLIM_INFINITY=-1,
            getrlimit=lambda key: (-1, hard),
            setrlimit=fake_setrlimit,
        )
        stack.enter_context(patch.object(pl, "_is_windows", return_value=False))
        stack.enter_context(patch.dict(sys.modules, {"resource": fake}))
        stack.enter_context(patch.object(pl, "_PROC_STATM_PATH", str(statm or self.statm)))
        stack.enter_context(patch.object(pl, "_PAGE_SIZE", self.page_size))
        return stack, calls

    def test_relative_ceiling_locks_soft_and_hard(self):
        stack, calls = self._posix_stack()
        with stack:
            self.assertIsNone(pl.limit_process_memory(1024))
        ceiling = self.baseline + 1024 * MB
        self.assertEqual(calls, [(9, (ceiling, ceiling))])
        self.assertNotEqual(calls[0][1][0], 1024 * MB)  # 不是固定绝对上限

    def test_clamps_to_existing_hard_limit(self):
        hard = self.baseline + 10 * MB
        stack, calls = self._posix_stack(hard=hard)
        with stack:
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [(9, (hard, hard))])

    def test_refuses_when_baseline_unmeasurable(self):
        stack, calls = self._posix_stack(statm=Path(self.temp.name) / "missing-statm")
        with stack, self.assertRaisesRegex(OSError, "无法测量"):
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [])

    def test_refuses_when_no_headroom(self):
        stack, calls = self._posix_stack(hard=self.baseline)
        with stack, self.assertRaisesRegex(OSError, "可用虚拟地址空间不足"):
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [])

    def test_setrlimit_failure_is_fail_closed(self):
        stack, calls = self._posix_stack(setrlimit_error=OSError("模拟系统调用失败"))
        with stack, self.assertRaises(OSError):
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [])

    def test_invalid_limit_is_refused_without_system_calls(self):
        for value in (0, -1, True, 1.5, "1024", None):
            with self.subTest(value=value):
                stack, calls = self._posix_stack()
                with stack, self.assertRaises(OSError):
                    pl.limit_process_memory(value)
                self.assertEqual(calls, [])

    def test_baseline_reader_rejects_bad_content(self):
        # 显式指向临时文件，避免 POSIX 主机上误读真实的 /proc/self/statm。
        with patch.object(pl, "_PROC_STATM_PATH", str(self.statm)), \
                patch.object(pl, "_PAGE_SIZE", self.page_size):
            self.statm.write_text("4096 100 100 1 0 0 0\n", encoding="ascii")
            self.assertEqual(pl._virtual_memory_bytes(), self.baseline)
            for content in ("", "not-a-number\n", "0 0 0 0\n", "-1 0 0 0\n"):
                with self.subTest(content=content):
                    self.statm.write_text(content, encoding="ascii")
                    self.assertIsNone(pl._virtual_memory_bytes())


class ProcessLimitIntegrationTests(unittest.TestCase):
    """真实 spawn 进程：隔离、限制生效与初始化失败拒绝执行。"""

    def setUp(self):
        self.frame = pd.DataFrame({"分类": ["甲", "甲", "乙"], "金额": [10.0, 20.0, 30.0]})

    def test_normal_query_runs_inside_limited_process(self):
        before = {p.pid for p in mp.active_children()}
        result = run_query(self.frame, 'SELECT COUNT(*) AS n, SUM("金额") AS s FROM uploaded_data')
        self.assertEqual(result.data.iloc[0].tolist(), [3, 60.0])
        self.assertFalse(result.truncated)
        self.assertEqual({p.pid for p in mp.active_children()}, before)

    def test_process_memory_limit_blocks_overgrowth(self):
        context = mp.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_limit_probe, args=(sender, 1024))
        try:
            process.start()
            sender.close()
            self.assertTrue(receiver.poll(30), "内存限制探测未及时返回")
            payload = receiver.recv()
        finally:
            receiver.close()
            if process.is_alive():
                process.terminate()
            process.join(2)
            process.close()
        self.assertEqual(payload[0], "ok", payload)
        self.assertTrue(payload[1], "操作系统未阻止超出增量上限的分配")
        if os.name != "nt":
            _tag, _limited, soft, hard, baseline = payload
            self.assertEqual(soft, hard, "软硬上限必须同时锁定")
            self.assertIsNotNone(baseline)
            self.assertGreater(soft, baseline)
            self.assertLessEqual(soft - baseline, 1024 * MB)
            self.assertGreater(soft - baseline, 0)

    def test_limit_initialization_failure_rejects_execution(self):
        before = {p.pid for p in mp.active_children()}
        with self.assertRaisesRegex(SQLAnalysisError, "拒绝执行"):
            run_query(self.frame, "SELECT COUNT(*) FROM uploaded_data",
                      replace(QueryLimits(), process_memory_mb=0))
        self.assertEqual({p.pid for p in mp.active_children()}, before)
        # 拒绝后不残留不可用状态，正常限制仍可执行。
        result = run_query(self.frame, "SELECT COUNT(*) AS n FROM uploaded_data")
        self.assertEqual(result.data.iloc[0, 0], 3)


if __name__ == "__main__":
    unittest.main()
