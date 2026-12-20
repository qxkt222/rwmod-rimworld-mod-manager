"""Schema v6: installed_manifests + pending_conflicts tables and helpers.

Covers the fresh-install schema, the v5 → v6 in-place upgrade (old rows kept,
new tables writable) and CRUD/isolation/round-trip behaviour of the seven
exported functions the parallel downloader calls.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

import rwmod.database as db_mod
from rwmod.config import Config, InstanceConfig
from rwmod.database import (
    SCHEMA_VERSION,
    close_db,
    create_pending_conflict,
    delete_installed_manifest,
    delete_pending_conflict,
    get_conn,
    get_installed_manifest,
    get_pending_conflict,
    init_db,
    list_pending_conflicts,
    upsert_installed_manifest,
)


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolated fresh v6 DB (conftest already redirected homes)."""
    db_path = tmp_path / "v6.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    close_db()
    init_db()
    yield db_path
    close_db()


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


class TestFreshSchema:
    def test_fresh_db_is_v6_with_new_tables(self, temp_db: Path) -> None:
        assert SCHEMA_VERSION == 6
        conn = get_conn()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        tables = _tables(conn)
        assert {"installed_manifests", "pending_conflicts"} <= tables

    def test_new_tables_have_contract_columns(self, temp_db: Path) -> None:
        conn = get_conn()

        def columns(table: str) -> set[str]:
            return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

        assert columns("installed_manifests") == {
            "instance_id",
            "workshop_id",
            "folder",
            "manifest_id",
            "manifest_json",
            "installed_at",
        }
        assert columns("pending_conflicts") == {
            "id",
            "instance_id",
            "workshop_id",
            "folder",
            "staging_dir",
            "manifest_id",
            "files_json",
            "status",
            "created_at",
        }


def _make_v5_db(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build a genuine v5 database by running the real migrations 1..5 only."""
    with monkeypatch.context() as m:
        m.setattr(db_mod, "_MIGRATIONS", [x for x in db_mod._MIGRATIONS if x[0] <= 5])
        m.setattr(db_mod, "DB_PATH", db_path)
        close_db()
        init_db()
        conn = db_mod.get_conn()
        conn.execute(
            "INSERT INTO download_history (instance_id, workshop_id, status, msg)"
            " VALUES ('default', '111', 'success', 'kept')"
        )
        conn.execute(
            "INSERT INTO events (ts, level, category, message, detail)"
            " VALUES ('2026-01-01T00:00:00Z', 'info', 'system', 'old event', '')"
        )
        conn.execute(
            "INSERT INTO local_mod_metadata (instance_id, folder, name, workshop_id)"
            " VALUES ('default', 'OldMod', 'Old', '111')"
        )
        conn.execute(
            "INSERT INTO download_queue (instance_id, workshop_id, name, status)"
            " VALUES ('default', '222', 'Queued', 'pending')"
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        assert "installed_manifests" not in _tables(conn)
        assert "pending_conflicts" not in _tables(conn)
        close_db()


class TestMigrationFromV5:
    def test_v5_upgrades_to_v6_keeping_old_data(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "v5_to_v6.db"
        _make_v5_db(db_path, monkeypatch)

        with monkeypatch.context() as m:
            m.setattr(db_mod, "DB_PATH", db_path)
            init_db()
            conn = get_conn()
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
            assert {"installed_manifests", "pending_conflicts"} <= _tables(conn)

            history = conn.execute(
                "SELECT workshop_id, status, msg FROM download_history"
            ).fetchall()
            assert [tuple(r) for r in history] == [("111", "success", "kept")]
            events = conn.execute("SELECT message FROM events").fetchall()
            assert [r[0] for r in events] == ["old event"]
            meta = conn.execute("SELECT folder, workshop_id FROM local_mod_metadata").fetchall()
            assert [tuple(r) for r in meta] == [("OldMod", "111")]
            queue = conn.execute("SELECT workshop_id, status FROM download_queue").fetchall()
            assert [tuple(r) for r in queue] == [("222", "pending")]

            # New tables are writable after the upgrade.
            upsert_installed_manifest("default", "333", "SomeMod", "m1", '{"files":[]}')
            conflict_id = create_pending_conflict(
                "default",
                "333",
                "SomeMod",
                str(tmp_path / "staging"),
                "m1",
                [
                    {
                        "path": "About/About.xml",
                        "reason": "modified",
                        "old_sha1": "a",
                        "new_sha1": "b",
                    }
                ],
            )
            assert conflict_id > 0
            assert get_installed_manifest("default", "333") is not None
            assert get_pending_conflict(conflict_id) is not None
            close_db()

    def test_second_init_db_is_idempotent(self, temp_db: Path) -> None:
        conn = get_conn()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        close_db()
        init_db()
        assert get_conn().execute("PRAGMA user_version").fetchone()[0] == 6
        # Table still usable after a re-init (no re-run of migration DDL).
        upsert_installed_manifest(None, "1", "F", "m", "{}")
        assert get_installed_manifest(None, "1") is not None


class TestInstalledManifests:
    def test_crud_and_upsert_overwrite(self, temp_db: Path) -> None:
        assert get_installed_manifest(None, "3540066516") is None

        manifest_json = '{"workshop_id":"3540066516","manifest_id":"111","files":[]}'
        before = int(time.time())
        upsert_installed_manifest(None, "3540066516", "Vanilla Factions", "111", manifest_json)
        row = get_installed_manifest(None, "3540066516")
        assert row is not None
        assert row["instance_id"] == "default"
        assert row["workshop_id"] == "3540066516"
        assert row["folder"] == "Vanilla Factions"
        assert row["manifest_id"] == "111"
        assert row["manifest_json"] == manifest_json
        assert isinstance(row["installed_at"], int)
        assert before - 1 <= row["installed_at"] <= int(time.time()) + 1

        # Upsert updates the row in place instead of adding a second one.
        upsert_installed_manifest(None, "3540066516", "Renamed", "222", '{"v":2}')
        rows = get_conn().execute("SELECT COUNT(*) FROM installed_manifests").fetchone()[0]
        assert rows == 1
        updated = get_installed_manifest("default", "3540066516")
        assert updated is not None
        assert updated["folder"] == "Renamed"
        assert updated["manifest_id"] == "222"
        assert updated["manifest_json"] == '{"v":2}'

        delete_installed_manifest(None, "3540066516")
        assert get_installed_manifest("default", "3540066516") is None
        # Deleting a missing row is a no-op.
        delete_installed_manifest(None, "missing")

    def test_instances_are_isolated(self, temp_db: Path) -> None:
        upsert_installed_manifest("alpha", "9", "AlphaMod", "m-a", '{"who":"alpha"}')
        upsert_installed_manifest("beta", "9", "BetaMod", "m-b", '{"who":"beta"}')

        assert get_installed_manifest("alpha", "9")["folder"] == "AlphaMod"
        assert get_installed_manifest("beta", "9")["folder"] == "BetaMod"

        delete_installed_manifest("alpha", "9")
        assert get_installed_manifest("alpha", "9") is None
        assert get_installed_manifest("beta", "9")["folder"] == "BetaMod"

    def test_none_uses_the_active_instance(self, temp_db: Path) -> None:
        cfg = Config(
            instances=[InstanceConfig(id="alpha"), InstanceConfig(id="beta")],
            active_instance="beta",
        )
        cfg.save()

        upsert_installed_manifest(None, "55", "BetaFolder", "m", "{}")
        assert get_installed_manifest("beta", "55") is not None
        assert get_installed_manifest("alpha", "55") is None
        assert get_installed_manifest(None, "55")["folder"] == "BetaFolder"


class TestPendingConflicts:
    def _files(self) -> list[dict]:
        return [
            {
                "path": "About/About.xml",
                "reason": "modified",
                "old_sha1": "a" * 40,
                "new_sha1": "b" * 40,
            },
            {"path": "Textures/新图标.png", "reason": "added", "old_sha1": None, "new_sha1": None},
        ]

    def test_create_get_roundtrip(self, temp_db: Path) -> None:
        before = int(time.time())
        cid = create_pending_conflict(
            "alpha",
            "3540066516",
            "Some Mod",
            "C:/staging/alpha/3540066516",
            "manifest-xyz",
            self._files(),
        )
        assert cid > 0
        row = get_pending_conflict(cid)
        assert row is not None
        assert row["id"] == cid
        assert row["instance_id"] == "alpha"
        assert row["workshop_id"] == "3540066516"
        assert row["folder"] == "Some Mod"
        assert row["staging_dir"] == "C:/staging/alpha/3540066516"
        assert row["manifest_id"] == "manifest-xyz"
        assert row["status"] == "pending"
        assert before - 1 <= row["created_at"] <= int(time.time()) + 1
        assert row["files"] == self._files()

        assert get_pending_conflict(cid + 999) is None

    def test_manifest_id_may_be_empty(self, temp_db: Path) -> None:
        cid = create_pending_conflict("alpha", "1", "F", "C:/s", "", [])
        row = get_pending_conflict(cid)
        assert row is not None
        assert row["manifest_id"] == ""
        assert row["files"] == []

    def test_delete_removes_row(self, temp_db: Path) -> None:
        cid = create_pending_conflict("alpha", "1", "F", "C:/s", "m", self._files())
        delete_pending_conflict(cid)
        assert get_pending_conflict(cid) is None
        delete_pending_conflict(cid)  # deleting again is a no-op

    def test_list_only_pending_and_optional_instance_filter(self, temp_db: Path) -> None:
        pending_a = create_pending_conflict("alpha", "1", "A", "C:/s/a", "m", self._files())
        pending_b = create_pending_conflict("beta", "2", "B", "C:/s/b", "m", self._files())
        resolved = create_pending_conflict("alpha", "3", "R", "C:/s/r", "m", self._files())
        cancelled = create_pending_conflict("beta", "4", "C", "C:/s/c", "m", self._files())
        conn = get_conn()
        conn.execute("UPDATE pending_conflicts SET status='resolved' WHERE id=?", (resolved,))
        conn.execute("UPDATE pending_conflicts SET status='cancelled' WHERE id=?", (cancelled,))
        conn.commit()

        everything = list_pending_conflicts(None)
        assert [r["id"] for r in everything] == [pending_a, pending_b]
        assert all(r["status"] == "pending" for r in everything)
        assert everything[0]["files"] == self._files()

        only_alpha = list_pending_conflicts("alpha")
        assert [r["id"] for r in only_alpha] == [pending_a]
        assert list_pending_conflicts("beta")[0]["id"] == pending_b
        assert list_pending_conflicts("ghost") == []

    def test_none_instance_uses_the_active_instance_on_create(self, temp_db: Path) -> None:
        cfg = Config(
            instances=[InstanceConfig(id="alpha"), InstanceConfig(id="beta")],
            active_instance="beta",
        )
        cfg.save()
        cid = create_pending_conflict(None, "77", "F", "C:/s", "m", self._files())
        row = get_pending_conflict(cid)
        assert row is not None
        assert row["instance_id"] == "beta"
