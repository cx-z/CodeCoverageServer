# 按平台部署与同机独立打包

服务端使用同一代码版本、账号、SQLite 和 API。管理员通过部署 JSON 的 schema 2
选择本次进程启用的能力，修改后重启生效，无热切换或用户修改接口。

## 平台与配置

| 主机 | 当前有效选择 | 示例 |
| --- | --- | --- |
| macOS | iOS-only | `config/server.macos-ios.example.json` |
| macOS | Android-only | `config/server.macos-android.example.json` |
| macOS | iOS + Android | `config/server.macos-mixed.example.json` |
| Linux | Android-only | `config/server.linux-android.example.json` |

schema 2 必填非空、不重复的 `enabled_platforms` 数组，只接受 `ios` / `android`。
Linux 在服务端拒绝 iOS（含旧 schema 1 的隐式 iOS），未知 OS 拒绝启动。
Go 尚未实现，任何 Go 配置均拒绝；未来引擎需独立实现注册、采集、分析和证据契约。
注册表中所有项目必须在启用集合内；缩减集合不匹配时拒绝，不删除或迁移历史数据。
`ios_macho_compression=true` 需要启用 iOS。平台选择固定传给分析子进程，HTTP
输入不能决定引擎、依赖位置或重新启用能力。

schema 1 仍在 macOS 兼容原行为：初始化 Xcode，不新增 Android helper 启动门禁；
缺少 Android helper 的分析明确失败。schema 1 不接受 `enabled_platforms`，不能
静默升级。新部署建议使用 schema 2；启用平台缺少必要依赖时启动失败，不自动降级。

复制合适的虚构示例到私有配置，设置独立 runtime，并先按
[注册表说明](project_registry.md)准备 `<runtime>/config/projects.json`。
相对配置路径仍以服务端仓库根为基准，`--config` 指定配置文件本身的位置；
`runtime_root` 和工具配置不相对于该文件所在目录。真实配置不要提交 Git。

```sh
python3 server.py --config /absolute/private/server.json --check-config
python3 server.py --config /absolute/private/server.json --host 127.0.0.1 --port 18765
```

`--check-config` 只读核对配置、注册表与必要分析依赖，不创建 runtime 目录、Token、
数据库或日志，不占用端口。错误平台/依赖在正常启动写入运行数据前同样拒绝。
预检成功不表示已构建 App、能连接 GitLab 或已完成真机闭环；`/health` 和原有
capabilities 的协议含义不变，不用于证明分析依赖就绪。

macOS 日常固定端口脚本仍使用 `config/server.json`，保留原生 argv/cwd 归属检查。
备用端口隔离测试用前台命令，并仅向自己启动的进程发送 SIGTERM。macOS
日常脚本在 Linux 立即提示 systemd 入口，不调用 Darwin 检查。

## 按平台安装分析依赖

- iOS：固定 Xcode 26.3（现有 `Xcode263.app` 路径），dwarfdump、llvm-profdata、
  llvm-cov。保留 Mach-O、dSYM、UUID 和 coverage 校验；未启用 iOS 不初始化
  Xcode、LLVM 或 Mach-O 转换。
- Android：JDK 21 和匹配的 helper 安装，来源、上游/派生核心、Jar SHA 和清单都要
  通过原校验，并实际执行 Java 版本预检。在 runtime 的 `config/android_analysis.json`
  设置 `java` 和 `helper_home`，格式见 [运行部署](runtime_deployment.md)。保留
  `android_sdk/helper` 来源材料；另行布局用 `COVERAGE_ANDROID_SDK_ROOT` 指向 SDK。
  Android-only 不要求 Xcode，iOS-only 不检查 Java/helper。

分析与注册继续按 Cycle 的可信项目身份分派，禁止跨 Build 合并原始 profile/exec，
保留 Build/Run 不可变性、幂等重放、completion 与完整性校验和旧成功报告。
只读报告/MCP/归档与维护不额外启动未启用的工具链。

四个诊断分析 CLI 仍传 `--runtime-root`，可用 `--config` 选择对应部署 JSON。
默认读取 `config/server.json`；runtime 必须与配置一致。后台子进程使用父进程固定
快照，不重新加载可能已编辑的配置。iOS 专属诊断在 Android-only 明确拒绝。

## 运维命令选择同一实例

自定义部署的运维命令必须传入与服务相同的 `--config`，例如 systemd 示例使用的
`/etc/coverage/server.json`。四个入口都支持该选项；省略时兼容读取仓库默认
`config/server.json`，不会自动发现当前运行实例。显式配置缺失或非法时直接失败，
不能回退到默认实例。管理员命令和轮次子命令在子命令前后都接受 `--config`。

```sh
# 管理员初始化：服务已初始化数据库并正常停止后，隐藏输入密码
python3 manage_users.py --config /etc/coverage/server.json create-admin --username coverage-admin
# 默认只生成清理计划；需要 apply 时另行审阅并正常停止所选实例
python3 cleanup_runtime_data.py --config /etc/coverage/server.json
python3 -m ioscoverage.cli.manage_mr_round --config /etc/coverage/server.json CYCLE_UUID ROUND status
python3 compress_ios_macho.py --config /etc/coverage/server.json --cycle-id CYCLE_UUID --build-id BUILD_UUID
```

清理的普通、Android independent 和 MR round 模式均使用所选配置；现有审阅计划、
精确目标和运行锁要求不变。轮次维护与 Mach-O 检查/转换仍获取所选 runtime 的锁，
所选实例被占用时拒绝，不会转去其他实例。不要用修改默认配置或复制数据库来替代实例选择。

服务从其他工作目录启动时，生产分析适配器把子进程 cwd 固定到当前服务端源码根。
因此新分析不依赖调用者 cwd、额外安装 Python 包或设置 `PYTHONPATH`；不会修改
服务主进程 cwd，也不会改变配置/仓库/证据的路径归属。

## Linux systemd 模板

模板：[unit](../deploy/systemd/coverage-server.service)、
[环境文件示例](../deploy/systemd/server.env.example)。由部署者填写/替换绝对 Python、
WorkingDirectory、服务账号、源码与配置路径；示例不是安装脚本，不含凭证。
环境文件不用于传递机器 Token。服务账号需可读登记 Git 对象、依赖与配置，可写自己的 runtime。

```sh
# 在目标 Linux 上配置账号、目录、虚拟环境、依赖与私有 registry 后：
python3 server.py --config /etc/coverage/server.json --check-config
sudo install -m 0644 deploy/systemd/coverage-server.service /etc/systemd/system/coverage-server.service
sudo systemctl daemon-reload
sudo systemctl start coverage-server
sudo systemctl status coverage-server
sudo systemctl stop coverage-server
```

unit 直接管理前台 Python，启动前只读预检。SIGTERM 先交给主进程，由应用排空
清理、关闭分析进程组并确认所有权；`TimeoutStopSec=180`，`SendSIGKILL=no`，不自动
重启。超时应作为停止失败排查，不能删除锁文件或强杀未知后代来假装安全停止。
继承的运行锁租约继续阻止存活分析后代期间的第二实例/离线维护接管。
正常停止后可显式 `systemctl start`；不要未经许可替换正式服务。

可在 macOS 执行 Linux 交付物的静态检查：

```sh
python3 -m scripts.check_platform_deployment
python3 -m unittest tests.server.test_platform_deployment -q
bash -n start_coverage_server.sh scripts/start_coverage_server.sh stop_coverage_server.sh
```

这些只验证示例/结构和隔离的 OS 选择规则，不能称为 Linux 实机验收。
Linux 实际启动、目标发行版/架构/JDK、systemd 空闲与分析中停止/重启、锁租约及
真实 Android 构建/设备/报告闭环均待 Linux 环境验证。本轮 macOS 交付不以此为阻塞。

## 同机打包的职责与切换

“同机”仅指独立打包服务/脚本和覆盖率服务位于同一设备。打包侧用独立 checkout
执行构建、签名、导出和分发，调用现有 coveragectl 或 Android 的
`prepare → build → register`。覆盖率服务不打包，没有打包 API、BuildJob、队列或
构建工作进程。本轮不改既有打包服务、资源调度、容量监控、插件路由或历史迁移。

iOS 构建沿用 [coveragectl](../../ios_sdk/build_tool/README.md)。Android 构建另需固定
Gradle、AGP、Android SDK 与 Kotlin，见 [Android build_tool](../../android_sdk/build_tool/README.md)；
仅分析无需安装这些构建依赖。构建机的 `JAVA_HOME` 用于 Gradle、清单工具和 apksigner。服务端报告 helper 独立指定 Java。
打包凭证只获现有受限 packaging 权限，App 只携带受限 Run Token。App 地址必须
是设备可达的所属实例地址，不能把打包机 loopback 注入实际设备包。

新 Linux 使用空 runtime。多实例各用独立账号、凭证、数据库及项目注册；不能共享
SQLite，也不能复制部分历史表/材料冒充迁移。升级前停写并备份一致运行数据；
回退代码时恢复兼容配置及一致数据版本。schema 2 不能被旧版本读取，仅恢复 schema 1
不会让旧代码支持 Linux。配置/源码搬迁后应正常重启并复核原报告，见
[路径及搬迁](paths.md)与[运行部署](runtime_deployment.md)。

## Optional macOS memory monitoring

Schema 1/2 accept a default-off `memory_monitoring` section independently of platform selection. Linux Android-only remains compatible when omitted/disabled; enabled monitoring rejects during read-only validation. The collector starts after both original dependency preparations, not during `--check-config`. Configuration, selected-instance admin UI/export/diagnostics, quotas, source-identity effects and rollback: [memory monitoring](memory_monitoring.md).

Android 打包机可与服务异机异系统。业务打包使用提供方独立发行件。
安装、验收及离线切换见 [独立打包维护说明](android_packaging_cutover.md)。
