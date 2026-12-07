# CNZ WeKnora 当前运行态核验（2026-12-07）

## 核验范围

本记录针对中汽专属 WeKnora 运行栈，使用 `yunan-101` SSH alias 做只读检查，并从该主机请求 `https://zqkb.yunanht.com/`。没有读取密钥、环境变量或业务正文；本次重新核验没有修改服务器。前端-only 升级及其快照已在 2026-12-07 执行，部署细节见下文。

## 在线状态

- `https://zqkb.yunanht.com/` 返回 **HTTP 200**，TLS 校验结果为 **0**。
- CNZ Compose 项目名为 `cnz-weknora`，共 **6/6 容器运行**：app、Ollama、Redis、PostgreSQL、docreader 均报告 healthy，frontend 正常运行但未配置 Docker healthcheck。
- `yunan-persist` 共 **5/5 容器运行且 5/5 报告 healthy**：frontend、app、docreader、PostgreSQL、Redis。
- `active-release` 当前解析到 `/opt/cnz-weknora/releases/a72ad65f3443de0d6ee01793d10f47692fbc2fbe/source/WeKnora-0.9.1`。release 根目录的 `DEPLOYED_FROM_MAIN` 内容为 `a72ad65f3443de0d6ee01793d10f47692fbc2fbe`。frontend Compose metadata 指向该 release；app 容器仍指向 `/opt/cnz-weknora/releases/fb849f72797a99966fe745ac52b14a308206c26a/source/WeKnora-0.9.1`，即 PR #318 版本。这是已执行的前端-only 升级，不能据 active-release 指针推断 app 后端也已升级。
- frontend 容器镜像 digest 为 `sha256:373f6332812312cf6dd7d970050ee051311caf0de3c64e3879fd2526999d9051`；app 镜像 digest 为 `sha256:1068440b021dce5a97cdb70918627fe1047cc1ac896cee594840ff22e10c2975`，与前端-only 升级前相同。保留的回滚镜像 `cnz-weknora-ui:rollback-fb849f72797a99966fe745ac52b14a308206c26a-to-a72ad65f3443de0d6ee01793d10f47692fbc2fbe` 解析为 `sha256:562b7a8fc7b7c744f4083a179053b6fb77ffcf12c5482925d381466a24a36eac`。
- Compose 文件名仍包含历史名称 `docker-compose.testkb.override.yml`；该文件名不代表当前对外目标应称为 testkb，面向项目的环境名是 **zqkb / CNZ WeKnora**。

## 隔离边界

对 CNZ 与 `yunan-persist` 的 app、PostgreSQL、Redis、docreader 容器执行了只读 `docker inspect`：

- Compose 网络分别为 `cnz-weknora_WeKnora-network` 与 `yunan-persist_default`，Network ID 不同。
- CNZ 数据库、Redis、docreader 临时数据分别使用 `cnz-weknora_postgres-data`、`cnz-weknora_redis-data`、`cnz-weknora_docreader-tmp`；`yunan-persist` 使用另一组存储名称。
- CNZ app 的资料卷为 `cnz-weknora_data-files`；未发现其与 `yunan-persist` app 的 `/data/files` 挂载相同。
- 本轮未对 `yunan-persist` 执行写操作。以上证据支持当前运行态网络和持久化卷分离；不等同于隔离冷恢复验收。

## 代码与验证状态

- `origin/main` 为 `a72ad65`（包含 PR #326），前端已部署到该主干版本；app 后端仍运行 `fb849f7`（PR #318 合并提交）。本次只升级前端，没有升级后端，也没有执行数据库迁移。服务器 `/opt` 可用空间为 **14,025,984 KiB**。
- 前端升级前创建的变更前快照为 `/var/backups/cnz-weknora/20261207T085627Z-fb849f72797a99966fe745ac52b14a308206c26a.4M5O6O`，目录权限 `0700`，SHA-256 清单 **9/9 项通过**。升级后 `/opt` 仍有 **14,028,072 KiB** 可用（当前只读复核为 14,025,984 KiB）。快照完整性通过不等于整栈冷恢复通过。
- 升级后 HTTPS 页面为 **HTTP 200、TLS 校验 0**，内部 app `/health` 为 **HTTP 200**。CNZ 容器 **6/6 running**，其中 **5/5 配置 healthcheck 的服务 healthy**；`yunan-persist` **5/5 healthy**。`yunan-persist` 未被升级脚本改动。
- 当前本地检索改进分支 `codex/cnz-weknora-paraphrase-retrieval-20261206` 相对 `origin/main` 有 **297 条增删行**，与线上 #318 release 不同；本轮没有部署该分支。
- 该分支 `p0/tests/test_weknora.py`：**59 passed**。
- 完整 P0 首轮：**1,290 passed、42 skipped、7 failed**。其中 6 条在获准的隔离复跑中通过；`test_registration_review_holds_config_file_lock_through_decision` 单独复跑仍失败，原因是新子进程未在 5 秒内设置启动事件。该失败不在检索分支改动文件中，仍需单独处理或确认运行环境原因。
- 22 条合成问答的本地 keyword 对照为：库内命中 **9/14**、库外拒答 **8/8**、引用准确率 **64.3%**、平均延迟 **0.8 ms / P95 6.1 ms**。`--strict` 因库内漏答返回退出码 1。这是本地关键词基线，不能证明线上 WeKnora 检索表现。
- 当前执行器未配置 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID`；线上 22 题检索/引用评测未运行。

## 尚未验收

1. 当前主干与 `fb849f7` release 的源码/前端/配置差异审计及受控升级。
2. 指定合成知识条目的 WeKnora 在线检索、引用精确性和延迟评测。
3. 在隔离副本执行的完整冷恢复与恢复后 API/UI/数据核验。
4. 配置可信 IdP 后的双 Web 单点登录、账号映射、停用和退出验收。
5. 对外 GitHub PR 状态核验；本次复查 `gh auth status` 仍显示账号 token 无效，尚不能用 CLI 创建/核对 PR。

本次只读复核没有改服务器状态、创建/删除 API key 或知识条目，也没有触碰 `yunan-persist`。此前完成的前端-only 部署保留回滚镜像和变更前快照；项目整体验收仍未完成。
