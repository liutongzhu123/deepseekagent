# 中汽 testkb 运行态与验收证据（2026-12-05）

## 范围

本记录补充 2026-12-03 部署记录，记录本次对 testkb、现有 CNZ-only 快照和本地 WeKnora 合成评测报告的核验结果。运行态操作均为只读；没有上传或更改资料、重启服务、创建恢复资源、运行数据库写入，也没有触碰 `yunan-persist`。

## testkb 当前运行态

- SSH 目标 `yunan-101` 对应 `101.201.74.10`；CNZ WeKnora 容器、数据卷和数据库位于独立的 `cnz-weknora` Compose 项目。
- CNZ 6/6 容器运行：app、docreader、Ollama、PostgreSQL、Redis 均 healthy；frontend running（未配置 Docker healthcheck）。app API `/health` 和前端首页均返回 HTTP 200。
- app 挂载配置对应源码发布 `7aa9fa20d9ea40298da099b448e616780a181088`，app image 为 `sha256:4ae3092952180a41b076ec4fe86e49363aec88d53f696e544f3c119508ed1068`。当前前端活动 release 指针为 `ca9fefccc15b3b07fbefbf54c164a365b606b36a`，frontend image 为 `sha256:dffcfe41593c6cfc3a241fd3954366b2814a44006a2028ffa83002742263d25a`。
- schema 为 `138|false`；运行环境中 `DISABLE_REGISTRATION=true`、`OIDC_AUTH_ENABLE=false`、`OIDC_AUTH_PKCE_ENABLED=true`、`WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin`。
- `yunan-persist` 5/5 healthy。本次未对其执行操作，因此这是当前健康状态回读，不是前后容器/卷指纹对比。
- `/var/backups` 文件系统可用空间为 **30,835,088 KiB**（约 29.4 GiB）。这不是 Docker 数据根目录容量门禁的替代结果。
- `https://zhongqi.yunanht.com/p0/health` 返回 P0 版本 `0.8.4`。首次探测使用 `curl -k`，不能证明 TLS 证书链；后续复核改用默认证书校验的 `curl --fail --silent --show-error`，请求成功并返回同一版本。健康版本号不包含提交 SHA，仍不能证明线上代码树与当前 Git `main` 完全一致。真实 IdP 登录和双 Web 单点跳转未验收。

本轮继续只读回读确认：app 容器仍挂载 backend release `7aa9fa20d9ea40298da099b448e616780a181088`，frontend image 未变化；CNZ app、docreader、Ollama、PostgreSQL、Redis、frontend 共 **6/6 running**，其中 5 个 healthcheck 服务均 healthy。`yunan-persist` **5/5 healthy**。DockerRootDir 所在文件系统当前可用 **30,824,664 KiB**（约 29.40 GiB）。运行配置仍为 `cnz-knowledge-admin`、OIDC 关闭、PKCE 开启；本次未写服务器或改配置。

## 已有快照重新核验

使用快照 `/var/backups/cnz-weknora/20261204T172332Z-a1e14792e897349ba6f14d25ac0f3cd48faec200.DffYG5` 做只读核验：

- `SHA256SUMS` 中列出的 **9/9** 文件校验通过；快照目录共有 10 个文件（含校验清单），权限均为 `0600`；目录权限 `0700`，无 `INCOMPLETE` 标记。
- 数据库大小记录为 **30,078,643 字节**，`database-table-counts.txt` 有 **86** 行。
- 快照计数：tenants=1、knowledge_bases=1、knowledges=1、resources=1、chunks=7、messages=0。
- 原文卷归档有 4 个 tar 条目（3 个目录、1 个文件）；唯一文件大小 **1,888 字节**，MD5 与仓库合成验收夹具一致。未读取或输出文件正文。

这些证据支持“唯一知识资料是合成夹具”，不替代隔离恢复验收，也不声称快照内不含管理员账号等系统元数据。

### 冷恢复资源前置复核（2026-12-05，Asia/Shanghai）

- 只读检查 Docker 实际数据根目录 `/var/lib/docker`：所在文件系统 `/dev/vda3`，当时可用 **30,831,192 KiB**（约 29.40 GiB）。同一快照的归档头遍历得到解压后普通文件合计 **3,665,495,314 字节**；数据库大小 **30,078,643 字节**，dump **359,283 字节**。按恢复脚本门槛（上述三项相加再加 4 GiB）需 **7,990,900,536 字节**，探测时余量约 **21.96 GiB**。
- 快照 SHA-256 清单 **9/9** 校验通过，目录权限 `0700`，无 `INCOMPLETE`；当时没有带 `cnz.restore.project` 标签的容器或卷。`yunan-persist` **5/5 healthy**，CNZ WeKnora **6/6 running**。
- 以上只说明本次探测时空间和清理起点满足恢复前置条件；空间、运行栈指纹和共享锁在正式执行时必须重新核验。未创建恢复资源、未导入数据、未重启服务，也未执行清理；缺少可用 API key 与合成查询，冷恢复仍未执行。

## 已有 WeKnora 在线合成评测

本机保存的评测报告时间为 2026-12-05 12:54（Asia/Shanghai）。报告声明请求与实际模式均为 WeKnora，覆盖 1 个 KB、12 个 chunks、22 个合成问题：

| 指标 | 结果 |
|---|---:|
| 库内问答及引用匹配 | 11/14（78.6%） |
| 直接问法 | 6/6（100%） |
| 同义改写问法 | 5/8（62.5%） |
| 库外拒答 | 8/8（100%） |
| 延迟 | 平均 627.7 ms；P95 596.9 ms |

3 个未通过项均为“已检索到内容，但引用不匹配”：`q09` 期望 5.3 阻燃要求，报告首条引用指向 5.2；`q11` 期望 5.5 雾化要求，报告首条引用指向 5.4；`q14` 期望 5.3 阻燃方法，报告首条引用指向 5.2。评测报告没有保存候选 chunk ID、完整 citation 元数据或 query-rewrite 记录，因此仅凭该报告无法定位是候选召回、排序还是引用映射造成的偏差。

该报告是已有的一次运行结果，不是本次对最新代码的复测。当前 shell 没有 `P0_WEKNORA_API_KEY`；需要先安全取得可用的合成资料专用 key，之后用具备 citation audit 字段的当前评测器重新运行同一组 22 题。不得将这份报告的 78.6% 作为最终检索验收通过。

### 本地关键词对照（2026-12-05）

在同一份合成 22 题数据集上，以当前评测器显式指定 `--mode keyword` 重跑：库内命中及引用匹配 **9/14（64.3%）**，直接问法 **6/6**，同义改写 **3/8**，库外拒答 **8/8**；本地平均/P95 均约 **0.1 ms**。未命中的是 `q08`–`q12` 五道改写题。与历史 WeKnora 报告的 11/14 相比，关键词基线少 2 道库内题；该差值只描述这两次不同检索模式的结果，不能用于推断 WeKnora 线上改进或退化。

`standard_qa.answer()` 在 WeKnora 为必需底座时，WeKnora 未配置或不可用会报不可用错误，不会静默将关键词答案当作正式结果；关键词结果是显式基线，或非必需配置下的降级路径。此对照不访问线上服务，不包含 citation audit 的 chunk ID/改写元数据，也不替代最新代码的在线评测。

## P0 主干本地回归（2026-12-05）

- 对与远端 `main` 的 P0 源码一致的工作树执行 `uv run --offline --python 3.12 --with-requirements requirements.txt --directory p0 python -m pytest -q tests`：**1,262 passed、42 skipped、0 failed**，用时 **45.27 秒**。
- 共 5 条弃用警告：1 条来自 Starlette/httpx TestClient 集成方式，4 条来自 Pillow `Image.getdata()`。本地测试使用合成夹具、临时目录和测试内 loopback/mock 服务；不覆盖线上真实 IdP 登录、WeKnora 在线检索或 testkb 冷恢复。

## 2026-12-05 后续独立复验

- 从 GitHub 获取的干净 `main` 为 `fe21f0691bc034d44fd4a3f2306c3fb3c77d717a`。该版本 P0 全量回归在默认沙箱首次有 3 个只绑定本机临时端口的 mock 测试被拒；在允许 localhost loopback 的执行环境重跑后为 **1,262 passed、42 skipped、0 failed、5 warnings**，耗时 **57.83 秒**。
- 仓库根目录部署/合同测试使用同一 Python 3.12 虚拟环境作为子进程解释器，结果为 **427 passed、0 failed**，耗时 **8.08 秒**。若子进程误用系统 Python，首次运行出现 19 个 `137` 退出；统一 `PATH` 后复跑全绿。
- 以固定官方 WeKnora v0.9.1 归档（SHA-256 `183b0538d895b85906da030b8b62a93bd884cd1967d10bcb38020b549b3bc5cd`）重新校验 **6,441** 个源文件，并在空目录应用 **12** 个 CNZ 补丁成功。当前执行环境没有 Go 编译器，因此本轮没有重跑 Go 包测试。
- 最新 testkb 快照的 `SHA256SUMS` **9/9** 通过，目录 `0700`、快照文件 `0600`，无权限异常；数据库计数为 1 KB、1 条 knowledge、1 个 resource、7 chunks、0 messages。CNZ 当前 6/6 running，`yunan-persist` 5/5 running。本轮没有对两套栈执行写入。
- 自动审批审查拒绝启动最新 22 题 WeKnora 在线评测和隔离冷恢复。评测会向 WeKnora 发送合成问题；恢复会在共享 testkb 主机读取完整数据库/卷快照并启动临时容器，快照可能包含持久化秘密。没有发出评测请求、导入快照或创建恢复资源；待用户明确批准具体范围后继续。

这些本地结果验证了 P0 与部署/合同脚本当前 `main` 的回归，也验证了 WeKnora 上游归档与补丁可复现；它们不替代 WeKnora Go 测试、在线检索、testkb 冷恢复或真实 IdP 双 Web 联调。

## 未完成门禁

1. **检索与引用**：用当前评测代码重跑并记录每题的 `knowledge_id`、chunk ID、条款/页码/类型和改写元数据；在修复后对同一 22 题重跑，报告 base/head 差异。三条引用错配未收敛前不通过。
2. **隔离冷恢复**：尚未启动恢复副本。执行前必须用干净 `main` checkout，重新校验快照、容量、镜像 ID、部署锁及 CNZ / `yunan-persist` 指纹；成功标准包括数据库逐表计数、归档卷内容摘要、限定到合成 knowledge ID 的检索，以及仅清理本次带标签资源并回读无残留。现有健康状态不等于恢复通过。
3. **双 Web 身份与导航**：testkb 当前 OIDC 关闭。客户可信 IdP 和 callback 尚未完成运行态联调；需验证管理员授权、业务账号拒绝、账号绑定/停用以及两端退出。P0 `/health` 版本号不替代这些验收。
4. **API Key 一次性取回**：当前 shell 环境未配置 key。上次尝试只读检查用户所有的 Ego Lite 工作空间被自动审批审查拒绝；已请求用户授权接管并保留原标签页。不得从掩码列表推断或恢复旧明文 key。

## 验收结论

testkb CNZ 栈、持久业务栈和已有快照目前具备继续验收的基础；快照中的唯一知识文件已核对为合成夹具。检索评测有 3/14 库内问题引用错配；隔离冷恢复、真实 IdP 双 Web SSO、最新代码重测和项目最终交付均未完成。本记录不把部分健康检查或历史评测提升为项目整体验收结论。

## 2026-12-06 续验

### 主干发布指纹与 P0 部署状态

- PR #314/#315 已合并；当前 main 为 `b9ffaa1f58708889fe78f3461aa153dc73c90f81`。从干净 main 生成的 P0 发布包包含 261 个文件，SHA-256 为 `14d099ee6590c0caa95a26b20ce4b4720a86c0ff9002b0c1a3cd6b8080fc9c14`；release manifest 校验为 `ok=true`，文件数及包摘要一致。
- 对公开 `https://zhongqi.yunanht.com/p0/health` 的只读探测返回 HTTP 200，版本仍为 `0.8.4`，没有 `git_commit` 字段。由此只能确认新发布指纹尚未在线上 health 中得到证明；本轮没有部署。
- 仓库没有 P0 部署 workflow；`gh secret list` 与 `gh variable list` 的仓库级清单无条目（不代表组织级 secrets 状态）。本机 SSH 身份连接已指定 P0 地址 `123.57.11.86` 返回 `Permission denied (publickey,password)`。未向服务器写文件或尝试 SCP。
- testkb 最近只读复核：CNZ 6/6 容器运行、配置 healthcheck 的 5/5 healthy，`yunan-persist` 5/5 healthy；DockerRootDir 可用空间 30,855,024 KiB，文件系统 93% 已用。未清理磁盘、重启或改动任何服务。
- 当前尚缺安全可用的 P0 发布 runner/凭据；WeKnora 在线逐题 citation audit、隔离冷恢复一致性、客户 IdP 下双 Web 联登都仍未验收。`/health=200` 和本地 release 校验不替代这些门禁。

### 当前运行态只读回读

通过 `yunan-101` 重新探测：CNZ WeKnora 共 6/6 容器运行，5 个配置健康检查的服务均 healthy；`/health` 返回 `{"status":"ok"}`。原 `yunan-persist` 为 5/5 healthy。运行标志仍为 `DISABLE_REGISTRATION=true`、`OIDC_AUTH_ENABLE=false`、`OIDC_AUTH_PKCE_ENABLED=true`、`WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin`。本轮没有改动服务器、服务配置或知识数据。

### 合成评测器本地复核

使用离线缓存依赖在临时 Python 3.12 环境运行同一 22 条合成问答集的 `keyword` 基线：库内命中 **9/14**，库外拒答 **8/8**，引用准确率 **64.3%**，平均延迟 **0.1 ms**、P95 **0.3 ms**；直接问法 **6/6**，同义改写 **3/8**。报告实际模式明确为 `keyword`，不是 WeKnora 在线检索。JSON 报告 SHA-256 为 `c8c7d2a95dd8837721441e55f2fe8eed01719f1010353fd9081462400baf9b84`。

为验证评测和恢复门禁，在隔离测试中运行 `tests/test_restore_cnz_weknora_testkb.py` 与 `p0/tests/test_run_weknora_eval.py`：**96 passed，2.96 秒**。用例 mock 外部 SSH、Docker 和 WeKnora 写操作；这只证明本地门禁行为，不代替 testkb 在线评测或冷恢复。

当前执行器中的 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID` 均未设置，因此没有发出在线评测请求，隔离冷恢复也未启动。不得用本节的关键词结果替代 WeKnora 验收；在线评测与冷恢复仍需使用仅限合成资料的 key 和重新核验的 KB/knowledge ID。

### 当前 main 的完整 P0 回归

2026-12-06 在干净 `origin/main` 工作树执行 `uv run --offline --python 3.12 --with-requirements requirements.txt --directory p0 python -m pytest -q tests`：**1,262 passed、42 skipped、0 failed**，用时 **41.82 秒**，共 5 条弃用警告（1 条 Starlette/httpx TestClient、4 条 Pillow `Image.getdata()`）。这是 P0 本地回归证据，不替代线上 WeKnora 检索或冷恢复验收。

### P0 线上状态与部署通道

2026-12-06 绕过本机失效代理后只读请求 `https://zhongqi.yunanht.com/p0/health` 返回 HTTP 200：版本 `0.8.4`、`auth=enabled`、`weknora=configured`、`store=json`、`tasks=off`。健康响应不包含 Git commit SHA，因此不能据此证明 PR #300 的引用映射修复已部署。使用本机 `id_rsa` 与 `yunan_demo` 身份尝试连接已指定的 `123.57.11.86`，SSH 返回 `Permission denied (publickey,password)`；本轮未对该主机执行写入或部署，也未把该地址推断为唯一 P0 部署目标。

### 主机归属与部署入口复核

- 本次核对 DNS A 记录：`zhongqi.yunanht.com` 指向 **123.57.11.86**（P0 Web）；`zqkb.yunanht.com` 指向 **101.201.74.10**（testkb WeKnora）。此前 `yunan-101` SSH alias 解析到 `101.201.74.10`，因此该 alias 只用于 WeKnora/testkb 运维，不能拿来发布 P0。
- 仓库当前只有 agent CI 与 P0 CI workflow，没有 P0 部署 workflow；`p0/scripts/release_kit.py` 负责打包/校验，并非目标机部署器。仓库里的 `bin/deploy.py` 属于外部 DSH 部署通道，默认目标为 `root@123.57.11.86`、预期私钥 `/home/dshadmin/.ssh/cq-target.pem`，且 `DEPLOY_ENABLED=0`。不能因为文件存在就声称 P0 已由它部署。
- 在可访问的 testkb 主机 **101.201.74.10** 上，预期的 `/opt/dsh-agent`、部署状态文件及 `/home/dshadmin/.ssh/cq-target.pem` 均不存在；本机尝试以 `id_rsa`、`yunan_demo` 连接 P0 地址 **123.57.11.86** 被拒绝。因此当前没有证据表明本机或 testkb 主机持有可用的 P0 部署入口。
- 结论边界：本次没有部署，也没有通过 `/p0/health` 的 `0.8.4` 推断 PR #300 的代码状态。后续要发布必须找到并验证真正的部署 runner/凭据及其权限，再沿 `main` 发布流程操作；禁止把 release 包手工 SCP 到服务器。

### PR #318 部署与运行态验收（2026-12-06）

- PR #318（合并提交 `fb849f72797a99966fe745ac52b14a308206c26a`，base=`main`）的 0013 补丁同时涉及 WeKnora 后端和前端。先通过 `scripts/backup_cnz_weknora_testkb.py --target yunan-101` 创建 CNZ-only 回滚快照：`/var/backups/cnz-weknora/20261205T203504Z-ca9fefccc15b3b07fbefbf54c164a365b606b36a.Vx4LyQ`。备份器校验了 9 个归档文件的 SHA-256 清单、权限和完整标记；后端升级器随后再次校验快照与活动 release 的对应关系。
- 使用匹配 GitHub `origin/main` 的干净 `main` worktree，依次运行 `scripts/upgrade_cnz_weknora_backend.py` 和 `scripts/upgrade_cnz_weknora_frontend.py`。后端发布器确认 schema 未变且 OIDC 仍关闭；前端发布器确认 app 与 CNZ 数据卷未被重建，并保留旧前端镜像与 release 用于回滚。
- 独立回读：活动 release 指向 `fb849f72797a99966fe745ac52b14a308206c26a`；app image 为 `sha256:1068440b021dce5a97cdb70918627fe1047cc1ac896cee594840ff22e10c2975`，frontend image 为 `sha256:562b7a8fc7b7c744f4083a179053b6fb77ffcf12c5482925d381466a24a36eac`。CNZ 6/6 容器运行，5 个配置 healthcheck 的容器均 healthy；schema=`138|f`；API `/health` 为 `{"status":"ok"}`，前端 HTTP 200；CNZ 命名卷为 5 个，部署锁已释放，`/opt` 可用 24,879,584 KiB。
- 原 `yunan-persist` 的 5/5 容器仍 healthy。部署和验收只使用既有合成资料；没有导入真实客户数据。
- 这只证明后端和前端 release 已部署并通过基础运行态检查，不代表完整功能验收。尚未在登录态界面实测新 API Key 的“一次显示”交互，尚未用限定合成 knowledge ID 的 API key 重跑 22 条在线检索/引用评测，也未执行隔离冷恢复；双 Web OIDC 仍关闭，等待可信 IdP 与账号映射验收。

### 登录态 API 集成页检查（2026-12-06）

- 在已登录的 testkb 管理员浏览器中，确认「全部设置 → API 集成」可见，页面地址为 `https://zqkb.yunanht.com/platform/settings?section=integration-api`；API 地址显示为 `https://zqkb.yunanht.com/api/v1`。
- 页面列出 1 个 API Key：名称「中汽零部件」，授权为「检索知识库 / 写入知识库内容」，范围为「中汽零部件合成验收」，创建时间显示为 `2026/12/5 12:13:28`。Key 值在列表中不可见（显示为 `-`）。
- 本次仅检查页面，没有创建、复制、显示、编辑或删除 API Key。页面可见性已确认；这不证明该 Key 明文仍可取回、凭据有效或已配置到评测执行器，也不证明一次性创建后展示交互已通过。
- 当前本地执行器的 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID` 均未设置，故本轮未发起线上检索。现有记录同时含知识库写入权限，不能作为“仅检索”评测 Key 的权限验收证据；线上评测仍须使用限定合成资料、仅 `retrieve` 权限的 Key。

## 2026-12-06 续记：引用修复与最新运行态

- 本地提交 `d731ece` 修复 WeKnora 复合检索块的引用映射；P0 全量回归 **1,296 passed、42 skipped、0 failed、5 warnings**。该结果不表示此提交已推送、合并或部署。
- 同一工作树的仓库根目录部署/备份/恢复合同回归 **441 passed、0 failed**（10.93 秒）。
- 同一四条合成复合块样例做 `origin/main` / head 差异核对：基线 **3/4**、head **4/4**；修复 `q14` 方法引用错配，其余三条保持匹配。此为固定合成块模拟，不替代线上 22 题复测。
- 只读请求 `https://zhongqi.yunanht.com/p0/health` 返回 HTTP 200、`status=ok`、`version=0.8.4`、`auth=enabled`、`weknora=configured`、`store=json`、`tasks=off`；响应不含提交 SHA，不能证明当前本地 F8 提交已部署。
- 只读核验 WeKnora 活动 release：`DEPLOYED_FROM_CODE=fb849f72797a99966fe745ac52b14a308206c26a`，app Compose `working_dir` 与 `/app/config/config.yaml` mount 均匹配 active release，image 为 `sha256:1068440b021dce5a97cdb70918627fe1047cc1ac896cee594840ff22e10c2975`；当前运行的是 PR #318 基线，尚未包含本地 F8 提交。
- 只读回读 `yunan-101`（`101.201.74.10`）：CNZ **6/6 running**，5 个配置 healthcheck 的服务 healthy；`yunan-persist` **5/5 healthy**。Docker 根分区和 `/var/backups` 可用 **24,623,760 KiB**（约 23.5 GiB），使用率 94%。本轮未对服务器、数据库、服务或资料执行写入，也未运行冷恢复。
- 使用 Docker 定向 inspect 重新核对隔离：CNZ 6 容器/5 卷/1 网络，`yunan-persist` 5 容器/3 卷/1 网络；共享卷 **0**、共享网络 **0**。
- 对快照 `/var/backups/cnz-weknora/20261204T172332Z-a1e14792e897349ba6f14d25ac0f3cd48faec200.DffYG5` 重新只读验签：SHA-256 **9/9** 通过、目录权限 `0700`、校验清单权限 `0600`，无 `INCOMPLETE` 标记。该检查验证备份完整性，不代表恢复已通过。
- 按恢复脚本 F5 用同一归档头与当前磁盘只读计算：恢复需 **7,990,900,536 字节**，Docker 根分区可用 **24,621,008 KiB**，余量 **17,221,011,656 字节**；空间门槛通过。本轮仍未创建恢复资源或导入快照。
- 最新 F8 代码尚未重跑线上 22 题评测，未部署；此前 22/22 报告对应不同工作树状态，不能替代当前提交验收。自动审批拒绝读取浏览器完整 API key 用于远端评测；只读数据库权限元数据核验也在缺少已确认数据库账号时被拒，均未继续尝试。
- 下一门禁：由管理员提供 ID 13 的脱敏权限/知识库范围证据（仅 `retrieve`、仅合成知识），随后重跑 22 题；推送网络恢复后更新 PR #324 并等待 CI。在线检索、双 Web OIDC、隔离冷恢复与部署验收仍未完成。
