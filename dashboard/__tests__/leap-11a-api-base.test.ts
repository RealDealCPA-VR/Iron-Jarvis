// @vitest-environment node
/**
 * Your phone (next leaps 11-a): the dashboard on a paired phone talks to the
 * door it was opened through, with the phone's own cookie and no token.
 *
 *  - lib/phoneDoor: a page whose host is not this PC's loopback, built with
 *    no other daemon's address (unset, or the loopback the desktop build
 *    bakes in), is on the phone's door; its API is `<origin>/api`.
 *  - lib/api: on the door no token is read, sent or put in a URL (a token
 *    left in the phone's storage included), and a door that signed the phone
 *    out sends it back to the door's own page, which says why.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { apiBase, onPhoneDoor } from "@/lib/phoneDoor";

const PHONE = { hostname: "100.100.1.1", origin: "http://100.100.1.1:8789" };
const PC = { hostname: "127.0.0.1", origin: "http://127.0.0.1:8788" };

describe("lib/phoneDoor", () => {
  it("is the door only off loopback, with no other daemon built in", () => {
    expect(onPhoneDoor("", PHONE)).toBe(true);
    expect(onPhoneDoor("http://127.0.0.1:8787", PHONE)).toBe(true);
    expect(onPhoneDoor("http://localhost:8787", PHONE)).toBe(true);
    expect(onPhoneDoor("", PC)).toBe(false);
    expect(onPhoneDoor("http://127.0.0.1:8787", PC)).toBe(false);
    expect(onPhoneDoor("", { hostname: "localhost" })).toBe(false);
    expect(onPhoneDoor("", { hostname: "dash.localhost" })).toBe(false);
    // a build pointed at another daemon on purpose keeps its address
    expect(onPhoneDoor("http://100.100.1.1:8787", PHONE)).toBe(false);
    expect(onPhoneDoor("", undefined)).toBe(false);
  });

  it("puts the API under the page's own origin on the door", () => {
    expect(apiBase("", PHONE)).toBe("http://100.100.1.1:8789/api");
    expect(apiBase("http://127.0.0.1:8787/", PHONE)).toBe("http://100.100.1.1:8789/api");
    expect(apiBase("", PC)).toBe("http://127.0.0.1:8787");
    expect(apiBase("http://127.0.0.1:8787/", PC)).toBe("http://127.0.0.1:8787");
    expect(apiBase("http://100.100.1.1:8787", PHONE)).toBe("http://100.100.1.1:8787");
  });
});

describe("lib/api on a paired phone", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  async function onThePhone() {
    vi.resetModules();
    const store: Record<string, string> = { ij_token: "left-over-desk-word" };
    const fetches: { url: string; init: RequestInit }[] = [];
    vi.stubGlobal("window", {
      location: { ...PHONE, assign: vi.fn() },
      localStorage: {
        getItem: (k: string) => store[k] ?? null,
        setItem: (k: string, v: string) => (store[k] = v),
        removeItem: (k: string) => delete store[k],
      },
      dispatchEvent: () => true,
      addEventListener: () => {},
      removeEventListener: () => {},
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        fetches.push({ url, init });
        return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
      }),
    );
    const api = await import("@/lib/api");
    return { api, fetches };
  }

  it("sends no token, in a header or a URL, and uses the door's /api", async () => {
    const { api, fetches } = await onThePhone();
    expect(api.API_BASE).toBe("http://100.100.1.1:8789/api");
    expect(api.ijToken()).toBe("");
    await api.get("/health");
    expect(fetches[0].url).toBe("http://100.100.1.1:8789/api/health");
    const headers = fetches[0].init.headers as Record<string, string>;
    expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain("authorization");
    expect(api.wsUrl("/events")).toBe("ws://100.100.1.1:8789/api/events");
    expect(api.sseUrl("/chat/stream?x=1")).toBe("http://100.100.1.1:8789/api/chat/stream?x=1");
  });

  it("goes back to the door's page when the door signed the phone out", async () => {
    const { api } = await onThePhone();
    const go = vi.fn();
    expect(api.phoneSignedOut(401, { code: "phone_signed_out", detail: "switched off" }, go)).toBe(true);
    expect(go).toHaveBeenCalledWith("/");
    expect(api.phoneSignedOut(403, { code: "phone_refused" }, go)).toBe(false);
    expect(api.phoneSignedOut(401, { detail: "bad token" }, go)).toBe(false);
    expect(go).toHaveBeenCalledTimes(1);
  });
});
