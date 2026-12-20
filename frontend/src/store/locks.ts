/**
 * Mod locks slice (v0.10 update governance) — workshop ids the one-click
 * updater must skip for the active instance.
 *
 * Persisted per instance in `~/.rwmod.toml`; the backend owns validation and
 * dedupe, so this slice always stores the list the server returned. Panels
 * load it on mount (`GET /api/mods/locks`); toggling posts the complete list
 * (`POST /api/mods/locks`) and adopts the server's answer.
 */
import { create } from "zustand";

import { api } from "../api/client";
import type { ModLocksResponse } from "../api/types";

interface LocksState {
  instanceId: string;
  lockedIds: string[];
  loading: boolean;
  /** Workshop id currently being toggled (disables just that row's button). */
  pendingId: string | null;

  load: () => Promise<void>;
  /** Replace the whole list; returns the server-confirmed state. */
  setLocked: (ids: string[]) => Promise<ModLocksResponse>;
  /** Add/remove one workshop id and persist the new list. */
  toggle: (workshopId: string) => Promise<ModLocksResponse>;
}

const INITIAL_STATE = {
  instanceId: "",
  lockedIds: [] as string[],
  loading: false,
  pendingId: null as string | null,
};

export const useLocksStore = create<LocksState>()((set, get) => ({
  ...INITIAL_STATE,

  load: async () => {
    set({ loading: true });
    try {
      const result = await api.getModLocks();
      set({
        instanceId: result.instance_id ?? "",
        lockedIds: result.locked_ids ?? [],
        loading: false,
      });
    } catch (error) {
      set({ loading: false });
      throw error;
    }
  },

  setLocked: async (ids) => {
    const result = await api.setModLocks(ids);
    set({
      instanceId: result.instance_id ?? "",
      lockedIds: result.locked_ids ?? [],
    });
    return result;
  },

  toggle: async (workshopId) => {
    const current = get().lockedIds;
    const next = current.includes(workshopId)
      ? current.filter((id) => id !== workshopId)
      : [...current, workshopId];
    set({ pendingId: workshopId });
    try {
      return await get().setLocked(next);
    } finally {
      set({ pendingId: null });
    }
  },
}));

/** Test helper — restore the initial slice state. */
export function resetLocks(): void {
  useLocksStore.setState({ ...INITIAL_STATE });
}
