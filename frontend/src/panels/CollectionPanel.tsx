/**
 * Collection panel (FE-3) — Steam Workshop collection preview + download.
 *
 * The download log is the `collection` channel of `store/transfer`, so it
 * survives tab switches and only one stream can be open at a time. The preview
 * is a one-shot request kept in local state (legacy behaviour: it replaced the
 * console contents).
 *
 * Anchors are canonical testids: `field-collection-input`,
 * `action-collection-preview`, `action-collection-download`,
 * `field-force-collection`, `list-collection-log`,
 * `status-collection-progress`, `status-collection-progress-bar`,
 * `status-collection-progress-count` and `status-collection-current`.
 * The legacy ids are gone.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { request, toMessage } from "../api/client";
import { bump } from "../store/bus";
import { appendEvent } from "../store/events";
import { useModsStore } from "../store/mods";
import { useQueueStore } from "../store/queue";
import { useTransferStore } from "../store/transfer";
import { notify } from "../store/ui";

interface CollectionPreview {
  collection_id?: string;
  total?: number;
  installed_count?: number;
  new_count?: number;
  failed_count?: number;
}

function lineLevel(line: string): "error" | "warn" | "success" | "info" | undefined {
  if (line.includes("✗") || line.includes("失败")) return "error";
  if (line.includes("⚠") || line.includes("🟡")) return "warn";
  if (line.includes("✓") || line.includes("✅") || line.includes("🟢")) return "success";
  if (line.includes("🔵") || line.includes("正在")) return "info";
  return undefined;
}

export function CollectionPanel() {
  const lines = useTransferStore((state) => state.channels.collection.lines);
  const streaming = useTransferStore((state) => state.channels.collection.streaming);
  const progress = useTransferStore((state) => state.channels.collection.progress);
  const channelError = useTransferStore((state) => state.channels.collection.error);

  const [input, setInput] = useState("");
  const [force, setForce] = useState(false);
  const [previewLines, setPreviewLines] = useState<string[] | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const wasStreamingRef = useRef(false);

  const finishDownload = useCallback((failed: boolean) => {
    void useQueueStore
      .getState()
      .refresh()
      .catch(() => {
        /* queue errors surface in the queue panel */
      });
    void useModsStore
      .getState()
      .load()
      .catch(() => {
        /* sidebar badge refreshes on the next visit */
      });
    bump("mods");
    bump("queue");
    bump("history");
    bump("dashboard");
    if (failed) notify.error("合集下载失败");
    else notify.success("合集下载完成");
  }, []);

  useEffect(() => {
    if (streaming) {
      wasStreamingRef.current = true;
      return;
    }
    if (!wasStreamingRef.current) return;
    wasStreamingRef.current = false;
    finishDownload(Boolean(channelError));
  }, [streaming, channelError, finishDownload]);

  const preview = async () => {
    const collectionId = input.trim();
    if (!collectionId) return;
    setPreviewing(true);
    try {
      const data = await request<CollectionPreview>(
        "get",
        `/api/collection/preview/${encodeURIComponent(collectionId)}`,
      );
      const id = String(data.collection_id ?? collectionId);
      const rows = [
        `合集 ${id}: ${data.total ?? 0} 个 Mod`,
        `  🟢 已安装 ${data.installed_count ?? 0}`,
        `  🔵 新发现 ${data.new_count ?? 0}`,
      ];
      if (data.failed_count) rows.push(`  🟡 之前失败 ${data.failed_count}`);
      rows.push('点击"下载合集"开始下载');
      setPreviewLines(rows);
    } catch (error) {
      setPreviewLines([`预览失败: ${toMessage(error)}`]);
      appendEvent("error", "download", `合集预览失败: ${toMessage(error)}`);
    } finally {
      setPreviewing(false);
    }
  };

  const download = () => {
    const collectionId = input.trim();
    if (!collectionId) return;
    setPreviewLines(null);
    // One in-flight SSE stream globally: a collection must not run beside a
    // download stream (the legacy "double stream" bug).
    useTransferStore.getState().closeStream("download");
    useTransferStore.getState().closeStream("import");
    appendEvent("info", "download", `开始下载合集 ${collectionId}`);
    useTransferStore
      .getState()
      .startStream(
        "collection",
        `/api/download/stream?id=${encodeURIComponent(collectionId)}&force=${force}`,
      );
  };

  const visibleLines = previewLines ?? lines;
  const showProgress = streaming || progress > 0;

  return (
    <>
      <header className="panel__head">
        <h2 className="panel__title">
          下载合集
          <span className="panel__subtitle">Steam 合集预览 · 批量下载</span>
        </h2>
      </header>

      <div className="toolbar">
        <input
          type="text"
          className="input pa-download-input"
          data-testid="field-collection-input"
          placeholder="Steam 合集 ID（如 3721899704）"
          aria-label="Steam 合集 ID"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") download();
          }}
        />
        <button
          type="button"
          className="btn btn-ghost"
          data-testid="action-collection-preview"
          disabled={previewing}
          onClick={() => void preview()}
        >
          {previewing ? "预览中..." : "预览"}
        </button>
        <button
          type="button"
          className="btn btn-primary"
          data-testid="action-collection-download"
          disabled={streaming}
          onClick={download}
        >
          下载合集
        </button>
        <label className="check-label">
          <input
            type="checkbox"
            data-testid="field-force-collection"
            checked={force}
            onChange={(event) => setForce(event.target.checked)}
          />{" "}
          覆盖已存在的 mod
        </label>
      </div>

      <section className="pa-section pa-panel-fill pa-download-log">
        <div className="pa-section__head">
          <span className="section-title">日志</span>
        </div>
        {showProgress ? (
          <div className="pa-progress" data-testid="status-collection-progress">
            <div className="pa-progress__head">
              <span className="muted">合集下载进度</span>
              <span
                className="mono muted"
                data-testid="status-collection-progress-count"
              >
                {streaming ? `${Math.round(progress)}%` : "完成"}
              </span>
            </div>
            <div className="pa-progress__track">
              <div
                className="pa-progress__fill"
                data-testid="status-collection-progress-bar"
                style={{ width: `${Math.min(100, progress)}%` }}
              />
            </div>
            <div
              className="muted pa-progress__note"
              data-testid="status-collection-current"
            >
              {streaming ? "下载中…" : ""}
            </div>
          </div>
        ) : null}

        <div className="pa-log-console" data-testid="list-collection-log">
          {visibleLines.map((line, index) => (
            <div className="pa-log-line" key={index} data-level={lineLevel(line)}>
              {line}
            </div>
          ))}
        </div>
      </section>
    </>
  );
}

export default CollectionPanel;
