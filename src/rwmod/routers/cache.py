"""Workshop cache router — inspect and clean SteamCMD's workshop content dir.

``GET /api/cache/workshop`` reports usage and which cached items correspond to
installed Mods; ``POST /api/cache/workshop/clean`` removes orphan (uninstalled)
cache directories by default. Failure contract (``errors.py``): a missing cache
directory is a 400 (``ConfigError``), an invalid clean request a 400
(``ValidationError``).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from rwmod.config import Config
from rwmod.deps import get_config
from rwmod.models.schemas import (
    WorkshopCacheCleanRequest,
    WorkshopCacheCleanResponse,
    WorkshopCacheResponse,
)
from rwmod.workshop_cache import clean_workshop_cache, scan_workshop_cache

router = APIRouter(prefix="/api/cache", tags=["cache"])


@router.get("/workshop", response_model=WorkshopCacheResponse)
def workshop_cache(cfg: Config = Depends(get_config)):
    """Return cached workshop item usage annotated with installed folders."""
    return scan_workshop_cache(cfg.steamcmd_path, cfg.mods_dir)


@router.post("/workshop/clean", response_model=WorkshopCacheCleanResponse)
def workshop_cache_clean(
    payload: WorkshopCacheCleanRequest | None = None,
    cfg: Config = Depends(get_config),
):
    """Delete orphan workshop cache items (or explicitly listed ids)."""
    workshop_ids = payload.workshop_ids if payload is not None else None
    orphan_only = payload.orphan_only if payload is not None else True
    return clean_workshop_cache(
        cfg.steamcmd_path,
        cfg.mods_dir,
        workshop_ids=workshop_ids,
        orphan_only=orphan_only,
    )
