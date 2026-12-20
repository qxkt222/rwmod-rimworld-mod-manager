/**
 * SavesPanel save-health report — clicking 「体检」 fetches the per-save
 * verdict and renders healthy / issues / error states.
 * Network is stubbed at the HTTP boundary with MSW.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { SaveHealthResponse } from "../../src/api/types";
import { SavesPanel } from "../../src/panels/SavesPanel";
import { resetBus } from "../../src/store/bus";
import { useSavesStore } from "../../src/store/saves";
import { resetUI } from "../../src/store/ui";
import { server } from "./setup";

const SAVES = [
  {
    name: "Colony",
    game_version: "1.5.4297 rev1117",
    total_mods: 3,
    missing_count: 0,
    loadable: true,
    completeness: 1,
  },
];

function healthyReport(overrides: Partial<SaveHealthResponse> = {}): SaveHealthResponse {
  return {
    save: "Colony.rws",
    game_version: "1.5.4297 rev1117",
    total_mods: 3,
    ok: true,
    issues: [],
    ...overrides,
  };
}

beforeEach(() => {
  localStorage.clear();
  resetUI();
  resetBus();
  useSavesStore.setState({
    saves: [],
    status: "idle",
    error: null,
    analyzing: false,
    health: null,
    healthFor: null,
    healthStatus: "idle",
    healthError: null,
  });
});

afterEach(() => {
  cleanup();
  resetUI();
  resetBus();
  server.resetHandlers();
});

describe("SavesPanel health check", () => {
  it("renders a healthy report with the ok badge", async () => {
    server.use(
      http.get("*/api/saves", () => HttpResponse.json({ saves: SAVES })),
      http.get("*/api/saves/:name/health", ({ params }) => {
        expect(params.name).toBe("Colony");
        return HttpResponse.json(healthyReport());
      }),
    );

    render(<SavesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-save-0")).toHaveTextContent("Colony"));

    fireEvent.click(screen.getByTestId("action-save-health-0"));

    const report = await screen.findByTestId("save-health-report");
    await waitFor(() => expect(within(report).getByTestId("status-health-ok")).toHaveTextContent("健康"));
    expect(report).toHaveTextContent("Colony.rws");
    expect(report).toHaveTextContent("1.5.4297 rev1117");
    expect(report).toHaveTextContent("3 mods");
    expect(report).toHaveTextContent("未发现问题");
    expect(screen.queryByTestId("status-health-issues")).not.toBeInTheDocument();
  });

  it("renders each issue with severity, mods and suggestion", async () => {
    server.use(
      http.get("*/api/saves", () => HttpResponse.json({ saves: SAVES })),
      http.get("*/api/saves/:name/health", () =>
        HttpResponse.json(
          healthyReport({
            ok: false,
            issues: [
              {
                code: "missing_mod",
                severity: "error",
                message: "存档引用了 1 个未安装的 Mod：ghost.missing",
                mods: ["ghost.missing"],
                suggestion: "使用 download-missing 下载缺失 Mod",
              },
              {
                code: "load_order",
                severity: "warn",
                message: "Harmony 应排在社区 Mod 之前",
                mods: ["brrainz.harmony"],
                suggestion: "在 ModsConfig 中调整加载顺序",
              },
            ],
          }),
        ),
      ),
    );

    render(<SavesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-save-0")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("action-save-health-0"));

    const report = await screen.findByTestId("save-health-report");
    await waitFor(() =>
      expect(within(report).getByTestId("status-health-issues")).toHaveTextContent("2 个问题"),
    );
    expect(screen.queryByTestId("status-health-ok")).not.toBeInTheDocument();

    const first = within(report).getByTestId("item-health-issue-0");
    expect(first).toHaveTextContent("错误");
    expect(first).toHaveTextContent("ghost.missing");
    expect(first).toHaveTextContent("使用 download-missing 下载缺失 Mod");

    const second = within(report).getByTestId("item-health-issue-1");
    expect(second).toHaveTextContent("警告");
    expect(second).toHaveTextContent("brrainz.harmony");
    expect(second).toHaveTextContent("在 ModsConfig 中调整加载顺序");
  });

  it("shows the error banner when the health request fails", async () => {
    server.use(
      http.get("*/api/saves", () => HttpResponse.json({ saves: SAVES })),
      http.get("*/api/saves/:name/health", () =>
        HttpResponse.json(
          { error: "ModNotFoundError", detail: "Save not found: Colony" },
          { status: 404 },
        ),
      ),
    );

    render(<SavesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-save-0")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("action-save-health-0"));

    const banner = await screen.findByTestId("save-health-error");
    expect(banner).toHaveTextContent("Save not found: Colony");
    expect(screen.queryByTestId("status-health-ok")).not.toBeInTheDocument();
  });
});
