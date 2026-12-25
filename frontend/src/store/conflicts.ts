/**
 * Conflicts slice (v0.10 parallel engine) — pending local-file conflicts
 * between an installed mod and the freshly staged workshop version.
 *
 * Writers: AppShell (initial refresh), the WS bridge (refresh when a queue
 * row flips to `conflict_pending`), the SSE transfer stream (throttled
 * refresh while download/collection/import streams run), the queue row /
 * event console (openDialog) and ConflictDialog (closeDialog / resolveAll).
 *
 * Auto-open rule: the dialog opens by itself only when a *new* conflict id
 * appears and the dialog is not already open. Closing it keeps the conflicts
 * pending; the same ids never re-open it (the queue row and the event console
 * remain the explicit entry points).
 */
import { create } from "zustand";

import { api, toMessage } from "../api/client";
import type { ConflictDecision, ConflictItem } from "../api/types";

/** Decisions collected by the dialog, keyed by `ConflictItem.id`. */
export type DecisionsByConflictId = Record<number, ConflictDecision[]>;

/** Minimum gap between SSE-driven `GET /api/conflicts` refreshes. */
const REFRESH_THROTTLE_MS = 1_500;

interface ConflictsState {
  conflicts: ConflictItem[];
  open: boolean;
  loading: boolean;
  error: string;
  submitting: boolean;
  /** Conflict ids that have already triggered the auto-open decision. */
  seenConflictIds: number[];

  refresh: () => Promise<void>;
  /** Refresh at most once per throttle window; trailing call is scheduled. */
  refreshThrottled: () => void;
  /** Refresh only when the queue's `conflict_pending` id set changed. */
  refreshForQueue: (items: readonly { id: string; status?: string }[]) => void;
  openDialog: () => Promise<void>;
  closeDialog: () => void;
  resolveAll: (decisionsByConflictId: DecisionsByConflictId) => Promise<void>;
}

const INITIAL_STATE = {
  conflicts: [] as ConflictItem[],
  open: false,
  loading: false,
  error: "",
  submitting: false,
  seenConflictIds: [] as number[],
};

/** Signature of the `conflict_pending` ids in the last WS queue snapshot. */
let lastQueueConflictKey = "";

let lastRefreshAt = 0;
let refreshTimer: ReturnType<typeof setTimeout> | null = null;

function clearRefreshThrottle(): void {
  if (refreshTimer !== null) {
    clearTimeout(refreshTimer);
    refreshTimer = null;
  }
  lastRefreshAt = 0;
}

function conflictPendingKey(items: readonly { id: string; status?: string }[]): string {
  return items
    .filter((item) => item.status === "conflict_pending")
    .map((item) => item.id)
    .sort()
    .join(",");
}

export const useConflictsStore = create<ConflictsState>()((set, get) => ({
  ...INITIAL_STATE,

  refresh: async () => {
    lastRefreshAt = Date.now();
    set({ loading: true });
    try {
      const data = await api.listConflicts();
      const conflicts = data?.conflicts ?? [];
      const known = new Set(get().seenConflictIds);
      const newIds = conflicts.filter((item) => !known.has(item.id)).map((item) => item.id);
      const seenConflictIds = Array.from(new Set([...get().seenConflictIds, ...newIds]));
      set((state) => ({
        conflicts,
        loading: false,
        error: "",
        seenConflictIds,
        // Open only when something new arrived; never close here.
        open: state.open || newIds.length > 0,
      }));
    } catch (error) {
      set({ loading: false, error: toMessage(error) });
    }
  },

  refreshThrottled: () => {
    const now = Date.now();
    const elapsed = now - lastRefreshAt;
    if (elapsed >= REFRESH_THROTTLE_MS) {
      void get().refresh();
      return;
    }
    // Within the window: schedule one trailing refresh so the last conflict
    // written during a download burst is still picked up once the stream
    // goes quiet.
    if (refreshTimer !== null) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      void get().refresh();
    }, REFRESH_THROTTLE_MS - elapsed);
  },

  refreshForQueue: (items) => {
    // Progress updates keep the same conflict_pending ids → no request. A
    // changed, non-empty set (a row just entered conflict_pending) refreshes;
    // rows leaving the set (resolved / removed) do not re-fetch here.
    const key = conflictPendingKey(items);
    if (key === lastQueueConflictKey) return;
    lastQueueConflictKey = key;
    if (key !== "") void get().refresh();
  },

  openDialog: async () => {
    // Explicit entry point (queue row / event console): always opens, even if
    // the list turns out empty — the dialog then shows its empty state.
    set({ open: true, error: "" });
    await get().refresh();
  },

  closeDialog: () => {
    // Closing never submits: conflicts stay pending until confirmed later.
    set({ open: false });
  },

  resolveAll: async (decisionsByConflictId) => {
    const { conflicts, submitting } = get();
    if (submitting || conflicts.length === 0) return;
    set({ submitting: true, error: "" });
    try {
      // Snapshot: each success is dropped from the local list immediately, so
      // a failure part-way through + retry only re-posts what is still pending
      // (re-posting an already resolved id would answer 404).
      for (const conflict of [...conflicts]) {
        const decisions = decisionsByConflictId[conflict.id] ?? [];
        await api.resolveConflict(conflict.id, decisions);
        set((state) => ({
          conflicts: state.conflicts.filter((item) => item.id !== conflict.id),
        }));
      }
      await get().refresh();
      const remaining = get().conflicts.length;
      set({ submitting: false, open: remaining > 0 ? get().open : false });
    } catch (error) {
      // Sync the pending list with the server so rows resolved before the
      // failure leave the dialog and the user can retry the rest.
      await get().refresh();
      set({ submitting: false, error: toMessage(error) });
    }
  },
}));

/** Test helper — restore the initial slice state. */
export function resetConflicts(): void {
  clearRefreshThrottle();
  lastQueueConflictKey = "";
  useConflictsStore.setState({ ...INITIAL_STATE });
}
