# WeKnora 代码来源核查与中汽双 Web 端整合设计

日期：2026-11-24。范围：线上 kb.yunanht.com、服务器 `/opt/weknora`、当前中汽 P0/P1 仓库。仅只读核查与本地设计文档，无线上配置、账号、资料或镜像切换。

角色口径：以用户提供的需求表为准，中汽项目仅设 **新客户/小微客户、业务经理、系统管理员、技术部门** 四类角色。后文账号对比中的 reviewer/sales/viewer、owner/contributor 等是现有系统技术角色，不是拟新增的中汽角色。技术部门按人员开户并记录部门归属，不使用部门多人共用账号。此次修订只更新设计，尚未迁移运行中的账号或权限。

## 历史交付状态（截至 2026-11-29，PR #263/#264/#265 合并后）

本文保留 11 月 24 日原始核查及后续过程记录；现阶段开发基线为官方 **v0.9.1**，不是下文原始建议中的 v0.9.0。以下表格区分代码交付与目标环境验收。

| 项目 | 已核实证据 | 尚待完成 |
| --- | --- | --- |
| 代码与 CI | [PR #263](https://github.com/liutongzhu123/deepseekagent/pull/263)、[#264](https://github.com/liutongzhu123/deepseekagent/pull/264)、[#265](https://github.com/liutongzhu123/deepseekagent/pull/265) 已合并；main=`318c7fe4cf9a5e9bd4efb4652b18e31e578325f8`；各 PR 检查通过 | 合并不等于 testkb 已部署 |
| 发布复现 | #263 的固定归档 6,441 文件校验、八补丁重放和源码指纹通过；此前复核包 SHA-256=`97c0a676c01401c67bff775f415cafe88c7c613975620d5b4337d426b6d68605` | 临时包仅供复核；部署器须从匹配远端的干净 main 重建 |
| testkb 运行 | 2026-11-29 active release 仍为 `a763d735c68f9e4224c33ca78ee59dafd2ea4099`；users=1、system_admins=1、tenants=0、knowledge_bases=0；API/UI=200；yunan-persist 五项健康 | 管理员先创建“中汽零部件”工作区并有有效 Owner/Admin 成员，再备份并部署功能档 |
| 备份 | CNZ-only 快照 `/var/backups/cnz-weknora/20261129T024914Z-a763d735c68f9e4224c33ca78ee59dafd2ea4099.1mocMf`，目录 0700，8 项 SHA-256 均通过 | 快照先于工作区创建；部署前必须在工作区就绪后重新备份 |
| 知识与业务联调 | 已有明确标记的合成资料与 22 条问答集；本轮未导入客户资料 | 上传/解析/索引、真实 WeKnora 检索引用、四角色及跨项目拒绝、资料删除验收 |
| 身份与恢复 | 本地合成 OIDC 和服务端限制定向检查通过；Redis 8→2 已分类为心跳到期 | 可信 IdP/双 RP 配置、显式账号绑定、同浏览器联跳/退出、持久数据及整栈冷恢复验收 |

以上表格和段落是 2026-11-29 的历史状态，不代表当前现场。

## 最新现场与开发状态（2026-12-02）

通过授权 SSH alias `yunan-101` 进行只读核验，结果为：

- 活动 CNZ release 的 `DEPLOYED_FROM_CODE` 标记为 `6ab3b4d950324e5f2ac318b3363dd2947480ff44`；CNZ app、docreader、PostgreSQL、Redis、Ollama 健康，frontend 运行中；内部 API 与前端探测均 HTTP 200；`yunan-persist` 五个服务均 healthy。
- 数据库只返回聚合计数及必要身份/哈希元数据：启用系统管理员 1 个、活跃“中汽零部件”租户 1 个、管理员有效 Owner/Admin 成员关系 1 条、默认存储后端有效；知识库 1 个、未删除知识 1 条且已解析、资源 1 条、chunks 7 条、data sources/messages 为 0。未读取知识标题、文件名、路径或正文；仅将数据库中的 1888 字节文件大小与 MD5 和仓库合成 fixture 比较，均一致，因此确认该条目与虚构验收素材逐字节匹配。只读查询还确认其处于 enabled/completed、资源为 persistent/active。
- 只读检查服务单元、监听端口与 Nginx 路由确认：`zqkb.yunanht.com` 当前代理到 WeKnora 前端 18082；该 testkb 主机没有 P0 业务服务或 8090 监听端口。仓库部署文档指向另一独立 P0 地址 `https://zhongqi.yunanht.com/p0/`；本轮只探测其健康端点、登录页和公开身份提供方状态，分别返回 200、303、200，没有登录或读取业务数据。身份状态显示 P0 OIDC 未配置/未启用，CNZ WeKnora `OIDC_AUTH_ENABLE=false`。因此两个服务当前分离，双 Web 跳转与真实 SSO 尚未联调。
- 最新快照 `20261130T160550Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.zVVaJN` 目录为 `0700`，但缺少 `database-table-counts.txt`、数据库大小、六个服务镜像 ID、运行 `.env` 哈希与源码指纹等当前恢复门禁字段；不能用于新恢复验收，必须在兼容备份器部署后重新备份。
- 当前本地开发分支为 `codex/cnz-restore-compose-contract-20261202`，相对本地 `main` 有 2,377 行新增、23 行删除；包含 CNZ-only 备份与隔离恢复执行器及 F10 卷内容核对。2026-12-02 本地合并回归 `pytest -q tests p0/tests` 为 **1585 passed / 42 skipped / 5 warnings**（26.93 秒）；其中部署、Supervisor、复核器测试的持久状态目录改为每个用例独立临时目录，避免写入固定 `/opt/dsh-agent/state`。现场/合成素材状态修订及测试隔离已记录在本地提交。尚未创建 PR、推送、部署或做现场恢复。
- GitHub CLI 当前回报本地令牌无效；HTTPS/SSH 直连 GitHub 的 DNS 也失败。环境代理指向 `127.0.0.1:7897`，该端口不可达。以上凭据/网络状态应在下一次操作前重验，不能沿用 11 月的登录结论。

本次现场核验没有改动服务、账号或资料，也没有读取知识正文。账号密码、API key、令牌和密钥材料不进入代码或报告。

## 2026-12-02 本地补充验证

- 使用本地锁定归档重新执行 `scripts/prepare_weknora_source.py`：上游 commit `71c32af9273482e0dad013d0e3bea2f4d719516c` 的 **6,441** 个文件通过 manifest 校验，并从干净临时目录应用仓库 **10** 个补丁成功。重建目录位于 `/private/tmp/cnz-goal-source-repro-20261202/WeKnora-0.9.1`。
- 在该新鲜副本离线运行 `go test -count=1 ./internal/application/service ./internal/handler ./internal/application/repository ./internal/config ./internal/router ./internal/types`，**6/6 包通过，0 个测试失败**。Python verifier 测试使用无第三方包的 Python 3.12 venv；系统默认 Python 3.13 在这组子进程测试中曾被杀，混有 pandas 的 Python 3.12 运行时则会使“缺少 pandas”测试前置失真。定向 OIDC 测试在相同 6 个包也均以退出码 0 完成。
- Docker Compose v2.32.4 对主栈与 bootstrap 叠加配置均完成 `config --format json` 检查：主栈 6 个固定 CNZ 服务、仅 2 个 loopback 发布端口、注册/OIDC 关闭、卷名不含 `yunan-persist`；bootstrap 无发布端口且关闭注册、自助建空间和跨租户访问。此为配置解析与合同断言，不启动容器；本机 Docker daemon 仍未运行。
- P0 浏览器端与小程序 Node 测试 `node --test p0/static/tests/*.test.js p0/miniprogram/tests/*.test.js` 为 **66/66 通过**，请求均由测试 mock 拦截，没有连到真实 API。
- P0 OIDC 和 SSO 跳转定向测试 `pytest -q p0/tests/test_oidc.py p0/tests/test_ui_sso.py` 为 **31 passed、1 warning**；使用合成 IdP/mock，不代表真实 IdP 或双 Web 联登验收。
- 同日对 testkb 只读复核：CNZ 六个容器均在运行，其中 app、Ollama、Redis、PostgreSQL、docreader 报 healthy；WeKnora `/health` 与首页为 HTTP 200。匿名访问 auth provider 路由为 401，不以此推断 OIDC 状态；容器环境明确为 `OIDC_AUTH_ENABLE=false`、`DISABLE_REGISTRATION=true`、CNZ 功能档已启用。最新备份仍是 `20261130T160550Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.zVVaJN`，缺少 `database-table-counts.txt`、`database_size_bytes`、`runtime_env_sha256`、`runtime_source_fingerprint`，故恢复门未通过。本次没有读取用户资料或密钥，也没有更改服务器。
- 本机 Docker CLI 为 27.5.1，但 Docker daemon 未运行，因此本地镜像构建无法执行。testkb 部署、线上严格 WeKnora 检索、真实 IdP 双 Web 联登和整栈冷恢复仍未验收；这些不能用源码测试替代。
- 当前合成数据关键词严格基线为 **9/14 命中、8/8 库外拒答、64.3% 引用准确率**，`q08`–`q12` 五条改写问法未命中。仓库中记录的旧 14/14 关键词评测没有对应输入/代码哈希，当前无法解释，故不作为本轮结果。详细口径见 [合成验收说明](../weknora/fixtures/synthetic-acceptance/README.md)。

## 2026-12-03 OIDC 部署合同与现场网络状态

- 只读回读 testkb：TLS 验证通过的公开 `https://zqkb.yunanht.com/api/v1/auth/oidc/config` 与 loopback `http://127.0.0.1:39301/api/v1/auth/oidc/config` 均返回 `enabled=false`；容器环境为 `OIDC_AUTH_ENABLE=false`、`OIDC_AUTH_PKCE_ENABLED=true`、`FRONTEND_BASE_URL` 为空。当前分支的固定公网 callback 设置尚未部署。
- Nginx `zqkb.yunanht.com` TLS 虚拟主机将请求代理到 `127.0.0.1:18082`，转发 `Host` 与 `X-Forwarded-Proto`。活动 v0.9.1 handler 的 `oidcCallbackURL` 优先采用 `frontendBaseURLFor` 并拼接 `/api/v1/auth/oidc/callback`；本地 CNZ Compose 合同因此固定 `FRONTEND_BASE_URL=https://zqkb.yunanht.com`。细节见 [OIDC opt-in 合同](cnz-weknora-oidc-opt-in.md)。
- 本地分支 `codex/cnz-oidc-opt-in-contract-20261203` 相对 `origin/main` 有 **396 行新增、21 行删除**，包含校验器、部署/升级/备份门禁、合同文档及打包哈希回归测试；定向套件为 **268 passed**，嵌入 shell 的 `bash -n` 为 **8/8 通过**。第二方只读安全复核未发现绕过默认关闭或密钥回显阻断；启用 OIDC 的快照仍会被当前恢复合同拒绝。
- 尚未推送或创建 PR：仓库规则要求超过 300 行的改动先获得用户批准；`gh auth status` 显示 token 无效。Shell 的 `HTTP_PROXY/HTTPS_PROXY` 指向未监听的 `127.0.0.1:7897`，匿名直连 GitHub 的 DNS 查询在 5 秒内超时。浏览器可用不代表此 shell 网络/凭据可用；不得据此绕过审批或擅自更改代理配置。
- 当前仍未配置可信 IdP/client 凭据或逐账号身份绑定；testkb OIDC 保持关闭。通过 PR/CI/合并、获得后续部署授权及 IdP 验收条件前，不将该本地分支部署到共享环境。

## 1. 决策建议

1. 当前线上知识库是在官方 WeKnora v0.9.0 上叠加提示词、内置助手、品牌和前端编译资源的版本。已有证据不支持“检索/鉴权/解析 Go 核心被重写”。当前运行后端继承官方完整镜像层，增加的 4 层只覆盖 YAML。
2. 不从服务器当前 Git 分支直接开中汽分支。该目录 HEAD 仍是 v0.8.3，实际文件已基本被 v0.9.0 覆盖；从它开分支会混入上游升级、散落文件与运行态差异。
3. 新的中汽知识服务开发基于干净、锁定 commit 的官方 v0.9.0；当前线上版保留为运行基线及回滚资产，将需要的定制还原为可审阅补丁再移植。不要从当前企业 V2 候选目录或临时 build 目录冒充正式源码基线。
4. 两个 Web 端可以整合用户入口和业务导航。以中汽业务工作台（P0/P1）为产品主平台，WeKnora 作为知识服务；后端保留 Python 业务服务与 Go 知识服务边界。资料维护高级后台可继续独立部署、通过统一身份单点跳转。
5. 即使普通用户入口合并，管理员仍有两套服务的访问场景，因此统一身份仍然需要。推荐同一身份提供方、两个 OIDC 客户端、显式账户映射和各自权限，不共享密码库或会话签名密钥。

## 2. 对比基线与数量口径

### 2.1 为什么不能看 `git diff HEAD` 就下结论

服务器 HEAD 为 `3e22822c1d2397be730c458c7539d0eb8c113a24`，标签 v0.8.3，处于 detached HEAD；工作树相对该基线有 1008 个已跟踪修改文件，约 140712 行增加、47246 行删除，793 个未跟踪条目。这批差异混入上游从 v0.8.3 到 v0.9.0 的升级，不能归因为我方定制。

v0.9.0 的官方 commit 对象不在该 Git 对象库，不能直接在该目录运行准确的 `git diff v0.9.0`。本轮改用交付工程已锁定的官方归档逐文件 SHA-256 清单，先验证清单本身哈希，再对线上目录逐文件核对。

| 项目 | 已核实的值 |
|---|---|
| 官方源码 commit | `f17ee8a8da901bd658a4cb25f40b5fd41adbfdd7` |
| 官方归档 SHA-256（锁文件记录） | `4d5f8f93298a049ea9a35163d8317af7c918e62411a0a2573dce8ddbb2d6f831` |
| 文件清单 SHA-256（本轮重新验证） | `4cb9cb25cea93c2d26c55497935abc2e4c7c2d93c675b4b7858f45fe7518ac48` |
| 官方清单文件数 | 5870 |
| 线上目录字节完全一致 | 5868 |
| 线上目录不同 | 2：`config/builtin_agents.yaml`、`docker-compose.yml` |
| 官方文件缺失 | 0 |
| 指定代码目录额外源码 | 1：`internal/application/service/image_action_loop.go` |

额外源码扫描范围为 internal、frontend/src、config、migrations、cmd、client、docreader、pkg 的指定源码后缀，排除依赖/缓存；不包含运行数据、秘密、用户文档和所有临时文件。清单锁来自既有交付材料，本轮没有重新下载官方 117MB 归档。

`image_action_loop.go` 内有图像动作调度/OCR 逻辑，但搜索调用方只命中自身。它不在官方清单，当前镜像也没有替换官方二进制的层；应作为未纳入正式构建的残留源码调查，不能算已上线功能。未来不能把它顺手带入构建，否则可能产生编译冲突或改变处理逻辑。

### 2.2 运行镜像与源码目录要分开看

| 运行组件 | 当前版本与证据 | 结论 |
|---|---|---|
| 后端 | `yunan/kb-app:cn-prompt-5`，镜像 ID `sha256:958eded08b6bf44d8f8650462e2f732ba4db3920eadb584b45c00c8239289636` | 定制配置镜像 |
| 后端官方基底 | `wechatopenai/weknora-app:v0.9.0`，镜像 ID `sha256:25b20959b7456f7842ef55ed4feff3694dbd0c6f8af4117c1fb3c5dec6bdf14d` | 18 个文件系统层全部是当前镜像的相同前缀 |
| 后端定制层 | 当前共 22 层；增加 4 层，history 均为 COPY YAML | 未重编译或替换官方 Go 可执行文件 |
| 可执行文件 | `/app/WeKnora` SHA-256 为 `cfe6e40a8f3113f4615a8a7210de6bdf7b8604ec37d9ae7c456cf20eb5ad8619` | 已记录现网指纹；容器 writable diff 未显示该文件修改 |
| 文档解析 | `wechatopenai/weknora-docreader:v0.9.0`，镜像 ID `sha256:8c71ec3cc2e291829c3938d2c7dc5f921c1d10551c8774bf844c83bc4aa3cb84` | 当前运行的是锁定官方镜像，不应套用旧 brand3 OCR 补丁已上线的历史说法 |
| 前端 | `yunan/kb-ui:deepknow-26`，镜像 ID `sha256:dfe962147c644e325e2212f0f1ddf83c44f72f5201693dfa48809ee4ef9d01d4` | 自定义静态资源镜像 |
| 前端构建输入 | `/tmp/kbui-build26/Dockerfile` 从 `yunan/kb-ui:v0.9.0-brand3` 继承，COPY 品牌/登录/编译资源 | 不是一份干净 Vue 源码直接构建的可追溯项目分支 |
| 前端回读 | 本轮逐字节核对该 Dockerfile 复制的 214 个文件，现网全部一致，0 差异 | 临时目录可定位现网覆盖物，但必须归档到正式版本控制后再作为开发资产 |

### 2.3 已确认改过哪些内容

**后端配置/回答行为：**

- `config/prompt_templates/system_prompt.yaml`：当前镜像覆盖；保留的 patch 脚本包含简体中文输出约束。
- `config/prompt_templates/agent_system_prompt.yaml`：当前镜像覆盖；保留脚本包含中文说明、精简思考/避免重复复述工具结果的规则。
- `config/builtin_agents.yaml`：当前镜像先后两次覆盖；保留脚本包含数据分析师回答预算调整，例如 32768。具体各 agent 的最终有效参数仍以镜像内 YAML、数据库覆盖和请求参数优先级为准，不能用脚本计划值代替最终运行值。
- `docker-compose.yml` 与现网 override：当前镜像选择、运行依赖、挂载与代理相关部署配置；未把其中凭据内容导出。

**前端界面与编译资源：**

- `index.html`：应用入口与 `assets-v2` 引用、品牌资源与登录脚本加载。
- `brand.css`、`brand-login.css`、`brand-login.js`、favicon：DeepKnow 品牌、布局、登录文案；`brand-login.js` 内硬编码另一项目制度问答 Widget。
- `assets-v2`：208 个编译资源。保留 build 目录中的 assets 与 assets-v2 比较，195 个同名资源字节相同、7 个同名资源不同、6 个当前文件未匹配原始同名文件；7 项包含 KnowledgeBase、KnowledgeBaseEditorModal、PdfSourceViewer、SandboxBackendBadge、Toolbox、一个 index chunk、Markdown 样式。
- 上述资源差异可能只是品牌或 import 重写，不能根据文件名推断某个底层功能被改。两个保留 assets 目录也未证明都是官方原始产物，故这不是正式官方前端差异数量。

当前 `frontend/src` 在官方清单内的文件均一致，说明 Vue/TS 原始源码未承载现网所有品牌/资源补丁。进一步开发前，需要将实际必要补丁回到 Vue/TS/CSS 源文件，建立源码→构建→镜像的可复现链条。

**没有发现我方改动的官方核心源码：**清单内的检索、向量、Go 鉴权/租户、标准数据库迁移、Agent 执行与 docreader 源文件均匹配 v0.9.0。现网模型配置、租户、渠道、资料等数据库内容未作完整差异盘点；这些运行数据会改变行为，但不应混称源码修改。

## 3. 中汽从哪个分支开始

建议建立以下明确边界，以下名称为设计建议，尚未创建分支/仓库：

```text
官方 WeKnora v0.9.0 / f17ee8a...
  └─ 云安可复现基线（移植审查后的提示词/品牌及必要修复）
       └─ codex/cnz-knowledge-profile（中汽功能精简与身份适配）

现有中汽业务仓库 deepseekagent
  └─ codex/cnz-unified-workbench（工作台入口与知识模块整合）
```

现网 deepknow-26/cn-prompt-5 是**兼容与回滚基线**；官方锁定源码加可追溯定制是**开发基线**。不要直接在 `/opt/weknora` 编辑、提交或 build 后切生产；也不从 v0.8.3 的 dirty tree 创建项目分支。

冻结清单应包含：官方源码锁；当前镜像 ID；Compose 主/override 的脱敏结构；3 份覆盖 YAML 的受控版本；前端 214 个覆盖文件及 hash；对应 Dockerfile；必要数据库迁移版本；不含明文秘密的配置项说明。临时目录只是证据来源，归档后才能成为发布来源。源码重建验证引用、解析、检索和 P0 接口后，再执行中汽裁剪。

当前项目工作树另有多项历史未提交修改，应先区分中汽业务切片，保留现有私有小程序配置；本轮不创建新开发分支或提交推送。

## 6. 2026-11-25 基线更新与 SSO 适配实施

复核期间官方已发布 v0.9.1，故新建中汽开发栈的基线调整为官方 tag `v0.9.1`（commit `71c32af9273482e0dad013d0e3bea2f4d719516c`），不再继续以 v0.9.0 作为新部署基线。v0.9.0 仍保留为线上历史核查与回滚参照。v0.9.1 归档 SHA-256 为 `183b0538d895b85906da030b8b62a93bd884cd1967d10bcb38020b549b3bc5cd`，逐文件锁定清单为 `ci/upstream-v0.9.1.json`；准备脚本对清单和归档做哈希校验，逐文件校验后才应用本项目补丁。

检查发现 v0.9.1 官方 OIDC 路径仍以邮箱查找账号，并在找不到时自动创建本地用户；UserInfo 响应还会覆盖 ID Token 的同名 claims。该行为不能满足中汽逐账号确认和四角色固定的约束。本分支新增 `weknora/patches/0001-cnz-explicit-oidc-identity.patch`：

- 认证身份改为已验证 ID Token 的 `(issuer, sub)`，UserInfo 的 `sub` 必须与已验证 ID Token 一致；没有可验证 ID Token、subject 不一致或账号未绑定时拒绝登录。
- 新增 `users.oidc_issuer` / `users.oidc_subject` 唯一绑定字段与 PostgreSQL/SQLite 迁移；邮箱只作资料字段，不参与 OIDC 认证匹配。
- 仅由 SystemAdmin 路由组提供绑定/解绑接口，绑定需要给出已有 `user_id` 和 IdP `subject`；没有自动建号逻辑，原有 WeKnora 用户角色不被改写。
- OIDC 登录返回的 `is_new_user` 恒为 false；现有系统不应对客户客户端开放自助注册。中汽四角色到 WeKnora 角色的映射仍由业务工作台授权层实现，不把两边角色直接等同。

截至 2026-11-26，身份适配补丁已随 CNZ 专属栈部署至 testkb；没有迁移账号、开放注册或接收资料。历史 reviewer 的报告审核/标准复核能力按用户决定逐账号确认；确认前维持原权限隔离，不自动并入业务经理、技术人员或管理员。CNZ 使用新的 Compose 项目名、数据库、Redis、原文卷、容器名和端口，没有挂接或迁移 `yunan-persist` 的既有存储。

### 6.1 testkb 首次部署尝试与失败恢复（2026-11-26）

PR #241 的首次安装部署器、PR #242 的 incoming/release 路径修正、PR #243 的失败阶段标记、PR #244 的项目级镜像参数及 PR #245 的 main tree 校验回退已合并 main，Agent/Python/Go CI 均通过。部署器校验了 `/var/backups/testkb-yunan-persist-20261124/SHA256SUMS`、5 个 `yunan-persist` 容器健康、端口和磁盘余量；基于官方 6,441 文件清单准备的 v0.9.1 源码已上传。以 main `41b55a4d95836edecc9c6fa7913501d5ff04d8f4` 构建的 app、frontend、docreader 镜像均成功。

首次启动后 app/PostgreSQL/Redis/docreader 与前端均运行，app/API 和 UI 返回 200，但 F8 检查发现 Redis 镜像没有健康检查定义，等待门禁未能成立；部署器随后只停止 CNZ 项目，未切换 active 指针，保留了四个带正确 `cnz-weknora` Compose 所有权标签的项目卷。该次回滚后没有 CNZ 容器，5 个 `yunan-persist` 容器仍健康；`/opt` 可用空间约 36 GiB。PR #246 为 Redis 添加 `redis-cli ping` 健康检查。合并后 main SHA 改变，暴露出仅允许“同 main SHA”重试会卡住失败 release；PR #247 改为计算 WeKnora 源码指纹（路径、类型、内容、权限位；排除 `.env`/`.git`），仅当与待部署源码指纹一致、没有 CNZ 容器、四个卷名和 Compose 所有权标签均准确时才允许重试。源码不同、卷异常或 active 指针存在均拒绝。

网络只读探测确认 testkb 可达 `https://goproxy.cn`、`docker.m.daocloud.io`、`https://rsproxy.cn` 和 Debian 清华镜像。PR #244 将 Go migrate 安装改为主项目 `go.mod` / `go.sum` 锁定的版本，并对 app/frontend/docreader 使用项目级 Docker Hub 镜像参数；已锁定 digest 的 Node 与 nginx 保持原 digest。此次实际构建进一步验证这些镜像可用，未修改 Docker daemon 的全局 registry 配置。

### 6.2 CNZ 栈部署结果（2026-11-26）

PR #246（Redis 健康检查与安全重试）和 PR #247（按 WeKnora 源码指纹允许失败部署重试）均已合并。以 `9cb69e89ffc953bbc3f9bb86c2c7bf5c533fe39e` 从干净 main 部署到 `/opt/cnz-weknora` 成功，active release 指向官方 v0.9.1 加本项目补丁。部署器确认 app、frontend、docreader、PostgreSQL、Redis 启动；app/API 与 UI 返回 200。CNZ 端口仅监听 `127.0.0.1:39301` 和 `127.0.0.1:18082`；`.env` 权限为 `0600`；四个卷均带有 `cnz-weknora` Compose 所有权标签。

同日只读复核再次对 `/var/backups/testkb-yunan-persist-20261124/SHA256SUMS` 执行校验，数据库、文件、Redis、部署配置、镜像和环境清单全部为 `OK`。五个 `yunan-persist` 容器仍 healthy；CNZ 与旧栈使用不同项目、容器名、网络、数据库、Redis、文件卷和端口。磁盘余量约 34 GiB。2026-11-26 完成隔离恢复往返：从 CNZ 数据库转储应用 schema 到随机临时库，加入一条 synthetic sentinel，再备份并恢复到第二个随机临时库；当时记录的 91 个应用 schema 对象恢复成功，sentinel 内容一致。CNZ 文件卷当时为 0 个文件，以只读方式复制到临时卷后对 synthetic sentinel 做 tar 备份/恢复与 SHA-256 比较通过。临时数据库、卷和文件已全部清理，CNZ API/UI 与五个 `yunan-persist` 服务仍健康。此项验证了数据库/文件往返方法，不代表整栈冷恢复或从旧栈备份恢复已验收。

2026-11-26 补做整栈冷恢复尝试：安全门回读 CNZ 数据库 `users/tenants/models/knowledge_bases/knowledges/messages` 均为 0，WeKnora 原文目录为空，Redis 有 8 个键；恢复包、数据库 dump、文件目录和 Redis RDB 均在同机 `0700` 临时目录中生成。恢复副本使用独立 Compose 名称/四个临时卷和 `internal=true` 网络，不发布主机端口；五个服务均启动并健康，容器内 API `/health` 与 UI `/` 均返回 200。由于宿主机探测器仍按 localhost 端口轮询，未进入最终的数据库对象/行数和 Redis 键数相等性断言；演练随后中止并显式删除了副本容器、卷、网络及快照目录。源 CNZ UI/API 为 200，五个 `yunan-persist` 服务仍 healthy。该次只证明恢复包可启动成完整服务副本，不算数据冷恢复验收。再次执行整栈副本被自动审批拒绝，原因是重复在共享主机启动恢复栈，且先前中断过临时操作；后续不得绕过审批。

2026-11-26 对探测方式做只读验证：现有 `cnz-weknora-frontend` 容器内同时有 `/usr/bin/wget` 与 `/usr/bin/curl`；从该容器 GET `http://127.0.0.1/` 和 Compose 服务名 `http://app:8080/health` 均返回 200。下一次获批恢复演练应从恢复副本的 `frontend` 容器内探测 `http://127.0.0.1/` 与 `http://app:8080/health`，不可从宿主机轮询未发布的端口；随后在副本内回读相同 schema 范围对象数、选定业务表行数、Redis 键数和文件清单/哈希，全部与快照来源一致并完成清理后才可判定通过。此项只验证了当前 CNZ 服务的容器内网络路径，不代表冷恢复副本已验收。

同日只读核对把冷恢复对象数口径统一为关系类型分组：`public` 有 86 张基础表与 4 个视图，`paradedb` 有 1 张基础表 `_typmod_cache` 和 1 个视图 `index_layer_info`，共 **92 个**（relkind `r/p/v/m`）。两项 paradedb 关系都属于 `pg_search` 扩展；此前记录的 91 是漏计 `index_layer_info` 后的部分统计，不能再用作恢复通过标准。恢复时应逐 schema、逐 relkind 对比这 92 个关系，并对关键业务表逐表比较精确行数。2026-11-26 最新只读基线中，`users/tenants/models/knowledge_bases/knowledges/messages` 六表均为 0 行，Redis `DBSIZE=8`，原文目录 0 个文件（目录占用 4096 字节）。

部署配置中 `DISABLE_REGISTRATION=true`、`OIDC_AUTH_ENABLE=false`；管理员开户交付尚未完成，也未从旧库导入用户或资料。未配置可信 IdP，故没有运行真实登录联调。当前没有把 yunan-persist 的真实客户数据用于验证。**待完成验收**：临时合成管理员开户与关闭注册复核、合成知识上传/解析/检索及引用、OIDC 显式绑定/未绑定拒绝联调、整栈副本中断后的数据数量一致性与最终清理验收、业务工作台到 WeKnora 的浏览器单点跳转与退出验证。缺少真实 IdP、正式管理员指定账号及项目工作台部署地址时，只能完成模拟/隔离验证，不能宣称客户级 SSO 或双 Web 生产验收。

### 6.3 合成问答评测基线（仅 P0 关键词兜底）

用 `p0/eval/weknora_qa.demo.json` 的 22 条合成用例，以临时 Python 3.12 环境运行 `python p0/scripts/run_weknora_eval.py --dataset p0/eval/weknora_qa.demo.json --mode keyword --strict`。结果为：库内问题 **9/14** 正确（64.3%），库外拒答 **8/8**（100%），引用准确率 **9/14**；直接问法 **6/6**，改述问法 **3/8**。未通过的 5 条是 q08–q12，涉及保压时长、燃烧速度限值、浸泡后状态、雾化值和插拔力范围的改述。

该结果来自 P0 本地关键词兜底，延迟约 0.1 ms，不是 CNZ WeKnora 的解析、混合检索或生产性能结果；它不能替代在 CNZ 测试库上传合成文件后以 `--mode weknora --knowledge-id <synthetic-knowledge-id>` 运行同一用例。在线评测必须显式锁定合成资源 ID，缺失或超出客户端 20 个 ID 过滤上限时会在网络请求前拒绝。机器报告和可读报告已归档为 [`weknora-keyword-baseline-2026-11-26.json`](../p0/eval/weknora-keyword-baseline-2026-11-26.json) 与 [`weknora-keyword-baseline-2026-11-26.md`](../p0/eval/weknora-keyword-baseline-2026-11-26.md)。后续验收应报告 WeKnora 模式的命中、拒答、引用和耗时，并与此关键词基线分开。

### 6.4 WeKnora 操作面精简（已合并并部署，登录后验收未完成）

针对“业务工作台为主平台、WeKnora 负责知识服务与高级资料维护”的已确认设计，PR #248 新增并合并前端配置档补丁 `0004-cnz-knowledge-workspace-profile.patch`：CNZ 侧栏仅保留知识库、设置和退出；通用聊天、Agent、自动化、工具箱、组织、制品入口隐藏；路由白名单同时拒绝直接访问这些页面。设置只保留模型、解析器、空间/系统管理、任务队列、审计、账号和成员；隐藏设置的 query 链接回退到模型页。5 项菜单、路由与设置 allowlist 单测、前端构建和完整 CI 均通过。PR 合并 SHA `cc1db5601cc784f68fc1427c027b321c0c7a04d0` 已部署到 `/opt/cnz-weknora`。安全升级器发布前复核备份、容器、卷归属、服务健康、空间和 Compose 隔离；失败自动恢复旧前端；成功要求 API/UI 返回 200 且四个其他容器 ID 和全部数据卷保持不变。部署后回读确认 UI/API 均 200、app/docreader/PostgreSQL/Redis ID 未变、四个 CNZ 卷完整、五个 `yunan-persist` 服务健康，原有备份校验清单全部为 OK。

PR #250 为登录页新增中汽零部件知识管理文案与项目知识图示，去掉 Agent/ReAct/Wiki 轮播宣传；在官方 v0.9.1 干净源码上 6 项前端测试通过、Vite 生产构建成功、完整 CI 通过。PR 合并 SHA `e87a4c85b02c0963c26ec44ea44696ec1fb36977` 已用纯前端升级器部署；浏览器截图确认 CNZ 标题、资料解析/混合检索/来源引用图示和登录说明均显示正确。升级后 UI/API 仍 200、app/docreader/PostgreSQL/Redis 容器 ID 不变、四卷与备份校验正常、旧前端镜像保留可回滚。没有测试管理员账号，因此无法查看登录后的精简侧栏、设置项或直接访问拦截。此精简是操作面约束，不替代 API 服务端授权；业务用户经工作台访问知识检索；仍需在合成管理员账号可用时完成登录后导航验收与业务端 SSO 联调。

2026-11-26 本地综合回归的最新 P0 结果：在一次性本机 PostgreSQL 集群上运行全套 `pytest` **1187 passed / 23 skipped / 5 warnings**，包含会话注销撤销的真实 PostgreSQL 写入/读回。首次冷启动有 1 项 OCR 任务超过其 10 秒等待门限；预热后单项 3.79 秒通过，完整回归重跑通过。testkb 部署器与前端升级器安全测试 **23/23 passed**、工作台与小程序 Node 测试 **66/66 passed** 是此前本地回归证据。一次性数据库已停止并清理。上述均为本地自动化回归，不代表在 testkb 部署新 P0 版本、真实 IdP 登录、生产业务或整栈恢复验收通过。

## 4. 两个 Web 端能否合并

### 4.1 真实差异

| 维度 | 中汽业务工作台（P0/P1） | WeKnora / DeepKnow |
|---|---|---|
| 前端 | HTML/JS/CSS 静态工作台 | Vue/TypeScript 通用知识平台 |
| 后端 | Python/FastAPI | Go 服务 |
| 主要职责 | 报告审核、标准复核、报价、规则、CRM、客户/委托/客服流程 | 资料解析/索引、检索、引用、知识问答与平台管理 |
| 员工账号 | admin/reviewer/sales/viewer；项目授权 | 用户/空间成员 owner/admin/contributor/viewer；知识资源权限 |
| 会话 | P0 签名 HttpOnly cookie | 本地 JWT access/refresh；前端存储 |
| 客户身份 | 小程序登记/业务能力凭证；真实微信身份尚待接入 | 通用平台用户/空间；不能直接当客户企业身份 |
| OIDC | 已有代码，默认可关闭 | 官方 v0.9.0 已有 OIDC；现网公开配置实测 enabled=false |

工作台现有文档描述 `/p0/` 路径部署；`bin/deploy.py` 默认目标是另一业务主机，非当前 kb 主机。kb 主机没有 `/opt/cq-ai-p0`。这只是代码/路径核查，不证明业务站点的实时部署版本或可用性；本轮没有把默认主机值当现网事实。

### 4.2 方案比较

| 方案 | 可行性 | 主要代价 | 建议 |
|---|---|---|---|
| 把全部中汽业务迁进 WeKnora Go/Vue | 技术上可行 | 迁移已写的 Python 业务逻辑/测试，业务状态侵入知识平台，上游升级耦合显著增加 | 不选 |
| 以 P0/P1 工作台为统一产品入口，知识功能通过 API 融入，WeKnora 高级后台按需 SSO 跳转 | 可渐进实施；现有发布/检索适配已提供基础 | 补资料浏览/引用/权限映射；统一前端交互；保留少量服务适配 | **推荐** |
| 保留两个完整平台，统一账号、品牌和入口互跳 | 改动较小，适合作为过渡 | 仍有两套导航、权限与上下文，用户可能在两个地方找任务 | 过渡或管理员专用 |
| 复制数据库/密码或 iframe 嵌入整站 | 表面上容易 | 身份授权不一致、重复状态；iframe 还受站点安全头和令牌模式限制 | 不选 |

“以业务平台为主”是产品与业务责任划分，不要求永远保留现有静态页面技术。近期复用当前页面，后续若统一到 Vue，可逐页迁移展示层，但继续调用既有 FastAPI 业务接口；不把迁移前端顺手变成重写全部业务后端。

### 4.3 统一后的导航

员工看到一个中汽工作台：报告审核、标准与知识、辅助报价、客户与咨询、委托待办、基础数据、规则与管理；按岗位呈现，不要求每个人看到全部入口。

- 标准与知识：标准复核/发布继续用业务流程；资料查询与引用调用 WeKnora；不维护两份相互独立的知识记录。
- 业务经理：内部 AI 辅助报价金额不限；审核委托、调整具体报价/折扣、维护 CRM 报价数据，查看所属客户与咨询记录并主动沟通。
- 技术部门：维护所属业务范围的排期、制定维护加急规则，提供系统技术支持；不默认分配报告审核、标准复核或名称映射管理。
- 系统管理员：管理知识库、排期、资质、名称映射、黑白名单、加急/折扣规则、数据统计与中介风控，以及账号和运行配置；需要高级处理时通过“知识库管理”单点跳转。
- 新客户/小微客户：通过小程序注册登录、上传大纲/描述需求、获取价格/排期/资质、填写提交委托；满足业务条件时才出现转人工入口。

## 5. 统一账户与单点跳转设计

### 5.1 现有实现的兼容缺口

P0 的 `oidc.py`、`main.py` 使用 code+PKCE、nonce、ID token 校验；当前实现按显式绑定的 `(issuer, sub)` 查找已存在且启用的账号，不使用邮箱/用户名作为身份主键，也不自动建号。绑定需逐账号审批。OIDC issuer 和 discovery 返回的 authorization/token/JWKS endpoints 必须为结构有效的 HTTPS URL；callback 必须配置固定 HTTPS `P0_OIDC_REDIRECT_URI`，不信任转发头。P0 的真实 IdP 登录/退出尚未连接客户身份提供方联调。

WeKnora 官方 `internal/application/service/user.go` 原本按 email 查找账户并可自动建号；CNZ 补丁改为已验证的 `(issuer, sub)` 显式绑定、拒绝未绑定身份，并要求 UserInfo subject 与已验证 ID Token subject 一致。该补丁已部署到 testkb 的 CNZ 独立栈，但运行配置仍关闭 OIDC。两端均需等客户 IdP 的 issuer、client、redirect URI 与测试账号后才能完成真实授权码登录和单点退出联调。

因此两端已有安全边界与身份绑定实现，但当前不能宣称已实现可用的单点登录。不得用“同邮箱自动合并 + 首次登录自动建个人空间”开通中汽人员。

P0 本地注销现已撤销当前设备的签名令牌：JSON 模式用 0700 认证目录及 0600 跨进程锁文件维护撤销清单，数据库模式写入会话撤销表；复制的旧令牌在注销后被拒，另一设备的独立令牌保持有效。JSON 与 SQLite 方言测试通过；新建的一次性本机 PostgreSQL 集群上，包含该会话撤销专项的完整 P0 回归 1187 passed、23 skipped、5 warnings，临时数据库已停止并删除。此实现不等同于 IdP 全局退出，也不撤销 WeKnora 自身已建立的会话。

WeKnora v0.9.1 的 `POST /api/v1/auth/logout` 将当前 Bearer token 交给服务层，服务层解析用户 ID 后调用 `RevokeTokensByUserID`，会撤销该用户的全部 WeKnora 会话令牌，而不只当前浏览器令牌；它没有调用 OIDC `end_session_endpoint`。设计双端退出时必须显式告知 WeKnora 退出会中断同账号的其它 WeKnora 设备，并在两端分别完成本地会话撤销后再评估 IdP 全局退出。本轮尚无 IdP 配置和 WeKnora 合成管理员账号，未在运行实例上验证此上游行为；代码依据为 [v0.9.1 logout handler](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/handler/auth.go#L500-L547) 与 [user service](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/application/service/user.go#L1495-L1505)。

### 5.2 统一身份模型

优先复用客户已有企业 IdP；没有时再部署专属身份服务。该角色必须由成熟身份服务承担，不把 P0 本地登录临时变成自研 OIDC 服务端。

```text
identity_account：人员唯一 ID、状态、组织、认证来源
external_identity：(issuer, subject) → identity_account_id，唯一约束
application_account：统一人员 → P0 用户 / WeKnora 用户（分别唯一）
project_membership：人员、项目、部门、有效期
role_grant：人员、四类角色之一、授予人、版本
kb_resource_grant：项目/职责 → WeKnora 租户/库/文档及动作
```

以上是拟新增/对接的数据模型，当前未实现。邮箱/工号用于首次核对或展示，正式绑定以 `(issuer, subject)` 为准；邮箱变更不能变成新用户，也不能把他人的同名账户合并。历史账号迁移先建立对应表并审核，不复制密码。

统一人员身份，应用内保留本地账户和权限投影；不要求共享用户表。拟议角色编码为 business_manager（业务经理）/ technical（技术部门）/ admin（系统管理员）/ customer（新客户/小微客户），仅此四项。部门、项目、客户归属和知识范围属于数据范围，不增设“资料管理员”“复核人”“IT”“审计员”等角色。授予 WeKnora contributor 不能自然推导出报价审批权；业务经理也不能自然推导出知识库 owner。

### 5.3 四角色映射（用户已确认）

| 项目角色 | 业务工作台授权 | WeKnora 所需授权 |
|---|---|---|
| 新客户/小微客户 | 小程序注册登录、上传大纲/描述需求、获取报价（含排期和资质）、填写提交委托；转人工入口按条件触发；仅本人企业业务数据 | 不建立原生后台账号，不进入 WeKnora Web；知识通过业务 API 授权后返回 |
| 业务经理 | 内部 AI 报价辅助金额不限、审核委托、调整具体报价/折扣、与客户沟通、查看所属客户与咨询记录、主动发起对话、维护 CRM 报价数据 | 查询项目内已批准资料；报价数据通过业务维护接口处理，不授予全空间管理 |
| 系统管理员 | 知识库、排期库、资质库、名称映射、黑白名单、加急/折扣规则、数据统计、中介风控，以及账号/系统运行管理 | 管理中汽对应空间/知识库及必要平台设置；不自动获取其他项目资料 |
| 技术部门 | 根据业务数量维护排期项目库、制定维护加急规则、系统技术支持；限所属部门/项目 | 按业务需要读取授权资料；不默认授予知识库全量管理、标准复核、报告审核或平台账号管理 |

P0 现有 admin/reviewer/sales/viewer 是历史实现，不能直接当作目标四角色：sales 的相应业务职责可迁入业务经理，admin 对应系统管理员；reviewer/viewer 必须逐账号确认归属和既有授权，不能自动映射成技术部门或外部客户。本次客服角色表没有定义报告审核/标准复核的角色归属，迁移时保留记录、单列待确认权限，不凭技术部门身份自动授予，也不影响现有线上授权。WeKnora 技术角色仅在适配层投影，项目界面只显示上述四角色。

业务经理“调整报价/折扣”指具体业务单据操作，系统管理员“折扣规则配置”指规则管理，两者分开；技术部门负责排期/加急规则业务维护，系统管理员负责同一模块的配置治理，使用同一份版本化数据与审计，不各建一套规则。客户侧金额门槛不限制业务经理内部辅助报价，但具体审批、计价与对外发布仍按业务规则执行。

现有 `crm:write` 仅管理员可用，不能因本次文档修订就宣称经理已经能维护 CRM。实施时须拆分“报价数据维护”与“资质/排期/映射等全库管理”，按以上四角色逐接口调整，避免把所有 crm:write 管理动作一并开放给业务经理。

### 5.4 SSO 与跳转

```mermaid
sequenceDiagram
  participant U as 员工浏览器
  participant B as 中汽业务工作台
  participant I as 统一身份服务
  participant K as 知识管理后台
  U->>B: 打开工作台
  B->>I: OIDC 登录，state/nonce/PKCE
  I-->>B: 授权码，服务端验证并映射人员
  B-->>U: 本应用会话与岗位导航
  U->>B: 点击知识库管理
  B-->>U: 已配置的后台目标地址
  U->>K: 打开后台
  K->>I: 自己的 OIDC 登录请求
  I-->>K: 已登录身份，无需重复输入密码
  K-->>U: 本应用会话、项目范围与目标页面
```

业务工作台与知识后台注册不同 OIDC client，分别校验自己的回调和受众。应用链接只携带允许的目标路径/资源标识；**不携带密码、access token、长期 API key，不复制 localStorage**。目标站先认证再检查资源权限。

所有跳转目标由服务端配置白名单；资源不存在或无权限时统一拒绝，不显示其他项目是否存在。继续使用 top-level 浏览器跳转，不把 IdP 静默登录建立在第三方 iframe Cookie 上。

推荐产品域与知识管理域分开，例如 `work.<项目域>`、`kb-admin.<项目域>`、`sso.<项目域>`，这些是拟议域名。不同域使用各自的 host-only Cookie，避免全父域 Cookie；授权码只用于标准回调并及时清理回调参数，不成为业务链接令牌。若短期用同域路径，必须验证 Cookie 路径、反向代理、静态资源 base、WeKnora localStorage 命名与跨路径脚本访问风险；同一域名路径不是可靠的应用安全隔离。

### 5.5 开通、停用和退出

- 统一开通：只开通已批准的员工，在两端建立账户投影和项目范围；未知身份拒绝或进入申请，不自动给 owner 或个人空间。
- 调岗/撤权：版本化同步权限；失败时收紧权限，不让旧授权一直有效；需要对两端现有会话做失效处理。
- 停用：统一身份停用，同时撤销 P0 会话、WeKnora access/refresh 会话及授权投影。只禁 IdP 登录不足以使已签发的本地会话失效。
- 退出：分别定义“退出当前应用”与“退出全部系统”。当前 P0 无 IdP 联动退出，完整全局退出需要增加会话撤销与 IdP 支持的退出通知/流程，并实测两个已打开标签页。
- 本地应急账号单独保管，仅限受控运维；普通员工日常通过统一登录，不保留两套自助注册路径。
- 小程序凭证和外部企业身份与员工 SSO 分离；真实客户身份不能使用当前演示登记凭证替代。

### 5.6 服务调用身份

业务平台后台调用 WeKnora 使用限定项目和动作的服务账号；发布和维护凭据与只读检索凭据分离，是否支持所需细粒度范围须对当前版本接口验证。业务网关仍按当前人校验项目、知识和文档，过滤后再返回结果，不能因服务账号能读全库就返回全部结果。

审计同时记录统一人员 ID、应用账号、服务账号、项目、请求关联号和业务动作，避免所有业务操作只显示“系统账号”。不得将 WeKnora 管理员 key 放入浏览器或小程序。

## 6. 分步实施及验收门

| 顺序 | 具体交付 | 通过条件 |
|---|---|---|
| 1 | 冻结现网覆盖物与配置结构、干净官方源码与补丁清单 | 官方 SHA/镜像/前端 214 文件可回读，补丁有正式来源；不依赖临时目录发版 |
| 2 | 决定项目专属实例/空间；梳理账号与现有库归属 | 其他项目资料、渠道、会话保留；所有者账号不作为普通岗位基准 |
| 3 | 接统一 IdP、稳定身份绑定、双端账号投影 | 两端同一人员可登录、未知/停用拒绝、首次不自动授予管理权 |
| 4 | 项目主导航与知识模块统一 | 业务经理/技术部门日常操作留在统一工作台；系统管理员可 SSO 到高级后台；新客户/小微客户仅见本人企业业务 |
| 5 | 项目功能裁剪与角色范围 | 菜单、直接 URL、API、工具、任务都执行项目策略；防跨库/跨项目 |
| 6 | 迁移演练、引用与业务回归、双端会话与退出验收 | 标准发布/更新/检索/引用/业务下载可用；改邮箱、调岗、停用、退出、并发回调、重放和回滚均验证 |

### 当前门禁状态（2026-11-27）

| 门 | 状态 | 已有证据 | 未通过项 / 下一步 |
|---|---|---|---|
| 1. 冻结源码与覆盖物 | CNZ v0.9.1 app 源码补丁已部署；线上历史覆盖归档仍待办 | 官方归档 SHA-256 `183b0538…b3bc5cd`、6,441 文件清单和七个补丁重放通过；active release `a763d735c68f9e4224c33ca78ee59dafd2ea4099` 由干净 main 部署并带源指纹校验 | 现网旧 WeKnora v0.9.0 的 214 个前端覆盖文件及配置可复现归档仍需单独完成；不能把历史临时取证目录当发布来源 |
| 2. 项目实例与账号/资料归属 | testkb CNZ 栈健康；首位系统管理员已建立，知识资料仍未初始化 | 2026-11-27 只读回读 active release `a763d735c68f9e4224c33ca78ee59dafd2ea4099`、CNZ 六容器健康、yunan-persist 五容器健康、API/UI 200；schema `138|f`；管理员 1 个且为系统管理员；`tenants/organizations/knowledge_bases/knowledges/resources/data_sources/chunks/messages` 均为 0；部署前 CNZ-only 快照通过权限、SHA-256 与 pg_restore 清单校验；未导入客户资料 | OIDC 保持关闭、主服务注册模式 `invite_only`；历史账号、现有知识库/渠道/资料所有权尚未逐项确认；不得因此迁移或重分配账号 |
| 3. 双端身份与账号投影 | 本地合成流程与 WeKnora 部署补丁已完成；真实身份联调待客户条件 | P0 start/callback 路由经内存 IdP 覆盖 discovery、PKCE/S256、token/JWKS/RS256、nonce 与显式 issuer/sub 映射；25 项 OIDC 测试通过。WeKnora Gin start/callback + `LoginWithOIDC` 合成流程覆盖 nonce、UserInfo、显式绑定和未绑定拒绝；Go 四包 OIDC 测试及 service/handler race detector 通过；0007 已部署到 testkb | 客户 IdP、真实账号与双端 callback 配置未提供，且当前 OIDC 关闭；仍需验证双端登录、未知/停用账号拒绝、IdP 全局退出及 WeKnora 会话退出；reviewer 历史权限逐账号确认；P0 PostgreSQL 集成结果见 Backlog，本地分支尚未触发 CI |
| 4. 统一主导航 | P0 工作台至 WeKnora 的管理员入口已本地浏览器验收；testkb 联跳未完成 | 已确认 P0/P1 工作台为业务主入口；临时合成管理员看到 WeKnora OIDC 管理台链接，合成技术账号不显示；链接配置缺失/格式错误时隐藏，目标不传递 P0 会话；testkb 已有系统管理员账号，但尚未验证登录后菜单 | 尚无可信 IdP、testkb 未配置外部可访问的 CNZ 管理地址；不能验证真实目标导航或 SSO 回调，需要 IdP 与两个端点配置 |
| 5. 项目功能与角色范围 | P0 服务端边界已本地实现并回归，testkb 未部署验收 | 新业务经理/技术账号空项目范围拒绝访问；检索前按项目过滤 WeKnora 知识；角色/范围/审核授权变更撤销旧会话；授权审计失败拒绝写入；旧账号兼容边界有测试 | WeKnora 实际 KB、CRM/报价/客服等业务路由仍需在 CNZ 测试环境对照角色逐项验收；跨项目拒绝和管理员操作还未在 testkb 登录验证 |
| 6. 恢复、检索、业务与会话回归 | 未通过 | DB/文件/Ollama/Redis 归档分别在隔离环境做过恢复；部署前快照的 SHA-256、权限、PostgreSQL dump 可读性验证通过；P0 当前令牌注销/重放拒绝本地回归及 WeKnora Go OIDC 定向测试通过；纯关键词合成基线为库内 9/14、库外拒答 8/8（不是 WeKnora 实际检索）；管理员账号已创建，临时引导端已移除；在线 Redis DB0 的 8 keys 已分类为 6 个短 TTL 的 asynq 进程心跳、2 个持久注册表；同一归档在无网络 Redis 恢复副本保留 2 个持久注册表，其他类型为 0 | 整栈冷恢复及全量数据相等断言未完成；在线/副本数量差异已定位为进程心跳到期；仍未比较持久注册表内容或验证任务恢复，不能视为整栈恢复通过；知识库、知识、资源、数据源、分块和消息均为 0，WeKnora 实际检索/引用尚未运行；还需管理员登录后上传合成资料、可用模型配置，并完成双 RP 登录、账号变更/停用及跨端退出验收 |

结论：当前可以确认 CNZ 知识服务栈已隔离部署且健康，P0 项目权限代码已在本地通过全套回归；不能据此宣称双 Web 整合、真实 OIDC、testkb 服务端权限、WeKnora 检索或整栈灾备已验收。恢复副本复测需等获批后在内部网络运行并对齐 92 个关系、关键表行数、Redis 键数及文件清单；当前审批拒绝不允许通过变更探测方式或其他路径绕过。

2026-11-26 部署更新：本地提交 `d865df7c496a08de97fac2869e599e9dd0099975` 经固定 v0.9.1 归档、七补丁重放及 app-only 升级器部署到 testkb；运行 active release 已由旧版本切换到该代码提交，app 镜像已重建。升级前有效快照为 `/var/backups/cnz-weknora/20261126T052341Z-e87a4c85b02c0963c26ec44ea44696ec1fb36977.QWU7vO`。升级成功标记及独立只读回读确认 schema `138|f`、API/UI 200、五个 CNZ 服务运行、四个 CNZ 卷不变、五个 yunan-persist 服务健康，OIDC=false、注册模式 invite_only。后端升级器保留原 app 镜像回滚标签；未运行数据库迁移、未触碰 yunan-persist，也未导入客户资料。此部署使本地 0007 nonce 补丁进入 testkb 源码，但不表示客户 IdP/账号绑定已启用或通过运行态验收。

2026-11-27 部署与首管理员引导收口：PR #258、#259、#260 已合并；使用 `/var/backups/cnz-weknora/20261127T015420Z-b89348a321188a13d5acee6bf99ee856c2c8350f.TtTneK` 快照后，将干净 `main` commit `a763d735c68f9e4224c33ca78ee59dafd2ea4099` 部署为 active release。独立回读确认 API/UI/临时引导端均 200、schema `138|f`、OIDC=false、主服务 `invite_only`、`yunan-persist` 5/5 健康。临时 loopback 引导端仅用于注册指定的首位系统管理员；数据库回读确认该账号存在且 `is_system_admin=true`。注册完成后已删除引导容器及临时管理员邮箱 override，主服务继续 `invite_only`；当前 6 个 CNZ 业务容器运行，`tenants/organizations/knowledge_bases/knowledges/resources/data_sources/chunks/messages` 均为 0，没有导入客户知识资料。该账号创建不等于真实 IdP 或双 Web SSO 验收；合成知识上传、检索与引用仍待运行。

2026-11-26 临时本机管理员引导首次注册返回 HTTP 400。日志显示 GORM 将 Go 字段 `OIDCIssuer`/`OIDCSubject` 映射为 `o_id_c_issuer`/`o_id_c_subject`，而已应用的 schema 138 migration 建立的是 `oidc_issuer`/`oidc_subject`。数据库只读核验确认 schema `138|f`、正确列与唯一索引存在、users 仍为 0；失败请求中的密码已由日志脱敏。修复已通过 PR #257 合并，提交 `b03dfab`，GitHub 检查通过；尚未部署。bootstrap-aware 分支 `codex/cnz-bootstrap-aware-backup-upgrade` 已加入严格 loopback 校验、备份期间暂停写入及升级/回滚时同步重建 bootstrap，并分别校验 app runtime 与 active bootstrap release。独立安全复核发现旧 active release 缺 bootstrap override 导致回滚失败风险；现改用暂存 override，并在 app 替换前校验存在性、SHA-256 和完整 Compose 合并配置，独立复核通过。本地定向 pytest 26 项通过，另用 Docker Compose fixture 验证 7 个 service 合并及 bootstrap 仅绑定 `127.0.0.1:39302`。当前分支相对 `origin/main` 为 231 insertions / 28 deletions（259 changed lines），代码和记录已提交，GitHub CLI 已恢复登录；PR/CI 待进行。用户确认小于 300 行自动创建并合并 PR，超过 300 行须用户审批。通过 CI、合并并重新核验备份后才能部署。主服务保持 `invite_only`，注册成功前不删除引导服务。

SSO 先做两端互跳可作为入口融合的过渡。只有统一品牌或在两页放导航链接不算统一账户；只有 OIDC 登录成功不算全局退出和权限同步完成。实施工期需在客户 IdP、历史账号数量、字段和资料迁移范围明确后排，不沿用上一份功能精简估算直接相加。

## 7. 本轮证据与剩余限制

### 7.1 新版基线复核门（2026-11-25）

官方发布页显示 v0.9.1 于 2026-11-24 发布，包含 OIDC PKCE S256、请求体大小限制、知识检索及解析修复等改动。2026-11-25 的初审结论要求在部署前核验该版本；该门已由后续工作完成：v0.9.1 源码归档与 6,441 文件清单已锁定，CNZ 补丁经 CI 验证，基于干净源码构建并部署到隔离 testkb 栈。当前整体验收状态见“当前门禁状态”矩阵；v0.9.0 继续作为线上历史比较与回滚参照。

- 官方发布页：[Tencent/WeKnora Releases](https://github.com/Tencent/WeKnora/releases)。
- 本地已锁定的 v0.9.0 清单：[ci/upstream-v0.9.0.json](../ci/upstream-v0.9.0.json)。

- 机器可读结果：[官方源码与镜像溯源核对](weknora-assessment-assets/source-v090-comparison-20261124.json)。
- 可复跑脚本：`scripts/audit_weknora_source_readonly.py`；锁定的 5,870 项官方文件清单已随项目保存为 `ci/upstream-v0.9.0.json`，SHA-256 为 `4cb9cb25cea93c2d26c55497935abc2e4c7c2d93c675b4b7858f45fe7518ac48`。脚本要求显式提供 SSH 目标，只做远程只读核验并把结果写到本地；未执行任何项目部署脚本。
- 业务身份来源：`p0/app/auth.py`、`p0/app/oidc.py`、`p0/app/main.py`、`docs/p1-sso/README.md`。
- 知识身份来源：官方匹配源码 `internal/application/service/user.go`、`internal/handler/auth.go`、`internal/router/routes_auth_tenant.go`；公开 OIDC 配置在标准 HTTPS 与实际 :8090 入口均返回 enabled=false。
- 未重建镜像、未执行真实 IdP 登录或会话停用实验、未修改数据库、未逐行恢复 214 个前端编译资源为源码。本轮结论是已核实范围内的架构决策，不是宣称 SSO 或融合已实现。
- 旧的企业 V2 / brand 交付材料含其他补丁与候选分支；不得将这些功能未经当前镜像验证就记作本次现网改动。

2026-11-27 服务端路由功能档开发：新增锁定补丁 `0008-cnz-server-feature-profile.patch`，只在 `WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin` 时启用 CNZ 服务端路由 allowlist；未知非空 profile fail closed，且对 WeKnora 自助注册/邀请开户/自动开户及单租户外的租户创建、删除、枚举和全局配额操作执行方法/路径拒绝；主 app 启用 profile，临时 loopback bootstrap-app 必须不含该变量。首次部署与后端升级/回滚脚本均检查最终 Compose 环境及容器实际环境，防止部署中丢失路由限制。安全复核确认部署/回滚/bootstrap 边界无阻断问题。用官方 v0.9.1 归档验证 6,441 个文件并成功重放全部八个项目补丁；本机 Compose 配置回读确认 app profile 为 `cnz-knowledge-admin`、bootstrap profile 缺席；Python 与嵌入 shell 语法检查通过。新增真实 `NewRouter` 集成覆盖并经独立静态复核；该 Go 测试因本机没有 Go 工具链未能执行。工作台/小程序 Node 回归 66/66 通过。最新代码提交 `2e65879` 并推送到 `codex/cnz-weknora-server-feature-profile`；相对 main 为 12 文件、436 additions/19 deletions（455 changed lines），超过 300 行阈值，沿用用户此前对该分支 PR 的明确批准。GitHub CLI 的本地 token 当前无效，PR 比较页仍在等待用户完成 GitHub 网页登录后交还控制；因此 PR/CI 尚未创建/运行。此实现尚未合并或部署，不能作为 testkb 路由收口验收。

2026-11-27 Go 工具链纠正：本机 PATH 无 Go，但发现先前缓存的 `/private/tmp/go-toolchain/go/bin/go`（Go 1.26.11 darwin/arm64）。使用已验证 6,441 文件并应用八补丁的临时源码，补齐 go.mod/go.sum 锁定依赖后，真实 router 包 `TestInstallCNZFeatureProfile` 已实际通过（2.126s）；因此此前“Go 不可用、该测试未执行”的记录已被此结果取代。GitHub PR/CI 和 testkb 部署尚未完成。

2026-11-27 最终测试配置复验：真实路由测试改用 `t.TempDir()` 作为原文根目录并显式设置 `Tenant.EnableRBAC=true`，独立静态复核通过。在重新校验 6,441 文件和重放八补丁的 final6 临时源码中，用 Go 1.26.11 实际执行 CI 同一筛选表达式，repository/service/handler/router/types 五包全部通过；对应耗时 2.059s/6.642s/3.638s/8.475s/9.151s。沙箱内首次 OIDC 复验因 loopback bind 被拒而失败，允许本地端口后全组通过。这是本地定向结果，GitHub CI 尚未触发。部署前必须先由指定管理员初始化中汽工作区（当前 tenants=0），否则 profile 禁止建租户会阻止后续初始化；本轮未部署。

反向验证：仅在 final6 临时源码副本中移除守卫安装后，真实 NewRouter 子测试按预期失败（预期 404、实际 500，测试退出 1）；退出时已自动恢复原文件。恢复守卫后，完整 TestInstallCNZFeatureProfile 再次通过（1.457s）。该验证不触碰仓库补丁或目标环境。

2026-11-27 工作区初始化升级门禁：后端升级器增加只读 PostgreSQL 就绪检查，要求恰好一个未删除且启用的工作区，以及其中存在启用中的系统管理员与有效 Owner/Admin 成员关系；查询错误、空值、异常输出和不满足条件均停止升级。在预检、持部署锁后以及构建结束替换 app 前复查。新增 17 个 SQL 语义场景、7 个 mock shell 返回场景和调用时序检查；修正既有 Compose 测试 fixture 缺 profile 参数的问题。部署/备份/Ollama/后端升级四套定向 pytest 共 83 passed（0.57s），四段嵌入 shell 的 bash -n 通过；真实 testkb 仅执行同一只读 SELECT，返回 not_ready（exit 0），确认当前尚未初始化工作区。未调用部署器、未变更账号或数据库。

配套回滚修正：把“镜像标签可能已被构建改变”与“app 替换已经开始”分开记录。构建/工作区复检失败只恢复镜像标签；实际替换开始后的失败才重建旧 app 和（存在时）bootstrap。四个 mock 回滚用例覆盖替换前/后与 bootstrap 有/无的组合，均通过。独立复核确认工作区 SQL/字段与只读、限时查询设计无阻断问题；部署 flock 只串行部署器，最后 SELECT 与 app up 之间仍存在管理员并发改动的短窗口，不能把即时复检当作应用维护锁。

2026-11-27 平台密钥管理收口：发现前端 CNZ profile 已隐藏 PlatformAPIKeys.vue，但服务端 /system 组仍允许平台密钥管理。0008 补丁新增对 `/api/v1/system/admin/api-keys` 及其子路径的拒绝；保留工作区 `/tenants/:id/api-keys` 和系统账号管理。固定归档重新验证 6,441 文件与八补丁后，真实 Gin 路由检查通过（2.462s）；新断言覆盖 3 个平台路由 × 匿名/模拟 Bearer/模拟 API-key 共 9 个 404，以及工作区密钥和系统用户列表的匿名 401。删除该限制后的反向测试失败（预期 404、实际 401），退出时已恢复源码，恢复后完整 profile 检查再次通过（1.319s）。独立只读复核确认全局 guard 顺序、路径边界及工作台检索密钥路径未受影响。没有使用有效身份凭据，不能据此宣称真实四角色验收。

2026-11-27 GitHub 认证结论纠正：此前沙箱内 `gh auth status` 无法访问网络，却被误判为本地凭据无效；在与成功 git push 相同的网络权限下，只读检查确认 keyring 中现有账号登录有效。没有重新登录或修改凭据。当前分支 PR 查询为空；可继续沿用用户既有批准，创建 base=main 的单个 PR 并等待 CI。此前“必须用户重新登录才能推进”的结论已失效。
