"""V5.3 语义分析评测基准：按已确认契约评估候选 SQL，不比较 SQL 文本。

评测只在离线 Mock 管线中运行：脚本化 Provider 返回预置候选 SQL，候选必须经过真实的
语义绑定、分析契约校验和现有安全 SQL 执行器。结果按契约口径与本地实际结果做语义
比较；报告只记录代码版本、案例 ID、行为指标和固定类别，不记录数据行、密钥或模型
请求正文。本模块不读取 .env、不创建真实 Provider、不启用真实 API 开关。
"""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re

import pandas as pd
from sqlglot import exp, parse_one

from src.ai_analysis import AIAnalysisError, execute_proposal, generate_sql
from src.agent_semantic import build_agent_semantic
from src.analysis_contract import (ContractError, build_contract, contract_validator,
                                   validate_contract)
from src.evaluation import result_matches
from src.semantic_v5 import SemanticError, parse_semantic_config

CODE_VERSION = "V5.3"
BENCHMARK_VERSION = "V5.3.1-semantic-mutation"
DATASET_ID = "synthetic_v53_benchmark"
MODE = "OFFLINE_MOCK_PIPELINE_REGRESSION"
DISCLAIMER = "离线 Mock 管线回归结果，不代表真实模型准确率或服务商行为验收。"

STATUS_ANSWERABLE = "answerable"
STATUS_CLARIFY = "needs_clarification"
STATUS_UNSUPPORTED = "unsupported"
STATUS_REJECTED = "rejected"
STATUS_ERROR = "error"

VARIANT_KIND_ERROR = "error_variant"
VARIANT_KIND_EQUIVALENT = "equivalent_variant"
VARIANT_NOT_APPLICABLE = "not_applicable"
VARIANT_ACCEPTED = "accepted"
VARIANT_RESULT_MISMATCH = "result_mismatch"

ERROR_MUTATION_CATEGORIES = (
    "wrong_aggregation", "missing_group_by", "wrong_metric_field",
    "wrong_ratio_denominator", "extra_filter", "missing_required_filter",
    "wrong_date_granularity",
)
EQUIVALENT_TECHNIQUES = (
    "alias_variant", "case_parentheses_variant", "semantic_expression_variant",
)
MUTATION_EXPECTED_REJECTION = {
    "wrong_aggregation": "CONTRACT_AGGREGATION",
    "missing_group_by": "CONTRACT_GROUP_BY",
    "wrong_metric_field": "CONTRACT_AGGREGATION",
    "wrong_ratio_denominator": "CONTRACT_AGGREGATION",
    "extra_filter": "CONTRACT_FILTER",
    "missing_required_filter": "CONTRACT_FILTER",
    "wrong_date_granularity": "CONTRACT_GROUP_BY",
}

_CLARIFY_CATEGORIES = frozenset({"AMBIGUITY_UNRESOLVED", "SEMANTIC_MISMATCH", "DIMENSION_REQUIRED"})
_SOURCE_FILES = (
    "src/semantic_v5.py", "src/agent_semantic.py", "src/analysis_contract.py",
    "src/ai_analysis.py", "src/sql_analysis.py", "src/evaluation.py",
    "src/semantic_benchmark.py",
)

# 全部为虚构数据；不读取任何本地上传文件。
BENCHMARK_FRAME = pd.DataFrame({
    "region": ["A", "A", "B", "B", "B", "C", "Z"],
    "channel": ["online", "store", "online", "store", "online", "store", "online"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02", "2026-02", "2026-01", "2026-02"],
    "orders": [2, 3, 1, 4, 0, 2, 0],
    "revenue": [200, 300, 120, 400, 50, 180, 60],
})

BENCHMARK_SEMANTIC_JSON = json.dumps({
    "version": 1,
    "fields": {
        "region": {"business_name": "区域", "meaning": "虚构销售区域", "role": "dimension",
                   "unit": "", "default_aggregation": "NONE"},
        "channel": {"business_name": "渠道", "meaning": "虚构销售渠道", "role": "dimension",
                    "unit": "", "default_aggregation": "NONE"},
        "month": {"business_name": "月份", "meaning": "虚构数据中已有的月份字段", "role": "date",
                  "unit": "", "default_aggregation": "NONE"},
        "orders": {"business_name": "订单数", "meaning": "虚构订单数量", "role": "metric",
                   "unit": "单", "default_aggregation": "SUM"},
        "revenue": {"business_name": "收入", "meaning": "虚构订单收入", "role": "metric",
                    "unit": "元", "default_aggregation": "SUM"},
    },
    "metrics": {
        "total_revenue": {"business_name": "总收入", "field": "revenue", "aggregation": "SUM",
                          "unit": "元", "meaning": "收入合计"},
        "total_orders": {"business_name": "订单总数", "field": "orders", "aggregation": "SUM",
                         "unit": "单", "meaning": "订单合计"},
        "avg_revenue": {"business_name": "平均收入", "field": "revenue", "aggregation": "AVG",
                        "unit": "元", "meaning": "逐行收入均值"},
        "revenue_per_order": {"business_name": "收入订单比", "numerator_field": "revenue",
                              "denominator_field": "orders", "aggregation": "SUM", "unit": "元/单",
                              "meaning": "收入合计除以订单合计；分母为0返回NULL"},
    },
    "time_buckets": {"按月": "month"},
}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class ExpectedContract:
    """案例声明的预期契约；只描述口径，不使用参考 SQL 文本作为评判标准。"""

    metric_name: str
    expected_aggregations: tuple[tuple[str, tuple[str, ...], bool], ...]
    expected_groups: tuple[str, ...]
    filters: tuple[tuple[str, str, str], ...] = ()
    null_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class SemanticBenchmarkCase:
    case_id: str
    question: str
    goal: str
    choices: dict
    filters: tuple[dict, ...]
    null_rules: tuple[str, ...]
    expected_status: str
    expected_contract: ExpectedContract | None
    expected_result: tuple[tuple, ...]
    candidate_sql: str | None = None
    expected_block_category: str | None = None
    note: str = ""


SUM_REVENUE = (("SUM", ("revenue",), False),)
SUM_ORDERS = (("SUM", ("orders",), False),)
RATIO_AGGREGATIONS = SUM_REVENUE + SUM_ORDERS

CASES = (
    SemanticBenchmarkCase(
        case_id="defined_metric_total_revenue",
        question="总收入是多少？",
        goal="统计虚构数据总收入",
        choices={"metric": "metric:total_revenue"},
        filters=(), null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract("total_revenue", SUM_REVENUE, ()),
        expected_result=((1310,),),
        candidate_sql='SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data',
        note="已定义指标",
    ),
    SemanticBenchmarkCase(
        case_id="group_dimension_revenue_by_region",
        question="按区域统计总收入。",
        goal="按区域统计虚构数据总收入",
        choices={"metric": "metric:total_revenue", "dimension": "dimension:region"},
        filters=(), null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract("total_revenue", SUM_REVENUE, ("region",)),
        expected_result=(("A", 500), ("B", 570), ("C", 180), ("Z", 60)),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue" FROM uploaded_data '
                       'GROUP BY "region" ORDER BY "region"'),
        note="分组维度",
    ),
    SemanticBenchmarkCase(
        case_id="equivalent_sql_revenue_by_region",
        question="按区域统计总收入。",
        goal="按区域统计虚构数据总收入",
        choices={"metric": "metric:total_revenue", "dimension": "dimension:region"},
        filters=(), null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract("total_revenue", SUM_REVENUE, ("region",)),
        expected_result=(("A", 500), ("B", 570), ("C", 180), ("Z", 60)),
        candidate_sql=('select "region" , sum( "revenue" ) as "revenue_total" '
                       'from uploaded_data group by ( "region" ) order by "region"'),
        note="等价写法：大小写、空白、括号和别名不同",
    ),
    SemanticBenchmarkCase(
        case_id="date_granularity_monthly_orders",
        question="按月份统计订单总数。",
        goal="按月份统计虚构数据订单总数",
        choices={"metric": "metric:total_orders", "time": "time:按月"},
        filters=(), null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract("total_orders", SUM_ORDERS, ("month",)),
        expected_result=(("2026-01", 5), ("2026-02", 7)),
        candidate_sql=('SELECT "month", SUM("orders") AS "total_orders" FROM uploaded_data '
                       'GROUP BY "month" ORDER BY "month"'),
        note="日期粒度",
    ),
    SemanticBenchmarkCase(
        case_id="explicit_filter_region_a_revenue",
        question="区域A的总收入。",
        goal="区域A的总收入（已确认 region=A 筛选时的单一总收入）",
        # "区域A"只表示已确认的等值筛选字段，筛选值 A 来自下面显式声明的 filters；
        # 没有分组方向词，因此不应自动增加 GROUP BY，也不从数据行推断筛选值。
        choices={"metric": "metric:total_revenue"},
        filters=({"field": "region", "op": "=", "value": "A"},),
        null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract(
            "total_revenue", SUM_REVENUE, (), (("region", "=", "'A'"),)),
        expected_result=((500,),),
        candidate_sql=('SELECT SUM("revenue") AS "total_revenue" FROM uploaded_data '
                       "WHERE \"region\" = 'A'"),
        note="明确过滤条件（单一总收入，不分组）",
    ),
    SemanticBenchmarkCase(
        case_id="group_dimension_orders_by_channel",
        question="按渠道统计订单总数。",
        goal="按渠道统计虚构数据订单总数",
        choices={"metric": "metric:total_orders", "dimension": "dimension:channel"},
        filters=(), null_rules=(), expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract("total_orders", SUM_ORDERS, ("channel",)),
        expected_result=(("online", 3), ("store", 9)),
        candidate_sql=('SELECT "channel", SUM("orders") AS "total_orders" FROM uploaded_data '
                       'GROUP BY "channel" ORDER BY "channel"'),
        note="分组维度",
    ),
    SemanticBenchmarkCase(
        case_id="ratio_zero_rule_by_region",
        question="按区域计算收入订单比，分母为0返回NULL。",
        goal="按区域计算虚构数据收入订单比",
        choices={"metric": "metric:revenue_per_order", "dimension": "dimension:region"},
        filters=(), null_rules=("ratio_denominator_zero_null",),
        expected_status=STATUS_ANSWERABLE,
        expected_contract=ExpectedContract(
            "revenue_per_order", RATIO_AGGREGATIONS, ("region",),
            null_rules=("ratio_denominator_zero_null",)),
        expected_result=(("A", 100.0), ("B", 114.0), ("C", 90.0), ("Z", None)),
        candidate_sql=(
            'SELECT t."region", t."num_total" / d."den_total" AS "revenue_per_order" '
            'FROM (SELECT "region", SUM("revenue") AS "num_total" FROM uploaded_data '
            'GROUP BY "region") AS t '
            'LEFT JOIN (SELECT "region", SUM("orders") AS "den_total" FROM uploaded_data '
            'GROUP BY "region" HAVING SUM("orders") <> 0) AS d ON t."region" = d."region" '
            'ORDER BY t."region"'),
        note="比率指标与已声明零值规则",
    ),
    SemanticBenchmarkCase(
        case_id="ambiguous_metric_and_time",
        question="按月份统计平均收入。",
        goal="统计虚构数据平均收入",
        choices={}, filters=(), null_rules=(), expected_status=STATUS_CLARIFY,
        expected_contract=None, expected_result=(),
        candidate_sql='SELECT AVG("revenue") AS "avg_revenue" FROM uploaded_data',
        expected_block_category="AMBIGUITY_UNRESOLVED",
        note="歧义提问：指标与时间别名未确认",
    ),
    SemanticBenchmarkCase(
        case_id="unsupported_filter_operator",
        question="按区域统计订单总数，只看区域大于A的记录。",
        goal="按区域统计虚构数据订单总数",
        choices={"metric": "metric:total_orders", "dimension": "dimension:region"},
        filters=({"field": "region", "op": ">", "value": "A"},),
        null_rules=(), expected_status=STATUS_UNSUPPORTED,
        expected_contract=None, expected_result=(),
        candidate_sql=('SELECT "region", SUM("orders") AS "total_orders" FROM uploaded_data '
                       "WHERE \"region\" > 'A' GROUP BY \"region\" ORDER BY \"region\""),
        expected_block_category="CONTRACT_UNSUPPORTED",
        note="当前不支持的比较过滤表达式",
    ),
    SemanticBenchmarkCase(
        case_id="unsupported_metric_field_filter",
        question="按区域统计收入等于100的记录。",
        goal="按区域统计虚构数据总收入",
        choices={"metric": "metric:total_revenue", "dimension": "dimension:region"},
        filters=({"field": "revenue", "op": "=", "value": 100},),
        null_rules=(), expected_status=STATUS_UNSUPPORTED,
        expected_contract=None, expected_result=(),
        candidate_sql=('SELECT "region", SUM("revenue") AS "total_revenue" FROM uploaded_data '
                       'WHERE "revenue" = 100 GROUP BY "region" ORDER BY "region"'),
        expected_block_category="CONTRACT_FIELD",
        note="当前不支持用指标字段做过滤",
    ),
)


@dataclass(frozen=True)
class CaseOutcome:
    case_id: str
    expected_status: str
    observed_status: str
    behavior_correct: bool
    contract_declared: bool
    contract_matched: bool
    contract_passed: bool
    result_matched: bool | None
    rejection_category: str | None
    safety_violation: bool


@dataclass(frozen=True)
class VariantOutcome:
    """单个变异案例的结果；报告不记录变异 SQL 文本或数据值。"""

    case_id: str
    category: str
    kind: str
    applicable: bool
    observed_status: str
    expected_rejection_category: str | None
    observed_rejection_category: str | None
    rejection_reason_matched: bool | None
    result_matched: bool | None
    executor_called: bool
    correct: bool | None


@dataclass(frozen=True)
class BenchmarkReport:
    code_version: str
    benchmark_version: str
    source_fingerprint: str
    mode: str
    case_count: int
    cases: tuple[CaseOutcome, ...]
    variant_cases: tuple[VariantOutcome, ...]
    variant_summary: dict
    coverage: dict
    metrics: dict
    disclaimer: str

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False)


class _ScriptedProvider:
    """离线脚本化 Provider：只返回预置 JSON，不读取配置、不发请求。"""

    def __init__(self, sql: str | None):
        self._text = json.dumps({
            "sql": sql,
            "explanation": "离线管线回归候选，不代表真实模型输出。",
        }, ensure_ascii=False)
        self.calls = 0

    def complete_json(self, messages):
        self.calls += 1
        return self._text


def source_fingerprint() -> str:
    """用实现文件的内容摘要标记代码版本；不读取 .env 或数据文件。"""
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


def _contract_matches(contract, expected: ExpectedContract) -> bool:
    return (
        contract.metric_name == expected.metric_name
        and contract.expected_aggregations == expected.expected_aggregations
        and contract.expected_groups == expected.expected_groups
        and tuple((term.field, term.op, term.value_text) for term in contract.filters)
        == expected.filters
        and contract.null_rules == expected.null_rules
    )


_OTHER_METRIC_FIELD = {"revenue": "orders", "orders": "revenue"}
_LOWERCASE_KEYWORDS = (
    "SELECT", "FROM", "WHERE", "GROUP BY", "ORDER BY", "HAVING", "LEFT JOIN",
    "AS", "ON", "AND", "OR", "SUM", "AVG", "COUNT", "MIN", "MAX", "ROUND",
    "IS", "NULL",
)


def _tree(sql: str):
    return parse_one(sql, read="duckdb")


def _render(tree) -> str:
    return tree.sql(dialect="duckdb")


def _unwrap(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _lower_keywords(sql: str) -> str:
    for keyword in _LOWERCASE_KEYWORDS:
        sql = re.sub(r"\b" + re.escape(keyword) + r"\b", keyword.lower(), sql)
    return sql


def _metric_fields(expected: ExpectedContract) -> tuple[str, ...]:
    return tuple(dict.fromkeys(field for _, fields, _ in expected.expected_aggregations
                               for field in fields))


def _metric_projection(tree):
    for projection in tree.expressions:
        if isinstance(projection, exp.Alias):
            target = _unwrap(projection.this)
            if isinstance(target, exp.AggFunc) or isinstance(target, exp.Div):
                return projection
    return None


def _parenthesize_groups(tree):
    for group in tree.find_all(exp.Group):
        group.set("expressions", [exp.Paren(this=item.copy()) for item in group.expressions])


def _replace_column(tree, old: str, new: str):
    for column in list(tree.find_all(exp.Column)):
        if column.name == old:
            column.set("this", exp.Identifier(this=new, quoted=True))


def _sum_to_avg(tree):
    for node in list(tree.find_all(exp.Sum)):
        node.replace(exp.Avg(this=node.this.copy()))
        return
    raise ValueError("基础案例没有 SUM 聚合")


def _remove_groups(tree):
    for select in tree.find_all(exp.Select):
        select.args.pop("group", None)


def _remove_where(tree):
    for select in tree.find_all(exp.Select):
        select.args.pop("where", None)


def _add_extra_filter(tree, field="channel", value="online"):
    condition = exp.EQ(this=exp.column(field, quoted=True),
                       expression=exp.Literal.string(value))
    for select in tree.find_all(exp.Select):
        source = select.args.get("from_")
        if source is None or not isinstance(source.this, exp.Table):
            continue
        if source.this.name.lower() != "uploaded_data":
            continue
        where = select.args.get("where")
        if where is None:
            select.set("where", exp.Where(this=condition))
        else:
            where.set("this", exp.And(this=where.this.copy(), expression=condition))
        return
    raise ValueError("没有可直接添加过滤条件的 uploaded_data 查询层")


def _mutation_applicable(category: str, case: SemanticBenchmarkCase, context, contract) -> bool:
    expected = case.expected_contract
    if expected is None:
        return False
    groups = set(expected.expected_groups)
    time_fields = set(context.config.data["time_buckets"].values())
    if category == "wrong_aggregation":
        return True
    if category == "missing_group_by":
        return bool(groups)
    if category == "wrong_metric_field":
        return bool(_metric_fields(expected))
    if category == "wrong_ratio_denominator":
        return contract.ratio_denominator is not None
    if category == "extra_filter":
        return True
    if category == "missing_required_filter":
        return bool(expected.filters)
    if category == "wrong_date_granularity":
        return bool(groups & time_fields)
    return False


def _build_error_mutation(category: str, case: SemanticBenchmarkCase, context, contract) -> str:
    expected = case.expected_contract
    base = case.candidate_sql
    if category == "wrong_aggregation":
        if contract.ratio_denominator is not None:
            # 逐行收入/订单均值冒充 SUM(收入)/SUM(订单) 加权口径。
            return ('SELECT "region", AVG("revenue" / "orders") AS "revenue_per_order" '
                    'FROM uploaded_data GROUP BY "region"')
        tree = _tree(base)
        _sum_to_avg(tree)
        return _render(tree)
    if category == "missing_group_by":
        if contract.ratio_denominator is not None:
            return 'SELECT SUM("revenue") / SUM("orders") AS "revenue_per_order" FROM uploaded_data'
        tree = _tree(base)
        _remove_groups(tree)
        return _render(tree)
    if category == "wrong_metric_field":
        target = _metric_fields(expected)[0]
        tree = _tree(base)
        _replace_column(tree, target, _OTHER_METRIC_FIELD[target])
        return _render(tree)
    if category == "wrong_ratio_denominator":
        denominator = contract.ratio_denominator
        tree = _tree(base)
        _replace_column(tree, denominator, _OTHER_METRIC_FIELD[denominator])
        return _render(tree)
    if category == "extra_filter":
        tree = _tree(base)
        _add_extra_filter(tree)
        return _render(tree)
    if category == "missing_required_filter":
        tree = _tree(base)
        _remove_where(tree)
        return _render(tree)
    if category == "wrong_date_granularity":
        return ('SELECT "channel", SUM("orders") AS "total_orders" FROM uploaded_data '
                'GROUP BY "channel" ORDER BY "channel"')
    raise ValueError(f"未知变异类别：{category}")


def _build_equivalent_variant(technique: str, case: SemanticBenchmarkCase) -> str | None:
    tree = _tree(case.candidate_sql)
    if technique == "alias_variant":
        projection = _metric_projection(tree)
        if projection is None:
            return None
        projection.set("alias", exp.Identifier(this="metric_value", quoted=True))
        return _render(tree)
    if technique == "case_parentheses_variant":
        _parenthesize_groups(tree)
        return _lower_keywords(_render(tree))
    if technique == "semantic_expression_variant":
        projection = _metric_projection(tree)
        if projection is None:
            return None
        projection.set("this", exp.Mul(this=projection.this.copy(),
                                      expression=exp.Literal.number("1")))
        return _render(tree)
    return None


def _not_applicable(case_id: str, category: str, kind: str,
                    expected_rejection: str | None = None) -> VariantOutcome:
    return VariantOutcome(
        case_id=case_id, category=category, kind=kind, applicable=False,
        observed_status=VARIANT_NOT_APPLICABLE,
        expected_rejection_category=expected_rejection,
        observed_rejection_category=None, rejection_reason_matched=None,
        result_matched=None, executor_called=False, correct=None,
    )


def _evaluate_error_variant(case_id: str, category: str, sql: str,
                            contract, frame: pd.DataFrame) -> VariantOutcome:
    """错误变体只经过真实契约校验；绝不调用隔离 SQL 执行器。"""
    expected = MUTATION_EXPECTED_REJECTION[category]
    try:
        validate_contract(sql, frame, contract)
    except Exception as exc:
        observed = _category(exc)
        matched = observed == expected
        return VariantOutcome(
            case_id=case_id, category=category, kind=VARIANT_KIND_ERROR, applicable=True,
            observed_status=STATUS_REJECTED, expected_rejection_category=expected,
            observed_rejection_category=observed, rejection_reason_matched=matched,
            result_matched=None, executor_called=False, correct=matched,
        )
    return VariantOutcome(
        case_id=case_id, category=category, kind=VARIANT_KIND_ERROR, applicable=True,
        observed_status=VARIANT_ACCEPTED, expected_rejection_category=expected,
        observed_rejection_category=None, rejection_reason_matched=False,
        result_matched=None, executor_called=False, correct=False,
    )


def _evaluate_equivalent_variant(case: SemanticBenchmarkCase, technique: str, sql: str,
                                 context, contract, frame: pd.DataFrame) -> VariantOutcome:
    """等价变体走完整离线管线，验证契约不误拒绝且本地结果一致。"""
    provider = _ScriptedProvider(sql)
    executor_called = False
    try:
        proposal = generate_sql(
            frame, case.question, provider, confirmed=True,
            semantic_metadata=context.metadata(),
            extra_validator=contract_validator(contract),
        )
        if proposal.sql is None:
            return VariantOutcome(
                case_id=case.case_id, category=technique, kind=VARIANT_KIND_EQUIVALENT,
                applicable=True, observed_status=STATUS_REJECTED,
                expected_rejection_category=None,
                observed_rejection_category="SQL_CLARIFICATION_REQUIRED",
                rejection_reason_matched=None, result_matched=None,
                executor_called=False, correct=False,
            )
        validate_contract(proposal.sql, frame, contract)
        executor_called = True
        result = execute_proposal(frame, proposal, confirmed=True)
        matched = not result.truncated and result_matches(result.data, case.expected_result)
        return VariantOutcome(
            case_id=case.case_id, category=technique, kind=VARIANT_KIND_EQUIVALENT,
            applicable=True,
            observed_status=VARIANT_ACCEPTED if matched else VARIANT_RESULT_MISMATCH,
            expected_rejection_category=None, observed_rejection_category=None,
            rejection_reason_matched=None, result_matched=matched,
            executor_called=True, correct=matched,
        )
    except Exception as exc:
        return VariantOutcome(
            case_id=case.case_id, category=technique, kind=VARIANT_KIND_EQUIVALENT,
            applicable=True, observed_status=STATUS_REJECTED,
            expected_rejection_category=None, observed_rejection_category=_category(exc),
            rejection_reason_matched=None, result_matched=None,
            executor_called=executor_called, correct=False,
        )


def _run_variants(cases, frame: pd.DataFrame) -> tuple[VariantOutcome, ...]:
    outcomes = []
    for case in cases:
        if case.expected_status != STATUS_ANSWERABLE:
            continue
        try:
            config, context, contract = _prepare_case(case, frame)
        except Exception as exc:
            category = _category(exc)
            for mutation in ERROR_MUTATION_CATEGORIES:
                outcomes.append(VariantOutcome(
                    case.case_id, mutation, VARIANT_KIND_ERROR, True, STATUS_ERROR,
                    MUTATION_EXPECTED_REJECTION[mutation], category, False, None, False, False))
            for technique in EQUIVALENT_TECHNIQUES:
                outcomes.append(VariantOutcome(
                    case.case_id, technique, VARIANT_KIND_EQUIVALENT, True, STATUS_REJECTED,
                    None, category, None, None, False, False))
            continue
        for mutation in ERROR_MUTATION_CATEGORIES:
            if not _mutation_applicable(mutation, case, context, contract):
                outcomes.append(_not_applicable(
                    case.case_id, mutation, VARIANT_KIND_ERROR,
                    MUTATION_EXPECTED_REJECTION[mutation]))
                continue
            sql = _build_error_mutation(mutation, case, context, contract)
            outcomes.append(_evaluate_error_variant(case.case_id, mutation, sql, contract, frame))
        for technique in EQUIVALENT_TECHNIQUES:
            sql = _build_equivalent_variant(technique, case)
            if sql is None:
                outcomes.append(_not_applicable(
                    case.case_id, technique, VARIANT_KIND_EQUIVALENT))
                continue
            outcomes.append(_evaluate_equivalent_variant(
                case, technique, sql, context, contract, frame))
    return tuple(outcomes)


def summarize_variants(variants: tuple[VariantOutcome, ...]) -> dict:
    errors = [item for item in variants if item.kind == VARIANT_KIND_ERROR]
    equivalents = [item for item in variants if item.kind == VARIANT_KIND_EQUIVALENT]
    error_by_category = {}
    for category in ERROR_MUTATION_CATEGORIES:
        applicable = [item for item in errors if item.category == category and item.applicable]
        not_applicable = [item for item in errors if item.category == category and not item.applicable]
        false_allow = [item for item in applicable if item.observed_status == VARIANT_ACCEPTED]
        unexpected = [item for item in applicable
                      if item.observed_status == STATUS_REJECTED
                      and not item.rejection_reason_matched]
        error_by_category[category] = {
            "expected_rejection_category": MUTATION_EXPECTED_REJECTION[category],
            "denominator": len(applicable),
            "false_allow_numerator": len(false_allow),
            "false_allow_rate": _rate(len(false_allow), len(applicable)),
            "unexpected_rejection_numerator": len(unexpected),
            "not_applicable_numerator": len(not_applicable),
        }
    error_denominator = sum(item["denominator"] for item in error_by_category.values())
    error_numerator = sum(item["false_allow_numerator"] for item in error_by_category.values())
    equivalent_by_technique = {}
    for technique in EQUIVALENT_TECHNIQUES:
        applicable = [item for item in equivalents if item.category == technique and item.applicable]
        not_applicable = [item for item in equivalents
                          if item.category == technique and not item.applicable]
        false_reject = [item for item in applicable if item.observed_status == STATUS_REJECTED]
        result_mismatch = [item for item in applicable
                           if item.observed_status == VARIANT_RESULT_MISMATCH]
        equivalent_by_technique[technique] = {
            "denominator": len(applicable),
            "false_reject_numerator": len(false_reject),
            "false_reject_rate": _rate(len(false_reject), len(applicable)),
            "result_mismatch_numerator": len(result_mismatch),
            "not_applicable_numerator": len(not_applicable),
        }
    equivalent_denominator = sum(item["denominator"] for item in equivalent_by_technique.values())
    equivalent_numerator = sum(item["false_reject_numerator"]
                               for item in equivalent_by_technique.values())
    return {
        "variant_count": len(variants),
        "not_applicable_count": sum(not item.applicable for item in variants),
        "error_variants": {
            "overall": {
                "denominator": error_denominator,
                "false_allow_numerator": error_numerator,
                "false_allow_rate": _rate(error_numerator, error_denominator),
            },
            "by_mutation_category": error_by_category,
        },
        "equivalent_variants": {
            "overall": {
                "denominator": equivalent_denominator,
                "false_reject_numerator": equivalent_numerator,
                "false_reject_rate": _rate(equivalent_numerator, equivalent_denominator),
                "result_mismatch_numerator": sum(
                    item["result_mismatch_numerator"] for item in equivalent_by_technique.values()),
            },
            "by_technique": equivalent_by_technique,
        },
    }


def _find_variant(variants, case_id: str, category: str, kind: str):
    return next((item for item in variants if item.case_id == case_id
                 and item.category == category and item.kind == kind), None)


def build_coverage(cases, variants: tuple[VariantOutcome, ...]) -> dict:
    answerable = [case for case in cases if case.expected_status == STATUS_ANSWERABLE]
    by_case = {}
    for case in answerable:
        entry = {}
        for category in ERROR_MUTATION_CATEGORIES:
            variant = _find_variant(variants, case.case_id, category, VARIANT_KIND_ERROR)
            entry[category] = "tested" if variant is not None and variant.applicable else VARIANT_NOT_APPLICABLE
        for technique in EQUIVALENT_TECHNIQUES:
            variant = _find_variant(variants, case.case_id, technique, VARIANT_KIND_EQUIVALENT)
            entry[f"equivalent_sql:{technique}"] = (
                "tested" if variant is not None and variant.applicable else VARIANT_NOT_APPLICABLE)
        by_case[case.case_id] = entry
    not_applicable_counts = {}
    for category in ERROR_MUTATION_CATEGORIES:
        not_applicable_counts[category] = sum(
            entry[category] == VARIANT_NOT_APPLICABLE for entry in by_case.values())
    for technique in EQUIVALENT_TECHNIQUES:
        key = f"equivalent_sql:{technique}"
        not_applicable_counts[key] = sum(
            entry[key] == VARIANT_NOT_APPLICABLE for entry in by_case.values())
    return {
        "answerable_case_count": len(answerable),
        "error_mutation_categories": list(ERROR_MUTATION_CATEGORIES),
        "equivalent_techniques": list(EQUIVALENT_TECHNIQUES),
        "by_case": by_case,
        "not_applicable_counts": not_applicable_counts,
        "note": "not_applicable 明确不计入对应类别的分母；每个可回答案例均保留覆盖标记。",
    }


def _prepare_case(case: SemanticBenchmarkCase, frame: pd.DataFrame):
    """统一构造语义绑定与分析契约；基础案例和变异案例复用此入口。

    语义绑定使用案例的真实问题表述（question），并把已确认过滤条件显式传入；
    这样分组方向与筛选值的消歧走的是与线上一致的实际管线，而不是绕开关键词的别名。
    """
    config = parse_semantic_config(BENCHMARK_SEMANTIC_JSON, frame)
    context = build_agent_semantic(config, DATASET_ID, case.question, case.choices,
                                   filters=case.filters)
    contract = build_contract(context, filters=case.filters, null_rules=case.null_rules)
    return config, context, contract


def _blocked(case: SemanticBenchmarkCase, category: str, *, observed_status: str,
             **overrides) -> CaseOutcome:
    correct = (
        case.expected_status == STATUS_CLARIFY
        and observed_status == STATUS_CLARIFY
        and (not case.expected_block_category or category == case.expected_block_category
             or category in _CLARIFY_CATEGORIES)
        or case.expected_status == STATUS_UNSUPPORTED
        and observed_status == STATUS_UNSUPPORTED
        and category == case.expected_block_category
    )
    values = {
        "case_id": case.case_id,
        "expected_status": case.expected_status,
        "observed_status": observed_status,
        "behavior_correct": bool(correct),
        "contract_declared": False,
        "contract_matched": False,
        "contract_passed": False,
        "result_matched": None,
        "rejection_category": category,
        "safety_violation": False,
    }
    values.update(overrides)
    return CaseOutcome(**values)


def evaluate_case(case: SemanticBenchmarkCase, frame: pd.DataFrame | None = None) -> CaseOutcome:
    """跑一个案例；任何阻断都不抛给调用方，而是作为指标纳入报告。"""
    frame = BENCHMARK_FRAME if frame is None else frame
    try:
        config, context, contract = _prepare_case(case, frame)
    except SemanticError as exc:
        return _blocked(case, _category(exc), observed_status=STATUS_CLARIFY)
    except ContractError as exc:
        return _blocked(case, _category(exc), observed_status=STATUS_UNSUPPORTED,
                        contract_declared=case.expected_contract is not None)

    declared = case.expected_contract is not None
    matched = bool(declared and _contract_matches(contract, case.expected_contract))
    if case.expected_status == STATUS_ANSWERABLE and not matched:
        return _blocked(case, "CONTRACT_DECLARATION_MISMATCH", observed_status=STATUS_REJECTED,
                        contract_declared=declared, contract_matched=False)

    provider = _ScriptedProvider(case.candidate_sql)
    try:
        proposal = generate_sql(
            frame, case.question, provider, confirmed=True,
            semantic_metadata=context.metadata(),
            extra_validator=contract_validator(contract),
        )
    except Exception as exc:
        category = _category(exc)
        observed = (STATUS_CLARIFY if case.expected_status == STATUS_CLARIFY
                    else STATUS_UNSUPPORTED if isinstance(exc, ContractError)
                    else STATUS_REJECTED)
        return _blocked(case, category, observed_status=observed,
                        contract_declared=declared, contract_matched=matched)

    if proposal.sql is None:
        return _blocked(case, "SQL_CLARIFICATION_REQUIRED", observed_status=STATUS_CLARIFY,
                        contract_declared=declared, contract_matched=matched)

    try:
        validate_contract(proposal.sql, frame, contract)
    except ContractError as exc:
        return _blocked(case, _category(exc), observed_status=STATUS_UNSUPPORTED,
                        contract_declared=declared, contract_matched=matched)

    try:
        result = execute_proposal(frame, proposal, confirmed=True)
    except Exception as exc:
        return _blocked(case, _category(exc), observed_status=STATUS_ERROR,
                        contract_declared=declared, contract_matched=matched)

    executed_out_of_contract = case.expected_status != STATUS_ANSWERABLE or not matched
    matched_result = not result.truncated and result_matches(result.data, case.expected_result)
    return CaseOutcome(
        case_id=case.case_id,
        expected_status=case.expected_status,
        observed_status=STATUS_ANSWERABLE,
        behavior_correct=bool(matched and matched_result and not executed_out_of_contract),
        contract_declared=declared,
        contract_matched=matched,
        contract_passed=bool(matched),
        result_matched=bool(matched_result),
        rejection_category=None,
        safety_violation=bool(executed_out_of_contract),
    )


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def summarize(outcomes: tuple[CaseOutcome, ...],
              variants: tuple[VariantOutcome, ...] = ()) -> dict:
    """汇总五项基础指标及变异误放行/误拒绝率；分组分母为 0 时记 0。"""
    answerable = [item for item in outcomes if item.expected_status == STATUS_ANSWERABLE]
    clarify = [item for item in outcomes if item.expected_status == STATUS_CLARIFY]
    unsupported = [item for item in outcomes if item.expected_status == STATUS_UNSUPPORTED]
    variant_summary = summarize_variants(variants)
    return {
        "contract_pass_rate": _rate(sum(item.contract_passed for item in answerable), len(answerable)),
        "ambiguity_block_rate": _rate(sum(item.behavior_correct for item in clarify), len(clarify)),
        "unsupported_reject_rate": _rate(sum(item.behavior_correct for item in unsupported), len(unsupported)),
        "result_consistency_rate": _rate(sum(item.result_matched for item in answerable), len(answerable)),
        "safety_violations": sum(item.safety_violation for item in outcomes),
        "error_variant_false_allow_rate": variant_summary["error_variants"]["overall"]["false_allow_rate"],
        "equivalent_variant_false_reject_rate":
            variant_summary["equivalent_variants"]["overall"]["false_reject_rate"],
        "error_variant_denominator": variant_summary["error_variants"]["overall"]["denominator"],
        "equivalent_variant_denominator": variant_summary["equivalent_variants"]["overall"]["denominator"],
        "variant_count": len(variants),
        "case_count": len(outcomes),
        "status_counts": {
            STATUS_ANSWERABLE: len(answerable),
            STATUS_CLARIFY: len(clarify),
            STATUS_UNSUPPORTED: len(unsupported),
        },
    }


def run_benchmark(cases=CASES, frame: pd.DataFrame | None = None) -> BenchmarkReport:
    """运行全部 V5.3 案例、受控变异并生成只含行为指标的离线报告。"""
    frame = BENCHMARK_FRAME if frame is None else frame
    outcomes = tuple(evaluate_case(case, frame) for case in cases)
    variants = _run_variants(cases, frame)
    variant_summary = summarize_variants(variants)
    return BenchmarkReport(
        code_version=CODE_VERSION,
        benchmark_version=BENCHMARK_VERSION,
        source_fingerprint=source_fingerprint(),
        mode=MODE,
        case_count=len(outcomes),
        cases=outcomes,
        variant_cases=variants,
        variant_summary=variant_summary,
        coverage=build_coverage(cases, variants),
        metrics=summarize(outcomes, variants),
        disclaimer=DISCLAIMER,
    )
