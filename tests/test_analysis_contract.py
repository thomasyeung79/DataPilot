"""V5.2 分析契约的离线回归测试：全部本地 AST 校验，不调用模型或 API。"""

import json
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from src.agent_runner import AgentError, AgentRunner, AgentState
from src.agent_semantic import build_agent_semantic
from src.analysis_contract import (ContractError, DIAG_GROUP_BY_MISMATCH,
                                   NULL_RULE_RATIO_DENOMINATOR_ZERO,
                                   build_contract, build_contract_report,
                                   validate_contract)
from src.llm_provider import RequestBudget
from src.semantic_v5 import EXAMPLE_SEMANTIC_JSON, build_plan, parse_semantic_config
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


def plan_json(question=GOAL):
    return json.dumps({"steps": [{"title": "统计收入", "question": question}]}, ensure_ascii=False)


def sql_json(text=OK_SQL):
    return json.dumps({"sql": text, "explanation": "使用已确认口径"}, ensure_ascii=False)


class AnalysisContractUnitTests(unittest.TestCase):
    def setUp(self):
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, FRAME)
        self.context = build_agent_semantic(self.config, "demo", GOAL, CHOICES)
        self.contract = build_contract(self.context)

    def assert_reject(self, sql, category, contract=None):
        with self.assertRaises(ContractError) as raised:
            validate_contract(sql, FRAME, contract or self.contract)
        self.assertEqual(raised.exception.category, category)

    def test_correct_match_and_immutable_contract(self):
        check = validate_contract(OK_SQL, FRAME, self.contract)
        self.assertTrue(check.passed)
        self.assertEqual(check.contract_id, self.contract.contract_id)
        # 字段均为 tuple，不提供写入口；不同输入不得产生相同契约。
        self.assertIsInstance(self.contract.expected_groups, tuple)
        self.assertIsInstance(self.contract.filters, tuple)
        other = build_contract(self.context)
        self.assertEqual(other.contract_id, self.contract.contract_id)

    def test_semantic_equivalent_formatting_accepted(self):
        variants = (
            'select sum( "income" ) as total_income , "location" from uploaded_data group by ( "location" )',
            'SELECT SUM("income") AS "x", "location" FROM uploaded_data GROUP BY "location"',
            'SELECT "location", SUM("income") FROM uploaded_data GROUP BY "location"',
        )
        for sql in variants:
            with self.subTest(sql=sql):
                self.assertTrue(validate_contract(sql, FRAME, self.contract).passed)

    def test_wrong_metric_field_rejected(self):
        self.assert_reject(
            'SELECT "location", SUM("hours") AS "total_income" FROM uploaded_data GROUP BY "location"',
            "CONTRACT_AGGREGATION")

    def test_wrong_aggregation_rejected(self):
        self.assert_reject(
            'SELECT "location", AVG("income") AS "total_income" FROM uploaded_data GROUP BY "location"',
            "CONTRACT_AGGREGATION")

    def test_missing_required_group_rejected(self):
        self.assert_reject('SELECT SUM("income") AS "total_income" FROM uploaded_data',
                           "CONTRACT_GROUP_BY")

    def test_extra_group_rejected(self):
        self.assert_reject(
            'SELECT "location", "month", SUM("income") AS "total_income" FROM uploaded_data '
            'GROUP BY "location", "month"', "CONTRACT_GROUP_BY")

    def test_group_mismatch_has_structured_redacted_diagnostics(self):
        cases = (
            ('SELECT SUM("income") AS "total_income" FROM uploaded_data',
             ("location",), ()),
            ('SELECT "location", "month", SUM("income") AS "total_income" '
             'FROM uploaded_data GROUP BY "location", "month"',
             ("location",), ("location", "month")),
        )
        for sql, expected, actual in cases:
            with self.subTest(category="missing_or_extra_group"):
                with self.assertRaises(ContractError) as raised:
                    validate_contract(sql, FRAME, self.contract)
                diagnostics = raised.exception.diagnostics
                self.assertEqual(len(diagnostics), 1)
                item = diagnostics[0]
                self.assertEqual(item.code, DIAG_GROUP_BY_MISMATCH)
                self.assertEqual(item.category, "CONTRACT_GROUP_BY")
                self.assertEqual(item.expected_fields, expected)
                self.assertEqual(item.actual_fields, actual)
                for token in ("SELECT", "SUM(", "2026-01", "100", "uploaded_data"):
                    self.assertNotIn(token, repr(item))

    def test_default_diagnostic_for_non_group_contract_errors(self):
        with self.assertRaises(ContractError) as raised:
            validate_contract(
                'SELECT "location", SUM("income") AS "total_income" '
                "FROM uploaded_data WHERE \"location\" = 'A' GROUP BY \"location\"",
                FRAME, self.contract)
        diagnostic = raised.exception.diagnostics[0]
        self.assertEqual(diagnostic.code, "CONTRACT_REJECTED_CONTRACT_FILTER")
        self.assertEqual(diagnostic.category, "CONTRACT_FILTER")
        self.assertEqual(diagnostic.expected_fields, ())
        self.assertEqual(diagnostic.actual_fields, ())

    def test_unconfirmed_filter_rejected(self):
        self.assert_reject(
            'SELECT "location", SUM("income") AS "total_income" FROM uploaded_data '
            'WHERE "location" = \'A\' GROUP BY "location"', "CONTRACT_FILTER")

    def test_filter_in_having_rejected(self):
        self.assert_reject(
            'SELECT "location", SUM("income") AS "total_income" FROM uploaded_data '
            'GROUP BY "location" HAVING SUM("income") > 100', "CONTRACT_AGGREGATION")

    def test_extra_column_rejected_at_whitelist_first(self):
        # 白名单先于契约校验拦截未知字段与表，契约层不重复放宽或收紧白名单。
        from src.ai_analysis import AIAnalysisError
        with self.assertRaises(AIAnalysisError) as raised:
            validate_contract(
                'SELECT "location", SUM("income"), SUM("secret") FROM uploaded_data GROUP BY "location"',
                FRAME, self.contract)
        self.assertEqual(raised.exception.category, "SQL_FIELD_ERROR")

    def test_explicit_filter_contract(self):
        contract = build_contract(self.context, filters=[{"field": "location", "op": "=", "value": "A"}])
        self.assertEqual(len(contract.filters), 1)
        self.assertNotEqual(contract.contract_id, self.contract.contract_id)
        self.assertTrue(validate_contract(
            'SELECT "location", SUM("income") AS "total_income" FROM uploaded_data '
            'WHERE "location" = \'A\' GROUP BY "location"', FRAME, contract).passed)
        self.assert_reject(OK_SQL, "CONTRACT_FILTER", contract)  # 过滤被去掉
        self.assert_reject(
            'SELECT "location", SUM("income") AS "total_income" FROM uploaded_data '
            'WHERE "location" = \'B\' GROUP BY "location"', "CONTRACT_FILTER", contract)

    def test_unsupported_filter_expression_rejected(self):
        for bad in (
            [{"field": "location", "op": ">", "value": "A"}],
            [{"field": "income", "op": "=", "value": "1"}],  # 指标字段不可作过滤
            [{"field": "location", "op": "=", "value": "x" * 300}],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ContractError) as raised:
                    build_contract(self.context, filters=bad)
                self.assertIn(raised.exception.category,
                              {"CONTRACT_UNSUPPORTED", "CONTRACT_FIELD"})

    def test_unsupported_null_rule_rejected(self):
        with self.assertRaises(ContractError) as raised:
            build_contract(self.context, null_rules=["made_up_rule"])
        self.assertEqual(raised.exception.category, "CONTRACT_UNSUPPORTED")

    def test_ratio_contract_with_zero_rule(self):
        config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, FRAME)
        choices = {"metric": "metric:weighted_hourly", "dimension": "dimension:location"}
        context = build_agent_semantic(config, "demo", "按地点计算加权时薪", choices)
        contract = build_contract(context, null_rules=[NULL_RULE_RATIO_DENOMINATOR_ZERO])
        plan = build_plan(FRAME, config, "demo", "按地点计算加权时薪", choices, confirmed=True)
        self.assertTrue(validate_contract(plan.sql, FRAME, contract).passed)
        # 去掉分母非零保护后，声明了该规则则拒绝。
        self.assert_reject(plan.sql.replace(' HAVING SUM("hours") <> 0', ''),
                           "CONTRACT_NULL_RULE", contract)
        # 未声明规则时，SQL 不得自行加入零值保护。
        plain = build_contract(context)
        self.assert_reject(plan.sql, "CONTRACT_NULL_RULE", plain)

    def test_contract_changes_with_confirmed_caliber(self):
        other = build_agent_semantic(self.config, "demo", GOAL,
                                     {"metric": "metric:avg_income"})
        self.assertNotEqual(build_contract(other).contract_id, self.contract.contract_id)

    def test_report_records_contract_sql_and_check(self):
        check = validate_contract(OK_SQL, FRAME, self.contract)
        report = build_contract_report(self.contract, check, (OK_SQL,))
        self.assertEqual(report["result"], "通过")
        self.assertIn("契约编号", "\n".join(report["contract"]))
        self.assertEqual(report["sql"], (OK_SQL,))
        self.assertTrue(all("通过" in line for line in report["check"]))
        failed = build_contract_report(self.contract, None, (), failure_category="CONTRACT_FILTER")
        self.assertEqual(failed["result"], "未通过")
        self.assertEqual(failed["failure"], "CONTRACT_FILTER")


class ContractAgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, FRAME)
        self.context = build_agent_semantic(self.config, "demo", GOAL, CHOICES)
        self.contract = build_contract(self.context)

    def provider(self, sql=OK_SQL):
        provider = Mock()
        provider.last_metrics = None
        provider.complete_json.side_effect = [plan_json(), sql_json(sql)]
        return provider

    def runner(self, provider=None, contract=None):
        return AgentRunner(FRAME, "demo", GOAL, provider or self.provider(), RequestBudget(),
                           semantic=self.context, contract=contract or self.contract)

    def ready(self, runner):
        runner.plan(dataset_id="demo", command_id="plan", confirmed=True)
        runner.approve_plan(dataset_id="demo", command_id="approve", confirmed=True)

    def test_generate_rejects_contract_mismatch_without_approval(self):
        # 缺分组能通过既有语义校验（只核对字段/聚合），但违反已确认分组契约；
        # 生成阶段即被同一套契约校验拒绝，不产生可批准执行的候选 SQL。
        bad_sql = 'SELECT SUM("income") AS "total_income" FROM uploaded_data'
        runner = self.runner(provider=self.provider(bad_sql))
        self.ready(runner)
        with patch("src.agent_tools.execute_proposal", side_effect=AssertionError("不应执行")):
            with self.assertRaises(AgentError) as raised:
                runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        # 固定脱敏提示；具体契约类别进入审计详情，不展示 SQL 文本或数据值。
        self.assertIn("未通过已确认的分析契约校验", str(raised.exception))
        snapshot = runner.snapshot()
        self.assertEqual(snapshot.state, AgentState.FAILED)
        self.assertIsNone(snapshot.approval)
        self.assertIsNone(snapshot.proposal)
        self.assertIsNone(snapshot.proposal_id)
        self.assertEqual(snapshot.failure_detail.category, "CONTRACT_GROUP_BY")
        self.assertEqual(snapshot.sql_history, ())

    def test_valid_sql_enters_approval_after_generation_check(self):
        runner = self.runner()
        self.ready(runner)
        draft = runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        self.assertEqual(draft.state, AgentState.AWAITING_APPROVAL)
        self.assertEqual(draft.approval, "sql")
        self.assertIsNotNone(draft.proposal_id)
        self.assertEqual(draft.proposal.sql, OK_SQL)

    def test_execute_revalidates_contract_as_second_check(self):
        runner = self.runner()
        self.ready(runner)
        draft = runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        # 生成已通过；执行前仍独立再调用一次契约校验，此处令其拒绝。
        with patch("src.analysis_contract.validate_contract",
                   side_effect=ContractError("CONTRACT_FILTER")) as mocked:
            with patch("src.agent_tools.execute_proposal", side_effect=AssertionError("不应执行")):
                with self.assertRaises(AgentError):
                    runner.execute_step(dataset_id="demo", command_id="execute",
                                        proposal_id=draft.proposal_id, confirmed=True)
        self.assertEqual(mocked.call_count, 1)
        snapshot = runner.snapshot()
        self.assertEqual(snapshot.failure_detail.category, "CONTRACT_FILTER")
        self.assertIsNone(snapshot.approval)
        self.assertEqual(snapshot.sql_history, ())

    def test_contract_change_invalidates_generated_candidate(self):
        runner = self.runner()
        self.ready(runner)
        draft = runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        # 候选生成后契约变化（用户改了过滤/零值选择），旧 SQL 与审批不能复用。
        runner._contract = build_contract(
            self.context, filters=[{"field": "location", "op": "=", "value": "A"}])
        with patch("src.agent_tools.execute_proposal", side_effect=AssertionError("不应执行")):
            with self.assertRaises(AgentError):
                runner.execute_step(dataset_id="demo", command_id="execute",
                                    proposal_id=draft.proposal_id, confirmed=True)
        snapshot = runner.snapshot()
        self.assertEqual(snapshot.failure_detail.category, "APPROVAL_INVALIDATED")
        self.assertEqual(snapshot.sql_history, ())

    def test_execute_success_records_contract_and_check(self):
        runner = self.runner()
        self.ready(runner)
        draft = runner.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        result = QueryResult(pd.DataFrame({"location": ["A"], "total_income": [400]}), False)
        with patch("src.agent_tools.execute_proposal", return_value=result):
            done = runner.execute_step(dataset_id="demo", command_id="execute",
                                       proposal_id=draft.proposal_id, confirmed=True)
        self.assertEqual(done.state, AgentState.COMPLETED)
        self.assertEqual(done.contract_id, self.contract.contract_id)
        self.assertTrue(done.contract_summary)
        self.assertTrue(all("通过" in line for line in done.contract_check))

    def test_stale_contract_invalidates_old_approval(self):
        old = self.runner()
        self.ready(old)
        draft = old.generate_step(dataset_id="demo", command_id="generate", confirmed=True)
        # 新契约（加了过滤）与旧上下文口径不同，不能注入同一 runner 复用旧审批。
        new_contract = build_contract(self.context,
                                      filters=[{"field": "location", "op": "=", "value": "A"}])
        self.assertNotEqual(new_contract.contract_id, self.contract.contract_id)
        with self.assertRaises(AgentError):
            AgentRunner(FRAME, "demo", GOAL, self.provider(), RequestBudget(),
                        semantic=self.context, contract=new_contract).execute_step(
                dataset_id="demo", command_id="stale", proposal_id=draft.proposal_id, confirmed=True)

    def test_contract_context_type_validated(self):
        with self.assertRaises(AgentError):
            AgentRunner(FRAME, "demo", GOAL, self.provider(), RequestBudget(),
                        semantic=self.context, contract=object())


if __name__ == "__main__":
    unittest.main()
