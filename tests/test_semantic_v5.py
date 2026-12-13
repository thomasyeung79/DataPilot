"""V5 Alpha 业务口径工作台的本地回归测试：不调用模型或真实 API。"""

import json
import unittest
from unittest.mock import patch

import pandas as pd

from src.semantic_v5 import (
    EXAMPLE_SEMANTIC_JSON, SemanticError, build_evidence, build_plan,
    detect_ambiguities, execute_plan, parse_semantic_config, resolve_spec,
)
from src.sql_analysis import QueryResult


DEMO = pd.DataFrame({
    "location": ["A", "A", "B", "B", "C", "D", "A", "B"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02", "2026-01", "2026-02", "2026-02", "2026-02"],
    "income": [100, 300, 200, 80, 90, 0, 0, 120],
    "hours": [2, 10, 4, 4, 0, 0, 0, 2],
})


class SemanticV5Tests(unittest.TestCase):
    def setUp(self):
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, DEMO)
        self.question = "按地点统计总收入"
        self.choices = {"metric": "metric:total_income", "dimension": "dimension:location"}

    def plan(self, *, config=None, question=None, choices=None, dataset_id="demo",
             filter_field=None, filter_value=None):
        return build_plan(
            DEMO, config or self.config, dataset_id, question or self.question,
            choices if choices is not None else self.choices,
            filter_field=filter_field, filter_value=filter_value, confirmed=True)

    def test_config_validation_and_example(self):
        self.assertEqual(self.config.data["metrics"]["weighted_hourly"]["aggregation"], "SUM")
        self.assertEqual(len(self.config.fingerprint), 64)
        with self.assertRaises(SemanticError) as raised:
            parse_semantic_config("{}", DEMO)
        self.assertEqual(raised.exception.category, "SEMANTIC_FORMAT")

    def test_config_rejects_duplicate_keys_unknown_field_and_invalid_role(self):
        duplicate = EXAMPLE_SEMANTIC_JSON.replace('"version": 1,', '"version": 1, "version": 1,', 1)
        with self.assertRaises(SemanticError) as raised:
            parse_semantic_config(duplicate, DEMO)
        self.assertEqual(raised.exception.category, "SEMANTIC_FORMAT")

        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["fields"]["不存在"] = dict(raw["fields"]["location"])
        with self.assertRaises(SemanticError) as raised:
            parse_semantic_config(json.dumps(raw, ensure_ascii=False), DEMO)
        self.assertEqual(raised.exception.category, "FIELD_MISMATCH")

        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["fields"]["income"]["role"] = "dimension"
        raw["fields"]["income"]["default_aggregation"] = "NONE"
        with self.assertRaises(SemanticError):
            parse_semantic_config(json.dumps(raw, ensure_ascii=False), DEMO)

    def test_metric_cannot_reference_undefined_field(self):
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["metrics"]["bad"] = {"business_name": "错误指标", "field": "未知",
                                 "aggregation": "SUM", "unit": "", "meaning": "不应通过"}
        with self.assertRaises(SemanticError) as raised:
            parse_semantic_config(json.dumps(raw, ensure_ascii=False), DEMO)
        self.assertEqual(raised.exception.category, "FIELD_MISMATCH")

    def test_ambiguity_blocks_sql_until_confirmed(self):
        ambiguities = detect_ambiguities(self.config, self.question)
        self.assertTrue(any(item.id == "metric" for item in ambiguities))
        with self.assertRaises(SemanticError) as raised:
            build_plan(DEMO, self.config, "demo", self.question, {}, confirmed=True)
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")
        with self.assertRaises(SemanticError) as raised:
            build_plan(DEMO, self.config, "demo", self.question, self.choices)
        self.assertEqual(raised.exception.category, "CONFIRMATION_REQUIRED")

    def test_no_sql_is_executed_while_building_plan(self):
        with patch("src.semantic_v5.run_query", side_effect=AssertionError("生成计划不应执行 SQL")):
            plan = self.plan()
        self.assertIn("SUM", plan.sql)

    def test_average_and_time_granularity_ambiguities(self):
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["fields"]["year"] = {"business_name": "年份", "meaning": "已有年份字段",
                                 "role": "date", "unit": "", "default_aggregation": "NONE"}
        raw["time_buckets"]["按年"] = "year"
        frame = DEMO.assign(year=["2026"] * len(DEMO))
        config = parse_semantic_config(json.dumps(raw, ensure_ascii=False), frame)
        with self.assertRaises(SemanticError) as raised:
            resolve_spec(config, "平均收入", {})
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")
        self.assertTrue(detect_ambiguities(config, "按月统计总收入"))
        self.assertTrue(detect_ambiguities(config, "按年份统计总收入"))

    def test_selected_metric_must_match_average_keyword(self):
        with self.assertRaises(SemanticError) as raised:
            build_plan(DEMO, self.config, "demo", "平均收入",
                       {"metric": "metric:total_income"}, confirmed=True)
        self.assertEqual(raised.exception.category, "SEMANTIC_MISMATCH")

    def test_undefined_metric_is_not_invented(self):
        with self.assertRaises(SemanticError) as raised:
            detect_ambiguities(self.config, "统计未知金额")
        self.assertEqual(raised.exception.category, "METRIC_UNDEFINED")

    def test_invalid_choice_is_rejected(self):
        with self.assertRaises(SemanticError) as raised:
            build_plan(DEMO, self.config, "demo", self.question,
                       {**self.choices, "metric": "metric:不存在的指标"}, confirmed=True)
        self.assertEqual(raised.exception.category, "CHOICE_INVALID")

    def test_binding_invalidated_by_config_question_dataset_and_choices(self):
        plan = self.plan()
        kwargs = dict(dataset_id="demo", config=self.config, question=self.question,
                      choices=self.choices, confirmed=True)
        raw = json.loads(EXAMPLE_SEMANTIC_JSON)
        raw["fields"]["income"]["business_name"] = "营业收入"
        changed = parse_semantic_config(json.dumps(raw, ensure_ascii=False), DEMO)
        for label, updates in (
            ("配置", {"config": changed}),
            ("问题", {"question": "按地点统计总收入（改）"}),
            ("数据集", {"dataset_id": "other"}),
            ("选择", {"choices": {"metric": "metric:avg_income", "dimension": "dimension:location"}}),
            ("过滤", {"filter_field": "location", "filter_value": "A"}),
        ):
            with self.subTest(变化=label), self.assertRaises(SemanticError) as raised:
                execute_plan(DEMO, plan, **{**kwargs, **updates})
            self.assertEqual(raised.exception.category, "BINDING_INVALID")

    def test_filter_must_use_non_metric_field(self):
        with self.assertRaises(SemanticError) as raised:
            self.plan(filter_field="income", filter_value="100")
        self.assertEqual(raised.exception.category, "FIELD_MISMATCH")

    def test_execution_and_lineage_evidence(self):
        plan = self.plan(filter_field="location", filter_value="B")
        result = execute_plan(DEMO, plan, dataset_id="demo", config=self.config,
                              question=self.question, choices=self.choices,
                              filter_field="location", filter_value="B", confirmed=True)
        evidence = build_evidence(plan, result)
        self.assertEqual(evidence.step, 1)
        self.assertEqual(evidence.sql, plan.sql)
        self.assertIn('"location" = \'B\'', evidence.sql)
        self.assertIn("SUM(\"income\")", evidence.aggregation)
        self.assertIn("location", evidence.fields)
        self.assertIn('"location" = \'B\'', evidence.filter_text)
        self.assertIn("步骤1，结果第1行", evidence.facts[0])
        self.assertFalse(evidence.truncated)
        self.assertFalse(evidence.partial)

    def test_truncation_is_explicit_in_evidence(self):
        plan = self.plan()
        truncated = QueryResult(data=pd.DataFrame({"location": ["A"], "total_income": [400]}),
                                truncated=True)
        evidence = build_evidence(plan, truncated)
        self.assertTrue(evidence.truncated)
        self.assertTrue(evidence.partial)
        self.assertTrue(any("未返回的行" in note for note in evidence.notes))
        self.assertIn("覆盖", evidence.coverage)

    def test_weighted_ratio_uses_existing_safe_template(self):
        question = "按地点计算加权时薪"
        choices = {"metric": "metric:weighted_hourly", "dimension": "dimension:location"}
        plan = build_plan(DEMO, self.config, "demo", question, choices, confirmed=True)
        result = execute_plan(DEMO, plan, dataset_id="demo", config=self.config,
                              question=question, choices=choices, confirmed=True)
        values = dict(zip(result.data["location"], result.data["weighted_hourly"]))
        self.assertAlmostEqual(values["A"], 400 / 12, places=6)
        self.assertAlmostEqual(values["B"], 40, places=6)
        self.assertTrue(pd.isna(values["C"]))
        self.assertTrue(pd.isna(values["D"]))
        self.assertIn("HAVING", plan.sql)


if __name__ == "__main__":
    unittest.main()
