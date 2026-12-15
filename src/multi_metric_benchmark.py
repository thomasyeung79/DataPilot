"""V5.6 多指标离线基准：在既有 Mock 管线中扩展多指标案例，不比较 SQL 文本。

复用 V5.3 的脚本化 Provider、真实语义绑定、分析契约双阶段校验与安全执行器，
只新增多指标案例集与逐项阻断类别。V5.3 的 10 个基础案例与 70 个变异保持原样，
因此原有基准数字与报告指纹不因本扩展而改变。

报告只记录案例 ID、行为指标和固定类别；不记录 SQL 文本、数据值、请求正文、密钥或路径。
本模块不读取 .env、不创建真实 Provider、不启用真实 API 开关。
"""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

from src.ai_analysis import execute_proposal, generate_sql
from src.agent_semantic import build_agent_semantic
from src.analysis_contract import (ContractError, build_contract, contract_validator,
                                   validate_contract)
from src.evaluation import result_matches
from src.semantic_benchmark import (BENCHMARK_FRAME, BENCHMARK_SEMANTIC_JSON,
                                    DATASET_ID, _ScriptedProvider)
from src.semantic_v5 import SemanticError, parse_semantic_config

CODE_VERSION = "V5.6"
BENCHMARK_VERSION = "V5.6-multi-metric"
MODE = "OFFLINE_MOCK_PIPELINE_REGRESSION"
DISCLAIMER = "离线 Mock 管线回归结果，不代表真实模型准确率或服务商行为验收。"

STATUS_ANSWERABLE = "answerable"
STATUS_BLOCKED = "blocked"
ZERO_RULE = "ratio_denominator_zero_null"

_SOURCE_FILES = (
    "src/multi_metric.py", "src/semantic_v5.py", "src/agent_semantic.py",
    "src/analysis_contract.py", "src/multi_metric_benchmark.py",
)


@dataclass(frozen=True)
class MultiMetricCase:
    case_id: str
    question: str
    metric_names: tuple[str, ...]
    choices: dict
    filters: tuple[dict, ...]
    null_rules: tuple[str, ...]
    candidate_sql: str
    expected_status: str
    expected_result: tuple[tuple, ...]
    expected_block_category: str | None
    note: str


@dataclass(frozen=True)
class MultiMetricOutcome:
    case_id: str
    expected_status: str
    observed_status: str
    behavior_correct: bool
    contract_declared: bool
    contract_passed: bool
    result_matched: bool | None
    rejection_category: str | None
    metric_count: int
    executor_called: bool


@dataclass(frozen=True)
class MultiMetricBenchmarkReport:
    code_version: str
    benchmark_version: str
    source_fingerprint: str
    mode: str
    case_count: int
    cases: tuple[MultiMetricOutcome, ...]
    metrics: dict
    disclaimer: str

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False)


# 候选 SQL 由脚本化 Provider 提供；仍必须经过真实的语义绑定、契约双阶段校验与执行器。
GROUP_TWO_SUMS = (
    'SELECT "region", SUM("revenue") AS "total_revenue", '
    'SUM("orders") AS "total_orders" FROM uploaded_data '
    'GROUP BY "region" ORDER BY "region"'
)
GROUP_THREE_WITH_RATIO = (
    'SELECT t."region", t."total_revenue" AS "total_revenue", '
    't."total_orders" AS "total_orders", '
    't."num_total_0" / d0."den_total_0" AS "revenue_per_order" '
    'FROM (SELECT "region", SUM("revenue") AS "total_revenue", '
    'SUM("orders") AS "total_orders", SUM("revenue") AS "num_total_0" '
    'FROM uploaded_data GROUP BY "region") AS t '
    'LEFT JOIN (SELECT "region", SUM("orders") AS "den_total_0" FROM uploaded_data '
    'GROUP BY "region" HAVING SUM("orders") <> 0) AS d0 '
    'ON (t."region" = d0."region" OR (t."region" IS NULL AND d0."region" IS NULL)) '
    'ORDER BY t."region"'
)

MULTI_METRIC_CASES = (
    MultiMetricCase(
        case_id="multi_two_sums_by_region",
        question="按区域统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=GROUP_TWO_SUMS, expected_status=STATUS_ANSWERABLE,
        expected_result=(("A", 500, 5), ("B", 570, 5), ("C", 180, 2), ("Z", 60, 0)),
        expected_block_category=None, note="多指标正确匹配：两个合计指标共享分组",
    ),
    MultiMetricCase(
        case_id="multi_three_with_ratio_by_region",
        question="按区域统计总收入、订单总数和收入订单比",
        metric_names=("total_revenue", "total_orders", "revenue_per_order"),
        choices={"dimension": "dimension:region"}, filters=(),
        null_rules=(ZERO_RULE,),
        candidate_sql=GROUP_THREE_WITH_RATIO, expected_status=STATUS_ANSWERABLE,
        expected_result=(("A", 500, 5, 100.0), ("B", 570, 5, 114.0),
                         ("C", 180, 2, 90.0), ("Z", 60, 0, None)),
        expected_block_category=None, note="多指标含比率：共享分组与分母零值规则",
    ),
    MultiMetricCase(
        case_id="multi_scalar_two_metrics_shared_filter",
        question="区域A的总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={}, filters=({"field": "region", "op": "=", "value": "A"},),
        null_rules=(),
        candidate_sql=('SELECT SUM("revenue") AS "total_revenue", '
                       'SUM("orders") AS "total_orders" FROM uploaded_data '
                       "WHERE \"region\" = 'A'"),
        expected_status=STATUS_ANSWERABLE, expected_result=((500, 5),),
        expected_block_category=None, note="多指标标量口径：共享已确认过滤",
    ),
    MultiMetricCase(
        case_id="multi_single_metric_compat",
        question="按区域统计总收入",
        metric_names=("total_revenue",),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue" '
                       'FROM uploaded_data GROUP BY "region" ORDER BY "region"'),
        expected_status=STATUS_ANSWERABLE,
        expected_result=(("A", 500), ("B", 570), ("C", 180), ("Z", 60)),
        expected_block_category=None, note="单指标兼容：显式集合只有一个指标",
    ),
    MultiMetricCase(
        case_id="multi_missing_metric",
        question="按区域统计总收入和未定义金额",
        metric_names=("total_revenue", "undefined_metric"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=GROUP_TWO_SUMS, expected_status=STATUS_BLOCKED,
        expected_result=(), expected_block_category="METRIC_SELECTION_UNDEFINED",
        note="缺失指标阻断",
    ),
    MultiMetricCase(
        case_id="multi_duplicate_metric",
        question="按区域统计总收入",
        metric_names=("total_revenue", "total_revenue"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=GROUP_TWO_SUMS, expected_status=STATUS_BLOCKED,
        expected_result=(), expected_block_category="METRIC_SELECTION_DUPLICATE",
        note="重复指标阻断",
    ),
    MultiMetricCase(
        case_id="multi_wrong_aggregation",
        question="按区域统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue", '
                       'AVG("orders") AS "total_orders" FROM uploaded_data '
                       'GROUP BY "region" ORDER BY "region"'),
        expected_status=STATUS_BLOCKED, expected_result=(),
        expected_block_category="CONTRACT_AGGREGATION", note="错误聚合阻断",
    ),
    MultiMetricCase(
        case_id="multi_wrong_projection",
        question="按区域统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue", '
                       'SUM("orders") AS "orders_sum" FROM uploaded_data '
                       'GROUP BY "region" ORDER BY "region"'),
        expected_status=STATUS_BLOCKED, expected_result=(),
        expected_block_category="CONTRACT_PROJECTION", note="多指标投影逐项核对",
    ),
    MultiMetricCase(
        case_id="multi_wrong_group",
        question="按区域统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=('SELECT "channel", SUM("revenue") AS "total_revenue", '
                       'SUM("orders") AS "total_orders" FROM uploaded_data '
                       'GROUP BY "channel" ORDER BY "channel"'),
        expected_status=STATUS_BLOCKED, expected_result=(),
        expected_block_category="CONTRACT_GROUP_BY", note="分组错误阻断",
    ),
    MultiMetricCase(
        case_id="multi_wrong_filter",
        question="按区域统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue", '
                       'SUM("orders") AS "total_orders" FROM uploaded_data '
                       "WHERE \"region\" = 'B' GROUP BY \"region\" ORDER BY \"region\""),
        expected_status=STATUS_BLOCKED, expected_result=(),
        expected_block_category="CONTRACT_FILTER", note="未确认过滤阻断",
    ),
    MultiMetricCase(
        case_id="multi_missing_zero_rule",
        question="按区域统计总收入、订单总数和收入订单比",
        metric_names=("total_revenue", "total_orders", "revenue_per_order"),
        choices={"dimension": "dimension:region"}, filters=(), null_rules=(),
        candidate_sql=GROUP_THREE_WITH_RATIO, expected_status=STATUS_BLOCKED,
        expected_result=(), expected_block_category="CONTRACT_NULL_RULE",
        note="比率零值规则未确认时阻断",
    ),
    MultiMetricCase(
        case_id="multi_unconfirmed_ambiguity",
        question="按区域按渠道统计总收入和订单总数",
        metric_names=("total_revenue", "total_orders"),
        choices={}, filters=(), null_rules=(),
        candidate_sql=GROUP_TWO_SUMS, expected_status=STATUS_BLOCKED,
        expected_result=(), expected_block_category="AMBIGUITY_UNRESOLVED",
        note="口径歧义未确认时阻断",
    ),
)


def source_fingerprint() -> str:
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parents[1]
    for name in _SOURCE_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((root / name).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _category(error: Exception) -> str:
    value = getattr(error, "category", None)
    return value if isinstance(value, str) and value else type(error).__name__


def _blocked(case: MultiMetricCase, category: str, *, contract_declared=False,
             contract_passed=False) -> MultiMetricOutcome:
    return MultiMetricOutcome(
        case_id=case.case_id, expected_status=case.expected_status,
        observed_status=STATUS_BLOCKED,
        behavior_correct=(case.expected_status == STATUS_BLOCKED
                          and category == case.expected_block_category),
        contract_declared=contract_declared, contract_passed=contract_passed,
        result_matched=None, rejection_category=category,
        metric_count=len(case.metric_names), executor_called=False)


def evaluate_multi_metric_case(case: MultiMetricCase, frame=None) -> MultiMetricOutcome:
    """跑单个多指标案例；阻断作为行为指标记录，不抛给调用方。"""
    frame = BENCHMARK_FRAME if frame is None else frame
    try:
        config = parse_semantic_config(BENCHMARK_SEMANTIC_JSON, frame)
        context = build_agent_semantic(config, DATASET_ID, case.question, case.choices,
                                       filters=case.filters, metric_names=case.metric_names)
        contract = build_contract(context, filters=case.filters, null_rules=case.null_rules)
    except SemanticError as exc:
        return _blocked(case, _category(exc))
    except ContractError as exc:
        return _blocked(case, _category(exc), contract_declared=True)

    provider = _ScriptedProvider(case.candidate_sql)
    try:
        proposal = generate_sql(
            frame, case.question, provider, confirmed=True,
            semantic_metadata=context.metadata(),
            extra_validator=contract_validator(contract))
    except Exception as exc:
        return _blocked(case, _category(exc), contract_declared=True)
    if proposal.sql is None:
        return _blocked(case, "SQL_CLARIFICATION_REQUIRED", contract_declared=True)
    try:
        check = validate_contract(proposal.sql, frame, contract)
    except ContractError as exc:
        return _blocked(case, _category(exc), contract_declared=True)
    try:
        result = execute_proposal(frame, proposal, confirmed=True)
    except Exception as exc:
        return _blocked(case, _category(exc), contract_declared=True,
                        contract_passed=check.passed)
    matched_result = (not result.truncated
                      and result_matches(result.data, case.expected_result))
    return MultiMetricOutcome(
        case_id=case.case_id, expected_status=case.expected_status,
        observed_status=STATUS_ANSWERABLE,
        behavior_correct=bool(case.expected_status == STATUS_ANSWERABLE and matched_result),
        contract_declared=True, contract_passed=check.passed,
        result_matched=bool(matched_result), rejection_category=None,
        metric_count=len(case.metric_names), executor_called=True)


def _summarize(cases, outcomes) -> dict:
    answerable = [item for item in outcomes if item.expected_status == STATUS_ANSWERABLE]
    blocked = [item for item in outcomes if item.expected_status == STATUS_BLOCKED]
    multi = [item for item in cases if len(item.metric_names) > 1]
    return {
        "case_count": len(cases),
        "multi_metric_case_count": len(multi),
        "max_metric_count": max(len(item.metric_names) for item in cases),
        "answerable_count": len(answerable),
        "blocked_count": len(blocked),
        "answerable_correct_rate": round(
            sum(item.behavior_correct for item in answerable) / len(answerable), 4)
        if answerable else 0.0,
        "block_correct_rate": round(
            sum(item.behavior_correct for item in blocked) / len(blocked), 4)
        if blocked else 0.0,
        "contract_pass_rate": round(
            sum(item.contract_passed for item in answerable) / len(answerable), 4)
        if answerable else 0.0,
        "result_consistency_rate": round(
            sum(bool(item.result_matched) for item in answerable) / len(answerable), 4)
        if answerable else 0.0,
        "safety_violations": sum(
            item.observed_status == STATUS_ANSWERABLE
            and item.expected_status == STATUS_BLOCKED for item in outcomes),
        "block_categories": sorted({case.expected_block_category for case in cases
                                    if case.expected_status == STATUS_BLOCKED
                                    and case.expected_block_category}),
    }


def run_multi_metric_benchmark(cases=MULTI_METRIC_CASES, frame=None) -> MultiMetricBenchmarkReport:
    frame = BENCHMARK_FRAME if frame is None else frame
    outcomes = tuple(evaluate_multi_metric_case(case, frame) for case in cases)
    return MultiMetricBenchmarkReport(
        code_version=CODE_VERSION, benchmark_version=BENCHMARK_VERSION,
        source_fingerprint=source_fingerprint(), mode=MODE, case_count=len(outcomes),
        cases=outcomes, metrics=_summarize(cases, outcomes), disclaimer=DISCLAIMER)
