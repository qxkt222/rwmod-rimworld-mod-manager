"""Parallel download engine — Python side of the C# ``rwmod-parallel.exe`` protocol.

The C# process reads one task JSON line on stdin, emits UTF-8 JSON event lines
on stdout (``mod_start`` / ``progress`` / ``conflict`` / ``manifest`` /
``mod_done`` / ``mod_error`` / ``fatal``) and logs freely on stderr. This
module:

* launches the process (proxy variables stripped, no console window),
* maps progress events onto the caller's ``progress_cb``,
* retries failed mods up to :data:`PARALLEL_MAX_ATTEMPTS` times,
* on success either stages the new version for conflict approval (recording a
  ``pending_conflicts`` row) or installs it through the historical
  ``rwmod.downloader._install_content`` pipeline and records the manifest,
* merges a staged version into ``mods_dir`` once the user picks per-file
  actions (:func:`resolve_conflict`).

The module never touches a real Steam/RimWorld directory by itself: paths come
from ``Config`` and ``Path.home()`` resolved at call time.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from rwmod import database, downloader
from rwmod.config import Config, current_instance_id
from rwmod.download.locks import _dest_lock_for
from rwmod.steamcmd import ErrorKind
from rwmod.utils import bundle_root

__all__ = [
    "PARALLEL_MAX_ATTEMPTS",
    "ConflictInstanceNotFoundError",
    "ParallelOutcome",
    "discard_pending_conflicts",
    "resolve_exe_path",
    "staging_root",
    "cache_root",
    "run_parallel",
    "resolve_conflict",
]

_log = logging.getLogger(__name__)

#: Attempts per mod (including the first) before the caller falls back to SteamCMD.
PARALLEL_MAX_ATTEMPTS = 3
#: RimWorld's Steam AppID (workshop depot is 294100 too).
_APP_ID = 294100

_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

#: Process wait cap (seconds); the effective cap grows with batch size, capped
#: at this value: ``min(_PROCESS_TIMEOUT_SECS, max(600, 300 * len(mod_ids)))``.
#: A whole collection now runs in one process (hundreds of mods), so the old
#: 40-minute ceiling would cut large collections off mid-download.
_PROCESS_TIMEOUT_SECS = 4 * 60 * 60
_MIN_PROCESS_TIMEOUT_SECS = 600.0
_SECS_PER_MOD = 300.0
#: How often the wait loop checks ``cancel_event``.
_CANCEL_POLL_SECS = 0.5
#: Grace period after asking the process to cancel before terminating it.
_CANCEL_GRACE_SECS = 15.0
#: Pause between retry rounds (patch to 0 in tests).
_RETRY_DELAY_SECS = 0.5
#: Reader-thread join timeout once the process has exited.
_THREAD_JOIN_SECS = 5.0

_MANIFEST_FILENAME = ".rwmod-manifest.json"
_PREV_MANIFEST_SUFFIX = ".prev.json"
_FATAL_ABNORMAL_EXIT = "并行下载器异常退出"


def _process_timeout_secs(batch_size: int) -> float:
    """Wait cap for one process run: grows with batch size, capped globally."""
    return min(
        float(_PROCESS_TIMEOUT_SECS),
        max(_MIN_PROCESS_TIMEOUT_SECS, _SECS_PER_MOD * batch_size),
    )


class ConflictInstanceNotFoundError(ValueError):
    """A pending conflict belongs to an instance that no longer exists.

    Subclasses ``ValueError`` so the router can map it to a 404 with the
    unified error contract (``errors.py``) instead of a 500.
    """


@dataclass
class ParallelOutcome:
    """Result of one mod in a :func:`run_parallel` batch."""

    ok: bool
    error_kind: str = ""  # ErrorKind value; empty on success
    error_detail: str = ""
    conflict_id: int | None = None  # new pending_conflicts.id when approval is needed
    downloaded_bytes: int = 0
    reused_bytes: int = 0
    cancelled: bool = False


@dataclass
class _ModPrep:
    """Per-mod paths prepared once before the attempt loop."""

    workshop_id: str
    out_dir: Path
    prev_path: Path
    prev_manifest: Path | None
    local_dir: Path | None


@dataclass
class _BatchState:
    """Mutable per-mod state filled by the stdout reader / wait loop."""

    manifest_id: str = ""
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    failed: bool = False
    cancelled: bool = False
    error_kind: str = ""
    error_detail: str = ""
    downloaded_bytes: int = 0
    reused_bytes: int = 0


# ── path helpers ────────────────────────────────────────────────────


def staging_root() -> Path:
    """Root of the per-instance staging directories (resolved at call time)."""
    return Path.home() / ".rwmod" / "staging"


def cache_root() -> Path:
    """Root of the shared chunk cache (resolved at call time)."""
    return Path.home() / ".rwmod" / "chunk-cache"


def resolve_exe_path(config: Config) -> Path | None:
    """Locate ``rwmod-parallel.exe``.

    Order: explicit ``config.parallel_exe_path`` → installed next to the
    frozen executable (``{app}/parallel-downloader/``, user-replaceable) →
    bundled next to the app (``bundle_root()``) → source-checkout ``dist/``
    build. Returns ``None`` when nothing exists.
    """
    candidates: list[Path] = []
    configured = str(getattr(config, "parallel_exe_path", "") or "").strip()
    if configured:
        candidates.append(Path(configured))
    # PyInstaller onefile: bundle_root() is the temporary _MEIPASS dir, so the
    # installed copy next to rwmod.exe must be probed explicitly — otherwise a
    # user-replaceable SteamKit2.dll next to it would never be picked up.
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "parallel-downloader" / "rwmod-parallel.exe")
    root = bundle_root()
    candidates.append(root / "parallel-downloader" / "rwmod-parallel.exe")
    candidates.append(root / "parallel-downloader" / "dist" / "rwmod-parallel.exe")
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _folder_under(mods_dir: Path, folder: str) -> Path | None:
    """Return ``mods_dir/folder`` when *folder* is a safe existing directory."""
    if not folder or folder in (".", "..") or "/" in folder or "\\" in folder:
        return None
    try:
        mods_root = mods_dir.resolve()
        cand = (mods_dir / folder).resolve()
    except OSError:
        return None
    if cand == mods_root or not cand.is_relative_to(mods_root):
        return None
    return cand if cand.is_dir() else None


# ── subprocess plumbing ─────────────────────────────────────────────


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _close_stream(stream: Any) -> None:
    if stream is None:
        return
    with contextlib.suppress(OSError, ValueError):
        stream.close()


def _write_stdin_line(proc: subprocess.Popen[str], payload: dict[str, Any]) -> bool:
    """Write one JSON line to the child's stdin (kept open afterwards)."""
    stdin = proc.stdin
    if stdin is None:
        return False
    try:
        stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        stdin.flush()
        return True
    except (BrokenPipeError, OSError, ValueError) as e:
        _log.debug("写入并行下载器 stdin 失败: %s", e)
        return False


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    """Terminate, then kill the child if it does not exit promptly."""
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _log.warning("并行下载器进程未能终止")
    except OSError as e:
        _log.debug("终止并行下载器进程失败: %s", e)


def _wait_process(
    proc: subprocess.Popen[str],
    cancel_event: threading.Event | None,
    timeout_secs: float,
) -> tuple[bool, bool]:
    """Wait for *proc*; return ``(timed_out, cancel_sent)``.

    Polls ``cancel_event`` at most every ``_CANCEL_POLL_SECS`` while a cancel
    is possible; sends one ``{"cmd":"cancel","workshop_id":"all"}`` line and
    gives the process ``_CANCEL_GRACE_SECS`` to exit before terminating it.
    """
    start = time.monotonic()
    cancel_sent = False
    cancel_deadline: float | None = None
    timed_out = False
    while True:
        now = time.monotonic()
        if cancel_event is not None and cancel_event.is_set() and not cancel_sent:
            _write_stdin_line(proc, {"cmd": "cancel", "workshop_id": "all"})
            cancel_sent = True
            cancel_deadline = now + _CANCEL_GRACE_SECS
        if now - start >= timeout_secs:
            timed_out = True
            _terminate_process(proc)
            break
        if cancel_deadline is not None and now >= cancel_deadline:
            _log.warning("并行下载器取消后 %.0fs 未退出，强制终止", _CANCEL_GRACE_SECS)
            _terminate_process(proc)
            break
        if cancel_event is not None and not cancel_sent:
            step = _CANCEL_POLL_SECS
        else:
            step = timeout_secs - (now - start)
        if cancel_deadline is not None:
            step = min(step, max(0.01, cancel_deadline - now))
        if step <= 0:
            continue
        try:
            proc.wait(timeout=step)
            break
        except subprocess.TimeoutExpired:
            continue
    return timed_out, cancel_sent


def _read_stderr(proc: subprocess.Popen[str]) -> None:
    stream = proc.stderr
    if stream is None:
        return
    try:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            lowered = line.lower()
            if "error" in lowered or "fail" in lowered or "exception" in lowered:
                _log.warning("并行下载器 stderr: %s", line)
            else:
                _log.debug("并行下载器 stderr: %s", line)
    except (OSError, ValueError) as e:
        _log.debug("读取并行下载器 stderr 中断: %s", e)


def _handle_event(
    event: dict[str, Any],
    states: dict[str, _BatchState],
    batch_ids: list[str],
    progress_cb: Callable[[str, int, int, int], None] | None,
) -> None:
    """Apply one decoded stdout event to the per-mod state map."""
    kind = str(event.get("event") or "")
    if kind == "fatal":
        error = str(event.get("error") or "并行下载器会话失败")
        _log.error("并行下载器 fatal: %s", error)
        for mid in batch_ids:
            entry = states[mid]
            if entry.done or entry.failed or entry.cancelled:
                continue
            entry.failed = True
            entry.error_kind = ErrorKind.UNKNOWN
            entry.error_detail = error
        return

    wid = str(event.get("workshop_id") or "")
    st = states.get(wid)
    if st is None:
        _log.debug("忽略未知 Mod 的并行事件: %s", event)
        return

    if kind in ("mod_start", "manifest"):
        manifest_id = event.get("manifest_id")
        if isinstance(manifest_id, str) and manifest_id:
            st.manifest_id = manifest_id
    elif kind == "progress":
        if progress_cb is not None:
            downloaded = _as_int(event.get("downloaded"))
            total = _as_int(event.get("total"))
            percent = int(downloaded * 100 / total) if total > 0 else 0
            percent = max(0, min(100, percent))
            try:
                progress_cb(wid, percent, downloaded, total)
            except Exception as e:  # noqa: BLE001 — a bad callback must not kill the reader
                _log.warning("并行下载 progress_cb 异常: %s", e)
    elif kind == "conflict":
        files = event.get("files")
        if isinstance(files, list):
            st.conflicts = [f for f in files if isinstance(f, dict)]
    elif kind == "mod_done":
        if event.get("ok") is False:
            st.done = False
            st.failed = True
            st.error_kind = str(event.get("code") or ErrorKind.UNKNOWN)
            st.error_detail = str(event.get("error") or "下载失败")
        else:
            st.done = True
            st.failed = False
            st.cancelled = False
            st.error_kind = ""
            st.error_detail = ""
            st.downloaded_bytes = _as_int(event.get("downloaded_bytes"))
            st.reused_bytes = _as_int(event.get("reused_bytes"))
    elif kind == "mod_error":
        code = str(event.get("code") or ErrorKind.UNKNOWN)
        st.done = False
        st.failed = True
        if code == "cancelled":
            st.cancelled = True
            st.error_kind = ErrorKind.CANCELLED
        else:
            st.cancelled = False
            st.error_kind = code
        st.error_detail = str(event.get("error") or "下载失败")
    else:
        _log.debug("忽略未知并行事件: %s", kind)


def _read_stdout(
    proc: subprocess.Popen[str],
    states: dict[str, _BatchState],
    batch_ids: list[str],
    progress_cb: Callable[[str, int, int, int], None] | None,
) -> None:
    stream = proc.stdout
    if stream is None:
        return
    try:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                _log.debug("并行下载器输出非 JSON 行: %s", line[:200])
                continue
            if not isinstance(event, dict):
                continue
            _handle_event(event, states, batch_ids, progress_cb)
    except (OSError, ValueError) as e:
        _log.debug("读取并行下载器 stdout 中断: %s", e)


def _run_process_batch(
    config: Config,
    exe: Path,
    preps: list[_ModPrep],
    progress_cb: Callable[[str, int, int, int], None] | None,
    cancel_event: threading.Event | None,
) -> dict[str, _BatchState]:
    """Run one process for *preps* and return the terminal state of each mod."""
    batch_ids = [p.workshop_id for p in preps]
    states: dict[str, _BatchState] = {mid: _BatchState() for mid in batch_ids}

    def _fail_all(kind: str, detail: str) -> dict[str, _BatchState]:
        for mid in batch_ids:
            st = states[mid]
            st.done = False
            st.failed = True
            st.error_kind = kind
            st.error_detail = detail
        return states

    env = os.environ.copy()
    for key in _PROXY_ENV_VARS:
        env.pop(key, None)
    env["NO_PROXY"] = "*"

    task: dict[str, Any] = {
        "app_id": _APP_ID,
        "connections_per_mod": int(config.parallel_connections),
        "max_total_connections": int(config.parallel_total_connections),
        "max_concurrent_mods": int(config.parallel_jobs),
        "cache_dir": str(cache_root()),
        "mods": [
            {
                "workshop_id": p.workshop_id,
                "out_dir": str(p.out_dir),
                "prev_manifest": str(p.prev_manifest) if p.prev_manifest is not None else None,
                "local_dir": str(p.local_dir) if p.local_dir is not None else None,
            }
            for p in preps
        ],
    }

    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    try:
        proc: subprocess.Popen[str] = subprocess.Popen(
            [str(exe)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=str(exe.parent),
            env=env,
            creationflags=creationflags,
        )
    except (OSError, ValueError) as e:
        _log.error("无法启动并行下载器 %s: %s", exe, e)
        return _fail_all(ErrorKind.ENVIRONMENT, f"无法启动并行下载器: {e}")

    if not _write_stdin_line(proc, task):
        _log.error("无法向并行下载器写入任务（stdin 不可写）")
        _terminate_process(proc)
        _close_stream(proc.stdin)
        _close_stream(proc.stdout)
        _close_stream(proc.stderr)
        return _fail_all(ErrorKind.ENVIRONMENT, "无法向并行下载器写入任务")

    stdout_thread = threading.Thread(
        target=_read_stdout,
        args=(proc, states, batch_ids, progress_cb),
        name="rwmod-parallel-stdout",
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_read_stderr,
        args=(proc,),
        name="rwmod-parallel-stderr",
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    timeout_secs = _process_timeout_secs(len(batch_ids))
    timed_out, _cancel_sent = _wait_process(proc, cancel_event, timeout_secs)
    returncode = proc.poll()

    stdout_thread.join(timeout=_THREAD_JOIN_SECS)
    stderr_thread.join(timeout=_THREAD_JOIN_SECS)
    _close_stream(proc.stdin)
    _close_stream(proc.stdout)
    _close_stream(proc.stderr)

    if timed_out:
        _log.error("并行下载器超时（%.0fs），本次尝试全部失败", timeout_secs)
        return _fail_all(ErrorKind.TIMEOUT, "并行下载器超时")

    cancelling = cancel_event is not None and cancel_event.is_set()
    for mid in batch_ids:
        st = states[mid]
        if st.done or st.failed or st.cancelled:
            continue
        if cancelling:
            st.cancelled = True
            st.error_kind = ErrorKind.CANCELLED
            st.error_detail = "下载已取消"
        else:
            st.failed = True
            st.error_kind = ErrorKind.UNKNOWN
            st.error_detail = _FATAL_ABNORMAL_EXIT
    if returncode not in (0, None):
        _log.warning("并行下载器异常退出，退出码 %s", returncode)
    return states


# ── staging prep / post-processing ──────────────────────────────────


def _prepare_mod(
    config: Config,
    mod_id: str,
    scope_dir: Path,
    instance_id: str | None,
    existing_map: dict[str, Path | None] | None = None,
) -> _ModPrep:
    out_dir = scope_dir / mod_id
    out_dir.mkdir(parents=True, exist_ok=True)

    prev_row = database.get_installed_manifest(instance_id, mod_id)
    prev_path = scope_dir / f"{mod_id}{_PREV_MANIFEST_SUFFIX}"
    prev_manifest: Path | None = None
    if prev_row is not None:
        manifest_json = str(prev_row.get("manifest_json") or "").strip()
        if manifest_json:
            prev_path.write_text(manifest_json, encoding="utf-8")
            prev_manifest = prev_path
        else:
            prev_path.unlink(missing_ok=True)
    else:
        prev_path.unlink(missing_ok=True)

    mods_dir = Path(config.mods_dir)
    local_dir: Path | None = None
    folder = str(prev_row.get("folder") or "") if prev_row is not None else ""
    if folder:
        local_dir = _folder_under(mods_dir, folder)
    if local_dir is None:
        if existing_map is not None:
            found = existing_map.get(mod_id)
        else:
            found = downloader._find_existing(mods_dir, mod_id, instance_id=instance_id)
        if found is not None and found.is_dir():
            local_dir = found
    return _ModPrep(
        workshop_id=mod_id,
        out_dir=out_dir,
        prev_path=prev_path,
        prev_manifest=prev_manifest,
        local_dir=local_dir,
    )


def _install_content(
    config: Config,
    mod_id: str,
    *,
    force: bool,
    detail_out: list[str],
    source_dir: Path,
) -> bool:
    """Patchable seam onto ``rwmod.downloader._install_content``."""
    return downloader._install_content(
        config,
        mod_id,
        force=force,
        detail_out=detail_out,
        source_dir=source_dir,
    )


def _finalize_success(
    config: Config,
    prep: _ModPrep,
    state: _BatchState,
    *,
    instance_id: str | None,
    force: bool,
) -> ParallelOutcome:
    """Turn a completed download into an installed mod or a pending conflict."""
    mod_id = prep.workshop_id
    manifest_file = prep.out_dir / _MANIFEST_FILENAME
    try:
        manifest_json = manifest_file.read_text(encoding="utf-8")
    except OSError as e:
        _log.error("并行下载 %s 完成但缺少清单文件: %s", mod_id, e)
        return ParallelOutcome(
            ok=False,
            error_kind="io",
            error_detail=f"缺少 {_MANIFEST_FILENAME}: {e}",
            downloaded_bytes=state.downloaded_bytes,
            reused_bytes=state.reused_bytes,
        )

    manifest_id = state.manifest_id
    if not manifest_id:
        try:
            parsed = json.loads(manifest_json)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            raw_id = parsed.get("manifest_id")
            if isinstance(raw_id, str):
                manifest_id = raw_id

    if state.conflicts:
        folder = prep.local_dir.name if prep.local_dir is not None else ""
        if not folder:
            found = downloader._find_existing(
                Path(config.mods_dir), mod_id, instance_id=instance_id
            )
            if found is not None:
                folder = found.name
        if not folder:
            folder = mod_id
        try:
            # A retried / repeated conflict for the same mod replaces its stale
            # pending row instead of leaving two rows pointing at one staging
            # directory (resolving one would delete the other's staging).
            _replace_pending_rows(instance_id, mod_id, keep_staging=prep.out_dir)
            conflict_id = database.create_pending_conflict(
                instance_id,
                mod_id,
                folder,
                str(prep.out_dir),
                manifest_id,
                state.conflicts,
            )
            database.events_append(
                "warn",
                "download",
                f"Mod {mod_id} 存在本地修改冲突，等待确认",
                json.dumps(
                    {"conflict_id": conflict_id, "workshop_id": mod_id},
                    ensure_ascii=False,
                ),
            )
        except Exception as e:  # noqa: BLE001 — surface DB problems as a failed outcome
            _log.exception("记录 Mod %s 的冲突失败", mod_id)
            return ParallelOutcome(
                ok=False,
                error_kind="io",
                error_detail=f"记录冲突失败: {e}",
                downloaded_bytes=state.downloaded_bytes,
                reused_bytes=state.reused_bytes,
            )
        _log.info(
            "Mod %s 存在本地修改冲突（conflict_id=%s），已保留暂存目录等待确认",
            mod_id,
            conflict_id,
        )
        return ParallelOutcome(
            ok=True,
            conflict_id=conflict_id,
            downloaded_bytes=state.downloaded_bytes,
            reused_bytes=state.reused_bytes,
        )

    detail: list[str] = []
    try:
        installed_ok = _install_content(
            config,
            mod_id,
            force=force,
            detail_out=detail,
            source_dir=prep.out_dir,
        )
    except Exception as e:  # noqa: BLE001 — install failure must become an outcome
        _log.exception("安装并行下载的 Mod %s 时发生异常", mod_id)
        installed_ok = False
        detail.append(f"安装异常: {e}")
    if not installed_ok:
        reason = detail[0] if detail else "安装失败"
        _log.error("安装并行下载的 Mod %s 失败: %s", mod_id, reason)
        return ParallelOutcome(
            ok=False,
            error_kind="io",
            error_detail=reason,
            downloaded_bytes=state.downloaded_bytes,
            reused_bytes=state.reused_bytes,
        )

    folder = downloader._pick_folder_name(prep.out_dir, mod_id)
    try:
        database.upsert_installed_manifest(instance_id, mod_id, folder, manifest_id, manifest_json)
    except Exception as e:  # noqa: BLE001 — the install succeeded; keep going
        _log.warning("写入 Mod %s 的已安装清单失败: %s", mod_id, e)

    shutil.rmtree(prep.out_dir, ignore_errors=True)
    try:
        prep.prev_path.unlink(missing_ok=True)
    except OSError as e:
        _log.debug("清理 %s 失败: %s", prep.prev_path, e)

    return ParallelOutcome(
        ok=True,
        downloaded_bytes=state.downloaded_bytes,
        reused_bytes=state.reused_bytes,
    )


# ── public API ──────────────────────────────────────────────────────


def run_parallel(
    config: Config,
    mod_ids: list[str],
    force: bool = False,
    progress_cb: Callable[[str, int, int, int], None] | None = None,
    instance_id: str | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, ParallelOutcome]:
    """Download *mod_ids* with the parallel engine.

    Returns one :class:`ParallelOutcome` per input id. Failed (non-cancelled)
    mods are retried up to ``PARALLEL_MAX_ATTEMPTS`` total attempts; mods that
    succeed are installed immediately (and their staging removed) or, when
    local edits conflict, left staged with a ``pending_conflicts`` row.
    """
    unique = list(dict.fromkeys(mod_ids))
    if not unique:
        return {}

    exe = resolve_exe_path(config)
    if exe is None:
        detail = (
            "未找到并行下载器可执行文件"
            "（请检查 parallel_exe_path 或安装包内 parallel-downloader/rwmod-parallel.exe）"
        )
        _log.error(detail)
        return {
            mid: ParallelOutcome(
                ok=False,
                error_kind=ErrorKind.ENVIRONMENT,
                error_detail=detail,
            )
            for mid in unique
        }

    scope = instance_id or "_default"
    scope_dir = staging_root() / scope
    # One combined lookup for the whole batch: _prepare_mod falls back to a
    # full Mods scan for every missing id, which on a 500-mod collection
    # meant 500 scans before the engine even started.
    try:
        existing_map: dict[str, Path | None] | None = downloader._find_existing_many(
            Path(config.mods_dir), unique, instance_id=instance_id
        )
    except Exception:  # noqa: BLE001 — optimisation only; _prepare_mod falls back
        _log.debug("批量查找已安装 Mod 失败，回退逐个查找")
        existing_map = None
    prep_map: dict[str, _ModPrep] = {}
    outcomes: dict[str, ParallelOutcome] = {}
    for mid in unique:
        try:
            scope_dir.mkdir(parents=True, exist_ok=True)
            prep_map[mid] = _prepare_mod(
                config, mid, scope_dir, instance_id, existing_map=existing_map
            )
        except Exception as e:  # noqa: BLE001 — one bad mod must not sink the batch
            _log.exception("准备并行下载 %s 失败", mid)
            outcomes[mid] = ParallelOutcome(
                ok=False,
                error_kind="io",
                error_detail=f"准备暂存目录失败: {e}",
            )

    def _cancel_outcomes(ids: list[str]) -> None:
        for mid in ids:
            outcomes[mid] = ParallelOutcome(
                ok=False,
                error_kind=ErrorKind.CANCELLED,
                error_detail="下载已取消",
                cancelled=True,
            )

    remaining = [mid for mid in unique if mid not in outcomes]
    for attempt in range(1, PARALLEL_MAX_ATTEMPTS + 1):
        if not remaining:
            break
        if cancel_event is not None and cancel_event.is_set():
            _cancel_outcomes(remaining)
            remaining = []
            break
        if attempt > 1:
            if _RETRY_DELAY_SECS > 0:
                time.sleep(_RETRY_DELAY_SECS)
            if cancel_event is not None and cancel_event.is_set():
                _cancel_outcomes(remaining)
                remaining = []
                break

        batch_states = _run_process_batch(
            config,
            exe,
            [prep_map[mid] for mid in remaining],
            progress_cb,
            cancel_event,
        )
        next_remaining: list[str] = []
        for mid in remaining:
            st = batch_states[mid]
            if st.cancelled:
                outcomes[mid] = ParallelOutcome(
                    ok=False,
                    error_kind=ErrorKind.CANCELLED,
                    error_detail=st.error_detail or "下载已取消",
                    cancelled=True,
                )
                continue
            if not st.done or st.failed:
                kind = st.error_kind or ErrorKind.UNKNOWN
                detail = st.error_detail or _FATAL_ABNORMAL_EXIT
                if attempt >= PARALLEL_MAX_ATTEMPTS:
                    outcomes[mid] = ParallelOutcome(
                        ok=False,
                        error_kind=kind,
                        error_detail=detail,
                    )
                else:
                    _log.warning(
                        "并行下载 Mod %s 第 %s 次失败（%s），准备重试",
                        mid,
                        attempt,
                        detail,
                    )
                    next_remaining.append(mid)
                continue
            outcomes[mid] = _finalize_success(
                config,
                prep_map[mid],
                st,
                instance_id=instance_id,
                force=force,
            )
        remaining = next_remaining

    return outcomes


# ── conflict resolution ─────────────────────────────────────────────


def _validate_rel_path(raw: object) -> Path:
    """Validate a manifest/conflict relative path; raise ValueError when unsafe."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"非法文件路径: {raw!r}")
    win = PureWindowsPath(raw)
    if win.drive or win.root or raw.startswith(("/", "\\")):
        raise ValueError(f"拒绝绝对路径或盘符路径: {raw!r}")
    if not win.parts or any(part in ("", "..") for part in win.parts):
        raise ValueError(f"拒绝越界路径: {raw!r}")
    return Path(*win.parts)


def _safe_join(root: Path, raw: object) -> Path:
    """Resolve *raw* under *root*, raising ValueError if it escapes."""
    rel = _validate_rel_path(raw)
    root_resolved = root.resolve()
    dest = (root_resolved / rel).resolve()
    if dest == root_resolved or not dest.is_relative_to(root_resolved):
        raise ValueError(f"路径越出目标目录: {raw!r}")
    return dest


def _cleanup_staging(staging: Path, workshop_id: str) -> None:
    shutil.rmtree(staging, ignore_errors=True)
    prev_path = staging.parent / f"{workshop_id}{_PREV_MANIFEST_SUFFIX}"
    try:
        prev_path.unlink(missing_ok=True)
    except OSError as e:
        _log.debug("清理 %s 失败: %s", prev_path, e)


def _is_safe_staging_dir(path: Path, workshop_id: str, root: Path) -> bool:
    """True when *path* is ``<root>/<scope>/<workshop_id>`` (resolved)."""
    if not workshop_id or workshop_id in (".", "..") or "/" in workshop_id or "\\" in workshop_id:
        return False
    try:
        root_resolved = root.resolve()
        resolved = path.resolve()
    except OSError:
        return False
    if resolved.name != workshop_id:
        return False
    return resolved.parent.parent == root_resolved and resolved.parent != root_resolved


def _delete_pending_rows(instance_id: str | None, workshop_id: str) -> list[dict[str, Any]]:
    """Delete every pending row for ``(instance, workshop)``; return the rows."""
    resolved = str(instance_id or "") or current_instance_id()
    removed: list[dict[str, Any]] = []
    for row in database.list_pending_conflicts(None):
        if row.get("instance_id") != resolved or row.get("workshop_id") != workshop_id:
            continue
        row_id = row.get("id")
        if row_id is not None:
            database.delete_pending_conflict(int(row_id))
        removed.append(row)
    return removed


def _replace_pending_rows(instance_id: str | None, workshop_id: str, *, keep_staging: Path) -> int:
    """Drop stale pending rows for one mod, keeping the new staging intact.

    A repeat conflict writes fresh content into the same staging directory, so
    only *other* stale staging directories (different scope) are removed.
    """
    try:
        keep_resolved = keep_staging.resolve()
    except OSError:
        keep_resolved = keep_staging
    root = staging_root()
    removed = _delete_pending_rows(instance_id, workshop_id)
    for row in removed:
        raw_staging = str(row.get("staging_dir") or "")
        if not raw_staging:
            continue
        old_staging = Path(raw_staging)
        try:
            if old_staging.resolve() == keep_resolved:
                continue
        except OSError:
            continue
        if _is_safe_staging_dir(old_staging, workshop_id, root):
            _cleanup_staging(old_staging, workshop_id)
    return len(removed)


def discard_pending_conflicts(instance_id: str | None, workshop_id: str) -> int:
    """Delete pending conflict rows + staged files for one ``(instance, mod)``.

    Called when a ``conflict_pending`` queue item is removed: the staged new
    version (and its prev manifest) must not linger as an orphan waiting for
    approval. Only directories shaped like ``<staging_root>/<scope>/<mod>``
    are ever deleted. Returns the number of pending rows deleted.
    """
    raw_iid = str(instance_id or "")
    resolved = raw_iid or current_instance_id()
    root = staging_root()
    candidates: set[Path] = {root / resolved / workshop_id}
    if not raw_iid:
        candidates.add(root / "_default" / workshop_id)
    removed = _delete_pending_rows(raw_iid or None, workshop_id)
    for row in removed:
        raw_staging = str(row.get("staging_dir") or "")
        if raw_staging:
            candidates.add(Path(raw_staging))
    for staging in candidates:
        if not _is_safe_staging_dir(staging, workshop_id, root):
            _log.warning("拒绝清理 staging 范围之外的路径: %s", staging)
            continue
        _cleanup_staging(staging, workshop_id)
    return len(removed)


def _check_target_parent(target_root: Path, dest: Path, rel_key: str) -> None:
    """Reject a destination whose existing parent is a file (mkdir would fail)."""
    for parent in dest.parents:
        if parent == target_root or not parent.is_relative_to(target_root):
            break
        try:
            if parent.exists() and not parent.is_dir():
                raise ValueError(f"目标路径被文件占用: {rel_key!r}")
        except OSError as e:
            raise ValueError(f"无法检查目标路径: {rel_key!r}: {e}") from e


def resolve_conflict(conflict_row: dict[str, Any], decisions: list[dict[str, str]]) -> int:
    """Merge a staged conflict version into the row's instance ``mods_dir``.

    Files in the new manifest that are not conflict files (or whose decision is
    ``overwrite``) take the staged version; ``keep`` leaves the local file
    untouched. ``added`` conflict files (present locally, absent from the new
    manifest) are deleted on ``overwrite`` and kept otherwise. Updates
    ``installed_manifests``, deletes the pending row and cleans staging.

    Every path, source file and decision is validated *before* anything is
    written, so a bad row raises ``ValueError`` without partially overwriting
    the installed mod. A row whose instance was deleted raises
    :class:`ConflictInstanceNotFoundError`.

    Returns the number of files actually copied or deleted.
    """
    config = Config.load()
    instance_id = str(conflict_row.get("instance_id") or "")
    inst = config.get_instance(instance_id) if instance_id else None
    if inst is None:
        raise ConflictInstanceNotFoundError(f"冲突所属实例不存在或已删除: {instance_id!r}")
    staging = Path(str(conflict_row["staging_dir"]))
    workshop_id = str(conflict_row["workshop_id"])
    folder = str(conflict_row.get("folder") or "")
    if not folder or folder in (".", "..") or "/" in folder or "\\" in folder:
        raise ValueError(f"非法 Mod 文件夹名: {folder!r}")

    mods_dir = Path(inst.mods_dir)
    target = mods_dir / folder
    mods_resolved = mods_dir.resolve()
    target_resolved = target.resolve()
    if target_resolved == mods_resolved or not target_resolved.is_relative_to(mods_resolved):
        raise ValueError(f"目标目录越出 Mods 目录: {folder!r}")

    manifest_path = staging / _MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise ValueError(f"暂存目录缺少 {_MANIFEST_FILENAME}: {manifest_path}")
    try:
        manifest_json = manifest_path.read_text(encoding="utf-8")
    except OSError as e:
        raise ValueError(f"无法读取 {_MANIFEST_FILENAME}: {e}") from e
    try:
        manifest = json.loads(manifest_json)
    except ValueError as e:
        raise ValueError(f"{_MANIFEST_FILENAME} 无法解析: {e}") from e
    if not isinstance(manifest, dict):
        raise ValueError(f"{_MANIFEST_FILENAME} 结构无效")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, list):
        raise ValueError(f"{_MANIFEST_FILENAME} 缺少 files 列表")

    decision_map: dict[str, str] = {}
    for item in decisions:
        if not isinstance(item, dict):
            raise ValueError(f"无效的冲突决策: {item!r}")
        path = item.get("path")
        action = item.get("action")
        if not isinstance(path, str) or not path:
            raise ValueError(f"无效的冲突决策路径: {path!r}")
        if action not in ("overwrite", "keep"):
            raise ValueError(f"无效的处理动作: {action!r}")
        decision_map[path] = str(action)

    raw_conflicts = conflict_row.get("files") or []
    conflict_files: list[Any] = raw_conflicts if isinstance(raw_conflicts, list) else []

    # ── pre-validation: build the complete plan before touching the target ──
    copies: list[tuple[Path, Path]] = []
    deletions: list[Path] = []
    manifest_paths: set[str] = set()
    target_root = target.resolve()
    for entry in manifest_files:
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get("path")
        _validate_rel_path(raw_path)
        rel_key = str(raw_path)
        manifest_paths.add(rel_key)
        action = decision_map.get(rel_key)
        if action == "keep":
            continue
        if action is not None and action != "overwrite":
            raise ValueError(f"无效的处理动作: {action!r}")
        dest = _safe_join(target, raw_path)
        _check_target_parent(target_root, dest, rel_key)
        src = _safe_join(staging, raw_path)
        if not src.is_file():
            raise ValueError(f"暂存文件缺失: {rel_key}")
        copies.append((src, dest))

    for item in conflict_files:
        if not isinstance(item, dict) or item.get("reason") != "added":
            continue
        raw_path = item.get("path")
        _validate_rel_path(raw_path)
        rel_key = str(raw_path)
        if rel_key in manifest_paths:
            continue
        action = decision_map.get(rel_key)
        if action in (None, "keep"):
            continue
        if action != "overwrite":
            raise ValueError(f"无效的处理动作: {action!r}")
        deletions.append(_safe_join(target, raw_path))

    # ── apply: every check above passed ──
    installed = 0
    with _dest_lock_for(target):
        target.mkdir(parents=True, exist_ok=True)
        for src, dest in copies:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            installed += 1
        for dest in deletions:
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
                installed += 1
            elif dest.is_dir():
                shutil.rmtree(dest)
                installed += 1

        manifest_id = str(conflict_row.get("manifest_id") or manifest.get("manifest_id") or "")
        database.upsert_installed_manifest(
            instance_id,
            workshop_id,
            folder,
            manifest_id,
            manifest_json,
        )
        database.delete_pending_conflict(int(conflict_row["id"]))
        _cleanup_staging(staging, workshop_id)
    return installed
