/**
 * History panel — download history, aggregate stats and the auto-update runner.
 *
 * Anchors are canonical testids: `list-history`, `status-history-stats`,
 * `action-history-refresh`, `action-history-clear`, `action-auto-update`,
 * `status-auto-update`. The legacy ids are gone.
 *
 * Auto-update state lives in the shared `updates` slice (FE-1); this panel
 * only mirrors its running flag into the legacy status line.
 */
import { useCallback, useEffect, useState } from "react";

import { isConflict, toMessage } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useRefreshOn } from "../store/bus";
import { useHistoryStore } from "../store/history";
import { notify } from "../store/ui";
import { AUTO_UPDATE_CONFLICT_MESSAGE, useUpdatesStore } from "../store/updates";

const STATUS_TONES: Record<string, string> = {
  success: "badge--success",
  failed: "badge--danger",
  skipped: "badge--muted",
  pending: "badge--warn",
};

const STATUS_LABELS: Record<string, string> = {
  success: "成功",
  failed: "失败",
  skipped: "跳过",
  pending: "等待",
};

export function HistoryPanel() {
  const items = useHistoryStore((state) => state.items);
  const stats = useHistoryStore((state) => state.stats);
  const status = useHistoryStore((state) => state.status);
  const error = useHistoryStore((state) => state.error);
  const load = useHistoryStore((state) => state.load);
  const clear = useHistoryStore((state) => state.clear);

  const refreshStatus = useUpdatesStore((state) => state.refreshStatus);
  const runAutoUpdate = useUpdatesStore((state) => state.runAutoUpdate);

  const [autoText, setAutoText] = useState("就绪");
  const [autoBusy, setAutoBusy] = useState(false);

  const refresh = useCallback(() => {
    void load().catch(() => {
      /* the store keeps the error for the ErrorState */
    });
  }, [load]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useRefreshOn("history", refresh);

  useEffect(() => {
    void refreshStatus().then(() => {
      const running = useUpdatesStore.getState().autoUpdateRunning;
      setAutoText(running ? "⏳ 检查中..." : "就绪");
    });
  }, [refreshStatus]);

  const onClear = async () => {
    try {
      await clear();
      notify.success("历史记录已清空");
    } catch (clearError) {
      notify.error(`清空失败: ${toMessage(clearError)}`);
    }
  };

  const onAutoUpdate = async () => {
    setAutoBusy(true);
    setAutoText("⏳ 正在检查...");
    try {
      const result = await runAutoUpdate();
      notify.success(`自动更新: ${result.outdated ?? 0} 个 Mod 已加入队列`);
      await refreshStatus();
      setAutoText(useUpdatesStore.getState().autoUpdateRunning ? "⏳ 检查中..." : "就绪");
    } catch (updateError) {
      if (isConflict(updateError)) {
        notify.info(AUTO_UPDATE_CONFLICT_MESSAGE);
        // A 409 means another runner owns the check — stay in "checking".
        await refreshStatus();
        setAutoText(useUpdatesStore.getState().autoUpdateRunning ? "⏳ 检查中..." : "就绪");
        return;
      }
      setAutoText(`失败: ${toMessage(updateError)}`);
      notify.error(`检查失败: ${toMessage(updateError)}`);
    } finally {
      setAutoBusy(false);
    }
  };

  const showEmpty = status !== "loading" && items.length === 0;

  return (
    <>
      <header className="panel__head">
        <div className="panel__title">
          下载历史
          <span className="panel__subtitle">{items.length} 条</span>
        </div>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-history-refresh"
            onClick={refresh}
          >
            刷新
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-history-clear"
            onClick={() => void onClear()}
          >
            清空历史
          </button>
        </div>
      </header>

      <div className="toolbar">
        <div className="history-stats" data-testid="status-history-stats">
          <span>
            总计 <b>{stats.total ?? 0}</b>
          </span>
          <span className="badge badge--success">成功 {stats.success ?? 0}</span>
          <span className="badge badge--danger">失败 {stats.failed ?? 0}</span>
        </div>
        <span className="toolbar__spacer" />
        <span className="muted toolbar__status" data-testid="status-auto-update">
          {autoText}
        </span>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          data-testid="action-auto-update"
          disabled={autoBusy}
          onClick={() => void onAutoUpdate()}
        >
          检查并更新
        </button>
      </div>

      <div className="list" data-testid="list-history">
        {status === "loading" && items.length === 0 ? (
          <LoadingState message="加载中..." testid="status-history-loading" />
        ) : status === "error" && items.length === 0 ? (
          <ErrorState
            message={error ?? "加载失败"}
            onRetry={refresh}
            testid="status-history-error"
          />
        ) : showEmpty ? (
          <EmptyState title="暂无下载记录" testid="status-history-empty" />
        ) : (
          items.map((item, index) => {
            const key = item.status ?? "";
            return (
              <div
                className="list-row history-row"
                key={`${item.id}-${item.workshop_id}-${index}`}
                data-testid={`item-history-${item.id ?? index}`}
              >
                <time className="row-time">{item.created_at}</time>
                <span className="list-row__main row-title history-row__main">
                  Workshop {item.workshop_id}
                  {item.mod_name ? ` — ${item.mod_name}` : ""}
                </span>
                {item.msg ? <span className="list-row__meta row-meta__msg">{item.msg}</span> : null}
                <span className={`badge ${STATUS_TONES[key] ?? "badge--muted"}`}>
                  {STATUS_LABELS[key] ?? item.status}
                </span>
              </div>
            );
          })
        )}
      </div>
    </>
  );
}

export default HistoryPanel;
