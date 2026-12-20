/**
 * Profiles panel — save a profile from the seeded ModsConfig.xml, see it
 * listed, then delete it. All writes target the temp sandbox home.
 */
import { clickDialogButton, expect, expectToast, gotoPanel, test } from "./helpers";

test.describe("profiles panel", () => {
  test("saves a profile from ModsConfig.xml and deletes it", async ({ page, backend }) => {
    await gotoPanel(page, backend, "profiles");

    await expect(page.getByTestId("status-profile-path")).toContainText("ModsConfig.xml");
    await expect(page.getByTestId("list-profiles")).toContainText("暂无存档");
    await expect(page.getByTestId("status-undo")).toContainText("暂无撤销快照");

    // Save through the in-app `dialog-profile-save` NameDialog.
    await page.getByTestId("action-profile-save").click();
    const saveDialog = page.getByTestId("dialog-profile-save");
    await expect(saveDialog).toBeVisible();
    await saveDialog.getByTestId("field-profile-name").fill("E2E Profile");
    await saveDialog.getByTestId("action-profile-save-confirm").click();

    await expectToast(page, "已保存 'E2E Profile'");
    const item = page.getByTestId("item-profile-E2E Profile");
    await expect(item).toBeVisible();
    await expect(item).toContainText("1 个 Mod");

    // Delete through `dialog-profile-confirm`.
    await page.getByTestId("action-profile-delete-E2E Profile").click();
    await clickDialogButton(page, "profile-confirm", "删除");
    await expectToast(page, "已删除");
    await expect(page.getByTestId("list-profiles")).toContainText("暂无存档");
    await expect(page.getByTestId("item-profile-E2E Profile")).toHaveCount(0);
  });

  test("cancelling the save prompt creates nothing", async ({ page, backend }) => {
    await gotoPanel(page, backend, "profiles");
    await expect(page.getByTestId("list-profiles")).toContainText("暂无存档");

    // Cancel must be a real cancellation: open the in-app
    // `dialog-profile-save`, dismiss it, then assert nothing was created and
    // no success toast fired.
    await page.getByTestId("action-profile-save").click();
    const dialog = page.getByTestId("dialog-profile-save");
    await expect(dialog).toBeVisible();
    await clickDialogButton(page, "profile-save", "取消");
    await expect(dialog).toBeHidden();
    await page.waitForTimeout(300);

    await expect(page.getByTestId("list-profiles")).toContainText("暂无存档");
    await expect(page.locator('[data-testid^="item-profile-"]')).toHaveCount(0);
    await expect(page.getByTestId("status-toasts")).not.toContainText("已保存");
  });

  test("compares @current with a profile (backend mocked)", async ({ page, backend }) => {
    await gotoPanel(page, backend, "profiles");
    await expect(page.getByTestId("list-profiles")).toContainText("暂无存档");

    // Save one profile so the right-hand select has an option.
    await page.getByTestId("action-profile-save").click();
    const saveDialog = page.getByTestId("dialog-profile-save");
    await saveDialog.getByTestId("field-profile-name").fill("Diff Profile");
    await saveDialog.getByTestId("action-profile-save-confirm").click();
    await expectToast(page, "已保存 'Diff Profile'");

    // The diff endpoint is mocked: the backend fixture's ModsConfig is fixed.
    const diffBodies: { left: string; right: string }[] = [];
    await page.route("**/api/profiles/diff", async (route) => {
      diffBodies.push(route.request().postDataJSON() as { left: string; right: string });
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          left: "@current",
          right: "Diff Profile",
          left_count: 2,
          right_count: 1,
          only_left: [{ package_id: "author.extra", name: "Extra Mod" }],
          only_right: [{ package_id: "author.removed", name: "" }],
          common_count: 1,
          order_changed: true,
        }),
      });
    });

    await expect(page.getByTestId("profile-diff-right")).toHaveValue("Diff Profile");
    await page.getByTestId("action-diff-profiles").click();

    const result = page.getByTestId("profile-diff-result");
    await expect(result).toBeVisible();
    await expect(result.getByTestId("item-diff-only-left-0")).toContainText("Extra Mod");
    await expect(result.getByTestId("item-diff-only-right-0")).toContainText("author.removed");
    await expect(result.getByTestId("status-diff-order-changed")).toBeVisible();
    expect(diffBodies).toEqual([{ left: "@current", right: "Diff Profile" }]);

    await page.unroute("**/api/profiles/diff");

    // All specs share one worker-scoped backend (workers: 1), so remove the
    // profile again: later specs (e.g. react-panels-b) assert the profile
    // list starts empty. Without this cleanup the full suite leaves
    // "Diff Profile" behind and those assertions fail.
    await page.getByTestId("action-profile-delete-Diff Profile").click();
    await clickDialogButton(page, "profile-confirm", "删除");
    await expectToast(page, "已删除");
    await expect(page.getByTestId("item-profile-Diff Profile")).toHaveCount(0);
  });
});
