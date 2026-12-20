"""M7-2 update governance: per-instance mod locks, pre-update preview, rollback events.

All tests run against the autouse per-test isolation from ``tests/conftest.py``
(tmp HOME / tmp config / tmp SQLite) and tmp_path mods directories — the real
~/.rwmod*, D:/RimWorld and steamcmd/ are never touched.
"""

from __future__ import annotations

import asyncio
import shutil
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from rwmod.config import Config, InstanceConfig
from rwmod.database import close_db, events_list, init_db
from rwmod.queue import QueueItem

# ── helpers ────────────────────────────────────────────────────────


def _cfg(tmp_path: Path, **kwargs: object) -> Config:
    exe = tmp_path / "steamcmd.exe"
    exe.touch()
    mods = tmp_path / "Mods"
    mods.mkdir(exist_ok=True)
    cfg = Config(steamcmd_path=exe, mods_dir=mods, download_engine="steamcmd", **kwargs)
    cfg.backup_dir = tmp_path / "Backups"
    return cfg


def _assert_error(resp: object, status: int) -> dict:
    """The one failure shape ({error, detail}, both strings) from errors.py."""
    assert resp.status_code == status, f"{resp.status_code} != {status}: {resp.text[:300]}"
    body = resp.json()
    assert set(body) == {"error", "detail"}, body
    assert isinstance(body["error"], str) and body["error"]
    assert isinstance(body["detail"], str) and body["detail"]
    return body


def _install_mod(mods_dir: Path, folder: str, wid: str, pkg: str) -> Path:
    d = mods_dir / folder
    (d / "About").mkdir(parents=True, exist_ok=True)
    (d / "About" / "About.xml").write_text(
        f"<ModMetaData><name>{folder}</name><packageId>{pkg}</packageId></ModMetaData>",
        encoding="utf-8",
    )
    (d / "About" / "PublishedFileId.txt").write_text(wid, encoding="utf-8")
    (d / "Defs").mkdir(exist_ok=True)
    (d / "Defs" / "a.xml").write_text("<Defs/>", encoding="utf-8")
    return d


def _events(category: str | None = None, level: str | None = None) -> list[dict]:
    rows = events_list(200)
    if category is not None:
        rows = [r for r in rows if r["category"] == category]
    if level is not None:
        rows = [r for r in rows if r["level"] == level]
    return rows


def _rollback_events() -> list[dict]:
    return [e for e in _events("update") if "已回滚到旧版本" in e["message"]]


# ── 1. config: locked_mods storage ─────────────────────────────────


class TestLockedModsConfig:
    def test_default_is_empty_list(self, tmp_path: Path):
        cfg = _cfg(tmp_path)
        assert cfg.locked_mods == []
        assert InstanceConfig(id="x").locked_mods == []

    def test_save_load_round_trip_with_multi_instance_isolation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        path = tmp_path / ".rwmod.toml"
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        exe = tmp_path / "steamcmd.exe"
        exe.touch()
        cfg = Config(
            instances=[
                InstanceConfig(id="alpha", steamcmd_path=exe, mods_dir=tmp_path / "A"),
                InstanceConfig(id="beta", steamcmd_path=exe, mods_dir=tmp_path / "B"),
            ],
            active_instance="alpha",
        )
        cfg.locked_mods = ["111", "222"]
        beta = cfg.get_instance("beta")
        assert beta is not None
        beta.locked_mods = ["333"]
        cfg.save()

        data = tomllib.loads(path.read_text(encoding="utf-8"))
        by_id = {inst["id"]: inst for inst in data["instances"]}
        assert by_id["alpha"]["locked_mods"] == ["111", "222"]
        assert by_id["beta"]["locked_mods"] == ["333"]

        loaded = Config.load()
        assert loaded.active_instance == "alpha"
        assert loaded.locked_mods == ["111", "222"]
        loaded_beta = loaded.get_instance("beta")
        assert loaded_beta is not None and loaded_beta.locked_mods == ["333"]
        loaded.activate_instance("beta")
        assert loaded.locked_mods == ["333"]

    def test_empty_locks_are_not_written(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        path = tmp_path / ".rwmod.toml"
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        _cfg(tmp_path).save()
        text = path.read_text(encoding="utf-8")
        assert "locked_mods" not in text
        data = tomllib.loads(text)
        assert "locked_mods" not in data["instances"][0]

    def test_toml_read_tolerates_bad_entries(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        path = tmp_path / ".rwmod.toml"
        path.write_text(
            'active_instance = "default"\n'
            'mods_dir = "E:/Mods"\n'
            "[[instances]]\n"
            'id = "default"\n'
            'name = "默认"\n'
            'locked_mods = ["111", "abc", "111", 222, "１２３", " 44 ", "333"]\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        loaded = Config.load()
        assert loaded.locked_mods == ["111", "333"]

    def test_v1_flat_file_initialises_empty_locks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        path = tmp_path / ".rwmod.toml"
        path.write_text(
            'steamcmd_path = "D:/steamcmd/steamcmd.exe"\nmods_dir = "E:/MyMods"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        assert Config.load().locked_mods == []

    def test_config_for_derived_config_keeps_the_instance_locks(self, tmp_path: Path):
        from rwmod.queue import DownloadQueue

        exe = tmp_path / "steamcmd.exe"
        exe.touch()
        cfg = Config(
            instances=[
                InstanceConfig(id="alpha", steamcmd_path=exe, mods_dir=tmp_path / "A"),
                InstanceConfig(
                    id="beta", steamcmd_path=exe, mods_dir=tmp_path / "B", locked_mods=["222"]
                ),
            ],
            active_instance="alpha",
        )
        cfg.locked_mods = ["111"]
        queue = DownloadQueue()
        queue._config = cfg
        assert queue._config_for("alpha").locked_mods == ["111"]
        assert queue._config_for("beta").locked_mods == ["222"]


# ── 2. GET/POST /api/mods/locks ────────────────────────────────────


class TestModLocksApi:
    def test_get_defaults_to_empty(self, client: TestClient):
        resp = client.get("/api/mods/locks")
        assert resp.status_code == 200
        assert resp.json() == {"instance_id": "default", "locked_ids": []}

    def test_post_dedupes_persists_and_takes_effect_immediately(self, client: TestClient):
        # Warm the Config.load() cache first — the POST must still be visible.
        assert client.get("/api/mods/locks").json()["locked_ids"] == []

        resp = client.post("/api/mods/locks", json={"locked_ids": ["222", "111", "222"]})
        assert resp.status_code == 200
        assert resp.json() == {"instance_id": "default", "locked_ids": ["222", "111"]}

        assert client.get("/api/mods/locks").json()["locked_ids"] == ["222", "111"]
        assert Config.load().locked_mods == ["222", "111"]

        toml_text = Config.CONFIG_PATH.read_text(encoding="utf-8")
        data = tomllib.loads(toml_text)
        assert data["instances"][0]["locked_mods"] == ["222", "111"]

        # GET /api/config's pinned key set must not gain a locks key.
        config_keys = set(client.get("/api/config").json())
        assert "locked_mods" not in config_keys
        assert "locked_ids" not in config_keys

    @pytest.mark.parametrize(
        "body",
        [
            {"locked_ids": ["abc"]},
            {"locked_ids": ["12a"]},
            {"locked_ids": [""]},
            {"locked_ids": ["１２３"]},
            {"locked_ids": ["../1"]},
            {"locked_ids": ["111", "bad"]},
            {"locked_ids": "123"},
            {"locked_ids": [123]},
            {},
        ],
    )
    def test_post_rejects_invalid_payloads_with_422(self, client: TestClient, body: dict):
        assert client.post("/api/mods/locks", json={"locked_ids": ["999"]}).status_code == 200

        resp = client.post("/api/mods/locks", json=body)
        _assert_error(resp, 422)
        # A rejected update never partially applies.
        assert client.get("/api/mods/locks").json()["locked_ids"] == ["999"]

    def test_locks_are_scoped_to_the_active_instance(self, client: TestClient, tmp_path: Path):
        assert client.post("/api/mods/locks", json={"locked_ids": ["111"]}).status_code == 200

        create = client.post(
            "/api/config/instances",
            json={"id": "beta", "name": "B", "mods_dir": str(tmp_path / "ModsBeta")},
        )
        assert create.status_code == 200, create.text
        assert client.post("/api/config/instances/beta/activate").status_code == 200

        assert client.get("/api/mods/locks").json() == {
            "instance_id": "beta",
            "locked_ids": [],
        }
        assert client.post("/api/mods/locks", json={"locked_ids": ["222"]}).status_code == 200

        assert client.post("/api/config/instances/default/activate").status_code == 200
        assert client.get("/api/mods/locks").json() == {
            "instance_id": "default",
            "locked_ids": ["111"],
        }
        assert client.post("/api/config/instances/beta/activate").status_code == 200
        assert client.get("/api/mods/locks").json()["locked_ids"] == ["222"]

        data = tomllib.loads(Config.CONFIG_PATH.read_text(encoding="utf-8"))
        by_id = {inst["id"]: inst for inst in data["instances"]}
        assert by_id["default"]["locked_mods"] == ["111"]
        assert by_id["beta"]["locked_mods"] == ["222"]


# ── 3. one-click update filters locked mods ────────────────────────


class TestAutoUpdateLockFilter:
    def _setup(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locked: list[str]):
        from rwmod.autoupdate import AutoUpdateManager

        cfg = _cfg(tmp_path)
        cfg.locked_mods = locked
        updates = [
            {"workshop_id": "111", "name": "A"},
            {"workshop_id": "222", "name": "B"},
            {"workshop_id": "333", "name": "C"},
        ]
        monkeypatch.setattr("rwmod.autoupdate.Config.load", lambda: cfg)
        monkeypatch.setattr(
            "rwmod.workshop.check_mod_updates",
            lambda mods_dir: {
                "updates": updates,
                "partial": False,
                "failed_batches": 0,
                "total_batches": 1,
            },
        )
        queue = MagicMock()
        queue.start = AsyncMock()
        queue.add.side_effect = lambda ids, **kw: [QueueItem(id=i) for i in ids]
        monkeypatch.setattr("rwmod.queue.get_queue", lambda: queue)
        return AutoUpdateManager(), queue

    @pytest.fixture(autouse=True)
    def _db(self) -> None:
        init_db()
        yield
        close_db()

    def test_run_check_excludes_locked_ids_from_the_queue(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        manager, queue = self._setup(tmp_path, monkeypatch, ["222"])
        result = asyncio.run(manager.run_check())

        assert result == {"checked": 3, "outdated": 2, "queued": 2}
        queue.add.assert_called_once_with(["111", "333"], instance_id="default")
        assert queue.start.await_args.kwargs["force"] is True

        events = _events("update", "info")
        assert [e["message"] for e in events] == ["已跳过 1 个锁定的 Mod"]
        assert events[0]["detail"] == ""

    def test_run_check_without_locks_writes_no_skip_event(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        manager, queue = self._setup(tmp_path, monkeypatch, [])
        result = asyncio.run(manager.run_check())

        assert result == {"checked": 3, "outdated": 3, "queued": 3}
        queue.add.assert_called_once_with(["111", "222", "333"], instance_id="default")
        assert _events("update") == []

    def test_run_check_all_locked_queues_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        manager, queue = self._setup(tmp_path, monkeypatch, ["111", "222", "333"])
        result = asyncio.run(manager.run_check())

        assert result == {"checked": 3, "outdated": 0, "queued": 0}
        queue.add.assert_not_called()
        queue.start.assert_not_awaited()
        assert [e["message"] for e in _events("update", "info")] == ["已跳过 3 个锁定的 Mod"]

    def test_explicit_single_update_is_not_blocked_by_locks(self, tmp_path: Path):
        """Locking only filters the one-click path; queue.add stays untouched."""
        from rwmod.queue import DownloadQueue

        cfg = _cfg(tmp_path)
        cfg.locked_mods = ["222"]
        queue = DownloadQueue()
        added = queue.add(["222"], force=True, instance_id="default")
        assert [item.id for item in added] == ["222"]
        assert added[0].force is True


# ── 4. GET /api/auto-update/preview ────────────────────────────────


class TestUpdatePreviewApi:
    def test_preview_marks_locked_items_and_counts(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        assert client.post("/api/mods/locks", json={"locked_ids": ["222"]}).status_code == 200
        monkeypatch.setattr(
            "rwmod.workshop.check_mod_updates",
            lambda mods_dir: {
                "updates": [
                    {
                        "workshop_id": "111",
                        "name": "A",
                        "folder": "ModA",
                        "remote_title": "A remote",
                        "time_updated": 1_700_000_000,
                        "file_description": "x",
                    },
                    {
                        "workshop_id": "222",
                        "name": "B",
                        "folder": "ModB",
                        "remote_title": "B remote",
                        "time_updated": 1_700_000_100,
                        "file_description": "y",
                    },
                    {
                        "workshop_id": "333",
                        "name": "C",
                        "folder": "ModC",
                        "remote_title": "C remote",
                        "time_updated": 1_700_000_200,
                        "file_description": "z",
                    },
                ],
                "partial": False,
                "failed_batches": 0,
                "total_batches": 1,
            },
        )

        resp = client.get("/api/auto-update/preview")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == 3
        assert body["locked_count"] == 1
        assert body["updatable_count"] == 2
        by_id = {item["workshop_id"]: item for item in body["updates"]}
        assert by_id["222"]["locked"] is True
        assert by_id["111"]["locked"] is False
        assert by_id["111"]["name"] == "A"
        assert by_id["111"]["folder"] == "ModA"
        assert by_id["111"]["remote_title"] == "A remote"
        assert by_id["111"]["time_updated"] == 1_700_000_000
        assert by_id["333"]["locked"] is False

    def test_preview_empty_when_everything_is_current(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(
            "rwmod.workshop.check_mod_updates",
            lambda mods_dir: {
                "updates": [],
                "partial": False,
                "failed_batches": 0,
                "total_batches": 0,
            },
        )
        resp = client.get("/api/auto-update/preview")
        assert resp.status_code == 200
        assert resp.json() == {
            "updates": [],
            "total": 0,
            "locked_count": 0,
            "updatable_count": 0,
        }

    def test_preview_failure_uses_the_errors_contract(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        from rwmod.errors import WorkshopError

        def boom(mods_dir: str) -> dict:
            raise WorkshopError("Steam API 请求失败（2/2 个批次），无法确认更新状态")

        monkeypatch.setattr("rwmod.workshop.check_mod_updates", boom)
        resp = client.get("/api/auto-update/preview")
        body = _assert_error(resp, 502)
        assert body["error"] == "WorkshopError"
        assert "无法确认更新状态" in body["detail"]


# ── 5. failed update rollback writes one event ─────────────────────


class TestRollbackEvent:
    @pytest.fixture(autouse=True)
    def _db(self) -> None:
        init_db()
        yield
        close_db()

    def test_stash_restore_writes_one_event(self, tmp_path: Path):
        from rwmod.downloader import _rollback_failed_install

        cfg = _cfg(tmp_path)
        dest = cfg.mods_dir / "OldMod"
        stash = cfg.mods_dir / ".rwmod_stash_OldMod_1700000000"
        _install_mod(cfg.mods_dir, stash.name, "111", "old.mod")
        # A partial/corrupt copy landed at dest — it must be replaced by the stash.
        (dest / "About").mkdir(parents=True)
        (dest / "About" / "About.xml").write_text("partial", encoding="utf-8")

        assert _rollback_failed_install(cfg, "111", dest, stash, None) is True
        assert dest.is_dir() and not stash.exists()
        assert "old.mod" in (dest / "About" / "About.xml").read_text(encoding="utf-8")

        events = _rollback_events()
        assert len(events) == 1
        assert events[0]["level"] == "warn"
        assert events[0]["category"] == "update"
        assert events[0]["message"] == "Mod 111 更新失败，已回滚到旧版本"
        assert events[0]["detail"] == ""

    def test_backup_restore_writes_one_event(self, tmp_path: Path):
        from rwmod.backup import backup_mod
        from rwmod.downloader import _rollback_failed_install

        cfg = _cfg(tmp_path)
        old = _install_mod(cfg.mods_dir, "OldMod", "111", "old.mod")
        backup_path = backup_mod(cfg.mods_dir, "111", old.name, cfg.backup_dir)
        assert backup_path is not None
        shutil.rmtree(old)  # destination gone (e.g. crash after remove)

        assert _rollback_failed_install(cfg, "111", old, None, backup_path) is True
        assert old.is_dir()
        events = _rollback_events()
        assert len(events) == 1
        assert events[0]["message"] == "Mod 111 更新失败，已回滚到旧版本"

    def test_stash_failure_falls_back_to_backup_and_writes_one_event(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from rwmod.backup import backup_mod
        from rwmod.downloader import _rollback_failed_install

        cfg = _cfg(tmp_path)
        old = _install_mod(cfg.mods_dir, "OldMod", "111", "old.mod")
        backup_path = backup_mod(cfg.mods_dir, "111", old.name, cfg.backup_dir)
        assert backup_path is not None
        stash = cfg.mods_dir / ".rwmod_stash_OldMod_1700000000"
        _install_mod(cfg.mods_dir, stash.name, "111", "old.mod")
        shutil.rmtree(old)

        real_rename = Path.rename

        def flaky(self: Path, target: object) -> Path:
            if self == stash:
                raise OSError("locked")
            return real_rename(self, target)

        monkeypatch.setattr(Path, "rename", flaky)
        assert _rollback_failed_install(cfg, "111", old, stash, backup_path) is True
        assert old.is_dir()
        # Stash rename failed, backup path succeeded → exactly one event.
        assert len(_rollback_events()) == 1

    def test_nothing_to_restore_writes_no_event(self, tmp_path: Path):
        from rwmod.downloader import _rollback_failed_install

        cfg = _cfg(tmp_path)
        dest = _install_mod(cfg.mods_dir, "OldMod", "111", "old.mod")
        assert _rollback_failed_install(cfg, "111", dest, None, None) is False
        assert dest.is_dir()  # old untouched copy kept
        assert _rollback_events() == []

    def test_discarded_stash_is_not_a_rollback(self, tmp_path: Path):
        from rwmod.downloader import _rollback_stash

        cfg = _cfg(tmp_path)
        stash = cfg.mods_dir / ".rwmod_stash_OldMod_1700000000"
        stash.mkdir()
        dest = _install_mod(cfg.mods_dir, "OldMod", "111", "new.mod")
        assert _rollback_stash(cfg, "111", stash) is True
        assert not stash.exists() and dest.exists()
        # The partial copy stayed in place — no old version was restored.
        assert _rollback_events() == []

    def test_failed_force_update_via_download_one_rolls_back_and_writes_event(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from rwmod.downloader import download_one
        from rwmod.steamcmd import DownloadResult, SteamCMD

        cfg = _cfg(tmp_path)
        old = _install_mod(cfg.mods_dir, "author.mod", "111", "author.mod")
        content = SteamCMD(cfg.steamcmd_path).workshop_content_dir / "111"
        (content / "About").mkdir(parents=True)
        (content / "About" / "About.xml").write_text(
            "<ModMetaData><packageId>author.mod</packageId></ModMetaData>", encoding="utf-8"
        )
        # The downloaded copy claims to be a different workshop id → verify fails.
        (content / "About" / "PublishedFileId.txt").write_text("999", encoding="utf-8")

        class _ScriptedSteam:
            def __init__(self, _path: object) -> None:
                self.workshop_content_dir = content.parent

            def workshop_download(self, mod_id: str, instance_id: str | None = None):
                return DownloadResult(success=True, mod_id=mod_id)

        monkeypatch.setattr("rwmod.downloader.SteamCMD", _ScriptedSteam)
        monkeypatch.setattr("rwmod.downloader.RETRY_DELAY", 0)
        monkeypatch.setattr("rwmod.workshop.is_collection", lambda mid: False)
        monkeypatch.setattr("rwmod.downloader._skymods_fallback", lambda config, mid: False)

        assert download_one(cfg, "111", force=True) is False
        assert old.is_dir()
        assert "author.mod" in (old / "About" / "About.xml").read_text(encoding="utf-8")
        assert not list(cfg.mods_dir.glob(".rwmod_stash_*"))

        events = _rollback_events()
        assert len(events) == 1
        assert events[0]["level"] == "warn"
        assert events[0]["category"] == "update"
        assert events[0]["message"] == "Mod 111 更新失败，已回滚到旧版本"

    def test_install_from_dir_failure_rolls_back_and_writes_event(self, tmp_path: Path):
        """The parallel/staging entry point shares the backup + rollback chain."""
        from rwmod.downloader import install_from_dir

        cfg = _cfg(tmp_path)
        old = _install_mod(cfg.mods_dir, "author.mod", "111", "old.author")
        source = tmp_path / "staging" / "111"
        (source / "About").mkdir(parents=True)
        (source / "About" / "About.xml").write_text(
            "<ModMetaData><packageId>author.mod</packageId></ModMetaData>", encoding="utf-8"
        )
        (source / "About" / "PublishedFileId.txt").write_text("999", encoding="utf-8")

        assert install_from_dir(cfg, "111", source, force=True) is False
        assert old.is_dir()
        assert "old.author" in (old / "About" / "About.xml").read_text(encoding="utf-8")
        events = _rollback_events()
        assert len(events) == 1
        assert events[0]["message"] == "Mod 111 更新失败，已回滚到旧版本"
