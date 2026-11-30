/**
 * Next leaps 38-a (R3.16), review: a setting changed from Chat beside (or any
 * chat) lands while the user is half-way through an edit on the Settings
 * page. The page reads the saved values again so the changed row shows at
 * once, and the value the user is still editing is left as they left it: on
 * screen, in the unsaved count, and in what the next Save sends.
 *
 * Rendered through SettingsHome itself (the pure mergeFresh is pinned in
 * leap-38a-ride-along.test.tsx); replacing the form with the fresh values
 * turns this red.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    FakeApiError,
    gets: {} as Record<string, unknown>,
    valueReads: 0,
    puts: [] as { path: string; body: unknown }[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  get: async (path: string) => {
    const key = path.split("?")[0];
    if (key === "/settings/values") H.valueReads += 1;
    const r = H.gets[key];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 500);
    return r;
  },
  put: async (path: string, body: unknown) => {
    H.puts.push({ path, body });
    return { updated: Object.keys((body as { values: object }).values), action_id: "tool_1" };
  },
  post: async () => ({}),
}));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: { providers: [] }, refresh: vi.fn() }),
}));
vi.mock("next/navigation", () => ({
  redirect: () => {
    throw new Error("NEXT_REDIRECT");
  },
  usePathname: () => "/settings",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
vi.mock("@/components/settings/pages/LegacySettingsForm", () => ({
  default: () => <div data-testid="legacy-form">legacy</div>,
  LocalCapabilitiesCard: () => <div>caps</div>,
  ContextWindowsCard: () => <div>windows</div>,
}));

import { SettingsHome } from "@/components/settings/SettingsHome";
import { __resetRecordChanged, emitRecordChanged } from "@/lib/recordChanged";

const GROUPS = [{ id: "models", label: "Models", description: "Which AI answers, and how." }];
const SETTINGS = [
  {
    key: "local_primary_policy",
    label: "If the local model fails",
    group: "models",
    section: "",
    type: "enum",
    options: [
      { value: "refuse", label: "Refuse" },
      { value: "failover", label: "Fail over" },
    ],
  },
  { key: "nickname", label: "What Jarvis calls you", group: "models", section: "", type: "string" },
];

beforeEach(() => {
  H.gets = {
    "/settings/schema": { groups: GROUPS, settings: SETTINGS, secrets: [] },
    "/settings/values": { values: { local_primary_policy: "refuse", nickname: "Sam" } },
    "/config/ledger": { changes: [] },
  };
  H.valueReads = 0;
  H.puts = [];
  __resetRecordChanged();
  window.history.replaceState({}, "", "/settings");
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => cleanup());

describe("Settings keeps a value the user is still editing", () => {
  it("a change from a chat shows at once, and the half-made edit stays as it was", async () => {
    render(<SettingsHome />);
    const policy = within(await screen.findByTestId("setting-local_primary_policy")).getByRole(
      "combobox",
    ) as HTMLSelectElement;
    const nick = within(screen.getByTestId("setting-nickname")).getByRole("textbox") as HTMLInputElement;
    await waitFor(() => expect(nick.value).toBe("Sam"));

    // The user starts an edit and has not saved it.
    fireEvent.change(policy, { target: { value: "failover" } });
    expect(screen.getByTestId("settings-save-bar").textContent).toContain("1 unsaved change");
    const readsBefore = H.valueReads;

    // A chat changes ANOTHER setting; its card lands and says so.
    H.gets["/settings/values"] = { values: { local_primary_policy: "refuse", nickname: "Alex" } };
    act(() => emitRecordChanged("nickname", "landed", "rec_nick"));

    // The changed row shows the new value at once.
    await waitFor(() => expect(nick.value).toBe("Alex"));
    expect(H.valueReads).toBe(readsBefore + 1);
    // The half-made edit is still the user's: on screen, counted, and saved.
    expect(policy.value).toBe("failover");
    const bar = screen.getByTestId("settings-save-bar");
    expect(bar.textContent).toContain("1 unsaved change");
    fireEvent.click(within(bar).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(H.puts).toHaveLength(1));
    expect((H.puts[0].body as { values: Record<string, unknown> }).values).toEqual({
      local_primary_policy: "failover",
    });
  });
});
