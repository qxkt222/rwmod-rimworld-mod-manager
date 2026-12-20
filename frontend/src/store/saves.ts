/**
 * Saves slice — save-file scan results, .rws upload analysis and save health.
 *
 * Owner: SavesPanel. Scanning reads the configured Saves directory; the
 * upload path parses XML only (no downloads). `checkHealth` caches the health
 * report of the most recently checked save.
 */
import { create } from "zustand";

import { api, apiRequest, toMessage } from "../api/client";
import type { components } from "../api/generated";
import type { SaveHealthResponse } from "../api/types";
import type { LoadStatus } from "./config";

type SaveSummary = components["schemas"]["SaveSummary"];
type SaveAnalyzeResponse = components["schemas"]["SaveAnalyzeResponse"];

interface SavesState {
  saves: SaveSummary[];
  status: LoadStatus;
  error: string | null;
  analyzing: boolean;
  /** Latest save health report (null until a check succeeds). */
  health: SaveHealthResponse | null;
  /** Save name the cached `health` report belongs to. */
  healthFor: string | null;
  healthStatus: LoadStatus;
  healthError: string | null;

  scan: () => Promise<void>;
  analyze: (file: File) => Promise<SaveAnalyzeResponse>;
  checkHealth: (name: string) => Promise<void>;
  clearHealth: () => void;
}

export const useSavesStore = create<SavesState>()((set, get) => ({
  saves: [],
  status: "idle",
  error: null,
  analyzing: false,
  health: null,
  healthFor: null,
  healthStatus: "idle",
  healthError: null,

  scan: async () => {
    set({ status: "loading", error: null });
    try {
      const data = await apiRequest("get", "/api/saves");
      // NOTE: never bump("saves") here — the panel subscribes to that topic,
      // so bumping from inside scan() would retrigger itself forever.
      const saves: SaveSummary[] = data.saves ?? [];
      set((state) => {
        // A rescan that no longer lists the checked save invalidates its report.
        const stale =
          state.healthFor !== null && !saves.some((save) => save.name === state.healthFor);
        return {
          saves,
          status: "ready",
          error: null,
          ...(stale
            ? { health: null, healthFor: null, healthStatus: "idle" as const, healthError: null }
            : {}),
        };
      });
    } catch (error) {
      set({ status: "error", error: toMessage(error) });
      throw error;
    }
  },

  analyze: async (file) => {
    set({ analyzing: true, error: null });
    try {
      const form = new FormData();
      form.append("file", file);
      const result = (await apiRequest("post", "/api/saves/analyze", {
        form,
      })) as SaveAnalyzeResponse;
      await get().scan();
      return result;
    } catch (error) {
      set({ error: toMessage(error) });
      throw error;
    } finally {
      set({ analyzing: false });
    }
  },

  checkHealth: async (name) => {
    set({ health: null, healthFor: name, healthStatus: "loading", healthError: null });
    try {
      const health = await api.getSaveHealth(name);
      set({ health, healthFor: name, healthStatus: "ready", healthError: null });
    } catch (error) {
      set({ health: null, healthStatus: "error", healthError: toMessage(error) });
      throw error;
    }
  },

  clearHealth: () =>
    set({ health: null, healthFor: null, healthStatus: "idle", healthError: null }),
}));
