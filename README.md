# DataPilot

DataPilot 是面向 CSV/XLSX 的本地数据分析工具：上传文件后在本机完成数据概况与只读 SQL 分析；需要时可让模型生成 SQL 草案，但必须人工确认后才执行；还提供受控的多步骤 Agent 分析。V5 Alpha 增加本地业务语义定义、歧义确认、受控 SQL 和结果依据追踪，并把已确认的字段语义接入 Agent：规划与逐步 SQL 只外发语义元数据，口径未确认时阻断请求。V5.2 增加分析契约：把用户确认的口径编译成不可变契约，在 Agent 生成 SQL 后与执行前各用 SQLGlot AST 逐项核对一次，不符即不进入执行审批。V5.3 增加语义分析评测基准：用虚构数据检验候选 SQL 是否满足已确认契约及实际结果语义，不比较 SQL 字符串是否相同。V5.4 只提供需要显式双重授权才能运行的真实模型评测入口，未运行真实评测，离线基准仍是唯一默认路径。V5.5 增加本地语义配置库：语义定义保存在应用用户数据目录，每次编辑生成不可变新修订，并把修订身份接入既有失效链。V5.6 增加多指标语义分析：显式选择多个已定义指标，共享分组与过滤，逐项核对投影、聚合、分组、过滤与比率零值规则，并把指标集合接入绑定指纹；当前阶段为 V5.6 多指标语义分析。此前增量完善区域语义消歧：分组方向靠明确措辞判定，筛选值只来自用户已确认条件，方向不明时要求澄清。文件上传、预览、手动 SQL 和 V5 口径工作台不需要 API Key，服务只监听 `127.0.0.1`。

技术栈（仓库实际依赖）：Python 3.12、Streamlit、Pandas、openpyxl、DuckDB 2.0.0、SQLGlot 30.30.0、requests、python-dotenv。模型走 OpenAI 兼容 Chat Completions，默认 DeepSeek `deepseek-flash`，密钥由用户自备。V5 Alpha 的语义定义使用标准库 JSON，不新增依赖。

> 当前界面标识 V5 Alpha，语义接入与契约校验为 V5.2 增量。当前阶段为 V5.6 多指标语义分析（在 V5.5 配置库之上新增显式多指标选择、多指标契约逐项核对与离线基准扩展，V5.4 真实评测路径仍未运行）；下文「当前工作区/当前阶段」均指该阶段，历史数字按版本另标为历史值。各版本验收记录按版本分别保留，见「测试」和[历次开发记录](docs/DEVELOPMENT_HISTORY.md)。

## 演示

![Agent SQL 审批界面（Mock 流程）](docs/assets/agent-beta-sql.jpg)

![Agent 取消与审计状态（Mock 流程）](docs/assets/agent-beta-cancelled.jpg)

两张截图来自 Agent Beta 的本地 Mock 验收：上图是 SQL 已通过安全检查、等待人工批准执行；下图是任务取消后的状态与请求计数。数据为虚构演示数据，Token 为模拟值，不代表真实模型调用。仓库暂无录屏或在线演示地址（待补充）。可上传 [examples/demo_income.csv](examples/demo_income.csv)（8 行虚构收入/工时数据）在页面直接体验上传、预览和 SQL。

## 核心功能

- **文件上传与概况**：CSV / XLSX（单文件 ≤ 20 MB），Excel 可选工作表；CSV 支持 UTF-8（含 BOM）、GB18030、UTF-16 与逗号/分号/Tab/竖线分隔；显示行数、列数、缺失值和字段类型。
- **安全只读 SQL**：当前数据注册为 `uploaded_data`，支持基础 SELECT、聚合、WHERE、GROUP BY、HAVING、ORDER BY、LIMIT、同表 JOIN、子查询等；示例查询按当前字段生成，仅点击执行后运行。
- **可选单次 AI 分析**：问题 + 字段结构 → 结构化 SQL 草案 → 人工核对 → 本地安全执行 →（另行授权）有限结果解释。
- **受控多步骤 Agent**：一个目标规划 1–3 个步骤，逐条生成 SQL、逐条审批执行，产出本地事实报告；可选云端报告需再次单独授权。Agent 与单次 AI 共用会话请求预算。载入语义定义后，Agent 只外发已确认的字段业务名称、角色、单位、聚合定义和时间粒度，并用原 AST 管线校验模型 SQL 是否与口径一致。
- **V5 Alpha 业务口径工作台**：导入本地语义 JSON → 检查关键歧义 → 人工选择指标/维度/时间粒度 → 生成不调用模型的受控 SELECT → 人工确认后由原执行器运行 → 查看步骤、SQL、字段、过滤条件、聚合口径和截断范围的依据追踪。同一份语义定义可显式传给 Agent，不重复维护。
- **V5.2 分析契约校验**：Agent 载入语义定义后，把已确认的指标、分组维度、时间粒度及用户显式选择的过滤/零值规则编译成不可变契约；SQL 生成后与执行前各用 SQLGlot 解析树逐项核对一次表、字段、聚合、分组、过滤与零值处理。生成后不符即不展示可批准的 SQL，显示固定脱敏提示并记录可审计错误类别；缺分组、换指标字段、改聚合、加未确认过滤都会被拒；空白/别名/括号/大小写等等价写法不误判。契约不通过就不执行，也不复用旧审批；不自动重试或修复 SQL。
- **V5.3 语义分析评测基准**：内置 10 个虚构案例，标记可回答、需澄清或不支持；每个案例声明预期契约而非参考 SQL。脚本化候选经过真实语义绑定、分析契约校验和隔离 SQL 执行器，结果按行值/空值/数值近似做语义比较，等价 SQL 写法不因文本不同而误判。汇总契约通过率、歧义正确阻断率、不支持查询拒绝率、结果一致率和安全违规数。
- **V5.3.1 近似查询变异**：对 7 个可回答案例构造 29 个适用受控错误变体（错误聚合、遗漏分组、错误指标字段、错误比率分母、额外/遗漏过滤、错误日期粒度）、21 个等价变体（别名、大小写/括号、语义等价表达式），另有 20 个明确标记为不适用的变异项。V5.3.1 增强轮的 30 个错误变体、19 个不适用项为历史值，案例口径修正后不再作为当前基准数字。错误变体必须经过真实契约校验并在执行前按预期类别拒绝，不进入 SQL 执行器；等价变体走完整离线管线验证不误拒。报告按类别列出误放行/误拒绝的分子与分母，不适用项明确标记且不计入分母，覆盖矩阵可见。报告不含数据行、密钥或模型请求正文；指标只是离线管线回归，不是真实模型准确率。
- **V5.4 受控真实模型评测入口**：复用现有 `DATAPILOT_LIVE_API` 授权短语并追加调用方显式确认，默认运行完全离线且不读取 `.env`；案例全部基于 V5.3.1 虚构字段元数据与 7 行虚构数据，覆盖明确可回答、业务口径歧义和当前不支持三类。请求有明确最大调用数、失败也计数、不自动重试；SQL 先过现有语义校验与分析契约校验，通过后只在合成数据上用隔离执行器运行。报告逐案例记录契约、结果、澄清/拒绝、耗时与服务商实际 Token 用量（缺失保持缺失），真实模型结果与离线 Mock 基线分开统计；报告顶层另有仅在授权通过且评测启动后才生成的 `evaluated_at_utc`、`provider_label`、`model_id` 三项安全运行元数据，不含密钥或完整端点。**V5.4 安全运行元数据阶段只补充安全运行元数据与离线测试，没有真实模型验收。**
- **V5.5 本地语义配置库**：语义定义可在本机保存、加载、复制修订、导入和导出；每次编辑只追加不可变新修订，保留版本号、UTC 时间戳与内容/结构指纹。只存语义配置和必要元数据，存储于应用用户数据目录，不写入 `examples/` 或 `data/`。复用现有严格校验与 64 KB 限制，采用临时文件 + fsync + 原子替换写入；损坏、篡改或不兼容的修订拒绝加载且不静默修补。配置绑定数据集字段结构指纹，结构变化要求重新确认；载入的修订令牌同时进入计划绑定、Agent 语义绑定、分析契约编号与 Agent 界面绑定，切换修订后旧任务、SQL 审批和分析契约失效。界面提供保存、载入、修订选择、复制修订、导入与导出入口，配置库为空时原有流程保持可用。详见[V5.5 本地语义配置库](docs/V5_5_SEMANTIC_CATALOG.md)。
- **V5.6 多指标语义分析**：显式选择多个已定义指标做联合分析（如按区域统计总收入、总工时和每小时收入），保留每个指标的聚合方式、单位与来源字段；首版只支持单数据集、共享分组和共享过滤。多指标契约逐项核对投影、聚合、分组、过滤与比率零值规则；指标缺失、重复、聚合错误、未确认过滤或口径歧义时阻断。指标集合纳入计划绑定、Agent 语义绑定与分析契约编号，修改选择后旧计划与 SQL 审批失效。语义界面提供指标多选、每指标定义与逐项校验结果的展示及结果证据；V5.5 单指标流程与本地配置库保持可用。离线基准新增 12 个案例（11 个多指标案例）。独立快照的 MM-01~04 修复进一步把共享过滤按每个 `uploaded_data` 作用域独立核对、把每个指标别名绑定到自身聚合表达式与来源字段、逐个比率分母核对零值保护与 null-safe `LEFT JOIN` 分组键，并让 Agent 步骤消歧接收已确认指标集合与过滤字段（仍保留分组/时间粒度阻断）；后续独立快照的单指标绑定轮又把无 `metric_names` 的单指标路径接入 `_check_single_metric_output()`：输出必须恰好是分组列加一个真实指标表达式并绑定到声明的聚合/比率来源，诱饵聚合、别名挂错列、重复输出名与非恒等算术包装分别拒绝，历史单比率等值 JOIN 与单指标重命名/乘以 1 等价变异仍兼容；SQL 白名单、人工审批与隔离执行不变。详见[V5.6 多指标语义分析](docs/V5_6_MULTI_METRIC.md)。
- **区域语义消歧（此前增量）**：`各区域的总收入`、`按区域统计收入` 这类带明确分组方向的措辞才按 `region` 分组；`区域A的总收入` 在用户已明确确认 `region=A` 筛选时表示单一总收入，不自动增加 `GROUP BY`；`区域收入` 这类没有分组方向、也没有具体筛选值的表述要求澄清，并提供"不分组"显式选项。筛选值只取自用户明确选择或已确认的过滤条件，语义消歧层只接收字段名，不从问题文本或数据行推断、不自动选择；分组字段名纳入语义绑定指纹。以上仍以现有分析契约与严格 AST 校验为准，SQL 白名单未改。
- **本地约束**：不保存上传文件，不使用跨会话数据缓存，关闭 Streamlit 使用统计；模型服务地址、密钥和模型由用户自行配置，未配置时 AI 功能不启用。

## V5 Alpha 使用步骤

1. 上传 CSV/XLSX。在页面底部“业务口径分析（V5 Alpha）”下载示例 JSON，或导入按真实字段名编写的语义定义，点击“校验并载入语义定义”。导入文件必须是 UTF-8、≤64 KB；字段不匹配或格式不严格时会被拒绝。
2. 输入分析问题；如需联合分析多个指标，在「选择本次分析的指标（V5.6 多指标）」中显式多选（不选则沿用单指标流程），含比率指标时另行确认分母零值规则。按提示选择关键歧义（例如“总收入”与“平均收入”、平均与加权平均、按月/按年、多个分组维度）。未确认前不会生成可执行 SQL，也不会执行查询。
3. 核对页面展示的每个指标定义（业务名、含义、聚合、单位、来源字段）、共享分组维度和时间粒度，勾选确认后点击“生成受控 SQL（不调用模型）”。确认绑定当前数据集、语义配置、问题和选择；任一变化后旧确认失效。
4. 勾选“我已审核 SQL，确认在本机执行”，点击“执行受控 SQL”。SQL 仍走现有 AST 白名单、静态字段校验和独立进程执行器。
5. 查看结果和“依据追踪”：报告列出步骤、SQL、引用字段、过滤条件、聚合口径、实际返回行数及覆盖说明；截断或部分覆盖会明确提示。多选指标时另有「本次指标定义」「逐项校验结果」两部分。按虚构数据逐步演示「总收入、总工时、每小时收入」的完整流程、机制说明、限制与测试数字核对见 [V5.6 多指标分析演示与说明](docs/V5_6_MULTI_METRIC_ANALYSIS.md)。

语义 JSON 示例（完整文件见 [examples/semantic_income.json](examples/semantic_income.json)，与 [examples/demo_income.csv](examples/demo_income.csv) 配套）：

```json
{
  "version": 1,
  "fields": {
    "location": {"business_name": "地点", "meaning": "销售地点", "role": "dimension", "unit": "", "default_aggregation": "NONE"},
    "month": {"business_name": "月份", "meaning": "数据中已有的月份字段", "role": "date", "unit": "", "default_aggregation": "NONE"},
    "income": {"business_name": "收入", "meaning": "每笔订单收入", "role": "metric", "unit": "元", "default_aggregation": "SUM"}
  },
  "metrics": {
    "total_income": {"business_name": "总收入", "field": "income", "aggregation": "SUM", "unit": "元", "meaning": "收入合计"}
  },
  "time_buckets": {"按月": "month"}
}
```

`role` 只能是 `metric`、`dimension`、`date`、`identifier`；普通指标聚合只能是 `SUM`、`COUNT`、`AVG`、`MIN`、`MAX`，非指标字段必须为 `NONE`。比率指标首版只支持 `SUM(分子)/SUM(分母)`，用 `numerator_field`、`denominator_field` 引用两个已定义指标字段，且必须先选择分组维度。未定义的字段、指标、单位或公式保持未知，不会由模型补全。

### Agent 使用语义定义

1. 先在“业务口径分析（V5 Alpha）”区域校验并载入语义定义；未载入时 Agent 仍按原有流程工作，不读取任何语义内容。
2. 打开 Agent，填写目标。若目标命中多个指标或存在平均/加权、时间粒度歧义，页面会显示本地选择框；选择后勾选“我确认本 Agent 任务仅使用上述已确认口径”，才能生成计划。
3. 计划生成后、批准前，页面会检查每个步骤的问题是否还有未解决歧义；如有，必须继续选择后才允许批准，本次点击不会请求模型或生成 SQL。
4. 规划与逐步 SQL 请求中包含 `semantics` 元数据（字段业务名称、角色、单位、含义、默认聚合、指标定义、时间粒度和本次确认口径）。请求预览可原样核对；不含行数、缺失统计、样本值、数据行或原始文件。
5. 模型 SQL 先走原 AST 白名单与静态字段检查，再用 SQLGlot 解析树核对引用字段和聚合方式与已确认指标一致；不符则拒绝，不自动修复也不执行。
6. 语义定义或口径选择变化会使旧计划、SQL 和审批失效，需新建任务。结果报告保留各步骤 SQL、引用字段、WHERE 过滤条件、聚合口径、单位和实际覆盖范围；事实只来自本地查询结果。

语义接入是显式参数传递：`AgentRunner` 接收调用方构建的 `AgentSemanticContext`，不读取 Streamlit 会话或其他全局状态；`src/agent_semantic.py` 不创建 Provider、不发网络请求。

### V5.2 分析契约的使用

1. 契约随语义定义自动编译，无需单独配置：已确认的指标、分组维度、时间粒度进入契约；页面会展示契约摘要（含契约编号前 16 位）。
2. 过滤条件与零值处理仅在用户明确选择时进入契约。首版过滤只支持维度/日期/标识符字段的等值比较 `=`；比率指标可勾选“分母为0返回NULL”。未选择的内容保持未知：契约不要求 SQL 含有它们，也拒绝 SQL 自行添加。
3. 用户可勾选“采用已定义规则：分母为0返回NULL”来声明比率零值规则；不勾选时，若候选 SQL 自行加入 `HAVING SUM(分母) <> 0`，契约会按“未声明的零值处理”拒绝。
4. 同一套契约校验跑两次：模型生成 SQL 后立即核对（进入人工审批之前），人工批准后、真正执行前再核对一次。数据表必须是 `uploaded_data`；聚合字段/方式、分组字段、WHERE/HAVING 过滤、字段范围、零值规则都要与契约一致。
5. 生成后不符：不展示“可批准执行”的 SQL，页面显示固定脱敏提示，契约不匹配类别写入审计详情；任务停止、不执行查询、不复用旧审批，也不自动重试或修复 SQL。
6. 契约编号进入任务绑定：语义定义、口径选择或零值规则任一变化，旧任务、计划、候选 SQL 与审批一并失效。
7. 最终报告展示契约内容、实际执行的 SQL 与逐项校验结果，可直接复核“用户要求什么、系统实际执行什么”。

契约只核对结构一致性，不证明业务口径正确；它复用现有 AST 白名单，不新增 SQL 能力。

## 架构

```mermaid
flowchart TD
    A[本机浏览器上传 CSV/XLSX] --> B[Streamlit + Pandas 概况]
    B --> C[手动 SQL / AI 问题 / Agent 目标]
    B --> V[V5 语义定义 + 歧义确认]
    V --> W[本地受控 SELECT 模板]
    V --> S[已确认语义元数据 / 绑定]
    S --> C
    C --> D[确认仅发送字段结构与语义元数据]
    D --> E[可替换 LLM Provider / Chat Completions]
    E --> F[结构校验 + SQLGlot AST 白名单 + 字段检查]
    W --> F
    F --> Y[AST 核对已确认字段与聚合口径]
    S --> Z[V5.2 不可变分析契约]
    Y --> Z[生成后与执行前两次逐项核对表/字段/聚合/分组/过滤/零值]
    C --> G[人工确认 SQL 执行]
    F --> G
    Z --> G
    G --> H[spawn 独立进程 + 安全 DuckDB]
    H --> I[本地真实查询结果]
    I --> X[V5 依据追踪：步骤/SQL/字段/过滤/口径/覆盖]
    I --> J[单独授权有限结果外发]
    J --> E
```

LLM 不持有数据库连接，只返回待校验的结构化文本；解释请求与 SQL 生成请求使用不同提示和载荷。V5 口径工作台不调用模型，只按已定义口径生成本地 SQL。Agent 语义绑定由 `src/agent_semantic.py` 显式构造并传入服务层，分析契约由 `src/analysis_contract.py` 编译，在 SQL 生成后与执行前两次核对；未配置模型时，上传、概况、手动 SQL、V5 口径工作台和本地事实报告仍可使用。V5.3 评测复用同一套契约校验与安全执行器，用脚本化 Provider 替代真实模型，因此不能代表真实模型准确率。V5.4 的受控真实评测入口同样复用这套校验与执行器，但在双重显式授权前不会构造真实 Provider 或发请求；V5.6 阶段仍未运行该入口的真实路径。区域语义消歧发生在建立语义绑定与分析契约之前：只有明确方向词才产生分组维度，已确认过滤条件只提供字段名，值不由语义层生成。V5.5 配置库只在本机应用用户数据目录读写语义配置修订，不参与 SQL 生成或执行。V5.6 多指标选择由调用方显式传入，指标集合与零值规则进入计划绑定、Agent 语义绑定、分析契约编号和界面签名；契约对多指标候选逐项核对投影、聚合、分组、共享过滤与每个比率分母的零值规则，不扩大 SQL 白名单。

主要模块：`app.py`（界面）；`src/data_loader.py`、`src/profiling.py`（读取与概况）；`src/sql_analysis.py`、`src/process_limits.py`（SQL 校验、隔离执行、资源限制）；`src/llm_provider.py`、`src/ai_analysis.py`、`src/ai_ui.py`（单次 AI）；`src/agent_planner.py`、`src/agent_runner.py`、`src/agent_report.py`、`src/agent_tools.py`、`src/agent_ui.py`（Agent）；`src/agent_semantic.py`（Agent 语义绑定、元数据构造与 AST 口径核对）；`src/analysis_contract.py`（V5.2 不可变分析契约与生成后/执行前两次逐项校验）；`src/semantic_v5.py`、`src/semantic_ui.py`（V5 业务语义、歧义确认、SQL 与依据追踪）、`src/semantic_catalog.py`（V5.5 本机语义配置库、不可变修订、结构指纹与原子写入）；`src/multi_metric.py`（V5.6 显式指标集合、指标定义、共享分组/过滤的多指标 SQL 与绑定指纹）；`src/evaluation.py`（离线结果评估）；`src/semantic_benchmark.py`、`scripts/run_semantic_benchmark.py`（V5.3 语义分析评测基准与报告入口）；`src/multi_metric_benchmark.py`（V5.6 多指标离线基准扩展）；`src/live_model_benchmark.py`、`scripts/run_live_model_benchmark.py`（V5.4 需显式授权的真实模型评测入口与报告）。

## 工程亮点

| 亮点 | 真实实现 |
| --- | --- |
| **SQL AST 白名单** | `src/sql_analysis.py` 用 SQLGlot 以 DuckDB 方言解析整条输入，只接受单条 SELECT；遍历全部节点，仅放行固定的节点/函数白名单，未知语法默认拒绝；表只能是标识符 `uploaded_data`，禁止库/模式名、表函数与文件扫描；SQL ≤ 10000 字符、AST ≤ 500 节点；去掉注释后重新生成 SQL，再由 DuckDB 原生解析器复核语句类型。不用字符串前缀判断安全性。 |
| **DuckDB 安全配置** | 每次查询新建 `:memory:` 数据库；关闭外部访问、扩展自动加载/安装、未签名与社区扩展、Python 变量替换；禁用 `LocalFileSystem`，关闭临时目录与磁盘溢写，并锁定配置。配置失败直接拒绝查询，不降级运行。 |
| **隔离进程与资源限制** | 每次查询用 `spawn` 独立进程执行，父进程 10 秒超时后强制终止并回收；DuckDB 内存 128 MB、单线程；工作进程内存由 Windows Job Object 限制提交内存 1024 MB，POSIX 由父进程按常驻内存（VmRSS）监控、超过 1024 MB 即强制回收（不用 RLIMIT_AS，因其虚拟地址空间语义与真实内存用量脱节；自检失败即拒绝执行）；输入 DataFrame ≤ 64 MB；结果 ≤ 1000 行、100 列、4 MB。限制由 `QueryLimits` 在代码中定义，界面不能调大。 |
| **模型请求分步授权** | 单次 AI 分三步确认（外发元数据与问题、执行 SQL、外发结果）；Agent 分四层授权（规划外发、完整计划、每条 SQL 执行、报告外发），互不替代。审批绑定任务/步骤/计划摘要与实际 SQL，数据、目标或配置变化即失效；每任务最多 6 次模型请求，与会话预算（默认 10 次）共享，失败也计数，无自动重试。 |
| **数据外发限制** | SQL 生成只发送 `table`、字段名/类型、问题与可选的已确认 `semantics` 元数据（问题 ≤ 2000 字符、字段 ≤ 100 列、业务 JSON ≤ 16 KB、语义元数据 ≤ 8 KB），不发文件、样本、数据行或统计；解释只发送预览结果（单次 ≤ 20 行/20 列/8 KB、单元格 ≤ 200 字符；Agent 跨步骤合计 ≤ 20 个结果单元格、4 列长表、8 KB），超限标记 `partial`；非标量和非有限数用安全标记替代。事实由本地代码按真实单元格排版，推断与建议分开展示。 |
| **V5 语义绑定与歧义阻断** | 语义 JSON 只接受固定键、≤64 KB、真实字段和显式角色/聚合；问题匹配到多个指标或平均/加权/时间粒度不明确时必须人工选择。确认指纹绑定数据集、配置、问题、选择和过滤条件，任一变化即旧确认失效；SQL 由本地模板生成，不调用模型。 |
| **区域语义消歧** | `src/semantic_v5.py` 用已定义维度业务名 + 明确方向词（各/每个/按/分 + 统计/分组/汇总等）判定分组，单个维度关键词不再自动变成 `GROUP BY`；已确认筛选字段只传字段名集合（`confirmed_filter_fields`），方向与筛选值都未明确时产生 `dimension` 歧义并要求用户显式选择分组或 `dimension:none`。筛选值仍只由 `build_contract` 从显式过滤条件取得，不访问数据行。分组字段名进入 `AgentSemanticContext` 绑定指纹，条件变化即旧绑定失效。 |
| **V5 结果依据追踪** | 报告把实际结果绑定到第 1 步、规范化 SQL、引用字段、过滤条件、聚合口径与单位；本地事实只引用执行器实际返回的单元格，并明确覆盖行数、列数及截断状态。V5 不启用新的外发路径，原有逐步授权和有限结果规则不变。 |
| **Agent 语义绑定** | `src/agent_semantic.py` 由调用方显式构建上下文；目标和步骤的歧义未确认时在模型请求前阻断。语义绑定进入计划摘要与 SQL 审批指纹，定义或口径变化即旧计划、SQL、审批失效。模型 SQL 除原 AST 白名单和字段检查外，还用 SQLGlot 解析树核对引用字段、聚合函数和已确认指标口径；无字符串前缀式放行，也不新增自动执行或自动批准。 |
| **V5.2 分析契约** | `src/analysis_contract.py` 把已确认口径编译为不可变契约（tuple 字段、无改写入口），在 SQL 生成后与执行前两次用 SQLGlot AST 逐项核对数据表、聚合字段/方式、分组字段、WHERE/HAVING 过滤、字段范围和零值规则；用别名映射与结构签名接受空白/别名/括号/大小写等等价写法。比率零值保护被单独识别，HAVING 内夹带其他聚合或未声明过滤会被拒。契约只采用用户明确选择的过滤与零值规则，未定义项保持未知。生成后不通过就不展示可批准 SQL、不执行、不复用旧审批，也不自动修复；错误用固定类别写入审计，不含数据值或异常正文。 |

以上是应用层多层防护，不是隔离不可信代码的操作系统沙箱；边界见「已知限制」。

## 安装运行

前提：Windows + Python 3.12（安装时勾选 Add Python to PATH）。在项目根目录执行：

```powershell
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

浏览器打开 `http://127.0.0.1:8501`，终端按 `Ctrl+C` 停止。必须在项目目录启动，才能加载 `.streamlit/config.toml`（只监听回环地址、上传上限 20 MB、关闭使用统计）。上述命令直接调用虚拟环境，无需激活或修改 PowerShell 执行策略。虚拟环境不提交到 Git，迁移后需重新创建。

可选模型配置：仅首次复制 `.env.example` 为 `.env`，在本地填入自备密钥；已有 `.env` 不要覆盖。Base URL 不含 `/chat/completions`，远程地址须为 HTTPS；切换服务时须同时替换密钥、Base URL 和模型。改配置后重启应用。没有 API Key 时上传、预览、手动 SQL 和 V5 口径工作台仍可用。

## 测试

- **V5.6 快照单指标输出绑定修复（本轮本地验收，未推送、尚无远程 CI）**：提交 `76011a33329725382ecfff877cae58fd6d6ff308`，Windows 本地完整入口 `414 passed、0 failed、3 skipped、449 subtests passed`（201.93s），定向回归 `84 passed、96 subtests passed`；3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。新增 `tests/test_single_metric_binding.py` 8 项，覆盖单指标表达式绑定（`_check_single_metric_output()` 临时构造 `metric_bindings` 追溯聚合/比率来源字段）、诱饵聚合与指标别名挂错列拦截、重复输出名拒绝、非恒等算术包装拒绝，以及单指标重命名、乘以 1 等价变异、历史单比率纯等值 `LEFT JOIN` 与多指标投影重排的兼容。合成反例在真实白名单与隔离执行器下期望总收入 400、错误结果 0，严重性为 Medium（业务结果完整性，非沙箱逃逸或数据外泄）。两套源码指纹当前为 `semantic=dd39ce7b…`、`multi_metric=efbd8545…`，本轮修复基线为 `2dde0406…` / `7afed8cc…`（完整值与来源见[V5.6 独立源码快照集成记录](docs/V5_6_SNAPSHOT_INTEGRATION.md)）。**这是未推送独立源码快照的本地结果；下方 PR #4 的 Linux CI `386 passed` 是历史 CI，上一轮 `406 passed、0 failed、3 skipped、449 subtests passed` 与快照集成轮 `387 passed、3 skipped、437 subtests passed` 均为本地历史值，本轮尚无远程 CI。** 未推送、未合并、未打标签、未发布、未调用真实 API。
- **V5.6 快照 MM-01~04 修复（上一轮本地验收，历史值）**：提交 `eef2695255f003e48ab6bf418d9be2816fd52da2`，Windows 本地完整入口 `406 passed、0 failed、3 skipped、449 subtests passed`（当时文档核对复跑 341.49s；修复交付记录 192.8s，计数一致、耗时不同），定向回归 `70 passed、49 subtests passed`；3 项跳过仍为 2 项真实 API 测试与 1 项平台专属测试。新增 `tests/test_multi_metric_review.py` 18 项与 `tests/test_multi_metric.py` 1 项（共 19 项方法、12 个子测试），覆盖共享过滤作用域、指标表达式绑定、比率零值保护、Agent 步骤消歧，以及生成器→契约→隔离执行器与已批准/被拒绝的 Agent 步骤。该轮两套源码指纹为 `semantic=2dde0406…`、`multi_metric=7afed8cc…`，修复基线为 `ea872fda…` / `ca468f79…`（完整值与来源见[V5.6 独立源码快照集成记录](docs/V5_6_SNAPSHOT_INTEGRATION.md)）。**这是未推送独立源码快照的本地结果；下方 PR #4 的 Linux CI `386 passed` 是历史 CI，不替代后续轮次，该轮也没有新增 CI 结果。** 未推送、未合并、未打标签、未发布、未调用真实 API。
- **V5.6 多指标语义分析（原核心提交的历史本地与 CI 验收）**：Windows 本地 `386 passed、0 failed、3 skipped、435 subtests passed`（340.95s）；Linux CI（PR #4 `offline-tests`，`ubuntu-latest` / Python 3.12，run `49484769179`）同为 `386 passed、3 skipped、435 subtests passed`（115.33s，检查结论 `pass`）；计数一致、耗时不同。3 项跳过为 2 项真实 API 测试与 1 项平台专属测试（Windows 跳过 POSIX 内存监控测试，Linux 跳过 Windows Job Object 测试）。新增 `tests/test_multi_metric.py` 19 项、25 个子测试，覆盖多指标正确匹配、缺失/重复指标、错误聚合、投影/分组/过滤/零值规则逐项核对、修改指标选择后旧计划与 SQL 审批失效、绑定指纹随集合与顺序变化、Agent 元数据逐项列出指标，以及 V5.5 单指标路径不变；`src/multi_metric_benchmark.py` 离线基准新增 12 个案例（11 个多指标案例），可回答正确率、阻断正确率、契约通过率与结果一致率均为 1.0，零安全违规，V5.3 的 10 个基础案例与 70 个变异记录保持不变。未扩展 SQL 白名单、未读写 `.env`、未调用真实模型 API、未设置 `DATAPILOT_LIVE_API`、未改写 `v5.4.0` 标签或发布内容。完整入口：`.\\.venv\\Scripts\\python.exe scripts/run_offline_tests.py -q --disable-warnings`。依据：[V5.6 多指标语义分析](docs/V5_6_MULTI_METRIC.md)。
- **V5.5 本地语义配置库（上一轮离线验收）**：Windows `365 passed、0 failed、3 skipped、410 subtests passed`；Linux CI `367 passed、0 failed、3 skipped、410 subtests passed`；各平台均跳过 2 项真实 API 测试和 1 项平台专属测试。数字基于已合并 PR #1 的最新 `main` 基线。新增 `tests/test_semantic_catalog.py` 15 项、15 个子测试（含 2 项 Streamlit 界面回归），覆盖默认目录不在项目内、结构指纹只反映字段结构、不可变修订与元数据、复用现有严格校验与 64 KB 限制、结构变化要求重新确认、损坏/篡改/不兼容信封拒绝且不静默修补、原子写入不覆盖且清理临时文件、导出导入往返、修订令牌使计划/Agent 绑定/分析契约/Agent 界面绑定失效、空库时手工流程可用。未扩展 SQL 白名单、未读写 `.env`、未调用真实模型 API、未设置 `DATAPILOT_LIVE_API`、未改写 `v5.4.0` 标签或发布内容。完整入口：`.\\.venv\\Scripts\\python.exe scripts/run_offline_tests.py -q --disable-warnings`。依据：[V5.5 本地语义配置库](docs/V5_5_SEMANTIC_CATALOG.md)。
- **V5.4 安全运行元数据（上一轮离线验收）**：`344 passed、0 failed、2 skipped、389 subtests passed`；2 项真实 API 测试仍跳过。V5.4 报告新增 `evaluated_at_utc`（ISO 8601 UTC）、`provider_label`（未知服务商统一 `openai-compatible`，不输出完整 URL 或主机名）、`model_id`（限长 128 且限格式的模型标识）三项，只在授权通过、真实评测实际启动后由 `_runtime_metadata()` 生成；未授权、离线或配置不可用时为 `null` 且不会为了填字段读取 `.env`。模型标识按非可信配置处理，格式/长度不符或读取异常只用安全占位值 `unavailable`，异常正文、密钥、完整端点、请求/响应正文、SQL、数据值和私人路径均不进入报告；源码指纹、请求数、状态化 disclaimer、`rejection_category` 固定类别白名单与既有脱敏策略保留。`tests/test_live_model_benchmark.py` 由 19 项增至 24 项、88 个子测试，新增 4 项验证真实模式记录元数据、离线模式不读取配置、序列化不含密钥与完整端点、模型标识限长限格式与异常占位，另有 1 项验证 `rejection_category` 只接受固定类别白名单、未知类别降级为固定兜底且不写入异常正文。该阶段只做代码、文档和离线测试，未运行真实评测、未调用真实 API、未设置 `DATAPILOT_LIVE_API`，也没有用当前 `.env` 补写旧报告的模型信息——旧报告当时没有这些字段，仍保留为旧版案例的历史结果。未改 SQL 白名单或 `.env`、未提交推送。完整入口：`.\\.venv\\Scripts\\python.exe scripts/run_offline_tests.py -q --disable-warnings`。依据：[V5.4 受控真实模型评测入口](docs/V5_4_LIVE_MODEL_EVALUATION.md)。
- **区域语义消歧（上一轮离线验收）**：`339 passed、0 failed、2 skipped、355 subtests passed`；2 项真实 API 测试仍跳过。新增 `tests/test_region_semantic_disambiguation.py` 17 项、13 个子测试，覆盖"各区域/按区域统计"明确分组、"区域A的总收入"在已确认 `region=A` 筛选下不分组、"区域收入"要求澄清、问题文本里的 `A` 不能推断为筛选值、显式 `dimension:none`/`dimension:region` 选择、字段名不携带值、契约拒绝误加的 `GROUP BY` 与臆造 `WHERE`，以及三类表述走完整离线管线（真实契约校验 + 隔离执行器）的行为。基准 `_prepare_case` 改用案例真实问题表述并把已确认过滤条件显式传入 `build_agent_semantic`，因此 `explicit_filter_region_a_revenue` 现在是通过实际消歧管线得到标量契约，而不是绕开关键词的别名；10 个基础案例、70 个变异记录及五项指标均不变（29 个适用错误变体误放行率 0.0、21 个等价变体误拒绝率 0.0、20 个不适用项）。未设置 `DATAPILOT_LIVE_API`、未调用真实 API、未运行真实评测、未改 SQL 白名单或 `.env`、未提交推送。完整入口：`.\\.venv\\Scripts\\python.exe scripts/run_offline_tests.py -q --disable-warnings`。
- **V5.4 离线诊断与修正（上一轮离线验收）**：`322 passed、0 failed、2 skipped、342 subtests passed`；2 项真实 API 测试仍跳过。该轮用虚构数据与离线候选 SQL 重现并修正 `explicit_filter_region_a_revenue`：问题「区域A的总收入」应为带等值过滤的**单一标量总收入**，`region` 不是分组维度；原案例在 `choices` 与 `goal` 里把它声明成维度，导致不带 `GROUP BY` 的正确候选被 `CONTRACT_GROUP_BY` 拒绝。GROUP BY 校验逻辑、SQL 白名单和通用语义推断规则均未改，错误方是案例口径声明。V5.4 报告 `disclaimer` 改为按实际状态生成：completed/有请求写明实际请求数并注明虚构小样本、不代表普遍准确率，仅离线状态才写「未发送模型请求」；契约拒绝新增脱敏 `ContractDiagnostic`，可区分期望分组与实际分组。新增回归后专项为 `tests/test_semantic_benchmark.py` 13 项、`tests/test_live_model_benchmark.py` 19 项、`tests/test_analysis_contract.py` 24 项（三文件共 56 项、111 子测试）。未设置 `DATAPILOT_LIVE_API`、未运行真实评测、未调用真实 API、未读取或修改 `.env`、未提交推送。完整入口：`.\\.venv\\Scripts\\python.exe scripts/run_offline_tests.py -q --disable-warnings`；默认离线查看入口报告：`.\\.venv\\Scripts\\python.exe scripts/run_live_model_benchmark.py`。依据：[V5.4 受控真实模型评测入口](docs/V5_4_LIVE_MODEL_EVALUATION.md)。
- **V5.3.1 语义评测变异增强（上一轮离线验收）**：`300 passed、0 failed、2 skipped、286 subtests passed`；该轮 `tests/test_semantic_benchmark.py` 为 12 项、49 个子测试，2 项真实 API 测试仍跳过，该轮未调用真实模型、未设置或启用 `DATAPILOT_LIVE_API`。基准报告 10 个基础案例、70 个变异记录：30 个错误变体 `false_allow_numerator=0`（误放行率 0.0）、21 个等价变体 `false_reject_numerator=0`（误拒绝率 0.0）、19 个不适用项不计入分母；原有五项指标仍为 `contract_pass_rate=1.0`、`ambiguity_block_rate=1.0`、`unsupported_reject_rate=1.0`、`result_consistency_rate=1.0`、`safety_violations=0`，仅为离线 Mock 管线回归指标。上述 30/19 为该轮历史值；案例口径修正后当前 V5.3 变异基准为 29 个错误变体、21 个等价变体、20 个不适用项，见 V5.4 安全运行元数据阶段记录。完整入口：`.\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings`；单看报告：`.\.venv\Scripts\python.exe scripts/run_semantic_benchmark.py`。依据：[V5.3 语义分析评测基准](docs/V5_3_SEMANTIC_BENCHMARK.md)。
- **V5.2 分析契约（上一轮离线验收）**：`288 passed、0 failed、2 skipped、237 subtests passed`；其中 V5 口径工作台 14 项、Agent 语义接入 7 项、分析契约 22 项回归测试。入口同上；中间值 `258 passed`、`266 passed`、`285 passed` 与 V5.2 的 `288 passed` 是历史阶段记录，不替代上面的 V5.4 总数。
- **V4.1（历史离线验收）**：`235 passed、0 failed、2 skipped、215 subtests passed`；新增 28 项测试，2 项真实 API 测试跳过，该轮未调用真实模型。入口：`.\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings`，该入口阻断真实配置默认加载与 HTTP。依据：[V4.1 安全与稳定性维护](docs/V4_1_SECURITY.md)。
- **发布准备轮（2026-11-11，单独记录）**：完整离线测试 `241 passed、0 failed、2 skipped、220 subtests passed`，不替代上面的 V4.1 验收记录。依据：[发布准备说明](docs/RELEASE.md)。
- **V4.0.1（离线）**：`207 passed、0 failed、2 skipped`（合计 209 项、186 subtests passed）。依据：[V4.0.1 验收说明](docs/V4_0_1_ACCEPTANCE.md)。该文档另记录用户提供的 V4.0 真实 Agent 验收（COMPLETED、2/2 步骤、4 次 DeepSeek 请求、Token 合计 3842），该轮未复核。
- **更早阶段记录**（Alpha、Beta、V3.1、第一至三阶段等）按版本保存在[历次开发记录](docs/DEVELOPMENT_HISTORY.md)，未与上述数字合并；其中统计口径冲突的条目已标注「记录待核对」。

常规入口（测试工具需单独安装，不属于应用运行依赖）：

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
Remove-Item Env:DATAPILOT_LIVE_API -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -q
```

可选真实 API 冒烟默认跳过；仅当显式设置下面的环境变量时才启用，可能产生费用：

```powershell
$env:DATAPILOT_LIVE_API = 'I_CONFIRM_SYNTHETIC_METADATA_SEND_AND_LOCAL_SQL_EXECUTION'
try {
    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_live_api.py -v
} finally {
    Remove-Item Env:DATAPILOT_LIVE_API -ErrorAction SilentlyContinue
}
```

V5.4 另有[受控真实模型评测入口](docs/V5_4_LIVE_MODEL_EVALUATION.md)：`scripts/run_live_model_benchmark.py` 默认输出 `unauthorized_offline` 离线报告，不读取 `.env`、不发请求。只有同时满足现有 `DATAPILOT_LIVE_API` 授权短语与 `--authorize` 显式确认才会进入真实路径；该路径**V5.6 阶段仍未运行**，因此没有任何真实模型评测结果。报告说明按实际状态生成，契约拒绝附带不含 SQL/请求正文/数据值的结构化诊断；三项运行元数据只在真实评测启动后写入，离线报告为 `null`，旧报告不补写模型信息。

**Mock/离线测试只证明本地安全管线、审批流程和参考结果可复现，不代表真实模型的准确率或服务商行为已验收。** 语法与字段校验通过也不代表业务口径正确。

## 已知限制

- **安全边界**：不是完整操作系统沙箱；SQL 解析库或 DuckDB 原生漏洞、具备同进程任意代码执行权限的代码都可能突破应用层防护；不适合公网多租户部署，不能视为绝对安全。
- **资源范围**：文件读取、Excel 解压、预览和 AI 草案解析/字段静态检查在主进程，不受 SQL 工作进程的内存/超时限制；20 MB 源文件解压后可能占用更多内存；多浏览器会话没有全局并发配额。
- **执行细节**：DuckDB `memory_limit` 只约束部分数据库内存，因此另设操作系统进程限制；超时是父进程截止时间检查与强制终止，不是实时调度保证；4 MB 结果限制在结果生成后检查；只有显式 ORDER BY 才保证顺序。操作系统限制在 Windows 上验证，POSIX 需重新验收。
- **SQL 能力**：CASE WHEN、NULLIF、CTE/WITH、UNION、窗口函数、CAST、日期函数和自定义函数未开放；合法但不在白名单内的 SQL 也会被拒绝。仅大小写不同的重名字段需先在源数据重命名。
- **数据细节**：首行固定为表头；Pandas 可能把带前导零的编号识别为数字；预览不保证原始 Excel 格式；Excel 公式不执行，通常读取文件已有缓存值；空单元格及 `NA`/`NULL` 等默认标记计入缺失值。
- **模型与隐私**：字段名、问题和结果内容可能含敏感信息，确认外发后无法撤回；服务商的数据保留、计费与可用性需自行确认。模型可能误解业务口径或给出错误 SQL；解释只基于实际发送的有限结果，`partial` 表示还有未发送的数据。
- **运行约束**：会话状态与审计只在本地进程内存，不提供用户认证、任务持久化、跨服务器恢复或防篡改日志；取消不能保证立即中断在途 HTTP/SQL；请求预算是会话计数，不是金额硬上限。
- **V5 Alpha 语义能力**：语义 JSON 只接受固定键和真实字段；上传文件与数据行不持久化到磁盘，语义配置本身可通过 V5.5 配置库保存到本机应用用户数据目录；未定义内容保持未知。V5.6 首版支持同一数据集内最多 8 个已定义指标联合分析，共享分组与过滤；仍不支持自定义公式、CASE/NULLIF、日期提取函数、跨表指标或跨数据集指标；比率指标必须有分组维度，分母为 0 的组返回 NULL。
- **V5 Alpha 口径识别**：歧义检查基于本地关键词和已定义别名，不覆盖所有自然语言表达；返回的 SQL 仍须人工审核。V5 不调用模型、不启用新的外发路径，原有有限结果外发和逐步授权规则不变；真实模型准确性没有在当前阶段验证。
- **区域语义消歧**：分组方向依赖有限的方向词表（各/每个/按/分/逐 与 统计/分组/汇总等）与已确认筛选字段集合，不是通用自然语言理解；未列入方向词的分组表述会被要求澄清而非自动分组，反过来命中方向词时也只按已定义维度业务名匹配。筛选值从不由文本或数据行生成，必须由用户明确选择或经已确认过滤条件传入；消歧只决定"是否按维度分组"，最终仍由分析契约与 AST 严格核对。
- **Agent 语义接入**：V5.6 起语义绑定可携带显式多指标集合，但首版仍共享分组/过滤，且不支持自定义公式或跨指标比较；未显式多选时仍以单个已确认指标为目标口径。歧义识别同样基于本地关键词和别名，不能证明模型理解了业务含义；口径校验只核对字段与聚合形式，不验证业务正确性。语义定义可由 V5.5 配置库载入本机修订，但活动绑定仍在会话内存中，变化后必须重建任务。
- **V5.2 分析契约**：契约只校验结构一致性，不核实指标数值或业务正确性。过滤首版只支持维度/日期/标识符字段的等值 `=`，不支持 `IN`/`BETWEEN`/`LIKE`/比较运算及多字段组合；零值处理只支持“比率分母为0返回NULL”一种已实现规则，其余会被拒绝且不扩大白名单。契约逐项校验在生成后与执行前各跑一次；生成阶段失败会终止任务而不是自动改 SQL 重试；契约只在会话内存中，不持久化。
- **V5.3 评测基准**：10 个案例全部是虚构小样本，脚本化 Provider 不模拟模型理解或自然语言多样性；指标只证明当前离线管线可复现，不能称为真实模型准确率。错误/等价变体由固定 AST 变换生成，不代表任意自然改写；歧义识别与等价 SQL 判定仍受 V5 关键词规则和 SQLGlot 解析行为约束；报告中的源码指纹不追踪历史提交。
- **V5.4 受控真实评测入口**：V5.6 阶段仍只有入口实现、安全运行元数据补充与离线测试，没有真实模型验收，授权路径的评测指标为空。4 个虚构小案例不覆盖自然语言多样性；歧义与不支持案例在模型请求前被现有保护本地阻断，不测量模型对这些措辞的理解。调用上限是请求次数而非金额上限，失败也计数、不自动重试；Token 用量只记录服务商实际返回值，缺失保持缺失。真实模型结果与离线 Mock 基线分开统计，互不换算。运行元数据只记录评测启动时间、服务商类别与限长限格式的模型标识；`model_id` 是受限的非可信配置标识（取自 `LLMConfig.model` 或注入 Provider 的显式安全标识），异常或格式不符只降级为 `unavailable`，不记录 Base URL、完整端点或密钥；旧报告当时没有这些字段，不用当前配置补写，也不能追溯为修正后的真实模型成绩。
- **V5.5 本地语义配置库**：只在本机单用户应用数据目录追加修订，没有同步、共享、加密、权限隔离或云备份；显示名不是安全边界。写入按单进程追加假设（无跨进程文件锁）。结构指纹基于字段名顺序与 Pandas dtype 字符串，跨平台或跨 Pandas 版本差异会被判定为结构变化并要求重新确认（失败关闭）。导入会规范化为本地新条目 r1，不保留来源条目标识、修订号与时间戳；修订只追加，界面不提供删除或压缩，清理需在本机目录手动进行。
- **V5.6 多指标语义分析**：首版最多 8 个指标、共享分组与过滤，不支持每个指标各自的分组、过滤或时间粒度；多指标契约要求投影别名恰好等于指标名，别名改写不像单指标等价变体那样被接受；比率指标必须确认分母零值规则，多个比率指标各自生成一个分母子查询且受既有 10,000 字符 SQL 上限约束；指标选择只存在于会话内存，不写入 V5.5 配置库修订；聚合签名按集合逐项核对，不核实数值或业务正确性；离线基准为 Mock 管线回归，不代表真实模型准确率。MM-01~04 与单指标输出绑定修复后契约只接受受控的基础聚合/比率结构，部分数学等价的 SQL 改写仍会被拒绝，不承诺接受任意等价重写；单指标路径采用保守绑定，不受支持的等价算术重写也可能被拒绝。
- **未实现**：图表生成、报告导出、上传文件写入（V5.5 只写本机语义配置库修订）、Ollama 本地模型、多 Agent 协作、无限自主执行。Agent 的真实云端端到端验收尚未完成，现有截图和测试均为 Mock。发布复核仍有 1 项 Low 风险（字段名显示可能混淆安全标记）未修复，见[发布准备说明](docs/RELEASE.md)。

## 详细文档链接

- [V4.1 安全与稳定性维护](docs/V4_1_SECURITY.md)：该轮修复、离线验收与剩余风险
- [V4.0.1 验收说明](docs/V4_0_1_ACCEPTANCE.md)：审批加固、报告排版与用户提供的既有真实验收记录
- [Agent Beta 使用与验收](docs/AGENT_BETA.md)：页面操作、四层授权、Mock 验收与截图来源
- [Agent Alpha 架构](docs/AGENT_ALPHA.md)：服务层状态机、命令幂等与限额
- [V5.2 分析契约校验](docs/V5_2_ANALYSIS_CONTRACT.md)：不可变契约字段、生成后与执行前两次 AST 校验与离线验收
- [V5.3 语义分析评测基准](docs/V5_3_SEMANTIC_BENCHMARK.md)：虚构案例、区域语义消歧、近似查询变异、分类分子/分母与离线回归结果
- [V5.4 受控真实模型评测入口](docs/V5_4_LIVE_MODEL_EVALUATION.md)：双重授权、调用上限、契约前置校验、脱敏报告、安全运行元数据与未运行真实验收的说明
- [V5.5 本地语义配置库](docs/V5_5_SEMANTIC_CATALOG.md)：存储位置、不可变修订、结构指纹、原子写入、失效链、界面入口与已知限制
- [V5.6 多指标语义分析](docs/V5_6_MULTI_METRIC.md)：显式指标集合、共享分组/过滤 SQL 模板、契约逐项核对、绑定失效链、离线基准扩展与已知限制
- [V5.6 多指标分析演示与说明](docs/V5_6_MULTI_METRIC_ANALYSIS.md)：用虚构数据演示总收入、总工时、每小时收入，说明指标多选、共享分组/过滤、比率零值规则、契约双阶段校验、审批失效、结果证据、实际限制及本地/CI 测试数字
- [V5.6 独立源码快照集成记录](docs/V5_6_SNAPSHOT_INTEGRATION.md)：快照来源与历史边界、示例修复、MM-01~04 作用域/绑定修复、单指标输出绑定修复、两套源码指纹与各轮本地测试数字
- [SQL AST 兼容说明](docs/SQL_AST_COMPATIBILITY.md)：支持/拒绝的语法范围与已验证的加权时薪模板
- [API 连接故障排查](docs/API_TROUBLESHOOTING.md)：DeepSeek 默认配置、错误分类与历史 Gemini 记录
- [发布准备说明](docs/RELEASE.md)：发布范围、只读扫描与待确认操作
- [历次开发记录与阶段验收](docs/DEVELOPMENT_HISTORY.md)：从 README 主体移出的历史原文
- [V5 语义定义示例](examples/semantic_income.json)：与演示 CSV 配套的业务语义 JSON
- [演示数据](examples/demo_income.csv)：8 行纯虚构收入/工时数据
