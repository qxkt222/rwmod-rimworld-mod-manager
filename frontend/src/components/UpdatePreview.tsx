/**
 * Shared one-click update flow (v0.10 update governance).
 *
 * `useAutoUpdateFlow()` fetches `GET /api/auto-update/preview` before any
 * update runs:
 *  - no updates  → success toast「所有 Mod 均为最新版本」, nothing queued;
 *  - updates     → opens `UpdatePreviewDialog` (`dialog-update-preview`);
 *  - confirm     → `POST /api/auto-update/run` (only then does anything run);
 *  - cancel      → closes the dialog without any request.
 *
 * `UpdatePreviewDialog` lists the would-be updates with locked rows greyed out
 * and marked「已锁定，不参与一键更新」. DashboardPanel and QueuePanel both use
 * this hook/component so the two entry points cannot drift apart.
 */
import { useCallback, useState, type ReactNode } from "react";

import type { AutoUpdateResult, UpdatePreviewItem, UpdatePreviewResponse } from "../api/types";
import { useUpdatesStore } from "../store/updates";
import { notify } from "../store/ui";
import { ConfirmDialog } from "./ConfirmDialog";

export interface AutoUpdateFlowOptions {
  /** Called after `POST /api/auto-update/run` answered 200. */
  onResult: (result: AutoUpdateResult) => void | Promise<void>;
  /** Called when preview or run failed (including 409 conflicts). */
  onError: (error: unknown) => void;
  /** Called when the preview found nothing to update (after the toast). */
  onEmpty?: () => void;
}

export interface AutoUpdateFlow {
  preview: UpdatePreviewResponse | null;
  /** True while the preview dialog is open. */
  open: boolean;
  /** True while a preview request or the update run is in flight. */
  busy: boolean;
  /** Fetch the preview; opens the dialog or toasts "already up to date". */
  startPreview: () => Promise<void>;
  /** Confirm the preview: runs the one-click update and closes the dialog. */
  confirm: () => Promise<void>;
  /** Close the dialog without sending any request. */
  cancel: () => void;
}

export function useAutoUpdateFlow(options: AutoUpdateFlowOptions): AutoUpdateFlow {
  const { onResult, onError, onEmpty } = options;
  const [preview, setPreview] = useState<UpdatePreviewResponse | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const startPreview = useCallback(async () => {
    setBusy(true);
    try {
      const result = await useUpdatesStore.getState().preview();
      if ((result.updates ?? []).length === 0) {
        notify.success("所有 Mod 均为最新版本");
        onEmpty?.();
        return;
      }
      setPreview(result);
      setOpen(true);
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }, [onEmpty, onError]);

  const cancel = useCallback(() => {
    setOpen(false);
    setPreview(null);
  }, []);

  const confirm = useCallback(async () => {
    if (busy) return;
    setBusy(true);
    setOpen(false);
    try {
      const result = await useUpdatesStore.getState().runAutoUpdate();
      setPreview(null);
      await onResult(result);
    } catch (error) {
      setPreview(null);
      onError(error);
    } finally {
      setBusy(false);
    }
  }, [busy, onError, onResult]);

  return { preview, open, busy, startPreview, confirm, cancel };
}

export interface UpdatePreviewDialogProps {
  preview: UpdatePreviewResponse | null;
  open: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

function previewItemLabel(item: UpdatePreviewItem): string {
  return item.name || item.remote_title || item.workshop_id;
}

export function UpdatePreviewDialog({
  preview,
  open,
  busy = false,
  onConfirm,
  onCancel,
}: UpdatePreviewDialogProps) {
  if (!preview) return null;
  const items = preview.updates ?? [];
  const lockedCount = preview.locked_count ?? 0;
  const updatableCount = preview.updatable_count ?? 0;

  const body: ReactNode = (
    <div className="update-preview" data-testid="update-preview-list">
      <p className="muted update-preview__summary">
        共发现 {preview.total ?? items.length} 个可更新 Mod：{updatableCount} 个将参与一键更新
        {lockedCount > 0 ? `，已跳过 ${lockedCount} 个锁定的 Mod` : ""}。
      </p>
      <div className="update-preview__items">
        {items.map((item) => (
          <div
            key={item.workshop_id}
            className={`update-preview__item${item.locked ? " update-preview__item--locked" : ""}`}
            data-locked={item.locked ? "1" : "0"}
            data-testid={`update-preview-item-${item.workshop_id}`}
          >
            <span className="update-preview__name">{previewItemLabel(item)}</span>
            <span className="muted mono">{item.workshop_id}</span>
            {item.locked ? (
              <span className="badge badge--muted">已锁定，不参与一键更新</span>
            ) : (
              <span className="badge badge--warn">可更新</span>
            )}
          </div>
        ))}
      </div>
    </div>
  );

  return (
    <ConfirmDialog
      open={open}
      name="update-preview"
      title={`确认更新 ${updatableCount} 个 Mod`}
      message={body}
      confirmLabel={busy ? "更新中..." : "开始更新"}
      cancelLabel="取消"
      onConfirm={onConfirm}
      onCancel={onCancel}
    />
  );
}
