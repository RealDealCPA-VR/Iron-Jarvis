// @vitest-environment jsdom
/**
 * H-24: the Your phone card says which destinations' alerts end with the
 * link to the phone, and why each other one does not, in the daemon's own
 * sentences (GET /phone `link_lines`, the same lines chat's phone_status
 * says; tests/test_h24_link_destinations.py pins both from the real app).
 *
 *  - Shown under the secure address while the door is open, in order.
 *  - Nothing while no link would open (no lines), or while the door is
 *    closed.
 *  - A long sentence wraps (390 px).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  view: {} as unknown,
  gets: [] as string[],
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError,
    API_BASE: "http://test",
    ijToken: () => "",
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      if (path === "/phone/secure") {
        return { program: false, running: true, name: "", https: false, serving: false, taken: false,
                 address: "", words: "", ask: "" };
      }
      return JSON.parse(JSON.stringify(H.view));
    }),
    post: vi.fn(async () => JSON.parse(JSON.stringify(H.view))),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { YourPhone } from "@/components/settings/YourPhone";
import { decodeView } from "@/lib/yourPhone";

const PC = "100.100.1.1";
const LINES = [
  "Alerts on Me (Slack) and Pocket (Telegram) end with a link that opens their page on a paired phone.",
  "Alerts on Team (Slack) have no link: this destination is a Slack channel others can read.",
];

function view(over: Record<string, unknown> = {}) {
  return {
    on: true,
    running: true,
    port: 8789,
    error: "",
    addresses: [PC],
    pair_urls: [`http://${PC}:8789/pair`],
    secure_address: "",
    code: null,
    phones: [],
    tailscale: true,
    words: "",
    link_lines: LINES,
    ...over,
  };
}

beforeEach(() => {
  H.view = view();
  H.gets = [];
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("the alert links' lines on Your phone", () => {
  it("shows the daemon's sentences as they are, in order", async () => {
    render(<YourPhone />);
    const block = await screen.findByTestId("phone-link-lines");
    const said = Array.from(block.querySelectorAll("p")).map((p) => p.textContent);
    expect(said).toEqual(LINES);
    // It wraps instead of widening the card on a phone-sized screen.
    for (const p of Array.from(block.querySelectorAll("p"))) expect(p.className).toContain("break-words");
  });

  // H-24 review: each waits for what the LOADED view renders (the open
  // door's "Add your phone", the switch reading off), never an earlier
  // signal such as the request going out.
  it("says nothing of links while no link would open", async () => {
    H.view = view({ link_lines: [] });
    render(<YourPhone />);
    await screen.findByTestId("phone-add");
    expect(screen.queryByTestId("phone-link-lines")).toBeNull();
  });

  it("says nothing of links while the door is closed", async () => {
    H.view = view({ on: false, running: false, addresses: [], pair_urls: [], tailscale: false });
    render(<YourPhone />);
    await waitFor(() =>
      expect(screen.getByTestId("phone-access-switch").getAttribute("aria-checked")).toBe("false"),
    );
    expect(screen.queryByTestId("phone-link-lines")).toBeNull();
  });

  it("reads only strings from the view, and nothing when the field is missing", () => {
    expect(decodeView({ link_lines: ["a", 3, null, "b"] }).linkLines).toEqual(["a", "b"]);
    expect(decodeView({}).linkLines).toEqual([]);
  });
});
