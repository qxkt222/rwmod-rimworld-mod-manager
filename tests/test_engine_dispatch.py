"""Engine dispatch in ``downloader`` (T7a) — fully offline.

``download_batch`` / ``download_one`` are the single dispatch point for the
parallel engine: when ``download_engine`` is not ``steamcmd`` and
``parallel_downloader.resolve_exe_path`` resolves, ``run_parallel`` is used
first and only failed (never cancelled) ids fall through to SteamCMD.

Patch points (module attributes, never top-level imports of the consumer):
* ``rwmod.download.parallel_downloader.resolve_exe_path`` / ``run_parallel``
* ``rwmod.downloader.SteamCMD`` / ``_download_one_unlocked`` / ``_collect_deps``
  / ``_classify_collection`` / ``_install_content`` / ``download_one``

Every path is under ``tmp_path``; the DB is an isolated temp file.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import rwmod.database as db_mod
import rwmod.download.parallel_downloader as parallel_downloader
import rwmod.downloader as downloader
from rwmod.config import Config
from rwmod.database import close_db, events_list, init_db
from rwmod.download.outcomes import DownloadOutcome
from rwmod.download.parallel_downloader import ParallelOutcome
from rwmod.steamcmd import DownloadResult, ErrorKind


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Temp DB so ``events_append`` never touches ``~/.rwmod.db``."""
    close_db()
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "engine_dispatch.db")
    init_db()
    yield
    close_db()


def _fake_exe(tmp_path: Path) -> Path:
    exe = tmp_path / "rwmod-parallel.exe"
    exe.write_bytes(b"")
    return exe


def _cfg(tmp_path: Path, *, engine: str = "auto") -> Config:
    mods = tmp_path / "Mods"
    mods.mkdir(exist_ok=True)
    return Config(
        steamcmd_path=tmp_path / "steamcmd.exe",
        mods_dir=mods,
        backup_dir=tmp_path / "Backups",
        download_engine=engine,
    )


def _forbidden(what: str):
    def _raise(*args: object, **kwargs: object) -> None:
        raise AssertionError(what)

    return _raise


class _RunParallelRecorder:
    """Fake ``run_parallel`` returning scripted outcomes and recording args."""

    def __init__(self, outcomes: dict[str, ParallelOutcome] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.outcomes = outcomes or {}

    def __call__(
        self,
        config: Config,
        mod_ids: list[str],
        force: bool = False,
        progress_cb: object = None,
        instance_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, ParallelOutcome]:
        self.calls.append(
            {
                "config": config,
                "ids": list(mod_ids),
                "force": force,
                "progress_cb": progress_cb,
                "instance_id": instance_id,
                "cancel_event": cancel_event,
            }
        )
        return {mid: self.outcomes.get(mid, ParallelOutcome(ok=True)) for mid in mod_ids}


class _FakeSteamCMD:
    """Scripted SteamCMD double for the batch path (records requested ids)."""

    def __init__(self, path: Path, respond) -> None:
        self.path = path
        self.respond = respond
        self.calls: list[list[str]] = []

    def workshop_download_many(
        self, ids: list[str], progress_cb: object = None, instance_id: str | None = None
    ) -> dict[str, DownloadResult]:
        self.calls.append(list(ids))
        return {mid: self.respond(mid) for mid in ids}


def _stub_probe_not_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloader, "_classify_collection", lambda mid: (False, False))


# ── download_batch ─────────────────────────────────────────────────


def test_batch_auto_dispatches_all_todo_to_parallel(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder()
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)
    monkeypatch.setattr(
        downloader, "SteamCMD", _forbidden("SteamCMD must not be instantiated on parallel path")
    )

    deps_calls: list[str] = []

    def fake_collect_deps(config: Config, mid: str, out: list[str]) -> None:
        deps_calls.append(mid)
        out.append(f"dep-{mid}")

    monkeypatch.setattr(downloader, "_collect_deps", fake_collect_deps)

    extra: list[str] = []
    progress = lambda *args: None  # noqa: E731
    result = downloader.download_batch(
        cfg, ["111", "222"], force=True, extra_out=extra, progress_cb=progress
    )

    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["ids"] == ["111", "222"]
    assert call["force"] is True
    assert call["progress_cb"] is progress
    assert call["instance_id"] == downloader._instance_scope(cfg)
    assert result == {"111": True, "222": True}
    assert sorted(deps_calls) == ["111", "222"]
    assert sorted(extra) == ["dep-111", "dep-222"]
    for mid in ("111", "222"):
        assert result.outcomes[mid].ok is True
        assert result.outcomes[mid].error_kind == ErrorKind.OK


def test_batch_partial_failure_falls_back_only_failed_ids(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=True),
            "222": ParallelOutcome(ok=False, error_kind="network", error_detail="x"),
        }
    )
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)
    monkeypatch.setattr(downloader, "_install_content", lambda *args, **kwargs: True)

    fake = _FakeSteamCMD(tmp_path / "steamcmd.exe", lambda mid: DownloadResult(True, mid))
    monkeypatch.setattr(downloader, "SteamCMD", lambda path: fake)

    result = downloader.download_batch(cfg, ["111", "222"], force=True)

    assert result == {"111": True, "222": True}
    assert fake.calls == [["222"]]
    warn = [
        e
        for e in events_list(limit=50)
        if e["level"] == "warn"
        and e["category"] == "download"
        and e["message"] == "并行下载失败，回退 SteamCMD（1 个 Mod）"
    ]
    assert len(warn) == 1


def test_batch_steamcmd_fallback_failure_retries_without_parallel(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=True),
            "222": ParallelOutcome(ok=False, error_kind="network", error_detail="x"),
        }
    )
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)

    fake = _FakeSteamCMD(
        tmp_path / "steamcmd.exe",
        lambda mid: DownloadResult(False, mid, ErrorKind.UNKNOWN, "blip"),
    )
    monkeypatch.setattr(downloader, "SteamCMD", lambda path: fake)

    retried: list[dict[str, object]] = []

    def fake_download_one(
        config: Config,
        mod_id: str,
        force: bool = False,
        outcome_out: list[DownloadOutcome] | None = None,
        allow_parallel: bool = True,
    ) -> bool:
        retried.append({"mod_id": mod_id, "force": force, "allow_parallel": allow_parallel})
        if outcome_out is not None:
            outcome_out.append(DownloadOutcome(False, ErrorKind.UNKNOWN, "still down"))
        return False

    monkeypatch.setattr(downloader, "download_one", fake_download_one)

    result = downloader.download_batch(cfg, ["111", "222"], force=True)

    assert result["111"] is True
    assert result["222"] is False
    assert fake.calls == [["222"]]
    assert retried == [{"mod_id": "222", "force": True, "allow_parallel": False}]
    assert result.outcomes["222"].ok is False
    assert result.outcomes["222"].error_kind == ErrorKind.UNKNOWN
    assert result.outcomes["222"].error_detail == "still down"


def test_batch_steamcmd_engine_never_calls_parallel(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="steamcmd")
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(
        parallel_downloader,
        "resolve_exe_path",
        _forbidden("resolve_exe_path must not be called for engine=steamcmd"),
    )
    monkeypatch.setattr(
        parallel_downloader,
        "run_parallel",
        _forbidden("run_parallel must not be called for engine=steamcmd"),
    )
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)
    monkeypatch.setattr(downloader, "_install_content", lambda *args, **kwargs: True)

    fake = _FakeSteamCMD(tmp_path / "steamcmd.exe", lambda mid: DownloadResult(True, mid))
    monkeypatch.setattr(downloader, "SteamCMD", lambda path: fake)

    result = downloader.download_batch(cfg, ["111", "222"], force=True)

    assert result == {"111": True, "222": True}
    assert fake.calls == [["111", "222"]]


def test_batch_missing_exe_falls_back_to_steamcmd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    cfg = _cfg(tmp_path, engine="auto")
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: None)
    monkeypatch.setattr(
        parallel_downloader,
        "run_parallel",
        _forbidden("run_parallel must not be called when the exe is missing"),
    )
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)
    monkeypatch.setattr(downloader, "_install_content", lambda *args, **kwargs: True)

    fake = _FakeSteamCMD(tmp_path / "steamcmd.exe", lambda mid: DownloadResult(True, mid))
    monkeypatch.setattr(downloader, "SteamCMD", lambda path: fake)

    with caplog.at_level(logging.WARNING, logger="rwmod.downloader"):
        result = downloader.download_batch(cfg, ["111"], force=True)

    assert result == {"111": True}
    assert fake.calls == [["111"]]
    warnings = [r.getMessage() for r in caplog.records if "未找到并行下载器" in r.getMessage()]
    assert warnings == ["未找到并行下载器，回退 SteamCMD"]
    # No warn event for a missing exe (a big collection would spam one per batch).
    assert not any("未找到并行下载器" in e["message"] for e in events_list(limit=50))


def test_batch_cancelled_outcome_never_falls_back(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder(
        {
            "111": ParallelOutcome(ok=True),
            "222": ParallelOutcome(ok=False, error_kind=ErrorKind.CANCELLED, cancelled=True),
        }
    )
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)
    monkeypatch.setattr(
        downloader,
        "SteamCMD",
        _forbidden("cancelled ids must never enter the SteamCMD fallback"),
    )

    result = downloader.download_batch(cfg, ["111", "222"], force=True)

    assert result == {"111": True, "222": False}
    assert result.outcomes["111"].ok is True
    assert result.outcomes["222"].ok is False
    assert result.outcomes["222"].error_kind == ErrorKind.CANCELLED
    assert result.outcomes["222"].error_detail == "并行下载已取消"
    assert len(recorder.calls) == 1
    assert not any("并行下载失败，回退" in e["message"] for e in events_list(limit=50))


def test_batch_allow_parallel_false_skips_parallel_with_exe_present(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    _stub_probe_not_collection(monkeypatch)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    monkeypatch.setattr(
        parallel_downloader,
        "run_parallel",
        _forbidden("run_parallel must not be called with allow_parallel=False"),
    )
    monkeypatch.setattr(downloader, "_collect_deps", lambda config, mid, out: None)
    monkeypatch.setattr(downloader, "_install_content", lambda *args, **kwargs: True)

    fake = _FakeSteamCMD(tmp_path / "steamcmd.exe", lambda mid: DownloadResult(True, mid))
    monkeypatch.setattr(downloader, "SteamCMD", lambda path: fake)

    result = downloader.download_batch(cfg, ["111"], force=True, allow_parallel=False)

    assert result == {"111": True}
    assert fake.calls == [["111"]]


# ── download_one ───────────────────────────────────────────────────


def test_download_one_parallel_success_collects_and_downloads_deps(
    tmp_path: Path,
    monkeypatch,
):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    # A conflict-staged success (ok=True, conflict_id set) counts as success.
    recorder = _RunParallelRecorder({"100": ParallelOutcome(ok=True, conflict_id=3)})
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)

    def fake_deps(config: Config, mod_id: str, deferred: list[str]) -> None:
        assert mod_id == "100"
        deferred.append("dep1")

    monkeypatch.setattr(downloader, "_collect_deps", fake_deps)
    monkeypatch.setattr(
        downloader,
        "_download_one_unlocked",
        _forbidden("SteamCMD fallback must not run after a parallel success"),
    )

    orig_download_one = downloader.download_one
    child_calls: list[dict[str, object]] = []

    def fake_download_one(
        config: Config,
        mod_id: str,
        force: bool = False,
        _visited: set[str] | None = None,
        outcome_out: list[DownloadOutcome] | None = None,
        allow_parallel: bool = True,
    ) -> bool:
        child_calls.append(
            {
                "mod_id": mod_id,
                "force": force,
                "visited": _visited,
                "allow_parallel": allow_parallel,
            }
        )
        return True

    monkeypatch.setattr(downloader, "download_one", fake_download_one)

    outcome: list[DownloadOutcome] = []
    ok = orig_download_one(cfg, "100", force=True, outcome_out=outcome)

    assert ok is True
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["ids"] == ["100"]
    assert call["force"] is True
    assert call["progress_cb"] is None
    assert call["instance_id"] == downloader._instance_scope(cfg)
    assert outcome == [DownloadOutcome(True, ErrorKind.OK, "")]
    assert len(child_calls) == 1
    assert child_calls[0]["mod_id"] == "dep1"
    assert child_calls[0]["force"] is True
    assert child_calls[0]["allow_parallel"] is True
    assert "100" in cast(set[str], child_calls[0]["visited"])


def test_download_one_installed_skips_parallel(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    mod = cfg.mods_dir / "AlreadyThere"
    (mod / "About").mkdir(parents=True)
    (mod / "About" / "PublishedFileId.txt").write_text("777", encoding="utf-8")
    monkeypatch.setattr(
        parallel_downloader,
        "run_parallel",
        _forbidden("run_parallel must not be called when already installed"),
    )
    monkeypatch.setattr(
        downloader,
        "_download_one_unlocked",
        _forbidden("SteamCMD must not run when already installed"),
    )

    outcome: list[DownloadOutcome] = []
    ok = downloader.download_one(cfg, "777", force=False, outcome_out=outcome)

    assert ok is True
    assert outcome == [DownloadOutcome(True, ErrorKind.OK, "已安装")]


def test_download_one_parallel_failure_falls_back_to_steamcmd(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder(
        {"555": ParallelOutcome(ok=False, error_kind="network", error_detail="boom")}
    )
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)

    fallback_calls: list[dict[str, object]] = []

    def fake_unlocked(
        config: Config,
        mod_id: str,
        force: bool = False,
        deferred: list[str] | None = None,
        visited: set[str] | None = None,
        outcome_out: list[DownloadOutcome] | None = None,
    ) -> bool:
        fallback_calls.append(
            {
                "mod_id": mod_id,
                "force": force,
                "deferred": deferred,
                "visited": visited,
                "outcome_out": outcome_out,
            }
        )
        if outcome_out is not None:
            outcome_out.append(DownloadOutcome(True, ErrorKind.OK, ""))
        return True

    monkeypatch.setattr(downloader, "_download_one_unlocked", fake_unlocked)

    outcome: list[DownloadOutcome] = []
    ok = downloader.download_one(cfg, "555", force=True, outcome_out=outcome)

    assert ok is True
    assert len(recorder.calls) == 1
    assert len(fallback_calls) == 1
    assert fallback_calls[0]["mod_id"] == "555"
    assert fallback_calls[0]["force"] is True
    assert fallback_calls[0]["outcome_out"] is outcome
    # Recorded once, by the SteamCMD fallback — the failed parallel attempt
    # must not append a duplicate outcome.
    assert outcome == [DownloadOutcome(True, ErrorKind.OK, "")]


def test_download_one_cancelled_returns_false_without_fallback(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="auto")
    exe = _fake_exe(tmp_path)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    recorder = _RunParallelRecorder(
        {"555": ParallelOutcome(ok=False, error_kind=ErrorKind.CANCELLED, cancelled=True)}
    )
    monkeypatch.setattr(parallel_downloader, "run_parallel", recorder)
    monkeypatch.setattr(
        downloader,
        "_download_one_unlocked",
        _forbidden("a cancelled parallel outcome must not fall back to SteamCMD"),
    )

    outcome: list[DownloadOutcome] = []
    ok = downloader.download_one(cfg, "555", force=True, outcome_out=outcome)

    assert ok is False
    assert outcome == [DownloadOutcome(False, ErrorKind.CANCELLED, "并行下载已取消")]


def test_download_one_steamcmd_engine_never_calls_parallel(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path, engine="steamcmd")
    monkeypatch.setattr(
        parallel_downloader,
        "resolve_exe_path",
        _forbidden("resolve_exe_path must not be called for engine=steamcmd"),
    )
    monkeypatch.setattr(
        parallel_downloader,
        "run_parallel",
        _forbidden("run_parallel must not be called for engine=steamcmd"),
    )

    calls: list[str] = []

    def fake_unlocked(
        config: Config,
        mod_id: str,
        force: bool = False,
        deferred: list[str] | None = None,
        visited: set[str] | None = None,
        outcome_out: list[DownloadOutcome] | None = None,
    ) -> bool:
        calls.append(mod_id)
        if outcome_out is not None:
            outcome_out.append(DownloadOutcome(True, ErrorKind.OK, ""))
        return True

    monkeypatch.setattr(downloader, "_download_one_unlocked", fake_unlocked)

    outcome: list[DownloadOutcome] = []
    assert downloader.download_one(cfg, "555", force=True, outcome_out=outcome) is True
    assert calls == ["555"]
    assert outcome == [DownloadOutcome(True, ErrorKind.OK, "")]


def test_parallel_ready_treats_missing_engine_attribute_as_auto(
    tmp_path: Path,
    monkeypatch,
):
    exe = _fake_exe(tmp_path)
    monkeypatch.setattr(parallel_downloader, "resolve_exe_path", lambda config: exe)
    bare = cast(Config, SimpleNamespace())
    assert downloader._parallel_ready(bare) is True
