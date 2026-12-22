# 仓库路径与运行数据引用

## 配置基准

服务端以自己的 Git 仓库根目录为源文件与配置路径基准，不依赖启动时的工作目录、父目录名称或 `.git` 在发布包中是否存在。`ioscoverage/source_paths.py` 从包位置定位该根目录。

`config/server.json` 的 `runtime_root`、运行配置 `projects.json` 的 `repository_path`、`android_analysis.json` 的 `java` 与 `helper_home`，均可保存相对服务端仓库根目录的路径。外部绝对路径继续兼容。它们不相对于配置文件所在目录。源码资源继续相对于包定位，解析后的绝对路径只用于本次进程中的文件访问。

例如服务端与运行目录相邻时：

```json
{"schema_version": 1, "runtime_root": "../runtime_root", "anonymous_read": false}
```

Android 源码默认在相对服务端根目录的 `../android_sdk`；不采用此布局时设置 `COVERAGE_ANDROID_SDK_ROOT`。相对覆盖值仍以服务端仓库根目录解析。Java、Xcode 等系统工具保留既有版本和身份校验；相对路径不取消这些要求。

服务、诊断及管理员/清理/MR 轮次/Mach-O 运维命令可用 `--config` 选择同一部署 JSON；省略时读取仓库默认配置，显式错误不回退到其他实例。生产分析子进程单独将 cwd 固定到服务端源码根，避免调用者 cwd 或同名包影响 worker 导入；主进程 cwd 和配置的仓库相对路径规则不变。

## 结果引用

新 `results.json` 的 `output_directory` 和调度状态的结果路径相对于 `analysis/`，例如 `cycle-coverage/<cycle>/<build>/<input-sha>`。数据位置不参与文件内容身份，不因外层目录重命名改写历史结果。

旧绝对引用只在具有唯一分析根目录标记和已知结果类型时，将该根之后的固定相对布局绑定到当前分析根。读取不会访问旧位置，也不建立或依赖旧位置的软链接。报告和清理调用者继续核对完整 Cycle/Build/input 身份、completion、summary、输出集合和 SHA/大小；非法布局、歧义、路径穿越、软链接重定向或字节不符仍拒绝。

清理仍受原有 runtime 锁、依赖证明、无软链接目标和安全删除规则约束；路径兼容不能单独授权删除。旧数据库行与不可变报告不会在读取时迁移。回退到不支持相对引用的版本前需恢复一致备份，不能直接让旧版本读取新发布的结果。

## 搬迁步骤

1. 正常停止服务，再搬迁源码和运行数据，保持配置声明的相对布局。
2. 外部仓库或工具的相对布局改变时，更新对应的未跟踪本机配置。
3. 从新位置启动，检查健康、报告和 MR 接口。无需改写历史结果。

若先搬迁了运行中的源码，必须重启旧进程：Python 已加载模块保留旧 `__file__`。日常启动器从仓库根用相对 `server.py` 启动，新实例可通过真实 cwd 被安全停机脚本识别；历史绝对启动参数的旧实例仍须精确核对身份后正常停止，不能按端口强杀。

Memory observation uses the same selected RuntimePaths under `logs/memory/`. Its collector also uses the matching interpreter and fixed source-root cwd. The local CLI accepts `--config`; neither a failed config nor absent catalog falls back to another runtime/port. The private local socket is instance-specific and located by that runtime’s active descriptor. See [memory monitoring](memory_monitoring.md).
