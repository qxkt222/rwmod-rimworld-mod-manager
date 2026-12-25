# rwmod-parallel

rwmod v0.10 的并行下载引擎（C# / .NET 8 / SteamKit2 3.5.0）。以子进程方式被 rwmod 调用：
stdin 一行任务 JSON（后续可追加 `cancel` 命令），stdout 只输出事件 JSON 行，stderr 输出日志。

## 环境要求

- Windows 11 x64（发布目标 `win-x64`）。
- **.NET 8 SDK**（不在 PATH 时用绝对路径调用，`DOTNET` 代表本机 SDK 的 `dotnet` 路径）。
- NuGet 包：`SteamKit2` 3.5.0（及其传递依赖 protobuf-net、ZstdSharp.Port、System.IO.Hashing）；单测额外需要 xunit 2.9.2 / xunit.runner.visualstudio 2.8.2 / Microsoft.NET.Test.Sdk 17.11.1。
  首次还原需要网络或本地 NuGet 缓存（`~/.nuget/packages`）。还原后可离线 `--no-restore`。

以下命令从仓库根目录执行，`$DOTNET` 代表 .NET 8 SDK 的 `dotnet` 可执行文件路径。

## 构建

```bash
"$DOTNET" build parallel-downloader/rwmod-parallel.csproj -c Release
```

## 测试（离线，全部使用临时目录）

```bash
"$DOTNET" test parallel-downloader/tests/rwmod-parallel.Tests.csproj
```

单测不访问 Steam 网络，不读写 `~/.rwmod*`、`D:/RimWorld/` 或仓库内 `steamcmd/`；
覆盖路径安全、差异/冲突计算、事件 JSON 字段、任务/命令解析、chunk 缓存与 7 天清理、
manifest 往返、进度节流/速度估算，以及用假 ContentSource 驱动的引擎集成场景
（下载组装、缓存复用、增量复用、冲突、校验重试、取消隔离、错误隔离）。

## 发布（目录形式）

```bash
"$DOTNET" publish parallel-downloader/rwmod-parallel.csproj -c Release -r win-x64 --self-contained true -o parallel-downloader/dist
```

- 发布为**目录形式**（自包含，但不打单文件）：`dist/rwmod-parallel.exe` + `dist/rwmod-parallel.dll` + 同目录运行时与依赖 DLL。
- `SteamKit2.dll` 与 exe 同目录、独立文件，用户可自行替换（满足 LGPL-2.1 再链接要求）。见 `THIRD-PARTY-NOTICES.txt`。
- `--self-contained` / `-r win-x64` 只在命令行给出，不写进 csproj。
- `dist/`、`bin/`、`obj/`、`TestResults/` 不提交 git（见 `.gitignore`）。

## 自检

```bash
parallel-downloader/dist/rwmod-parallel.exe --selftest
# 例：{"ok":true,"checks":8,"version":"0.10.1","steamkit":"3.5.0.0","runtime":"8.0.34"}
```

不联网、只写系统临时目录，成功打印一行 `{"ok":true,...}` 并退出 0；失败打印 `{"ok":false,...}` 退出 1。

## 进程协议（v0.10 冻结）

### 输入：stdin 第一行任务 JSON

```json
{
  "app_id": 294100,
  "connections_per_mod": 8,
  "max_total_connections": 16,
  "max_concurrent_mods": 2,
  "cache_dir": "D:/.../.rwmod/chunk-cache",
  "mods": [
    {
      "workshop_id": "3540066516",
      "out_dir": "D:/.../.rwmod/staging/<instance>/<workshop_id>",
      "prev_manifest": "D:/.../prev.json 或 null",
      "local_dir": "D:/RimWorld/Mods/FolderName 或 null"
    }
  ]
}
```

- 数值字段缺省：`app_id=294100`、`connections_per_mod=8`、`max_total_connections=16`、`max_concurrent_mods=2`；
  `cache_dir`、`mods` 必填。非法任务 → stdout 输出 `fatal` 事件并退出 1。
- 首行之后 stdin 可继续追加命令（一行一条）：

```json
{"cmd":"cancel","workshop_id":"3540066516"}
{"cmd":"cancel","workshop_id":"all"}
```

- stdin EOF **不是**取消；未知/非法命令行被忽略。取消只影响目标 Mod：停止调度新 chunk，在途 chunk 收尾，
  发 `mod_error`（`code=cancelled`），已下 chunk 留在缓存；其他 Mod 不受影响，进程退出码仍为 0。

### 输出：stdout 事件 JSON 行（UTF-8 无 BOM，立即 flush，线程安全）

| event | 字段 |
|---|---|
| `mod_start` | `workshop_id`, `manifest_id`, `files`, `bytes` |
| `progress` | `workshop_id`, `downloaded`, `total`, `speed_bps`, `chunks_done`, `chunks_total`（节流 ≥200ms 或 ≥512KB；完成时补发一次 `downloaded=total`） |
| `conflict` | `workshop_id`, `files:[{path, reason:"modified"\|"added", old_sha1, new_sha1}]`（每个 Mod 至多一次） |
| `manifest` | `workshop_id`, `manifest_id`, `manifest_path`, `files`, `bytes` |
| `mod_done` | `workshop_id`, `ok`, `downloaded_bytes`, `reused_bytes`, `conflicts` |
| `mod_error` | `workshop_id`, `error`, `code`（`network\|manifest\|verify\|io\|path\|unknown\|cancelled`） |
| `fatal` | `error`（会话级失败：任务 JSON 非法、连接/匿名登录失败、获取 depot key 失败等；随后退出 1） |

stdout 只输出事件；所有日志走 stderr。退出码：单 Mod 失败不影响其他 Mod，全部处理完退出 0；会话级 `fatal` 退出 1。

### 产物

- `<out_dir>/.rwmod-manifest.json`（原子写入）：

```json
{"workshop_id":"...","manifest_id":"...","files":[{"path":"a/b.xml","size":123,"sha1":"hex","chunks":[{"hash":"hex","offset":0,"compressed":12,"uncompressed":20}]}]}
```

  包含新 manifest 中全部非目录/非 symlink 条目；`path` 一律以 `/` 分隔。
- chunk 缓存：`<cache_dir>/<hash 前 2 位>/<hash>`，存解压后的 chunk 字节，原子写（临时文件 + move）。
  启动时删除 mtime 超过 7 天的缓存文件（忽略目录）。缓存命中计入 `reused_bytes`，网络下载计入 `downloaded_bytes`。
- 增量复用：`prev_manifest` 与新 manifest 中同 path、同 sha1，且 `local_dir` 中该文件 sha1 相同 → 直接从 `local_dir`
  拷贝到 `out_dir`，跳过下载，文件大小计入 `reused_bytes`。
- 冲突检测（仅当 `local_dir` 存在且目录存在）：
  - `modified`：本地存在且本地 SHA-1 != 新 sha1，且（无 prev_manifest，或 prev 中无该 path，或 prev 的 sha1 != 本地 sha1）。
  - `added`：`local_dir` 中存在、新 manifest 中没有的文件（跳过 `.rwmod*` 内部文件）；`new_sha1=null`。
  - `missing`（新 manifest 有、本地无）不算冲突，正常下载。
  - 冲突不阻塞下载，新版本照常写到 `out_dir`。
- 校验：每个 chunk 下载后由 SteamKit2 校验；文件组装完成后做文件级 SHA-1 校验，失败则绕过缓存重下该文件一次
  并重新校验，仍失败 → `mod_error`（`code=verify`）。
- 路径安全：拒绝绝对路径、盘符/流说明符（`:`）、`..` 段、解析后越出 `out_dir` 的路径（前缀 + 目录分隔符，大小写按 Windows 规则）；
  跳过 `Directory`/symlink 标志条目以及磁盘上的 reparse point（symlink/junction）。
- 代理：进程启动时清空 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/FTP_PROXY`（含小写）并设 `NO_PROXY=*`，
  SteamKit2 的 HttpClient 额外配置 `UseProxy=false`，不受失效代理影响。

## 源码结构

| 文件 | 职责 |
|---|---|
| `Program.cs` | 入口：读 stdin 任务、启动取消命令线程、连接会话、调用引擎 |
| `ParallelEngine.cs` | 多 Mod 调度、信号量并发、取消、差异/冲突、增量、chunk 下载/缓存/重试、校验、事件 |
| `SteamSession.cs` | 共享匿名会话：Connect → LogOnAnonymous → depot key → CDN 服务器列表 |
| `SteamContentSource.cs` | manifest request code、manifest/chunk 下载、403 刷新 CDN token、服务器故障切换（≤2 备选） |
| `WorkshopClient.cs` | Steam Web API `GetPublishedFileDetails` 批量取 `hcontent_file` |
| `Diff.cs` | 差异/冲突/本地复用纯计算 + `local_dir` 扫描 |
| `PathSafety.cs` | 路径解析与越界/符号链接校验 |
| `ChunkCache.cs` | chunk 缓存读写、原子写、7 天清理、按 hash 的异步锁 |
| `ManifestStore.cs` | `.rwmod-manifest.json` 与 prev manifest 读写（损坏的 prev 退化为全量） |
| `Events.cs` | 事件模型与 stdout JSON 行写出 |
| `ProgressTracker.cs` | 每 Mod 进度节流与滑动窗口速度估算 |
| `Parsing.cs` | 任务 JSON / stdin 命令解析 |
| `SelfTest.cs` | `--selftest` 离线自检 |
| `tests/` | xunit 单测（离线） |
