"""Tests for the queue's parallel-engine integration (v0.10).

Patch points:
* ``rwmod.download.parallel_downloader.run_parallel`` — queue calls it through
  the module attribute, so patching the module function intercepts every call.
* ``rwmod.download.parallel_downloader.resolve_exe_path`` — same for the exe
  lookup (tests set ``parallel_exe_path`` to a temp file, or patch it to None).
* ``rwmod.queue.download_batch`` — the SteamCMD fallback (same point as the
  legacy queue tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from rwmod.config import Config, InstanceConfig
from rwmod.database import (
    close_db,
    create_pending_conflict,
    events_list,
    get_download_history,
    get_pending_conflict,
    init_db,
    list_pending_conflicts,
    queue_load_all,
    queue_load_pending,
    queue_upsert,
)
from rwmod.download import parallel_downloader
from rwmod.download.parallel_downloader import ParallelOutcome
from rwmod.queue import DownloadQueue, QueueItem
from rwmod.steamcmd import ErrorKind


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path: Path):
    """Temp DB with the real schema; never the user's ~/.rwmod.db."""
    close_db()
    with patch("rwmod.database.DB_PATH", tmp_path / "queue_parallel.db"):
        init_db()
        yield
        close_db()


def _fake_exe(tmp_path: Path) -> Path:
    exe = tmp_path / "rwmod-parallel.exe"
    exe.write_bytes(b"")
    return exe


def _cfg(tmp_path: Path, *, engine: str = "auto", exe: Path | None = None) -> Config:
    mods = tmp_path / "Mods"
    mods.mkdir(exist_ok=True)
    if exe is None:
        exe = _fake_exe(tmp_path)
    return Config(
        steamcmd_path=tmp_path / "steamcmd.exe",
        mods_dir=mods,
        backup_dir=tmp_path / "Backups",
        download_engine=engine,
        parallel_exe_path=str(exe),
    )


class _RunParallelRecorder:
    """Fake ``run_parallel`` returning scripted outcomes and recording args."""

    def __init__(self, outcomes: dict[str, ParallelOutcome] | None = None):
        self.calls: list[dict[str, object]] = []
        self.outcomes = outcomes or {}

    def __call__(
        self,
        config: Config,
        ids: list[str],
        force: bool = False,
        progress_cb: object = None,
        instance_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, ParallelOutcome]:
        self.calls.append(
            {
                "config": config,
                "ids": list(ids),
                "force": force,
                "progress_cb": progress_cb,
                "instance_id": instance_id,
                "cancel_event": cancel_event,
            }
        )
        return {mid: self.outcomes.get(mid, ParallelOutcome(ok=True)) for mid in ids}


# ── 1. auto + exe → parallel engine ────────────────────────────────


def test_auto_with_exe_sends_all_pending_to_parallel(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    ids = [str(100 + i) for i in range(8)]
    q.add(ids)
    assert len(q.items) == 8
    items = list(q.items)
    recorder = _RunParallelRecorder()

    with patch.object(parallel_downloader, "run_parallel", side_effect=recorder):
        asyncio.run(q._process_batch(cfg, items, force=False))

    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    # Whole group handed over at once — more than the SteamCMD BATCH_SIZE.
    assert call["ids"] == ids
    assert len(call["ids"]) > 6
    assert call["force"] is False
    assert call["instance_id"] == "default"
    assert call["cancel_event"] is not None
    assert callable(call["progress_cb"])

    for item in items:
        assert item.status == "done"
        assert item.progress == 1.0
        assert item.msg == "完成"
    history = get_download_history(limit=50, instance_id="default")
    assert len(history) == 8
    assert {row["workshop_id"] for row in history} == set(ids)
    assert {row["status"] for row in history} == {"success"}


def test_worker_runs_one_parallel_batch_at_a_time_with_all_pending(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    ids = [str(200 + i) for i in range(8)]
    q.add(ids)

    lock = threading.Lock()
    active = 0
    max_active = 0
    calls: list[list[str]] = []

    def fake_run_parallel(
        config: Config,
        mod_ids: list[str],
        force: bool = False,
        progress_cb: object = None,
        instance_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, ParallelOutcome]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            calls.append(list(mod_ids))
        time.sleep(0.15)
        with lock:
            active -= 1
        return {mid: ParallelOutcome(ok=True) for mid in mod_ids}

    async def scenario() -> None:
        await q.start(cfg)
        await asyncio.sleep(0.05)
        q.add(["999"])  # arrives while the first parallel batch is running
        for _ in range(500):
            await asyncio.sleep(0.01)
            if all(i.status == "done" for i in q.items):
                break
        q.stop()
        with contextlib.suppress(asyncio.CancelledError):
            await q.wait_stopped(2)

    with patch.object(parallel_downloader, "run_parallel", side_effect=fake_run_parallel):
        asyncio.run(asyncio.wait_for(scenario(), timeout=15))

    assert max_active == 1
    assert calls == [ids, ["999"]]
    assert all(i.status == "done" for i in q.items)


# ── 2. conflict outcome → conflict_pending ─────────────────────────


def test_conflict_outcome_marks_conflict_pending_without_history(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    q.add(["111", "222"])
    items = list(q.items)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=True, conflict_id=7),
            "222": ParallelOutcome(ok=True),
        }
    )
    snapshots: list[list[dict]] = []

    async def on_update(snapshot: list[dict]) -> None:
        snapshots.append(snapshot)

    q.on_update(on_update)
    with patch.object(parallel_downloader, "run_parallel", side_effect=recorder):
        asyncio.run(q._process_batch(cfg, items, force=False))

    conflicted, ok_item = items
    assert conflicted.status == "conflict_pending"
    assert conflicted.msg == "存在本地修改冲突，等待确认"
    assert conflicted.progress == 0.0
    assert ok_item.status == "done"

    # Persisted with the conflict_pending status (survives a restart).
    rows = {r["workshop_id"]: r for r in queue_load_all()}
    assert rows["111"]["status"] == "conflict_pending"
    assert rows["111"]["progress"] == 0.0
    assert rows["222"]["status"] == "done"

    # No history row for the conflict, only for the clean download.
    history = get_download_history(limit=50, instance_id="default")
    assert [row["workshop_id"] for row in history] == ["222"]

    # Broadcast saw the conflict_pending item.
    assert any(
        any(i["id"] == "111" and i["status"] == "conflict_pending" for i in snap)
        for snap in snapshots
    )

    # A conflict_pending item still counts as queued: add() dedupes it.
    assert q.add(["111"]) == []
    assert [i.id for i in q.items].count("111") == 1


# ── 3. partial failure → SteamCMD fallback ─────────────────────────


def test_partial_failure_falls_back_only_failed_ids(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    q.add(["111", "222", "333"])
    items = list(q.items)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=True),
            "222": ParallelOutcome(ok=False, error_kind="network", error_detail="boom"),
            "333": ParallelOutcome(ok=True),
        }
    )
    fallback_calls: list[list[str]] = []

    def fake_batch(config, ids, force=False, extra_out=None, progress_cb=None, allow_parallel=True):
        assert allow_parallel is False
        fallback_calls.append(list(ids))
        return {mid: True for mid in ids}

    with (
        patch.object(parallel_downloader, "run_parallel", side_effect=recorder),
        patch("rwmod.queue.download_batch", side_effect=fake_batch),
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    assert fallback_calls == [["222"]]
    assert all(i.status == "done" for i in items)
    assert {row["workshop_id"] for row in get_download_history(limit=50)} == {
        "111",
        "222",
        "333",
    }
    warn_events = [
        e
        for e in events_list(limit=50)
        if e["level"] == "warn"
        and e["category"] == "download"
        and "并行下载失败，回退 SteamCMD（1 个 Mod）" in e["message"]
    ]
    assert len(warn_events) == 1


def test_fallback_failure_marks_item_failed(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    q.add(["111", "222"])
    items = list(q.items)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=False, error_kind="network", error_detail="down"),
            "222": ParallelOutcome(ok=True),
        }
    )
    fallback_calls: list[list[str]] = []

    def fake_batch(config, ids, force=False, extra_out=None, progress_cb=None, allow_parallel=True):
        assert allow_parallel is False
        fallback_calls.append(list(ids))
        return {mid: False for mid in ids}

    with (
        patch.object(parallel_downloader, "run_parallel", side_effect=recorder),
        patch("rwmod.queue.download_batch", side_effect=fake_batch),
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    assert fallback_calls == [["111"]]
    assert items[0].status == "failed"
    assert items[0].progress == 0
    assert items[0].error_kind == ErrorKind.UNKNOWN
    assert items[1].status == "done"
    history = {row["workshop_id"]: row["status"] for row in get_download_history(limit=50)}
    assert history == {"111": "failed", "222": "success"}


# ── 4/5. engine = steamcmd / missing exe → legacy path ─────────────


def test_steamcmd_engine_never_calls_parallel(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="steamcmd")  # exe path exists, engine wins
    q = DownloadQueue()
    q.add(["111", "222"])
    items = list(q.items)
    batch_calls: list[list[str]] = []

    def fake_batch(config, ids, force=False, extra_out=None, progress_cb=None, allow_parallel=True):
        assert allow_parallel is False
        batch_calls.append(list(ids))
        return {mid: True for mid in ids}

    with (
        patch.object(parallel_downloader, "run_parallel") as mock_parallel,
        patch("rwmod.queue.download_batch", side_effect=fake_batch),
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    mock_parallel.assert_not_called()
    assert batch_calls == [["111", "222"]]
    assert all(i.status == "done" for i in items)


def test_missing_exe_falls_back_to_steamcmd_with_warn_event(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: None)
    q = DownloadQueue()
    q.add(["111"])
    items = list(q.items)
    batch_calls: list[list[str]] = []

    def fake_batch(config, ids, force=False, extra_out=None, progress_cb=None, allow_parallel=True):
        assert allow_parallel is False
        batch_calls.append(list(ids))
        return {mid: True for mid in ids}

    with (
        patch.object(parallel_downloader, "run_parallel") as mock_parallel,
        patch("rwmod.queue.download_batch", side_effect=fake_batch),
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    mock_parallel.assert_not_called()
    assert batch_calls == [["111"]]
    assert items[0].status == "done"
    events = events_list(limit=50)
    assert any(
        e["level"] == "warn"
        and e["category"] == "download"
        and e["message"] == "未找到并行下载器，已回退 SteamCMD"
        for e in events
    )


# ── 6. mark_conflict_resolved ──────────────────────────────────────


def test_mark_conflict_resolved_only_touches_matching_instance(tmp_path: Path):
    q = DownloadQueue()
    alpha = QueueItem(id="111", instance_id="alpha", status="conflict_pending")
    beta = QueueItem(id="111", instance_id="beta", status="conflict_pending")
    other = QueueItem(id="222", instance_id="alpha", status="conflict_pending")
    q.items.extend([alpha, beta, other])
    for item in q.items:
        q._persist(item)

    q.mark_conflict_resolved("alpha", "111")

    assert alpha.status == "done"
    assert alpha.progress == 1.0
    assert alpha.msg == "冲突已处理"
    assert beta.status == "conflict_pending"
    assert other.status == "conflict_pending"

    rows = {(r["instance_id"], r["workshop_id"]): r["status"] for r in queue_load_all()}
    assert rows == {
        ("alpha", "111"): "done",
        ("beta", "111"): "conflict_pending",
        ("alpha", "222"): "conflict_pending",
    }
    history = get_download_history(limit=50, instance_id="alpha")
    assert [(row["workshop_id"], row["status"]) for row in history] == [("111", "success")]
    assert get_download_history(limit=50, instance_id="beta") == []


def test_mark_conflict_resolved_broadcasts_snapshot(tmp_path: Path):
    q = DownloadQueue()
    item = QueueItem(id="111", instance_id="default", status="conflict_pending")
    q.items.append(item)
    q._persist(item)
    seen: list[list[dict]] = []

    async def on_update(snapshot: list[dict]) -> None:
        seen.append(snapshot)

    q.on_update(on_update)

    async def scenario() -> None:
        q._loop = asyncio.get_running_loop()
        q.mark_conflict_resolved("default", "111")
        await asyncio.sleep(0.05)

    asyncio.run(scenario())

    assert item.status == "done"
    assert any(any(i["id"] == "111" and i["status"] == "done" for i in snap) for snap in seen)


# ── 7. persistence / restart recovery ──────────────────────────────


def test_conflict_pending_survives_restart(tmp_path: Path):
    queue_upsert("111", instance_id="default", name="Conflicted", status="conflict_pending")
    queue_upsert("222", instance_id="default", status="downloading")
    queue_upsert("333", instance_id="default", status="done")

    pending = queue_load_pending()
    assert {row["workshop_id"] for row in pending} == {"111", "222"}

    q = DownloadQueue()
    q._load_from_db()
    got = {i.id: (i.status, i.name) for i in q.items}
    assert got["111"] == ("conflict_pending", "Conflicted")
    assert got["222"][0] == "pending"  # interrupted SteamCMD download requeued
    assert "333" not in got


# ── 8. cancellation ────────────────────────────────────────────────


def test_cancelled_outcome_marks_cancelled_without_fallback(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    q.add(["111", "222"])
    items = list(q.items)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=False, error_kind=ErrorKind.CANCELLED, cancelled=True),
            "222": ParallelOutcome(ok=False, error_kind=ErrorKind.CANCELLED, cancelled=True),
        }
    )

    with (
        patch.object(parallel_downloader, "run_parallel", side_effect=recorder),
        patch("rwmod.queue.download_batch") as mock_batch,
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    mock_batch.assert_not_called()
    assert [i.status for i in items] == ["cancelled", "cancelled"]
    assert get_download_history(limit=50) == []
    assert q._parallel_cancel == {}


def test_remove_sets_parallel_cancel_event_and_skips_fallback(tmp_path: Path):
    cfg = _cfg(tmp_path, engine="auto")
    q = DownloadQueue()
    q.add(["111", "222"])
    items = list(q.items)
    observed: dict[str, object] = {}

    def fake_run_parallel(
        config: Config,
        mod_ids: list[str],
        force: bool = False,
        progress_cb: object = None,
        instance_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, ParallelOutcome]:
        observed["registered"] = set(q._parallel_cancel)
        observed["event"] = cancel_event
        q.remove("111")  # user clicks ✕ mid-flight
        observed["set"] = cancel_event.is_set() if cancel_event is not None else None
        return {
            mid: ParallelOutcome(ok=False, error_kind=ErrorKind.CANCELLED, cancelled=True)
            for mid in mod_ids
        }

    with (
        patch.object(parallel_downloader, "run_parallel", side_effect=fake_run_parallel),
        patch("rwmod.queue.download_batch") as mock_batch,
    ):
        asyncio.run(q._process_batch(cfg, items, force=False))

    mock_batch.assert_not_called()
    assert observed["registered"] == {("default", "111"), ("default", "222")}
    assert observed["set"] is True
    assert [i.status for i in items] == ["cancelled", "cancelled"]
    assert q._cancelled == set()
    assert q._parallel_cancel == {}


# ── 9. _config_for copies the v0.10 engine settings ────────────────


def test_config_for_preserves_parallel_settings(tmp_path: Path):
    default_mods = tmp_path / "DefaultMods"
    alpha_mods = tmp_path / "AlphaMods"
    default_mods.mkdir()
    alpha_mods.mkdir()
    exe = _fake_exe(tmp_path)
    cfg = Config(
        instances=[
            InstanceConfig(id="default", mods_dir=default_mods),
            InstanceConfig(id="alpha", mods_dir=alpha_mods),
        ],
        active_instance="default",
        download_engine="parallel",
        parallel_connections=4,
        parallel_total_connections=12,
        parallel_jobs=3,
        parallel_exe_path=str(exe),
    )
    q = DownloadQueue()
    q._config = cfg

    derived = q._config_for("alpha")

    assert derived is not cfg
    assert derived.mods_dir == alpha_mods
    assert derived.active_instance == "alpha"
    assert derived.download_engine == "parallel"
    assert derived.parallel_connections == 4
    assert derived.parallel_total_connections == 12
    assert derived.parallel_jobs == 3
    assert derived.parallel_exe_path == str(exe)


# ── 10. removing a conflict_pending item cleans pending row + staging ──


def test_remove_conflict_pending_item_clears_pending_row_and_staging(tmp_path: Path):
    staging_a = parallel_downloader.staging_root() / "alpha" / "111"
    (staging_a / "About").mkdir(parents=True, exist_ok=True)
    (staging_a / "About" / "About.xml").write_bytes(b"NEW")
    (staging_a / ".rwmod-manifest.json").write_text("{}", encoding="utf-8")
    prev_a = staging_a.parent / "111.prev.json"
    prev_a.write_text("{}", encoding="utf-8")
    other_staging = parallel_downloader.staging_root() / "beta" / "111"
    other_staging.mkdir(parents=True, exist_ok=True)
    (other_staging / "keep.txt").write_text("x", encoding="utf-8")
    # Not a staging dir: a sibling file of the scope must never be touched.
    scope_note = parallel_downloader.staging_root() / "alpha" / "other.prev.json"
    scope_note.write_text("keep", encoding="utf-8")

    cid = create_pending_conflict(
        "alpha",
        "111",
        "Some Mod",
        str(staging_a),
        "m-1",
        [{"path": "About/About.xml", "reason": "modified", "old_sha1": "a", "new_sha1": "b"}],
    )
    other_cid = create_pending_conflict("beta", "111", "Other Mod", str(other_staging), "m-2", [])

    q = DownloadQueue()
    item = QueueItem(id="111", instance_id="alpha", status="conflict_pending")
    q.items.append(item)
    q._persist(item)

    assert q.remove("111", instance_id="alpha") is True

    assert [row["id"] for row in list_pending_conflicts(None)] == [other_cid]
    assert get_pending_conflict(cid) is None
    assert not staging_a.exists()
    assert not prev_a.exists()
    assert other_staging.is_dir()
    assert scope_note.is_file()
    assert q.items == []
