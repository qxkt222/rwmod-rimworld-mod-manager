/**
 * DownloadPanel workshop-cache block — stats rendering, refresh, and the
 * clean flow (ConfirmDialog → POST → refresh → toast → dashboard bump).
 * Network is stubbed at the HTTP boundary with MSW.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { WorkshopCacheResponse } from "../../src/api/types";
import { ToastViewport } from "../../src/components/ToastViewport";
import { DownloadPanel } from "../../src/panels/DownloadPanel";
import { getRevision, resetBus } from "../../src/store/bus";
import { useTransferStore } from "../../src/store/transfer";
import { resetUI } from "../../src/store/ui";
import { server } from "./setup";

function cacheResponse(overrides: Partial<WorkshopCacheResponse> = {}): WorkshopCacheResponse {
  return {
    content_dir: "C:/steamcmd/steamapps/workshop/content/294100",
    exists: true,
    total_items: 2,
    total_bytes: 1536,
    installed_items: 1,
    installed_bytes: 1024,
    orphan_items: 1,
    orphan_bytes: 512,
    items: [
      {
        workshop_id: "111",
        bytes: 1024,
        files: 3,
        modified_at: 1_700_000_000,
        installed: true,
        folder: "Harmony",
      },
      {
        workshop_id: "222",
        bytes: 512,
        files: 2,
        modified_at: 1_700_000_100,
        installed: false,
        folder: null,
      },
    ],
    ...overrides,
  };
}

beforeEach(() => {
  localStorage.clear();
  resetUI();
  resetBus();
  useTransferStore.getState().clear("download");
});

afterEach(() => {
  cleanup();
  resetUI();
  resetBus();
  server.resetHandlers();
});

describe("DownloadPanel workshop cache", () => {
  it("loads on mount and renders totals, rows and installed/orphan badges", async () => {
    server.use(
      http.get("*/api/cache/workshop", () => HttpResponse.json(cacheResponse())),
    );

    render(<DownloadPanel />);

    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 2 项"),
    );
    const summary = screen.getByTestId("status-cache-summary");
    expect(summary).toHaveTextContent("1.5 KB");
    expect(summary).toHaveTextContent("未安装 1 项");
    expect(summary).toHaveTextContent("512 B");

    const section = screen.getByTestId("workshop-cache-section");
    const installedRow = within(section).getByTestId("item-cache-111");
    const orphanRow = within(section).getByTestId("item-cache-222");
    expect(installedRow).toHaveTextContent("111");
    expect(installedRow).toHaveTextContent("1.0 KB");
    expect(installedRow).toHaveTextContent("3 个文件");
    expect(installedRow).toHaveTextContent("已安装");
    expect(installedRow).toHaveTextContent("Harmony");
    expect(orphanRow).toHaveTextContent("222");
    expect(orphanRow).toHaveTextContent("未安装");
    expect(screen.getByTestId("action-clean-workshop-cache")).not.toBeDisabled();
  });

  it("cleans orphans through ConfirmDialog, refreshes the list, toasts and bumps dashboard", async () => {
    let cleanCalls = 0;
    let postBody: unknown = null;
    let gets = 0;
    const initial = cacheResponse();
    const afterClean = cacheResponse({
      total_items: 1,
      total_bytes: 1024,
      orphan_items: 0,
      orphan_bytes: 0,
      items: initial.items.slice(0, 1),
    });

    server.use(
      http.get("*/api/cache/workshop", () => {
        gets += 1;
        return HttpResponse.json(gets === 1 ? initial : afterClean);
      }),
      http.post("*/api/cache/workshop/clean", async ({ request }) => {
        cleanCalls += 1;
        postBody = await request.json();
        return HttpResponse.json({
          removed: 1,
          freed_bytes: 512,
          removed_ids: ["222"],
          skipped: [],
        });
      }),
    );

    render(
      <>
        <DownloadPanel />
        <ToastViewport />
      </>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 2 项"),
    );
    const beforeBump = getRevision("dashboard");

    fireEvent.click(screen.getByTestId("action-clean-workshop-cache"));

    const dialog = screen.getByTestId("dialog-cache-clean");
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveTextContent("将删除 1 项未安装缓存");
    expect(dialog).toHaveTextContent("512 B");
    expect(cleanCalls).toBe(0);

    fireEvent.click(within(dialog).getByRole("button", { name: "清理" }));

    await waitFor(() =>
      expect(screen.getByTestId("status-toast")).toHaveTextContent("已清理 1 项缓存"),
    );
    expect(screen.getByTestId("status-toast")).toHaveTextContent("512 B");
    expect(cleanCalls).toBe(1);
    expect(postBody).toEqual({ orphan_only: true });
    expect(screen.queryByTestId("dialog-cache-clean")).not.toBeInTheDocument();
    expect(getRevision("dashboard")).toBe(beforeBump + 1);

    // List refreshed: only the installed item remains; clean is disabled.
    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 1 项"),
    );
    expect(screen.queryByTestId("item-cache-222")).not.toBeInTheDocument();
    expect(screen.getByTestId("item-cache-111")).toBeInTheDocument();
    expect(screen.getByTestId("action-clean-workshop-cache")).toBeDisabled();
    expect(gets).toBeGreaterThanOrEqual(2);
  });

  it("cancelling the dialog sends no POST", async () => {
    let cleanCalls = 0;
    server.use(
      http.get("*/api/cache/workshop", () => HttpResponse.json(cacheResponse())),
      http.post("*/api/cache/workshop/clean", () => {
        cleanCalls += 1;
        return HttpResponse.json({ removed: 0, freed_bytes: 0, removed_ids: [], skipped: [] });
      }),
    );

    render(<DownloadPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 2 项"),
    );

    fireEvent.click(screen.getByTestId("action-clean-workshop-cache"));
    const dialog = screen.getByTestId("dialog-cache-clean");
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));

    await waitFor(() => expect(screen.queryByTestId("dialog-cache-clean")).not.toBeInTheDocument());
    expect(cleanCalls).toBe(0);
  });

  it("shows the toast and keeps the dialog when clean fails", async () => {
    server.use(
      http.get("*/api/cache/workshop", () => HttpResponse.json(cacheResponse())),
      http.post("*/api/cache/workshop/clean", () =>
        HttpResponse.json({ error: "ConfigError", detail: "缓存目录已被移除" }, { status: 400 }),
      ),
    );

    render(
      <>
        <DownloadPanel />
        <ToastViewport />
      </>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 2 项"),
    );

    fireEvent.click(screen.getByTestId("action-clean-workshop-cache"));
    fireEvent.click(
      within(screen.getByTestId("dialog-cache-clean")).getByRole("button", { name: "清理" }),
    );

    await waitFor(() =>
      expect(screen.getByTestId("status-toast")).toHaveTextContent("缓存目录已被移除"),
    );
    expect(screen.getByTestId("status-toast")).toHaveAttribute("data-type", "error");
    expect(screen.getByTestId("item-cache-222")).toBeInTheDocument();
  });

  it("shows the empty state when the cache directory does not exist", async () => {
    server.use(
      http.get("*/api/cache/workshop", () =>
        HttpResponse.json(
          cacheResponse({
            exists: false,
            total_items: 0,
            total_bytes: 0,
            installed_items: 0,
            installed_bytes: 0,
            orphan_items: 0,
            orphan_bytes: 0,
            items: [],
          }),
        ),
      ),
    );

    render(<DownloadPanel />);

    await waitFor(() =>
      expect(screen.getByTestId("status-cache-empty")).toHaveTextContent("未找到 Workshop 缓存目录"),
    );
    expect(screen.getByTestId("action-clean-workshop-cache")).toBeDisabled();
  });

  it("refresh re-fetches the cache summary", async () => {
    let gets = 0;
    server.use(
      http.get("*/api/cache/workshop", () => {
        gets += 1;
        return HttpResponse.json(
          cacheResponse(
            gets === 1
              ? {}
              : {
                  total_items: 3,
                  total_bytes: 2048,
                  orphan_items: 2,
                  orphan_bytes: 1024,
                },
          ),
        );
      }),
    );

    render(<DownloadPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 2 项"),
    );

    fireEvent.click(screen.getByTestId("action-refresh-workshop-cache"));
    await waitFor(() =>
      expect(screen.getByTestId("status-cache-summary")).toHaveTextContent("共 3 项"),
    );
    expect(gets).toBe(2);
  });
});
