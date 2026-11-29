"""Baseline snapshot + diff.

The baseline records what the project looked like the last time the check
passed. A later run fails when something it depended on **disappears** —
a route, a panel, a feature, a feature's endpoint, or a check itself. New
additions are reported as notes, so normal feature work does not turn the
gate red.

Regenerate deliberately after an intentional removal::

    python -m tools.integrity --update-baseline
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from . import manifest
from .checks import backend_routes

BASELINE_PATH = Path(__file__).resolve().parent / "baseline.json"
SNAPSHOT_SCHEMA = 2


def _schema_fields(spec: dict[str, Any]) -> dict[str, list[str]]:
    """Top-level property names per component model.

    Field names are the wire contract the frontend types are generated from;
    dropping one is a breaking change even when the model itself survives.
    """
    schemas = spec.get("components", {}).get("schemas", {})
    return {
        name: sorted((schema.get("properties") or {}).keys()) for name, schema in schemas.items()
    }


def build_snapshot(spec: dict[str, Any], check_names: list[str]) -> dict[str, Any]:
    return {
        "schema": SNAPSHOT_SCHEMA,
        "routes": sorted(backend_routes(spec)),
        "panels": sorted(_panel_names()),
        "features": {
            feature.name: {
                "api": sorted(feature.api),
                "cli": sorted(feature.cli),
            }
            for feature in manifest.FEATURES
        },
        "schemas": _schema_fields(spec),
        "checks": sorted(check_names),
    }


def _panel_names() -> list[str]:
    from .checks import _panel_names as read_panels  # noqa: PLC2701 — same package

    return read_panels()


class BaselineError(RuntimeError):
    """The baseline file exists but cannot be used.

    Deliberately distinct from "no baseline yet": treating a corrupt or
    version-incompatible file as absent would silently disable the whole
    regression guard while the check still reports green.
    """


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, Any] | None:
    """Return the snapshot, ``None`` when no baseline has been written yet.

    Raises :class:`BaselineError` when the file exists but is unreadable,
    malformed, or written by an incompatible schema.
    """
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BaselineError(f"基线文件损坏，无法比较: {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SNAPSHOT_SCHEMA:
        raise BaselineError(
            f"基线 schema 不兼容（需要 {SNAPSHOT_SCHEMA}），请 --update-baseline: {path}"
        )
    return cast(dict[str, Any], data)


def save_baseline(snapshot: dict[str, Any], path: Path = BASELINE_PATH) -> None:
    path.write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return ``(breaking_failures, informational_notes)``."""
    failures: list[str] = []
    notes: list[str] = []

    for key, label in (("routes", "路由"), ("panels", "面板"), ("checks", "检查项")):
        removed = sorted(set(old.get(key, [])) - set(new.get(key, [])))
        added = sorted(set(new.get(key, [])) - set(old.get(key, [])))
        for item in removed:
            failures.append(f"{label}消失: {item}")
        for item in added:
            notes.append(f"新增{label}: {item}")

    old_features = old.get("features", {})
    new_features = new.get("features", {})
    for name in sorted(set(old_features) - set(new_features)):
        failures.append(f"功能消失: {name}")
    for name in sorted(set(new_features) - set(old_features)):
        notes.append(f"新增功能: {name}")
    for name in sorted(set(old_features) & set(new_features)):
        old_api = set(old_features[name].get("api", []))
        new_api = set(new_features[name].get("api", []))
        for route in sorted(old_api - new_api):
            failures.append(f"功能 {name} 失去路由: {route}")
        for route in sorted(new_api - old_api):
            notes.append(f"功能 {name} 新增路由: {route}")

    old_schemas = old.get("schemas", {})
    new_schemas = new.get("schemas", {})
    for name in sorted(set(old_schemas) - set(new_schemas)):
        failures.append(f"响应模型消失: {name}")
    for name in sorted(set(new_schemas) - set(old_schemas)):
        notes.append(f"新增响应模型: {name}")
    for name in sorted(set(old_schemas) & set(new_schemas)):
        old_fields = set(old_schemas[name])
        new_fields = set(new_schemas[name])
        for field in sorted(old_fields - new_fields):
            failures.append(f"模型 {name} 失去字段: {field}")
        for field in sorted(new_fields - old_fields):
            notes.append(f"模型 {name} 新增字段: {field}")

    return failures, notes
