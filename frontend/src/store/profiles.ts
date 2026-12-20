/**
 * Profiles slice (FE-3 wave 2) — ModsConfig.xml snapshots plus undo snapshots.
 *
 * Mutations bump the `profiles` topic so every mounted consumer refreshes;
 * restore/undo also bump `mods` because the active ModsConfig.xml changes
 * underneath the mods/rimsort panels (docs/ui-redesign.md §4.1).
 */
import { create } from "zustand";

import { api, request, toMessage } from "../api/client";
import type { ProfileDiffResponse } from "../api/types";
import { bump } from "./bus";
import type { LoadStatus } from "./config";

/** Pseudo profile name standing for the live ModsConfig.xml. */
export const CURRENT_PROFILE = "@current";

export interface ProfileEntry {
  name: string;
  mod_count?: number;
  saved_at?: string;
  size_kb?: number;
}

export interface UndoSnapshot {
  name: string;
  size_kb: number;
}

export interface ProfileSaveResult {
  ok?: boolean;
  msg?: string;
  mod_count?: number;
}

export interface UndoResult {
  ok: boolean;
  msg: string;
  restored?: string | null;
}

export type DiffSide = "left" | "right";

interface ProfilesState {
  profiles: ProfileEntry[];
  modsconfigPath: string | null;
  undoSnapshots: UndoSnapshot[];
  status: LoadStatus;
  error: string | null;
  undoStatus: LoadStatus;
  undoError: string | null;
  diffLeft: string;
  diffRight: string;
  diffResult: ProfileDiffResponse | null;
  diffLoading: boolean;
  diffError: string | null;

  load: () => Promise<void>;
  loadUndo: () => Promise<void>;
  save: (name: string) => Promise<ProfileSaveResult>;
  restore: (name: string) => Promise<ProfileSaveResult>;
  remove: (name: string) => Promise<void>;
  undo: () => Promise<UndoResult>;
  setDiffSide: (side: DiffSide, value: string) => void;
  runDiff: () => Promise<void>;
}

export const useProfilesStore = create<ProfilesState>()((set, get) => ({
  profiles: [],
  modsconfigPath: null,
  undoSnapshots: [],
  status: "idle",
  error: null,
  undoStatus: "idle",
  undoError: null,
  diffLeft: CURRENT_PROFILE,
  diffRight: "",
  diffResult: null,
  diffLoading: false,
  diffError: null,

  load: async () => {
    set({ status: "loading", error: null });
    try {
      const data = await request<{
        profiles?: ProfileEntry[];
        modsconfig_path?: string | null;
      }>("get", "/api/profiles");
      const names = (data.profiles ?? []).map((profile) => profile.name);
      const state = get();
      const diffLeft = state.diffLeft || CURRENT_PROFILE;
      const diffRight =
        state.diffRight && names.includes(state.diffRight)
          ? state.diffRight
          : (names.find((name) => name !== diffLeft) ?? names[0] ?? "");
      set({
        profiles: data.profiles ?? [],
        modsconfigPath: data.modsconfig_path ?? null,
        status: "ready",
        diffLeft,
        diffRight,
      });
    } catch (error) {
      set({ status: "error", error: toMessage(error) });
      throw error;
    }
  },

  setDiffSide: (side, value) => {
    if (side === "left") set({ diffLeft: value, diffError: null });
    else set({ diffRight: value, diffError: null });
  },

  runDiff: async () => {
    const { diffLeft, diffRight } = get();
    set({ diffLoading: true, diffError: null });
    try {
      const result = await api.diffProfiles(diffLeft, diffRight);
      set({ diffResult: result, diffLoading: false });
    } catch (error) {
      set({ diffError: toMessage(error), diffResult: null, diffLoading: false });
    }
  },

  loadUndo: async () => {
    set({ undoStatus: "loading", undoError: null });
    try {
      const data = await request<{ snapshots?: UndoSnapshot[] }>("get", "/api/undo");
      set({ undoSnapshots: data.snapshots ?? [], undoStatus: "ready" });
    } catch (error) {
      set({ undoStatus: "error", undoError: toMessage(error) });
    }
  },

  save: async (name) => {
    const result = await request<ProfileSaveResult>("post", "/api/profiles/save", {
      body: { name },
    });
    await useProfilesStore.getState().load();
    bump("profiles");
    return result;
  },

  restore: async (name) => {
    const result = await request<ProfileSaveResult>(
      "post",
      `/api/profiles/${encodeURIComponent(name)}/restore`,
    );
    bump("profiles");
    bump("mods");
    return result;
  },

  remove: async (name) => {
    await request("delete", `/api/profiles/${encodeURIComponent(name)}`);
    await useProfilesStore.getState().load();
    bump("profiles");
  },

  undo: async () => {
    const result = await request<UndoResult>("post", "/api/undo");
    await useProfilesStore.getState().loadUndo();
    bump("profiles");
    bump("mods");
    return result;
  },
}));
