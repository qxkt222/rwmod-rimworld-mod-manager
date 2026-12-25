"""Download queue with concurrency control + SQLite persistence.

Queue survives server restarts: pending items are stored in SQLite
and reloaded on startup. Status changes are written to DB immediately.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from rwmod.config import Config, current_instance_id
from rwmod.download import parallel_downloader
from rwmod.downloader import BATCH_SIZE, _find_existing, download_batch, explain_outcome
from rwmod.steamcmd import ErrorKind

__all__ = ["DownloadQueue", "get_queue", "MAX_CONCURRENT"]

_log = logging.getLogger(__name__)

# Concurrent SteamCMD *batches* (each batch = BATCH_SIZE mods in one process).
# Two processes already saturate most home connections; more would only
# contend for Steam's servers and the shared workshop_log.txt.
MAX_CONCURRENT = 2

# How many times an interrupted (process died mid-download) item is requeued
# before it fails instead. Without a bound, a download that reliably kills the
# process would be retried on every restart, forever.
MAX_INTERRUPT_RETRIES = 1


@dataclass
class QueueItem:
    id: str
    name: str = ""
    # Wave 6b: the instance this item belongs to, captured at enqueue time.
    # Empty means "whichever instance the queue was started with" (legacy /
    # directly-constructed items in tests).
    instance_id: str = ""
    # conflict_pending: the parallel engine staged the new version but local
    # edits need approval (pending_conflicts row) before it can be installed.
    status: str = "pending"  # pending | downloading | done | failed | cancelled | conflict_pending
    progress: float = 0.0
    msg: str = ""
    # Update intent: replace an already-installed copy instead of skipping it
    # as "已安装". Set by add(force=True) / start(force=True) and persisted, so
    # an update queued before a restart still replaces the installed copy.
    force: bool = False
    # Interrupted-download recoveries that have not reached a terminal state
    # yet. Incremented when a persisted 'downloading' row is recovered;
    # reset when the download settles. Bounded by MAX_INTERRUPT_RETRIES.
    retry_count: int = 0
    # Live download telemetry (SteamCMD byte progress, updated by the reader
    # thread while a batch download is in flight).
    downloaded: float = 0.0  # bytes downloaded so far
    total: float = 0.0  # total bytes (0 while unknown)
    speed_bps: float = 0.0  # smoothed bytes/second
    # Structured failure reason (P0-2): a stable machine code plus a short
    # detail for hover/logs. Both are empty for pending/running/done items.
    # Not persisted yet (no DB columns) — failed rows do not survive restarts
    # anyway, so this is process-local state.
    error_kind: str = ""
    error_detail: str = ""


@dataclass
class DownloadQueue:
    items: list[QueueItem] = field(default_factory=list)
    _running: bool = False
    # P2-1: pause stops *dispatching* new batches. The in-flight batch runs to
    # completion (never killed) and pending items stay in `items` untouched.
    # Process-local by design — not persisted across restarts.
    _paused: bool = False
    _semaphore: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT))
    _callbacks: list[Callable] = field(default_factory=list)
    # ``(instance_id, workshop id)`` pairs whose in-flight download should be
    # treated as cancelled. Scoped by instance: the same workshop id may be
    # downloading for two installations at once, and cancelling one must not
    # abort the other. Only remove()-ing an item that is actually
    # *downloading* adds a pair here; the marker is consumed (discarded) by
    # _process_batch at its next checkpoint, and any stale marker is dropped
    # when the item's lifecycle ends (remove/clear_done/add) — the set never
    # grows forever.
    _cancelled: set[tuple[str, str]] = field(default_factory=set)
    # Cancel events for in-flight *parallel* batches, keyed like ``_cancelled``
    # by ``(instance_id, workshop id)``. One batch shares one Event (the C#
    # process is aborted as a whole); remove()/stop() set it so the engine
    # stops instead of running to completion. The parallel branch clears its
    # own keys once run_parallel returns.
    _parallel_cancel: dict[tuple[str, str], threading.Event] = field(default_factory=dict)
    # (instance_id, workshop id) pairs already dispatched by the worker during
    # the current drain episode. Auto-collected collection children /
    # dependencies are only queued once per episode, so a cyclic collection or
    # dependency graph (A contains B, B contains A) cannot requeue itself
    # forever. Cleared when the queue goes idle, so a later user-initiated run
    # starts fresh. Scoped by instance: the same workshop id may legitimately
    # be queued for two installations.
    _expanded: set[tuple[str, str]] = field(default_factory=set)
    # Persistent background worker that drains pending items as they arrive.
    _worker: asyncio.Task | None = None
    # Wave 6b: Config objects derived per instance id, so one queue can drain
    # items belonging to different RimWorld installations. Cleared in start()
    # (the base config and its instance table may have changed).
    _instance_configs: dict[str, Config] = field(default_factory=dict)
    # In-flight batch tasks (DL-7). Up to MAX_CONCURRENT batches run at once;
    # the worker keeps draining instead of awaiting each batch serially.
    _active: set[asyncio.Task] = field(default_factory=set)
    # (instance_id, workshop id) pairs handed to an in-flight batch that has
    # not flipped them to 'downloading' yet (its task may still be waiting for
    # a semaphore slot). Excluded from the next selection so an id is never
    # double-booked — scoped by instance so alpha's 111 does not block beta's.
    _scheduled: set[tuple[str, str]] = field(default_factory=set)
    _config: Config | None = None
    _wake: asyncio.Event = field(default_factory=asyncio.Event)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Event loop captured in start(); used to wake the worker from sync
    # (FastAPI thread-pool) contexts via call_soon_threadsafe.
    _loop: asyncio.AbstractEventLoop | None = None
    # Guards items/_cancelled across the thread pool (sync /queue/* endpoints)
    # and the event-loop worker. Field-level mutations of QueueItem are safe
    # under the GIL; only list/set structure is protected.
    _items_lock: threading.Lock = field(default_factory=threading.Lock)

    def _item_instance(self, item: QueueItem) -> str:
        """Instance id for *item*; legacy empty ids follow the queue's config."""
        if item.instance_id:
            return item.instance_id
        return self._config.active_instance if self._config is not None else "default"

    def _cancel_key(self, item: QueueItem) -> tuple[str, str]:
        """Key of one item's cancel marker: ``(instance_id, workshop id)``."""
        return (self._item_instance(item), item.id)

    @staticmethod
    def _forget_steamcmd_cancel(instance_id: str, mod_id: str) -> None:
        """Drop a SteamCMD cancel request that no batch will ever consume.

        ``remove()`` records a ``(instance, id)`` request so a batch still
        probing / waiting for the global run lock aborts before spawning. If
        the queue drops the item *itself* before dispatching, no batch sees
        that pair — the leftover request would cancel a later, unrelated
        download of the same workshop id for that instance. Forget it at the
        same checkpoint that drops the item.
        """
        try:
            from rwmod import steamcmd

            # Private on purpose: this is the only hook that clears a request
            # the batch will never consume. getattr keeps mypy honest about the
            # public surface while tolerating its absence on an older build.
            forget = getattr(steamcmd, "_forget_cancel_requests", None)
            if forget is not None:
                forget(instance_id, [mod_id])
        except Exception:  # noqa: BLE001 — cancellation cleanup must never fail
            pass

    def _config_for(self, instance_id: str) -> Config:
        """Return a Config whose flat properties point at *instance_id*.

        The queue holds one shared ``Config`` (with the full instance table
        from ``start()``). A derived Config is built per instance and cached.
        The worker refuses unknown owners before dispatch (fail closed); the
        active-instance fallback here only covers direct ``_process_batch``
        calls whose items predate per-instance ownership.
        """
        base = self._config
        if base is None:
            return Config()
        if not instance_id or instance_id == base.active_instance:
            return base
        cached = self._instance_configs.get(instance_id)
        if cached is not None:
            return cached
        inst = base.get_instance(instance_id)
        if inst is None:
            _log.warning(
                "队列项引用的实例 %s 不存在，回退到活动实例 %s",
                instance_id,
                base.active_instance,
            )
            return base
        derived = Config(
            steamcmd_path=inst.steamcmd_path,
            mods_dir=inst.mods_dir,
            rimworld_dir=inst.rimworld_dir,
            backup_dir=inst.backup_dir,
            steam_api_key=base.steam_api_key,
            update_backup=base.update_backup,
            backup_keep=base.backup_keep,
            enable_skymods=base.enable_skymods,
            config_dir=inst.config_dir,
            enable_steam_db=base.enable_steam_db,
            steam_db_max_bytes=base.steam_db_max_bytes,
            download_engine=base.download_engine,
            parallel_connections=base.parallel_connections,
            parallel_total_connections=base.parallel_total_connections,
            parallel_jobs=base.parallel_jobs,
            parallel_exe_path=base.parallel_exe_path,
            instances=base.instances,
            active_instance=instance_id,
        )
        self._instance_configs[instance_id] = derived
        return derived

    @staticmethod
    def _parallel_exe(config: Config) -> Path | None:
        """Resolve the parallel engine exe when *config* enables it, else None.

        ``auto`` and ``parallel`` both prefer the parallel engine; ``steamcmd``
        keeps the historical SteamCMD path. A missing exe means "not available"
        — the caller falls back to SteamCMD.
        """
        if config.download_engine == "steamcmd":
            return None
        return parallel_downloader.resolve_exe_path(config)

    @staticmethod
    def _append_event(level: str, category: str, message: str, detail: str = "") -> None:
        """Best-effort console event append (DB hiccups must never fail a batch)."""
        try:
            from rwmod import database

            database.events_append(level, category, message, detail)
        except Exception:  # noqa: BLE001 — event logging is auxiliary
            pass

    def add(
        self,
        mod_ids: list[str],
        force: bool = False,
        instance_id: str | None = None,
    ) -> list[QueueItem]:
        """Queue mod ids; returns only the items that were newly created.

        ``instance_id`` defaults to the currently active instance and is
        recorded on every new item: the worker then resolves that instance's
        own mods directory instead of whatever instance is active later.
        Ids already queued as pending/downloading/conflict_pending *for the same
        instance* are deduped (a pending item is upgraded to ``force`` when the
        caller asks for an update). ``force`` marks the download as "replace the
        installed copy".
        """
        iid = instance_id or current_instance_id()
        new_items: list[QueueItem] = []
        upgraded: list[QueueItem] = []
        with self._items_lock:
            for mid in mod_ids:
                already = next(
                    (
                        i
                        for i in self.items
                        if i.id == mid
                        and (i.instance_id or iid) == iid
                        and i.status in ("pending", "downloading", "conflict_pending")
                    ),
                    None,
                )
                if already is not None:
                    # A downloading item already passed its force decision;
                    # only a still-pending one can be upgraded.
                    if force and already.status == "pending" and not already.force:
                        already.force = True
                        upgraded.append(already)
                    continue
                # Any cancel marker left over from this id's previous life is
                # meaningless for a freshly queued item — drop it so re-adding
                # can never be cancelled by stale state (DL-5).
                self._cancelled.discard((iid, mid))
                item = QueueItem(id=mid, force=force, instance_id=iid)
                self.items.append(item)
                new_items.append(item)
        for item in [*new_items, *upgraded]:
            self._persist(item)
        # Wake the idle worker immediately instead of waiting out its 30s
        # sleep timeout — add() may run on a thread-pool thread.
        self._wake_worker()
        return new_items

    def _wake_worker(self) -> None:
        """Wake the persistent worker from any thread (sync endpoint or loop)."""
        loop, worker = self._loop, self._worker
        if loop is not None and worker is not None and not worker.done():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._wake.set)

    def remove(self, mod_id: str, instance_id: str | None = None) -> bool:
        """Remove a queue item (or cancel an in-flight download).

        ``instance_id`` disambiguates the same workshop id queued for two
        installations; when omitted the first matching item is used (the old
        behaviour). Cancel markers are keyed by ``(instance, id)``, so
        cancelling alpha's copy never aborts beta's in-flight download.

        For a *pending* item it is removed entirely; a *downloading* item is
        marked cancelled and kept in the list so the UI shows the cancellation.
        The in-flight SteamCMD subprocess is killed (see steamcmd.cancel_download)
        so the download actually stops instead of running to completion; the
        task is additionally marked cancelled so its status is never flipped
        back to done/failed afterwards.

        Only a downloading item leaves a marker in ``_cancelled`` — that set
        means "an in-flight download must be discarded", so anything else
        (pending/failed/done) must not pollute it (DL-5).
        """
        cancelled_item: QueueItem | None = None
        removed_item: QueueItem | None = None
        with self._items_lock:
            for i, item in enumerate(self.items):
                if item.id != mod_id:
                    continue
                if instance_id is not None and self._item_instance(item) != instance_id:
                    continue
                key = (self._item_instance(item), item.id)
                if item.status == "downloading":
                    self._cancelled.add(key)
                    # Parallel batch: abort the C# process as well. SteamCMD
                    # batches are stopped via request_cancel() below.
                    parallel_event = self._parallel_cancel.get(key)
                    if parallel_event is not None:
                        parallel_event.set()
                    item.status = "cancelled"
                    item.msg = "已取消（正在终止 SteamCMD）"
                    item.error_kind = ""
                    item.error_detail = ""
                    cancelled_item = item
                else:
                    # No in-flight download to discard: drop any stale marker
                    # so the id starts clean if it is re-added.
                    self._cancelled.discard(key)
                    self.items.pop(i)
                    removed_item = item
                break
            else:
                return False
        if cancelled_item is not None:
            self._persist(cancelled_item)
            # Kill the live SteamCMD process *and* record a cancel request:
            # the batch may still be probing or waiting for the global run
            # lock, in which case there is no process to kill yet and only the
            # request can stop it before it spawns. request_cancel also kills
            # a live process, so it covers both phases.
            try:
                from rwmod.steamcmd import request_cancel

                # Instance-scoped: the same workshop id may be downloading for
                # another installation; only this item's own batch may abort.
                request_cancel(key[0], mod_id)
            except Exception:  # noqa: BLE001 — cancel must never fail the removal
                pass
        elif removed_item is not None:
            # Since v4 the row key is (instance, workshop id): only delete the
            # removed item's own row, never another instance's same-id row.
            removed_instance = removed_item.instance_id or self._item_instance(removed_item)
            self._db_delete(removed_item.id, removed_instance)
            if removed_item.status == "conflict_pending":
                # Dropping a conflict_pending row cancels the approval: delete
                # the pending_conflicts row and its staged copy so it cannot
                # linger as an orphan.
                self._discard_pending_conflict(removed_instance, removed_item.id)
        return True

    @property
    def is_paused(self) -> bool:
        return self._paused

    def pause(self) -> None:
        """Stop dispatching new batches; an in-flight batch finishes normally."""
        self._paused = True

    def resume(self) -> None:
        """Allow dispatching again and wake the worker if it is idle."""
        self._paused = False
        self._wake_worker()

    def retry_failed(self, mod_ids: list[str] | None = None, instance_id: str | None = None) -> int:
        """Move failed items back to pending (all, or only ``mod_ids``).

        ``instance_id`` scopes the operation to one installation: the same
        workshop id may have failed for two installations, and retrying one
        must not requeue the other (REV-016). ``None`` keeps the queue-wide
        meaning for library callers.

        Returns how many were requeued. Zero is a valid no-op, not an error —
        callers answer 200 with ``accepted=0``.
        """
        wanted = set(mod_ids) if mod_ids else None
        accepted: list[QueueItem] = []
        with self._items_lock:
            for item in self.items:
                if item.status != "failed":
                    continue
                if wanted is not None and item.id not in wanted:
                    continue
                if instance_id is not None and self._item_instance(item) != instance_id:
                    continue
                item.status = "pending"
                item.progress = 0.0
                item.retry_count = 0
                item.msg = "重新排队"
                item.error_kind = ""
                item.error_detail = ""
                accepted.append(item)
        for item in accepted:
            self._persist(item)
        if accepted:
            self._wake_worker()
        return len(accepted)

    def mark_conflict_resolved(self, instance_id: str, workshop_id: str) -> None:
        """Finish the pending queue item for a resolved local-modification conflict.

        Called by the conflicts router after ``resolve_conflict`` merged the
        staged version into ``mods_dir``. Only an item that is still
        ``conflict_pending`` for the same instance (``instance_id`` is the
        ``pending_conflicts.instance_id`` value; legacy items with an empty
        ``instance_id`` follow the queue's active instance) and workshop id is
        flipped to ``done`` — another instance's item for the same workshop id
        is untouched.
        """
        wanted = instance_id or current_instance_id()
        marked: list[QueueItem] = []
        with self._items_lock:
            for item in self.items:
                if item.id != workshop_id or item.status != "conflict_pending":
                    continue
                if self._item_instance(item) != wanted:
                    continue
                item.status = "done"
                item.progress = 1.0
                item.msg = "冲突已处理"
                item.retry_count = 0
                item.error_kind = ""
                item.error_detail = ""
                marked.append(item)
        for item in marked:
            self._persist(item)
            self._record_history(item, "success")
        if marked:
            self._schedule_notify()

    def _schedule_notify(self) -> None:
        """Push a snapshot from sync (thread-pool) code via the captured loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._notify()))

    def clear_done(self) -> None:
        """Drop finished/cancelled items from memory **and** their DB rows.

        Every delete is scoped to ``(instance_id, workshop id)``: the old
        implementation deleted by workshop id alone, so clearing alpha's
        finished item silently deleted beta's pending row for the same mod.

        The DB sweep does not depend on the in-memory list. ``_load_from_db``
        only restores pending/downloading rows, so a done/cancelled row
        persisted by an earlier session is never in ``items``; the previous
        implementation derived the instance set from memory and therefore
        could not clear it after a restart (REV-015).
        """
        with self._items_lock:
            done = [i for i in self.items if i.status in ("done", "cancelled")]
            self.items = [i for i in self.items if i.status not in ("done", "cancelled")]
            for item in done:
                # Lifecycle end: no checkpoint will consume these markers.
                self._cancelled.discard((self._item_instance(item), item.id))
        for item in done:
            self._db_delete(item.id, self._item_instance(item))
        # Delete every finished row by (instance_id, status), not only the
        # instances currently represented in memory.
        self._db_clear_done()

    def on_update(self, cb: Callable) -> None:
        self._callbacks.append(cb)

    async def _notify(self) -> None:
        snapshot = self.snapshot()
        for cb in self._callbacks:
            with contextlib.suppress(Exception):
                await cb(snapshot)

    def snapshot(self) -> list[dict]:
        with self._items_lock:
            items = list(self.items)
        return [
            {
                "id": i.id,
                "name": i.name,
                "instance_id": i.instance_id,
                "status": i.status,
                "progress": i.progress,
                "msg": i.msg,
                "downloaded": i.downloaded,
                "total": i.total,
                "speed_bps": i.speed_bps,
                "error_kind": i.error_kind,
                "error_detail": i.error_detail,
            }
            for i in items
        ]

    async def start(self, config: Config, force: bool = False) -> None:
        """Start (or resume) draining the queue.

        Uses a single persistent worker task so that items added *while* the
        queue is already running are picked up too — the old implementation
        returned early when ``_running`` was True, silently dropping any
        pending items added after the first ``start()`` call.

        ``force=True`` (the one-click update path) marks every *pending* item
        as an update. Force is stored per item, not on the queue, so a later
        ``start(force=False)`` (队列面板 开始) can neither strip an update's
        force nor leak force onto unrelated installs (DL-11).
        """
        async with self._lock:
            self._config = config
            # Derived per-instance configs may be stale if the instance table
            # or the flat settings changed since the last start().
            self._instance_configs.clear()
            if force:
                with self._items_lock:
                    upgraded = [i for i in self.items if i.status == "pending" and not i.force]
                    for item in upgraded:
                        item.force = True
                for item in upgraded:
                    self._persist(item)
            self._loop = asyncio.get_running_loop()
            if self._worker is None or self._worker.done():
                self._worker = asyncio.create_task(self._worker_loop())
            self._wake.set()

    def stop(self) -> None:
        """Cancel the persistent worker and every in-flight batch."""
        worker = self._worker
        if worker is not None and not worker.done():
            worker.cancel()
        # Abort in-flight parallel downloads too: cancelling the asyncio task
        # does not stop the worker thread, but the C# process observes this
        # event and exits (cleanup happens in the parallel branch's finally).
        for event in list(self._parallel_cancel.values()):
            event.set()
        for task in list(self._active):
            task.cancel()

    async def wait_stopped(self, timeout: float = 3.0) -> None:
        """Await the worker task after stop(), bounding the shutdown wait.

        The in-flight SteamCMD download runs in a thread and may outlive the
        event loop; we only need the worker task itself to finish so it stops
        draining and writing to the DB before close_db().
        """
        worker = self._worker
        if worker is None or worker.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)
        except TimeoutError:
            _log.warning("队列 worker 在 %ss 内未停止", timeout)
        except asyncio.CancelledError:
            # stop() cancels the worker; awaiting that cancelled task re-raises
            # its CancelledError here. Swallow it — shutdown must proceed to
            # close_db() — but only when the cancellation is the worker's: if
            # *this* coroutine is being cancelled (caller/loop teardown), the
            # signal has to keep propagating.
            current = asyncio.current_task()
            if (current is not None and current.cancelling()) or not worker.cancelled():
                raise
            _log.debug("队列 worker 已停止（任务已被取消）")

    async def _worker_loop(self) -> None:
        """Drain pending items forever until the queue is empty and idle.

        Items are consumed in batches: up to BATCH_SIZE pending ids are
        handed to download_batch(), which downloads them in ONE SteamCMD
        process (one login) instead of starting a process per mod. Up to
        MAX_CONCURRENT batches run concurrently (each as its own task), so
        the worker keeps pulling items while a batch is downloading. The
        actual SteamCMD execution is still serialized by the global run lock
        in steamcmd.py; the concurrency here covers probe/install/fallback
        work around it and keeps the queue contract truthful.
        """
        self._running = True
        try:
            while True:
                # Reap finished batch tasks before scheduling more.
                self._active = {t for t in self._active if not t.done()}

                if self._paused:
                    # P2-1: pause = stop taking new batches. Pending items stay
                    # in `items` untouched; in-flight batches finish normally.
                    # Wait for resume()/add() to wake us.
                    self._wake.clear()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout=30)
                    continue

                # Grab the next pending batch. One batch never mixes:
                #  * force values — download_batch applies a single force flag
                #    to the whole SteamCMD invocation (a forced install would
                #    replace an installed copy the user never asked to update);
                #  * instances — each item resolves its own mods directory and
                #    SteamCMD root, so mixing would download into the wrong
                #    installation.
                # Ids already handed to an in-flight batch are still 'pending'
                # for a moment (their task may be waiting on the semaphore), so
                # they must be excluded explicitly to avoid double-booking.
                # With the parallel engine the whole group goes in one batch
                # (the C# process caps total connections itself, so BATCH_SIZE
                # no longer applies).
                config = self._config
                use_parallel = config is not None and self._parallel_exe(config) is not None
                batch: list[QueueItem] = []
                with self._items_lock:
                    base_iid = config.active_instance if config is not None else ""
                    pending = [
                        i
                        for i in self.items
                        if i.status == "pending"
                        and ((i.instance_id or base_iid), i.id) not in self._scheduled
                    ]
                    if pending:
                        first = pending[0]
                        first_iid = first.instance_id or base_iid
                        group = [
                            i
                            for i in pending
                            if i.force == first.force and (i.instance_id or base_iid) == first_iid
                        ]
                        batch = group if use_parallel else group[:BATCH_SIZE]
                if self._paused:
                    # pause() raced with the batch selection — leave the items
                    # pending and fall back to the wait at the top.
                    continue
                if not batch:
                    if self._active:
                        # Still draining in-flight batches: wait for one to
                        # finish, then look for ids it re-queued (collection
                        # children / dependencies).
                        await asyncio.wait(self._active, return_when=asyncio.FIRST_COMPLETED)
                        continue
                    # Nothing to do — wait for a wake-up (new item or start()).
                    # A drain episode just ended: the next one may re-expand
                    # ids the previous one already handled.
                    self._expanded.clear()
                    self._wake.clear()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout=30)
                    # Re-check after wake or timeout.
                    continue

                # start() always sets _config before waking the worker, so it
                # is never None here; guard anyway to satisfy the type checker.
                if config is None:
                    continue

                batch_iid = self._item_instance(batch[0])
                base_cfg = self._config
                if (
                    base_cfg is not None
                    and batch_iid != base_cfg.active_instance
                    and base_cfg.get_instance(batch_iid) is None
                ):
                    # Fail closed: the owning instance was deleted while these
                    # rows were pending. Downloading into the active instance
                    # instead would silently write to the wrong installation.
                    _log.error(
                        "队列批次引用了不存在的实例 %s，标记失败: %s",
                        batch_iid,
                        [i.id for i in batch],
                    )
                    for item in batch:
                        item.status = "failed"
                        item.progress = 0
                        item.msg = f"实例不存在: {batch_iid}"
                        item.error_kind = ErrorKind.UNKNOWN
                        item.error_detail = batch_iid
                        self._persist(item)
                        self._record_history(item, "failed")
                    await self._notify()
                    continue

                batch_cfg = self._config_for(batch_iid)
                # The parallel engine runs at most ONE batch at a time (the C#
                # process already fans out max_total_connections); SteamCMD
                # keeps the historical MAX_CONCURRENT batches.
                max_active = 1 if self._parallel_exe(batch_cfg) is not None else MAX_CONCURRENT
                if len(self._active) >= max_active:
                    # Concurrency budget full — wait for a slot to free up.
                    await asyncio.wait(self._active, return_when=asyncio.FIRST_COMPLETED)
                    continue

                keys = frozenset((batch_iid, i.id) for i in batch)
                self._scheduled.update(keys)
                task = asyncio.create_task(self._run_batch(batch_cfg, batch, batch[0].force))

                def _release(
                    _task: asyncio.Task[None], booked: frozenset[tuple[str, str]] = keys
                ) -> None:
                    self._scheduled.difference_update(booked)

                task.add_done_callback(_release)
                self._active.add(task)
        finally:
            self._running = False
            tasks = list(self._active)
            self._active.clear()
            for task in tasks:
                task.cancel()
            if tasks:
                # Never let teardown of the batch tasks mask the worker's own
                # cancellation; the downloads run in threads and may outlive
                # the loop exactly like before DL-7.
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.gather(*tasks, return_exceptions=True)
            await self._notify()

    async def _run_batch(self, config: Config, batch: list[QueueItem], force: bool) -> None:
        """Run one batch task, rescuing its items if it crashes (DL-3)."""
        try:
            await self._process_batch(config, batch, force)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a crash must never kill the worker
            _log.exception("队列 worker 处理批次异常: %s", [i.id for i in batch])
            with self._items_lock:
                for item in batch:
                    # Rescue items already flipped to 'downloading' too: the
                    # batch selector only ever picks 'pending', so leaving them
                    # downloading strands them exactly like a persisted
                    # residue (DL-3).
                    if item.status in ("pending", "downloading"):
                        item.status = "failed"
                        item.progress = 0
                        item.retry_count = 0
                        item.msg = f"下载异常: {e}"
                        item.error_kind = ErrorKind.UNKNOWN
                        item.error_detail = str(e)
                        self._cancelled.discard(self._cancel_key(item))
            for item in batch:
                self._persist(item)
            await self._notify()

    async def _process_batch(self, config: Config, batch: list[QueueItem], force: bool) -> None:
        """Download one batch of items through the selected engine.

        ``download_engine`` decides: ``auto``/``parallel`` hand the batch to
        the parallel engine (failed ids fall back to SteamCMD), ``steamcmd``
        (or a missing parallel exe) uses one SteamCMD batch. The batch belongs
        to exactly one instance (the worker groups by instance); *config* is
        that instance's derived Config.
        """
        iid = self._item_instance(batch[0]) if batch else config.active_instance
        async with self._semaphore:
            # Per-item force is the source of truth: start() and the worker
            # pass one value for the batch, but an item queued by the ⬇更新
            # button carries its own force=True (DL-12) and must not be
            # downgraded by a later plain 开始 (DL-11).
            force = force or any(i.force for i in batch)

            # Items cancelled while this batch waited for a slot stay cancelled;
            # items removed from the queue are no longer ours to process. This
            # is the checkpoint for the "waiting for the global SteamCMD lock"
            # phase: it runs after the semaphore slot is acquired.
            live: list[QueueItem] = []
            for item in batch:
                with self._items_lock:
                    if not any(i is item for i in self.items):
                        continue  # removed while the batch was being scheduled
                    cancelled = (iid, item.id) in self._cancelled
                    if cancelled:
                        self._cancelled.discard((iid, item.id))
                if cancelled:
                    item.status = "cancelled"
                    item.msg = "已取消"
                    item.retry_count = 0
                    self._persist(item)
                    # No batch will see this id — do not leave a SteamCMD
                    # cancel request that could hit a later download.
                    self._forget_steamcmd_cancel(iid, item.id)
                    continue
                item.status = "downloading"
                item.progress = 0.1
                item.msg = "下载中..."
                self._persist(item)
                live.append(item)
            if live:
                await self._notify()
            if not live:
                return

            # Check already installed (skip unless force)
            ids = [i.id for i in live]
            remaining: list[QueueItem] = []
            for item in live:
                existing = _find_existing(config.mods_dir, item.id, instance_id=iid)
                if existing and not force:
                    item.status = "done"
                    item.progress = 1.0
                    item.name = existing.name
                    item.msg = "已安装"
                    self._persist(item)
                else:
                    if existing and force:
                        item.name = existing.name
                    remaining.append(item)
            if remaining:
                await self._notify()
            live = remaining
            if not live:
                return

            # Cancellation checkpoint after the probe/scan phase: the
            # installed-mod lookup above can take a while on a large mods
            # directory, and a cancel that arrived meanwhile must not be handed
            # to SteamCMD and only discovered after the download finished.
            still_wanted: list[QueueItem] = []
            for item in live:
                with self._items_lock:
                    cancelled = (iid, item.id) in self._cancelled
                    if cancelled:
                        self._cancelled.discard((iid, item.id))
                if cancelled:
                    item.status = "cancelled"
                    item.progress = 0
                    item.msg = "已取消"
                    item.retry_count = 0
                    item.error_kind = ""
                    item.error_detail = ""
                    self._persist(item)
                    self._forget_steamcmd_cancel(iid, item.id)
                    continue
                still_wanted.append(item)
            if len(still_wanted) != len(live):
                await self._notify()
            live = still_wanted
            if not live:
                return

            ids = [i.id for i in live]
            # Mark these ids as dispatched for this drain episode so an extra
            # that points back at one of them cannot requeue it forever.
            self._expanded.update((iid, mid) for mid in ids)
            # Live progress from the SteamCMD reader thread: update each
            # item's byte counters + speed, and push a throttled WS snapshot.
            speed_samples: dict[str, tuple[float, float]] = {}
            last_push = [0.0]

            def _progress(mod_id: str, percent: float, downloaded: float, total: float) -> None:
                item = next((i for i in live if i.id == mod_id), None)
                if item is None:
                    return
                item.progress = min(0.95, percent / 100.0)  # keep 5% for install
                item.downloaded = downloaded
                item.total = total
                now = time.monotonic()
                prev = speed_samples.get(mod_id)
                if prev is not None and now - prev[0] >= 0.5:
                    dt = now - prev[0]
                    item.speed_bps = max(0.0, (downloaded - prev[1]) / dt)
                    speed_samples[mod_id] = (now, downloaded)
                else:
                    speed_samples[mod_id] = (now, downloaded)
                item.msg = f"下载中 {percent:.1f}%"
                # Throttle WebSocket pushes to ~1/s — SteamCMD emits progress
                # lines several times per second.
                if now - last_push[0] >= 1.0:
                    last_push[0] = now
                    loop = self._loop
                    if loop is not None:
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._notify()))

            # Download (blocking — runs in a thread). The parallel engine is
            # preferred when enabled and its exe resolves; otherwise (or when
            # ids fail there) the historical SteamCMD batch runs.
            extra: list[str] = []
            parallel_exe = self._parallel_exe(config)
            if parallel_exe is not None:
                await self._parallel_download_batch(config, iid, live, force, _progress, extra)
            else:
                if config.download_engine != "steamcmd":
                    self._append_event("warn", "download", "未找到并行下载器，已回退 SteamCMD", "")
                # Collection children / new dependencies come back via
                # extra_out and are re-queued below, so they flow through the
                # same batch pipeline.
                ok = await asyncio.to_thread(
                    download_batch,
                    config,
                    ids,
                    force=force,
                    extra_out=extra,
                    progress_cb=_progress,
                    allow_parallel=False,
                )
                self._apply_steamcmd_outcomes(config, iid, live, ok)
                await self._notify()

            # Re-queue collection children / missing dependencies — but only
            # once per drain episode. Without this, a collection that (directly
            # or transitively) contains itself makes the queue expand and
            # re-download the same mods forever.
            if extra:
                fresh_extra = [
                    eid for eid in dict.fromkeys(extra) if (iid, eid) not in self._expanded
                ]
                self._expanded.update((iid, eid) for eid in fresh_extra)
                if fresh_extra:
                    # Children/dependencies belong to the same instance as the
                    # collection that discovered them, not to whichever
                    # instance happens to be active by then. They also inherit
                    # the batch's update intent: a forced re-sort/update of a
                    # collection must replace the children that are already
                    # installed, not silently skip them (REV-002).
                    self.add(fresh_extra, force=force, instance_id=iid)

    def _mark_done(self, item: QueueItem, config: Config, iid: str) -> None:
        """Settle *item* as a successful install (shared by both engines)."""
        final = _find_existing(config.mods_dir, item.id, instance_id=iid)
        item.status = "done"
        item.progress = 1.0
        item.name = final.name if final else item.id
        item.msg = "完成"
        item.retry_count = 0
        item.error_kind = ""
        item.error_detail = ""
        self._persist(item)
        self._record_history(item, "success")

    def _apply_steamcmd_outcomes(
        self,
        config: Config,
        iid: str,
        items: list[QueueItem],
        ok: dict[str, bool],
    ) -> None:
        """Apply one SteamCMD batch result to *items*.

        Shared by the pure SteamCMD path and the parallel fallback so both
        handle user cancels, cancelled siblings, success and failure alike.
        """
        # BatchResult carries a DownloadOutcome per id; older/plain-dict
        # doubles simply have none and fall back to a generic reason.
        outcome_map = getattr(ok, "outcomes", None) or {}

        for item in items:
            # Cancelled while the batch was in flight — keep cancelled.
            with self._items_lock:
                cancelled = (iid, item.id) in self._cancelled
                if cancelled:
                    self._cancelled.discard((iid, item.id))
            if cancelled:
                item.status = "cancelled"
                item.msg = "已取消"
                item.retry_count = 0
                item.error_kind = ""
                item.error_detail = ""
                self._persist(item)
                continue
            outcome = outcome_map.get(item.id)
            if (
                not ok.get(item.id)
                and outcome is not None
                and outcome.error_kind == ErrorKind.CANCELLED
            ):
                # P1-1: this is a *sibling* of the cancelled item, not the
                # user's target. SteamCMD had not finished it, so queue it
                # again instead of failing it. The bounded retry_count keeps
                # a cancel-happy user from looping forever.
                item.retry_count += 1
                item.progress = 0
                item.error_kind = ""
                item.error_detail = ""
                if item.retry_count > MAX_INTERRUPT_RETRIES:
                    item.status = "failed"
                    item.msg = "同批取消后重试仍未完成"
                    item.error_kind = ErrorKind.CANCELLED
                    item.error_detail = outcome.error_detail
                    self._persist(item)
                    self._record_history(item, "failed")
                else:
                    item.status = "pending"
                    item.msg = "同批取消，已重新排队"
                    self._persist(item)
                continue
            if ok.get(item.id):
                self._mark_done(item, config, iid)
            else:
                kind = (outcome.error_kind if outcome is not None else "") or ErrorKind.UNKNOWN
                detail = (outcome.error_detail if outcome is not None else "") or ""
                item.status = "failed"
                item.progress = 0
                item.msg = explain_outcome(kind)
                item.error_kind = kind
                item.error_detail = detail
                item.retry_count = 0
                self._persist(item)
                self._record_history(item, "failed")

    async def _parallel_download_batch(
        self,
        config: Config,
        iid: str,
        live: list[QueueItem],
        force: bool,
        progress_cb: Callable[[str, float, float, float], None],
        extra: list[str],
    ) -> None:
        """Run one batch through the parallel engine, falling back failed ids.

        *live* are items already flipped to ``downloading``. Per-id outcomes:
        cancelled → ``cancelled`` (never handed to the fallback); conflict →
        ``conflict_pending`` (staging kept, no history row); ok → ``done``;
        anything else is handed to :func:`download_batch` (SteamCMD, which
        itself falls back to Skymods) in one batch.
        """
        wanted: list[QueueItem] = []
        for item in live:
            with self._items_lock:
                cancelled = (iid, item.id) in self._cancelled
                if cancelled:
                    self._cancelled.discard((iid, item.id))
            if cancelled:
                item.status = "cancelled"
                item.progress = 0.0
                item.msg = "已取消"
                item.retry_count = 0
                item.error_kind = ""
                item.error_detail = ""
                self._persist(item)
                self._forget_steamcmd_cancel(iid, item.id)
                continue
            wanted.append(item)
        if len(wanted) != len(live):
            await self._notify()
        if not wanted:
            return

        keys = [(iid, item.id) for item in wanted]
        cancel_event = threading.Event()
        with self._items_lock:
            for key in keys:
                self._parallel_cancel[key] = cancel_event
            # A cancel that landed between the pre-check above and this
            # registration must not be lost: mirror the marker into the event.
            if any(key in self._cancelled for key in keys):
                cancel_event.set()
        try:
            outcomes = await asyncio.to_thread(
                parallel_downloader.run_parallel,
                config,
                [item.id for item in wanted],
                force=force,
                progress_cb=progress_cb,
                instance_id=iid,
                cancel_event=cancel_event,
            )
        finally:
            with self._items_lock:
                for key in keys:
                    if self._parallel_cancel.get(key) is cancel_event:
                        del self._parallel_cancel[key]

        failed_ids: list[str] = []
        for item in wanted:
            with self._items_lock:
                cancelled = (iid, item.id) in self._cancelled
                if cancelled:
                    self._cancelled.discard((iid, item.id))
            outcome = outcomes.get(item.id)
            if cancelled or (outcome is not None and outcome.cancelled):
                item.status = "cancelled"
                item.progress = 0.0
                item.msg = "已取消"
                item.retry_count = 0
                item.error_kind = ""
                item.error_detail = ""
                self._persist(item)
                continue
            if outcome is None:
                failed_ids.append(item.id)
                continue
            if outcome.conflict_id is not None:
                # The staged version waits for per-file approval: no install,
                # no history row, no fallback.
                item.status = "conflict_pending"
                item.progress = 0.0
                item.msg = "存在本地修改冲突，等待确认"
                item.retry_count = 0
                item.error_kind = ""
                item.error_detail = ""
                self._persist(item)
                continue
            if outcome.ok:
                self._mark_done(item, config, iid)
                continue
            failed_ids.append(item.id)
        await self._notify()

        if failed_ids:
            self._append_event(
                "warn",
                "download",
                f"并行下载失败，回退 SteamCMD（{len(failed_ids)} 个 Mod）",
                "",
            )
            failed_set = set(failed_ids)
            fallback = [item for item in wanted if item.id in failed_set]
            ok = await asyncio.to_thread(
                download_batch,
                config,
                failed_ids,
                force=force,
                extra_out=extra,
                progress_cb=progress_cb,
                allow_parallel=False,
            )
            self._apply_steamcmd_outcomes(config, iid, fallback, ok)
            await self._notify()

    # ── persistence helpers ──────────────────────────────────────

    def _persist(self, item: QueueItem) -> None:
        """Write queue item state (and its scheduler flags) to SQLite."""
        try:
            from rwmod.database import queue_upsert

            queue_upsert(
                item.id,
                instance_id=item.instance_id or None,
                name=item.name,
                status=item.status,
                progress=item.progress,
                msg=item.msg,
                force=item.force,
                retry_count=item.retry_count,
            )
        except Exception:
            pass  # DB unavailable — gracefully degrade

    def _record_history(self, item: QueueItem, status: str) -> None:
        """Append a settled queue download to download_history (E2E-5).

        Only the /api/download routes used to record history, so downloads
        made through the queue (including one-click update) never appeared in
        /api/history or the dashboard activity stream.
        """
        try:
            from rwmod.database import record_download

            record_download(
                item.id,
                status,
                mod_name=item.name,
                msg=item.msg,
                instance_id=item.instance_id or None,
            )
        except Exception:
            pass  # history is best-effort, like _persist

    def _db_delete(self, workshop_id: str, instance_id: str | None = None) -> None:
        try:
            from rwmod.database import queue_delete

            queue_delete(workshop_id, instance_id=instance_id)
        except Exception:
            pass

    def _discard_pending_conflict(self, instance_id: str, workshop_id: str) -> None:
        """Drop a removed conflict's pending row + staging (best effort)."""
        try:
            parallel_downloader.discard_pending_conflicts(instance_id, workshop_id)
        except Exception:  # noqa: BLE001 — cleanup is best-effort, like _db_delete
            _log.debug("清理已移除队列项的待确认冲突失败: %s", workshop_id, exc_info=True)

    def _db_clear_done(self, instance_id: str | None = None) -> None:
        try:
            from rwmod.database import queue_clear_done

            queue_clear_done(instance_id)
        except Exception:
            pass

    def _load_from_db(self) -> None:
        """Load pending/downloading/conflict_pending items from SQLite (startup).

        A persisted ``downloading`` row means the process died mid-download.
        Downloads are re-entrant, so it is requeued as ``pending`` — otherwise
        it is stranded forever: the worker only drains pending items and
        ``add()`` dedupes against downloading, so no later update run could
        ever reschedule it (DL-4). A ``conflict_pending`` row is kept as is:
        it waits for user approval, not for the worker.

        Each recovery increments ``retry_count``; after
        ``MAX_INTERRUPT_RETRIES`` consecutive interruptions the item fails
        instead of being requeued again, so a download that reliably kills the
        process cannot loop forever.
        """
        try:
            from rwmod.database import queue_load_pending

            rows = queue_load_pending()
            recovered: list[QueueItem] = []
            with self._items_lock:
                for row in rows:
                    status = str(row["status"])
                    retry_count = int(row.get("retry_count") or 0)
                    progress = row.get("progress", 0.0)
                    msg = row.get("msg", "")
                    changed = False
                    if status == "downloading":
                        changed = True
                        if retry_count >= MAX_INTERRUPT_RETRIES:
                            status = "failed"
                            progress = 0.0
                            msg = "下载中断，重试后仍未完成"
                        else:
                            status = "pending"
                            progress = 0.0
                            retry_count += 1
                            msg = "上次下载被中断，已重新排队"
                    item = QueueItem(
                        id=row["workshop_id"],
                        name=row.get("name", ""),
                        # Wave 6b: restart recovery keeps the owner so the
                        # resumed download targets the same installation.
                        instance_id=str(row.get("instance_id") or ""),
                        status=status,
                        progress=progress,
                        msg=msg,
                        force=bool(row.get("force") or False),
                        retry_count=retry_count,
                    )
                    self.items.append(item)
                    if changed:
                        recovered.append(item)
            for item in recovered:
                # Persist the recovery so a second death before the worker
                # picks the item up still observes the incremented retry count.
                self._persist(item)
        except Exception:
            pass  # DB unavailable, start empty


# Singleton
_queue: DownloadQueue | None = None


def get_queue() -> DownloadQueue:
    global _queue
    if _queue is None:
        _queue = DownloadQueue()
        # Restore pending items from previous session
        _queue._load_from_db()
    return _queue
