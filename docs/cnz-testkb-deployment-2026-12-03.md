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
