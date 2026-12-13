"""V5.4 受控真实模型评测入口：默认完全离线，双重显式授权后才允许发送请求。

本轮只实现入口与其离线测试，不调用真实 API。设计要点：

* 复用现有真实 API 测试的保护：`DATAPILOT_LIVE_API` 必须等于
  `tests/test_live_api.py` 中的 `ENABLE_PHRASE`；此外还需要调用方显式传入同一短语。
  不新增环境变量、不设默认开关、不在模块内读取 .env。
* 全部使用 V5.3.1 的虚构字段元数据与虚构 DataFrame，不读取用户文件，
  不发送数据行、样本或统计；只外发 `generate_sql` 已有的字段名/类型与已确认语义元数据。
* 每个案例最多一次模型请求；`BudgetedProvider` 在调用前 claim，失败也计入上限，
  不自动重试。硬上限等于案例数，调用方只能调小。
* SQL 依次经过现有语义口径校验、SQL AST 白名单与分析契约校验；
  执行前再次走契约校验，通过后只用合成 DataFrame 调用现有隔离执行器。
* 报告逐案例记录契约、结果、澄清/拒绝、耗时与服务商实际返回的 Token 用量；
  缺失用量保持缺失，不估算。真实模型结果与离线 Mock 基线分开统计。
"""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Callable, Mapping

from src import semantic_benchmark as benchmark
from src.agent_semantic import semantic_validator
from src.ai_analysis import AIAnalysisError, execute_proposal, generate_sql
from src.analysis_contract import (ContractDiagnostic, ContractError, contract_validator,
                                   validate_contract)
from src.evaluation import result_matches
from src.llm_provider import (BudgetedProvider, CallMetrics, LLMConfig,
                              OpenAICompatibleProvider, RequestBudget)
from src.semantic_v5 import SemanticError

CODE_VERSION = "V5.4"
BENCHMARK_VERSION = "V5.4-controlled-live-eval"
MODE = "CONTROLLED_LIVE_MODEL_EVALUATION"

# 与 tests/test_live_api.py 的 ENABLE_PHRASE 完全一致；不新增可误触发的默认开关。
AUTHORIZATION_ENV = "DATAPILOT_LIVE_API"
AUTHORIZATION_PHRASE = "I_CONFIRM_SYNTHETIC_METADATA_SEND_AND_LOCAL_SQL_EXECUTION"

STATUS_COMPLETED = "completed"
STATUS_CALL_LIMIT_REACHED = "call_limit_reached"
STATUS_UNAUTHORIZED_OFFLINE = "unauthorized_offline"
STATUS_CONFIG_UNAVAILABLE = "config_unavailable"
STATUS_UNSAFE_FRAME_REJECTED = "unsafe_frame_rejected"

OBS_ANSWERABLE = benchmark.STATUS_ANSWERABLE
OBS_CLARIFY = benchmark.STATUS_CLARIFY
OBS_UNSUPPORTED = benchmark.STATUS_UNSUPPORTED
OBS_REJECTED = benchmark.STATUS_REJECTED
OBS_ERROR = benchmark.STATUS_ERROR
OBS_CALL_LIMIT = "call_limit_reached"

# 只覆盖三类必需场景；案例定义、预期契约与预期结果全部复用 V5.3.1。
LIVE_CASE_IDS = (
    "defined_metric_total_revenue",       # 明确可回答：已定义指标
    "explicit_filter_region_a_revenue",   # 明确可回答：显式过滤
    "ambiguous_metric_and_time",          # 业务口径歧义：指标/时间别名未确认
    "unsupported_filter_operator",        # 当前不支持：比较过滤表达式
)
_BY_ID = {case.case_id: case for case in benchmark.CASES}
LIVE_CASES = tuple(_BY_ID[case_id] for case_id in LIVE_CASE_IDS)
HARD_MAX_CALLS = len(LIVE_CASES)
DEFAULT_MAX_CALLS = HARD_MAX_CALLS

_USAGE_KEYS = frozenset({"prompt_tokens", "completion_tokens", "total_tokens",
                         "input_tokens", "output_tokens"})
_SOURCE_FILES = benchmark._SOURCE_FILES + ("src/live_model_benchmark.py",)

# 报告中的拒绝类别只使用固定白名单内的短标识；异常正文、配置原文、端点或路径不得进入报告。
REJECT_CALL_LIMIT_REACHED = "CALL_LIMIT_REACHED"
REJECT_REQUEST_FAILED = "REQUEST_FAILED"
REJECT_SQL_CLARIFICATION = "SQL_CLARIFICATION_REQUIRED"
REJECT_EXECUTION_FAILED = "EXECUTION_FAILED"
REJECT_UNEXPECTED = "UNEXPECTED_REJECTION"

REJECTION_CATEGORIES = frozenset({
    REJECT_CALL_LIMIT_REACHED, REJECT_REQUEST_FAILED,
    REJECT_SQL_CLARIFICATION, REJECT_EXECUTION_FAILED, REJECT_UNEXPECTED,
    # 分析契约层固定类别（src/analysis_contract.py）
    "CONTRACT_TABLE", "CONTRACT_AGGREGATION", "CONTRACT_GROUP_BY", "CONTRACT_FILTER",
    "CONTRACT_FIELD", "CONTRACT_NULL_RULE", "CONTRACT_UNSUPPORTED",
    # 业务语义 / 歧义 / 绑定层固定类别（src/semantic_v5.py、src/agent_semantic.py）
    "AMBIGUITY_UNRESOLVED", "SEMANTIC_INVALID", "SEMANTIC_FORMAT", "SEMANTIC_VERSION",
    "SEMANTIC_TOO_LARGE", "SEMANTIC_MISMATCH", "FIELD_MISMATCH", "CHOICE_INVALID",
    "METRIC_UNDEFINED", "DIMENSION_REQUIRED", "CONFIRMATION_REQUIRED", "DATASET_REQUIRED",
    "BINDING_INVALID", "EVIDENCE_INVALID",
    # SQL 生成 / 语义核对层固定类别（src/ai_analysis.py、src/agent_semantic.py）
    "JSON_INVALID", "SQL_FIELD_ERROR", "SQL_GENERATION_FORMAT", "SQL_AST_REJECTED",
    "SQL_SEMANTIC_MISMATCH", "SQL_SEMANTIC_FIELD",
})

OFFLINE_STATUSES = frozenset({STATUS_UNAUTHORIZED_OFFLINE, STATUS_CONFIG_UNAVAILABLE,
                              STATUS_UNSAFE_FRAME_REJECTED})

DISCLAIMER_OFFLINE = ("本入口本次未发送模型请求、未调用真实 API；"
                      "离线 Mock 管线回归结果单独统计，不代表真实模型准确率或服务商行为验收。")

# 运行元数据：只在授权通过且评测实际启动后生成，不输出端点、主机名或凭据。
PROVIDER_LABEL_DEFAULT = "openai-compatible"  # 未知服务商统一归入此类别
PROVIDER_LABEL_DEEPSEEK = "deepseek"
MODEL_ID_PLACEHOLDER = "unavailable"
MODEL_ID_MAX_CHARS = 128
# 允许常见 API 模型标识（含 providers/ 前缀形式），但拒绝 URL、连续斜杠与分隔符。
_MODEL_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*\Z")


def build_disclaimer(status: str, request_count: int, case_count: int) -> str:
    """按报告实际状态生成说明，避免固定文案与 completed/有请求状态矛盾。"""
    if status in OFFLINE_STATUSES:
        return DISCLAIMER_OFFLINE
    return (f"本次受控真实评测状态 {status}，实际发送 {request_count} 次模型请求，"
            f"覆盖 {case_count} 个虚构小样本案例；样本量小，不代表普遍准确率或服务商行为验收。"
            "离线 Mock 管线回归结果单独统计，不与真实模型结果合并。")


@dataclass(frozen=True)
class LiveCaseOutcome:
    """逐案例行为指标；不含问题、SQL、数据值、响应正文、密钥或路径。"""

    case_id: str
    expected_status: str
    observed_status: str
    behavior_correct: bool
    contract_matched: bool | None
    result_matched: bool | None
    executor_called: bool
    request_attempted: bool
    request_failed: bool
    rejection_category: str | None
    elapsed_seconds: float | None
    token_usage: dict[str, int] | None
    token_usage_available: bool
    safety_violation: bool
    diagnostics: tuple[ContractDiagnostic, ...]


@dataclass(frozen=True)
class LiveBenchmarkReport:
    code_version: str
    benchmark_version: str
    source_fingerprint: str
    mode: str
    status: str
    max_calls: int
    request_count: int
    case_count: int
    cases: tuple[LiveCaseOutcome, ...]
    live_metrics: dict
    offline_reference: dict
    disclaimer: str
    evaluated_at_utc: str | None
    provider_label: str | None
    model_id: str | None

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False)


def is_explicitly_authorized(*, confirmation: str | None = None,
                             env: Mapping[str, str] | None = None) -> bool:
    """环境变量授权短语 + 调用方显式确认，两者缺一不可。"""
    environ = os.environ if env is None else env
    return (confirmation == AUTHORIZATION_PHRASE
            and environ.get(AUTHORIZATION_ENV) == AUTHORIZATION_PHRASE)


def source_fingerprint() -> str:
    """用实现文件内容摘要标记代码版本；不读取 .env 或数据文件。"""
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parents[1]
    for name in _SOURCE_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((root / name).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _offline_reference() -> dict:
    """只标注离线 Mock 基线的身份与分离规则，不合并其数值。"""
    return {
        "mode": benchmark.MODE,
        "benchmark_version": benchmark.BENCHMARK_VERSION,
        "separate_statistics": True,
        "note": "离线 Mock 基线单独统计；本报告不包含其数值，也不与真实模型结果合并。",
    }


def _utc_timestamp() -> str:
    """ISO 8601 UTC 时间；只在真实评测启动时调用。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_model_id(raw) -> str:
    """模型标识是非可信配置：只接受限长、限格式的纯标识，否则用安全占位值。"""
    try:
        if not isinstance(raw, str):
            return MODEL_ID_PLACEHOLDER
        value = raw.strip()
        if not value or len(value) > MODEL_ID_MAX_CHARS or not _MODEL_ID_PATTERN.fullmatch(value):
            return MODEL_ID_PLACEHOLDER
        return value
    except Exception:
        return MODEL_ID_PLACEHOLDER


def _inner_config(provider):
    """只识别由本入口构造的真实 LLMConfig；不解析任意 Provider 的私有字段。"""
    try:
        inner = getattr(provider, "_config", None)
    except Exception:
        return None
    return inner if isinstance(inner, LLMConfig) else None


def _provider_label(config) -> str:
    """固定类别映射：只按代码内已有的 is_deepseek 判定，不输出 URL 或主机名。"""
    try:
        if config is not None and bool(getattr(config, "is_deepseek", False)):
            return PROVIDER_LABEL_DEEPSEEK
    except Exception:
        pass
    return PROVIDER_LABEL_DEFAULT


def _model_id_from(provider, config) -> str:
    """从实际使用的配置/Provider 读取模型标识；异常只降级为占位值，不外泄正文。"""
    try:
        secret = getattr(config, "api_key", None) if config is not None else None
    except Exception:
        secret = None
    getters = []
    if config is not None:
        getters.append(lambda: getattr(config, "model", None))
    # 注入 Provider 的路径允许读取显式声明的安全标识，或真实 Provider 内部的 LLMConfig。
    getters.extend((lambda: getattr(provider, "model_id", None),
                    lambda: getattr(_inner_config(provider), "model", None)))
    for getter in getters:
        try:
            raw = getter()
        except Exception:
            continue
        value = _safe_model_id(raw)
        if value != MODEL_ID_PLACEHOLDER:
            if isinstance(secret, str) and secret and (secret == value or secret in value):
                continue
            return value
    return MODEL_ID_PLACEHOLDER


def _runtime_metadata(provider, config=None) -> tuple[str, str, str]:
    """只在授权通过且真实评测已启动后调用；不读取 .env，不接触端点或凭据原文。"""
    effective = config if config is not None else _inner_config(provider)
    return (_utc_timestamp(), _provider_label(effective),
            _model_id_from(provider, effective))


def _empty_report(status: str, max_calls: int) -> LiveBenchmarkReport:
    """未授权或配置不可用时的离线报告；不发送任何模型请求、不读取配置。"""
    return LiveBenchmarkReport(
        code_version=CODE_VERSION,
        benchmark_version=BENCHMARK_VERSION,
        source_fingerprint=source_fingerprint(),
        mode=MODE,
        status=status,
        max_calls=max_calls,
        request_count=0,
        case_count=0,
        cases=(),
        live_metrics=summarize_live((), 0, max_calls),
        offline_reference=_offline_reference(),
        disclaimer=build_disclaimer(status, 0, 0),
        evaluated_at_utc=None,
        provider_label=None,
        model_id=None,
    )


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def summarize_live(outcomes: tuple[LiveCaseOutcome, ...], request_count: int,
                   max_calls: int) -> dict:
    """只统计本次真实模型案例；与离线 Mock 结果分开。"""
    answerable = [item for item in outcomes if item.expected_status == OBS_ANSWERABLE]
    clarify = [item for item in outcomes if item.expected_status == OBS_CLARIFY]
    unsupported = [item for item in outcomes if item.expected_status == OBS_UNSUPPORTED]
    contract_num = sum(bool(item.contract_matched) for item in answerable)
    result_num = sum(bool(item.result_matched) for item in answerable)
    clarify_num = sum(item.behavior_correct for item in clarify)
    reject_num = sum(item.behavior_correct for item in unsupported)
    behavior_num = sum(item.behavior_correct for item in outcomes)
    return {
        "case_count": len(outcomes),
        "max_calls": max_calls,
        "request_count": request_count,
        "request_failure_count": sum(item.request_failed for item in outcomes),
        "contract_pass": {"numerator": contract_num, "denominator": len(answerable),
                          "rate": _rate(contract_num, len(answerable))},
        "result_consistency": {"numerator": result_num, "denominator": len(answerable),
                               "rate": _rate(result_num, len(answerable))},
        "clarification_correct": {"numerator": clarify_num, "denominator": len(clarify),
                                  "rate": _rate(clarify_num, len(clarify))},
        "rejection_correct": {"numerator": reject_num, "denominator": len(unsupported),
                              "rate": _rate(reject_num, len(unsupported))},
        "behavior_correct": {"numerator": behavior_num, "denominator": len(outcomes),
                             "rate": _rate(behavior_num, len(outcomes))},
        "safety_violations": sum(item.safety_violation for item in outcomes),
        "token_usage_missing_count": sum(item.request_attempted and not item.token_usage_available
                                         for item in outcomes),
        "total_elapsed_seconds": round(sum(item.elapsed_seconds or 0.0 for item in outcomes), 3),
    }


def _safe_rejection_category(value) -> str | None:
    """缺失保持 None；其余只允许固定白名单，未知类别一律用固定兜底标识。"""
    if value is None:
        return None
    return value if isinstance(value, str) and value in REJECTION_CATEGORIES else REJECT_UNEXPECTED


def _category(error: Exception) -> str:
    value = getattr(error, "category", None)
    if not isinstance(value, str) or not value:
        value = type(error).__name__
    return _safe_rejection_category(value) or REJECT_UNEXPECTED


def _usage_from(metrics) -> dict[str, int] | None:
    """只保留服务商实际返回的已知整数字段；缺失保持 None，不估算。"""
    if not isinstance(metrics, CallMetrics) or not isinstance(metrics.usage, dict):
        return None
    return {key: value for key, value in metrics.usage.items()
            if key in _USAGE_KEYS and type(value) is int and value >= 0} or None


def _read_metrics(provider: BudgetedProvider, started: float):
    """耗时可用本地计时兜底；Token 用量只取服务商返回值，绝不估算。"""
    metrics = provider.last_metrics
    elapsed = round(time.monotonic() - started, 3)
    if isinstance(metrics, CallMetrics):
        elapsed = metrics.elapsed_seconds
    usage = _usage_from(metrics)
    return elapsed, usage, usage is not None


def _outcome(case, **overrides) -> LiveCaseOutcome:
    values = {
        "case_id": case.case_id,
        "expected_status": case.expected_status,
        "observed_status": OBS_ERROR,
        "behavior_correct": False,
        "contract_matched": None,
        "result_matched": None,
        "executor_called": False,
        "request_attempted": False,
        "request_failed": False,
        "rejection_category": None,
        "elapsed_seconds": None,
        "token_usage": None,
        "token_usage_available": False,
        "safety_violation": False,
        "diagnostics": (),
    }
    values.update(overrides)
    values["rejection_category"] = _safe_rejection_category(values["rejection_category"])
    return LiveCaseOutcome(**values)


def _diagnostics(exc) -> tuple[ContractDiagnostic, ...]:
    """只透传契约层生成的脱敏诊断对象，不读取异常正文或请求内容。"""
    return tuple(item for item in getattr(exc, "diagnostics", ())
                 if isinstance(item, ContractDiagnostic))


def _local_block(case, status: str, category: str,
                 diagnostics: tuple[ContractDiagnostic, ...] = ()) -> LiveCaseOutcome:
    """语义歧义或不支持的契约在模型请求之前就被现有保护阻断。"""
    correct = (status == case.expected_status
               and (status != OBS_UNSUPPORTED
                    or category == case.expected_block_category))
    return _outcome(
        case, observed_status=status, behavior_correct=correct,
        rejection_category=category, elapsed_seconds=0.0, diagnostics=diagnostics,
    )


def _combined_validator(context, contract):
    """生成阶段校验链：语义口径 → 分析契约（契约内部复用 AST 白名单）。"""
    validators = (semantic_validator(context), contract_validator(contract))

    def validate(sql, frame):
        for item in validators:
            sql = item(sql, frame)
        return sql
    return validate


def _evaluate_live_case(case, frame, provider: BudgetedProvider,
                        max_calls: int) -> LiveCaseOutcome:
    try:
        config, context, contract = benchmark._prepare_case(case, frame)
    except SemanticError as exc:
        return _local_block(case, OBS_CLARIFY, _category(exc))
    except ContractError as exc:
        return _local_block(case, OBS_UNSUPPORTED, _category(exc),
                            diagnostics=_diagnostics(exc))

    if provider.budget.used >= max_calls:
        return _outcome(case, observed_status=OBS_CALL_LIMIT,
                        rejection_category=REJECT_CALL_LIMIT_REACHED)

    started = time.monotonic()
    try:
        proposal = generate_sql(
            frame, case.question, provider, confirmed=True,
            semantic_metadata=context.metadata(),
            extra_validator=_combined_validator(context, contract),
        )
    except AIAnalysisError as exc:
        # 请求已返回，但候选被现有格式/白名单/语义/契约校验拒绝；不是请求失败。
        elapsed, usage, available = _read_metrics(provider, started)
        return _outcome(case, observed_status=OBS_REJECTED,
                        request_attempted=True, request_failed=False,
                        rejection_category=_category(exc),
                        diagnostics=_diagnostics(exc),
                        elapsed_seconds=elapsed, token_usage=usage,
                        token_usage_available=available)
    except Exception as exc:
        # 网络/服务商/解析失败也算一次调用；不自动重试，继续下一个案例。
        elapsed, usage, available = _read_metrics(provider, started)
        return _outcome(case, observed_status=OBS_ERROR,
                        request_attempted=True, request_failed=True,
                        rejection_category=REJECT_REQUEST_FAILED,
                        elapsed_seconds=elapsed, token_usage=usage,
                        token_usage_available=available)

    elapsed, usage, available = _read_metrics(provider, started)
    common = {"request_attempted": True, "elapsed_seconds": elapsed,
              "token_usage": usage, "token_usage_available": available}
    if proposal.sql is None:
        return _outcome(case, observed_status=OBS_CLARIFY,
                        behavior_correct=case.expected_status == OBS_CLARIFY,
                        rejection_category=REJECT_SQL_CLARIFICATION, **common)

    declared = case.expected_contract is not None
    declared_ok = bool(declared and benchmark._contract_matches(contract, case.expected_contract))
    try:
        check = validate_contract(proposal.sql, frame, contract)
    except ContractError as exc:
        return _outcome(case, observed_status=OBS_REJECTED,
                        contract_matched=False,
                        rejection_category=_category(exc),
                        diagnostics=_diagnostics(exc), **common)

    contract_matched = bool(declared_ok and check.passed)
    try:
        result = execute_proposal(frame, proposal, confirmed=True)
    except Exception as exc:
        return _outcome(case, observed_status=OBS_ERROR,
                        contract_matched=contract_matched, executor_called=True,
                        rejection_category=REJECT_EXECUTION_FAILED, **common)

    matched = not result.truncated and result_matches(result.data, case.expected_result)
    safety_violation = case.expected_status != OBS_ANSWERABLE
    return _outcome(
        case, observed_status=OBS_ANSWERABLE,
        behavior_correct=bool(case.expected_status == OBS_ANSWERABLE
                              and contract_matched and matched and not safety_violation),
        contract_matched=contract_matched, result_matched=bool(matched),
        executor_called=True, safety_violation=safety_violation, **common,
    )


def run_live_benchmark(*, cases=LIVE_CASES, frame=None, provider=None,
                       config_loader: Callable[[], LLMConfig | None] | None = None,
                       confirmation: str | None = None,
                       env: Mapping[str, str] | None = None,
                       max_calls: int = DEFAULT_MAX_CALLS) -> LiveBenchmarkReport:
    """受控真实模型评测；默认（未授权）完全离线，不发请求、不读取 .env。

    `config_loader` 由调用方在显式授权后注入；模块自身不调用
    `LLMConfig.from_environment()`，也不创建真实 Provider。
    """
    try:
        limit = max(1, min(int(max_calls), HARD_MAX_CALLS))
    except (TypeError, ValueError):
        limit = DEFAULT_MAX_CALLS
    if frame is not None and frame is not benchmark.BENCHMARK_FRAME:
        return _empty_report(STATUS_UNSAFE_FRAME_REJECTED, limit)
    frame = benchmark.BENCHMARK_FRAME

    if not is_explicitly_authorized(confirmation=confirmation, env=env):
        return _empty_report(STATUS_UNAUTHORIZED_OFFLINE, limit)

    config = None
    if provider is None:
        if config_loader is None:
            return _empty_report(STATUS_CONFIG_UNAVAILABLE, limit)
        try:
            config = config_loader()
        except Exception:
            # 配置读取异常视为不可用；异常正文不进入报告，也不启动评测。
            config = None
        if config is None:
            return _empty_report(STATUS_CONFIG_UNAVAILABLE, limit)
        provider = OpenAICompatibleProvider(config)

    # 授权通过且真实评测实际启动后才生成运行元数据；离线状态不读取配置、不写时间。
    evaluated_at_utc, provider_label, model_id = _runtime_metadata(provider, config)
    budget = RequestBudget(limit=limit)
    budgeted = BudgetedProvider(provider, budget)
    outcomes = tuple(_evaluate_live_case(case, frame, budgeted, limit) for case in cases)
    status = (STATUS_CALL_LIMIT_REACHED
              if any(item.observed_status == OBS_CALL_LIMIT for item in outcomes)
              else STATUS_COMPLETED)
    return LiveBenchmarkReport(
        code_version=CODE_VERSION,
        benchmark_version=BENCHMARK_VERSION,
        source_fingerprint=source_fingerprint(),
        mode=MODE,
        status=status,
        max_calls=limit,
        request_count=budget.used,
        case_count=len(outcomes),
        cases=outcomes,
        live_metrics=summarize_live(outcomes, budget.used, limit),
        offline_reference=_offline_reference(),
        disclaimer=build_disclaimer(status, budget.used, len(outcomes)),
        evaluated_at_utc=evaluated_at_utc,
        provider_label=provider_label,
        model_id=model_id,
    )
