"""区域语义消歧离线回归测试：全部使用虚构数据，不调用模型或真实 API。

覆盖"明确分组方向 / 已确认筛选下的单一总收入 / 方向不明的澄清"三类区别，
并证明筛选值只能来自显式已确认条件，语义层不从问题文本或数据行推断、不自动选择。
"""

from dataclasses import replace
import inspect
import unittest

from src import semantic_benchmark as benchmark
from src import semantic_v5 as semantic
from src.agent_semantic import build_agent_semantic, step_ambiguities
from src.analysis_contract import (CONTRACT_FILTER, CONTRACT_GROUP_BY, ContractError,
                                   DIAG_GROUP_BY_MISMATCH, build_contract, validate_contract)
from src.semantic_v5 import (NO_DIMENSION_CHOICE, SemanticError,
                             confirmed_filter_fields, detect_ambiguities,
                             parse_semantic_config, resolve_spec)


CONFIG = parse_semantic_config(benchmark.BENCHMARK_SEMANTIC_JSON, benchmark.BENCHMARK_FRAME)
FRAME = benchmark.BENCHMARK_FRAME
METRIC_CHOICE = {"metric": "metric:total_revenue"}
CONFIRMED_FILTERS = ({"field": "region", "op": "=", "value": "A"},)
GROUP_SQL = ('SELECT "region", SUM("revenue") AS "total_revenue" FROM uploaded_data '
             'GROUP BY "region" ORDER BY "region"')
SCALAR_SQL = 'SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data'
FILTERED_SCALAR_SQL = 'SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data WHERE "region" = \'A\''
FILTERED_GROUP_SQL = ('SELECT "region", SUM("revenue") AS "total_revenue" FROM uploaded_data '
                      "WHERE \"region\" = 'A' GROUP BY \"region\"")


def _dimension_ambiguities(question, *, filter_fields=None):
    return tuple(item for item in detect_ambiguities(CONFIG, question, filter_fields=filter_fields)
                 if item.id == "dimension")


def _context(question, *, choices=None, filters=None):
    return build_agent_semantic(CONFIG, "demo", question,
                                METRIC_CHOICE if choices is None else choices,
                                filters=filters)


def _case(**changes):
    base = next(case for case in benchmark.CASES
                if case.case_id == "group_dimension_revenue_by_region")
    return replace(base, **changes)


class GroupDirectionTests(unittest.TestCase):
    """明确分组方向：'各区域' / '按区域统计' 应该按 region 分组。"""

    def test_explicit_directions_resolve_to_region_group(self):
        for question in ("各区域的总收入", "按区域统计收入"):
            with self.subTest(问题=question):
                self.assertEqual(_dimension_ambiguities(question), ())
                spec = resolve_spec(CONFIG, question, METRIC_CHOICE)
                self.assertEqual(spec["dimension"], "region")
                context = _context(question)
                contract = build_contract(context)
                self.assertEqual(contract.expected_groups, ("region",))
                self.assertEqual(contract.filters, ())
                self.assertTrue(validate_contract(GROUP_SQL, FRAME, contract).passed)

    def test_group_direction_contract_rejects_missing_group_by(self):
        context = _context("各区域的总收入")
        contract = build_contract(context)
        with self.assertRaises(ContractError) as raised:
            validate_contract(SCALAR_SQL, FRAME, contract)
        self.assertEqual(raised.exception.category, CONTRACT_GROUP_BY)
        diagnostic = raised.exception.diagnostics[0]
        self.assertEqual(diagnostic.code, DIAG_GROUP_BY_MISMATCH)
        self.assertEqual(diagnostic.expected_fields, ("region",))
        self.assertEqual(diagnostic.actual_fields, ())

    def test_group_direction_cannot_be_overridden_to_no_group(self):
        with self.assertRaises(SemanticError) as raised:
            resolve_spec(CONFIG, "按区域统计收入",
                         {**METRIC_CHOICE, "dimension": NO_DIMENSION_CHOICE})
        self.assertEqual(raised.exception.category, "SEMANTIC_MISMATCH")

    def test_group_direction_cases_pass_offline_pipeline(self):
        for case_id, question in (("each_region_total_revenue", "各区域的总收入"),
                                  ("by_region_income", "按区域统计收入")):
            with self.subTest(问题=question):
                case = _case(case_id=case_id, question=question, goal=question)
                outcome = benchmark.evaluate_case(case)
                self.assertEqual(outcome.observed_status, benchmark.STATUS_ANSWERABLE)
                self.assertTrue(outcome.contract_matched)
                self.assertTrue(outcome.contract_passed)
                self.assertTrue(outcome.result_matched)
                self.assertFalse(outcome.safety_violation)


class ConfirmedFilterTests(unittest.TestCase):
    """已确认 region=A 筛选：'区域 A 的总收入' 是单一总收入，不自动加 GROUP BY。"""

    def test_confirmed_filter_yields_scalar_total(self):
        question = "区域A的总收入。"
        fields = confirmed_filter_fields(CONFIRMED_FILTERS)
        self.assertEqual(fields, frozenset({"region"}))
        self.assertEqual(_dimension_ambiguities(question, filter_fields=fields), ())
        spec = resolve_spec(CONFIG, question, METRIC_CHOICE, filter_fields=fields)
        self.assertIsNone(spec["dimension"])
        context = _context(question, filters=CONFIRMED_FILTERS)
        self.assertEqual(context.filter_fields, frozenset({"region"}))
        contract = build_contract(context, filters=CONFIRMED_FILTERS)
        self.assertEqual(contract.expected_groups, ())
        self.assertEqual(tuple((t.field, t.value_text) for t in contract.filters),
                         (("region", "'A'"),))
        self.assertTrue(validate_contract(FILTERED_SCALAR_SQL, FRAME, contract).passed)

    def test_confirmed_filter_contract_rejects_added_group_by(self):
        context = _context("区域A的总收入。", filters=CONFIRMED_FILTERS)
        contract = build_contract(context, filters=CONFIRMED_FILTERS)
        with self.assertRaises(ContractError) as raised:
            validate_contract(FILTERED_GROUP_SQL, FRAME, contract)
        self.assertEqual(raised.exception.category, CONTRACT_GROUP_BY)
        diagnostic = raised.exception.diagnostics[0]
        self.assertEqual(diagnostic.expected_fields, ())
        self.assertEqual(diagnostic.actual_fields, ("region",))

    def test_benchmark_case_uses_real_question_and_confirmed_filter(self):
        case = next(c for c in benchmark.CASES
                    if c.case_id == "explicit_filter_region_a_revenue")
        config, context, contract = benchmark._prepare_case(case, FRAME)
        self.assertEqual(context.goal, case.question)
        self.assertEqual(context.filter_fields, frozenset({"region"}))
        self.assertIsNone(context.spec["dimension"])
        self.assertEqual(contract.expected_groups, ())
        self.assertEqual(config.fingerprint, CONFIG.fingerprint)
        outcome = benchmark.evaluate_case(case)
        self.assertEqual(outcome.observed_status, benchmark.STATUS_ANSWERABLE)
        self.assertTrue(outcome.result_matched)


class AmbiguityTests(unittest.TestCase):
    """方向不明或筛选值未确认：必须澄清，不能靠单个关键词推断。"""

    def test_bare_region_income_requires_clarification(self):
        pending = _dimension_ambiguities("区域收入")
        self.assertEqual(len(pending), 1)
        self.assertIn("dimension:region", pending[0].options)
        self.assertIn(NO_DIMENSION_CHOICE, pending[0].options)
        with self.assertRaises(SemanticError) as raised:
            resolve_spec(CONFIG, "区域收入", METRIC_CHOICE)
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")
        with self.assertRaises(SemanticError) as raised:
            _context("区域收入")
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")

    def test_bare_region_income_case_is_clarified_in_offline_pipeline(self):
        case = _case(case_id="ambiguous_bare_region_income", question="区域收入",
                     goal="区域收入", choices=METRIC_CHOICE, filters=(),
                     expected_status=benchmark.STATUS_CLARIFY, expected_contract=None,
                     expected_result=(), candidate_sql=None,
                     expected_block_category="AMBIGUITY_UNRESOLVED")
        outcome = benchmark.evaluate_case(case)
        self.assertEqual(outcome.observed_status, benchmark.STATUS_CLARIFY)
        self.assertEqual(outcome.rejection_category, "AMBIGUITY_UNRESOLVED")
        self.assertTrue(outcome.behavior_correct)

    def test_value_in_question_is_not_inferred_as_filter(self):
        """问题里有'A'但没有已确认筛选条件时，不得推断出筛选值 A。"""
        pending = _dimension_ambiguities("区域A的总收入")
        self.assertEqual(len(pending), 1)
        with self.assertRaises(SemanticError) as raised:
            resolve_spec(CONFIG, "区域A的总收入", METRIC_CHOICE)
        self.assertEqual(raised.exception.category, "AMBIGUITY_UNRESOLVED")
        case = _case(case_id="unconfirmed_region_a_filter", question="区域A的总收入",
                     goal="区域A的总收入", choices=METRIC_CHOICE, filters=(),
                     expected_status=benchmark.STATUS_CLARIFY, expected_contract=None,
                     expected_result=(), candidate_sql=None,
                     expected_block_category="AMBIGUITY_UNRESOLVED")
        outcome = benchmark.evaluate_case(case)
        self.assertEqual(outcome.observed_status, benchmark.STATUS_CLARIFY)
        self.assertTrue(outcome.behavior_correct)

    def test_explicit_no_group_choice_resolves_ambiguity(self):
        spec = resolve_spec(CONFIG, "区域收入",
                            {**METRIC_CHOICE, "dimension": NO_DIMENSION_CHOICE})
        self.assertIsNone(spec["dimension"])
        context = _context("区域收入",
                           choices={**METRIC_CHOICE, "dimension": NO_DIMENSION_CHOICE})
        self.assertEqual(build_contract(context).expected_groups, ())

    def test_explicit_dimension_choice_resolves_ambiguity(self):
        spec = resolve_spec(CONFIG, "区域收入",
                            {**METRIC_CHOICE, "dimension": "dimension:region"})
        self.assertEqual(spec["dimension"], "region")
        context = _context("区域收入",
                           choices={**METRIC_CHOICE, "dimension": "dimension:region"})
        self.assertEqual(build_contract(context).expected_groups, ("region",))

    def test_step_question_with_bare_region_word_is_blocked(self):
        context = _context("按区域统计收入")
        pending = step_ambiguities(context, "区域收入明细")
        # 目标已确认按区域分组；以下步骤表述方向不明，仍要求澄清。
        self.assertTrue(any(item.id == "dimension" for item in pending))


class FilterValueSourceTests(unittest.TestCase):
    """筛选值只来自显式已确认条件；语义层只接收字段名，不访问数据行。"""

    def test_confirmed_filter_fields_only_carry_field_names(self):
        for filters in (
            CONFIRMED_FILTERS,
            ({"field": "region", "op": "=", "value": "Z"},),
            ("region",),
            frozenset({"region"}),
        ):
            with self.subTest(条件=filters):
                self.assertEqual(confirmed_filter_fields(filters), frozenset({"region"}))
        self.assertEqual(confirmed_filter_fields(None), frozenset())
        with self.assertRaises(SemanticError):
            confirmed_filter_fields("A")
        with self.assertRaises(SemanticError):
            confirmed_filter_fields(({"value": "A"},))

    def test_filter_fields_do_not_change_value_handling(self):
        """同一字段名、不同值，对消歧结果没有影响：值根本不进入语义层。"""
        a = resolve_spec(CONFIG, "区域A的总收入", METRIC_CHOICE,
                         filter_fields=confirmed_filter_fields(CONFIRMED_FILTERS))
        z = resolve_spec(CONFIG, "区域A的总收入", METRIC_CHOICE,
                         filter_fields=confirmed_filter_fields(
                             ({"field": "region", "op": "=", "value": "Z"},)))
        self.assertEqual(a["dimension"], z["dimension"])
        self.assertIsNone(a["dimension"])

    def test_contract_without_filters_has_no_filter_and_rejects_invented_where(self):
        context = _context("区域收入",
                           choices={**METRIC_CHOICE, "dimension": NO_DIMENSION_CHOICE})
        contract = build_contract(context)
        self.assertEqual(contract.filters, ())
        with self.assertRaises(ContractError) as raised:
            validate_contract(FILTERED_SCALAR_SQL, FRAME, contract)
        self.assertEqual(raised.exception.category, CONTRACT_FILTER)

    def test_semantic_disambiguation_never_reads_frame(self):
        """消歧入口不接受 DataFrame，源码也不访问数据行或列值。"""
        for function in (detect_ambiguities, resolve_spec, confirmed_filter_fields,
                         semantic._grouping_dimensions, semantic._mentioned_dimensions):
            with self.subTest(函数=function.__name__):
                source = inspect.getsource(function)
                for token in ("frame", "iterrows", "itertuples", ".values", "tolist",
                              "dotenv", "os.environ"):
                    self.assertNotIn(token, source)
        self.assertNotIn("frame", inspect.signature(build_contract).parameters)
        self.assertNotIn("frame", inspect.signature(detect_ambiguities).parameters)
        self.assertNotIn("frame", inspect.signature(resolve_spec).parameters)


if __name__ == "__main__":
    unittest.main()
