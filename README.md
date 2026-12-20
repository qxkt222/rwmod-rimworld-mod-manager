# rwmod — RimWorld Mod Manager

[![CI](https://github.com/qxkt222/rwmod-rimworld-mod-manager/actions/workflows/ci.yml/badge.svg)](https://github.com/qxkt222/rwmod-rimworld-mod-manager/actions)
[![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://python.org)
[![React 19](https://img.shields.io/badge/React-19-61dafb.svg)](https://react.dev)
[![.NET 8](https://img.shields.io/badge/.NET-8-512bd4.svg)](https://dotnet.microsoft.com)

全离线 RimWorld Mod 管理器 —— 不需要装 Steam 客户端，匿名下载、更新、整理、备份、体检 RimWorld 创意工坊 Mod。

后端 FastAPI + SQLite（Python 3.13），前端 React 19 + Vite + Zustand，并行下载器 C# / .NET 8 / SteamKit2，
单文件 exe 与 Web UI 双入口（15 个面板 + 底部事件控制台）。

当前版本 **0.10.0**。

## ✨ 功能

### 下载

| 功能 | 说明 |
|---|---|
| 📥 **并行下载引擎** | 自研 SteamKit2 匿名客户端（`parallel-downloader/`）：多 Mod 并行 + chunk 级并发、manifest 级增量更新、文件 SHA-1 校验、断点续传、7 天 chunk 缓存；单个 Mod 失败最多尝试 3 次 |
| 🔁 **自动回退链** | 并行引擎失败 → SteamCMD 单 Mod → Skymods（默认关闭）；整条链路写入事件控制台 |
| ⚡ **并发可配** | 默认 2 个 Mod × 8 连接/Mod、总连接封顶 16；`download_engine`（`auto`/`parallel`/`steamcmd`）、`parallel_connections`、`parallel_total_connections`、`parallel_jobs`、`parallel_exe_path` 均可在配置面板调整 |
| 🧩 **冲突审批** | 本地被改过的文件不会被直接覆盖：新版本先下到 staging，模态弹窗按 Mod 分组、逐文件选「重下覆盖 / 保留本地修改」；关掉弹窗保持「待确认」不阻塞其他下载，可从队列行或事件控制台重开；不记住选择，每次都问 |
| 🔍 **搜索** | Steam Workshop 搜索（公开 Web API，无需 API Key） |
| 📦 **合集 / 列表导入** | 下载创意工坊合集；导入 Mod 列表文件 |
| 🧩 **依赖管理** | 下载前预览依赖树，自动补装缺失依赖 |
| 🔌 **实时队列** | WebSocket 推送进度/速度/状态；支持 `conflict_pending`（待确认冲突）状态、暂停/取消/重试、断线自动回退轮询 |

### 更新与治理

| 功能 | 说明 |
|---|---|
| 🔄 **一键更新** | 自动检测可更新 Mod 并入队下载；部分批次失败会明确告知「结果可能不完整」 |
| 🔒 **Mod 锁定** | 按实例锁定 Mod，锁定项不参与一键更新（单条手动更新仍可）；锁定配置保存在 `.rwmod.toml` 的实例表里 |
| 👀 **更新前预览** | 一键更新前先弹确认框展示将更新的 Mod 与已跳过（锁定）项，确认后才入队 |
| ↩️ **失败回滚** | 更新前自动备份旧版；校验/安装失败自动回滚到旧版（stash → 本次备份 → 最近备份），回滚成功写 `warn/update` 事件 |
| 💾 **备份与恢复** | 按 Mod 的版本备份列表，一键恢复、按数量/时间清理 |
| 🗃 **Workshop 缓存管理** | 统计 `steamcmd/steamapps/workshop/content/294100` 占用、对比已安装 Mod，一键清理未安装缓存 |

### 整理与分析

| 功能 | 说明 |
|---|---|
| 📊 **Mod 总览** | 已安装 Mod 列表、大小、版本、启用状态；批量启停写入前备份并可撤销 |
| 📐 **RimSort 风格排序** | 官方内容锚定、Community Rules + 用户规则、声明规则 vs 实际顺序诊断 |
| 💾 **配置档案** | 保存/切换 ModsConfig.xml 快照；**档案对比**：当前 ModsConfig vs 档案、档案 vs 档案的启用列表差异与顺序变化 |
| 🏷 **标签** | 给 Mod 打标签并按标签筛选（创建/重命名/删除） |
| 📤 **合集导出** | 从已安装 Mod 反向生成 Workshop ID 列表 |
| ✅ **兼容检测** | 对比 RimWorld 版本，标出不兼容 Mod |
| 📊 **健康检查** | Mod 活跃度（维持 / 停更 / 废弃 / 下架） |
| 🗂 **Steam DB（可选）** | CC0 Workshop 数据库，默认关闭，仅显式 refresh 时下载 |
| 🩺 **存档体检** | 扫描存档引用的 Mod，检测缺失 Mod、游戏版本不符、排序异常并给出修复建议；可一键下载缺失 Mod |
| ↩️ **操作撤销** | 破坏性操作前自动快照 ModsConfig.xml，一键回滚（每实例保留 20 份） |
| 📦 **一键迁移** | 导出/导入 `.rwmod` 包（profiles / 备份 / 标签 / 配置），跨机器迁移 |
| 🗃 **多实例** | 多个 Mods 目录/配置并存；队列、标签、备份、安装清单、冲突、锁定按实例隔离 |
| 🛠 **Mod 设置** | 查看/编辑/备份/恢复 `Config/Mod_*.xml`，写入前确认游戏已关闭 |
| 🧾 **事件控制台** | 通知/队列/更新/下载/冲突/连接事件统一入流，底部可折叠，持久化到 SQLite（最新 2000 条），`Ctrl+\`` 切换；冲突事件可点击重开弹窗 |
| 🛡 **安全加固** | 路径穿越/zip 炸弹防护、可执行路径校验、上传硬上限、CSP、SSRF 防护（Skymods 下载 URL 主机与解析校验） |

## 🚀 快速开始

### 安装包（Windows）

从 [Releases](https://github.com/qxkt222/rwmod-rimworld-mod-manager/releases) 下载最新版：

- `rwmod_setup.exe`（安装版，约 134 MiB）——推荐；安装到系统目录并创建快捷方式。
- `rwmod.exe`（免安装单文件，约 88 MiB）——内置 SteamCMD 与并行下载器，直接运行 `rwmod.exe web`。

两者都自带前端静态资源、SteamCMD 程序（不含下载缓存）与 `parallel-downloader/`（`rwmod-parallel.exe` + `SteamKit2.dll`）。

### 从源码运行

```bash
# 1. 后端依赖
uv sync

# 2. 构建前端（必需）—— static/ 是构建产物、不随仓库分发；
#    缺少它时首页返回 503 并提示「前端未构建」
cd frontend
npm ci
npm run build
cd ..

# 3.（可选）构建 C# 并行下载器——见下文「构建 C# 并行下载器」
#    未构建时 auto 引擎找不到 exe 会自动回退 SteamCMD 并写一条 warn 事件

# 4. 启动（CLI 默认端口 8001）
uv run rwmod web
# 或：./start.bat
```

打开 http://127.0.0.1:8001 。

### Docker

```bash
docker compose up -d
```

容器内部监听 8000，compose 把宿主机 **8001** 映射到容器 8000；打开 http://127.0.0.1:8001 。
需要换端口时改 `docker-compose.yml` 里 `"8001:8000"` 的左侧即可（右侧容器端口保持 8000）。
（Docker 镜像内不含 C# 并行下载器，默认回退 SteamCMD。）

### 升级

直接运行新的 `rwmod_setup.exe` **覆盖安装**即可，不需要先卸载：

- 配置（`~/.rwmod.toml`）与数据库（`~/.rwmod.db`）启动时自动迁移到当前 schema（0.10.0 为 **v6**）；
- `Mods`、备份、存档、`Config/` 都在游戏目录，不受安装影响；
- 安装前先退出 rwmod（含后台进程），否则 exe 被占用会导致安装失败。

## 📥 下载引擎与配置

v0.10 起默认使用内置的**并行下载引擎**（`parallel-downloader/rwmod-parallel.exe`），SteamCMD 降级为回退路径。
一次下载的处理顺序：

1. **并行引擎**（`auto` / `parallel`）：一次匿名 Steam 会话，多个 Mod 并行 + chunk 级并发；
   按 manifest 做增量（本地未变的文件/chunk 不重下）、SHA-1 校验、chunk 缓存
   （`~/.rwmod/chunk-cache`，启动时清理 7 天前的条目）、断点续传；单个 Mod 最多尝试 3 次。
2. 失败后**自动回退 SteamCMD** 单 Mod 下载。
3. 仍失败且启用了 Skymods 时回退 Skymods。整条回退链在事件控制台可见。

增量状态存在 SQLite（schema v6 `installed_manifests` 表），不污染 Mods 目录；数据库丢失时退化为全量下载。

本地被修改过的文件不会被直接覆盖：新版本先完整下到 staging（`~/.rwmod/staging/`），
冲突进入待确认状态（队列状态 `conflict_pending`），在弹窗里逐文件选择覆盖或保留；
关闭弹窗不丢进度，可从队列行或事件控制台重开。选择不会被记住，每次都会询问。
冲突解决接口：`GET /api/conflicts`、`POST /api/conflicts/{id}/resolve`。

配置项（`~/.rwmod.toml` / 配置面板 / `GET|POST /api/config`）：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `download_engine` | `auto` | `auto`（并行 → SteamCMD → Skymods）/ `parallel` / `steamcmd` |
| `parallel_connections` | `8` | 每个 Mod 的并发连接数（1–32） |
| `parallel_total_connections` | `16` | 所有 Mod 共享的总连接上限（1–64） |
| `parallel_jobs` | `2` | 同时下载的 Mod 数（1–8） |
| `parallel_exe_path` | `""` | 自定义下载器 exe 路径；留空时解析顺序：安装目录（冻结运行时 `rwmod.exe` 同级的 `parallel-downloader/`）→ 包内 `bundle_root()/parallel-downloader/` → 源码检出 `parallel-downloader/dist/` |

### v0.10 阶段二功能

- **Workshop 缓存管理**：下载面板显示 `steamcmd/steamapps/workshop/content/294100` 占用与未安装缓存，
  一键清理（`GET /api/cache/workshop`、`POST /api/cache/workshop/clean`）。
- **更新治理**：Mod 面板逐行锁定/解锁（`GET/POST /api/mods/locks`，按实例存 `.rwmod.toml`）；
  Dashboard / 队列的更新按钮先请求 `GET /api/auto-update/preview` 展示变更预览并确认；回滚写事件。
- **存档体检**：存档面板的「体检」按钮检测缺失 Mod、版本不符、排序异常并给建议
  （`GET /api/saves/{save_name}/health`）。
- **档案对比**：档案面板对比当前 ModsConfig 与任意档案、或任意两个档案的启用列表差异与顺序变化
  （`POST /api/profiles/diff`）；切换与回滚沿用档案恢复和操作撤销。

## 🧭 面板一览（15 个）

| 分组 | 面板 |
|---|---|
| 概览 | 首页（Dashboard：统计、一键更新、快捷操作） |
| 获取 | 搜索 Workshop、下载 Mod（含 Workshop 缓存区块）、下载合集、导入列表、下载队列（更新检查/预览/待确认冲突） |
| 整理 | 已安装 Mods（锁定/启停/导出）、RimSort、配置档案（含档案对比）、标签 |
| 数据 | 下载历史、备份、存档分析（含存档体检） |
| 系统 | 配置（路径/实例/下载引擎/并发/迁移）、Mod 设置 |

底部常驻**事件控制台**（`Ctrl+\`` 折叠/展开），冲突事件可点击直接重开冲突弹窗。

## 🔧 CLI 命令

```bash
rwmod setup                         # 初始化配置
rwmod web                           # 启动 Web UI（默认 127.0.0.1:8001）
rwmod config                        # 查看当前配置
rwmod download <workshop_id>        # 下载单个 Mod
rwmod import <file>                 # 批量导入 Mod 列表
rwmod import-collection <id>        # 下载合集
rwmod import-sort <file>            # 按列表重排
rwmod list                          # 列出已安装
rwmod profile-list / profile-save / profile-restore / profile-delete
rwmod backup-list / backup-restore / backup-cleanup
rwmod compat                        # 检查兼容性
rwmod check-order                   # 分析排序
```

## 📊 API 文档

启动服务后访问 http://127.0.0.1:8001/docs 查看交互式 OpenAPI 文档
（Docker 部署同样通过宿主机 8001 访问）。共 22 个路由模块，前端 TypeScript 类型由
`/api/openapi.json` 自动生成（`npm run gen:api`），不手写接口定义。

## 🧪 开发与质量

```bash
# 后端一键门禁：import smoke / ruff / ruff format / pytest / mypy strict / bandit /
# 功能完整性巡检
python run_tests.py

# 单项
uv run pytest -m "not network"
uv run mypy src/rwmod/
uv run bandit -c pyproject.toml -r src/

# 功能完整性巡检（临时 HOME 沙箱，不碰真实数据）
uv run python -m tools.integrity               # 静态契约 + 行为链路 + 基线比对（34 项）
uv run python -m tools.integrity --no-chains   # 只跑静态契约
uv run python -m tools.integrity --update-baseline  # 有意改变功能后重建基线

# C# 并行下载器
dotnet test parallel-downloader/tests/rwmod-parallel.Tests.csproj

# 前端
cd frontend
npm test          # Vitest 单元测试
npm run test:e2e  # Playwright（真实后端 + 临时数据目录）
npm run build
npm run gen:api   # 从 OpenAPI 重新生成类型
```

当前基线（v0.10.0）：

| 层 | 数量 |
|---|---|
| 后端 pytest | **1808 passed / 0 failed / 10 skipped**（另有 12 个 `network` 用例默认不跑），覆盖率 **91.37%** |
| 功能完整性巡检 | 34 项检查 0 失败（基线：路由 97 / 面板 15 / 功能 24 / 响应模型 102） |
| C# 单测 | **126 passed**（`dotnet test parallel-downloader/tests/rwmod-parallel.Tests.csproj`） |
| 前端 Vitest | **76 passed**（16 个测试文件） |
| E2E Playwright | **93 passed / 0 failed / 0 skipped** |

E2E 会启动真实后端，但 HOME/USERPROFILE 指向临时目录，不会读写真实存档或配置。

### 构建 C# 并行下载器

打包/分发需要先有 `parallel-downloader/dist/`（gitignored；目录形式发布：自包含运行时 +
`rwmod-parallel.exe` + 独立 `SteamKit2.dll`）。需要 **.NET 8 SDK**：

```bash
dotnet test parallel-downloader/tests/rwmod-parallel.Tests.csproj
dotnet publish parallel-downloader/rwmod-parallel.csproj -c Release -r win-x64 --self-contained true -o parallel-downloader/dist
parallel-downloader/dist/rwmod-parallel.exe --selftest
# 期望：{"ok":true,"checks":8,"version":"0.10.0","steamkit":"3.5.0.0","runtime":"8.0.34"}
```

协议、单测、自检与 LGPL-2.1 说明见 [`parallel-downloader/README.md`](parallel-downloader/README.md)
与 [`parallel-downloader/THIRD-PARTY-NOTICES.txt`](parallel-downloader/THIRD-PARTY-NOTICES.txt)。
随后按常规打包（`pyinstaller --noconfirm rwmod.spec` 与 `ISCC.exe rwmod.iss`），
`rwmod.spec` / `rwmod.iss` 会把 `parallel-downloader/` 一并打进单文件 exe 与安装包
（0.10.0 产物：`rwmod.exe` 88.0 MiB、`rwmod_setup.exe` 133.5 MiB）。

## 🏗 架构

```
parallel-downloader/     # C# / .NET 8 / SteamKit2 3.5.0 并行下载引擎
                         #   （rwmod-parallel.csproj、tests/、README.md、THIRD-PARTY-NOTICES.txt）
docs/plans/              # 设计/实施计划（v0.10 并行引擎计划）

src/rwmod/
├── server.py            # FastAPI app + 中间件（CSP、body 上限、异常映射）+ WS 广播
├── deps.py              # 共享单例注入（Config / DB / Queue / AutoUpdate）
├── errors.py            # 统一异常体系，失败以状态码承载
├── routers/             # 22 个路由模块（/api 前缀；含 conflicts / cache / auto_update 等）
├── download/            # 下载内核（locks / install / deps / outcomes / core / parallel_downloader）
├── steamcmd_support/    # SteamCMD 封装（logparse / procs / taxonomy）
├── models/              # Pydantic 请求/响应模型
├── parallel 下载器桥接 → download/parallel_downloader.py（子进程协议、重试回退、staging、冲突解决）
├── workshop_cache.py    # Workshop 缓存统计与清理
├── save_health.py       # 存档体检（缺失 Mod / 版本不符 / 排序异常）
├── queue.py             # 下载队列状态机（并行/SteamCMD 引擎选择、自动回退、冲突待确认）
├── database.py          # SQLite schema v6 + 迁移 + 事件/清单/冲突表
└── [业务模块]           # workshop / rimsort / profile / backup / mod_sources ...
```

```
frontend/src/
├── app/                 # 入口、bootstrap、命令与快捷键
├── router/              # 自写 hash router
├── layout/              # AppShell / Sidebar / Topbar / PanelHost
├── store/               # Zustand 切片（queue / conflicts / locks / events / updates / ...）+ revision bus
├── api/                 # client / ws / sse / generated（OpenAPI 类型）
├── components/          # ConflictDialog / UpdatePreview / EventConsole / DialogHost / CommandPalette ...
├── panels/              # 15 个面板
└── styles/              # tokens / base / layout / panels / conflicts
```

关键不变量：

- **失败契约**：失败抛 `errors.py` 异常，状态码承载结果；200 只放数据。
- **实例隔离**：所有写入按 `(instance_id, id)` 作用域，跨实例不串；冲突解决按冲突所属实例取 Mods 目录。
- **原子写**：ModsConfig / profile / undo 走 `mkstemp` + `os.replace`。
- **不可信 XML** 走 `xmlutil.parse_xml_root`。
- **前端 testid**：`panel-<name>` / `nav-<name>` / `action-<verb>` / `field-<name>` 等，
  详见 `frontend/tests/README.md`。

## 🔒 安全说明

- 本项目定位为**个人本机使用**，没有登录鉴权。API 对同一网络开放，
  **不要**不做反代/HTTPS 保护就暴露到公网。
- 上传：大小硬上限、zip 路径穿越/炸弹防护、workshop_id 数字校验。
- 下载器路径校验：`steamcmd` 只接受 `steamcmd.exe`；`parallel_exe_path` 拒绝位于 Mods/备份/上传目录内。
- 并行下载器：拒绝绝对路径/`..`/越出 `out_dir` 的路径，跳过符号链接与目录项；chunk 先原子写缓存再写文件。
- 冲突解决：两阶段预校验（实例、路径安全、清单、源文件）后才写入 Mods；复制时忽略 `.rwmod-*` 内部文件。
- HTML 文档响应带 `Content-Security-Policy`（`script-src 'self'`）。
- Skymods 默认关闭，首次失败熔断 10 分钟。
- 安全漏洞请通过 [SECURITY.md](SECURITY.md) 的流程私信提交。

## ⚖️ 合规声明

- **SteamCMD / 并行引擎匿名下载**：以 `anonymous` 身份下载创意工坊内容，请自行确认符合你所在
  地区与 Steam 订户协议的要求；仅供个人备份自用，勿用于商业分发或绕过付费内容。
- **内置 SteamCMD**：版权归 Valve 所有，分发遵循 Valve 条款。
- **内置并行下载器（SteamKit2）**：`parallel-downloader` 依赖 SteamKit2 3.5.0（**LGPL-2.1**）。
  以目录形式随安装包分发（`rwmod-parallel.exe` 与 `SteamKit2.dll` 同目录、独立文件），
  运行时优先使用安装目录下的该副本（冻结 exe 同级 `parallel-downloader/`），用户可自行替换
  `SteamKit2.dll`；LGPL-2.1 全文与上游链接见
  `parallel-downloader/THIRD-PARTY-NOTICES.txt`（安装后位于
  `{app}\parallel-downloader\`，单文件 exe 解包目录内位于 `_MEIPASS\parallel-downloader\`）。
- **Skymods (smods.ru)**：默认关闭；显式启用后仅作下载失败时的回退，
  抓取行为受第三方站点条款约束，内容版权归原作者。
- 本项目与 Ludeon Studios / Valve 无关联。RimWorld 为 Ludeon Studios 商标。

## 📝 License

MIT（详见 [LICENSE](LICENSE)）
