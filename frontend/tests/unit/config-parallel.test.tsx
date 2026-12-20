/**
 * ConfigPanel — v0.10 download-engine fields: defaults, backfill from the
 * server payload, and the `POST /api/config` body (numbers stay numbers).
 */
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ConfigPanel } from "../../src/panels/ConfigPanel";
import { useConfigStore } from "../../src/store/config";
import { resetUI } from "../../src/store/ui";
import { server } from "./setup";

function configBody(extra: Record<string, unknown> = {}) {
  return {
    active_instance: "default",
    instances: [],
    steamcmd_path: "C:/tools/steamcmd.exe",
    steamcmd_exists: true,
    mods_dir: "C:/rimworld/Mods",
    mods_dir_exists: true,
    rimworld_dir: "C:/rimworld",
    backup_dir: "C:/backups",
    has_steam_api_key: false,
    ...extra,
  };
}

function resetConfigStore() {
  useConfigStore.setState({
    config: null,
    instances: [],
    activeInstanceId: null,
    steamOnline: null,
    steamcmdCheck: null,
    status: "idle",
    error: null,
  });
}

beforeEach(() => {
  localStorage.clear();
  resetUI();
  resetConfigStore();
});

afterEach(() => {
  cleanup();
  resetConfigStore();
  server.resetHandlers();
});

describe("ConfigPanel parallel engine fields", () => {
  it("renders the five new fields with defaults when the server omits them", async () => {
    server.use(
      http.get("*/api/config", () => HttpResponse.json(configBody())),
      http.get("*/api/steamcmd/check", () => HttpResponse.json({ ok: true, msg: "检测通过" })),
    );

    render(<ConfigPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("field-steamcmd-path")).toHaveValue("C:/tools/steamcmd.exe"),
    );

    expect(screen.getByTestId("field-download-engine")).toHaveValue("auto");
    expect(screen.getByTestId("field-parallel-connections")).toHaveValue(8);
    expect(screen.getByTestId("field-parallel-total-connections")).toHaveValue(16);
    expect(screen.getByTestId("field-parallel-jobs")).toHaveValue(2);
    expect(screen.getByTestId("field-parallel-exe-path")).toHaveValue("");
    expect(screen.getByTestId("field-parallel-exe-path")).toHaveAttribute(
      "placeholder",
      "留空 = 使用内置下载器",
    );
  });

  it("backfills the form from server values", async () => {
    server.use(
      http.get("*/api/config", () =>
        HttpResponse.json(
          configBody({
            download_engine: "parallel",
            parallel_connections: 4,
            parallel_total_connections: 32,
            parallel_jobs: 3,
            parallel_exe_path: "D:/bin/rwmod-parallel.exe",
          }),
        ),
      ),
      http.get("*/api/steamcmd/check", () => HttpResponse.json({ ok: true, msg: "检测通过" })),
    );

    render(<ConfigPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("field-download-engine")).toHaveValue("parallel"),
    );
    expect(screen.getByTestId("field-parallel-connections")).toHaveValue(4);
    expect(screen.getByTestId("field-parallel-total-connections")).toHaveValue(32);
    expect(screen.getByTestId("field-parallel-jobs")).toHaveValue(3);
    expect(screen.getByTestId("field-parallel-exe-path")).toHaveValue(
      "D:/bin/rwmod-parallel.exe",
    );
  });

  it("saves the edited fields with numeric values in the POST body", async () => {
    let posted: Record<string, unknown> | null = null;
    let configLoads = 0;
    server.use(
      http.get("*/api/config", () => {
        configLoads += 1;
        return HttpResponse.json(configBody());
      }),
      http.get("*/api/steamcmd/check", () => HttpResponse.json({ ok: true, msg: "检测通过" })),
      http.post("*/api/config", async ({ request }) => {
        posted = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ok: true });
      }),
    );

    render(<ConfigPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("field-steamcmd-path")).toHaveValue("C:/tools/steamcmd.exe"),
    );

    fireEvent.change(screen.getByTestId("field-download-engine"), {
      target: { value: "steamcmd" },
    });
    fireEvent.change(screen.getByTestId("field-parallel-connections"), {
      target: { value: "12" },
    });
    fireEvent.change(screen.getByTestId("field-parallel-total-connections"), {
      target: { value: "24" },
    });
    fireEvent.change(screen.getByTestId("field-parallel-jobs"), {
      target: { value: "4" },
    });
    fireEvent.change(screen.getByTestId("field-parallel-exe-path"), {
      target: { value: "  D:/tools/rwmod-parallel.exe  " },
    });

    fireEvent.click(screen.getByTestId("action-save-config"));

    await waitFor(() => expect(posted).not.toBeNull());
    expect(posted).toMatchObject({
      steamcmd_path: "C:/tools/steamcmd.exe",
      mods_dir: "C:/rimworld/Mods",
      rimworld_dir: "C:/rimworld",
      backup_dir: "C:/backups",
      download_engine: "steamcmd",
      parallel_connections: 12,
      parallel_total_connections: 24,
      parallel_jobs: 4,
      parallel_exe_path: "D:/tools/rwmod-parallel.exe",
    });
    expect(typeof posted?.parallel_connections).toBe("number");
    expect(typeof posted?.parallel_total_connections).toBe("number");
    expect(typeof posted?.parallel_jobs).toBe("number");
    // Save reloads the config snapshot.
    await waitFor(() => expect(configLoads).toBeGreaterThanOrEqual(2));
  });

  it("saves the defaults untouched when the user clicks save immediately", async () => {
    let posted: Record<string, unknown> | null = null;
    server.use(
      http.get("*/api/config", () => HttpResponse.json(configBody())),
      http.get("*/api/steamcmd/check", () => HttpResponse.json({ ok: true, msg: "检测通过" })),
      http.post("*/api/config", async ({ request }) => {
        posted = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ok: true });
      }),
    );

    render(<ConfigPanel />);
    await waitFor(() =>
      expect(screen.getByTestId("field-steamcmd-path")).toHaveValue("C:/tools/steamcmd.exe"),
    );

    fireEvent.click(screen.getByTestId("action-save-config"));

    await waitFor(() => expect(posted).not.toBeNull());
    expect(posted).toMatchObject({
      download_engine: "auto",
      parallel_connections: 8,
      parallel_total_connections: 16,
      parallel_jobs: 2,
      parallel_exe_path: "",
    });
  });
});
