"""Agent 语义接入的离线回归测试：Mock Provider，不调用真实模型或 API。"""

import json
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from src.agent_report import local_summary
from src.agent_runner import AgentError, AgentRunner, AgentState
from src.agent_semantic import (build_agent_semantic, semantic_step_evidence,
                                step_ambiguities, with_choices)
from src.ai_analysis import AIAnalysisError, encode_json
from src.llm_provider import RequestBudget
from src.semantic_v5 import EXAMPLE_SEMANTIC_JSON, SemanticError, parse_semantic_config
from src.sql_analysis import QueryResult

FRAME = pd.DataFrame({
    "location": ["A", "A", "B", "B"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02"],
    "income": [100, 300, 200, 80],
    "hours": [2, 10, 4, 4],
})
GOAL = "按地点统计总收入"
CHOICES = {"metric": "metric:total_income"}
OK_SQL = 'SELECT "location", SUM("income") AS "total_income" FROM uploaded_data GROUP BY "location"'


def plan_json(question="按地点统计总收入"):
    return json.dumps({"steps": [{"title": "统计收入", "question": question}]}, ensure_ascii=False)


def sql_json(text=OK_SQL):
    return json.dumps({"sql": text, "explanation": "使用已确认的收入合计口径"}, ensure_ascii=False)


def two_bucket_config():
    raw = json.loads(EXAMPLE_SEMANTIC_JSON)
    raw["fields"]["year"] = {"business_name": "年份", "meaning": "已有年份字段",
                             "role": "date", "unit": "", "default_aggregation": "NONE"}
    raw["time_buckets"]["按年"] = "year"
    frame = FRAME.assign(year=["2026"] * len(FRAME))
    return parse_semantic_config(json.dumps(raw, ensure_ascii=False), frame), frame


class AgentSemanticTests(unittest.TestCase):
    def setUp(self):
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, FRAME)
        self.context = build_agent_semantic(self.config, "demo", GOAL, CHOICES)
        self.provider = Mock()
        self.provider.last_metrics = None
        self.provider.complete_json.side_effect = [plan_json(), sql_json()]
        self.budget = RequestBudget()

    def runner(self, *, context=None, provider=None):
        return AgentRunner(FRAME, "demo", GOAL, provider or self.provider, RequestBudget(),
                           semantic=context if context is not None else self.context)

    def ready(self, runner=None):
        runner = runner or self.runner()
        runner.plan(dataset_id="demo", command_id="plan", confirmed=True)
        return runner

    def approve(self, runner, **kwargs):
        runner.approve_plan(dataset_id="demo", command_id="approve", confirmed=True, **kwargs)

    def test_metadata_only_contains_confirmed_semantics(self):
        payload = self.context.metadata()
        self.assertEqual(set(payload), {"fields", "metrics", "time_buckets", "confirmed"})
        self.assertEqual(payload["confirmed"]["metric"], "total_income")
        self.assertIn("收入", encode_json(payload))
        text = encode_json(payload)
        for value in ("2026-01", "100", "300", "uploaded_data.csv", "样本"):
            self.assertNotIn(value, text)
        self.assertLessEqual(len(self.context.metadata_json.encode("utf-8")), 8 * 1024)
        messages = self.runner().preview_plan(dataset_id="demo")
        sent = json.loads(messages[1]["content"])
        self.assertEqual(set(sent["semantics"]), set(payload))
        self.assertNotIn("rows", sent)
        self.assertNotIn("samples", sent)

    def test_unresolved_goal_ambiguity_blocks_before_creating_context(self):
        with self.assertRaises(SemanticError) as raised:
            build_agent_semantic(self.config, "demo", GOAL, {})
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")
        with self.assertRaises(AgentError):
            AgentRunner(FRAME, "demo", GOAL, self.provider, RequestBudget(),
                        semantic=object())
        self.provider.complete_json.assert_not_called()

    def test_step_ambiguity_blocks_approval_and_model_request(self):
        config, frame = two_bucket_config()
        context = build_agent_semantic(config, "demo", GOAL, CHOICES)
        pending = step_ambiguities(context, "按时间统计总收入")
        self.assertTrue(any(item.id == "time" for item in pending))
        self.provider.complete_json.side_effect = [plan_json("按时间统计总收入"), sql_json()]
        runner = AgentRunner(frame, "demo", GOAL, self.provider, RequestBudget(), semantic=context)
        runner.plan(dataset_id="demo", command_id="plan", confirmed=True)
        with self.assertRaises(AgentError) as raised:
            self.approve(runner)
        self.assertIn("未确认的业务口径", str(raised.exception))
        self.assertEqual(self.provider.complete_json.call_count, 1)
        self.approve(runner, semantic_choices={"time": "time:按月"})
        self.assertEqual(runner.snapshot().state, AgentState.PLANNED)

    def test_semantic_change_invalidates_old_plan_and_approval(self):
        old = self.ready()
        self.approve(old)
        old_draft = old.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        old_id = old_draft.proposal_id
        self.assertIsNotNone(old.semantic_context().binding)

        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["fields"]["income"]["business_name"] = "营业收入"
        changed = parse_semantic_config(json.dumps(raw, ensure_ascii=False), FRAME)
        new_context = build_agent_semantic(changed, "demo", GOAL, CHOICES)
        self.assertNotEqual(new_context.binding, self.context.binding)
        self.assertNotEqual(with_choices(self.context, {"metric": "metric:avg_income"}).binding,
                            self.context.binding)

        provider = Mock()
        provider.last_metrics = None
        provider.complete_json.side_effect = [plan_json(), sql_json()]
        fresh = AgentRunner(FRAME, "demo", GOAL, provider, RequestBudget(), semantic=new_context)
        self.assertNotEqual(fresh.snapshot().semantic_binding, old.snapshot().semantic_binding)
        fresh.plan(dataset_id="demo", command_id="plan", confirmed=True)
        self.approve(fresh)
        fresh_draft = fresh.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        self.assertNotEqual(fresh_draft.proposal_id, old_id)
        with self.assertRaises(AgentError):
            fresh.execute_step(dataset_id="demo", command_id="stale", proposal_id=old_id,
                               confirmed=True)

    def test_sql_must_match_confirmed_metric_and_fields_via_ast(self):
        for bad_sql, expected in (
            ('SELECT "location", AVG("income") AS "total_income" FROM uploaded_data GROUP BY "location"',
             "SQL_SEMANTIC_MISMATCH"),
            ('SELECT "location", SUM("unknown") AS "total_income" FROM uploaded_data GROUP BY "location"',
             "SQL_FIELD_ERROR"),
        ):
            with self.subTest(sql=bad_sql):
                provider = Mock()
                provider.last_metrics = None
                provider.complete_json.side_effect = [plan_json(), sql_json(bad_sql)]
                runner = self.runner(provider=provider)
                self.ready(runner)
                self.approve(runner)
                with patch("src.agent_tools.execute_proposal", side_effect=AssertionError("不应执行")):
                    with self.assertRaises(AgentError):
                        runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
                self.assertEqual(runner.snapshot().failure_detail.category, expected)
                self.assertIsNone(runner.snapshot().proposal)

    def test_execution_and_evidence_keep_confirmed_caliber(self):
        sql = OK_SQL.replace('GROUP BY "location"', 'WHERE "location" = \'A\' GROUP BY "location"')
        self.provider.complete_json.side_effect = [plan_json(), sql_json(sql)]
        runner = self.runner()
        self.ready(runner)
        self.approve(runner)
        draft = runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        result = QueryResult(pd.DataFrame({"location": ["A"], "total_income": [400]}), False)
        with patch("src.agent_tools.execute_proposal", return_value=result):
            done = runner.execute_step(dataset_id="demo", command_id="execute",
                                       proposal_id=draft.proposal_id, confirmed=True)
        self.assertEqual(done.state, AgentState.COMPLETED)
        evidence = semantic_step_evidence(sql, self.context)
        self.assertIn("income", evidence["fields"])
        self.assertTrue(any('"location"' in item for item in evidence["filters"]))
        self.assertIn("SUM", evidence["aggregation"])
        self.assertEqual(evidence["unit"], "元")
        self.assertEqual(local_summary(done.results).facts[0].split("：", 1)[0], "步骤1，结果第1行")
        self.assertIn(sql, done.sql_history)

    def test_service_layer_has_no_streamlit_dependency(self):
        import inspect
        import src.agent_semantic as module
        self.assertNotIn("import streamlit", inspect.getsource(module))


if __name__ == "__main__":
    unittest.main()
