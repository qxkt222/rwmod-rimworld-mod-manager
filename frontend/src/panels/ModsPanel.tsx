/**
 * Mods panel — installed mods, health/compatibility badges, batch
 * enable/disable, the "only active" filter and collection export.
 *
 * Anchors are canonical testids: `status-mods-header`, `status-mod-count`,
 * `list-mods`, `item-mod-<packageId|folder>`, `field-mod-select-<packageId>`,
 * `field-mods-only-active`, `action-mods-select-all`, `action-mods-enable`,
 * `action-mods-disable`, `action-export-collection`, `action-collection-copy-ids`,
 * `action-collection-copy-markdown`, `action-collection-close` and (v0.10
 * update governance) `action-toggle-lock-<workshopId>` /
 * `status-mod-locked-<workshopId>`. The legacy ids/classes are gone.
 *
 * The sidebar's `status-sidebar-mods-count` badge is fed by the shared `mods`
 * slice, so this panel only renders the list and forwards mutations through
 * the store.
 */
import { useCallback, useEffect, useState } from "react";

import { apiRequest, toMessage } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useRefreshOn } from "../store/bus";
import { appendEvent } from "../store/events";
import { useLocksStore } from "../store/locks";
import { useModsStore } from "../store/mods";
import { notify } from "../store/ui";

type BadgeTone = "success" | "warn" | "danger" | "muted";

const HEALTH_BADGES: Record<string, { label: string; tone: BadgeTone }> = {
  maintained: { label: "活跃", tone: "success" },
  stale: { label: "停更", tone: "warn" },
  abandoned: { label: "废弃", tone: "danger" },
  removed: { label: "下架", tone: "muted" },
  unknown: { label: "未知", tone: "muted" },
};

interface CollectionExport {
  total: number;
  mods: { workshop_id: string; name: string; url: string }[];
  ids: string[];
  markdown: string;
}

export function ModsPanel() {
  const items = useModsStore((state) => state.items);
  const onlyActive = useModsStore((state) => state.onlyActive);
  const selectedIds = useModsStore((state) => state.selectedIds);
  const health = useModsStore((state) => state.health);
  const compat = useModsStore((state) => state.compat);
  const status = useModsStore((state) => state.status);
  const error = useModsStore((state) => state.error);
  const load = useModsStore((state) => state.load);
  const loadBadges = useModsStore((state) => state.loadBadges);
  const setOnlyActive = useModsStore((state) => state.setOnlyActive);
  const toggleSelected = useModsStore((state) => state.toggleSelected);
  const selectAll = useModsStore((state) => state.selectAll);
  const clearSelection = useModsStore((state) => state.clearSelection);
  const setActive = useModsStore((state) => state.setActive);
  const lockedIds = useLocksStore((state) => state.lockedIds);
  const lockPendingId = useLocksStore((state) => state.pendingId);

  const [exporting, setExporting] = useState(false);
  const [exportData, setExportData] = useState<CollectionExport | null>(null);

  const refresh = useCallback(() => {
    void load().catch(() => {
      /* the store keeps the error for the ErrorState */
    });
  }, [load]);

  const loadLocks = useCallback(() => {
    void useLocksStore
      .getState()
      .load()
      .catch(() => {
        /* lock state is non-fatal: rows simply show no lock mark */
      });
  }, []);

  useEffect(() => {
    refresh();
    void loadBadges();
    loadLocks();
  }, [refresh, loadBadges, loadLocks]);

  useRefreshOn("mods", refresh);
  // Instance switches (which change the per-instance lock list) bump `mods`.
  useRefreshOn("mods", loadLocks);

  const onToggleLock = async (workshopId: string) => {
    try {
      const next = await useLocksStore.getState().toggle(workshopId);
      if ((next.locked_ids ?? []).includes(workshopId)) {
        notify.success(`已锁定 ${workshopId}（不参与一键更新）`);
      } else {
        notify.success(`已解锁 ${workshopId}`);
      }
    } catch (lockError) {
      notify.error(`锁定失败: ${toMessage(lockError)}`);
    }
  };

  const visible = onlyActive ? items.filter((item) => item.active) : items;
  const allSelected =
    visible.length > 0 && visible.every((item) => selectedIds.includes(item.package_id));

  const toggleAll = () => {
    if (allSelected) clearSelection();
    else selectAll();
  };

  const applyActive = async (enable: boolean) => {
    if (selectedIds.length === 0) {
      notify.error("请先勾选要操作的 Mod");
      return;
    }
    try {
      await setActive(selectedIds, enable);
      notify.success(`${enable ? "启用" : "禁用"} ${selectedIds.length} 个 Mod`);
    } catch (applyError) {
      notify.error(`操作失败: ${toMessage(applyError)}`);
    }
  };

  const onExport = async () => {
    setExporting(true);
    try {
      // One-shot action with no shared state: the shared `mods` slice has no
      // export action and FE-2 may not edit it, so the request helper is used
      // directly (never raw `fetch`).
      const data = (await apiRequest("get", "/api/mods/export-collection")) as CollectionExport;
      setExportData(data);
      appendEvent("success", "system", `已生成 Steam 合集（${data.total} 个 Mod）`);
    } catch (exportError) {
      notify.error(`导出失败: ${toMessage(exportError)}`);
    } finally {
      setExporting(false);
    }
  };

  const copyText = async (text: string, successMessage: string) => {
    try {
      await navigator.clipboard.writeText(text);
      notify.success(successMessage);
    } catch {
      notify.error("复制失败");
    }
  };

  const incompatible = new Set(
    (compat?.groups?.incompatible ?? []).map((entry) => entry.folder),
  );
  const unknown = new Set((compat?.groups?.unknown ?? []).map((entry) => entry.folder));

  const renderBadges = (folder: string) => {
    const healthStatus = health[folder];
    const healthBadge = healthStatus ? HEALTH_BADGES[healthStatus] : undefined;
    return (
      <>
        {healthBadge ? (
          <span className={`badge badge--${healthBadge.tone}`}>{healthBadge.label}</span>
        ) : null}
        {incompatible.has(folder) ? (
          <span className="badge badge--danger">不兼容</span>
        ) : unknown.has(folder) ? (
          <span className="badge badge--muted">未知</span>
        ) : null}
      </>
    );
  };

  const showEmpty = status !== "loading" && items.length === 0;

  return (
    <>
      <header className="panel__head" data-testid="status-mods-header">
        <div className="panel__title">
          已安装 Mod
          {compat?.rimworld_version ? (
            <span className="panel__subtitle">
              RW {compat.rimworld_version} · {incompatible.size} 不兼容
            </span>
          ) : null}
        </div>
        <div className="panel__actions">
          <span className="muted panel__count" data-testid="status-mod-count">
            {items.length} 个
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-export-collection"
            disabled={exporting}
            onClick={() => void onExport()}
          >
            {exporting ? "生成中..." : "导出合集"}
          </button>
        </div>
      </header>

      <div className="toolbar">
        <label className="check-label">
          <input
            type="checkbox"
            data-testid="field-mods-only-active"
            checked={onlyActive}
            onChange={(event) => setOnlyActive(event.target.checked)}
          />
          仅看已启用
        </label>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          data-testid="action-mods-select-all"
          onClick={toggleAll}
        >
          全选
        </button>
        <span className="toolbar__spacer" />
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          data-testid="action-mods-disable"
          onClick={() => void applyActive(false)}
        >
          禁用
        </button>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          data-testid="action-mods-enable"
          onClick={() => void applyActive(true)}
        >
          启用
        </button>
      </div>

      <div className="list" data-testid="list-mods">
        {exportData ? (
          <div className="export" data-testid="status-collection-export">
            <div className="export__head">
              <span className="export__title">
                Steam 合集 · {exportData.total} 个 Mod
              </span>
              <div className="row-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  data-testid="action-collection-copy-ids"
                  onClick={() =>
                    void copyText(
                      exportData.ids.join(" "),
                      `已复制 ${exportData.ids.length} 个 Workshop ID`,
                    )
                  }
                >
                  复制 {exportData.ids.length} 个 ID
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  data-testid="action-collection-copy-markdown"
                  onClick={() => void copyText(exportData.markdown, "已复制 Markdown")}
                >
                  复制 Markdown
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  data-testid="action-collection-close"
                  onClick={() => setExportData(null)}
                >
                  关闭
                </button>
              </div>
            </div>
            <p className="muted export__hint">
              粘贴到 Steam 合集编辑器 → 添加项目 → 批量粘贴 Workshop ID
            </p>
            <pre className="code-block code-block--wrap">{exportData.ids.join(" ")}</pre>
            <div className="export__list">
              {exportData.mods.map((mod) => (
                <div className="export__row" key={mod.workshop_id}>
                  <a href={mod.url} target="_blank" rel="noreferrer">
                    {mod.name}
                  </a>
                  <span className="muted mono">{mod.workshop_id}</span>
                </div>
              ))}
            </div>
          </div>
        ) : status === "loading" && items.length === 0 ? (
          <LoadingState message="加载中..." testid="status-mods-loading" />
        ) : status === "error" && items.length === 0 ? (
          <ErrorState
            message={error ?? "加载失败"}
            onRetry={refresh}
            testid="status-mods-error"
          />
        ) : showEmpty ? (
          <EmptyState title="没有安装的 Mod" testid="status-mods-empty" />
        ) : visible.length === 0 ? (
          <EmptyState
            title="没有匹配的 Mod"
            message="当前筛选条件下没有 Mod"
            testid="status-mods-filtered"
          />
        ) : (
          visible.map((item) => {
            const isLocked = Boolean(item.workshop_id) && lockedIds.includes(item.workshop_id);
            return (
              <div
                className={`list-row mods-row${isLocked ? " mods-row--locked" : ""}`}
                key={item.package_id || item.folder}
                data-active={selectedIds.includes(item.package_id) ? "1" : "0"}
                data-enabled={item.active ? "1" : "0"}
                data-locked={isLocked ? "1" : "0"}
                data-testid={`item-mod-${item.package_id || item.folder}`}
              >
                <input
                  type="checkbox"
                  data-testid={`field-mod-select-${item.package_id || item.folder}`}
                  title="选中以批量启用/禁用"
                  aria-label={`选择 ${item.name || item.folder}`}
                  checked={selectedIds.includes(item.package_id)}
                  onChange={() => toggleSelected(item.package_id)}
                />
                <div className="list-row__main mods-row__main">
                  <span className="mods-row__name" title={item.name}>
                    {item.name}
                  </span>
                  {renderBadges(item.folder)}
                  {isLocked ? (
                    <span
                      className="badge badge--muted"
                      data-testid={`status-mod-locked-${item.workshop_id}`}
                    >
                      已锁定
                    </span>
                  ) : null}
                </div>
                <div className="list-row__meta mods-row__meta">
                  <span>{item.folder}</span>
                  {item.workshop_id ? <span>WS {item.workshop_id}</span> : null}
                  {item.package_id ? <span>{item.package_id}</span> : null}
                </div>
                {item.workshop_id ? (
                  <button
                    type="button"
                    className={`btn btn-ghost btn-sm mods-row__lock${isLocked ? " mods-row__lock--on" : ""}`}
                    data-testid={`action-toggle-lock-${item.workshop_id}`}
                    aria-pressed={isLocked}
                    aria-label={`${isLocked ? "解锁" : "锁定"} ${item.name || item.folder}`}
                    disabled={lockPendingId === item.workshop_id}
                    onClick={() => void onToggleLock(item.workshop_id)}
                  >
                    {isLocked ? "已锁定" : "锁定"}
                  </button>
                ) : null}
                <span className={`badge ${item.active ? "badge--success" : "badge--muted"}`}>
                  {item.active ? "已启用" : "未启用"}
                </span>
              </div>
            );
          })
        )}
      </div>
    </>
  );
}

export default ModsPanel;
