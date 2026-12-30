# Android 独立打包发行与维护切换

## 发行分工

构建提供方从 SDK 仓库运行 `build_tool/release.py`。交付完整的
`android-build-kit/1` 目录、可信摘要及使用说明。业务打包机只运行其中的
`coverage-debug`。构建工具的 Python 解析库只使用标准库，物料中没有服务端包、
分析 helper、JDK、SDK、宿主平台原生二进制或服务凭证。业务工程和所在 OS / CPU
对应的工具链由构建环境提供。服务端使用单独的配置和 helper 安装。

`android_materials` 的唯一维护源位于 SDK 的 `build_tool/android_materials`。
服务发行维护者在服务源码工作树运行以下命令，审查版本、完整文件集与摘要后
一同交付。没有 SDK 检出或服务外联网依赖的安装仍可导入这份固定发行件。
禁止在服务仓单独维护另一份实现。

```sh
python3 scripts/vendor_android_materials.py --install "$SDK/build_tool/android_materials"
python3 scripts/vendor_android_materials.py --source "$SDK/build_tool/android_materials"
python3 scripts/check_public_repository.py
```

服务的安装清单继续匹配服务配置指定的报告 helper 和对应源码。安装新的
分析组件时配套校验其来源、导出类、引擎 profile 和 JDK。构建侧 engine.json
证明本次插桩工具，二者摘要无需相等。报告类变更不要求用户重装构建组件。
同机和异机采用相同 HTTP 合同。macOS 和 Linux 均需匹配主机的 Java、
Python、Git 和 Android 工具链，两个角色的系统无需一致。

## 收件合同和历史原件

首次登记（含找回原件后的首次补登记）要求 manifest 2、build-chain 3、
class-index 2、source-index 2、source-scope 1。缺少 scope 或混搭旧索引会拒收。
这是现行生产工具已经输出的组合，无需重写合规旧原件。服务复核固定 profile、
派生 core、engine.json 的摘要声明及绑定插件清单的公开转换终点。多步转换须首尾匹配
真实字节，逐步连续，中间阶段有对应插件摘要或使用同一公开变换身份。服务也复核
compiler 来源、所属模块和根，跨模块借用需精确 SMAP 指向实际持有该来源的类。
安装摘要证明的是声明一致性，发行来源由提供方在受信渠道核对。

已登记的精确重放按原回执、manifest 和原件逐项验证，历史分析保留原索引读取。
无编译事实的模型不能产生编译证据。缺字段的未登记旧物料留作历史证据，
禁止修改版本、补造来源或用另一个 Build 接管。后续轮次及截止修复仍受原授权约束。

## 维护窗口前

1. 从旧服务匹配源码根获取 `OLD_POLICY`，保留输出及匹配的源码、版本和安装。
   这是已发布分类事实的原程序摘要，不能从新版本反推或猜测。
   ```sh
   python3 -c 'from ioscoverage.analysis.android.measurability import policy_identity; print(policy_identity())'
   ```
2. 盘点所有未归档 Android 轮次的 Build 和 Run。按 pending 的原 Build ID
   找回原始 manifest、未改签 APK、完整 bundle 及原轮次确认。在接收窗口关闭前
   用对应的原工具、原材料、原轮次补注册并 GET 复核，确认只提升匹配 Run。
   缺少原件时保留 pending 和原始回执，单列历史运维事项，现场切换由维护方另行决策。
   后续构建不得认领这些 Run。已归档或退役对象按原保留合同处理。
3. 对活动实例用 SQLite 在线备份并验证完整性，复制完整 data、analysis
   （含固定对象、分类、独立结果与正式结果）、配置、状态、匹配工具及 Git 固定对象。
   核实备份前后文件清单和数据库输入没有漂移。活跃写入时重新取样。
   副本使用独立端口、替代凭证和解析过的绝对路径，关闭同步、终态处理和清理。
   真实维护窗口另行授权，排空接收和分析，停服持锁前再取一致备份并验证可恢复性。
   不可只复制活动数据库主文件。
4. 用旧版本读回成功报告、文件详情、MR 引用和关联固定对象，记录所有原始字节摘要。
   检查容量可同时保留新结果、旧结果、未发布临时文件和完整回滚副本。

## 仅派生引用需要刷新

Build 和 Run 的线上合同未更改。新包提供 class/source 索引 2、
build-chain 3 和 source-scope 1。已登记历史包按其已验证的字节保留。
缺少 scope 的历史包只沿用原来经 completion 验证的分类上下文及其中的未知项，
不将它改签为新包，不补写缺失的编译证据。

抽取词法、来源范围代码改变了分类程序的真实 SHA。新版本从新键查找分类事实。
离线工具只在新程序键下追加内容寻址的上下文和索引，旧键留存。它不调度分析，
不改数据库、APK、bundle、manifest、Run 或历史结果。服务调用链不导入运维工具。
在停止的副本或已授权的维护窗口，从新服务根执行下列命令。
`RUNTIME` 为规范绝对路径。相对项目路径由正在执行的服务仓库解析。

```sh
python3 refresh_android_materials.py --runtime "$RUNTIME" --source-policy "$OLD_POLICY"
python3 refresh_android_materials.py --runtime "$RUNTIME" --source-policy "$OLD_POLICY" --apply
python3 refresh_android_materials.py --runtime "$RUNTIME" --source-policy "$OLD_POLICY" --apply
```

首条只盘点。工具独立扫描仍有未归档轮次的 Android Cycle 的 heads 目录。
引用按 Cycle、项目、Git、配置、策略和 variant 发现，跨轮次同一键只处理一次。
无 Build、新 head、额外 variant 和 model-only 覆盖的发现键均按实际 completion 读取。
不从 Build 列表推测当前模型，也不从 checkout 补录。写后比较完整目标集合并通过
正式发现入口读回，多 variant 在未指定目标时继续保持歧义。仅在恢复接收前执行刷新，
后续新版本自行发布的发现引用可能已经不同，不可再用旧计划覆盖。

核对 counts、pending 分组和新旧摘要。pending 会原样保留，
工具成功退出不代表已通过业务切换门禁。应用前验证原构件、Run、摘要回执、
配置、scope 及完成凭证。使用原有 staging、fsync、不可变绑定与读回机制。
相同输入重复执行必须一致。发生中断保持停服，核对输入未变再重跑。
原证据、策略或目标引用冲突时中止，调查或恢复完整备份。不可删除冲突文件绕过验证。
此命令限于同一分类合同的代码搬迁。缺少原上下文、项目规则改变或首次分类迁移
须另走原有维护流程。无需重建数据库。

## 验收和回滚

- 用服务匹配代码、发行件、helper 及运行配置核验所有旧报告、MR 读路径和源码详情。
  逐项对照原始文件与 completion 摘要。对不同提交或输入集合分别建基线。
- 在副本复验原请求重放、旧 APK 继续上传、新包先传 Run 再注册、同一轮次原新 Build
  独立计算和历史继承。相同输入核对分子、分母、逐行状态与继承证明。
  缺少证明时不宣称补注册完成。历史原件追索独立处理，证据冲突必须停止并调查。
- 真实切换另行授权后先恢复受控读取，通过检查后再开放接收。尚未开放写入时，
  回滚可恢复相匹配的完整快照及旧版本。已有新上传时，先停写、备份当前完整输入和
  新回执，保留新证据。用匹配旧代码在独立副本验证新增 Build 并按旧策略从已验证
  材料建立缺失的旧键，保留原 ID，逐项核验新旧 Run、报告与轮次。确认旧读者可消费
  当前全部证据后再切回。不能简单覆盖数据库或回退新增 Run，无法证明时维持停写。
