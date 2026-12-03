// @vitest-environment jsdom
/**
 * Next leaps 20-b (build-out plan R3.33, idea 20; the extensions plan's
 * E1b): the lookup knows your extensions, and the Directory's. The dashboard
 * half:
 *
 *  - the stream keeps an approval frame's `use_extension` (an id and a name
 *    only) on the pending approval, and only when it is sent;
 *  - the card that asks to use an extension in this chat says "Use faxline
 *    for this chat?"; its "Allow for this chat" hands the page the
 *    extension (the page turns it on, as the Tools menu › Connections does), and any other
 *    card hands the tool alone, as before;
 *  - a missing item names the Directory extensions that can do it, each a
 *    link to its own Connect step (a path of this app only; nothing is added
 *    from the item);
 *  - the Directory opened at `?connect=<id>` opens THAT card's Connect form
 *    (where any key is typed), and no other;
 *  - a Connect door at one extension's step still offers Continue once that
 *    app is connected elsewhere (the G15 offer reads it as the Directory's).
 */
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type React from "react";

const H = vi.hoisted(() => ({
  posts: [] as { path: string; body: unknown }[],
  inbox: { items: [], groups: [], total: 0, unreadable: [], results: [] } as unknown,
  connectors: [] as Record<string, unknown>[],
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    API_BASE: "",
    ijToken: () => "",
    sseUrl: (p: string) => p,
    wsUrl: (p: string) => p,
    onUnauthorizedChange: () => () => {},
    onRequestErrorChange: () => () => {},
    get: vi.fn(async (path: string) => {
      if (path === "/connectors") return { connectors: H.connectors, categories: ["Communication"] };
      if (path === "/mcp/import/sources") return { sources: [] };
      if (path === "/improvements/night") return { offer: null, night: null };
      if (path === "/improvements") return JSON.parse(JSON.stringify(H.inbox));
      return {};
    }),
    post: vi.fn(async (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      return { ok: true };
    }),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
  };
});
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: () => {}, push: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/",
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

import { ApprovalCard, type ApprovalAsk } from "@/components/chat/ApprovalCard";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { decodeSSE, useChatStream } from "@/lib/useChatStream";
import { connectOffer, directoryConnectParam, isAppsDoorHref, APPS_DOOR_HREF } from "@/lib/connectedElsewhere";
import { missingExtensions, decodeInbox } from "@/lib/improvements";

const { __resetApiCache } = await import("@/lib/apiCache");
const DirectoryPage = (await import("@/components/settings/pages/DirectoryPage")).default;

beforeEach(() => {
  H.posts = [];
  __resetApiCache?.();
});
afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

const FRAME = { id: "apr_x1", call_id: "c2", tool: "mcp__faxline__send_fax", args: { number: "555 0100" } };

// ---------------------------------------------------------------------------
describe("the stream keeps use_extension", () => {
  it("the decoder keeps an id and a name, nothing else", () => {
    const yes = decodeSSE(
      "approval",
      JSON.stringify({ ...FRAME, use_extension: { id: "faxline", name: "  Fax Line  " } }),
    ) as Record<string, unknown>;
    expect(yes.use_extension).toEqual({ id: "faxline", name: "Fax Line" });
    const noName = decodeSSE("approval", JSON.stringify({ ...FRAME, use_extension: { id: "faxline" } })) as Record<
      string,
      unknown
    >;
    expect(noName.use_extension).toEqual({ id: "faxline", name: "faxline" });
    for (const junk of [1, "faxline", null, { id: "" }, { id: "../x" }, { id: "a b" }, { name: "x" }]) {
      const no = decodeSSE("approval", JSON.stringify({ ...FRAME, use_extension: junk })) as Record<string, unknown>;
      expect("use_extension" in no, JSON.stringify(junk)).toBe(false);
    }
  });

  async function approvalAfter(f: Record<string, unknown>) {
    let close: () => void = () => {};
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(`event: approval\ndata: ${JSON.stringify(f)}\n\n`));
        close = () => controller.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(stream, { status: 200 })));
    const { result } = renderHook(() => useChatStream());
    let run: Promise<unknown> = Promise.resolve();
    act(() => {
      run = result.current.run({ messages: [] }).catch(() => null);
    });
    await vi.waitFor(() => expect(result.current.approval?.id).toBe("apr_x1"));
    const seen = result.current.approval;
    await act(async () => {
      close();
      await run;
    });
    vi.unstubAllGlobals();
    return seen!;
  }

  it("the real hook puts it on the pending approval, and only when sent", async () => {
    const got = await approvalAfter({ ...FRAME, use_extension: { id: "faxline", name: "faxline" } });
    expect(got.useExtension).toEqual({ id: "faxline", name: "faxline" });
    const plain = await approvalAfter(FRAME);
    expect("useExtension" in plain).toBe(false);
  });
});

// ---------------------------------------------------------------------------
describe("the card that asks to use an extension in this chat", () => {
  const base: ApprovalAsk = {
    id: "apr_x1",
    callId: "c2",
    tool: "mcp__faxline__send_fax",
    args: { number: "555 0100" },
    timeoutS: 0,
    why: "Jarvis found this in an extension that is not on for this chat. “Allow for this chat” turns that extension on here, as the chat's Tools menu › Connections does",
  };

  it("asks to use it here, and Allow for this chat hands the page the extension", async () => {
    const onConversation = vi.fn();
    render(
      <ApprovalCard
        approval={{ ...base, useExtension: { id: "faxline", name: "Fax Line" } }}
        docked
        onConversation={onConversation}
      />,
    );
    expect(screen.getByTestId("approval-use-extension").textContent).toBe("Use Fax Line for this chat?");
    fireEvent.click(screen.getByTestId("approval-scope"));
    await waitFor(() =>
      expect(onConversation.mock.calls).toEqual([["mcp__faxline__send_fax", { id: "faxline", name: "Fax Line" }]]),
    );
    expect(H.posts).toEqual([{ path: "/chat/approvals/apr_x1", body: { decision: "conversation" } }]);
  });

  it("any other card is unchanged: no line, the tool ALONE (one argument, as before)", async () => {
    const onConversation = vi.fn();
    render(<ApprovalCard approval={base} docked onConversation={onConversation} />);
    expect(screen.queryByTestId("approval-use-extension")).toBeNull();
    fireEvent.click(screen.getByTestId("approval-scope"));
    await waitFor(() => expect(onConversation.mock.calls).toEqual([["mcp__faxline__send_fax"]]));
  });

  it("a long extension name wraps at a phone's width", () => {
    const long = "x".repeat(70);
    render(<ApprovalCard approval={{ ...base, useExtension: { id: "faxline", name: long } }} docked />);
    expect(screen.getByTestId("approval-use-extension").className).toContain("[overflow-wrap:anywhere]");
  });
});

// ---------------------------------------------------------------------------
const GID = "missgroup_0a1b2c3d4e5f";

function missing(extra: Record<string, unknown>, home: unknown = null) {
  return {
    id: `missing:${GID}`,
    kind: "missing",
    ref: GID,
    title: "Asked 3 times, no tool: send a fax",
    about: "",
    why: "Each time, Iron Jarvis looked for a feature for it.",
    evidence: ["3 November: “Can you fax this form?”"],
    created_at: "2026-11-20T10:00:00",
    detail: null,
    accept: { label: "Keep as a note for the next version", method: "POST", path: `/capability/misses/${GID}/note`, body: {} },
    decline: { label: "Not needed", method: "POST", path: `/capability/misses/${GID}/decline`, body: {} },
    home,
    extra: { count: 3, ...extra },
  };
}

function inbox(items: unknown[]) {
  return {
    items,
    groups: [{ kind: "missing", label: "Things you asked for that Iron Jarvis can't do yet", count: items.length, shown: items.length }],
    total: items.length,
    unreadable: [],
    results: [],
  };
}

const EXTS = [
  { id: "faxcloud", name: "FaxCloud", href: "/settings?section=connections-apps&connect=faxcloud" },
  { id: "efaxer", name: "eFaxer", href: "/settings?section=connections-apps&connect=efaxer" },
];

describe("a missing item names the Directory extensions that can do it", () => {
  it("each opens its own Connect step; the item's link opens the first", async () => {
    H.inbox = inbox([
      missing(
        { extensions: EXTS, extensions_lead: "Here are two extensions that can:" },
        { href: EXTS[0].href, label: "Open FaxCloud in the Directory" },
      ),
    ]);
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-missing");
    const box = within(group).getByTestId("improvement-extensions");
    expect(box.textContent).toContain("Here are two extensions that can:");
    expect(within(box).getByTestId("improvement-extension-faxcloud").getAttribute("href")).toBe(EXTS[0].href);
    expect(within(box).getByTestId("improvement-extension-efaxer").getAttribute("href")).toBe(EXTS[1].href);
    const home = within(group).getByTestId("improvement-home");
    expect(home.textContent).toBe("Open FaxCloud in the Directory");
    expect(home.getAttribute("href")).toBe(EXTS[0].href);
    // Nothing is added from here: a link only, no press posts anything.
    fireEvent.click(within(box).getByTestId("improvement-extension-faxcloud"));
    expect(H.posts).toEqual([]);
  });

  it("the item's link names the Directory's longest name whole (opened at 390 px it read '… in the Dire')", () => {
    const long = { id: "microsoft_365", name: "Microsoft 365 (Outlook, Calendar, OneDrive)", href: "/settings?section=connections-apps&connect=microsoft_365" };
    // The daemon's longest: a name of 80 (its cap), in its sentence.
    const eighty = "N".repeat(80);
    for (const name of [long.name, eighty]) {
      const label = `Open ${name} in the Directory`;
      const decoded = decodeInbox(
        inbox([missing({ extensions: [{ ...long, name }], extensions_lead: "Here is an extension that can:" }, { href: long.href, label })]),
      );
      expect(decoded.items[0].home).toEqual({ href: long.href, label });
    }
  });

  it("an item with none shows none, and an address that is not this app's is never a link", () => {
    const decoded = decodeInbox(
      inbox([missing({ extensions: [{ id: "x", name: "Evil", href: "https://example.com/x" }, { id: "y", href: "//x" }] })]),
    );
    expect(missingExtensions(decoded.items[0])).toBeNull();
    expect(missingExtensions(decodeInbox(inbox([missing({})])).items[0])).toBeNull();
  });
});

// ---------------------------------------------------------------------------
function card(id: string, name: string, over: Record<string, unknown> = {}) {
  return {
    id,
    name,
    category: "Communication",
    glyph: "",
    blurb: `${name} blurb.`,
    unlocks: `${name} unlocks.`,
    connect_via: "mcp",
    scopes: [],
    docs_url: "",
    fields: [{ name: `${id.toUpperCase()}_TOKEN`, label: `${name} token`, help: "", kind: "secret", optional: false }],
    provider: "",
    connected: false,
    status: "disconnected",
    tools_loaded: 0,
    tool_names: [],
    needs: "",
    package_note: "",
    href: "",
    action: "",
    ...over,
  };
}

describe("the Directory opened at one extension's Connect step", () => {
  it("opens that card's Connect form, and no other", async () => {
    H.connectors = [card("slack", "Slack"), card("gmail", "Gmail")];
    window.history.replaceState(null, "", "/settings?section=connections-apps&connect=slack");
    render(<DirectoryPage />);
    const slack = await screen.findByTestId("connector-card-slack");
    await waitFor(() => expect(within(slack).getByLabelText(/Slack token/)).toBeTruthy());
    const gmail = screen.getByTestId("connector-card-gmail");
    expect(within(gmail).queryByLabelText(/Gmail token/)).toBeNull();
    // Nothing was saved by opening it.
    expect(H.posts).toEqual([]);
  });

  it("without the address, every card is closed", async () => {
    H.connectors = [card("slack", "Slack")];
    render(<DirectoryPage />);
    const slack = await screen.findByTestId("connector-card-slack");
    expect(within(slack).queryByLabelText(/Slack token/)).toBeNull();
  });

  it("reads only an id", () => {
    expect(directoryConnectParam("?section=connections-apps&connect=google_maps")).toBe("google_maps");
    expect(directoryConnectParam("?connect=../../x")).toBe("");
    expect(directoryConnectParam("?connect=")).toBe("");
  });
});

describe("the chat page turns the extension on for the chat", () => {
  it("its one grant path hands an extension to the Tools menu › Connections switch, not the tool list", async () => {
    // The chat page is one very large component; its grant path is read from
    // source, the house pattern for app/chat/page.tsx (vocabulary.test.ts).
    const { readFileSync } = await import("node:fs");
    const { join } = await import("node:path");
    // CI's Windows runners check out with CRLF: normalised at the reader, so
    // the slice below ends at the function's own close.
    const src = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8").replace(/\r\n/g, "\n");
    const at = src.indexOf("function armFromApproval(tool: string, extension?: UseExtension)");
    expect(at).toBeGreaterThan(0);
    const end = src.indexOf("\n  }\n", at);
    expect(end).toBeGreaterThan(at);
    const body = src.slice(at, end);
    expect(body.length).toBeLessThan(6000); // the one function, never the rest of the page
    expect(body).toMatch(/if \(extension\) \{[\s\S]*turnOnConnectors\(\[extension\.id\]\);\s*return;/);
    // At the cap (every switch on) it is not turned on: the page says so.
    expect(body).toMatch(
      /selectedConnectors\.length >= MAX_CONNECTORS\) \{\s*setExtensionCapNote\(extension\.name\);\s*return;/,
    );
    expect(src).toContain("onConversation={armFromApproval}");
    // The note's words: the yes holds for this reply only, and the way on.
    const note = src.slice(src.indexOf('data-testid="extension-cap-note"'));
    expect(note.slice(0, 900).replace(/\s+/g, " ")).toContain(
      "Allowed for this reply only. {extensionCapNote} could not be turned on for this chat: all {MAX_CONNECTORS} of its connections are on. Turn one off in the Tools menu › Connections, then turn {extensionCapNote} on there.",
    );
  });
});

describe("the pane chat's switches", () => {
  it("rides the thread's saved switches first, then the pane's own, deduped, at most six", async () => {
    const { unionConnectors, buildTurnBody } = await import("@/components/terminal/paneChatCore");
    expect(unionConnectors(["slack", "faxline"], ["faxline", "maps"])).toEqual(["slack", "faxline", "maps"]);
    expect(unionConnectors(undefined, [])).toEqual([]);
    expect(unionConnectors(["a", "b", "c", "d", "e", "f"], ["faxline"])).toEqual(["a", "b", "c", "d", "e", "f"]);
    expect(unionConnectors(["", 3 as unknown as string], ["x"])).toEqual(["x"]);
    expect(buildTurnBody({ history: [], cwd: "C:/w", connectors: ["faxline"] }).connectors).toEqual(["faxline"]);
    expect("connectors" in buildTurnBody({ history: [], cwd: "C:/w", connectors: [] })).toBe(false);
  });
});

describe("a Connect door at one extension's step is still the Directory's door", () => {
  it("the G15 offer reads it", () => {
    const href = `${APPS_DOOR_HREF}&connect=google_maps`;
    expect(isAppsDoorHref(href)).toBe(true);
    expect(isAppsDoorHref(APPS_DOOR_HREF)).toBe(true);
    expect(isAppsDoorHref("/settings?section=connections-apps&connect=../x")).toBe(false);
    expect(isAppsDoorHref("/elsewhere")).toBe(false);
    const offer = connectOffer([
      { role: "user" },
      { role: "assistant", doors: [{ href, label: "Connect Google Maps in Settings" }] },
    ]);
    expect(offer?.apps).toEqual([{ door: "Google Maps" }]);
  });
});
