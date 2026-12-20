"""Static contract checks: routes, panels, migrations, imports.

These are the "did a refactor silently break the wiring" checks. They are
fast, deterministic and read-only apart from one throwaway SQLite file.
"""

from __future__ import annotations

import importlib
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import manifest
from .sandbox import REPO_ROOT, SRC_DIR, work_dir

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "head", "trace")

#: Schema version this gate expects. Kept explicit rather than only comparing
#: against ``db.SCHEMA_VERSION``: a migration that is added but never bumped
#: (or a stale checkout) must fail here instead of silently accepting v4.
EXPECTED_SCHEMA_VERSION = 6

#: Tables every freshly migrated database must contain.
CORE_TABLES = frozenset(
    {
        "download_history",
        "mod_cache",
        "local_mod_metadata",
        "mod_tags",
        "download_queue",
        "download_queue_flags",
        "events",
        "installed_manifests",
        "pending_conflicts",
    }
)


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def fail(self, message: str) -> None:
        self.ok = False
        self.failures.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)


# ── OpenAPI helpers ─────────────────────────────────────────────────


def backend_routes(spec: dict[str, Any]) -> set[str]:
    routes: set[str] = set()
    for path, operations in spec.get("paths", {}).items():
        for method in operations:
            if method.lower() in HTTP_METHODS:
                routes.add(f"{method.upper()} {path}")
    return routes


def _normalize_route_path(path: str) -> str:
    """Collapse parameter names so ``/api/queue/{a}`` == ``/api/queue/{b}``."""
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"\$\{[^}]*\}", "{}", path)
    path = re.sub(r"\{[^}]*\}", "{}", path)
    return path.rstrip("/") or "/"


# ── check: every feature's declared API exists ──────────────────────


def check_feature_routes(spec: dict[str, Any]) -> CheckResult:
    result = CheckResult("features.api", True)
    available = backend_routes(spec)
    missing = sorted(manifest.declared_api() - available)
    for route in missing:
        result.fail(f"功能依赖的路由不存在: {route}")
    result.detail = f"{len(manifest.FEATURES)} 个功能 / {len(manifest.declared_api())} 条路由"
    return result


def check_route_coverage(spec: dict[str, Any]) -> CheckResult:
    """Warn about backend routes no feature claims (new endpoints mid-refactor)."""
    result = CheckResult("features.coverage", True)
    claimed = manifest.declared_api() | set(manifest.INFRA_ROUTES)
    unclaimed = sorted(backend_routes(spec) - claimed)
    for route in unclaimed:
        result.warn(f"路由未被任何功能登记: {route}")
    result.detail = f"{len(claimed)} 条已登记，{len(unclaimed)} 条未登记"
    return result


# ── check: routers are actually mounted ─────────────────────────────


def check_router_mounting(spec: dict[str, Any]) -> CheckResult:
    result = CheckResult("routes.mounted", True)
    available = backend_routes(spec)
    routers_dir = SRC_DIR / "rwmod" / "routers"
    declared: set[str] = set()
    modules = 0
    for file in sorted(routers_dir.glob("*.py")):
        if file.name == "__init__.py":
            continue
        module = importlib.import_module(f"rwmod.routers.{file.stem}")
        router = getattr(module, "router", None)
        if router is None:
            continue
        modules += 1
        for route in getattr(router, "routes", []):
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if not path or not methods:
                continue
            for method in methods:
                if method.lower() in HTTP_METHODS:
                    declared.add(f"{method.upper()} {path}")
    missing = sorted(declared - available)
    for route in missing:
        result.fail(f"路由已定义但未挂载到 app: {route}")
    result.detail = f"{modules} 个路由模块 / {len(declared)} 条路由全部挂载"
    if missing:
        result.detail = f"{modules} 个路由模块，{len(missing)} 条未挂载"
    return result


# ── check: generated.ts matches the live OpenAPI ────────────────────


def _parse_generated_types(path: Path) -> tuple[set[str], set[str]]:
    text = path.read_text(encoding="utf-8")
    paths_block = text.split("export interface paths {", 1)[1].split(
        "export interface components", 1
    )[0]
    routes: set[str] = set()
    current: str | None = None
    for line in paths_block.splitlines():
        match = re.match(r'^  "(/.*)": \{$', line)
        if match:
            current = match.group(1)
            continue
        method = re.match(r"^    (get|post|put|patch|delete|options|head|trace): ", line)
        if method and current:
            routes.add(f"{method.group(1).upper()} {current}")

    schema_block = text.split("export interface components {", 1)[1]
    schemas = set(re.findall(r'^    "([^"]+)": ', schema_block, re.MULTILINE))
    return routes, schemas


def check_generated_types(spec: dict[str, Any]) -> CheckResult:
    path = REPO_ROOT / "frontend" / "src" / "api" / "generated.ts"
    result = CheckResult("contracts.generated", True)
    if not path.exists():
        result.fail(f"缺少前端生成类型: {path}")
        return result

    generated_routes, generated_schemas = _parse_generated_types(path)
    live_routes = backend_routes(spec)
    live_schemas = set(spec.get("components", {}).get("schemas", {}))

    for route in sorted(live_routes - generated_routes):
        result.fail(f"后端新增/改名但 generated.ts 未更新: {route}")
    for route in sorted(generated_routes - live_routes):
        result.fail(f"generated.ts 残留已删除的路由: {route}")
    for name in sorted(live_schemas - generated_schemas):
        result.fail(f"后端模型未生成: {name}")
    for name in sorted(generated_schemas - live_schemas):
        result.fail(f"generated.ts 残留已删除的模型: {name}")

    result.detail = f"{len(generated_routes)} 路由 / {len(generated_schemas)} 模型与后端一致"
    return result


# ── check: frontend only calls endpoints that exist ─────────────────

_LITERAL_RE = re.compile(r'(?P<q>["\'`])(?P<path>/api/[^"\'`\s]*)(?P=q)')
_SKIP_DIRS = {"node_modules", "dist", "build"}
_SKIP_FILES = {"generated.ts"}


def _iter_frontend_sources(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.name in _SKIP_FILES or ".test." in path.name or ".spec." in path.name:
            continue
        files.append(path)
    return files


def _strip_comment_lines(text: str) -> str:
    """Drop ``//`` / ``/*`` / `` * `` lines so prose about routes is ignored."""
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("//", "/*", "*")):
            continue
        kept.append(line)
    return "\n".join(kept)


def scan_frontend_api_calls(root: Path) -> dict[str, set[str]]:
    """Map every literal ``/api/...`` path to the files that mention it."""
    found: dict[str, set[str]] = {}
    for file in _iter_frontend_sources(root):
        text = _strip_comment_lines(file.read_text(encoding="utf-8", errors="replace"))
        for match in _LITERAL_RE.finditer(text):
            path = match.group("path")
            if path == "/api" or " " in path:
                continue
            found.setdefault(path, set()).add(str(file.relative_to(root)))
    return found


def check_frontend_calls(spec: dict[str, Any]) -> CheckResult:
    frontend = REPO_ROOT / "frontend" / "src"
    result = CheckResult("contracts.frontend", True)
    if not frontend.is_dir():
        result.fail(f"缺少前端源码目录: {frontend}")
        return result

    backend = {_normalize_route_path(route.split(" ", 1)[1]) for route in backend_routes(spec)}
    used = scan_frontend_api_calls(frontend)
    for path in sorted(used):
        if _normalize_route_path(path) not in backend:
            where = ", ".join(sorted(used[path]))
            result.fail(f"前端调用了不存在的端点: {path} ({where})")

    result.detail = f"前端引用 {len(used)} 条端点，全部存在于后端"
    return result


# ── check: panel registry ↔ panel files ↔ routes ───────────────────


def _panel_names() -> list[str]:
    text = (REPO_ROOT / "frontend" / "src" / "panel-registry.ts").read_text(encoding="utf-8")
    block = text.split("export const PANEL_NAMES = [", 1)[1].split("] as const", 1)[0]
    return re.findall(r'"([^"]+)"', block)


def _route_names() -> set[str]:
    """Panel names declared in the ROUTES map.

    Entries are a mix of one-line objects and multi-line ones (``history``),
    so this matches the ``name: "..."`` literal anywhere in the file rather
    than assuming a line layout. The interface declaration uses
    ``name: PanelName;`` (no quotes) and is therefore not matched.
    """
    text = (REPO_ROOT / "frontend" / "src" / "router" / "routes.ts").read_text(encoding="utf-8")
    return set(re.findall(r'name: "([^"]+)"', text))


def check_panels() -> CheckResult:
    result = CheckResult("frontend.panels", True)
    names = _panel_names()
    routes = _route_names()
    panels_dir = REPO_ROOT / "frontend" / "src" / "panels"
    files = {
        path.stem[: -len("Panel")].lower()
        for path in panels_dir.glob("*Panel.tsx")
        if path.stem.lower().endswith("panel")
    }
    mapped = {name for name in names if name in files}
    missing = sorted(set(names) - files)
    for name in missing:
        result.fail(f"面板 {name!r} 在注册表中但没有对应的 *Panel.tsx")

    dead = sorted(files - set(names))
    for name in dead:
        result.warn(f"panels/{name}Panel.tsx 存在但不在注册表中（不会渲染）")

    for name in names:
        if name not in routes:
            result.fail(f"面板 {name!r} 缺少路由定义 (router/routes.ts)")

    registered = set(names)
    for feature in manifest.FEATURES:
        if feature.panel and feature.panel not in registered:
            result.fail(f"功能 {feature.name!r} 指向不存在的面板 {feature.panel!r}")

    result.detail = f"{len(mapped)}/{len(names)} 个面板有组件且有路由"
    return result


# ── check: schema migrations are contiguous and apply cleanly ───────


def _migration_versions(source: str) -> list[int]:
    block = source.split("_MIGRATIONS: list[tuple[int, str]] = [", 1)[1].split("\n]", 1)[0]
    versions: list[int] = []
    for chunk in block.split("\n    (")[1:]:
        # Each chunk starts with "\n        1,\n        \"\"\"..." — drop the
        # leading newline before reading the version line.
        first = chunk.strip().split("\n", 1)[0].strip().rstrip(",")
        if first.isdigit():
            versions.append(int(first))
    return versions


def check_database() -> CheckResult:
    from rwmod import database as db

    result = CheckResult("storage.migrations", True)
    source = (SRC_DIR / "rwmod" / "database.py").read_text(encoding="utf-8")
    versions = _migration_versions(source)
    expected = list(range(1, EXPECTED_SCHEMA_VERSION + 1))
    if sorted(versions) != expected:
        result.fail(f"迁移版本不连续: {versions} != {expected}")
    if db.SCHEMA_VERSION != EXPECTED_SCHEMA_VERSION:
        result.fail(f"SCHEMA_VERSION={db.SCHEMA_VERSION}，巡检期望 v{EXPECTED_SCHEMA_VERSION}")

    target = work_dir("db") / "fresh.db"
    original = db.DB_PATH
    db.DB_PATH = target
    try:
        db.close_db()
        db.init_db()
        first = _sqlite_user_version(target)
        db.init_db()  # idempotency: a second start must not re-run migrations
        second = _sqlite_user_version(target)
        tables = _sqlite_tables(target)
    finally:
        db.close_db()
        db.DB_PATH = original

    if first != EXPECTED_SCHEMA_VERSION or second != EXPECTED_SCHEMA_VERSION:
        result.fail(f"新库迁移后版本 {first}/{second}，期望 {EXPECTED_SCHEMA_VERSION}")
    missing = sorted(CORE_TABLES - tables)
    for table in missing:
        result.fail(f"迁移后缺少核心表: {table}")
    if result.ok:
        result.detail = f"v{EXPECTED_SCHEMA_VERSION} · {len(versions)} 个迁移 · {len(tables)} 张表"
    return result


def _sqlite_user_version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _sqlite_tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


# ── check: every module imports ─────────────────────────────────────


def check_imports() -> CheckResult:
    import rwmod  # noqa: F401  — proves the package root resolves first

    result = CheckResult("modules.import", True)
    package_root = SRC_DIR / "rwmod"
    failures: list[str] = []
    count = 0
    for path in sorted(package_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(SRC_DIR).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module_name = ".".join(parts)
        if not module_name or module_name == "rwmod":
            continue
        count += 1
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 — report, don't abort the sweep
            failures.append(f"{module_name}: {type(exc).__name__}: {exc}")
    for failure in failures:
        result.fail(f"模块导入失败: {failure}")
    result.detail = f"{count} 个模块导入成功"
    if failures:
        result.detail = f"{len(failures)}/{count} 个模块导入失败"
    return result


# ── check: CLI commands declared in the manifest exist ──────────────


def check_cli() -> CheckResult:
    import rwmod.cli as cli

    result = CheckResult("cli.commands", True)
    names: set[str] = set()
    for command in cli.app.registered_commands:
        name = command.name
        if not name and command.callback is not None:
            name = getattr(command.callback, "__name__", None)
        if name:
            names.add(name)
    missing = sorted(manifest.declared_cli() - names)
    for missing_command in missing:
        result.fail(f"功能声明的 CLI 命令不存在: {missing_command}")
    result.detail = f"{len(names)} 个命令，{len(manifest.declared_cli())} 个被功能依赖"
    return result


def run_static_checks(spec: dict[str, Any]) -> list[CheckResult]:
    """Run every static check, isolating failures so one bug cannot hide the rest."""
    checks: list[tuple[str, Callable[[], CheckResult]]] = [
        ("features.api", lambda: check_feature_routes(spec)),
        ("features.coverage", lambda: check_route_coverage(spec)),
        ("routes.mounted", lambda: check_router_mounting(spec)),
        ("contracts.generated", lambda: check_generated_types(spec)),
        ("contracts.frontend", lambda: check_frontend_calls(spec)),
        ("frontend.panels", check_panels),
        ("storage.migrations", check_database),
        ("modules.import", check_imports),
        ("cli.commands", check_cli),
    ]
    results: list[CheckResult] = []
    for name, func in checks:
        try:
            results.append(func())
        except Exception as exc:  # noqa: BLE001 — a crashed check is a failure
            crashed = CheckResult(name, False, detail=f"检查器异常: {type(exc).__name__}")
            crashed.fail(f"{type(exc).__name__}: {exc}")
            results.append(crashed)
    return results
