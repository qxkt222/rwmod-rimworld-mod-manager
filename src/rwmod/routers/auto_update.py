"""Auto-update router — background update check and manual trigger.

``/api/auto-update/run`` used to answer 200 with ``{ok: false, msg}`` when a
check was already running; that is a conflict, so it now raises
``ConflictError`` (409) and the 200 body carries the check's counters only.
"""

from fastapi import APIRouter, Depends

from rwmod.autoupdate import AutoUpdateManager
from rwmod.config import Config
from rwmod.deps import get_autoupdate, get_config
from rwmod.errors import ConflictError
from rwmod.models.schemas import (
    UpdatePreviewItem,
    UpdatePreviewResponse,
)

router = APIRouter(prefix="/api", tags=["auto-update"])


@router.get("/auto-check/result")
def auto_check_result(
    au: AutoUpdateManager = Depends(get_autoupdate),
):
    return {"updates": au.last_result, "count": len(au.last_result)}


@router.post("/auto-check/clear")
def auto_check_clear(
    au: AutoUpdateManager = Depends(get_autoupdate),
):
    au.clear_result()
    return {"ok": True}


@router.get("/auto-update/status")
def auto_update_status(
    au: AutoUpdateManager = Depends(get_autoupdate),
):
    return {"running": au.is_running}


@router.get("/auto-update/preview", response_model=UpdatePreviewResponse)
def auto_update_preview(
    cfg: Config = Depends(get_config),
):
    """Preview what a one-click update would touch, flagging locked mods.

    Same failure contract as ``GET /api/mods/check-updates``: a fully failed
    check raises ``WorkshopError`` (502 through the error middleware); partial
    results are returned as-is with the rows that did arrive.
    """
    # Lazy import so tests can patch ``rwmod.workshop.check_mod_updates``.
    from rwmod.workshop import check_mod_updates

    result = check_mod_updates(str(cfg.mods_dir))
    locked = set(cfg.locked_mods)
    items: list[UpdatePreviewItem] = []
    for update in result["updates"]:
        wid = str(update.get("workshop_id", ""))
        name = str(update.get("name", "") or "")
        items.append(
            UpdatePreviewItem(
                workshop_id=wid,
                name=name,
                folder=str(update.get("folder", "") or ""),
                locked=wid in locked,
                remote_title=str(update.get("remote_title", name) or ""),
                time_updated=update.get("time_updated"),
            )
        )
    locked_count = sum(1 for item in items if item.locked)
    return UpdatePreviewResponse(
        updates=items,
        total=len(items),
        locked_count=locked_count,
        updatable_count=len(items) - locked_count,
    )


@router.post("/auto-update/run")
async def auto_update_run(
    au: AutoUpdateManager = Depends(get_autoupdate),
):
    result = await au.run_check()
    if not result.get("ok", True):
        raise ConflictError(str(result.get("msg") or "更新检查已在运行中"))
    return result
