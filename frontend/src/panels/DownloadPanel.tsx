/**
 * Download panel (FE-3) — mod id input, force toggle, dependency preview and
 * the SSE download log.
 *
 * The SSE stream itself lives in `store/transfer` (`startStream` / `closeStream`):
 * switching tabs keeps the connection and the log. Only one stream is ever in
 * flight — ids are processed sequentially, and `startStream` closes any stale
 * handle for the channel before opening a new one.
 *
 * Anchors are canonical testids: `field-mod-input`, `action-download`,
 * `field-force-download`, `status-dependency-preview`,
 * `status-download-progress`, `status-download-progress-bar`,
 * `status-download-current`, `status-download-error`, `list-log`,
 * `action-clear-log`, and the workshop-cache block
 * (`workshop-cache-section`, `action-refresh-workshop-cache`,
 * `action-clean-workshop-cache`, `item-cache-<workshopId>`,
 * `status-cache-empty`, `status-cache-summary`). The legacy ids are gone.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { api, request, toMessage } from "../api/client";
import type { WorkshopCacheResponse } from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { fmtBytes } from "../dom";
import { bump } from "../store/bus";
import { appendEvent } from "../store/events";
import { useModsStore } from "../store/mods";
import { useQueueStore } from "../store/queue";
import { useTransferStore } from "../store/transfer";
import { notify } from "../store/ui";

interface ModDependency {
  id?: string;
  name?: string;
  installed?: boolean;
}

type DependencyMap = Record<string, ModDependency[]>;

const DEP_DEBOUNCE_MS = 500;
const STREAM_TIMEOUT_MS = 5 * 60 * 1000;

function lineLevel(line: string): "error" | "warn" | "success" | "info" | undefined {
  if (line.includes("✗") || line.includes("❌") || line.includes("失败")) return "error";
  if (line.includes("⚠")) return "warn";
  if (line.includes("✓") || line.includes("✅")) return "success";
  if (line.startsWith("▶") || line.startsWith("──") || line.includes("正在")) return "info";
  return undefined;
}

export function DownloadPanel() {
  const lines = useTransferStore((state) => state.channels.download.lines);
  const streaming = useTransferStore((state) => state.channels.download.streaming);
  const progress = useTransferStore((state) => state.channels.download.progress);
  const channelError = useTransferStore((state) => state.channels.download.error);

  const [input, setInput] = useState("");
  const [force, setForce] = useState(false);
  const [deps, setDeps] = useState<DependencyMap | null>(null);
  const [depsLoading, setDepsLoading] = useState(false);
  const [logLines, setLogLines] = useState<string[]>([]);
  const [currentId, setCurrentId] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [cache, setCache] = useState<WorkshopCacheResponse | null>(null);
  const [cacheLoading, setCacheLoading] = useState(false);
  const [cacheError, setCacheError] = useState<string | null>(null);
  const [cleanOpen, setCleanOpen] = useState(false);
  const [cleaning, setCleaning] = useState(false);

  const pendingRef = useRef<string[]>([]);
  const forceRef = useRef(false);
  const wasStreamingRef = useRef(false);
  const prevLinesRef = useRef<string[]>([]);
  const currentIdRef = useRef<string | null>(null);
  // Sticky for the whole batch: a later success must not hide an earlier fail.
  const batchFailedRef = useRef(false);

  const finishBatch = useCallback((failed: boolean) => {
    setRunning(false);
    setCurrentId(null);
    void useQueueStore
      .getState()
      .refresh()
      .catch(() => {
        /* queue error is surfaced inside the queue panel */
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
    if (failed) notify.error("下载失败");
    else notify.success("下载完成");
  }, []);

  const startNext = useCallback(() => {
    const next = pendingRef.current.shift();
    if (!next) {
      finishBatch(batchFailedRef.current);
      return;
    }
    // A fresh stream clears the channel; reset the diff baseline so the first
    // frame of this segment is appended even when it repeats the previous one.
    prevLinesRef.current = [];
    // The transfer slice keeps only frame text, so the panel synthesises the
    // legacy start/done lines (the frames themselves carry no message).
    setLogLines((current) => [...current, `── Mod ${next} ──`, `▶ 开始下载 ${next}`]);
    currentIdRef.current = next;
    setCurrentId(next);
    useTransferStore
      .getState()
      .startStream(
        "download",
        `/api/download/stream?id=${encodeURIComponent(next)}&force=${forceRef.current}`,
      );
  }, [finishBatch]);

  // Mirror the store channel into the accumulated console. `startStream`
  // clears the channel between ids, so detect a segment reset by comparing
  // the new array with the previous one (see startNext's baseline reset).
  useEffect(() => {
    const previous = prevLinesRef.current;
    const reset = lines.length === 0 || lines.length < previous.length || lines[0] !== previous[0];
    const start = reset ? 0 : previous.length;
    if (lines.length > start) {
      const fresh = lines.slice(start);
      setLogLines((current) => [...current, ...fresh]);
    }
    prevLinesRef.current = lines;
  }, [lines]);

  // A stream ends when the transfer slice flips `streaming` off (done/fail/
  // close). Queue the next id, or close the batch.
  useEffect(() => {
    if (streaming) {
      wasStreamingRef.current = true;
      return;
    }
    if (!wasStreamingRef.current) return;
    wasStreamingRef.current = false;
    if (channelError) batchFailedRef.current = true;
    else if (currentIdRef.current) {
      setLogLines((current) => [...current, `✅ 完成 ${currentIdRef.current}`]);
    }
    if (pendingRef.current.length > 0) startNext();
    else finishBatch(batchFailedRef.current);
  }, [streaming, channelError, startNext, finishBatch]);

  // Legacy timeout guard: 5 minutes without a frame aborts the stream.
  useEffect(() => {
    if (!streaming) return;
    const timer = setTimeout(() => {
      useTransferStore.getState().closeStream("download");
      setLogLines((current) => [...current, "  ✗ 超时：5 分钟无响应，已中止"]);
    }, STREAM_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [streaming, lines.length]);

  // Dependency preview — 500ms debounce, same as the legacy panel.
  useEffect(() => {    const raw = input.trim();
    if (!raw) {
      setDeps(null);
      setDepsLoading(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      const ids = raw.split(/[,;\s]+/).filter(Boolean);
      if (ids.length === 0) return;
      setDepsLoading(true);
      void request<{ deps?: DependencyMap }>("post", "/api/mods/dependencies", {
        body: { ids },
      })
        .then((data) => {
          if (!cancelled) setDeps(data.deps ?? {});
        })
        .catch(() => {
          if (!cancelled) setDeps(null);
        })
        .finally(() => {
          if (!cancelled) setDepsLoading(false);
        });
    }, DEP_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [input]);

  const loadCache = useCallback(() => {
    setCacheLoading(true);
    setCacheError(null);
    return api
      .getWorkshopCache()
      .then((data) => {
        setCache(data);
      })
      .catch((error) => {
        setCache(null);
        setCacheError(toMessage(error));
      })
      .finally(() => {
        setCacheLoading(false);
      });
  }, []);

  // Load the workshop cache summary once when the panel mounts.
  useEffect(() => {
    void loadCache();
  }, [loadCache]);

  const confirmCleanCache = async () => {
    if (cleaning) return;
    setCleaning(true);
    try {
      const result = await api.cleanWorkshopCache({ orphan_only: true });
      setCleanOpen(false);
      notify.success(`已清理 ${result.removed} 项缓存，释放 ${fmtBytes(result.freed_bytes)}`);
      bump("dashboard");
      await loadCache();
    } catch (error) {
      notify.error(toMessage(error));
    } finally {
      setCleaning(false);
    }
  };

  const handleDownload = () => {
    const raw = input.trim();
    if (!raw) return;
    const ids = raw.split(/[,;\s]+/).filter(Boolean);
    if (ids.length === 0) return;

    forceRef.current = force;
    pendingRef.current = [...ids];
    wasStreamingRef.current = false;
    batchFailedRef.current = false;
    // One in-flight SSE stream globally: a download must not run beside a
    // collection stream (the legacy "double stream" bug).
    useTransferStore.getState().closeStream("collection");
    useTransferStore.getState().closeStream("import");
    useTransferStore.getState().clear("download");
    prevLinesRef.current = [];
    setLogLines([]);
    setRunning(true);
    appendEvent(
      "info",
      "download",
      `开始下载 ${ids.length} 个 Mod`,
      ids.join(", "),
    );
    startNext();
  };

  const clearLog = () => {
    useTransferStore.getState().clear("download");
    prevLinesRef.current = [];
    setLogLines([]);
  };

  const depEntries = Object.entries(deps ?? {}).filter(([, list]) => (list ?? []).length > 0);
  let installedCount = 0;
  let missingCount = 0;
  for (const [, list] of depEntries) {
    for (const dep of list) {
      if (dep.installed) installedCount += 1;
      else missingCount += 1;
    }
  }

  return (
    <>
      <header className="panel__head">
        <h2 className="panel__title">
          下载 Mod
          <span className="panel__subtitle">批量顺序下载 · 实时日志</span>
        </h2>
      </header>

      <div className="toolbar">
        <input
          type="text"
          className="input pa-download-input"
          data-testid="field-mod-input"
          placeholder="Mod ID 或 Workshop 链接，多个用逗号分隔"
          aria-label="Mod ID 或 Workshop 链接"
          value={input}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") handleDownload();
          }}
        />
        <button
          type="button"
          className="btn btn-primary"
          data-testid="action-download"
          disabled={running}
          onClick={handleDownload}
        >
          {running ? "下载中..." : "下载"}
        </button>
        <label className="check-label">
          <input
            type="checkbox"
            data-testid="field-force-download"
            checked={force}
            onChange={(event) => setForce(event.target.checked)}
          />{" "}
          覆盖已存在的 mod
        </label>
      </div>

      <div className="pa-dep-preview" data-testid="status-dependency-preview">
        {depsLoading ? (
          <span className="muted pa-dep-summary">查询依赖中...</span>
        ) : depEntries.length === 0 ? (
          deps ? <span className="muted pa-dep-summary">未检测到依赖关系</span> : null
        ) : (
          <>
            <div className="pa-dep-summary">
              {missingCount > 0 ? (
                <span className="pa-text-warn">⚠ {missingCount} 个依赖缺失，下载时将自动安装</span>
              ) : installedCount > 0 ? (
                <span className="text-success">✓ {installedCount} 个依赖已安装</span>
              ) : null}
            </div>
            {depEntries.map(([modId, list]) => (
              <div className="pa-dep-group" key={modId}>
                <div className="pa-dep-group__head">
                  <strong>{modId}</strong>
                  <span className="muted">{list.length} 个依赖</span>
                </div>
                {list.map((dep, index) => (
                  <div className="pa-dep-item" key={`${dep.id ?? index}-${index}`}>
                    <span className={dep.installed ? "text-success" : "pa-text-warn"}>
                      {dep.installed ? "✓" : "⚠"}
                    </span>{" "}
                    <span>{dep.name}</span>
                    <span className="muted pa-dep-item__id">{dep.id}</span>
                    {dep.installed ? null : (
                      <span className="badge badge--danger">未安装</span>
                    )}
                  </div>
                ))}
              </div>
            ))}
          </>
        )}
      </div>

      <section className="pa-section" data-testid="workshop-cache-section">
        <div className="pa-section__head">
          <span className="section-title">Workshop 缓存</span>
          <span className="pa-cache-actions">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              data-testid="action-refresh-workshop-cache"
              disabled={cacheLoading}
              onClick={() => void loadCache()}
            >
              {cacheLoading ? "刷新中..." : "刷新"}
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              data-testid="action-clean-workshop-cache"
              disabled={cleaning || !cache?.exists || (cache?.orphan_items ?? 0) <= 0}
              onClick={() => setCleanOpen(true)}
            >
              清理未安装缓存
            </button>
          </span>
        </div>

        {cacheError ? (
          <div className="pa-status-banner pa-status-banner--danger" role="alert">
            {cacheError}
          </div>
        ) : cache === null ? (
          <span className="muted pa-cache-summary">加载中...</span>
        ) : !cache.exists ? (
          <div className="muted pa-cache-summary" data-testid="status-cache-empty">
            未找到 Workshop 缓存目录
          </div>
        ) : (
          <>
            <div className="pa-cache-summary" data-testid="status-cache-summary">
              <span>共 {cache.total_items} 项</span>
              <span className="muted"> · 占用 {fmtBytes(cache.total_bytes)}</span>
              <span className="muted">
                {" "}
                · 未安装 {cache.orphan_items} 项（{fmtBytes(cache.orphan_bytes)}）
              </span>
            </div>
            {cache.items.length > 0 ? (
              <div className="pa-cache-list list" data-testid="list-cache-items">
                {cache.items.map((item) => (
                  <div
                    className="list-row pa-cache-row"
                    key={item.workshop_id}
                    data-testid={`item-cache-${item.workshop_id}`}
                  >
                    <span className="mono pa-cache-id">{item.workshop_id}</span>
                    <span className="list-row__meta">
                      {fmtBytes(item.bytes)} · {item.files} 个文件
                    </span>
                    <span className="pa-cache-state">
                      {item.installed ? (
                        <span className="badge badge--success">已安装 · {item.folder}</span>
                      ) : (
                        <span className="badge badge--danger">未安装</span>
                      )}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="muted pa-cache-summary">缓存目录为空</div>
            )}
          </>
        )}
      </section>

      <section className="pa-section pa-panel-fill pa-download-log">
        <div className="pa-section__head">
          <span className="section-title">下载日志</span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="action-clear-log"
            onClick={clearLog}
          >
            清空
          </button>
        </div>

        {currentId ? (
          <div className="pa-progress" data-testid="status-download-progress">
            <div className="pa-progress__head">
              <span className="muted">下载进度</span>
              <span className="mono muted" data-testid="status-download-current">
                {currentId} {progress.toFixed(1)}%
              </span>
            </div>
            <div className="pa-progress__track">
              <div
                className="pa-progress__fill"
                data-testid="status-download-progress-bar"
                style={{ width: `${Math.min(100, progress)}%` }}
              />
            </div>
          </div>
        ) : null}

        {channelError && !streaming ? (
          <div
            className="pa-status-banner pa-status-banner--danger"
            data-testid="status-download-error"
            role="alert"
          >
            {channelError}
          </div>
        ) : null}

        <div className="pa-log-console" data-testid="list-log">
          {logLines.map((line, index) => (
            <div className="pa-log-line" key={index} data-level={lineLevel(line)}>
              {line}
            </div>
          ))}
        </div>
      </section>

      <ConfirmDialog
        open={cleanOpen}
        name="cache-clean"
        title="清理 Workshop 缓存"
        message={
          cache
            ? `将删除 ${cache.orphan_items} 项未安装缓存，释放 ${fmtBytes(cache.orphan_bytes)}。已安装的 Mod 不会被删除。`
            : ""
        }
        confirmLabel="清理"
        danger
        onConfirm={() => void confirmCleanCache()}
        onCancel={() => {
          if (!cleaning) setCleanOpen(false);
        }}
      />
    </>
  );
}

export default DownloadPanel;
