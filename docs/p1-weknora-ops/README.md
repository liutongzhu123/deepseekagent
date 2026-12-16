# P1-3 WeKnora 运营与评测

> 当前状态（2026-12-07）：中汽专属运行栈以 `https://zqkb.yunanht.com` 为入口，SSH 目标为 `yunan-101`。只读检查确认 CNZ 6/6 容器运行、5/5 配置 healthcheck 的容器 healthy，`yunan-persist` 5/5 healthy；WeKnora app 配置为 `OIDC_AUTH_ENABLE=false`、`OIDC_AUTH_PKCE_ENABLED=true`、`FRONTEND_BASE_URL=https://zqkb.yunanht.com`。未登录访问认证提供方接口返回 401，只能说明该接口要求认证，不作为服务健康或 OIDC 状态证据。当前评测执行器没有 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID`，因此 22 条线上检索/引用评测与隔离恢复尚未完成。

> 环境命名：历史段落及脚本文件名中的 `testkb` 是此前沿用的运维命名，不是当前部署目标。新的只读检查、备份、升级或恢复任务必须显式使用 `yunan-101`，并在操作前核对 `cnz-weknora-*` 容器；不得据旧文档名称切换到其他环境。2026-12-03 的知识数量与合成夹具比对仍是历史数据证据，不代表本次重新读取了知识正文。

> 历史记录：2026-11-29 testkb 门禁检查曾记录 1 个管理员、0 个工作区、0 个知识库。该状态未经本轮复查，不代表当前线上状态。部署或评测前须重新只读检查实际工作区、知识库和成员权限。

恢复执行器的本地操作步骤见[隔离恢复演练操作手册](restore-runbook.md)。备份器、恢复执行器与 Compose 合同已合并到 `main`，通过本地 SSH 操作 testkb，无需部署工具代码到服务器；兼容快照已生成并验证。隔离冷恢复仍未执行，必须先确认快照仅含系统/合成资料，并取得合成资源参数和私密 API key。

## 1. 目标与范围

WeKnora 是 P0 的唯一知识底座。本轮处理计划中的四件事：

1. **发布幂等**：同一 `standard_id + revision` 重复发布只更新同一条 knowledge，不新增重复文档；
2. **知识库运营**：检查重复/解析失败/卡住记录；经人工核对后按显式 `--apply` 清理 P0 标准记录。摘要模型由 WeKnora Owner 管理界面维护；P0 key 不获得模型或 KB 管理能力；
3. **引用一致性**：发布正文的 `〔标准号 | 条款 | 页码 | 类型 | 项目〕` 头、`custom_metadata` 和 P0 本地记录互相对齐；
4. **评测基线**：20–30 条问答（库内命中、同义改写、库外拒答），记录命中率/拒答率/引用准确率/延迟。

不做：MCP、多轮会话、租户计费、WeKnora 权限体系重写。

## 2. 发布幂等与元数据

`app/weknora.py` 的 `publish_standard` 现在按以下顺序处理：

1. 如果本地记录已有 `weknora.knowledge_id`，先 `PUT /api/v1/knowledge/manual/{id}`；
2. 如果 PUT 404 或本地没有 ID，先按**确定性标题**（`P0 | <标准号> | <标准名>`）或
   `custom_metadata.p0_standard_id` 分页查找已有文档（改名/ID 丢失也能复用）；
3. 找到则复用/更新，多个同名时优先 `parse_status=completed`、更新时间最新的那条；找不到才 `POST` 新建；
4. 发布后写 `custom_metadata`：

   ```json
   {"p0_standard_id":"std_...","p0_standard_no":"Q/...","p0_name":"...",
    "p0_revision":3,"p0_project":"..."}
   ```

5. `p0_standard_id` 归属元数据写入失败会阻止 P0 登记发布；远端可能留下未登记的孤立知识，必须核对后再清理，不能按标题自动复用。

成功返回字段新增 `deduped`、`duplicates`、`metadata_updated`、`metadata_error`；元数据失败会作为发布错误返回，不再返回成功结果。

> 知识库标题只含标准号/名称，不含版本；重复发布更新同一条知识。来源标准号为空时回退到 P0 标准 ID。

## 3. 运营脚本

脚本：`scripts/weknora_ops.py`。默认只读；`--apply` 才删除/修改。

```bash
# 只读体检：KB 标识/模型设置 ID、解析状态分布、重复组、失败/卡住文档
.venv/bin/python scripts/weknora_ops.py status

# 输出 JSON / 留档
.venv/bin/python scripts/weknora_ops.py status --json --report /tmp/weknora-status.json

# 清理重复（保留 completed/最新），同时清理解析失败
# 先不加 --apply 看计划
.venv/bin/python scripts/weknora_ops.py cleanup --delete-failed
.venv/bin/python scripts/weknora_ops.py cleanup --delete-failed --apply

```

`status` 使用 P0 服务 key 的 `retrieve` 能力，不读取模型目录；`cleanup` 还需 `ingest` 才能删除 P0 标准记录。模型目录与 KB 摘要模型通过 WeKnora Owner 管理界面维护，不通过 P0 的 API key 管理脚本。

清理规则：

- 只处理标题以 `P0 |` 开头的重复组，避免误删其他知识库内容；
- 每组按 `parse_status=completed` 优先、`updated_at` 最新选择建议保留项；清理计划生成时，仍被 P0 已发布标准引用的 WeKnora knowledge ID 会受保护，不进入删除计划。若它不是建议保留项，脚本仍跳过删除，需先由业务流程解除或更新引用并人工复核；
- `--delete-failed` 只删除标题以 `P0 |` 开头且 `parse_status=failed` 的文档；其他失败资料只报告、不删除；`pending/processing/finalizing/deleting` 只在 `status` 中列出，不自动删；状态未知或字段不全的重复组整组跳过；
- 如果无法读取 P0 已发布知识引用，清理会直接失败，不生成删除计划；
- 删除是 WeKnora 异步任务，脚本报告每个 ID 的结果；失败会以非零退出并列出错误。

`--apply` 每次删除前都会重新读取 P0 引用及 WeKnora 当前标题/解析状态；如果任一读取失败则停止后续删除，若 ID 新增引用、标题变化或状态变化则跳过。由于 P0 发布、WeKnora 手工编辑/重解析与独立清理命令不共享跨进程锁，执行实际清理前必须暂停这些写入并等待解析任务结束，并确保脚本使用与目标 P0 实例相同的数据源配置；预览计划不能替代维护窗口。

摘要模型由 WeKnora Owner 在 KB 设置界面选择。P0 的 status 报告 KB 中已有的 `summary_model_id`，若未配置则告警；不调用 `GET /models` 或 `PATCH /knowledge-bases/{kb}`，因此 P0 服务 key 无需 `manage_models` 或 `manage_kbs`。

## 4. 权限与审计口径

P0 是 WeKnora 业务知识库的唯一写入方；权限映射：

| 中汽角色 | 业务操作 | WeKnora 侧权限 |
| --- | --- | --- |
| 系统管理员（`admin`） | 通过 P0 管理知识库、标准发布和授权范围 | 不向浏览器发 WeKnora key；知识写入由 P0 服务端执行。WeKnora 管理凭据仅限受控运维任务 |
| 业务经理（`business_manager`） | 按客户/项目范围查询知识、使用报价与委托流程 | 经 P0 服务端代理检索；不持有 WeKnora 个人 key 或管理权限 |
| 技术部门（`technical`） | 按项目范围查询知识，并维护业务定义的排期/加急数据 | 经 P0 服务端代理检索；不因技术角色获得 WeKnora 管理或写入权限 |
| 新客户/小微客户（`customer`） | 仅经小程序使用获准的客服/报价能力 | 不直接登录 WeKnora；服务端按客户身份和资源范围代理检索 |

- P0 侧发布/问答/审计事件写 `audit_events`（或 JSONL）：`standard_published`、
  `standard_asked`、`task_failed` 等；WeKnora 直接访问只给运维/管理员。
- P0 服务 key 只保留 KB 限定的 `retrieve + ingest`；status 不调用模型管理 API，清理仅处理 P0 前缀记录。WeKnora 的模型和 KB 设置只由 Owner UI 管理，不向 P0 或 ops 脚本发放 `manage_models` / `manage_kbs` API key。
- 历史 `admin/reviewer/sales/viewer` 是旧 P0 权限名，不是中汽角色。历史 reviewer 的报告审核/标准复核授权逐账号确认，确认前不迁移、不自动映射；该项审核授权不等同于 WeKnora 知识管理权限。新账号只使用上述四个角色，数据范围另行授权。
- 新业务经理/技术账号默认启用显式项目范围；空授权列表不会从 WeKnora 检索任何项目知识，`*` 才是明确的全项目授权。P0 在发送检索请求前按账号项目过滤已发布知识；旧账号在迁移标记前保留原兼容行为。
- 知识库权限映射先以本文为准；后续若开放客户直接访问，再按 WeKnora 空间/租户权限实现。

## 5. 问答评测

脚本：`scripts/run_weknora_eval.py`；数据集：`eval/weknora_qa.demo.json`（22 条，合成标准，随仓库提交）。

```bash
# 本地/CI：不依赖 WeKnora，跑关键词基线
.venv/bin/python scripts/run_weknora_eval.py \
  --dataset eval/weknora_qa.demo.json --mode keyword \
  --report /tmp/eval.json --markdown /tmp/eval.md

# 生产：用已发布 KB + WeKnora
.venv/bin/python scripts/run_weknora_eval.py \
  --dataset eval/weknora_qa.demo.json --from-store --mode weknora \
  --report /tmp/eval-weknora.json
```

- `--from-store` 从 `standard_store.published_kbs()` 取已发布 KB，不再使用数据集里的 `kbs`；
- 在线评测要求所有本地 KB 都有对应的 WeKnora knowledge ID，且最多 20 个；缺失或超限会在任何网络请求前拒绝。若评测仓库内的单条合成样例，可用 `--knowledge-id <合成知识ID>` 覆盖为精确单条范围；不要把没有 ID 的 demo 数据直接发到线上 KB 搜索；
- 用例字段：`expect=hit|refuse`、`standard_no`、`clause`、`tag=direct|paraphrase|out_of_kb`；
- 库外拒答要求返回布尔值 `found=false`、空列表 `citations=[]` 且执行无错误。带引用、缺字段、类型不符或调用失败都不计为正确拒答。严格评测与混合检索、重排对比采用相同口径。
- 指标：库内命中率、库外拒答率、引用准确率（标准号+条款）、平均/P95 延迟、按标签拆分；
- `--strict` 任一条失败即退出 1，可用于发布门禁；
- CLI 的 JSON 报告在 `provenance` 中保存本地评测代码提交、工作树状态、UTC 开始时间和题集原始字节的 SHA-256。Markdown 同步展示。核对 PR 时要求提交与待验 SHA 一致、工作树为 `clean`、题集摘要一致且实际模式为 `weknora`。目标服务器版本需另行核对。
- `dirty` 表示存在本地改动，`changed` 表示评测前后 Git 记录不同，`unknown` 表示无法核实。后三种状态都不能证明某个提交已通过验收。脚本仅记录证据，不改变 `--strict` 的问答判定。使用 `--from-store` 时题集摘要不包含外部知识库内容。
- 生产评测数据集应替换为客户真实标准/问法与金标准，当前 demo 数据只验证评测口径，不代表业务指标。

本地 demo 基线（关键词模式，`eval-demo.md`）：

- 22 条：6 条直接命中、8 条同义改写、8 条库外拒答；
- 库内命中 9/14（64.3%），库外拒答 8/8（100%），引用准确 64.3%，平均 0.1 ms；
- 同义改写是关键词基线的弱项；生产应用 WeKnora 混合检索 + 阈值重跑，作为对照。

## 6. 验证

- `tests/test_weknora_ops.py`：同名复用不新建、无匹配才新建、`custom_metadata` 写入、
  清理计划/执行、demo 评测指标、未知标准号+已知条款必须拒答；
- 全量测试：`92 passed, 2 skipped`（本地 PostgreSQL）；
- 发布幂等测试用 `httpx.MockTransport` 模拟 WeKnora API，不访问真实知识库。

## 7. 未完成 / 限制

- **线上运营检查未完成**：testkb 已确认有 1 个知识库、1 条与仓库合成夹具匹配的知识/资源及 7 个分块；本轮未读取正文。`status/cleanup` 未在线上执行，因此重复/失败知识的当前状态未知；先运行只读 `status` 并留档；
- **WeKnora 在线评测未完成**：22 条合成问答集和合成测试知识已准备，但本轮 shell 无评测 key，22 条线上检索和引用评测尚未运行。关键词基线只验证本地评测口径，不代表 WeKnora 或生产业务指标；
- 摘要模型需由 WeKnora Owner 在 KB 设置界面选择，P0 的最小权限 API key 不做该管理操作；
- 发布幂等依赖标题稳定；若人工改过 WeKnora 标题，仍需用 `custom_metadata` 或 ops 脚本处理；
- 清理 `failed` 文档会用 WeKnora 异步删除任务，脚本只确认任务已提交，最终删除结果需再跑
  `status` 复核；
- `models` 与 `summary` API 管理子命令已移除；Owner 通过 WeKnora KB 设置管理模型。P0 key 不包含 `manage_models` / `manage_kbs`。评测使用仅限合成 KB 的 `retrieve` key；P0 服务使用仅限中汽 KB 的 `retrieve + ingest` key。若知识 ID 多于 20 条，客户端拒绝请求而不省略过滤条件；KB 限定 key 遇到带 `knowledge_ids` 的 rerank 请求也会在本地拒绝，直到服务端完成并验证知识 ID 与 KB 绑定。

### 检索方式对比的适用范围

`p0/scripts/compare_retrieval.py` 是混合检索与重排的诊断工具。当前中汽接口在限定 knowledge_ids 时不支持重排，保留知识范围限制，线上验收仍运行 `run_weknora_eval.py --mode weknora --strict`。

对比报告的 `actual_modes` 按响应中的实际模式计数。缺少后端信息、回退到本地、知识范围错误、调用异常或重排标记不符时，该次请求不得分，并计入 `invalid_runs`。题集要求的条款、类型、项目名与页码需要同一条引用匹配。检索前依据范围规则正确拒答可以得分，但不计入 `confirmed_runs` 或延迟。任一组存在异常或没有确认过检索路径的样本时，命令保存诊断报告并退出 1。退出 0 仅表示两组数据可对比，具体命中率和拒答率见报告。
