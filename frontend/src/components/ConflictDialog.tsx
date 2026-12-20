/**
 * Local-modification conflict dialog (v0.10 parallel engine).
 *
 * All pending conflicts are merged into one modal and grouped per mod
 * (Workshop id / folder). Every conflicting file is resolved individually;
 * the non-destructive default is「保留本地修改」(keep). Confirming posts one
 * `POST /api/conflicts/{id}/resolve` per conflict with every file's decision;
 * closing (button, backdrop or Esc) submits nothing and keeps them pending.
 *
 * Anchors: `conflict-dialog`, `conflict-mod-<workshopId>`,
 * `conflict-file-<index>` (with `data-path`), `conflict-overwrite-<index>`,
 * `conflict-keep-<index>`, `action-conflict-confirm`, `action-conflict-close`,
 * `conflict-error` and the optional group shortcuts
 * `action-conflict-group-overwrite-<workshopId>` /
 * `action-conflict-group-keep-<workshopId>`.
 */
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import type { ConflictAction, ConflictItem } from "../api/types";
import { useConflictsStore, type DecisionsByConflictId } from "../store/conflicts";

function decisionKey(conflictId: number, path: string): string {
  return `${conflictId}\u0000${path}`;
}

function reasonLabel(reason: string): string {
  if (reason === "modified") return "本地已修改";
  if (reason === "added") return "本地新增";
  return reason;
}

export function ConflictDialog() {
  const open = useConflictsStore((state) => state.open);
  const conflicts = useConflictsStore((state) => state.conflicts);
  const loading = useConflictsStore((state) => state.loading);
  const error = useConflictsStore((state) => state.error);
  const submitting = useConflictsStore((state) => state.submitting);
  const closeDialog = useConflictsStore((state) => state.closeDialog);
  const resolveAll = useConflictsStore((state) => state.resolveAll);

  const [decisions, setDecisions] = useState<Record<string, ConflictAction>>({});
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    dialogRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (useConflictsStore.getState().submitting) return;
      event.stopPropagation();
      useConflictsStore.getState().closeDialog();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  if (!open) return null;

  const setDecision = (key: string, action: ConflictAction) => {
    setDecisions((current) => ({ ...current, [key]: action }));
  };

  const setGroup = (conflict: ConflictItem, action: ConflictAction) => {
    setDecisions((current) => {
      const next = { ...current };
      for (const file of conflict.files) {
        next[decisionKey(conflict.id, file.path)] = action;
      }
      return next;
    });
  };

  const handleConfirm = () => {
    const payload: DecisionsByConflictId = {};
    for (const conflict of conflicts) {
      payload[conflict.id] = conflict.files.map((file) => ({
        path: file.path,
        action: decisions[decisionKey(conflict.id, file.path)] ?? "keep",
      }));
    }
    void resolveAll(payload);
  };

  // Global 0-based index across every group so `conflict-file-<index>` is unique.
  let nextIndex = 0;
  const groups = conflicts.map((conflict) => ({
    conflict,
    rows: conflict.files.map((file) => ({ file, index: nextIndex++ })),
  }));

  return createPortal(
    <div className="dialog-overlay" data-testid="conflict-dialog" role="presentation">
      <div
        className="dialog-backdrop"
        onClick={() => {
          if (!submitting) closeDialog();
        }}
      />
      <div
        ref={dialogRef}
        className="dialog-box dialog-box--wide"
        role="dialog"
        aria-modal="true"
        aria-labelledby="conflict-dialog-title"
        tabIndex={-1}
      >
        <h2 id="conflict-dialog-title" className="dialog-box__title">
          本地修改冲突
        </h2>
        <p className="dialog-box__body conflict-intro">
          以下 Mod 的本地文件与工坊新版本不一致。请逐个文件选择处理方式；关闭弹窗不会提交，冲突将保持「待确认」。
        </p>

        {error ? (
          <div className="conflict-error" data-testid="conflict-error" role="alert">
            {error}
          </div>
        ) : null}

        <div className="conflict-body">
          {conflicts.length === 0 ? (
            <div className="conflict-empty muted" data-testid="conflict-empty">
              {loading ? "正在加载冲突…" : "没有待确认的冲突"}
            </div>
          ) : (
            groups.map(({ conflict, rows }) => (
              <section
                key={conflict.id}
                className="conflict-mod"
                data-testid={`conflict-mod-${conflict.workshop_id}`}
                aria-label={`${conflict.folder} 的冲突`}
              >
                <header className="conflict-mod__head">
                  <div className="conflict-mod__title">
                    <span className="conflict-mod__folder">{conflict.folder}</span>
                    <span className="conflict-mod__workshop muted mono">
                      Workshop {conflict.workshop_id}
                    </span>
                  </div>
                  <div className="conflict-mod__bulk">
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      data-testid={`action-conflict-group-keep-${conflict.workshop_id}`}
                      disabled={submitting}
                      onClick={() => setGroup(conflict, "keep")}
                    >
                      全部保留本地
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      data-testid={`action-conflict-group-overwrite-${conflict.workshop_id}`}
                      disabled={submitting}
                      onClick={() => setGroup(conflict, "overwrite")}
                    >
                      全部重下覆盖
                    </button>
                  </div>
                </header>
                {rows.map(({ file, index }) => {
                  const key = decisionKey(conflict.id, file.path);
                  const current = decisions[key] ?? "keep";
                  return (
                    <div
                      key={file.path}
                      className="conflict-file"
                      data-testid={`conflict-file-${index}`}
                      data-path={file.path}
                    >
                      <div className="conflict-file__info">
                        <span className="conflict-file__path mono">{file.path}</span>
                        <span
                          className={`badge ${
                            file.reason === "added" ? "badge--warn" : "badge--info"
                          }`}
                        >
                          {reasonLabel(file.reason)}
                        </span>
                      </div>
                      <div
                        className="conflict-file__choices"
                        role="radiogroup"
                        aria-label={`${file.path} 处理方式`}
                      >
                        <label className="conflict-option">
                          <input
                            type="radio"
                            name={`conflict-choice-${index}`}
                            value="overwrite"
                            data-testid={`conflict-overwrite-${index}`}
                            checked={current === "overwrite"}
                            disabled={submitting}
                            onChange={() => setDecision(key, "overwrite")}
                          />
                          <span>重下覆盖</span>
                        </label>
                        <label className="conflict-option">
                          <input
                            type="radio"
                            name={`conflict-choice-${index}`}
                            value="keep"
                            data-testid={`conflict-keep-${index}`}
                            checked={current === "keep"}
                            disabled={submitting}
                            onChange={() => setDecision(key, "keep")}
                          />
                          <span>保留本地修改</span>
                        </label>
                      </div>
                    </div>
                  );
                })}
              </section>
            ))
          )}
        </div>

        <div className="dialog-box__actions conflict-actions">
          <button
            type="button"
            className="btn btn-ghost"
            data-testid="action-conflict-close"
            disabled={submitting}
            onClick={closeDialog}
          >
            关闭
          </button>
          {conflicts.length > 0 ? (
            <button
              type="button"
              className="btn btn-primary"
              data-testid="action-conflict-confirm"
              disabled={submitting || loading}
              onClick={handleConfirm}
            >
              {submitting ? "处理中..." : "确认处理"}
            </button>
          ) : null}
        </div>
      </div>
    </div>,
    document.body,
  );
}

export default ConflictDialog;
