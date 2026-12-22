# 服务端内存观测

监控是覆盖计算之外的旁路，默认关闭。首版提供 macOS 原生采集、独立 collector、分析进程组账单、共享主服务/辅助进程/宿主曲线、阶段、管理员页面和本地导出。调度仍为单 worker；四组可观察不表示四任务调度或容量验收通过。Linux 不启动原生采集器，显式开启会在只读配置校验阶段拒绝。

## 配置与启用

schema 1/2 均可添加可选节；省略整个节等同关闭。只修改自己的私有部署 JSON，示例使用虚构路径：

```json
{
  "schema_version": 2,
  "runtime_root": "/srv/example-coverage/runtime",
  "enabled_platforms": ["android"],
  "memory_monitoring": {
    "enabled": true,
    "samples_quota_bytes": 2147483648,
    "catalog_quota_bytes": 268435456
  }
}
```

macOS 同样支持 `enabled_platforms: ["ios"]` 和 `["ios", "android"]`，只准备所选工具。Android-only 的 `developer_dir=None` 合法。Linux Android-only 使用省略监控节或 `{"enabled": false}`。原来的 OS、registry、压缩与依赖检查不变。

| 可选字段 | 默认 | 接受范围 |
| --- | ---: | --- |
| `active_interval_ms` | 1000 | 1000–60000 |
| `idle_interval_ms` | 5000 | 5000–300000，且不小于 active |
| `host_interval_ms` | 5000 | 5000–300000 |
| `warning_bytes` | 2000000000 | 1–2^50，必须小于 limit |
| `limit_bytes` | 2500000000 | 2–2^50 |
| `samples_retention_hours` | 72 | 1–8760 |
| `summary_retention_days` | 30 | 1–3650 |
| `samples_quota_bytes` | 2147483648（2 GiB） | 32 MiB–16 GiB |
| `catalog_quota_bytes` | 268435456（256 MiB） | 8 MiB–1 GiB |

`enabled` 必须为 boolean，其余必须为严格整数，boolean 不能冒充整数；未知字段、null、标量节、错误范围即使关闭也拒绝。默认阈值是十进制 GB 的观测标记，不是 OS 内存限制。修改配置后正常重启生效，正在运行的父子进程使用固定快照，不重读部署 JSON。

```sh
python3 server.py --config /absolute/private/server.json --check-config
# 由部署者在获准的正常维护窗口重启所选实例。
python3 server.py --config /absolute/private/server.json --host 127.0.0.1 --port 18765
```

`--check-config` 只读，不启动 collector/采样线程、不创建监控目录、socket、SQLite 或日志。两次原有依赖准备都在首版采集窗口之外；页面的 `collection_started_at` 以前明确为 `not_collected`。启动清理单列为辅助活动。历史分析不回填峰值。

## 管理员页面

在**同一实例地址**登录管理员账号，在 Cycle 列表页顶部打开 **Admin tools → Memory Monitoring**，或直接打开 `/admin/memory/`。管理员工具菜单同时提供 **Manage Users**，仅对管理员显示。仅管理员 Web Session 可访问页面、API、下载和诊断；operator、packaging、run_upload、普通用户和匿名读取权限均不授予监控访问。诊断 POST 还验证 Origin/Host。

概览和列表每两秒刷新，隐藏时暂停。概览显示原生 VM 页计数、宿主 wired/compressor/swap 趋势、主进程、collector 和已证明来源的辅助进程曲线及监控健康。**Cycle analyses** 默认将同一 Cycle 的已留存分析执行合成一行，按观察到的 footprint 执行峰值排序，可按执行开始时间、项目、平台和执行结果筛选，先分组再按 100 个 Cycle 分页。筛选后的汇总只包含匹配的执行。输入 Build/Run 数量使用最后一次执行的快照，不把累计计数相加。

点击 Cycle 默认查看完整的已留存分析时间线，Cycle 曲线在普通轮询下每五秒刷新，独立于上方概览的最近 5/15/30 分钟窗口。串行执行的 Cycle 峰值取各执行峰值的最大值，阈值累计时间相加、最长连续时间取最大值，不跨执行连接；等待、重启、时钟异常和缺失样本不补零。主服务/宿主曲线属于共享口径，不加入 Cycle 总量。若存在重叠执行却没有同步采样总量，重叠区间和 Cycle 总峰值/阈值时间明确不可用；跨配置阈值不一致时，汇总阈值时间也不可用。曲线单次只读最多 31 天、扫描最多一百万个样本；留存或读取范围不足会标记缺口，已保存摘要不因曲线缺失而改写。

**Individual executions and technical details** 默认折叠，内部按 100 个执行独立分页，可选择原始 attempt 查看 RSS/footprint 曲线、阶段带、峰值成员、持续时间、缺口、输入/复用/指纹、重叠活动以及前后 30 秒共享主进程摘要。原始 task/阶段/JSONL 均继续独立记录，AI 可沿用现有文件、reader、CLI 和导出接口读取，不必从 Cycle 图反推原始数据。导出与短时诊断仍绑定选中的具体执行，不会隐式诊断整个 Cycle 或触发新分析。结束后 30 秒未到时，后窗口仍在积累；不足窗口不补数据。

没有 `ended` 不等于仍在分析：只有执行仍处于观测中，且 collector 健康记录在 30 秒内更新、未标为孤儿时，页面才显示 live observation。中断、过期或来源未知的记录显示 **Observation interrupted**，诊断入口关闭；较早的未知执行不会覆盖较晚执行的成功结果。读取结果通过 `observation_state`、`unknown_attempts` 和 `observed_until` 表达观测状态与最后已记录窗口，未知执行的 `ended` 保持 null。该显示判断不代替业务 owner 的存活和退出判断。

概览可选择最近 5、15、30 分钟，支持 **Pause updates / Refresh**。曲线横轴为本地时间，纵轴自动选择十进制 MB/GB；蓝色为 RSS、青色为 physical footprint，图例显示最后展示样本和窗口内采样峰值。悬停显示完整时间与精确值，聚焦图表后可用方向键或 Home/End 浏览样本。灰色区间和断线保留真实采样缺口，不补零。任务图默认适配实际观察值，**Show thresholds** 可切换到包含阈值的刻度，避免小内存任务被压平。概览的 **Collector health and host details** 保留健康字段和宿主 VM 原始计数。阶段表、导出和短时诊断在任务详情中；完整成员、持续时间、数据质量及其他底层字段保留在折叠的 **Technical details and raw summary** 中。

曲线最多 2000 点，保留每桶两指标 min/max 和无效点，另保留连续有效区间标识，降采样不跨真实缺口连线；摘要不从显示曲线重算。任务/阶段独立保存执行结果与采集状态。阶段无法观测或没有有效点时明确显示 `not_collected`，Android 未细分的 Python 区间保留 `android_python_unclassified`，不能将其全部解释成历史继承。

主要只读接口：`GET /api/v1/admin/memory?view=cycles` 返回 Cycle 分组列表，`GET /api/v1/admin/memory/cycles/<cycle>` 返回汇总、合并曲线和执行导航（`attempt_offset` 分页）。省略 `view` 仍保留原执行列表兼容。`GET /api/v1/admin/memory/tasks/<attempt>`、其 `/curve` 和 `/export?format=json|csv|html` 保持不变，阶段通过 `stage_offset` 分页。所有路径绑定启动注入的 RuntimePaths，不接受 HTTP 源 runtime 参数。数据不存在时显示未采集，存储故障或非法查询明确失败。

## 本地查看、流式导出和诊断

CLI 只通过共用部署解析器绑定实例，不准备 Xcode/Java/helper、不创建缺失监控库、不取得 `server.lock`，显式错误不回退默认实例。下列命令均在服务端源码根运行，或用入口的绝对路径：

```sh
python3 memory_monitor.py --config /absolute/private/server.json status
python3 memory_monitor.py --config /absolute/private/server.json list --limit 100 --offset 0
python3 memory_monitor.py --config /absolute/private/server.json detail --task ATTEMPT_ID
python3 memory_monitor.py --config /absolute/private/server.json export --task ATTEMPT_ID --format json > /private/export/summary.json
python3 memory_monitor.py --config /absolute/private/server.json export --task ATTEMPT_ID --format csv > /private/export/points.csv
python3 memory_monitor.py --config /absolute/private/server.json export --task ATTEMPT_ID --format html > /private/export/curve.html
python3 memory_monitor.py --config /absolute/private/server.json diagnose --task ACTIVE_ATTEMPT_ID --seconds 60
```

JSON 是选定任务的精确摘要与至多 100 个阶段，可用 detail 的 `--stage-offset` 继续查看。CSV 流式输出原始点，未知值留空，缺口有原因；HTML 流式输出可离线打开的 SVG 曲线及摘要。导出最长 31 天、最多 1,000,000 行，支持 `--since` / `--until`（UTC epoch 秒）和更小的 `--max-rows`；达到行数边界会输出显式缺口。只包含选定任务、其阶段及必要宿主/共享主进程上下文，不携带其他业务明细。

本地诊断权限是所选监控目录和 Unix socket 的系统账号所有权（0700/0600）；不是对机器 Bearer 凭证开放的 HTTP 接口。控制 socket 在系统临时目录的独立 0700 目录中，所选 runtime 的 `active.json` 指向确切实例，不依赖端口或 cwd。可加 `--instance` 要求匹配当前实例。旧实例、未登记或已结束任务明确拒绝。

诊断只把**指定的现有任务**改为 250ms，1–900 秒后按单调时钟自动恢复正常频率；宿主和其他任务不变。活动诊断不能反复延长现有租期；到期记录保留在任务中。页面请求先返回 accepted，应在任务详情核对实际 lease 与 expires。诊断不会触发分析、创建任务或改变计算方式。

## 指标、时间和质量

任务总量来自同轮登记 PGID 的成员合计，原生出生身份用于防 PID 重用。记录枚举前后变化、扫描时间、不可读成员、部分合计、已发现脱组后代和开始/结束盲区；完全落在两次采样之间的短命进程仍可能遗漏。每个进程的 lifetime maximum footprint 只是补充，不相加成任务峰值。

持续时间使用共享 `CLOCK_MONOTONIC`，兼容 macOS Python 3.9 的进程内 `time.monotonic()` 起点差异。只有相邻完整点、实际间隔不超过原计划周期两倍且无墙钟/休眠异常时，才按左端保持计算均值、超过两个阈值的累计/最长时间。阶段边界切开有效区间；无后继点的尾部不推算。90% 最终采样峰值的持续时间在结束后分批流式重读，不阻塞其他活动采样；收尾前显示 pending，曲线被淘汰、collector 重启或关闭来不及收尾则 null 并说明范围。

`recording / complete / degraded / interrupted / not_collected` 描述观测，不改变业务成功/失败。主进程多个请求共享地址空间；冷 owner、同 Future 等待、热命中及阶段/重叠区间分别记录，不提供虚构的单请求内存。free 少、swap 存量大、共享页合计与整机口径不同均不能单独证明内存不足或泄漏。任何采样低于阈值都不证明严格上限通过。

原生接口不可读返回 null 和原因；不静默换成另一口径。采集器 CPU 由 Darwin Mach ticks 经原生 timebase 换算，按一个核心计；自身 RSS/footprint、累计原生磁盘读写字节、采样扫描时间、样本写入字节和 catalog 占用均可查看。持续超时先减少成员明细、再降低任务频率并标降级；内存/CPU 超预算也触发同一降级，健康继续更新。

## 存储与故障

只有 `<runtime_root>/logs/memory/` 保存监控 catalog、`samples/<instance>/*.jsonl` 和本地活动实例指针。目录 0700，文件 0600，拒绝符号链接和非所有者路径。JSONL 按 15 分钟或 8MiB 轮转，样本先 fsync 再推进 catalog 水位，最长两秒健康批次会刷新（写缓冲达到 256KiB 也刷新）；异常可丢最后未公布尾部，读取只消费已持久化有效前缀。

监控 writer 在创建或重开 catalog 时补建 `record_scan(kind,started,id)` 索引，索引空间计入原 catalog 配额；只读页面不创建索引。Cycle 汇总按该时间顺序流式处理，执行导航单独分页。原始样本按最多 64KiB 的小块读取，每次向调用者返回数据前关闭源 FD，不按每行重复打开文件，也不让慢导出长期占用已被淘汰段的 FD。半行、超长行、水位之外的尾部和读取期间淘汰仍明确处理。离线 HTML 遇到单调时间与 UTC 不一致时同样断线。

已知保留边界：实例配置记录被淘汰而任务摘要仍在时，原有阈值默认回退行为尚未调整；本轮按用户要求排除该问题，不能把回退值当成原执行阈值的证明。

原始时序目标保留 72 小时、摘要 30 天，分别受 `samples_quota_bytes` / `catalog_quota_bytes` 配置限制，默认 2GiB / 256MiB。配额按同一 runtime 的全部启动实例合计，不是单文件或单次启动额度；可在部署 JSON 中独立覆盖，存储层使用解析后的配置快照。最旧已关闭段先淘汰，包含超长活动任务已轮转的旧段；容量不足时实际时间范围会缩短。实例独立的监控 writer lock 保护当前段；SQLite 事务为每个打开段预留完整 8MiB，避免旧孤儿 collector 与新实例重叠时删除仍在写的文件或重复占用额度。这些锁从不作为业务存活或 server.lock 的依据。SQLite 采用 DELETE journal，主库限制到 catalog 预算的一半以下，为最坏回滚 journal 和收尾预留空间；不在主业务库增加表。索引耗尽时淘汰旧已结束摘要，无法继续则降级。导出不长期持有段 FD，慢读者不能无限保留被淘汰曲线。样本写入字节不是文件系统总写放大，原生进程 I/O 另列。

collector 使用当前解释器和源码根 cwd，新 session，`close_fds=True`，只传自己的两个通道 FD；环境采用小白名单，不携带业务租约、attempt、开发目录或机器凭证。worker 保持原有 registry/平台/轮次/generation/租约复验，仅多一个不可跨工具 exec 继承的阶段 FD。控制登记和阶段权限分开，工具环境移除监控通道变量，工具 pass_fds 仍只传原业务租约。

父服务每两秒对账活动及最近结束任务，collector 崩溃最多重启一次，前后观测段保留缺口，再次失败本次启动停用采集。磁盘满、通道丢失、原生失败和关闭超时只影响监控健康，不改变注册、分析、旧报告、调度及清理屏障。业务 owner 返回原收尾结果之后才停止 collector，最多等五秒；不向业务组发信号，不用 collector 证明业务退出，不取得或释放 `server.lock`。

macOS 父服务异常消失后，存活且有读取权限的 collector 只读观察已登记组，标 `orphan_unknown`，组不再可观察后结束；权限不足不是退出证明。collector 自身被 OS/管理器终止时只能尽力收尾。Linux systemd 生命周期不由这个 macOS 观察保证推导，Linux 实机及设备闭环仍需目标环境验收。

## 证据身份与回滚

PID、采样时刻、监控开关、随机阶段事件不写入 Build/Run、analysis inputs、commands.json、manifest 或 completion。Android `analyzer.py` 的真实埋点源码变化仍由原 `policy_sources` 纳入身份：首次分析会生成新的 independent/fixed/raw/formal 对象，旧对象保持可读和保留，需计入共存磁盘成本；不能用关闭监控恢复旧源码身份。未改 helper、覆盖算法或历史证明规则。

关闭配置后正常重启只停止采集；历史监控按其原有目录保留，不改覆盖证据。回滚到不认识监控节的旧代码前必须移除**整个** `memory_monitoring` 节，只改 enabled=false 不够。生产启用、停机、数据删除和发布由部署者安排；初次功能交付保持正式服务原状，后续仅按用户明确授权正常启用/重启。
