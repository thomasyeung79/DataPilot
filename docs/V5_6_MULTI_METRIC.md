# V5.6 多指标语义分析

本阶段在同一数据集内支持**显式选择多个已定义指标**做联合分析，例如「按区域统计总收入、总工时和每小时收入」。所有指标共享同一分组维度和过滤条件；每个指标的聚合方式、单位与来源字段都保留在契约与结果证据里，逐项核对。

V5.6 是纯离线增量：不读取真实 `.env`、不调用真实模型 API、不设置 `DATAPILOT_LIVE_API`、不扩展 SQL AST 白名单、不改写 `v5.4.0` 标签或发布内容。V5.5 的单指标流程与本地语义配置库完全保留。用虚构数据逐步演示「总收入、总工时、每小时收入」及机制说明见 [V5.6 多指标分析演示与说明](V5_6_MULTI_METRIC_ANALYSIS.md)。

## 边界

- 首版只支持**单数据集**、**共享分组**、**共享过滤条件**；不引入跨表指标、跨指标比较或任意公式。
- 指标集合必须由用户在界面显式选择，不由问题文本推断、不自动补全。
- 简单指标沿用 `SUM/COUNT/AVG/MIN/MAX(字段)`；比率指标复用 V5 已有的 `SUM(分子)/SUM(分母)` 子查询模板与 `HAVING SUM(分母) <> 0` 分母非零保护，零值规则必须显式确认。
- 保留人工审批、隔离进程执行与分析契约的**双阶段校验**（SQL 生成后一次、执行前一次）。
- 不读写 `.env`，不创建真实 Provider，不启用真实 API 开关。

## 指标集合与定义

`src/multi_metric.py` 是纯服务层，不连接 Streamlit、不访问数据行：

- `MetricDefinition`：单个指标的不可变快照，包含 `name`、`business_name`、`meaning`、`aggregation`（展示口径）、`unit`、`source_fields`、`signatures`（契约聚合签名）、`is_ratio` 与 `denominator_field`。
- `MetricSelection`：一次显式选择的**有序**集合；`fingerprint()` 把每个指标的名称、聚合、单位、来源字段与签名一起哈希，成员或顺序变化都会产生新指纹。
- `resolve_metric_selection()` 复用 `parse_semantic_config` 已校验的配置，只做严格解析，不静默修补。

| 阻断类别 | 触发条件 |
| --- | --- |
| `METRIC_SELECTION_EMPTY` | 未选择任何指标 |
| `METRIC_SELECTION_FORMAT` | 选择不是名称列表、名称非文本 |
| `METRIC_SELECTION_TOO_MANY` | 超过 `MAX_METRICS`（8）个指标 |
| `METRIC_SELECTION_UNDEFINED` | 指标未在语义配置中定义 |
| `METRIC_SELECTION_DUPLICATE` | 指标重复选择 |
| `METRIC_AGGREGATION_INVALID` | 聚合方式不在既有白名单内 |
| `METRIC_SELECTION_CONFLICT` | 显式集合与单指标 `metric:` 选择冲突 |
| `METRIC_GROUP_REQUIRED` | 比率指标没有分组维度 |
| `METRIC_ZERO_RULE_REQUIRED` | 比率指标未确认分母零值规则 |

`MetricSelection.describe()` 输出每个指标的定义，`checks()` 输出每个指标的逐项校验结果（投影别名、聚合签名、单位、来源字段、分母零值规则），供界面和结果证据展示。

## SQL 生成（不扩展白名单）

`build_multi_metric_sql()` 生成共享分组/过滤的受控 SELECT，随后仍经过既有 `validate_proposal_sql` 与分析契约：

1. **全部为简单指标**：单条 `SELECT`，分组列 + 每个指标一个 `AGG("字段") AS "指标名"`，有分组时追加 `GROUP BY`。
2. **包含比率指标**：基础子查询 `t` 投影分组列、所有简单指标、每个比率指标的分子 `SUM`；每个比率指标一个分母子查询 `d0/d1/...`，带同一 `WHERE` 与 `HAVING SUM(分母) <> 0`；外层用 null-safe 等值 `LEFT JOIN` 拼回，比率列为 `分子 / 分母 AS "指标名"`。
3. 所有子查询共享同一 `WHERE` 与 `GROUP BY`；比率子查询的 `HAVING` 是**已声明的零值规则**，不计入用户过滤条件。

只用既有白名单节点（`Select`/`Subquery`/`Join`/`Div`/`And`/`Or`/`EQ`/`NEQ`/`Is`/`Null`/`Sum` 等），没有 `CASE`、`NULLIF`、CTE 或新函数。

## 契约逐项核对

`src/analysis_contract.py` 在多指标契约上新增 `metric_names`、`expected_projections`、`metric_definitions`、`metric_checks`、`ratio_denominators` 五个字段（单指标契约保持默认空值，行为与 V5.5 一致）：

| 核对项 | 实现 |
| --- | --- |
| 投影 | 仅多指标契约启用：最外层 `SELECT` 的别名集合与数量必须恰好等于指标名集合，最外层表达式数恰为指标数 + 分组数且分组输出必须是列；缺项/多项/改名触发 `CONTRACT_PROJECTION` |
| 聚合 | `expected_aggregations` 为各指标签名**并集且保留重复**；与候选 SQL 全部非 HAVING 聚合签名排序后逐项比较，比率指标拆成分子/分母两个 `SUM`；MM-02 后另由 `metric_bindings` 沿每条投影自己的依赖链核对 |
| 分组 | 所有 `GROUP BY` 的字段集合必须等于共享分组集合，错误分组触发 `CONTRACT_GROUP_BY`（含脱敏结构化诊断） |
| 过滤 | **按每个 `exp.Select` 的直接 `uploaded_data` 作用域独立核对**：每个作用域的 `WHERE` 必须与用户确认的等值过滤集合完全一致，且只能引用该作用域原始表列（不被其他子查询的同名投影别名重定向）；缺失、多余、改值、追加条件或跨作用域携带 `WHERE`/`HAVING` 均触发 `CONTRACT_FILTER`，无法解析的表达式触发 `CONTRACT_UNSUPPORTED` |
| 零值规则 | 声明规则时**每个比率分母**都必须在自己所属的分母子查询中出现 `SUM(分母) <> 0` 保护，且保护必须是单个列上的 `SUM`、不能伪装成其他计算；其他分母的保护不能顶替；未声明则任何保护都触发 `CONTRACT_NULL_RULE` |
| 指标绑定 | MM-02 新增 `metric_bindings`（指标名、聚合 SQL、来源字段、是否比率）；`_metric_lineage()` 沿投影的局部依赖链解析到原始聚合，`_check_metric_bindings()` 核对聚合方法/字段、无 `DISTINCT`、聚合直接读取 `uploaded_data`、分组集合；比率另核对 `SUM(分子)/SUM(分母)`、分母侧独立 `HAVING` 保护、`LEFT JOIN` 在每个共享分组列上的 null-safe 等值键。不符触发 `CONTRACT_AGGREGATION` / `CONTRACT_PROJECTION` / `CONTRACT_GROUP_BY` / `CONTRACT_NULL_RULE` / `CONTRACT_UNSUPPORTED` |

通过时 `ContractCheck.describe()` 追加「多指标投影逐项核对」「比率零值规则逐项核对」两条结果。`AgentSemanticContext` 也带 `MetricSelection`，`describe()` 与外发元数据 `confirmed.metrics` 都会逐项列出指标定义；`validate_sql_against_semantics` 用全部选中指标的签名核对模型候选 SQL。MM-03 后 `step_ambiguities()` 把 `context.filter_fields` 与 `context.selection.names` 显式传入 `detect_ambiguities`：已确认的过滤维度不再被误报为步骤歧义，分组/时间粒度歧义与配置外业务词的阻断仍保留。

## 绑定指纹与失效链

指标集合进入三处指纹：

- `semantic_v5._binding()`：多指标时把有序指标名加入计划绑定；`execute_plan` 额外比对 `plan.metric_names`。
- `agent_semantic.build_agent_semantic()`：把 `selection.fingerprint()` 加入语义绑定；`with_choices()` 重建时保留集合。
- `analysis_contract.build_contract()`：把指标名、分母集合与选择指纹加入 `contract_id`。

界面层把指标集合与零值规则纳入 `semantic_ui` 的上下文摘要与 `agent_ui` 的 `goal_sig`。**修改指标选择（含顺序）后，旧计划、旧 SQL 审批、旧 Agent 任务与旧分析契约全部失效**，必须重新确认；不复用旧审批、不自动重试。

## 界面与结果证据

- 语义工作台在问题下方新增多选「选择本次分析的指标」，不选时完全走 V5.5 单指标流程；含比率指标时另需勾选零值规则确认框。
- 拟采用口径区逐项展示每个指标的业务名、含义、聚合、单位与来源字段，以及共享分组/时间粒度。
- 依据追踪区新增「本次指标定义」「逐项校验结果」两部分；`EvidenceReport.metrics` 与 `metric_checks` 保存这些行。
- Agent 语义区同样提供指标集合多选，纳入绑定签名；没有配置库或多指标选择时原有流程保持可用。

## 离线基准扩展

`src/multi_metric_benchmark.py` 复用 V5.3 的脚本化 Provider、虚构数据、语义绑定、契约双阶段校验与隔离执行器，**新增 12 个案例，其中 11 个是多指标案例**；V5.3 的 10 个基础案例与 70 个变异记录保持原样，原有案例和统计口径保持不变；源码指纹随实现修改重新计算。

可回答案例（4 个）：两个合计指标共享分组、三指标含比率与零值规则、标量两指标共享已确认过滤、单指标通过多指标接口的兼容案例。
阻断案例（8 个）：缺失指标、重复指标、错误聚合、投影不符、错误分组、未确认过滤、比率零值规则未确认、口径歧义未确认。

报告字段只有案例 ID、行为指标与固定类别；`to_json()` 不含 SQL 文本、数据值、请求正文、密钥或路径。基准运行入口为 `run_multi_metric_benchmark()`，离线测试 `tests/test_multi_metric.py` 断言至少 5 个多指标案例、全部行为正确、零安全违规与报告脱敏。

## 离线验收

完整入口 `.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings`：Windows 本地 **386 passed、0 failed、3 skipped、435 subtests passed**（340.95s）；Linux CI（PR #4 `offline-tests`，`ubuntu-latest` / Python 3.12，run `49484769179`）同为 `386 passed、3 skipped、435 subtests passed`（115.33s，`pass`）。计数一致、耗时不同；3 项跳过为 2 项真实 API 测试与 1 项平台专属测试（Windows 跳过 POSIX 内存监控测试，Linux 跳过 Windows Job Object 测试）。新增 `tests/test_multi_metric.py` 19 项、25 个子测试，覆盖正确匹配、缺失/重复/错误聚合、分组错误、过滤错误、投影与零值规则逐项核对、审批失效、绑定指纹变化与单指标兼容。既有 367 项测试（含 V5.5 配置库、V5.3 基准 70 变异）全部通过。

## 已知限制

- 首版最多 8 个指标；共享分组与过滤，不支持每个指标各自的分组、过滤或时间粒度。
- 多指标契约要求投影别名恰好等于指标名；别名改写不像 V5.3 单指标等价变体那样被接受（多指标首版的显式约束）。
- 比率指标必须有分组维度，且必须确认「分母为 0 返回 NULL」；多个比率指标各自生成一个分母子查询，SQL 长度受既有 10,000 字符上限约束。
- 多指标选择只存在于会话内存，不写入 V5.5 配置库修订；配置库仍只保存语义配置文本。
- 聚合签名按集合逐项核对，不核实数值或业务正确性；过滤仍只支持维度/日期/标识符字段的等值 `=`。
- 离线基准是 Mock 管线回归，不代表真实模型准确率；V5.4 真实评测路径仍未运行。


## 独立快照示例修复验收（上一轮，本地历史值）

默认三指标示例已修复。新增1项端到端测试、2个子测试；快照完整离线结果为
**387 passed、0 failed、3 skipped、437 subtests passed**（186.90秒）。
本数字仅对应未推送快照，不替代上文原核心提交的历史CI记录。源码指纹均已重算，
来源校验、精确指纹及历史边界见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。

## MM-01~04 作用域与绑定修复（上一轮快照本地验收，历史值）

对应独立快照提交 `eef2695255f003e48ab6bf418d9be2816fd52da2`，基线 `ecd6ae993e81ed12057f945b8be68bbba61fd9a7`；只在快照历史内修复，不重建原 Git 历史、不推送、不改 SQL 白名单与人工审批链。

- **MM-01 共享过滤作用域**：每个直接读取 `uploaded_data` 的 `SELECT` 各自与已确认过滤集合逐项比对，拒绝缺失、多余、改值、追加条件或经投影别名重定向的源过滤；非表作用域不得夹带 `WHERE`/`HAVING`。
- **MM-02 指标表达式绑定**：契约新增 `metric_bindings`，`_metric_lineage()` / `_check_metric_bindings()` 沿每条投影自己的依赖链核对聚合方式、来源字段、分子/分母、分母侧局部 `HAVING SUM(分母) <> 0`、null-safe `LEFT JOIN` 分组键，并拒绝重复/额外投影；`_is_zero_guard` 收紧为单列 `SUM`，不接受 `SUM("hours" * 0)` 之类的伪装。
- **MM-03 Agent 步骤消歧**：`step_ambiguities()` 传入已确认指标集合与过滤字段，已确认过滤维度不再误报歧义；分组与时间粒度歧义、配置外业务词仍阻断。
- **MM-04 回归**：新增 `tests/test_multi_metric_review.py` 18 项、`tests/test_multi_metric.py` 1 项（合计 19 项方法、12 个子测试），保留失败复现并覆盖生成器→契约→隔离执行器、已批准/被拒绝的 Agent 步骤及具体拒绝类别。

**该轮本地完整入口**：`406 passed、0 failed、3 skipped、449 subtests passed`（当时文档核对复跑 341.49s；修复交付记录 192.8s，计数一致、耗时不同）；定向回归 `70 passed、49 subtests passed`。3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。这是**未推送独立快照的本地结果，当时没有新增 CI**；上文 PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是原核心提交的历史 CI，上一轮快照的 `387 passed、3 skipped、437 subtests passed` 也是本地历史值，均不替代后续轮次。

该轮两套源码指纹在快照内实算核对：V5.3 语义基准 `semantic` 由 `ea872fda…` 变为 `2dde0406…`，V5.6 多指标基准 `multi_metric` 由 `ca468f79…` 变为 `7afed8cc…`；这两个值现为下一轮修复的基线，完整 SHA 与计算范围见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。指纹是代码字节版本标记，不代表模型准确率或 CI 结论。

剩余限制：契约只接受受控的基础聚合/比率结构，部分数学等价的 SQL 改写仍会被拒绝；原 Git 缺失父对象未恢复，该轮快照没有 PR 或 CI 结果；只处理该轮提供的 MM-01~04，其他独立审查发现仍需各自复现。

## 单指标输出表达式绑定修复（本轮快照本地验收）

对应独立快照提交 `76011a33329725382ecfff877cae58fd6d6ff308`，基线 `ed8961973977beb5b24bd1408bd2fc6368a07693`；仍只在快照历史内修复，不重建原 Git 历史、不推送、不改 SQL 白名单与人工审批链。只改 `src/analysis_contract.py`，新增 `tests/test_single_metric_binding.py` 8 项回归。

- **单指标表达式绑定**：`validate_contract()` 在 `metric_names` 为空（V5.5 单指标路径）时调用新增的 `_check_single_metric_output()`：最外层投影必须恰好是已确认分组列加一个真实指标表达式；用 `dataclasses.replace` 把该表达式临时构造成单条 `metric_bindings`，复用 `_check_metric_bindings()` 追溯到声明的聚合/比率来源字段。单指标重命名或无别名输出继续兼容。
- **诱饵聚合拦截**：额外诱饵投影或把指标别名挂到分组列/常量上（`SUM(income) AS discarded, 0 AS total_income`）以 `CONTRACT_PROJECTION` 拒绝；`SUM(income)*0 AS total_income` 等非恒等算术包装以 `CONTRACT_AGGREGATION` 拒绝，既有等价变异只接受乘以恒等元 1。合成反例在真实 SQL 白名单与隔离执行器下期望总收入 400、错误结果 0；严重性为 Medium（业务结果完整性，不是沙箱逃逸或数据外泄）。
- **重复输出名拒绝**：输出名集合出现重复（如 `location AS x, SUM(income) AS x`）以 `CONTRACT_PROJECTION` 拒绝，避免同名列遮蔽真实指标。
- **历史比率兼容**：`_check_metric_bindings()` 在单比率契约下额外允许旧的纯等值 `LEFT JOIN` 分组键，保留历史单比率 JOIN 行为；多指标的 null-safe JOIN 规则不变（投影顺序规则见下条）。
- **多指标投影重排**：本轮修复范围只覆盖单指标输出别名/表达式绑定，并未限制多指标投影顺序；`_check_metric_bindings()` 按别名把每条投影绑定到自身表达式，所以候选 SQL 的投影列顺序可以与显式指标集合的顺序不同。`tests/test_single_metric_binding.py::test_multi_metric_reordered_outputs_keep_bindings` 以 `metric_names=('total_income','total_hours')` 搭配 `SELECT SUM(hours) AS total_hours, location, SUM(income) AS total_income ...` 验证契约仍通过、结果仍为 `total_income=400` 与 `total_hours=12`。这与「`MetricSelection` 有序、成员或顺序变化会使 `fingerprint()` 与契约编号变化」不冲突：变化的是已确认集合的绑定身份，而非候选 SQL 的投影位置；别名集合仍须恰好等于指标名集合，交换两个指标的表达式仍以 `CONTRACT_AGGREGATION` / `CONTRACT_PROJECTION` 拒绝。

**本轮本地完整入口**：`414 passed、0 failed、3 skipped、449 subtests passed`（修复交付记录 201.93s；本轮文档核对复跑 365.97s，计数一致、耗时不同），定向 `84 passed、96 subtests passed`。3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。这是**未推送独立快照的本地结果，本轮尚无远程 CI**；上文 PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是原核心提交的历史 CI，快照集成轮 `387 passed、3 skipped、437 subtests passed` 与上一轮 `406 passed、0 failed、3 skipped、449 subtests passed` 均为本地历史值，均不替代本轮。

两套源码指纹已在快照内实算核对（即 `snapshot-fingerprints.json` 的 `after`）：V5.3 语义基准 `semantic` 由 `2dde0406…` 变为 `dd39ce7b…`，V5.6 多指标基准 `multi_metric` 由 `7afed8cc…` 变为 `efbd8545…`；默认配置指纹 `4ada0e2e…` 未变。完整 SHA 与计算范围见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。指纹是代码字节版本标记，不代表模型准确率或 CI 结论。

剩余限制：保守的单指标校验可能拒绝不受支持的等价算术重写；原 Git 缺失父对象未恢复，本轮快照没有 PR 或 CI 结果；只处理本轮提供的单指标输出绑定问题，其他独立审查发现仍需各自复现。
