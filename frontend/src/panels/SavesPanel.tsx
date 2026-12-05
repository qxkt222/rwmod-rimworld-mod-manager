/**
 * Saves panel — scan the configured Saves directory and analyse an uploaded
 * .rws file.
 *
 * Anchors are canonical testids: `list-saves`, `action-scan-saves`,
 * `field-saves-upload`, `drop-saves-file`. Empty scans read exactly
 * "No save files found"; the upload toast reads "Found <n> mods in <file>".
 */
import { useCallback, useEffect, useRef, type ChangeEvent } from "react";

import { toMessage } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { ErrorState } from "../components/ErrorState";
import { LoadingState } from "../components/LoadingState";
import { useRefreshOn } from "../store/bus";
import { useSavesStore } from "../store/saves";
import { notify } from "../store/ui";

export function SavesPanel() {
  const saves = useSavesStore((state) => state.saves);
  const status = useSavesStore((state) => state.status);
  const error = useSavesStore((state) => state.error);
  const analyzing = useSavesStore((state) => state.analyzing);
  const scan = useSavesStore((state) => state.scan);
  const analyze = useSavesStore((state) => state.analyze);

  const inputRef = useRef<HTMLInputElement>(null);

  const rescan = useCallback(() => {
    void scan().catch(() => {
      /* the store keeps the error for the ErrorState */
    });
  }, [scan]);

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
        检测存档所需的 Mod 是否已安装；可上传 .rws 存档文件进行分析。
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
            </div>
          ))
        )}
      </div>
    </>
  );
}

export default SavesPanel;
