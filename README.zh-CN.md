# CodeCoverageServer

**简体中文** | [English](README.md)

**CodeCoverageHub 的覆盖率接收、分析与报告服务端。**

本项目是 [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub) 的组成部分，统一接收 iOS / LLVM 与 Android / JaCoCo 的构建产物和运行覆盖数据，将其与 GitLab Merge Request 的源码变更关联，并提供 Web 报告和只读报告 API。当前主要面向 macOS 部署与可信内网中的内部测试。

服务端统一分析真机测试与人工测试产生的运行证据，并将其与固定 Git 变更关联，计算增量覆盖率。覆盖率由对应 SDK 采集，服务端分别使用 LLVM 和 JaCoCo 分析链生成逐行结果。

首次了解平台，请阅读 [Hub 接入指南](https://github.com/cx-z/CodeCoverageHub/blob/main/docs/getting-started.md)；部署本服务从下文开始。Go 服务支持属于平台未来方向，尚未实现。

## 与平台其他仓库的关系

| 仓库 | 职责 | 与本服务的协作 |
| --- | --- | --- |
| [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub) | 平台介绍、架构与接入导航 | 解释整体关系，本仓库维护服务端协议与实现 |
| [LLVMCoverageKit](https://github.com/cx-z/LLVMCoverageKit) | 当前面向 iOS 的 LLVM 采集 SDK | 向本服务上传 raw / indexed profile Run；iOS 构建工具另行注册 Archive 分析产物 |
| [JaCoCoCoverageKit](https://github.com/cx-z/JaCoCoCoverageKit) | Android SDK、构建工具与分析 helper | 构建工具注册 APK 与分析材料，SDK 上传 exec Run，本服务调用匹配的 JaCoCo helper |
| [GitLabCoverageExtension](https://github.com/cx-z/GitLabCoverageExtension) | GitLab MR diff 逐行展示 | 从本服务读取经验证的覆盖结果，不执行采集或分析 |

```mermaid
flowchart LR
    Build["构建工具<br/>注册 Build 与分析产物"] --> Server["CodeCoverageServer"]
    IOS["LLVMCoverageKit<br/>iOS profile Run"] --> Server
    Android["JaCoCoCoverageKit<br/>Android exec Run"] --> Server
    Server --> Web["Web 报告"]
    Server -->|"只读报告 API"| Extension["GitLabCoverageExtension"]
    Server -->|"只读 MR 查询"| GitLab["GitLab"]
```

宿主 App 只依赖相应 SDK。本服务独立部署；不安装插件也可创建测试周期、接收上传、分析并查看 Web 报告。两个平台可共享同一服务和插件，但业务项目需要分别登记。

## 核心流程

1. 在 ProjectRegistry 中登记业务源码仓库、平台与 GitLab 项目身份。
2. 用户登录 Web，提交已登记项目的 MR，创建或复用测试 Cycle。
3. 构建工具固定源码与产物身份，向该 Cycle 注册 Build。
4. 测试包采集覆盖数据，由用户主动上传 Run。
5. 服务端持久化输入，异步选择 LLVM 或 JaCoCo 分析链，发布报告。
6. Web 与插件展示适用于当前源码或 MR 的覆盖证据。

每个 Build 独立分析；profile / exec 不跨 Build 合并。跨 Build 的历史覆盖继承由服务端根据源码、编译结构和 Git 映射证据决定。正式 Build 报告与当前 MR 逐行投影的比较上下文不同。覆盖率反映代码是否执行，不证明业务结果正确。

## 首次部署

先获取本仓库，准备 Python / Git 环境，以及所需分析工具：iOS 使用匹配的 Xcode / LLVM，Android 使用匹配的 JDK 与 JaCoCo helper。具体依赖和配置见 [部署说明](docs/runtime_deployment.md) 与 [Android 协议](docs/android_protocol.md)。

在本仓库中执行：

```bash
cp config/server.example.json config/server.json
```

编辑 `config/server.json`，将 `runtime_root` 指向源码仓库外的数据目录。相对路径以本服务仓库根目录为基准，也支持绝对路径；详细规则见 [路径配置](docs/paths.md)。以下用 `/absolute/coverage-runtime` 表示你配置的数据目录：

```bash
mkdir -p /absolute/coverage-runtime/config
cp config/projects.example.json /absolute/coverage-runtime/config/projects.json
```

填写真实项目登记信息，并配置 GitLab 只读查询与业务仓库的非交互 Git 读取权限。首次部署在服务停止时创建管理员，再启动：

```bash
python3 manage_users.py create-admin --username <admin-name>
./start_coverage_server.sh
```

浏览器打开 `http://127.0.0.1:8765/login/`，登录后进入 `/cycles/`。设备及其他电脑应使用可达的部署机器内网地址。启动脚本完成编译、后台启动和就绪检查后返回；停止使用：

```bash
./stop_coverage_server.sh
```

`/health` 成功只证明服务可达。实际接入还需要正确的项目登记、有效的分析依赖、匹配的 Build / Run 和成功报告。仅启动 HTTP 服务不会自动启用 Android 分析。

## 配置、凭证与数据

`config/server.json` 是 Git 忽略的部署配置。真实项目登记、凭证及所有可变数据保存在 `runtime_root`：

```text
config/projects.json
config/android_analysis.json    # 使用 Android 分析时
state/gitlab_api_token
state/operator_token
state/packaging_token
state/run_upload_token
instance/coverage.sqlite3
data/
analysis/
logs/retained/server.log
logs/retained/server-console.log
```

浏览器使用平台账号 Session。构建工具使用 packaging 凭证；SDK 只携带受限 Run 凭证；operator 保留管理员兼容能力。首次启动安全生成的服务凭证权限为 `0600`，GitLab 凭证需由部署者单独提供。不要将配置、凭证、数据库、profile、日志或报告产物提交到 Git。

## 配合 SDK 和插件

- **iOS**：按 [LLVM SDK 接入说明](https://github.com/cx-z/LLVMCoverageKit/blob/main/README.zh-CN.md) 准备内部测试包及兼容的 `coveragectl`。Build 注册必须在分发前成功；SDK 的 Run 上传不能替代 Build 产物注册。raw / indexed gzip 上传及严格接收凭据要求见 [API](docs/api.md)。
- **Android**：按 [JaCoCo SDK 接入说明](https://github.com/cx-z/JaCoCoCoverageKit/blob/main/README.zh-CN.md) 构建 runtime AAR、构建工具与 helper。配置并验证本服务的 Android 引擎安装后，再注册和上传真实数据。
- **插件**：按 [扩展说明](https://github.com/cx-z/GitLabCoverageExtension/blob/main/README.zh-CN.md) 配置可达的服务地址，并在可信内网部署中启用其所需的匿名只读报告访问。插件要求兼容的 API v1 / MR resolver schema 2；GitLab 凭证保留在服务端。

各组件独立发布。SDK 上传格式、分析 helper 身份和插件报告协议需要与服务端兼容，不以版本号相同作为兼容依据。

## 运维与诊断

服务在启动及每 24 小时执行安全清理，等待活动分析结束后处理相关输入。清理范围与保留证据规则见 [运行数据生命周期](docs/runtime_data_lifecycle.md)，尤其不要用 LLVM 清理规则推断 Android 数据可以删除。

离线清理默认仅审计；`--apply` 仅在服务停止时使用：

```bash
python3 cleanup_runtime_data.py
python3 cleanup_runtime_data.py --apply
```

运行中可通过管理员会话或兼容的 operator 接口请求维护。只读分析 CLI 使用明确的 runtime 与不可变身份：

```bash
python3 analyze_cycle_latest.py --runtime-root /absolute/coverage-runtime --cycle-id <cycle-id>
```

正常上传会自动触发后台分析，无需手动运行 CLI。日志见 runtime 下的 `logs/retained/`；诊断时不要输出凭证。升级和回退需要一致的数据库与文件备份，详见部署说明。

## 文档与开发

| 目标 | 文档 |
| --- | --- |
| 配置、启动、凭证 | [部署](docs/runtime_deployment.md)、[路径](docs/paths.md) |
| 登记业务项目与同步 MR | [ProjectRegistry](docs/project_registry.md) |
| 日常测试与报告 | [日常流程](docs/daily_workflow.md)、[报告展示](docs/coverage_report_ui.md) |
| 接口和 Android 接入 | [API](docs/api.md)、[Android 协议](docs/android_protocol.md) |
| 运维与数据保留 | [运行数据生命周期](docs/runtime_data_lifecycle.md) |
| AI 或源码维护 | [知识库入口](knowledge/README.md)，按路由阅读相关模块 |

在仓库中运行测试和发布检查：

```bash
python3 -m unittest discover -s tests -t . -v
python3 scripts/check_public_repository.py
```

发布检查扫描 tracked 和未忽略的 untracked 文件，仅报告相对路径及安全分类。它不能替代真实部署、设备采集或组件兼容性验证。

## 许可

[Apache License 2.0](LICENSE)。
