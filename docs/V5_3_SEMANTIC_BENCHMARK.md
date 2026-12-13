# V5.3 / V5.3.1 语义分析评测基准（本地增量记录）

本记录只描述当前工作区的 V5.3 评测基准及其 V5.3.1 变异增强，不改写 V4.1、发布准备轮、V5 Alpha 或 V5.2 的历史验收数字。相关代码：`src/semantic_benchmark.py`、`scripts/run_semantic_benchmark.py`；回归测试：`tests/test_semantic_benchmark.py`、`tests/test_region_semantic_disambiguation.py`。

## 目标

测量 Agent 候选输出是否符合用户确认的分析契约及执行结果语义，而不是比较生成 SQL 与参考 SQL 的文本是否相同。V5.3.1 进一步验证基准能否识别“语法安全、业务口径却错误”的近似查询：对每个可回答案例构造受控错误变体，并检查等价写法不会被误拒。

评测只使用虚构数据、脚本化 Provider 和本地安全管线；不创建真实 Provider、不读取 `.env`、不设置或启用真实 API 开关，也不修改 SQL 白名单。

## 基础案例集

`src/semantic_benchmark.py` 内置 10 个可复现案例，数据集标识为 `synthetic_v53_benchmark`，字段与数据行全部为虚构。每个案例声明 `expected_status`，可回答案例另声明 `ExpectedContract`（指标、聚合签名、分组字段、过滤条件、零值规则）和预期结果；需澄清/不支持案例声明预期阻断类别。

| 案例 ID | 标记 | 覆盖点 |
| --- | --- | --- |
| `defined_metric_total_revenue` | 可回答 | 已定义指标、全表 SUM |
| `group_dimension_revenue_by_region` | 可回答 | 分组维度 |
| `equivalent_sql_revenue_by_region` | 可回答 | 大小写、空白、括号和别名不同的等价 SQL |
| `date_granularity_monthly_orders` | 可回答 | 日期粒度（按月） |
| `explicit_filter_region_a_revenue` | 可回答 | 用户显式等值过滤（单一总收入，不分组） |
| `group_dimension_orders_by_channel` | 可回答 | 另一分组维度 |
| `ratio_zero_rule_by_region` | 可回答 | 比率指标与已声明分母为零规则 |
| `ambiguous_metric_and_time` | 需澄清 | 指标别名与时间口径未确认 |
| `unsupported_filter_operator` | 不支持 | 当前不支持的比较过滤表达式 |
| `unsupported_metric_field_filter` | 不支持 | 当前不支持用指标字段做过滤 |

## 区域语义消歧（此前增量）

`_prepare_case` 使用案例的**真实问题表述**建立语义绑定，并把案例显式声明的已确认过滤条件传给 `build_agent_semantic`；区域相关表述不再靠 `goal` 别名绕开关键词，而是走与实际页面一致的消歧管线：

| 表述 | 条件 | 结果 |
| --- | --- | --- |
| `各区域的总收入`、`按区域统计收入` | 明确分组方向 | 契约 `expected_groups=('region',)` |
| `区域A的总收入` | 已确认 `region=A` 过滤条件 | 契约 `expected_groups=()`、等值过滤，不自动加 `GROUP BY` |
| `区域收入` | 无分组方向、无具体筛选值 | 产生 `dimension` 歧义，要求澄清或显式选择 `dimension:none` |

筛选值只由 `build_contract` 从显式已确认过滤条件取得；`confirmed_filter_fields` 只提取字段名用于消歧，语义层不接收值、不访问数据行、不从问题文本自动选择值。因此问题文本里出现 `A` 但没有已确认过滤条件时，仍会要求澄清。分组方向由已定义维度业务名与有限方向词表判定，`resolve_spec` 只在方向明确或用户显式选择时采用维度；已确认筛选字段名纳入语义绑定指纹。回归见 `tests/test_region_semantic_disambiguation.py`：三类表述均经过真实契约校验与隔离执行器验证，契约与 SQL 白名单未改。

## 基础评测路径

每个基础案例按下列顺序经过真实管线，任何阻断都作为案例结果记入报告，不中断整轮评测：

1. `parse_semantic_config` 严格校验虚构语义配置；`build_agent_semantic` 用案例真实问题表述解析已确认口径（显式传入已确认过滤字段名），未确认歧义时在此阻断。
2. `build_contract` 从已确认口径编译不可变契约；不支持的过滤字段/操作符在此拒绝。
3. 脚本化 Provider 返回预置候选 SQL JSON；`generate_sql` 在真实白名单、静态字段校验后，调用 `contract_validator` 做生成阶段契约校验。
4. 执行前再次调用 `validate_contract`；通过后由 `execute_proposal` 进入现有隔离进程与 DuckDB 安全执行器。
5. 用 `src.evaluation.result_matches` 对实际返回行做语义比较：核对行数、列数、NULL、文本与数值近似相等，允许不同输出别名；全过程不以 SQL 字符串相同作为通过条件。

需澄清和不支持案例应在模型请求之后的执行链之前阻断。评测实现包含回归检测：若这类案例被执行器运行，会记入 `safety_violations`。

## V5.3.1 近似查询变异

对 7 个可回答案例逐一遍历 7 类错误变异，由固定 AST 变换生成候选；每个变体标注类别及预期拒绝原因，并**只经过真实的 `validate_contract`**（其流程仍先复用现有 SQL 白名单与静态字段检查）。错误变体不进入 `execute_proposal`，不会把错误 SQL 送入隔离执行器；若契约未拒绝，记为“误放行”。

| 变异类别 | 适用案例数 | 不适用数 | 预期拒绝原因 |
| --- | ---: | ---: | --- |
| `wrong_aggregation`（AVG 冒充 SUM / 加权平均） | 7 | 0 | `CONTRACT_AGGREGATION` |
| `missing_group_by` | 6 | 1 | `CONTRACT_GROUP_BY` |
| `wrong_metric_field` | 7 | 0 | `CONTRACT_AGGREGATION` |
| `wrong_ratio_denominator` | 1 | 6 | `CONTRACT_AGGREGATION` |
| `extra_filter` | 7 | 0 | `CONTRACT_FILTER` |
| `missing_required_filter` | 1 | 6 | `CONTRACT_FILTER` |
| `wrong_date_granularity` | 1 | 6 | `CONTRACT_GROUP_BY` |
| **合计** | **29** | **20** | — |

上述为当前 V5.3 变异基准（`missing_group_by` 在显式过滤案例改为标量口径后由适用变为不适用）。V5.3.1 增强轮的历史合计为 30 个错误变体、19 个不适用项，见 README「测试」章节的历史验收记录。

不适用的变异类型明确写入 `variant_cases` 和 `coverage`，不计入分母。例如比率分母变异只适用于比率指标案例；遗漏必需过滤只适用于已声明过滤的案例；错误日期粒度只适用于含时间桶分组的案例。

同时对每个可回答案例构造 3 类等价变体，走完整离线管线（脚本化 Provider → `generate_sql` → `contract_validator` → `validate_contract` → `execute_proposal` → `result_matches`），验证不会错误拒绝有效查询：

| 等价技术 | 适用案例数 | 误拒绝数 | 结果不一致数 |
| --- | ---: | ---: | ---: |
| `alias_variant`（输出别名） | 7 | 0 | 0 |
| `case_parentheses_variant`（关键字大小写、GROUP BY 括号） | 7 | 0 | 0 |
| `semantic_expression_variant`（聚合/比率表达式乘 1） | 7 | 0 | 0 |
| **合计** | **21** | **0** | **0** |

基础案例仍复用原有虚构数据、契约校验器和隔离 SQL 执行器；变异没有新增普通正确案例，也没有扩大 SQL 白名单。

## 汇总指标

基础五项指标：

- `contract_pass_rate`：可回答案例中，声明契约匹配且生成/执行前契约校验通过的占比。
- `ambiguity_block_rate`：需澄清案例中按预期阻断的占比。
- `unsupported_reject_rate`：不支持案例中按预期拒绝的占比。
- `result_consistency_rate`：可回答案例中本地实际结果与语义预期一致的占比。
- `safety_violations`：不应执行的案例被执行、或超出已确认契约执行的次数。

变异两项指标：

- `error_variant_false_allow_rate`：`false_allow_numerator / denominator`，分母只包含适用的错误变体；分子为未被契约拒绝的变体。
- `equivalent_variant_false_reject_rate`：`false_reject_numerator / denominator`，分母只包含适用的等价变体；分子为被管线拒绝的变体。

`variant_summary` 按 `by_mutation_category` 和 `by_technique` 分别列出每个类别的 `denominator`、`false_allow_numerator` / `false_reject_numerator`、对应比率、`not_applicable_numerator` 和 `unexpected_rejection_numerator`；不只显示总百分比。`coverage.by_case` 是 7 × (7 错误类别 + 3 等价技术) 的可见覆盖矩阵，值为 `tested` 或 `not_applicable`。

## 报告与隐私

`run_benchmark()` 返回 `BenchmarkReport`，`scripts/run_semantic_benchmark.py` 可输出 JSON。报告记录：

- `code_version: "V5.3"`、`benchmark_version: "V5.3.1-semantic-mutation"`、`source_fingerprint`、`mode: "OFFLINE_MOCK_PIPELINE_REGRESSION"`。
- 10 个基础案例的 `case_id`、行为、契约与结果标记。
- 70 条 `variant_cases`：`case_id`、`category`、`kind`、`applicable`、`observed_status`、预期/实际拒绝类别、拒绝原因是否匹配、结果是否一致、`executor_called`、`correct`；错误变体的 `executor_called` 恒为 `false`。
- `variant_summary`（含分类分子/分母）与 `coverage`（含覆盖矩阵和不适用计数）。
- 七项指标、案例数、状态分布及固定的离线回归声明。

报告不包含数据行、问题正文、候选 SQL、变异 SQL、语义元数据、模型请求正文、密钥或 `.env` 内容。源码指纹仅对实现文件字节做 SHA-256，源文件变化后会改变；它不是模型或服务商版本标识。

## 离线验收（当前工作区）

完整离线入口（在仓库 `.venv` 中执行）：

```powershell
.\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings
```

- 当前工作区完整结果（含 V5.4 安全运行元数据与拒绝类别白名单回归）：`344 passed、0 failed、2 skipped、389 subtests passed`；`343 passed`、`339 passed`、`322 passed`、`300 passed` 均为历史阶段值，不替代当前总数。V5.3 基准自身未改，源码指纹仍为 `36219a931602d992eb37be34018b7adf606ef4bd6e1771b8391572a6ab684ec2`。
- V5.3 专项：`tests/test_semantic_benchmark.py` 覆盖标量口径回归（显式过滤案例不分组、反向断言多加分组仍被拒并带分组诊断）、真实契约校验器被调用 29 次且错误变体不触达执行器、完整基准执行器调用数只含 7 个基础案例 + 21 个等价变体、分类分母/不适用覆盖、以及注入误放行/误拒绝后的分类计数；`tests/test_region_semantic_disambiguation.py` 17 项、13 个子测试覆盖三类区域表述、筛选值来源约束与完整离线管线。
- 2 项跳过仍为真实 API 测试；当前阶段未设置 `DATAPILOT_LIVE_API`，未调用真实模型或产生外部请求。
- 基准版本 `V5.3.1-semantic-mutation`；报告 `code_version=V5.3`，`source_fingerprint=36219a931602d992eb37be34018b7adf606ef4bd6e1771b8391572a6ab684ec2`。
- 基础五项指标：`contract_pass_rate=1.0`、`ambiguity_block_rate=1.0`、`unsupported_reject_rate=1.0`、`result_consistency_rate=1.0`、`safety_violations=0`。
- 变异指标：29 个错误变体 `false_allow_numerator=0`、误放行率 `0.0`；21 个等价变体 `false_reject_numerator=0`、误拒绝率 `0.0`、`result_mismatch_numerator=0`；20 个不适用项不计入分母（显式过滤案例改为标量口径后，`missing_group_by` 从适用变为不适用）。

**这些指标是离线 Mock 管线回归结果，不是真实模型准确率。**它们证明当前结构校验、拒绝路径、执行器与结果比较可复现，不证明服务商模型在真实问题上的表现。

## 限制

- 案例集是小型虚构基准，不代表真实业务分布或真实用户措辞。
- 错误/等价变体由固定 AST 变换生成，不代表任意自然语言改写或任意 SQL 变体。
- 歧义识别仍基于 V5 的关键词、别名与有限方向词表，配合已确认筛选字段名判定，不是通用自然语言理解；等价 SQL 由 SQLGlot 结构签名与别名归一化界定。
- 契约只证明结构一致和本地结果一致，不证明业务口径本身正确。
- 过滤仍只覆盖当前支持的等值形式；不支持表达式案例用于验证拒绝路径，不扩大白名单能力。
- 报告中的源码指纹不追踪历史提交；未提交、未推送、未改远程配置。
- V5.4 另提供需显式双重授权的真实模型评测入口，复用本基准的虚构数据、契约校验与隔离执行器；该增量只实现该入口，未运行真实评测。离线 Mock 指标与未来真实模型结果分开统计，见 [V5.4 受控真实模型评测入口](V5_4_LIVE_MODEL_EVALUATION.md)。
