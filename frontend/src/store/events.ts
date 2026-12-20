/**
 * Event console slice — one chronological feed for everything the backend and
 * the WebSocket report (docs/design-system.md §4).
 *
 * Behaviour:
 *  - `appendEvent()` is the single entry point used by `notify`, the WS bridge
 *    and the streaming panels. It renders immediately (optimistic local row)
 *    and persists through `POST /api/events` in the background;
 *  - the open/collapsed state lives in `localStorage` and defaults to
 *    collapsed (the bar still shows the latest event and an unread count);
 *  - on first mount the console loads persisted rows; when the table is empty
 *    it seeds the feed from `/api/history` so an upgraded install is not blank.
 */
import { create } from "zustand";

import { api } from "../api/client";
import type {
  AppEvent,
  EventCategory,
  EventLevel,
  HistoryItem,
} from "../api/types";

const OPEN_KEY = "rwmod-console-open";
const MAX_EVENTS = 500;
const FETCH_LIMIT = 200;
const HISTORY_LIMIT = 20;
/** Minimum gap between WS-driven `GET /api/events` refreshes. */
const REFRESH_THROTTLE_MS = 1_500;

interface EventsState {
  events: AppEvent[];
  open: boolean;
  unread: number;
  loaded: boolean;
  error: string | null;

  setOpen: (open: boolean) => void;
  toggle: () => void;
  markRead: () => void;
  refresh: () => Promise<void>;
  /** Refresh at most once per throttle window; trailing call is scheduled. */
  refreshThrottled: () => void;
  seedHistory: () => Promise<void>;
  clear: () => Promise<void>;
}

function readOpen(): boolean {
  try {
    return typeof localStorage !== "undefined" && localStorage.getItem(OPEN_KEY) === "true";
  } catch {
    return false;
  }
}

function writeOpen(open: boolean): void {
  try {
    localStorage.setItem(OPEN_KEY, open ? "true" : "false");
  } catch {
    /* private mode / storage disabled */
  }
}

let localSeq = -1;
let seeded = false;
let lastRefreshAt = 0;
let refreshTimer: ReturnType<typeof setTimeout> | null = null;

function clearRefreshThrottle(): void {
  if (refreshTimer !== null) {
    clearTimeout(refreshTimer);
    refreshTimer = null;
  }
  lastRefreshAt = 0;
}

function prepend(events: AppEvent[], event: AppEvent): AppEvent[] {
  return [event, ...events].slice(0, MAX_EVENTS);
}

export const useEventsStore = create<EventsState>()((set, get) => ({
  events: [],
  open: readOpen(),
  unread: 0,
  loaded: false,
  error: null,

  setOpen: (open) => {
    writeOpen(open);
    set({ open });
    if (open) get().markRead();
  },

  toggle: () => get().setOpen(!get().open),

  markRead: () => set({ unread: 0 }),

  refresh: async () => {
    lastRefreshAt = Date.now();
    try {
      const data = await api.listEvents(FETCH_LIMIT);
      const remote = data.items ?? [];
      // Keep rows that are still waiting for their POST (negative ids).
      const pending = get().events.filter((event) => event.id < 0);
      const known = new Set(remote.map((event) => event.id));
      const merged = [...remote, ...pending.filter((event) => !known.has(event.id))];
      set({ events: merged, loaded: true, error: null });
    } catch (error) {
      set({ loaded: true, error: error instanceof Error ? error.message : String(error) });
    }
  },

  refreshThrottled: () => {
    const now = Date.now();
    const elapsed = now - lastRefreshAt;
    if (elapsed >= REFRESH_THROTTLE_MS) {
      void get().refresh();
      return;
    }
    // Within the window: schedule one trailing refresh so the last backend
    // event of a burst is still picked up when the stream goes quiet.
    if (refreshTimer !== null) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      void get().refresh();
    }, REFRESH_THROTTLE_MS - elapsed);
  },

  seedHistory: async () => {
    if (seeded) return;
    seeded = true;
    if (get().events.length > 0) return;
    try {
      const data = await api.getHistory(HISTORY_LIMIT);
      const items = data.items ?? [];
      if (items.length === 0) return;
      const seededEvents = items.map((item, index) => historyToEvent(item, index));
      set((state) => ({
        events: [...state.events, ...seededEvents].slice(0, MAX_EVENTS),
      }));
    } catch {
      /* history is best-effort seed; the live feed still works */
    }
  },

  clear: async () => {
    set({ events: [], unread: 0 });
    try {
      await api.clearEvents();
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) });
    }
  },
}));

function historyToEvent(item: HistoryItem, index: number): AppEvent {
  const failed = item.status === "failed";
  const finished = item.status === "success" || item.status === "done";
  const name = item.mod_name || item.workshop_id || item.package_id || "Mod";
  return {
    // Negative ids mark local-only rows (history seed / not yet persisted).
    id: -(index + 1),
    ts: item.created_at || new Date().toISOString(),
    level: failed ? "error" : finished ? "success" : "info",
    category: "history",
    message: item.msg || (failed ? `下载失败 · ${name}` : `下载完成 · ${name}`),
  };
}

/**
 * Append one event to the console. Renders instantly, persists in the
 * background; a failed POST is swallowed because the feed must never break a
 * user action.
 */
export function appendEvent(
  level: EventLevel,
  category: EventCategory,
  message: string,
  detail?: string,
): void {
  const text = message.trim();
  if (!text) return;

  const local: AppEvent = {
    id: localSeq--,
    ts: new Date().toISOString(),
    level,
    category,
    message: text.slice(0, 500),
    detail: detail ? detail.slice(0, 4000) : undefined,
  };

  useEventsStore.setState((state) => ({
    events: prepend(state.events, local),
    unread: state.open ? state.unread : state.unread + 1,
  }));

  void api
    .createEvent({ level, category, message: local.message, detail: local.detail })
    .then((response) => {
      const saved = response.item;
      if (!saved) return;
      useEventsStore.setState((state) => ({
        events: state.events.map((event) => (event.id === local.id ? saved : event)),
      }));
    })
    .catch(() => {
      /* offline / older backend — the row stays local-only */
    });
}

/** Test helper — restore the initial console state. */
export function resetEvents(): void {
  clearRefreshThrottle();
  localSeq = -1;
  seeded = false;
  useEventsStore.setState({
    events: [],
    open: false,
    unread: 0,
    loaded: false,
    error: null,
  });
}
