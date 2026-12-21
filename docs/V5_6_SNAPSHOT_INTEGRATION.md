# V5.6 独立源码快照集成记录

## 来源与历史边界

来源文档提交：`23e4a9fb9b84d9f1db945a872e445c8a3ec3f420`。
已验证其直接父提交为核心提交 `a6086b442a87b202939ea18f59278c5a5fb72830`。
来源 tree：`4f9f8c3a0fc90c58e6486b6e29dc028a3898a2be`。
导出前核验提交、递归 tree/blob SHA，导出后逐一核验81个文件的blob SHA。
快照包含WorkBuddy交付的README及三份文档；原仓库、分支和worktree保持不变。
这是独立源码快照，任何本地根提交都不继承原Git历史，也不代表原缺失对象已恢复。

## 修复与验证

- 两处默认语义示例同步新增total_hours：SUM(hours)，单位小时，保留原avg_income。
- 三指标回归分别读取真实示例文件和内置JSON，核对一致性、语义解析、显式选择、
  契约校验、独立进程SQL执行及结果。A/B总收入400/400、总工时12/10；
  C/D均保留，工时为0且比率为NULL。修改指标成员/顺序或未经授权时执行器不得调用。
- 多指标专项：20 passed、27 subtests passed。
- 完整离线：387 passed、0 failed、3 skipped、437 subtests passed，186.90秒。
  命令：`..\DataPilot\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings -p no:cacheprovider`。
  借用原项目已安装的Python环境，仅运行快照代码；未安装依赖，不读取真实.env，HTTP已阻断。
- 12个多指标基准案例的行为断言继续通过；原案例数量和数据口径不变。
  V5.3与V5.6基准均将semantic_v5.py纳入源码指纹，故本修复必须重新计算两者。
  指纹是代码字节版本标记，不是模型准确率。

## 上一轮（示例修复）重算指纹 —— 即 MM 修复轮基线

`review_fix_baseline.commit = ecd6ae993e81ed12057f945b8be68bbba61fd9a7`，以下值已成为 MM-01~04 修复前基线：

V5.3语义基准：

- 修复前：`2775b5ef423a2bf6ab422158d1abb62bf055277f8127a3b67bcbe6f441342e94`
- 修复后：`ea872fda58a696f7077efb15f4bcab19d00b041a8504c4253628b0b45b028076`

V5.6多指标基准：

- 修复前：`11830ae08d10eacbd660a0e5f9614734577a8ad2cada393821ad4b72997765e7`
- 修复后：`ca468f79a1946e653227cc3b56e4eab26294b0251dc31217a99cbe6a281e02c6`

默认配置指纹：`4ada0e2e19781d35e8bdb6976d1a9e270dc7dc3dec1b0ce7db08b1dda32e2513`（该轮未变）。

## MM-01~04 作用域与绑定修复（上一轮）

快照提交 `eef2695255f003e48ab6bf418d9be2816fd52da2`，基线 `ecd6ae993e81ed12057f945b8be68bbba61fd9a7`；只在独立快照历史内修复，不重建原 Git 历史、不推送。

- MM-01：共享过滤按每个直接读取 `uploaded_data` 的 `SELECT` 作用域独立比对已确认过滤，拒绝缺失、多余、改值或经投影别名重定向的源过滤。
- MM-02：契约新增 `metric_bindings`，`_metric_lineage()` / `_check_metric_bindings()` 逐指标绑定聚合来源、分子/分母、分母侧局部非零 `HAVING` 与 null-safe `LEFT JOIN` 分组键；拒绝重复/额外投影，零值保护收紧为单列 `SUM`。
- MM-03：`step_ambiguities()` 传入已确认指标集合与过滤字段，保留分组/时间粒度阻断。
- MM-04：新增 `tests/test_multi_metric_review.py` 18 项、`tests/test_multi_metric.py` 1 项（共 19 项方法、12 个子测试），保留失败复现并覆盖生成器→契约→隔离执行器与批准/拒绝 Agent 步骤及具体类别。

**该轮两套源码指纹**（当时在快照内实算核对一致，现为 `snapshot-fingerprints.json` 的 `single_metric_binding_baseline`，即下一轮修复的基线）：

- V5.3 语义基准 `semantic`：`2dde040657f81968a41c9ae0cdf63a5b9b9943b568487507e58a226c0a4995b3`（修复基线 `ea872fda58a696f7077efb15f4bcab19d00b041a8504c4253628b0b45b028076`）
- V5.6 多指标基准 `multi_metric`：`7afed8ccb4c1c9a65b9d6658813394e02f0297de3dc81130239690b02bb8293b`（修复基线 `ca468f79a1946e653227cc3b56e4eab26294b0251dc31217a99cbe6a281e02c6`）

`semantic` 覆盖 `src/semantic_v5.py`、`src/agent_semantic.py`、`src/analysis_contract.py`、`src/ai_analysis.py`、`src/sql_analysis.py`、`src/evaluation.py`、`src/semantic_benchmark.py`；`multi_metric` 覆盖 `src/multi_metric.py`、`src/semantic_v5.py`、`src/agent_semantic.py`、`src/analysis_contract.py`、`src/multi_metric_benchmark.py`。指纹是代码字节版本标记，不是模型准确率、配置摘要或 Git 提交号。

**该轮本地测试**：完整入口 `406 passed、0 failed、3 skipped、449 subtests passed`（修复交付记录 192.8s；当时文档核对复跑 341.49s，计数一致、耗时不同），定向 `70 passed、49 subtests passed`；3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。命令：`..\DataPilot\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings -p no:cacheprovider`。这是**未推送快照的本地结果，当时没有新增 CI**；原核心提交 PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是历史 CI，上一轮快照 `387 passed、3 skipped、437 subtests passed` 是本地历史值，均不替代后续轮次。

## 单指标输出表达式绑定修复（本轮）

快照提交 `76011a33329725382ecfff877cae58fd6d6ff308`，基线 `ed8961973977beb5b24bd1408bd2fc6368a07693`；仍只在独立快照历史内修复，不重建原 Git 历史、不推送。只改 `src/analysis_contract.py` 并新增 `tests/test_single_metric_binding.py` 8 项回归；SQL AST 白名单、人工审批、隔离执行器与资源限制、模型预算、原仓库与文档分支均未动。

- **单指标表达式绑定**：`validate_contract()` 在 `contract.metric_names` 为空（V5.5 单指标路径）时调用新增的 `_check_single_metric_output()`：最外层投影必须恰好是已确认分组列加一个真实指标表达式；用 `dataclasses.replace` 把该表达式临时构造成单条 `metric_bindings`，复用 `_check_metric_bindings()` 追溯到声明的聚合/比率来源字段。单指标重命名或无别名输出继续兼容。
- **诱饵聚合拦截**：`SUM(income) AS discarded, 0 AS total_income` 这类额外诱饵投影，或把指标别名挂到分组列/常量上，均以 `CONTRACT_PROJECTION` 拒绝；`SUM(income)*0 AS total_income` 等非恒等算术包装以 `CONTRACT_AGGREGATION` 拒绝，既有等价变异只接受乘以恒等元 1。合成反例用真实 SQL 白名单与隔离执行器复现：期望总收入 400，错误结果 0；严重性为 Medium（业务结果完整性，不是沙箱逃逸或数据外泄）。
- **重复输出名拒绝**：输出名集合出现重复（如 `location AS x, SUM(income) AS x`）以 `CONTRACT_PROJECTION` 拒绝，避免同名列遮蔽真实指标。
- **历史比率兼容**：`_check_metric_bindings()` 在单比率契约下额外允许旧的纯等值 `LEFT JOIN` 分组键，保留历史单比率 JOIN 行为；多指标的 null-safe JOIN 规则不变（投影顺序规则见下条）。
- **多指标投影重排**：修复范围只覆盖单指标输出别名/表达式绑定（`single-metric-binding-results.json` 的 `scope`），绑定正确时多指标投影顺序不受限制。`_check_metric_bindings()` 按别名逐条绑定，`test_multi_metric_reordered_outputs_keep_bindings` 以与选择顺序不同的投影顺序通过契约并核对 `total_income=400`、`total_hours=12`；别名集合仍须恰好等于指标名集合，交换表达式仍被拒绝。这与 `MetricSelection` 有序、顺序变化使绑定指纹与契约编号失效并不矛盾——前者是候选 SQL 的投影位置，后者是已确认指标集合的身份。

**本轮两套源码指纹**（快照内实算核对一致，即 `snapshot-fingerprints.json` 的 `after`）：

- V5.3 语义基准 `semantic`：`dd39ce7b33ef929c9997c7ccf124e4afcabdd3dac91b474b45c1c448126b6da4`（本轮修复基线 `2dde040657f81968a41c9ae0cdf63a5b9b9943b568487507e58a226c0a4995b3`）
- V5.6 多指标基准 `multi_metric`：`efbd8545ee2d807d3d2c053b293e4c91244fff0e31d0e7808dc69befe3b6b514`（本轮修复基线 `7afed8ccb4c1c9a65b9d6658813394e02f0297de3dc81130239690b02bb8293b`）

默认配置指纹仍为 `4ada0e2e19781d35e8bdb6976d1a9e270dc7dc3dec1b0ce7db08b1dda32e2513`（本轮未变）；指纹覆盖范围同上一节，是代码字节版本标记，不是模型准确率、配置摘要或 Git 提交号。

**本轮本地测试**：完整入口 `414 passed、0 failed、3 skipped、449 subtests passed`（修复交付记录 201.93s；本轮文档核对复跑 365.97s，计数一致、耗时不同），定向 `84 passed、96 subtests passed`；`tests/test_single_metric_binding.py` 新增 8 项，上一轮 `406 passed、0 failed、3 skipped、449 subtests passed` 成为本地历史值（406 + 8 = 414，子测试数不变）。3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。命令：`..\DataPilot\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings -p no:cacheprovider`。这是**未推送快照的本地结果，本轮尚无远程 CI**；PR #4 的 Linux CI `386 passed、3 skipped、435 subtests passed` 是原核心提交的历史 CI，快照集成轮 `387 passed、3 skipped、437 subtests passed` 与上述 `406 passed` 均为本地历史值，均不替代本轮。

其余限制：保守的单指标校验可能拒绝不受支持的等价算术重写；原 Git 缺失父对象仍未恢复，本提交只属于独立快照历史；`tests/test_multi_metric_review.py` 工作区仅行尾差异、规范化后内容相同，按提交记录刻意排除在本轮提交外。未调用真实模型 API、未读取真实 `.env`、未推送、未合并、未打标签、未发布。

## 待办与限制

MM-01~04（上一轮提供项）与单指标输出绑定（本轮提供项）已复现并修复；其他独立审查发现仍需各自复现，不视为已完成。
契约只接受受控的基础聚合/比率结构，部分数学等价的 SQL 改写会被拒绝，不承诺接受任意等价重写。
快照未推送，各轮均没有新增 CI 结果；旧核心 CI 不是本次快照的 CI 验收。
原Git父对象缺失仍待解决，不应把快照根提交直接合并到原PR历史。
未来在可信完整历史上移植本轮修复后，需重新核对PR diff、全量离线测试及CI。
SQL白名单、人工审批、隔离执行和预算规则均未修改；未调用真实模型、未读取真实.env、未推送、未合并、未打标签、未发布。
