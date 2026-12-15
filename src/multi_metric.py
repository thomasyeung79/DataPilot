"""V5.6 多指标语义分析：显式指标集合、共享口径与受控 SQL 草案。

本模块是纯服务层：不创建 Provider、不读取 .env、不连接 Streamlit、不访问数据行、
不扩大既有 SQL AST 白名单。首版只支持单数据集、共享分组与共享过滤条件；比率指标
仍复用 V5 已有的 SUM(分子)/SUM(分母) 子查询模板与分母非零保护。

指标集合是显式选择，不由问题文本推断；每次修改选择都会产生新的绑定指纹，使旧计划、
旧 SQL 审批和旧分析契约失效。单指标路径（metric_names=None）完全沿用 V5.5 行为。
"""

from dataclasses import dataclass
import hashlib

from src.ai_analysis import encode_json
from src.sql_analysis import quote_identifier

# 与 analysis_contract.NULL_RULE_RATIO_DENOMINATOR_ZERO 保持一致；由离线测试核对。
ZERO_RULE_RATIO_DENOMINATOR_ZERO = "ratio_denominator_zero_null"
MAX_METRICS = 8

METRIC_SELECTION_EMPTY = "METRIC_SELECTION_EMPTY"
METRIC_SELECTION_FORMAT = "METRIC_SELECTION_FORMAT"
METRIC_SELECTION_DUPLICATE = "METRIC_SELECTION_DUPLICATE"
METRIC_SELECTION_UNDEFINED = "METRIC_SELECTION_UNDEFINED"
METRIC_SELECTION_TOO_MANY = "METRIC_SELECTION_TOO_MANY"
METRIC_AGGREGATION_INVALID = "METRIC_AGGREGATION_INVALID"
METRIC_GROUP_REQUIRED = "METRIC_GROUP_REQUIRED"
METRIC_ZERO_RULE_REQUIRED = "METRIC_ZERO_RULE_REQUIRED"
METRIC_SELECTION_CONFLICT = "METRIC_SELECTION_CONFLICT"


def _semantic_error(message, category):
    # 延迟导入避免与 semantic_v5 形成顶层循环依赖。
    from src.semantic_v5 import SemanticError
    return SemanticError(message, category=category)


@dataclass(frozen=True)
class MetricDefinition:
    """单个已定义指标的不可变快照：聚合方式、单位与来源字段全部保留。"""

    name: str
    business_name: str
    meaning: str
    aggregation: str
    unit: str
    source_fields: tuple[str, ...]
    signatures: tuple[tuple[str, tuple[str, ...], bool], ...]
    is_ratio: bool
    denominator_field: str | None

    @property
    def field(self):
        return self.source_fields[0] if not self.is_ratio else None

    @property
    def aggregation_sql(self):
        return self.signatures[0][0]

    def describe(self) -> tuple[str, ...]:
        lines = (
            f"指标：{self.name}（{self.business_name}）；含义：{self.meaning}",
            f"聚合口径：{self.aggregation}；单位：{self.unit}",
            f"来源字段：{'、'.join(self.source_fields)}",
        )
        if self.is_ratio:
            return lines + ("零值规则：分母为 0 的组返回 NULL",)
        return lines


@dataclass(frozen=True)
class MetricSelection:
    """一次显式选择的有序指标集合；顺序变化同样改变指纹。"""

    definitions: tuple[MetricDefinition, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.definitions)

    def fingerprint(self) -> str:
        payload = [
            [item.name, item.aggregation, item.unit, list(item.source_fields),
             [list(signature[:2]) + [signature[2]] for signature in item.signatures],
             item.is_ratio, item.denominator_field]
            for item in self.definitions
        ]
        return hashlib.sha256(encode_json(payload).encode("utf-8")).hexdigest()

    def signatures(self) -> tuple[tuple[str, tuple[str, ...], bool], ...]:
        """契约核对用的聚合签名并集；保留重复以逐项核对。"""
        return tuple(signature for item in self.definitions for signature in item.signatures)

    def source_fields(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            field for item in self.definitions for field in item.source_fields))

    def denominators(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            item.denominator_field for item in self.definitions if item.is_ratio))

    def describe(self) -> tuple[str, ...]:
        lines = [f"本次指标集合（{len(self.definitions)} 项，共享分组与过滤）："
                 f"{'、'.join(self.names)}"]
        for index, item in enumerate(self.definitions, 1):
            lines.append(f"[{index}] " + "；".join(item.describe()))
        return tuple(lines)

    def checks(self) -> tuple[str, ...]:
        """逐指标校验结果；供结果证据展示，不含数据值或 SQL 文本。"""
        lines = []
        for item in self.definitions:
            rule = "；分母零值规则已核对" if item.is_ratio else ""
            lines.append(
                f"{item.name}：投影别名、{item.aggregation_sql} 聚合签名、单位 {item.unit}、"
                f"来源字段 {'、'.join(item.source_fields)} 已逐项核对{rule}")
        return tuple(lines)


def resolve_metric_selection(config, metric_names) -> MetricSelection:
    """严格解析显式指标集合；缺失、重复、聚合错误一律阻断，不静默修补。"""
    from src.semantic_v5 import ALLOWED_AGGREGATIONS

    if isinstance(metric_names, (str, bytes, dict)) or not isinstance(metric_names, (tuple, list)):
        raise _semantic_error("指标选择格式无效，请显式提供指标名称列表。",
                              METRIC_SELECTION_FORMAT)
    names = tuple(metric_names)
    if not names:
        raise _semantic_error("请至少选择一个已定义指标。", METRIC_SELECTION_EMPTY)
    if len(names) > MAX_METRICS:
        raise _semantic_error(f"首版最多同时分析 {MAX_METRICS} 个指标。",
                              METRIC_SELECTION_TOO_MANY)
    if any(not isinstance(name, str) or not name for name in names):
        raise _semantic_error("指标名称必须是非空文本。", METRIC_SELECTION_FORMAT)
    metrics = config.data["metrics"]
    for name in names:
        if name not in metrics:
            raise _semantic_error(f"指标“{name}”未在语义配置中定义，不能参与联合分析。",
                                  METRIC_SELECTION_UNDEFINED)
    if len(set(names)) != len(names):
        raise _semantic_error("指标集合包含重复指标，请去掉重复选择。",
                              METRIC_SELECTION_DUPLICATE)

    definitions = []
    for name in names:
        entry = metrics[name]
        is_ratio = "numerator_field" in entry
        if is_ratio:
            if entry["aggregation"] != "SUM":
                raise _semantic_error(f"比率指标“{name}”的聚合方式无效。",
                                      METRIC_AGGREGATION_INVALID)
            numerator, denominator = entry["numerator_field"], entry["denominator_field"]
            signatures = (("SUM", (numerator,), False), ("SUM", (denominator,), False))
            source = (numerator, denominator)
            aggregation = (f"SUM({quote_identifier(numerator)}) / "
                           f"SUM({quote_identifier(denominator)})（分母为0的组返回 NULL）")
        else:
            if entry["aggregation"] not in ALLOWED_AGGREGATIONS:
                raise _semantic_error(f"指标“{name}”的聚合方式无效。",
                                      METRIC_AGGREGATION_INVALID)
            field = entry["field"]
            signatures = ((entry["aggregation"], (field,), False),)
            source = (field,)
            aggregation = f"{entry['aggregation']}({quote_identifier(field)})"
        definitions.append(MetricDefinition(
            name=name, business_name=entry["business_name"], meaning=entry["meaning"],
            aggregation=aggregation, unit=entry["unit"] or "未声明",
            source_fields=source, signatures=signatures, is_ratio=is_ratio,
            denominator_field=denominator if is_ratio else None))
    return MetricSelection(tuple(definitions))


def shared_groups(config, spec) -> tuple[str, ...]:
    """多指标首版共享同一分组维度与时间粒度。"""
    groups = []
    if spec["dimension"]:
        groups.append(spec["dimension"])
    time_field = config.data["time_buckets"].get(spec["time_bucket"])
    if time_field:
        groups.append(time_field)
    return tuple(dict.fromkeys(groups))


def _require_zero_rules(selection, zero_rules):
    if not selection.denominators():
        return
    rules = tuple(zero_rules or ())
    if ZERO_RULE_RATIO_DENOMINATOR_ZERO not in rules:
        raise _semantic_error("所选指标包含比率指标，请先确认分母为 0 返回 NULL 的零值规则。",
                              METRIC_ZERO_RULE_REQUIRED)


def build_multi_metric_sql(config, spec, selection: MetricSelection, *,
                           filter_field=None, filter_value=None, zero_rules=()) -> str:
    """生成共享分组/过滤的多指标 SELECT；仍须经过既有 AST 白名单与契约校验。"""
    from src.semantic_v5 import _literal

    _require_zero_rules(selection, zero_rules)
    groups = shared_groups(config, spec)
    ratios = tuple(item for item in selection.definitions if item.is_ratio)
    simple = tuple(item for item in selection.definitions if not item.is_ratio)
    if ratios and not groups:
        raise _semantic_error("比率指标必须先选择分组维度，不能生成无条件 SQL。",
                              METRIC_GROUP_REQUIRED)
    where = (f" WHERE {quote_identifier(filter_field)} = {_literal(filter_value)}"
             if filter_field else "")
    keys = ", ".join(quote_identifier(field) for field in groups)

    if not ratios:
        projection = [quote_identifier(field) for field in groups]
        for item in simple:
            projection.append(
                f"{item.aggregation_sql}({quote_identifier(item.field)}) AS "
                f"{quote_identifier(item.name)}")
        sql = "SELECT " + ", ".join(projection) + " FROM uploaded_data" + where
        if groups:
            sql += " GROUP BY " + keys
        return sql

    # 比率指标复用 V5 的安全模板：基础子查询带分子与简单指标，每个比率一个分母
    # 子查询，HAVING SUM(分母) <> 0 是已声明的零值规则，不是用户过滤条件。
    base_items = [quote_identifier(field) for field in groups]
    for item in simple:
        base_items.append(
            f"{item.aggregation_sql}({quote_identifier(item.field)}) AS "
            f"{quote_identifier(item.name)}")
    for index, item in enumerate(ratios):
        base_items.append(
            f'SUM({quote_identifier(item.source_fields[0])}) AS '
            f'{quote_identifier("num_total_" + str(index))}')
    base = ("SELECT " + ", ".join(base_items) + " FROM uploaded_data" + where
            + " GROUP BY " + keys)

    outer = [f"t.{quote_identifier(field)}" for field in groups]
    for item in simple:
        outer.append(f"t.{quote_identifier(item.name)} AS {quote_identifier(item.name)}")
    joins = []
    for index, item in enumerate(ratios):
        denominator = item.denominator_field
        num_alias, den_alias = f"num_total_{index}", f"den_total_{index}"
        alias = f"d{index}"
        sub = (f"SELECT {keys}, SUM({quote_identifier(denominator)}) AS "
               f"{quote_identifier(den_alias)} FROM uploaded_data" + where
               + " GROUP BY " + keys
               + f" HAVING SUM({quote_identifier(denominator)}) <> 0")
        conditions = " AND ".join(
            f"(t.{quote_identifier(field)} = {alias}.{quote_identifier(field)} OR "
            f"(t.{quote_identifier(field)} IS NULL AND {alias}.{quote_identifier(field)} IS NULL))"
            for field in groups)
        outer.append(f"t.{quote_identifier(num_alias)} / {alias}.{quote_identifier(den_alias)} "
                     f"AS {quote_identifier(item.name)}")
        joins.append(f" LEFT JOIN ({sub}) AS {alias} ON " + conditions)
    return "SELECT " + ", ".join(outer) + f" FROM ({base}) AS t" + "".join(joins)
