// @vitest-environment jsdom
/**
 * Next leaps 11-c: the secure address on Your phone (Settings › Connections).
 *
 *  - Asked only while the door is open with Tailscale (GET /phone/secure asks
 *    Tailscale), once: never while it is closed.
 *  - "Use a secure address" shows what it does first (the address, the
 *    public certificate records) and runs nothing until "Use it"; "Not now"
 *    runs nothing.
 *  - A Tailscale without HTTPS certificates: the press asks the PC, which
 *    answers in words and runs nothing.
 *  - In use: the address, and "Stop using the secure address" asks once.
 *  - Without the tailscale program nothing is offered.
 *  - Long addresses wrap (390 px); the home-screen tip is under the code and
 *    the address, and says to type the code in the phone's browser first
 *    (review round 2).
 *  - Review round 1: the card shows "Use a secure address" (and Stop) from
 *    the SAME table chat is checked against
 *    (fixtures/secure-offer-11c.json; tests/test_leap11c_tailscale_serve.py
 *    proves the daemon answers each case's `card` and `secure`): a Tailscale
 *    that is stopped or gave no name still shows the press, which says why
 *    in words; an address left at the door's old port shows Stop, never Use.
 *  - No word of the card is Tailscale's own name for the network, nor a port.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  view: {} as unknown,
  secure: {} as unknown,
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  postAnswer: null as null | ((path: string, body: unknown) => unknown),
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
      return JSON.parse(JSON.stringify(path === "/phone/secure" ? H.secure : H.view));
    }),
    post: vi.fn(async (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      if (H.postAnswer) return H.postAnswer(path, body);
      return JSON.parse(JSON.stringify(H.view));
    }),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

import { ApiError } from "@/lib/api";
import { YourPhone } from "@/components/settings/YourPhone";
import * as YP from "@/lib/yourPhone";
import * as PL from "@/lib/phoneLinks";
import {
  HOME_SCREEN_TIP,
  SECURE_LABEL,
  SECURE_NO,
  SECURE_STOP,
  SECURE_YES,
  secureLine,
} from "@/lib/yourPhone";

const PC = "100.100.1.1";
const NAME = "desk.tail1234.ts.net";
const ASK = `Use a secure address? Tailscale gives the door for your phone the address https://${NAME}, which works on your Tailscale network only. Your PC's name (${NAME}) then appears in public certificate records, where anyone can read it.`;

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
    ...over,
  };
}

function secure(over: Record<string, unknown> = {}) {
  return { program: true, running: true, name: NAME, https: true, serving: false, taken: false, address: "",
           words: "", ask: ASK, ...over };
}

beforeEach(() => {
  H.view = view();
  H.secure = secure();
  H.gets = [];
  H.posts = [];
  H.postAnswer = null;
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("the secure address", () => {
  it("is not asked about while the door is closed", async () => {
    H.view = view({ on: false, running: false, addresses: [], pair_urls: [], tailscale: false });
    render(<YourPhone />);
    await screen.findByTestId("your-phone");
    await waitFor(() => expect(H.gets).toContain("/phone"));
    expect(H.gets).not.toContain("/phone/secure");
    expect(screen.queryByTestId("phone-secure-use")).toBeNull();
  });

  it("asks first: the ask shows the address and the certificate records, and nothing runs before Use it", async () => {
    render(<YourPhone />);
    const use = await screen.findByTestId("phone-secure-use");
    expect(use.textContent).toBe(SECURE_LABEL);
    expect(H.gets.filter((p) => p === "/phone/secure")).toHaveLength(1);
    fireEvent.click(use);
    const ask = await screen.findByTestId("phone-secure-ask");
    expect(ask.textContent).toContain(`https://${NAME}`);
    expect(ask.textContent).toContain("public certificate records");
    expect(H.posts).toEqual([]);
    // Not now: nothing runs, the quiet press is back.
    fireEvent.click(screen.getByText(SECURE_NO));
    await screen.findByTestId("phone-secure-use");
    expect(H.posts).toEqual([]);
    // Use it: one press, with the yes.
    fireEvent.click(screen.getByTestId("phone-secure-use"));
    H.postAnswer = () => ({ ...secure({ address: `https://${NAME}`, serving: true }), said: `Phones open Iron Jarvis at https://${NAME}.` });
    H.view = view({ secure_address: `https://${NAME}`, addresses: [NAME], pair_urls: [`https://${NAME}/pair`] });
    fireEvent.click(await screen.findByText(SECURE_YES));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/phone/secure", body: { confirm: true } }]));
    expect((await screen.findByTestId("phone-secure-line")).textContent).toBe(secureLine(`https://${NAME}`));
    expect(screen.getByTestId("phone-note").textContent).toBe(`Phones open Iron Jarvis at https://${NAME}.`);
  });

  it("without HTTPS certificates the press asks the PC, which says why in words", async () => {
    H.secure = secure({ https: false });
    const words = "HTTPS certificates are off for your Tailscale network. Nothing was changed.";
    H.postAnswer = () => {
      throw new ApiError(words, 409);
    };
    render(<YourPhone />);
    fireEvent.click(await screen.findByTestId("phone-secure-use"));
    await waitFor(() => expect(screen.getByTestId("phone-note").textContent).toBe(words));
    expect(H.posts).toEqual([{ path: "/phone/secure", body: { confirm: false } }]);
    expect(screen.queryByTestId("phone-secure-ask")).toBeNull();
  });

  it("in use: says the address, and Stop asks once", async () => {
    H.view = view({ secure_address: `https://${NAME}`, addresses: [NAME], pair_urls: [`https://${NAME}/pair`] });
    H.secure = secure({ address: `https://${NAME}`, serving: true });
    render(<YourPhone />);
    const line = await screen.findByTestId("phone-secure-line");
    expect(line.textContent).toBe(secureLine(`https://${NAME}`));
    expect(line.className).toContain("break-all");
    expect(screen.queryByTestId("phone-secure-use")).toBeNull();
    const stop = screen.getByTestId("phone-secure-stop");
    expect(stop.textContent).toContain(SECURE_STOP);
    fireEvent.click(stop);
    expect(H.posts).toEqual([]);
    H.postAnswer = () => ({ ...secure(), said: "The secure address is no longer used." });
    H.view = view();
    fireEvent.click(screen.getByTestId("phone-secure-stop"));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/phone/secure/off", body: undefined }]));
    await waitFor(() => expect(screen.queryByTestId("phone-secure-line")).toBeNull());
  });

  it("offers nothing without the tailscale program", async () => {
    H.secure = secure({ program: false, running: false, name: "", ask: "" });
    render(<YourPhone />);
    await waitFor(() => expect(H.gets).toContain("/phone/secure"));
    await screen.findByTestId("phone-add");
    expect(screen.queryByTestId("phone-secure-use")).toBeNull();
    expect(screen.queryByTestId("phone-secure-line")).toBeNull();
  });

  it("says when Tailscale no longer serves it, and reads the card again", async () => {
    H.view = view({ secure_address: `https://${NAME}` });
    H.secure = secure({ address: "", words: "Tailscale no longer gives the door for your phone its secure address." });
    render(<YourPhone />);
    await waitFor(() =>
      expect(screen.getByTestId("phone-note").textContent).toBe(
        "Tailscale no longer gives the door for your phone its secure address.",
      ),
    );
    await waitFor(() => expect(H.gets.filter((p) => p === "/phone").length).toBeGreaterThan(1));
  });

  it("says Add to Home Screen under the address: the phone's browser first, then the icon", async () => {
    render(<YourPhone />);
    const add = await screen.findByTestId("phone-add");
    H.postAnswer = () =>
      view({ code: { shown: "482 917", expires_at: new Date(Date.now() + 600_000).toISOString() } });
    fireEvent.click(add);
    const tip = await screen.findByTestId("phone-home-screen-tip");
    expect(tip.textContent).toBe(HOME_SCREEN_TIP);
    // Review round 2: the code is typed in the phone's browser first (an
    // alert's link opens there), then Add to Home Screen; an iPhone's icon
    // is added again with a new code.
    const at = (words: string) => {
      const i = HOME_SCREEN_TIP.indexOf(words);
      expect(i, words).toBeGreaterThanOrEqual(0);
      return i;
    };
    expect(at("Type the code in the phone's browser first: links in alerts open there.")).toBe(0);
    expect(at("Then use Add to Home Screen")).toBeGreaterThan(at("browser first"));
    expect(at("open Iron Jarvis from the icon, press Add your phone here again")).toBeGreaterThan(
      at("Then use Add to Home Screen"),
    );
    // And it is read after the code and the address it is about.
    const following = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(screen.getByTestId("phone-code-digits").compareDocumentPosition(tip) & following).toBe(following);
    expect(screen.getByText(`http://${PC}:8789/pair`).compareDocumentPosition(tip) & following).toBe(following);
  });
});

type TableCase = {
  case: string;
  card: { on: boolean; running: boolean; tailscale: boolean; secure_address: string };
  secure: { program: boolean; running: boolean; name: string; https: boolean; address: string; stale: boolean };
  offer: boolean;
  stop: boolean;
};
const TABLE: TableCase[] = JSON.parse(
  readFileSync(join(__dirname, "fixtures", "secure-offer-11c.json"), "utf-8").replace(/\r\n/g, "\n"),
).cases;

describe("Use a secure address: one table with chat (fixtures/secure-offer-11c.json)", () => {
  it("reads every case", () => {
    expect(TABLE.length).toBeGreaterThanOrEqual(10);
    expect(TABLE.some((c) => c.offer)).toBe(true);
    expect(TABLE.some((c) => c.secure.stale && c.stop)).toBe(true);
  });

  for (const c of TABLE) {
    it(`${c.case}: Use ${c.offer ? "shown" : "not shown"}, Stop ${c.stop ? "shown" : "not shown"}`, async () => {
      H.view = view({
        on: c.card.on,
        running: c.card.running,
        tailscale: c.card.tailscale,
        addresses: c.card.tailscale ? [PC] : [],
        pair_urls: c.card.tailscale ? [`http://${PC}:8789/pair`] : [],
        secure_address: c.card.secure_address,
      });
      H.secure = {
        ...c.secure,
        ask: c.secure.name && c.secure.running ? ASK : "",
        words: c.secure.stale ? "The secure address still leads to the door for your phone at its old port." : "",
      };
      render(<YourPhone />);
      await screen.findByTestId("your-phone");
      const doorReady = c.card.on && c.card.running && c.card.tailscale;
      if (doorReady) {
        await waitFor(() => expect(H.gets).toContain("/phone/secure"));
      } else {
        await waitFor(() => expect(H.gets).toContain("/phone"));
      }
      // The secure read has landed (its mock answers at once): let React apply it.
      await act(async () => {
        await new Promise((r) => setTimeout(r, 0));
      });
      if (!doorReady) expect(H.gets).not.toContain("/phone/secure");
      if (c.offer) {
        expect((await screen.findByTestId("phone-secure-use")).textContent).toBe(SECURE_LABEL);
      } else {
        expect(screen.queryByTestId("phone-secure-use")).toBeNull();
      }
      const stop = () => screen.queryByTestId("phone-secure-stop") ?? screen.queryByTestId("phone-secure-stale-stop");
      if (c.stop) {
        await waitFor(() => expect(stop()).not.toBeNull());
        expect(stop()!.textContent).toContain(SECURE_STOP);
      } else {
        expect(stop()).toBeNull();
      }
      expect(H.posts).toEqual([]);
    });
  }

  it("an address left at the door's old port: Stop asks once, then runs Stop", async () => {
    const old = TABLE.find((c) => c.secure.stale)!;
    H.view = view({ secure_address: old.card.secure_address });
    H.secure = { ...old.secure, ask: ASK, words: "The secure address still leads to the door for your phone at its old port." };
    render(<YourPhone />);
    const row = await screen.findByTestId("phone-secure-stale");
    expect(row.textContent).toContain("old port");
    expect(screen.queryByTestId("phone-note")?.textContent ?? "").not.toContain("old port");
    fireEvent.click(screen.getByTestId("phone-secure-stale-stop"));
    expect(H.posts).toEqual([]);
    H.postAnswer = () => ({ ...secure(), said: "The secure address is no longer used." });
    fireEvent.click(screen.getByTestId("phone-secure-stale-stop"));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/phone/secure/off", body: undefined }]));
    await waitFor(() => expect(screen.queryByTestId("phone-secure-stale")).toBeNull());
  });
});

describe("the card's words", () => {
  it("no word is Tailscale's own name for the network, nor a port", () => {
    const words = [...Object.values(YP), ...Object.values(PL)].flatMap((v) =>
      typeof v === "string" ? [v] : Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [],
    );
    words.push(secureLine("https://desk.tail1234.ts.net"));
    expect(words.length).toBeGreaterThan(20);
    for (const w of words) {
      expect(w.toLowerCase()).not.toContain("tailnet");
      expect(w).not.toContain("443");
    }
  });
});
