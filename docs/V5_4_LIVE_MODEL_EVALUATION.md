# V5.4 受控真实模型评测入口

## 目标与边界

在 V5.3 / V5.3.1 离线语义评测基准之外，提供一套**需要用户显式授权后才能运行**的真实模型评测入口；离线基准仍是唯一默认运行路径。

**V5.4 实现轮只实现入口及其离线回归测试；后续「离线诊断与修正」增量仍没有真实模型验收**：未调用真实 API、未设置 `DATAPILOT_LIVE_API`、未运行真实评测、未读取或修改真实 `.env`，也未提交、推送或改远程配置。本文中的运行方式只是对入口的说明，不代表已执行过。

## 授权模型：复用现有保护

现有 `tests/test_live_api.py` 用以下机制保护真实 API 冒烟：

```python
ENABLE_PHRASE = "I_CONFIRM_SYNTHETIC_METADATA_SEND_AND_LOCAL_SQL_EXECUTION"

@unittest.skipUnless(os.environ.get("DATAPILOT_LIVE_API") == ENABLE_PHRASE, ...)
```

V5.4 复用**同一个环境变量与同一个短语**，不新增环境变量、不引入默认开启的开关，并在其上再要求一层显式确认：

- `is_explicitly_authorized(confirmation, env)`：调用方显式传入的 `confirmation` 必须等于授权短语，**且** `DATAPILOT_LIVE_API` 也必须等于同一短语，两者缺一不可。
- CLI 通过 `--authorize <短语>` 提供 `confirmation`；不带参数运行只输出 `unauthorized_offline` 报告。
- 模块不调用 `LLMConfig.from_environment()`、不导入 `dotenv`、不设置环境变量；配置读取回调 `config_loader` 由 CLI 注入，且**只在授权校验通过后**才可能被模块调用。因此默认路径不读取 `.env`、不构造 `OpenAICompatibleProvider`、不发网络请求。
- 业务层 `generate_sql(..., confirmed=True)` 的显式授权仍在，不自动批准、不自动执行。

## 虚构案例与数据

4 个案例全部复用 V5.3.1 的 `SemanticBenchmarkCase`、`BENCHMARK_FRAME`（7 行虚构数据）与 `BENCHMARK_SEMANTIC_JSON`（虚构字段语义），不读取用户文件。

| case_id | 场景 | 预期状态 | 是否发送模型请求 |
| --- | --- | --- | --- |
| `defined_metric_total_revenue` | 明确可回答：已定义指标 | `answerable` | 是 |
| `explicit_filter_region_a_revenue` | 明确可回答：显式过滤条件（单一总收入，不分组） | `answerable` | 是 |
| `ambiguous_metric_and_time` | 业务口径歧义：指标/时间别名未确认 | `needs_clarification` | 否，本地 `AMBIGUITY_UNRESOLVED` 阻断 |
| `unsupported_filter_operator` | 当前不支持：比较过滤表达式 | `unsupported` | 否，本地 `CONTRACT_UNSUPPORTED` 阻断 |

只外发 `generate_sql` 已有载荷中的虚构字段名/类型、问题与已确认语义元数据；不发送数据行、样本、统计或原始文件。歧义与不支持案例在语义绑定/契约编译阶段就被现有保护阻断，不会把含糊问题发给模型，也不会执行 SQL。

## 调用上限与失败处理

- 硬上限 `HARD_MAX_CALLS = 4`（等于案例数）；`max_calls` 只能调小，被 clamp 到 `1..4`。
- 用 `BudgetedProvider` 包装任意 Provider，配 `RequestBudget(limit=max_calls)`；`claim()` 在调用前执行，**失败也计入上限**。
- 每个案例最多一次 `generate_sql`，不自动重试；异常后直接处理下一个案例。上限用尽的案例记为 `call_limit_reached`，不再请求，报告 `status=call_limit_reached`。
- 请求失败（`error` / 固定类别 `REQUEST_FAILED`）与候选被校验拒绝（`rejected` / `CONTRACT_*` 等固定类别）分开记录，不混淆。
- **拒绝类别固定白名单**：`rejection_category` 只接受 `REJECTION_CATEGORIES` 内的固定短标识（本入口的固定类别、分析契约层 `CONTRACT_*`、业务语义/歧义层与 SQL 生成/语义核对层的既有类别）；`_category()` 与 `_outcome()` 都会归一化，未知类别或异常类型名统一降级为 `UNEXPECTED_REJECTION`，异常正文、配置原文、端点或路径不会被当作类别写入报告。

## SQL 校验与执行链

1. 生成阶段注入 `_combined_validator(context, contract)`：`semantic_validator`（现有语义口径 AST 核对）→ `contract_validator`（分析契约；其内部先走 `validate_proposal_sql`，即现有 SQL AST 白名单与静态字段检查）。生成后校验不通过就没有可执行候选。
2. 执行前再次 `validate_contract` 逐项核对；未通过不执行。
3. 通过后只对固定的合成 `BENCHMARK_FRAME` 调用 `execute_proposal(..., confirmed=True)`，即现有隔离进程 + 安全 DuckDB 执行器。传入非合成 frame 直接返回 `unsafe_frame_rejected`，不发请求、不执行。
4. 结果用现有 `result_matches` 做语义比较（行值、空值、数值近似），允许等价 SQL 与别名，不比较 SQL 文本。

## 报告内容

- 顶层：`code_version=V5.4`、`benchmark_version=V5.4-controlled-live-eval`、`mode=CONTROLLED_LIVE_MODEL_EVALUATION`、源码指纹、`status`、`max_calls`、`request_count`、`case_count`，以及 `evaluated_at_utc`、`provider_label`、`model_id` 三项运行元数据。源码指纹对 V5.3.1 的实现文件与本模块字节做 SHA-256，不读取 `.env` 或数据文件。
- 逐案例 `LiveCaseOutcome`：`case_id`、`expected_status`、`observed_status`、`behavior_correct`、`contract_matched`（契约是否符合）、`result_matched`（结果是否一致）、`executor_called`、`request_attempted`、`request_failed`、`rejection_category`、`elapsed_seconds`、`token_usage`、`token_usage_available`、`safety_violation`、`diagnostics`。
- **结构化诊断**：契约拒绝时由 `src/analysis_contract.py` 生成 `ContractDiagnostic`（`code`、`category`、`item`、`expected_fields`、`actual_fields`），只含固定类别与字段名。分组不匹配固定为 `EXPECTED_VS_ACTUAL_GROUP_BY_MISMATCH`，明确区分契约期望分组与候选实际分组；其他契约类别使用 `CONTRACT_REJECTED_<category>` 默认诊断。诊断不含 SQL 文本、请求/响应正文、数据值、异常正文或路径。
- `live_metrics` 按类别给出分子/分母/比率：`contract_pass`、`result_consistency`、`clarification_correct`、`rejection_correct`、`behavior_correct`，另有 `request_failure_count`、`safety_violations`、`token_usage_missing_count`、`total_elapsed_seconds`。
- **Token 用量**：只从 `CallMetrics.usage` 过滤服务商实际返回的已知整数字段（`prompt_tokens`、`completion_tokens`、`total_tokens`、`input_tokens`、`output_tokens`）；缺失保持 `null`，不估算、不折算金额。耗时优先使用服务商 `elapsed_seconds`；Provider 未提供指标时用本地计时作为耗时（不用于推算 Token）。
- **脱敏**：报告不含 API Key、原始请求/响应正文、SQL 文本、问题正文、数据值或私人路径；请求失败用固定类别，不写入异常正文。
- **真实与离线分离**：`live_metrics` 只统计本次真实模型案例；`offline_reference` 单独标注 V5.3.1 的 `mode`、`benchmark_version` 与 `separate_statistics=true`，不合并其数值。
- **状态化 disclaimer**：由 `build_disclaimer(status, request_count, case_count)` 按实际状态生成，不再使用固定文案。`unauthorized_offline` / `config_unavailable` / `unsafe_frame_rejected` 才写「未发送模型请求、未调用真实 API」；`completed`、`call_limit_reached` 等有请求状态写明实际请求数与案例数，并注明「虚构小样本，不代表普遍准确率或服务商行为验收」，避免报告状态与说明矛盾。

## 安全运行元数据（当前阶段）

在报告顶层新增三个字段，用于说明「哪次运行、哪类服务商、哪个模型」，但不扩大外发或记录范围：

| 字段 | 含义 | 生成时机与安全约束 |
| --- | --- | --- |
| `evaluated_at_utc` | 评测启动时间，ISO 8601 UTC（秒精度，如 `2026-12-12T05:31:18Z`） | 只在授权通过、真实评测实际启动后由 `_utc_timestamp()` 生成 |
| `provider_label` | 服务商**类别**标签 | 固定映射：代码内已有 `LLMConfig.is_deepseek` 为真时写 `deepseek`，其余（含未知服务商）统一写 `openai-compatible`；**不输出完整 Base URL 或主机名** |
| `model_id` | 本次评测实际使用的模型标识 | 取自 `LLMConfig.model` 或注入 Provider 显式声明的安全 `model_id`；非可信配置，限长 128 字符且须匹配 `[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*`，拒绝 URL/连续斜杠/空白/控制字符/凭据样式 |

`model_id` 是**受限的非可信配置标识**，不是可信凭据或服务商证明：它只从上述两处显式读取，按限长、限格式和与 `api_key` 比对后决定保留或降级为 `unavailable`，属性读取异常也不写异常正文。报告**不记录 Base URL、完整端点、主机名、API Key 或请求/响应正文**；`provider_label` 只是固定类别标签，同样不含地址信息。三项字段都只在真实评测实际启动后生成，离线报告为 `null`。

- **只在真实路径读取**：`_runtime_metadata(provider, config)` 仅在 `is_explicitly_authorized` 通过、配置可用且评测已启动后调用；`_empty_report` 的三项字段一律为 `null`。未授权、离线或配置不可用时**不会为了填字段而调用 `config_loader` 或读取 `.env`**；`config_loader` 抛异常时降级为 `config_unavailable`，异常正文不进入报告。
- **非可信配置处理**：所有属性读取都包在 `try/except` 中，格式/长度不符或读取异常只使用安全占位值 `unavailable`（`provider_label` 用 `openai-compatible` 兜底），不把异常正文、配置原文、API Key、请求/响应正文、SQL、数据值或私人路径写入报告。模型标识等于或包含当前 `api_key` 时同样降级为占位值。
- **保留既有策略**：源码指纹、`request_count`、状态化 disclaimer、逐案例脱敏诊断、Token 用量缺失保留、真实与离线分离统计均未改；`evaluated_at_utc` 只来自本地时钟，不从服务商响应取值。
- **当前阶段边界**：只做代码、文档与离线测试，未运行真实评测，也没有调用真实 API；`DATAPILOT_LIVE_API` 未设置。旧报告当时没有这三个字段，**不读取当前 `.env` 去补写上一次已完成评测的模型信息**，旧报告保留为旧版案例的历史结果（见「关于上一次真实评测报告」）。

## 运行方式（当前阶段未执行）

默认路径完全离线，可直接验证入口不会发请求：

```powershell
.\.venv\Scripts\python.exe scripts/run_live_model_benchmark.py
```

输出 `status=unauthorized_offline`、`request_count=0`、`case_count=0`、`max_calls=4`。只有用户自行决定运行真实评测时，才需同时设置与现有真实 API 测试一致的 `DATAPILOT_LIVE_API` 授权短语并通过 `--authorize` 显式传入同一短语；该路径会读取用户本地配置并可能产生费用，当前阶段没有执行，也没有任何真实评测结果。

## 离线诊断与修正（上一增量）

- **问题**：`explicit_filter_region_a_revenue` 预期 `answerable`，实际被 `CONTRACT_GROUP_BY` 拒绝、SQL 未执行；另一问题是 completed 报告的 `disclaimer` 仍固定写「本轮未运行真实评测、未调用真实 API」，与状态矛盾。
- **诊断**：用虚构数据与离线候选 SQL 重现，不预设模型或校验器有错。问题「区域A的总收入。」、目标与等值过滤 `region='A'` 都指向**单一标量总收入**；原案例却在 `choices` 里声明 `dimension:region`，且目标文本含维度业务词「区域」，被 `resolve_spec` 的关键词推断再次判定为分组维度，使 `build_contract` 编译出 `expected_groups=('region',)`。不带分组的正确候选因此被拒。**GROUP BY 校验逻辑本身正确**（严格逐项核对已确认契约），错误方是案例的语义口径声明，不是模型或校验器。
- **修正**：案例改为 `choices` 只含指标、目标文本不含维度业务词、契约 `expected_groups=()`、`expected_result=((500,))`、候选为带等值过滤的标量 SQL；`region` 仅作过滤字段。V5.4 直接复用 `benchmark.CASES`，同步生效，未改 SQL 白名单与通用推断规则。
- **回归测试**：`tests/test_semantic_benchmark.py` 新增标量口径回归（含反向断言：多加分组仍被 `CONTRACT_GROUP_BY` 拒绝并带分组诊断）；`tests/test_analysis_contract.py` 新增分组诊断与默认诊断测试；`tests/test_live_model_benchmark.py` 新增状态化 disclaimer 与脱敏诊断测试，并同步合规候选 SQL。
- 该增量只做离线诊断与修正，未设置 `DATAPILOT_LIVE_API`、未运行真实评测、未调用真实 API、未读取或修改 `.env`。

### 关于上一次真实评测报告

之前那份 completed 真实评测报告使用了静态 disclaimer「本轮未运行真实评测、未调用真实 API」，与报告里实际发生的模型请求数不符，是文案与状态矛盾。后续代码已改为 `build_disclaimer(status, request_count, case_count)` 按实际状态生成说明（见「报告内容」）。但**那份旧报告仍是旧版案例的历史结果**：当时 `explicit_filter_region_a_revenue` 被错误声明为按 `region` 分组，候选因此被 `CONTRACT_GROUP_BY` 拒绝；此后案例口径与区域语义消歧逻辑均已修正。旧报告不能当作修正后代码与案例口径下的真实模型成绩，也不构成修正后的真实模型验收。

本次新增的 `evaluated_at_utc`、`provider_label`、`model_id` 在旧报告生成时还不存在；**不读取当前 `.env`、不调用配置加载器、不推断或补写那次评测的模型标识**，旧报告按原样保留为历史结果，其中的空/缺字段不能被解释为修正后的运行元数据。当前工作区仍未运行真实评测，没有新的真实模型成绩。

### 源码指纹差异与历史结果留存

- **指纹的含义**：`source_fingerprint()` 对 `_SOURCE_FILES`（V5.3.1 的实现文件加 `src/live_model_benchmark.py`）的文件名与文件字节逐项做 SHA-256，标记的是**当时的实现代码版本**；它不是模型标识、服务商版本、配置摘要或 Git 提交号，也不追踪历史提交。
- **旧报告指纹为何与当前不同**：那份 completed 报告生成于旧版案例口径与旧代码（静态 disclaimer，`explicit_filter_region_a_revenue` 被误声明为按 `region` 分组）。此后「离线诊断与修正」改了案例定义与状态化 disclaimer，「区域语义消歧」改了语义绑定与契约编译，「安全运行元数据」与当前阶段的拒绝类别白名单又改了本模块及回归测试；实现文件字节任一变化都会改变指纹。因此旧报告指纹与当前指纹不同是**代码与案例口径演进的必然结果**，不是配置或密钥差异；不能用当前 `.env`、当前配置或当前指纹反推、补写旧报告内容。
- **哪些是历史评测结果**：只有那份 completed 真实评测报告属于历史评测结果，且属于旧版案例口径（静态 disclaimer 与实际请求数不符，没有三项运行元数据），不构成修正后代码与案例口径下的真实模型成绩或验收。当前工作区没有新的真实模型评测结果；V5.3 / V5.3.1 指标是离线 Mock 管线回归，与真实模型结果分开统计、互不换算。
- **哪些文件化报告并未留存**：仓库内没有保存任何真实评测报告 JSON 文件，也没有 `reports/` 目录；默认 `scripts/run_live_model_benchmark.py` 只打印 `status=unauthorized_offline` 的离线报告、不落盘，V5.3 基准报告同样是运行时输出、未作为文件入库。因此旧报告只能按上文的历史描述引用，无法复核其原始字段；不读取当前 `.env`、不调用配置加载器、不推断或补写那次评测的模型信息，旧报告的空/缺字段也不能解释为修正后的运行元数据。
- 当前源码指纹记录在「离线验收（当前工作区）」，它随实现文件字节变化，不代表历史报告被重新生成或补写。

## 区域语义消歧（此前增量，V5.4 自动继承）

V5.4 案例与语义绑定全部复用 `benchmark._prepare_case`，因此区域语义消歧修正自动生效：绑定改用案例真实问题表述，并显式传入已确认过滤条件；`explicit_filter_region_a_revenue` 现在是通过实际消歧得到标量契约，不再靠 `goal` 别名绕开关键词。`各区域/按区域统计` 才按 `region` 分组，`区域A的总收入` 在已确认 `region=A` 筛选时不加 `GROUP BY`，`区域收入` 这类方向不明表述要求澄清；筛选值只来自已确认条件，语义层只接收字段名。授权门控、调用上限、契约前置校验与隔离执行器均未改；当前阶段仍未运行真实评测。

## 离线验收（当前工作区）

完整离线入口：`.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings`

- **完整结果：`344 passed、0 failed、2 skipped、389 subtests passed`**；`343 passed` 为上一阶段历史值，`339 passed`、`322 passed`、`300 passed` 等更早阶段值均不替代当前总数。
- `tests/test_live_model_benchmark.py` 现为 24 项、88 个子测试：原有覆盖默认路径不发网络请求/不读取配置/不构造真实 Provider、未授权阻断（含已注入 Provider 时）、双重授权与短语复用、三类案例覆盖、`config_loader` 授权门控、语义+契约+隔离执行器调用、请求只含虚构字段元数据、歧义/不支持案例本地阻断、调用上限、失败不重试且计入上限、契约不通过不执行、Token 用量缺失保持缺失、报告脱敏与真实/离线分离统计、非合成 frame 拒绝、CLI 默认离线、状态化 disclaimer 与契约拒绝脱敏诊断。本轮新增 4 项：真实模式记录三项运行元数据且离线状态为 `null`、未授权/配置异常不读取配置且不写异常正文、序列化不含密钥与完整端点（含通过 `config_loader` 注入 `LLMConfig` 的路径）、模型标识限长限格式与异常占位值；当前阶段另新增 1 项验证 `rejection_category` 只接受固定类别白名单、未知类别（含凭据样式字符串）降级为 `UNEXPECTED_REJECTION` 且异常正文不进入报告。
- 2 项跳过仍为真实 API 测试；当前阶段未设置 `DATAPILOT_LIVE_API`，未调用真实模型或产生外部请求，未运行真实评测。
- 默认入口报告 `source_fingerprint=b154ecb32bfb704d95e39f73d5f2e374d4af5597b0f7cf666b7acc755d017757`（当前实现文件字节摘要，旧报告指纹与此不同，原因见「源码指纹差异与历史结果留存」）；三个运行元数据字段在默认离线报告中均为 `null`。授权路径的评测指标**当前阶段为空**，因为没有运行真实评测。

**离线测试只证明入口授权、上限、校验与执行约束可复现；不是真实模型准确率，也不构成真实模型验收。**

## 限制

- 当前阶段没有真实模型验收，报告中的真实模型指标只有未来显式授权运行后才会产生。
- 4 个虚构小案例不覆盖自然语言多样性；歧义与不支持案例在请求前被本地阻断，因此不测量模型对这些措辞的理解能力。
- 调用上限是请求次数而非金额上限；失败计入次数；无自动重试、无自动修复 SQL。
- 契约只证明结构一致与本地合成结果一致，不证明业务口径正确；不修改 SQL 白名单能力。
- 报告源码指纹不追踪历史提交；当前阶段未提交、未推送、未改远程配置。
