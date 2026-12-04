# CNZ WeKnora 合成验收素材

本目录只含**虚构演示数据**，不代表客户资料、真实标准、报价规则或资质结论。不得用于生产报价、客户答复或业务验收。

## 文件

- `Q-DEMO-001-2026.md`：可上传到隔离 CNZ 测试知识库的 Markdown 源文件，含 6 个虚构条款及 6 个方法段。上传后必须保持知识标题为原文件名 `Q-DEMO-001-2026.md`，在线评测会逐项核对此标题与远端归属元数据。
- `../../../p0/eval/weknora_qa.demo.json`：同一组数据的 22 条问答集，14 条预期命中、8 条预期拒答。

14 条命中用例逐条约束标准号、条款、项目名称、引用类型（技术要求或试验方法）和来源页码。评测只有在同一条引用同时匹配所有已声明字段时才计为正确；缺少字段或引用错到同条款的另一种内容也会失败。未声明扩展字段的旧评测集仍按标准号和条款兼容评估。

## 后续测试步骤

### 当前 testkb 状态（2026-12-02 只读核验）

此前“tenants=0、尚未创建知识库”的描述是 2026-11-27 初始化前的历史状态，已不适用于当前环境。当前只读核验得到：租户 1、知识库 1、知识条目 1、资源 1、chunks 7、消息 0；知识解析状态为 `completed`、启用状态为 `enabled`，资源状态为 `persistent/active`。

未读取知识标题、文件名、路径或正文。仅比较本地合成文件与数据库中的文件大小和 MD5：二者均为 1888 字节、MD5 `9e7981515052011c1e84cfb77d4c386e`，因此该条目与仓库中的虚构验收素材逐字节匹配。当前 testkb 的 KB ID 为 `6f48e22f-50ad-47ee-8100-d8bc4d508b42`，合成 knowledge ID 为 `c88798fa-2e30-4360-862c-1190603c1319`；运行前仍应只读回读一次，以免测试 KB 被重建后 ID 变化。

2026-12-03 再次只读核验：当前 KB/knowledge ID 未变；数据库知识行仍为 1888 字节且 `file_hash` 与本地夹具一致。CNZ 文件卷中唯一一个 1888 字节候选文件的 MD5 也与夹具相同（匹配数 1）；命令没有输出文件名、路径或正文。因此当前唯一知识资源可确认是此合成夹具。WeKnora 严格评测和隔离恢复尚未运行：当前 Codex 执行环境没有配置所需的私密评测变量/API key。

同日再次审查快照 `/var/backups/cnz-weknora/20261202T163547Z-6ab3b4d950324e5f2ac318b3363dd2947480ff44.CbuBj8`：目录权限 `0700`、文件权限 `0600`，`SHA256SUMS` 中所有条目通过；数据库计数为 tenants=1、knowledge_bases=1、knowledges=1、resources=1、chunks=7、messages=0。`files.tar.gz` 有 4 个归档成员，其中唯一 1888 字节文件的 MD5 匹配本地合成夹具。核验未输出归档成员名或内容。快照可用于隔离恢复演练；恢复器仍须完成整库逐表计数、各卷内容及 `yunan-persist` 不变性验收。

当前 WeKnora 地址为 `https://zqkb.yunanht.com`。该 testkb 主机只部署 CNZ WeKnora，没有 P0 服务或 8090 监听端口；P0 业务工作台在单独的 `https://zhongqi.yunanht.com/p0/` 域名上。本轮仅核对其 health/login/provider HTTP 状态，未登录或访问业务数据。P0 与 CNZ WeKnora 的 OIDC 均未启用，双 Web 跳转与真实 SSO 验收仍未完成。

### WeKnora 真实检索验收

不要重复上传同一份素材。使用现有合成 KB，以受控运行环境中的 WeKnora API key 跑 22 条严格评测；必须锁定实际模式为 `weknora`，不可回退关键词模式：

仅在私密运行环境设置 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_KB_ID`、`P0_WEKNORA_API_KEY` 和 `P0_WEKNORA_EVAL_KNOWLEDGE_ID`。最后一项必须指向已确认的合成资料；不要把 key 放入聊天、仓库、命令参数或报告。本轮执行器 shell 未暴露这些变量，因此暂时不能从该 shell 发起 API 评测。

```sh
python p0/scripts/run_weknora_eval.py \
  --dataset p0/eval/weknora_qa.demo.json \
  --mode weknora \
  --knowledge-id "$P0_WEKNORA_EVAL_KNOWLEDGE_ID" \
  --strict \
  --report /private/tmp/cnz-weknora-live-eval.json \
  --markdown /private/tmp/cnz-weknora-live-eval.md
```

该评测 JSON 明确标记 `synthetic_only: true`，只包含一个稳定 P0 `standard_id`。`--knowledge-id` 将该合成标准映射到一个远端合成资源，供私密 CLI 传入受信评测作用域；此作用域只绕过 P0 发布快照检查，仍按该单个 knowledge ID 发请求，且不会被业务 HTTP API 接受。脚本在首个请求前校验标记、单条标准、知识范围非空与 API 的 20 条过滤上限。此参数不能与 `--from-store` 一起使用；生产 P0 路径始终需要完整、唯一的本地发布绑定快照。

确认报告实际模式为 `weknora`，并记录命中、拒答、引用准确度与延迟。逐条复核 14 个命中用例的标准号、条款、项目名称、引用类型和页码；8 个库外用例必须拒答且无引用。解析失败、空检索、错误引用和服务异常都单独记录，不允许静默回退关键词后计为通过。

22 条检索验收通过后，再由管理员在知识库 UI 执行合成知识删除，并只读回读确认 `knowledge_id` 已删除、对应资源已按策略清除；在这一步之前不要删除现有素材。UI 登录态与双 Web SSO 仍需单独验收，不从 API 检索成功推断。

### 本地关键词基线（2026-12-03 复核）

此项只评估 P0 的离线关键词基线，不是 WeKnora 检索结果。2026-12-03 使用 `--mode keyword --strict` 复跑 22 条数据，结果仍为 **9/14 库内命中、8/8 库外拒答、64.3% 引用准确率**，严格模式退出码为 1；5 条未命中均为改写问法 `q08`–`q12`。当前输入与实现 SHA-256：dataset `0683e1848e90d234687636c7aea51173d25c41501598bbab9d909e85395c54a0`、`standard_qa.py` `e57eaef47da04282584b360b6412920b9e9a9c2484ab95bc3e940b57856b758e`、评测脚本 `0c3a6541bf79ecc91ca2de4cfb578f7f2d2d2e4080ce476234580a309d8301db`。这次报告来自明确的 keyword 模式；没有发起 WeKnora API 请求。

较早一份无输入/代码哈希的关键词报告显示 14/14 命中，无法与当前版本比较，因此不作为验收结果。当前离线差异不替代真实 WeKnora API 评测。
