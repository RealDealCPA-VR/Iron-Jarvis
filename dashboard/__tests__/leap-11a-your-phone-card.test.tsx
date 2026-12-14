// @vitest-environment jsdom
/**
 * Your phone (next leaps 11-a): Settings › Connections › Your phone.
 *
 *  - Off until turned on: the switch reads off and says no phone can open
 *    Iron Jarvis; turning it on saves `phone_access` through the one settings
 *    writer (PUT /settings/values, so the change has its Undo).
 *  - On, with Tailscale: Add your phone shows the six digits and the address
 *    to open on the phone; the QR holds the address only.
 *  - On, without Tailscale: the three steps, and no Add press.
 *  - A paired phone: when it was last used; Switch off and Remove ask once.
 *  - The words are the vocabulary's: "paired phone", "Switch off".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  view: {} as unknown,
  calls: [] as { method: string; path: string; body: unknown }[],
  events: [] as { id: string; type: string }[],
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
  const call = (method: string) => async (path: string, body?: unknown) => {
    H.calls.push({ method, path, body });
    return JSON.parse(JSON.stringify(H.view));
  };
  return {
    ApiError,
    API_BASE: "http://test",
    ijToken: () => "",
    get: vi.fn(async () => JSON.parse(JSON.stringify(H.view))),
    post: vi.fn(call("POST")),
    put: vi.fn(call("PUT")),
    patch: vi.fn(call("PATCH")),
    del: vi.fn(call("DELETE")),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: H.events, connected: true }),
}));

import { YourPhone } from "@/components/settings/YourPhone";
import { ADD, NO_PHONES, OFF_LINE, SWITCH_OFF, TAILSCALE_STEPS, TOGGLE_LABEL } from "@/lib/yourPhone";

const PC = "100.100.1.1";

function view(over: Record<string, unknown> = {}) {
  return {
    on: false,
    running: false,
    port: 8789,
    error: "",
    addresses: [],
    pair_urls: [],
    code: null,
    phones: [],
    tailscale: false,
    words: "",
    ...over,
  };
}

const ON = { on: true, running: true, addresses: [PC], pair_urls: [`http://${PC}:8789/pair`], tailscale: true };

beforeEach(() => {
  H.view = view();
  H.calls = [];
  H.events = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("<svg/>", { status: 200, headers: { "content-type": "image/svg+xml" } })),
  );
  if (!URL.createObjectURL) (URL as unknown as { createObjectURL: () => string }).createObjectURL = () => "blob:qr";
  if (!URL.revokeObjectURL) (URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = () => {};
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("Your phone card", () => {
  it("starts off and turning it on saves phone_access through the settings writer", async () => {
    render(<YourPhone />);
    const sw = await screen.findByRole("switch", { name: TOGGLE_LABEL });
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(screen.getByTestId("phone-door-line").textContent).toBe(OFF_LINE);
    expect(screen.queryByText(ADD)).toBeNull();
    expect(screen.getByText(NO_PHONES)).toBeTruthy();
    H.view = view({ ...ON });
    fireEvent.click(sw);
    await waitFor(() => expect(H.calls.some((c) => c.method === "PUT")).toBe(true));
    const put = H.calls.find((c) => c.method === "PUT")!;
    expect(put.path).toBe("/settings/values");
    expect(put.body).toEqual({ values: { phone_access: true } });
    await waitFor(() => expect(screen.getByRole("switch", { name: TOGGLE_LABEL }).getAttribute("aria-checked")).toBe("true"));
  });

  it("Add your phone shows the digits and the address, and the QR is of the address only", async () => {
    H.view = view({ ...ON });
    render(<YourPhone />);
    const add = await screen.findByTestId("phone-add");
    H.view = view({ ...ON, code: { shown: "482 917", expires_at: new Date(Date.now() + 600_000).toISOString() } });
    fireEvent.click(add);
    await waitFor(() => expect(screen.getByTestId("phone-code-digits").textContent).toBe("482 917"));
    // H-33 (38-c's validator): a chat's page capture and a Point never carry
    // the digits.
    const { capturePageContext, pointedFrom } = await import("@/lib/pageContext");
    expect(capturePageContext(document).text).not.toContain("482 917");
    for (const el of [screen.getByTestId("phone-code"), screen.getByTestId("phone-code-digits")]) {
      expect(JSON.stringify(pointedFrom(el) ?? {})).not.toContain("482 917");
    }
    expect(H.calls.find((c) => c.method === "POST")!.path).toBe("/phone/code");
    expect(screen.getByText(`http://${PC}:8789/pair`)).toBeTruthy();
    const fetches = (globalThis.fetch as unknown as { mock: { calls: [string][] } }).mock.calls;
    await waitFor(() => expect(fetches.length).toBeGreaterThan(0));
    expect(fetches[0][0]).toBe(`http://test/phone/qr.svg?address=${encodeURIComponent(PC)}`);
    expect(fetches.every(([u]) => !u.includes("482") && !u.includes("917"))).toBe(true);
  });

  it("without Tailscale says the three steps and offers no Add", async () => {
    H.view = view({ on: true, running: true, words: "Tailscale is not running on this PC." });
    render(<YourPhone />);
    await screen.findByTestId("phone-tailscale-steps");
    for (const s of TAILSCALE_STEPS) expect(screen.getByText(s)).toBeTruthy();
    expect(screen.queryByTestId("phone-add")).toBeNull();
  });

  it("lists a paired phone and switches it off after one ask", async () => {
    const phone = {
      id: "phone_1",
      name: "Pocket",
      created_at: "2026-12-01T10:00:00+00:00",
      last_seen_at: new Date(Date.now() - 120_000).toISOString(),
      last_address: "100.64.0.5",
      switched_off_at: null,
      idle: false,
      user_agent: "",
    };
    H.view = view({ ...ON, phones: [phone] });
    render(<YourPhone />);
    const row = await screen.findByTestId("phone-row-phone_1");
    expect(row.textContent).toContain("Pocket");
    expect(row.textContent).toContain("from 100.64.0.5");
    const off = screen.getByTestId("phone-off-phone_1");
    expect(off.textContent).toContain(SWITCH_OFF);
    fireEvent.click(off);
    expect(H.calls.some((c) => c.path.endsWith("/off"))).toBe(false); // it asks first
    fireEvent.click(screen.getByTestId("phone-off-phone_1"));
    await waitFor(() => expect(H.calls.some((c) => c.method === "POST" && c.path === "/phone/devices/phone_1/off")).toBe(true));
  });
});
