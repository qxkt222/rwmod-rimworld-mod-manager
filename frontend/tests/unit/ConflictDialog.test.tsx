/**
 * ConflictDialog — multi-mod grouping, per-file decisions, resolve POST
 * bodies, close-without-submit, failure handling and auto-open rules.
 * Network is stubbed at the HTTP boundary with MSW.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { ConflictItem } from "../../src/api/types";
import { ConflictDialog } from "../../src/components/ConflictDialog";
import { resetConflicts, useConflictsStore } from "../../src/store/conflicts";
import { server } from "./setup";

function makeConflict(
  overrides: Partial<ConflictItem> & Pick<ConflictItem, "id" | "workshop_id">,
): ConflictItem {
  return {
    instance_id: "default",
    folder: `Mod${overrides.workshop_id}`,
    staging_dir: `C:/tmp/staging/${overrides.workshop_id}`,
    manifest_id: "m-1",
    files: [],
    status: "pending",
    created_at: 1_700_000_000,
    ...overrides,
  };
}

const MOD_A = makeConflict({
  id: 11,
  workshop_id: "111",
  folder: "ModA",
  files: [
    { path: "About/About.xml", reason: "modified", old_sha1: "aaa", new_sha1: "bbb" },
    { path: "Extra/note.txt", reason: "added", old_sha1: null, new_sha1: "ccc" },
  ],
});

const MOD_B = makeConflict({
  id: 12,
  workshop_id: "222",
  folder: "ModB",
  files: [{ path: "Defs/a.xml", reason: "modified", old_sha1: "ddd", new_sha1: "eee" }],
});

beforeEach(() => {
  localStorage.clear();
  resetConflicts();
});

afterEach(() => {
  cleanup();
  resetConflicts();
  server.resetHandlers();
});

describe("ConflictDialog", () => {
  it("merges both mods into one dialog, groups files by mod and defaults to keep", async () => {
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [MOD_A, MOD_B] })),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    expect(useConflictsStore.getState().open).toBe(true);

    render(<ConflictDialog />);

    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByTestId("conflict-dialog")).toBeInTheDocument();
    expect(screen.getByText("本地修改冲突")).toBeInTheDocument();

    const groupA = screen.getByTestId("conflict-mod-111");
    const groupB = screen.getByTestId("conflict-mod-222");
    expect(groupA).toHaveTextContent("ModA");
    expect(groupA).toHaveTextContent("111");
    expect(groupB).toHaveTextContent("ModB");
    expect(groupB).toHaveTextContent("222");

    // Global 0-based indices across groups.
    const file0 = screen.getByTestId("conflict-file-0");
    const file1 = screen.getByTestId("conflict-file-1");
    const file2 = screen.getByTestId("conflict-file-2");
    expect(file0).toHaveAttribute("data-path", "About/About.xml");
    expect(file1).toHaveAttribute("data-path", "Extra/note.txt");
    expect(file2).toHaveAttribute("data-path", "Defs/a.xml");
    expect(groupA).toContainElement(file0);
    expect(groupA).toContainElement(file1);
    expect(groupB).toContainElement(file2);

    expect(file0).toHaveTextContent("本地已修改");
    expect(file1).toHaveTextContent("本地新增");
    expect(file2).toHaveTextContent("本地已修改");

    // Non-destructive default: every file keeps the local copy.
    for (const index of [0, 1, 2]) {
      expect(screen.getByTestId(`conflict-keep-${index}`)).toBeChecked();
      expect(screen.getByTestId(`conflict-overwrite-${index}`)).not.toBeChecked();
    }
  });

  it("posts per-file decisions for every conflict and closes once nothing remains", async () => {
    let remaining = [MOD_A, MOD_B];
    const resolveBodies: { id: string; body: unknown }[] = [];

    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: remaining })),
      http.post("*/api/conflicts/:id/resolve", async ({ params, request }) => {
        const id = String(params.id);
        const body = await request.json();
        resolveBodies.push({ id, body });
        remaining = remaining.filter((item) => String(item.id) !== id);
        return HttpResponse.json({ ok: true, id: Number(id), status: "resolved", installed: 1 });
      }),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    render(<ConflictDialog />);

    // ModA: overwrite the modified About.xml, keep the added file.
    fireEvent.click(screen.getByTestId("conflict-overwrite-0"));
    // ModB: keep everything (default).
    fireEvent.click(screen.getByTestId("action-conflict-confirm"));

    await waitFor(() => expect(useConflictsStore.getState().open).toBe(false));
    expect(screen.queryByTestId("conflict-dialog")).not.toBeInTheDocument();
    expect(useConflictsStore.getState().conflicts).toHaveLength(0);

    expect(resolveBodies).toHaveLength(2);
    const byId = new Map(resolveBodies.map((entry) => [entry.id, entry.body]));
    expect(byId.get("11")).toEqual({
      decisions: [
        { path: "About/About.xml", action: "overwrite" },
        { path: "Extra/note.txt", action: "keep" },
      ],
    });
    expect(byId.get("12")).toEqual({
      decisions: [{ path: "Defs/a.xml", action: "keep" }],
    });
  });

  it("closing submits nothing, keeps the conflicts pending and only new ids re-open it", async () => {
    let list = [MOD_A, MOD_B];
    let resolveCalls = 0;
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: list })),
      http.post("*/api/conflicts/:id/resolve", () => {
        resolveCalls += 1;
        return HttpResponse.json({ ok: true });
      }),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    render(<ConflictDialog />);

    fireEvent.click(screen.getByTestId("action-conflict-close"));

    expect(useConflictsStore.getState().open).toBe(false);
    expect(screen.queryByTestId("conflict-dialog")).not.toBeInTheDocument();
    expect(resolveCalls).toBe(0);
    expect(useConflictsStore.getState().conflicts).toHaveLength(2);

    // Same ids again: no auto re-open.
    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    expect(useConflictsStore.getState().open).toBe(false);

    // A new conflict id re-opens the dialog.
    list = [...list, makeConflict({ id: 13, workshop_id: "333", folder: "ModC" })];
    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    expect(useConflictsStore.getState().open).toBe(true);
  });

  it("Esc closes without submitting", async () => {
    let resolveCalls = 0;
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [MOD_A] })),
      http.post("*/api/conflicts/:id/resolve", () => {
        resolveCalls += 1;
        return HttpResponse.json({ ok: true });
      }),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    render(<ConflictDialog />);

    fireEvent.keyDown(document, { key: "Escape" });

    await waitFor(() => expect(useConflictsStore.getState().open).toBe(false));
    expect(resolveCalls).toBe(0);
    expect(useConflictsStore.getState().conflicts).toHaveLength(1);
  });

  it("shows conflict-error and stays open when resolve fails", async () => {
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [MOD_A, MOD_B] })),
      http.post("*/api/conflicts/:id/resolve", () =>
        HttpResponse.json(
          { error: "ServerError", detail: "磁盘写入失败" },
          { status: 500 },
        ),
      ),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    render(<ConflictDialog />);

    fireEvent.click(screen.getByTestId("action-conflict-confirm"));

    await waitFor(() =>
      expect(screen.getByTestId("conflict-error")).toHaveTextContent("磁盘写入失败"),
    );
    expect(useConflictsStore.getState().open).toBe(true);
    expect(useConflictsStore.getState().submitting).toBe(false);
    expect(useConflictsStore.getState().conflicts).toHaveLength(2);
    expect(screen.getByTestId("conflict-dialog")).toBeInTheDocument();
  });

  it("drops resolved conflicts after a partial failure and retries only the failed one", async () => {
    const posted: string[] = [];
    let remaining = [MOD_A, MOD_B];
    let failNext = true;
    server.use(
      http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: remaining })),
      http.post("*/api/conflicts/:id/resolve", async ({ params }) => {
        const id = String(params.id);
        posted.push(id);
        if (id === "12" && failNext) {
          failNext = false;
          return HttpResponse.json(
            { error: "ServerError", detail: "磁盘写入失败" },
            { status: 500 },
          );
        }
        remaining = remaining.filter((item) => String(item.id) !== id);
        return HttpResponse.json({ ok: true, id: Number(id), status: "resolved", installed: 1 });
      }),
    );

    await act(async () => {
      await useConflictsStore.getState().refresh();
    });
    render(<ConflictDialog />);

    fireEvent.click(screen.getByTestId("action-conflict-confirm"));

    await waitFor(() =>
      expect(screen.getByTestId("conflict-error")).toHaveTextContent("磁盘写入失败"),
    );
    await waitFor(() => expect(useConflictsStore.getState().submitting).toBe(false));

    // First conflict succeeded (11); the failed one (12) remains pending.
    expect(posted).toEqual(["11", "12"]);
    expect(useConflictsStore.getState().conflicts.map((c) => c.id)).toEqual([12]);
    expect(useConflictsStore.getState().open).toBe(true);
    expect(screen.queryByTestId("conflict-mod-111")).not.toBeInTheDocument();
    expect(screen.getByTestId("conflict-mod-222")).toBeInTheDocument();

    // Retry: only the still-pending conflict is posted again (no 404 re-post).
    fireEvent.click(screen.getByTestId("action-conflict-confirm"));
    await waitFor(() => expect(useConflictsStore.getState().open).toBe(false));
    expect(posted).toEqual(["11", "12", "12"]);
    expect(useConflictsStore.getState().conflicts).toHaveLength(0);
    expect(useConflictsStore.getState().submitting).toBe(false);
  });

  it("openDialog opens an empty-state dialog with only a close button", async () => {
    server.use(http.get("*/api/conflicts", () => HttpResponse.json({ conflicts: [] })));

    await act(async () => {
      await useConflictsStore.getState().openDialog();
    });
    render(<ConflictDialog />);

    expect(useConflictsStore.getState().open).toBe(true);
    expect(screen.getByTestId("conflict-empty")).toHaveTextContent("没有待确认的冲突");
    expect(screen.queryByTestId("action-conflict-confirm")).not.toBeInTheDocument();
    expect(screen.getByTestId("action-conflict-close")).toBeInTheDocument();
  });
});
