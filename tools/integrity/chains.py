"""Behavioural chains — drive real modules through a full use-case.

Each chain is a miniature end-to-end scenario: create files in the sandbox,
call the same functions the routers call, and assert the observable outcome
(what got written, what got backed up, what order came out). This is the part
that answers "这条功能链路还能不能用", which unit tests alone can miss when a
refactor keeps every function individually green but breaks the sequence.

All paths are inside the throwaway sandbox HOME (see ``sandbox.py``).
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .checks import CheckResult

_BOM = b"\xef\xbb\xbf"


# ── fixtures ────────────────────────────────────────────────────────


def _modsconfig_bytes(active: list[str]) -> bytes:
    body = (
        '<?xml version="1.0" encoding="utf-8"?>\r\n'
        "<ModsConfigData>\r\n"
        "  <version>1.6.4</version>\r\n"
        "  <activeMods>\r\n"
        + "".join(f"    <li>{pid}</li>\r\n" for pid in active)
        + "  </activeMods>\r\n"
        "  <knownExpansions>\r\n    <li>Core</li>\r\n  </knownExpansions>\r\n"
        "</ModsConfigData>\r\n"
    )
    return _BOM + body.encode("utf-8")


def _write_about(mods_dir: Path, package_id: str, load_after: tuple[str, ...] = ()) -> None:
    folder = mods_dir / package_id
    (folder / "About").mkdir(parents=True, exist_ok=True)
    after = "".join(f"<li>{pid}</li>" for pid in load_after)
    (folder / "About" / "About.xml").write_text(
        "<ModMetaData>"
        f"<packageId>{package_id}</packageId>"
        f"<name>{package_id}</name>"
        f"<loadAfter>{after}</loadAfter>"
        "</ModMetaData>",
        encoding="utf-8",
    )


def _save_config(work: Path) -> None:
    """Persist a sandbox-only config so ``Config.load()`` never sees D:/RimWorld."""
    from rwmod.config import Config

    for name in ("Mods", "RimWorld", "Backups"):
        (work / name).mkdir(parents=True, exist_ok=True)
    steamcmd = work / "steamcmd.exe"
    steamcmd.write_bytes(b"")
    cfg = Config(
        steamcmd_path=steamcmd,
        mods_dir=work / "Mods",
        rimworld_dir=work / "RimWorld",
        backup_dir=work / "Backups",
    )
    cfg.save()
    _reload_config()


def _reload_config() -> Any:
    """Drop the TTL cache so the next ``Config.load()`` reads the file again."""
    from rwmod.config import Config

    Config._cache = None
    Config._cache_ts = 0.0
    Config._cache_path_key = None
    return Config.load()


def _require(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _expect_raises(exc_type: type[BaseException], func: Callable[[], Any], message: str) -> None:
    """Assert a bad input is rejected loudly instead of being silently accepted."""
    try:
        func()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001 — wrong exception type is a failure
        raise AssertionError(
            f"{message}（抛出了 {type(exc).__name__} 而不是 {exc_type.__name__}）"
        ) from exc
    raise AssertionError(f"{message}（没有抛出 {exc_type.__name__}）")


# ── chains ──────────────────────────────────────────────────────────


def chain_modsconfig_edit(work: Path) -> str:
    """批量启停：读 → 计划 → 写回 → 备份 → 撤销，BOM/CRLF 全程保留。"""
    from rwmod.errors import ValidationError
    from rwmod.modsconfig_edit import (
        plan_active_changes,
        read_active_mods,
        read_modsconfig_text,
        rewrite_active_mods,
        write_modsconfig_target,
    )
    from rwmod.undo import list_undo_snapshots, undo_last

    target = work / "ModsConfig.xml"
    original = ["sugar.alpha", "sugar.beta"]
    target.write_bytes(_modsconfig_bytes(original))
    _require(read_active_mods(target) == original, "读取 activeMods 与原文件不一致")

    plan = plan_active_changes(
        original,
        enable=["sugar.gamma"],
        disable=["sugar.beta"],
        installed=["sugar.alpha", "sugar.gamma"],
    )
    _require(plan.added == ["sugar.gamma"], f"启用计划异常: {plan.added}")
    _require(plan.removed == ["sugar.beta"], f"停用计划异常: {plan.removed}")

    text = read_modsconfig_text(target)
    backup = write_modsconfig_target(target, rewrite_active_mods(text, plan.active))
    _require(backup is not None and backup.exists(), "写入前未生成 .bak 备份")

    raw = target.read_bytes()
    _require(raw.startswith(_BOM), "写入后 BOM 丢失")
    _require(b"\r\n" in raw, "写入后 CRLF 被改成 LF")
    _require(b"<knownExpansions>" in raw, "写入时破坏了非 activeMods 节点")
    _require(
        read_active_mods(target) == ["sugar.alpha", "sugar.gamma"],
        "写入后的 activeMods 不是预期值",
    )
    _require(list_undo_snapshots(), "写入前未生成 undo 快照")

    undone = undo_last(target)
    _require(undone.get("ok"), f"撤销失败: {undone}")
    _require(read_active_mods(target) == original, "撤销后没有恢复到原始顺序")

    broken = work / "Broken.xml"
    broken.write_text("<ModsConfigData><activeMods>", encoding="utf-8")
    _expect_raises(
        ValidationError,
        lambda: read_active_mods(broken),
        "损坏的 ModsConfig.xml 必须报错",
    )
    _expect_raises(
        ValidationError,
        lambda: write_modsconfig_target(work / "Other.xml", "<x/>"),
        "写入非 ModsConfig.xml 必须拒绝",
    )
    return "启用/停用 + 备份 + 撤销，BOM/CRLF/其他节点均保留；坏输入被拒绝"


def chain_profile_roundtrip(work: Path) -> str:
    """配置档案：保存快照 → 改动现场 → 恢复，内容逐字节一致。"""
    from rwmod.profile import (
        delete_profile,
        list_profiles,
        profiles_dir_for,
        restore_profile,
        save_profile,
    )

    source = work / "ModsConfig.xml"
    source.write_bytes(_modsconfig_bytes(["a.one", "b.two"]))
    saved = save_profile("integrity-check", source)
    _require(saved.get("ok"), f"保存档案失败: {saved}")
    _require(
        (profiles_dir_for() / "integrity-check.xml").exists(),
        "档案文件没有落到 profile 目录",
    )
    _require(any(p["name"] == "integrity-check" for p in list_profiles()), "列表中没有新档案")

    source.write_bytes(_modsconfig_bytes(["c.three"]))
    restored = restore_profile("integrity-check", source)
    _require(restored.get("ok"), f"恢复档案失败: {restored}")
    _require(b"a.one" in source.read_bytes(), "恢复后内容不是保存时的快照")

    delete_profile("integrity-check")
    _require(
        not any(p["name"] == "integrity-check" for p in list_profiles()),
        "删除档案后仍然出现在列表中",
    )
    missing = restore_profile("integrity-check", source)
    _require(missing.get("ok") is False, "恢复不存在的档案应返回 ok=false")
    return "保存 → 列表 → 恢复 → 删除，全链路可用；缺档案返回 ok=false"


def chain_mod_settings_roundtrip(work: Path) -> str:
    """Mod 设置：列出 → 查看 → 带确认写入 → 备份 → 恢复。"""
    from rwmod.errors import ValidationError
    from rwmod.mod_settings import (
        list_mod_settings,
        read_mod_setting,
        restore_backup,
        write_mod_setting,
    )

    config_dir = work / "Config"
    config_dir.mkdir(parents=True)
    target = config_dir / "Mod_123456_Test.xml"
    target.write_bytes(
        b'<?xml version="1.0" encoding="utf-8"?>\r\n'
        b"<Settings>\r\n  <value>1</value>\r\n</Settings>\r\n"
    )

    listing = list_mod_settings(config_dir, None)
    _require(
        any(item["filename"] == target.name for item in listing["files"]),
        "设置列表没有包含 Mod_*.xml",
    )
    view = read_mod_setting(target.name, config_dir)
    _require(view["well_formed"] is True, "读取合法设置文件却报告 XML 不合法")

    try:
        write_mod_setting(target.name, "<Settings/>", config_dir=config_dir, ack_game_closed=False)
    except ValidationError:
        pass
    else:
        raise AssertionError("未确认游戏已关闭却允许写入")

    # Multi-line body on purpose: the CRLF check below is only meaningful
    # when the new content actually has line breaks to normalise.
    written = write_mod_setting(
        target.name,
        "<Settings>\n  <value>2</value>\n</Settings>",
        config_dir=config_dir,
        ack_game_closed=True,
    )
    _require(written.get("ok"), f"写入设置失败: {written}")
    raw = target.read_bytes()
    _require(b"<value>2</value>" in raw, "写入后的内容没有生效")
    _require(b"\r\n  <value>2</value>" in raw, "写入后没有沿用原文件的 CRLF 风格")

    restore_backup(
        target.name,
        str(written["backup"]),
        config_dir=config_dir,
        ack_game_closed=True,
    )
    _require(b"<value>1</value>" in target.read_bytes(), "从备份恢复后不是原始内容")

    _expect_raises(
        ValidationError,
        lambda: read_mod_setting("../Mod_evil.xml", config_dir),
        "路径穿越的文件名必须拒绝",
    )
    _expect_raises(
        ValidationError,
        lambda: write_mod_setting(
            target.name,
            "<Settings><unclosed>",
            config_dir=config_dir,
            ack_game_closed=True,
        ),
        "非法 XML 必须拒绝写入",
    )
    return "列表/查看/写入前确认/备份/恢复，全链路可用；坏文件名与坏 XML 被拒绝"


def chain_backup_restore(work: Path) -> str:
    """备份回滚：打包 → 删除现场 → 从备份恢复。"""
    from rwmod.backup import backup_mod, restore_mod

    mods_dir = work / "Mods"
    folder = mods_dir / "123_TestMod"
    (folder / "About").mkdir(parents=True)
    (folder / "About" / "About.xml").write_text("<ModMetaData/>", encoding="utf-8")
    (folder / "Data").mkdir()
    (folder / "Data" / "payload.txt").write_text("hello", encoding="utf-8")

    backup_dir = work / "Backups"
    archive = backup_mod(mods_dir, "123", "123_TestMod", backup_dir)
    if archive is None:
        raise AssertionError("backup_mod 没有生成备份")
    _require(archive.exists(), f"备份文件不存在: {archive}")

    shutil.rmtree(folder)
    restored = restore_mod(mods_dir, "123", backup_dir)
    _require(restored.get("ok"), f"恢复失败: {restored}")
    _require((folder / "Data" / "payload.txt").exists(), "恢复后内容缺失")

    _require(
        backup_mod(mods_dir, "12x3", "123_TestMod", backup_dir) is None,
        "非数字 workshop_id 必须拒绝备份",
    )
    absent = restore_mod(mods_dir, "999", backup_dir)
    _require(absent.get("ok") is False, "恢复不存在的备份应返回 ok=false")
    return "打包 → 删除 → 恢复，文件完整回来；非法 ID/缺备份被拒绝"


def chain_sort_order(work: Path) -> str:
    """排序：Harmony 锚定 + loadAfter 拓扑序，无未解析、无环。"""
    from rwmod.rimsort import sort_mods

    mods_dir = work / "Mods"
    _write_about(mods_dir, "zzz.last", load_after=("aaa.first",))
    _write_about(mods_dir, "aaa.first", load_after=("brrainz.harmony",))
    _write_about(mods_dir, "brrainz.harmony")

    result = sort_mods(
        mods_dir,
        active_ids=["zzz.last", "aaa.first", "brrainz.harmony"],
        rimworld_version="1.6",
        community_rules={},
        user_rules={},
    )
    order = result["sorted"]
    _require(order[0] == "brrainz.harmony", f"Harmony 没有被锚定到最前: {order}")
    _require(order.index("aaa.first") < order.index("zzz.last"), f"loadAfter 没生效: {order}")
    _require(not result["unresolved"], f"出现未解析项: {result['unresolved']}")
    _require(not result["cycles"], f"出现环: {result['cycles']}")

    cycle_dir = work / "cycle"
    _write_about(cycle_dir, "x.one", load_after=("y.two",))
    _write_about(cycle_dir, "y.two", load_after=("x.one",))
    cyclic = sort_mods(
        cycle_dir,
        active_ids=["x.one", "y.two"],
        rimworld_version="1.6",
        community_rules={},
        user_rules={},
    )
    _require(cyclic["cycles"], "循环依赖没有被报告")
    return f"排序结果 {order}；循环依赖被检出"


def chain_tag_crud(work: Path) -> str:
    """标签：添加（去重）→ 查询 → 反查 → 删除。"""
    from rwmod.database import init_db
    from rwmod.tags import add_tag, get_mods_by_tag, get_tags, list_all_tags, remove_tag

    init_db()
    folder = "777_TestMod"
    _require(add_tag(folder, "utility"), "首次添加标签失败")
    _require(not add_tag(folder, "utility"), "重复添加没有返回 False")
    _require(get_tags(folder) == ["utility"], f"标签读取异常: {get_tags(folder)}")
    _require(folder in get_mods_by_tag("utility"), "按标签反查不到 mod")
    _require(any(t["tag"] == "utility" for t in list_all_tags()), "总览里没有该标签")
    _require(remove_tag(folder, "utility"), "删除标签失败")
    _require(get_tags(folder) == [], "删除后仍能读到标签")
    _require(get_mods_by_tag("no-such-tag") == [], "未知标签应返回空列表")
    _require(not remove_tag(folder, "missing"), "删除不存在的标签应返回 False")
    return "增（含去重）/查/反查/删，全链路可用；未知标签返回空"


def chain_queue_state(work: Path) -> str:
    """队列：入队 → 暂停/恢复 → 移除 → 清理，不触发 SteamCMD。"""
    from rwmod.database import init_db

    init_db()
    from rwmod.queue import DownloadQueue

    queue = DownloadQueue()
    added = queue.add(["111111", "222222"])
    _require(len(added) == 2, f"入队数量异常: {len(added)}")
    _require(len(queue.add(["111111"])) == 0, "重复入队没有被去重")

    queue.pause()
    _require(queue.is_paused, "pause() 后状态不是暂停")
    queue.resume()
    _require(not queue.is_paused, "resume() 后状态仍是暂停")

    _require(queue.remove("111111"), "移除待下载项失败")
    remaining = {item["id"] for item in queue.snapshot()}
    _require("111111" not in remaining, "移除后仍在队列中")
    _require("222222" in remaining, "移除一项时误删了另一项")
    _require(not queue.remove("999999"), "移除不存在的项应返回 False")
    queue.clear_done()
    return "入队/去重/暂停/恢复/移除/清理，状态机可用；未知项返回 False"


def chain_update_contract(work: Path) -> str:
    """下载结果契约：错误分类可解释、显式失败不被磁盘残留掩盖。"""
    from rwmod.download.outcomes import (
        KIND_COLLECTION_EMPTY,
        KIND_COLLECTION_PROBE_FAILED,
        KIND_INSTALL_FAILED,
        BatchResult,
        DownloadOutcome,
        explain_outcome,
    )
    from rwmod.steamcmd_support.taxonomy import ErrorKind, _decide_download_result

    kinds = [
        ErrorKind.OK,
        ErrorKind.FAILURE,
        ErrorKind.FILE_NOT_FOUND,
        ErrorKind.ACCESS_DENIED,
        ErrorKind.NO_MATCH,
        ErrorKind.TIMEOUT,
        ErrorKind.ENVIRONMENT,
        ErrorKind.CANCELLED,
        ErrorKind.UNKNOWN,
        KIND_INSTALL_FAILED,
        KIND_COLLECTION_PROBE_FAILED,
        KIND_COLLECTION_EMPTY,
    ]
    for kind in kinds:
        text = explain_outcome(kind)
        _require(text and not text.startswith("未知错误类型"), f"{kind} 没有人类可读解释")

    ok_with_files = _decide_download_result("1", ErrorKind.OK, "", True, [])
    _require(ok_with_files.success, "OK + 文件存在 被判为失败")
    ok_without_files = _decide_download_result("1", ErrorKind.OK, "", False, [])
    _require(not ok_without_files.success, "OK + 文件缺失 被判为成功")
    failure_with_files = _decide_download_result("1", ErrorKind.FAILURE, "depot error", True, [])
    _require(
        not failure_with_files.success,
        "显式失败被磁盘上的旧文件掩盖成了成功",
    )
    unknown_with_files = _decide_download_result("1", ErrorKind.UNKNOWN, "", True, [])
    _require(unknown_with_files.success, "日志无结论但文件存在时没有信任磁盘")

    batch = BatchResult({"1": True}, {"1": DownloadOutcome(ok=True)})
    _require(batch["1"] is True and batch.outcomes["1"].ok, "BatchResult 契约不成立")
    return "错误分类 + 成败判定 + BatchResult 结构，全部符合契约"


def chain_instances(work: Path) -> str:
    """多实例：新建 → 持久化 → 激活 → 删除，配置不串。"""
    from rwmod.config import current_instance_id

    _save_config(work)
    cfg = _reload_config()
    _require(len(cfg.instances) == 1, "初始配置不是单实例")

    beta = cfg.add_instance(
        name="beta",
        mods_dir=work / "ModsBeta",
        rimworld_dir=work / "RimWorldBeta",
        backup_dir=work / "BackupsBeta",
    )
    cfg.save()
    reloaded = _reload_config()
    _require(reloaded.get_instance(beta.id) is not None, "新实例没有持久化")
    _expect_raises(
        ValueError,
        lambda: reloaded.add_instance(instance_id=beta.id, mods_dir=work / "Dup"),
        "重复实例 id 必须拒绝",
    )

    reloaded.activate_instance(beta.id)
    reloaded.save()
    _require(current_instance_id() == beta.id, "激活实例后 current_instance_id 不一致")

    third = _reload_config()
    third.activate_instance("default")
    _expect_raises(
        ValueError,
        lambda: third.remove_instance("default"),
        "删除活动实例必须拒绝",
    )
    third.remove_instance(beta.id)
    third.save()
    final = _reload_config()
    _require(final.get_instance(beta.id) is None, "删除实例后仍能读到")
    _require(final.active_instance == "default", "删除后活动实例没有回到 default")
    return "新建/持久化/激活/删除，实例隔离配置正确"


def chain_undo_restore(work: Path) -> str:
    """操作撤销：写 ModsConfig 产生快照 → undo_last 还原。"""
    from rwmod.modsconfig_edit import read_active_mods, write_modsconfig_target
    from rwmod.undo import list_undo_snapshots, undo_last

    target = work / "ModsConfig.xml"
    target.write_bytes(_modsconfig_bytes(["undo.one"]))

    empty = undo_last(target, instance_id="integrity-empty")
    _require(empty.get("ok") is False, "没有快照时撤销应返回 ok=false")

    original_text = target.read_text(encoding="utf-8")
    changed = original_text.replace("<li>undo.one</li>", "<li>undo.two</li>")
    write_modsconfig_target(target, changed, label="integrity")
    _require(read_active_mods(target) == ["undo.two"], "写入没有生效")
    _require(list_undo_snapshots(), "写入没有产生 undo 快照")

    result = undo_last(target)
    _require(result.get("ok"), f"undo_last 失败: {result}")
    _require(read_active_mods(target) == ["undo.one"], "撤销后内容没有还原")
    return "写入 → 快照 → 撤销，内容精确还原"


def chain_api_readonly(work: Path) -> str:
    """API 冒烟：真实启动 app，逐个 GET 只读端点，不允许 4xx/5xx。"""
    from fastapi.testclient import TestClient

    from rwmod.server import app

    _save_config(work)
    endpoints = [
        "/api/status",
        "/api/config",
        "/api/queue",
        "/api/tags",
        "/api/profiles",
        "/api/backups",
        "/api/history",
        "/api/undo",
        "/api/locale",
        "/api/mod-settings",
        "/api/mod-settings/backups",
        "/api/mods",
        "/api/onboarding/check",
    ]
    failures: list[str] = []
    with TestClient(app) as client:
        for path in endpoints:
            response = client.get(path)
            if response.status_code >= 400:
                failures.append(f"{path} → {response.status_code}")
    _require(not failures, "只读端点返回错误: " + ", ".join(failures))
    return f"{len(endpoints)} 个只读端点全部 2xx/3xx"


def chain_download_pipeline(work: Path) -> str:
    """下载内核：探测 → 下载 → 校验 → 安装 → 强制更新 + 备份，不联网。

    ``SteamCMD`` 的子进程被替换为一个只负责「把内容写到 workshop 目录」的
    假实现；其余全部走真实代码路径（批量参数、进度解析、``_decide_download_result``、
    ``_install_content``、``_verify_install``、持久备份、stash 回滚）。
    """
    import subprocess

    import rwmod.workshop as workshop_mod
    from rwmod import downloader
    from rwmod.backup import list_backups
    from rwmod.config import Config
    from rwmod.database import init_db

    init_db()

    steam_dir = work / "steamcmd"
    mods_dir = work / "Mods"
    backup_dir = work / "Backups"
    steam_dir.mkdir(parents=True)
    mods_dir.mkdir(parents=True)
    exe = steam_dir / "steamcmd.exe"
    exe.write_bytes(b"")
    cfg = Config(
        steamcmd_path=exe,
        mods_dir=mods_dir,
        rimworld_dir=work / "RimWorld",
        backup_dir=backup_dir,
    )

    content_root = steam_dir / "steamapps" / "workshop" / "content" / "294100"
    mod_id = "123456789"
    state = {"version": "v1"}

    class _FakeProc:
        """Just enough of ``subprocess.Popen`` for the batch reader."""

        def __init__(self, lines: list[str]) -> None:
            self.stdout = iter(lines)
            self.returncode = 0
            self.pid = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            return None

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        mid = cmd[cmd.index("+workshop_download_item") + 2]
        about_dir = content_root / mid / "About"
        about_dir.mkdir(parents=True, exist_ok=True)
        about_dir.joinpath("About.xml").write_text(
            "<ModMetaData>"
            "<packageId>test.mod.one</packageId>"
            "<name>Integrity Test Mod</name>"
            "</ModMetaData>",
            encoding="utf-8",
        )
        # Real workshop content carries this file; the install verifier checks
        # it and the directory scanner indexes it.
        about_dir.joinpath("PublishedFileId.txt").write_text(mid, encoding="utf-8")
        data_dir = content_root / mid / "Data"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "payload.txt").write_text(state["version"], encoding="utf-8")
        return _FakeProc([f"Downloading item {mid} ...", f"Success. Downloaded item {mid}"])

    # Patch the *leaf* probe, not `_classify_collection`, so the real wrapper
    # (reset → is_collection → collection_probe_failed) still runs. Patching
    # the stdlib `subprocess.Popen` is the same object `rwmod.steamcmd` calls.
    original_popen = subprocess.Popen
    original_is_collection = workshop_mod.is_collection
    original_probe_failed = workshop_mod.collection_probe_failed
    subprocess.Popen = fake_popen  # type: ignore[misc, assignment]
    workshop_mod.is_collection = lambda _mid: False  # type: ignore[assignment]
    workshop_mod.collection_probe_failed = lambda: False
    try:
        outcomes: list[Any] = []
        _require(
            downloader.download_one(cfg, mod_id, outcome_out=outcomes),
            "首次下载失败",
        )
        _require(bool(outcomes) and outcomes[0].ok, f"下载结果不是成功: {outcomes}")

        installed = mods_dir / "test.mod.one"
        _require(
            (installed / "About" / "About.xml").is_file(),
            "安装后缺少 About/About.xml",
        )
        _require(
            (installed / "Data" / "payload.txt").read_text(encoding="utf-8") == "v1",
            "安装后的内容不是本次下载的版本",
        )
        _require(
            downloader._find_existing(mods_dir, mod_id, instance_id="default") is not None,
            "安装后目录扫描找不到该 Mod（workshop id 索引断了）",
        )

        state["version"] = "v2"
        _require(
            downloader.download_one(cfg, mod_id, force=True),
            "强制更新失败",
        )
        _require(
            (installed / "Data" / "payload.txt").read_text(encoding="utf-8") == "v2",
            "强制更新后内容没有替换",
        )
        _require(list_backups(backup_dir), "强制更新前没有生成持久备份")
    finally:
        subprocess.Popen = original_popen  # type: ignore[misc]
        workshop_mod.is_collection = original_is_collection
        workshop_mod.collection_probe_failed = original_probe_failed

    from rwmod.download.install import _verify_install

    empty = work / "empty-mod"
    (empty / "About").mkdir(parents=True)
    ok, reason = _verify_install(empty, mod_id)
    _require(not ok and "About.xml" in reason, "缺 About.xml 的安装没有被校验拒绝")

    detail: list[str] = []
    _require(
        not downloader._install_content(cfg, "999", False, detail_out=detail),
        "没有下载内容时安装却成功了",
    )
    _require(bool(detail), "安装失败没有给出原因")
    return "探测/下载/校验/安装/强制更新/持久备份全部走通；缺内容与缺 About 被拒绝"


def chain_mods_list_perf(work: Path) -> str:
    """性能守门：1200 个 Mod 时 ``/api/mods`` 必须在 5 秒内响应。

    只防「灾难性回归」（0.7.0 曾对 553 个 Mod 花 5-8 秒），阈值刻意放宽，
    避免不同机器的正常抖动把门禁弄红。
    """
    from fastapi.testclient import TestClient

    from rwmod import mod_cache, mod_sizes
    from rwmod.server import app

    _save_config(work)
    mods_dir = work / "Mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    count = 1200
    for index in range(count):
        about = mods_dir / f"{index}_bulk" / "About"
        about.mkdir(parents=True)
        (about / "About.xml").write_text(
            "<ModMetaData>"
            f"<packageId>bulk.mod{index}</packageId>"
            f"<name>bulk {index}</name>"
            "</ModMetaData>",
            encoding="utf-8",
        )

    threshold = 5.0
    cold = 0.0
    warm = 0.0
    try:
        with TestClient(app) as client:
            # Measure the *cold* path on purpose. Warming first would time a
            # 30-second cache hit and would never catch the 0.7.0 regression
            # (a full directory + About.xml scan that took 5-8s).
            mod_cache.clear_memory_cache()
            mod_sizes.invalidate()
            started = time.perf_counter()
            response = client.get("/api/mods")
            cold = time.perf_counter() - started

            started = time.perf_counter()
            client.get("/api/mods")
            warm = time.perf_counter() - started
        _require(response.status_code == 200, f"/api/mods 返回 {response.status_code}")
        _require(
            isinstance(response.json(), list) and len(response.json()) >= count,
            f"/api/mods 返回的条目数不足: {len(response.json())}",
        )
        _require(
            cold < threshold,
            f"/api/mods 冷路径在 {count} 个 Mod 下耗时 {cold:.2f}s，超过 {threshold:.0f}s 阈值",
        )
    finally:
        mod_sizes.stop_all()
        mod_sizes.invalidate()
        mod_cache.clear_memory_cache()
    return (
        f"{count} 个 Mod: 冷 {cold * 1000:.0f}ms / 热 {warm * 1000:.0f}ms"
        f"（冷路径阈值 {threshold * 1000:.0f}ms）"
    )


def chain_events_persist(work: Path) -> str:
    """事件日志：追加 → 倒序分页 → before_id 翻页 → 2000 条裁剪 → 清空。"""
    from rwmod.database import events_append, events_clear, events_list, init_db

    init_db()
    events_clear()

    first = events_append("info", "system", "first")
    second = events_append("warn", "queue", "second", detail="detail-2")
    _require(isinstance(first, dict) and isinstance(second, dict), "events_append 未返回行字典")
    _require(second["id"] > first["id"], "events_append 的 id 没有递增")
    _require(first["level"] == "info", f"level 没有原样保存: {first['level']}")
    _require(second["detail"] == "detail-2", f"detail 没有原样保存: {second['detail']}")

    newest_page = events_list(limit=1)
    _require(
        len(newest_page) == 1 and newest_page[0]["id"] == second["id"],
        "events_list 不是 id 倒序",
    )
    older = events_list(limit=10, before_id=second["id"])
    _require(
        [row["id"] for row in older] == [first["id"]],
        f"before_id 翻页异常: {[row['id'] for row in older]}",
    )

    # 2 条真实事件 + 2003 条批量 = 2005 次插入；只保留最新 2000 条。
    for index in range(2003):
        events_append("info", "system", f"bulk-{index}")
    kept = events_list(limit=5000)
    _require(len(kept) == 2000, f"保留裁剪异常：剩 {len(kept)} 条，期望 2000")
    _require(kept[0]["message"] == "bulk-2002", f"保留的不是最新事件: {kept[0]['message']}")
    _require(all(row["message"] != "first" for row in kept), "最旧事件没有被裁掉")
    ids = [row["id"] for row in kept]
    _require(ids == sorted(ids, reverse=True), "裁剪后 events_list 顺序不是 id 倒序")

    deleted = events_clear()
    _require(deleted == 2000, f"events_clear 返回 {deleted}，期望 2000")
    _require(events_list(limit=10) == [], "清空后仍能读到事件")
    _require(events_clear() == 0, "空表再次清空应返回 0")
    return "追加/倒序/before_id 翻页/2000 条裁剪/清空返回行数，全部正确"


def chain_history_roundtrip(work: Path) -> str:
    """下载历史：写入 → 倒序列表 → 状态筛选 → 统计 → 清空。"""
    from rwmod.database import (
        clear_history,
        get_download_history,
        get_download_stats,
        init_db,
        record_download,
    )

    init_db()
    scope = "history-check"
    clear_history(instance_id=scope)

    first = record_download("111", "success", "Mod A", "a.one", instance_id=scope)
    second = record_download("222", "failed", "Mod B", "b.two", msg="timeout", instance_id=scope)
    _require(isinstance(first, int) and first > 0, f"record_download 未返回 rowid: {first}")
    _require(second > first, "第二条历史记录的 rowid 没有递增")

    rows = get_download_history(limit=10, instance_id=scope)
    _require(
        [row["workshop_id"] for row in rows] == ["222", "111"],
        f"历史不是 newest-first: {[row['workshop_id'] for row in rows]}",
    )
    failed = get_download_history(status="failed", instance_id=scope)
    _require([row["workshop_id"] for row in failed] == ["222"], "按状态筛选没有生效")

    stats = get_download_stats(instance_id=scope)
    _require(
        stats == {"total": 2, "success": 1, "failed": 1},
        f"下载统计异常: {stats}",
    )

    clear_history(instance_id=scope)
    _require(
        get_download_stats(instance_id=scope)["total"] == 0,
        "clear_history 后统计没有归零",
    )
    _require(get_download_history(instance_id=scope) == [], "清空后仍能读到历史")
    return "写入/倒序/状态筛选/统计/清空，全链路正确"


def chain_saves_analyze(work: Path) -> str:
    """存档分析：扫描 .rws → 提取 modIds/版本 → 计算缺失与可载入性。"""
    from rwmod.save_parser import analyze_save, find_save_files, parse_save_mods

    rimworld_dir = work / "RimWorld"
    saves_dir = rimworld_dir / "Saves"
    saves_dir.mkdir(parents=True)
    save = saves_dir / "Colony1.rws"
    save.write_text(
        "<savegame>"
        "<gameVersion>1.6.4</gameVersion>"
        "<modIds><li>core</li><li>a.one</li><li>missing.mod</li></modIds>"
        "</savegame>",
        encoding="utf-8",
    )

    found = find_save_files(rimworld_dir)
    _require(save in found, f"find_save_files 没有找到存档: {[str(p) for p in found]}")
    _require(
        parse_save_mods(save) == ["core", "a.one", "missing.mod"],
        "parse_save_mods 没有按顺序提取 modIds",
    )

    partial = analyze_save(save, {"core", "a.one"})
    _require(partial["game_version"] == "1.6.4", f"版本解析异常: {partial['game_version']}")
    _require(partial["total_mods"] == 3, f"mod 总数异常: {partial['total_mods']}")
    _require(partial["missing_mods"] == ["missing.mod"], f"缺失列表异常: {partial['missing_mods']}")
    _require(partial["loadable"] is False, "有缺失 mod 却报告可载入")
    _require(partial["completeness"] < 1.0, "有缺失 mod 时完整度不应为 1.0")

    complete = analyze_save(save, {"core", "a.one", "missing.mod"})
    _require(complete["missing_mods"] == [], "全部安装时仍报告缺失")
    _require(complete["loadable"] is True, "全部安装却报告不可载入")
    return "存档扫描/版本与 modIds 提取/缺失计算/可载入性判断，全部正确"


def chain_compat_check(work: Path) -> str:
    """兼容检测：真实 About.xml → 缺失依赖 + 声明冲突 + ok 翻转。"""
    from rwmod.mod_conflicts import find_mod_conflicts

    mods_dir = work / "Mods"

    def write_mod(package_id: str, body: str = "") -> None:
        about = mods_dir / package_id / "About"
        about.mkdir(parents=True, exist_ok=True)
        (about / "About.xml").write_text(
            "<ModMetaData>"
            f"<packageId>{package_id}</packageId>"
            f"<name>{package_id}</name>"
            f"{body}"
            "</ModMetaData>",
            encoding="utf-8",
        )

    write_mod(
        "good.one",
        "<modDependencies><li>missing.dep</li></modDependencies>"
        "<incompatibleWith><li>bad.two</li></incompatibleWith>",
    )
    write_mod("bad.two")

    broken = find_mod_conflicts(mods_dir)
    _require(broken["ok"] is False, "存在缺失依赖与冲突时 ok 仍为 True")
    _require(
        any(
            entry["mod"] == "good.one" and entry["missing"] == ["missing.dep"]
            for entry in broken["missing_dependencies"]
        ),
        f"缺失依赖没有被报告: {broken['missing_dependencies']}",
    )
    pairs = {frozenset((conflict["a"], conflict["b"])) for conflict in broken["conflicts"]}
    _require(frozenset(("good.one", "bad.two")) in pairs, f"冲突没有被报告: {pairs}")

    clean_dir = work / "clean"
    clean_about = clean_dir / "clean.one" / "About"
    clean_about.mkdir(parents=True)
    (clean_about / "About.xml").write_text(
        "<ModMetaData><packageId>clean.one</packageId><name>Clean</name></ModMetaData>",
        encoding="utf-8",
    )
    clean = find_mod_conflicts(clean_dir)
    _require(
        clean["ok"] is True and clean["missing_dependencies"] == [] and clean["conflicts"] == [],
        f"干净安装被误报为冲突: {clean}",
    )
    return "缺失依赖/声明冲突均被检出，ok 与冲突声明一致；干净安装无假阳性"


def chain_transfer_roundtrip(work: Path) -> str:
    """一键迁移：导出 bundle → 删除现场 → 导入还原 profile/标签/备份。"""
    from rwmod.database import init_db
    from rwmod.profile import profiles_dir_for
    from rwmod.tags import add_tag, get_tags, remove_tag
    from rwmod.transfer import export_bundle, import_bundle

    init_db()
    _save_config(work)
    cfg = _reload_config()

    profile_name = "integrity-transfer.xml"
    profile_path = profiles_dir_for(cfg.active_instance) / profile_name
    profile_path.write_bytes(_modsconfig_bytes(["transfer.one"]))
    folder = "555_TransferMod"
    add_tag(folder, "migrate")
    cfg.backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = cfg.backup_dir / "555_TransferMod.zip"
    backup_path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    bundle = work / "out.rwmod"
    exported = export_bundle(cfg, bundle, include_backups=True, include_secrets=False)
    _require(exported.get("ok"), f"导出失败: {exported}")
    _require(bundle.exists() and bundle.stat().st_size > 0, "bundle 文件没有生成")
    _require(exported["profiles"] >= 1, f"导出 profile 数异常: {exported['profiles']}")
    _require(exported["backups"] == 1, f"导出备份数异常: {exported['backups']}")
    _require(exported["tags"] is True, "导出的 bundle 没有包含标签")

    profile_path.unlink()
    backup_path.unlink()
    remove_tag(folder, "migrate")
    _require(get_tags(folder) == [], "清理现场失败")

    imported = import_bundle(cfg, bundle)
    _require(imported.get("ok"), f"导入失败: {imported}")
    _require(profile_path.exists(), "导入后 profile 文件没有还原")
    _require(backup_path.exists(), "导入后备份文件没有还原")
    _require(get_tags(folder) == ["migrate"], "导入后标签没有还原")
    return "导出 → 删除 → 导入，profile/标签/备份逐项还原"


def chain_metrics_scrape(work: Path) -> str:
    """指标抓取：真实请求后 /metrics 输出 Prometheus 文本与已记录路由。"""
    from fastapi.testclient import TestClient

    from rwmod.server import app

    _save_config(work)
    with TestClient(app) as client:
        status = client.get("/api/status")
        response = client.get("/metrics")
    _require(status.status_code == 200, f"/api/status 返回 {status.status_code}")
    _require(response.status_code == 200, f"/metrics 返回 {response.status_code}")
    content_type = response.headers.get("content-type", "")
    _require(content_type.startswith("text/plain"), f"/metrics content-type 异常: {content_type}")

    text = response.text
    for name in (
        "rwmod_uptime_seconds",
        "rwmod_requests_total",
        "rwmod_request_duration_ms_total",
        "rwmod_errors_total",
        "rwmod_mod_count",
        "rwmod_queue_depth",
        "rwmod_steam_api_up",
    ):
        _require(name in text, f"/metrics 缺少指标 {name}")
    _require('path="/api/status"' in text, "刚请求过的 /api/status 没有进入指标")
    uptime_line = next(
        (line for line in text.splitlines() if line.startswith("rwmod_uptime_seconds ")),
        "",
    )
    _require(float(uptime_line.split()[1]) >= 0.0, f"uptime 不是数值: {uptime_line!r}")
    return "Prometheus 文本包含 uptime/请求计数/延迟/错误/gauge，实际路由已被记录"


def chain_locale_roundtrip(work: Path) -> str:
    """语言切换：读当前 → 切 en → 读回 → 切回，未支持的语言不生效。"""
    from fastapi.testclient import TestClient

    from rwmod.i18n import get_locale, set_locale
    from rwmod.server import app

    _save_config(work)
    original = get_locale()
    try:
        with TestClient(app) as client:
            listing = client.get("/api/locale")
            _require(listing.status_code == 200, f"/api/locale 返回 {listing.status_code}")
            body = listing.json()
            _require(set(body["available"]) == {"zh-CN", "en"}, f"语言列表异常: {body}")

            switched = client.post("/api/locale", json={"locale": "en"})
            _require(switched.status_code == 200, f"切换语言返回 {switched.status_code}")
            _require(switched.json()["locale"] == "en", f"切换结果异常: {switched.json()}")
            _require(client.get("/api/locale").json()["locale"] == "en", "切换后读回不是 en")

            client.post("/api/locale", json={"locale": "not-a-locale"})
            _require(client.get("/api/locale").json()["locale"] == "en", "非法语言不应改变当前值")
    finally:
        set_locale(original)
    _require(get_locale() == original, "链路结束时没有恢复原始语言")
    return "读取/切换/读回/拒绝非法语言，全链路正确"


def chain_onboarding_check(work: Path) -> str:
    """首次配置检查：步骤齐全、路径就绪判定、装 Mod 后 all_done 翻转。"""
    from fastapi.testclient import TestClient

    from rwmod.server import app

    _save_config(work)
    with TestClient(app) as client:
        before = client.get("/api/onboarding/check")
        _require(before.status_code == 200, f"/api/onboarding/check 返回 {before.status_code}")
        body = before.json()
        ids = [step["id"] for step in body["steps"]]
        _require(
            ids == ["steamcmd", "mods_dir", "rimworld_dir", "mods_installed"],
            f"步骤清单异常: {ids}",
        )
        by_id = {step["id"]: step for step in body["steps"]}
        _require(by_id["steamcmd"]["done"] is True, "已存在的 steamcmd 被判为未配置")
        _require(by_id["mods_installed"]["done"] is False, "空 Mods 目录被判为已安装 Mod")
        _require(
            body["all_done"] == all(step["done"] for step in body["steps"]),
            "all_done 与各步骤状态不一致",
        )

        (work / "Mods" / "123_First").mkdir()
        after = client.get("/api/onboarding/check").json()
    by_id_after = {step["id"]: step for step in after["steps"]}
    _require(by_id_after["mods_installed"]["done"] is True, "装入 Mod 后仍报告未安装")
    _require(after["all_done"] is True, "全部就绪后 all_done 仍为 False")
    return "步骤清单/路径判定/装 Mod 后 all_done 翻转，全部正确"


def chain_auto_update_state(work: Path) -> str:
    """自动更新状态机：检查 → 结果缓存 → 入队 → 清空；运行中返回冲突。

    只替换网络叶子 ``check_mod_updates`` 与队列（后者有独立链路），
    ``AutoUpdateManager`` 自身的状态流转全部走真实代码。
    """
    import rwmod.queue as queue_mod
    import rwmod.workshop as workshop_mod
    from rwmod.autoupdate import AutoUpdateManager

    _save_config(work)

    class _FakeQueue:
        def __init__(self) -> None:
            self.added: list[str] = []
            self.started = False

        def add(self, ids: list[str], instance_id: str | None = None) -> list[str]:
            self.added.extend(ids)
            return list(ids)

        async def start(self, cfg: Any, force: bool = False) -> None:
            self.started = True

    fake_queue = _FakeQueue()
    original_check = workshop_mod.check_mod_updates
    original_get_queue = queue_mod.get_queue
    workshop_mod.check_mod_updates = lambda _mods_dir: {  # type: ignore[assignment]
        "updates": [{"workshop_id": "123456", "name": "Outdated Mod"}],
        "partial": False,
        "failed_batches": 0,
        "total_batches": 1,
    }
    queue_mod.get_queue = lambda: fake_queue  # type: ignore[assignment, return-value]
    try:
        manager = AutoUpdateManager()
        _require(manager.is_running is False, "初始状态不应是运行中")

        result = asyncio.run(manager.run_check())
        _require(
            result == {"checked": 1, "outdated": 1, "queued": 1},
            f"检查结果异常: {result}",
        )
        _require(
            [item["workshop_id"] for item in manager.last_result] == ["123456"],
            f"last_result 没有缓存更新项: {manager.last_result}",
        )
        _require(fake_queue.added == ["123456"], f"过期 Mod 没有入队: {fake_queue.added}")
        _require(fake_queue.started is True, "发现更新后没有启动队列")
        _require(manager.is_running is False, "检查结束后仍标记为运行中")

        manager.clear_result()
        _require(manager.last_result == [], "clear_result 没有清空结果")

        manager._running = True
        conflict = asyncio.run(manager.run_check())
        _require(conflict.get("ok") is False, f"运行中触发检查应返回冲突: {conflict}")
    finally:
        workshop_mod.check_mod_updates = original_check
        queue_mod.get_queue = original_get_queue
    return "检查→缓存→入队→清空，运行中返回冲突；状态机全部正确"


def chain_import_analysis(work: Path) -> str:
    """导入解析：ModsConfig 对照本地安装 → 缺失/未知；Modlist 提取 ID。"""
    from rwmod.parser import parse_modlist_file
    from rwmod.routers.download import _analyze_modlist

    mods_dir = work / "Mods"
    _write_about(mods_dir, "a.one")

    config_xml = work / "ModsConfig.xml"
    config_xml.write_bytes(_modsconfig_bytes(["a.one", "missing.mod"]))
    total, missing_count, known, unknown = _analyze_modlist(config_xml, mods_dir)
    _require(total == 2, f"解析出的 packageId 总数异常: {total}")
    _require(missing_count == 1, f"缺失数量异常: {missing_count}")
    _require(known == [], f"未安装且无映射的 mod 不应解析出 workshop id: {known}")
    _require(unknown == ["missing.mod"], f"未知列表异常: {unknown}")

    modlist = work / "modlist.txt"
    modlist.write_text(
        "# comment line\n"
        "123456\n"
        "https://steamcommunity.com/sharedfiles/filedetails/?id=987654\n"
        "not-an-id\n",
        encoding="utf-8",
    )
    ids = parse_modlist_file(modlist)
    _require(ids == ["123456", "987654"], f"Modlist 解析异常: {ids}")
    return "ModsConfig 缺失/未知统计与 Modlist ID 提取，全部正确"


def chain_mods_health(work: Path) -> str:
    """健康检查：缓存命中按更新时间分类，冷缓存报 unknown 而不是 removed。"""
    from rwmod.database import cache_mod, init_db
    from rwmod.mod_health_check import get_health

    mods_dir = work / "Mods"

    def add_mod(folder: str, package_id: str, workshop_id: str) -> None:
        about = mods_dir / folder / "About"
        about.mkdir(parents=True)
        (about / "About.xml").write_text(
            "<ModMetaData>"
            f"<packageId>{package_id}</packageId>"
            f"<name>{package_id}</name>"
            "</ModMetaData>",
            encoding="utf-8",
        )
        # RimWorld/metadata.py reads it from About/, not the mod root.
        (about / "PublishedFileId.txt").write_text(workshop_id, encoding="utf-8")

    add_mod("123_Health", "health.mod", "123")
    init_db()
    cache_mod("123", title="Health Mod", time_updated=int(time.time()) - 10 * 86400)

    warm = get_health(mods_dir, start_refresh=False)
    _require(len(warm["mods"]) == 1, f"健康列表条数异常: {warm['mods']}")
    entry = warm["mods"][0]
    _require(entry["workshop_id"] == "123", "健康列表的 workshop_id 不对")
    _require(entry["status"] == "maintained", f"10 天未更新应判为 maintained: {entry}")
    _require(warm["stale"] is False, "缓存新鲜时不应标记 stale")
    _require(warm["refreshing"] is False, "start_refresh=False 不应启动刷新")

    add_mod("456_Cold", "cold.mod", "456")
    cold = get_health(mods_dir, start_refresh=False)
    statuses = {row["workshop_id"]: row["status"] for row in cold["mods"]}
    _require(statuses.get("456") == "unknown", f"冷缓存应报 unknown: {statuses}")
    _require(cold["stale"] is True, "存在冷缓存时 stale 应为 True")
    return "热缓存分类为 maintained；冷缓存 unknown 且 stale，未误报 removed"


CHAINS: dict[str, Callable[[Path], str]] = {
    "modsconfig_edit": chain_modsconfig_edit,
    "profile_roundtrip": chain_profile_roundtrip,
    "mod_settings_roundtrip": chain_mod_settings_roundtrip,
    "backup_restore": chain_backup_restore,
    "sort_order": chain_sort_order,
    "tag_crud": chain_tag_crud,
    "queue_state": chain_queue_state,
    "update_contract": chain_update_contract,
    "download_pipeline": chain_download_pipeline,
    "mods_list_perf": chain_mods_list_perf,
    "instances": chain_instances,
    "undo_restore": chain_undo_restore,
    "api_readonly": chain_api_readonly,
    "events_persist": chain_events_persist,
    "history_roundtrip": chain_history_roundtrip,
    "saves_analyze": chain_saves_analyze,
    "compat_check": chain_compat_check,
    "transfer_roundtrip": chain_transfer_roundtrip,
    "metrics_scrape": chain_metrics_scrape,
    "locale_roundtrip": chain_locale_roundtrip,
    "onboarding_check": chain_onboarding_check,
    "auto_update_state": chain_auto_update_state,
    "import_analysis": chain_import_analysis,
    "mods_health": chain_mods_health,
}


def run_chains(names: list[str], work_root: Path) -> list[CheckResult]:
    results: list[CheckResult] = []
    for name in names:
        func = CHAINS.get(name)
        if func is None:
            results.append(CheckResult(f"chain.{name}", False, failures=[f"chain 未实现: {name}"]))
            continue
        work = work_root / name
        work.mkdir(parents=True, exist_ok=True)
        try:
            detail = func(work)
            results.append(CheckResult(f"chain.{name}", True, detail=detail))
        except Exception as exc:  # noqa: BLE001 — a broken chain is a failure
            results.append(
                CheckResult(
                    f"chain.{name}",
                    False,
                    detail=f"{type(exc).__name__}",
                    failures=[f"{type(exc).__name__}: {exc}"],
                )
            )
    return results
