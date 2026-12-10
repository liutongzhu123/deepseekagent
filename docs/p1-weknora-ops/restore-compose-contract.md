# CNZ WeKnora 临时恢复栈配置合同

## 范围与当前状态

`scripts/cnz_restore_compose_contract.py` 读取已渲染的 Compose JSON 和权限受限的快照镜像 ID 清单，验证 CNZ 服务拓扑，再生成唯一命名、不可对外发布端口的临时恢复配置。它不会启动容器、创建卷/网络、导入数据或清理资源。

此合同已用锁定的 WeKnora v0.9.1 源码和 CNZ `docker-compose.testkb.override.yml` 实际渲染核对：6 个服务、6 个镜像引用、5 个卷、0 个发布端口、1 个 internal bridge 网络。校验通过时，服务的 `pull_policy` 均为 `never`；PostgreSQL 健康探针改为 exec-form 参数，避免将用户名和数据库名送入 shell。镜像门禁验证快照记录的 6 个不可变 image ID 均在本机缓存中，并验证当前 CNZ 容器仍使用预期服务引用且运行中；恢复配置使用同仓库的不可变 RepoDigest 并将预期 image ID 写入恢复容器标签。因此快照镜像可与当前运行镜像不同，但恢复容器创建后仍须与快照 ID 完全相同。此结果是 Compose 配置检查；没有启动容器、创建卷/网络、导入数据或进行检索。internal bridge 仅表示没有外部路由；宿主机桥接地址及宿主机非 loopback 监听端口的可达性未动态验证。

## 失败场景与测试

| 编号 | 拒绝/约束 | 回归用例 |
|---|---|---|
| F1 | 临时项目名不符合小写 UTC 时间戳和随机后缀格式；Compose 项目名不得包含大写字符 | `test_F1_rejects_malformed_or_non_unique_project_identity` |
| F2 | 服务、卷、网络或 Compose 顶层结构不符 | `test_F2_rejects_unexpected_topology` |
| F3 | 发布端口、host/非 bridge 网络、额外主机映射、特权/设备、secrets/configs、未知服务字段、启动命令、健康探针漂移或 PostgreSQL shell 字符串注入 | `test_F3_rejects_exposed_or_host_integrated_resources` |
| F4 | 非预期主机 bind、release 配置缺失或 symlink | `test_F4_rejects_any_additional_host_bind`; `test_F4_rejects_symlinked_release_config_outside_release` |
| F5 | 注册/OIDC/profile 或 DB、Redis、Ollama 地址不符合本地服务合同 | `test_F5_requires_closed_cnz_auth_and_internal_service_endpoints` |
| F6 | 镜像引用、数据卷挂载与锁定的 CNZ 版式不符 | `test_F6_requires_expected_image_reference_and_exact_storage_layout` |
| F7 | 恢复镜像禁止 pull、build 和自动重启；API key 只写入确认是 tmpfs 的 `/dev/shm`，非 tmpfs 时拒绝 | `test_F7_disables_restart_and_build_for_temporary_recovery`; `test_F7_api_key_refuses_non_tmpfs_before_creating_secret_file` |
| F8 | 容器、卷、网络均使用唯一 restore 名称和标记 | `test_F8_assigns_unique_scoped_names_internal_network_and_labels` |
| F9 | 输入必须是私有普通文件并从已检查文件描述符读取；输出以 0600 权限原子发布且拒绝覆盖 | `test_F9_*` |
| F10 | 快照镜像清单不完整/本机缺少快照镜像、活动 CNZ 服务引用或运行态错误时拒绝；配置使用不可变 digest 固定快照镜像 | `test_F10_*` |
| F11 | 恢复后的 public 表名和行数必须与快照基线完全一致 | `test_F11_accepts_only_exact_restored_public_table_baseline` |
| F12 | 部署来源标记缺失、冲突、为 symlink 或与快照 SHA 不符时拒绝 | `test_F12_release_marker_accepts_one_exact_main_or_code_marker`; `test_F12_release_marker_rejects_symlink` |
| F13 | 生成的临时项目名必须为 Compose 接受的小写格式；随机后缀或时间格式异常时，在创建资源前拒绝 | `test_F13_generated_compose_project_name_uses_lowercase_utc_suffix` |
| F14 | 指纹采集必须显式检查命令退出状态；容器集合绑定六个固定服务，CNZ 卷集合绑定项目标签与五个 Compose 逻辑卷。前端没有 Health 字段时跳过该字段，但仍须完整采集容器 | `test_F9_fingerprint_requires_named_persistence_containers_to_match_project_and_health`; `test_F14_cnz_fingerprint_keeps_frontend_without_health_state_and_fails_closed` |
| F15 | 数据库恢复失败只显示精确白名单阶段/步骤，不回显 SQL、原始命令输出或 API key | `test_F8_F9_F12_remote_failures_are_sanitized`; `test_F15_database_failure_reports_only_allowlisted_step_markers`; `test_F15_api_key_that_matches_a_valid_step_name_is_not_echoed`; `test_F15_api_key_that_matches_a_valid_phase_name_is_not_echoed` |
| F17 | PostgreSQL 初始化阶段的 Unix socket 健康状态不能作为恢复就绪证明；必须在有界重试内通过 TCP 完成认证 `SELECT 1`，否则清理本次隔离资源且不导入数据库 | `test_F17_postgres_readiness_retries_until_authenticated_tcp_query_succeeds`; `test_F17_postgres_readiness_fails_closed_after_bounded_retries`; `test_F17_readiness_timeout_exits_before_database_import`; `test_F8_F9_F12_remote_failures_are_sanitized` |

## 实际恢复前的硬门槛

1. 只使用已合并至 `main` 的恢复编排；目标机禁止手工覆盖代码。
2. 先重新校验当前快照的 SHA-256 清单、权限和归档结构，并检查磁盘余量。新恢复验收还要求快照包含 `database-table-counts.txt`、`database_size_bytes`、runtime source fingerprint、运行 `.env`/`config.yaml` 的哈希和六个服务的 image ID（行数与数据库大小在写入服务停机窗口单独采集，不是与 `pg_dump` 同一数据库事务）；旧快照缺任一项时，必须重新生成快照。
3. 镜像 ID 门禁在生成配置时从已校验快照的 metadata 读取镜像 ID，并用 `docker image inspect <image-id>` 验证本机缓存；另行核对现运行容器服务引用、运行态和 Compose 项目身份。每个快照 image ID 必须有同仓库名的 RepoDigest，且 Docker 必须将该 digest 解析回同一 image ID；Compose 直接使用此不可变 digest 并设置 `pull_policy=never`，不改写共享 tag。容器创建后再次比较实际 `.Image` 与快照 ID 标签。完整恢复编排仍必须持有与部署脚本相同的部署锁。
4. 渲染输入和输出都只能放在权限受限的临时目录，不能打印 Compose JSON 或环境值。端口清除 override 必须参与最终渲染；合同会拒绝仍有发布端口的模型。
5. 恢复演练必须为容器、网络和卷使用全新的唯一项目名；前后复核标签筛出的五个 `yunan-persist` 容器与固定名称列表的容器 ID 完全相同、均健康，并比较其实际挂载的三个卷；同时复核原 CNZ 六容器和五卷指纹不变；最后只清理带本次 restore 标签的资源。
6. 当前执行器会逐表比较数据库行数（来自快照 `database-table-counts.txt`），并在启动任何恢复服务前，将文件、Redis、以及存在时的 Ollama 卷重新流式打包，与快照归档逐项比较路径、类型、大小和 SHA-256 内容摘要；缺失、多余或变化均停止恢复。它也检查各服务健康、应用 `/health`、隔离前端首页可响应，并对指定合成 knowledge ID 执行检索且要求返回非空内容。该卷内容核对证明解包结果在启动服务前与归档一致，不证明 Redis/Ollama 启动后的业务可用性。交互式登录仍未验证。

恢复执行器、镜像 ID 门禁和清理流程已合并到 `main`；这些本地执行工具经 SSH 操作目标机，不需要把工具代码部署到 testkb。testkb 已生成并验证一份 CNZ-only 快照，但隔离冷恢复、卷恢复及合成检索仍未执行；这不等于冷恢复验收。

### 本地复核记录（2026-12-02）

- HEAD `4caa772`，Python 3.12.13，使用 `p0/requirements.txt` 在 `/private/tmp/cnz-fulltest-venv` 隔离环境安装依赖；全仓 `python -m pytest -q`：**1,588 passed、42 skipped、5 warnings，31.74 秒**。最初沙箱内的 3 个 loopback mock 绑定受限；在允许绑定本机回环地址后完整重跑通过。没有访问外网或 testkb。
- 恢复和 Compose 合同针对性测试：**140 passed**；覆盖自定义 `DockerRootDir`、根目录读取失败/空值/相对路径/不存在路径、`df` 失败/异常输出、Docker/备份/临时目录空间不足、归档非法成员和 Compose 拓扑拒绝。
- 第二方只读安全复核 `4caa772`：未发现阻断项；确认容量门禁先于恢复资源创建，并确认隔离范围表述已收窄。复核没有连接线上 Docker 或验证宿主机接口连通性。
- testkb 只读重新渲染（2026-12-02）：正常 CNZ 配置为 6 个服务、2 个 loopback-only 发布端口，注册关闭、OIDC 关闭、profile 为 `cnz-knowledge-admin`；一次性 `bootstrap-app` 无端口、`restart=no`、无固定容器名，注册/OIDC/自助建空间/跨租户访问均关闭且 profile 未设置。只读取 Compose 渲染并输出摘要，没有启动服务或打印环境变量。完整 bootstrap 配置还包含常驻 `app` 定义；升级器实际通过 `run --rm --no-deps bootstrap-app` 仅运行一次性服务。
- 同日运行态只读检查：CNZ 6/6 容器运行，5 个配置了健康检查的服务均 healthy；frontend 未配置 Docker healthcheck，但从 app 容器访问 `http://frontend/` 返回 HTTP 200。WeKnora app `/health` 返回 HTTP 200；`yunan-persist` 5/5 容器均 healthy。没有重启或修改容器。
- `git diff --check main...HEAD` 通过。上述均为本地证据；数据库冷恢复、卷导入、合成知识实时检索、服务健康及清理后读回仍须在 testkb 执行并留存终态输出。

### 镜像快照绑定修正（2026-12-08）

- 首次 testkb 冷恢复在 `preflight` 安全停止；逐项只读诊断发现唯一失败条件：快照前端镜像 `sha256:562b7a8f…a36eac` 与当前运行前端镜像 `sha256:373f6332…9d9051` 不同。快照镜像仍在本机缓存，备份校验和、权限、部署源码指纹、配置/环境哈希、其余 5 个镜像和 CNZ/yunan-persist 健康状态均通过。
- 第二方安全复核发现临时 tag 的 inspect/tag/remove 存在 TOCTOU，已撤销该方案。现在要求快照镜像有同仓库名的不可变 RepoDigest，并核实该 digest 解析回快照 image ID；隔离 Compose 直接使用该 digest，禁止 pull/build，不创建或清理共享 tag。
- 一次性 WeKnora key 改存到确认过的 `/dev/shm` tmpfs，权限 0600，helper 只读挂载；正常 EXIT trap 删除并回读确认不存在。SIGKILL 时 trap 不运行，但该文件仍只在内存文件系统，重启后不会保留。新增非 tmpfs 拒绝用例。快照/运行镜像不同、缓存缺失、RepoDigest 缺失/仓库错配/不能解析回快照 ID、活动 CNZ 身份错误及创建后镜像 ID 不符也有对应回归。针对性本地测试与 shell/Python 语法检查通过后，仍须经 PR CI 和一次隔离冷恢复验收；首次失败未创建临时容器、卷、网络或目录。

### 最新进展（2026-12-03）

- PR #280（`85500ad`）修复 PostgreSQL 容器 stdin 转发；PR #281（`dfc86a7`）加入 psql quiet 模式，但实际失败根因是 `\gexec` 同时输出生成 SQL 和计数行。PR #282（`f0bb7be`）以会话临时表与 PL/pgSQL 动态计数替换 `\gexec`，并同步修改备份、恢复两端，固定只输出排序后的 `schema.table|count` 行。
- 针对性测试：备份器全组及恢复 SQL 合同/门禁共 **22 passed**；Python 编译和 `git diff --check` 通过。完整 `test_restore_cnz_weknora_testkb.py` 曾有 **74 passed、16 failed**；失败子进程被本机环境以 SIGKILL（137）终止，不能作为代码通过证据，需在 CI 或可运行子进程的环境重试。
- 在 testkb 活跃 PostgreSQL 上执行与备份/恢复脚本相同的计数 SQL：输出 **86 行、0 条格式错误**；不输出表名和记录数。SQL 仅创建会话临时表、不改持久表数据。此前失败快照为 172 行，其中 86 条是计数，86 条是 `\gexec` 生成 SQL，格式校验拒绝。
- 成功快照：`/var/backups/cnz-weknora/20261202T163547Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.CbuBj8`。独立 `sha256sum -c` 每项均 OK；目录权限 0700、文件权限 0600；计数 **86/86** 合格，无 `INCOMPLETE`。CNZ 六容器恢复运行，API `/health` 与前端 HTTP 200；`yunan-persist` **5/5 healthy**。
- 冷恢复仍需合成 KB ID、knowledge ID、可命中查询和本地私密环境的 `P0_WEKNORA_API_KEY`，并须确认完整快照仅含系统数据与合成资料。密钥不得进入聊天或命令行；收到非密钥参数、确认快照数据范围并确认私密变量存在后再继续。

## 恢复事务状态机

| 当前状态 | 事件 | 下一状态 | 必须保持的条件 |
|---|---|---|---|
| `START` | 输入和 main 版本校验通过 | `PREFLIGHT` | 输入快照是备份根目录的直接子目录；不输出环境变量或密钥 |
| `PREFLIGHT` | 拿到共享部署锁，快照/磁盘/运行栈检查通过 | `PREPARED` | `yunan-persist` 五服务健康指纹已记录；原 CNZ 服务不停止 |
| `PREPARED` | 唯一临时 Compose 模型通过合同校验并创建恢复资源 | `CREATED` | 无 host ports、无 pull/build、internal bridge 无外部路由，服务/卷/网均贴 restore 标签；不据此推断宿主机接口不可达 |
| `CREATED` | 归档解包、数据库恢复和逐表计数通过 | `RESTORED` | 所有容器实际镜像 ID 与预期标签一致；原栈未被挂载 |
| `RESTORED` | 健康检查及内部合成检索通过 | `VERIFIED` | `yunan-persist` 指纹与开始时相同 |
| `PREPARED` / `CREATED` / `RESTORED` / `VERIFIED` | 任一错误、超时或可捕获中断 | `CLEANING` | 清理只筛选本次 `cnz.restore.project` 标签的资源；`SIGKILL` 或主机掉电无法触发 trap，需先按标签盘点残留再继续 |
| `CLEANING` | 所有本次容器/卷/网络删除，持久栈指纹未变 | `CLEANED` | 删除后回读无残余 restore 资源；只有 `VERIFIED → CLEANED` 可报告恢复验收通过 |
| `CLEANING` | 清理不完整或持久栈指纹变化 | `CLEANUP_FAILED` | 保留失败阶段与资源名，不扩大清理范围，不报告验收通过 |

恢复执行器的失败清单（每项需有失败路径测试）：

当前自动化测试覆盖 CLI 参数/密钥门禁、输出成功标记门禁、生成脚本语法、各阶段执行顺序、部署锁冲突、备份与恢复源码指纹一致、持久栈固定容器名与 Compose 标签不一致/服务停止/不健康时拒绝、快照镜像缺失或清单损坏拒绝、RepoDigest 缺失/错仓/解析到错误 image ID 时拒绝、创建后镜像 ID 不符、归档与解包后卷内容的缺失/多余/变化及非法归档拒绝、只接受指定且非空合成检索结果、容器/卷/网络逐类标签清理、资源列表查询失败及清理后读回失败时拒绝成功、备份元数据字段，以及 tar 绝对/穿越路径、重复成员、非目录祖先、hard link/特殊文件和软链接逃逸、悬空、链式、链接下成员等拒绝。链接下成员顺序前后变化均拒绝。归档内目标存在且不经链接链的相对软链接会被保留，并在 F10 中按原始目标字符串核对；软链接增删或目标改变均失败。空间门禁覆盖 Docker 自定义 `DockerRootDir`、读取失败、Docker/备份/临时文件系统余量不足以及超过 int64 的空间计算。远端 Docker/数据库阶段的端到端故障注入（数据库导入/行数、服务健康、远端检索 HTTP 和前后全栈指纹漂移）尚未在 testkb 动态执行；这些仍须在隔离环境补足可重复验证，且不得把本地脚本片段测试说成恢复验收。

- F1 非授权目标、非法快照路径或非 `main` 代码：不发起远端写入。
- F2 无法获取部署锁、原 CNZ/持久栈不健康或运行拓扑漂移：不创建 restore 资源。
- F3 快照缺文件、校验和/权限/来源版本错误或逐表基线缺失：不解包。
- F4 Compose 渲染合同不符：不创建容器、卷或网络。
- F5 归档成员不安全或磁盘空间不足：不导入数据，清理仅限已贴标签资源。
- F6 容器创建后实际镜像 ID 与预期不符：不启动服务，清理本次资源。
- F7 数据导入、逐表计数、健康或只限定到指定合成 knowledge ID 的检索失败：报告失败阶段并清理本次资源。
- F8 清理或容器/卷/网络枚举、清理后读回任一步失败：返回非零并报告遗留资源，禁止对其他 Compose 项目做清理，也不输出成功标记。
- F9 `yunan-persist` 标签筛选容器与固定名称身份不一致、挂载卷身份或健康状态变化，或原 CNZ 容器/卷指纹变化：报告环境保护失败，不报告验收通过。
- F10 任一还原卷重新打包后的路径/类型/大小/内容摘要与备份不一致，或归档无法安全读取：在启动 PostgreSQL、Redis、Ollama、app 和 frontend 前停止并清理本次隔离资源。
