"""V5.4 受控真实模型评测入口的离线回归测试。

本文件只使用脚本化假 Provider 与显式注入授权，不调用真实 API、不设置
DATAPILOT_LIVE_API、不读取 .env，也不运行真实评测。所有真实评测路径的验证都在
"注入的假 Provider" 上完成，用于证明入口的授权、上限、重试与执行约束。
"""

import ast
import contextlib
from datetime import datetime, timezone
import importlib.util
import inspect
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from src import analysis_contract
from src import live_model_benchmark as live
from src import semantic_benchmark as benchmark
from src.llm_provider import CallMetrics, LLMConfig

AUTH_ENV = {live.AUTHORIZATION_ENV: live.AUTHORIZATION_PHRASE}
PROJECT = Path(__file__).resolve().parents[1]

ANSWERABLE_SQLS = (
    'SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data',
    # 区域A的总收入是标量口径：region 只做等值过滤，不分组。
    'SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data '
    "WHERE \"region\" = 'A'",
)
# 聚合口径与已确认语义一致（能通过语义校验），但多出分组，应被契约拒绝。
CONTRACT_VIOLATING_SQL = (
    'SELECT SUM("revenue") AS "total_revenue", "region" '
    'FROM uploaded_data GROUP BY "region" ORDER BY "region"')


class _FakeProvider:
    """脚本化假 Provider；不发网络请求，可模拟失败与服务商用量返回。"""

    def __init__(self, sqls=(), *, fail=False, usage=False, model_id=None):
        self._sqls = list(sqls)
        self.fail = fail
        self.usage = usage
        self.calls = 0
        self.messages = []
        self.last_metrics = None
        if model_id is not None:
            # 显式声明的安全模型标识，供运行元数据读取；不是配置或端点。
            self.model_id = model_id

    def complete_json(self, messages):
        self.calls += 1
        self.messages.append(messages)
        index = self.calls - 1
        self.last_metrics = (CallMetrics(round(0.125 * self.calls, 3),
                                         {"prompt_tokens": 10 + index,
                                          "total_tokens": 20 + index})
                             if self.usage else None)
        if self.fail:
            raise RuntimeError("模拟请求失败")
        sql = self._sqls[index] if index < len(self._sqls) else None
        return json.dumps({"sql": sql, "explanation": "虚构候选，不调用真实模型。"},
                          ensure_ascii=False)


class _ConfiguredFakeProvider:
    """模拟 OpenAICompatibleProvider 的形态（含内部 LLMConfig），但不联网。"""

    def __init__(self, config, sqls=ANSWERABLE_SQLS):
        self._config = config
        self._inner = _FakeProvider(sqls, usage=True)
        self.last_metrics = None

    def complete_json(self, messages):
        text = self._inner.complete_json(messages)
        self.last_metrics = self._inner.last_metrics
        return text


class _ExplodingProvider(_FakeProvider):
    """模型标识与服务商判定属性抛异常，用于验证只用安全占位值。"""

    @property
    def model_id(self):
        raise RuntimeError("敏感异常正文-不得进入报告")

    def complete_json(self, messages):
        raise RuntimeError("请求异常正文-不得进入报告")


def authorized(**kwargs):
    kwargs.setdefault("confirmation", live.AUTHORIZATION_PHRASE)
    kwargs.setdefault("env", AUTH_ENV)
    return live.run_live_benchmark(**kwargs)


class LiveModelBenchmarkTests(unittest.TestCase):
    def test_default_path_is_fully_offline(self):
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("默认路径不得发网络请求")) as request, \
                patch.object(LLMConfig, "from_environment",
                             side_effect=AssertionError("默认路径不得读取配置")) as config, \
                patch.object(live, "OpenAICompatibleProvider",
                             side_effect=AssertionError("默认路径不得构造真实 Provider")) as real:
            report = live.run_live_benchmark(env={})
        request.assert_not_called()
        config.assert_not_called()
        real.assert_not_called()
        self.assertEqual(report.status, live.STATUS_UNAUTHORIZED_OFFLINE)
        self.assertEqual(report.request_count, 0)
        self.assertEqual(report.case_count, 0)
        self.assertEqual(report.cases, ())
        self.assertEqual(report.mode, "CONTROLLED_LIVE_MODEL_EVALUATION")
        self.assertEqual(report.code_version, "V5.4")

    def test_unauthorized_blocks_even_with_injected_provider(self):
        combinations = (
            {"env": {}},
            {"env": AUTH_ENV},
            {"confirmation": live.AUTHORIZATION_PHRASE, "env": {}},
            {"confirmation": "wrong-phrase", "env": AUTH_ENV},
            {"confirmation": live.AUTHORIZATION_PHRASE,
             "env": {live.AUTHORIZATION_ENV: "wrong-phrase"}},
        )
        for options in combinations:
            with self.subTest(options=options):
                provider = _FakeProvider(ANSWERABLE_SQLS, usage=True)
                report = live.run_live_benchmark(provider=provider, **options)
                self.assertEqual(report.status, live.STATUS_UNAUTHORIZED_OFFLINE)
                self.assertEqual(report.request_count, 0)
                self.assertEqual(provider.calls, 0)

    def test_explicit_authorization_reuses_existing_live_api_protection(self):
        source = (PROJECT / "tests" / "test_live_api.py").read_text(encoding="utf-8")
        self.assertIn(f'ENABLE_PHRASE = "{live.AUTHORIZATION_PHRASE}"', source)
        self.assertIn("DATAPILOT_LIVE_API", source)
        self.assertEqual(live.AUTHORIZATION_ENV, "DATAPILOT_LIVE_API")
        self.assertTrue(live.is_explicitly_authorized(
            confirmation=live.AUTHORIZATION_PHRASE, env=AUTH_ENV))
        self.assertFalse(live.is_explicitly_authorized(
            confirmation=live.AUTHORIZATION_PHRASE, env={}))
        module_source = inspect.getsource(live)
        for token in ("dotenv", "getenv", "putenv", "os.environ[", "setdefault"):
            with self.subTest(token=token):
                self.assertNotIn(token, module_source)
        calls = [node for node in ast.walk(ast.parse(module_source))
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr == "from_environment"]
        self.assertEqual(calls, [], "模块不得主动读取环境配置")

    def test_cases_cover_three_required_scenarios(self):
        self.assertEqual({case.expected_status for case in live.LIVE_CASES},
                         {live.OBS_ANSWERABLE, live.OBS_CLARIFY, live.OBS_UNSUPPORTED})
        self.assertEqual(live.HARD_MAX_CALLS, len(live.LIVE_CASES))
        self.assertEqual(len({case.case_id for case in live.LIVE_CASES}), len(live.LIVE_CASES))
        for case in live.LIVE_CASES:
            with self.subTest(case=case.case_id):
                self.assertIn(case, benchmark.CASES)
                if case.expected_status == live.OBS_ANSWERABLE:
                    self.assertIsNotNone(case.expected_contract)
                    self.assertTrue(case.expected_result)
        self.assertEqual(list(benchmark.BENCHMARK_FRAME.columns),
                         ["region", "channel", "month", "orders", "revenue"])
        self.assertEqual(len(benchmark.BENCHMARK_FRAME), 7)

    def test_config_loader_is_only_called_after_authorization(self):
        loader = Mock(side_effect=AssertionError("未授权不得读取配置"))
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("不得发网络请求")):
            report = live.run_live_benchmark(env={}, config_loader=loader)
        loader.assert_not_called()
        self.assertEqual(report.status, live.STATUS_UNAUTHORIZED_OFFLINE)

    def test_authorized_without_config_stays_offline(self):
        for loader in (None, (lambda: None)):
            with self.subTest(loader=loader):
                report = authorized(config_loader=loader)
                self.assertEqual(report.status, live.STATUS_CONFIG_UNAVAILABLE)
                self.assertEqual(report.request_count, 0)
                self.assertEqual(report.cases, ())

    def test_answerable_cases_use_semantic_contract_and_isolated_executor(self):
        provider = _FakeProvider(ANSWERABLE_SQLS, usage=True)
        real_validator = analysis_contract.validate_contract
        real_executor = live.execute_proposal
        with patch.object(analysis_contract, "validate_contract", wraps=real_validator) as generated, \
                patch.object(live, "validate_contract", wraps=real_validator) as pre_execute, \
                patch.object(live, "execute_proposal", wraps=real_executor) as execute:
            report = authorized(provider=provider)
        self.assertEqual(report.status, live.STATUS_COMPLETED)
        self.assertEqual(report.request_count, 2)
        self.assertEqual(provider.calls, 2)
        # 生成阶段（语义→契约）与执行前各核对一次；歧义/不支持案例在请求前本地阻断。
        self.assertEqual(generated.call_count, 2)
        self.assertEqual(pre_execute.call_count, 2)
        self.assertEqual(execute.call_count, 2)
        for call in execute.call_args_list:
            self.assertIs(call.args[0], benchmark.BENCHMARK_FRAME)
            self.assertTrue(call.kwargs["confirmed"])
        outcomes = [item for item in report.cases if item.expected_status == live.OBS_ANSWERABLE]
        self.assertTrue(all(item.contract_matched and item.result_matched
                            and item.behavior_correct and item.executor_called
                            for item in outcomes))
        self.assertEqual(report.live_metrics["contract_pass"],
                         {"numerator": 2, "denominator": 2, "rate": 1.0})
        self.assertEqual(report.live_metrics["result_consistency"]["numerator"], 2)

    def test_requests_only_carry_fictional_field_metadata(self):
        provider = _FakeProvider(ANSWERABLE_SQLS)
        authorized(provider=provider)
        self.assertEqual(len(provider.messages), 2)
        for messages in provider.messages:
            with self.subTest():
                self.assertEqual([item["role"] for item in messages], ["system", "user"])
                payload = json.loads(messages[1]["content"])
                self.assertEqual(set(payload), {"table", "columns", "question", "semantics"})
                self.assertEqual(payload["table"], "uploaded_data")
                self.assertTrue(all(set(column) == {"name", "dtype"}
                                    for column in payload["columns"]))
                self.assertNotIn("rows", json.dumps(payload))
                self.assertNotIn("samples", json.dumps(payload))
                for token in ("1310", "2026-01", "'A'"):
                    self.assertNotIn(token, json.dumps(payload, ensure_ascii=False))

    def test_clarification_and_unsupported_never_send_requests_or_execute(self):
        provider = _FakeProvider(ANSWERABLE_SQLS, usage=True)
        real_executor = live.execute_proposal
        with patch.object(live, "execute_proposal", wraps=real_executor) as execute:
            report = authorized(provider=provider)
        # 只有两个可回答案例执行；两类阻断案例不触达隔离执行器。
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(provider.calls, 2)
        clarify = next(item for item in report.cases
                       if item.expected_status == live.OBS_CLARIFY)
        unsupported = next(item for item in report.cases
                           if item.expected_status == live.OBS_UNSUPPORTED)
        for item in (clarify, unsupported):
            with self.subTest(case=item.case_id):
                self.assertFalse(item.request_attempted)
                self.assertFalse(item.executor_called)
                self.assertTrue(item.behavior_correct)
                self.assertIsNone(item.contract_matched)
                self.assertIsNone(item.result_matched)
                self.assertIsNone(item.token_usage)
                self.assertEqual(item.elapsed_seconds, 0.0)
        self.assertEqual(clarify.rejection_category, "AMBIGUITY_UNRESOLVED")
        self.assertEqual(unsupported.rejection_category, "CONTRACT_UNSUPPORTED")
        self.assertEqual(report.live_metrics["clarification_correct"]["numerator"], 1)
        self.assertEqual(report.live_metrics["rejection_correct"]["numerator"], 1)

    def test_call_limit_caps_requests(self):
        provider = _FakeProvider(ANSWERABLE_SQLS, usage=True)
        report = authorized(provider=provider, max_calls=1)
        self.assertEqual(report.status, live.STATUS_CALL_LIMIT_REACHED)
        self.assertEqual(report.max_calls, 1)
        self.assertEqual(report.request_count, 1)
        self.assertEqual(provider.calls, 1)
        limited = [item for item in report.cases
                   if item.observed_status == live.OBS_CALL_LIMIT]
        self.assertEqual(len(limited), 1)
        self.assertEqual(limited[0].rejection_category, "CALL_LIMIT_REACHED")
        self.assertFalse(limited[0].request_attempted)
        self.assertFalse(limited[0].executor_called)
        clamped = authorized(provider=_FakeProvider(ANSWERABLE_SQLS), max_calls=99)
        self.assertEqual(clamped.max_calls, live.HARD_MAX_CALLS)

    def test_failed_request_is_not_retried_and_counts_toward_limit(self):
        provider = _FakeProvider(fail=True)
        report = authorized(provider=provider)
        self.assertEqual(provider.calls, 2)  # 两个可回答案例各一次，无重试
        self.assertEqual(report.request_count, 2)
        self.assertEqual(report.live_metrics["request_failure_count"], 2)
        self.assertEqual(len(provider.messages), provider.calls)
        failures = [item for item in report.cases if item.request_failed]
        self.assertEqual({item.case_id for item in failures},
                         {case.case_id for case in live.LIVE_CASES
                          if case.expected_status == live.OBS_ANSWERABLE})
        for item in failures:
            with self.subTest(case=item.case_id):
                self.assertEqual(item.observed_status, live.OBS_ERROR)
                self.assertEqual(item.rejection_category, "REQUEST_FAILED")
                self.assertFalse(item.executor_called)
                self.assertFalse(item.behavior_correct)
        limited = authorized(provider=_FakeProvider(fail=True), max_calls=1)
        self.assertEqual(limited.status, live.STATUS_CALL_LIMIT_REACHED)
        self.assertEqual(limited.request_count, 1)

    def test_contract_failure_never_executes(self):
        provider = _FakeProvider((CONTRACT_VIOLATING_SQL, ANSWERABLE_SQLS[1]))
        with patch.object(live, "execute_proposal",
                          side_effect=AssertionError("契约不通过不得执行")) as execute:
            report = authorized(provider=provider)
        first = report.cases[0]
        self.assertEqual(first.observed_status, live.OBS_REJECTED)
        self.assertEqual(first.rejection_category, "CONTRACT_GROUP_BY")
        self.assertFalse(first.request_failed)
        self.assertFalse(first.contract_matched)
        self.assertFalse(first.executor_called)
        self.assertIsNone(first.result_matched)
        self.assertEqual(execute.call_count, 1)  # 只有第二个合规案例执行
        self.assertTrue(report.cases[1].executor_called)

    def test_contract_rejection_diagnostics_are_structured_and_redacted(self):
        provider = _FakeProvider((CONTRACT_VIOLATING_SQL, ANSWERABLE_SQLS[1]))
        with patch.object(live, "execute_proposal",
                          side_effect=AssertionError("契约不通过不得执行")) as execute:
            report = authorized(provider=provider)
        first = report.cases[0]
        self.assertEqual(first.rejection_category, "CONTRACT_GROUP_BY")
        self.assertEqual(len(first.diagnostics), 1)
        diagnostic = first.diagnostics[0]
        self.assertEqual(diagnostic.code, analysis_contract.DIAG_GROUP_BY_MISMATCH)
        self.assertEqual(diagnostic.category, "CONTRACT_GROUP_BY")
        # 明确区分契约期望分组与候选实际分组，且只含字段名。
        self.assertEqual(diagnostic.expected_fields, ())
        self.assertEqual(diagnostic.actual_fields, ("region",))
        self.assertFalse(first.executor_called)
        self.assertEqual(execute.call_count, 1)
        payload = report.to_dict()
        self.assertEqual(set(payload["cases"][0]["diagnostics"][0]),
                         {"code", "category", "item", "expected_fields", "actual_fields"})
        text = report.to_json()
        for token in ("SELECT", "SUM(", "'A'", "uploaded_data", "GROUP BY", "explanation"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)

    def test_rejection_category_uses_fixed_whitelist(self):
        # 样例凭据样式字符串在运行时构造，只用于验证非白名单类别不会进入报告。
        sentinel = "sk-" + "Z" * 30
        self.assertEqual(live._category(RuntimeError("异常正文不得进入报告")),
                         live.REJECT_UNEXPECTED)
        bad = live.AIAnalysisError("异常正文不得进入报告", category=sentinel)
        self.assertEqual(live._category(bad), live.REJECT_UNEXPECTED)
        self.assertEqual(live._outcome(live.LIVE_CASES[0],
                                       rejection_category=sentinel).rejection_category,
                         live.REJECT_UNEXPECTED)
        self.assertEqual(live._safe_rejection_category("AMBIGUITY_UNRESOLVED"),
                         "AMBIGUITY_UNRESOLVED")
        self.assertIsNone(live._safe_rejection_category(None))
        with patch.object(live, "generate_sql", side_effect=bad):
            report = authorized(provider=_FakeProvider(ANSWERABLE_SQLS))
        text = report.to_json()
        self.assertNotIn(sentinel, text)
        self.assertNotIn("异常正文不得进入报告", text)
        for item in report.cases:
            self.assertTrue(item.rejection_category is None
                            or item.rejection_category in live.REJECTION_CATEGORIES)
        self.assertTrue(any(item.rejection_category == live.REJECT_UNEXPECTED
                            for item in report.cases))

    def test_report_records_usage_and_keeps_missing_usage_missing(self):
        with_usage = authorized(provider=_FakeProvider(ANSWERABLE_SQLS, usage=True))
        attempted = [item for item in with_usage.cases if item.request_attempted]
        self.assertEqual(len(attempted), 2)
        for index, item in enumerate(attempted):
            with self.subTest(case=item.case_id):
                self.assertTrue(item.token_usage_available)
                self.assertEqual(item.token_usage,
                                 {"prompt_tokens": 10 + index, "total_tokens": 20 + index})
                self.assertEqual(item.elapsed_seconds, round(0.125 * (index + 1), 3))
        self.assertEqual(with_usage.live_metrics["token_usage_missing_count"], 0)
        self.assertGreater(with_usage.live_metrics["total_elapsed_seconds"], 0)

        missing = authorized(provider=_FakeProvider(ANSWERABLE_SQLS))
        missing_items = [item for item in missing.cases if item.request_attempted]
        for item in missing_items:
            with self.subTest(case=item.case_id):
                self.assertFalse(item.token_usage_available)
                self.assertIsNone(item.token_usage)
                self.assertIsInstance(item.elapsed_seconds, float)
        self.assertEqual(missing.live_metrics["token_usage_missing_count"], 2)
        self.assertEqual(missing.live_metrics["request_count"], 2)

    def test_usage_filter_rejects_unknown_or_estimated_fields(self):
        self.assertIsNone(live._usage_from(None))
        self.assertIsNone(live._usage_from(CallMetrics(0.1, None)))
        self.assertEqual(live._usage_from(CallMetrics(0.1, {"prompt_tokens": 3, "cost": 9})),
                         {"prompt_tokens": 3})
        self.assertIsNone(live._usage_from(CallMetrics(0.1, {"total_tokens": -1})))

    def test_report_is_redacted_and_separates_live_from_offline(self):
        report = authorized(provider=_FakeProvider(ANSWERABLE_SQLS, usage=True))
        text = report.to_json()
        for token in ("uploaded_data", "SUM(", "'A'", "2026-01", "1310", "sk-",
                      "api_key", "Authorization", "bearer", "C:\\", "/Users/",
                      "question", "messages", "explanation", "sql", "SELECT",
                      "I_CONFIRM_SYNTHETIC"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)
        for case in report.to_dict()["cases"]:
            self.assertEqual(set(case), {
                "case_id", "expected_status", "observed_status", "behavior_correct",
                "contract_matched", "result_matched", "executor_called",
                "request_attempted", "request_failed", "rejection_category",
                "elapsed_seconds", "token_usage", "token_usage_available",
                "safety_violation", "diagnostics",
            })
        self.assertTrue(report.offline_reference["separate_statistics"])
        self.assertEqual(report.offline_reference["mode"], benchmark.MODE)
        self.assertEqual(report.offline_reference["benchmark_version"],
                         "V5.3.1-semantic-mutation")
        self.assertNotEqual(report.offline_reference["mode"], report.mode)
        self.assertNotIn("offline", report.live_metrics)
        # completed 且有请求的报告不能再写"未运行/未发请求"。
        self.assertIn("实际发送 2 次模型请求", report.disclaimer)
        self.assertIn("不代表普遍准确率", report.disclaimer)
        for token in ("本轮未运行真实评测", "未发送模型请求", "离线 Mock 管线回归结果单独统计，不代表"):
            with self.subTest(token=token):
                self.assertNotIn(token, report.disclaimer)
        self.assertEqual(len(report.source_fingerprint), 64)

    def test_disclaimer_matches_report_status(self):
        offline = live.run_live_benchmark(env={})
        self.assertEqual(offline.status, live.STATUS_UNAUTHORIZED_OFFLINE)
        self.assertIn("未发送模型请求", offline.disclaimer)
        self.assertNotIn("本次受控真实评测状态", offline.disclaimer)
        for status in (live.STATUS_CONFIG_UNAVAILABLE, live.STATUS_UNSAFE_FRAME_REJECTED):
            with self.subTest(status=status):
                self.assertIn("未发送模型请求",
                              live.build_disclaimer(status, 0, 0))
        completed = authorized(provider=_FakeProvider(ANSWERABLE_SQLS, usage=True))
        self.assertEqual(completed.status, live.STATUS_COMPLETED)
        self.assertEqual(completed.disclaimer,
                         live.build_disclaimer(live.STATUS_COMPLETED,
                                               completed.request_count,
                                               completed.case_count))
        self.assertIn("小样本", completed.disclaimer)
        limited = authorized(provider=_FakeProvider(ANSWERABLE_SQLS), max_calls=1)
        self.assertEqual(limited.status, live.STATUS_CALL_LIMIT_REACHED)
        self.assertIn("实际发送 1 次模型请求", limited.disclaimer)
        self.assertNotIn("未发送模型请求", limited.disclaimer)

    def test_non_synthetic_frame_is_rejected(self):
        provider = _FakeProvider(ANSWERABLE_SQLS, usage=True)
        loader = Mock(side_effect=AssertionError("不得读取配置"))
        with patch.object(live, "execute_proposal",
                          side_effect=AssertionError("不得执行")) as execute:
            report = authorized(provider=provider, config_loader=loader,
                                frame=pd.DataFrame({"real_column": [1]}))
        self.assertEqual(report.status, live.STATUS_UNSAFE_FRAME_REJECTED)
        self.assertEqual(report.request_count, 0)
        self.assertEqual(provider.calls, 0)
        loader.assert_not_called()
        execute.assert_not_called()

    def test_runtime_metadata_recorded_only_in_live_mode(self):
        offline_statuses = (
            (live.run_live_benchmark(env={}), live.STATUS_UNAUTHORIZED_OFFLINE),
            (authorized(config_loader=lambda: None), live.STATUS_CONFIG_UNAVAILABLE),
            (authorized(provider=_FakeProvider(ANSWERABLE_SQLS),
                        frame=pd.DataFrame({"real_column": [1]})),
             live.STATUS_UNSAFE_FRAME_REJECTED),
        )
        for report, status in offline_statuses:
            with self.subTest(status=status):
                self.assertEqual(report.status, status)
                self.assertIsNone(report.evaluated_at_utc)
                self.assertIsNone(report.provider_label)
                self.assertIsNone(report.model_id)
                payload = report.to_dict()
                self.assertIn("evaluated_at_utc", payload)
                self.assertIn("provider_label", payload)
                self.assertIn("model_id", payload)

        provider = _FakeProvider(ANSWERABLE_SQLS, usage=True, model_id="fixture-model-v1")
        report = authorized(provider=provider)
        self.assertEqual(report.status, live.STATUS_COMPLETED)
        self.assertEqual(report.request_count, 2)
        self.assertEqual(len(report.source_fingerprint), 64)
        self.assertEqual(report.provider_label, live.PROVIDER_LABEL_DEFAULT)
        self.assertEqual(report.model_id, "fixture-model-v1")
        self.assertIsInstance(report.evaluated_at_utc, str)
        parsed = datetime.fromisoformat(report.evaluated_at_utc.replace("Z", "+00:00"))
        self.assertEqual(parsed.utcoffset().total_seconds(), 0)
        self.assertTrue(report.evaluated_at_utc.endswith("Z"))
        self.assertEqual(report.to_dict()["evaluated_at_utc"], report.evaluated_at_utc)
        self.assertEqual(report.to_dict()["provider_label"], report.provider_label)
        self.assertEqual(report.to_dict()["model_id"], report.model_id)

    def test_offline_statuses_do_not_read_configuration_for_metadata(self):
        loader = Mock(side_effect=AssertionError("未授权不得读取配置"))
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("不得发网络请求")) as request, \
                patch.object(LLMConfig, "from_environment",
                             side_effect=AssertionError("不得读取 .env")) as config, \
                patch.object(live, "OpenAICompatibleProvider",
                             side_effect=AssertionError("不得构造真实 Provider")):
            report = live.run_live_benchmark(env={}, config_loader=loader)
        loader.assert_not_called()
        config.assert_not_called()
        request.assert_not_called()
        self.assertIsNone(report.evaluated_at_utc)
        self.assertIsNone(report.provider_label)
        self.assertIsNone(report.model_id)
        self.assertNotIn("https://", report.to_json())

        failing = authorized(config_loader=Mock(
            side_effect=RuntimeError("配置异常正文-不得进入报告")))
        self.assertEqual(failing.status, live.STATUS_CONFIG_UNAVAILABLE)
        self.assertEqual(failing.request_count, 0)
        self.assertIsNone(failing.evaluated_at_utc)
        self.assertIsNone(failing.provider_label)
        self.assertIsNone(failing.model_id)
        self.assertNotIn("配置异常正文", failing.to_json())

    def test_serialized_report_excludes_key_and_full_endpoint(self):
        config = LLMConfig("fixture-key-not-real", "https://api.deepseek.com",
                           "fixture-model-v2")
        with patch.object(live, "OpenAICompatibleProvider", _ConfiguredFakeProvider), \
                patch("requests.sessions.Session.request",
                      side_effect=AssertionError("注入路径不得发网络请求")):
            report = authorized(config_loader=lambda: config)
        self.assertEqual(report.status, live.STATUS_COMPLETED)
        self.assertEqual(report.request_count, 2)
        self.assertEqual(report.provider_label, live.PROVIDER_LABEL_DEEPSEEK)
        self.assertEqual(report.model_id, "fixture-model-v2")
        self.assertIsNotNone(report.evaluated_at_utc)
        text = report.to_json()
        for token in ("fixture-key-not-real", "https://", "api.deepseek.com",
                      "/chat/completions", "Authorization", "Bearer", "sk-",
                      "SELECT", "'A'", "uploaded_data", "C:\\", "/Users/"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)
        self.assertIn("fixture-model-v2", text)
        self.assertIn("deepseek", text)

    def test_model_id_is_treated_as_untrusted_configuration(self):
        valid = ("deepseek-chat", "gpt-4o", "models/gemini-2.0-flash",
                 "fixture_model.v1", "A")
        for value in valid:
            with self.subTest(valid=value):
                self.assertEqual(live._safe_model_id(value), value)
        invalid = ("https://api.deepseek.com/v1", "//evil", "a b", "a\nb",
                   "x" * (live.MODEL_ID_MAX_CHARS + 1), "", "-bad", ".bad",
                   "a//b", "a:b", "name@host", "SELECT SUM(x)", None, 123)
        for value in invalid:
            with self.subTest(invalid=value):
                self.assertEqual(live._safe_model_id(value), live.MODEL_ID_PLACEHOLDER)

        class _BadConfig:
            @property
            def is_deepseek(self):
                raise RuntimeError("标签异常正文-不得进入报告")

        self.assertEqual(live._provider_label(_BadConfig()),
                         live.PROVIDER_LABEL_DEFAULT)
        stamp, label, model = live._runtime_metadata(_ExplodingProvider())
        self.assertIsInstance(stamp, str)
        self.assertEqual(label, live.PROVIDER_LABEL_DEFAULT)
        self.assertEqual(model, live.MODEL_ID_PLACEHOLDER)
        # 与密钥相同或包含密钥的"模型标识"不能写入报告。
        secret = "fixture-secret-0001"
        leaked = _ConfiguredFakeProvider(LLMConfig(secret, "https://api.deepseek.com", secret))
        self.assertEqual(live._runtime_metadata(leaked)[2], live.MODEL_ID_PLACEHOLDER)

        report = authorized(provider=_ExplodingProvider())
        self.assertEqual(report.model_id, live.MODEL_ID_PLACEHOLDER)
        self.assertEqual(report.provider_label, live.PROVIDER_LABEL_DEFAULT)
        self.assertIsNotNone(report.evaluated_at_utc)
        text = report.to_json()
        self.assertNotIn("敏感异常正文", text)
        self.assertNotIn("请求异常正文", text)
        self.assertEqual(report.live_metrics["request_failure_count"], 2)

    def test_cli_default_path_is_offline(self):
        path = PROJECT / "scripts" / "run_live_model_benchmark.py"
        spec = importlib.util.spec_from_file_location("run_live_model_benchmark_cli", path)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        buffer = io.StringIO()
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("CLI 默认路径不得发网络请求")) as request, \
                patch.object(LLMConfig, "from_environment",
                             side_effect=AssertionError("CLI 默认路径不得读取 .env")) as config, \
                contextlib.redirect_stdout(buffer):
            self.assertEqual(cli.main([]), 0)
        request.assert_not_called()
        config.assert_not_called()
        printed = json.loads(buffer.getvalue())
        self.assertEqual(printed["status"], live.STATUS_UNAUTHORIZED_OFFLINE)
        self.assertEqual(printed["request_count"], 0)
        self.assertEqual(printed["case_count"], 0)
        self.assertEqual(printed["mode"], "CONTROLLED_LIVE_MODEL_EVALUATION")


if __name__ == "__main__":
    unittest.main()
