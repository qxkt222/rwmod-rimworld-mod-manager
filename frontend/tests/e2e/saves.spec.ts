/**
 * Saves panel — empty scan state and uploading a .rws file for analysis.
 * The upload path parses XML only; it never downloads mods.
 */
import { expect, expectToast, gotoPanel, test } from "./helpers";

const SAVE_XML = `<?xml version="1.0" encoding="utf-8"?>
<savegame>
  <meta>
    <modIds>
      <li>Ludeon.RimWorld</li>
      <li>SomeAuthor.TestMod</li>
    </modIds>
  </meta>
</savegame>
`;

test.describe("saves panel", () => {
  test("renders the empty scan state", async ({ page, backend }) => {
    await gotoPanel(page, backend, "saves");

    await expect(page.getByTestId("list-saves")).toContainText("No save files found");
    await expect(page.getByTestId("action-scan-saves")).toBeVisible();
  });

  test("uploads a .rws file and reports the parsed mod count", async ({ page, backend }) => {
    await gotoPanel(page, backend, "saves");
    await page.getByTestId("field-saves-upload").setInputFiles({
      name: "sample.rws",
      mimeType: "application/xml",
      buffer: Buffer.from(SAVE_XML, "utf8"),
    });

    await expectToast(page, "Found 2 mods in sample.rws");
  });

  test("scan button re-runs the scan", async ({ page, backend }) => {
    await gotoPanel(page, backend, "saves");
    await page.getByTestId("action-scan-saves").click();
    await expect(page.getByTestId("list-saves")).toContainText("No save files found");
  });

  test("runs a save health check and renders the report (backend mocked)", async ({
    page,
    backend,
  }) => {
    await page.route("**/api/saves", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          saves: [
            {
              name: "Colony",
              game_version: "1.5.4297 rev1117",
              total_mods: 2,
              missing_count: 1,
              loadable: false,
              completeness: 0.5,
            },
          ],
        }),
      }),
    );
    await page.route("**/api/saves/*/health", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          save: "Colony.rws",
          game_version: "1.5.4297 rev1117",
          total_mods: 2,
          ok: false,
          issues: [
            {
              code: "missing_mod",
              severity: "error",
              message: "存档引用了 1 个未安装的 Mod：ghost.missing",
              mods: ["ghost.missing"],
              suggestion: "使用 POST /api/saves/Colony/download-missing 下载缺失 Mod",
            },
          ],
        }),
      }),
    );

    await gotoPanel(page, backend, "saves");
    await expect(page.getByTestId("item-save-0")).toContainText("Colony");
    await page.getByTestId("action-save-health-0").click();

    const report = page.getByTestId("save-health-report");
    await expect(report).toContainText("Colony.rws");
    await expect(page.getByTestId("status-health-issues")).toContainText("1 个问题");
    const issue = page.getByTestId("item-health-issue-0");
    await expect(issue).toContainText("错误");
    await expect(issue).toContainText("ghost.missing");
    await expect(issue).toContainText("download-missing");
  });
});
