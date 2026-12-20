"""v0.10 download-engine config fields: defaults, TOML round-trip, validate,
and GET/POST /api/config.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rwmod.config import Config
from rwmod.errors import ConfigError

# An absolute path that the API accepts on every platform CI runs on.
_EXE_ABS = "E:/Tools/rwmod-parallel.exe" if os.name == "nt" else "/opt/Tools/rwmod-parallel.exe"

NEW_DEFAULTS = {
    "download_engine": "auto",
    "parallel_connections": 8,
    "parallel_total_connections": 16,
    "parallel_jobs": 2,
    "parallel_exe_path": "",
}


def _cfg(tmp_path: Path, **kwargs: object) -> Config:
    """Config whose validate() prerequisites (steamcmd exe, mods dir) exist."""
    steamcmd = tmp_path / "steamcmd.exe"
    steamcmd.touch()
    cfg = Config(steamcmd_path=steamcmd, mods_dir=tmp_path / "Mods", **kwargs)
    return cfg


def _read_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


class TestDefaultsAndRoundTrip:
    def test_defaults(self, tmp_path: Path):
        cfg = _cfg(tmp_path)
        for key, value in NEW_DEFAULTS.items():
            assert getattr(cfg, key) == value

    def test_default_config_writes_no_new_keys(self, tmp_path: Path, monkeypatch):
        path = tmp_path / ".rwmod.toml"
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        _cfg(tmp_path).save()
        data = _read_toml(path)
        for key in NEW_DEFAULTS:
            assert key not in data

    def test_non_default_values_round_trip_through_v2_file(self, tmp_path: Path, monkeypatch):
        path = tmp_path / ".rwmod.toml"
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        cfg = _cfg(
            tmp_path,
            download_engine="parallel",
            parallel_connections=12,
            parallel_total_connections=24,
            parallel_jobs=4,
            parallel_exe_path="E:/Tools/rwmod-parallel.exe",
        )
        cfg.save()

        data = _read_toml(path)
        assert data["download_engine"] == "parallel"
        assert data["parallel_connections"] == 12
        assert data["parallel_total_connections"] == 24
        assert data["parallel_jobs"] == 4
        assert data["parallel_exe_path"] == "E:/Tools/rwmod-parallel.exe"

        loaded = Config.load()
        assert loaded.download_engine == "parallel"
        assert loaded.parallel_connections == 12
        assert loaded.parallel_total_connections == 24
        assert loaded.parallel_jobs == 4
        assert loaded.parallel_exe_path == "E:/Tools/rwmod-parallel.exe"

    def test_v1_flat_file_reads_new_fields(self, tmp_path: Path, monkeypatch):
        path = tmp_path / ".rwmod.toml"
        path.write_text(
            'steamcmd_path = "D:/steamcmd/steamcmd.exe"\n'
            'mods_dir = "E:/MyMods"\n'
            'rimworld_dir = "E:/RimWorld"\n'
            'download_engine = "steamcmd"\n'
            "parallel_connections = 4\n"
            "parallel_total_connections = 10\n"
            "parallel_jobs = 3\n"
            'parallel_exe_path = "E:/Tools/p.exe"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        loaded = Config.load()
        assert loaded.download_engine == "steamcmd"
        assert loaded.parallel_connections == 4
        assert loaded.parallel_total_connections == 10
        assert loaded.parallel_jobs == 3
        assert loaded.parallel_exe_path == "E:/Tools/p.exe"

    def test_old_config_without_new_fields_uses_defaults(self, tmp_path: Path, monkeypatch):
        path = tmp_path / ".rwmod.toml"
        path.write_text(
            'steamcmd_path = "D:/steamcmd/steamcmd.exe"\nmods_dir = "E:/MyMods"\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        loaded = Config.load()
        for key, value in NEW_DEFAULTS.items():
            assert getattr(loaded, key) == value

    def test_bad_int_types_fall_back_to_defaults(self, tmp_path: Path, monkeypatch):
        path = tmp_path / ".rwmod.toml"
        path.write_text(
            'steamcmd_path = "D:/steamcmd/steamcmd.exe"\n'
            'mods_dir = "E:/MyMods"\n'
            'parallel_connections = "not-a-number"\n'
            "parallel_total_connections = true\n"
            "parallel_jobs = 3.0\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(Config, "CONFIG_PATH", path)
        loaded = Config.load()
        assert loaded.parallel_connections == 8
        assert loaded.parallel_total_connections == 16
        assert loaded.parallel_jobs == 3


class TestValidate:
    def test_valid_extremes_pass(self, tmp_path: Path):
        cfg = _cfg(
            tmp_path,
            download_engine="parallel",
            parallel_connections=32,
            parallel_total_connections=64,
            parallel_jobs=8,
        )
        cfg.validate()
        assert cfg.mods_dir.exists()

    @pytest.mark.parametrize("engine", ["auto", "parallel", "steamcmd"])
    def test_all_engines_accepted(self, tmp_path: Path, engine: str):
        _cfg(tmp_path, download_engine=engine).validate()

    def test_invalid_engine_rejected(self, tmp_path: Path):
        cfg = _cfg(tmp_path, download_engine="aria2")
        with pytest.raises(ConfigError, match="download_engine"):
            cfg.validate()

    @pytest.mark.parametrize("value", [0, -1, 33, 999])
    def test_parallel_connections_out_of_range(self, tmp_path: Path, value: int):
        cfg = _cfg(tmp_path, parallel_connections=value)
        with pytest.raises(ConfigError, match="parallel_connections"):
            cfg.validate()

    @pytest.mark.parametrize("value", [0, 65])
    def test_parallel_total_connections_out_of_range(self, tmp_path: Path, value: int):
        cfg = _cfg(tmp_path, parallel_total_connections=value)
        with pytest.raises(ConfigError, match="parallel_total_connections"):
            cfg.validate()

    @pytest.mark.parametrize("value", [0, 9])
    def test_parallel_jobs_out_of_range(self, tmp_path: Path, value: int):
        cfg = _cfg(tmp_path, parallel_jobs=value)
        with pytest.raises(ConfigError, match="parallel_jobs"):
            cfg.validate()


class TestConfigApi:
    def test_get_exposes_new_fields_with_defaults(self, client: TestClient):
        data = client.get("/api/config").json()
        for key, value in NEW_DEFAULTS.items():
            assert data[key] == value

    def test_post_updates_and_persists_new_fields(self, client: TestClient):
        resp = client.post(
            "/api/config",
            json={
                "download_engine": "parallel",
                "parallel_connections": 12,
                "parallel_total_connections": 24,
                "parallel_jobs": 4,
                "parallel_exe_path": _EXE_ABS,
            },
        )
        assert resp.status_code == 200, resp.text
        data = client.get("/api/config").json()
        assert data["download_engine"] == "parallel"
        assert data["parallel_connections"] == 12
        assert data["parallel_total_connections"] == 24
        assert data["parallel_jobs"] == 4
        assert data["parallel_exe_path"] == _EXE_ABS

        # Persisted to the isolated config file and reloaded from disk.
        loaded = Config.load()
        assert loaded.download_engine == "parallel"
        assert loaded.parallel_connections == 12
        assert loaded.parallel_total_connections == 24
        assert loaded.parallel_jobs == 4
        assert loaded.parallel_exe_path == _EXE_ABS

    def test_post_omitted_fields_keep_their_values(self, client: TestClient):
        assert client.post("/api/config", json={"parallel_jobs": 5}).status_code == 200
        assert client.post("/api/config", json={"parallel_connections": 4}).status_code == 200
        data = client.get("/api/config").json()
        assert data["parallel_jobs"] == 5
        assert data["parallel_connections"] == 4
        assert data["download_engine"] == "auto"

    def test_post_invalid_engine_is_422(self, client: TestClient):
        resp = client.post("/api/config", json={"download_engine": "curl"})
        assert resp.status_code == 422
        assert resp.json()["error"] == "ValidationError"
        assert client.get("/api/config").json()["download_engine"] == "auto"

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("parallel_connections", 0),
            ("parallel_connections", 33),
            ("parallel_total_connections", 0),
            ("parallel_total_connections", 65),
            ("parallel_jobs", 0),
            ("parallel_jobs", 9),
        ],
    )
    def test_post_out_of_range_is_400(self, client: TestClient, field: str, value: int):
        before = client.get("/api/config").json()[field]
        resp = client.post("/api/config", json={field: value})
        assert resp.status_code == 400
        body = resp.json()
        assert body["error"] == "ValidationError"
        assert field in body["detail"]
        assert client.get("/api/config").json()[field] == before

    def test_post_wrong_type_for_int_is_422(self, client: TestClient):
        resp = client.post("/api/config", json={"parallel_connections": "many"})
        assert resp.status_code == 422
        assert resp.json()["error"] == "ValidationError"

    def test_post_empty_parallel_exe_path_is_allowed(self, client: TestClient):
        assert client.get("/api/config").json()["parallel_exe_path"] == ""
        resp = client.post("/api/config", json={"parallel_exe_path": ""})
        assert resp.status_code == 200
        assert client.get("/api/config").json()["parallel_exe_path"] == ""

    def test_post_absolute_nonexistent_parallel_exe_is_allowed(
        self, client: TestClient, tmp_path: Path
    ):
        target = tmp_path / "tools" / "rwmod-parallel.exe"  # not built yet
        assert not target.exists()
        resp = client.post("/api/config", json={"parallel_exe_path": str(target)})
        assert resp.status_code == 200, resp.text
        assert client.get("/api/config").json()["parallel_exe_path"] == str(target)

    def test_post_relative_parallel_exe_is_400(self, client: TestClient):
        resp = client.post("/api/config", json={"parallel_exe_path": "tools/rwmod-parallel.exe"})
        assert resp.status_code == 400
        assert "绝对路径" in resp.json()["detail"]

    def test_post_parallel_exe_inside_mods_dir_is_400(self, client: TestClient, tmp_path: Path):
        planted = tmp_path / "Mods" / "evil" / "rwmod-parallel.exe"
        planted.parent.mkdir(parents=True, exist_ok=True)
        resp = client.post("/api/config", json={"parallel_exe_path": str(planted)})
        assert resp.status_code == 400
        assert "可上传目录" in resp.json()["detail"]
        assert client.get("/api/config").json()["parallel_exe_path"] == ""

    def test_post_parallel_exe_inside_backup_dir_is_400(self, client: TestClient, tmp_path: Path):
        planted = tmp_path / "Backups" / "rwmod-parallel.exe"
        planted.parent.mkdir(parents=True, exist_ok=True)
        resp = client.post("/api/config", json={"parallel_exe_path": str(planted)})
        assert resp.status_code == 400
        assert "可上传目录" in resp.json()["detail"]

    def test_post_parallel_exe_directory_is_400(self, client: TestClient, tmp_path: Path):
        directory = tmp_path / "bin"
        directory.mkdir()
        resp = client.post("/api/config", json={"parallel_exe_path": str(directory)})
        assert resp.status_code == 400
        assert "不能是目录" in resp.json()["detail"]
