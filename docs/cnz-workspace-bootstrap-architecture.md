# 中汽 WeKnora 首工作空间引导架构

日期：2026-11-30（北京时间），运行态复核更新于 2026-12-07。
状态：首空间与管理员 Owner 已就绪；CNZ 服务端功能档及 API key 策略代码已部署，前端设置版本已更新。CNZ 知识库入口为 `https://zqkb.yunanht.com`，P0 业务端为 `https://zhongqi.yunanht.com`；脚本和 Compose 文件中的 `testkb` 是历史命名，不代表当前入口应使用 testkb 域名。最新严格 WeKnora 检索评测、整栈隔离冷恢复和真实 IdP 双 Web 联调仍未完成。

## 结论

客户现场不应要求客户打开全局“自助创建工作空间”，也不应把创建第一个项目空间当作普通用户操作。当前的空环境死锁，是部署流程只创建了系统管理员账号，却没有创建项目工作空间；随后同时关闭注册、自助建空间和跨空间管理，再让管理员从 Web UI 自助创建，导致账户虽是系统管理员，却只能看到“等待加入工作空间”。

应把首空间创建纳入受控、一次性的部署初始化：部署器在完成备份和只读空库校验后，用 Compose `run --rm` 执行一次无发布端口的初始化进程。应用在开始监听 HTTP 前校验指定账号是启用状态的系统管理员，然后经 WeKnora 的 TenantService 和成员服务创建唯一“中汽零部件”工作空间并授予该账号 Owner。注册、自助建空间、跨空间访问始终关闭。进程成功退出后由部署器回读 Owner 关系，之后才启用 CNZ 功能档。该初始化不要求客户现场操作，也不创建常驻引导服务。

## 现状证据与根因

2026-11-30 对隔离 CNZ 环境的只读核验：

- 管理员账号为 active，数据库 `is_system_admin=true`；但 `can_access_all_tenants=false`，且没有租户成员关系。
- 活跃租户数为 0；工作空间、知识库与资料数据均未初始化。
- `DISABLE_REGISTRATION=true`、`WEKNORA_TENANT_SELF_SERVICE_CREATION_ENABLED=false`、`WEKNORA_TENANT_ENABLE_CROSS_TENANT_ACCESS=false`、`WEKNORA_AUTH_DEFAULT_TENANT_MODE=tenantless`。
- 登录页面显示“等待加入工作空间”，与 `tenant_required=true`、无 membership、`can_create_tenant=false` 的状态一致。
- WeKnora `CreateTenant` 将跨空间管理员（`CanAccessAllTenants` 或平台 API Key）与普通用户自助创建分开判断；策略关闭时，系统管理员标记本身不会自动赋予工作空间成员身份或 Owner 关系。`/auth/me` 的创建能力也按自助策略/跨空间权限投影给前端。

因此，**“系统管理员”与“工作空间 Owner/Admin”是两层身份**。现有初始化只完成平台账号层，没有完成项目租户层；此前要求用户登录后自行创建空间，与实际配置矛盾，是部署设计遗漏。

临时把全局自助创建开关打开虽可让当前唯一账号继续，但它会对所有已登录账号生效，且复用人工点击流程，不能作为客户交付方案。当前这项权限变更未获批准，也未执行。

## 目标产品架构

| 层 | 职责与数据归属 | 角色处理 |
|---|---|---|
| 中汽业务工作台 P0/P1 | 统一业务入口；客户、报价、折扣、委托、沟通、排期、资质、审核与审计等业务状态的唯一来源 | 只保留新客户/小微客户、业务经理、系统管理员、技术部门四类业务角色 |
| 微信小程序 | 外部客户的注册、需求提交、报价查看、委托和转人工入口 | 只调用 P0/P1 客户业务 API；外部客户不登录 WeKnora 管理界面 |
| CNZ WeKnora | 单独的中汽知识工作空间；负责授权知识资料解析、索引、检索、引用与知识维护 | 空间成员角色仅为 WeKnora 技术权限；必须显式映射到四类业务身份，不增设业务角色 |
| 身份连接 | P0/P1 是员工工作台主入口；管理员从工作台 SSO 单点进入 WeKnora 高级资料维护界面 | 通过受信 OIDC issuer/sub 显式绑定；不按邮箱自动认人，不共享会话签名密钥或密码库 |

业务经理和技术部门在 WeKnora 的可见与编辑能力按明确岗位映射和资料维护职责最小化；客户不直接获得 WeKnora 租户账号。检索调用携带 P0/P1 已校验的中汽项目范围；WeKnora 不作为报价、折扣、排期或委托的事实来源。

### 四个业务角色到 WeKnora 的授权映射

设计决策（2026-12-06）：四个中汽业务角色只在 P0/P1 中定义，不能与 WeKnora 自带的 `owner/admin/contributor/viewer` 当作同一套角色。WeKnora OIDC 只负责把已验证的 `(issuer, subject)` 绑定到已有账号；它不读取 IdP 角色声明、不按邮箱创建/绑定账号，也不修改该账号在中汽空间中的成员角色。P0 的业务权限和 WeKnora 的空间权限分别判定。

| 中汽业务角色 | P0/P1 权限来源 | 中汽 WeKnora 空间成员与入口 | 设计理由 |
|---|---|---|---|
| 新客户/小微客户 `customer` | 小程序客户身份及本人企业数据授权 | 不创建 WeKnora 账号，不提供空间成员关系或管理端入口 | 客户只经 P0/P1 使用报价、委托和客服能力；浏览器/小程序不持有 WeKnora 凭据 |
| 业务经理 `business_manager` | P0/P1 员工账号、明确项目/客户范围 | 默认不加入 WeKnora，不显示管理端入口；通过 P0/P1 使用受范围约束的知识问答 | 客户需求没有给业务经理维护知识库的职责；报价、折扣、CRM、委托和沟通仍由 P0/P1 管理 |
| 技术部门 `technical` | P0/P1 员工账号、明确项目范围及排期/加急权限 | 默认不加入 WeKnora，不显示管理端入口；通过 P0/P1 使用受范围约束的知识问答 | 其职责是排期项目库和加急规则维护，不因技术身份获得知识库全局管理权限 |
| 系统管理员 `admin` | P0/P1 管理员权限；WeKnora 另须存在启用账号、精确 OIDC 绑定和有效空间成员关系 | 可显示跳转入口；通常映射为 WeKnora `admin`。只有明确承担租户所有者/API key 运维的指定账号才授予 `owner` | WeKnora 成员角色由授权管理员显式设置；Owner 可管理租户所有权和 API key，不能因 P0 `admin` 自动授予所有 P0 管理员 |

实施边界：P0 现有 WeKnora 跳转只对 `admin` 业务角色返回 URL；它只是导航入口，不授予 WeKnora 权限。未绑定、停用、无中汽空间成员关系或 OIDC 未启用时，WeKnora 必须拒绝登录/进入空间。即使身份验证成功，WeKnora 仍按空间成员角色检查其本地 API 和页面权限。若未来业务经理或技术人员确需直接维护特定知识资料，先明确具体功能与资料范围，再按账号单独配置最小 WeKnora 成员权限及审计；不得把整类业务角色自动映射为 `contributor` 或 `admin`。

### API 集成入口的用途

中汽业务需要 WeKnora REST API，调用属于服务端到服务端：小程序和员工浏览器只调用 P0/P1，不持有 WeKnora API key，也不直接连接 WeKnora。现有 P0 用 API 检索知识、发布/更新标准资料、写来源元数据及撤销标准资料。API 设置页只用于 Owner 管理受限服务凭据，不是客户业务页面，也不是每次评测都要操作的入口。

按当前 P0 调用点与 WeKnora v0.9.1 路由门禁，凭据能力如下：

| 用途 | 路由/操作 | 所需能力 | 密钥边界 |
|---|---|---|---|
| 合成评测 | `POST /knowledge-bases/{kb}/hybrid-search` | `retrieve` | 仅合成 KB；不能代表生产端到端验收 |
| P0 在线检索 | `POST /knowledge-bases/{kb}/hybrid-search`；可选 `POST /knowledge-search` | `retrieve` | 服务端私密配置；限定中汽 KB |
| P0 发布/更新/撤销标准 | `POST /knowledge-bases/{kb}/knowledge/manual`、`PUT /knowledge/manual/{id}`、`PUT /knowledge/{id}`、`DELETE /knowledge/{id}` | `ingest` | 与检索共用 P0 服务端 key；限定中汽 KB |
| 发布去重、索引状态 | `GET /knowledge-bases/{kb}/knowledge`、`GET /knowledge/{id}` | `retrieve` | 同一 P0 服务端 key |
| 模型目录和 KB 模型配置 | WeKnora Owner 管理界面 | 不经 P0 API key | 仅由授权管理员在 WeKnora 内操作 |

因此中汽 P0 服务 key 仅需 `retrieve + ingest` 且必须限制到中汽知识库；评测 key 仅需 `retrieve` 且只限合成知识库。平台 key、全租户范围、`full_access`、`manage_kbs` 和 `manage_models` 都不进入 P0 服务配置。运营脚本 `weknora_ops.py` 只保留 status 与显式清理；状态检查仅读 KB/知识记录，摘要模型由 Owner UI 检查和配置。

WeKnora 上游“API 集成”整页超出中汽需求：包含主体模式切换、HMAC、桌面端网络绑定、API 文档、Playground 和 full-access 选项。CNZ 只开放 Owner 的租户 API key 管理，隐藏其他面板，并在后端拒绝平台 key、full-access、无 KB 范围及其他 API 能力。P0 按候选内容中的稳定本地 `standard_id` 解析 `knowledge_ids`，并读取全部已发布引用检查一对一映射；读取失败、候选绑定缺失/冲突时，在改写问题和发出请求前拒答。请求前还回读 WeKnora 远端记录，要求 `custom_metadata.p0_standard_id` 与本地标准完全一致，防止历史标题复用后本地只剩单边引用。相同标准编号可跨项目重复，不能作为绑定主键。搜索返回的引用也必须带有精确匹配的授权 knowledge ID，否则丢弃。发布时仅按 WeKnora `custom_metadata.p0_standard_id` 精确复用已有文档，不按标题复用；每个最终 PUT ID、POST 返回 ID 都在写元数据和本地登记前复核。缺少远端归属元数据时拒绝覆盖/问答/删除；因此遗留无元数据同名文档可能产生重复条目或需要人工核对，但不会被静默绑定为其他标准。下架前要求最新本地快照唯一指向当前标准，且远端归属元数据匹配；快照读取失败、归属变化或未知均停止删除。WeKnora v0.9.1 会拒绝 KB 范围 key 同时提交 `knowledge_base_ids` 和 `knowledge_ids`，因此中汽 P0 的限定检索不支持 rerank，`P0_WEKNORA_RERANK` 必须保持关闭；独立、隔离的无客户合成评测可由 `p0/scripts/bench_weknora_retrieval.py` 直接比较检索原语，但结果不代表 P0 在线路径。旧 `compare_retrieval.py` 会进入 P0 问答链路，不能作为 rerank 验收入口。

## 首次部署与日常运行边界

1. **隔离部署**：保留 `yunan-persist` 和原 `testkb` 业务；CNZ 使用独立 Compose 项目、数据库、Redis、资料卷、网络及 loopback 端口。通过 `zqkb.yunanht.com` 的独立 HTTPS 虚拟主机访问 CNZ。
2. **引导前检查**：确认 CNZ 数据库为空或处于可恢复状态、注册关闭、无客户资料；确认唯一初始化管理员身份已经验证。部署锁和备份前置检查继续生效。
3. **首空间引导**：由部署专用的一次性操作创建固定项目空间；只允许通过空库门禁、没有任何租户记录且没有组织、知识库、知识、资源、数据源、分块或消息记录的环境创建。租户创建、默认存储后端创建、Owner 成员关系与用户默认空间绑定由多个应用服务调用组成，并非单一数据库事务。若中途失败，进程在监听 HTTP 前退出；部署器不启用功能档，并保留故障现场供核验。只有唯一同名活跃空间且默认存储后端完整时，才能重试补齐缺失 Owner/默认空间绑定；其他部分状态必须人工复核。
4. **引导收口**：一次性进程必须退出成功且 `--rm` 自动移除容器；部署器再次确认唯一活跃租户及管理员 Owner/Admin 成员关系后，才切换至主服务。主服务保持 `DISABLE_REGISTRATION=true`、`WEKNORA_TENANT_SELF_SERVICE_CREATION_ENABLED=false`、`WEKNORA_TENANT_ENABLE_CROSS_TENANT_ACCESS=false`。
5. **恢复点与功能档**：引导前先验证 CNZ-only 备份及 SHA-256，作为本次变更的回滚基线；部署器在空间就绪门禁通过后启用 `cnz-knowledge-admin` 路由白名单。部署成功后立即生成并验证包含首空间的更新快照，再导入合成资料，作为后续恢复点。
6. **日常账号**：员工通过可信 IdP 显式绑定后，由管理员邀请加入既有空间并分配最小权限；不启用自助建空间。初始化流程不能要求客户现场打开全局注册或跨租户访问。

新部署还需要一个可信的首位平台管理员身份。当前 testkb 已有一个完成验证的系统管理员，因此这次初始化只负责建立项目空间和 Owner 关系，不负责创建任意账号。正式交付时应由安装配置提供首位管理员的 IdP 身份或受控的一次性账号注入，再运行相同部署初始化；这是交付自动化的前置环节，不应转嫁给客户现场管理员去改全局开关。

引导实现不得通过手工 SQL 拼装租户及成员记录，也不得把明文密码、令牌、OIDC subject 或客户资料写入仓库/日志。初始化只向容器环境传入已验证的管理员邮箱与固定空间名；通过应用服务执行，并且不发布 HTTP 端口。初始化结果回读与恢复证据必须由部署器完成。

## 必须覆盖的失败场景

- **F1：管理员不存在、未启用或不是系统管理员**：停止，不创建空间。
- **F2：已有多个或不符合中汽基线的空间**：停止并要求人工审查；不得覆盖或删除现存租户。
- **F3：创建租户成功但 Owner 关系失败**：引导实例必须非零退出且不开始监听；功能档门禁保持关闭。经核验仅留下唯一同名中汽空间后可重试补齐缺失关系；如已有不匹配或非活跃的成员记录，`EnsureOwner` 不会提升或复活该成员，须人工处理。
- **F4：服务启动响应丢失后重试**：只允许精确匹配的唯一中汽空间执行幂等检查；已有不同/多个空间时 fail closed，不新增、不覆盖、不删除。当前服务层列出含软删除的所有租户行，任何历史租户行都会阻止空库初始化。
- **F5：一次性进程配置了发布端口、自动重启或未设置 `--rm`**：Compose 配置门禁失败，不启用功能档。
- **F6：注册、自助创建或跨空间访问在主服务开启**：配置门禁失败，不发布。
- **F7：空租户时提前启用功能档**：升级器保持停止状态，不变更活动 release。
- **F8：备份无效、yunan-persist 不健康或数据不符合空库条件**：不执行引导写入；保留现状并报告阻塞原因。
- **F9：租户创建中断后缺少有效默认存储后端或存在错误成员角色**：拒绝自动恢复，功能档保持关闭，交由部署维护人员复核。

## 验收门

- 空库 + 一个启用的系统管理员：首次引导后恰好一个活跃“中汽零部件”租户，管理员有 active Owner 成员关系；知识库与资料初始仍为空。
- 同一部署操作重放：仍是同一个租户 ID、一个 Owner 成员关系；故障注入验证失败退出、不会误启 profile，且可在核验后重试修复缺失绑定；错误角色或非活跃 membership 需人工复核。
- 普通账号、匿名请求及不匹配的管理员在引导后均不能创建租户；注册、自助创建、跨空间访问保持关闭。
- 功能档仅在空间就绪后加载；匿名路由与被拒绝功能返回预期状态，认证用户的空间内知识 API 正常。
- 对合成资料完成上传、解析、检索和来源引用验证；明确禁止使用真实客户数据充当测试样例。
- 冷恢复至少覆盖 PostgreSQL、原文卷、Redis 持久状态、docreader 临时卷和版本配置；恢复后复核租户/Owner/合成知识计数与 API/UI，并证明 `yunan-persist` 未受影响。

## 当前进度与后续实现

`zqkb.yunanht.com` 已完成 DNS、TLS 和隔离 CNZ 前端路由。2026-12-02 经 `yunan-101` 只读核验：活动 release 标记为 `6ab3b4d950324e5f2ac318b3363dd2947480ff44`；CNZ app、docreader、PostgreSQL、Redis、Ollama 健康，frontend 运行中；内部 API 与前端健康探测均为 HTTP 200；原 `yunan-persist` 五个服务均 healthy。

同次只读聚合结果：启用系统管理员 1 个；活跃“中汽零部件”租户 1 个；该管理员有效 Owner/Admin 成员关系 1 条；启用存储后端 1 个且租户默认后端指向同租户有效后端；知识库 1 个、未删除知识 1 条且 `parse_status=completed`、资源 1 条、chunks 7 条、data sources/messages 为 0。2026-12-03 重读知识 ID、KB ID、大小和文件哈希均与仓库合成夹具一致；CNZ 文件卷唯一一个同大小文件的哈希也匹配。因此唯一知识资源确认为虚构验收素材；未输出知识标题、文件名、路径或正文。

最新 CNZ-only 快照为 `/var/backups/cnz-weknora/20261202T163547Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.CbuBj8`。PR #282 合并后的备份器生成了逐表计数、数据库大小、六个服务镜像 ID、运行 `.env` 哈希和源码指纹；独立 checksum 全部通过，目录 `0700`、文件 `0600`，计数基线 86/86 合格，无 `INCOMPLETE`。备份后的 CNZ API/前端均为 HTTP 200，`yunan-persist` 五项 healthy。备份窗口会短暂停止 CNZ app、docreader、Redis 与 Ollama，完成后脚本已回读确认服务恢复。该快照完整复制 CNZ 数据库和文件卷。2026-12-03 只读重验：快照权限和全部 SHA256SUMS 正常；计数中 tenants=1、knowledge_bases=1、knowledges=1、resources=1、chunks=7、messages=0；文件归档 4 项中，唯一 1888 字节项与合成夹具 MD5 一致。数据库 dump 与文件名/正文没有输出；因此快照可用于合成资料的隔离恢复演练，但仍须由恢复器逐表、逐卷复核并证明 yunan-persist 无变化。

2026-11-30 的空库状态（users=1、tenants=0、knowledge_bases=0）是历史快照，不能再用来描述当前环境。当前栈健康与空间就绪也不等于双 Web 登录、业务权限或知识检索验收通过。

2026-12-03 追加只读核验：CNZ app、docreader、PostgreSQL、Redis、Ollama 均 healthy；frontend 正常运行，内部 API 与页面分别返回 HTTP 200；`yunan-persist` 为 5/5 healthy。活动版本的 `OIDC_AUTH_ENABLE=false`，WeKnora issuer、client、discovery、token、JWKS 与 UserInfo 配置均未设置，所以线上尚未启用 WeKnora OIDC，也未完成双 RP 登录。后续 CNZ Compose 部署/升级现已将 PKCE 固定启用并校验；OIDC 登录仍保持关闭，等待可信 IdP 配置和逐账号身份绑定验收。

同日以官方 v0.9.1 锁定归档加 main 上的既有补丁重建源码，并与活动 release 比较路径、权限位和文件哈希：两边均为 6,924 项，无缺失或新增，仅 `frontend/src/config/cnzFeatureProfile.ts` 与对应测试文件不同。2026-12-04 复核纠正此前结论：main 上的补丁把能力 ID `integrations.api` 当成页面分区 ID；实际路由分区是 `integration-api`，所以 CNZ 白名单仍会隐藏 API 设置。账户已有 Owner 权限，缺失原因是白名单键值错误，不是账号角色。

2026-12-04 至 2026-12-05 的实现和部署状态已核实：PR #295（合并提交 `7aa9fa20d9ea40298da099b448e616780a181088`）合入 WeKnora API key 限权及 P0 精确知识绑定等改动；PR #298（`ca9fefccc15b3b07fbefbf54c164a365b606b36a`）更新前端设置页面。当前 testkb app 挂载 PR #295 的源码 release，frontend 使用更新后的镜像；运行配置为 `WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin`、注册关闭、OIDC 关闭、PKCE 开启。P0 的引用映射修复 PR #300 和 citation audit 字段 PR #301 已合入 main；公开 `/p0/health` 返回版本 `0.8.4` 且 TLS 校验通过，但该接口不含提交 SHA，不能据此确认 P0 生产进程已运行这两个提交。整合仍遵循服务端到服务端：P0 key 仅限 CNZ KB 的 `retrieve + ingest`，评测 key 仅限合成 KB 的 `retrieve`；浏览器和小程序不持有 WeKnora key。CNZ profile 拒绝旧 full-access、平台、无 KB 范围和多余能力的密钥，并关闭项目无关的 API 主体设置、Agent/Playground 初始化请求；`/files` 原始租户路径拒绝 API key，同时保留 JWT 下载。P0 下架仍须逐条核对本地发布引用与 WeKnora 远端归属/解析状态，任何未知、缺失、处理中或引用变化均停止删除。

2026-12-03 本地四角色及项目范围专项回归 `100 passed, 1 warning`：覆盖角色权限矩阵、旧角色 fail-closed、逐账号审核例外、标准/报价/CRM/客服项目范围。遗留身份样例由测试夹具明确投影到四角色，生产代码仍只接受 `customer`、`business_manager`、`admin`、`technical`。数据均为本地合成夹具；这不等于 testkb 登录验收。


2026-12-04 SSH 只读复核确认：CNZ app、PostgreSQL、Redis、Ollama、docreader 均 healthy，前端容器运行；`yunan-persist` 五个容器全部 healthy。`/opt/cnz-weknora/active-release` 指向 `a1e14792e897349ba6f14d25ac0f3cd48faec200`，前端镜像 ID 为 `sha256:a7424edd6ba3f60f5b4e081bb75e33c2e0c792d95f02b5425e1218cecb33b75f`。对当前容器静态 bundle 的只读字符串检查显示，CNZ 白名单仍包含 `integrations.api`，而菜单路由使用 `integration-api`；线上旧包仍有此错误，足以解释设置项不可见。没有改动容器、配置、账号或资料，也没有读取密钥/正文。

首空间初始化已部署并经数据库关系核验。备份器、隔离恢复执行器与 Compose 合同均已合并到 `main`；这些工具从干净的本地 `main` 经 SSH 操作目标机，无需把工具代码部署到 testkb。现有快照 checksum、计数和空间预检已通过；隔离冷恢复未执行。2026-12-05 继续只读回读：CNZ 六个容器运行，五个健康检查通过；`yunan-persist` 5/5 healthy；DockerRootDir 可用约 29.4 GiB。线上 WeKnora 仍为 `OIDC_AUTH_ENABLE=false`。后续工作按以下门禁推进：

1. **严格检索验收**：Owner 已报告创建 API key，但当前执行环境没有 `P0_WEKNORA_API_KEY`。在私密执行环境配置仅限合成 KB 的 `retrieve` key 和 KB/knowledge ID，使用当前带 citation audit 的评测器重跑同一 22 题，检查每题 knowledge/chunk/条款/页码/类型/改写元数据；历史报告有 3/14 引用错配，不能作为最新代码验收。
2. **隔离冷恢复**：执行前重新校验快照、DockerRootDir 容量、镜像 ID、部署锁及 CNZ / `yunan-persist` 指纹；用同一合成限定 key 在恢复副本中做精确 knowledge 检索，逐表和逐卷比较，清理后回读确认本次副本无残留。不能把 `yunan-persist` 纳入停止、挂载或清理范围。
3. **双 Web 身份**：可信 IdP issuer、client、回调和账号 `(issuer, subject)` 显式绑定尚未配置；在取得这些信息前保持 OIDC 关闭。配置后验证四角色授权、管理员跳转、未绑定账号拒绝，以及 P0/WeKnora 两端的登录与登出边界。
4. **交付收尾**：以实际 PR、testkb 运行态、评测报告和恢复器终态更新交付文档；明确标注已实现、本地已验证、线上已验证及外部待提供事项。

## 2026-12-07 运行态与交付门禁复核

本节只记录本日实际读取到的状态，不把健康探测当作功能验收：

- **发布来源**：经 SSH alias `yunan-101` 读取，`/opt/cnz-weknora/active-release` 指向 release `a72ad65f3443de0d6ee01793d10f47692fbc2fbe` 下的 `WeKnora-0.9.1`；release 根目录的 `DEPLOYED_FROM_MAIN` 与该提交一致。WeKnora 容器没有可读的 OCI revision 标签；P0 `/p0/health` 返回版本 `0.8.4`，但 `git_commit` 为空，所以这两个信号不能证明 P0 生产代码包含特定 PR。
- **服务隔离**：CNZ 六个容器均处于运行状态，其中五个报告 healthy，前端容器运行但没有 healthcheck 状态；`yunan-persist` 五个容器均 healthy。本次没有停止、重建、挂载或清理 `yunan-persist`。
- **备份**：最新只读复核快照为 `20261207T085627Z-fb849f72797a99966fe745ac52b14a308206c26a.4M5O6O`。`SHA256SUMS` 的 9 项全部通过，目录权限 `0700`，文件权限异常数为 0。这证明快照文件与其清单一致，不等于已完成恢复演练。
- **登录与在线评测**：Chrome 中 zqkb 当前停在 `/login`，所以管理员 UI 操作及待补建的 ID 12 尚未验收。本机在线评测执行环境中的 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_KNOWLEDGE_ID` 四项均未设置；这只说明当前环境无法执行 22 题在线评测，不说明服务器或密码管理器里不存在密钥。不得将真实资料用于替代合成题集。
- **恢复代码发布**：安全内部符号链接恢复修复当前保存在本地提交 `e69a81211dc55b5577ff9b82fb11858d1607c7eb`，基于本节所列的 main 提交，4 个文件净增 282 行，94 条恢复专项测试通过；尚未推送、创建 PR 或部署。复核时 `gh auth status` 报令牌无效，HTTPS 代理 `127.0.0.1:7897` 无监听进程，因此远端发布状态仍未完成。

**本次复核结论**：备份完整性、CNZ 与 `yunan-persist` 当前运行状态有直接证据；在线检索质量、恢复端到端行为、管理员 ID 12、P0 生产提交 SHA 和双 Web 身份认证仍需单独验收。不能用运行健康或备份 checksum 替代这些验收。
