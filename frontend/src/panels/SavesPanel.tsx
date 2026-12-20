/**
 * Saves panel — scan the configured Saves directory, analyse an uploaded
 * .rws file, and run a per-save health check.
 *
 * Anchors are canonical testids: `list-saves`, `action-scan-saves`,
 * `field-saves-upload`, `drop-saves-file`, `action-save-health-<index>`,
 * `save-health-report`, `status-health-ok`, `status-health-issues`,
 * `item-health-issue-<index>`, `save-health-error`. Empty scans read exactly
 * "No save files found"; the upload toast reads "Found <n> mods in <file>".
 */
import { useCallback, useEffect, useRef, type ChangeEvent } from "react";

import { toMessage } from "../api/client";
import type { SaveHealthIssue } from "../api/types";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useRefreshOn } from "../store/bus";
import { useSavesStore } from "../store/saves";
import { notify } from "../store/ui";

function severityLabel(severity: SaveHealthIssue["severity"]): string {
  if (severity === "error") return "错误";
  if (severity === "warn") return "警告";
  return "提示";
}

function severityClass(severity: SaveHealthIssue["severity"]): string {
  if (severity === "error") return "badge--danger";
  if (severity === "warn") return "badge--warn";
  return "badge--info";
}

export function SavesPanel() {
  const saves = useSavesStore((state) => state.saves);
  const status = useSavesStore((state) => state.status);
  const error = useSavesStore((state) => state.error);
  const analyzing = useSavesStore((state) => state.analyzing);
  const scan = useSavesStore((state) => state.scan);
  const analyze = useSavesStore((state) => state.analyze);
  const health = useSavesStore((state) => state.health);
  const healthFor = useSavesStore((state) => state.healthFor);
  const healthStatus = useSavesStore((state) => state.healthStatus);
  const healthError = useSavesStore((state) => state.healthError);
  const checkHealth = useSavesStore((state) => state.checkHealth);

  const inputRef = useRef<HTMLInputElement>(null);

  const rescan = useCallback(() => {
    void scan().catch(() => {
      /* the store keeps the error for the ErrorState */
    });
  }, [scan]);

  const runHealth = useCallback(
    (name: string) => {
      void checkHealth(name).catch(() => {
        /* the store keeps the error for save-health-error */
      });
    },
    [checkHealth],
  );

  useEffect(() => {
    rescan();
  }, [rescan]);

  useRefreshOn("saves", rescan);

  const onUpload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const result = await analyze(file);
      notify.success(`Found ${result.mod_count ?? 0} mods in ${result.filename ?? file.name}`);
    } catch (uploadError) {
      notify.error(`Upload failed: ${toMessage(uploadError)}`);
    } finally {
      event.target.value = "";
    }
  };

  return (
    <>
      <header className="panel__head">
        <div className="panel__title">
          Saves 存档分析
          <span className="panel__subtitle">{saves.length} 个存档</span>
        </div>
        <div className="panel__actions">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            data-testid="action-scan-saves"
            disabled={status === "loading"}
            onClick={rescan}
          >
            扫描
          </button>
        </div>
      </header>

      <p className="muted pane__hint">
        检测存档所需的 Mod 是否已安装；可上传 .rws 存档文件进行分析，或对存档进行体检。
      </p>

      <label className="file-drop" data-testid="drop-saves-file" data-analyzing={analyzing}>
        <span>{analyzing ? "分析中..." : "上传 .rws 存档文件"}</span>
        <input
          ref={inputRef}
          type="file"
          data-testid="field-saves-upload"
          accept=".rws"
          onChange={(event) => void onUpload(event)}
        />
      </label>

      <div className="list" data-testid="list-saves">
        {status === "loading" && saves.length === 0 ? (
          <LoadingState message="Scanning..." testid="status-saves-loading" />
        ) : status === "error" && saves.length === 0 ? (
          <ErrorState
            message={`Error: ${error ?? "扫描失败"}`}
            onRetry={rescan}
            testid="status-saves-error"
          />
        ) : saves.length === 0 ? (
          <EmptyState title="No save files found" testid="status-saves-empty" />
        ) : (
          saves.map((save, index) => (
            <div
              className="list-row"
              key={`${save.name}-${index}`}
              data-testid={`item-save-${index}`}
            >
              <span className="list-row__main row-title">{save.name}</span>
              <span className="list-row__meta">{save.total_mods ?? 0} mods</span>
              <span className={`badge ${save.loadable ? "badge--success" : "badge--warn"}`}>
                {save.loadable ? "Ready" : `Missing ${save.missing_count ?? 0} mods`}
              </span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                data-testid={`action-save-health-${index}`}
                disabled={healthStatus === "loading" && healthFor === save.name}
                onClick={() => runHealth(save.name)}
              >
                体检
              </button>
            </div>
          ))
        )}
      </div>

      {healthFor !== null || healthStatus === "error" ? (
        <section className="pa-section" data-testid="save-health-report">
          {healthStatus === "loading" ? (
            <span className="muted">体检中...</span>
          ) : healthStatus === "error" ? (
            <div
              className="pa-status-banner pa-status-banner--danger"
              role="alert"
              data-testid="save-health-error"
            >
              {healthError ?? "体检失败"}
            </div>
          ) : health ? (
            <>
              <div className="pa-section__head">
                <span className="section-title">{health.save}</span>
                <span className="list-row__meta">
                  游戏版本 {health.game_version || "未知"} · {health.total_mods} mods
                </span>
                {health.ok && health.issues.length === 0 ? (
                  <span className="badge badge--success" data-testid="status-health-ok">
                    健康
                  </span>
                ) : (
                  <span className="badge badge--warn" data-testid="status-health-issues">
                    {health.issues.length} 个问题
                  </span>
                )}
              </div>
              {health.issues.length === 0 ? (
                <div className="muted">未发现问题</div>
              ) : (
                health.issues.map((issue, index) => (
                  <div
                    className="list-row"
                    key={`${issue.code}-${index}`}
                    data-testid={`item-health-issue-${index}`}
                  >
                    <span className={`badge ${severityClass(issue.severity)}`}>
                      {severityLabel(issue.severity)}
                    </span>
                    <span className="list-row__main">{issue.message}</span>
                    {issue.mods.length > 0 ? (
                      <span className="list-row__meta">{issue.mods.join(", ")}</span>
                    ) : null}
                    {issue.suggestion ? (
                      <span className="muted">建议：{issue.suggestion}</span>
                    ) : null}
                  </div>
                ))
              )}
            </>
          ) : null}
        </section>
      ) : null}
    </>
  );
}

export default SavesPanel;
