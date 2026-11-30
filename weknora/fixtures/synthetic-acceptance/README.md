# CNZ WeKnora 合成验收素材

本目录只含**虚构演示数据**，不代表客户资料、真实标准、报价规则或资质结论。不得用于生产报价、客户答复或业务验收。

## 文件

- `Q-DEMO-001-2026.md`：可上传到隔离 CNZ 测试知识库的 Markdown 源文件，含 6 个虚构条款及 6 个方法段。
- `../../../p0/eval/weknora_qa.demo.json`：同一组数据的 22 条问答集，14 条预期命中、8 条预期拒答。

## 当前运行基线（2026-11-30）

CNZ 独立实例已部署 `cnz-knowledge-admin` profile，active release 为 `47522aed4df6d88d99af3d4142e44010ebb7bd7f`。testkb 中恰好有一个“中汽零部件”工作区和一条系统管理员 Owner 成员关系；知识库、知识、资源、分块和消息均为 0。注册与 OIDC 继续关闭，`yunan-persist` 与此实例隔离。`zqkb.yunanht.com` 的 HTTPS 页面返回 WeKnora。

后端升级器会在预检、持部署锁后和构建后替换 app 前只读检查工作区状态；要求恰好一个有效工作区和其中有效系统管理员 Owner/Admin。未就绪返回 `BACKEND_WORKSPACE_NOT_READY`，查询失败或超过 5 秒超时返回 `BACKEND_WORKSPACE_CHECK_FAILED`，两者退出码均为 35。门禁不会代建工作区、补权限或修改账号。

## 后续测试步骤

使用中汽系统管理员登录 `https://zqkb.yunanht.com/`，在 CNZ WeKnora 创建临时测试知识库（例如 `CNZ Demo QA 2026-11`），只上传本目录的 Markdown 文件；不要把它上传到 `yunan-persist` 或生产知识库。等待解析/索引完成，再使用受控运行环境中的 WeKnora URL、服务密钥和测试知识库 ID 运行：

```sh
python p0/scripts/run_weknora_eval.py \
  --dataset p0/eval/weknora_qa.demo.json \
  --mode weknora \
  --strict \
  --report /private/tmp/cnz-weknora-live-eval.json \
  --markdown /private/tmp/cnz-weknora-live-eval.md
```

运行环境通过已批准的私密配置提供 `P0_WEKNORA_BASE_URL`、`P0_WEKNORA_API_KEY`、`P0_WEKNORA_KB_ID`；这些值不能写入仓库或评测报告。确认评测输出中的实际模式是 `weknora`，并记录命中、拒答、引用准确度与延迟。逐条复核 14 个命中用例的标准号和条款号、8 个库外用例均无引用；对解析失败、空检索、错误引用和服务异常分别记录，不允许静默回退成关键词模式后把评测算作 WeKnora 通过。

验收完成后删除临时测试知识库及其中的合成资料，并只读回读确认相关知识库、知识、资源、分块和消息计数归零。现有关键词评测结果不能替代 WeKnora 实际检索验收。运行时核验不得读取、保存或输出管理员密码、Cookie、Bearer token、服务密钥等凭据。
