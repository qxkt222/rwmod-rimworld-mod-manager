"""Save-file health check — missing mods, version mismatches, load-order issues.

Builds on the existing save parser (``parse_save_mods`` / ``_extract_game_version``)
and the shared metadata cache (``get_cached_mods``) so the verdict matches what
the rest of rwmod considers "installed" (packageId compared case-insensitively
through ``package_id_key``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from rwmod.config import Config
from rwmod.metadata import ModMeta, package_id_key
from rwmod.mod_cache import get_cached_mods
from rwmod.mod_rules import (
    CORE_PACKAGE_ID,
    HARMONY_PACKAGE_IDS,
    OFFICIAL_PACKAGE_IDS,
    normalize_package_id,
)
from rwmod.save_parser import _extract_game_version, parse_save_mods
from rwmod.version_support import detect_rimworld_version

__all__ = ["check_save_health"]

_OFFICIAL_NORMS = frozenset(normalize_package_id(pid) for pid in OFFICIAL_PACKAGE_IDS)
_HARMONY_NORMS = frozenset(normalize_package_id(pid) for pid in HARMONY_PACKAGE_IDS)
_CORE_NORM = normalize_package_id(CORE_PACKAGE_ID)
_VERSION_RE = re.compile(r"(\d+\.\d+)")

_LOAD_ORDER_SUGGESTION = "在 ModsConfig 中调整加载顺序，或使用整理功能（排序）重新生成加载顺序。"


def _major_minor(version: str | None) -> str | None:
    """Extract the ``major.minor`` part of a version string, else ``None``."""
    if not version:
        return None
    m = _VERSION_RE.search(version.strip())
    return m.group(1) if m else None


def _preview(ids: list[str], limit: int = 10) -> str:
    shown = ", ".join(ids[:limit])
    if len(ids) > limit:
        return f"{shown} 等 {len(ids)} 个"
    return shown


def _issue(
    code: str,
    severity: str,
    message: str,
    mods: list[str],
    suggestion: str,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "mods": mods,
        "suggestion": suggestion,
    }


def _check_missing(
    required: list[str], installed_keys: set[str], save_stem: str
) -> list[dict[str, Any]]:
    missing = [pid for pid in required if package_id_key(pid) not in installed_keys]
    if not missing:
        return []
    return [
        _issue(
            "missing_mod",
            "error",
            f"存档引用了 {len(missing)} 个未安装的 Mod：{_preview(missing)}",
            missing,
            f"使用 POST /api/saves/{save_stem}/download-missing 下载缺失 Mod，"
            "或手动安装后重新扫描。",
        )
    ]


def _check_versions(
    required: list[str],
    installed_by_key: dict[str, ModMeta],
    save_version: str | None,
    config: Config,
) -> list[dict[str, Any]]:
    target_mm = _major_minor(save_version)
    target_label = save_version or ""
    if target_mm is None:
        detected = detect_rimworld_version(config.rimworld_dir)
        target_mm = _major_minor(detected)
        target_label = detected or ""
    if target_mm is None:
        # Neither the save nor the install tells us the game version — never
        # guess, a false mismatch is worse than a silent skip.
        return []

    issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pid in required:
        key = package_id_key(pid)
        if not key or key in seen:
            continue
        seen.add(key)
        meta = installed_by_key.get(key)
        if meta is None or not meta.supported_versions:
            continue
        supported_mm = {mm for v in meta.supported_versions if (mm := _major_minor(v)) is not None}
        if not supported_mm:  # unparsable declarations — stay conservative
            continue
        if target_mm in supported_mm:
            continue
        mod_id = meta.package_id or pid
        label = meta.name if meta.name and meta.name != "?" else mod_id
        supported_text = ", ".join(meta.supported_versions)
        issues.append(
            _issue(
                "version_mismatch",
                "warn",
                f"Mod「{label}」({mod_id}) 声明支持游戏版本 {supported_text}，"
                f"与存档版本 {target_label} 不匹配",
                [mod_id],
                "更新该 Mod 到支持当前游戏版本的版本，或在对应版本的游戏下运行此存档。",
            )
        )
    return issues


def _check_load_order(required: list[str]) -> list[dict[str, Any]]:
    norms = [normalize_package_id(pid) for pid in required]
    issues: list[dict[str, Any]] = []

    core_positions = [i for i, norm in enumerate(norms) if norm == _CORE_NORM]
    if core_positions:
        pos = core_positions[0]
        # Harmony may sit before Core (both anchors are valid); anything else
        # before Core is an inversion.
        before = [required[i] for i in range(pos) if norms[i] not in _HARMONY_NORMS]
        if before:
            issues.append(
                _issue(
                    "load_order",
                    "warn",
                    f"Core ({CORE_PACKAGE_ID}) 必须排在最前，但当前位于第 {pos + 1} 位，"
                    f"排在「{before[0]}」之后",
                    [CORE_PACKAGE_ID],
                    _LOAD_ORDER_SUGGESTION,
                )
            )

    harmony_positions = [i for i, norm in enumerate(norms) if norm in _HARMONY_NORMS]
    if harmony_positions:
        pos = harmony_positions[0]
        before = [required[i] for i in range(pos) if norms[i] not in _OFFICIAL_NORMS]
        if before:
            issues.append(
                _issue(
                    "load_order",
                    "warn",
                    f"Harmony 应排在除 Core/DLC 外的所有 Mod 之前，但当前位于第 {pos + 1} 位，"
                    f"排在「{before[0]}」之后",
                    [required[pos]],
                    _LOAD_ORDER_SUGGESTION,
                )
            )
    return issues


def check_save_health(config: Config, save_path: Path) -> dict[str, Any]:
    """Run every save health check and return the response dict.

    Checks, in order:
    1. ``missing_mod`` (error) — packageIds referenced by the save but not installed.
    2. ``version_mismatch`` (warn) — installed mods whose ``supportedVersions`` do
       not include the save's major.minor game version (detected install version
       is the fallback; skipped when neither side is known).
    3. ``load_order`` (warn) — Core not first / Harmony after a community mod.
    """
    required = parse_save_mods(save_path)
    save_version = _extract_game_version(save_path)

    metas = get_cached_mods(config.mods_dir)
    installed_keys = {package_id_key(m.package_id) for m in metas if m.package_id}
    installed_by_key: dict[str, ModMeta] = {}
    for meta in metas:
        key = package_id_key(meta.package_id)
        if key and key not in installed_by_key:
            installed_by_key[key] = meta

    issues: list[dict[str, Any]] = []
    issues.extend(_check_missing(required, installed_keys, save_path.stem))
    issues.extend(_check_versions(required, installed_by_key, save_version, config))
    issues.extend(_check_load_order(required))

    return {
        "save": save_path.name,
        "game_version": save_version or "",
        "total_mods": len(required),
        "ok": not any(issue["severity"] == "error" for issue in issues),
        "issues": issues,
    }
