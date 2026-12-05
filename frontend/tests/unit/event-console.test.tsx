/**
 * Bottom event console — collapsed bar, expand/collapse, optimistic append,
 * unread badge and clear. Network is stubbed with MSW at the HTTP boundary.
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { EventConsole } from "../../src/components/EventConsole";
import { appendEvent, resetEvents, useEventsStore } from "../../src/store/events";
import { server } from "./setup";

const BASE_EVENT = {
  id: 7,
  ts: "2026-12-05T10:00:00Z",
  level: "success",
  category: "queue",
  message: "下载完成 2 个任务",
  detail: "",
};

beforeEach(() => {
  localStorage.clear();
  resetEvents();
  server.use(
    http.get("*/api/events", () =>
      HttpResponse.json({ items: [BASE_EVENT], total: 1 }),
    ),
    http.get("*/api/history", () => HttpResponse.json({ items: [] })),
    http.post("*/api/events", async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({
        ok: true,
        item: {
          id: 99,
          ts: "2026-12-05T10:00:01Z",
          detail: "",
          ...body,
        },
      });
    }),
    http.post("*/api/events/clear", () =>
      HttpResponse.json({ ok: true, deleted: 1 }),
    ),
  );
});

afterEach(() => {
  cleanup();
  resetEvents();
  server.resetHandlers();
});

describe("EventConsole", () => {
  it("renders collapsed with the latest persisted event and no unread badge", async () => {
    render(<EventConsole />);

    await waitFor(() =>
      expect(screen.getByTestId("console-events")).toHaveAttribute("data-open", "false"),
    );
    expect(screen.getByTestId("console-events")).toHaveTextContent(BASE_EVENT.message);
    expect(screen.getByTestId("console-unread")).toHaveAttribute("data-zero", "true");
  });

  it("expands on toggle and lists rows", async () => {
    render(<EventConsole />);
    await waitFor(() => expect(screen.getByTestId("console-item-7")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("console-toggle"));

    expect(screen.getByTestId("console-events")).toHaveAttribute("data-open", "true");
    expect(screen.getByTestId("console-item-7")).toBeInTheDocument();
    expect(useEventsStore.getState().open).toBe(true);
  });

  it("appends optimistically and counts unread while collapsed", async () => {
    render(<EventConsole />);
    await waitFor(() => expect(screen.getByTestId("console-item-7")).toBeInTheDocument());

    appendEvent("error", "download", "下载失败：测试模组");

    await waitFor(() =>
      expect(screen.getByTestId("console-events")).toHaveTextContent("下载失败：测试模组"),
    );
    expect(screen.getByTestId("console-unread")).toHaveAttribute("data-zero", "false");
    expect(useEventsStore.getState().events).toHaveLength(2);
  });

  it("clears the feed locally and remotely", async () => {
    render(<EventConsole />);
    await waitFor(() => expect(screen.getByTestId("console-item-7")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("console-clear"));

    await waitFor(() => expect(useEventsStore.getState().events).toHaveLength(0));
    expect(screen.getByTestId("console-events")).toHaveTextContent("暂无事件");
  });
});
