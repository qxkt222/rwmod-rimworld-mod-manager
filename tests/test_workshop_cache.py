"""Tests for workshop cache scanning/cleaning and its HTTP routes.

Everything happens under ``tmp_path`` via the conftest isolation fixtures;
neither the real SteamCMD directory nor the real RimWorld mods dir is touched.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rwmod import database
from rwmod.errors import ConfigError, ValidationError
from rwmod.workshop_cache import clean_workshop_cache, scan_workshop_cache

APP_ID = "294100"


def _content_dir(steamcmd_path: Path) -> Path:
    return steamcmd_path.parent / "steamapps" / "workshop" / "content" / APP_ID


def _steamcmd(tmp_path: Path) -> Path:
    exe = tmp_path / "steamcmd" / "steamcmd.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.touch()
    return exe


def _make_cache_item(
    steamcmd_path: Path,
    wid: str,
    files: dict[str, bytes],
) -> Path:
    folder = _content_dir(steamcmd_path) / wid
    folder.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return folder


def _make_installed_mod(mods_dir: Path, folder: str, wid: str) -> Path:
    mod = mods_dir / folder
    (mod / "About").mkdir(parents=True, exist_ok=True)
    (mod / "About" / "PublishedFileId.txt").write_text(wid, encoding="utf-8")
    return mod


@pytest.fixture
def db_ready():
    """Initialise the (isolated) test DB so scan/clean can query and log events."""
    database.close_db()
    database.init_db()
    yield
    database.close_db()


@pytest.fixture
def cfg(client: TestClient):  # noqa: ARG001 — depends on the isolated client
    from rwmod.config import Config

    return Config.load()


# ── scan ───────────────────────────────────────────────────────────


class TestScanWorkshopCache:
    def test_missing_cache_dir_returns_zero_summary(self, tmp_path: Path):
        steamcmd = _steamcmd(tmp_path)
        result = scan_workshop_cache(steamcmd, tmp_path / "Mods")
        assert result["exists"] is False
        assert result["content_dir"] == str(_content_dir(steamcmd))
        assert result["total_items"] == 0
        assert result["total_bytes"] == 0
        assert result["installed_items"] == 0
        assert result["orphan_items"] == 0
        assert result["items"] == []

    def test_empty_cache_dir_exists_with_zero_items(self, tmp_path: Path):
        steamcmd = _steamcmd(tmp_path)
        _content_dir(steamcmd).mkdir(parents=True)
        result = scan_workshop_cache(steamcmd, tmp_path / "Mods")
        assert result["exists"] is True
        assert result["total_items"] == 0
        assert result["items"] == []

    def test_counts_bytes_files_and_ignores_non_numeric_entries(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        _make_cache_item(
            steamcmd,
            "111",
            {"About/About.xml": b"x" * 100, "Textures/a.png": b"y" * 50},
        )
        _make_cache_item(steamcmd, "222", {"Defs/a.xml": b"z" * 10})
        root = _content_dir(steamcmd)
        (root / "not-a-mod").mkdir()
        (root / "not-a-mod" / "junk.bin").write_bytes(b"j" * 999)
        (root / "123abc").mkdir()
        (root / "333").write_bytes(b"this is a file, not a dir")

        result = scan_workshop_cache(steamcmd, tmp_path / "Mods")
        assert result["exists"] is True
        assert result["total_items"] == 2
        by_id = {item["workshop_id"]: item for item in result["items"]}
        assert set(by_id) == {"111", "222"}
        assert by_id["111"]["bytes"] == 150
        assert by_id["111"]["files"] == 2
        assert by_id["222"]["bytes"] == 10
        assert by_id["222"]["files"] == 1
        assert result["total_bytes"] == 160
        # Sorted by bytes descending.
        assert [i["workshop_id"] for i in result["items"]] == ["111", "222"]
        # modified_at is the directory mtime (epoch seconds, positive).
        assert isinstance(by_id["111"]["modified_at"], int)
        assert by_id["111"]["modified_at"] > 0

    def test_installed_via_mods_dir_scan(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 64})  # installed
        _make_cache_item(steamcmd, "222", {"b.txt": b"b" * 128})  # orphan
        _make_installed_mod(mods_dir, "Some Mod", "111")

        result = scan_workshop_cache(steamcmd, mods_dir)
        by_id = {item["workshop_id"]: item for item in result["items"]}
        assert by_id["111"]["installed"] is True
        assert by_id["111"]["folder"] == "Some Mod"
        assert by_id["222"]["installed"] is False
        assert by_id["222"]["folder"] is None
        assert result["installed_items"] == 1
        assert result["installed_bytes"] == 64
        assert result["orphan_items"] == 1
        assert result["orphan_bytes"] == 128
        assert result["total_bytes"] == 192

    def test_db_mapping_takes_priority_over_directory_scan(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 32})
        _make_installed_mod(mods_dir, "ScanFolder", "111")
        _make_installed_mod(mods_dir, "DbFolder", "111")
        database.upsert_local_mod_workshop_id("DbFolder", "111")

        result = scan_workshop_cache(steamcmd, mods_dir)
        item = result["items"][0]
        assert item["installed"] is True
        assert item["folder"] == "DbFolder"

    def test_stale_db_row_falls_back_to_directory_scan(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 32})
        _make_installed_mod(mods_dir, "RealFolder", "111")
        # DB points at a folder that no longer exists.
        database.upsert_local_mod_workshop_id("GhostFolder", "111")

        result = scan_workshop_cache(steamcmd, mods_dir)
        item = result["items"][0]
        assert item["installed"] is True
        assert item["folder"] == "RealFolder"

    def test_db_mapping_used_when_mods_dir_omitted(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 32})
        _make_installed_mod(mods_dir, "DbFolder", "111")
        database.upsert_local_mod_workshop_id("DbFolder", "111")

        result = scan_workshop_cache(steamcmd)
        assert result["items"][0]["installed"] is True
        assert result["items"][0]["folder"] == "DbFolder"

    def test_missing_mods_dir_marks_everything_orphan(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 8})
        result = scan_workshop_cache(steamcmd, tmp_path / "NoSuchMods")
        assert result["orphan_items"] == 1
        assert result["items"][0]["installed"] is False

    def test_symlinked_file_is_not_counted(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        folder = _make_cache_item(steamcmd, "111", {"real.txt": b"r" * 20})
        outside = tmp_path / "outside.bin"
        outside.write_bytes(b"o" * 4096)
        try:
            os.symlink(outside, folder / "link.bin")
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this platform")
        result = scan_workshop_cache(steamcmd, tmp_path / "Mods")
        item = result["items"][0]
        assert item["bytes"] == 20
        assert item["files"] == 1


# ── clean ──────────────────────────────────────────────────────────


class TestCleanWorkshopCache:
    def test_default_removes_only_orphans_and_writes_event(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        installed_dir = _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 64})
        orphan_dir = _make_cache_item(steamcmd, "222", {"b.txt": b"b" * 200})
        _make_installed_mod(mods_dir, "KeepMe", "111")
        database.events_clear()

        result = clean_workshop_cache(steamcmd, mods_dir)
        assert result["removed"] == 1
        assert result["freed_bytes"] == 200
        assert result["removed_ids"] == ["222"]
        assert result["skipped"] == []
        assert installed_dir.is_dir()
        assert not orphan_dir.exists()

        events = database.events_list(limit=10)
        assert len(events) == 1
        assert events[0]["level"] == "info"
        assert events[0]["category"] == "download"
        assert "已清理 Workshop 缓存 1 项" in events[0]["message"]
        assert "200 B" in events[0]["message"]

    def test_explicit_ids_remove_only_listed_orphans(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        a = _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})
        b = _make_cache_item(steamcmd, "222", {"b.txt": b"b" * 20})
        installed_dir = _make_cache_item(steamcmd, "333", {"c.txt": b"c" * 30})
        _make_installed_mod(mods_dir, "Mod", "333")

        result = clean_workshop_cache(steamcmd, mods_dir, workshop_ids=["222", "333", "999", "abc"])
        assert result["removed"] == 1
        assert result["freed_bytes"] == 20
        assert result["removed_ids"] == ["222"]
        assert set(result["skipped"]) == {"333", "999", "abc"}
        assert a.is_dir()
        assert not b.exists()
        assert installed_dir.is_dir()

    def test_installed_skipped_when_orphan_only(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        installed_dir = _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})
        _make_installed_mod(mods_dir, "Mod", "111")

        result = clean_workshop_cache(steamcmd, mods_dir, workshop_ids=["111"], orphan_only=True)
        assert result["removed"] == 0
        assert result["freed_bytes"] == 0
        assert result["removed_ids"] == []
        assert result["skipped"] == ["111"]
        assert installed_dir.is_dir()

    def test_explicit_ids_may_remove_installed_when_orphan_only_false(
        self, tmp_path: Path, db_ready
    ):
        steamcmd = _steamcmd(tmp_path)
        mods_dir = tmp_path / "Mods"
        installed_dir = _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})
        _make_installed_mod(mods_dir, "Mod", "111")

        result = clean_workshop_cache(steamcmd, mods_dir, workshop_ids=["111"], orphan_only=False)
        assert result["removed"] == 1
        assert result["removed_ids"] == ["111"]
        assert result["freed_bytes"] == 10
        assert not installed_dir.exists()

    def test_orphan_only_false_requires_explicit_ids(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})
        with pytest.raises(ValidationError):
            clean_workshop_cache(steamcmd, tmp_path / "Mods", orphan_only=False)

    def test_missing_cache_dir_raises_config_error(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        with pytest.raises(ConfigError):
            clean_workshop_cache(steamcmd, tmp_path / "Mods")

    def test_empty_explicit_ids_removes_nothing(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        orphan_dir = _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})
        result = clean_workshop_cache(steamcmd, tmp_path / "Mods", workshop_ids=[])
        assert result["removed"] == 0
        assert orphan_dir.is_dir()

    def test_path_traversal_ids_are_skipped_and_outside_dir_survives(
        self, tmp_path: Path, db_ready
    ):
        steamcmd = _steamcmd(tmp_path)
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_bytes(b"keep")
        _make_cache_item(steamcmd, "111", {"a.txt": b"a" * 10})

        result = clean_workshop_cache(
            steamcmd,
            tmp_path / "Mods",
            workshop_ids=["../victim", "..", "", "111/../222"],
        )
        assert result["removed"] == 0
        assert result["removed_ids"] == []
        assert (victim / "keep.txt").exists()

    def test_symlinked_cache_item_is_not_followed(self, tmp_path: Path, db_ready):
        steamcmd = _steamcmd(tmp_path)
        root = _content_dir(steamcmd)
        root.mkdir(parents=True)
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        (outside / "data.txt").write_bytes(b"data")
        try:
            os.symlink(outside, root / "111", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("directory symlinks unavailable on this platform")

        scan = scan_workshop_cache(steamcmd, tmp_path / "Mods")
        assert scan["total_items"] == 0
        result = clean_workshop_cache(steamcmd, tmp_path / "Mods", workshop_ids=["111"])
        assert result["removed"] == 0
        assert (outside / "data.txt").exists()


# ── routes ─────────────────────────────────────────────────────────


class TestWorkshopCacheRoutes:
    def test_get_returns_exists_false_without_cache_dir(self, client: TestClient, cfg):
        resp = client.get("/api/cache/workshop")
        assert resp.status_code == 200
        body = resp.json()
        assert body["exists"] is False
        assert body["content_dir"] == str(_content_dir(cfg.steamcmd_path))
        assert body["items"] == []
        assert body["total_items"] == 0

    def test_get_reports_items_and_installed_state(self, client: TestClient, cfg):
        _make_cache_item(cfg.steamcmd_path, "111", {"a.txt": b"a" * 50})
        _make_cache_item(cfg.steamcmd_path, "222", {"b.txt": b"b" * 150})
        _make_installed_mod(cfg.mods_dir, "Installed Mod", "111")

        resp = client.get("/api/cache/workshop")
        assert resp.status_code == 200
        body = resp.json()
        assert body["exists"] is True
        assert body["total_items"] == 2
        assert body["total_bytes"] == 200
        assert body["installed_items"] == 1
        assert body["installed_bytes"] == 50
        assert body["orphan_items"] == 1
        assert body["orphan_bytes"] == 150
        assert [i["workshop_id"] for i in body["items"]] == ["222", "111"]
        by_id = {i["workshop_id"]: i for i in body["items"]}
        assert by_id["111"]["installed"] is True
        assert by_id["111"]["folder"] == "Installed Mod"
        assert by_id["222"]["installed"] is False
        assert by_id["222"]["folder"] is None

    def test_post_clean_default_body_removes_orphans(self, client: TestClient, cfg):
        installed_dir = _make_cache_item(cfg.steamcmd_path, "111", {"a.txt": b"a" * 40})
        orphan_dir = _make_cache_item(cfg.steamcmd_path, "222", {"b.txt": b"b" * 80})
        _make_installed_mod(cfg.mods_dir, "Installed Mod", "111")

        resp = client.post("/api/cache/workshop/clean", json={})
        assert resp.status_code == 200
        assert resp.json() == {
            "removed": 1,
            "freed_bytes": 80,
            "removed_ids": ["222"],
            "skipped": [],
        }
        assert installed_dir.is_dir()
        assert not orphan_dir.exists()

        after = client.get("/api/cache/workshop").json()
        assert after["total_items"] == 1
        assert after["orphan_items"] == 0

    def test_post_clean_without_body_uses_defaults(self, client: TestClient, cfg):
        _make_cache_item(cfg.steamcmd_path, "222", {"b.txt": b"b" * 80})
        resp = client.post("/api/cache/workshop/clean")
        assert resp.status_code == 200
        assert resp.json()["removed"] == 1

    def test_post_clean_explicit_ids(self, client: TestClient, cfg):
        a = _make_cache_item(cfg.steamcmd_path, "111", {"a.txt": b"a" * 10})
        b = _make_cache_item(cfg.steamcmd_path, "222", {"b.txt": b"b" * 20})
        resp = client.post("/api/cache/workshop/clean", json={"workshop_ids": ["111", "nope"]})
        assert resp.status_code == 200
        body = resp.json()
        assert body["removed_ids"] == ["111"]
        assert body["skipped"] == ["nope"]
        assert body["freed_bytes"] == 10
        assert not a.exists()
        assert b.is_dir()

    def test_post_clean_missing_cache_dir_is_400_error_contract(self, client: TestClient):
        resp = client.post("/api/cache/workshop/clean", json={})
        assert resp.status_code == 400
        body = resp.json()
        assert set(body) == {"error", "detail"}
        assert body["error"] == "ConfigError"
        assert isinstance(body["detail"], str) and body["detail"]

    def test_post_clean_orphan_only_false_without_ids_is_400(self, client: TestClient, cfg):
        _make_cache_item(cfg.steamcmd_path, "111", {"a.txt": b"a" * 10})
        resp = client.post("/api/cache/workshop/clean", json={"orphan_only": False})
        assert resp.status_code == 400
        body = resp.json()
        assert body["error"] == "ValidationError"

    def test_post_clean_bad_body_type_is_422_contract(self, client: TestClient):
        resp = client.post("/api/cache/workshop/clean", json={"workshop_ids": "123"})
        assert resp.status_code == 422
        body = resp.json()
        assert set(body) == {"error", "detail"}
        assert body["error"] == "ValidationError"
        assert isinstance(body["detail"], str)
