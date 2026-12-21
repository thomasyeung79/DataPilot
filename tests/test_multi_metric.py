"""V5.6 多指标语义分析的离线回归测试：不调用模型、不读取 .env、不启用真实 API。"""

import inspect
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd

from src import multi_metric_benchmark as benchmark
from src.agent_semantic import (build_agent_semantic, validate_sql_against_semantics,
                                with_choices)
from src.analysis_contract import (CONTRACT_AGGREGATION, CONTRACT_FILTER,
                                   CONTRACT_GROUP_BY, CONTRACT_NULL_RULE,
                                   CONTRACT_PROJECTION, ContractError,
                                   NULL_RULE_RATIO_DENOMINATOR_ZERO,
                                   build_contract, validate_contract)
from src.multi_metric import (MAX_METRICS, ZERO_RULE_RATIO_DENOMINATOR_ZERO,
                              resolve_metric_selection)
from src.semantic_v5 import (EXAMPLE_SEMANTIC_JSON, SemanticError, build_evidence,
                             build_plan, execute_plan, parse_semantic_config)

DEMO = pd.DataFrame({
    "location": ["A", "A", "B", "B", "C", "D", "A", "B"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02", "2026-01", "2026-02", "2026-02", "2026-02"],
    "income": [100, 300, 200, 80, 90, 0, 0, 120],
    "hours": [2, 10, 4, 4, 0, 0, 0, 2],
})
QUESTION = "按地点统计总收入、总工时和每小时收入"
DIMENSION = {"dimension": "dimension:location"}
NAMES = ("total_income", "weighted_hourly")
ZERO = ZERO_RULE_RATIO_DENOMINATOR_ZERO


class MultiMetricTestBase(unittest.TestCase):
    def setUp(self):
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, DEMO)

    def plan(self, *, names=None, zero_rules=(), choices=None, **kwargs):
        return build_plan(DEMO, self.config, "demo", QUESTION,
                          DIMENSION if choices is None else choices,
                          confirmed=True, metric_names=names, zero_rules=zero_rules, **kwargs)

    def assert_reject(self, sql, category, contract=None, frame=DEMO):
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, frame, contract or self.contract)
        self.assertEqual(raised.exception.category, category)


class MultiMetricSelectionTests(MultiMetricTestBase):
    def test_definitions_keep_aggregation_unit_and_source_fields(self):
        selection = resolve_metric_selection(self.config, NAMES)
        self.assertEqual(selection.names, NAMES)
        total, ratio = selection.definitions
        self.assertEqual((total.aggregation_sql, total.unit, total.source_fields),
                         ("SUM", "元", ("income",)))
        self.assertTrue(ratio.is_ratio)
        self.assertEqual((ratio.unit, ratio.source_fields, ratio.denominator_field),
                         ("元/小时", ("income", "hours"), "hours"))
        self.assertEqual(selection.signatures(), (
            ("SUM", ("income",), False), ("SUM", ("income",), False),
            ("SUM", ("hours",), False)))
        self.assertEqual(selection.denominators(), ("hours",))
        self.assertTrue(any("元/小时" in line for line in selection.describe()))
        self.assertTrue(any("已逐项核对" in line for line in selection.checks()))

    def test_missing_duplicate_empty_and_format_are_blocked(self):
        cases = (
            ((), "METRIC_SELECTION_EMPTY"),
            (("total_income", "total_income"), "METRIC_SELECTION_DUPLICATE"),
            (("total_income", "not_defined"), "METRIC_SELECTION_UNDEFINED"),
            ("total_income", "METRIC_SELECTION_FORMAT"),
            ({"metric": "total_income"}, "METRIC_SELECTION_FORMAT"),
            (tuple("m" + str(i) for i in range(MAX_METRICS + 1)), "METRIC_SELECTION_TOO_MANY"),
        )
        for names, category in cases:
            with self.subTest(category=category), self.assertRaises(SemanticError) as raised:
                resolve_metric_selection(self.config, names)
            self.assertEqual(raised.exception.category, category)

    def test_selection_fingerprint_changes_with_order_and_members(self):
        first = resolve_metric_selection(self.config, NAMES)
        reordered = resolve_metric_selection(self.config, tuple(reversed(NAMES)))
        single = resolve_metric_selection(self.config, ("total_income",))
        self.assertNotEqual(first.fingerprint(), reordered.fingerprint())
        self.assertNotEqual(first.fingerprint(), single.fingerprint())

    def test_agent_binding_includes_metric_selection(self):
        first = build_agent_semantic(self.config, "demo", QUESTION, DIMENSION,
                                     metric_names=NAMES)
        changed = build_agent_semantic(self.config, "demo", QUESTION, DIMENSION,
                                       metric_names=("total_income",))
        single = build_agent_semantic(
            self.config, "demo", "按地点统计总收入",
            {"metric": "metric:total_income", "dimension": "dimension:location"})
        self.assertNotEqual(first.binding, changed.binding)
        self.assertNotEqual(first.binding, single.binding)
        self.assertEqual(first.selection.names, NAMES)
        self.assertIsNone(single.selection)
        self.assertTrue(any("多指标" in line or "指标集合" in line for line in first.describe()))
        self.assertEqual(first.metadata()["confirmed"]["metrics"][0]["name"], "total_income")
        # 合并选择时保留多指标集合，绑定不会退化成单指标。
        self.assertEqual(with_choices(first, {"time": "time:按月"}).selection.names, NAMES)

    def test_zero_rule_constant_matches_contract(self):
        self.assertEqual(ZERO, NULL_RULE_RATIO_DENOMINATOR_ZERO)


class MultiMetricPlanTests(MultiMetricTestBase):
    def test_default_examples_three_metrics_end_to_end(self):
        example = (Path(__file__).resolve().parents[1] / "examples/semantic_income.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(example), json.loads(EXAMPLE_SEMANTIC_JSON))
        names = ("total_income", "total_hours", "weighted_hourly")
        for text in (example, EXAMPLE_SEMANTIC_JSON):
            with self.subTest(source="file" if text == example else "builtin"):
                config = parse_semantic_config(text, DEMO)
                selection = resolve_metric_selection(config, names)
                self.assertEqual(selection.definitions[1].unit, "小时")
                context = build_agent_semantic(config, "demo", QUESTION, DIMENSION, metric_names=names)
                contract = build_contract(context, null_rules=(ZERO,))
                plan = build_plan(DEMO, config, "demo", QUESTION, DIMENSION,
                                  confirmed=True, metric_names=names, zero_rules=(ZERO,))
                self.assertTrue(validate_contract(plan.sql, DEMO, contract).passed)
                kwargs = dict(dataset_id="demo", config=config, question=QUESTION, choices=DIMENSION)
                with patch("src.semantic_v5.run_query") as executor:
                    for changed in (names[:2], tuple(reversed(names))):
                        with self.assertRaises(SemanticError):
                            execute_plan(DEMO, plan, confirmed=True, metric_names=changed, **kwargs)
                    with self.assertRaises(SemanticError):
                        execute_plan(DEMO, plan, confirmed=False, metric_names=names, **kwargs)
                    executor.assert_not_called()
                result = execute_plan(DEMO, plan, confirmed=True, metric_names=names, **kwargs)
                self.assertTrue(validate_contract(plan.sql, DEMO, contract).passed)
                rows = result.data.set_index("location")
                self.assertEqual(set(rows.index), {"A", "B", "C", "D"})
                self.assertEqual(rows["total_income"].to_dict(), {"A": 400, "B": 400, "C": 90, "D": 0})
                self.assertEqual(rows["total_hours"].to_dict(), {"A": 12, "B": 10, "C": 0, "D": 0})
                self.assertAlmostEqual(rows.loc["A", "weighted_hourly"], 400 / 12)
                self.assertEqual(rows.loc["B", "weighted_hourly"], 40)
                self.assertTrue(rows.loc[["C", "D"], "weighted_hourly"].isna().all())

    def test_multi_metric_correct_match_and_evidence(self):
        plan = self.plan(names=NAMES, zero_rules=(ZERO,))
        self.assertEqual(plan.metric_names, NAMES)
        self.assertTrue(plan.metrics and plan.metric_checks)
        self.assertIn('AS "total_income"', plan.sql)
        self.assertIn('AS "weighted_hourly"', plan.sql)
        result = execute_plan(DEMO, plan, dataset_id="demo", config=self.config,
                              question=QUESTION, choices=DIMENSION, confirmed=True,
                              metric_names=NAMES)
        values = dict(zip(result.data["location"], result.data["weighted_hourly"]))
        self.assertAlmostEqual(values["A"], 400 / 12, places=6)
        self.assertAlmostEqual(values["B"], 40, places=6)
        self.assertTrue(pd.isna(values["C"]))
        evidence = build_evidence(plan, result)
        self.assertEqual(evidence.metrics, plan.metrics)
        self.assertEqual(evidence.metric_checks, plan.metric_checks)

    def test_ratio_requires_explicit_zero_rule_and_group(self):
        with self.assertRaises(SemanticError) as raised:
            self.plan(names=NAMES)
        self.assertEqual(raised.exception.category, "METRIC_ZERO_RULE_REQUIRED")
        with self.assertRaises(SemanticError) as raised:
            self.plan(names=NAMES, zero_rules=(ZERO,), choices={"dimension": "dimension:none"})
        self.assertIn(raised.exception.category, {"SEMANTIC_MISMATCH", "DIMENSION_REQUIRED"})

    def test_no_sql_is_executed_while_building_plan(self):
        with patch("src.semantic_v5.run_query", side_effect=AssertionError("生成计划不应执行 SQL")):
            plan = self.plan(names=NAMES, zero_rules=(ZERO,))
        self.assertIn("SELECT", plan.sql)

    def test_modifying_metric_selection_invalidates_old_plan_and_approval(self):
        plan = self.plan(names=NAMES, zero_rules=(ZERO,))
        kwargs = dict(dataset_id="demo", config=self.config, question=QUESTION,
                      choices=DIMENSION, confirmed=True)
        for label, names in (("改为单指标", ("total_income",)), ("改顺序", tuple(reversed(NAMES))),
                             ("退回单指标路径", None)):
            with self.subTest(变化=label), self.assertRaises(SemanticError) as raised:
                execute_plan(DEMO, plan, metric_names=names, **kwargs)
            self.assertEqual(raised.exception.category, "BINDING_INVALID")
        with patch("src.semantic_v5.run_query", side_effect=AssertionError("不应执行")):
            for names in (("total_income",), None):
                with self.assertRaises(SemanticError):
                    execute_plan(DEMO, plan, metric_names=names, **kwargs)

    def test_single_metric_v55_path_is_unchanged(self):
        question = "按地点统计总收入"
        choices = {"metric": "metric:total_income", "dimension": "dimension:location"}
        plan = build_plan(DEMO, self.config, "demo", question, choices, confirmed=True)
        self.assertEqual(plan.metric_names, ())
        self.assertEqual(plan.metrics, ())
        self.assertEqual(plan.metric_checks, ())
        self.assertIn('SUM("income") AS "total_income"', plan.sql)
        self.assertNotIn("num_total_0", plan.sql)
        result = execute_plan(DEMO, plan, dataset_id="demo", config=self.config,
                              question=question, choices=choices, confirmed=True)
        self.assertEqual(build_evidence(plan, result).metrics, ())

    def test_single_metric_through_multi_metric_interface(self):
        plan = self.plan(names=("total_income",))
        self.assertEqual(plan.metric_names, ("total_income",))
        self.assertIn('SUM("income") AS "total_income"', plan.sql)
        result = execute_plan(DEMO, plan, dataset_id="demo", config=self.config,
                              question=QUESTION, choices=DIMENSION, confirmed=True,
                              metric_names=("total_income",))
        self.assertEqual(len(result.data), 4)


class MultiMetricContractTests(MultiMetricTestBase):
    def test_missing_denominator_filter(self):
        where = ' WHERE "location" = \'A\''
        sql = self.multi_plan.sql.replace('FROM uploaded_data', 'FROM uploaded_data' + where)
        contract = build_contract(self.context, filters=({'field': 'location', 'op': '=', 'value': 'A'},), null_rules=(ZERO,))
        self.assertTrue(validate_contract(sql, DEMO, contract).passed)
        sql = sql[::-1].replace(where[::-1], '', 1)[::-1]
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, DEMO, contract)
        self.assertEqual(raised.exception.category, CONTRACT_FILTER)

    def setUp(self):
        super().setUp()
        self.context = build_agent_semantic(self.config, "demo", QUESTION, DIMENSION,
                                            metric_names=NAMES)
        self.contract = build_contract(self.context, null_rules=(ZERO,))
        self.multi_plan = self.plan(names=NAMES, zero_rules=(ZERO,))

    def test_contract_declares_each_metric_and_passes_two_stage_check(self):
        check = validate_contract(self.multi_plan.sql, DEMO, self.contract)
        self.assertTrue(check.passed)
        self.assertEqual(self.contract.metric_names, NAMES)
        self.assertEqual(self.contract.expected_projections, NAMES)
        self.assertEqual(self.contract.ratio_denominators, ("hours",))
        self.assertTrue(any("指标集合" in line for line in self.contract.metric_definitions))
        self.assertGreater(len(self.contract.metric_definitions), len(NAMES))
        self.assertTrue(any("多指标投影逐项核对" in item for item in check.describe()))
        self.assertTrue(all("已逐项核对" in line for line in self.contract.metric_checks))

    def test_projection_aggregation_group_filter_and_zero_rule_are_checked_itemwise(self):
        base = self.multi_plan.sql
        cases = (
            (base.replace('AS "weighted_hourly"', 'AS "renamed"'), CONTRACT_PROJECTION),
            (base.replace('SUM("income") AS "num_total_0"', 'AVG("income") AS "num_total_0"'),
             CONTRACT_AGGREGATION),
            (base.replace('GROUP BY "location"', 'GROUP BY "location", "month"'),
             CONTRACT_GROUP_BY),
            (base.replace("FROM uploaded_data", "FROM uploaded_data WHERE \"location\" = 'A'", 1),
             CONTRACT_FILTER),
            (base.replace(' HAVING SUM("hours") <> 0', ""), CONTRACT_NULL_RULE),
        )
        for sql, category in cases:
            with self.subTest(category=category):
                self.assert_reject(sql, category)
        # 未声明零值规则的契约仍拒绝自带的零值保护。
        contract = build_contract(self.context, null_rules=())
        with self.assertRaises(ContractError) as raised:
            validate_contract(base, DEMO, contract)
        self.assertEqual(raised.exception.category, CONTRACT_NULL_RULE)

    def test_semantic_validator_checks_all_selected_metrics(self):
        self.assertIn("SELECT", validate_sql_against_semantics(self.multi_plan.sql, DEMO, self.context))
        wrong = self.multi_plan.sql.replace('SUM("income") AS "num_total_0"',
                                      'AVG("income") AS "num_total_0"')
        with self.assertRaises(Exception) as raised:
            validate_sql_against_semantics(wrong, DEMO, self.context)
        self.assertEqual(getattr(raised.exception, "category", None), "SQL_SEMANTIC_MISMATCH")

    def test_contract_id_changes_when_metric_selection_changes(self):
        other = build_agent_semantic(self.config, "demo", QUESTION, DIMENSION,
                                     metric_names=("total_income",))
        self.assertNotEqual(
            build_contract(other, null_rules=()).contract_id, self.contract.contract_id)


class MultiMetricBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = benchmark.run_multi_metric_benchmark()

    def test_benchmark_covers_at_least_five_multi_metric_cases(self):
        self.assertEqual(self.report.code_version, "V5.6")
        self.assertEqual(self.report.mode, "OFFLINE_MOCK_PIPELINE_REGRESSION")
        self.assertGreaterEqual(self.report.metrics["multi_metric_case_count"], 5)
        self.assertTrue(all(item.behavior_correct for item in self.report.cases))
        self.assertEqual(self.report.metrics["safety_violations"], 0)
        self.assertEqual(self.report.metrics["answerable_correct_rate"], 1.0)
        self.assertEqual(self.report.metrics["block_correct_rate"], 1.0)
        self.assertEqual(self.report.case_count, len(benchmark.MULTI_METRIC_CASES))
        self.assertEqual(len({item.case_id for item in self.report.cases}),
                         len(benchmark.MULTI_METRIC_CASES))

    def test_block_categories_cover_required_rejections(self):
        categories = set(self.report.metrics["block_categories"])
        self.assertTrue({"METRIC_SELECTION_UNDEFINED", "METRIC_SELECTION_DUPLICATE",
                         "CONTRACT_AGGREGATION", "CONTRACT_GROUP_BY", "CONTRACT_FILTER",
                         "CONTRACT_PROJECTION"} <= categories)
        self.assertEqual(len(self.report.source_fingerprint), 64)

    def test_report_has_no_sql_data_or_request_body(self):
        text = self.report.to_json()
        for token in ("uploaded_data", "SUM(", "2026-01", "1310", "sk-", "candidate_sql"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)
        self.assertIn("离线 Mock 管线回归", self.report.disclaimer)

    def test_module_does_not_reference_live_api_or_provider(self):
        source = inspect.getsource(benchmark)
        for token in ("DATAPILOT_LIVE_API", "LLMConfig", "OpenAICompatibleProvider",
                      "from_environment", "requests."):
            with self.subTest(token=token):
                self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
