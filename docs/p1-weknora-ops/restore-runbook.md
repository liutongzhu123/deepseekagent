# 中汽 WeKnora 隔离恢复演练操作手册

> 当前状态（2026-12-03）：备份器、恢复执行器和 Compose 合同已合并到 `main`；计数输出修复由 PR #282 合入（`f0bb7be318efcbe3437f061274c9428c002ce735`）。执行器从干净的本地 `main` checkout 经 SSH 运行，不需部署工具代码到 testkb。已生成并独立验证快照 `/var/backups/cnz-weknora/20261202T163547Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.CbuBj8`：SHA-256 清单全通过、目录 0700、文件 0600、86 张 public 表计数行格式有效、无 `INCOMPLETE`。备份后 CNZ API/前端均返回 HTTP 200，`yunan-persist` 5/5 healthy。冷恢复尚未执行：等待合成 KB ID、knowledge ID、查询和私密环境中的 `P0_WEKNORA_API_KEY`，并确认该全量快照不含真实客户资料；当前不代表恢复验收通过。

## 目的与影响范围

从当前中汽 CNZ 栈（入口 `https://zqkb.yunanht.com`，SSH alias `yunan-101`）的一份经验证且已确认只含系统数据与合成资料的 CNZ-only 备份创建短期隔离副本，验证数据库、文件/Redis/Ollama 卷、应用健康和指定合成知识检索，然后删除本次副本。快照包含整个 CNZ 数据库和文件卷；若无法确认快照不含真实客户资料，则不得恢复该快照。原 `cnz-weknora` 与 `yunan-persist` 服务不得停止或挂载；禁止使用真实客户资料。

> 目标环境校验：历史脚本名 `backup_cnz_weknora_testkb.py` / `restore_cnz_weknora_testkb.py` 保留了旧命名；它们不是选择目标环境的依据。每次运行前都要重新确认 `yunan-101` 指向预期主机、CNZ Compose project 和容器名匹配本手册，并确认 `yunan-persist` 不在停机/恢复范围。不要把该任务切换到 `testkb` 名称所暗示的其他环境。

备份命令会短暂停止 CNZ app、docreader 和 Redis 来冻结写入；PostgreSQL 保持运行。操作窗口内 CNZ 问答与资料写入可能暂不可用。`yunan-persist` 不在停机范围。恢复副本不发布 host port、使用无外部路由的 internal bridge 和独立命名的卷。该 Compose 边界不代表宿主机网络隔离：宿主机桥接地址或其非 loopback 监听端口的可达性尚未动态验证。

## 执行前检查

1. 确认执行器来自干净的本地 `main` checkout，且所用提交已合并到 `main`。通过 SSH 调用目标机上已部署的受控环境；不得手工 `scp` 覆盖目标机代码。
2. 选择只用于中汽测试 KB 的合成数据：记录现存 KB ID、已上传合成知识的 `knowledge_id` 和一个可命中的查询。目标知识内容不得是真实客户数据。
3. 在本地私密环境配置 `P0_WEKNORA_API_KEY`。该 key 只用于检索指定知识库；不要放进聊天、命令参数、shell 历史或日志。脚本会拒绝缺少 key 的执行。
4. 执行器会读取 Docker daemon 的实际 `DockerRootDir`，并检查该文件系统至少可用“归档展开大小 + DB 大小 + dump 大小 + 4 GiB”；备份源和受限临时目录所在文件系统还需各留出 64 MiB。任一路径或空间读数无法核实时停止，不清理其他项目数据。
5. 使用 Python 3.12、干净的 `main` checkout 和已授权的 SSH alias `yunan-101`。脚本会重新验证 main、目标 allowlist、共享部署锁和来源版本。

### 恢复评测 key 的传输与清理

执行器通过 SSH 标准输入传送脚本，不把 key 放入 SSH 命令参数；远端关闭 shell trace，并在 `umask 077` 下于 `/var/tmp/cnz-restore.*` 建立受限临时目录。脚本在该目录写入权限为 `0600` 的临时 key 文件，只读挂载给一次性检索容器；正常退出时清理 trap 删除本次带标签的容器/卷/网络，并删除整个临时目录。key 不写入快照、Compose 配置或仓库。

`SIGKILL`、断电等无法捕获的中断可能跳过清理并留下该临时目录及 key 文件。此时不要读取或复制文件内容，也不要运行通配符清理；先按本次唯一恢复标签和精确 `cnz-restore.*` 目录只读盘点，确认没有相关进程/容器正在使用后，只处理确认属于本次执行的残留。若归属不确定，保留现场并先复核。

## 生成新备份

当前可用快照见本文顶部状态。以后重复演练前仍须生成新快照；旧快照若缺数据库逐表计数、运行环境/源码指纹、数据库大小或任一服务镜像 ID，恢复脚本会拒绝继续。

```bash
uv run --python 3.12 python scripts/backup_cnz_weknora_testkb.py --target yunan-101
```

只使用命令成功输出的 `/var/backups/cnz-weknora/<snapshot>` 路径。备份器会检查归档和 SHA-256，并恢复被它暂停的 CNZ 服务；任何备份或重启失败都应停止后续步骤。

## 执行隔离恢复

将以下占位符替换为刚生成的快照路径及该合成测试 KB 的 ID。API key 从已配置的本地环境变量读取，不要在命令行加入 key。

```bash
uv run --python 3.12 python scripts/restore_cnz_weknora_testkb.py \
  --target yunan-101 \
  --backup-path /var/backups/cnz-weknora/<snapshot> \
  --kb-id <synthetic-kb-id> \
  --knowledge-id <synthetic-knowledge-id> \
  --query '输入可命中合成资料的问题'
```

成功必须同时满足以下输出门槛：

- `DATABASE_TABLE_COUNTS_OK=<N>`：备份与恢复后的 public 表名、行数完全一致；
- 启动服务前每个归档均输出 `CNZ_RESTORE_VOLUME_OK volume=<name> entries=<N>`，最终摘要列出 `volume_archives=3`（无 Ollama 卷）或 `=4`（有 Ollama 卷）及每卷条目数；比较覆盖路径、类型、大小和文件 SHA-256；
- `CNZ_RESTORE_RETRIEVAL_OK=1`：回答中包含指定合成 knowledge ID，且内容非空；
- `CNZ_RESTORE_VERIFIED` 和最终 `CNZ_RESTORE_CLEANED_OK`；
- 最终摘要包含 `services=6`、表数量、卷归档数量和 `yunan_persist=unchanged`。

只有最终清理标记返回后，才可记录本次隔离恢复成功。单独的 HTTP 200、容器健康或中间 `VERIFIED` 标记都不代表完整验收。

## 失败和中断

- 返回非零时记录失败阶段和原始脱敏输出，不得手工运行 `docker compose down -v`、`docker system prune` 或清理其他 Compose 项目。
- `CNZ_VOLUME_CONTENTS_MISMATCH` 或 `CNZ_VOLUME_CONTENTS_INVALID` 表示快照归档和还原卷不同/不可安全读取；服务不会启动，恢复只清理本次带标签资源。
- `F8_CLEANUP_INCOMPLETE` 表示清理/枚举/清理后读回失败；按本次 `cnz.restore.project` 标签只读盘点，保留现场并先复核，不要扩大清理范围。
- `F9_PERSISTENCE_DRIFT` 或 `F9_SOURCE_STACK_DRIFT` 表示原栈指纹发生变化或无法核实；停止所有后续写操作并复核目标环境。
- `F17_POSTGRES_SQL_NOT_READY` 表示 PostgreSQL 未在限定时间内通过 TCP 接受认证 SQL；恢复尚未开始数据库导入，脚本只清理本次隔离资源。
- `SIGKILL`、主机掉电等不可捕获中断不会运行 shell trap。此时不能声称已清理；先只读盘点本次唯一 restore 标签和受限临时目录，再恢复执行前必须确认残留归属。
- 不要因旧快照不兼容而修改校验门禁。重新生成新备份后再试。

## 验收边界

当前自动化覆盖和未覆盖范围见[恢复合同与测试矩阵](restore-compose-contract.md)。本地脚本片段测试不能替代 testkb 端到端演练。当前仍未验证文件/Redis/Ollama 数据数量一致、交互式登录、客户 IdP 双端 SSO、业务工作台跳转/退出或全栈异常掉电后的恢复；这些必须单独记录，不得从本演练推断已通过。
