/**
 * ConflictDialog (v0.10 parallel engine) — the conflicts endpoints are mocked
 * with `page.route` (backend mocked): the real backend has no staging data to
 * produce a pending local-modification conflict. Everything else (shell, queue
 * panel, static bundle) is the real app.
 */
import { expect, gotoPanel, test } from "./helpers";

interface MockConflict {
  id: number;
  instance_id: string;
  workshop_id: string;
  folder: string;
  staging_dir: string;
  manifest_id: string;
  files: { path: string; reason: string; old_sha1: string | null; new_sha1: string | null }[];
  status: string;
  created_at: number;
}

const CONFLICTS: MockConflict[] = [
  {
    id: 101,
    instance_id: "default",
    workshop_id: "555001",
    folder: "ConflictModA",
    staging_dir: "C:/tmp/staging/555001",
    manifest_id: "m-101",
    files: [
      { path: "About/About.xml", reason: "modified", old_sha1: "old-a", new_sha1: "new-a" },
      { path: "Extra/note.txt", reason: "added", old_sha1: null, new_sha1: "new-note" },
    ],
    status: "pending",
    created_at: 1_700_000_000,
  },
  {
    id: 102,
    instance_id: "default",
    workshop_id: "555002",
    folder: "ConflictModB",
    staging_dir: "C:/tmp/staging/555002",
    manifest_id: "m-102",
    files: [{ path: "Defs/a.xml", reason: "modified", old_sha1: "old-b", new_sha1: "new-b" }],
    status: "pending",
    created_at: 1_700_000_001,
  },
];

test.describe("conflict dialog (backend mocked)", () => {
  test("auto-opens for pending conflicts, posts per-file decisions and closes", async ({
    page,
    backend,
  }) => {
    let conflicts = [...CONFLICTS];
    const resolveCalls: {
      id: string;
      body: { decisions: { path: string; action: string }[] };
    }[] = [];

    await page.route("**/api/conflicts/*/resolve", async (route) => {
      const id = /\/api\/conflicts\/(\d+)\/resolve/.exec(route.request().url())?.[1] ?? "";
      resolveCalls.push({
        id,
        body: route.request().postDataJSON() as { decisions: { path: string; action: string }[] },
      });
      conflicts = conflicts.filter((item) => String(item.id) !== id);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ok: true, id: Number(id), status: "resolved", installed: 1 }),
      });
    });
    await page.route("**/api/conflicts", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ conflicts }),
      });
    });

    await gotoPanel(page, backend, "queue");

    // The shell refreshes /api/conflicts on mount and auto-opens the modal.
    const dialog = page.getByTestId("conflict-dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("dialog")).toHaveAttribute("aria-modal", "true");

    // Both mods merged into one dialog, grouped by mod.
    await expect(page.getByTestId("conflict-mod-555001")).toContainText("ConflictModA");
    await expect(page.getByTestId("conflict-mod-555001")).toContainText("555001");
    await expect(page.getByTestId("conflict-mod-555002")).toContainText("ConflictModB");
    await expect(page.getByTestId("conflict-file-0")).toHaveAttribute(
      "data-path",
      "About/About.xml",
    );
    await expect(page.getByTestId("conflict-file-1")).toHaveAttribute(
      "data-path",
      "Extra/note.txt",
    );
    await expect(page.getByTestId("conflict-file-2")).toHaveAttribute("data-path", "Defs/a.xml");

    // Default is keep; switch only the first file to overwrite.
    await expect(page.getByTestId("conflict-keep-0")).toBeChecked();
    await page.getByTestId("conflict-overwrite-0").click();
    await expect(page.getByTestId("conflict-overwrite-0")).toBeChecked();

    await page.getByTestId("action-conflict-confirm").click();

    await expect(dialog).toBeHidden();
    await expect.poll(() => resolveCalls.length).toBe(2);

    const byId = new Map(resolveCalls.map((call) => [call.id, call.body]));
    expect(byId.get("101")).toEqual({
      decisions: [
        { path: "About/About.xml", action: "overwrite" },
        { path: "Extra/note.txt", action: "keep" },
      ],
    });
    expect(byId.get("102")).toEqual({
      decisions: [{ path: "Defs/a.xml", action: "keep" }],
    });
  });

  test("closing the dialog sends no resolve request", async ({ page, backend }) => {
    let resolveCalls = 0;
    await page.route("**/api/conflicts/*/resolve", async (route) => {
      resolveCalls += 1;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ok: true, id: 101, status: "resolved", installed: 1 }),
      });
    });
    await page.route("**/api/conflicts", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ conflicts: CONFLICTS }),
      });
    });

    await gotoPanel(page, backend, "queue");
    await expect(page.getByTestId("conflict-dialog")).toBeVisible();

    await page.getByTestId("action-conflict-close").click();
    await expect(page.getByTestId("conflict-dialog")).toBeHidden();
    await page.waitForTimeout(300);
    expect(resolveCalls).toBe(0);
  });
});
