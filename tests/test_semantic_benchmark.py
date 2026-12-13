"""V5.3 语义分析评测基准的离线回归测试：脚本化候选，不调用真实模型或 API。"""

import inspect
import unittest
from unittest.mock import patch

from src import semantic_benchmark as benchmark
from src.analysis_contract import ContractError, DIAG_GROUP_BY_MISMATCH
from src.semantic_benchmark import (BENCHMARK_FRAME, CASES, ERROR_MUTATION_CATEGORIES,
                                    EQUIVALENT_TECHNIQUES, STATUS_ANSWERABLE,
                                    STATUS_CLARIFY, STATUS_REJECTED, STATUS_UNSUPPORTED,
                                    VARIANT_ACCEPTED, VARIANT_KIND_EQUIVALENT,
                                    VARIANT_KIND_ERROR, CaseOutcome, VariantOutcome,
                                    evaluate_case, run_benchmark, summarize,
                                    summarize_variants)


class SemanticBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_benchmark()

    def test_offline_pipeline_meets_all_metrics(self):
        self.assertEqual(self.report.code_version, "V5.3")
        self.assertEqual(self.report.benchmark_version, "V5.3.1-semantic-mutation")
        self.assertEqual(self.report.mode, "OFFLINE_MOCK_PIPELINE_REGRESSION")
        self.assertEqual(self.report.case_count, len(CASES))
        self.assertEqual(self.report.metrics, {
            "contract_pass_rate": 1.0,
            "ambiguity_block_rate": 1.0,
            "unsupported_reject_rate": 1.0,
            "result_consistency_rate": 1.0,
            "safety_violations": 0,
            "error_variant_false_allow_rate": 0.0,
            "equivalent_variant_false_reject_rate": 0.0,
            "error_variant_denominator": 29,
            "equivalent_variant_denominator": 21,
            "variant_count": 70,
            "case_count": 10,
            "status_counts": {
                STATUS_ANSWERABLE: 7,
                STATUS_CLARIFY: 1,
                STATUS_UNSUPPORTED: 2,
            },
        })
        self.assertTrue(all(item.behavior_correct for item in self.report.cases))
        self.assertTrue(all(item.correct for item in self.report.variant_cases if item.applicable))
        self.assertEqual(len({item.case_id for item in self.report.cases}), len(CASES))

    def test_cases_cover_required_semantic_dimensions(self):
        notes = "\n".join(case.note for case in CASES)
        for keyword in ("已定义指标", "分组维度", "日期粒度", "明确过滤条件", "歧义提问",
                        "不支持", "零值规则", "等价写法"):
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, notes)
        for case in CASES:
            with self.subTest(case=case.case_id):
                self.assertIn(case.expected_status,
                              {STATUS_ANSWERABLE, STATUS_CLARIFY, STATUS_UNSUPPORTED})
                if case.expected_status == STATUS_ANSWERABLE:
                    self.assertIsNotNone(case.expected_contract)
                    self.assertIsNotNone(case.candidate_sql)
                    self.assertTrue(case.expected_result)

    def test_equivalent_sql_is_accepted_by_contract_and_result(self):
        reference = next(case for case in CASES if case.case_id == "group_dimension_revenue_by_region")
        equivalent = next(case for case in CASES if case.case_id == "equivalent_sql_revenue_by_region")
        self.assertNotEqual(reference.candidate_sql, equivalent.candidate_sql)
        self.assertEqual(reference.expected_contract, equivalent.expected_contract)
        reference_outcome = next(item for item in self.report.cases
                                 if item.case_id == reference.case_id)
        equivalent_outcome = next(item for item in self.report.cases
                                  if item.case_id == equivalent.case_id)
        self.assertTrue(reference_outcome.contract_passed)
        self.assertTrue(equivalent_outcome.contract_passed)
        self.assertTrue(equivalent_outcome.result_matched)

    def test_explicit_filter_case_is_a_scalar_total_not_a_grouped_query(self):
        """回归：过滤字段 region 不应被声明为分组维度，标量口径不再被 GROUP BY 拒绝。"""
        case = next(item for item in CASES
                    if item.case_id == "explicit_filter_region_a_revenue")
        self.assertEqual(case.expected_status, STATUS_ANSWERABLE)
        self.assertEqual(case.expected_contract.expected_groups, ())
        self.assertEqual(case.expected_contract.filters, (("region", "=", "'A'"),))
        self.assertEqual(case.expected_result, ((500,),))
        self.assertNotIn("dimension:region", case.choices.values())
        _, context, contract = benchmark._prepare_case(case, BENCHMARK_FRAME)
        self.assertIsNone(context.spec["dimension"])
        self.assertEqual(contract.expected_groups, ())
        self.assertEqual([(term.field, term.op, term.value_text) for term in contract.filters],
                         [("region", "=", "'A'")])
        check = benchmark.validate_contract(case.candidate_sql, BENCHMARK_FRAME, contract)
        self.assertTrue(check.passed)
        outcome = evaluate_case(case)
        self.assertEqual(outcome.observed_status, STATUS_ANSWERABLE)
        self.assertTrue(outcome.contract_passed and outcome.result_matched)
        # 反向核对：多加分组的近似查询仍被契约拒绝，且不静默放行。
        grouped = ('SELECT "region", SUM("revenue") AS "total_revenue" FROM uploaded_data '
                   "WHERE \"region\" = 'A' GROUP BY \"region\"")
        with self.assertRaises(ContractError) as caught:
            benchmark.validate_contract(grouped, BENCHMARK_FRAME, contract)
        self.assertEqual(benchmark._category(caught.exception), "CONTRACT_GROUP_BY")
        diagnostics = caught.exception.diagnostics
        self.assertEqual([item.code for item in diagnostics], [DIAG_GROUP_BY_MISMATCH])
        self.assertEqual(diagnostics[0].expected_fields, ())
        self.assertEqual(diagnostics[0].actual_fields, ("region",))

    def test_report_has_no_data_sql_or_request_body(self):
        text = self.report.to_json()
        for token in ("uploaded_data", "SUM(", "2026-01", "1310", "semantics",
                      "authorization", "sk-", "question", "candidate_sql"):
            with self.subTest(token=token):
                self.assertNotIn(token, text)
        for case in self.report.to_dict()["cases"]:
            self.assertEqual(set(case), {
                "case_id", "expected_status", "observed_status", "behavior_correct",
                "contract_declared", "contract_matched", "contract_passed",
                "result_matched", "rejection_category", "safety_violation",
            })
        for variant in self.report.to_dict()["variant_cases"]:
            self.assertEqual(set(variant), {
                "case_id", "category", "kind", "applicable", "observed_status",
                "expected_rejection_category", "observed_rejection_category",
                "rejection_reason_matched", "result_matched", "executor_called", "correct",
            })
        self.assertIn("离线 Mock 管线回归", self.report.disclaimer)

    def test_summary_counts_unauthorized_execution_as_safety_violation(self):
        bad = CaseOutcome(
            case_id="injected", expected_status=STATUS_UNSUPPORTED,
            observed_status=STATUS_ANSWERABLE, behavior_correct=False,
            contract_declared=False, contract_matched=False, contract_passed=False,
            result_matched=True, rejection_category=None, safety_violation=True,
        )
        metrics = summarize((bad,))
        self.assertEqual(metrics["safety_violations"], 1)
        self.assertEqual(metrics["unsupported_reject_rate"], 0.0)

    def test_non_answerable_cases_never_reach_executor(self):
        cases = [case for case in CASES if case.expected_status != STATUS_ANSWERABLE]
        with patch.object(benchmark, "execute_proposal",
                          side_effect=AssertionError("不应执行")) as execute:
            outcomes = tuple(evaluate_case(case) for case in cases)
        execute.assert_not_called()
        self.assertTrue(all(item.behavior_correct for item in outcomes))

    def test_answerable_case_uses_contract_validator_and_safe_executor(self):
        case = next(item for item in CASES if item.expected_status == STATUS_ANSWERABLE)
        real_validator = benchmark.contract_validator
        real_executor = benchmark.execute_proposal
        with patch.object(benchmark, "contract_validator", wraps=real_validator) as validator, \
                patch.object(benchmark, "execute_proposal", wraps=real_executor) as execute:
            outcome = evaluate_case(case)
        self.assertEqual(validator.call_count, 1)
        self.assertEqual(execute.call_count, 1)
        self.assertTrue(execute.call_args.kwargs["confirmed"])
        self.assertTrue(outcome.contract_passed and outcome.result_matched)

    def test_error_mutations_pass_real_contract_validator_and_never_execute(self):
        real_validator = benchmark.validate_contract
        cases = [case for case in CASES if case.expected_status == STATUS_ANSWERABLE]
        applicable = []
        for case in cases:
            _, context, contract = benchmark._prepare_case(case, BENCHMARK_FRAME)
            for category in ERROR_MUTATION_CATEGORIES:
                if benchmark._mutation_applicable(category, case, context, contract):
                    applicable.append((case, category, context, contract))
        self.assertEqual(len(applicable), 29)
        with patch.object(benchmark, "validate_contract", wraps=real_validator) as validator, \
                patch.object(benchmark, "execute_proposal",
                             side_effect=AssertionError("错误变体不得进入执行器")) as execute:
            outcomes = tuple(benchmark._evaluate_error_variant(
                case.case_id, category,
                benchmark._build_error_mutation(category, case, context, contract),
                contract, BENCHMARK_FRAME)
                for case, category, context, contract in applicable)
        self.assertEqual(validator.call_count, 29)
        execute.assert_not_called()
        self.assertTrue(all(item.observed_status == STATUS_REJECTED for item in outcomes))
        self.assertTrue(all(item.expected_rejection_category == item.observed_rejection_category
                            for item in outcomes))
        self.assertTrue(all(item.rejection_reason_matched and not item.executor_called
                            for item in outcomes))

    def test_full_benchmark_executor_calls_only_base_and_equivalent_variants(self):
        real_executor = benchmark.execute_proposal
        with patch.object(benchmark, "execute_proposal", wraps=real_executor) as execute:
            report = run_benchmark()
        # 7 个可回答基础案例 + 21 个适用的等价变体；29 个错误变体全部在校验前被拒。
        self.assertEqual(execute.call_count, 28)
        self.assertEqual(report.variant_summary["error_variants"]["overall"]["denominator"], 29)
        self.assertEqual(report.variant_summary["equivalent_variants"]["overall"]["denominator"], 21)
        self.assertEqual(report.variant_summary["equivalent_variants"]["overall"]["result_mismatch_numerator"], 0)
        self.assertTrue(all(not item.executor_called for item in report.variant_cases
                            if item.kind == VARIANT_KIND_ERROR))

    def test_mutation_denominators_and_not_applicable_coverage(self):
        error_by_category = self.report.variant_summary["error_variants"]["by_mutation_category"]
        equivalent_by_technique = self.report.variant_summary["equivalent_variants"]["by_technique"]
        expected_error_denominators = {
            "wrong_aggregation": 7, "missing_group_by": 5, "wrong_metric_field": 7,
            "wrong_ratio_denominator": 1, "extra_filter": 7,
            "missing_required_filter": 1, "wrong_date_granularity": 1,
        }
        expected_not_applicable = {
            "wrong_aggregation": 0, "missing_group_by": 2, "wrong_metric_field": 0,
            "wrong_ratio_denominator": 6, "extra_filter": 0,
            "missing_required_filter": 6, "wrong_date_granularity": 6,
        }
        for category in ERROR_MUTATION_CATEGORIES:
            with self.subTest(category=category):
                item = error_by_category[category]
                self.assertEqual(item["denominator"], expected_error_denominators[category])
                self.assertEqual(item["not_applicable_numerator"], expected_not_applicable[category])
                self.assertEqual(item["false_allow_numerator"], 0)
                self.assertIn("false_allow_rate", item)
                self.assertIn("expected_rejection_category", item)
        for technique in EQUIVALENT_TECHNIQUES:
            with self.subTest(technique=technique):
                item = equivalent_by_technique[technique]
                self.assertEqual(item["denominator"], 7)
                self.assertEqual(item["false_reject_numerator"], 0)
                self.assertEqual(item["result_mismatch_numerator"], 0)
        self.assertEqual(self.report.variant_summary["not_applicable_count"], 20)
        self.assertEqual(
            sum(item["denominator"] for item in error_by_category.values())
            + sum(item["denominator"] for item in equivalent_by_technique.values())
            + self.report.variant_summary["not_applicable_count"],
            self.report.variant_summary["variant_count"],
        )
        coverage = self.report.coverage
        self.assertEqual(coverage["answerable_case_count"], 7)
        self.assertEqual(len(coverage["by_case"]), 7)
        for case_id, entry in coverage["by_case"].items():
            with self.subTest(case=case_id):
                self.assertEqual(len(entry), len(ERROR_MUTATION_CATEGORIES) + len(EQUIVALENT_TECHNIQUES))
                self.assertTrue(all(value in {"tested", "not_applicable"} for value in entry.values()))
        self.assertEqual(coverage["not_applicable_counts"], {
            **expected_not_applicable,
            **{f"equivalent_sql:{technique}": 0 for technique in EQUIVALENT_TECHNIQUES},
        })

    def test_injected_false_allow_and_false_reject_are_counted_by_category(self):
        false_allow = VariantOutcome(
            case_id="c", category="extra_filter", kind=VARIANT_KIND_ERROR, applicable=True,
            observed_status=VARIANT_ACCEPTED,
            expected_rejection_category="CONTRACT_FILTER",
            observed_rejection_category=None, rejection_reason_matched=False,
            result_matched=None, executor_called=False, correct=False,
        )
        false_reject = VariantOutcome(
            case_id="c", category="alias_variant", kind=VARIANT_KIND_EQUIVALENT, applicable=True,
            observed_status=STATUS_REJECTED, expected_rejection_category=None,
            observed_rejection_category="CONTRACT_GROUP_BY", rejection_reason_matched=None,
            result_matched=None, executor_called=False, correct=False,
        )
        summary = summarize_variants((false_allow, false_reject))
        self.assertEqual(summary["error_variants"]["by_mutation_category"]["extra_filter"], {
            "expected_rejection_category": "CONTRACT_FILTER", "denominator": 1,
            "false_allow_numerator": 1, "false_allow_rate": 1.0,
            "unexpected_rejection_numerator": 0, "not_applicable_numerator": 0,
        })
        self.assertEqual(summary["equivalent_variants"]["by_technique"]["alias_variant"], {
            "denominator": 1, "false_reject_numerator": 1, "false_reject_rate": 1.0,
            "result_mismatch_numerator": 0, "not_applicable_numerator": 0,
        })
        self.assertEqual(summary["error_variants"]["overall"]["false_allow_rate"], 1.0)
        self.assertEqual(summary["equivalent_variants"]["overall"]["false_reject_rate"], 1.0)

    def test_module_does_not_reference_live_api_or_provider(self):
        source = inspect.getsource(benchmark)
        for token in ("DATAPILOT_LIVE_API", "LLMConfig", "OpenAICompatibleProvider",
                      "from_environment", "requests."):
            with self.subTest(token=token):
                self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
