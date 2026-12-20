/**
 * ProfilesPanel profile diff (v0.10) — select left/right, run the comparison
 * and render only-left / only-right / order badge / identical / error states.
 * Network is stubbed at the HTTP boundary with MSW.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { ProfileDiffRequest, ProfileDiffResponse } from "../../src/api/types";
import { ProfilesPanel } from "../../src/panels/ProfilesPanel";
import { resetBus } from "../../src/store/bus";
import { useProfilesStore } from "../../src/store/profiles";
import { resetUI } from "../../src/store/ui";
import { server } from "./setup";

const PROFILES = [
  { name: "cozy", mod_count: 3, saved_at: "2026-01-01T00:00:00+00:00", size_kb: 1.2 },
  { name: "vanilla", mod_count: 1, saved_at: "2026-01-02T00:00:00+00:00", size_kb: 0.4 },
];

function diffResponse(overrides: Partial<ProfileDiffResponse> = {}): ProfileDiffResponse {
  return {
    left: "@current",
    right: "cozy",
    left_count: 3,
    right_count: 2,
    only_left: [{ package_id: "author.extra", name: "Extra Mod" }],
    only_right: [{ package_id: "author.missing", name: "" }],
    common_count: 2,
    order_changed: false,
    ...overrides,
  };
}

function mockListHandlers() {
  server.use(
    http.get("*/api/profiles", () =>
      HttpResponse.json({ profiles: PROFILES, modsconfig_path: "C:/RimWorld/ModsConfig.xml" }),
    ),
    http.get("*/api/undo", () => HttpResponse.json({ snapshots: [] })),
  );
}

beforeEach(() => {
  localStorage.clear();
  resetUI();
  resetBus();
  useProfilesStore.setState({
    profiles: [],
    modsconfigPath: null,
    undoSnapshots: [],
    status: "idle",
    error: null,
    undoStatus: "idle",
    undoError: null,
    diffLeft: "@current",
    diffRight: "",
    diffResult: null,
    diffLoading: false,
    diffError: null,
  });
});

afterEach(() => {
  cleanup();
  resetUI();
  resetBus();
  server.resetHandlers();
});

describe("ProfilesPanel profile diff", () => {
  it("defaults to @current vs the first profile and renders both difference lists", async () => {
    mockListHandlers();
    const calls: ProfileDiffRequest[] = [];
    server.use(
      http.post("*/api/profiles/diff", async ({ request }) => {
        calls.push((await request.json()) as ProfileDiffRequest);
        return HttpResponse.json(diffResponse());
      }),
    );

    render(<ProfilesPanel />);

    await waitFor(() => expect(screen.getByTestId("item-profile-cozy")).toBeInTheDocument());
    const left = screen.getByTestId("profile-diff-left") as HTMLSelectElement;
    const right = screen.getByTestId("profile-diff-right") as HTMLSelectElement;
    expect(left.value).toBe("@current");
    expect(right.value).toBe("cozy");
    expect(within(left).getByRole("option", { name: "当前 ModsConfig" })).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("action-diff-profiles"));

    const result = await screen.findByTestId("profile-diff-result");
    expect(calls).toEqual([{ left: "@current", right: "cozy" }]);
    expect(result).toHaveTextContent("共有 2 个");
    expect(within(result).getByTestId("item-diff-only-left-0")).toHaveTextContent("Extra Mod");
    expect(within(result).getByTestId("item-diff-only-left-0")).toHaveTextContent("author.extra");
    expect(within(result).getByTestId("item-diff-only-right-0")).toHaveTextContent(
      "author.missing",
    );
    expect(within(result).queryByTestId("status-diff-order-changed")).not.toBeInTheDocument();
    expect(result).not.toHaveTextContent("两份配置完全一致");
  });

  it("shows the order-changed badge and reflects select changes in the request", async () => {
    mockListHandlers();
    const calls: ProfileDiffRequest[] = [];
    server.use(
      http.post("*/api/profiles/diff", async ({ request }) => {
        const body = (await request.json()) as ProfileDiffRequest;
        calls.push(body);
        return HttpResponse.json(
          diffResponse({
            left: body.left,
            right: body.right,
            only_left: [],
            only_right: [],
            common_count: 3,
            order_changed: true,
          }),
        );
      }),
    );

    render(<ProfilesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-profile-cozy")).toBeInTheDocument());

    fireEvent.change(screen.getByTestId("profile-diff-left"), { target: { value: "vanilla" } });
    fireEvent.change(screen.getByTestId("profile-diff-right"), { target: { value: "cozy" } });
    fireEvent.click(screen.getByTestId("action-diff-profiles"));

    const result = await screen.findByTestId("profile-diff-result");
    expect(within(result).getByTestId("status-diff-order-changed")).toBeInTheDocument();
    expect(result).toHaveTextContent("共有 3 个");
    expect(calls).toEqual([{ left: "vanilla", right: "cozy" }]);
  });

  it("reports identical configs when nothing differs", async () => {
    mockListHandlers();
    server.use(
      http.post("*/api/profiles/diff", () =>
        HttpResponse.json(
          diffResponse({ only_left: [], only_right: [], common_count: 2, order_changed: false }),
        ),
      ),
    );

    render(<ProfilesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-profile-cozy")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("action-diff-profiles"));

    const result = await screen.findByTestId("profile-diff-result");
    expect(result).toHaveTextContent("两份配置完全一致");
    expect(within(result).queryByTestId("item-diff-only-left-0")).not.toBeInTheDocument();
    expect(within(result).queryByTestId("status-diff-order-changed")).not.toBeInTheDocument();
  });

  it("shows the error banner when the diff request fails", async () => {
    mockListHandlers();
    server.use(
      http.post("*/api/profiles/diff", () =>
        HttpResponse.json(
          { error: "ModNotFoundError", detail: "Profile 不存在: cozy" },
          { status: 404 },
        ),
      ),
    );

    render(<ProfilesPanel />);
    await waitFor(() => expect(screen.getByTestId("item-profile-cozy")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("action-diff-profiles"));

    const banner = await screen.findByTestId("profile-diff-error");
    expect(banner).toHaveTextContent("Profile 不存在: cozy");
    expect(screen.queryByTestId("profile-diff-result")).not.toBeInTheDocument();
  });
});
