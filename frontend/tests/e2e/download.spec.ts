/**
 * Download panel.
 *
 * The real UI is served by the real backend; only the SSE download stream and
 * the dependency lookup are fulfilled with route mocks, because exercising
 * them for real would launch SteamCMD / hit the Steam Workshop. This is the
 * "能 mock 则 mock" path from the task book — never a real download.
 */
import { clickDialogButton, expectToast, expect, gotoPanel, test } from "./helpers";

test.describe("download panel", () => {
  test("streams SSE log lines and the final done event (backend mocked)", async ({
    page,
    backend,
  }) => {
    const sse = [
      `data: ${JSON.stringify({ event: "start", id: "123456" })}`,
      "",
      `data: ${JSON.stringify({ event: "info", msg: "正在解析 Workshop ID" })}`,
      "",
      `data: ${JSON.stringify({
        event: "progress",
        id: "123456",
        percent: 42.5,
        downloaded: 1024,
        total: 4096,
      })}`,
      "",
      `data: ${JSON.stringify({ event: "ok", msg: "下载成功" })}`,
      "",
      `data: ${JSON.stringify({ event: "done", id: "123456" })}`,
      "",
      "",
    ].join("\n");

    await page.route("**/api/download/stream*", (route) =>
      route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
        body: sse,
      }),
    );

    await gotoPanel(page, backend, "download");
    await page.getByTestId("field-mod-input").fill("123456");
    await page.getByTestId("action-download").click();

    // The leading "✓" is decorative (legacy prefixes ok lines, React logs the
    // raw SSE message), so the contract is the event text and its order,
    // including the terminal done line.
    await expect(page.getByTestId("list-log")).toContainText(
      /▶ 开始下载 123456[\s\S]*正在解析 Workshop ID[\s\S]*下载成功[\s\S]*✅ 完成 123456/,
    );
  });

  test("dependency preview renders installed and missing deps (backend mocked)", async ({
    page,
    backend,
  }) => {
    await page.route("**/api/mods/dependencies", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          deps: {
            "123456": [
              { id: "111", name: "Harmony", installed: true },
              { id: "222", name: "HugsLib", installed: false },
            ],
          },
        }),
      }),
    );

    await gotoPanel(page, backend, "download");
    await page.getByTestId("field-mod-input").fill("123456");

    // The panel debounces the lookup by 500 ms.
    await expect(page.getByTestId("status-dependency-preview")).toContainText("Harmony", {
      timeout: 5_000,
    });
    await expect(page.getByTestId("status-dependency-preview")).toContainText("HugsLib");
    await expect(page.getByTestId("status-dependency-preview")).toContainText("未安装");
    await expect(page.getByTestId("status-dependency-preview")).toContainText("1 个依赖缺失");
  });

  test("clear-log button empties the console", async ({ page, backend }) => {
    await page.route("**/api/download/stream*", (route) =>
      route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream" },
        body: `data: ${JSON.stringify({ event: "start", id: "42" })}\n\ndata: ${JSON.stringify({ event: "done", id: "42" })}\n\n`,
      }),
    );

    await gotoPanel(page, backend, "download");
    await page.getByTestId("field-mod-input").fill("42");
    await page.getByTestId("action-download").click();
    await expect(page.getByTestId("list-log")).toContainText("▶ 开始下载 42");

    await page.getByTestId("action-clear-log").click();
    await expect(page.getByTestId("list-log")).toHaveText("");
  });

  test("workshop cache section lists items and cleans orphans via confirm dialog (backend mocked)", async ({
    page,
    backend,
  }) => {
    const initial = {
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
    };
    const afterClean = {
      ...initial,
      total_items: 1,
      total_bytes: 1024,
      orphan_items: 0,
      orphan_bytes: 0,
      items: initial.items.slice(0, 1),
    };
    let gets = 0;
    let cleanPosts = 0;

    await page.route("**/api/cache/workshop", (route) => {
      gets += 1;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(gets === 1 ? initial : afterClean),
      });
    });
    await page.route("**/api/cache/workshop/clean", (route) => {
      cleanPosts += 1;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          removed: 1,
          freed_bytes: 512,
          removed_ids: ["222"],
          skipped: [],
        }),
      });
    });

    await gotoPanel(page, backend, "download");
    await expect(page.getByTestId("status-cache-summary")).toContainText("共 2 项");
    await expect(page.getByTestId("item-cache-111")).toContainText("Harmony");
    await expect(page.getByTestId("item-cache-222")).toContainText("未安装");

    await page.getByTestId("action-clean-workshop-cache").click();
    await clickDialogButton(page, "cache-clean", "清理");

    await expectToast(page, "已清理 1 项缓存，释放 512 B");
    expect(cleanPosts).toBe(1);
    await expect(page.getByTestId("status-cache-summary")).toContainText("共 1 项");
    await expect(page.getByTestId("item-cache-222")).toHaveCount(0);
    await expect(page.getByTestId("action-clean-workshop-cache")).toBeDisabled();
  });
});
