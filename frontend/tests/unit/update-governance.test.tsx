/**
 * v0.10 update governance — ModsPanel lock toggle, pre-update preview dialog
 * on DashboardPanel / QueuePanel, locked badges in the update list.
 *
 * Network is stubbed at the HTTP boundary with MSW; assertions cover only
 * user-visible behaviour (rows, badges, dialog, toasts, request bodies).
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { ModEntry, UpdateItem } from "../../src/api/types";
import { ToastViewport } from "../../src/components/ToastViewport";
import { DashboardPanel } from "../../src/panels/DashboardPanel";
import { ModsPanel } from "../../src/panels/ModsPanel";
import { QueuePanel } from "../../src/panels/QueuePanel";
import { resetBus } from "../../src/store/bus";
import { resetLocks, useLocksStore } from "../../src/store/locks";
import { useModsStore } from "../../src/store/mods";
import { useQueueStore } from "../../src/store/queue";
import { resetUI } from "../../src/store/ui";
import { useUpdatesStore } from "../../src/store/updates";
import { server } from "./setup";

function modEntry(folder: string, workshopId: string, packageId?: string): ModEntry {
  return {
    folder,
    name: folder,
    package_id: packageId ?? `pkg.${folder}`,
    workshop_id: workshopId,
    active: true,
  };
}

const OUTDATED: UpdateItem[] = [
  {
    workshop_id: "111",
    name: "Locked Mod",
    folder: "LockedMod",
    remote_title: "Locked Mod",
    time_updated: 1_700_000_000,
    file_description: "",
  },
  {
    workshop_id: "222",
    name: "Free Mod",
    folder: "FreeMod",
    remote_title: "Free Mod",
    time_updated: 1_700_000_100,
    file_description: "",
  },
];

beforeEach(() => {
  localStorage.clear();
  resetUI();
  resetBus();
  resetLocks();
  useUpdatesStore.setState({
    autoUpdateRunning: false,
    error: null,
    checkStatus: "idle",
    outdated: [],
    partial: false,
    failedBatches: 0,
    totalBatches: 0,
  });
  useModsStore.setState({
    items: [],
    onlyActive: false,
    selectedIds: [],
    health: {},
    compat: null,
    status: "idle",
    error: null,
  });
  useQueueStore.setState({ items: [], paused: false, status: "idle", error: null });
});

afterEach(() => {
  cleanup();
  server.resetHandlers();
});

// ── ModsPanel lock toggle ──────────────────────────────────────────

describe("ModsPanel mod locks", () => {
  it("loads locks, marks locked rows and posts the new list on toggle", async () => {
    const posted: string[][] = [];
    server.use(
      http.get("*/api/mods", () =>
        HttpResponse.json([modEntry("ModA", "111"), modEntry("ModB", "222")]),
      ),
      http.get("*/api/mods/health", () => HttpResponse.json({ mods: [] })),
      http.get("*/api/mods/compatibility", () => HttpResponse.json({ groups: {} })),
      http.get("*/api/mods/locks", () =>
        HttpResponse.json({ instance_id: "default", locked_ids: ["111"] }),
      ),
      http.post("*/api/mods/locks", async ({ request }) => {
        const body = (await request.json()) as { locked_ids: string[] };
        posted.push(body.locked_ids);
        return HttpResponse.json({
          instance_id: "default",
          locked_ids: Array.from(new Set(body.locked_ids)),
        });
      }),
    );

    render(
      <>
        <ModsPanel />
        <ToastViewport />
      </>,
    );

    const lock111 = await screen.findByTestId("action-toggle-lock-111");
    expect(lock111).toHaveAttribute("aria-pressed", "true");
    expect(lock111).toHaveTextContent("已锁定");
    expect(screen.getByTestId("status-mod-locked-111")).toBeInTheDocument();
    expect(screen.getByTestId("item-mod-pkg.ModA")).toHaveAttribute("data-locked", "1");

    const lock222 = screen.getByTestId("action-toggle-lock-222");
    expect(lock222).toHaveAttribute("aria-pressed", "false");
    expect(lock222).toHaveTextContent("锁定");
    expect(screen.queryByTestId("status-mod-locked-222")).not.toBeInTheDocument();
    expect(screen.getByTestId("item-mod-pkg.ModB")).toHaveAttribute("data-locked", "0");

    // Lock the second mod → POST carries both ids.
    fireEvent.click(lock222);
    await waitFor(() => expect(posted).toEqual([["111", "222"]]));
    await waitFor(() => expect(screen.getByTestId("action-toggle-lock-222")).toHaveTextContent("已锁定"));
    expect(screen.getByTestId("action-toggle-lock-222")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("status-toasts")).toHaveTextContent("已锁定 222");

    // Unlock the first mod → POST carries only the remaining lock.
    fireEvent.click(screen.getByTestId("action-toggle-lock-111"));
    await waitFor(() => expect(posted).toEqual([["111", "222"], ["222"]]));
    await waitFor(() => expect(screen.getByTestId("action-toggle-lock-111")).toHaveTextContent("锁定"));
    expect(screen.getByTestId("action-toggle-lock-111")).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByTestId("status-mod-locked-111")).not.toBeInTheDocument();
    expect(screen.getByTestId("status-toasts")).toHaveTextContent("已解锁 111");
    expect(useLocksStore.getState().lockedIds).toEqual(["222"]);
  });

  it("keeps the previous locks and toasts when the POST fails", async () => {
    server.use(
      http.get("*/api/mods", () => HttpResponse.json([modEntry("ModA", "111")])),
      http.get("*/api/mods/health", () => HttpResponse.json({ mods: [] })),
      http.get("*/api/mods/compatibility", () => HttpResponse.json({ groups: {} })),
      http.get("*/api/mods/locks", () =>
        HttpResponse.json({ instance_id: "default", locked_ids: [] }),
      ),
      http.post("*/api/mods/locks", () =>
        HttpResponse.json({ error: "InternalError", detail: "磁盘满" }, { status: 500 }),
      ),
    );

    render(
      <>
        <ModsPanel />
        <ToastViewport />
      </>,
    );

    const lock = await screen.findByTestId("action-toggle-lock-111");
    fireEvent.click(lock);

    await waitFor(() => expect(screen.getByTestId("status-toasts")).toHaveTextContent("锁定失败"));
    expect(lock).toHaveAttribute("aria-pressed", "false");
    expect(useLocksStore.getState().lockedIds).toEqual([]);
  });
});

// ── DashboardPanel preview flow ────────────────────────────────────

describe("DashboardPanel update preview", () => {
  function mockDashboard() {
    server.use(
      http.get("*/api/dashboard", () =>
        HttpResponse.json({
          mods_count: 2,
          updates_pending: 2,
          disk_usage_mb: 12,
          recent_activity: [],
        }),
      ),
    );
  }

  it("toasts 所有 Mod 均为最新版本 and never calls run when the preview is empty", async () => {
    let runCalls = 0;
    mockDashboard();
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({ updates: [], total: 0, locked_count: 0, updatable_count: 0 }),
      ),
      http.post("*/api/auto-update/run", () => {
        runCalls += 1;
        return HttpResponse.json({ checked: 0, outdated: 0, queued: 0 });
      }),
    );

    render(
      <>
        <DashboardPanel />
        <ToastViewport />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("status-dashboard-mods")).toHaveTextContent("2"));

    fireEvent.click(screen.getByTestId("action-auto-update"));

    await waitFor(() =>
      expect(screen.getByTestId("status-toasts")).toHaveTextContent("所有 Mod 均为最新版本"),
    );
    expect(runCalls).toBe(0);
    expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument();
  });

  it("shows the preview dialog with locked rows greyed; cancel sends no request", async () => {
    let runCalls = 0;
    mockDashboard();
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({
          updates: [
            { workshop_id: "111", name: "Locked Mod", folder: "LockedMod", locked: true },
            { workshop_id: "222", name: "Free Mod", folder: "FreeMod", locked: false },
          ],
          total: 2,
          locked_count: 1,
          updatable_count: 1,
        }),
      ),
      http.post("*/api/auto-update/run", () => {
        runCalls += 1;
        return HttpResponse.json({ checked: 2, outdated: 1, queued: 1 });
      }),
    );

    render(
      <>
        <DashboardPanel />
        <ToastViewport />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("status-dashboard-mods")).toHaveTextContent("2"));

    fireEvent.click(screen.getByTestId("action-auto-update"));

    const dialog = await screen.findByTestId("dialog-update-preview");
    expect(dialog).toHaveTextContent("已跳过 1 个锁定的 Mod");
    const lockedRow = within(dialog).getByTestId("update-preview-item-111");
    expect(lockedRow).toHaveAttribute("data-locked", "1");
    expect(lockedRow).toHaveTextContent("Locked Mod");
    expect(lockedRow).toHaveTextContent("111");
    expect(lockedRow).toHaveTextContent("已锁定，不参与一键更新");
    const freeRow = within(dialog).getByTestId("update-preview-item-222");
    expect(freeRow).toHaveAttribute("data-locked", "0");
    expect(freeRow).toHaveTextContent("Free Mod");

    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument());
    expect(runCalls).toBe(0);
  });

  it("confirming 开始更新 calls run once and reports the queued count", async () => {
    let runCalls = 0;
    mockDashboard();
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({
          updates: [
            { workshop_id: "111", name: "Locked Mod", folder: "LockedMod", locked: true },
            { workshop_id: "222", name: "Free Mod", folder: "FreeMod", locked: false },
          ],
          total: 2,
          locked_count: 1,
          updatable_count: 1,
        }),
      ),
      http.post("*/api/auto-update/run", () => {
        runCalls += 1;
        return HttpResponse.json({ checked: 2, outdated: 1, queued: 1 });
      }),
      http.get("*/api/queue", () =>
        HttpResponse.json({ items: [{ id: "222", status: "done" }], paused: false }),
      ),
    );

    render(
      <>
        <DashboardPanel />
        <ToastViewport />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("status-dashboard-mods")).toHaveTextContent("2"));

    fireEvent.click(screen.getByTestId("action-auto-update"));
    const dialog = await screen.findByTestId("dialog-update-preview");
    fireEvent.click(within(dialog).getByRole("button", { name: "开始更新" }));

    await waitFor(() => expect(runCalls).toBe(1));
    await waitFor(() =>
      expect(screen.getByTestId("status-toasts")).toHaveTextContent("发现 1 个待更新 Mod"),
    );
    expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument();
    expect(screen.getByTestId("action-auto-update")).toHaveTextContent("1 个已入队");
  });

  it("preview failure surfaces an error toast and never runs", async () => {
    let runCalls = 0;
    mockDashboard();
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({ error: "WorkshopError", detail: "offline" }, { status: 502 }),
      ),
      http.post("*/api/auto-update/run", () => {
        runCalls += 1;
        return HttpResponse.json({ checked: 0, outdated: 0, queued: 0 });
      }),
    );

    render(
      <>
        <DashboardPanel />
        <ToastViewport />
      </>,
    );
    await waitFor(() => expect(screen.getByTestId("status-dashboard-mods")).toHaveTextContent("2"));

    fireEvent.click(screen.getByTestId("action-auto-update"));

    await waitFor(() =>
      expect(screen.getByTestId("status-toasts")).toHaveTextContent("检查失败: offline"),
    );
    expect(runCalls).toBe(0);
    expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument();
  });
});

// ── QueuePanel update list + preview flow ──────────────────────────

describe("QueuePanel update governance", () => {
  function mockQueuePanel(locked: string[]) {
    let runCalls = 0;
    server.use(
      http.get("*/api/queue", () => HttpResponse.json({ items: [], paused: false })),
      http.get("*/api/auto-update/status", () => HttpResponse.json({ running: false })),
      http.get("*/api/mods/locks", () =>
        HttpResponse.json({ instance_id: "default", locked_ids: locked }),
      ),
    );
    return { getRunCalls: () => runCalls, setRunCalls: (n: number) => (runCalls = n) };
  }

  it("marks locked update rows but keeps the single-mod update button enabled", async () => {
    let oneBody: unknown = null;
    mockQueuePanel(["111"]);
    server.use(
      http.post("*/api/queue/add", async ({ request }) => {
        oneBody = await request.json();
        return HttpResponse.json({ added: 1, items: [] });
      }),
    );
    useUpdatesStore.setState({ outdated: OUTDATED, checkStatus: "done" });

    render(<QueuePanel />);

    const row = await screen.findByTestId("item-update-111");
    await waitFor(() =>
      expect(screen.getByTestId("status-update-locked-111")).toHaveTextContent("已锁定"),
    );
    expect(row).toHaveAttribute("data-locked", "1");
    expect(screen.queryByTestId("status-update-locked-222")).not.toBeInTheDocument();

    const oneButton = screen.getByTestId("action-update-one-111");
    expect(oneButton).toBeEnabled();
    fireEvent.click(oneButton);

    await waitFor(() => expect(oneBody).toEqual({ ids: ["111"], force: true }));
  });

  it("previews before updating: cancel sends nothing, confirm runs", async () => {
    const h = mockQueuePanel(["111"]);
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({
          updates: [
            { workshop_id: "111", name: "Locked Mod", folder: "LockedMod", locked: true },
            { workshop_id: "222", name: "Free Mod", folder: "FreeMod", locked: false },
          ],
          total: 2,
          locked_count: 1,
          updatable_count: 1,
        }),
      ),
      http.post("*/api/auto-update/run", () => {
        h.setRunCalls(h.getRunCalls() + 1);
        return HttpResponse.json({ checked: 2, outdated: 1, queued: 1 });
      }),
    );
    useUpdatesStore.setState({ outdated: OUTDATED, checkStatus: "done" });

    render(<QueuePanel />);

    const updateAll = await screen.findByTestId("action-update-all");
    await waitFor(() => expect(screen.getByTestId("status-update-locked-111")).toBeInTheDocument());

    // First click → dialog; cancel → no run request.
    fireEvent.click(updateAll);
    let dialog = await screen.findByTestId("dialog-update-preview");
    expect(dialog).toHaveTextContent("已锁定，不参与一键更新");
    expect(dialog).toHaveTextContent("已跳过 1 个锁定的 Mod");
    fireEvent.click(within(dialog).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument());
    expect(h.getRunCalls()).toBe(0);

    // Second click → confirm → run called, status banner shows the queued count.
    fireEvent.click(updateAll);
    dialog = await screen.findByTestId("dialog-update-preview");
    fireEvent.click(within(dialog).getByRole("button", { name: "开始更新" }));

    await waitFor(() => expect(h.getRunCalls()).toBe(1));
    await waitFor(() =>
      expect(screen.getByTestId("status-update-all")).toHaveTextContent("已开始处理 1 个待更新 Mod"),
    );
  });

  it("toasts 所有 Mod 均为最新版本 without running when the preview is empty", async () => {
    const h = mockQueuePanel([]);
    server.use(
      http.get("*/api/auto-update/preview", () =>
        HttpResponse.json({ updates: [], total: 0, locked_count: 0, updatable_count: 0 }),
      ),
      http.post("*/api/auto-update/run", () => {
        h.setRunCalls(h.getRunCalls() + 1);
        return HttpResponse.json({ checked: 0, outdated: 0, queued: 0 });
      }),
    );
    useUpdatesStore.setState({ outdated: OUTDATED, checkStatus: "done" });

    render(
      <>
        <QueuePanel />
        <ToastViewport />
      </>,
    );
    fireEvent.click(await screen.findByTestId("action-update-all"));

    await waitFor(() =>
      expect(screen.getByTestId("status-toasts")).toHaveTextContent("所有 Mod 均为最新版本"),
    );
    expect(h.getRunCalls()).toBe(0);
    expect(screen.queryByTestId("dialog-update-preview")).not.toBeInTheDocument();
  });
});
