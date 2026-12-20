/**
 * Narrowed API types for the React client.
 *
 * `generated.ts` is the machine-readable source of truth, but endpoints that
 * still return a bare `dict` map to `unknown` there. This file pins the types
 * actually consumed by the shared layer; every alias below either points at a
 * generated schema or documents the exact hand-written shape of an untyped
 * endpoint. When a backend router adds a `response_model`, swap the hand
 * written interface for `Schemas[...]` and the compiler will enforce it.
 */
import type { components } from "./generated";

type Schemas = components["schemas"];

// ── generated schemas ────────────────────────────────────────────
export type DashboardData = Schemas["DashboardResponse"];
export type DashboardHealth = Schemas["DashboardHealth"];
export type HistoryItem = Schemas["HistoryItem"];
export type QueueItem = Schemas["QueueItemState"];
export type QueueState = Schemas["QueueStateResponse"];
export type InstanceData = Schemas["InstanceInfo"];

// ── update governance (v0.10) ────────────────────────────────────

/** `GET/POST /api/mods/locks` — locked workshop ids for the active instance. */
export type ModLocksResponse = Schemas["ModLocksResponse"];

/** `POST /api/mods/locks` body. */
export type ModLocksUpdateRequest = Schemas["ModLocksUpdateRequest"];

/** One row of `GET /api/auto-update/preview`. */
export type UpdatePreviewItem = Schemas["UpdatePreviewItem"];

/** `GET /api/auto-update/preview` — what a one-click update would touch. */
export type UpdatePreviewResponse = Schemas["UpdatePreviewResponse"];

// ── v0.10 parallel engine (hand-written until `npm run gen:api` catches up) ──

/** `Config.download_engine` — which download back-end the queue prefers. */
export type DownloadEngine = "auto" | "parallel" | "steamcmd";

/**
 * v0.10 config fields. Kept in a separate interface and intersected into
 * `ConfigData` so the panel compiles before `generated.ts` is regenerated;
 * once `gen:api` runs the same fields arrive from `generated.ts` and the
 * intersection stays compatible.
 */
export interface ParallelConfigFields {
  download_engine?: DownloadEngine;
  parallel_connections?: number;
  parallel_total_connections?: number;
  parallel_jobs?: number;
  parallel_exe_path?: string;
}

export type ConfigData = Schemas["ConfigResponse"] & ParallelConfigFields;

/** `POST /api/config` body — every field optional, applied only when set. */
export interface ConfigPatch extends ParallelConfigFields {
  steamcmd_path?: string | null;
  mods_dir?: string | null;
  rimworld_dir?: string | null;
  backup_dir?: string | null;
  steam_api_key?: string | null;
}

// ── conflicts (v0.10) ──────────────────────────────────────────

/** One local file that differs between the installed copy and the new manifest. */
export interface ConflictFile {
  path: string;
  /** `modified` (local edits) or `added` (extra local file). */
  reason: string;
  old_sha1: string | null;
  new_sha1: string | null;
}

/** One pending conflict row (`GET /api/conflicts`). */
export interface ConflictItem {
  id: number;
  instance_id: string;
  workshop_id: string;
  folder: string;
  staging_dir: string;
  manifest_id: string;
  files: ConflictFile[];
  status: string;
  created_at: number;
}

export interface ConflictsResponse {
  conflicts: ConflictItem[];
}

export type ConflictAction = "overwrite" | "keep";

export interface ConflictDecision {
  path: string;
  action: ConflictAction;
}

export interface ConflictResolveRequest {
  decisions: ConflictDecision[];
}

export interface ConflictResolveResponse {
  ok: boolean;
  id: number;
  status: string;
  installed: number;
}

// ── workshop cache (v0.10) ──────────────────────────────────────

/** One cached workshop directory under SteamCMD's workshop content dir. */
export interface WorkshopCacheItem {
  workshop_id: string;
  bytes: number;
  files: number;
  modified_at: number;
  installed: boolean;
  folder: string | null;
}

/** `GET /api/cache/workshop`. */
export interface WorkshopCacheResponse {
  content_dir: string;
  exists: boolean;
  total_items: number;
  total_bytes: number;
  installed_items: number;
  installed_bytes: number;
  orphan_items: number;
  orphan_bytes: number;
  items: WorkshopCacheItem[];
}

/** `POST /api/cache/workshop/clean` body. */
export interface WorkshopCacheCleanRequest {
  workshop_ids?: string[] | null;
  orphan_only?: boolean;
}

/** `POST /api/cache/workshop/clean`. */
export interface WorkshopCacheCleanResponse {
  removed: number;
  freed_bytes: number;
  removed_ids: string[];
  skipped: string[];
}

// ── save health (v0.10) ────────────────────────────────────────

/** One finding of `GET /api/saves/{save_name}/health`. */
export interface SaveHealthIssue {
  code: string;
  severity: "error" | "warn" | "info";
  message: string;
  mods: string[];
  suggestion: string;
}

/** `GET /api/saves/{save_name}/health` — the save health verdict. */
export interface SaveHealthResponse {
  save: string;
  game_version: string;
  total_mods: number;
  ok: boolean;
  issues: SaveHealthIssue[];
}

// ── profile diff (v0.10) ───────────────────────────────────────

/** `POST /api/profiles/diff` body — `"@current"` or a saved profile name. */
export interface ProfileDiffRequest {
  left: string;
  right: string;
}

/** One mod in the only-left / only-right lists. */
export interface ProfileModEntry {
  package_id: string;
  name: string;
}

/** `POST /api/profiles/diff` — differences between two activeMods lists. */
export interface ProfileDiffResponse {
  left: string;
  right: string;
  left_count: number;
  right_count: number;
  only_left: ProfileModEntry[];
  only_right: ProfileModEntry[];
  common_count: number;
  order_changed: boolean;
}

export type ModEntry = Schemas["ModListItem"];
export type ModSettingFile = Schemas["ModSettingFile"];
export type ErrorResponse = Schemas["ErrorResponse"];
export type OkResponse = Schemas["OkResponse"];

// ── hand-narrowed shapes (endpoints without response_model) ──────

/** `GET /api/status` — `{ online: boolean }`. */
export interface AppStatus {
  online: boolean;
}

/** `GET /api/steamcmd/check` — probe endpoint, 200 even on failure. */
export interface SteamcmdCheck {
  ok?: boolean;
  msg?: string;
}

/**
 * `POST /api/auto-update/run` — 200 body.
 *
 * A check that is already running is a 409 (`ConflictError`), never a 200 with
 * `ok:false`; the client branches on `ApiError.status` instead.
 */
export interface AutoUpdateResult {
  checked?: number;
  outdated?: number;
  queued?: number;
}

/** `GET /api/auto-update/status`. */
export interface AutoUpdateStatus {
  running: boolean;
}

/** One row of `GET /api/mods/check-updates`. */
export interface UpdateItem {
  workshop_id: string;
  name: string;
  folder: string;
  remote_title?: string;
  time_updated?: number;
  file_description?: string;
}

/**
 * `GET /api/mods/check-updates`.
 *
 * A check whose Steam batches partially failed still answers 200: `partial`
 * marks the list as incomplete and the batch counters say how incomplete.
 * Only a check where every batch failed is a 502.
 */
export interface CheckUpdatesResult {
  updates?: UpdateItem[];
  partial?: boolean;
  failed_batches?: number;
  total_batches?: number;
}

/** `GET /api/mods/health` — `{ mods?: { folder, status }[] }`. */
export interface ModHealthResult {
  mods?: { folder: string; status: string }[];
}

/** `GET /api/mods/compatibility`. */
export interface ModCompatibility {
  rimworld_version?: string | null;
  groups?: {
    incompatible?: { folder: string }[];
    unknown?: { folder: string }[];
  };
  [key: string]: unknown;
}

/** `GET /api/queue` is typed; the WS payload carries the same item shape. */
export type QueueItems = QueueItem[];

// ── event console ────────────────────────────────────────────────

export type EventLevel = "info" | "success" | "warn" | "error";

export type EventCategory =
  | "notify"
  | "queue"
  | "update"
  | "download"
  | "connection"
  | "history"
  | "system";

/** One row of the bottom event console (`GET /api/events`). */
export interface AppEvent {
  id: number;
  /** ISO 8601 timestamp. */
  ts: string;
  level: EventLevel;
  category: EventCategory;
  message: string;
  detail?: string;
}

export interface EventsResponse {
  items?: AppEvent[];
  total?: number;
}

export interface EventCreateResponse {
  ok?: boolean;
  item?: AppEvent;
}

export interface EventClearResponse {
  ok?: boolean;
  deleted?: number;
}
