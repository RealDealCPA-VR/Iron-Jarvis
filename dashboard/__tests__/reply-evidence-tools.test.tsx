/**
 * R5.18 (phase 27-c, idea 27 "Show me it works"): the same before and after
 * pictures under a Build › Code reply (the user's own coding tool), and on a
 * night task's Last night row.
 *
 *  - Build › Code: the daemon writes ONE `pictures` record per reply into the
 *    session's log (`for_turn` names the reply); the conversation draws it
 *    under that reply through the SAME ReplyPictures row as Chat › Code, a
 *    newer record of the same reply (a Show me's after) replacing it IN
 *    PLACE; the pictures load from the Build › Code session's own path; Show
 *    me is offered only under the NEWEST reply's row (never a row of the reply
 *    before, written once the next message had started) and posts only the
 *    reply's id (the page is the folder's, never a Browser address); the
 *    session reads again while the after picture is being taken.
 *  - Last night: a task whose work changed a screen shows the picture of its
 *    folder's page from its coding session's reply; one without says why in
 *    the daemon's own sentence; the picture is full width on a phone.
 */
import type { ReactNode } from "react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => ({
  calls: [] as { method: string; path: string; body?: unknown }[],
  summaries: {} as unknown,
  answer: {} as unknown,
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  const answer = (method: string, p: string, body?: unknown) => {
    api.calls.push({ method, path: p, body });
    if (method === "GET" && p.startsWith("/build/night/summaries")) return Promise.resolve(api.summaries);
    if (method === "POST") return Promise.resolve(api.answer);
    return Promise.resolve({});
  };
  return {
    ApiError: MockApiError,
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
    API_BASE: "http://d",
    ijToken: () => "tok",
    flattenDetail: (d: unknown) => String(d),
    sseUrl: (p: string) => p,
  };
});
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: null, refresh: () => {}, epoch: 0 }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/terminals",
}));
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

import { CodeConversation, newestPicturesRow } from "@/components/buildCode/CodeConversation";
import { LastNightList } from "@/components/harness/LastNightList";
import {
  CODE_BACKGROUND_REREAD_MS,
  backgroundRereadMs,
  decodeCodeEvent,
  decodeCodeSession,
  foldConversation,
  withNewerNotices,
  type CodeEvent,
} from "@/lib/buildApp";
import { decodeNightPicture, decodeRow } from "@/lib/nightShift";
import { APP_SHOW_ME_TITLE, NIGHT_PICTURE_LABEL, requestShowMe } from "@/lib/replyPictures";

const NOT_ASKED =
  'No before picture: one is taken only when your message asks for it ("show me it works") or when pictures by themselves are on.';
const BEFORE = { id: "before", label: "Before", where: "localhost:5173/", at: "2026-11-20T10:00:01+00:00", sha: "aaaaaaaaaaaaaaaa" };
const AFTER = { id: "after", label: "After", where: "localhost:5173/", at: "2026-11-20T10:00:09+00:00", sha: "bbbbbbbbbbbbbbbb" };

function turn(id: string, n: number): Record<string, unknown>[] {
  return [
    { type: "user", at: `2026-11-20T10:0${n}:00Z`, text: "move the button", files: [], turn: id },
    { type: "text_done", at: `2026-11-20T10:0${n}:03Z`, item: `a-${id}`, text: "Moved it.", turn: id },
    { type: "done", at: `2026-11-20T10:0${n}:04Z`, stop: "completed", turn: id },
  ];
}

function pics(forTurn: string, evidence: Record<string, unknown>, at = "2026-11-20T10:00:09Z") {
  return { type: "pictures", at, for_turn: forTurn, evidence };
}

function events(raw: Record<string, unknown>[]): CodeEvent[] {
  return raw.map((e) => decodeCodeEvent(e)).filter((e): e is CodeEvent => !!e);
}

const MARK = { kind: "pictures", screen: true, items: [], note: "", beforeNote: NOT_ASKED };
const BOTH = { kind: "pictures", screen: true, items: [BEFORE, AFTER], note: "" };

beforeEach(() => {
  api.calls = [];
  api.answer = {};
  api.summaries = {};
});
afterEach(cleanup);

describe("Build › Code: a reply's pictures", () => {
  it("decodes by whitelist and folds one row per reply, a newer record in place", () => {
    const rows = foldConversation(events([...turn("t1", 0), pics("t1", MARK), pics("t1", BOTH, "2026-11-20T10:00:30Z")]))
      .items;
    const p = rows.filter((r) => r.kind === "pictures");
    expect(p).toHaveLength(1);
    expect(rows[rows.length - 1].kind).toBe("pictures");
    expect(p[0].kind === "pictures" && p[0].evidence).toEqual(BOTH);
    // A record that names no reply, or not of a screen change, is not drawn.
    expect(decodeCodeEvent(pics("", BOTH))).toBeNull();
    expect(decodeCodeEvent(pics("t1", { ...BOTH, screen: false }))).toBeNull();
  });

  it("draws the same row as Chat › Code, loading from the Build › Code session's own path", () => {
    render(<CodeConversation items={foldConversation(events([...turn("t1", 0), pics("t1", BOTH)])).items} folder="D:\\shop" sessionId="app_1" />);
    const imgs = within(screen.getByTestId("reply-pictures-strip")).getAllByRole("img");
    expect(imgs.map((i) => i.getAttribute("src"))).toEqual([
      "http://d/build/app/sessions/app_1/evidence/t1/before?v=aaaaaaaaaaaaaaaa&token=tok",
      "http://d/build/app/sessions/app_1/evidence/t1/after?v=bbbbbbbbbbbbbbbb&token=tok",
    ]);
    // It has its after: Show me is not offered over it.
    expect(screen.queryByTestId("reply-pictures-show-me")).toBeNull();
  });

  it("Show me under the newest reply posts only that reply's id, and draws the after it answers", async () => {
    api.answer = { evidence: { kind: "pictures", screen: true, items: [AFTER], note: NOT_ASKED }, offer: false };
    const items = foldConversation(events([...turn("t1", 0), pics("t1", MARK)])).items;
    render(<CodeConversation items={items} folder="D:\\shop" sessionId="app_1" />);
    // A mark only: no picture, nothing said yet, one quiet press.
    expect(screen.queryByTestId("reply-pictures-strip")).toBeNull();
    expect(screen.queryByTestId("reply-pictures-note")).toBeNull();
    const press = screen.getByTestId("reply-pictures-show-me");
    expect(press.getAttribute("title")).toBe(APP_SHOW_ME_TITLE);
    fireEvent.click(press);
    await waitFor(() => expect(screen.getByTestId("reply-picture-after")).toBeTruthy());
    // The daemon's own sentence about the missing before, as sent.
    expect(screen.getByTestId("reply-pictures-note").textContent).toBe(NOT_ASKED);
    expect(api.calls.filter((c) => c.method === "POST")).toEqual([
      { method: "POST", path: "/build/app/sessions/app_1/evidence", body: { turn_id: "t1" } },
    ]);
  });

  it("typed alone, the words press the newest row's own Show me", async () => {
    api.answer = { evidence: { kind: "pictures", screen: true, items: [AFTER], note: "" }, offer: false };
    render(<CodeConversation items={foldConversation(events([...turn("t1", 0), pics("t1", MARK)])).items} folder="D:\\shop" sessionId="app_1" />);
    expect(requestShowMe("app_1", "t1")).toBe(true);
    await waitFor(() => expect(screen.getByTestId("reply-picture-after")).toBeTruthy());
    expect(requestShowMe("app_1", "t0")).toBe(false);
  });

  it("never offers Show me under an earlier reply, while a reply runs, or in an archived session", () => {
    const two = foldConversation(events([...turn("t1", 0), pics("t1", MARK), ...turn("t2", 1)])).items;
    render(<CodeConversation items={two} folder="D:\\shop" sessionId="app_1" />);
    expect(screen.getByTestId("reply-pictures")).toBeTruthy();
    expect(screen.queryByTestId("reply-pictures-show-me")).toBeNull();
    cleanup();
    // The reply before's row written once the next message started: not the newest reply's.
    const late = foldConversation(events([...turn("t1", 0), turn("t2", 1)[0], pics("t1", MARK), ...turn("t2", 1).slice(1)]))
      .items;
    expect(newestPicturesRow(late)).toBe(-1);
    // ... and while that next message's reply has not ended yet.
    const meanwhile = foldConversation(events([...turn("t1", 0), turn("t2", 1)[0], pics("t1", MARK)])).items;
    expect(newestPicturesRow(meanwhile)).toBe(-1);
    const one = foldConversation(events([...turn("t1", 0), pics("t1", MARK)])).items;
    expect(newestPicturesRow(one)).toBe(one.length - 1);
    render(<CodeConversation items={one} folder="D:\\shop" sessionId="app_1" running />);
    expect((screen.getByTestId("reply-pictures-show-me") as HTMLButtonElement).disabled).toBe(true);
    cleanup();
    render(<CodeConversation items={one} folder="D:\\shop" sessionId="app_1" archived />);
    expect(screen.queryByTestId("reply-pictures-show-me")).toBeNull();
  });

  it("the session reads again while the after picture is being taken, and keeps a record written meanwhile", () => {
    const s = decodeCodeSession({ id: "app_1", tool: "claude", folder: "D:\\shop", picturing: true });
    expect(s?.picturing).toBe(true);
    expect(backgroundRereadMs({ ...s!, background: 0, backgroundHelpers: 0, selfReply: false }, false)).toBe(
      CODE_BACKGROUND_REREAD_MS,
    );
    expect(backgroundRereadMs({ ...s!, picturing: false, background: 0, backgroundHelpers: 0, selfReply: false }, false)).toBe(0);
    const drawn = events(turn("t1", 0));
    const saved = events([...turn("t1", 0).slice(0, 1), pics("t1", BOTH)]);
    expect(withNewerNotices(drawn, saved).some((e) => e.type === "pictures")).toBe(true);
  });
});

describe("Last night: a night task's picture", () => {
  function fixture(): unknown {
    const file = path.join(__dirname, "fixtures", "last-night-v1399.json");
    return JSON.parse(readFileSync(file, "utf-8").replace(/\r\n/g, "\n"));
  }

  it("shows the picture of the folder's page from the task's own reply, or why there is none", async () => {
    api.summaries = fixture();
    render(<LastNightList onOpenSession={vi.fn()} focusNight={null} />);
    await screen.findByTestId("last-night-rows-2026-10-26");
    const pic = screen.getByTestId("last-night-picture-night_done");
    expect(pic.querySelector("img")?.getAttribute("src")).toBe(
      "http://d/build/sessions/bs_done/evidence/t-done-1/after?v=c0ffee00c0ffee00&token=tok",
    );
    expect(pic.textContent).toContain(`${NIGHT_PICTURE_LABEL} · localhost:5173/`);
    // Full width on a phone, at most 320 px on a wide screen.
    expect(pic.className).toContain("max-w-full");
    expect(pic.className).toContain("sm:max-w-[320px]");
    expect(screen.getByTestId("last-night-picture-note-night_needs").textContent).toBe(
      "No picture: the page did not start within 60 seconds.",
    );
    expect(screen.queryByTestId("last-night-picture-night_fail")).toBeNull();
    expect(screen.queryByTestId("last-night-picture-note-night_fail")).toBeNull();
    fireEvent.click(screen.getByTestId("last-night-picture-open-night_done"));
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("decodes only an after picture of a named reply", () => {
    const ok = { thread_id: "bs_1", turn: "t1", id: "after", where: "x", at: "", sha: "abc" };
    expect(decodeNightPicture(ok)?.item.id).toBe("after");
    expect(decodeNightPicture({ ...ok, id: "before" })).toBeNull();
    expect(decodeNightPicture({ ...ok, turn: "../x" })).toBeNull();
    expect(decodeNightPicture({ ...ok, turn: ".." })).toBeNull();
    expect(decodeNightPicture({ ...ok, thread_id: "" })).toBeNull();
    expect(decodeRow({ id: "r1", state: "done" })?.picture).toBeNull();
  });
});
