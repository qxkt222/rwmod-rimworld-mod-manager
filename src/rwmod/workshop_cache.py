"""Workshop cache management — scan and clean SteamCMD's workshop content dir.

SteamCMD stores every downloaded workshop item under
``<steamcmd_dir>/steamapps/workshop/content/294100/<workshop_id>``. Many of
those folders outlive the installed Mod (re-downloads, removed mods, abandoned
downloads), so this module reports their disk usage and compares them with the
mods installed in ``mods_dir`` to find orphans that can be removed safely.

Pure filesystem/DB logic; the HTTP surface lives in ``routers/cache.py``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from rwmod import database
from rwmod.errors import ConfigError, ValidationError
from rwmod.steamcmd import SteamCMD

__all__ = ["scan_workshop_cache", "clean_workshop_cache"]


def _zero_summary(content_dir: Path) -> dict:
    return {
        "content_dir": str(content_dir),
        "exists": False,
        "total_items": 0,
        "total_bytes": 0,
        "installed_items": 0,
        "installed_bytes": 0,
        "orphan_items": 0,
        "orphan_bytes": 0,
        "items": [],
    }


def _is_link(entry: os.DirEntry[str]) -> bool:
    """True for symlinks and Windows junctions/reparse points (never followed)."""
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    is_junction = getattr(entry, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return True
    return False


def _measure_dir(root: Path) -> tuple[int, int]:
    """Return ``(total_bytes, file_count)`` for the tree under ``root``.

    Symlinks and reparse points are skipped entirely — neither their own size
    nor anything they point at is counted (a junction could otherwise point
    back at a parent and loop forever, or inflate the total with unrelated
    data).
    """
    total_bytes = 0
    files = 0
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if _is_link(entry):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, files


def _db_installed_map(workshop_ids: list[str], instance_id: str | None) -> dict[str, list[str]]:
    """Query ``local_mod_metadata`` for workshop_id → folders; ``{}`` on DB errors."""
    if not workshop_ids:
        return {}
    try:
        return database.find_local_mods_by_workshop_ids(workshop_ids, instance_id=instance_id)
    except Exception:  # noqa: BLE001 — DB unavailable must not break a cache scan
        return {}


def _scan_mods_dir(mods_dir: Path, workshop_ids: set[str]) -> dict[str, str]:
    """Map workshop_id → folder by reading ``About/PublishedFileId.txt``."""
    found: dict[str, str] = {}
    if not workshop_ids or not mods_dir.is_dir():
        return found
    try:
        entries = list(os.scandir(mods_dir))
    except OSError:
        return found
    for entry in entries:
        if _is_link(entry) or not entry.is_dir(follow_symlinks=False):
            continue
        pf = Path(entry.path) / "About" / "PublishedFileId.txt"
        try:
            if not pf.exists():
                continue
            wid = pf.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if wid in workshop_ids and wid not in found:
            found[wid] = entry.name
    return found


def _installed_folders(
    workshop_ids: list[str],
    mods_dir: Path | None,
    instance_id: str | None,
) -> dict[str, str]:
    """Resolve installed workshop ids to folder names.

    Priority: DB index (``local_mod_metadata``) first, then a scan of
    ``mods_dir`` for ids the DB has no live folder for. When ``mods_dir`` is
    ``None`` the DB rows are trusted as-is and no directory scan happens.
    """
    by_db = _db_installed_map(workshop_ids, instance_id)
    installed: dict[str, str] = {}
    if mods_dir is None:
        for wid, folders in by_db.items():
            if folders:
                installed[wid] = folders[0]
        return installed

    for wid, folders in by_db.items():
        for folder in folders:
            if (mods_dir / folder).is_dir():
                installed[wid] = folder
                break

    missing = set(workshop_ids) - set(installed)
    if missing:
        installed.update(_scan_mods_dir(mods_dir, missing))
    return installed


def scan_workshop_cache(
    steamcmd_path: Path,
    mods_dir: Path | None = None,
    instance_id: str | None = None,
) -> dict:
    """Scan SteamCMD's workshop content dir and classify items as installed/orphan.

    Numeric direct subdirectories are cache items; anything else is ignored.
    Items are sorted by size descending (ties by workshop id). When the cache
    directory does not exist, returns an ``exists=False`` zero-value summary.
    """
    content_dir = SteamCMD(steamcmd_path).workshop_content_dir
    if not content_dir.is_dir():
        return _zero_summary(content_dir)

    raw: list[tuple[str, Path, int]] = []
    try:
        with os.scandir(content_dir) as it:
            for entry in it:
                if not entry.name.isdigit():
                    continue
                if _is_link(entry) or not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    modified_at = int(entry.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    modified_at = 0
                raw.append((entry.name, Path(entry.path), modified_at))
    except OSError:
        return _zero_summary(content_dir)

    workshop_ids = [wid for wid, _path, _mtime in raw]
    installed_map = _installed_folders(workshop_ids, mods_dir, instance_id)

    items: list[dict] = []
    for wid, path, modified_at in raw:
        size_bytes, files = _measure_dir(path)
        folder = installed_map.get(wid)
        items.append(
            {
                "workshop_id": wid,
                "bytes": size_bytes,
                "files": files,
                "modified_at": modified_at,
                "installed": folder is not None,
                "folder": folder,
            }
        )

    items.sort(key=lambda item: (-item["bytes"], item["workshop_id"]))
    installed_items = [i for i in items if i["installed"]]
    orphan_items = [i for i in items if not i["installed"]]

    return {
        "content_dir": str(content_dir),
        "exists": True,
        "total_items": len(items),
        "total_bytes": sum(i["bytes"] for i in items),
        "installed_items": len(installed_items),
        "installed_bytes": sum(i["bytes"] for i in installed_items),
        "orphan_items": len(orphan_items),
        "orphan_bytes": sum(i["bytes"] for i in orphan_items),
        "items": items,
    }


def _fmt_bytes(n: int) -> str:
    """Human-readable size matching the frontend ``fmtBytes`` format."""
    if not n or n <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(n)
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024
        idx += 1
    if idx == 0:
        return f"{int(value)} B"
    return f"{value:.0f} {units[idx]}" if value >= 100 else f"{value:.1f} {units[idx]}"


def clean_workshop_cache(
    steamcmd_path: Path,
    mods_dir: Path,
    workshop_ids: list[str] | None = None,
    orphan_only: bool = True,
    instance_id: str | None = None,
) -> dict:
    """Delete cached workshop item directories.

    Targeting rules:
    * ``workshop_ids`` given → only those ids (non-numeric or missing ids are
      skipped); with ``orphan_only=True`` installed items are skipped too.
    * ``workshop_ids`` omitted → every orphan item.
    * ``orphan_only=False`` is only accepted together with explicit
      ``workshop_ids``; otherwise a ``ValidationError`` (400) is raised.

    Every deletion target must resolve to a direct child of the content dir.
    Writes one ``info``/``download`` event describing the freed space.
    """
    content_dir = SteamCMD(steamcmd_path).workshop_content_dir
    if not content_dir.is_dir():
        raise ConfigError(f"Workshop 缓存目录不存在: {content_dir}")
    if not orphan_only and not workshop_ids:
        raise ValidationError("orphan_only=False 时需要显式指定 workshop_ids")

    scan = scan_workshop_cache(steamcmd_path, mods_dir, instance_id=instance_id)
    by_id = {item["workshop_id"]: item for item in scan["items"]}
    resolved_root = content_dir.resolve()

    targets: list[dict] = []
    skipped: list[str] = []
    if workshop_ids is not None:
        seen: set[str] = set()
        for raw_id in workshop_ids:
            wid = str(raw_id).strip()
            if not wid.isdigit():
                skipped.append(wid)
                continue
            if wid in seen:
                continue
            seen.add(wid)
            item = by_id.get(wid)
            if item is None:
                skipped.append(wid)
                continue
            if orphan_only and item["installed"]:
                skipped.append(wid)
                continue
            targets.append(item)
    else:
        targets = [item for item in scan["items"] if not item["installed"]]

    removed_ids: list[str] = []
    freed_bytes = 0
    for item in targets:
        wid = item["workshop_id"]
        path = content_dir / wid
        try:
            resolved = path.resolve()
        except OSError:
            skipped.append(wid)
            continue
        # Path safety: the target must be a real directory directly inside the
        # content dir (the isdigit check already blocks separators / dot-dot).
        if resolved.parent != resolved_root or path.is_symlink() or not path.is_dir():
            skipped.append(wid)
            continue
        try:
            shutil.rmtree(path)
        except OSError:
            skipped.append(wid)
            continue
        removed_ids.append(wid)
        freed_bytes += int(item["bytes"])

    removed = len(removed_ids)
    freed_human = _fmt_bytes(freed_bytes)
    database.events_append(
        "info",
        "download",
        f"已清理 Workshop 缓存 {removed} 项，释放 {freed_human}",
        "",
    )
    return {
        "removed": removed,
        "freed_bytes": freed_bytes,
        "removed_ids": removed_ids,
        "skipped": skipped,
    }
