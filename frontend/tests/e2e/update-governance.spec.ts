/**
 * v0.10 update governance — E2E: pre-update preview dialog, no-update toast,
 * locked badges in the update list, single-mod update still allowed.
 *
 * Real backend + real build. Network-touching update endpoints
 * (`/api/mods/check-updates`, `/api/auto-update/preview`,
 * `/api/auto-update/run`, `/api/queue/add`) are mocked with `page.route`;
 * `/api/mods/locks` is NOT mocked — the lock is persisted through the real
 * backend into the throwaway sandbox HOME and cleared in afterEach.
 */
import { apiGet, apiPost, expect, expectToast, gotoPanel, test } from "./helpers";

test.describe("update governance", () => {
  test.afterEach(async ({ request, backend }) => {
    // Never leave sandbox locks behind for other specs.
    await request.post(`${backend.baseURL}/api/mods/locks`, { data: { locked_ids: [] } });
  });

  test("queue: locked badge, preview dialog confirm/cancel, single update stays enabled (backend mocked)", async ({
    page,
    request,
    backend,
  }) => {
    await apiPost(request, backend, "/api/mods/locks", { locked_ids: ["777"] });
    const locks = await apiGet<{ instance_id: string; locked_ids: string[] }>(
      request,
      backend,
      "/api/mods/locks",
    );
    expect(locks.locked_ids).toEqual(["777"]);

    let runCalls = 0;
    const queueAdds: unknown[] = [];

    await page.route("**/api/mods/check-updates", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          updates: [
            {
              workshop_id: "777",
              name: "Old Mod",
              folder: "OldMod",
              remote_title: "Old Mod",
              time_updated: 1_700_000_000,
              file_description: "",
            },
          ],
          partial: false,
          failed_batches: 0,
          total_batches: 1,
        }),
      }),
    );
    await page.route("**/api/auto-update/preview", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          updates: [
            { workshop_id: "777", name: "Old Mod", folder: "OldMod", locked: true },
            { workshop_id: "888", name: "Free Mod", folder: "FreeMod", locked: false },
          ],
          total: 2,
          locked_count: 1,
          updatable_count: 1,
        }),
      }),
    );
    await page.route("**/api/auto-update/run", (route) => {
      runCalls += 1;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ checked: 2, outdated: 1, queued: 1 }),
      });
    });
    await page.route("**/api/queue/add", (route) => {
      queueAdds.push(route.request().postDataJSON());
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ added: 1, items: [] }),
      });
    });

    await gotoPanel(page, backend, "queue");
    await page.getByTestId("action-check-updates").click();

    await expect(page.getByTestId("status-update-locked-777")).toHaveText("已锁定");
    await expect(page.getByTestId("item-update-777")).toHaveAttribute("data-locked", "1");

    // Single-mod update is not blocked by the lock.
    const one = page.getByTestId("action-update-one-777");
    await expect(one).toBeEnabled();
    await one.click();
    await expect.poll(() => queueAdds.length).toBe(1);
    expect(queueAdds[0]).toEqual({ ids: ["777"], force: true });

    // 全部更新 → preview dialog → cancel sends nothing.
    await page.getByTestId("action-update-all").click();
    let dialog = page.getByTestId("dialog-update-preview");
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText("已跳过 1 个锁定的 Mod");
    await expect(dialog.getByTestId("update-preview-item-777")).toContainText(
      "已锁定，不参与一键更新",
    );
    await dialog.getByRole("button", { name: "取消" }).click();
    await expect(dialog).toHaveCount(0);
    expect(runCalls).toBe(0);

    // Confirm → one run request and the status banner.
    await page.getByTestId("action-update-all").click();
    dialog = page.getByTestId("dialog-update-preview");
    await dialog.getByRole("button", { name: "开始更新" }).click();
    await expect.poll(() => runCalls).toBe(1);
    await expect(page.getByTestId("status-update-all")).toContainText("已开始处理 1 个待更新 Mod");
  });

  test("dashboard: empty preview toasts 所有 Mod 均为最新版本 and never runs (backend mocked)", async ({
    page,
    backend,
  }) => {
    let runCalls = 0;
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/api/auto-update/run")) runCalls += 1;
    });
    await page.route("**/api/auto-update/preview", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ updates: [], total: 0, locked_count: 0, updatable_count: 0 }),
      }),
    );

    await gotoPanel(page, backend, "dashboard");
    await page.getByTestId("action-auto-update").click();

    await expectToast(page, "所有 Mod 均为最新版本");
    await expect(page.getByTestId("dialog-update-preview")).toHaveCount(0);
    expect(runCalls).toBe(0);
  });

  test("dashboard: preview dialog lists locked mods and cancel runs nothing (backend mocked)", async ({
    page,
    backend,
  }) => {
    let runCalls = 0;
    await page.route("**/api/auto-update/preview", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          updates: [
            { workshop_id: "111", name: "Locked Mod", folder: "LockedMod", locked: true },
            { workshop_id: "222", name: "Free Mod", folder: "FreeMod", locked: false },
          ],
          total: 2,
          locked_count: 1,
          updatable_count: 1,
        }),
      }),
    );
    await page.route("**/api/auto-update/run", (route) => {
      runCalls += 1;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ checked: 2, outdated: 1, queued: 1 }),
      });
    });

    await gotoPanel(page, backend, "dashboard");
    await page.getByTestId("action-auto-update").click();

    const dialog = page.getByTestId("dialog-update-preview");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByTestId("update-preview-item-111")).toContainText(
      "已锁定，不参与一键更新",
    );
    await expect(dialog.getByTestId("update-preview-item-222")).toContainText("Free Mod");
    await dialog.getByRole("button", { name: "取消" }).click();
    await expect(dialog).toHaveCount(0);
    expect(runCalls).toBe(0);
  });
});
