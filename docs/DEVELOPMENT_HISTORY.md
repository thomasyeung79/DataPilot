# DataPilot 历次开发与阶段验收记录（历史归档）

本文件归档从 README 主体移出的开发过程与阶段验收原文。各版本/阶段的数字按当时记录分别保留，不合并成一个总数；Mock 与离线测试只证明本地管线和参考结果可复现，不代表真实模型准确率或服务商行为已验收。

为适配本文件位于 `docs/` 目录，原文中指向 `docs/` 的相对链接已去掉 `docs/` 前缀；除此之外文字内容保持原样。最新可核实状态见 README 的「测试」章节、[V4.1 安全与稳定性维护](V4_1_SECURITY.md)、[V4.0.1 验收说明](V4_0_1_ACCEPTANCE.md)、[V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md)和[V5.3 语义分析评测基准](V5_3_SEMANTIC_BENCHMARK.md)。

## V5.6 快照单指标输出绑定修复文档核对（本轮文档轮）

- 基线 `76011a33329725382ecfff877cae58fd6d6ff308`（`codex/v5.6-snapshot-total-hours`，父提交 `ed8961973977beb5b24bd1408bd2fc6368a07693`），独立源码快照、不继承原 Git 历史；本轮只改 `README.md` 与 `docs/`，未改源码、测试、依赖或工作流。
- 按提交内 `src/analysis_contract.py` 差异与新增 `tests/test_single_metric_binding.py`（8 项）补充四项能力说明：`validate_contract()` 无 `metric_names` 时调用 `_check_single_metric_output()`，要求恰好一个真实指标表达式并用临时 `metric_bindings` 复用 `_check_metric_bindings()` 绑定聚合/比率来源字段；诱饵聚合、别名挂错列与重复输出名以 `CONTRACT_PROJECTION` 拒绝，非恒等算术包装以 `CONTRACT_AGGREGATION` 拒绝；单比率契约保留旧的纯等值 `LEFT JOIN` 分组键，多指标 null-safe JOIN 规则不变；本轮不限定多指标投影顺序，只要别名仍绑定自身表达式即可重排（`test_multi_metric_reordered_outputs_keep_bindings` 覆盖），这与 `MetricSelection` 有序、顺序变化即使绑定指纹与契约编号失效不冲突；单指标重命名、无别名输出与乘以 1 的等价变异仍兼容。合成反例在真实白名单与隔离执行器下期望 400、错误结果 0，严重性 Medium（业务结果完整性）。SQL 白名单、人工审批、双阶段契约校验与隔离执行未改。
- 两套源码指纹在快照内实算核对一致：V5.3 语义基准 `semantic` 由 `2dde0406…` 变为 `dd39ce7b…`，V5.6 多指标基准 `multi_metric` 由 `7afed8cc…` 变为 `efbd8545…`；默认配置指纹 `4ada0e2e…` 未变。完整 SHA、计算范围与历史边界见[V5.6 独立源码快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。指纹是代码字节版本标记，不代表模型准确率。
- 测试数字区分：本轮**本地**完整入口 `414 passed、0 failed、3 skipped、449 subtests passed`（交付记录 201.93s；本轮文档核对复跑 365.97s，计数一致、耗时不同），定向 `84 passed、96 subtests passed`，**尚无远程 CI**；PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是原核心提交的历史 CI，快照集成轮 `387 passed、3 skipped、437 subtests passed` 与上一轮 `406 passed、0 failed、3 skipped、449 subtests passed` 均为本地历史值，不替代本轮。3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。
- 剩余限制：保守的单指标校验可能拒绝不受支持的等价算术重写；原 Git 缺失父对象未恢复，浏览器端逐步 UI 验收与截图、V5.4 真实评测路径仍待验证。未推送、未合并、未打标签、未发布、未调用真实 API、未读取 `.env`；完成后暂停，等待 Codex 统一集成。

## V5.6 快照 MM-01~04 修复文档核对（上一轮文档轮）

- 基线 `eef2695255f003e48ab6bf418d9be2816fd52da2`（`codex/v5.6-snapshot-total-hours`，父提交 `ecd6ae993e81ed12057f945b8be68bbba61fd9a7`），独立源码快照、不继承原 Git 历史；该轮只改 `README.md` 与 `docs/`，未改源码、测试、依赖或工作流。
- 按 MM-01~04 修复代码与 `tests/test_multi_metric_review.py`（18 项、12 个子测试）、`tests/test_multi_metric.py` 新增 1 项回归，核对四处能力说明：共享过滤按每个直接读取 `uploaded_data` 的 `SELECT` 作用域独立比对（拒绝别名重定向与增删改值）；`metric_bindings` 与 `_metric_lineage()` / `_check_metric_bindings()` 逐指标绑定聚合表达式与来源字段、分子/分母、分母侧局部 `HAVING` 与 null-safe `LEFT JOIN` 分组键（拒绝重复/额外投影、交换表达式）；零值保护收紧为单列 `SUM` 且逐分母独立、互不顶替；`step_ambiguities()` 接收已确认指标集合与过滤字段，已确认过滤维度不再误报歧义，分组/时间粒度阻断保留。SQL 白名单、人工审批、双阶段契约校验与隔离执行未改。
- 两套源码指纹在快照内实算核对一致：V5.3 语义基准 `semantic` 由 `ea872fda…` 变为 `2dde0406…`，V5.6 多指标基准 `multi_metric` 由 `ca468f79…` 变为 `7afed8cc…`；完整 SHA、计算范围与历史边界见[V5.6 独立源码快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。指纹是代码字节版本标记，不代表模型准确率。
- 测试数字区分：该轮**本地**完整入口 `406 passed、0 failed、3 skipped、449 subtests passed`（文档核对复跑 341.49s；修复交付记录 192.8s，计数一致、耗时不同），定向 `70 passed、49 subtests passed`，**无新增 CI**；PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是原核心提交的历史 CI，快照集成轮 `387 passed、3 skipped、437 subtests passed` 是本地历史值，均不替代后续轮次。3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。
- 剩余限制：契约只接受受控的基础聚合/比率结构，部分数学等价 SQL 改写会被拒绝；原 Git 缺失父对象未恢复，浏览器端逐步 UI 验收与截图、V5.4 真实评测路径仍待验证。未推送、未合并、未打标签、未发布、未调用真实 API、未读取 `.env`；完成后暂停，等待 Codex 统一集成。

## V5.6 文档与演示完善（文档轮）

- 基线 `a6086b442a87b202939ea18f59278c5a5fb72830`（`feature/v5.6-multi-metric`，PR #4，CI 已通过）；在独立 Git worktree 的文档分支上完成，只修改 `README.md` 与 `docs/`，未改源码、测试、依赖或工作流。
- 新增 [V5.6 多指标分析演示与说明](V5_6_MULTI_METRIC_ANALYSIS.md)：用虚构的 `examples/demo_income.csv` 演示「总收入、总工时、每小时收入」，说明指标多选与定义保留、共享分组/过滤、比率零值规则、契约双阶段校验、审批失效、结果证据，以及最多 8 指标、单数据集、投影别名、会话内存等实际限制；并列出待验证项。
- 核对 README、[V5.6 多指标语义分析](V5_6_MULTI_METRIC.md)与本文件与源码的一致性：修正架构段残留的「V5.5 阶段仍未运行该入口的真实路径」为 V5.6 阶段；补齐 Linux CI 结果。已正确的内容保留，未做重写。
- 测试数字核对：Windows 本地完整入口 `386 passed、3 skipped、435 subtests passed`（340.95s）；Linux CI（PR #4 `offline-tests`，`ubuntu-latest` / Python 3.12，run `49484769179`）`386 passed、3 skipped、435 subtests passed`（115.33s，`pass`）。计数一致、耗时不同；3 项跳过为 2 项真实 API 测试与 1 项平台专属测试。基准 12 案例（11 个多指标）、新增测试 19 项 25 子测试，既有 367 项全通过。
- Markdown 相对链接检查：修改前 README 与 `docs/*.md` 共 14 个文件、62 条相对链接，断链 0；新增演示文档并补充链接后为 15 个文件、71 条相对链接，断链 0。
- 本地 Git 历史有缺失对象（`1aecb69` 的父链）：按规则先尝试 `git fetch origin main`，被代理 `CONNECT 502` 阻断；尝试用 GitHub API 的签名 payload 精确复刻该提交对象亦未命中，未重置其他工作树、未改写历史。文档 worktree 的 HEAD 与 tree 完整，不影响文档提交。
- **待 Codex 确认**：`examples/semantic_income.json` 与 `src/semantic_v5.py` 的 `EXAMPLE_SEMANTIC_JSON` 未定义 `total_hours`，直接用仓库示例选择三指标会触发 `METRIC_SELECTION_UNDEFINED`；该轮只在文档中提供演示用语义片段，是否补进仓库示例由 Codex 决定。浏览器端手工 UI 验收与截图、V5.4 真实评测路径仍待验证；文档分支未推送、未合并、未打标签、未发布。

## V5.6 多指标语义分析（当前阶段记录）

- 本小节为 V5.6 新增记录；下方各小节标题中的「当前阶段」是归档时的历史原文，不代表最新状态，最新可核实状态以 README 的「测试」章节为准。
- 新增 `src/multi_metric.py`：`MetricDefinition` / `MetricSelection` 保存每个指标的聚合、单位与来源字段；`resolve_metric_selection()` 严格阻断空集合、格式错误、超 8 个指标、未定义指标、重复指标与非法聚合；`build_multi_metric_sql()` 生成共享分组/过滤的受控 SELECT，比率指标复用既有 `SUM(分子)/SUM(分母)` 子查询与 `HAVING SUM(分母) <> 0` 模板，未扩展 SQL 白名单。
- `src/semantic_v5.py`：`detect_ambiguities` / `resolve_spec` 接受显式 `metric_names`（跳过单指标关键词歧义，保留分组、时间粒度与已确认过滤字段的消歧）；`build_plan` / `execute_plan` / `_binding` / `build_evidence` 支持指标集合与零值规则；`ControlledPlan`、`EvidenceReport` 新增各指标定义与逐项校验结果。单指标路径的绑定 payload 与 V5.5 完全一致。
- `src/agent_semantic.py`：`AgentSemanticContext` 带 `MetricSelection`，`describe()` 与 `confirmed.metrics` 逐项列出指标定义，绑定加入 `selection.fingerprint()`；`with_choices()` 保留集合；`validate_sql_against_semantics` 用全部选中指标签名核对候选 SQL。
- `src/analysis_contract.py`：多指标契约新增 `metric_names`、`expected_projections`、`metric_definitions`、`metric_checks`、`ratio_denominators`；SQL 生成后与执行前两次校验中逐项核对投影别名、聚合签名并集、共享分组、每一处共享过滤与每个比率分母的零值规则，新增 `CONTRACT_PROJECTION` 类别，单指标契约字段保持默认空值。
- `src/semantic_ui.py` / `src/agent_ui.py`：新增指标多选、比率零值规则确认、每指标定义与逐项校验结果展示；指标集合与零值规则纳入上下文摘要和目标签名，修改选择后旧计划、SQL 审批、Agent 任务与分析契约失效；没有多选时原有流程可用。
- `src/multi_metric_benchmark.py` 新增 12 个离线案例（11 个多指标案例）：4 个可回答（两个合计指标、三指标含比率、标量两指标共享过滤、单指标兼容）与 8 个阻断（缺失/重复指标、错误聚合、投影不符、错误分组、未确认过滤、零值规则未确认、口径歧义未确认）；复用 V5.3 脚本化 Provider、契约双阶段校验与隔离执行器，V5.3 的 10 个基础案例与 70 个变异记录保持不变。
- 新增 `tests/test_multi_metric.py` 19 项、25 个子测试与 `docs/V5_6_MULTI_METRIC.md`；完整离线验收 `386 passed、0 failed、3 skipped、435 subtests passed`，3 项跳过为 2 项真实 API 测试与 1 项平台专属测试。
- 未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未读取或修改 `.env`、未改 SQL 白名单、未改写 `v5.4.0` 标签或发布内容；功能分支与 PR 未合并。详见 [V5.6 多指标语义分析](V5_6_MULTI_METRIC.md)。

## V5.4 安全运行元数据（历史归档时的当前阶段原文）

- 在 `src/live_model_benchmark.py` 的 `LiveBenchmarkReport` 顶层新增 `evaluated_at_utc`、`provider_label`、`model_id` 三项；只在 `is_explicitly_authorized` 通过、配置可用且真实评测启动后由 `_runtime_metadata()` 生成，`_empty_report` 中三者为 `null`，离线状态不会为了填字段调用 `config_loader` 或读取 `.env`。
- `evaluated_at_utc` 用本地时钟生成 ISO 8601 UTC（秒精度）；`provider_label` 只按代码内已有的 `LLMConfig.is_deepseek` 映射为 `deepseek`，其余（含未知服务商）统一 `openai-compatible`，不输出完整 Base URL 或主机名；`model_id` 来自 `LLMConfig.model` 或注入 Provider 显式声明的安全标识。
- 模型标识按非可信配置处理：限长 128 字符、限格式 `[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)*`，拒绝 URL/连续斜杠/空白/控制字符，等于或包含当前 `api_key` 时降级；属性读取异常只用占位值 `unavailable`，异常正文不进报告。`config_loader` 抛异常时降级为 `config_unavailable` 离线报告。
- `model_id` 是受限的非可信配置标识：只从 `LLMConfig.model` 或注入 Provider 显式声明的安全标识读取，限长限格式、异常或格式不符降级，不记录 Base URL、完整端点或密钥。报告另外给 `rejection_category` 加固定类别白名单（`REJECTION_CATEGORIES`），未知类别与异常类型名统一降级为 `UNEXPECTED_REJECTION`，异常正文不进入报告。
- 保留源码指纹、`request_count`、状态化 disclaimer、逐案例脱敏诊断与真实/离线分离统计；不记录 API Key、完整端点、请求/响应正文、SQL、数据值或私人路径。
- **关于上一次真实评测报告**：那份 completed 报告当时没有这三个字段，且静态 disclaimer 与实际请求数不符（见下文）；当前阶段**不读取当前 `.env`、不调用配置加载器、不推断或补写那次评测的模型标识**，旧报告按原样保留为旧版案例的历史结果，不能当作修正后代码与案例口径下的真实模型成绩或真实模型验收。当前阶段仍未运行真实评测，没有新的真实模型成绩。旧报告指纹与当前指纹不同的原因、以及未留存的文件化报告，见 [V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md) 的「源码指纹差异与历史结果留存」。
- 当前阶段新增 5 项离线回归后 `tests/test_live_model_benchmark.py` 为 24 项、88 个子测试（4 项运行元数据 + 1 项拒绝类别白名单）；当前完整离线验收 `344 passed、0 failed、2 skipped、389 subtests passed`，`343 passed` 为上一阶段历史值，2 项真实 API 测试仍跳过。默认入口报告源码指纹 `b154ecb32bfb704d95e39f73d5f2e374d4af5597b0f7cf666b7acc755d017757`。
- 未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未改 `.env` 或 SQL 白名单、未提交、未推送、未改远程配置。详见 [V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md)。

## 区域语义消歧（上一增量）

- 在 `src/semantic_v5.py` 引入"明确分组方向"判定：只有已定义维度业务名与方向词（`各`/`每个`/`按`/`分`/`逐` 前置，或 `统计`/`分组`/`汇总`/`分布`/`对比`/`明细`/`分别` 后置）组合才认定按该维度分组；单个维度关键词不再自动变成 `GROUP BY`。
- `各区域的总收入`、`按区域统计收入` → 明确按 `region` 分组；`区域A的总收入` 在用户已明确确认 `region=A` 筛选时 → 单一总收入；`区域收入` 这类无方向、无具体筛选值的表述 → 产生 `dimension` 歧义要求澄清，并提供显式 `dimension:none`（不分组）选项。
- 筛选值只来自用户明确选择或已确认的过滤条件：`confirmed_filter_fields` 只从过滤条件提取字段名，语义消歧层不接收值、不访问 DataFrame、不从问题文本或数据行推断、不自动选择；字段名集合进入 `AgentSemanticContext` 绑定指纹。`build_agent_semantic` 新增显式 `filters` 参数，`build_plan` 与 V5 工作台把用户已确认的过滤字段传入消歧。
- `src/semantic_benchmark.py` 的 `_prepare_case` 改用案例真实问题表述建立语义绑定并显式传入已确认过滤条件，使 `explicit_filter_region_a_revenue` 通过实际消歧管线得到标量契约，不再依赖绕开关键词的 `goal` 别名；分析契约、严格 AST 校验与 SQL 白名单均未改。
- 新增 `tests/test_region_semantic_disambiguation.py` 17 项、13 个子测试；该轮完整离线验收 `339 passed、0 failed、2 skipped、355 subtests passed`（历史阶段值，不替代当前轮），2 项真实 API 测试仍跳过。
- **关于上一次真实评测报告**：那份 completed 报告使用的是静态 disclaimer「本轮未运行真实评测、未调用真实 API」，与报告里实际发生的模型请求数不符，属于文案与状态矛盾。后续代码已改为 `build_disclaimer(status, request_count, case_count)` 按实际状态生成说明（completed/有请求写明实际请求数并注明虚构小样本、不代表普遍准确率；仅离线状态写「未发送模型请求」）。但**那份旧报告仍是旧版案例的历史结果**：当时 `explicit_filter_region_a_revenue` 被错误声明为按 `region` 分组，导致候选被 `CONTRACT_GROUP_BY` 拒绝；案例口径与消歧逻辑均已在此后修正，因此该报告不能当作修正后代码与案例口径下的真实模型成绩或真实模型验收。本轮仍未运行真实评测，没有新的真实模型成绩。
- 未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未改 `.env`、未提交、未推送、未改远程配置。

## V5.4 离线诊断与修正（上一增量）

- 离线重现 `explicit_filter_region_a_revenue` 被 `CONTRACT_GROUP_BY` 拒绝：问题「区域A的总收入」应为带等值过滤的单一标量总收入，`region` 只作过滤字段；原案例在 `choices` 与 `goal` 中把它声明为分组维度（后者触发 V5 关键词推断），契约因此错误要求 `GROUP BY`。GROUP BY 校验逻辑、SQL 白名单和通用语义推断规则均未改，错误方是案例口径声明。
- 修正案例的口径声明、预期契约、预期结果与候选 SQL；V5.4 复用同一案例定义，本轮未运行真实评测。
- `src/analysis_contract.py` 新增脱敏 `ContractDiagnostic` 与 `EXPECTED_VS_ACTUAL_GROUP_BY_MISMATCH`，区分期望分组与实际分组；`src/live_model_benchmark.py` 的 `disclaimer` 改由 `build_disclaimer(status, request_count, case_count)` 按状态生成，completed/有请求写明实际请求数与小样本限制，仅离线状态写「未发送模型请求」。
- 新增回归后专项为 `tests/test_semantic_benchmark.py` 13 项、`tests/test_live_model_benchmark.py` 19 项、`tests/test_analysis_contract.py` 24 项；该轮完整离线验收 `322 passed、0 failed、2 skipped、342 subtests passed`（历史阶段值，不替代当前轮）。
- 未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未读取或修改 `.env`、未提交、未推送、未改远程配置。详见 [V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md) 与 [V5.3 语义分析评测基准](V5_3_SEMANTIC_BENCHMARK.md)。

## V5.4 受控真实模型评测入口（上一增量）

- 新增 `src/live_model_benchmark.py` 与 `scripts/run_live_model_benchmark.py`：复用现有 `DATAPILOT_LIVE_API` 授权短语并追加调用方 `--authorize` 显式确认，不新增默认开关；默认运行完全离线，不读取 `.env`、不构造真实 Provider、不发网络请求。
- 4 个案例全部复用 V5.3.1 的虚构字段元数据与 7 行虚构数据，覆盖明确可回答、业务口径歧义、当前不支持；歧义与不支持案例在模型请求前由现有语义/契约保护本地阻断。
- `BudgetedProvider` + `RequestBudget` 上限为案例数 4，失败也计入上限，每案例最多一次请求且不自动重试；SQL 依次经过语义校验、分析契约校验与执行前二次契约核对，通过后只在合成 DataFrame 上调用现有隔离执行器。
- 报告逐案例记录契约是否符合、结果是否一致、澄清/拒绝是否正确、耗时与服务商实际返回的 Token 用量（缺失保持缺失，不估算）；不含密钥、请求/响应正文、SQL、数据值或私人路径；真实模型 `live_metrics` 与 `offline_reference` 分开统计。
- 新增 `tests/test_live_model_benchmark.py` 17 项、43 个子测试：默认路径不发网络请求、未授权阻断（含已注入 Provider）、双重授权与短语复用、调用上限、失败不重试且计入上限、契约不通过不执行、Token 用量缺失保留、报告脱敏与分离统计、非合成 frame 拒绝、CLI 默认离线。
- 该轮完整离线验收：`317 passed、0 failed、2 skipped、329 subtests passed`；2 项真实 API 测试仍跳过。**本轮只实现并离线测试入口，没有真实模型验收**：未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未读取或修改真实 `.env`、未提交、未推送、未改远程配置。
- 设计与完整边界见 [V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md)。

## V5.3 / V5.3.1 语义分析评测基准（上一增量）

- 新增 `src/semantic_benchmark.py` 与 `scripts/run_semantic_benchmark.py`：10 个虚构案例覆盖已定义指标、分组维度、日期粒度、明确过滤、歧义提问和当前不支持的表达式，并以预期契约而非参考 SQL 文本评判。
- 候选经过真实语义绑定、分析契约校验、生成后/执行前契约核对及现有隔离 SQL 执行器；结果按本地实际行值做语义比较，允许别名与等价写法。
- V5.3.1 对 7 个可回答案例构造 30 个受控错误变体与 21 个等价变体，覆盖错误聚合、遗漏分组、错误字段/分母、额外/遗漏过滤和错误日期粒度；错误变体仅经过真实契约校验、执行前拒绝，等价变体验证不误拒。报告按类别列分子/分母并标出 19 个不适用项。
- 报告记录代码版本、基准版本、源码指纹、案例 ID、变异结果、分类分母/分子、覆盖矩阵和七项指标，不含数据行、SQL 文本、密钥或模型请求正文；模式固定为离线 Mock 管线回归，不调用真实模型或启用真实 API 开关。
- 该轮完整离线验收：`300 passed、0 failed、2 skipped、286 subtests passed`；专项 12 项、49 个子测试，2 项真实 API 测试仍跳过。本轮未提交、未推送、未改远程配置。后续「V5.4 离线诊断与修正」增量的当前总数见文件开头新节。
- 设计与完整结果见 [V5.3 语义分析评测基准](V5_3_SEMANTIC_BENCHMARK.md)。以下为 README 迁移前原文。

## README 顶部版本演进（原文，迁移前）

# DataPilot V4.1

V4.1 是安全与稳定性维护版：修复空结果步骤的报告覆盖声明、非标量单元格与精确
Decimal 编码、过期会话取消异常，以及过期计划拒绝事件。SQL 白名单、独立进程、
逐步人工审批、共享预算和四层授权保持不变，没有新增自动执行或模型工具能力。
Agent 外发报告仍最多 **20个结果单元格（4列长表）、8KB**，没有扩大外发范围。
修复、离线回归和剩余风险见 [V4.1 安全维护说明](V4_1_SECURITY.md)。
V4.1 完整离线验收：**235 passed、0 failed、2 skipped、215 subtests passed**；
新增28项测试，2项真实API测试继续跳过，本轮未调用真实模型。

以下 V4.0.1 及更早版本内容保留为能力说明与历史验收记录，以 V4.1 说明为准。

V4.0.1 完成离线计算核对、SQL/计划审批绑定加固及确定性报告排版。摘要保留来源
步骤、原字段名、NULL和显示约数，完整结果表与审计保留；旧缓存报告也可本地重排，
不额外调用模型。详情与既有真实验收记录见 [V4.0.1验收说明](V4_0_1_ACCEPTANCE.md)。
V4.0.1完整离线 pytest：207通过、0失败、2项真实 API 测试跳过，合计209项。

以下 V4.0 Beta、Alpha 及 V3.1 内容保留为原有能力和验收历史记录。

已增量加入 **V4.0 Beta Agent 页面**：打开“AI Agent 多步骤分析”，可规划最多三个
步骤，逐条审核 SQL，查看本地事实报告，并另行授权有限结果的模型报告。复用原有
DeepSeek Provider、SQL 安全执行器和共享请求预算，保留单次自然语言 SQL 功能。
本轮仅完成 Mock 验收，真实 API 端到端测试等待用户确认。
详见 [Beta 使用与验收](AGENT_BETA.md)及 [Alpha 架构](AGENT_ALPHA.md)。

两步骤诊断修复：Agent 现在展示失败步骤、阶段、安全类别、执行器提交状态及本次
模型请求消耗；明确要求两步而返回三步时拒绝整份计划。CASE WHEN/NULLIF 仍不
开放，零工时加权时薪沿用聚合 LEFT JOIN 方案。详情见 Beta 文档末尾诊断说明。
本次诊断修复全量 pytest：183项通过、2项真实 API 测试跳过；Agent 页面32项通过。

后续兼容修复增加了已验证的加权时薪 SQL 提示模板、安全 AST 节点/原因审计和
解析警告脱敏，未扩大白名单。实测支持范围、两步骤精确结果及离线测试入口见
[SQL AST 兼容说明](SQL_AST_COMPATIBILITY.md)。
最新离线 pytest：191项通过、2项真实 API 测试跳过；运行入口为
`python scripts/run_offline_tests.py -q`，阻断真实配置默认加载和 HTTP。

Beta 验收：全量168项测试，166项通过、2项真实 API 测试跳过；新增27项页面测试
全部通过。四层授权分别为规划请求外发、完整计划、每条 SQL 执行、有限结果报告
外发，互不替代。Agent 每任务最多6次模型请求，并共享原有会话请求预算。

基于 Python、Streamlit、Pandas 和 DuckDB 的数据分析项目。支持文件上传与概况、安全只读 SQL、可选的单次 LLM 分析及受控多步骤 Agent。模型服务由用户自行配置并逐步授权；不自动启用、购买或订阅任何服务。未开发无限自主执行、图表生成或报告导出。

V3.1 完善云端接口兼容、实际 Token 用量与耗时记录、请求次数控制、模拟数据 SQL 结果评估及 GitHub 发布准备。**代码具备真实 HTTP 调用路径，但本次未开启真实云端冒烟，不能据此声称云端模型验收通过。**

默认云端配置现为 **DeepSeek 官方接口 + `deepseek-flash`**，保留 Gemini 和其他 OpenAI 兼容端点。默认选择非思考模式生成结构化 SQL；没有 API Key 时 AI 功能仍不启用。已有 `.env` 显式配置不会自动覆盖，也不会把原 Gemini 密钥转发给新的提供商；切换实际使用的服务时，请在本地同时替换密钥、Base URL 和模型。

## GitHub 开源发布准备（README 旧版原文）

许可：[MIT LICENSE](../LICENSE)。仓库描述、Topics、发布范围及审核说明见 [docs/RELEASE.md](RELEASE.md)。只读安全检查：

```powershell
.\.venv\Scripts\python.exe scripts/audit_release.py
```

DataPilot 使用独立 Git 仓库，发布范围仅为本项目。发布前用 `git rev-parse --show-toplevel` 确认根目录为 DataPilot，并核对 Git 候选文件。扫描脚本检查候选文本、所有可达历史文本和提交元数据，不打印匹配值；已识别的二进制文件列入跳过清单，需人工检查内容及元数据。出现风险或未完成检查时停止发布。本轮仅整理发布材料，不执行提交、推送或远程操作。

`.env`、虚拟环境、日志、缓存、真实 CSV/XLSX 等被忽略，仅虚构演示 CSV 为明确例外；启发式扫描不能保证识别所有凭据和个人数据，且 ignore 规则不能撤销历史。确认问题前不要公开发布。

首次公开发布整理的离线验证为241 passed、2 skipped、220 subtests passed，新增6项
发布扫描器测试；不替代前述V4.1既有验收记录。仍有1项Low：字段名显示可能混淆
安全标记，本轮未修复。候选文件扫描、二进制人工复核及限制见发布说明。

## README「测试」章节的阶段记录（原文，迁移前）

也可使用 pytest 运行同一套测试（测试工具不属于应用运行依赖）：

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
Remove-Item Env:DATAPILOT_LIVE_API -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -q
```

配置字段回归修复后，全量 pytest 为168项通过、2项真实 API 测试跳过。
页面指纹统一使用真实字段 `token_parameter`，新增真实 `LLMConfig` 缺失派生属性
时的页面初始化及配置变化失效测试；不改变 DeepSeek 的实际请求参数转换。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试通过内存构造的样例覆盖中文 CSV、编码与分隔符、Excel 多工作表和空表、数据类型与缺失率、仅表头、损坏文件、空文件、超限文件、格式错误，以及界面初始状态、成功统计和错误提示。界面测试使用 Streamlit AppTest，并模拟上传返回值；实际浏览器文件选择仍建议按以下步骤手动验收：

- 上传正常 CSV，核对预览、行列数及缺失值。
- 上传含多个工作表的 XLSX，切换工作表并核对数据变化。
- 上传空文件、改名为 XLSX 的文本、字段数量不一致的 CSV，确认显示错误且无旧统计。
- 上传仅表头文件，确认显示 0 行和提示。
- 在 SQL 区域载入并执行示例，确认返回行数与结果；尝试 DROP、文件读取查询，确认被拒绝。
- 切换文件或工作表，确认旧查询结果消失，示例字段与当前数据匹配。

新增 SQL 测试覆盖正常聚合、分组、排序、过滤、中文及含引号字段、非法/嵌套 SQL、SQL 注释、多语句、文件/网络访问、配置锁定、结果截断、结果及输入大小、真实高开销查询超时、DuckDB 内存超限、操作系统真实内存超限、进程回收及错误后恢复。直接连接安全测试绕过 AST 验证，核实 DuckDB 自身仍会拒绝文件访问、写文件和 ATTACH。

第三阶段测试全用 Mock LLM/HTTP，覆盖正常草案、非法 SQL、错误字段、JSON 异常、超时、认证失败、未确认不调用 API、默认只发送元数据、单独结果授权、发送大小限制、事实引用/极值核验、页面重跑不重复调用、数据或问题变化后旧状态失效，以及执行失败不解释。无需 .env 或真实 API Key。

## 阶段基线验证（原文，2026-11-09 起）

### 第一阶段基线验证（2026-11-09）

- Python 3.12.14；Streamlit 1.67.0、Pandas 2.3.3、openpyxl 3.1.5。
- `unittest`：10 项测试全部通过，包含界面中的 Excel 工作表切换。
- `pip check`：未发现依赖冲突；`compileall`：语法检查通过。
- 本地服务启动成功，`/_stcore/health` 返回 `ok`；确认监听 `127.0.0.1`、使用统计关闭、上传限制为 20 MB。
- AppTest 的 `missing ScriptRunContext` 为测试模式提示，未导致测试失败。未执行真实浏览器文件选择操作。

### 第二阶段验证（2026-11-09）

- 保留第一阶段测试；增加 SQL 安全、资源限制和界面交互测试。
- `unittest`：27 项测试全部通过（最终运行约 26 秒）；`pip check` 和语法检查通过。
- 现有本地服务健康检查返回 `ok`；SQL 交互使用 AppTest 验证，未执行真实浏览器上传验收。
- 新增依赖固定为 DuckDB 2.0.0、SQLGlot 30.30.0；升级这两项后应完整重跑安全测试。
- 测试覆盖真实超时终止、进程崩溃回收、操作系统超限内存分配、DuckDB 内存超限，以及直接绕过 AST 时的文件/网络访问权限拒绝。

### 第三阶段验证（2026-11-09）

- 开始修改前重跑原有 27 项测试，全部通过；保留所有原有测试及 SQL 安全配置。
- 最终全量测试：56 项全部通过，耗时约 31 秒（原有 27 项 + 新增 29 项）。
- 新增 Mock LLM/HTTP 和 Streamlit 授权流程测试；不使用真实 API Key，不调用真实模型。
- `pip check`、`compileall` 通过；本地服务健康检查返回 `ok`。
- 确认 `.env` 被 Git 忽略、空白 `.env.example` 可以提交。没有创建含真实凭据的配置文件。

### V3.1 验证（2026-11-09）

- 修改前重跑原有 56 项测试，全部通过。原有功能和 SQL 白名单保持兼容。
- 全量共 94 项：92 项通过，2 项真实 API 冒烟默认跳过；完整运行约 48 秒。
- `pip check`、`compileall` 和本地服务健康检查通过。
- 新增 20 个问题的离线评估及零工时/空地点/错误均值专项结果测试；真实 API 测试独立且默认跳过。
- 本次未开启云端测试，不声称真实模型验收通过；没有真实 Token 消耗数值可报告。
- 当时未执行发布；当前发布准备以 DataPilot 独立仓库的最新候选文件检查为准，见发布说明。

### 默认提供商切换为 DeepSeek（2026-11-09）

- 保留通用 Provider 与 Gemini，默认配置和模板使用官方 DeepSeek、`deepseek-flash`、JSON 输出及显式非思考模式。
- 新增 DeepSeek 专用 Mock 请求/响应测试，验证 `max_tokens`、空白/截断响应、用量、预算、授权及 Gemini 回归兼容。
- 最终全量回归共 112 项：110 项通过，2 项真实 API 测试显式跳过；新增 DeepSeek 12 项全部通过。依赖和语法检查通过。
- 未修改用户 `.env`、SQL 安全规则或三次确认；未发起真实模型请求，未充值或发布 GitHub。

## 下一步建议（README 旧版原文）

等待用户确认后，用虚构示例数据进行一次小规模真实 Agent 验收，逐一审核规划外发、
完整计划、每条 SQL 及可选报告外发。正常三步需要四次模型请求，带报告为五次；
不自动重试或批量调用。具体步骤见 [Beta 手动验收](AGENT_BETA.md)。

## 记录待核对

- Beta 验收数字口径不一致：顶部原文写“全量168项测试，166项通过、2项真实 API 测试跳过”，「测试」章节原文写“配置字段回归修复后，全量 pytest 为168项通过、2项真实 API 测试跳过”。前者合计 168 项，后者合计 170 项。两条均按原样保留，未合并，需按当时完整测试输出核对。
- V4.1 离线验收为 235 passed，发布准备轮另有 241 passed，属于不同阶段的不同运行，不互相替代。
- 用户提供的 V4.0 真实 Agent 验收记录（见 V4_0_1_ACCEPTANCE.md）本轮未复核，不等于当前版本已重新完成真实云端验收。
