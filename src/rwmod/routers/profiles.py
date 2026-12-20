"""Profiles router.

Failure contract: missing profiles raise ``ModNotFoundError`` (404), bad input
raises ``ValidationError`` (400) and a write failure raises ``RwmodError``
(500). The 200 bodies below carry data only.
"""

from fastapi import APIRouter, Depends

from rwmod.config import Config
from rwmod.deps import get_config
from rwmod.errors import ModNotFoundError, RwmodError, ValidationError
from rwmod.metadata import package_id_key
from rwmod.models.schemas import (
    OkResponse,
    ProfileDiffRequest,
    ProfileDiffResponse,
    ProfileListResponse,
    ProfileSaveRequest,
    ProfileSaveResponse,
)

router = APIRouter(prefix="/api", tags=["profiles"])

#: Pseudo profile name that stands for the live ModsConfig.xml.
CURRENT_MODSCONFIG = "@current"


def _profile_error(msg: str) -> Exception:
    """Map a profile module result message onto the right status code.

    ``profile.*`` keeps its ``{ok, msg}`` result contract for the CLI; the HTTP
    layer is where a failure must become a status code (CLAUDE.md).
    """
    if "不存在" in msg:
        return ModNotFoundError(msg)
    if "XML" in msg:
        return ValidationError(msg)
    return RwmodError(msg)


def _raise_on_failure(result: dict) -> dict:
    if not result.get("ok"):
        raise _profile_error(str(result.get("msg") or "操作失败"))
    return result


@router.get("/profiles", response_model=ProfileListResponse)
def list_profiles(
    cfg: Config = Depends(get_config),
):
    from rwmod.profile import list_profiles as _list
    from rwmod.profile import resolve_modsconfig_path

    return {
        "profiles": _list(),
        "modsconfig_path": str(path)
        if (path := resolve_modsconfig_path(cfg.rimworld_dir, config_dir=cfg.config_dir))
        else None,
    }


@router.post("/profiles/save", response_model=ProfileSaveResponse)
def save_profile(
    payload: ProfileSaveRequest,
    cfg: Config = Depends(get_config),
):
    name: str = payload.name.strip()
    if not name:
        raise ValidationError("需要提供 profile 名称")
    from rwmod.profile import resolve_modsconfig_path
    from rwmod.profile import save_profile as _save

    source = resolve_modsconfig_path(cfg.rimworld_dir, config_dir=cfg.config_dir)
    if not source:
        from rwmod.rimsort import generate_modsconfig

        return _raise_on_failure(_save(name, generate_modsconfig(cfg.mods_dir)))
    return _raise_on_failure(_save(name, source))


def _resolve_active_mod_ids(ref: str, cfg: Config) -> list[str]:
    """Return the activeMods ids for one diff side (``@current`` or a profile)."""
    from rwmod.modsconfig_edit import read_active_mods
    from rwmod.profile import (
        InvalidProfileNameError,
        ProfileNotFoundError,
        modsconfig_target,
        parse_active_mods_text,
        read_profile_text,
    )

    if ref == CURRENT_MODSCONFIG:
        target = modsconfig_target(cfg.rimworld_dir, cfg.config_dir)
        if not target.exists():
            raise ModNotFoundError(f"未找到当前 ModsConfig.xml: {target}")
        return read_active_mods(target)
    try:
        text = read_profile_text(cfg.active_instance, ref)
    except InvalidProfileNameError as e:
        raise ValidationError(str(e)) from e
    except ProfileNotFoundError as e:
        raise ModNotFoundError(str(e)) from e
    return parse_active_mods_text(text)


def _installed_mod_names(cfg: Config) -> dict[str, str]:
    """Best-effort normalized packageId → display name map; failures yield {}."""
    from rwmod.mod_cache import get_cached_mods

    try:
        metas = get_cached_mods(cfg.mods_dir)
    except Exception:  # noqa: BLE001 — name enrichment must never fail the diff
        return {}
    return {package_id_key(m.package_id): m.name for m in metas if m.package_id}


@router.post("/profiles/diff", response_model=ProfileDiffResponse)
def diff_profiles(
    payload: ProfileDiffRequest,
    cfg: Config = Depends(get_config),
):
    from rwmod.profile import diff_active_mod_lists

    left = payload.left.strip()
    right = payload.right.strip()
    if not left or not right:
        raise ValidationError("需要提供对比双方（@current 或档案名）")

    left_ids = _resolve_active_mod_ids(left, cfg)
    right_ids = _resolve_active_mod_ids(right, cfg)
    diff = diff_active_mod_lists(left_ids, right_ids)
    names = _installed_mod_names(cfg)

    def _entries(ids: list[str]) -> list[dict[str, str]]:
        return [{"package_id": pid, "name": names.get(package_id_key(pid), "")} for pid in ids]

    return {
        "left": left,
        "right": right,
        "left_count": len(left_ids),
        "right_count": len(right_ids),
        "only_left": _entries(diff["only_left"]),
        "only_right": _entries(diff["only_right"]),
        "common_count": diff["common_count"],
        "order_changed": diff["order_changed"],
    }


@router.post("/profiles/{name}/restore", response_model=ProfileSaveResponse)
def restore_profile(
    name: str,
    cfg: Config = Depends(get_config),
):
    from rwmod.profile import modsconfig_target
    from rwmod.profile import restore_profile as _restore
    from rwmod.undo import snapshot_modsconfig

    # Sandbox-checked; cfg.config_dir (when set) wins over LocalLow discovery.
    target = modsconfig_target(cfg.rimworld_dir, cfg.config_dir)
    if target.exists():
        snapshot_modsconfig(target, label="restore")
    return _raise_on_failure(_restore(name, target))


@router.delete("/profiles/{name}", response_model=OkResponse)
def delete_profile(
    name: str,
):
    from rwmod.profile import delete_profile as _delete

    if not _delete(name):
        raise ModNotFoundError(f"Profile 不存在: {name}")
    return {"ok": True}
