# CodeCoverageServer HTTP API

实现定位从 [知识库入口](../knowledge/README.md) 开始；本文件继续作为 HTTP 路径、字段、状态码和错误码的事实源。

本服务是 [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub) 的 iOS / LLVM 与 Android / JaCoCo 共用服务端。协议版本按对象和端点区分：下文保留 iOS schema 1，Android Build/Run 使用 schema 2（见 [Android 协议](android_protocol.md)），MR 展示 schema 2 与正式 report schema 1 也是不同层次。

服务根地址为 `http://<Mac-LAN-IP>:8765`；当前局域网 IP 以启动脚本输出为准。`GET /health`、认证页和不含数据的报告 HTML 外壳公开；`GET /cycles/` 工作台 HTML 只供有效 Web Session 使用。Web 使用 HttpOnly Session，机器调用使用 Bearer Token。当 `config/server.json` 启用 `anonymous_read: true` 时，GitLab MR 扩展使用的只读接口（§5 报告摘要/文件明细、§6 MR 覆盖率解析）在可信内网放行无 Token 访问。

Cycle 的 `base_sha` 保留为首次提测审计字段；每个 Build 使用必填的 `git_sha`、`target_sha_at_build` 和 `merge_base_sha` 固化自己的比较快照。iOS 用 `coverage_binary` 固化唯一分析主体；Android 绑定 APK 与分析 bundle。两个 SDK 只调用 Run 与网络探针接口；Build 大文件由各自构建工具注册。

```text
Authorization: Bearer <token>
```

| 身份 | 允许接口 |
| --- | --- |
| developer Session | 注册/登录/退出、自己的 Cycle 列表、Web 提交过的已知 Cycle |
| admin Session | 全部 Cycle和提交账号、账号管理、analysis retry、cleanup |
| `<runtime_root>/state/operator_token` 操作员 Token | 全部兼容管理接口 |
| `<runtime_root>/state/packaging_token` packaging Token | 已知 Cycle GET/PATCH、Build POST/GET |
| `<runtime_root>/state/run_upload_token` 受限 SDK Run Token（iOS / Android） | `POST /api/v1/probes`、`POST /api/v1/runs` |

有效但 scope 不足的 Token返回 HTTP 403 `insufficient_scope`；无效 Token返回 HTTP 401 `invalid_token`，且有 Authorization 时绝不回退 Cookie。GitLab PAT 只由服务端读取固定 MR GET，不是 Coverage HTTP 凭证。`anonymous_read` 只放行不创建、不修改、不删除数据的只读接口，公网或不可信网络部署应保持为 `false`。

JSON 响应均为 UTF-8、`Cache-Control: no-store`。错误响应至少包含稳定的 `error` 代码和可读 `message`。客户端不应依赖 `message` 文案。

## 0. Web 账号与 Session

页面入口：`GET /login/` 默认显示登录表单，可切换为注册；已有有效 Web Session 临时跳转到 `/cycles/`。`GET /cycles/` 是登录后工作台，未登录时临时跳转到 `/login/`；机器 Bearer Token 不能代替浏览器 Session 访问。`/` 仍是 Safari probe 入口，报告页 `/cycles/<cycle_id>` 与插件只读 API 不受工作台页面门禁影响。页面和跳转均使用 `Cache-Control: no-store`。

账号接口：

```text
POST /api/v1/auth/register
POST /api/v1/auth/login
GET  /api/v1/auth/session
POST /api/v1/auth/logout

GET   /api/v1/admin/users
POST  /api/v1/admin/users
PATCH /api/v1/admin/users/<user_id>/status
POST  /api/v1/admin/users/<user_id>/reset-password
```

注册和登录只接受 `schema_version`、`username`、`password`；注册固定创建 developer，不能注入 role/status/id。用户名为 3～32 位受限 ASCII，大小写不敏感唯一；密码为 8～128 字符且 UTF-8 不超过 256 bytes。密码使用独立随机 salt 的 scrypt 摘要存储，不保存明文。

成功注册/登录设置 `ios_coverage_session` Cookie：`HttpOnly; SameSite=Strict; Path=/`，固定七天过期且不滑动。注册页收到成功响应后直接进入工作台，不再调用登录接口。原始 Session Token只进入 Set-Cookie；SQLite 仅保存 SHA-256。退出只撤销当前 Session 并返回默认登录页；停用或重置密码原子撤销该账号全部 Session。Session 写请求要求 JSON Content-Type 和严格同源 `Origin/Host`。

管理员创建账号的请求为 `schema_version + username + password + role`，role 仅为 developer/admin；状态修改为 `schema_version + status`，status 仅为 active/disabled；密码重置为 `schema_version + password`。operator Bearer 保留管理员兼容能力，其他机器 scope 无权管理账号。

## 1. Cycle

### 从 MR URL 创建或复用（推荐）

```bash
curl --fail-with-body \
  -X POST 'http://<Mac-LAN-IP>:8765/api/v1/cycles' \
  -H 'Authorization: Bearer <TOKEN>' \
  -H 'Content-Type: application/json' \
  --data '{
    "schema_version": 1,
    "mr_url": "https://git.example.com/mobile/example-app/merge_requests/42/diffs"
  }'
```

允许注册表内项目的 MR 详情、`/diffs`、`/commits` URL；query 和 fragment 会被忽略。仅接受 HTTPS、无 userinfo/端口且 host/project path 能唯一匹配 ProjectRegistry 的 URL。服务端从 `<runtime_root>/state/gitlab_api_token` 发起该项目固定只读 GET，调用方不能指定 API 主机、路径、方法或请求头。

新建返回 HTTP 201：

```json
{
  "status": "created",
  "cycle": {
    "id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
    "schema_version": 1,
    "project": "ExampleApp",
    "project_display_name": "Example App",
    "mr_iid": "42",
    "mr_url": "https://git.example.com/mobile/example-app/merge_requests/42",
    "target_branch": "master",
    "base_sha": "1111111111111111111111111111111111111111",
    "head_sha": "2222222222222222222222222222222222222222",
    "status": "active",
    "created_at": "2026-08-31T16:00:00+00:00",
    "updated_at": "2026-08-31T16:00:00+00:00",
    "build_count": 0,
    "run_count": 0
  }
}
```

同一 `project + mr_iid` 已存在时返回 HTTP 200，`status` 为 `reused`，并返回原 `cycle.id` 及其不可变审计字段。Web 用户响应另含 `submission_status: added|existing`；Cycle 创建/复用与提交关系写入同一事务。新建 Cycle 的 `project`、IID、canonical URL、目标分支、base/head SHA 均来自校验后的 GitLab MR。

常见稳定错误：

```json
{"error":"project_not_registered","message":"GitLab project is not registered"}
{"error":"gitlab_token_unavailable","message":"GitLab credential is unavailable"}
{"error":"gitlab_auth_failed","message":"GitLab credential was rejected"}
{"error":"mr_not_found","message":"merge request was not found"}
{"error":"mr_not_open","message":"merge request is not open for testing"}
{"error":"mr_diff_refs_not_ready","message":"merge request diff refs are not ready"}
```

GitLab 失败不会生成部分 Cycle，也不影响服务启动、Run 上传或既有报告。MR 查询只调用固定 GitLab GET，不执行 GitLab 写操作。Cycle 创建/复用成功后会排队后台仓库同步；独立同步 worker 可 fetch 已登记仓库的 source/target 与固定提交，仅写对象库和私有 refs，不执行 checkout 或修改工作区。详见 [仓库同步工作流](../knowledge/workflows/repository_sync.md)。

### 完整 Cycle JSON

脚本调用方也可以提交 `schema_version`、已注册的 `project`、可选 `mr_iid/mr_url`、`target_branch`、`base_sha`、`head_sha`。该入口每次创建新 Cycle；未知项目返回 `project_not_registered`。新 UI 和日常流程只使用 MR URL 入口。Git SHA 必须为完整 40 位 SHA-1 或 64 位 SHA-256。

服务端生成的 `cycle.id` 是稳定、不可变的 `cycle_id`。`base_sha` 同时受到 API 白名单和 SQLite trigger 保护，但它的语义是首次提测基准（`initial_base_sha`），只用于审计，不是所有后续 Build 永久共用的报告比较基准。

### 查询和更新 head

```bash
curl --fail-with-body \
  -H 'Authorization: Bearer <TOKEN>' \
  'http://<Mac-LAN-IP>:8765/api/v1/cycles'

curl --fail-with-body \
  -H 'Authorization: Bearer <TOKEN>' \
  'http://<Mac-LAN-IP>:8765/api/v1/cycles/<cycle_id>'

curl --fail-with-body \
  -X PATCH 'http://<Mac-LAN-IP>:8765/api/v1/cycles/<cycle_id>' \
  -H 'Authorization: Bearer <TOKEN>' \
  -H 'Content-Type: application/json' \
  --data '{"schema_version":1,"head_sha":"3333333333333333333333333333333333333333"}'
```

列表按 `updated_at`、`id` 从新到旧稳定排序。developer 只返回当前账号通过 Web 提交过的 Cycle且不泄露其他用户名；admin 返回全部 Cycle并附提交用户名；operator 保持全量兼容。历史无提交关系 Cycle只对 admin/operator 可枚举，developer 重新提交该 MR 后建立关系。packaging、run_upload 和 anonymous 不能列表或创建 Cycle。每项包含 `project`、展示用 `project_display_name`、MR 身份、`target_branch`、状态、时间及实时聚合的 `build_count`、`run_count`。

PATCH 只接受 `schema_version` 和 `head_sha`；携带 `base_sha`、`id` 或其他字段会返回 HTTP 400。

## 2. Build 注册

`POST /api/v1/builds` 接受以下 multipart 字段：

- 文本字段 `manifest`：下面的 JSON 对象；
- 必需文件字段 `main_executable`：精确主程序，上传文件名必须与 manifest 的安全 basename 一致；
- 必需文件字段 `dsym`：该 Build 精确 dSYM 的 ZIP，上传文件名必须与 manifest 一致并以 `.zip` 结尾；
- 条件可选文件字段 `debug_dylib`：仅在真实产物存在且 manifest 同时声明时上传，文件名必须与 descriptor 一致。

未知或重复字段会被拒绝。manifest 的 `artifacts`、`macho_uuids` 与 multipart 必须描述完全相同的产物集合。不存在的 dylib 不得传空值、占位数据、主程序复制品或伪造描述。

Debug Archive 的 manifest 示例（无 debug dylib）：

```json
{
  "schema_version": 1,
  "build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
  "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
  "git_sha": "2222222222222222222222222222222222222222",
  "target_sha_at_build": "3333333333333333333333333333333333333333",
  "merge_base_sha": "1111111111111111111111111111111111111111",
  "coverage_binary": "main_executable",
  "bundle_id": "com.example.product",
  "app_version": "1.0.0",
  "bundle_version": "100",
  "xcode_version": "26.3",
  "swift_version": "6.2",
  "macho_uuids": {
    "main_executable": ["269a5d10-032b-47b3-948a-738f3c1f0112"],
    "dsym": ["269a5d10-032b-47b3-948a-738f3c1f0112"]
  },
  "artifacts": {
    "main_executable": {
      "filename": "ExampleApp",
      "size": 123456,
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    },
    "dsym": {
      "filename": "ExampleApp.app.dSYM.zip",
      "archive_format": "zip",
      "size": 345678,
      "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
    }
  }
}
```

`coverage_binary` 合法值只有：

- `main_executable`：后续 `llvm-cov` 只使用主程序作为分析主体。`debug_dylib` 可以不存在；如果确实存在，可以同时加入 `artifacts`、`macho_uuids` 和 multipart 保存，但不会改变分析主体。
- `debug_dylib`：后续 `llvm-cov` 只使用该逻辑角色对应的真实 dylib 作为分析主体。此时 manifest 和 multipart 都必须包含真实 dylib；主程序仍然必需。

普通 Debug Build 使用第二种形态：在上例中把 `coverage_binary` 改为 `debug_dylib`，并在 `artifacts` 与 `macho_uuids` 增加同名 `debug_dylib` 项，同时上传该文件。dSYM UUID 集合必须覆盖被选择分析主体的全部 Mach-O UUID。

三个 Git 字段的固定语义：

- `git_sha`：实际构建个人分支安装包的 head；
- `target_sha_at_build`：Archive 开始前，将 Cycle 的 `target_branch` 解析得到的目标分支 tip；
- `merge_base_sha`：同一时刻执行 `git merge-base <target_sha_at_build> <git_sha>` 的结果。

三个值随 Build manifest 一起不可变。目标分支在打包后推进，不得更新旧 Build manifest，也不得改变旧 Build 报告；后续只显示目标分支已推进的状态。个人分支同步目标分支后必须注册新 Build。

UUID 字段是数组，以支持多架构 Mach-O。每个产物的 `size` 和 `sha256` 必须对应实际上传字节。服务端使用 Xcode 26.3 `dwarfdump --uuid` 检查主程序和可选 dylib；dSYM ZIP 在受限临时目录中逐项安全解压，拒绝绝对路径、`..`、反斜杠、符号链接、特殊文件、重复目标、加密项和超限展开内容，再从实际 DWARF 文件提取 UUID。声明 UUID 必须与实际文件完全一致，且 `coverage_binary` 的 UUID 必须全部存在于 dSYM UUID 集合中。临时目录无论成功或失败都会清理。

`git_sha`、`target_sha_at_build` 和 `merge_base_sha` 都必须是完整 Git SHA。服务端经 `Build.cycle_id -> Cycle.project -> ProjectRegistry` 选择可信仓库，确认三个 commit object 存在并核对声明的 merge-base；manifest/HTTP 不接受仓库路径或 Git 命令。`bundle_id` 必须精确属于该项目的 `allowed_bundle_ids`。

稳定失败规则：

- 必填 Build 字段缺失：HTTP 400 `missing_build_field`；
- 任一 Git commit object 不存在：启用服务端仓库同步时，先在存储锁外请求一次 MR source/target 与固定 SHA 同步，再用原 manifest/文件流重试注册一次；同步失败或等待超时返回安全的 HTTP 503（如 `repository_sync_failed`、`repository_sync_timeout` 或对应 GitLab 错误码），不发布 Build。未装配同步服务，或重试后仍缺少对象：HTTP 422 `git_object_not_found`；
- 两个提交无法得到 merge-base：HTTP 422 `merge_base_unavailable`；
- 声明值与实际 merge-base 不一致：HTTP 422 `merge_base_mismatch`；
- multipart 与 manifest 产物集合不一致：HTTP 400 `artifact_set_mismatch`；
- Mach-O/dSYM UUID 无法读取或与声明不一致：HTTP 422 `artifact_uuid_unreadable` / `artifact_uuid_mismatch` / `dsym_uuid_unreadable`；
- 分析主体 UUID 不在 dSYM 中：HTTP 422 `coverage_binary_dsym_uuid_mismatch`；
- dSYM ZIP 无效或不安全：HTTP 422 `invalid_dsym_zip` / `unsafe_dsym_zip`；
- 同一 `build_id` 对应不同 manifest（包括 `coverage_binary`、产物集合或任一比较快照字段变化）：HTTP 409 `build_id_conflict`。

请求示例：

```bash
curl --fail-with-body \
  -X POST 'http://<Mac-LAN-IP>:8765/api/v1/builds' \
  -H 'Authorization: Bearer <TOKEN>' \
  --form 'manifest=<build_manifest.json' \
  --form 'main_executable=@/path/to/DemoApp;filename=DemoApp' \
  --form 'dsym=@/path/to/DemoApp.app.dSYM.zip;filename=DemoApp.app.dSYM.zip'
```

只有真实存在并在 manifest 声明时，才附加：

```bash
--form 'debug_dylib=@/path/to/DemoApp.debug.dylib;filename=DemoApp.debug.dylib'
```

首次成功为 HTTP 201；相同 `build_id` 和相同 manifest 重传为 HTTP 200：

```json
{
  "status": "registered",
  "build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
  "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
  "artifact_state": "ready",
  "pending_runs_promoted": 0,
  "idempotent_replay": false
}
```

相同 `build_id` 但 manifest 不同返回 HTTP 409 `build_id_conflict`。三个 Git 字段、`coverage_binary` 或实际产物集合任一不同都不能用重传修改。可用 `GET /api/v1/builds/<build_id>` 查询完整 manifest、固定比较快照、工具链、实际 UUID 和 SHA。无 dylib 的 Archive 查询示例：

```json
{
  "build": {
    "id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
    "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
    "schema_version": 1,
    "git_sha": "2222222222222222222222222222222222222222",
    "target_sha_at_build": "3333333333333333333333333333333333333333",
    "merge_base_sha": "1111111111111111111111111111111111111111",
    "coverage_binary": "main_executable",
    "bundle_id": "com.example.DemoApp",
    "app_version": "1.0.0",
    "bundle_version": "100",
    "xcode_version": "26.3",
    "swift_version": "6.2",
    "artifact_state": "ready",
    "manifest_sha256": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
    "main_executable_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "main_executable_size": 123456,
    "dsym_sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
    "dsym_size": 345678,
    "main_executable_uuids": ["269a5d10-032b-47b3-948a-738f3c1f0112"],
    "dsym_uuids": ["269a5d10-032b-47b3-948a-738f3c1f0112"],
    "artifacts": {
      "main_executable": {
        "filename": "DemoApp",
        "size": 123456,
        "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
      },
      "dsym": {
        "filename": "DemoApp.app.dSYM.zip",
        "archive_format": "zip",
        "size": 345678,
        "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
      }
    },
    "macho_uuids": {
      "main_executable": ["269a5d10-032b-47b3-948a-738f3c1f0112"],
      "dsym": ["269a5d10-032b-47b3-948a-738f3c1f0112"]
    },
    "manifest": {
      "schema_version": 1,
      "build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
      "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
      "git_sha": "2222222222222222222222222222222222222222",
      "target_sha_at_build": "3333333333333333333333333333333333333333",
      "merge_base_sha": "1111111111111111111111111111111111111111",
      "coverage_binary": "main_executable",
      "bundle_id": "com.example.DemoApp",
      "app_version": "1.0.0",
      "bundle_version": "100",
      "xcode_version": "26.3",
      "swift_version": "6.2",
      "macho_uuids": {
        "main_executable": ["269a5d10-032b-47b3-948a-738f3c1f0112"],
        "dsym": ["269a5d10-032b-47b3-948a-738f3c1f0112"]
      },
      "artifacts": {
        "main_executable": {
          "filename": "DemoApp",
          "size": 123456,
          "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        },
        "dsym": {
          "filename": "DemoApp.app.dSYM.zip",
          "archive_format": "zip",
          "size": 345678,
          "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
        }
      }
    },
    "pending_runs_promoted": 0,
    "created_at": "2026-09-01T03:00:00+00:00"
  }
}
```

示例展示了版本、工具链、实际产物集合、manifest SHA、时间和 pending Run 提升数量。未上传 dylib 时，`artifacts`、`macho_uuids` 及顶层字段均不伪造 dylib 信息。

## 3. Run 上传

Run 路径、multipart 字段、metadata schema、状态码、成功响应和幂等规则独立于后台分析。iPhone 只上传 Run metadata、raw 或 indexed profile 和 SHA-256，不上传 Build 大文件，也不调用分析接口。

`POST /api/v1/runs` 必须恰好包含：文本 `metadata`、文本 `sha256`、文件 `profile`。raw 文件名必须是 `<run_id>.profraw`；显式 indexed 合并对象必须是 `<run_id>.profdata`，不接受客户端路径。

### Run 请求体压缩

新 SDK 在所有网络环境下统一对完整 multipart 请求体使用 gzip（单 member），设置 `Content-Encoding: gzip`，`Content-Length` 为编码后的请求体长度。三个字段和 boundary 不变，解压后的文件名必须匹配显式格式；SHA-256 与成功响应 `size` 始终针对实际 profile payload，gzip / identity 表示不影响 Run 幂等身份。

当前只有本机服务端，先更新服务端再更新 SDK；不增加 `/health` 能力协商或旧服务降级。服务端继续接收未设置编码或 identity 的现有客户端请求，新 SDK 压缩失败则保留原始数据并停止本批，不发送未压缩请求。

Run 鉴权后才读取/解码请求。编码体和解码后整个 multipart 均限制为 `max_run_bytes + 1 MiB`，profile 本身仍受 `max_run_bytes` 限制。服务端增量解压到临时文件并限制每次输出分配；截断、CRC 错误、拼接 member 和尾随垃圾均拒绝，不持久化成功 Run。Transfer-Encoding、重复长度与编码链不被接受。Build/probe 路由不开放 gzip。

- HTTP 415 `unsupported_content_encoding`：编码不支持；客户端保留为可重试并停止本批。
- HTTP 400 `invalid_compressed_body`：gzip 损坏或不完整；客户端保留为可重试并停止本批，不自动降级或重试。
- HTTP 400 `incomplete_request`：声明长度的请求体未完整到达；允许使用原 Run 身份有限重试。
- HTTP 413 `request_too_large`：编码体或解码后的 multipart 超限；原 profile 超限仍为 `file_too_large`。

metadata 的稳定 schema：

```json
{
  "schema_version": 1,
  "run_id": "384212e0-7449-4ab7-813c-13dda5fd89ee",
  "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
  "build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
  "device_id": "4634f017-bfb4-4331-aa7c-d3ed453a3c36",
  "process_id": 4321,
  "launch_id": "bc26e845-d773-40ec-b328-a14263e47c30",
  "captured_at": "2026-08-31T16:20:00+08:00",
  "app_state": "active",
  "trigger_reason": "user_upload"
}
```

除 `app_state` 和 `trigger_reason` 可省略外，其余字段必填。所有 ID 都是 UUID；`process_id` 是正整数；`captured_at` 必须包含时区。请求示例：

```bash
PROFILE_SHA256="$(shasum -a 256 '<run_id>.profraw' | awk '{print $1}')"

curl --fail-with-body \
  -X POST 'http://<Mac-LAN-IP>:8765/api/v1/runs' \
  -H 'Authorization: Bearer <TOKEN>' \
  --form 'metadata=<run_metadata.json' \
  --form "sha256=${PROFILE_SHA256}" \
  --form 'profile=@<run_id>.profraw;filename=<run_id>.profraw'
```

已注册 Build 的首次上传返回 HTTP 201：

```json
{
  "status": "accepted",
  "run_id": "384212e0-7449-4ab7-813c-13dda5fd89ee",
  "cycle_id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b",
  "build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
  "sha256": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
  "size": 456789,
  "received_at": "2026-08-31T08:20:04+00:00",
  "run_state": "uploaded",
  "build_registered": true,
  "analyzable": true,
  "idempotent_replay": false
}
```

Build 未注册时，完整文件仍持久化，返回 HTTP 202、`run_state: pending_build`、`build_registered: false`、`analyzable: false`。以后注册同一 Cycle 的 Build 时自动提升。只有实际提升数量大于 0 时才请求后台分析；仍为 pending 的 Run 不触发。

相同 `run_id`、相同规范化 metadata、相同 Cycle/Build 和相同 profile SHA 重传返回 HTTP 200，且 `idempotent_replay: true`。JSON 空白和对象 key 顺序不影响 fingerprint；字段值变化会导致 HTTP 409 `run_id_conflict`。同一 `build_id` 已注册在其他 Cycle 时返回 HTTP 400 `build_cycle_mismatch`。

首次成功保存且已经 `uploaded/analyzable` 的 Run 会在持久化提交后请求该 Cycle 的后台分析。HTTP 成功只表示 Run 文件和 SQLite 已安全提交，不等待 LLVM；后台失败也不会反向把 Run 改成失败。完全幂等重放不会重复触发。iOS 继续按原响应完成本地上传队列，不需要解析分析状态。

### Indexed 合并对象（schema 1 可选扩展）

原 raw metadata 不增加字段，原 fingerprint 不变。`profile_format` 缺省或 `raw` 使用原始协议；`indexed` 表示一个独立的客户端合并上传对象，其顶层 `run_id` 必须是新身份，`launch_id/process_id/captured_at` 表示创建该对象的进程上下文和时间，`trigger_reason` 必须是 `cross_launch_merge`。

indexed metadata 必须包含：

```json
{
  "profile_format": "indexed",
  "aggregation": {
    "schema_version": 1,
    "merger_version": "llvm-20.1.8/cck-1",
    "sources": [
      {
        "run_id": "11111111-1111-4111-8111-111111111111",
        "launch_id": "22222222-2222-4222-8222-222222222222",
        "process_id": 123,
        "captured_at": "2026-01-01T00:00:00Z",
        "size": 344,
        "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "metadata_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "capture_sequence": 1
      },
      {
        "run_id": "33333333-3333-4333-8333-333333333333",
        "launch_id": "44444444-4444-4444-8444-444444444444",
        "process_id": 456,
        "captured_at": "2026-01-02T00:00:00Z",
        "size": 344,
        "sha256": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
        "metadata_sha256": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
        "capture_sequence": 1
      }
    ]
  }
}
```

此片段补充前述全部顶层 Run 必填身份字段。sources 必须为 2–64 个实际原始输入，按规范小写 Run UUID 升序、ID 唯一、不等于对象自身 ID，并至少包含两个启动。所有来源继承外层 Cycle/Build/device，不允许携带另一组身份或路径字段。source 的 process_id/size、可选 capture_sequence 为正的 64 位范围整数；时间带时区；SHA 为小写 64 位 hex。merger_version 为非空且 UTF-8 不超过 128 字节。整个 canonical metadata 不超过 64 KiB；multipart 文本原限制不变。raw 不允许 aggregation。无效声明/格式/文件名为 HTTP 400（`invalid_metadata` / `unknown_field` / `invalid_profile_filename`），不创建成功 Run。

完整 metadata fingerprint（含有序 sources）使用 UTF-8、对象 key 排序、紧凑分隔符、非 ASCII 不转义的 JSON。source 的 metadata_sha256 使用原始 Run metadata 的同一算法，不包含本地 capture_sequence。字段缺省与显式存在不同，数组顺序参与身份。Swift/Python 固定样例验证跨语言一致性。

indexed 文件必须有 indexed profile header；完整 LLVM 可读性仍由异步分析检查。服务端不能仅凭来源 SHA 证明合并内容等价。SDK 必须通过格式矩阵及发布前逐 region/行/分支等价门槛，不能把 HTTP 持久接收当作等价性证明。

indexed 的成功响应在原字段上额外回显 `profile_format: "indexed"` 与 `metadata_sha256`（规范化的完整 metadata SHA）。`sha256/size` 为该 indexed payload 的身份；gzip 字节数不是 payload size。只有全部严格回显匹配且本地接收凭据耐久提交后，SDK 才能派生来源义务完成，原始 Run 不因此成为直接 uploaded。200/201/202 语义保持不变。

一对象一 Run，扩展存入既有 metadata_json，不新增来源表或 schema 迁移。同 ID 改变格式、来源或内容仍为 409；同来源允许出现在不同对象或原 Run 中。下一次主动上传重新组合来源时必须新建对象 ID。raw/indexed/同 Build retained baseline 由同 Build LLVM 合并，跨 Build、历史继承和分母规则不变。

服务端固定定位 `payload.profraw` / `payload.profdata`。retained evidence 继续绑定实际接收对象的 Run ID、metadata SHA、payload SHA/size；清理只删除完成保护证明的实际输入。aggregation 声明不创建来源 Run、不扩大删除授权，也不能代替缺失 payload 的 retained 证明。清理后的相同对象重放仍验证提交字节，并要求原实际对象的 retained evidence。

## 4. 客户端响应处理规则

iOS 上传客户端应按以下规则实现：

1. 仅把 HTTP 200/201/202 且 `status == "accepted"` 的响应视为服务端已持久接收。
2. 必须核对响应的 `run_id`、`build_id`、`cycle_id`、`sha256`、`size` 均与本地记录一致；任何一项不一致都不能标记本地记录已上传。
3. indexed 还必须核对 `profile_format == "indexed"` 和完整 canonical `metadata_sha256`；来源凭据提交成功前不能完成任何来源义务。HTTP 202 表示服务器已安全保存，但 Build 待注册；本地上传队列可结束该 Run 的网络重试，同时 UI 应提示 Build 未注册。
4. 网络错误、超时和 5xx 可以用原 metadata 和原 profile 有限重试；不得重新生成 `run_id`。
5. 编码类拒绝按上节保留原始 Run 并停止本批；HTTP 401/403 停止本轮上传并提示 Token；HTTP 409 是永久身份冲突；HTTP 413 是大小配置问题；HTTP 422 表示 size/SHA、Build Git 快照、UUID 或 dSYM ZIP 校验失败，按稳定 `error` 代码处理。
6. multipart 字段名和 JSON 字段必须严格使用本文件 schema；服务端会拒绝重复、多余和拼错字段。

## 5. 独立分析状态接口

以下接口供 admin Session或 operator 管理；iOS Run 和 packaging Token返回 403：

```text
GET  /api/v1/cycles/<cycle_id>/analysis
POST /api/v1/cycles/<cycle_id>/analysis/retry
```

GET 对从未请求分析的已知 Cycle 返回 HTTP 200 和显式 `idle`；queued、running、failed 时仍保留上一次成功引用：

响应另有 `display_status`，默认等于 `status`。只有分析引擎完成本轮全部独立 Build 校验、分析和发布后，以 `error.stage: input_readiness` 返回缺少当前 Build/有效 Run 的错误时，才分别显示 `waiting_build` / `waiting_runs`。按最新就绪且精确匹配 head 的 Build 判断，不回退到旧提交或同提交较早的包。任一独立执行失败必须保留 Failed；LLVM 保留其他成功发布结果并以 `independent_build` 返回实际错误码，Android 按自身执行错误传播。手动重试与 Run 触发使用同一规则，不依赖 latest_run_id 或 LLVM/JaCoCo 证据目录猜测成功。历史 `build_selection` 记录无法证明本轮全部成功，保持 Failed，需正常新输入或显式重试重新建立结果。idle/succeeded/queued/running 不改写。显示读取不修改持久化状态、错误、报告或 generation；已确认等待的状态在注册新 Build 后可转为等待数据，无需再分析。Cycle `mr-presentation` 摘要的 `analysis` 同样提供此字段，扩展 POST 协议保持不变。

```json
{
  "cycle_id": "<cycle_id>",
  "status": "succeeded",
  "display_status": "succeeded",
  "requested_generation": 1,
  "completed_generation": 1,
  "attempt_count": 1,
  "last_trigger": "manual_retry",
  "latest_run_id": null,
  "current_build_id": "<build_id>",
  "orchestration_input_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "cycle_input_set_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "latest_success": {
    "generation": 1,
    "current_build_id": "<build_id>",
    "orchestration_input_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "cycle_input_set_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "summary": {
      "changed_new_side": 2960,
      "measurable": 1577,
      "covered": 955,
      "uncovered": 622,
      "not_measurable": 1383,
      "unknown": 0,
      "deleted_excluded": 8,
      "inherited": 420,
      "covered_with_inherited_evidence": 420,
      "changed_line_coverage_percent": 60.5580215599239
    }
  },
  "error": null
}
```

retry 必须是无请求体 POST，成功入队返回 HTTP 202 和当前状态文档；它不接受 Build、Run、Git SHA、仓库、命令或输出路径。queued/running 时 retry 只增加 generation，由同一个 worker 合并执行，不启动并发分析。未知 Cycle 返回 HTTP 404 `cycle_not_found`；非空请求体返回 HTTP 400 `request_body_not_allowed`。

状态响应不包含 Token、Mach-O 路径、命令输出或内部绝对输出路径。完整 generation、失败保留和服务重启恢复规则见 [后台自动分析](automatic_analysis.md)。

服务还提供只读报告接口：

```text
GET /api/v1/cycles/<cycle_id>/report
GET /api/v1/cycles/<cycle_id>/report/files/<file_id>
```

默认要求任一有效平台身份；`anonymous_read: true` 时在可信内网放行无凭证访问。`file_id` 是服务端签发的仓库相对路径 SHA-256，不接受路径、Git SHA、Build、Run、命令或输出目录。HTML 入口 `GET /cycles/<cycle_id>` 不携带报告数据，页面通过同源 Session 或启用的匿名只读边界调用上述接口，不读取机器 Token。完整字段和安全边界见 [本地覆盖率报告页](coverage_report_ui.md)。

## 6. GitLab MR Coverage 只读解析

浏览器扩展将一个已注册项目的 MR 页面 URL 解析为当前 GitLab diff 与 latest success 报告之间的可信关系。该接口只读：默认要求任一有效平台身份；`anonymous_read: true` 时在可信内网放行无 Token 访问（GitLab MR 扩展零配置场景）：

### MR 展示协议 schema 2

可执行验收入口与 P01～P20 测试映射见 [MR 展示验证](mr_presentation_validation.md)。

同一个只读 resolver POST 支持显式 `schema_version: 2`，请求摘要时必须恰好包含 `schema_version`、`mr_url`、`page_version`。`page_version` 是页面激活 latest diff 链接中的十进制 `diff_id` 字符串（1～19 位），不是客户端提供的 SHA。服务端只读查询注册项目 MR 的 `versions?per_page=1`，验证该 ID 及其 base/start/head 与当前 MR 一致。旧页面或历史 diff 不可套用最新结果。

响应保留下面 schema-1 文档中的 `mr/cycle/analysis/report` 来源信息，但 `schema_version` 为 2，另有 `page_version`、`presentation_id` 和 `projection`。`report` 始终描述正式构建报告；实际 MR 数量与文件列表来自 `projection: {strict_match, summary, files}`。无报告时两项新结果为 null；版本不符返回 `page_version_unverified`、`can_annotate:false`、空投影。必要 Git 数据失败返回有界错误，不伪造全红。当前源码或行位置无法确认时，该行显示 Unknown。历史映射或证据异常只影响对应来源。已确认的当前待测行缺少适用的完整或部分命中时按 Uncovered 计入分母。

`strict_match:true` 表示三 SHA 匹配且投影的行分类与正式报告一致。正式报告已纳入的历史 Build 证据、适用的独立证据和保留状态都会参与同一份投影，分类发生变化时返回 `strict_match:false`。为兼容已有 schema-2 扩展，非严格匹配的 POST 响应只提供 `changed_new_side/covered/uncovered/not_measurable/unknown` 分类数量，摘要与文件描述均保持 `measurable:0`、`changed_line_coverage_percent:null`，文件详情的 `file` 与摘要一致。旧报告百分比不得作为 MR 百分比展示。Cycle GET 入口的百分比规则见下文。

详情请求在同一摘要请求的三个字段外增加 `presentation_id` 和 `file_id`，两者均为服务端签发的 64 位小写十六进制身份。详情响应为 `{schema_version:2, presentation_id, page_version, cycle_id, mr_iid, generation, file, lines}`。行含 `new_line_number/state/coverage_source/regions`，绿色可附 `evidence:{build_id,git_sha,input_set_sha256,export_sha256,reported_at?}`（可用时提供来源分析的报告时间，独立证据不冒用旧正式报告时间）。未覆盖行可选带 `partially_covered: true`，界面显示「部分覆盖」，使用相同的未覆盖分母和筛选。仅由精简结论恢复时，绿行可仅带 `historical_inheritance` 来源类别。同一逻辑输入只执行一份并发计算，签发的 presentation ID 同时绑定完整结果内容。瞬时数据故障在 15 秒后可重算，恢复后的不同内容使用新 ID，旧 ID 的摘要/详情保持一致。缓存最多保留八份不可变投影，失效返回 HTTP 409 `presentation_expired`，客户端须重新解析，不能退回旧行号。

身份包含目标完整三 SHA、页面版本、注册项目/MR/Cycle、正式报告 generation、Build、orchestration、input-set hash 、尚未纳入正式报告的独立 Build 证据引用以及精简行结论版本。缺失或未测试当前 Build 时，后台仍可发布旧 Build 的成功独立分析引用；此时正式分析保持失败及旧成功报告，MR 可使用新引用更新适用行。客户端还须对照实际行 `data-position` 的三 SHA、路径和新侧行号；不能仅相信服务器最新版本或相同 generation。异步授权、详情缓存和渲染必须使用 presentation ID。

schema 2 直接验证收到的状态组合：不支持的 MR 状态、MR 不存在、无成功报告或版本无法确认时不能授权标注；`opened`、`closed`、`merged` 均支持只读查询，关闭或合并本身不会禁止标注，仍须满足成功报告与版本校验要求。pending/failed 元数据与状态必须一致，有有效证据时仍可标注并继续轮询。

schema 1 的请求、严格匹配和 `stale_diff` 行为保持不变。新扩展发送 schema 2；旧服务拒绝时失败关闭，不降级套用旧报告。旧扩展的 schema-1 严格校验继续有效。正式 `/report`、`/report/files/…` 接口语义不变；Cycle 页面改用下述最新 MR 投影读取入口。

正式单 Build diff/Cycle 分析与 MR 展示共用不可执行分类规则，将以下已确认非执行内容归为 `not_measurable`，排除出可测分母；MR 展示的分类不要求已有匹配 Build：

- 配置/项目数据：`.plist`、`.json`、`.xcconfig`、entitlements/privacy、Xcode 与依赖元数据、已有 Markdown/本地化格式。
- 资源数据：asset catalog 的 JSON 清单、图片/SVG/PDF、字体、音视频、界面 `.xib/.storyboard`、数据模型及已登记的文本数据格式；二进制 diff 没有逐行分母。完整匹配列表由 `analysis/mapping/file_classification.py` 维护，资源目录中的可执行脚本/Swift/Metal 等不会仅因目录名而被排除。
- Swift/C-family 源码：纯注释、空白、独立结构分隔符、导入与编译指令、已证明的纯类型/声明及跨行签名。分析使用完整固定 Git 源码和字符串/正则字面量上下文。

包含运行时初始化、默认参数求值、构造函数执行、VLA 长度求值、单目转换表达式、内联函数体、立即调用闭包、switch 分支或其他可执行内容的行继续按覆盖证据判定；声明后同一物理行仍有语句时不得仅凭声明前缀排除。C 行拼接先按逻辑源码识别，再映射回原物理行号；多行 Objective-C selector、Swift 关联值类型、换行返回类型及合法枚举原始值按其声明上下文识别。无法证明的语法不会猜测排除。严格匹配 Build 的 MR 展示采用相同排除规则，摘要与文件详情同口径；正式存档报告保持不可变。

### Cycle 页面的最新 MR diff

```text
GET /api/v1/cycles/<cycle_id>/mr-presentation
GET /api/v1/cycles/<cycle_id>/mr-presentation?page_version=<id>&presentation_id=<sha256>&file_id=<sha256>
```

鉴权沿用 report 的只读边界（`anonymous_read=true` 时允许匿名，否则要求有效身份；无效 Bearer 始终拒绝）。摘要请求不接受 query；详情必须恰好提供上述三个参数各一次。Cycle 关联的 MR URL 由服务端读取，浏览器不能指定 Git SHA、MR URL、仓库或文件路径。

有成功报告的 Cycle MR 摘要另含 `projection.updated_at`：该不可变展示所纳入的正式报告及成功加载的 Build 证据中，最新的有效完成时间；独立 Build 分析完成可推进此时间，而不推进 `report.updated_at` 或正式报告 generation。它表示覆盖证据更新，不表示当前提交已构建或覆盖率发生变化。错误/缺失证据、失败任务结束、上传接收和轮询时间不参与。无有效时间时为 null；diff-only 不提供证据时间。页面顶部显示此时间，正式报告时间保留在 Build 信息中；扩展 POST 响应字段不变。

摘要返回与 schema 2 相同的投影形状；Cycle GET 保留当前 MR 比例，扩展 POST 的非严格匹配摘要与详情在输出边界保持旧版分类口径，转换只作用于请求副本。Cycle 网页在共享基础投影上附加人工标注，并签发独立的展示 ID。服务端发现最新 GitLab diff ID，并验证其完整三 SHA 与当前 MR 一致后，复用现有投影和缓存。详情按同一 Cycle 和已签发的不可变身份读取；过期返回 `presentation_expired`，必须重新取摘要。映射行额外提供固定目标提交的 `source_text`，源码不可读时保持 unknown。正式报告内容、时间、百分比和编译分母不随此读取改变；有成功报告的 MR 投影按当前 `covered / (covered + uncovered)` 计算百分比，分母为 0 时为 null。没有关联 MR 的历史 Cycle 返回 `status:build_report`、空 MR/投影 ID 和正式报告投影，其详情继续使用原 report/file API。Cycle 浏览器遇到不支持的 MR 状态、无法验证的 MR 版本或 GitLab/网络故障时，也会独立调用正式 `/report` 与 file API 保留构建报告浏览，并明确标注当前不是最新 MR diff；该浏览器回退不改变 MR resolver 的拒绝标注语义或正式报告口径。

Cycle GET 入口在 MR 有效但尚无成功构建报告时，可返回 `status: "diff_only"`、`report: null`、`build_count`、`notice` 和已验证的不可变 `projection/presentation_id/page_version`。此时复用固定 Git 投影但不提供任何构建证据；已知不可插桩文件为 `not_measurable`，其他可读变更行无命中证据，覆盖率为 null。浏览器提示“尚无构建包”或“尚无成功构建报告”，文件详情仍携带签发的同一组身份。正式 `/report` 继续返回 `report_not_available`；扩展 POST 的 schema 1/2 仍要求成功报告，不受此 Cycle 页面能力扩展影响。

Cycle 当前 MR 的 `projection.summary.partially_covered` 是整数，统计具有适用命中证据且仍为 `uncovered` 的行。网页在 Uncovered 卡片显示此子计数，行详情显示「部分覆盖」，「只看未覆盖代码」包含该行。部分覆盖行没有新增人工不可达的资格。覆盖率仍按 `covered / (covered + uncovered)` 计算。
iOS 的逐行投影使用有效 LLVM 计数校正外层区域产生的旧部分命中。已证实的整行零命中仍为 `uncovered`，并按现有条件确定人工标注资格。旧精简 `partial` 在缺少重算证据时沿用。 [iOS MR 逐行覆盖判定](ios_mr_llvm_line_counts.md)


### 当前 MR 行的不可达（人工）标注

```text
POST /api/v1/cycles/<cycle_id>/mr-line-marks
Content-Type: application/json
```

请求使用 Web Session 和同源 `Origin/Host`。同一 Cycle 的提交者及管理员可标记和撤销共享标注。该接口以当前投影校验变更行、固定源码及覆盖证据。新增标注要求当前行可测量且零命中。行身份暂无法核对时，页面暂缓显示原标注并继续展示基础覆盖。等待期间创建的标注若在身份核对后证实指向同一行，以用户后续的标注或撤销为准。

请求包含 `action`（`mark` 或 `revoke`）、`page_version`、`presentation_id`、`file_id`、正整数新侧行号 `line`。撤销还必须提供行详情返回的 `annotation_id`。成功返回 HTTP 200 和 `{annotation_id, marked}`。相同创建请求在原标注仍有效且覆盖证据身份相同时可以重放，返回同一 ID。提交前独立覆盖证据发布发生变化时，即使正式报告代次相同，也返回 HTTP 409 `presentation_expired`。其他过期展示或过期标注 ID 返回 HTTP 409 `presentation_expired`，应读取最新摘要和详情。无资格行返回 HTTP 400 `line_not_markable`。

Cycle 摘要的 `can_manage_mr_line_marks` 表示当前账号的操作权限。MR 与文件摘要各有整数 `marked_unreachable`。行详情以 `can_mark_unreachable: true` 表示可创建的行，以 `marked_unreachable: "<annotation UUID>"` 表示已有有效标注。标注行的覆盖状态依旧为 `uncovered`，包含于未覆盖行数、未覆盖过滤结果及已有覆盖率的分母。标注和撤销后重新获取展示 ID。正式报告和 GitLab 扩展仍使用原协议。

### 兼容 MR resolver schema 1

```text
POST /api/v1/integrations/gitlab/merge-request-coverage/resolve
Content-Type: application/json
```

请求必须恰好包含：

```json
{
  "schema_version": 1,
  "mr_url": "https://git.example.com/mobile/example-app/-/merge_requests/42/diffs"
}
```

`schema_version` 必须是整数 `1`。MR URL 接受已注册 GitLab 项目的详情、`/diffs`、`/commits` 页面，并兼容带 `/-/` 和不带 `/-/` 的路由；query 与 fragment 被忽略。请求不能指定 GitLab API URL、header、Token、仓库、Build、Run、Git SHA、命令或输出路径。`anonymous_read` 关闭时 iOS Run Token 返回 HTTP 403 `insufficient_scope`；开启时该接口无需任何凭证。

成功解析请求始终返回 HTTP 200 和固定顶层字段：

```json
{
  "schema_version": 1,
  "status": "ready",
  "can_annotate": true,
  "should_poll": false,
  "mr": {
    "host": "git.example.com",
    "project_path": "mobile/example-app",
    "iid": "42",
    "canonical_url": "https://git.example.com/mobile/example-app/merge_requests/42",
    "diff": {
      "base_sha": "1111111111111111111111111111111111111111",
      "start_sha": "2222222222222222222222222222222222222222",
      "head_sha": "3333333333333333333333333333333333333333"
    }
  },
  "cycle": {"id": "e9746e18-ed7a-44e4-a20b-1a7df90d382b"},
  "analysis": {
    "status": "succeeded",
    "requested_generation": 7,
    "completed_generation": 7
  },
  "report": {
    "generation": 7,
    "updated_at": "2026-09-09T08:00:00+00:00",
    "current_build_id": "6ee8cc4c-02e3-4eaf-91ab-f0f8128011e1",
    "summary": {
      "changed_new_side": 43,
      "measurable": 35,
      "covered": 30,
      "uncovered": 5,
      "not_measurable": 8,
      "unknown": 0,
      "changed_line_coverage_percent": 85.7142857143
    },
    "build_diff": {
      "base_sha": "1111111111111111111111111111111111111111",
      "start_sha": "2222222222222222222222222222222222222222",
      "head_sha": "3333333333333333333333333333333333333333"
    },
    "summary_api": "/api/v1/cycles/e9746e18-ed7a-44e4-a20b-1a7df90d382b/report"
  }
}
```

逐行标注只在下面三项同时相等时允许：

```text
Build.merge_base_sha      == GitLab.diff_refs.base_sha
Build.target_sha_at_build == GitLab.diff_refs.start_sha
Build.git_sha             == GitLab.diff_refs.head_sha
```

覆盖率只读查询支持 `opened`、`closed`、`merged` MR：关闭或合并后仍查询已有 Cycle 与报告，版本和三 SHA 校验不变。提交 MR 创建/复用 Cycle 与后台分支同步仍要求 `opened`。

产品状态及轮询语义：

| `status` | `can_annotate` | `should_poll` | 说明 |
| --- | --- | --- | --- |
| `ready` | true | false | 完整 latest success 与 GitLab 当前 diff 的三 SHA 完全一致 |
| `cycle_not_found` | false | false | GitLab MR 有效，但不存在对应 `project + mr_iid` Cycle；不会自动创建 |
| `report_not_available` | false | false | Cycle 存在，但没有 latest success，且当前不在 queued/running/failed 状态 |
| `analysis_pending` | 视旧报告是否存在且匹配 | true | queued/running；匹配的完整旧报告可以继续展示 |
| `analysis_failed` | 视旧报告是否存在且匹配 | false | 最新分析失败；匹配的完整旧报告可以继续展示 |
| `stale_diff` | false | queued/running 时为 true，否则 false | latest success 的 Build 三 SHA 至少一项不匹配；报告引用可返回但禁止逐行标注 |
| `mr_not_open` | false | false | MR 状态不在只读查询支持的 opened/closed/merged 范围内 |
| `mr_diff_refs_not_ready` | false | false | GitLab 尚未给出完整合法的三个 diff ref |

`cycle`、`analysis`、`report` 在对应状态下可以为 `null`，但顶层字段始终存在。非法 URL、未注册项目、GitLab 鉴权/网络/上游错误及报告完整性错误使用既有 HTTP 4xx/5xx 错误结构，不伪装成产品状态。

该接口只执行固定 GitLab GET 和本地只读查询。它不创建或更新 Cycle，不调度分析，不修改 generation、Build、Run、SQLite 或分析文件。响应不包含 PAT、运行根目录、仓库路径、产物路径、命令或 GitLab 原始响应。

## 7. Runtime cleanup maintenance

The following endpoints require an admin Session or the operator Token. Packaging and restricted iOS Run Tokens return HTTP 403:

```text
GET  /api/v1/maintenance/cleanup
POST /api/v1/maintenance/cleanup
```

GET returns the process-local startup/periodic/manual cleanup status. POST accepts no request body, queues an asynchronous manual cleanup, and returns HTTP 202 without waiting for analysis or deletion. Repeated requests while cleanup is active are coalesced into one follow-up run. Callers cannot provide a runtime path, deletion path, Cycle, Build, Run, Git identity, or command.

```json
{
  "status": "succeeded",
  "requested_count": 2,
  "completed_count": 2,
  "last_trigger": "manual",
  "pending_trigger": null,
  "last_started_at": "2026-09-10T08:00:00+00:00",
  "last_completed_at": "2026-09-10T08:00:01+00:00",
  "interval_seconds": 86400,
  "last_result": {
    "dry_run": false,
    "planned_deletion": {"run_profraw": {"items": 3, "bytes": 4096}},
    "actual_deletion": {"run_profraw": {"items": 3, "bytes": 4096}},
    "planned_release_bytes": 4096,
    "released_bytes": 4096,
    "skipped_count": 0,
    "skipped": []
  },
  "error": null
}
```

Possible status values are `idle`, `queued`, `running`, `succeeded`, and `failed`. `last_trigger` identifies the active or most recently completed attempt; `pending_trigger` is `manual` when one coalesced follow-up is waiting. `last_result.skipped_count` is the total, while `last_result.skipped` is capped at 20 diagnostic samples. Status resets with the server process; cleanup evidence and immutable coverage reports remain durable. A POST must have no `Transfer-Encoding` and either no `Content-Length` or one valid zero value. Other framing or a nonempty body returns HTTP 400 `request_body_not_allowed`; a server assembled without cleanup returns HTTP 503 `runtime_cleanup_unavailable`.

## 8. 大小、原子性和当前边界

- `--max-file-mib`：网络探针，默认 5 MiB；
- `--max-run-mib`：单个 `.profraw`，默认 100 MiB；
- `--max-build-artifact-mib`：主程序、debug dylib、dSYM ZIP 各自的上限，默认 512 MiB；
- multipart 请求还允许固定 1 MiB 元数据/边界开销；Build 总请求上限为三个产物上限之和再加开销。
- dSYM 解压后的所有普通文件总大小也不能超过单个 Build 产物上限，防止 ZIP 异常膨胀。

上传先进入 `data/.staging`，逐块计算 SHA、校验 size、`fsync` 后原子移动。SQLite 写操作使用事务；数据库不保存二进制内容。

上传阶段校验声明格式、文件完整性、三个 Git commit object、声明的 merge-base、实际 Mach-O/dSYM UUID，以及分析主体与 dSYM 的 UUID 对应关系。上传阶段不检查 `__llvm_covmap`、`__*llvm_prf*` sections 或 `.profraw` 的 LLVM 级兼容性；coverage sections 由打包脚本校验，profile 兼容性由分析器校验。`llvm-cov` 始终只使用 `coverage_binary` 指定的主体。

## Android P1 object schemas and capability discovery

Packaging/operator `GET /api/v1/capabilities` reports Android Build schema 2 and Run schema 2 receipt support separately from installed, SHA-validated Android analysis availability; `/health` and iOS schema 1 remain unchanged. See [Android protocol](android_protocol.md) for exact manifests, archive indexes, pending promotion, permissions, strict receipts and v5 migration/rollback requirements. Android receipt does not imply a report.


Android adds optional formal report/Cycle Web reference fields `platform`,
`coverage_engine`, `variant`, `line_policy`, and `build_source_files`. Full Build
source files keep root-specific server file IDs and use the existing report-file
read endpoint. MR denominators use the MR diff. New formal results generate
the requested file from their [frozen source projection](android_build_source_projection.md).
Independent completion-bound
Android evidence enters schema-2 MR presentation identity, including on exact
refs. Formal inheritance leaves raw instruction counters unchanged and records
source/mapping/policy identities separately. Four states and non-strict extension
category-only statistics are unchanged. P3 acceptance and subsequent P4 boundaries are recorded in
the platform development status.

The extension resolver HTTP JSON preserves its legacy exact-key report reference.
New clients can read optional `X-Coverage-Engine` / `X-Coverage-Variant` labels from
response headers. Old clients can ignore those headers without changing JSON,
page/ref/line validation or non-strict category-only statistics.

## MCP channel and user credentials

`/mcp` provides authenticated Streamable HTTP initialization, tool discovery and
all nine first-phase tools. It requires a user MCP Bearer credential even when
`anonymous_read` is enabled. Machine credentials and Web Cookies are not accepted;
MCP credentials do not authorize existing HTTP endpoints. `mcp_read` bounds all
queries; `mcp_line_mark` additionally permits one eligible user-directed row mark
or revoke under the same submitter/admin rule as Web.

The **API Key** button beside the account in the Cycle workbench opens the
authenticated management dialog; `/settings/mcp/` opens the same dialog. Session-only `/api/v1/auth/mcp-tokens` GET/POST and
`/api/v1/auth/mcp-tokens/<id>/revoke` POST implement metadata listing, one-time
secret creation, expiry and revocation. Administrators may list all users' tokens
with `?all=true` and revoke them. Writes require same-origin Session/JSON.
Account disable and password reset permanently revoke MCP tokens. SQLite v7
stores only their SHA-256, owner, label, scopes and lifecycle timestamps.

See [MCP usage and contracts](mcp.md) for schemas, nine-tool inputs, paging,
identity expiry, error handling, limits, standard-client setup and deployment.
Current MR projection and formal Build report stay separately labelled; manual
marks remain an uncovered subset and do not change existing HTTP/Web quantities.


MCP Token metadata listing is paged: optional `limit=1..100` (default 50) and
signed `cursor`, with `next_cursor` in the response. Admin `all=true` uses the
same bounds; the cursor cannot switch owner scope or user. Records include the
owner username. Revoked/expired history remains stored. MCP and management JSON
reject nesting beyond 64 containers, exponent overflow and invalid Unicode.
Unsupported `/mcp` methods such as PATCH return 405 without protocol execution.

## Ended MR rounds and final archives

See [the lifecycle contract](mr_final_archive.md) for v9 migration, read-only
`mr-presentation?round_number=N`, HTTP 410 `report_retired`, exact archived
receipt replay, and offline-only retirement. Build registration optionally accepts
`round_confirmation` as a separate multipart text field; reopened rounds require
the current confirmation from Cycle GET and a new Build. New ended-round inputs
return HTTP 409 `cycle_round_ended`; stale confirmation and unknown/old Build Runs
return `round_confirmation_required` / `round_build_required`. A Build ID reserved
by accepted Runs in another round returns HTTP 409 `build_round_conflict`; only
an exact administrator-authorized pending repair selects its original owner. Successful exact
archived replays add `round_lifecycle: archived`, `analysis_available: false`;
original strict receipt fields retain their meanings. Build/Run GET includes
round ownership, lifecycle, analysis availability and retirement progress.

## Android source-scope import

`POST /api/v1/cycles/<cycle_id>/source-scope` accepts a strict
`android-source-scope/1` JSON object (16 MiB maximum) using packaging or operator
Bearer credentials. Run Token and browser user credentials do not grant write
authority. Response HTTP 201 is `status:registered`, `context_sha256` and a
completion size/SHA descriptor. Invalid/conflicting evidence returns
`invalid_android_source_scope`; concurrent App input change returns
`source_scope_inputs_changed` and requires retry. Ended rounds reject writes.
It adds fixed scope evidence only: no Build/Run, head or generation changes.
The model cannot claim observed compiler inputs; fixed commit, toolchain, allowed
application ID and same-head Build inputs are verified. Limits, roles, upgrade
order and migration are in [Android measurability](android_measurability.md).
Packaging capabilities includes `source_scope_contract: android-source-scope/1`.
