"""V5 Alpha 业务语义工作台：本地口径定义、歧义阻断、受控 SQL 与结果依据。

本模块不连接模型、不读取文件、不修改配置；只处理当前 DataFrame 和调用方传入的
语义 JSON。SQL 仍复用既有 AST 白名单、静态字段校验及隔离进程执行器。
"""

from dataclasses import dataclass
import hashlib
import json
import re
import uuid

from sqlglot import exp

from src.ai_analysis import encode_json, validate_proposal_sql
from src.agent_report import local_summary
from src.multi_metric import (METRIC_SELECTION_CONFLICT, build_multi_metric_sql,
                              resolve_metric_selection, shared_groups)
from src.sql_analysis import QueryResult, quote_identifier, run_query


SEMANTIC_VERSION = 1
MAX_CONFIG_BYTES = 64 * 1024
MAX_QUESTION_CHARS = 2000
MAX_FILTER_CHARS = 200
ALLOWED_ROLES = frozenset({"metric", "dimension", "date", "identifier"})
ALLOWED_AGGREGATIONS = frozenset({"SUM", "COUNT", "AVG", "MIN", "MAX"})
_TOP_KEYS = frozenset({"version", "fields", "metrics", "time_buckets"})
_FIELD_KEYS = frozenset({"business_name", "meaning", "role", "unit", "default_aggregation"})
_SIMPLE_METRIC_KEYS = frozenset({"business_name", "field", "aggregation", "unit", "meaning"})
_RATIO_METRIC_KEYS = frozenset({"business_name", "numerator_field", "denominator_field",
                                "aggregation", "unit", "meaning"})
_AVG_WORDS = ("平均", "均值", "avg", "average")
_TOTAL_WORDS = ("合计", "总计", "总和", "总额", "sum", "total")
_WEIGHTED_WORDS = ("加权", "weighted")
_TIME_WORDS = ("按月", "每月", "月度", "月份", "按年", "每年", "年度", "按季度", "季度", "每天", "日期", "时间")
_CHOICE_PREFIX = {"metric": "metric:", "time": "time:", "dimension": "dimension:"}
# 明确分组方向：只有这些方向词与已定义维度业务名组合，才表示"按该维度分组"。
_GROUP_PREFIXES = ("分别按", "按每个", "各个", "每个", "各", "按", "分", "逐")
_GROUP_SUFFIXES = ("统计", "分组", "汇总", "分布", "对比", "明细", "分别")
# 用户明确选择"不分组、单一总收入"时的口径值；不会由系统自动补上。
NO_DIMENSION_SUFFIX = "none"
NO_DIMENSION_CHOICE = _CHOICE_PREFIX["dimension"] + NO_DIMENSION_SUFFIX


class SemanticError(ValueError):
    """可直接展示给用户的口径或授权错误，不包含底层异常正文。"""

    def __init__(self, message, *, category="SEMANTIC_INVALID"):
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class SemanticConfig:
    data: dict
    json_text: str
    fingerprint: str
    # V5.5 配置库修订绑定令牌；手工载入为空。仅用于失效链，不参与内容指纹。
    revision_token: str = ""

    def metric_names(self):
        return tuple(sorted(self.data["metrics"]))


@dataclass(frozen=True)
class Ambiguity:
    id: str
    prompt: str
    options: tuple[str, ...]
    kind: str


@dataclass(frozen=True)
class ControlledPlan:
    plan_id: str
    dataset_id: str
    binding: str
    question: str
    config_fingerprint: str
    sql: str
    metric_name: str
    aggregation: str
    unit: str
    dimension: str | None
    time_bucket: str | None
    time_field: str | None
    filter_field: str | None
    filter_value: str | None
    fields: tuple[str, ...]
    choices: dict
    revision_token: str = ""
    # V5.6 多指标：显式指标集合与各指标定义/逐项校验结果；单指标保持为空。
    metric_names: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()
    metric_checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceReport:
    step: int
    sql: str
    metric: str
    aggregation: str
    unit: str
    dimensions: tuple[str, ...]
    time_bucket: str | None
    filter_text: str
    fields: tuple[str, ...]
    returned_rows: int
    displayed_rows: int
    truncated: bool
    partial: bool
    coverage: str
    facts: tuple[str, ...]
    notes: tuple[str, ...]
    metrics: tuple[str, ...] = ()
    metric_checks: tuple[str, ...] = ()


EXAMPLE_SEMANTIC_JSON = '''{
  "version": 1,
  "fields": {
    "location": {"business_name": "地点", "meaning": "销售地点", "role": "dimension", "unit": "", "default_aggregation": "NONE"},
    "month": {"business_name": "月份", "meaning": "数据中已有的月份字段", "role": "date", "unit": "", "default_aggregation": "NONE"},
    "income": {"business_name": "收入", "meaning": "每笔订单收入", "role": "metric", "unit": "元", "default_aggregation": "SUM"},
    "hours": {"business_name": "工时", "meaning": "每笔订单工时", "role": "metric", "unit": "小时", "default_aggregation": "SUM"}
  },
  "metrics": {
    "total_income": {"business_name": "总收入", "field": "income", "aggregation": "SUM", "unit": "元", "meaning": "收入合计"},
    "total_hours": {"business_name": "总工时", "field": "hours", "aggregation": "SUM", "unit": "小时", "meaning": "工时合计"},
    "avg_income": {"business_name": "平均收入", "field": "income", "aggregation": "AVG", "unit": "元", "meaning": "逐行收入平均值"},
    "weighted_hourly": {"business_name": "加权时薪", "numerator_field": "income", "denominator_field": "hours", "aggregation": "SUM", "unit": "元/小时", "meaning": "收入合计除以工时合计；分母为0的组返回NULL"}
  },
  "time_buckets": {"按月": "month"}
}
'''


def _require_text(value, label, *, minimum=1, maximum=200, allow_empty=False):
    if not isinstance(value, str):
        raise SemanticError(f"{label}必须是文本。", category="SEMANTIC_FORMAT")
    text = value.strip()
    if any(ord(char) < 32 for char in text):
        raise SemanticError(f"{label}不能包含控制字符。", category="SEMANTIC_FORMAT")
    if allow_empty and not text:
        return ""
    if not minimum <= len(text) <= maximum:
        raise SemanticError(f"{label}长度必须在 {minimum} 至 {maximum} 字符之间。", category="SEMANTIC_FORMAT")
    return text


def _parse_json(text):
    if not isinstance(text, str) or not text.strip():
        raise SemanticError("请先粘贴或导入业务语义 JSON。", category="SEMANTIC_FORMAT")
    try:
        raw_size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise SemanticError("语义 JSON 包含无法编码的字符。", category="SEMANTIC_FORMAT") from None
    if raw_size > MAX_CONFIG_BYTES:
        raise SemanticError("语义 JSON 超过 64 KB，请精简后重试。", category="SEMANTIC_FORMAT")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("重复键")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("非标准 JSON 常量")

    try:
        value = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (ValueError, TypeError):
        raise SemanticError("语义 JSON 无效：需要完整 JSON 对象，且不能含重复键或 NaN。",
                            category="SEMANTIC_FORMAT") from None
    if not isinstance(value, dict):
        raise SemanticError("语义 JSON 顶层必须是对象。", category="SEMANTIC_FORMAT")
    return value


def parse_semantic_config(text, frame) -> SemanticConfig:
    """严格校验语义定义；字段、指标和时间桶只能引用当前数据的真实字段。"""
    raw = _parse_json(text)
    if set(raw) != _TOP_KEYS:
        raise SemanticError("语义 JSON 必须且只能包含 version、fields、metrics、time_buckets。",
                            category="SEMANTIC_FORMAT")
    if type(raw["version"]) is not int or raw["version"] != SEMANTIC_VERSION:
        raise SemanticError(f"语义 JSON 版本必须为 {SEMANTIC_VERSION}。", category="SEMANTIC_VERSION")

    columns = [str(column) for column in frame.columns]
    folded = [column.casefold() for column in columns]
    if len(folded) != len(set(folded)):
        raise SemanticError("当前数据存在仅大小写不同的重名字段，不能定义业务口径。",
                            category="FIELD_MISMATCH")

    raw_fields = raw["fields"]
    if not isinstance(raw_fields, dict) or not 1 <= len(raw_fields) <= 100:
        raise SemanticError("fields 必须是包含 1 至 100 个字段的对象。", category="SEMANTIC_FORMAT")
    fields = {}
    for name, entry in raw_fields.items():
        if name not in columns:
            raise SemanticError(f"字段“{name}”不在当前数据中，请按真实字段名修改配置。",
                                category="FIELD_MISMATCH")
        if not isinstance(entry, dict) or set(entry) != _FIELD_KEYS:
            raise SemanticError(f"字段“{name}”的定义键不完整或包含未知键。", category="SEMANTIC_FORMAT")
        role = entry["role"]
        if role not in ALLOWED_ROLES:
            raise SemanticError(f"字段“{name}”的角色无效。", category="SEMANTIC_FORMAT")
        aggregation = entry["default_aggregation"]
        if role == "metric":
            if aggregation not in ALLOWED_AGGREGATIONS:
                raise SemanticError(f"指标字段“{name}”必须设置有效默认聚合。", category="SEMANTIC_FORMAT")
        elif aggregation != "NONE":
            raise SemanticError(f"非指标字段“{name}”的默认聚合必须是 NONE。", category="SEMANTIC_FORMAT")
        fields[name] = {
            "business_name": _require_text(entry["business_name"], "业务名称", maximum=80),
            "meaning": _require_text(entry["meaning"], "字段含义", maximum=200),
            "role": role,
            "unit": _require_text(entry["unit"], "单位", maximum=32, allow_empty=True),
            "default_aggregation": aggregation,
        }

    raw_metrics = raw["metrics"]
    if not isinstance(raw_metrics, dict) or len(raw_metrics) > 50:
        raise SemanticError("metrics 必须是包含最多 50 个指标的对象。", category="SEMANTIC_FORMAT")
    metrics = {}
    for name, entry in raw_metrics.items():
        _require_text(name, "指标名称", maximum=64)
        if not isinstance(entry, dict):
            raise SemanticError(f"指标“{name}”的定义必须是对象。", category="SEMANTIC_FORMAT")
        if set(entry) == _SIMPLE_METRIC_KEYS:
            field = entry["field"]
            if field not in fields or fields[field]["role"] != "metric":
                raise SemanticError(f"指标“{name}”引用了未定义或非指标字段，请先在 fields 中定义。",
                                    category="FIELD_MISMATCH")
            if entry["aggregation"] not in ALLOWED_AGGREGATIONS:
                raise SemanticError(f"指标“{name}”的聚合方式无效。", category="SEMANTIC_FORMAT")
            metrics[name] = {
                "business_name": _require_text(entry["business_name"], "指标业务名称", maximum=80),
                "field": field, "aggregation": entry["aggregation"],
                "unit": _require_text(entry["unit"], "指标单位", maximum=32, allow_empty=True),
                "meaning": _require_text(entry["meaning"], "指标含义", maximum=200),
            }
        elif set(entry) == _RATIO_METRIC_KEYS:
            numerator, denominator = entry["numerator_field"], entry["denominator_field"]
            for field in (numerator, denominator):
                if field not in fields or fields[field]["role"] != "metric":
                    raise SemanticError(f"比率指标“{name}”引用了未定义或非指标字段。",
                                        category="FIELD_MISMATCH")
            if numerator == denominator:
                raise SemanticError(f"比率指标“{name}”的分子和分母不能是同一字段。",
                                    category="SEMANTIC_FORMAT")
            if entry["aggregation"] != "SUM":
                raise SemanticError(f"比率指标“{name}”首版仅支持 SUM(分子)/SUM(分母)。",
                                    category="SEMANTIC_FORMAT")
            metrics[name] = {
                "business_name": _require_text(entry["business_name"], "指标业务名称", maximum=80),
                "numerator_field": numerator, "denominator_field": denominator,
                "aggregation": "SUM",
                "unit": _require_text(entry["unit"], "指标单位", maximum=32, allow_empty=True),
                "meaning": _require_text(entry["meaning"], "指标含义", maximum=200),
            }
        else:
            raise SemanticError(f"指标“{name}”的定义键不完整或包含未知键。", category="SEMANTIC_FORMAT")

    raw_buckets = raw["time_buckets"]
    if not isinstance(raw_buckets, dict) or len(raw_buckets) > 20:
        raise SemanticError("time_buckets 必须是包含最多 20 个时间粒度的对象。", category="SEMANTIC_FORMAT")
    buckets = {}
    for label, field in raw_buckets.items():
        _require_text(label, "时间粒度名称", maximum=32)
        if field not in fields or fields[field]["role"] != "date":
            raise SemanticError(f"时间粒度“{label}”必须引用已定义的日期角色字段。",
                                category="FIELD_MISMATCH")
        buckets[label] = field

    canonical = {"version": SEMANTIC_VERSION, "fields": fields, "metrics": metrics, "time_buckets": buckets}
    json_text = json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return SemanticConfig(canonical, json_text,
                          hashlib.sha256(json_text.encode("utf-8")).hexdigest())


def _contains(text, words):
    lowered = text.casefold()
    return any(word.casefold() in lowered for word in words)


def _dimension_fields(config: SemanticConfig) -> tuple[str, ...]:
    return tuple(name for name, field in config.data["fields"].items()
                 if field["role"] in {"dimension", "identifier"})


def _dimension_aliases(config: SemanticConfig, name: str) -> tuple[str, ...]:
    """仅使用配置中已确认的业务名与字段名做文本匹配。"""
    return tuple(dict.fromkeys(
        alias for alias in (config.data["fields"][name]["business_name"], name) if alias))


def _mentioned_dimensions(config: SemanticConfig, question: str) -> tuple[str, ...]:
    """只标记"问题提到该维度"，不代表用户要求按它分组。"""
    text = question.casefold()
    return tuple(name for name in _dimension_fields(config)
                 if any(alias.casefold() in text for alias in _dimension_aliases(config, name)))


def _grouping_dimensions(config: SemanticConfig, question: str) -> tuple[str, ...]:
    """只有明确分组方向（各X / 按X / X统计 等）才认定按该维度分组。

    单独的维度业务词（如"区域收入"）或"区域A"这类带具体值的写法都不构成分组方向，
    避免靠单个关键词把筛选字段误当成 GROUP BY 维度。
    """
    text = question.casefold()
    found = []
    for name in _dimension_fields(config):
        for alias in _dimension_aliases(config, name):
            word = alias.casefold()
            if not word:
                continue
            directional = (any((prefix + word) in text for prefix in _GROUP_PREFIXES)
                           or any((word + suffix) in text for suffix in _GROUP_SUFFIXES))
            if directional:
                found.append(name)
                break
    return tuple(dict.fromkeys(found))


def _normalize_filter_fields(filter_fields) -> tuple[str, ...]:
    """只接受已确认的筛选字段名；不接触、不推断任何筛选值或数据行。"""
    if filter_fields is None:
        return ()
    if isinstance(filter_fields, (str, bytes)):
        raise SemanticError("已确认筛选字段格式无效。", category="CHOICE_INVALID")
    try:
        values = tuple(filter_fields)
    except TypeError:
        raise SemanticError("已确认筛选字段格式无效。", category="CHOICE_INVALID") from None
    fields = []
    for value in values:
        if isinstance(value, dict):
            value = value.get("field")
        if not isinstance(value, str) or not value:
            raise SemanticError("已确认筛选字段格式无效。", category="CHOICE_INVALID")
        fields.append(value)
    return tuple(dict.fromkeys(fields))


def confirmed_filter_fields(filters) -> frozenset[str]:
    """从用户明确选择或已确认的过滤条件中只提取字段名。

    过滤值不由本模块生成、不从数据行推断、不自动选择；语义消歧只需要知道
    "某个维度已被明确用于筛选"，不需要也不允许接触值本身。
    """
    return frozenset(_normalize_filter_fields(filters))


def _metric_candidates(config: SemanticConfig, question: str) -> tuple[str, ...]:
    found = []
    for name in config.metric_names():
        entry = config.data["metrics"][name]
        aliases = {name, entry["business_name"]}
        if "field" in entry:
            aliases.add(config.data["fields"][entry["field"]]["business_name"])
        if any(alias and alias.casefold() in question.casefold() for alias in aliases):
            found.append(name)
    return tuple(found)


def _is_ratio(entry):
    return "numerator_field" in entry


def detect_ambiguities(config: SemanticConfig, question: str, *,
                       filter_fields=None, metric_names=None) -> tuple[Ambiguity, ...]:
    """只基于用户定义与已确认筛选字段做本地歧义检查；不推断筛选值或分组方向。

    V5.6：显式 metric_names 覆盖指标与聚合关键词歧义（口径由选择集合定义），
    但分组、时间粒度、已确认过滤字段等共享口径歧义仍需逐一确认。
    """
    _require_text(question, "分析问题", maximum=MAX_QUESTION_CHARS)
    candidates = tuple(metric_names) if metric_names is not None else _metric_candidates(config, question)
    if not candidates:
        raise SemanticError("问题未匹配到任何已定义指标；请先在语义配置中补充指标，或改写问题。",
                            category="METRIC_UNDEFINED")
    result = []
    if metric_names is None and len(candidates) > 1:
        result.append(Ambiguity("metric", "问题中的业务词对应多个已定义指标，请选择本次使用的指标。",
                                tuple("metric:" + name for name in candidates), "metric"))

    if metric_names is None and len(candidates) == 1:
        name = candidates[0]
        entry = config.data["metrics"][name]
        prompt = None
        valid = []
        if _contains(question, _WEIGHTED_WORDS):
            prompt = "问题提到加权平均；请选择已定义的加权指标，或先在配置中补充口径。"
            valid = [item for item in config.metric_names() if _is_ratio(config.data["metrics"][item])]
        elif _contains(question, _AVG_WORDS) and entry["aggregation"] != "AVG" and not _is_ratio(entry):
            prompt = "问题提到平均值；请选择已定义的平均值或加权指标，或补充口径。"
            valid = [item for item in config.metric_names()
                     if _is_ratio(config.data["metrics"][item]) or config.data["metrics"][item]["aggregation"] == "AVG"]
        elif _contains(question, _TOTAL_WORDS) and (entry["aggregation"] == "AVG" or _is_ratio(entry)):
            prompt = "问题提到合计口径；请选择已定义的合计指标，或补充口径。"
            valid = [item for item in config.metric_names()
                     if not _is_ratio(config.data["metrics"][item])
                     and config.data["metrics"][item]["aggregation"] in {"SUM", "COUNT", "MIN", "MAX"}]
        if prompt is not None and name not in valid:
            # 没有可选指标时给出空选项，调用方必须补充配置，不能自动猜测公式。
            result.append(Ambiguity("aggregation", prompt,
                                    tuple("metric:" + item for item in valid), "aggregation"))

    labels = tuple(config.data["time_buckets"])
    if _contains(question, _TIME_WORDS):
        explicit = tuple(label for label in labels if label in question)
        if not labels:
            result.append(Ambiguity("time", "问题涉及时间粒度，但配置未定义可用时间桶；请先在 fields 中定义日期字段并补充 time_buckets。",
                                    (), "time"))
        elif len(explicit) > 1 or (not explicit and len(labels) > 1):
            result.append(Ambiguity("time", "问题中的日期统计粒度不明确，请选择本次采用的时间桶。",
                                    tuple("time:" + label for label in (explicit or labels)), "time"))

    dimension_fields = _dimension_fields(config)
    grouping = _grouping_dimensions(config, question)
    mentioned = _mentioned_dimensions(config, question)
    confirmed = frozenset(_normalize_filter_fields(filter_fields))
    # 只提到维度词，既无明确分组方向、也无已确认筛选字段：不能靠单个关键词推断。
    unresolved = tuple(name for name in mentioned
                       if name not in grouping and name not in confirmed)
    dimension_options = tuple("dimension:" + name for name in dimension_fields)
    if any(_is_ratio(config.data["metrics"][name]) for name in candidates) and not grouping:
        prompt = ("比率指标首版需要明确的分组维度；请选择分组字段，或改写问题给出明确分组方向。"
                  if dimension_options else
                  "比率指标首版需要分组维度，请先在 fields 中定义 dimension 或 identifier 字段。")
        result.append(Ambiguity("dimension", prompt, dimension_options, "dimension"))
    elif len(grouping) > 1:
        result.append(Ambiguity("dimension", "问题中出现多个明确分组方向，请选择本次分组维度。",
                                tuple("dimension:" + name for name in grouping), "dimension"))
    elif unresolved:
        result.append(Ambiguity(
            "dimension",
            "问题提到维度词，但没有明确分组方向或具体筛选值；请确认分组维度、明确筛选条件，"
            "或明确选择不分组（dimension:none）。",
            dimension_options + (NO_DIMENSION_CHOICE,), "dimension"))
    return tuple(result)


def _choices_payload(choices):
    if not isinstance(choices, dict) or set(choices) - set(_CHOICE_PREFIX):
        raise SemanticError("口径选择包含未知项目。", category="CHOICE_INVALID")
    return tuple(sorted((str(key), str(value)) for key, value in choices.items()))


def resolve_spec(config: SemanticConfig, question: str, choices, *, filter_fields=None,
                 metric_names=None):
    """返回本次采用的指标、维度、单位、聚合与时间粒度，不生成 SQL。"""
    ambiguities = detect_ambiguities(config, question, filter_fields=filter_fields,
                                     metric_names=metric_names)
    payload = _choices_payload(choices)
    normalized = dict(payload)
    dimension_fields = _dimension_fields(config)
    valid_values = {
        "metric": {"metric:" + name for name in config.metric_names()},
        "time": {"time:" + label for label in config.data["time_buckets"]},
        "dimension": {"dimension:" + name for name in dimension_fields} | {NO_DIMENSION_CHOICE},
    }
    for key, value in payload:
        if not value.startswith(_CHOICE_PREFIX[key]) or value not in valid_values[key]:
            raise SemanticError("口径选择包含未定义的值。", category="CHOICE_INVALID")
    for ambiguity in ambiguities:
        selected = normalized.get(ambiguity.id)
        if selected not in ambiguity.options:
            raise SemanticError("仍有关键口径未确认，不能生成可执行 SQL。", category="AMBIGUITY_UNRESOLVED")

    candidates = tuple(metric_names) if metric_names is not None else _metric_candidates(config, question)
    if metric_names is not None:
        selected = normalized.get("metric", "").removeprefix("metric:")
        if selected and selected != metric_names[0]:
            raise SemanticError("显式指标集合与单指标口径选择冲突，请重新确认。",
                                category=METRIC_SELECTION_CONFLICT)
        metric_name = metric_names[0]
    else:
        metric_name = normalized.get("metric", "").removeprefix("metric:") or (
            candidates[0] if len(candidates) == 1 else "")
    if metric_name not in config.data["metrics"]:
        raise SemanticError("本次指标尚未确定，不能生成可执行 SQL。", category="AMBIGUITY_UNRESOLVED")

    labels = tuple(config.data["time_buckets"])
    explicit = tuple(label for label in labels if label in question)
    time_bucket = normalized.get("time", "").removeprefix("time:") or (
        explicit[0] if len(explicit) == 1 else (labels[0] if len(labels) == 1 and _contains(question, _TIME_WORDS) else None))
    if time_bucket and time_bucket not in labels:
        raise SemanticError("时间粒度选择无效。", category="CHOICE_INVALID")

    grouping = _grouping_dimensions(config, question)
    selected_dimension = normalized.get("dimension", "").removeprefix("dimension:")
    if selected_dimension:
        dimension = None if selected_dimension == NO_DIMENSION_SUFFIX else selected_dimension
    else:
        # 只有明确分组方向才自动采用维度；单个维度关键词不构成分组要求。
        dimension = grouping[0] if len(grouping) == 1 else None
    if dimension and dimension not in dimension_fields:
        raise SemanticError("分组维度选择无效。", category="CHOICE_INVALID")
    if grouping and dimension is None:
        raise SemanticError("问题已明确要求按已定义维度分组，不能改为不分组。",
                            category="SEMANTIC_MISMATCH")

    metric = config.data["metrics"][metric_name]
    if metric_names is None:
        if _contains(question, _WEIGHTED_WORDS) and not _is_ratio(metric):
            raise SemanticError("问题提到加权口径，但所选指标不是已定义的比率指标，请重新选择。",
                                category="SEMANTIC_MISMATCH")
        if _contains(question, _AVG_WORDS) and not (_is_ratio(metric) or metric["aggregation"] == "AVG"):
            raise SemanticError("问题提到平均值，但所选指标不是已定义的平均值或加权指标，请重新选择。",
                                category="SEMANTIC_MISMATCH")
        if _contains(question, _TOTAL_WORDS) and (_is_ratio(metric) or metric["aggregation"] == "AVG"):
            raise SemanticError("问题提到合计口径，但所选指标不是合计指标，请重新选择。",
                                category="SEMANTIC_MISMATCH")
    if any(_is_ratio(config.data["metrics"][name]) for name in candidates) and not dimension:
        raise SemanticError("比率指标必须先选择分组维度，不能生成无条件 SQL。",
                            category="DIMENSION_REQUIRED")
    if metric_names is not None:
        aggregation = f"多指标联合口径（{len(candidates)} 项，逐项定义见指标集合）"
        unit = "、".join(dict.fromkeys(
            config.data["metrics"][name]["unit"] or "未声明" for name in candidates))
    elif _is_ratio(metric):
        aggregation = (f"SUM({quote_identifier(metric['numerator_field'])}) / "
                       f"SUM({quote_identifier(metric['denominator_field'])})"
                       "（分母为0的组返回 NULL）")
        unit = metric["unit"] or "未声明"
    else:
        aggregation = f"{metric['aggregation']}({quote_identifier(metric['field'])})"
        unit = metric["unit"] or "未声明"
    return {"metric_name": metric_name, "metric": metric, "dimension": dimension,
            "time_bucket": time_bucket, "aggregation": aggregation,
            "unit": unit, "choices": normalized, "ambiguities": ambiguities,
            "metric_names": candidates if metric_names is not None else ()}


def _literal(value):
    if re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return exp.Literal.number(value).sql(dialect="duckdb")
    return exp.Literal.string(value).sql(dialect="duckdb")


def _build_sql(config: SemanticConfig, spec, filter_field, filter_value):
    metric_name, metric = spec["metric_name"], spec["metric"]
    dimensions = []
    if spec["dimension"]:
        dimensions.append(spec["dimension"])
    if spec["time_bucket"]:
        dimensions.append(config.data["time_buckets"][spec["time_bucket"]])
    where = (f" WHERE {quote_identifier(filter_field)} = {_literal(filter_value)}"
             if filter_field else "")
    keys = ", ".join(quote_identifier(field) for field in dimensions)

    if not _is_ratio(metric):
        expression = f"{metric['aggregation']}({quote_identifier(metric['field'])})"
        projection = [quote_identifier(field) for field in dimensions]
        projection.append(f"{expression} AS {quote_identifier(metric_name)}")
        sql = "SELECT " + ", ".join(projection) + " FROM uploaded_data" + where
        if dimensions:
            sql += " GROUP BY " + keys
        return sql

    if not dimensions:
        raise SemanticError("比率指标必须先选择分组维度，不能生成无条件 SQL。", category="DIMENSION_REQUIRED")
    numerator, denominator = metric["numerator_field"], metric["denominator_field"]
    left = (f"SELECT {keys}, SUM({quote_identifier(numerator)}) AS \"num_total\" "
            f"FROM uploaded_data{where} GROUP BY {keys}")
    right = (f"SELECT {keys}, SUM({quote_identifier(denominator)}) AS \"den_total\" "
             f"FROM uploaded_data{where} GROUP BY {keys} "
             f"HAVING SUM({quote_identifier(denominator)}) <> 0")
    conditions = []
    for field in dimensions:
        quoted = quote_identifier(field)
        conditions.append(f"(t.{quoted} = d.{quoted} OR (t.{quoted} IS NULL AND d.{quoted} IS NULL))")
    projection = [f"t.{quote_identifier(field)}" for field in dimensions]
    projection.append(f't."num_total" / d."den_total" AS {quote_identifier(metric_name)}')
    return ("SELECT " + ", ".join(projection)
            + f" FROM ({left}) AS t LEFT JOIN ({right}) AS d ON " + " AND ".join(conditions))


def _binding(dataset_id, config: SemanticConfig, question, choices, filter_field, filter_value, sql,
             *, metric_names=()):
    payload = [dataset_id, config.json_text, config.revision_token, question.strip(),
               _choices_payload(choices), filter_field, filter_value]
    # V5.6：多指标选择集合进入绑定；单指标路径的 payload 与 V5.5 完全一致。
    if metric_names:
        payload.append([str(name) for name in metric_names])
    payload.append(sql)
    # encode_json 拒绝 NaN，且所有值均为本模块校验过的文本或结构。
    return hashlib.sha256(encode_json(payload).encode("utf-8")).hexdigest()


def build_plan(frame, config: SemanticConfig, dataset_id: str, question: str, choices=None,
               *, filter_field=None, filter_value=None, confirmed=False,
               metric_names=None, zero_rules=None) -> ControlledPlan:
    """生成受控 SQL 草案；未确认口径或未通过上述校验时不产生可执行 SQL。"""
    if confirmed is not True:
        raise SemanticError("请先确认本次口径定义与选择。", category="CONFIRMATION_REQUIRED")
    if not isinstance(dataset_id, str) or not dataset_id:
        raise SemanticError("必须提供当前数据集标识。", category="DATASET_REQUIRED")
    spec = resolve_spec(config, question, choices or {},
                        filter_fields=({filter_field} if filter_field is not None else None),
                        metric_names=metric_names)
    if filter_field is not None:
        if filter_field not in config.data["fields"]:
            raise SemanticError("过滤字段不在语义定义中。", category="FIELD_MISMATCH")
        if config.data["fields"][filter_field]["role"] == "metric":
            raise SemanticError("首版过滤条件只能使用维度、日期或标识符字段。", category="FIELD_MISMATCH")
        filter_value = _require_text(filter_value, "过滤值", maximum=MAX_FILTER_CHARS)
    selection = resolve_metric_selection(config, metric_names) if metric_names is not None else None
    if selection is not None:
        draft = build_multi_metric_sql(config, spec, selection, filter_field=filter_field,
                                       filter_value=filter_value, zero_rules=zero_rules)
    else:
        draft = _build_sql(config, spec, filter_field, filter_value)
    sql = validate_proposal_sql(draft, frame)
    time_field = config.data["time_buckets"].get(spec["time_bucket"])
    fields = list(shared_groups(config, spec))
    if selection is not None:
        fields.extend(selection.source_fields())
    else:
        metric = spec["metric"]
        fields.extend([metric.get("field"), metric.get("numerator_field"), metric.get("denominator_field")])
    return ControlledPlan(
        plan_id=uuid.uuid4().hex, dataset_id=dataset_id,
        binding=_binding(dataset_id, config, question, spec["choices"], filter_field, filter_value, sql,
                         metric_names=selection.names if selection is not None else ()),
        question=question.strip(), config_fingerprint=config.fingerprint, sql=sql,
        metric_name=spec["metric_name"], aggregation=spec["aggregation"], unit=spec["unit"],
        dimension=spec["dimension"], time_bucket=spec["time_bucket"], time_field=time_field,
        filter_field=filter_field, filter_value=filter_value,
        fields=tuple(dict.fromkeys(str(field) for field in fields if field)),
        choices=spec["choices"], revision_token=config.revision_token,
        metric_names=selection.names if selection is not None else (),
        metrics=selection.describe() if selection is not None else (),
        metric_checks=selection.checks() if selection is not None else ())


def execute_plan(frame, plan: ControlledPlan, *, dataset_id, config: SemanticConfig, question,
                 choices, filter_field=None, filter_value=None, confirmed=False,
                 metric_names=None) -> QueryResult:
    """执行前重新核对绑定；任一内容变化即拒绝，SQL 仍走原有隔离执行器。"""
    if confirmed is not True:
        raise SemanticError("请先确认在当前数据集执行这条 SQL。", category="CONFIRMATION_REQUIRED")
    if (dataset_id != plan.dataset_id or question.strip() != plan.question
            or config.fingerprint != plan.config_fingerprint
            or config.revision_token != plan.revision_token):
        raise SemanticError("数据集、问题或语义配置已变化，旧口径确认和审批已失效，请重新生成计划。",
                            category="BINDING_INVALID")
    names = tuple(metric_names or ())
    if names != plan.metric_names:
        raise SemanticError("指标集合已变化，旧计划与 SQL 审批已失效，请重新生成计划。",
                            category="BINDING_INVALID")
    expected = _binding(dataset_id, config, question, choices, filter_field, filter_value, plan.sql,
                        metric_names=names)
    if expected != plan.binding:
        raise SemanticError("口径选择或过滤条件已变化，旧计划审批已失效，请重新生成计划。",
                            category="BINDING_INVALID")
    canonical = validate_proposal_sql(plan.sql, frame)
    if canonical != plan.sql:
        raise SemanticError("SQL 已变化，旧审批不能使用。", category="BINDING_INVALID")
    return run_query(frame, canonical)


def build_evidence(plan: ControlledPlan, result: QueryResult) -> EvidenceReport:
    """把本地实际结果绑定到步骤、SQL、字段、过滤条件、聚合口径与覆盖范围。"""
    if not isinstance(result, QueryResult):
        raise SemanticError("结果结构异常，未生成依据追踪。", category="EVIDENCE_INVALID")
    summary = local_summary((result,))
    rows, columns = len(result.data), len(result.data.columns)
    covered_rows, covered_columns = min(10, rows), min(20, columns)
    coverage = (f"本地事实摘要覆盖实际返回的前 {covered_rows} 行、前 {covered_columns} 列；"
                f"本页结果表包含本次执行实际返回的 {rows} 行。")
    notes = list(summary.notes)
    if result.truncated:
        notes.append("安全执行器已截断查询，仅返回前 1000 行；未返回的行不在本报告的覆盖范围。")
    else:
        notes.append("本次查询未触发行数截断；报告仍只描述本次实际返回的结果，不推断数据集其他口径。")
    notes.append("事实仅来自本地 SQL 返回的单元格；本报告不生成原因、趋势或未计算的数值。")
    filter_text = (f"{quote_identifier(plan.filter_field)} = {_literal(plan.filter_value)}"
                   if plan.filter_field else "无额外过滤条件（使用当前全部已读取数据）")
    return EvidenceReport(
        step=1, sql=plan.sql, metric=plan.metric_name, aggregation=plan.aggregation,
        unit=plan.unit, dimensions=tuple(item for item in (plan.dimension, plan.time_field) if item),
        time_bucket=plan.time_bucket, filter_text=filter_text, fields=plan.fields,
        returned_rows=rows, displayed_rows=covered_rows, truncated=result.truncated,
        partial=summary.partial or result.truncated, coverage=coverage,
        facts=summary.facts, notes=tuple(notes),
        metrics=plan.metrics, metric_checks=plan.metric_checks)
