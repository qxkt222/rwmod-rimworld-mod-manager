/**
 * Conflict entry points outside the dialog: clickable conflict events in the
 * event console, the `conflict_pending` queue row and the WS `queue_update`
 * bridge. Network is stubbed at the HTTP boundary with MSW.
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { dispatchWSMessage } from "../../src/api/ws";
import type { AppEvent, ConflictItem } from "../../src/api/types";
import { EventConsole, parseConflictEvent } from "../../src/components/EventConsole";
import { QueuePanel } from "../../src/panels/QueuePanel";
import { resetConflicts, useConflictsStore } from "../../src/store/conflicts";
import { resetEvents, useEventsStore } from "../../src/store/events";
import { useQueueStore } from "../../src/store/queue";
import { resetUI } from "../../src/store/ui";
import { useUpdatesStore } from "../../src/store/updates";
import { server } from "./setup";

const CONFLICT_ID = 5;
const CONFLICT: ConflictItem = {
  id: CONFLICT_ID,
  instance_id: "default",
  workshop_id: "333",
  folder: "ModC",
  staging_dir: "C:/tmp/staging/333",
  manifest_id: "m-5",
  files: [{ path: "About/About.xml", reason: "modified", old_sha1: "a", new_sha1: "b" }],
  status: "pending",
  created_at: 1_700_000_000,
};

const CONFLICT_DETAIL = JSON.stringify({ conflict_id: CONFLICT_ID, workshop_id: "333" });

const EVENTS: AppEvent[] = [
  {
    id: 21,
    ts: "2026-12-05T10:00:00Z",
    level: "warn",
    category: "download",
    message: "发现本地修改冲突：ModC",
    detail: CONFLICT_DETAIL,
  },
  {
    id: 22,
    ts: "2026-12-05T10:00:01Z",
    level: "success",
    category: "queue",
    message: "下载完成 1 个任务",
    detail: "",
  },
  {
    id: 23,
    ts: "2026-12-05T10:00:02Z",
    level: "info",
    category: "download",
    message: "普通下载事件（detail 非 JSON）",
    detail: "just text",
  },
  {
    id: 24,
    ts: "2026-12-05T10:00:03Z",
    level: "success",
    category: "system",
    message: "冲突已解决：ModC",
    detail: CONFLICT_DETAIL,
  },
];

function resetQueueStores() {
  useQueueStore.setState({
    items: [],
    paused: false,
    wsState: "connecting",
    status: "idle",
    error: null,
  });
  useUpdatesStore.setState({
    autoUpdateRunning: false,
    error: null,
    checkStatus: "idle",
    outdated: [],
    partial: false,
    failedBatches: 0,
    totalBatches: 0,
  });
}

function eventsHandlers() {
  return [
    http.get("*/api/events", () => HttpResponse.json({ items: EVENTS, total: EVENTS.length })),
    http.get("*/api/history", () => HttpResponse.json({ items: [] })),
    http.post("*/api/events", async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ok: true, item: { id: 99, ts: "2026-12-05T10:00:00Z", ...body } });
    }),
  ];
}

beforeEach(() => {
  localStorage.clear();
  resetConflicts();
  resetEvents();
  resetUI();
  resetQueueStores();
});

afterEach(() => {
  cleanup();
  resetConflicts();
  resetEvents();
  resetQueueStores();
  server.resetHandlers();
});

describe("parseConflictEvent", () => {
  it("recognises download/system events whose detail carries a numeric conflict_id", () => {
    expect(parseConflictEvent(EVENTS[0]!)).toEqual({
      conflict_id: CONFLICT_ID,
      workshop_id: "333",
    });
    expect(parseConflictEvent(EVENTS[3]!)).toEqual({
      conflict_id: CONFLICT_ID,
      workshop_id: "333",
    });
    expect(parseConflictEvent(EVENTS[1]!)).toBeNull();
    expect(parseConflictEvent(EVENTS[2]!)).toBeNull();
    expect(
      parseConflictEvent({
        id: 1,
        ts: "2026-12-05T10:00:00Z",
        level: "warn",
        category: "download",
        message: "x",
        detail: JSON.stringify({ workshop_id: "333" }),
      }),
    ).toBeNull();
  });
});

describe("EventConsole conflict entry", () => {
  it("clicking a conflict event opens the dialog and loads pending conflicts", async () => {
    server.use(
      ...eventsHandlers(),
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [CONFLICT] })),
    );

    render(<EventConsole />);
    const row = await screen.findByTestId("console-item-21");
    const plain = screen.getByTestId("console-item-22");
    expect(row).toHaveAttribute("role", "button");
    expect(row).toHaveAttribute("data-conflict-id", String(CONFLICT_ID));
    expect(plain).not.toHaveAttribute("role");

    fireEvent.click(row);

    await waitFor(() => expect(useConflictsStore.getState().open).toBe(true));
    await waitFor(() => expect(useConflictsStore.getState().conflicts).toHaveLength(1));
  });

  it("activates conflict events from the keyboard (Enter / Space)", async () => {
    server.use(
      ...eventsHandlers(),
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [CONFLICT] })),
    );

    render(<EventConsole />);
    const row = await screen.findByTestId("console-item-24");
    fireEvent.keyDown(row, { key: "Enter" });
    await waitFor(() => expect(useConflictsStore.getState().open).toBe(true));

    resetConflicts();
    fireEvent.keyDown(row, { key: " " });
    await waitFor(() => expect(useConflictsStore.getState().open).toBe(true));
  });

  it("ignores plain events and non-JSON download events", async () => {
    server.use(
      ...eventsHandlers(),
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [] })),
    );

    render(<EventConsole />);
    const plain = await screen.findByTestId("console-item-22");
    const nonJson = screen.getByTestId("console-item-23");
    expect(nonJson).not.toHaveAttribute("role");
    fireEvent.click(plain);
    fireEvent.click(nonJson);
    expect(useConflictsStore.getState().open).toBe(false);
  });
});

describe("QueuePanel conflict_pending row", () => {
  it("shows 待确认 without progress and reopens the dialog from the row", async () => {
    server.use(
      http.get("*/api/queue", () =>
        HttpResponse.json({
          items: [
            {
              id: "444",
              name: "ModD",
              status: "conflict_pending",
              msg: "",
              progress: 0.7,
              downloaded: 700,
              total: 1000,
              speed_bps: 12345,
            },
          ],
          paused: false,
        }),
      ),
      http.get("*/api/auto-update/status", () => HttpResponse.json({ running: false })),
      http.get("*/api/mods/locks", () =>
        HttpResponse.json({ instance_id: "default", locked_ids: [] }),
      ),
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [CONFLICT] })),
    );

    const { container } = render(<QueuePanel />);
    const row = await screen.findByTestId("item-queue-444");

    expect(row).toHaveTextContent("待确认");
    expect(row).not.toHaveTextContent("conflict_pending");
    expect(row).not.toHaveTextContent("70%");
    expect(container.querySelector(".pa-queue-progress")).toBeNull();
    expect(container.querySelector(".pa-queue-meta")).toBeNull();

    const reopen = screen.getByTestId("action-reopen-conflicts");
    expect(reopen).toBeVisible();
    // Not removable like pending/downloading rows.
    expect(screen.queryByTestId("action-queue-remove-444")).not.toBeInTheDocument();

    fireEvent.click(reopen);
    await waitFor(() => expect(useConflictsStore.getState().open).toBe(true));
    await waitFor(() => expect(useConflictsStore.getState().conflicts).toHaveLength(1));
  });
});

describe("WS queue_update conflict_pending", () => {
  it("refreshes conflicts and auto-opens the dialog when a row enters conflict_pending", async () => {
    const listSpy = vi.fn();
    server.use(
      http.get("*/api/conflicts", () => {
        listSpy();
        return HttpResponse.json({ conflicts: [CONFLICT] });
      }),
      http.get("*/api/events", () => HttpResponse.json({ items: EVENTS, total: EVENTS.length })),
      http.post("*/api/events", () => HttpResponse.json({ ok: true, item: EVENTS[1] })),
    );

    // Seed the same row so logQueueTransitions does not append an event.
    const item = { id: "444", name: "ModD", status: "conflict_pending" };
    useQueueStore.setState({ items: [item] });
    dispatchWSMessage({ type: "queue_update", items: [item] });

    await waitFor(() => expect(listSpy).toHaveBeenCalled());
    await waitFor(() => expect(useConflictsStore.getState().open).toBe(true));
    expect(useConflictsStore.getState().conflicts).toHaveLength(1);

    // The backend-written conflict event (not pushed over WS) was pulled in.
    await waitFor(() =>
      expect(useEventsStore.getState().events.some((event) => event.id === 21)).toBe(true),
    );

    // A plain queue update without conflict_pending rows does not refresh.
    const calls = listSpy.mock.calls.length;
    dispatchWSMessage({ type: "queue_update", items: [{ id: "444", status: "done" }] });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(listSpy.mock.calls.length).toBe(calls);
  });

  it("requests /api/conflicts only once for repeated identical queue_update snapshots", async () => {
    const listSpy = vi.fn();
    server.use(
      http.get("*/api/conflicts", () => {
        listSpy();
        return HttpResponse.json({ conflicts: [CONFLICT] });
      }),
      http.get("*/api/events", () => HttpResponse.json({ items: [], total: 0 })),
      http.post("*/api/events", () => HttpResponse.json({ ok: true, item: EVENTS[1] })),
    );

    const pending = { id: "777", name: "ModE", status: "conflict_pending" };
    useQueueStore.setState({ items: [] });
    dispatchWSMessage({ type: "queue_update", items: [pending] });
    await waitFor(() => expect(listSpy).toHaveBeenCalledTimes(1));

    // Same conflict_pending id set, merely progress/other fields changing.
    dispatchWSMessage({ type: "queue_update", items: [pending] });
    dispatchWSMessage({
      type: "queue_update",
      items: [{ ...pending, progress: 42 }],
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(listSpy).toHaveBeenCalledTimes(1);
  });

  it("pulls backend events on queue_update and throttles rapid progress frames", async () => {
    const eventsSpy = vi.fn();
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [] })),
      http.get("*/api/events", () => {
        eventsSpy();
        return HttpResponse.json({ items: EVENTS, total: EVENTS.length });
      }),
      http.post("*/api/events", () => HttpResponse.json({ ok: true, item: EVENTS[1] })),
    );

    const running = { id: "900", name: "ModF", status: "downloading", progress: 10 };
    useQueueStore.setState({ items: [running] });
    for (let i = 0; i < 5; i += 1) {
      dispatchWSMessage({ type: "queue_update", items: [{ ...running, progress: 10 + i }] });
    }

    await waitFor(() => expect(eventsSpy).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(useEventsStore.getState().events.some((event) => event.id === 21)).toBe(true),
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(eventsSpy).toHaveBeenCalledTimes(1);
  });
});
