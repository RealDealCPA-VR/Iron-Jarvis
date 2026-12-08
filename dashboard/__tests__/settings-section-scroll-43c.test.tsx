/**
 * Next leaps 43-c (second review): "Pair it" on Model servers › Models opens
 * Settings › Connections › Your other computers IN VIEW.
 *
 * The link is an address (/settings?section=connections-computers) opened
 * from another page. The section shows only once the settings are read, and
 * its page loads lazily, so the one look 50 ms in found nothing and the
 * section opened out of sight. Now the section a link names is looked for
 * every SCROLL_RETRY_MS (at most SCROLL_TRIES times) and brought into view
 * once it is there.
 *
 * The REAL SettingsHome; only the network (lib/api), the router and the
 * section's own page (pinned by its own tests) are doubles.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return { FakeApiError, schemaWaitMs: 0, gets: {} as Record<string, unknown> };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  get: async (path: string) => {
    const key = path.split("?")[0];
    if (key === "/settings/schema" && H.schemaWaitMs) {
      await new Promise((resolve) => setTimeout(resolve, H.schemaWaitMs));
    }
    const r = H.gets[key];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return JSON.parse(JSON.stringify(r));
  },
  put: async () => ({}),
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
vi.mock("@/components/settings/OtherComputers", () => ({
  OtherComputers: () => <div data-testid="other-computers-stand-in">computers</div>,
}));
vi.mock("@/components/settings/pages/LegacySettingsForm", () => ({
  default: () => <div data-testid="legacy-form">legacy</div>,
  LocalCapabilitiesCard: () => <div>caps</div>,
  ContextWindowsCard: () => <div>windows</div>,
}));

import { SCROLL_RETRY_MS, SCROLL_TRIES, SettingsHome } from "@/components/settings/SettingsHome";

const W = { timeout: 5_000 };
const scrolled: string[] = [];

beforeEach(() => {
  scrolled.length = 0;
  H.schemaWaitMs = 0;
  H.gets = {
    "/settings/schema": {
      groups: [
        { id: "models", label: "Models", description: "Which AI answers, and how." },
        { id: "connections", label: "Connections", description: "Accounts, keys, apps and alerts." },
      ],
      settings: [
        { key: "default_model", label: "Default model", group: "models", section: "", type: "string" },
        { key: "lan_access", label: "Let other computers reach this one", group: "connections", section: "", type: "bool" },
      ],
      secrets: [],
    },
    "/settings/values": { values: { default_model: "", lan_access: false } },
  };
  Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
    scrolled.push(this.id);
  });
  window.history.replaceState({}, "", "/settings?section=connections-computers");
});
afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
});

describe("a link to a section from another page opens it in view", () => {
  it("Pair it's address opens Your other computers and brings it into view", async () => {
    render(<SettingsHome />);
    await screen.findByTestId("other-computers-stand-in", {}, W);
    await waitFor(() => expect(scrolled).toContain("connections-computers"), W);
  });

  it("the settings read slowly: the section is looked for again until it is there", async () => {
    // Well past the first look (50 ms in), well inside the last.
    H.schemaWaitMs = 400;
    expect(SCROLL_RETRY_MS * SCROLL_TRIES).toBeGreaterThan(H.schemaWaitMs * 4);
    render(<SettingsHome />);
    await screen.findByTestId("settings-sub-connections-computers", {}, W);
    await waitFor(() => expect(scrolled).toContain("connections-computers"), W);
  });
});
