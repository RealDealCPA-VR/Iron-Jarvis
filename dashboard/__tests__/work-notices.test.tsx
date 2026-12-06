// @vitest-environment jsdom
/**
 * Next leaps 03-a (build-out plan R3.1, idea 03): suggestions from Iron
 * Jarvis's own record of your work.
 *
 *  - the bell: a suggestion from the record (`autonomy.proposed` with
 *    `source: "notice"`) is a QUIET row opening Improvements, the suggestion's
 *    own words under it; a watcher's keeps its name;
 *  - Improvements: under "Things Iron Jarvis noticed in your work", each has
 *    its facts and THREE presses: Yes, No, Stop suggesting this kind;
 *  - Yes on "pick it up" opens a new chat in that folder (the route's door);
 *    Stop posts the reject route with `stop_kind`, and says what it turned off.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  inbox: {} as unknown,
  posts: [] as { path: string; body: unknown }[],
  postAnswer: {} as unknown,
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
    get: vi.fn(async (path: string) => {
      if (path === "/improvements/night") return { offer: null, night: null };
      return JSON.parse(JSON.stringify(H.inbox));
    }),
    post: vi.fn(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      // 03-d: an answer per address (the No, then the question's Stop).
      return typeof H.postAnswer === "function" ? (H.postAnswer as (p: string) => unknown)(path) : H.postAnswer;
    }),
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
  };
});

vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import type React from "react";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { NOTICED_ROW_TITLE, toActivity } from "@/components/NotificationBell";
import { askStopOf, decodeInbox, doorNav, noticeDoor, proposalSourceWords } from "@/lib/improvements";
import type { IJEvent } from "@/lib/types";

const ev = (type: string, payload: Record<string, unknown>): IJEvent =>
  ({ id: `e_${Math.random()}`, type, ts: "2026-11-27T03:00:00", session_id: null, payload }) as IJEvent;

const DOOR = "/chat?new=1&folder=D%3A%5CClients%5CHartleys";

function act(label: string, path: string, more: Record<string, unknown> = {}) {
  return { label, method: "POST", path, body: {}, note: "", confirm: false, blocked: "", ...more };
}

const NOTICED = {
  id: "noticed:prop_1",
  kind: "noticed",
  ref: "prop_1",
  title: "“Check the duplicate invoice” has been open for 9 days in Hartleys. Pick it up?",
  about: "An open item that has waited",
  why: "An open item in Hartleys has waited 9 days.",
  evidence: ["From: Bank reconciliation (chat, Nov 18, 2026)", "Open since Nov 18, 2026",
             "No work in Hartleys since Nov 18, 2026"],
  created_at: "2026-11-27T10:00:00",
  detail: null,
  accept: act("Yes", "/proposals/prop_1/approve", { note: "Opens a new chat in Clients › Hartleys. Nothing starts until you send." }),
  decline: act("No", "/proposals/prop_1/reject", { note: "Iron Jarvis won't suggest this again." }),
  stop: act("Stop suggesting this kind", "/proposals/prop_1/reject", {
    body: { stop_kind: true },
    note: "Iron Jarvis stops suggesting open items that have waited a while. You can turn them back on in Settings › Automation.",
  }),
  home: { href: "/chat?thread=t1", label: "Open where it lives" },
  extra: { notice_kind: "open_item", how: "chat", door: DOOR },
};

function inboxOf(items: unknown[]) {
  return {
    items,
    groups: items.length ? [{ kind: "noticed", label: "Things Iron Jarvis noticed in your work", count: items.length, shown: items.length }] : [],
    total: items.length,
    unreadable: [],
  };
}

let went: string[] = [];
const realGo = doorNav.go;

beforeEach(() => {
  H.inbox = inboxOf([NOTICED]);
  H.posts = [];
  H.postAnswer = { status: "ok" };
  went = [];
  doorNav.go = (href: string) => {
    went.push(href);
  };
});
afterEach(() => {
  cleanup();
  doorNav.go = realGo;
  vi.clearAllMocks();
});

describe("the bell", () => {
  it("a suggestion from the record is a quiet row opening Improvements, in its own words", () => {
    const row = toActivity(
      ev("autonomy.proposed", { source: "notice", kind: "open_item", proposal_id: "prop_1", title: NOTICED.title }),
    )!;
    expect(row.title).toBe(NOTICED_ROW_TITLE);
    expect(row.body).toBe(NOTICED.title);
    expect(row.href).toBe("/improvements");
    expect(row.quiet).toBe(true);
    expect(row.attention).toBeFalsy();
  });

  it("a watcher's suggestion keeps the watcher's name and opens Improvements now", () => {
    const row = toActivity(
      ev("autonomy.proposed", { source: "notice", kind: "new_files", sentinel: "scans", title: "Your watcher scans saw 2 new or changed files in Intake" }),
    )!;
    expect(row.title).toBe("Your watcher scans noticed changes · Review");
    expect(row.href).toBe("/improvements");
    expect(row.quiet).toBe(true);
  });
});

describe("Improvements", () => {
  it("lists it with its facts and three presses", async () => {
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    expect(within(card).getByText(NOTICED.title)).toBeTruthy();
    const facts = within(card).getByTestId("improvement-evidence");
    expect(facts.textContent).toContain("From: Bank reconciliation (chat, Nov 18, 2026)");
    expect(within(card).getByTestId("improvement-accept").textContent).toBe("Yes");
    expect(within(card).getByTestId("improvement-decline").textContent).toBe("No");
    expect(within(card).getByTestId("improvement-stop").textContent).toBe("Stop suggesting this kind");
  });

  it("Yes opens a new chat in that folder, from the route's own door", async () => {
    H.postAnswer = { status: "opened", door: DOOR, session_id: null, note: "A new chat opens in that folder. Nothing starts until you send." };
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-accept"));
    await waitFor(() => expect(went).toEqual([DOOR]));
    expect(H.posts).toEqual([{ path: "/proposals/prop_1/approve", body: {} }]);
    expect(await screen.findByText("A new chat opens in that folder. Nothing starts until you send.")).toBeTruthy();
  });

  it("No is a plain reject and opens nothing", async () => {
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-decline"));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/proposals/prop_1/reject", body: {} }]));
    expect(went).toEqual([]);
  });

  it("Stop suggesting this kind posts stop_kind and says what it turned off", async () => {
    H.postAnswer = { status: "rejected", stopped_kind: "open_item", note: "Iron Jarvis won't suggest open items that have waited a while again. Turn them back on in Settings › Automation." };
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-stop"));
    await waitFor(() => expect(H.posts).toEqual([{ path: "/proposals/prop_1/reject", body: { stop_kind: true } }]));
    expect(await screen.findByText(/won't suggest open items that have waited a while again/)).toBeTruthy();
    expect(went).toEqual([]);
  });

  it("a door of any other shape is never opened", async () => {
    expect(noticeDoor({ door: DOOR })).toBe(DOOR);
    expect(noticeDoor({ door: "https://example.test/x" })).toBe("");
    expect(noticeDoor({ door: "//evil.test/chat?new=1&folder=a" })).toBe("");
    expect(noticeDoor({ door: "/chat?new=1&folder=a&ask=send%20it" })).toBe("");
    expect(noticeDoor({ door: "/settings" })).toBe("");
    expect(noticeDoor(null)).toBe("");
  });

  it("a Stop whose address is not a suggestion route is dropped", () => {
    const bad = { ...NOTICED, stop: act("Stop suggesting this kind", "/settings") };
    const [it] = decodeInbox(inboxOf([bad])).items;
    expect(it.stop).toBeNull();
    const [good] = decodeInbox(inboxOf([NOTICED])).items;
    expect(good.stop?.body).toEqual({ stop_kind: true });
  });

  it("the Autonomy page names where a suggestion came from in plain words, never the engine's", async () => {
    expect(proposalSourceWords("notice")).toBe("Noticed in your work");
    expect(proposalSourceWords("sentinel")).toBe("Watcher");
    expect(proposalSourceWords("deliberation")).toBe("From your goals");
    expect(proposalSourceWords("some_new_engine_name")).toBe("");
    expect(proposalSourceWords(undefined)).toBe("");
    const { readFileSync } = await import("node:fs");
    const { join } = await import("node:path");
    const page = readFileSync(join(__dirname, "..", "app", "autonomy", "page.tsx"), "utf8").replace(/\r\n/g, "\n");
    expect(page).not.toMatch(/>\{p\.source\}</);
    expect(page).toContain("proposalSourceWords(p.source)");
  });
});

// --------------------------------------------------------------------------- //
// 03-d: it learns which kinds you want
// --------------------------------------------------------------------------- //
const STOP_NOTE = "Iron Jarvis won't suggest open items that have waited a while again. Turn them back on in Settings › Automation.";
const ASK = {
  kind: "open_item",
  question: "Stop suggesting this kind?",
  why: "That is your third No in a row to open items that have waited a while.",
  stop: act("Stop suggesting this kind", "/notices/kinds/open_item/stop", { note: STOP_NOTE }),
  keep: { label: "Keep suggesting" },
};

describe("03-d: the third No in a row asks once", () => {
  it("the No that carries the question shows it, and its Stop presses that kind's own stop route", async () => {
    H.postAnswer = (path: string) =>
      path.endsWith("/reject") ? { status: "rejected", ask_stop: ASK } : { ok: true, stopped_kind: "open_item", note: STOP_NOTE };
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-decline"));
    const ask = await screen.findByTestId("improvements-ask-stop");
    expect(ask.textContent).toContain("That is your third No in a row to open items that have waited a while.");
    expect(ask.textContent).toContain("Stop suggesting this kind?");
    expect(within(ask).getByTestId("improvements-ask-stop-keep").textContent).toBe("Keep suggesting");
    fireEvent.click(within(ask).getByTestId("improvements-ask-stop-yes"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(STOP_NOTE));
    expect(H.posts).toEqual([
      { path: "/proposals/prop_1/reject", body: {} },
      { path: "/notices/kinds/open_item/stop", body: {} },
    ]);
    expect(screen.queryByTestId("improvements-ask-stop")).toBeNull();
  });

  it("Keep suggesting presses nothing and the question goes", async () => {
    H.postAnswer = { status: "rejected", ask_stop: ASK };
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-decline"));
    fireEvent.click(await screen.findByTestId("improvements-ask-stop-keep"));
    await waitFor(() => expect(screen.queryByTestId("improvements-ask-stop")).toBeNull());
    expect(H.posts).toEqual([{ path: "/proposals/prop_1/reject", body: {} }]);
  });

  it("a plain No, and Stop suggesting this kind, ask nothing", async () => {
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-decline"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe("Taken off the list."));
    expect(screen.queryByTestId("improvements-ask-stop")).toBeNull();
  });

  it("a question whose Stop is not that kind's own stop route is never shown", () => {
    expect(askStopOf({ ask_stop: ASK })?.stop.path).toBe("/notices/kinds/open_item/stop");
    expect(askStopOf({ ask_stop: { ...ASK, stop: act("Stop suggesting this kind", "/settings") } })).toBeNull();
    expect(askStopOf({ ask_stop: { ...ASK, stop: act("Stop", "/notices/kinds/stalled_work/stop") } })).toBeNull();
    expect(askStopOf({ ask_stop: { ...ASK, stop: act("Stop", "/notices/kinds/open_item/on") } })).toBeNull();
    expect(askStopOf({ status: "rejected" })).toBeNull();
    expect(askStopOf(null)).toBeNull();
  });
});

describe("03-d: kinds you stopped", () => {
  const AGAIN_NOTE = "Iron Jarvis will suggest these again: work that did not finish.";
  const STOPPED = {
    kind: "stalled_work",
    about: "Work that did not finish",
    setting: "notice_stalled_work",
    again: act("Suggest again", "/notices/kinds/stalled_work/on", { note: AGAIN_NOTE }),
  };

  it("are listed under the suggestions, each with Suggest again, and in no count", async () => {
    H.inbox = { ...inboxOf([]), stopped_kinds: [STOPPED] };
    H.postAnswer = { ok: true, kind: "stalled_work", note: AGAIN_NOTE };
    render(<ImprovementsInbox />);
    const part = await screen.findByTestId("improvements-stopped-kinds");
    expect(within(part).getByText("Kinds you stopped")).toBeTruthy();
    expect(within(part).getByTestId("improvements-stopped-stalled_work").textContent).toContain("Work that did not finish");
    expect(screen.queryByTestId("improvements-count")).toBeNull();
    fireEvent.click(within(part).getByTestId("improvements-suggest-again-stalled_work"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(AGAIN_NOTE));
    expect(H.posts).toEqual([{ path: "/notices/kinds/stalled_work/on", body: {} }]);
  });

  it("a kind whose Suggest again is not its own route is dropped", () => {
    const wrong = { ...STOPPED, again: act("Suggest again", "/notices/kinds/open_item/on") };
    const off = { ...STOPPED, again: act("Suggest again", "/settings") };
    expect(decodeInbox({ ...inboxOf([]), stopped_kinds: [STOPPED, wrong, off] }).stoppedKinds.map((k) => k.kind))
      .toEqual(["stalled_work"]);
    expect(decodeInbox(inboxOf([])).stoppedKinds).toEqual([]);
  });

  it("stacks at 390 px: the rows wrap and every run of words may break", async () => {
    const { readFileSync } = await import("node:fs");
    const { join } = await import("node:path");
    const src = readFileSync(join(__dirname, "..", "components", "improvements", "ImprovementsInbox.tsx"), "utf8");
    const part = src.slice(src.indexOf("function StoppedKindsPart"));
    expect(part).toContain("flex min-w-0 flex-wrap");
    expect(part).toContain("min-w-0 break-words");
    const ask = readFileSync(join(__dirname, "..", "components", "improvements", "AskStopLine.tsx"), "utf8");
    expect(ask).toContain("break-words");
    expect(ask).toContain("flex-wrap");
    for (const file of [src, ask]) expect(file).not.toMatch(/\bw-\[\d+px\]|\bmin-w-\[\d+px\]/);
  });
});

describe("03-d: the shared question", () => {
  it("its Stop presses that kind's own route, says the route's words and takes the question away", async () => {
    const { AskStopLine } = await import("@/components/improvements/AskStopLine");
    const done: string[] = [];
    let kept = 0;
    H.postAnswer = { ok: true, stopped_kind: "open_item", note: STOP_NOTE };
    render(<AskStopLine ask={askStopOf({ ask_stop: ASK })!} onDone={(w) => done.push(w)} onKeep={() => (kept += 1)} />);
    fireEvent.click(screen.getByTestId("improvements-ask-stop-yes"));
    await waitFor(() => expect(done).toEqual([STOP_NOTE]));
    expect(kept).toBe(1);
    expect(H.posts).toEqual([{ path: "/notices/kinds/open_item/stop", body: {} }]);
  });
});

// --------------------------------------------------------------------------- //
// 03-d review 2: the question is seen where the No was pressed, and stays
// until answered; an answered suggestion is refused in plain words
// --------------------------------------------------------------------------- //
function noticedN(n: number) {
  const ref = `prop_${n}`;
  return {
    ...NOTICED,
    id: `noticed:${ref}`,
    ref,
    title: `Suggestion number ${n}. Pick it up?`,
    accept: act("Yes", `/proposals/${ref}/approve`),
    decline: act("No", `/proposals/${ref}/reject`),
    stop: act("Stop suggesting this kind", `/proposals/${ref}/reject`, { body: { stop_kind: true } }),
  };
}

/** The server: an answered suggestion leaves the list it reads next. */
function answeredLeave(answers: Record<string, unknown>) {
  return (path: string) => {
    const ref = path.split("/")[2];
    const inbox = H.inbox as ReturnType<typeof inboxOf>;
    H.inbox = inboxOf(inbox.items.filter((i) => (i as { ref: string }).ref !== ref));
    return answers[path] ?? { status: "ok" };
  };
}

describe("03-d review 2: where the question shows", () => {
  it("a No on the last card of a long list asks next to that card, takes the focus, and is heard", async () => {
    H.inbox = inboxOf([1, 2, 3, 4, 5].map(noticedN));
    H.postAnswer = answeredLeave({ "/proposals/prop_5/reject": { status: "rejected", ask_stop: ASK } });
    render(<ImprovementsInbox />);
    const last = await screen.findByTestId("improvement-noticed:prop_5");
    fireEvent.click(within(last).getByTestId("improvement-decline"));
    const ask = await screen.findByTestId("improvements-ask-stop");
    // In the answered card's place: inside its group, right after the card above it.
    await waitFor(() => expect(screen.queryByTestId("improvement-noticed:prop_5")).toBeNull());
    const group = screen.getByTestId("improvements-group-noticed");
    expect(group.contains(screen.getByTestId("improvements-ask-stop"))).toBe(true);
    const above = screen.getByTestId("improvement-noticed:prop_4");
    expect(above.nextElementSibling).toBe(screen.getByTestId("improvements-ask-stop-spot"));
    // It takes the focus (so it is in view), and the status line reads it out.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId("improvements-ask-stop")));
    expect(ask.getAttribute("aria-label")).toBe("Stop suggesting this kind?");
    expect(screen.getByTestId("improvements-note").textContent).toContain(
      "That is your third No in a row to open items that have waited a while. Stop suggesting this kind?",
    );
  });

  it("a later Yes on another card leaves the question in place", async () => {
    H.inbox = inboxOf([1, 2, 3, 4, 5].map(noticedN));
    H.postAnswer = answeredLeave({
      "/proposals/prop_3/reject": { status: "rejected", ask_stop: ASK },
      "/proposals/prop_1/approve": { status: "executed", session_id: "session_1" },
    });
    render(<ImprovementsInbox />);
    fireEvent.click(within(await screen.findByTestId("improvement-noticed:prop_3")).getByTestId("improvement-decline"));
    await screen.findByTestId("improvements-ask-stop");
    await waitFor(() => expect(screen.queryByTestId("improvement-noticed:prop_3")).toBeNull());
    fireEvent.click(within(screen.getByTestId("improvement-noticed:prop_1")).getByTestId("improvement-accept"));
    await waitFor(() => expect(screen.queryByTestId("improvement-noticed:prop_1")).toBeNull());
    expect(screen.getByTestId("improvements-ask-stop")).toBeTruthy();
    // Still where the No was pressed: after the card that was above it.
    expect(screen.getByTestId("improvement-noticed:prop_2").nextElementSibling)
      .toBe(screen.getByTestId("improvements-ask-stop-spot"));
    expect(H.posts.map((p) => p.path)).toEqual(["/proposals/prop_3/reject", "/proposals/prop_1/approve"]);
  });

  it("with no card left in its group, it shows at the top of the page", async () => {
    H.postAnswer = answeredLeave({ "/proposals/prop_1/reject": { status: "rejected", ask_stop: ASK } });
    render(<ImprovementsInbox />);
    fireEvent.click(within(await screen.findByTestId("improvement-noticed:prop_1")).getByTestId("improvement-decline"));
    await waitFor(() => expect(screen.queryByTestId("improvement-noticed:prop_1")).toBeNull());
    const ask = await screen.findByTestId("improvements-ask-stop");
    expect(screen.queryByTestId("improvements-ask-stop-spot")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(ask));
  });

  it("a kind stopped since needs no question", async () => {
    H.postAnswer = (path: string) => {
      H.inbox = {
        ...inboxOf([]),
        stopped_kinds: [{ kind: "open_item", about: "Open items", setting: "notice_open_items",
                          again: act("Suggest again", "/notices/kinds/open_item/on") }],
      };
      return path.endsWith("/reject") ? { status: "rejected", ask_stop: ASK } : {};
    };
    render(<ImprovementsInbox />);
    fireEvent.click(within(await screen.findByTestId("improvement-noticed:prop_1")).getByTestId("improvement-decline"));
    await screen.findByTestId("improvements-stopped-kinds");
    expect(screen.queryByTestId("improvements-ask-stop")).toBeNull();
  });
});

describe("03-d review 2: an answered suggestion, in plain words", () => {
  it("a No on a suggestion answered elsewhere shows the route's plain sentence on the card and the page", async () => {
    const { post, ApiError } = await import("@/lib/api");
    const ANSWERED = "That suggestion was already answered, so nothing changed.";
    vi.mocked(post).mockImplementationOnce(async (path: string, body: unknown) => {
      H.posts.push({ path, body });
      throw new (ApiError as unknown as new (m: string, s: number) => Error)(ANSWERED, 409);
    });
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_1");
    fireEvent.click(within(card).getByTestId("improvement-decline"));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toBe(ANSWERED));
    expect(card.textContent).toContain(ANSWERED);
    expect(document.body.textContent).not.toMatch(/proposal|already rejected|already approved/);
  });
});
