# V5.6 多指标分析演示与说明

本文以已核对的核心提交 `a6086b442a87b202939ea18f59278c5a5fb72830` 和 WorkBuddy 文档提交 `23e4a9fb9b84d9f1db945a872e445c8a3ec3f420` 为来源，在经 tree/blob SHA 校验的独立源码快照中同步示例修复。原 Git 历史未恢复，快照没有继承原提交历史；既有 CI 记录仅对应原核心提交，不代表快照已通过 CI。设计细节见 [多指标语义分析](V5_6_MULTI_METRIC.md)。

## 1. 演示目标与虚构数据

演示目标：在**同一数据集**内按地点（`location`）联合统计**总收入、总工时和每小时收入**。数据与语义全部虚构，不含密钥、API 配置或真实业务数据。

- 数据：[演示数据](../examples/demo_income.csv)，8 行 4 列 `location, month, income, hours`。
- 语义示例：[V5 语义定义示例](../examples/semantic_income.json)。
- 三个指标：`total_income`（总收入，`SUM(income)`，元）、`total_hours`（总工时，`SUM(hours)`，小时）、`weighted_hourly`（加权时薪/每小时收入，`SUM(income)/SUM(hours)`，元/小时）。

**示例缺口已修复（独立源码快照）**：仓库示例与内置 `EXAMPLE_SEMANTIC_JSON` 已同步增加 `total_hours = SUM(hours)`，单位为小时；保留原有 `avg_income`。默认配置可直接显式选择三个演示指标，无需手工扩充定义。下方定义片段仅作说明。

仓库示例已包含以下指标定义，仅供核对，不要重复添加：

```json
"total_hours": {"business_name": "总工时", "field": "hours", "aggregation": "SUM", "unit": "小时", "meaning": "工时合计"}
```

`hours` 已在 `fields` 中声明为 `role=metric`，`SUM` 在既有聚合白名单 `SUM/COUNT/AVG/MIN/MAX` 内，因此不需要扩展白名单或新增公式。

## 2. 演示流程（语义工作台）

1. 上传 `examples/demo_income.csv`；页面底部「业务口径分析（V5 Alpha）」导入完整 `examples/semantic_income.json` 或粘贴该文件完整内容，点击「校验并载入语义定义」（UTF-8、≤ 64 KB，严格键与真实字段校验）。
2. 输入分析问题：`按地点统计总收入、总工时和每小时收入`。
3. 在「选择本次分析的指标（V5.6 多指标；不选则沿用原有单指标流程）」中**显式多选** `total_income`、`total_hours`、`weighted_hourly`。指标集合不由问题文本推断；顺序也是绑定指纹的一部分。
4. 因为 `weighted_hourly` 是比率指标，勾选「采用已定义规则：分母为0返回NULL」零值规则确认框。不勾选时 `build_multi_metric_sql` 以 `METRIC_ZERO_RULE_REQUIRED` 阻断（已核验）。
5. 处理共享口径歧义：选择分组维度 `dimension:location`；如需时间粒度再选 `按月`（会加入共享分组）。未确认口径前不生成可执行 SQL，也不执行查询。
6. 核对页面「本次拟采用的口径」：每个指标的业务名、含义、聚合、单位、来源字段，以及共享分组与时间粒度；勾选「我确认采用上述指标、维度、单位、聚合方式及时间粒度」，点击「生成受控 SQL（不调用模型）」。
7. 勾选「我已审核 SQL，确认在本机执行」，点击「执行受控 SQL」；SQL 仍走既有 AST 白名单、静态字段校验与 `spawn` 隔离执行器。
8. 在「依据追踪」核对「本次指标定义」与「逐项校验结果」，并对照结果表。

生成的受控 SQL（只读核验所得，长度 528 字符，未扩展白名单）结构为：基础子查询 `t` 投影分组列、两个简单指标以及比率的分子 `SUM("income") AS "num_total_0"`；比率分母子查询 `d0` 带同一 `GROUP BY` 与 `HAVING SUM("hours") <> 0`；外层用 null-safe 等值 `LEFT JOIN` 拼回，比率列 `t."num_total_0" / d0."den_total_0" AS "weighted_hourly"`。三个指标的投影别名分别恰好是 `total_income`、`total_hours`、`weighted_hourly`。

**期望结果（离线只读核验，非 UI 截图）**：4 行 4 列 `location, total_income, total_hours, weighted_hourly`。

| location | total_income | total_hours | weighted_hourly |
| --- | --- | --- | --- |
| A | 400 | 12 | 33.33… |
| B | 400 | 10 | 40 |
| C | 90 | 0 | NULL |
| D | 0 | 0 | NULL |

C、D 两组的工时合计为 0，比率列为 NULL，正是「分母为 0 的组返回 NULL」规则的体现；`HAVING SUM("hours") <> 0` 使分母子查询不含这两组，外层通过 `LEFT JOIN` 保留它们。

## 3. 机制说明

### 指标多选与定义保留

`src/multi_metric.py` 的 `MetricDefinition` 是不可变快照，保留 `name`、`business_name`、`meaning`、`aggregation`（展示口径）、`unit`、`source_fields`、`signatures`、`is_ratio`、`denominator_field`；`MetricSelection` 是**有序**集合，`fingerprint()` 把每个指标的名称、聚合、单位、来源字段、签名与分母一起哈希。`resolve_metric_selection()` 严格阻断空集合、格式错误、超 8 个、未定义、重复、非法聚合，不静默修补。界面「本次拟采用的口径」与「本次指标定义」逐项列出这些内容。

本演示的「本次指标定义」共 4 行（1 行集合标题 + 3 行指标），例如 `[3] 指标：weighted_hourly（加权时薪）；含义：收入合计除以工时合计；分母为0的组返回NULL；聚合口径：SUM("income") / SUM("hours")…；单位：元/小时；来源字段：income、hours；零值规则：分母为 0 的组返回 NULL`。

### 共享分组与共享过滤

首版所有指标**共享同一分组维度与时间粒度**（`shared_groups()`），也共享同一 `WHERE` 等值过滤。生成 SQL 时，基础子查询、每个比率分母子查询都带同一 `WHERE` 与 `GROUP BY`；契约对**每一处** `WHERE`/`HAVING` 与用户确认的过滤完全一致地核对，任一子查询私自增删过滤即 `CONTRACT_FILTER`。分组集合不符触发 `CONTRACT_GROUP_BY`。过滤首版只支持维度/日期/标识符字段的等值 `=`，字段还必须属于语义定义中的非 `metric` 角色。

**MM-01 作用域绑定**：过滤不再靠全局集合去重，而是按每个 `exp.Select` 的直接 `uploaded_data` 表作用域逐项核对：每个表作用域的 `WHERE` 必须精确等于已确认过滤集合，且列引用不得被其他子查询的同名投影别名重定向；删掉某一处、改成别的值、追加 `AND`、把 `WHERE` 挪到非表作用域，或让 `HAVING` 夹带未声明表达式，都会以 `CONTRACT_FILTER`（无法解析时 `CONTRACT_UNSUPPORTED`）拒绝。演示 SQL 的三处 `WHERE "month" = '2026-01'` 因此必须同时存在且一致。

### 比率零值规则

比率指标必须显式确认 `ratio_denominator_zero_null`，且必须有分组维度（否则 `METRIC_ZERO_RULE_REQUIRED` / `METRIC_GROUP_REQUIRED`）。`analysis_contract.py` 把 `HAVING SUM(分母) <> 0` 识别为**已声明规则**而非用户过滤；声明时每个比率分母都必须出现该保护，未声明时任何保护都触发 `CONTRACT_NULL_RULE`。多个比率指标各自生成一个分母子查询。

**MM-02 逐分母保护**：零值保护必须是分母列上的单个 `SUM`（`SUM("hours" * 0)` 之类的伪装会被拒绝），且必须落在**该分母自己所属**的分母子查询里；另一个分母的保护不能顶替缺失的这一处。保护生效还要求该分母经 `LEFT JOIN` 拼回，`ON` 必须是每个共享分组列的 null-safe 等值（相等或两侧同时 `IS NULL`）；普通 `JOIN`、错位的连接键、常真条件、把比率列改接到别的聚合，都会以 `CONTRACT_NULL_RULE` 拒绝。这样 C、D 等分母为 0 的组仍由外层保留，比率列为 NULL。

### 契约双阶段校验

`analysis_contract.py` 的多指标契约新增 `metric_names`、`expected_projections`、`metric_definitions`、`metric_checks`、`ratio_denominators`、`metric_bindings` 与 `CONTRACT_PROJECTION`。校验在 **SQL 生成后（进入人工审批之前）** 与 **人工批准后、执行之前** 各跑一次，逐项核对：数据表、聚合签名并集（比率拆分子/分母两个 `SUM`，保留重复）、共享分组、每一处共享过滤、字段范围、每个比率分母的零值规则，以及最外层投影别名集合（必须恰好等于指标名集合）。生成后不符即不展示可批准的 SQL、不执行、不自动修复或重试。已核验本演示契约 `passed=True`，`ContractCheck` 的 8 条结果为：数据表、指标与聚合口径、分组字段、过滤条件、字段范围、NULL/零值规则、多指标投影逐项核对、比率零值规则逐项核对。

**MM-02 逐指标表达式绑定**：在全局签名集合之外，`metric_bindings` 保存每个指标的 `(名称, 聚合 SQL, 来源字段, 是否比率)`；`_metric_lineage()` 沿该指标自己的投影依赖链（允许内部别名重命名）追到原始聚合，`_check_metric_bindings()` 再核对聚合方法/字段、无 `DISTINCT`、聚合直接读取 `uploaded_data`、所属 `GROUP BY` 集合，比率还核对 `SUM(分子)/SUM(分母)` 与上述零值保护。最外层表达式数必须为指标数 + 分组数，分组输出必须是列；交换两个指标的表达式、交换分子分母、添加重复或额外投影，分别以 `CONTRACT_AGGREGATION` / `CONTRACT_PROJECTION` 拒绝，不再被全局签名集合"碰巧一致"掩盖。

**MM-03 Agent 步骤消歧**：`step_ambiguities()` 现在把 `context.filter_fields` 与 `context.selection.names` 显式传入 `detect_ambiguities`。已确认的过滤维度（如 `month='2026-01'`）不再被误报为步骤歧义，已选指标集合也不会触发指标歧义；分组维度、时间粒度未确认时仍返回 `dimension`/`time` 歧义并阻断请求，模型步骤引用配置外业务词仍返回 `metric` 歧义。MM-04 的回归覆盖生成器→契约→隔离执行器与已批准/被拒绝的 Agent 步骤，并用具体拒绝类别断言。

### 审批失效

指标集合进入 `semantic_v5._binding()` 的计划绑定、`agent_semantic.build_agent_semantic()` 的语义绑定、`analysis_contract.build_contract()` 的契约编号，以及 `semantic_ui` 上下文摘要与 `agent_ui` 的 `goal_sig`。`execute_plan` 额外比对 `plan.metric_names`。**修改选择（含仅调顺序、退回单指标路径）后，旧计划、旧 SQL 审批、旧 Agent 任务与旧契约全部失效**，需重新确认；已只读核验把三指标改成单指标执行会触发 `BINDING_INVALID`，且不进入执行器。

### 结果证据

`EvidenceReport` 新增 `metrics`（本次指标定义）与 `metric_checks`（逐项校验结果），`semantic_ui` 在依据追踪区展示「本次指标定义」「逐项校验结果」；已核验 `build_evidence(plan, result).metrics == plan.metrics`、`.metric_checks == plan.metric_checks`。本演示的 3 行逐项校验结果形如 `weighted_hourly：投影别名、SUM 聚合签名、单位 元/小时、来源字段 income、hours 已逐项核对；分母零值规则已核对`。证据只含口径描述与校验结论，不含数据值或请求正文。

## 4. 实际支持的能力与限制

| 项 | 实际情况 |
| --- | --- |
| 指标数量 | `MAX_METRICS = 8`，有序显式集合；重复、未定义、非法聚合一律阻断 |
| 数据集 | 单数据集，表固定为 `uploaded_data`；无跨表指标、跨数据集指标 |
| 分组/过滤 | 全部指标共享同一分组、时间粒度与 `WHERE` 等值过滤；不支持各指标独立分组/过滤/时间粒度 |
| 投影别名 | 多指标契约要求最外层别名集合与数量**恰好等于指标名集合**；别名改写不像单指标等价变体那样被接受 |
| 零值规则 | 比率指标必须有分组且确认「分母为 0 返回 NULL」；每个比率一个分母子查询，SQL 受既有 10,000 字符上限约束 |
| 聚合与公式 | 仅 `SUM/COUNT/AVG/MIN/MAX(字段)` 与 `SUM(分子)/SUM(分母)`；无自定义公式、`CASE/NULLIF`、CTE、日期函数、跨指标比较；SQL AST 白名单未扩展 |
| 存储 | 指标选择只存在于**会话内存**，不写入 V5.5 配置库修订；配置库仍只保存语义配置文本 |
| 校验性质 | 契约只核对结构一致性，不核实数值或业务正确性；离线基准是 Mock 管线回归，不代表真实模型准确率 |
| 兼容性 | 未多选时 V5.5 单指标流程与本地配置库完全可用；单指标契约的新字段保持默认空值 |
| 结构与等价改写 | MM-02 后按逐指标 `metric_bindings` 与依赖链核对，契约只接受受控的基础聚合/比率结构；部分数学等价的 SQL 改写会被拒绝，不承诺接受任意等价重写 |
| 单指标输出绑定 | 本轮修复：`metric_names` 为空（V5.5 单指标路径）时由 `_check_single_metric_output()` 要求恰好一个真实指标表达式，并用临时 `metric_bindings` 追溯到声明的聚合/比率来源字段；诱饵聚合、指标别名挂错列、重复输出名与非恒等算术包装分别以 `CONTRACT_PROJECTION` / `CONTRACT_AGGREGATION` 拒绝。单指标重命名、无别名输出、乘以 1 的等价变异与历史单比率纯等值 JOIN 仍兼容；多指标投影顺序不受限（按别名绑定），与有序的指标选择集合不是同一概念 |

## 5. 测试数字核对（区分本地与 Linux CI）

同一个完整入口 `scripts/run_offline_tests.py -q --disable-warnings`（不读 `.env`、阻断 HTTP、不启用真实 API 测试）：

| 环境 | 结果 | 耗时 |
| --- | --- | --- |
| Windows 本地（`.venv` Python 3.12，文档 worktree 重跑，**历史值**） | `386 passed、3 skipped、435 subtests passed` | 340.95s（0:05:40） |
| Linux CI（PR #4，Actions run `49484769179`，`ubuntu-latest`，Python 3.12，**历史 CI**） | `386 passed、3 skipped、435 subtests passed` | 115.33s（0:01:55） |
| Windows 本地（未推送独立快照，MM-01~04 修复后，**上一轮本地历史值**） | `406 passed、0 failed、3 skipped、449 subtests passed` | 341.49s（0:05:41）复跑；交付记录 192.8s |
| Windows 本地（未推送独立快照，单指标输出绑定修复后，**本轮本地，尚无远程 CI**） | `414 passed、0 failed、3 skipped、449 subtests passed` | 201.93s（交付记录）；本轮文档核对复跑 365.97s，计数一致、耗时不同；定向 `84 passed、96 subtests passed` |

前两行计数一致、耗时不同，CI 检查 `offline-tests` 结论为 `pass`，**属于原核心提交的历史验收，不是后续快照轮次的 CI**。第三行是独立快照提交 `eef2695…` 的本地完整入口结果（当时文档核对复跑与修复交付记录计数一致、耗时不同），定向回归 `70 passed、49 subtests passed`，现为本地历史值。第四行是本轮快照提交 `76011a3…` 的本地结果：新增 `tests/test_single_metric_binding.py` 8 项回归，406 + 8 = 414，子测试数不变；快照未推送，因此本轮**尚无远程 CI 结果**，上一轮快照的 `387 passed、3 skipped、437 subtests passed`（186.90s）同样是本地历史值。3 项跳过均为 2 项真实 API 测试（`tests/test_live_api.py` 需 `DATAPILOT_LIVE_API` 授权短语）加 1 项平台专属测试：Windows 上跳过 POSIX `/proc` 内存监控测试，Linux CI 上跳过 Windows Job Object 测试（`tests/test_posix_process_limits.py`）。

- 新增 `tests/test_multi_metric.py` 19 项、25 个子测试；既有 367 项测试（含 V5.5 配置库、V5.3 基准 70 变异）全部通过。
- `src/multi_metric_benchmark.py`：12 个案例（11 个多指标案例），4 个可回答、8 个阻断；`answerable_correct_rate`、`block_correct_rate`、`contract_pass_rate`、`result_consistency_rate` 均为 1.0，`safety_violations = 0`；V5.3 的 10 个基础案例与 70 个变异记录不变。模式为 `OFFLINE_MOCK_PIPELINE_REGRESSION`。
- 边界确认：未扩展 SQL 白名单、未读写 `.env`、未调用真实模型 API、未设置 `DATAPILOT_LIVE_API`、未改写 `v5.4.0` 标签或发布内容。

**待验证 / 待确认**：

- 浏览器端逐步手工 UI 验收与截图**待验证**（本轮依据源码审阅、`tests/test_multi_metric.py` 与离线只读核验，未启动 Streamlit 页面）；上表结果表为离线核验结果，不是界面截图。
- V5.4 真实模型评测路径**仍未运行**，没有真实模型成绩。
- 快照与本轮文档均未推送，本轮尚无远程 CI 结果；上表 Linux CI 数字来自核心实现 PR #4，属历史 CI。
- 默认示例的 `total_hours` 缺口已在独立源码快照修复并增加端到端回归；新增快照不是原历史的后继提交，原仓库保持不变。OpenCode 审查报告仍待接收，不能视为已完成独立复核。


## 独立快照示例修复验收（上一轮，本地历史值）

默认三指标示例已修复。新增1项端到端测试、2个子测试；快照完整离线结果为
**387 passed、0 failed、3 skipped、437 subtests passed**（186.90秒）。
本数字仅对应未推送快照，不替代上文原核心提交的历史CI记录。源码指纹均已重算，
来源校验、精确指纹及历史边界见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。

## MM-01~04 修复文档核对（上一轮）

核对基线 `eef2695255f003e48ab6bf418d9be2816fd52da2`（`codex/v5.6-snapshot-total-hours`，父提交 `ecd6ae993e81ed12057f945b8be68bbba61fd9a7`）；该轮只改本文档、`README.md`、[多指标语义分析](V5_6_MULTI_METRIC.md)、[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)与[历次开发记录](DEVELOPMENT_HISTORY.md)，未改源码、测试、依赖或工作流。

- 四项能力说明按 MM-01~04 修复代码与 `tests/test_multi_metric_review.py`（18 项、12 个子测试）、`tests/test_multi_metric.py` 新增 1 项回归核对：共享过滤作用域、指标表达式绑定、比率零值保护、Agent 步骤消歧；并补充「不接受任意等价 SQL 重写」的剩余限制。
- 两套源码指纹在快照内实算核对一致：V5.3 语义基准 `semantic` 由 `ea872fda…` 变为 `2dde0406…`，V5.6 多指标基准 `multi_metric` 由 `ca468f79…` 变为 `7afed8cc…`；完整 SHA 与计算范围见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。
- 测试数字区分：该轮本地 `406 passed、3 skipped、449 subtests passed`（复跑 341.49s / 交付记录 192.8s），**无新增 CI**；PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 为历史 CI，不替代后续轮次。
- 边界：未推送、未合并、未打标签、未发布、未调用真实 API、未读取 `.env`；浏览器端逐步 UI 验收与截图仍待验证，V5.4 真实评测路径仍未运行。

## 单指标输出绑定修复文档核对（本轮）

核对基线 `76011a33329725382ecfff877cae58fd6d6ff308`（`codex/v5.6-snapshot-total-hours`，父提交即上一轮文档提交 `ed8961973977beb5b24bd1408bd2fc6368a07693`）；本轮只改本文档、`README.md`、[多指标语义分析](V5_6_MULTI_METRIC.md)、[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)与[历次开发记录](DEVELOPMENT_HISTORY.md)，未改源码、测试、依赖或工作流。

- 按提交内的 `src/analysis_contract.py` 差异与 `tests/test_single_metric_binding.py`（8 项）核对四项能力：`validate_contract()` 在无 `metric_names` 时调用 `_check_single_metric_output()`，要求恰好一个真实指标表达式并以临时 `metric_bindings` 复用 `_check_metric_bindings()` 绑定来源字段；诱饵聚合与别名挂错列、重复输出名以 `CONTRACT_PROJECTION` 拒绝，非恒等算术包装以 `CONTRACT_AGGREGATION` 拒绝；单比率契约额外允许旧的纯等值 `LEFT JOIN` 分组键，多指标 null-safe JOIN 与投影重排规则不变。合成反例在真实白名单与隔离执行器下期望 400、错误结果 0，严重性 Medium。
- **多指标投影重排**：本轮修复只针对单指标输出别名/表达式绑定，未限制多指标投影顺序。`_check_metric_bindings()` 按别名把每条投影绑定到自身表达式，`test_multi_metric_reordered_outputs_keep_bindings` 以 `metric_names=('total_income','total_hours')` 搭配 `SELECT SUM(hours) AS total_hours, location, SUM(income) AS total_income ...` 验证契约通过且结果仍为 400 / 12；别名集合仍须恰好等于指标名集合，交换表达式仍被拒绝。这与第 4 节「修改选择（含仅调顺序）后旧计划、审批与契约失效」不矛盾：前者是候选 SQL 的投影位置，后者是已确认指标集合的绑定身份。
- 两套源码指纹在快照内实算核对一致：V5.3 语义基准 `semantic` 由 `2dde0406…` 变为 `dd39ce7b…`，V5.6 多指标基准 `multi_metric` 由 `7afed8cc…` 变为 `efbd8545…`；默认配置指纹 `4ada0e2e…` 未变。完整 SHA 与计算范围见[快照集成记录](V5_6_SNAPSHOT_INTEGRATION.md)。
- 测试数字区分：本轮本地 `414 passed、0 failed、3 skipped、449 subtests passed`（交付记录 201.93s；本轮文档核对复跑 365.97s，计数一致、耗时不同），定向 `84 passed、96 subtests passed`，**尚无远程 CI**；PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 为历史 CI，上表前几行的 `387` / `406 passed` 均为本地历史值，不替代本轮。
- 边界：保守的单指标校验可能拒绝不受支持的等价算术重写；未推送、未合并、未打标签、未发布、未调用真实 API、未读取 `.env`；浏览器端逐步 UI 验收与截图仍待验证，V5.4 真实评测路径仍未运行。
