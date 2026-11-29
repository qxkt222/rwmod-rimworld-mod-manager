"""Throwaway-HOME process sandbox for the integrity check.

The check imports ``rwmod.server`` (which calls ``init_logging`` at import
time) and exercises the real write paths. Running that against the
developer's profile would append to the real ``~/.rwmod.log``, migrate the
real database and — in the worst case — rewrite the live ``ModsConfig.xml``.
The 0.7.0 wave already had one incident of exactly that kind.

So the parent process creates a fresh temporary directory, re-executes this
package with ``HOME``/``USERPROFILE`` pointed at it, and removes the
directory afterwards. The child then re-verifies that every home-bound
constant really resolved inside the sandbox; a mismatch aborts *before* any
check runs (fail closed).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"

#: Marker + root handed to the child process.
_CHILD_ENV = "RWMOD_INTEGRITY_CHILD"
_ROOT_ENV = "RWMOD_INTEGRITY_ROOT"
#: The developer's real home, captured by the parent before it is overridden.
_REAL_HOME_ENV = "RWMOD_INTEGRITY_REAL_HOME"

#: The same guard ``rwmod.profile`` honours for ModsConfig writes.
SANDBOX_ENV = "RWMOD_TEST_SANDBOX_HOME"


class SandboxError(RuntimeError):
    """The process is not safely contained; refuse to run any check."""


def is_child() -> bool:
    return os.environ.get(_CHILD_ENV) == "1"


def sandbox_root() -> Path:
    raw = os.environ.get(_ROOT_ENV)
    if not raw:
        raise SandboxError(f"{_ROOT_ENV} 未设置：检查器必须在沙箱子进程中运行")
    return Path(raw).resolve()


def work_dir(name: str) -> Path:
    """A clean, sandbox-local scratch directory for one check."""
    path = sandbox_root() / "work" / name
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


def reexec_in_sandbox(argv: list[str]) -> int:
    """Create a temp HOME, re-run this package inside it, then clean up."""
    real_home = Path.home()
    root = Path(tempfile.mkdtemp(prefix="rwmod-integrity-")).resolve()
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(root),
            "USERPROFILE": str(root),
            SANDBOX_ENV: str(root),
            _ROOT_ENV: str(root),
            _REAL_HOME_ENV: str(real_home),
            _CHILD_ENV: "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
    )
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(SRC_DIR), env.get("PYTHONPATH", "")) if part
    )
    try:
        return subprocess.call(
            [sys.executable, "-m", "tools.integrity", *argv],
            cwd=str(REPO_ROOT),
            env=env,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def verify_paths() -> None:
    """Abort unless every home-bound path resolves inside the sandbox.

    ``Config.CONFIG_PATH`` and friends are computed from ``Path.home()`` at
    *import* time, so a wrong ``HOME``/``USERPROFILE`` combination would put
    them outside the sandbox even though ``sandbox_root()`` looks fine.
    """
    root = sandbox_root()
    home = Path.home().resolve()
    if not home.is_relative_to(root):
        raise SandboxError(f"Path.home() 不在沙箱内: {home} (root={root})")

    import rwmod.config as cfg_mod
    import rwmod.database as db_mod
    import rwmod.logger as log_mod
    import rwmod.profile as profile_mod
    import rwmod.transfer as transfer_mod
    import rwmod.undo as undo_mod

    live = {
        "Path.home()": home,
        "Config.CONFIG_PATH": Path(cfg_mod.Config.CONFIG_PATH),
        "database.DB_PATH": Path(db_mod.DB_PATH),
        "logger.LOG_PATH": Path(log_mod.LOG_PATH),
        "profile.PROFILES_DIR": Path(profile_mod.PROFILES_DIR),
        "transfer.PROFILES_DIR": Path(transfer_mod.PROFILES_DIR),  # type: ignore[attr-defined]
        "undo.UNDO_DIR": Path(undo_mod.UNDO_DIR),
    }
    outside = {name: path for name, path in live.items() if not path.resolve().is_relative_to(root)}
    if outside:
        detail = ", ".join(f"{name}={path}" for name, path in outside.items())
        raise SandboxError(f"以下路径逃出沙箱 {root}: {detail}")


def real_home() -> Path | None:
    """The developer's real home, as reported by the parent process."""
    raw = os.environ.get(_REAL_HOME_ENV)
    return Path(raw) if raw else None


def _real_targets() -> list[Path]:
    """Paths a check must never write: the game install and LocalLow config.

    ``verify_paths`` proves every *home-bound constant* points into the
    sandbox, but ``Config``'s defaults (``D:/RimWorld``) are literals, not
    derived from home — a chain that forgot to pass explicit directories
    would reach the real install. Snapshotting these before/after the run
    turns that class of bug into a visible failure instead of silent damage.
    """
    targets = [Path("D:/RimWorld")]
    home = real_home()
    if home is not None:
        targets.append(
            home
            / "AppData"
            / "LocalLow"
            / "Ludeon Studios"
            / "RimWorld by Ludeon Studios"
            / "Config"
        )
    return targets


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def snapshot_real_install() -> dict[str, tuple[int, int] | None]:
    return {str(path): _signature(path) for path in _real_targets()}


def assert_real_install_unchanged(before: dict[str, tuple[int, int] | None]) -> None:
    after = snapshot_real_install()
    changed = sorted(path for path, sig in before.items() if after.get(path) != sig)
    if changed:
        raise SandboxError("巡检期间真实安装路径被改动: " + ", ".join(changed))
