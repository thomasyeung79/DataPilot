"""Agent 语义接入：只向模型提供已确认的字段语义，并用现有 AST 管线校验 SQL。

本模块是纯服务层：不创建 Provider、不读取 .env、不连接 Streamlit、不访问数据行。
语义配置、选择和绑定值均由调用方显式传入；AgentRunner 不隐式读取任何全局状态。
"""

from dataclasses import dataclass
import hashlib
import json

from sqlglot import exp, parse_one

from src.ai_analysis import (AIAnalysisError, SEMANTIC_PROMPT_SUFFIX,
                             encode_json, validate_proposal_sql)
from src.multi_metric import MetricSelection, resolve_metric_selection
from src.semantic_v5 import (Ambiguity, SemanticConfig, SemanticError,
                             confirmed_filter_fields, detect_ambiguities, resolve_spec,
                             _choices_payload)

MAX_METADATA_BYTES = 8 * 1024


@dataclass(frozen=True)
class AgentSemanticContext:
    """已确认的语义绑定快照；metadata_json 在构造时固定，之后不再随配置对象变化。"""

    config: SemanticConfig
    dataset_id: str
    goal: str
    choices: dict
    spec: dict
    binding: str
    metadata_json: str
    # 只保存已确认的筛选字段名，不含筛选值；用于消歧并纳入绑定指纹。
    filter_fields: frozenset[str] = frozenset()
    # V5.6 显式多指标集合；单指标为 None，行为与 V5.5 一致。
    selection: MetricSelection | None = None

    def metadata(self) -> dict:
        return json.loads(self.metadata_json)

    def describe(self) -> tuple[str, ...]:
        if self.selection is not None:
            lines = list(self.selection.describe())
            lines.append(f"分组维度：{self.spec['dimension'] or '未指定（全表聚合）'}")
            lines.append(f"时间粒度：{self.spec['time_bucket'] or '未使用'}")
            return tuple(lines)
        metric = self.spec["metric"]
        lines = [
            f"任务指标：{self.spec['metric_name']}（{metric['business_name']}）",
            f"指标含义：{metric['meaning']}",
            f"聚合口径：{self.spec['aggregation']}",
            f"单位：{self.spec['unit']}",
            f"分组维度：{self.spec['dimension'] or '未指定（全表聚合）'}",
            f"时间粒度：{self.spec['time_bucket'] or '未使用'}",
        ]
        return tuple(lines)


def _metadata_payload(config: SemanticConfig, spec: dict, selection=None) -> dict:
    """仅包含已确认的字段语义元数据，不含行数、样本、数据行或原始文件信息。"""
    fields = [
        {"name": name, "business_name": field["business_name"], "role": field["role"],
         "unit": field["unit"], "default_aggregation": field["default_aggregation"],
         "meaning": field["meaning"]}
        for name, field in config.data["fields"].items()
    ]
    metrics = []
    for name, metric in config.data["metrics"].items():
        entry = {"name": name, "business_name": metric["business_name"],
                 "aggregation": metric["aggregation"], "unit": metric["unit"],
                 "meaning": metric["meaning"]}
        if "field" in metric:
            entry["field"] = metric["field"]
        else:
            entry["numerator_field"] = metric["numerator_field"]
            entry["denominator_field"] = metric["denominator_field"]
        metrics.append(entry)
    payload = {
        "fields": fields,
        "metrics": metrics,
        "time_buckets": [{"label": label, "field": field}
                         for label, field in config.data["time_buckets"].items()],
        "confirmed": {
            "metric": spec["metric_name"],
            "aggregation": spec["aggregation"],
            "unit": spec["unit"],
            "dimension": spec["dimension"],
            "time_bucket": spec["time_bucket"],
        },
    }
    if selection is not None:
        # 多指标时逐项外发已确认指标定义；仍不含数据行、样本或文件信息。
        payload["confirmed"]["metrics"] = [
            {"name": item.name, "business_name": item.business_name,
             "aggregation": item.aggregation_sql, "unit": item.unit,
             "meaning": item.meaning, "source_fields": list(item.source_fields),
             "is_ratio": item.is_ratio}
            for item in selection.definitions
        ]
    return payload


def build_agent_semantic(config: SemanticConfig, dataset_id: str, goal: str, choices=None,
                         *, filters=None, metric_names=None) -> AgentSemanticContext:
    """在模型请求前解析目标歧义；未确认的口径不允许建立 Agent 语义绑定。

    filters 只能是用户明确选择或已确认的过滤条件；这里只提取字段名用于分组/筛选
    消歧，不读取值、不从数据行推断、不自动选择筛选值。metric_names 为 V5.6 显式
    多指标集合；修改集合必然改变 binding，使旧任务与旧审批失效。
    """
    if not isinstance(dataset_id, str) or not dataset_id:
        raise SemanticError("必须提供当前数据集标识。", category="DATASET_REQUIRED")
    fields = confirmed_filter_fields(filters)
    selection = resolve_metric_selection(config, metric_names) if metric_names is not None else None
    spec = resolve_spec(config, goal, choices or {}, filter_fields=fields,
                        metric_names=selection.names if selection is not None else None)
    metadata_json = json.dumps(_metadata_payload(config, spec, selection), ensure_ascii=False,
                               sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(metadata_json.encode("utf-8")) > MAX_METADATA_BYTES:
        raise SemanticError("字段语义元数据超过 8 KB，请精简语义定义。", category="SEMANTIC_TOO_LARGE")
    payload = [
        dataset_id, config.json_text, config.revision_token, goal.strip(), _choices_payload(spec["choices"]),
        spec["metric_name"], spec["dimension"], spec["time_bucket"], sorted(fields),
    ]
    if selection is not None:
        payload.append(selection.fingerprint())
    binding = hashlib.sha256(encode_json(payload).encode("utf-8")).hexdigest()
    return AgentSemanticContext(config, dataset_id, goal.strip(), dict(spec["choices"]),
                                spec, binding, metadata_json, fields, selection)


def with_choices(context: AgentSemanticContext, choices) -> AgentSemanticContext:
    """合并新选择后重建绑定；任何口径变化都会产生新的 binding。"""
    merged = dict(context.choices)
    merged.update(choices or {})
    return build_agent_semantic(context.config, context.dataset_id, context.goal, merged,
                                filters=context.filter_fields,
                                metric_names=context.selection.names if context.selection else None)


def step_ambiguities(context: AgentSemanticContext, question: str) -> tuple[Ambiguity, ...]:
    """返回当前步骤中尚未被已确认选择覆盖的歧义；不修改绑定。"""
    # 步骤问题由目标、标题和问题拼接而成，含内部换行；检测前归一化为空格。
    normalized = " ".join(str(question).split())
    try:
        found = detect_ambiguities(context.config, normalized,
                                   filter_fields=context.filter_fields,
                                   metric_names=context.selection.names if context.selection else None)
    except SemanticError as exc:
        # 模型步骤引用了配置中没有的业务词：同样阻断，不让模型继续请求。
        return (Ambiguity("metric", str(exc), (), "metric"),)
    return tuple(item for item in found if context.choices.get(item.id) not in item.options)


def task_ambiguities(context: AgentSemanticContext, steps) -> tuple[Ambiguity, ...]:
    """汇总全部已批准步骤的未解决歧义；顺序稳定，供页面逐项展示。"""
    result, seen = [], set()
    for step in steps:
        for item in step_ambiguities(context, step.question):
            if (item.id, item.prompt) not in seen:
                seen.add((item.id, item.prompt))
                result.append(item)
    return tuple(result)


def _required_aggregations(context: AgentSemanticContext) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if context.selection is not None:
        return tuple((signature[0], signature[1]) for signature in context.selection.signatures())
    metric = context.spec["metric"]
    if "field" in metric:
        return ((metric["aggregation"], (metric["field"],)),)
    return (("SUM", (metric["numerator_field"],)), ("SUM", (metric["denominator_field"],)))


def validate_sql_against_semantics(sql: str, frame, context: AgentSemanticContext) -> str:
    """在既有 AST 白名单/字段检查之后，再用 AST 核对已确认字段与聚合口径。"""
    canonical = validate_proposal_sql(sql, frame)
    try:
        tree = parse_one(canonical, read="duckdb")
    except Exception:
        raise AIAnalysisError("SQL 无法按已确认口径解析，未执行。", category="SQL_SEMANTIC_MISMATCH") from None
    defined = set(context.config.data["fields"])
    aliases = {item.alias_or_name for item in tree.find_all(exp.Alias) if item.alias_or_name}
    for column in tree.find_all(exp.Column):
        if column.name not in defined and column.name not in aliases:
            raise AIAnalysisError("SQL 引用了未在已确认语义定义中的字段，未执行。",
                                  category="SQL_SEMANTIC_FIELD")
    found = []
    for node in tree.find_all(exp.AggFunc):
        found.append((node.sql_name().upper(), tuple(column.name for column in node.find_all(exp.Column))))
    required = _required_aggregations(context)
    for name, fields in required:
        if not any(agg == name and (set(columns) == set(fields) or (agg == "COUNT" and not columns))
                   for agg, columns in found):
            raise AIAnalysisError("SQL 的聚合字段或方式与已确认指标口径不一致，未执行。",
                                  category="SQL_SEMANTIC_MISMATCH")
    extra = {agg for agg, _ in found} - {name for name, _ in required}
    if extra:
        raise AIAnalysisError("SQL 使用了已确认口径之外的聚合方式，未执行。",
                              category="SQL_SEMANTIC_MISMATCH")
    return canonical


def semantic_step_evidence(sql: str, context: AgentSemanticContext) -> dict:
    """从 SQL 解析树提取展示用字段与过滤条件；事实仍以本地实际结果为准。"""
    tree = parse_one(sql, read="duckdb")
    defined = set(context.config.data["fields"])
    fields = tuple(dict.fromkeys(column.name for column in tree.find_all(exp.Column)
                                 if column.name in defined))
    filters = tuple(dict.fromkeys(node.sql(dialect="duckdb") for node in tree.find_all(exp.Where)))
    return {"fields": fields, "filters": filters,
            "aggregation": context.spec["aggregation"], "unit": context.spec["unit"],
            "metric": context.spec["metric_name"],
            "metrics": context.selection.describe() if context.selection is not None else (),
            "metric_checks": context.selection.checks() if context.selection is not None else ()}


def semantic_validator(context: AgentSemanticContext):
    """返回可注入 generate_sql 的校验回调，避免服务层相互直接依赖。"""
    def validate(sql, frame):
        return validate_sql_against_semantics(sql, frame, context)
    return validate
