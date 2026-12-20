"""Conflicts router — local-modification approval for the parallel engine.

The parallel downloader stages new versions outside ``mods_dir`` and records
any locally modified/added files in ``pending_conflicts``. The UI lists those
rows (``GET /api/conflicts``) and submits one decision per file
(``POST /api/conflicts/{id}/resolve``).

This router only validates the request, calls the merge implementation, marks
the matching queue item done, logs an event and answers. The engine's
``resolve_conflict`` owns the filesystem merge, the ``installed_manifests``
update and deleting the pending row.

Failure contract (``errors.py``): missing row → 404, already handled → 409,
decision mismatch → 422, vanished instance → 404, unresolvable staged data
(missing manifest/file, unsafe path) → 409, never 500.
"""

from __future__ import annotations

import importlib
import json
from typing import Protocol

from fastapi import APIRouter, Depends

from rwmod.database import (
    events_append,
    get_pending_conflict,
    list_pending_conflicts,
)
from rwmod.deps import get_queue
from rwmod.errors import ConflictError, ModNotFoundError, RwmodError, ValidationError
from rwmod.models.schemas import (
    ConflictResolveRequest,
    ConflictResolveResponse,
    ConflictsResponse,
)

router = APIRouter(prefix="/api", tags=["conflicts"])


class _ConflictQueue(Protocol):
    """The one queue method this router needs (provided by DownloadQueue)."""

    def mark_conflict_resolved(self, instance_id: str, workshop_id: str) -> None: ...


def _resolve_conflict(conflict_row: dict, decisions: list[dict[str, str]]) -> int:
    """Call the parallel engine's merge implementation.

    Deliberately a module-level seam: the engine module is imported lazily so
    this router can be imported/tested independently, and tests monkeypatch
    ``rwmod.routers.conflicts._resolve_conflict`` instead of touching the
    engine. Returns the number of installed/handled files.
    """
    engine = importlib.import_module("rwmod.download.parallel_downloader")
    installed = engine.resolve_conflict(conflict_row, decisions)
    return int(installed)


def _map_resolve_error(exc: ValueError) -> RwmodError:
    """Map a merge pre-validation failure onto the ``errors.py`` contract."""
    engine = importlib.import_module("rwmod.download.parallel_downloader")
    if isinstance(exc, engine.ConflictInstanceNotFoundError):
        return ModNotFoundError(str(exc))
    return ConflictError(f"无法解决冲突: {exc}")


def _unprocessable(detail: str) -> ValidationError:
    """A ``ValidationError`` carrying the conflicts API's 422 status."""
    err = ValidationError(detail)
    err.status_code = 422
    return err


def _conflict_payload(row: dict) -> dict:
    """Map one ``pending_conflicts`` row onto the ``ConflictItem`` shape."""
    files: list[dict] = []
    for item in row.get("files") or []:
        if not isinstance(item, dict):
            continue
        files.append(
            {
                "path": str(item.get("path", "")),
                "reason": str(item.get("reason", "")),
                "old_sha1": item.get("old_sha1"),
                "new_sha1": item.get("new_sha1"),
            }
        )
    return {
        "id": int(row["id"]),
        "instance_id": str(row.get("instance_id", "")),
        "workshop_id": str(row.get("workshop_id", "")),
        "folder": str(row.get("folder", "")),
        "staging_dir": str(row.get("staging_dir", "")),
        "manifest_id": str(row.get("manifest_id") or ""),
        "files": files,
        "status": str(row.get("status") or "pending"),
        "created_at": int(row.get("created_at") or 0),
    }


@router.get("/conflicts", response_model=ConflictsResponse)
def list_conflicts():
    """List every pending conflict (all instances, oldest first)."""
    return {"conflicts": [_conflict_payload(row) for row in list_pending_conflicts(None)]}


@router.post("/conflicts/{id}/resolve", response_model=ConflictResolveResponse)
def resolve_conflict_route(
    id: int,
    payload: ConflictResolveRequest,
    queue: _ConflictQueue = Depends(get_queue),
):
    conflict_id = id
    row = get_pending_conflict(conflict_id)
    if row is None:
        raise ModNotFoundError(f"冲突不存在: {conflict_id}")
    if row.get("status") != "pending":
        raise ConflictError(f"冲突已处理，不能重复解决: {conflict_id}")

    # Every conflicting file needs exactly one decision, and nothing else may
    # appear in the body (a stale dialog must not silently drop a decision).
    expected = [
        str(item.get("path", "")) for item in (row.get("files") or []) if isinstance(item, dict)
    ]
    expected_set = set(expected)
    decisions = [{"path": d.path, "action": d.action} for d in payload.decisions]

    seen: set[str] = set()
    unknown: list[str] = []
    duplicate: list[str] = []
    for decision in decisions:
        path = decision["path"]
        if path not in expected_set:
            unknown.append(path)
        elif path in seen:
            duplicate.append(path)
        seen.add(path)
    missing = [path for path in expected if path not in seen]

    problems: list[str] = []
    if unknown:
        problems.append(f"未知文件: {', '.join(unknown)}")
    if duplicate:
        problems.append(f"重复决定: {', '.join(duplicate)}")
    if missing:
        problems.append(f"缺少决定: {', '.join(missing)}")
    if problems:
        raise _unprocessable("; ".join(problems))

    try:
        installed = _resolve_conflict(row, decisions)
    except ValueError as exc:
        # Pre-validation failed before any write (missing manifest / staged
        # file, unsafe path, deleted instance): map to 409/404, not a 500.
        raise _map_resolve_error(exc) from exc
    workshop_id = str(row["workshop_id"])
    queue.mark_conflict_resolved(str(row["instance_id"]), workshop_id)
    events_append(
        "success",
        "system",
        f"已处理本地修改冲突（Mod {workshop_id}）",
        detail=json.dumps({"conflict_id": conflict_id, "workshop_id": workshop_id}),
    )
    return {
        "ok": True,
        "id": conflict_id,
        "status": "resolved",
        "installed": int(installed),
    }
