# Android 可测量范围与一次性迁移

Android formal diff、全 Build 源码、当前 MR 与 diff-only 共用
`analysis/android/measurability.py`。服务端只运行确定的程序规则，不运行
Gradle，也不调用模型。无 class、无行表或无命中本身不授权排除。

## 事实与规则

窄的文件类型规则包括 `.text` 和确切许可证文件名；JVM 注释、空白和
package/import 行复用完整源码词法规则。声明和零指令行仍要求原始行表及
完整编译来源证明。适用指令行（含零命中和 partial）否决改灰。

`android-source-scope/1` 记录固定 Git 根、commit、App module、完整 Debug
variant、application ID、工具链、导出器摘要、组件、有效 source roots 和完整性。
实际 compiler inputs 与模型事实分开。App 输入优先；共享测试输入、thirdparty、
Debug 和 generated 名称不产生排除授权。完整 App roots 缺失时，不执行负向文件排除。

管理员可在项目注册项添加 `coverage_classification`，结构为
`{"schema_version":1,"non_app_paths":[]}`。每条声明有 `path`、`match`
（file/directory）和 `role`（host_tool/documentation_tool/
publishing_configuration/build_configuration）。最多 256 条、路径 512 字符、
JSON 64 KiB；拒绝穿越、链接目标、重叠和未知角色。声明只适用主 Git 根，
与 App roots 或实际输入冲突时报错。配置由启动 registry 固定并传入 worker。

## 协议和部署顺序

新工具先检查 capabilities 中的 `source_scope_contract: android-source-scope/1`。
只有服务已支持该契约才允许 prepare 新上下文，避免构建后才发现版本不兼容。
新 bundle 的 build-chain schema 3 绑定 `source-scope.json` 的 SHA；新 Build
缺失范围契约返回 `android_source_scope_required`。已登记原字节的精确重放和
旧包后续 Run 保持原协议，不改写旧包或旧 Build。

独立工具可 `export_scope` 后通过 packaging/operator 提交
`POST /api/v1/cycles/<id>/source-scope`。模型最多 16 MiB、1024 components、
100000 files；拒绝重复 JSON 键等非法 JSON。model-only 的 compiler_inputs
必须为空。接口验证固定 Git 与已有同 head/variant Build 的 App 输入，
Run Token 无权提交；不创建 Build/Run、不改 head、不推进 generation。
过期模型不适用于新 head，多 variant 歧义不授权排除。

接收与迁移均生成同一个 completion 保护的 `android-measurability/1`。
配置、scope、分类程序和上下文引用进入分析及 MR 身份。缺失或损坏的必需
依赖明确失败，不能降为空规则；已签发展示和原报告不原地修改。

## 离线迁移

在服务仓库执行，所有模型与工作目录使用私有路径：

```sh
python3 migrate_android_measurability.py --config /private/deployment.json \
  --work /private/migration --model /private/source-scope.json plan
python3 migrate_android_measurability.py --config /private/deployment.json \
  --work /private/migration apply
python3 migrate_android_measurability.py --config /private/deployment.json \
  --work /private/migration verify
```

plan 只清点注册 Android 非 archived 轮次，校验不可变输入和报告依赖，列出
未证明对象、存储预算和必须重新分析的 Build。可以重复 `--model`。
实际执行前需正常停服、排空分析进程，刷新最终计划；输入变化使旧计划拒绝执行。
管理员准备的角色配置须先与全部相关模型校验，配置切换须纳入同一停写窗口。

apply 取得 runtime 独占锁，以 SQLite backup API 保存一致数据库，并备份
config/state。备份在独立 staging 中按完整源清单校验、逐文件和目录 fsync 后
发布 completion，再原子发布整个目录；中断残片保留且不能被认证为完整备份。上下文及新结果通过生产 publisher 生成，原 Build/Run、completion
和报告不改。可信同 Run 集合的原 raw/fixed 复用；新增 Run 按生产入口分析。
进度支持同计划重入；半完成 marker 阻止启动。verify 读回上下文、原件摘要和
新 independent/正式报告后才允许启动。最新包无适用 Run 时，生产入口完成
独立证据后返回 input_readiness，迁移记录 independent_only，保留冻结旧正式
报告；不会选择较旧包冒充当前正式报告。迁移代码只在 operations/CLI，由正常 reader 隔离。

## 恢复与回滚

停机前还需保存旧部署源码（包含已有未提交改动）、新源码、部署指针及原
registry；保留迁移 plan、backup/complete.json、progress 和原报告依赖闭包。
`backup` 是数据备份，不代替成套源码备份。先在隔离运行目录演练数据库
integrity/foreign-key 检查、原报告读取及恢复后的重入，再操作真实数据。

失败时保留新对象和诊断，同计划继续 apply/verify；不得绕过 marker 启动。
需要回滚时正常停机并取得独占锁，先隔离保存备份以后新增的数据库、上传、
配置与引用，再恢复配套旧源码、原 registry、数据库和 state，以及原发现引用。
新增派生对象保留为未引用历史，不能删除旧原件。恢复后按原 Build/Run 身份
核对和恢复隔离的新上传，再启动旧服务；不能只回退 Python 或覆盖热数据库。
恢复后如要重新迁移，重新清点实际输入，不复用已漂移的计划。

已结束自包含 MR 归档保持冻结；不恢复已退役 APK/class，不声称其可重分析。
本次迁移不授权删除原输入、历史结果或备份。

迁移闭包必须同时保护冻结 formal 所引用的精确旧 current_raw 和历史 independent
及其 fixed 对象；当前 Run 集合的新候选不能代替这些旧引用。已执行计划若需
补充清单，应另存绑定原计划摘要的补充证据，保留原计划/报告/completion 字节。

Android MR 的目标与原始/正式证据统一读取固定 Git 原字节，CRLF 不通过传输
自动转换；编译灰仍要求完整字节相同。既有 compact 行事实的摘要继续使用原
文本模式的 universal-newline 命名空间，该摘要不授予编译源码同一性。
