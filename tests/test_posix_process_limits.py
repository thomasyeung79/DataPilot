"""POSIX 进程内存限制回归：正常查询、限制生效、初始化失败关闭。

Windows 仍由 Job Object 内核强制限制提交内存；POSIX 不再用 RLIMIT_AS 限制
虚拟地址空间（Linux 上 VMS 与真实内存用量脱节），改由父进程按 VmRSS 监控并
强制回收。POSIX 分支逻辑用注入模块做单元级验证，真实限制只在独立进程中验证。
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
from src import sql_analysis as sa
from src.sql_analysis import QueryLimits, SQLAnalysisError, run_query

MB = 1024 * 1024


def _windows_memory_probe(sender, megabytes):
    """确认 Windows Job Object 阻止超出提交内存上限的分配。"""
    try:
        handle = pl.limit_process_memory(megabytes)
        _ = handle
        try:
            allocation = bytearray((megabytes + 512) * MB)
            del allocation
            limited = False
        except MemoryError:
            limited = True
        sender.send(limited)
    except Exception as exc:
        sender.send(("error", type(exc).__name__))
    finally:
        sender.close()


class PosixLimitLogicTests(unittest.TestCase):
    """模拟 POSIX 平台，锁定"不设 VMS 上限 + 自检失败关闭"语义。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.status = Path(self.temp.name) / "status"
        self.status.write_text("Name:\tpython\nVmRSS:\t   12345 kB\n", encoding="ascii")

    def tearDown(self):
        self.temp.cleanup()

    def _posix_stack(self, status_path):
        stack = ExitStack()
        calls = []
        fake = types.SimpleNamespace(
            RLIMIT_AS=9, RLIM_INFINITY=-1,
            getrlimit=lambda key: (-1, -1),
            setrlimit=lambda key, value: calls.append((key, value)),
        )
        stack.enter_context(patch.object(pl, "_is_windows", return_value=False))
        stack.enter_context(patch.dict(sys.modules, {"resource": fake}))
        stack.enter_context(patch.object(pl, "_PROC_SELF_STATUS", str(status_path)))
        return stack, calls

    def test_posix_does_not_set_vms_limit(self):
        stack, calls = self._posix_stack(self.status)
        with stack:
            self.assertIsNone(pl.limit_process_memory(1024))
        self.assertEqual(calls, [], "POSIX 不应设置 RLIMIT_AS")

    def test_refuses_when_status_unreadable(self):
        stack, calls = self._posix_stack(Path(self.temp.name) / "missing-status")
        with stack, self.assertRaisesRegex(OSError, "无法建立 POSIX 内存监控基线"):
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [])

    def test_refuses_when_rss_field_missing(self):
        self.status.write_text("Name:\tpython\n", encoding="ascii")
        stack, calls = self._posix_stack(self.status)
        with stack, self.assertRaisesRegex(OSError, "无法读取进程内存状态"):
            pl.limit_process_memory(1024)
        self.assertEqual(calls, [])

    def test_invalid_limit_is_refused_without_system_calls(self):
        for value in (0, -1, True, 1.5, "1024", None):
            with self.subTest(value=value):
                stack, calls = self._posix_stack(self.status)
                with stack, self.assertRaises(OSError):
                    pl.limit_process_memory(value)
                self.assertEqual(calls, [])

    def test_rss_reader_handles_missing_process(self):
        self.assertIsNone(sa._rss_bytes(99999999))


class ProcessLimitIntegrationTests(unittest.TestCase):
    """真实 spawn 进程：隔离、监控生效与初始化失败拒绝执行。"""

    def setUp(self):
        self.frame = pd.DataFrame({"分类": ["甲", "甲", "乙"], "金额": [10.0, 20.0, 30.0]})

    def test_normal_query_runs_inside_limited_process(self):
        before = {p.pid for p in mp.active_children()}
        result = run_query(self.frame, 'SELECT COUNT(*) AS n, SUM("金额") AS s FROM uploaded_data')
        self.assertEqual(result.data.iloc[0].tolist(), [3, 60.0])
        self.assertFalse(result.truncated)
        self.assertEqual({p.pid for p in mp.active_children()}, before)

    def test_limit_initialization_failure_rejects_execution(self):
        # 非法上限下 Windows 由子进程自检失败关闭，POSIX 由父进程监控先行
        # 拒绝；两条路径都不得执行查询。
        before = {p.pid for p in mp.active_children()}
        with self.assertRaisesRegex(SQLAnalysisError, "拒绝执行|内存超过限制|初始化失败"):
            run_query(self.frame, "SELECT COUNT(*) FROM uploaded_data",
                      replace(QueryLimits(), process_memory_mb=0))
        self.assertEqual({p.pid for p in mp.active_children()}, before)
        result = run_query(self.frame, "SELECT COUNT(*) AS n FROM uploaded_data")
        self.assertEqual(result.data.iloc[0, 0], 3)

    @unittest.skipUnless(os.name == "nt", "需要 Windows Job Object")
    def test_windows_job_object_blocks_overgrowth(self):
        context = mp.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_windows_memory_probe, args=(sender, 1024))
        try:
            process.start()
            sender.close()
            self.assertTrue(receiver.poll(30), "内存限制探测未及时返回")
            self.assertTrue(receiver.recv(), "Job Object 未阻止超限分配")
        finally:
            receiver.close()
            if process.is_alive():
                process.terminate()
            process.join(2)
            process.close()

    @unittest.skipUnless(os.name != "nt", "需要 POSIX /proc 内存监控")
    def test_rss_monitor_terminates_over_limit_process(self):
        before = {p.pid for p in mp.active_children()}
        with patch("src.sql_analysis._rss_bytes", return_value=2 * 1024 * MB), \
                patch("src.sql_analysis._POLL_INTERVAL", 0.0):
            with self.assertRaisesRegex(SQLAnalysisError, "内存超过限制"):
                run_query(self.frame, "SELECT COUNT(*) FROM uploaded_data")
        self.assertEqual({p.pid for p in mp.active_children()}, before)


if __name__ == "__main__":
    unittest.main()
