/**
 * WebSocket bridge: one socket for the whole app, feeding the queue/updates
 * slices (docs/ui-redesign.md §4.2).
 *
 * The legacy `src/ws.ts` stays untouched for the Vanilla entry. This module
 * owns the React lifetime: reconnect backoff, 5s REST polling fallback and the
 * synthetic `connected` / `disconnected` events that let the UI show whether
 * the badge numbers are live.
 */
import { bump } from "../store/bus";
import { useConflictsStore } from "../store/conflicts";
import { appendEvent, useEventsStore } from "../store/events";
import { useQueueStore } from "../store/queue";
import { notify } from "../store/ui";
import { useUpdatesStore } from "../store/updates";
import { api } from "./client";
import type { QueueItem, UpdateItem } from "./types";

export type WSConnectionState = "connected" | "disconnected" | "connecting";

export interface WSMessage {
  type: string;
  /** Set on the locally synthesised connection-state events. */
  state?: WSConnectionState;
  items?: QueueItem[];
  count?: number;
  updates?: UpdateItem[];
  [key: string]: unknown;
}

const MAX_RECONNECT = 5;
const POLL_INTERVAL_MS = 5_000;

let socket: WebSocket | null = null;
let reconnectCount = 0;
let pollTimer: ReturnType<typeof setInterval> | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let started = false;

/** Apply one WS frame to the stores. Exported for unit tests. */
export function dispatchWSMessage(msg: WSMessage): void {
  const queue = useQueueStore.getState();
  const updates = useUpdatesStore.getState();

  switch (msg.type) {
    case "connected":
      queue.setWsState("connected");
      stopPolling();
      // Align state that changed while the socket was down.
      void queue.refresh();
      void useConflictsStore.getState().refresh();
      void useEventsStore.getState().refresh();
      void updates.refreshStatus();
      appendEvent("success", "connection", "实时通道已连接");
      break;
    case "disconnected":
      queue.setWsState("disconnected");
      appendEvent("warn", "connection", "实时通道已断开，正在重连");
      break;
    case "queue_update": {
      const items = msg.items ?? [];
      logQueueTransitions(queue.items, items);
      queue.setItems(items);
      // A row entering `conflict_pending` means the backend stored a pending
      // conflict: let the conflicts store decide whether to auto-open (it
      // only fetches when the set of conflict_pending ids actually changed).
      void useConflictsStore.getState().refreshForQueue(items);
      // Backend-written events (conflicts, engine fallbacks, rollbacks, cache
      // cleanup…) are not pushed over WS: pull them, throttled so a download's
      // 200ms progress frames cannot spam GET /api/events.
      useEventsStore.getState().refreshThrottled();
      break;
    }
    case "update_notification": {
      const items = msg.updates ?? [];
      updates.markOutdated(items);
      const count = msg.count ?? items.length;
      if (count > 0) notify.info(`发现 ${count} 个更新`, { category: "update" });
      bump("updates");
      bump("dashboard");
      break;
    }
    default:
      break;
  }
}

/**
 * Diff two queue snapshots and write one summary row per state change.
 * Per-item rows would flood the console when a 50-mod queue finishes at once.
 */
function logQueueTransitions(previous: QueueItem[], next: QueueItem[]): void {
  if (previous.length === 0 && next.length > 0) {
    appendEvent("info", "queue", `队列已加入 ${next.length} 个任务`);
  }

  const before = new Map(previous.map((item) => [item.id, item.status]));
  const finished: string[] = [];
  const failed: string[] = [];

  for (const item of next) {
    const was = before.get(item.id);
    if (was === item.status) continue;
    if (item.status === "done" || item.status === "success") {
      finished.push(item.name ?? item.id);
    } else if (item.status === "failed") {
      failed.push(item.name ?? item.id);
    }
  }

  if (finished.length > 0) {
    appendEvent(
      "success",
      "queue",
      `下载完成 ${finished.length} 个任务`,
      finished.join("\n"),
    );
  }
  if (failed.length > 0) {
    appendEvent("error", "queue", `下载失败 ${failed.length} 个任务`, failed.join("\n"));
  }
}

/** Open (or reuse) the singleton socket. */
export function connectWS(): WebSocket | null {
  if (socket && socket.readyState !== WebSocket.CLOSED) return socket;

  if (typeof WebSocket === "undefined") {
    dispatchWSMessage({ type: "disconnected" });
    startPolling();
    return null;
  }

  useQueueStore.getState().setWsState("connecting");

  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const url = `${protocol}://${location.host}/ws`;

  let ws: WebSocket;
  try {
    ws = new WebSocket(url);
  } catch {
    dispatchWSMessage({ type: "disconnected" });
    startPolling();
    return null;
  }
  socket = ws;

  ws.onopen = () => {
    reconnectCount = 0;
    dispatchWSMessage({ type: "connected", state: "connected" });
  };

  ws.onmessage = (event: MessageEvent<string>) => {
    try {
      dispatchWSMessage(JSON.parse(event.data) as WSMessage);
    } catch {
      /* ignore malformed frames */
    }
  };

  ws.onclose = () => {
    socket = null;
    reconnectCount += 1;
    dispatchWSMessage({ type: "disconnected", state: "disconnected" });
    if (reconnectCount <= MAX_RECONNECT) {
      const delay = Math.min(2_000 * reconnectCount, 15_000);
      reconnectTimer = setTimeout(() => connectWS(), delay);
    } else {
      startPolling();
    }
  };

  ws.onerror = () => ws.close();
  return ws;
}

/** Start the bridge once; safe to call from bootstrap only. */
export function startWsBridge(): void {
  if (started) return;
  started = true;
  connectWS();
}

/** Tear the bridge down (tests / hot reload). */
export function stopWsBridge(): void {
  started = false;
  stopPolling();
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (socket) {
    const current = socket;
    socket = null;
    current.onclose = null;
    current.close();
  }
  reconnectCount = 0;
}

/** REST fallback: poll /api/queue every 5s while the socket is unavailable. */
function startPolling(): void {
  if (pollTimer) return;
  // Assign before the first tick — tick() may call connectWS(), whose failure
  // path re-enters startPolling(). Without the guard set first this recurses
  // and leaks one interval per level (the legacy module hit 2600+).
  pollTimer = setInterval(() => void tick(), POLL_INTERVAL_MS);
  void tick();
}

async function tick(): Promise<void> {
  try {
    const recovered = connectWS();
    if (recovered && recovered.readyState === WebSocket.OPEN) {
      stopPolling();
      return;
    }
    const data = await api.getQueue();
    dispatchWSMessage({ type: "queue_update", items: data.items ?? [] });
  } catch {
    /* network hiccup — keep polling */
  }
}

function stopPolling(): void {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}
