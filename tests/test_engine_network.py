"""Real-network proof that ``download_batch`` dispatches to the parallel engine.

Marked ``network``: the default gate (``-m "not network"``) never runs it.
Everything lands under ``tmp_path`` (Mods dir, DB, staging/cache via the
autouse ``Path.home`` isolation); no real ``D:/RimWorld``, ``~/.rwmod*`` or
bundled ``steamcmd/`` is touched.

Run with::

    .venv/Scripts/python.exe -m pytest tests/test_engine_network.py -m network \
        -p no:cacheprovider --no-cov -q -s

The test downloads two known public Workshop mods (5 MB + 133 MB) through
``downloader.download_batch`` with ``download_engine="auto"`` and checks that:

* both return ``ok=True`` and are installed into the tmp Mods dir,
* ``rwmod-parallel.exe`` was observed in the process list during the batch,
* ``steamcmd.exe`` was never observed,
* progress events for both mods interleave (neither finished before the other
  reported anything).

A probe/network failure (Steam unreachable) is reported as an *environment*
failure: the summary prints which stage failed instead of pretending the
dispatch logic is wrong.
"""

from __future__ import annotations

import csv
import io
import subprocess
import threading
import time
from pathlib import Path

import pytest

import rwmod.database as db_mod
import rwmod.download.parallel_downloader as parallel_downloader
import rwmod.downloader as downloader
from rwmod.config import Config
from rwmod.database import close_db, init_db
from rwmod.steamcmd import ErrorKind

pytestmark = pytest.mark.network

MOD_SMALL = "3556954433"  # ~5 MB
MOD_BIG = "3540066516"  # ~133 MB
IDS = [MOD_SMALL, MOD_BIG]


def _sample_process_names() -> set[str]:
    """Image names currently running (tasklist CSV, first column)."""
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    text = proc.stdout.decode("utf-8", errors="replace")
    names: set[str] = set()
    for row in csv.reader(io.StringIO(text)):
        if row and row[0]:
            names.add(row[0].strip().lower())
    return names


class _ProcessSampler:
    """Poll the process list every 0.3s until stopped."""

    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self.observed: set[str] = set()
        self.samples = 0
        self.thread = threading.Thread(target=self._run, name="proc-sampler", daemon=True)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            names = _sample_process_names()
            self.samples += 1
            self.observed.update(n for n in names if "rwmod" in n or "steamcmd" in n)
            self.stop_event.wait(0.3)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=10)


def test_download_batch_uses_parallel_engine_over_real_network(tmp_path: Path, monkeypatch):
    close_db()
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "engine_network.db")
    init_db()

    mods_dir = tmp_path / "Mods"
    mods_dir.mkdir()
    cfg = Config(
        steamcmd_path=tmp_path / "steamcmd.exe",
        mods_dir=mods_dir,
        backup_dir=tmp_path / "Backups",
        download_engine="auto",
    )

    exe = parallel_downloader.resolve_exe_path(cfg)
    if exe is None:
        pytest.fail(
            "ENVIRONMENT: rwmod-parallel.exe 未找到（parallel-downloader/dist 未构建）；"
            "这是环境问题，不是下载器分派缺陷"
        )

    events: list[tuple[float, str, float, float, float]] = []
    lock = threading.Lock()

    def progress_cb(mod_id: str, percent: float, downloaded: float, total: float) -> None:
        with lock:
            events.append((time.monotonic(), str(mod_id), percent, downloaded, total))

    sampler = _ProcessSampler()
    sampler.start()
    t0 = time.monotonic()
    try:
        result = downloader.download_batch(cfg, IDS, force=True, progress_cb=progress_cb)
    finally:
        elapsed = time.monotonic() - t0
        sampler.stop()
        close_db()

    with lock:
        captured = list(events)
    observed = set(sampler.observed)
    per_mod = {mid: [e for e in captured if e[1] == mid] for mid in IDS}

    # ── summary (visible with -s) ──────────────────────────────────
    lines = [
        f"[engine-network] exe={exe}",
        f"[engine-network] elapsed={elapsed:.2f}s events={len(captured)} "
        f"per_mod={{{', '.join(f'{m}: {len(v)}' for m, v in per_mod.items())}}}",
        f"[engine-network] progress_cb calls={len(captured)} (unique mod_ids={sorted(per_mod)})",
        f"[engine-network] process sampler: samples={sampler.samples} "
        f"observed={sorted(observed)} "
        f"rwmod-parallel={'rwmod-parallel.exe' in observed} "
        f"steamcmd={'steamcmd.exe' in observed}",
        f"[engine-network] result ok={dict(result)}",
    ]
    for mid in IDS:
        ev = per_mod[mid]
        last = ev[-1] if ev else None
        lines.append(
            f"[engine-network] mod {mid}: events={len(ev)} "
            f"first={ev[0][2:] if ev else None} last={last[2:] if last else None}"
        )
    # Interleaving evidence: which event indices belong to which mod.
    order = [e[1] for e in captured]
    lines.append(f"[engine-network] event order tail={order[-8:]}")
    for line in lines:
        print(line)

    # ── assertions ─────────────────────────────────────────────────
    assert set(result) == set(IDS), f"unexpected result keys: {dict(result)}"
    for mid in IDS:
        outcome = result.outcomes.get(mid)
        assert result[mid] is True, (
            f"mod {mid} failed: ok={result[mid]} "
            f"kind={outcome.error_kind if outcome else '?'} "
            f"detail={outcome.error_detail if outcome else '?'} "
            f"(check collection-probe / network environment)"
        )
        assert outcome is not None and outcome.ok is True
        assert outcome.error_kind == ErrorKind.OK

    # Engine evidence: parallel exe seen, steamcmd never.
    assert "rwmod-parallel.exe" in observed, (
        f"rwmod-parallel.exe was never observed in the process list "
        f"(observed={sorted(observed)}, samples={sampler.samples})"
    )
    assert "steamcmd.exe" not in observed, (
        f"steamcmd.exe appeared although the parallel engine should have served the batch "
        f"(observed={sorted(observed)})"
    )

    # Both mods produced progress events and interleaved with each other.
    for mid in IDS:
        assert per_mod[mid], f"no progress events received for mod {mid}"
    small_ev = per_mod[MOD_SMALL]
    big_ev = per_mod[MOD_BIG]
    first_small_ts, first_big_ts = small_ev[0][0], big_ev[0][0]
    small_after_big = [e for e in small_ev if e[0] > first_big_ts]
    big_after_small = [e for e in big_ev if e[0] > first_small_ts]
    print(
        f"[engine-network] interleave: small_after_first_big={len(small_after_big)} "
        f"big_after_first_small={len(big_after_small)} "
        f"first_small_at={first_small_ts - t0:.2f}s first_big_at={first_big_ts - t0:.2f}s"
    )
    assert small_after_big, f"{MOD_SMALL} had no progress event after {MOD_BIG}'s first event"
    assert big_after_small, f"{MOD_BIG} had no progress event after {MOD_SMALL}'s first event"

    # Both mods installed into the tmp Mods dir with an About/About.xml.
    for mid in IDS:
        found = downloader._find_existing(mods_dir, mid)
        assert found is not None, f"mod {mid} was not installed into {mods_dir}"
        about = found / "About" / "About.xml"
        assert about.is_file(), f"installed mod {mid} lacks About/About.xml at {found}"
        print(f"[engine-network] installed {mid} -> {found.name}")
