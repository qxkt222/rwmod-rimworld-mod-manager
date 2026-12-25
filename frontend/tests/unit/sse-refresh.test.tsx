/**
 * SSE transfer streams (download / collection / import) refresh the events
 * and conflicts stores when a meaningful frame arrives. The backend's parallel
 * engine writes pending conflicts and events during a direct SSE download,
 * which never goes through the queue/WS bridge — so the transfer store pulls
 * them itself, throttled. `openSSE` is mocked so frames can be driven
 * deterministically; HTTP responses stay behind MSW.
 */
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ConflictItem } from "../../src/api/types";
import { resetConflicts, useConflictsStore } from "../../src/store/conflicts";
import { resetEvents, useEventsStore } from "../../src/store/events";
import { useTransferStore } from "../../src/store/transfer";
import { server } from "./setup";

type FrameHandlers = {
  onMessage?: (data: unknown) => void;
  onError?: (error: unknown) => void;
};

const sse = vi.hoisted(() => ({
  handlers: null as FrameHandlers | null,
  close: vi.fn(),
}));

vi.mock("../../src/api/sse", () => ({
  openSSE: (_url: string, handlers: FrameHandlers) => {
    sse.handlers = handlers;
    return {
      get closed() {
        return false;
      },
      close: sse.close,
    };
  },
}));

const CONFLICT: ConflictItem = {
  id: 7,
  instance_id: "default",
  workshop_id: "333",
  folder: "ModC",
  staging_dir: "C:/tmp/staging/333",
  manifest_id: "m-7",
  files: [{ path: "About/About.xml", reason: "modified", old_sha1: "a", new_sha1: "b" }],
  status: "pending",
  created_at: 1_700_000_000,
};

function emit(data: unknown): void {
  sse.handlers?.onMessage?.(data);
}

function spyHandlers() {
  const eventsSpy = vi.fn();
  const conflictsSpy = vi.fn();
  const handlers = [
    http.get("*/api/events", () => {
      eventsSpy();
      return HttpResponse.json({ items: [], total: 0 });
    }),
    http.get("*/api/conflicts", () => {
      conflictsSpy();
      return HttpResponse.json({ conflicts: [] });
    }),
  ];
  return { eventsSpy, conflictsSpy, handlers };
}

function resetTransfer() {
  const transfer = useTransferStore.getState();
  transfer.clear("download");
  transfer.clear("collection");
  transfer.clear("import");
}

beforeEach(() => {
  sse.handlers = null;
  resetTransfer();
  resetConflicts();
  resetEvents();
});

afterEach(() => {
  sse.handlers = null;
  resetTransfer();
  resetConflicts();
  resetEvents();
});

describe("SSE transfer stream refresh", () => {
  it("refreshes events and conflicts once on an ok frame", async () => {
    const { eventsSpy, conflictsSpy, handlers } = spyHandlers();
    server.use(...handlers);

    useTransferStore.getState().startStream("download", "/api/download/stream");
    expect(sse.handlers?.onMessage).toBeTypeOf("function");
    emit({ event: "ok", line: "Mod 123 下载完成", percent: 100 });

    await vi.waitFor(() => expect(eventsSpy).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(conflictsSpy).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(eventsSpy).toHaveBeenCalledTimes(1);
    expect(conflictsSpy).toHaveBeenCalledTimes(1);
  });

  it("throttles a burst of ok frames to one immediate + one trailing refresh", async () => {
    const { eventsSpy, conflictsSpy, handlers } = spyHandlers();
    server.use(...handlers);

    useTransferStore.getState().startStream("download", "/api/download/stream");
    for (let i = 0; i < 5; i += 1) {
      emit({ event: "ok", line: `Mod ${i} ok`, percent: 20 * (i + 1) });
    }

    await vi.waitFor(() => expect(eventsSpy).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(conflictsSpy).toHaveBeenCalledTimes(1));

    // Still inside the 1.5s window: no further request yet.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(eventsSpy).toHaveBeenCalledTimes(1);
    expect(conflictsSpy).toHaveBeenCalledTimes(1);

    // One trailing refresh picks up the last frame once the burst goes quiet.
    await vi.waitFor(() => expect(eventsSpy).toHaveBeenCalledTimes(2), { timeout: 2_500 });
    await vi.waitFor(() => expect(conflictsSpy).toHaveBeenCalledTimes(2), { timeout: 2_500 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(eventsSpy).toHaveBeenCalledTimes(2);
    expect(conflictsSpy).toHaveBeenCalledTimes(2);
  });

  it("does not refresh on progress, start or skip frames", async () => {
    const { eventsSpy, conflictsSpy, handlers } = spyHandlers();
    server.use(...handlers);

    useTransferStore.getState().startStream("download", "/api/download/stream");
    emit({ event: "start", msg: "开始" });
    emit({ event: "progress", msg: "50%", percent: 50 });
    emit({ event: "progress", msg: "80%", percent: 80 });
    emit({ event: "skip", msg: "跳过" });

    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(eventsSpy).not.toHaveBeenCalled();
    expect(conflictsSpy).not.toHaveBeenCalled();
  });

  it("auto-opens the conflict dialog when a done frame reveals a new conflict", async () => {
    server.use(
      http.get("*/api/events", () => HttpResponse.json({ items: [], total: 0 })),
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [CONFLICT] })),
    );

    useTransferStore.getState().startStream("collection", "/api/collection/stream/1");
    emit({ event: "done", msg: "合集下载完成", percent: 100 });

    await vi.waitFor(() => expect(useConflictsStore.getState().open).toBe(true));
    expect(useConflictsStore.getState().conflicts).toHaveLength(1);
    expect(useConflictsStore.getState().conflicts[0]?.id).toBe(CONFLICT.id);
    // Existing terminal frame handling is untouched.
    expect(useTransferStore.getState().channels.collection.streaming).toBe(false);
    expect(useTransferStore.getState().channels.collection.lines).toContain("合集下载完成");
  });

  it("refreshes on warn/fail frames for the import channel", async () => {
    const { eventsSpy, conflictsSpy, handlers } = spyHandlers();
    server.use(...handlers);

    useTransferStore.getState().startStream("import", "/api/import/stream");
    emit({ event: "fail", msg: "导入失败" });

    await vi.waitFor(() => expect(eventsSpy).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(conflictsSpy).toHaveBeenCalledTimes(1));
    const channel = useTransferStore.getState().channels.import;
    expect(channel.streaming).toBe(false);
    expect(channel.error).toBe("导入失败");
  });
});
