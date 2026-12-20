"""Auto-update manager — encapsulates background check + manual trigger state."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from rwmod.config import Config

_log = logging.getLogger(__name__)


class AutoUpdateManager:
    """Manages background update polling and manual check trigger.
    Replaces the 4 module-level globals previously scattered in server.py.
    """

    def __init__(self, interval_hours: int = 24) -> None:
        self._interval: int = interval_hours
        self._check_result: list[dict] = []
        self._running: bool = False
        self._bg_task: asyncio.Task[None] | None = None
        self._on_update: list[Callable[[list[dict]], None]] = []
        #: Why the most recent check failed ("" after a successful check).
        #: A failed check must never look like "no updates available".
        self._last_error: str = ""

    def on_update(self, callback: Callable[[list[dict]], None]) -> None:
        """Register a callback invoked when new updates are discovered."""
        self._on_update.append(callback)

    def _notify(self, updates: list[dict]) -> None:
        for cb in list(self._on_update):
            try:
                cb(updates)
            except Exception:  # noqa: BLE001 — a bad callback must not break the loop
                _log.warning("更新通知回调失败: %s", cb)

    # ── public API ─────────────────────────────────────────────────

    @property
    def last_result(self) -> list[dict]:
        return list(self._check_result)

    def clear_result(self) -> None:
        self._check_result.clear()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str:
        """Reason the most recent update check failed, or "" when it succeeded."""
        return self._last_error

    async def start_background(self) -> None:
        if self._bg_task is None or self._bg_task.done():
            self._bg_task = asyncio.create_task(self._loop())

    async def stop_background(self) -> None:
        if self._bg_task and not self._bg_task.done():
            self._bg_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._bg_task

    async def run_check(self) -> dict:
        """Manually trigger an update check and queue outdated mods."""
        if self._running:
            return {"ok": False, "msg": "已在运行中"}

        self._running = True
        self._last_error = ""
        try:
            cfg = Config.load()
            from rwmod.workshop import check_mod_updates

            result = await asyncio.to_thread(check_mod_updates, str(cfg.mods_dir))
            if result["partial"]:
                _log.warning(
                    "更新检查部分失败：%d/%d 批未取到，结果可能不完整",
                    result["failed_batches"],
                    result["total_batches"],
                )
            updates = result["updates"]

            self._check_result.clear()
            self._check_result.extend(updates)

            # Locked mods are skipped by the one-click update only; an explicit
            # single-mod update (queue.add / action-update-one) is untouched.
            locked = set(getattr(cfg, "locked_mods", []) or [])
            outdated_ids = [u["workshop_id"] for u in updates if u["workshop_id"] not in locked]
            skipped_locked = len(updates) - len(outdated_ids)
            if skipped_locked:
                self._append_event(
                    "info",
                    "update",
                    f"已跳过 {skipped_locked} 个锁定的 Mod",
                    "",
                )
            queued = 0
            if outdated_ids:
                from rwmod.queue import get_queue

                queue = get_queue()
                # add() dedupes ids that are already queued (including ones the
                # startup recovery just requeued), so report what it actually
                # accepted instead of claiming the whole outdated list (DL-13).
                # Wave 6b: tag the items with the instance being updated, so
                # the worker downloads into that instance's mods directory.
                queued = len(queue.add(outdated_ids, instance_id=cfg.active_instance))
                # force=True: 更新场景必须覆盖现有 Mod，否则 _download_one 会跳过
                await queue.start(cfg, force=True)
                self._notify(updates)

            return {
                "checked": len(updates),
                "outdated": len(outdated_ids),
                "queued": queued,
            }

        except Exception as e:
            # Surface the failure instead of returning checked=0/outdated=0,
            # which the UI rendered as "everything is up to date".
            self._last_error = str(e) or type(e).__name__
            _log.error("更新检查失败: %s", self._last_error)
            raise

        finally:
            self._running = False

    # ── internal ───────────────────────────────────────────────────

    @staticmethod
    def _append_event(level: str, category: str, message: str, detail: str = "") -> None:
        """Best-effort console event append (DB hiccups must never fail a check)."""
        try:
            from rwmod.database import events_append

            events_append(level, category, message, detail)
        except Exception:  # noqa: BLE001 — event logging is auxiliary
            _log.debug("写入更新事件失败: %s", message, exc_info=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval * 3600)
            try:
                _log.info("后台更新检查开始...")
                cfg = Config.load()
                from rwmod.workshop import check_mod_updates

                result = await asyncio.to_thread(check_mod_updates, str(cfg.mods_dir))
                if result["partial"]:
                    _log.warning(
                        "更新检查部分失败：%d/%d 批未取到，结果可能不完整",
                        result["failed_batches"],
                        result["total_batches"],
                    )
                updates = result["updates"]
                if updates:
                    _log.info("发现 %s 个可用更新", len(updates))
                    self._check_result.clear()
                    self._check_result.extend(updates)
                    self._notify(updates)
                else:
                    _log.info("所有 Mod 均为最新")
                self._last_error = ""

            except Exception as e:
                # Keep the reason visible; a failed check is not "no updates".
                self._last_error = str(e) or type(e).__name__
                _log.error("后台更新检查失败: %s", self._last_error)
