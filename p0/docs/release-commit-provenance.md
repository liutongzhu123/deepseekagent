# P0 发布源码指纹

发布包内的 `app/build-info.json` 保存打包时的 Git commit 和应用版本；`GET /health` 公开 SHA-1/SHA-256 格式的 commit（40 或 64 个小写十六进制字符）。源码运行或旧发布包没有该文件时，接口仍健康并返回空 commit。发布后检查可传 `--expect-commit`，要求运行值与预期完全一致。

Git checkout 构建要求工作树干净（含暂存、未暂存和未跟踪文件），且包文件只从 Git 已跟踪清单选取；无法确认工作树状态时拒绝构建。非 Git source archive 仍可生成包，但提交指纹为空，不能做精确提交验收。

## 失败场景

- **F1：源码 checkout 或旧包没有 build-info。** 健康检查必须保持 HTTP 200，commit 为空；不得猜测运行服务器的 Git 状态。
- **F2：build-info 缺字段、格式错误、JSON 损坏或不可读。** commit 为空、健康接口仍可用；不把任意内容回显为版本指纹。
- **F3：有效 SHA 已打包，但部署后内容缺失或不同。** 指定 `--expect-commit` 的发布后检查必须失败；不指定时维持既有版本/auth/metrics 检查兼容性。
- **F4：release manifest 未覆盖生成的 build-info 文件。** `verify` 必须检查其大小与 SHA-256，篡改后拒绝该包。
- **F5：从已解包的旧版本目录再次构建。** 跳过旧 `build-info.json` 并只写入当前构建指纹，归档内不得出现重复路径。
- **F6：Git 工作树存在已修改、暂存或未跟踪文件。** 拒绝构建，避免用 HEAD SHA 冒充脏源码的提交身份。
- **F7：Git 忽略的本机文件存在于发布目录。** Git checkout 发布包只读取已跟踪文件，不能把忽略文件打进包并仍回报干净提交 SHA。
- **F8：Git 状态命令失败或超时。** 按“无法证明干净”拒绝构建，不能把未知状态当作干净状态。
- **F9：发布清单包含符号链接。** 拒绝构建，避免归档跟随链接后装入与 Git 提交内容不同的外部文件。

无 Git 元数据的 source archive 可照常打包，但 `git_commit` 留空，不能进行精确提交验收。以上场景分别由 `p0/tests/test_monitoring.py` 与 `p0/tests/test_release_kit.py` 覆盖。
