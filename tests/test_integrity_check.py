"""Tests for the functional-integrity checker (``tools/integrity``).

These run the *static* half of the checker inside the normal pytest gate, so
API/route/panel drift is caught even when nobody runs
``python -m tools.integrity`` by hand. The behavioural chains are not run
here — they need the throwaway-HOME sandbox and are already covered by the
dedicated checks they exercise.
"""

# ruff: noqa: E402 — tools/ is only importable after ROOT is put on sys.path.

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # pytest's rootdir insertion does not cover tools/
    sys.path.insert(0, str(ROOT))

from tools.integrity import (
    manifest,  # noqa: E402
    sandbox,  # noqa: E402
)
from tools.integrity.baseline import build_snapshot, compare  # noqa: E402
from tools.integrity.chains import CHAINS  # noqa: E402
from tools.integrity.checks import (  # noqa: E402
    _migration_versions,
    _normalize_route_path,
    _strip_comment_lines,
    check_cli,
    check_feature_routes,
    check_frontend_calls,
    check_generated_types,
    check_imports,
    check_panels,
    check_router_mounting,
)


@pytest.fixture
def spec() -> dict:
    # Function-scoped on purpose: a module-scoped fixture is created *before*
    # the autouse HOME isolation runs, so importing rwmod.server there would
    # attach the real ~/.rwmod.log handler during collection of the first test.
    from rwmod.server import app

    return app.openapi()


def test_every_declared_feature_route_exists(spec: dict) -> None:
    result = check_feature_routes(spec)
    assert result.ok, result.failures


def test_every_router_is_mounted(spec: dict) -> None:
    result = check_router_mounting(spec)
    assert result.ok, result.failures


def test_generated_types_match_backend(spec: dict) -> None:
    result = check_generated_types(spec)
    assert result.ok, result.failures


def test_frontend_only_calls_existing_endpoints(spec: dict) -> None:
    result = check_frontend_calls(spec)
    assert result.ok, result.failures


def test_panel_registry_matches_component_files() -> None:
    result = check_panels()
    assert result.ok, result.failures


def test_every_module_imports() -> None:
    result = check_imports()
    assert result.ok, result.failures


def test_cli_commands_declared_by_features_exist() -> None:
    result = check_cli()
    assert result.ok, result.failures


def test_migration_versions_are_contiguous() -> None:
    from rwmod.database import SCHEMA_VERSION

    source = (ROOT / "src" / "rwmod" / "database.py").read_text(encoding="utf-8")
    versions = _migration_versions(source)
    assert versions == list(range(1, SCHEMA_VERSION + 1))


def test_every_feature_chain_is_implemented() -> None:
    configured = set(manifest.chain_names())
    missing = sorted(configured - set(CHAINS))
    assert not missing, f"功能声明了不存在的 chain: {missing}"


def test_manifest_chain_names_are_unique() -> None:
    names = manifest.chain_names()
    assert len(names) == len(set(names))


def test_route_path_normalisation_matches_templates() -> None:
    assert _normalize_route_path("/api/queue/${id}") == "/api/queue/{}"
    assert _normalize_route_path("/api/tags/{mod_folder}/") == "/api/tags/{}"
    assert _normalize_route_path("/api/mods?x=1") == "/api/mods"


def test_comment_lines_are_not_treated_as_api_calls() -> None:
    text = '// see /api/does-not-exist\nconst p = "/api/real";\n'
    kept = _strip_comment_lines(text)
    assert "/api/does-not-exist" not in kept
    assert "/api/real" in kept


def test_baseline_detects_removed_routes_and_features(spec: dict) -> None:
    old = build_snapshot(spec, ["a", "b"])
    new_old = dict(old)
    new_old["routes"] = old["routes"][:-1]
    new_old["features"] = dict(old["features"])
    first = next(iter(new_old["features"]))
    new_old["features"][first] = {"api": [], "cli": []}

    failures, notes = compare(old, new_old)
    assert any("路由消失" in item for item in failures)
    assert any("失去路由" in item for item in failures)
    assert not notes


def test_baseline_detects_removed_schema_field(spec: dict) -> None:
    old = build_snapshot(spec, ["a"])
    new = build_snapshot(spec, ["a"])
    model = next(name for name, fields in new["schemas"].items() if fields)
    new["schemas"][model] = new["schemas"][model][1:]

    failures, _ = compare(old, new)
    assert any("失去字段" in item and model in item for item in failures)


def test_baseline_treats_additions_as_notes(spec: dict) -> None:
    old = build_snapshot(spec, ["a"])
    new = build_snapshot(spec, ["a", "b"])
    new["routes"] = [*old["routes"], "GET /api/new-thing"]
    failures, notes = compare(old, new)
    assert not failures
    assert any("新增路由" in item for item in notes)
    assert any("新增检查项" in item for item in notes)


def test_missing_baseline_is_not_an_error(tmp_path: Path) -> None:
    from tools.integrity.baseline import load_baseline

    assert load_baseline(tmp_path / "absent.json") is None


def test_corrupt_baseline_fails_closed(tmp_path: Path) -> None:
    from tools.integrity.baseline import BaselineError, load_baseline

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baseline(broken)


def test_incompatible_baseline_schema_fails_closed(tmp_path: Path) -> None:
    from tools.integrity.baseline import BaselineError, load_baseline

    stale = tmp_path / "stale.json"
    stale.write_text('{"schema": 999}', encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baseline(stale)


def test_checker_refuses_to_run_outside_its_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(sandbox._ROOT_ENV, raising=False)
    with pytest.raises(sandbox.SandboxError):
        sandbox.verify_paths()
