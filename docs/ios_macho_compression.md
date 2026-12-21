# iOS coverage Mach-O 透明压缩

这是文件系统表示优化：正常读取仍返回原 Mach-O 的全部字节，Build manifest、SHA/大小、UUID、数据库、Run、分析和退役合同不变。仅处理 manifest 选定的 `coverage_binary`（`main_executable` 或 `debug_dylib`），不压缩其他角色、Android 输入、profile、归档或历史备份。

## 新 Build 注册

在未跟踪的 `config/server.json` 中显式设置：

```json
{
  "schema_version": 1,
  "runtime_root": "../runtime_root",
  "ios_macho_compression": true
}
```

默认 `false`。开关由启动时固定，改变后须通过现有启停流程重启；关闭仅停止新转换，不自动恢复已经压缩的文件。注册先按原合同验证完整上传、Git 与 UUID，再在未发布 staging 中转换选定角色。仍使用现有 storage mutation lock 串行执行，没有新增 worker、定时器、并发或解压缓存。幂等注册不重新压缩已有文件，亦不改变 generation。

转换调用系统 `/usr/bin/bsdtar`：先创建单文件普通 tar，再以 `--hfsCompression` 提取到同卷私有目录。Python 哈希以 1 MiB 缓冲读取。确认 UF_COMPRESSED 生效、正常读取大小/SHA 相同、权限/uid/gid/mtime/其余 flags、ACL 和可见 xattr 内容一致，且文件分配量确实减少，才 fsync 并原子替换 staging 文件。完整字节相同也保证原 UUID 不变；LLVM 直接读取原路径，无应用层解压。

可见 xattr 的名称与原始值共用 64 KiB 预算：通过 Darwin 文件描述符接口读取 NUL 分隔的名称，逐项查询大小，确认剩余额度后才分配值缓冲，不解析 `ls` 文本、不捕获 `xattr -lx` 展开输出。含空格或换行的合法属性名同样受限；超限、枚举异常或读取期间长度变化则放弃优化。ACL 单独使用最多 64 KiB 的读取额度，避免其他元数据输出绕过限制。

正常关闭服务时，通过同一 storage mutation lock 等待已经进入的转换/发布结束，并关闭后续转换准入，然后才释放 runtime lease；不因 HTTP 请求线程是 daemon 而遗弃该转换。关闭等待可能包含正在执行的单文件转换，日常停机脚本超时也不会强杀或删除锁。

不支持的宿主/文件系统、工具失败/超时、元数据无法保留、压缩标记未生效或没有分配量收益时保留已验证的普通文件，并记录 skip 原因；不退回高内存 `ditto` 压缩或安装新库。源文件字节不符、输入不安全或转换期间源发生变化仍是硬错误，不能借优化绕过注册验证。文件系统写入/fsync/replace 异常沿用注册失败处理，不发布未完成的 Build。

压缩器在工具执行后的“跳过”与实际替换前都重新检查原件；注册层也在所有返回 skip 或异常回退的路径重新核对原件完整字节，不能把 skip 当作源仍然有效的证明。非 Darwin 或缺少工具时维护命令返回结构化 skip；平台不提供 `st_flags` 时按未压缩表示报告，不因此抛出未捕获异常。

每条工具命令超时 300 秒，固定 argv，不使用 shell；写入工具继承 runtime lock lease。临时材料正常结束即删除。硬中断可能留在 `data/.staging/.macho-compression-*`（注册转换则位于原 Build staging 内）；原件在原子替换前保留，替换后仍是已验证的相同字节。不要按名称批量删除未知 staging；按现有清理/退役证明处理，必要时离线核对准确归属。

## 存量压缩和恢复

维护命令只接受精确 Cycle/Build 身份，读取配置中的 runtime，不接受任意文件路径。**默认 dry-run，且检查和 apply 都要求独占 runtime lock**；运行服务/分析持有锁时直接拒绝，不主动停服务，不修改清理/退役状态。仅 ready、active round 的 iOS/LLVM Build 可处理，缺失或已退役输入不恢复、不补造。

```bash
python3 compress_ios_macho.py --cycle-id <cycle-uuid> --build-id <build-uuid>
python3 compress_ios_macho.py --cycle-id <cycle-uuid> --build-id <build-uuid> --apply
python3 compress_ios_macho.py --cycle-id <cycle-uuid> --build-id <build-uuid> --restore --apply
```

自定义部署须在上述命令添加 `--config /absolute/private/server.json`，与服务使用相同配置。省略时读取默认 `config/server.json`；显式配置错误不回退。检查、压缩及恢复均使用所选实例的 runtime 和锁。

每次只处理一份选定 Mach-O。命令核对 DB、manifest 和实际完整字节，拒绝路径软链接、文件硬链接及输入漂移，复用同一转换器并重新验证后原子替换。压缩/恢复均不写数据库，不改变文件路径和逻辑身份。恢复使用 `--nopreserveHFSCompression`，验证普通表示及完整字节后替换；重复压缩/恢复可安全跳过。JSON 输出包含状态/原因、逻辑大小和转换前后分配量；dry-run 不预测压缩率。

维护命令不能在运行中的服务上批量替换文件。安排维护时需正常停止所有 runtime 持有者，执行精确目标，核对报告后正常启动。开关部署与存量 apply 是独立动作，开发验收不会自动执行它们。

## 资源与验收边界

转换暂存需要一份约原文件大小的 tar 加压缩目标；恢复需要 tar 加普通目标，旧文件在替换前仍保留。空间不足或工具不支持时不删除原文件。目录分配量减少不等于卷实际释放，APFS 共享块、快照和备份仍可能持有数据。

工具转换内存、完整读取/LLVM 子进程内存、完整分析进程树内存分别验收。测试覆盖有效标记/完整读回、元数据、失败保留、幂等重放、锁冲突、恢复，以及真实生成 Mach-O/profile 的 fresh LLVM merge/export/diff/累计分析。受控 native fixture 不能替代真实大项目的新 Run 负载预算；宿主缓存未强制清除。采用时仍须按目标工作负载确认内存和延迟，不能用压缩率或转换器低 RSS 推断所有分析场景。
