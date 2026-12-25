"""Tests for the parallel download engine (Python side) — fully offline.

All subprocess interactions go through a scripted fake ``Popen`` that records
the task JSON written to stdin and emits protocol events on stdout. Nothing
here launches a real exe, touches Steam, ``D:/RimWorld`` or real ``~/.rwmod*``
paths (conftest redirects ``Path.home`` and this module redirects ``DB_PATH``).
"""

from __future__ import annotations

import io
import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import rwmod.database as db_mod
import rwmod.download.parallel_downloader as pd
from rwmod.config import Config
from rwmod.database import (
    close_db,
    events_list,
    get_installed_manifest,
    get_pending_conflict,
    init_db,
    list_pending_conflicts,
    upsert_installed_manifest,
)
from rwmod.download.parallel_downloader import (
    PARALLEL_MAX_ATTEMPTS,
    ParallelOutcome,
    cache_root,
    resolve_exe_path,
    run_parallel,
    staging_root,
)
from rwmod.steamcmd import ErrorKind


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_path = tmp_path / "parallel_test.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    close_db()
    init_db()
    yield db_path
    close_db()


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    steamcmd = tmp_path / "steamcmd" / "steamcmd.exe"
    steamcmd.parent.mkdir(parents=True, exist_ok=True)
    steamcmd.write_bytes(b"")
    exe = tmp_path / "bin" / "rwmod-parallel.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"fake-exe")
    mods_dir = tmp_path / "Mods"
    mods_dir.mkdir()
    config = Config(
        steamcmd_path=steamcmd,
        mods_dir=mods_dir,
        backup_dir=tmp_path / "Backups",
        parallel_connections=6,
        parallel_total_connections=12,
        parallel_jobs=3,
        parallel_exe_path=str(exe),
    )
    return config


# ── fake subprocess ────────────────────────────────────────────────


class _FakeStdin:
    def __init__(self, proc: _FakeProcess) -> None:
        self._proc = proc
        self.closed = False

    def write(self, data: str) -> int:
        for line in data.splitlines():
            line = line.strip()
            if line:
                self._proc._on_stdin_line(line)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    """Scripted stand-in for ``subprocess.Popen``."""

    def __init__(
        self,
        events: list[dict[str, Any]] | None = None,
        *,
        returncode: int = 0,
        hang: bool = False,
        wait_for_cancel: bool = False,
        on_task: Callable[[dict[str, Any]], None] | None = None,
        stderr_lines: list[str] | None = None,
    ) -> None:
        self.events = list(events or [])
        self.writes: list[dict[str, Any]] = []
        self.stdin = _FakeStdin(self)
        self.stdout = io.StringIO(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.events)
        )
        self.stderr = io.StringIO("".join(line + "\n" for line in (stderr_lines or [])))
        self._returncode = returncode
        self._hang = hang
        self._wait_for_cancel = wait_for_cancel
        self._on_task = on_task
        self._cancelled = False
        self.terminated = False
        self.killed = False
        self.returncode: int | None = None
        self.popen_args: list[str] = []
        self.popen_kwargs: dict[str, Any] = {}

    def _on_stdin_line(self, line: str) -> None:
        payload = json.loads(line)
        self.writes.append(payload)
        if payload.get("cmd") == "cancel":
            self._cancelled = True
            return
        if "mods" in payload and self._on_task is not None:
            self._on_task(payload)

    def wait(self, timeout: float | None = None) -> int:
        if self._hang and not (self.terminated or self.killed):
            raise subprocess.TimeoutExpired("rwmod-parallel.exe", timeout or 0)
        if self._wait_for_cancel and not self._cancelled:
            time.sleep(0.002)
            raise subprocess.TimeoutExpired("rwmod-parallel.exe", timeout or 0)
        self.returncode = self._returncode
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


ScriptSpec = dict[str, Any]


def install_fake_popen(
    monkeypatch: pytest.MonkeyPatch, scripts: list[ScriptSpec]
) -> list[_FakeProcess]:
    """Patch ``parallel_downloader.subprocess.Popen`` with scripted fakes."""
    procs: list[_FakeProcess] = []

    def fake_popen(args: list[str], **kwargs: Any) -> _FakeProcess:
        idx = len(procs)
        spec = scripts[min(idx, len(scripts) - 1)]
        proc = _FakeProcess(
            spec.get("events"),
            returncode=int(spec.get("returncode", 0)),
            hang=bool(spec.get("hang", False)),
            wait_for_cancel=bool(spec.get("wait_for_cancel", False)),
            on_task=spec.get("on_task"),
            stderr_lines=spec.get("stderr_lines"),
        )
        proc.popen_args = list(args)
        proc.popen_kwargs = dict(kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(pd.subprocess, "Popen", fake_popen)
    return procs


# ── staging helpers ────────────────────────────────────────────────


def _write_mod_artifacts(
    out_dir: Path,
    workshop_id: str,
    *,
    pkg: str = "author.testmod",
    manifest_id: str = "m-1",
    manifest_files: list[dict[str, Any]] | None = None,
) -> Path:
    about = out_dir / "About"
    about.mkdir(parents=True, exist_ok=True)
    (about / "About.xml").write_text(
        f"<ModMetaData><name>{pkg}</name><packageId>{pkg}</packageId></ModMetaData>",
        encoding="utf-8",
    )
    (about / "PublishedFileId.txt").write_text(workshop_id, encoding="utf-8")
    files = manifest_files
    if files is None:
        files = [{"path": "About/About.xml", "size": 10, "sha1": "abc", "chunks": []}]
    manifest = {"workshop_id": workshop_id, "manifest_id": manifest_id, "files": files}
    manifest_path = out_dir / ".rwmod-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def _prepare_callback(
    specs: dict[str, dict[str, Any]],
) -> Callable[[dict[str, Any]], None]:
    """Return an ``on_task`` hook that materialises staging files for the task."""

    def _prepare(task: dict[str, Any]) -> None:
        for item in task["mods"]:
            wid = str(item["workshop_id"])
            spec = specs.get(wid, {})
            if spec.get("skip_manifest"):
                about = Path(item["out_dir"]) / "About"
                about.mkdir(parents=True, exist_ok=True)
                (about / "About.xml").write_text(
                    "<ModMetaData><packageId>author.testmod</packageId></ModMetaData>",
                    encoding="utf-8",
                )
                continue
            _write_mod_artifacts(
                Path(item["out_dir"]),
                wid,
                pkg=str(spec.get("pkg", "author.testmod")),
                manifest_id=str(spec.get("manifest_id", "m-1")),
                manifest_files=spec.get("manifest_files"),
            )

    return _prepare


def _events_done(
    wid: str,
    *,
    manifest_id: str = "m-1",
    downloaded_bytes: int = 1000,
    reused_bytes: int = 200,
    conflicts: int = 0,
    progress: list[tuple[int, int]] | None = None,
    conflict_files: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "event": "mod_start",
            "workshop_id": wid,
            "manifest_id": manifest_id,
            "files": 1,
            "bytes": 10,
        }
    ]
    for downloaded, total in progress if progress is not None else [(40, 100)]:
        events.append(
            {
                "event": "progress",
                "workshop_id": wid,
                "downloaded": downloaded,
                "total": total,
                "speed_bps": 0,
                "chunks_done": 0,
                "chunks_total": 0,
            }
        )
    if conflict_files:
        events.append({"event": "conflict", "workshop_id": wid, "files": conflict_files})
    events.append(
        {
            "event": "manifest",
            "workshop_id": wid,
            "manifest_id": manifest_id,
            "manifest_path": "",
            "files": 1,
            "bytes": 10,
        }
    )
    events.append(
        {
            "event": "mod_done",
            "workshop_id": wid,
            "ok": True,
            "downloaded_bytes": downloaded_bytes,
            "reused_bytes": reused_bytes,
            "conflicts": conflicts,
        }
    )
    return events


def _record_install(
    monkeypatch: pytest.MonkeyPatch, result: bool = True, detail: str = ""
) -> list[dict[str, Any]]:
    """Patch ``rwmod.downloader._install_content`` to record calls."""
    calls: list[dict[str, Any]] = []

    def fake_install(
        config: Config,
        mod_id: str,
        force: bool = False,
        detail_out: list[str] | None = None,
        source_dir: Path | None = None,
    ) -> bool:
        calls.append(
            {
                "config": config,
                "mod_id": mod_id,
                "force": force,
                "source_dir": source_dir,
                "detail_out": detail_out,
            }
        )
        if source_dir is not None and detail_out is not None and not result and detail:
            detail_out.append(detail)
        return result

    monkeypatch.setattr("rwmod.downloader._install_content", fake_install)
    return calls


# ── exe resolution / roots ─────────────────────────────────────────


class TestResolveExePath:
    def _bundle(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *rel: str) -> Path:
        bundle = tmp_path / "bundle"
        bundle.mkdir(parents=True, exist_ok=True)
        for r in rel:
            p = bundle / r
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"exe")
        monkeypatch.setattr(pd, "bundle_root", lambda: bundle)
        return bundle

    def test_prefers_configured_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._bundle(tmp_path, monkeypatch, "parallel-downloader/rwmod-parallel.exe")
        configured = tmp_path / "custom" / "rwmod-parallel.exe"
        configured.parent.mkdir(parents=True)
        configured.write_bytes(b"exe")
        config = Config(parallel_exe_path=str(configured))
        assert resolve_exe_path(config) == configured

    def test_bundle_candidate_without_dist_suffix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        bundle = self._bundle(
            tmp_path,
            monkeypatch,
            "parallel-downloader/rwmod-parallel.exe",
            "parallel-downloader/dist/rwmod-parallel.exe",
        )
        config = Config(parallel_exe_path="")
        assert resolve_exe_path(config) == bundle / "parallel-downloader" / "rwmod-parallel.exe"

    def test_falls_back_to_dist_candidate(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        bundle = self._bundle(tmp_path, monkeypatch, "parallel-downloader/dist/rwmod-parallel.exe")
        config = Config(parallel_exe_path="")
        assert (
            resolve_exe_path(config)
            == bundle / "parallel-downloader" / "dist" / "rwmod-parallel.exe"
        )

    def test_none_when_nothing_exists(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._bundle(tmp_path, monkeypatch)
        config = Config(parallel_exe_path="")
        assert resolve_exe_path(config) is None

    def test_missing_configured_path_falls_through_to_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        bundle = self._bundle(tmp_path, monkeypatch, "parallel-downloader/rwmod-parallel.exe")
        config = Config(parallel_exe_path=str(tmp_path / "nope" / "rwmod-parallel.exe"))
        assert resolve_exe_path(config) == bundle / "parallel-downloader" / "rwmod-parallel.exe"

    def test_directory_is_not_an_exe(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._bundle(tmp_path, monkeypatch)
        dir_path = tmp_path / "rwmod-parallel.exe"
        dir_path.mkdir()
        config = Config(parallel_exe_path=str(dir_path))
        assert resolve_exe_path(config) is None

    def _fake_frozen_app(self, tmp_path: Path) -> Path:
        app_dir = tmp_path / "app"
        installed = app_dir / "parallel-downloader" / "rwmod-parallel.exe"
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_bytes(b"installed-exe")
        return installed

    def test_frozen_prefers_install_dir_over_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        bundle = self._bundle(tmp_path, monkeypatch, "parallel-downloader/rwmod-parallel.exe")
        installed = self._fake_frozen_app(tmp_path)
        monkeypatch.setattr(pd.sys, "frozen", True, raising=False)
        monkeypatch.setattr(pd.sys, "executable", str(installed.parent.parent / "rwmod.exe"))
        config = Config(parallel_exe_path="")
        assert resolve_exe_path(config) == installed
        assert installed != bundle / "parallel-downloader" / "rwmod-parallel.exe"

    def test_frozen_configured_path_still_wins(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        installed = self._fake_frozen_app(tmp_path)
        self._bundle(tmp_path, monkeypatch)
        configured = tmp_path / "custom" / "rwmod-parallel.exe"
        configured.parent.mkdir(parents=True, exist_ok=True)
        configured.write_bytes(b"custom-exe")
        monkeypatch.setattr(pd.sys, "frozen", True, raising=False)
        monkeypatch.setattr(pd.sys, "executable", str(installed.parent.parent / "rwmod.exe"))
        config = Config(parallel_exe_path=str(configured))
        assert resolve_exe_path(config) == configured

    def test_frozen_without_install_dir_falls_back_to_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        bundle = self._bundle(tmp_path, monkeypatch, "parallel-downloader/rwmod-parallel.exe")
        app_dir = tmp_path / "empty-app"
        app_dir.mkdir()
        monkeypatch.setattr(pd.sys, "frozen", True, raising=False)
        monkeypatch.setattr(pd.sys, "executable", str(app_dir / "rwmod.exe"))
        config = Config(parallel_exe_path="")
        assert resolve_exe_path(config) == bundle / "parallel-downloader" / "rwmod-parallel.exe"


class TestRoots:
    def test_staging_and_cache_roots_resolve_at_call_time(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        assert staging_root() == Path.home() / ".rwmod" / "staging"
        assert cache_root() == Path.home() / ".rwmod" / "chunk-cache"
        other = tmp_path / "other-home"
        other.mkdir()
        with monkeypatch.context() as m:
            m.setattr(Path, "home", classmethod(lambda cls: other))
            assert staging_root() == other / ".rwmod" / "staging"
            assert cache_root() == other / ".rwmod" / "chunk-cache"


# ── run_parallel ───────────────────────────────────────────────────


class TestRunParallelExeMissing:
    def test_missing_exe_fails_every_mod_without_spawning(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_db: Path, cfg: Config
    ):
        empty_bundle = tmp_path / "empty-bundle"
        empty_bundle.mkdir()
        monkeypatch.setattr(pd, "bundle_root", lambda: empty_bundle)
        cfg.parallel_exe_path = ""
        procs = install_fake_popen(monkeypatch, [{}])

        outcomes = run_parallel(cfg, ["111", "222"])

        assert procs == []
        assert set(outcomes) == {"111", "222"}
        for outcome in outcomes.values():
            assert outcome.ok is False
            assert outcome.error_kind == ErrorKind.ENVIRONMENT
            assert outcome.error_detail.startswith("未找到并行下载器")

    def test_empty_mod_list_returns_empty(self, cfg: Config):
        assert run_parallel(cfg, []) == {}


class TestRunParallelSingleSuccess:
    def test_success_installs_records_manifest_and_cleans_staging(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("RW_TEST_KEEP", "keep-me")
        calls = _record_install(monkeypatch, result=True)
        progress_calls: list[tuple[str, int, int, int]] = []
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done(
                        "111",
                        manifest_id="m-111",
                        downloaded_bytes=1234,
                        reused_bytes=56,
                        progress=[(50, 100)],
                    ),
                    "on_task": _prepare_callback({"111": {"manifest_id": "m-111"}}),
                }
            ],
        )

        outcomes = run_parallel(
            cfg,
            ["111"],
            progress_cb=lambda mid, pct, dl, total: progress_calls.append((mid, pct, dl, total)),
        )

        expected_out_dir = staging_root() / "_default" / "111"
        assert len(procs) == 1
        outcome = outcomes["111"]
        assert isinstance(outcome, ParallelOutcome)
        assert outcome.ok is True
        assert outcome.error_kind == ""
        assert outcome.error_detail == ""
        assert outcome.conflict_id is None
        assert outcome.downloaded_bytes == 1234
        assert outcome.reused_bytes == 56
        assert outcome.cancelled is False

        assert progress_calls == [("111", 50, 50, 100)]

        # Install called with the staging source dir.
        assert len(calls) == 1
        assert calls[0]["mod_id"] == "111"
        assert calls[0]["force"] is False
        assert calls[0]["source_dir"] == expected_out_dir

        # installed_manifests row written with the manifest from staging.
        row = get_installed_manifest(None, "111")
        assert row is not None
        assert row["folder"] == "author.testmod"
        assert row["manifest_id"] == "m-111"
        stored = json.loads(row["manifest_json"])
        assert stored["workshop_id"] == "111"
        assert stored["manifest_id"] == "m-111"

        # staging cleaned.
        assert not expected_out_dir.exists()
        assert not (staging_root() / "_default" / "111.prev.json").exists()

        # Process launch details.
        proc = procs[0]
        assert proc.popen_args == [str(Path(cfg.parallel_exe_path))]
        kw = proc.popen_kwargs
        assert kw["stdin"] == subprocess.PIPE
        assert kw["stdout"] == subprocess.PIPE
        assert kw["stderr"] == subprocess.PIPE
        assert kw["text"] is True
        assert kw["encoding"] == "utf-8"
        assert kw["errors"] == "replace"
        assert kw["bufsize"] == 1
        assert kw["cwd"] == str(Path(cfg.parallel_exe_path).parent)
        env = kw["env"]
        for var in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        ):
            assert var not in env
        assert env["NO_PROXY"] == "*"
        assert env["RW_TEST_KEEP"] == "keep-me"

        # Task JSON fields (first stdin line).
        assert len(proc.writes) == 1
        task = proc.writes[0]
        assert task["app_id"] == 294100
        assert task["connections_per_mod"] == 6
        assert task["max_total_connections"] == 12
        assert task["max_concurrent_mods"] == 3
        assert task["cache_dir"] == str(cache_root())
        assert task["mods"] == [
            {
                "workshop_id": "111",
                "out_dir": str(expected_out_dir),
                "prev_manifest": None,
                "local_dir": None,
            }
        ]

    def test_real_install_writes_files_to_mods_dir(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        """No install patch: the real backup/copy/verify pipeline runs."""
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)

        def prepare(task: dict[str, Any]) -> None:
            out_dir = Path(task["mods"][0]["out_dir"])
            _write_mod_artifacts(out_dir, "111", pkg="author.realmod", manifest_id="m-real")
            (out_dir / "Textures").mkdir(parents=True, exist_ok=True)
            (out_dir / "Textures" / "tex.png").write_bytes(b"png-bytes")

        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("111", manifest_id="m-real", downloaded_bytes=77),
                    "on_task": prepare,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["111"])

        assert len(procs) == 1
        assert outcomes["111"].ok is True
        dest = cfg.mods_dir / "author.realmod"
        assert (dest / "About" / "About.xml").is_file()
        assert (dest / "About" / "PublishedFileId.txt").read_text(encoding="utf-8") == "111"
        assert (dest / "Textures" / "tex.png").read_bytes() == b"png-bytes"
        assert not (staging_root() / "_default" / "111").exists()
        row = get_installed_manifest(None, "111")
        assert row is not None
        assert row["folder"] == "author.realmod"
        assert row["manifest_id"] == "m-real"

    def test_update_uses_prev_manifest_and_local_dir_from_installed_row(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        old_json = json.dumps({"workshop_id": "111", "manifest_id": "m-old", "files": []})
        upsert_installed_manifest("alpha", "111", "author.testmod", "m-old", old_json)
        old_dir = cfg.mods_dir / "author.testmod"
        (old_dir / "About").mkdir(parents=True)
        (old_dir / "About" / "About.xml").write_text(
            "<ModMetaData><packageId>author.testmod</packageId></ModMetaData>", encoding="utf-8"
        )
        (old_dir / "About" / "PublishedFileId.txt").write_text("111", encoding="utf-8")
        (old_dir / "marker.txt").write_text("old", encoding="utf-8")

        prepare = _prepare_callback({"111": {"manifest_id": "m-new"}})
        seen: dict[str, str] = {}

        def on_task(task: dict[str, Any]) -> None:
            prev = task["mods"][0]["prev_manifest"]
            assert prev is not None
            seen["prev_content"] = Path(prev).read_text(encoding="utf-8")
            prepare(task)

        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("111", manifest_id="m-new", downloaded_bytes=999),
                    "on_task": on_task,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["111"], force=True, instance_id="alpha")

        assert outcomes["111"].ok is True
        task = procs[0].writes[0]
        expected_out = staging_root() / "alpha" / "111"
        expected_prev = staging_root() / "alpha" / "111.prev.json"
        assert task["mods"][0]["out_dir"] == str(expected_out)
        assert task["mods"][0]["prev_manifest"] == str(expected_prev)
        assert seen["prev_content"] == old_json
        assert task["mods"][0]["local_dir"] == str(old_dir)

        # New version replaced the old folder (force overwrite), staging cleaned.
        assert not (old_dir / "marker.txt").exists()
        assert (old_dir / "About" / "About.xml").is_file()
        assert not expected_out.exists()
        assert not expected_prev.exists()
        row = get_installed_manifest("alpha", "111")
        assert row is not None
        assert row["manifest_id"] == "m-new"
        assert row["folder"] == "author.testmod"
        assert json.loads(row["manifest_json"])["manifest_id"] == "m-new"

    def test_multi_mod_batch_and_progress_edge_cases(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        progress_calls: list[tuple[str, int, int, int]] = []
        events = _events_done("111", manifest_id="m-1", progress=[(30, 0)]) + _events_done(
            "222", manifest_id="m-2", progress=[(5, 10)]
        )
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": events,
                    "on_task": _prepare_callback(
                        {
                            "111": {"pkg": "author.one", "manifest_id": "m-1"},
                            "222": {"pkg": "author.two", "manifest_id": "m-2"},
                        }
                    ),
                }
            ],
        )

        outcomes = run_parallel(
            cfg,
            ["111", "222"],
            progress_cb=lambda mid, pct, dl, total: progress_calls.append((mid, pct, dl, total)),
        )

        assert len(procs) == 1
        assert set(outcomes) == {"111", "222"}
        assert outcomes["111"].ok and outcomes["222"].ok
        assert {c["mod_id"] for c in calls} == {"111", "222"}
        # total<=0 → percent 0
        assert ("111", 0, 30, 0) in progress_calls
        assert ("222", 50, 5, 10) in progress_calls
        assert len(procs[0].writes[0]["mods"]) == 2

    def test_progress_callback_exception_is_swallowed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        _record_install(monkeypatch, result=True)
        install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("111", manifest_id="m-1"),
                    "on_task": _prepare_callback({"111": {}}),
                }
            ],
        )

        def boom(*args: object) -> None:
            raise RuntimeError("callback exploded")

        outcomes = run_parallel(cfg, ["111"], progress_cb=boom)
        assert outcomes["111"].ok is True

    def test_local_dir_resolved_for_whole_batch_without_per_mod_lookup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        """One combined Mods lookup for the batch (no per-mod full scan)."""
        for folder, wid in (("ModA", "111"), ("ModB", "222")):
            d = cfg.mods_dir / folder
            (d / "About").mkdir(parents=True, exist_ok=True)
            (d / "About" / "PublishedFileId.txt").write_text(wid, encoding="utf-8")

        def _forbidden(*args: object, **kwargs: object) -> None:
            raise AssertionError("_find_existing must not be called per mod")

        monkeypatch.setattr("rwmod.downloader._find_existing", _forbidden)
        _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("111") + _events_done("222"),
                    "on_task": _prepare_callback({"111": {}, "222": {}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["111", "222"])

        assert outcomes["111"].ok and outcomes["222"].ok
        mods = procs[0].writes[0]["mods"]
        assert {m["workshop_id"]: m["local_dir"] for m in mods} == {
            "111": str(cfg.mods_dir / "ModA"),
            "222": str(cfg.mods_dir / "ModB"),
        }


class TestRunParallelConflict:
    def _local_mod(self, cfg: Config, folder: str, wid: str) -> Path:
        d = cfg.mods_dir / folder
        (d / "About").mkdir(parents=True, exist_ok=True)
        (d / "About" / "About.xml").write_text(
            "<ModMetaData><packageId>author.testmod</packageId></ModMetaData>", encoding="utf-8"
        )
        (d / "About" / "PublishedFileId.txt").write_text(wid, encoding="utf-8")
        return d

    def test_conflict_creates_pending_row_event_and_keeps_staging(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        local_dir = self._local_mod(cfg, "Some Mod", "222")
        calls = _record_install(monkeypatch, result=True)
        conflict_files = [
            {
                "path": "About/About.xml",
                "reason": "modified",
                "old_sha1": "old1",
                "new_sha1": "new1",
            },
            {"path": "Extra/added.txt", "reason": "added", "old_sha1": None, "new_sha1": None},
        ]
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done(
                        "222",
                        manifest_id="m-222",
                        downloaded_bytes=4321,
                        reused_bytes=12,
                        conflicts=2,
                        conflict_files=conflict_files,
                    ),
                    "on_task": _prepare_callback({"222": {"manifest_id": "m-222"}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["222"], instance_id="alpha")

        outcome = outcomes["222"]
        assert outcome.ok is True
        assert outcome.conflict_id is not None
        assert outcome.downloaded_bytes == 4321
        assert outcome.reused_bytes == 12
        assert calls == []  # not installed

        expected_out = staging_root() / "alpha" / "222"
        # local_dir came from _find_existing fallback (no installed manifest row).
        assert procs[0].writes[0]["mods"][0]["local_dir"] == str(local_dir)

        row = get_pending_conflict(outcome.conflict_id)
        assert row is not None
        assert row["instance_id"] == "alpha"
        assert row["workshop_id"] == "222"
        assert row["folder"] == "Some Mod"
        assert row["staging_dir"] == str(expected_out)
        assert row["manifest_id"] == "m-222"
        assert row["status"] == "pending"
        assert row["files"] == conflict_files
        assert get_installed_manifest("alpha", "222") is None

        events = [
            e for e in events_list(limit=20) if e["category"] == "download" and e["level"] == "warn"
        ]
        assert len(events) == 1
        assert "222" in events[0]["message"]
        assert json.loads(events[0]["detail"]) == {
            "conflict_id": outcome.conflict_id,
            "workshop_id": "222",
        }

        # staging preserved (manifest + About), no prev file left behind.
        assert (expected_out / ".rwmod-manifest.json").is_file()
        assert (expected_out / "About" / "About.xml").is_file()
        assert not (staging_root() / "alpha" / "222.prev.json").exists()

    def test_conflict_folder_prefers_installed_manifest_folder(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        old_json = json.dumps({"workshop_id": "333", "manifest_id": "m-old", "files": []})
        upsert_installed_manifest("alpha", "333", "Saved Folder", "m-old", old_json)
        self._local_mod(cfg, "Saved Folder", "333")
        _record_install(monkeypatch, result=True)
        conflict_files = [
            {"path": "About/About.xml", "reason": "modified", "old_sha1": "a", "new_sha1": "b"}
        ]
        install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done(
                        "333", manifest_id="m-new", conflict_files=conflict_files
                    ),
                    "on_task": _prepare_callback({"333": {"manifest_id": "m-new"}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["333"], instance_id="alpha")

        row = get_pending_conflict(outcomes["333"].conflict_id or -1)
        assert row is not None
        assert row["folder"] == "Saved Folder"

    def test_repeated_conflict_keeps_a_single_pending_row(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        self._local_mod(cfg, "Some Mod", "222")
        _record_install(monkeypatch, result=True)
        conflict_files = [
            {"path": "About/About.xml", "reason": "modified", "old_sha1": "a", "new_sha1": "b"}
        ]
        setup = {
            "events": _events_done(
                "222", manifest_id="m-222", conflicts=1, conflict_files=conflict_files
            ),
            "on_task": _prepare_callback({"222": {"manifest_id": "m-222"}}),
        }
        install_fake_popen(monkeypatch, [setup, setup])

        first = run_parallel(cfg, ["222"], instance_id="alpha")
        second = run_parallel(cfg, ["222"], instance_id="alpha")

        first_id = first["222"].conflict_id
        second_id = second["222"].conflict_id
        assert first_id is not None and second_id is not None
        assert second_id != first_id
        rows = list_pending_conflicts(None)
        assert [(r["instance_id"], r["workshop_id"]) for r in rows] == [("alpha", "222")]
        assert rows[0]["id"] == second_id
        assert get_pending_conflict(first_id) is None
        # The fresh staging (same directory) must survive the stale-row cleanup.
        expected_out = staging_root() / "alpha" / "222"
        assert (expected_out / ".rwmod-manifest.json").is_file()
        assert (expected_out / "About" / "About.xml").is_file()


class TestRunParallelRetries:
    def test_mod_error_retries_three_times_then_fails(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_error",
                            "workshop_id": "333",
                            "error": "net down",
                            "code": "network",
                        }
                    ]
                }
            ],
        )

        outcomes = run_parallel(cfg, ["333"])

        assert PARALLEL_MAX_ATTEMPTS == 3
        assert len(procs) == 3
        assert calls == []
        outcome = outcomes["333"]
        assert outcome.ok is False
        assert outcome.error_kind == "network"
        assert outcome.error_detail == "net down"
        assert outcome.cancelled is False
        # every retry carried only the failing subset
        for proc in procs:
            assert [m["workshop_id"] for m in proc.writes[0]["mods"]] == ["333"]

    def test_retry_only_failed_subset_and_succeed_second_attempt(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_error",
                            "workshop_id": "111",
                            "error": "flaky",
                            "code": "verify",
                        }
                    ]
                    + _events_done("222", manifest_id="m-222", downloaded_bytes=20),
                    "on_task": _prepare_callback(
                        {"222": {"pkg": "author.two", "manifest_id": "m-222"}}
                    ),
                },
                {
                    "events": _events_done("111", manifest_id="m-111", downloaded_bytes=10),
                    "on_task": _prepare_callback(
                        {"111": {"pkg": "author.one", "manifest_id": "m-111"}}
                    ),
                },
            ],
        )

        outcomes = run_parallel(cfg, ["111", "222"])

        assert len(procs) == 2
        assert [m["workshop_id"] for m in procs[0].writes[0]["mods"]] == ["111", "222"]
        assert [m["workshop_id"] for m in procs[1].writes[0]["mods"]] == ["111"]
        assert outcomes["111"].ok is True
        assert outcomes["111"].downloaded_bytes == 10
        assert outcomes["222"].ok is True
        assert outcomes["222"].downloaded_bytes == 20
        assert {c["mod_id"] for c in calls} == {"111", "222"}

    def test_fatal_fails_unfinished_mods_and_retries_them(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("111", manifest_id="m-111")
                    + [
                        {
                            "event": "mod_start",
                            "workshop_id": "222",
                            "manifest_id": "m-222",
                            "files": 1,
                            "bytes": 1,
                        },
                        {"event": "fatal", "error": "login failed"},
                    ],
                    "on_task": _prepare_callback(
                        {"111": {"pkg": "author.one", "manifest_id": "m-111"}}
                    ),
                },
                {
                    "events": [
                        {"event": "fatal", "error": "still down"},
                    ],
                    "on_task": _prepare_callback({"222": {}}),
                },
            ],
        )

        outcomes = run_parallel(cfg, ["111", "222"])

        # 111 finished in attempt 1; 222 failed due to fatal and is retried alone.
        assert len(procs) == PARALLEL_MAX_ATTEMPTS
        assert [m["workshop_id"] for m in procs[0].writes[0]["mods"]] == ["111", "222"]
        for proc in procs[1:]:
            assert [m["workshop_id"] for m in proc.writes[0]["mods"]] == ["222"]
        assert outcomes["111"].ok is True
        assert outcomes["222"].ok is False
        assert outcomes["222"].error_kind == ErrorKind.UNKNOWN
        assert outcomes["222"].error_detail == "still down"
        assert [c["mod_id"] for c in calls] == ["111"]

    def test_abnormal_exit_without_terminal_event_fails_and_retries(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_start",
                            "workshop_id": "444",
                            "manifest_id": "m",
                            "files": 1,
                            "bytes": 1,
                        }
                    ],
                    "returncode": 1,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["444"])

        assert len(procs) == PARALLEL_MAX_ATTEMPTS
        assert calls == []
        outcome = outcomes["444"]
        assert outcome.ok is False
        assert outcome.error_detail == "并行下载器异常退出"
        assert outcome.error_kind == ErrorKind.UNKNOWN

    def test_large_batch_timeout_is_not_capped_at_40_minutes(self):
        """A 527-mod collection runs in one process, so the wait cap scales up."""
        assert pd._process_timeout_secs(1) == 600.0
        assert pd._process_timeout_secs(527) == float(pd._PROCESS_TIMEOUT_SECS)
        assert pd._PROCESS_TIMEOUT_SECS >= 4 * 60 * 60

    def test_process_timeout_kills_and_fails_all(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        monkeypatch.setattr(pd, "_PROCESS_TIMEOUT_SECS", 0.05)
        monkeypatch.setattr(pd, "_CANCEL_POLL_SECS", 0.01)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_start",
                            "workshop_id": "555",
                            "manifest_id": "m",
                            "files": 1,
                            "bytes": 1,
                        }
                    ],
                    "hang": True,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["555"])

        assert len(procs) == PARALLEL_MAX_ATTEMPTS
        assert all(p.terminated for p in procs)
        assert calls == []
        outcome = outcomes["555"]
        assert outcome.ok is False
        assert outcome.error_kind == ErrorKind.TIMEOUT
        assert outcome.error_detail == "并行下载器超时"

    def test_popen_oserror_fails_with_environment_kind(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        attempts: list[int] = []

        def broken_popen(args: list[str], **kwargs: Any) -> Any:
            attempts.append(1)
            raise OSError("not a valid Win32 application")

        monkeypatch.setattr(pd.subprocess, "Popen", broken_popen)
        outcomes = run_parallel(cfg, ["666"])

        assert len(attempts) == PARALLEL_MAX_ATTEMPTS
        assert outcomes["666"].ok is False
        assert outcomes["666"].error_kind == ErrorKind.ENVIRONMENT
        assert "无法启动并行下载器" in outcomes["666"].error_detail


class TestRunParallelPostProcessFailures:
    def test_missing_manifest_file_fails_with_io(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("777", manifest_id="m-777"),
                    "on_task": _prepare_callback({"777": {"skip_manifest": True}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["777"])

        assert len(procs) == 1
        assert calls == []
        outcome = outcomes["777"]
        assert outcome.ok is False
        assert outcome.error_kind == "io"
        assert ".rwmod-manifest.json" in outcome.error_detail
        assert get_installed_manifest(None, "777") is None

    def test_install_failure_returns_io_with_detail(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        _record_install(monkeypatch, result=False, detail="安装后缺少 About/About.xml")
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("888", manifest_id="m-888"),
                    "on_task": _prepare_callback({"888": {}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["888"])

        assert len(procs) == 1
        outcome = outcomes["888"]
        assert outcome.ok is False
        assert outcome.error_kind == "io"
        assert outcome.error_detail == "安装后缺少 About/About.xml"
        assert get_installed_manifest(None, "888") is None
        # Staging is kept when the install fails.
        assert (staging_root() / "_default" / "888" / ".rwmod-manifest.json").is_file()

    def test_install_seam_can_be_patched_on_module(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        calls: list[tuple[str, Path | None]] = []

        def fake_install(
            config: Config,
            mod_id: str,
            *,
            force: bool,
            detail_out: list[str],
            source_dir: Path,
        ) -> bool:
            calls.append((mod_id, source_dir))
            return True

        monkeypatch.setattr(pd, "_install_content", fake_install)
        install_fake_popen(
            monkeypatch,
            [
                {
                    "events": _events_done("999", manifest_id="m-999"),
                    "on_task": _prepare_callback({"999": {}}),
                }
            ],
        )

        outcomes = run_parallel(cfg, ["999"])
        assert outcomes["999"].ok is True
        assert calls == [("999", staging_root() / "_default" / "999")]


class TestRunParallelCancel:
    def test_cancel_event_sends_cancel_line_once_and_does_not_retry(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        monkeypatch.setattr(pd, "_CANCEL_POLL_SECS", 0.01)
        monkeypatch.setattr(pd, "_PROCESS_TIMEOUT_SECS", 5.0)
        calls = _record_install(monkeypatch, result=True)
        cancel_event = threading.Event()
        progress_calls: list[tuple[str, int, int, int]] = []

        def on_progress(mid: str, pct: int, dl: int, total: int) -> None:
            progress_calls.append((mid, pct, dl, total))
            cancel_event.set()

        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_start",
                            "workshop_id": "111",
                            "manifest_id": "m",
                            "files": 1,
                            "bytes": 1,
                        },
                        {
                            "event": "progress",
                            "workshop_id": "111",
                            "downloaded": 10,
                            "total": 100,
                            "speed_bps": 0,
                            "chunks_done": 0,
                            "chunks_total": 0,
                        },
                    ],
                    "wait_for_cancel": True,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["111"], progress_cb=on_progress, cancel_event=cancel_event)

        assert len(procs) == 1  # never retried
        assert calls == []
        assert progress_calls == [("111", 10, 10, 100)]
        cancel_lines = [w for w in procs[0].writes if w.get("cmd") == "cancel"]
        assert cancel_lines == [{"cmd": "cancel", "workshop_id": "all"}]
        outcome = outcomes["111"]
        assert outcome.ok is False
        assert outcome.cancelled is True
        assert outcome.error_kind == ErrorKind.CANCELLED

    def test_mod_error_cancelled_is_terminal_and_not_retried(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "mod_error",
                            "workshop_id": "222",
                            "error": "aborted",
                            "code": "cancelled",
                        }
                    ]
                }
            ],
        )

        outcomes = run_parallel(cfg, ["222"])

        assert len(procs) == 1
        outcome = outcomes["222"]
        assert outcome.ok is False
        assert outcome.cancelled is True
        assert outcome.error_kind == ErrorKind.CANCELLED

    def test_cancel_before_start_does_not_spawn(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        calls = _record_install(monkeypatch, result=True)
        procs = install_fake_popen(monkeypatch, [{}])
        cancel_event = threading.Event()
        cancel_event.set()

        outcomes = run_parallel(cfg, ["333"], cancel_event=cancel_event)

        assert procs == []
        assert calls == []
        assert outcomes["333"].ok is False
        assert outcomes["333"].cancelled is True
        assert outcomes["333"].error_kind == ErrorKind.CANCELLED

    def test_cancel_grace_timeout_terminates_hung_process(
        self,
        monkeypatch: pytest.MonkeyPatch,
        temp_db: Path,
        cfg: Config,
    ):
        monkeypatch.setattr(pd, "_RETRY_DELAY_SECS", 0)
        monkeypatch.setattr(pd, "_CANCEL_POLL_SECS", 0.01)
        monkeypatch.setattr(pd, "_CANCEL_GRACE_SECS", 0.05)
        monkeypatch.setattr(pd, "_PROCESS_TIMEOUT_SECS", 5.0)
        cancel_event = threading.Event()

        def on_progress(mid: str, pct: int, dl: int, total: int) -> None:
            cancel_event.set()

        procs = install_fake_popen(
            monkeypatch,
            [
                {
                    "events": [
                        {
                            "event": "progress",
                            "workshop_id": "444",
                            "downloaded": 1,
                            "total": 10,
                            "speed_bps": 0,
                            "chunks_done": 0,
                            "chunks_total": 0,
                        }
                    ],
                    "hang": True,
                }
            ],
        )

        outcomes = run_parallel(cfg, ["444"], progress_cb=on_progress, cancel_event=cancel_event)

        assert len(procs) == 1
        assert procs[0].terminated is True
        assert outcomes["444"].cancelled is True
        assert outcomes["444"].error_kind == ErrorKind.CANCELLED
