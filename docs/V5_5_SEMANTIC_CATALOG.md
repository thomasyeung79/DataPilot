# V5.5 本地语义配置库

本轮在 `feature/v5.5-semantic-catalog` 分支实现「本地语义配置库」：把 V5 业务语义定义保存在
本机应用用户数据目录，可加载、复制修订、导入和导出；每次编辑只追加不可变新修订，并把修订
身份接入既有失效链。实现不扩大 SQL 白名单、不读写 `.env`、不调用真实模型 API，
也不改写 `v5.4.0` 标签或发布内容。

## 1. 目标与边界

- 只保存**语义配置文本**与必要元数据：格式版本、条目标识、修订号、UTC 创建时间、
  显示名、内容指纹、结构指纹。
- **不保存**数据行、样本、原文件路径、密钥、API 配置、Base URL、模型请求/响应正文或 SQL。
- 存储位置是应用用户数据目录，**不写入仓库示例目录 `examples/`，也不写入项目数据库目录 `data/`**。
- 纯服务层 `src/semantic_catalog.py` 不连接 Streamlit、不创建 Provider、不读取 `.env`、
  不发起网络请求、不访问数据行；界面入口在 `src/semantic_ui.py`。

## 2. 存储位置

默认目录由 `default_catalog_dir()` 决定：

| 平台 | 目录 |
| --- | --- |
| Windows | `%LOCALAPPDATA%\DataPilot\semantic_catalog`（缺少时用 `%APPDATA%`） |
| macOS | `~/Library/Application Support/DataPilot/semantic_catalog` |
| Linux/其他 | `$XDG_DATA_HOME/DataPilot/semantic_catalog`，缺少时 `~/.local/share/DataPilot/semantic_catalog` |

可用环境变量 `DATAPILOT_SEMANTIC_CATALOG_DIR` 显式覆盖；若覆盖路径位于项目目录内会被拒绝
（`CATALOG_IO`），以保证不落入 `examples/` 或 `data/`。显式 `base_dir` 注入仅用于离线测试或
自定义部署。目录结构：

```
<配置库目录>/
  entries/
    <entry_id>/                # 32 位小写十六进制 UUID
      revision-000001.json
      revision-000002.json
      ...
```

每个修订是独立文件，写入后不再改写；`save_revision()` 只追加新的修订文件。

## 3. 修订模型与文件格式

`CatalogRevision` 与 `CatalogEntry` 都是 frozen dataclass，修订集合为 tuple，构造后不提供改写入口。
每次编辑生成新修订，保留：

| 字段 | 含义 |
| --- | --- |
| `catalog_format_version` | 信封格式版本，当前为 `1` |
| `entry_id` | 稳定条目标识（UUID hex） |
| `revision` | 从 1 起递增的修订号 |
| `created_at_utc` | ISO 8601 UTC 时间戳（秒精度） |
| `label` | 可选显示名（≤80 字符，不含控制字符与路径分隔符） |
| `config_text` | 经 `parse_semantic_config` 规范化后的语义 JSON 文本 |
| `content_fingerprint` | `sha256(config_text)`，与 `SemanticConfig.fingerprint` 一致 |
| `schema_fingerprint` | 数据集字段结构指纹 |

`binding_token()` 由格式版本、条目标识、修订号、时间戳、内容指纹与结构指纹共同计算。
即使两个修订内容完全相同，修订号或时间戳不同也会产生不同令牌，用于失效链。

`dataset_schema_fingerprint(frame)` 只读取字段名（有序）与字段类型字符串，经 `encode_json`
序列化后取 SHA-256；不读取数据行、样本或文件信息。列名、列顺序或 dtype 变化都会改变指纹。
字段角色、指标、时间桶等语义内容仍由 `content_fingerprint` 覆盖。

## 4. 严格校验、大小限制与原子写入

- 复用 `src/semantic_v5.py` 的 `parse_semantic_config` / `_parse_json` 与 `MAX_CONFIG_BYTES`（64 KB）：
  重复键、NaN、未知顶层键、未知字段、无效角色/聚合、超长文本一律拒绝。
- 信封文件上限 `MAX_ENVELOPE_BYTES = 64 KB + 4 KB`（元数据固定余量）；`读取时最多读取上限加 1 字节，超限会在完整载入前拒绝，避免异常大文件造成无界内存占用；`config_text` 单独再受
  64 KB 限制。
- `_decode_envelope` 要求键集合**完全相等**、格式版本匹配、条目标识/修订号/时间戳/指纹格式合法、
  `config_text` 通过现有严格 JSON 解析且内容指纹匹配。未知键、缺失键、篡改内容或指纹、
  非 UTF-8、截断 JSON、重复键都会抛 `CatalogError`，**不静默修补、不填充默认值、不跳过损坏文件**。
- `list_entries()` 还校验修订元数据与文件名一致、修订号从 1 连续；根目录或条目目录内出现无法识别的项目或或
  空条目目录时整体拒绝加载。
- 写入采用临时文件 + `flush`/`fsync` + `os.replace` 原子替换；已存在的修订文件绝不覆盖。
  写入失败会清理临时文件与本次创建的空条目目录，不留导致后续加载失败的空壳。

## 5. 结构变化要求重新确认

`load_revision()`、`save_revision()`、`import_revision()` 都会调用 `_verify_revision()`：
先比对 `schema_fingerprint`，再用当前 DataFrame 重新执行 `parse_semantic_config`，最后核对内容指纹。
结构不一致抛 `CATALOG_SCHEMA_CHANGED`，界面显示「数据集字段结构已变化，请重新确认语义配置后再载入」，
并只允许把修订文本**放入编辑器**；用户必须显式修改/重新校验并点击「校验并载入语义定义」后才会激活，
系统不会自动修补配置、不会跳过结构指纹。

## 6. 修订变化的失效链

`SemanticConfig` 新增 `revision_token`（默认空，仅界面载入配置库修订时赋值）。该令牌参与：

- `semantic_v5._binding()` 与 `ControlledPlan.revision_token`：`execute_plan()` 核对令牌，
  不一致抛 `BINDING_INVALID`，旧 SQL 审批失效。
- `src/agent_semantic.py` 的 `build_agent_semantic()` binding。
- `src/analysis_contract.py` 的 `contract_id`（由 `context.binding` 派生）：新契约编号，
  旧分析契约失效。
- `src/agent_ui.py` 的 `agent_binding_digest()`：绑定变化触发 `_discard_task`，
  旧 Agent 任务及勾选状态失效。
- `src/semantic_ui.py` 的状态上下文摘要：载入新修订会清空既有计划、结果、依据与选择。

因此从配置库载入 r1 后切换到 r2（哪怕内容完全相同），旧任务、SQL 审批和分析契约都不再可用。
手工「校验并载入语义定义」的配置 `revision_token` 为空，保持原有流程不变。

## 7. 界面使用

在「业务口径分析（V5 Alpha）」区域的 expander「本地语义配置库（V5.5）」中：

1. **保存**：编辑语义 JSON 后填可选显示名，点击「保存为新配置」创建条目的 r1。
2. **修订选择**：下拉框显示 `条目 · 修订 · 时间 · 内容指纹 · 显示名`。
3. **载入**：点击「载入所选修订」→ 结构指纹与严格校验通过后激活该配置，编辑器同步为修订文本，
   页面显示「配置库修订绑定」摘要；所有旧状态清空。
4. **复制修订**：以所选条目为基础，用当前编辑器内容点击「以此修订为基础保存新修订」，
   追加不可变新修订（r+1），旧文件不改写。
5. **导出**：「导出所选修订（JSON）」生成严格信封 JSON，文件名只含条目前 8 位与修订号。
6. **导入**：上传信封 JSON → 严格校验与结构指纹核对通过 → 保存为**本地新条目 r1**（新条目标识、
   新时间戳），不覆盖既有文件；随后需显式选择并载入才会激活。

配置库为空时显示提示，原有的粘贴/导入语义 JSON、「校验并载入语义定义」及后续歧义确认、
受控 SQL、依据追踪流程完全保持可用。导入作为本地新条目而非「修补来源修订」，修订号重置为 1，
来源元数据不写入；内容指纹与结构指纹必须一致，否则拒绝。

## 8. 离线回归测试

`tests/test_semantic_catalog.py` 覆盖：默认目录不在项目内、结构指纹只反映字段结构、
不可变修订与元数据完整性、复用现有严格校验与 64 KB 限制、结构变化要求重新确认、
损坏/篡改/不兼容信封拒绝且不修补、超限文件读取前拒绝、根目录未知项拒绝、原子写入不覆盖且清理临时文件、导出导入往返、
修订令牌使计划/Agent 绑定/契约/Agent UI 绑定失效、无配置时手工流程可用，
以及两个 Streamlit 界面回归（空库可用、修订可载入并显示绑定）。

完整离线入口：

```
.\.venv\Scripts\python.exe scripts/run_offline_tests.py -q --disable-warnings
```

测试用临时目录注入 `base_dir`，不触碰真实应用数据目录。

## 9. 已知限制

- 配置为**本机单用户**存储，没有同步、共享、加密、权限隔离或云备份；显示名不是安全边界。
- 采用单进程追加写入假设：`os.replace` 前检查目标不存在，多进程同时写同一条目未做文件锁。
- 结构指纹基于字段名顺序与 Pandas dtype 字符串；跨平台或跨 Pandas 版本 dtype 字符串不同会
  被判定为结构变化，需要重新确认（失败关闭）。
- 导入会规范化为本地新条目 r1，不保留来源条目标识、来源修订号与来源时间戳；这是显式设计，
  不是静默修补内容。
- 配置库只保存语义定义，不保存数据文件、确认记录、审批状态或分析结果；切换数据集仍需重新载入。
- 修订只追加、不提供删除或压缩界面；清理需由用户在本机应用数据目录手动进行（本轮不提供
  自动删除，以免误删或绕过不可变性）。
- 不扩大 SQL 白名单，不改变 V5.2 契约校验与隔离执行器；本轮也没有运行真实评测或改写
  V5.4 标签/发布内容。
