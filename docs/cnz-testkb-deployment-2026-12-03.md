# 中汽 WeKnora testkb 部署记录

日期：2026-12-03

范围：仅 testkb 中汽 WeKnora 应用更新；保留数据库、数据卷及 `yunan-persist`。

## 已完成

- PR #289 已合并到 `main`：`70621ed4d322427579cb3c24b9d7914f81a9bbe7`。
- 使用已核验快照 `/var/backups/cnz-weknora/20261202T163547Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.CbuBj8` 作回滚点；未重做备份。
- 官方 WeKnora v0.9.1 归档 SHA-256 与锁定值一致；上游清单 6,441 个文件及 10 个 CNZ 补丁校验、应用通过。
- 部署器完成 app-only 升级及其门禁：不执行数据库迁移；保持 OIDC 关闭；工作区状态为 ready。
- 独立线上回读：活动版本及 `DEPLOYED_FROM_CODE` 均为上述提交；6 个 CNZ 容器运行中，其中 5 个带健康检查的容器均 healthy；CNZ 卷 5 个；`yunan-persist` 5/5 healthy；数据库版本 `138|false`；UI 和 API health 均 HTTP 200；运行 profile 为 `cnz-knowledge-admin`。
- 本地回归：后端升级、OIDC 合同、恢复执行器和恢复 Compose 合同共 **233 项通过**。

## 尚未验收

- 本次 Codex 执行环境中 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_EVAL_KNOWLEDGE_ID` 均未配置或不可见。因此未运行 22 条 WeKnora 严格检索评测，也未执行隔离恢复演练。
- 不把历史关键词基线或部署健康检查当作真实检索结果。在线评测应限定到唯一合成 knowledge ID；通过后按验收流程复核引用与拒答，再执行隔离恢复，并确认 `yunan-persist` 指纹不变。
- 真实 OIDC 登录、双 Web 单点跳转仍需单独验收；当前 OIDC 明确关闭。

## 回滚与范围

回滚点仍是上列校验通过的快照。部署只替换 CNZ app；线上门禁确认数据库 schema、相邻 WeKnora 容器、CNZ 卷和 `yunan-persist` 未被本次升级改变。没有使用真实客户资料。严格检索、隔离恢复和双 Web SSO 未完成前，不标记项目整体交付完成。

## 2026-12-05 升级续记

当前运行态、快照和检索评测证据及未通过门禁见 [2026-12-05 运行态核验记录](cnz-testkb-live-verification-2026-12-05.md)。

- PR #295 合并后，后端只升级 CNZ app 到 `main` `7aa9fa20d9ea40298da099b448e616780a181088`；数据库仍为 `138|f`、OIDC 保持关闭、工作区引导状态为 ready。新 app 镜像 ID：`sha256:4ae3092952180a41b076ec4fe86e49363aec88d53f696e544f3c119508ed1068`。
- 使用 CNZ-only 快照 `/var/backups/cnz-weknora/20261204T172332Z-a1e14792e897349ba6f14d25ac0f3cd48faec200.DffYG5`。复核 10 个文件、86 行逐表计数清单、无 `INCOMPLETE`、目录/文件权限分别为 `0700/0600`，全量 SHA-256 清单校验通过。
- 纯前端升级起初被现有门禁拒绝：活动 release 与目标 `main` SHA 相同。PR #298（90 additions / 19 deletions）补上安全复用当前 release 的路径；同 SHA 不重传/覆盖源码，新 SHA 仍使用全新暂存目录；模式与 SHA 不一致时在替换前失败关闭。本地定向测试 12/12 通过，CI 三项全部通过，合并提交为 `ca9fefccc15b3b07fbefbf54c164a365b606b36a`。
- 前端随后按该 `main` SHA 更新，活动 release 已回读为 `ca9fefccc15b3b07fbefbf54c164a365b606b36a`；旧前端镜像保留用于回滚，新镜像 ID：`sha256:dffcfe41593c6cfc3a241fd3954366b2814a44006a2028ffa83002742263d25a`。
- 升级后回读：app running/healthy；schema `138|f`；API health 与 UI 均 HTTP 200；`yunan-persist` 5/5 healthy；根文件系统可用约 30 GiB（93% 已用）。中文前端静态资源包含“API 集成”菜单文本，但 Chrome 当前在登录页，尚未完成登录后可见性验收。
- 剩余验收：管理员登录后的 API 集成页面与权限可见性、合成知识实时检索/引用评测、隔离冷恢复、真实 IdP 与双 Web SSO。当前健康状态不替代上述端到端验收。
