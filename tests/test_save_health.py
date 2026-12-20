"""Tests for save_health.py + GET /api/saves/{save_name}/health.

Everything is built under ``tmp_path``: saves, Mods directories and RimWorld
version files. Nothing reads LocalLow, D:/RimWorld or the real ~/.rwmod*.
Route tests use the conftest ``client`` fixture (isolated config + DB) and
never import ``rwmod.server`` at module level.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from rwmod.config import Config
from rwmod.save_health import check_save_health


def _make_mod(
    mods_dir: Path,
    folder: str,
    package_id: str,
    supported: list[str] | None = None,
    name: str = "",
) -> Path:
    about = mods_dir / folder / "About"
    about.mkdir(parents=True, exist_ok=True)
    versions = ""
    if supported is not None:
        versions = (
            "<supportedVersions>"
            + "".join(f"<li>{v}</li>" for v in supported)
            + "</supportedVersions>"
        )
    (about / "About.xml").write_text(
        f"<ModMetaData><name>{name or folder}</name>"
        f"<packageId>{package_id}</packageId>{versions}</ModMetaData>",
        encoding="utf-8",
    )
    return mods_dir / folder


def _write_save(
    path: Path,
    mods: list[str],
    game_version: str | None = "1.5.4297 rev1117",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    version = f"<gameVersion>{game_version}</gameVersion>" if game_version is not None else ""
    items = "".join(f"<li>{m}</li>" for m in mods)
    path.write_text(
        f"<savegame><meta>{version}<modIds>{items}</modIds></meta></savegame>",
        encoding="utf-8",
    )
    return path


def _config(tmp_path: Path) -> Config:
    mods_dir = tmp_path / "Mods"
    rimworld_dir = tmp_path / "RimWorld"
    mods_dir.mkdir(parents=True, exist_ok=True)
    rimworld_dir.mkdir(parents=True, exist_ok=True)
    return Config(
        steamcmd_path=tmp_path / "steamcmd" / "steamcmd.exe",
        mods_dir=mods_dir,
        rimworld_dir=rimworld_dir,
        backup_dir=tmp_path / "Backups",
    )


def _setup_mods(cfg: Config, supported: list[str] | None = None) -> None:
    _make_mod(cfg.mods_dir, "Core", "ludeon.rimworld", supported=supported)
    _make_mod(cfg.mods_dir, "Harmony", "Brrainz.Harmony", supported=supported)
    _make_mod(cfg.mods_dir, "ModA", "Author.ModA", supported=supported)


class TestCheckSaveHealth:
    def test_healthy_save_has_no_issues(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _setup_mods(cfg, supported=["1.5"])
        save = _write_save(
            tmp_path / "Colony.rws",
            ["ludeon.rimworld", "brrainz.harmony", "author.moda"],
        )

        result = check_save_health(cfg, save)

        assert result["save"] == "Colony.rws"
        assert result["game_version"] == "1.5.4297 rev1117"
        assert result["total_mods"] == 3
        assert result["ok"] is True
        assert result["issues"] == []

    def test_case_insensitive_matching_uses_installed_metadata(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _make_mod(cfg.mods_dir, "ModA", "Author.ModA", supported=["1.5"])
        save = _write_save(tmp_path / "Case.rws", ["author.moda"])

        result = check_save_health(cfg, save)

        # save spells it lowercase, About.xml has the author's casing.
        assert result["ok"] is True
        assert result["issues"] == []

    def test_missing_mod_is_an_error(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _setup_mods(cfg, supported=["1.5"])
        save = _write_save(
            tmp_path / "Missing.rws",
            ["ludeon.rimworld", "brrainz.harmony", "author.moda", "ghost.notinstalled"],
        )

        result = check_save_health(cfg, save)

        assert result["ok"] is False
        missing = [i for i in result["issues"] if i["code"] == "missing_mod"]
        assert len(missing) == 1
        issue = missing[0]
        assert issue["severity"] == "error"
        assert issue["mods"] == ["ghost.notinstalled"]
        assert "ghost.notinstalled" in issue["message"]
        assert "download-missing" in issue["suggestion"]

    def test_version_mismatch_is_a_warning(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _make_mod(cfg.mods_dir, "OldMod", "author.old", supported=["1.4"])
        save = _write_save(tmp_path / "Old.rws", ["author.old"])

        result = check_save_health(cfg, save)

        assert result["ok"] is True  # warn does not flip ok
        mismatches = [i for i in result["issues"] if i["code"] == "version_mismatch"]
        assert len(mismatches) == 1
        issue = mismatches[0]
        assert issue["severity"] == "warn"
        assert issue["mods"] == ["author.old"]
        assert "1.4" in issue["message"]
        assert "1.5" in issue["message"]

    def test_empty_supported_versions_is_not_reported(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _make_mod(cfg.mods_dir, "NoDecl", "author.nodecl", supported=[])
        save = _write_save(tmp_path / "NoDecl.rws", ["author.nodecl"])

        result = check_save_health(cfg, save)

        assert result["ok"] is True
        assert result["issues"] == []

    def test_version_falls_back_to_detected_install_version(self, tmp_path: Path):
        cfg = _config(tmp_path)
        (cfg.rimworld_dir / "Version.txt").write_text("1.5.4297 rev1117", encoding="utf-8")
        _make_mod(cfg.mods_dir, "OldMod", "author.old", supported=["1.4"])
        save = _write_save(tmp_path / "NoVersion.rws", ["author.old"], game_version=None)

        result = check_save_health(cfg, save)

        assert result["game_version"] == ""
        mismatches = [i for i in result["issues"] if i["code"] == "version_mismatch"]
        assert len(mismatches) == 1
        assert "1.5" in mismatches[0]["message"]

    def test_version_unknown_on_both_sides_is_skipped(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _make_mod(cfg.mods_dir, "OldMod", "author.old", supported=["1.4"])
        save = _write_save(tmp_path / "NoVersion.rws", ["author.old"], game_version=None)

        result = check_save_health(cfg, save)

        assert result["issues"] == []

    def test_harmony_after_community_mod_is_a_load_order_warning(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _setup_mods(cfg, supported=["1.5"])
        save = _write_save(
            tmp_path / "Order.rws",
            ["ludeon.rimworld", "author.moda", "brrainz.harmony"],
        )

        result = check_save_health(cfg, save)

        assert result["ok"] is True
        order = [i for i in result["issues"] if i["code"] == "load_order"]
        assert len(order) == 1
        assert order[0]["severity"] == "warn"
        assert order[0]["mods"] == ["brrainz.harmony"]
        assert "author.moda" in order[0]["message"]
        assert order[0]["suggestion"]

    def test_core_not_first_is_a_load_order_warning(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _setup_mods(cfg, supported=["1.5"])
        save = _write_save(
            tmp_path / "Core.rws",
            ["brrainz.harmony", "author.moda", "ludeon.rimworld"],
        )

        result = check_save_health(cfg, save)

        order = [i for i in result["issues"] if i["code"] == "load_order"]
        assert len(order) == 1
        assert order[0]["mods"] == ["ludeon.rimworld"]
        assert "author.moda" in order[0]["message"]

    def test_harmony_before_core_is_accepted(self, tmp_path: Path):
        cfg = _config(tmp_path)
        _setup_mods(cfg, supported=["1.5"])
        save = _write_save(
            tmp_path / "HarmonyFirst.rws",
            ["brrainz.harmony", "ludeon.rimworld", "author.moda"],
        )

        result = check_save_health(cfg, save)

        assert result["issues"] == []

    def test_empty_save_has_no_issues(self, tmp_path: Path):
        cfg = _config(tmp_path)
        save = _write_save(tmp_path / "Empty.rws", [], game_version=None)

        result = check_save_health(cfg, save)

        assert result["total_mods"] == 0
        assert result["ok"] is True
        assert result["issues"] == []


class TestSaveHealthRoute:
    def test_returns_report_for_existing_save(self, client: TestClient, tmp_path: Path):
        from rwmod.config import Config as LoadedConfig

        cfg = LoadedConfig.load()
        _make_mod(cfg.mods_dir, "ModA", "Author.ModA", supported=["1.5"])
        _write_save(
            cfg.rimworld_dir / "Saves" / "Colony.rws",
            ["author.moda", "ghost.missing"],
        )

        resp = client.get("/api/saves/Colony/health")

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body) == {"save", "game_version", "total_mods", "ok", "issues"}
        assert body["save"] == "Colony.rws"
        assert body["game_version"] == "1.5.4297 rev1117"
        assert body["total_mods"] == 2
        assert body["ok"] is False
        issue = body["issues"][0]
        assert issue["code"] == "missing_mod"
        assert issue["mods"] == ["ghost.missing"]
        assert set(issue) == {"code", "severity", "message", "mods", "suggestion"}

    def test_healthy_save_answers_200_ok(self, client: TestClient, tmp_path: Path):
        from rwmod.config import Config as LoadedConfig

        cfg = LoadedConfig.load()
        _make_mod(cfg.mods_dir, "ModA", "Author.ModA", supported=["1.5"])
        _write_save(cfg.rimworld_dir / "Saves" / "Good.rws", ["author.moda"])

        resp = client.get("/api/saves/Good/health")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["issues"] == []

    def test_accepts_full_file_name(self, client: TestClient):
        from rwmod.config import Config as LoadedConfig

        cfg = LoadedConfig.load()
        _write_save(cfg.rimworld_dir / "Saves" / "Named.rws", [])

        resp = client.get("/api/saves/Named.rws/health")

        assert resp.status_code == 200
        assert resp.json()["save"] == "Named.rws"

    def test_missing_save_is_404(self, client: TestClient):
        resp = client.get("/api/saves/does-not-exist/health")

        assert resp.status_code == 404
        body = resp.json()
        assert body["error"] == "ModNotFoundError"
        assert isinstance(body["detail"], str) and body["detail"]

    def test_path_traversal_names_are_404(self, client: TestClient):
        for bad in ("..", "..%2F..%2Fsecret", "..%5Csecret", "%2Fetc%2Fpasswd"):
            resp = client.get(f"/api/saves/{bad}/health")
            assert resp.status_code == 404, f"{bad}: {resp.status_code} {resp.text}"
            body = resp.json()
            assert isinstance(body.get("error"), str) and isinstance(body.get("detail"), str)
