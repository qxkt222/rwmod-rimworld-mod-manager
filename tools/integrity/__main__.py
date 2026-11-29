"""Entry point: ``python -m tools.integrity``."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
import tomllib
from pathlib import Path

from . import manifest, sandbox
from .baseline import (
    BASELINE_PATH,
    BaselineError,
    build_snapshot,
    compare,
    load_baseline,
    save_baseline,
)
from .chains import run_chains
from .checks import CheckResult, run_static_checks


def _app_version() -> str:
    """Read the version from pyproject.toml — the project's single source.

    Deliberately not ``rwmod.__version__``: importing the package before the
    sandbox is established could touch home-bound paths.
    """
    data = tomllib.loads((sandbox.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _parser(version: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.integrity",
        description="rwmod 功能完整性巡检（在临时 HOME 沙箱中运行）",
    )
    parser.add_argument(
        "--no-chains",
        action="store_true",
        help="只跑静态契约检查，跳过行为链路（更快）",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="把本次结果写成新的基线快照",
    )
    parser.add_argument(
        "--json",
        metavar="PATH",
        help="把完整报告写成 JSON 文件",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="打印每条失败/警告明细（失败时默认打印）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"rwmod integrity {version}",
    )
    return parser


def _print_result(result: CheckResult, verbose: bool) -> None:
    icon = "✅" if result.ok else "❌"
    print(f"  {icon} {result.name:<26} {result.detail}")
    if verbose or not result.ok:
        for failure in result.failures:
            print(f"       ✗ {failure}")
    for warning in result.warnings:
        print(f"       ! {warning}")


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _write_report(path: str, version: str, results: list[CheckResult], ok: bool, note: str) -> None:
    report = {
        "version": version,
        "ok": ok,
        "note": note,
        "results": [dataclasses.asdict(result) for result in results],
    }
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n📄 报告已写入 {target}")


def main(argv: list[str] | None = None) -> int:
    version = _app_version()
    args = _parser(version).parse_args(argv)

    if not sandbox.is_child():
        forwarded = list(argv) if argv is not None else sys.argv[1:]
        return sandbox.reexec_in_sandbox(forwarded)

    try:
        sandbox.verify_paths()
    except sandbox.SandboxError as exc:
        print(f"❌ 沙箱校验失败，拒绝运行: {exc}", file=sys.stderr)
        return 2

    from rwmod.server import app

    # A couple of chains deliberately hit warning paths (non-numeric id, missing
    # content); those are asserted on and must not pollute the report.
    logging.getLogger().setLevel(logging.ERROR)

    spec = app.openapi()
    chain_names = _unique(manifest.chain_names())

    print(f"\n🔎 rwmod 功能完整性巡检 v{version}")
    print(f"   沙箱: {sandbox.sandbox_root()}")
    print(
        f"   后端: {len(spec.get('paths', {}))} 条路径 / "
        f"{len(spec.get('components', {}).get('schemas', {}))} 个模型"
    )

    real_paths_before = sandbox.snapshot_real_install()

    print("\n──── 静态契约 " + "─" * 48)
    results = run_static_checks(spec)
    for result in results:
        _print_result(result, args.verbose)

    if args.no_chains:
        print("\n（--no-chains：已跳过行为链路）")
    else:
        print("\n──── 行为链路 " + "─" * 48)
        work_root = sandbox.work_dir("chains")
        chain_results = run_chains(chain_names, work_root)
        results.extend(chain_results)
        for result in chain_results:
            _print_result(result, args.verbose)

    guard = CheckResult("sandbox.real_paths", True, "真实安装目录与 LocalLow 配置未被改动")
    try:
        sandbox.assert_real_install_unchanged(real_paths_before)
    except sandbox.SandboxError as exc:
        guard.ok = False
        guard.detail = "真实路径被改动"
        guard.fail(str(exc))
    results.append(guard)
    _print_result(guard, args.verbose)

    check_names = [result.name for result in results]
    if args.no_chains:
        check_names.extend(f"chain.{name}" for name in chain_names)

    snapshot = build_snapshot(spec, check_names)
    baseline_failures: list[str] = []
    notes: list[str] = []

    if args.update_baseline:
        save_baseline(snapshot)
        print(f"\n──── 基线 ────\n  ✅ 已写入新基线 {BASELINE_PATH}")
    else:
        print("\n──── 基线 " + "─" * 52)
        try:
            old = load_baseline()
        except BaselineError as exc:
            old = None
            baseline_failures.append(str(exc))
            print(f"  ❌ {exc}")
        if old is None and not baseline_failures:
            print("  ℹ 尚无基线，本次不做差异比较（可用 --update-baseline 建立）")
        elif old is not None:
            baseline_failures, notes = compare(old, snapshot)
            if baseline_failures:
                for failure in baseline_failures:
                    print(f"  ❌ {failure}")
            else:
                print("  ✅ 与基线一致，没有功能/路由/检查项/字段消失")
            for note in notes:
                print(f"  ℹ {note}")

    failures = [result for result in results if not result.ok]
    total = len(results)
    print("\n" + "═" * 62)
    if failures or baseline_failures:
        print(f"❌ 巡检失败：{len(failures)} 项检查失败，{len(baseline_failures)} 条基线回归")
        for result in failures:
            print(f"   - {result.name}")
        for failure in baseline_failures:
            print(f"   - 基线: {failure}")
    else:
        print(f"✅ 全部通过：{total} 项检查 / 0 失败")
    print("═" * 62)

    ok = not failures and not baseline_failures
    if args.json:
        note = "ok" if ok else "failed"
        _write_report(args.json, version, results, ok, note)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
