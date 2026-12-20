"""Tests for ``parallel_downloader.resolve_conflict`` — per-file merge of a
staged mod version into ``mods_dir``.

Everything runs in ``tmp_path`` with an isolated SQLite DB; ``Config.load()``
reads the config saved by the ``env`` fixture through conftest's redirected
``Config.CONFIG_PATH`` / ``Path.home``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import rwmod.database as db_mod
from rwmod.config import Config, InstanceConfig
from rwmod.database import (
    close_db,
    create_pending_conflict,
    get_installed_manifest,
    get_pending_conflict,
    init_db,
)
from rwmod.download.parallel_downloader import ConflictInstanceNotFoundError, resolve_conflict


@dataclass
class Env:
    tmp_path: Path
    cfg: Config
    mods_dir: Path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "conflict_test.db")
    close_db()
    init_db()
    mods_dir = tmp_path / "Mods"
    mods_dir.mkdir()
    steamcmd = tmp_path / "steamcmd" / "steamcmd.exe"
    steamcmd.parent.mkdir(parents=True, exist_ok=True)
    steamcmd.write_bytes(b"")
    cfg = Config(steamcmd_path=steamcmd, mods_dir=mods_dir, backup_dir=tmp_path / "Backups")
    cfg.save()
    yield Env(tmp_path=tmp_path, cfg=cfg, mods_dir=mods_dir)
    close_db()


def _setup_conflict(
    env: Env,
    *,
    folder: str = "Some Mod",
    workshop_id: str = "222",
    manifest_entries: list[str] | None = None,
    staging_files: dict[str, bytes] | None = None,
    local_files: dict[str, bytes] | None = None,
    conflict_files: list[dict[str, Any]] | None = None,
    manifest_payload_files: list[dict[str, Any]] | None = None,
    manifest_id: str = "m-new",
    write_manifest: bool = True,
    instance_id: str = "default",
) -> dict[str, Any]:
    entries = list(manifest_entries or [])
    staging_files = dict(staging_files or {})
    local_files = dict(local_files or {})
    conflict_files = list(conflict_files or [])
    staging_dir = env.tmp_path / "staging" / instance_id / workshop_id
    staging_dir.mkdir(parents=True, exist_ok=True)
    for rel, data in staging_files.items():
        p = staging_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    if write_manifest:
        payload = manifest_payload_files
        if payload is None:
            payload = [
                {
                    "path": rel,
                    "size": len(staging_files.get(rel, b"")),
                    "sha1": "h",
                    "chunks": [],
                }
                for rel in entries
            ]
        manifest = {"workshop_id": workshop_id, "manifest_id": manifest_id, "files": payload}
        (staging_dir / ".rwmod-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    prev_path = staging_dir.parent / f"{workshop_id}.prev.json"
    prev_path.write_text("{}", encoding="utf-8")

    target = env.mods_dir / folder
    target.mkdir(parents=True, exist_ok=True)
    for rel, data in local_files.items():
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    cid = create_pending_conflict(
        instance_id, workshop_id, folder, str(staging_dir), manifest_id, conflict_files
    )
    row = get_pending_conflict(cid)
    assert row is not None
    return row


def _staging_dir_for(row: dict[str, Any]) -> Path:
    return Path(row["staging_dir"])


def _save_multi_instance_config(env: Env, active: str, mods_dirs: dict[str, Path]) -> None:
    """Persist a config with one instance per ``mods_dirs`` entry."""
    cfg = Config(
        steamcmd_path=env.cfg.steamcmd_path,
        instances=[
            InstanceConfig(
                id=iid,
                name=iid,
                steamcmd_path=env.cfg.steamcmd_path,
                mods_dir=mods,
                rimworld_dir=env.tmp_path / f"RimWorld-{iid}",
                backup_dir=env.tmp_path / f"Backups-{iid}",
            )
            for iid, mods in mods_dirs.items()
        ],
        active_instance=active,
    )
    cfg.save()
    Config._cache = None  # drop any config cached earlier in this test


class TestResolveMixed:
    def test_overwrite_keep_and_non_conflict_files(self, env: Env):
        conflict_files = [
            {
                "path": "About/About.xml",
                "reason": "modified",
                "old_sha1": "o1",
                "new_sha1": "n1",
            },
            {
                "path": "Textures/mod.png",
                "reason": "modified",
                "old_sha1": "o2",
                "new_sha1": "n2",
            },
            {"path": "Extra/added.txt", "reason": "added", "old_sha1": None, "new_sha1": None},
            {"path": "Extra/keep.txt", "reason": "added", "old_sha1": None, "new_sha1": None},
        ]
        row = _setup_conflict(
            env,
            manifest_entries=["About/About.xml", "Common/new.xml", "Textures/mod.png"],
            staging_files={
                "About/About.xml": b"NEW-ABOUT",
                "Common/new.xml": b"NEW-COMMON",
                "Textures/mod.png": b"NEW-TEX",
            },
            local_files={
                "About/About.xml": b"LOCAL-ABOUT",
                "Common/new.xml": b"OLD-COMMON",
                "Textures/mod.png": b"LOCAL-TEX",
                "Extra/added.txt": b"LOCAL-ADDED",
                "Extra/keep.txt": b"LOCAL-KEEP",
                "unrelated.txt": b"UNRELATED",
            },
            conflict_files=conflict_files,
        )
        staging = _staging_dir_for(row)
        manifest_raw = (staging / ".rwmod-manifest.json").read_text(encoding="utf-8")
        prev_path = staging.parent / "222.prev.json"
        target = env.mods_dir / "Some Mod"

        decisions = [
            {"path": "About/About.xml", "action": "overwrite"},
            {"path": "Textures/mod.png", "action": "keep"},
            {"path": "Extra/added.txt", "action": "overwrite"},
            {"path": "Extra/keep.txt", "action": "keep"},
        ]
        installed = resolve_conflict(row, decisions)

        # About (copy) + Common/new.xml (copy, non-conflict) + Extra/added.txt (delete)
        assert installed == 3
        assert (target / "About" / "About.xml").read_bytes() == b"NEW-ABOUT"
        assert (target / "Common" / "new.xml").read_bytes() == b"NEW-COMMON"
        assert (target / "Textures" / "mod.png").read_bytes() == b"LOCAL-TEX"
        assert not (target / "Extra" / "added.txt").exists()
        assert (target / "Extra" / "keep.txt").read_bytes() == b"LOCAL-KEEP"
        assert (target / "unrelated.txt").read_bytes() == b"UNRELATED"

        stored = get_installed_manifest("default", "222")
        assert stored is not None
        assert stored["folder"] == "Some Mod"
        assert stored["manifest_id"] == "m-new"
        assert stored["manifest_json"] == manifest_raw

        assert get_pending_conflict(int(row["id"])) is None
        assert not staging.exists()
        assert not prev_path.exists()

    def test_all_keep_only_copies_non_conflict_files(self, env: Env):
        conflict_files = [
            {"path": "About/About.xml", "reason": "modified", "old_sha1": "o", "new_sha1": "n"},
            {"path": "Textures/mod.png", "reason": "modified", "old_sha1": "o", "new_sha1": "n"},
            {"path": "Extra/added.txt", "reason": "added", "old_sha1": None, "new_sha1": None},
        ]
        row = _setup_conflict(
            env,
            manifest_entries=["About/About.xml", "Common/new.xml", "Textures/mod.png"],
            staging_files={
                "About/About.xml": b"NEW-ABOUT",
                "Common/new.xml": b"NEW-COMMON",
                "Textures/mod.png": b"NEW-TEX",
            },
            local_files={
                "About/About.xml": b"LOCAL-ABOUT",
                "Textures/mod.png": b"LOCAL-TEX",
                "Extra/added.txt": b"LOCAL-ADDED",
            },
            conflict_files=conflict_files,
        )
        target = env.mods_dir / "Some Mod"
        decisions = [
            {"path": "About/About.xml", "action": "keep"},
            {"path": "Textures/mod.png", "action": "keep"},
            {"path": "Extra/added.txt", "action": "keep"},
        ]
        installed = resolve_conflict(row, decisions)

        assert installed == 1
        assert (target / "About" / "About.xml").read_bytes() == b"LOCAL-ABOUT"
        assert (target / "Textures" / "mod.png").read_bytes() == b"LOCAL-TEX"
        assert (target / "Extra" / "added.txt").read_bytes() == b"LOCAL-ADDED"
        assert (target / "Common" / "new.xml").read_bytes() == b"NEW-COMMON"
        assert get_pending_conflict(int(row["id"])) is None

    def test_nested_new_file_creates_parent_dirs(self, env: Env):
        row = _setup_conflict(
            env,
            manifest_entries=["NewDir/Sub/deep/file.txt"],
            staging_files={"NewDir/Sub/deep/file.txt": b"deep-bytes"},
            local_files={"keep_local.txt": b"keep"},
        )
        target = env.mods_dir / "Some Mod"
        installed = resolve_conflict(row, [])

        assert installed == 1
        assert (target / "NewDir" / "Sub" / "deep" / "file.txt").read_bytes() == b"deep-bytes"
        assert (target / "keep_local.txt").read_bytes() == b"keep"
        row_db = get_installed_manifest("default", "222")
        assert row_db is not None
        assert row_db["manifest_id"] == "m-new"

    def test_instance_id_from_row_is_used_for_manifest(self, env: Env):
        alpha_mods = env.tmp_path / "AlphaMods"
        beta_mods = env.tmp_path / "BetaMods"
        alpha_mods.mkdir()
        beta_mods.mkdir()
        _save_multi_instance_config(env, "alpha", {"alpha": alpha_mods, "beta": beta_mods})
        env.mods_dir = alpha_mods
        row = _setup_conflict(
            env,
            instance_id="alpha",
            manifest_entries=["a.txt"],
            staging_files={"a.txt": b"new-a"},
            local_files={"a.txt": b"old-a"},
        )
        assert resolve_conflict(row, []) == 1
        assert (alpha_mods / "Some Mod" / "a.txt").read_bytes() == b"new-a"
        assert not (beta_mods / "Some Mod").exists()
        assert get_installed_manifest("alpha", "222") is not None
        assert get_installed_manifest("beta", "222") is None


class TestResolveInstanceScope:
    def test_resolves_into_the_rows_instance_not_the_active_one(self, env: Env):
        alpha_mods = env.tmp_path / "AlphaMods"
        beta_mods = env.tmp_path / "BetaMods"
        alpha_mods.mkdir()
        beta_mods.mkdir()
        # Active instance is alpha; the conflict row belongs to beta.
        _save_multi_instance_config(env, "alpha", {"alpha": alpha_mods, "beta": beta_mods})
        env.mods_dir = beta_mods
        local_alpha = alpha_mods / "Some Mod"
        (local_alpha / "About").mkdir(parents=True)
        (local_alpha / "About" / "About.xml").write_bytes(b"ALPHA-UNTOUCHED")

        row = _setup_conflict(
            env,
            instance_id="beta",
            manifest_entries=["About/About.xml"],
            staging_files={"About/About.xml": b"BETA-NEW"},
            local_files={"About/About.xml": b"BETA-OLD"},
        )
        assert resolve_conflict(row, []) == 1

        assert (beta_mods / "Some Mod" / "About" / "About.xml").read_bytes() == b"BETA-NEW"
        # The active instance's Mods directory was not touched at all.
        assert (local_alpha / "About" / "About.xml").read_bytes() == b"ALPHA-UNTOUCHED"
        assert not (alpha_mods / "Some Mod" / "a.txt").exists()
        assert get_installed_manifest("beta", "222") is not None
        assert get_installed_manifest("alpha", "222") is None
        assert get_pending_conflict(int(row["id"])) is None

    def test_deleted_instance_raises_clear_error_and_keeps_state(self, env: Env):
        row = _setup_conflict(
            env,
            instance_id="ghost",
            manifest_entries=["a.txt"],
            staging_files={"a.txt": b"new-a"},
            local_files={"a.txt": b"old-a"},
        )
        with pytest.raises(ConflictInstanceNotFoundError, match="ghost"):
            resolve_conflict(row, [])
        assert isinstance(ConflictInstanceNotFoundError("x"), ValueError)
        assert get_pending_conflict(int(row["id"])) is not None
        # Nothing was written into any configured instance's Mods directory.
        assert (env.mods_dir / "Some Mod" / "a.txt").read_bytes() == b"old-a"
        assert _staging_dir_for(row).is_dir()


class TestResolveErrors:
    def test_missing_manifest_raises_value_error(self, env: Env):
        row = _setup_conflict(
            env,
            manifest_entries=[],
            staging_files={},
            local_files={"About/About.xml": b"LOCAL"},
            write_manifest=False,
        )
        with pytest.raises(ValueError, match="rwmod-manifest"):
            resolve_conflict(row, [])
        assert get_pending_conflict(int(row["id"])) is not None
        target = env.mods_dir / "Some Mod"
        assert (target / "About" / "About.xml").read_bytes() == b"LOCAL"

    def test_invalid_manifest_json_raises_value_error(self, env: Env):
        row = _setup_conflict(env, manifest_entries=[], staging_files={})
        (_staging_dir_for(row) / ".rwmod-manifest.json").write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="无法解析"):
            resolve_conflict(row, [])
        assert get_pending_conflict(int(row["id"])) is not None

    def test_missing_staging_file_raises_value_error(self, env: Env):
        row = _setup_conflict(
            env,
            manifest_entries=["About/About.xml"],
            staging_files={},
            local_files={"About/About.xml": b"LOCAL"},
        )
        with pytest.raises(ValueError, match="暂存文件缺失"):
            resolve_conflict(row, [])
        target = env.mods_dir / "Some Mod"
        assert (target / "About" / "About.xml").read_bytes() == b"LOCAL"
        assert get_pending_conflict(int(row["id"])) is not None

    def test_missing_later_staging_file_leaves_earlier_files_untouched(self, env: Env):
        """Pre-validation: no file is overwritten when a later source is missing."""
        row = _setup_conflict(
            env,
            manifest_entries=["A/one.txt", "B/two.txt"],
            staging_files={"A/one.txt": b"NEW-ONE"},  # B/two.txt missing on disk
            local_files={"A/one.txt": b"OLD-ONE", "B/two.txt": b"OLD-TWO"},
        )
        with pytest.raises(ValueError, match="暂存文件缺失: B/two.txt"):
            resolve_conflict(row, [])
        target = env.mods_dir / "Some Mod"
        assert (target / "A" / "one.txt").read_bytes() == b"OLD-ONE"
        assert (target / "B" / "two.txt").read_bytes() == b"OLD-TWO"
        assert get_pending_conflict(int(row["id"])) is not None
        assert _staging_dir_for(row).is_dir()

    def test_unsafe_later_manifest_path_copies_nothing(self, env: Env):
        row = _setup_conflict(
            env,
            manifest_entries=["A/one.txt", "../evil.txt"],
            staging_files={"A/one.txt": b"NEW-ONE"},
            local_files={"A/one.txt": b"OLD-ONE"},
        )
        with pytest.raises(ValueError):
            resolve_conflict(row, [])
        target = env.mods_dir / "Some Mod"
        assert (target / "A" / "one.txt").read_bytes() == b"OLD-ONE"
        assert get_pending_conflict(int(row["id"])) is not None

    @pytest.mark.parametrize(
        "bad_path",
        [
            "../evil.txt",
            "a/../../evil.txt",
            "/abs/evil.txt",
            "\\abs\\evil.txt",
            "C:/evil.txt",
            "C:\\evil.txt",
            "..\\evil.txt",
        ],
    )
    def test_unsafe_manifest_path_raises_before_copying(self, env: Env, bad_path: str):
        row = _setup_conflict(
            env,
            manifest_entries=[],
            staging_files={},
            local_files={},
            manifest_payload_files=[{"path": bad_path, "size": 1, "sha1": "h", "chunks": []}],
        )
        with pytest.raises(ValueError):
            resolve_conflict(row, [])
        assert get_pending_conflict(int(row["id"])) is not None

    def test_unsafe_added_conflict_path_does_not_delete(self, env: Env):
        outside = env.mods_dir / "evil.txt"
        outside.write_bytes(b"keep-me")
        row = _setup_conflict(
            env,
            manifest_entries=[],
            staging_files={},
            local_files={},
            conflict_files=[
                {"path": "../evil.txt", "reason": "added", "old_sha1": None, "new_sha1": None}
            ],
        )
        with pytest.raises(ValueError):
            resolve_conflict(row, [{"path": "../evil.txt", "action": "overwrite"}])
        assert outside.read_bytes() == b"keep-me"
        assert get_pending_conflict(int(row["id"])) is not None

    def test_invalid_decision_action_raises_value_error(self, env: Env):
        row = _setup_conflict(
            env,
            manifest_entries=["About/About.xml"],
            staging_files={"About/About.xml": b"NEW"},
            local_files={"About/About.xml": b"OLD"},
            conflict_files=[
                {"path": "About/About.xml", "reason": "modified", "old_sha1": "o", "new_sha1": "n"}
            ],
        )
        with pytest.raises(ValueError, match="无效的处理动作"):
            resolve_conflict(row, [{"path": "About/About.xml", "action": "delete"}])
        assert get_pending_conflict(int(row["id"])) is not None

    @pytest.mark.parametrize("bad_folder", ["..", ".", "a/b", "a\\b"])
    def test_unsafe_folder_raises_value_error(self, env: Env, bad_folder: str):
        row = _setup_conflict(
            env,
            folder="Some Mod",
            manifest_entries=["a.txt"],
            staging_files={"a.txt": b"NEW"},
        )
        row["folder"] = bad_folder
        with pytest.raises(ValueError):
            resolve_conflict(row, [])
        assert get_pending_conflict(int(row["id"])) is not None
