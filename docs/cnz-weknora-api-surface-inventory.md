# 中汽 WeKnora 服务端 API 暴露面清单

日期：2026-11-27

上游基线：WeKnora v0.9.1，归档 SHA-256 `183b0538d895b85906da030b8b62a93bd884cd1967d10bcb38020b549b3bc5cd`
用途：作为下一步服务端功能裁剪和权限验收的路由基线；本文件不代表任何 API 已在 testkb 禁用。

## 当前代码与运行态（2026-11-29）

PR #263 的服务端 allowlist 和 PR #265 的升级并发保护均已进入 `main`，当前 main 为 `318c7fe4cf9a5e9bd4efb4652b18e31e578325f8`。固定 v0.9.1 发布 overlay 已设置 `WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin`，但 testkb 当前 active release 仍为 `a763d735c68f9e4224c33ca78ee59dafd2ea4099`，运行容器尚未启用该 profile。2026-11-29 只读回读：API/UI=200，users=1、system_admins=1、tenants=0、knowledge_bases=0；工作区升级守卫返回 `not_ready`。新建快照 `/var/backups/cnz-weknora/20261129T024914Z-a763d735c68f9e4224c33ca78ee59dafd2ea4099.1mocMf` 的 8 项 SHA-256 全部通过，快照发生在管理员注册后、创建工作区前。须由管理员先创建“中汽零部件”工作区，再对新状态备份并部署；当前运行态不能据此宣称 API allowlist 已生效。

## 结论

历史基线（PR #263 合并前）：`0004-cnz-knowledge-workspace-profile.patch` 只约束前端菜单、页面路由和设置分区；当时上游 `internal/router/router.go` 仍注册整套 API，已登录用户可以绕过前端直接请求。PR #263 后增加了可选服务端 allowlist，但只有当发布代码实际部署且运行容器启用中汽 profile 后才生效。当前 testkb 尚未完成该部署，不能只靠源码或 Compose overlay 宣称线上已裁剪。

在 API 客户端调用、系统设置依赖和身份路径未逐项核对之前，不应删除整个路由组。建议先采用显式路由 allowlist：默认关闭；中汽部署启用；未被列入 allowlist 的认证 API 返回 404/403；健康检查、登录/登出、OIDC、知识库、知识导入/管理、模型/解析设置、审计与系统管理按需开放。每一个放行路由都要有对应角色及租户权限检查。

## 路由注册清单

`router.go` 在全局认证中间件后创建 `/api/v1` 路由组，并逐项注册下列能力。第一列是源码注册函数；“建议”是中汽范围的初步分类，不是已完成的禁用清单。

| 源码注册组 | 初步建议 | 依据与待核对项 |
| --- | --- | --- |
| `RegisterAuthRoutes` | 保留 | 登录、当前用户、登出、邀请及 OIDC 绑定流程；逐项检查公共与已认证 API。 |
| `RegisterTenantRoutes`、`RegisterMyInvitationRoutes` | 保留受限子集 | 工作区、成员、邀请、审计相关；按系统管理员/技术部门权限收窄。 |
| `RegisterKnowledgeBaseRoutes`、`RegisterImageAttrRoutes`、`RegisterKnowledgeBaseActivityRoutes` | 保留 | 中汽知识库创建、配置、图片属性与操作审计。 |
| `serveKBScopedFiles`、`serveMessageScopedFiles`、`serveFilesWithResources`、`servePresignedFiles` | 保留受控文件通道 | 知识文件读取、预览和检索引用依赖；校验签名、租户/KB 范围和来源，不能整组关闭。 |
| `RegisterKnowledgeTagRoutes`、`RegisterKnowledgeRoutes`、`RegisterChunkRoutes` | 保留 | 标签、资料导入/发布、分块审核与维护，是知识库基本工作流。 |
| `RegisterGraphSearchRoutes` | 验证后决定 | 仅当客户知识结构化检索确实启用时保留；先检查实际调用和知识库开关。 |
| `RegisterFAQRoutes` | 验证后决定 | 确认中汽是否采用 WeKnora 内置 FAQ；与业务客服 FAQ 数据源职责需区分。 |
| `RegisterSessionRoutes`、`RegisterChatRoutes`、`RegisterMessageRoutes` | 保守保留，默认仅管理员 | 前端独立聊天可隐藏；但必须先查 P0 检索、引用和 Agent API 是否复用会话/消息服务。另需验证 API key 能力策略。 |
| `RegisterModelRoutes` | 保留受限子集 | 管理员维护 LLM/Embedding/Reranker 与凭据；不应让业务经理或外部客户改动。 |
| `RegisterInitializationRoutes`、`RegisterSystemRoutes`、`RegisterSystemAdminRoutes` | 保留受限子集 | 首次初始化、系统设置、系统管理员与审计；需以管理员/技术角色强制授权。 |
| `RegisterDataSourceRoutes` | 保留必要连接器 | 只开放已批准且实际使用的导入方式；外部数据源连接、凭据和同步任务单独授权。 |
| `RegisterWikiPageRoutes` | 验证后决定 | 判断是否用于项目知识整理；否则不纳入中汽工作台。 |
| `RegisterEvaluationRoutes`、`RegisterChunkerDebugRoutes` | 建议关闭或仅技术人员 | 属于评测/调试面，逐接口确认无生产流程依赖后关闭。 |
| `RegisterSandboxConfigRoutes`、`RegisterMyEnvVarRoutes`、`RegisterMyCredentialVaultRoutes`、`/me/browser*` | 建议关闭 | 沙箱、个人环境变量、凭据库、浏览器扩展不属于中汽业务；需同时核查 WebSocket 和 extension 子路由。 |
| `RegisterCustomAgentRoutes`、`RegisterSkillRoutes`、`RegisterMemoryRoutes`、`RegisterAutomationRoutes` | 建议关闭 | 通用 Agent、技能、记忆、自动化功能目前不在已确认的中汽 WeKnora 运维范围内。 |
| `RegisterMCPServiceRoutes`、`RegisterMCPEndpointRoutes` 与 `/mcp/:endpoint_id` | 建议关闭，除非已批准集成 | MCP 配置、凭据、OAuth 和独立 bearer endpoint 是另一套入口，不能只隐藏 UI。 |
| `RegisterWebSearchRoutes`、`RegisterWebSearchProviderRoutes` | 建议关闭 | 中汽知识问答应使用已发布知识；开放 Web Search 会扩大数据出口和答案来源范围。 |
| `RegisterVectorStoreRoutes`、`RegisterStorageBackendRoutes` | 管理员受限或关闭 | 若部署固定使用本地存储与既定向量库，避免用户切换后端；若运维需修改则仅系统管理员可见。 |
| `RegisterOrganizationRoutes`、`RegisterUserFavoriteRoutes` | 建议关闭 | 多组织共享和收藏不是已定义的四角色业务能力；确认无 KB 分享依赖后再关。 |
| `RegisterIMChannelRoutes`、`RegisterEmbedChannelRoutes` 及公开 `/embed/*` | 建议关闭，除非后续集成明确需要 | 外部渠道/嵌入页面拥有独立认证面；需连同公开入口、发布令牌和资源访问一起处理。 |
| `RegisterWeKnoraCloudRoutes` | 建议关闭 | 云端订阅与本项目私有化部署无关。 |

## 全局路由与绕过面

路由审计不能局限于 `/api/v1`：

- 全局 `Auth` 之前注册了 IM 回调、公开 Embed、MCP bearer 服务、资源授权 URL、沙箱终端/桌面 WebSocket 和本地浏览器 extension/internal 路由；需要分别判断是否保留，且不能误以为它们受普通 JWT RBAC 保护。
- `/health`、登录/注册/OIDC 回调、签名预览/下载等匿名或能力令牌路由，需要逐个保留最小必要集合，并测试无凭据、失效凭据、跨租户凭据。
- `/swagger/*` 仅在非 release 模式注册；中汽部署应确认生产 `GIN_MODE=release`，开发环境也不应暴露凭据或写操作。
- API-key gate 位于 `/api/v1` 组内。中汽裁剪必须同时覆盖 API key 与用户 JWT；不允许新增一个只挡 UI/JWT、但 API key 可达的旁路。
- 上游仍有 CORS `*`。若采用浏览器跨站 Cookie 或扩大公开 Embed，应另设受控 Origin；当前路由剖析不能当作 CORS 验收。

## 服务端裁剪验收门

1. 从锁定归档中枚举最终 HTTP 方法、完整路径、认证类型、角色/租户 guard 与对应 handler；将上表从“初步建议”更新为逐路由决策。
2. 搜索 P0 与 WeKnora 前端中的所有调用点；至少覆盖知识库、知识上传/状态/发布、设置、OIDC、工作台检索/引用和文件预览。
3. 为每个开放路由验证允许角色、越权拒绝、无租户拒绝、跨租户拒绝及 API key 能力；对每个关闭路由验证 JWT、API key、别名/尾斜杠和非标准方法均不能绕过。
4. 在 testkb 以管理员登录后完成合成资料上传、检索和引用；再用四角色账号验证知识库管理、检索和配置权限边界。
5. 部署前完成 CNZ-only 备份；部署后回读活动 release、路由拒绝结果、服务健康及 `yunan-persist` 未变更，并保留回滚入口。

## 当前实现状态

2026-11-29 代码与部署状态：PR #263 将 `0008-cnz-server-feature-profile.patch` 合并到 main，PR #265 又将工作区检查前的 CNZ app/bootstrap quiescence 与失败恢复合并；main=`318c7fe4cf9a5e9bd4efb4652b18e31e578325f8`。仅当 `WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin` 时启用服务端路由 allowlist；变量空值保持上游兼容，未知值使服务启动失败。profile 拒绝 WeKnora 自助注册/邀请注册、自动开户、创建/删除租户、跨租户枚举、全租户配额操作及工作站目录/沙箱检测。发布 overlay 包含该 profile，当前 testkb 运行容器仍是旧 release，不能认为限制已线上生效。allowlist 保留登录/OIDC 身份、租户成员、知识库与资料管理、无状态知识检索、模型/初始化/系统管理、文件与知识编辑辅助接口；通用聊天/Agent、自动化、MCP、沙箱、嵌入/IM、网页搜索、云功能等未列入开放集合。testkb 仍有 0 个工作区；管理员创建工作区并完成 Owner/Admin 归属后，需重新备份再部署并按真实运行态接口逐项验收。

## 平台密钥管理与工作区密钥管理（2026-11-27 逐接口跟进）

| 方法与 Gin 路径 | CNZ 决策 | 调用与授权依据 |
| --- | --- | --- |
| `GET /api/v1/system/admin/api-keys` | 关闭 | 列出平台级密钥；前端仅 `PlatformAPIKeys.vue` 使用，中汽设置 profile 已隐藏该页面 |
| `POST /api/v1/system/admin/api-keys` | 关闭 | 创建平台级凭据，超出中汽单工作区的集成需要 |
| `DELETE /api/v1/system/admin/api-keys/:key_id` | 关闭 | 与隐藏的整个平台密钥管理入口一并关闭 |
| `GET/POST /api/v1/tenants/:id/api-keys`、`PUT/DELETE /api/v1/tenants/:id/api-keys/:key_id` | 保留现有权限检查 | 工作区知识服务集成使用的密钥管理，仍需 Auth、Owner 与原有 API-key 能力检查 |

服务端 profile 对平台管理路径精确根节点和带斜杠子路径执行拒绝，避免 `/system` 整组放行造成前后端不一致。本变更关闭的是管理入口，不会自动吊销既有密钥；未迁移或导入旧平台密钥。真实 Gin 测试覆盖三条已注册路由与匿名、模拟 Bearer 头、模拟 API-key 头的九个 404 断言，并确认工作区密钥和账号管理匿名请求仍进入 Auth 返回 401。测试中的凭据是无效合成值；这些断言验证 guard 在 Auth 前执行，不代表有效凭据或真实角色的运行态验收。

## 证据边界

此清单基于固定 v0.9.1 源码的 `internal/router/router.go` 与路由注册函数静态检查，代码图谱检查亦覆盖 52 个 router Go 文件（925 个节点、2,506 条边）。它不是运行态 endpoint 清单，不证明角色权限已符合业务，也没有在 testkb 执行任何请求或修改线上配置。当前活动版本与管理员账号状态另见 `docs/BACKLOG.yaml` 的 `KB_IDENTITY_STACK` 续记。

### 2026-11-29 testkb 匿名路由探测

通过 SSH 对 app loopback 端口 `39301` 只读探测，当前 active release 为 `a763d735c68f9e4224c33ca78ee59dafd2ea4099`，容器环境变量 `WEKNORA_FEATURE_PROFILE` 未设置。未携带 Authorization 的 `GET /api/v1/system/admin/users` 返回 401，符合路由开放后由认证中间件拒绝匿名访问；同样未携带凭据的 `GET /api/v1/system/admin/api-keys` 与空 JSON `POST /api/v1/agent-chat/cnz-probe` 也返回 401。后两条在 `cnz-knowledge-admin` profile 下应由全局 allowlist 在认证前返回 404，因此本次运行态结果确认该 profile 尚未启用。POST 请求在认证中间件处终止，没有创建会话或触发业务处理；未修改配置、账号、数据库或资料。

该探测只确认 profile 开关与路由 guard 的线上状态，不验证有效用户、管理员/Owner 角色、租户隔离或知识库权限。工作区创建并完成成员归属、重新备份、部署带 allowlist 的版本后，仍须使用有效测试账号复测 404/401 区分及四角色权限矩阵。


### 2026-12-03 CNZ 助手入口验收

已登录的合成验收账号打开 WeKnora 助手并提交合成问题时，浏览器捕获到 `POST /api/v1/sessions` 返回 HTTP 404；没有创建会话，也没有进入知识检索。CNZ 服务端 allowlist 有意不开放通用会话/Agent 路由，因此问题位于前端：WeKnora v0.9.1 仍显示全局助手按钮、悬浮入口和对应新手引导。项目精简评估 F38 已要求隐藏通用助手并避免第二聊天入口。补丁 `0011-cnz-disable-blocked-global-assistant.patch` 隐藏这些入口与布局组件，并让新手引导仅覆盖 CNZ 可见页面；基础知识库和模型管理页面保持不变。

PR #292 已于 2026-12-03 合并至 `main`，合并提交为 `460b9b61f01765f33b18515a7d71e4de989cd764`，并以该 main SHA 部署到 testkb。升级器保留旧 release 和前端回滚镜像；部署后回读确认 active release 与 `DEPLOYED_FROM_MAIN` 均为该 SHA，6 个 CNZ 容器运行，UI/API 均为 HTTP 200，5 个 CNZ 数据卷未变，`yunan-persist` 5/5 healthy。Chrome 刷新后仍处于合成知识库详情，登录页未出现，WeKnora 助手按钮和面板均不存在。前端回归为 17/17 通过，生产构建成功（6,983 个模块转换）。

严格 22 项 REST 检索/引用评测和隔离恢复演练仍未完成；当前执行环境中的 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID` 均未设置，须在私密运行环境配置后再执行。
