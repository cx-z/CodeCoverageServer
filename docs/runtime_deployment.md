# Runtime root 与凭证部署

服务端从仓库内的 `config/server.json` 读取唯一 runtime root。源码根目录用于定位这份非敏感配置，并作为显式相对路径配置的基准；不会推断未配置的数据目录或业务仓库，当前工作目录不参与运行路径选择。

多平台新部署请先读 [按平台部署与同机独立打包](platform_deployment.md)：schema 2 显式选择平台，
启动前验证 OS、注册表和分析依赖；Linux 仅 Android，Go 拒绝。本文的 schema 1 示例
保留 macOS 兼容方式。`--config` 可指定独立部署 JSON，`--check-config` 执行只读预检。

## 初始化

先创建本机配置。该文件被 Git 忽略，不应提交个人机器路径：

```bash
cp config/server.example.json config/server.json
```

编辑后的内容形如：

```json
{
  "schema_version": 1,
  "runtime_root": "../runtime_root"
}
```

`runtime_root` 可以是相对于服务端 Git 仓库根目录的路径（例如 `../runtime_root`），也兼容外部绝对路径；不相对于 `config/` 或当前工作目录。数据目录保持在源码仓之外。配置缺失、为空、包含未知字段、版本错误或路径非法时，服务不会启动，也不会创建 Token、数据库或日志。

可选布尔项 `ios_macho_compression` 默认 `false`；显式开启后，仅在新 iOS Build 校验后的未发布 staging 中尝试低内存 APFS 透明压缩。现有文件不自动批量转换，关闭开关也不自动解压。部署、精确存量维护和恢复命令见 [Mach-O 透明压缩](ios_macho_compression.md)。

然后准备注册表：

```bash
mkdir -p /absolute/coverage-runtime/config
cp config/projects.example.json /absolute/coverage-runtime/config/projects.json
```

编辑 runtime root 中的 `projects.json` 后再启动。注册表中的 repository 必须是已经存在的 Git worktree 根；完整规则见 [ProjectRegistry](project_registry.md)。仓库内示例只使用虚构身份，真实注册表不得复制回源码目录。新部署使用独立数据库，不从其他服务复制 SQLite、Build/Run 文件或分析目录。

固定布局：

```text
<runtime_root>/config/projects.json
<runtime_root>/state/gitlab_api_token
<runtime_root>/state/operator_token
<runtime_root>/state/packaging_token
<runtime_root>/state/run_upload_token
<runtime_root>/instance/coverage.sqlite3
<runtime_root>/data/
<runtime_root>/analysis/
<runtime_root>/logs/retained/server.log
```

## 启停

```bash
./start_coverage_server.sh
# 关闭后台服务
./stop_coverage_server.sh
# 或直接以前台方式运行（跳过重新编译和重启包装）
python3 server.py
```

启动脚本先强制重新编译 Python 源码并打开并预检两份日志的实际分段和别名，成功后优雅关闭本 checkout 已运行的服务，再通过独立进程会话（`start_new_session=True`）后台启动当前代码，固定监听 `0.0.0.0:8765`。Python 服务不需要 Xcode 编译。脚本最多等待 60 秒确认新进程监听端口且绕过代理的本机 `/health` 成功，然后返回命令行，不需保留终端；关闭终端也不会向服务传递挂断信号。编译、配置或启动前日志预检失败时，旧进程继续运行。

结构化日志的活动别名是 `<runtime_root>/logs/retained/server.log`。通过 shell 启动后台服务时，启动脚本将标准输出和标准错误接入同目录的 `server-console.log` 活动别名，包括启动输出和未捕获异常。直接前台启动时控制台仍使用终端。每份日志以 15 分钟时段归档，历史分段名称带时段起始时间，自动按 72 小时上限清理。维护在进程恢复或重启时补扫逾期分段。轮转 I/O 故障通过系统日志告警。启动失败会给出控制台日志路径；如初始化清理超过就绪等待期限，脚本返回错误并提示仍在后台的 PID，不会强行中断初始化，需查看日志确认进度。

运行 `./stop_coverage_server.sh` 关闭后台服务。关闭脚本读取 macOS 原生参数边界验证进程属于当前 checkout，拒绝附着式执行参数和不支持的解释器选项，发送 SIGTERM 并最多等待 60 秒；超时返回错误，不发送 SIGKILL、不删除运行锁。端口被其他程序占用会拒绝操作。未运行时重复关闭可安全成功，非 8765 端口的诊断服务不在这两个脚本的管理范围内。启动和关闭期间 TERM/INT 只记录退出请求，启动清理中的受保护删除完成后再关闭资源并释放运行锁；就绪超时后仍可安全请求关闭，关闭超时不会强杀。进程检查命令有独立超时，中文终端不会改变日期解析。直接运行 `python3 server.py` 仍为前台诊断入口，可按 `Control-C` 停止。

需要诊断参数时使用 `python3 server.py --help`；四个低频分析 CLI 仍需显式传同一个 `--runtime-root`，并读取默认部署配置；隔离部署可传 `--config`，runtime 必须与该配置一致，不能绕过启用平台约束。

## 凭证

浏览器使用平台账号的 HttpOnly Session，不读取机器 Token。`operator_token` 只保留完整管理员兼容能力；`packaging_token` 只允许已知 Cycle GET/PATCH 与 Build POST/GET；`run_upload_token` 只允许 probe 和 Run 上传；`gitlab_api_token` 只用于注册表内 GitLab 项目的 MR GET。原始 Session 与任何 Token都不得进入日志、HTML、SQLite 明文字段、Build manifest 或分析结果。

operator、packaging 和 Run Token在首次启动时安全生成，之后跨重启复用，权限为 `0600`，且必须两两不同。GitLab Token不自动生成；缺失或失效只会使 MR URL查询失败，不影响服务启动、已有 Run上传与报告读取。首次部署用 `python3 manage_users.py create-admin --username <name>` 隐藏输入初始管理员密码；服务使用自定义配置时，必须使用 `python3 manage_users.py --config /absolute/private/server.json create-admin --username <name>` 选择同一实例。清理、MR 轮次维护和 Mach-O 维护也支持相同的 `--config`，详见 [分平台部署说明](platform_deployment.md#运维命令选择同一实例)。部署者写入 GitLab Token后应确保文件权限为 `0600`，且不要用会把内容写到终端或日志的诊断命令查看它。

## 路径约束

Android 分析额外使用 runtime 的 `config/android_analysis.json`：含 `java` 与 `helper_home`，相对路径同样以服务端仓库根目录为基准，兼容绝对路径。Java 必须为专用 JDK 21，helper 安装须通过固定 Jar、
派生核心、来源清单及 SHA 校验。发布目录保留 `server/` 与
`android_sdk/helper/` 的相对布局和来源材料；仅复制 Jar 不足以通过校验。
可用 `android_sdk/helper/package_server.py` 准备私有分析包及清单，具体见 helper
README。整体搬迁时保持相对布局即可；外部依赖移动后更新对应配置。服务器分析无需 Android SDK、
Gradle、NDK 或设备；已登记的固定 Git 对象仍是必要输入。该包不安装服务、不修改
真实 registry、不改变全局 Java 或 iOS 的 Xcode 路径。

Android 容量必须按计划的 Build 数、Run 字节数和实际分析输入集合数预算，不能只
按 exec 大小估算。下限包括每 Build 的 APK/bundle、每 Run 的 payload/metadata、
每个已发布输入集合的 independent/formal/source/graph 输出，以及失败 staging、
下一次原子发布和一致备份余量。同 Build 新输入也可能生成新不可变结果。首期不
删除 Android 原始 exec，不以 LLVM compaction 回收 Android。具体宿主实测见
平台 `tasks/android_coverage_p4_acceptance.md`，不能据有限 Build 实测承诺无限历史。

内存预算同时计入 Python 的解码图/历史证据、Java RSS、服务和操作系统；512 MiB
只是 Java heap 上限。单 worker 的真实多 Build 峰值必须在目标部署预算内，不能
凭小 fixture 放行。CPU/Java timeout/图预算保持固定；不足时明确失败并保留原始
输入和旧成功，不能关闭历史继承或伪造 unavailable。磁盘写入/fsync/rename 失败
不得发布新 completion；扩容和重试仍须校验原输入，不能重绑旧 Build。

升级前对停写后的 DB、registry、data、analysis 和必要配置做一致备份。回退旧服务
必须恢复对应升级前数据库/文件组，不能把旧服务指向 v5。升级后新增输入单独保留，
由兼容的新服务校验后重放；禁用分析不等同于已停止 Android 接收入口。真实迁移、
接收入口关闭演练及部署仍须以实际验收记录为准，不能从自动化通过推断已部署。

SQLite v6 在正常启动时为当前 MR 增加标注及版本观察表。回退到 v6 之前的服务代码时，需要停写并恢复升级前的一致运行时快照。

`RuntimePaths` 是服务端、后台分析器和诊断 CLI 的唯一运行路径事实源。runtime root 会规范化为绝对路径，不能是文件系统根；HTTP 和 CLI 都不能分别覆盖数据库、data、analysis、logs、Token 或项目仓库位置。

运行目录可能包含私有仓库路径、内部项目名和设备上传数据，因此必须保持在源码仓库外。仓库根的 `.gitignore` 也防护误放的 `runtime/`、`state/`、`instance/`、`data/`、`analysis/`、`logs/`、Token、SQLite、profile 和日志文件；发布前还应运行 `python3 scripts/check_public_repository.py`。

## 路径与搬迁

详细约定见 [仓库路径与运行数据引用](paths.md)。修改路径配置后重启服务；移动运行中的源码目录也必须重启，使已加载模块重新定位。历史结果按固定分析布局读取并继续完成原有哈希校验，不需要旧路径软链接，也不修改历史结果或数据库。

SQLite v7 adds user MCP Token storage. Before the first v7 startup, stop writes
and retain a consistent runtime snapshot including DB, configuration, credentials,
data and analysis. Reverting to v6 code requires restoring the corresponding
pre-v7 snapshot. Existing machine credentials and project configuration are reused.
The same listener now serves `/mcp` and the Session-only `/settings/mcp/` manager;
see [MCP channel](mcp.md).


SQLite v8 adds `mcp_tokens_owner_history_index ON mcp_tokens(user_id)` so personal
history pages can seek the selected owner's rowid range without scanning other
accounts. It changes no Token rows, cursor positions, credentials or coverage
inputs/results. Before upgrading from v7, stop writes and preserve a consistent
runtime snapshot. v7-only code rejects the newer version; rollback requires the
matching pre-v8 snapshot. Newer inputs must be retained separately as usual.


SQLite v9 adds testing-round ownership, final MR archive references, exact pending
Build repair exceptions and retirement progress. Stop the service and preserve a
new consistent snapshot of DB, configuration, credentials, data and analysis
before the first v9 startup. The transactional migration assigns existing Cycles,
Builds and Runs to round one without changing immutable receipt identities or
inferring MR closure. The registered-repository worker subsequently verifies each
MR and archives eligible ended rounds through the normal finalization chain.
Pending accepted work, analysis failures and annotation recovery retain their
original dependencies and require explicit administrative repair.

Retiring old inputs is a separate stopped-service exact plan/apply operation,
performed only after full durable archive publication and readback. Historical
backups are outside this retirement scope. A pre-v9 server must not use the
upgraded database; rollback requires a compatible code/database/files set and must
not overwrite newer receipts. `--disable-mr-finalization` pauses new lifecycle
writes while preserving v9 readers and receipt gates; it is not a schema downgrade.
See [final MR archives](mr_final_archive.md) for the complete recovery boundary.
