"""Profile diff (M7-4) — pure diff logic, profile reading and the /api/profiles/diff route.

Isolation follows tests/conftest.py: every home-bound path (profiles, DB, config)
is redirected under tmp_path, and the ``client`` fixture pins the active
ModsConfig.xml to ``cfg.rimworld_dir``. The real ~/.rwmod* / LocalLow files are
never read or written.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rwmod.config import Config
from rwmod.errors import ValidationError
from rwmod.profile import (
    InvalidProfileNameError,
    ProfileNotFoundError,
    diff_active_mod_lists,
    parse_active_mods_text,
    read_profile_text,
)


def _xml(ids: list[str]) -> str:
    items = "".join(f"<li>{pid}</li>" for pid in ids)
    return (
        f"<ModsConfigData><version>1.6</version><activeMods>{items}</activeMods></ModsConfigData>"
    )


def _make_mod(mods_dir: Path, folder: str, package_id: str, name: str) -> Path:
    about = mods_dir / folder / "About"
    about.mkdir(parents=True, exist_ok=True)
    (about / "About.xml").write_text(
        f"<ModMetaData><name>{name}</name><packageId>{package_id}</packageId></ModMetaData>",
        encoding="utf-8",
    )
    return mods_dir / folder


def _save_profile(name: str, ids: list[str]) -> None:
    from rwmod.profile import save_profile

    result = save_profile(name, _xml(ids))
    assert result["ok"] is True, result


def _write_current(cfg: Config, ids: list[str]) -> Path:
    target = cfg.rimworld_dir / "ModsConfig.xml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_xml(ids), encoding="utf-8")
    return target


# ── pure diff ──────────────────────────────────────────────────────


class TestDiffActiveModLists:
    def test_identical_lists(self):
        diff = diff_active_mod_lists(["a.mod", "b.mod"], ["a.mod", "b.mod"])
        assert diff == {
            "only_left": [],
            "only_right": [],
            "common_count": 2,
            "order_changed": False,
        }

    def test_only_left_and_only_right_keep_source_order(self):
        left = ["a.mod", "b.mod", "c.mod", "d.mod"]
        right = ["b.mod", "d.mod", "e.mod", "f.mod"]
        diff = diff_active_mod_lists(left, right)
        assert diff["only_left"] == ["a.mod", "c.mod"]
        assert diff["only_right"] == ["e.mod", "f.mod"]
        assert diff["common_count"] == 2
        assert diff["order_changed"] is False

    def test_order_changed_when_common_ids_swap(self):
        diff = diff_active_mod_lists(["a.mod", "b.mod", "c.mod"], ["c.mod", "b.mod", "a.mod"])
        assert diff["only_left"] == []
        assert diff["only_right"] == []
        assert diff["common_count"] == 3
        assert diff["order_changed"] is True

    def test_order_only_compares_common_ids(self):
        # Left's extra id sits between the common ones; relative order is still the same.
        diff = diff_active_mod_lists(["a.mod", "x.mod", "b.mod"], ["b.mod", "a.mod"])
        assert diff["common_count"] == 2
        assert diff["order_changed"] is True
        diff = diff_active_mod_lists(["a.mod", "x.mod", "b.mod"], ["a.mod", "b.mod", "y.mod"])
        assert diff["only_left"] == ["x.mod"]
        assert diff["only_right"] == ["y.mod"]
        assert diff["order_changed"] is False

    def test_empty_lists(self):
        assert diff_active_mod_lists([], []) == {
            "only_left": [],
            "only_right": [],
            "common_count": 0,
            "order_changed": False,
        }
        assert diff_active_mod_lists(["a.mod"], []) == {
            "only_left": ["a.mod"],
            "only_right": [],
            "common_count": 0,
            "order_changed": False,
        }
        assert diff_active_mod_lists([], ["b.mod"]) == {
            "only_left": [],
            "only_right": ["b.mod"],
            "common_count": 0,
            "order_changed": False,
        }

    def test_case_and_whitespace_insensitive_matching(self):
        diff = diff_active_mod_lists([" Author.Mod ", "Second.Mod"], ["author.mod", "second.mod"])
        assert diff["only_left"] == []
        assert diff["only_right"] == []
        assert diff["common_count"] == 2
        assert diff["order_changed"] is False

    def test_case_preserved_in_output(self):
        diff = diff_active_mod_lists(["OnlyLeft.Mod"], ["onlyright.mod"])
        assert diff["only_left"] == ["OnlyLeft.Mod"]
        assert diff["only_right"] == ["onlyright.mod"]

    def test_duplicates_counted_once(self):
        diff = diff_active_mod_lists(["a.mod", "a.mod", "b.mod"], ["b.mod", "a.mod"])
        assert diff["only_left"] == []
        assert diff["only_right"] == []
        assert diff["common_count"] == 2
        assert diff["order_changed"] is True

    def test_blank_entries_ignored(self):
        diff = diff_active_mod_lists(["", "  ", "a.mod"], ["A.MOD"])
        assert diff == {
            "only_left": [],
            "only_right": [],
            "common_count": 1,
            "order_changed": False,
        }


# ── profile reading / XML parsing ──────────────────────────────────


class TestReadProfileText:
    def test_reads_saved_profile(self):
        _save_profile("My Profile", ["a.mod", "b.mod"])
        text = read_profile_text(None, "My Profile")
        assert parse_active_mods_text(text) == ["a.mod", "b.mod"]

    def test_missing_profile_raises(self):
        with pytest.raises(ProfileNotFoundError):
            read_profile_text(None, "nope")

    @pytest.mark.parametrize(
        "bad_name",
        ["../evil", "a/b", "a\\b", "..", "", "   ", "x..y", "a\x00b"],
    )
    def test_unsafe_names_rejected(self, bad_name: str):
        with pytest.raises(InvalidProfileNameError):
            read_profile_text(None, bad_name)

    def test_directory_named_like_profile_is_not_a_profile(self):
        from rwmod.profile import profiles_dir_for

        directory = profiles_dir_for(None)
        (directory / "trap.xml").mkdir()
        with pytest.raises(ProfileNotFoundError):
            read_profile_text(None, "trap")


class TestParseActiveModsText:
    def test_extracts_ids_in_order(self):
        assert parse_active_mods_text(_xml(["a.mod", "b.mod"])) == ["a.mod", "b.mod"]

    def test_skips_blank_li_entries(self):
        text = "<ModsConfigData><activeMods><li>a.mod</li><li> </li><li>b.mod</li></activeMods></ModsConfigData>"
        assert parse_active_mods_text(text) == ["a.mod", "b.mod"]

    def test_empty_active_mods(self):
        assert parse_active_mods_text("<ModsConfigData><activeMods/></ModsConfigData>") == []

    def test_malformed_xml_raises_validation_error(self):
        with pytest.raises(ValidationError):
            parse_active_mods_text("<ModsConfigData><activeMods>")

    def test_missing_active_mods_raises_validation_error(self):
        with pytest.raises(ValidationError):
            parse_active_mods_text("<ModsConfigData><version>1.6</version></ModsConfigData>")

    def test_doctype_is_rejected_by_defused_parser(self):
        bomb = (
            "<!DOCTYPE lolz [<!ENTITY lol 'lol'>]>"
            "<ModsConfigData><activeMods><li>&lol;</li></activeMods></ModsConfigData>"
        )
        with pytest.raises(ValidationError):
            parse_active_mods_text(bomb)


# ── HTTP route ─────────────────────────────────────────────────────


@pytest.fixture
def cfg(client: TestClient) -> Config:  # noqa: ARG001 — client provides isolation
    return Config.load()


class TestProfileDiffRoute:
    def test_current_vs_profile(self, client: TestClient, cfg: Config):
        _make_mod(cfg.mods_dir, "Harmony", "brrainz.harmony", "Harmony")
        _make_mod(cfg.mods_dir, "Extra", "author.extra", "Extra Mods")
        _write_current(cfg, ["brrainz.harmony", "author.extra", "ludeon.rimworld"])
        _save_profile("cozy", ["brrainz.harmony", "author.missing", "ludeon.rimworld"])

        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "cozy"})

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body == {
            "left": "@current",
            "right": "cozy",
            "left_count": 3,
            "right_count": 3,
            "only_left": [{"package_id": "author.extra", "name": "Extra Mods"}],
            "only_right": [{"package_id": "author.missing", "name": ""}],
            "common_count": 2,
            "order_changed": False,
        }

    def test_profile_vs_profile_order_changed(self, client: TestClient, cfg: Config):
        _save_profile("first", ["a.mod", "b.mod", "c.mod"])
        _save_profile("second", ["c.mod", "b.mod", "a.mod"])

        resp = client.post("/api/profiles/diff", json={"left": "first", "right": "second"})

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["left"] == "first"
        assert body["right"] == "second"
        assert body["left_count"] == 3
        assert body["right_count"] == 3
        assert body["only_left"] == []
        assert body["only_right"] == []
        assert body["common_count"] == 3
        assert body["order_changed"] is True

    def test_identical_configs_report_no_differences(self, client: TestClient, cfg: Config):
        _write_current(cfg, ["a.mod", "b.mod"])
        _save_profile("same", ["A.MOD", "b.mod"])

        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "same"})

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["only_left"] == []
        assert body["only_right"] == []
        assert body["common_count"] == 2
        assert body["order_changed"] is False

    def test_current_vs_current(self, client: TestClient, cfg: Config):
        _write_current(cfg, ["a.mod"])
        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "@current"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["only_left"] == []
        assert resp.json()["only_right"] == []

    def test_missing_profile_is_404(self, client: TestClient, cfg: Config):
        _write_current(cfg, ["a.mod"])
        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "nope"})
        assert resp.status_code == 404
        body = resp.json()
        assert body["error"] == "ModNotFoundError"
        assert "nope" in body["detail"]

    def test_missing_current_modsconfig_is_404(self, client: TestClient, cfg: Config):
        _save_profile("cozy", ["a.mod"])
        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "cozy"})
        assert resp.status_code == 404
        assert resp.json()["error"] == "ModNotFoundError"

    @pytest.mark.parametrize("bad", ["../evil", "a/b", "a\\b"])
    def test_unsafe_profile_name_is_400(self, client: TestClient, cfg: Config, bad: str):
        _write_current(cfg, ["a.mod"])
        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": bad})
        assert resp.status_code == 400
        body = resp.json()
        assert body["error"] == "ValidationError"

    @pytest.mark.parametrize(
        "payload", [{"left": "", "right": "x"}, {"left": "@current", "right": ""}, {}]
    )
    def test_empty_side_is_400(self, client: TestClient, payload: dict):
        resp = client.post("/api/profiles/diff", json=payload)
        assert resp.status_code == 400
        assert resp.json()["error"] == "ValidationError"

    def test_malformed_profile_xml_is_400(self, client: TestClient, cfg: Config):
        _write_current(cfg, ["a.mod"])
        from rwmod.profile import profiles_dir_for

        directory = profiles_dir_for(cfg.active_instance)
        (directory / "broken.xml").write_text("<ModsConfigData><activeMods>", encoding="utf-8")

        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "broken"})
        assert resp.status_code == 400
        assert resp.json()["error"] == "ValidationError"

    def test_diff_does_not_write_or_create_undo_snapshots(self, client: TestClient, cfg: Config):
        from rwmod.undo import list_undo_snapshots

        target = _write_current(cfg, ["a.mod", "b.mod"])
        _save_profile("cozy", ["b.mod"])
        before = target.read_text(encoding="utf-8")

        resp = client.post("/api/profiles/diff", json={"left": "@current", "right": "cozy"})
        assert resp.status_code == 200, resp.text
        assert target.read_text(encoding="utf-8") == before
        assert list_undo_snapshots(cfg.active_instance) == []
