# CNZ WeKnora 当前运行态核验（2026-12-07）

## 核验范围

本记录针对中汽专属 WeKnora 运行栈，使用 `yunan-101` SSH alias 做只读检查，并从该主机请求 `https://zqkb.yunanht.com/`。没有读取数据库内容、环境变量或持久化文件；没有上传资料、重启服务或修改配置。

## 在线状态

- `https://zqkb.yunanht.com/` 返回 **HTTP 200**，TLS 校验结果为 **0**。
- CNZ Compose 项目名为 `cnz-weknora`，共 **6/6 容器运行**：app、Ollama、Redis、PostgreSQL、docreader 均报告 healthy，frontend 正常运行但未配置 Docker healthcheck。
- `yunan-persist` 共 **5/5 容器运行且 5/5 报告 healthy**：frontend、app、docreader、PostgreSQL、Redis。
- `active-release` 当前解析到 `/opt/cnz-weknora/releases/fb849f72797a99966fe745ac52b14a308206c26a/source/WeKnora-0.9.1`；该 release 的 `DEPLOYED_FROM_CODE` 标记为 `fb849f72797a99966fe745ac52b14a308206c26a`，没有 `DEPLOYED_FROM_MAIN` 标记。frontend 与 app 容器的 Compose metadata 均指向该 release 目录，项目标签为 `cnz-weknora`。
- Compose 文件名仍包含历史名称 `docker-compose.testkb.override.yml`；该文件名不代表当前对外目标应称为 testkb，面向项目的环境名是 **zqkb / CNZ WeKnora**。

## 隔离边界

对 CNZ 与 `yunan-persist` 的 app、PostgreSQL、Redis、docreader 容器执行了只读 `docker inspect`：

- Compose 网络分别为 `cnz-weknora_WeKnora-network` 与 `yunan-persist_default`，Network ID 不同。
- CNZ 数据库、Redis、docreader 临时数据分别使用 `cnz-weknora_postgres-data`、`cnz-weknora_redis-data`、`cnz-weknora_docreader-tmp`；`yunan-persist` 使用另一组存储名称。
- CNZ app 的资料卷为 `cnz-weknora_data-files`；未发现其与 `yunan-persist` app 的 `/data/files` 挂载相同。
- 本轮未对 `yunan-persist` 执行写操作。以上证据支持当前运行态网络和持久化卷分离；不等同于隔离冷恢复验收。

## 代码与验证状态

- 本地 `origin/main` 为 `a72ad65`（包含 PR #326）。运行容器的 Compose release 路径仍指向 `fb849f7`（PR #318 合并提交）。因此部署版本指针落后于当前主干；在逐项比对 release 中的源码、补丁、镜像和数据迁移后再安排升级，不能仅凭容器 healthy 判断已部署最新代码。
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
5. 对外 GitHub PR 状态核验；本轮 `gh auth status` 显示凭证无效，GitHub 连接器尚未安装。

本轮没有部署、创建 API key、创建或删除知识条目，也没有修改生产数据。项目整体验收仍未完成。
