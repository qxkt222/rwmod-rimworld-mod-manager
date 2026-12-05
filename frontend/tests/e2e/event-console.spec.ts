/**
 * Bottom event console — collapsed by default, persisted rows survive a
 * reload, and the open/collapsed choice is remembered.
 */
import { apiPost, expect, gotoPanel, test } from "./helpers";

test.describe("event console", () => {
  test("starts collapsed and expands on toggle", async ({ page, backend }) => {
    await gotoPanel(page, backend, "dashboard");

    const console = page.getByTestId("console-events");
    await expect(console).toHaveAttribute("data-open", "false");

    await page.getByTestId("console-toggle").click();
    await expect(console).toHaveAttribute("data-open", "true");
    await expect(page.getByRole("log", { name: "事件流" })).toBeVisible();
  });

  test("persisted events survive a reload and remain readable", async ({
    page,
    backend,
    request,
  }) => {
    await apiPost(request, backend, "/api/events", {
      level: "success",
      category: "system",
      message: "E2E 持久化事件",
      detail: "written by playwright",
    });

    await gotoPanel(page, backend, "dashboard");
    await page.getByTestId("console-toggle").click();

    await expect(page.getByTestId("console-events")).toContainText("E2E 持久化事件");

    await page.reload();
    await expect(page.getByTestId("console-events")).toHaveAttribute("data-open", "true");
    await expect(page.getByTestId("console-events")).toContainText("E2E 持久化事件");
  });

  test("clear empties the feed", async ({ page, backend, request }) => {
    await apiPost(request, backend, "/api/events", {
      level: "warn",
      category: "system",
      message: "待清空事件",
    });

    await gotoPanel(page, backend, "dashboard");
    await page.getByTestId("console-toggle").click();
    await expect(page.getByTestId("console-events")).toContainText("待清空事件");

    await page.getByTestId("console-clear").click();
    await expect(page.getByTestId("console-events")).toContainText("暂无事件");
  });
});
