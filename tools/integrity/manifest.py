"""Declarative feature registry for rwmod.

This is the contract the integrity check enforces: every user-facing feature
names the endpoints, CLI commands and panel it depends on. A refactor that
deletes or renames one of those fails the check *before* the UI silently
loses a feature.

Keep it in sync when adding a feature. A backend route that no feature claims
is reported as a warning (not a failure), so an endpoint added mid-refactor
does not block the gate — but it will show up in the report.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    """One user-facing capability and the surface it needs to exist."""

    name: str
    group: str
    api: tuple[str, ...] = ()
    cli: tuple[str, ...] = ()
    panel: str | None = None
    chain: str | None = None
    #: Additional chains for one feature (e.g. a behaviour chain plus a
    #: performance guard). ``chain`` stays the primary one for readability.
    extra_chains: tuple[str, ...] = ()
    note: str = ""


#: Route prefixes handled by the web shell itself, not by a business feature.
INFRA_ROUTES: tuple[str, ...] = (
    "GET /",
    "GET /api/docs",
    "GET /api/openapi.json",
    "GET /docs/oauth2-redirect",
    "GET /redoc",
)


FEATURES: tuple[Feature, ...] = (
    Feature(
        name="dashboard",
        group="概览",
        api=("GET /api/dashboard", "GET /api/status"),
        panel="dashboard",
        chain="api_readonly",
    ),
    Feature(
        name="download",
        group="获取",
        api=(
            "POST /api/download",
            "GET /api/download/stream",
            "GET /api/collection/preview/{collection_id}",
            "POST /api/import/collection",
            "GET /api/cache/workshop",
            "POST /api/cache/workshop/clean",
        ),
        cli=("download", "import", "import-collection"),
        panel="download",
        chain="download_pipeline",
        note="SteamCMD 下载 + 合集展开",
    ),
    Feature(
        name="search",
        group="获取",
        api=("GET /api/search", "GET /api/workshop/{mod_id}"),
        panel="search",
    ),
    Feature(
        name="import",
        group="获取",
        api=("POST /api/import/file", "POST /api/import/sort"),
        cli=("import-sort",),
        panel="import",
        chain="import_analysis",
        note="本地 ModsConfig/Modlist 解析（下载走 SteamCMD，不在链路内）",
    ),
    Feature(
        name="queue",
        group="获取",
        api=(
            "GET /api/queue",
            "POST /api/queue/add",
            "POST /api/queue/start",
            "POST /api/queue/clear",
            "POST /api/queue/pause",
            "POST /api/queue/resume",
            "POST /api/queue/retry",
            "DELETE /api/queue/{mod_id}",
        ),
        panel="queue",
        chain="queue_state",
    ),
    Feature(
        name="update",
        group="获取",
        api=(
            "GET /api/mods/check-updates",
            "GET /api/auto-update/preview",
            "POST /api/auto-update/run",
            "GET /api/auto-update/status",
        ),
        panel="queue",
        chain="update_contract",
        extra_chains=("auto_update_state",),
    ),
    Feature(
        name="auto-check",
        group="获取",
        api=("POST /api/auto-check/clear", "GET /api/auto-check/result"),
        panel="queue",
        chain="auto_update_state",
    ),
    Feature(
        name="mods",
        group="整理",
        api=(
            "GET /api/mods",
            "POST /api/mods/active",
            "GET /api/mods/locks",
            "POST /api/mods/locks",
            "GET /api/mods/health",
            "GET /api/mods/compatibility",
            "GET /api/mods/export",
            "GET /api/mods/export-collection",
            "GET /api/mods/localization",
            "POST /api/mods/dependencies",
            "POST /api/mods/batch/delete",
            "POST /api/mods/batch/download",
            "POST /api/mods/import-local",
        ),
        cli=("list",),
        panel="mods",
        chain="modsconfig_edit",
        extra_chains=("mods_list_perf", "mods_health"),
    ),
    Feature(
        name="rimsort",
        group="整理",
        api=(
            "GET /api/rimsort/check-order",
            "POST /api/rimsort/sort",
            "POST /api/rimsort/apply",
            "POST /api/rimsort/generate",
            "POST /api/rimsort/compare",
            "POST /api/rimsort/compare-file",
            "GET /api/rimsort/steamdb/status",
            "POST /api/rimsort/steamdb/refresh",
        ),
        cli=("compat", "check-order"),
        panel="rimsort",
        chain="sort_order",
    ),
    Feature(
        name="compat",
        group="整理",
        api=("GET /api/compat/check",),
        panel="rimsort",
        chain="compat_check",
    ),
    Feature(
        name="profiles",
        group="整理",
        api=(
            "GET /api/profiles",
            "POST /api/profiles/save",
            "POST /api/profiles/diff",
            "POST /api/profiles/{name}/restore",
            "DELETE /api/profiles/{name}",
        ),
        cli=("profile-save", "profile-list", "profile-restore", "profile-delete"),
        panel="profiles",
        chain="profile_roundtrip",
    ),
    Feature(
        name="backups",
        group="数据",
        api=(
            "GET /api/backups",
            "POST /api/backups/{workshop_id}/restore",
            "DELETE /api/backups/{filename}",
            "POST /api/backups/cleanup",
        ),
        cli=("backup-list", "backup-restore", "backup-cleanup"),
        panel="backups",
        chain="backup_restore",
    ),
    Feature(
        name="saves",
        group="数据",
        api=(
            "GET /api/saves",
            "GET /api/saves/{save_name}",
            "GET /api/saves/{save_name}/health",
            "POST /api/saves/analyze",
            "POST /api/saves/{save_name}/download-missing",
        ),
        panel="saves",
        chain="saves_analyze",
    ),
    Feature(
        name="tags",
        group="数据",
        api=(
            "GET /api/tags",
            "GET /api/tags/by-tag/{tag}",
            "GET /api/tags/{mod_folder}",
            "POST /api/tags/{mod_folder}",
            "DELETE /api/tags/{mod_folder}",
            "DELETE /api/tags/{mod_folder}/{tag}",
        ),
        panel="tags",
        chain="tag_crud",
    ),
    Feature(
        name="history",
        group="数据",
        api=("GET /api/history", "GET /api/history/stats", "POST /api/history/clear"),
        panel="history",
        chain="history_roundtrip",
    ),
    Feature(
        name="mod-settings",
        group="数据",
        api=(
            "GET /api/mod-settings",
            "GET /api/mod-settings/{filename}",
            "PUT /api/mod-settings/{filename}",
            "POST /api/mod-settings/{filename}/restore",
            "POST /api/mod-settings/backup-all",
            "GET /api/mod-settings/backups",
        ),
        panel="settings",
        chain="mod_settings_roundtrip",
    ),
    Feature(
        name="config",
        group="系统",
        api=(
            "GET /api/config",
            "POST /api/config",
            "POST /api/config/instances",
            "POST /api/config/instances/{instance_id}/activate",
            "DELETE /api/config/instances/{instance_id}",
        ),
        cli=("setup", "config"),
        panel="config",
        chain="instances",
    ),
    Feature(
        name="transfer",
        group="系统",
        api=("POST /api/transfer/export", "POST /api/transfer/import"),
        panel="backups",
        chain="transfer_roundtrip",
    ),
    Feature(
        name="undo",
        group="系统",
        api=("GET /api/undo", "POST /api/undo"),
        chain="undo_restore",
    ),
    Feature(
        name="locale",
        group="系统",
        api=("GET /api/locale", "POST /api/locale"),
        panel="config",
        chain="locale_roundtrip",
    ),
    Feature(
        name="onboarding",
        group="系统",
        api=("GET /api/onboarding/check", "GET /api/steamcmd/check"),
        panel="config",
        chain="onboarding_check",
    ),
    Feature(
        name="metrics",
        group="系统",
        api=("GET /metrics",),
        chain="metrics_scrape",
    ),
    Feature(
        name="events",
        group="系统",
        api=("GET /api/events", "POST /api/events", "POST /api/events/clear"),
        panel=None,
        chain="events_persist",
        note="通知/事件日志，保留最近 2000 条",
    ),
    Feature(
        name="conflicts",
        group="获取",
        api=("GET /api/conflicts", "POST /api/conflicts/{id}/resolve"),
        note="并行下载引擎的本地修改冲突审批（逐文件覆盖/保留）",
    ),
)


def declared_api() -> set[str]:
    """Every ``METHOD /path`` pair at least one feature depends on."""
    return {route for feature in FEATURES for route in feature.api}


def declared_cli() -> set[str]:
    return {command for feature in FEATURES for command in feature.cli}


def chain_names() -> list[str]:
    """Every chain a feature declares, primary first, duplicates removed."""
    ordered: list[str] = []
    for feature in FEATURES:
        for name in ((feature.chain,) if feature.chain else ()) + feature.extra_chains:
            if name and name not in ordered:
                ordered.append(name)
    return ordered
