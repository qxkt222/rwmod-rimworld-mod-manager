/**
 * Queue panel (FE-3) — download queue plus the update-check card that the
 * legacy panel mounted in the same page (docs/ui-redesign.md §6.1).
 *
 * State: `store/queue` (items + WS state + pause), `store/updates` (outdated list).
 * The queue itself is fed by the singleton WS bridge in `api/ws.ts`; REST
 * polling is the fallback there. This panel only renders the store and calls
 * its actions, so the legacy "double stream / stale badge" class of bugs
 * cannot come back.
 *
 * Anchors are canonical testids: `list-queue`, `item-queue-<id>`,
 * `action-queue-remove-<id>`, `action-queue-retry-<id>`, `action-queue-start`,
 * `action-queue-pause`, `action-queue-clear`, `action-check-updates`,
 * `action-update-all`, `list-update-results`, `item-update-<workshopId>`,
 * `action-changelog-toggle-<workshopId>`,
 * `status-changelog-full-<workshopId>`, `status-update-locked-<workshopId>`,
 * `dialog-update-preview`, `update-preview-item-<workshopId>` and, for v0.10
 * `conflict_pending` rows, `action-reopen-conflicts`. The legacy ids/classes
 * are gone.
 */
import { useCallback, useEffect, useState } from "react";

import { isConflict, toMessage } from "../api/client";
import type { AutoUpdateResult, QueueItem } from "../api/types";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { UpdatePreviewDialog, useAutoUpdateFlow } from "../components/UpdatePreview";
import { fmtBytes } from "../dom";
import { bump, useRefreshOn } from "../store/bus";
import { useConflictsStore } from "../store/conflicts";
import { useLocksStore } from "../store/locks";
import { useModsStore } from "../store/mods";
import { useQueueStore } from "../store/queue";
import { AUTO_UPDATE_CONFLICT_MESSAGE, useUpdatesStore } from "../store/updates";
import { notify } from "../store/ui";

const EMPTY_TEXT = "队列为空，去「搜索」或「下载」添加 Mod";
const MAX_ERROR_DETAIL = 200;
const CHANGELOG_PREVIEW = 200;

const BADGE_BY_STATUS: Record<string, string> = {
  pending: "badge--muted",
  downloading: "badge--info",
  done: "badge--success",
  failed: "badge--danger",
  cancelled: "badge--muted",
  conflict_pending: "badge--warn",
};

const STATUS_LABELS: Record<string, string> = {
  conflict_pending: "待确认",
};

const REMOVABLE = new Set(["pending", "downloading", "failed"]);

function fmtSpeed(bps: number): string {
  if (!bps || bps <= 0 || !Number.isFinite(bps)) return "";
  return `${fmtBytes(bps)}/s`;
}

interface QueueRowProps {
  item: QueueItem;
  onRemove: (id: string) => void;
  onRetry: (id: string) => void;
}

function QueueRow({ item, onRemove, onRetry }: QueueRowProps) {
  const status = item.status ?? "";
  const downloading = status === "downloading";
  const pct = Math.round((item.progress ?? 0) * 100);
  const speed = downloading ? fmtSpeed(item.speed_bps ?? 0) : "";
  const bytes =
    downloading && (item.downloaded ?? 0) > 0
      ? `${fmtBytes(item.downloaded ?? 0)} / ${fmtBytes(item.total ?? 0)}`
      : "";
  const detailBits = [speed, bytes].filter(Boolean).join(" · ");
  const errorDetail = (item.error_detail ?? "").trim().slice(0, MAX_ERROR_DETAIL);
  const conflictPending = status === "conflict_pending";
  const msg = item.msg || (conflictPending ? "本地文件有修改，等待确认" : "");

  return (
    <>
      <div className="list-row pa-queue-row" data-testid={`item-queue-${item.id}`}>
        <span className={`badge ${BADGE_BY_STATUS[status] ?? "badge--muted"}`}>
          {STATUS_LABELS[status] ?? status}
        </span>
        <span className="pa-queue-row__id mono muted">{item.id}</span>
        <span className="pa-queue-row__name">{item.name ?? ""}</span>
        <span className="pa-queue-row__msg muted" title={errorDetail || undefined}>
          {msg}
          {detailBits ? <span className="pa-queue-row__detail"> {detailBits}</span> : null}
        </span>
        {conflictPending ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-reopen-conflicts"
            title="重新打开冲突确认"
            onClick={() => void useConflictsStore.getState().openDialog()}
          >
            查看冲突
          </button>
        ) : null}
        {status === "failed" ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid={`action-queue-retry-${item.id}`}
            title="重新排队"
            onClick={() => onRetry(item.id)}
          >
            ↻
          </button>
        ) : null}
        {REMOVABLE.has(status) ? (
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid={`action-queue-remove-${item.id}`}
            title="从队列移除"
            onClick={() => onRemove(item.id)}
          >
            ✕
          </button>
        ) : null}
      </div>
      {downloading ? (
        <>
          <div className="pa-progress__track pa-queue-progress">
            <div className="pa-progress__fill" style={{ width: `${pct}%` }} />
          </div>
          <div className="pa-queue-meta muted">
            {pct}%{detailBits ? ` — ${detailBits}` : ""}
          </div>
        </>
      ) : null}
    </>
  );
}

function UpdateSection() {
  const outdated = useUpdatesStore((state) => state.outdated);
  const checkStatus = useUpdatesStore((state) => state.checkStatus);
  const checkError = useUpdatesStore((state) => state.error);
  const partial = useUpdatesStore((state) => state.partial);
  const failedBatches = useUpdatesStore((state) => state.failedBatches);
  const totalBatches = useUpdatesStore((state) => state.totalBatches);
  const lockedIds = useLocksStore((state) => state.lockedIds);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [allMessage, setAllMessage] = useState<string | null>(null);

  useEffect(() => {
    // Lock state drives the per-row 已锁定 badge; it is per instance, so
    // refresh on every mount of the panel.
    void useLocksStore
      .getState()
      .load()
      .catch(() => {
        /* badge stays hidden; the update flow still works */
      });
  }, []);

  const check = async () => {
    try {
      await useUpdatesStore.getState().check();
    } catch (error) {
      notify.error(`检查失败: ${toMessage(error)}`);
    }
  };

  const updateOne = async (id: string) => {
    try {
      await useQueueStore.getState().add([id], true);
      notify.success(`已加入队列并标记为更新: ${id}`);
    } catch (error) {
      notify.error(`失败: ${toMessage(error)}`);
    }
  };

  const onUpdateResult = useCallback((result: AutoUpdateResult) => {
    const queued = result.queued ?? 0;
    const outdatedCount = result.outdated ?? 0;
    const requeued = Math.max(0, outdatedCount - queued);
    notify.success(
      `已检查 ${result.checked ?? 0} 个 Mod：${queued} 个新加入队列，${requeued} 个已在队列中，开始下载`,
    );
    setAllMessage(
      `✅ 已开始处理 ${queued + requeued} 个待更新 Mod（新加入 ${queued} 个，队列中已有 ${requeued} 个）`,
    );
    bump("queue");
    bump("dashboard");
  }, []);

  const onUpdateError = useCallback((error: unknown) => {
    if (isConflict(error)) {
      notify.warn(AUTO_UPDATE_CONFLICT_MESSAGE);
      setAllMessage(AUTO_UPDATE_CONFLICT_MESSAGE);
      return;
    }
    setAllMessage(`全部更新失败: ${toMessage(error)}`);
    notify.error(`更新失败: ${toMessage(error)}`);
  }, []);

  const onUpdateEmpty = useCallback(() => {
    setAllMessage("所有 Mod 均为最新版本");
  }, []);

  // v0.10 update governance: preview first, confirm in the dialog, then run.
  const updateFlow = useAutoUpdateFlow({
    onResult: onUpdateResult,
    onError: onUpdateError,
    onEmpty: onUpdateEmpty,
  });

  return (
    <section className="pa-section">
      <div className="pa-section__head">
        <span className="section-title">更新检查</span>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-check-updates"
            disabled={checkStatus === "checking"}
            onClick={() => void check()}
          >
            {checkStatus === "checking" ? "⏳ 检查中..." : "检查更新"}
          </button>
          {outdated.length > 0 ? (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              data-testid="action-update-all"
              disabled={updateFlow.busy}
              onClick={() => void updateFlow.startPreview()}
            >
              {updateFlow.busy ? "⏳ 更新中..." : "⬇ 全部更新"}
            </button>
          ) : null}
        </div>
      </div>
      <div className="list" data-testid="list-update-results">
        {allMessage ? (
          <div
            className="pa-status-banner pa-status-banner--info"
            data-testid="status-update-all"
          >
            {allMessage}
          </div>
        ) : null}
        {partial ? (
          // Incomplete, not wrong: warn-coloured line, never the error state.
          <div
            className="pa-status-banner pa-status-banner--warn"
            data-testid="status-updates-partial"
            role="status"
          >
            {failedBatches}/{totalBatches} 批未取到，结果可能不完整
          </div>
        ) : null}
        {checkStatus === "checking" ? (
          <LoadingState message="正在检查更新..." testid="status-updates-loading" />
        ) : checkStatus === "error" ? (
          <ErrorState
            message={`检查失败: ${checkError ?? ""}`}
            onRetry={() => void check()}
            testid="status-updates-error"
          />
        ) : checkStatus === "idle" ? (
          <span className="muted">点击「检查更新」</span>
        ) : outdated.length === 0 ? (
          // A partial check cannot claim "everything is current" — the
          // missing batches may contain updates, so only the banner shows.
          partial ? null : (
            <span className="text-success" data-testid="status-updates-current">
              ✅ 所有 Mod 均为最新版本
            </span>
          )
        ) : (
          outdated.map((item, index) => {
            const desc = (item.file_description ?? "").trim();
            const preview = desc.slice(0, CHANGELOG_PREVIEW);
            const hasMore = desc.length > CHANGELOG_PREVIEW;
            const uid = `changelog-${index}`;
            const isExpanded = Boolean(expanded[uid]);
            const isLocked = lockedIds.includes(item.workshop_id);
            return (
              <div
                className={`list-row pa-update-row${isLocked ? " pa-update-row--locked" : ""}`}
                key={`${item.workshop_id}-${index}`}
                data-locked={isLocked ? "1" : "0"}
                data-testid={`item-update-${item.workshop_id}`}
              >
                <div className="pa-update-row__main">
                  <div className="pa-update-row__title">
                    <span className="pa-update-row__name">{item.name}</span>
                    <span className="badge badge--warn">可更新</span>
                    {isLocked ? (
                      <span
                        className="badge badge--muted"
                        data-testid={`status-update-locked-${item.workshop_id}`}
                      >
                        已锁定
                      </span>
                    ) : null}
                  </div>
                  <div className="pa-update-row__meta muted">
                    <span>{item.folder}</span>
                    <span>Workshop {item.workshop_id}</span>
                    {item.time_updated ? (
                      <span>
                        更新于 {new Date(item.time_updated * 1000).toLocaleDateString("zh-CN")}
                      </span>
                    ) : null}
                  </div>
                  {desc ? (
                    <div className="pa-changelog">
                      <div className="pa-changelog__preview muted" hidden={isExpanded}>
                        {preview}
                        {hasMore ? "..." : ""}
                      </div>
                      {hasMore ? (
                        <>
                          <div
                            className="pa-changelog__full"
                            data-testid={`status-changelog-full-${item.workshop_id}`}
                            hidden={!isExpanded}
                          >
                            {desc}
                          </div>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm pa-changelog__toggle"
                            data-testid={`action-changelog-toggle-${item.workshop_id}`}
                            onClick={() =>
                              setExpanded((state) => ({ ...state, [uid]: !state[uid] }))
                            }
                          >
                            {isExpanded ? "📖 收起" : "📖 展开全文"}
                          </button>
                        </>
                      ) : null}
                    </div>
                  ) : null}
                </div>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  data-testid={`action-update-one-${item.workshop_id}`}
                  onClick={() => void updateOne(item.workshop_id)}
                >
                  ⬇ 更新
                </button>
              </div>
            );
          })
        )}
      </div>
      <UpdatePreviewDialog
        preview={updateFlow.preview}
        open={updateFlow.open}
        busy={updateFlow.busy}
        onConfirm={() => void updateFlow.confirm()}
        onCancel={updateFlow.cancel}
      />
    </section>
  );
}

export function QueuePanel() {
  const items = useQueueStore((state) => state.items);
  const paused = useQueueStore((state) => state.paused);
  const status = useQueueStore((state) => state.status);
  const error = useQueueStore((state) => state.error);
  const wsState = useQueueStore((state) => state.wsState);
  const [starting, setStarting] = useState(false);

  const refreshQueue = useCallback(() => {
    void useQueueStore
      .getState()
      .refresh()
      .catch(() => {
        /* the store already holds the error — the panel renders it */
      });
  }, []);

  useEffect(() => {
    refreshQueue();
  }, [refreshQueue]);

  // Other panels (search/download/import) and the WS bridge invalidate the queue.
  useRefreshOn("queue", refreshQueue);
  useRefreshOn("updates", () => {
    void useUpdatesStore.getState().refreshStatus();
  });

  const handleStart = async () => {
    if (starting) return;
    setStarting(true);
    try {
      await useQueueStore.getState().start();
      // The queue runner changed the installed mod set.
      void useModsStore
        .getState()
        .load()
        .catch(() => {
          /* badges refresh on the next visit */
        });
      bump("mods");
      notify.success("队列完成");
    } catch (startError) {
      notify.error(`队列执行失败: ${toMessage(startError)}`);
    } finally {
      setStarting(false);
    }
  };

  const handlePause = async () => {
    try {
      if (paused) {
        await useQueueStore.getState().resume();
        notify.info("队列已恢复");
      } else {
        await useQueueStore.getState().pause();
        notify.warn("队列已暂停（当前批次完成后停止）");
      }
    } catch {
      notify.error("队列状态切换失败");
    }
  };

  const handleClear = async () => {
    try {
      await useQueueStore.getState().clear();
    } catch (clearError) {
      notify.error(`清空失败: ${toMessage(clearError)}`);
    }
  };

  const handleRemove = async (id: string) => {
    try {
      await useQueueStore.getState().remove(id);
    } catch (removeError) {
      notify.error(`移除失败: ${toMessage(removeError)}`);
    }
  };

  const handleRetry = async (id: string) => {
    try {
      await useQueueStore.getState().retry([id]);
      notify.info(`已重新排队: ${id}`);
    } catch (retryError) {
      notify.error(`重试失败: ${toMessage(retryError)}`);
    }
  };

  const wsHint =
    wsState === "connected"
      ? null
      : wsState === "connecting"
        ? "正在连接实时队列…"
        : "实时连接已断开，队列状态可能不是最新（每 5 秒自动重试）";

  return (
    <>
      <header className="panel__head">
        <h2 className="panel__title">
          下载队列
          <span className="panel__subtitle">
            {items.length > 0 ? `${items.length} 个任务` : "空闲"}
            {paused ? " · 已暂停" : ""}
          </span>
        </h2>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            data-testid="action-queue-start"
            disabled={starting}
            onClick={() => void handleStart()}
          >
            {starting ? "⏳ 处理中..." : "▶ 开始"}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-queue-pause"
            title={paused ? "继续处理队列" : "当前批次完成后暂停"}
            onClick={() => void handlePause()}
          >
            {paused ? "▶ 恢复" : "⏸ 暂停"}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-queue-clear"
            onClick={() => void handleClear()}
          >
            清空已完成
          </button>
        </div>
      </header>

      {wsHint ? (
        <div
          className="pa-status-banner pa-status-banner--warn"
          data-testid="status-queue-ws"
          role="status"
        >
          {wsHint}
        </div>
      ) : null}

      <div className="list" data-testid="list-queue">
        {status === "loading" && items.length === 0 ? (
          <LoadingState message="加载队列…" testid="status-queue-loading" />
        ) : status === "error" && items.length === 0 ? (
          <ErrorState
            message={error ?? "加载失败"}
            onRetry={() => void refreshQueue()}
            testid="status-queue-error"
          />
        ) : items.length === 0 ? (
          <EmptyState icon="📋" title={EMPTY_TEXT} testid="status-queue-empty" />
        ) : (
          items.map((item) => (
            <QueueRow
              key={item.id}
              item={item}
              onRemove={(id) => void handleRemove(id)}
              onRetry={(id) => void handleRetry(id)}
            />
          ))
        )}
      </div>

      <UpdateSection />
    </>
  );
}

export default QueuePanel;
