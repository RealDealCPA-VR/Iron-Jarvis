// @vitest-environment jsdom
/**
 * Next leaps 03-c (build-out plan R5.1, idea 03, D-03.4): mail, calendar and
 * any folder you work in.
 *
 *  - the mail's and the calendar's switch are each OFFERED ONCE on
 *    Improvements ("reads subjects and dates only, no message text"): Turn it
 *    on / Not now press their own routes, and no other address is a decision;
 *  - Yes on mail waiting for a reply opens a NEW chat with the request in the
 *    box (`/chat?new=1&ask=…`, the route's own door); never a door with a
 *    folder AND words, never another address.
 *
 * The real ImprovementsInbox; only the network and the event socket are
 * stubbed.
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
      return H.postAnswer;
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
import { decodeInbox, doorNav, isDecisionPath, noticeDoor } from "@/lib/improvements";

function act(label: string, path: string, more: Record<string, unknown> = {}) {
  return { label, method: "POST", path, body: {}, note: "", confirm: false, blocked: "", ...more };
}

const MAIL_WHY =
  "Every few hours Iron Jarvis can look at the mailbox of your email destination and suggest a follow-up when " +
  "something you sent has had no reply for 3 days. It reads subjects and dates only, no message text. It calls " +
  "no model, sends nothing and marks nothing as read. The suggestions stay on this PC and your own network: " +
  "they are never sent to your phone, and in chat only a Local only chat's model is told their words.";
const ON_NOTE = "Iron Jarvis looks at your mail from its next look, every few hours. Settings › Automation can turn it off again, with Undo.";

const OFFER = {
  id: "notice_offer:mail",
  kind: "notice_offer",
  ref: "mail",
  title: "Suggest follow-ups from your mail?",
  about: "",
  why: MAIL_WHY,
  evidence: ["Mailbox: email"],
  created_at: "",
  detail: null,
  accept: act("Turn it on", "/notices/mail/on", { note: ON_NOTE }),
  decline: act("Not now", "/notices/mail/decline", { note: "Not now. Iron Jarvis won't offer it again." }),
  home: { href: "/settings?focus=notice_mail", label: "Open" },
  extra: {},
};

const ASK_DOOR =
  "/chat?new=1&ask=Draft%20a%20follow-up%20to%20Pat%20Baker%20about%20%E2%80%9CProposal%E2%80%9D%2C%20which%20I%20sent%20on%20Nov%2028%2C%202026.";

const MAIL = {
  id: "noticed:prop_a1",
  kind: "noticed",
  ref: "prop_a1",
  title: "“Proposal” to Pat Baker has had no reply for 6 days. Want a follow-up drafted?",
  about: "Mail waiting for a reply",
  why: "Mail you sent 6 days ago has had no reply.",
  evidence: ["Sent to Pat Baker on Nov 28, 2026", "Subject: “Proposal”", "No reply in any of your mail folders since then"],
  created_at: "2026-12-04T10:00:00",
  detail: null,
  accept: act("Yes", "/proposals/prop_a1/approve", {
    note: "Opens a new chat with a request for a follow-up in the box. Nothing is sent until you send it.",
  }),
  decline: act("No", "/proposals/prop_a1/reject", { note: "Iron Jarvis won't suggest this again." }),
  stop: act("Stop suggesting this kind", "/proposals/prop_a1/reject", { body: { stop_kind: true } }),
  home: null,
  extra: { notice_kind: "no_reply", how: "ask", door: ASK_DOOR, local_only: true },
};

function inboxOf(items: Array<{ kind: string } & Record<string, unknown>>) {
  const kinds = [...new Set(items.map((i) => i.kind))];
  return {
    items,
    groups: kinds.map((k) => ({
      kind: k,
      label: k === "notice_offer" ? "Suggestions from your mail and calendar" : "Things Iron Jarvis noticed in your work",
      count: items.filter((i) => i.kind === k).length,
      shown: items.filter((i) => i.kind === k).length,
    })),
    total: items.length,
    unreadable: [],
  };
}

let went: string[] = [];
const realGo = doorNav.go;

beforeEach(() => {
  H.posts = [];
  H.postAnswer = { ok: true };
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

describe("the mail's switch, offered once", () => {
  it("says what it reads in plain words, with two answers", async () => {
    H.inbox = inboxOf([OFFER]);
    render(<ImprovementsInbox />);
    const group = await screen.findByTestId("improvements-group-notice_offer");
    expect(group.textContent).toContain("Suggestions from your mail and calendar");
    expect(group.textContent).toContain("It reads subjects and dates only, no message text.");
    expect(within(group).getByTestId("improvement-accept").textContent).toBe("Turn it on");
    expect(within(group).getByTestId("improvement-decline").textContent).toBe("Not now");
  });

  it("Turn it on presses its own route and says what the route said", async () => {
    H.inbox = inboxOf([OFFER]);
    H.postAnswer = { ok: true, note: ON_NOTE, action_id: "cfg_1" };
    render(<ImprovementsInbox />);
    const on = await screen.findByTestId("improvement-accept");
    H.inbox = inboxOf([]);
    fireEvent.click(on);
    await waitFor(() => expect(H.posts.map((p) => p.path)).toEqual(["/notices/mail/on"]));
    await waitFor(() => expect(screen.getByTestId("improvements-note").textContent).toContain("from its next look"));
  });

  it("only its own two routes, for mail and calendar, are decisions", () => {
    for (const which of ["mail", "calendar"]) {
      expect(isDecisionPath(`/notices/${which}/on`)).toBe(true);
      expect(isDecisionPath(`/notices/${which}/decline`)).toBe(true);
    }
    expect(isDecisionPath("/notices/phone/on")).toBe(false);
    expect(isDecisionPath("/notices/mail/off")).toBe(false);
    expect(isDecisionPath("/notices/mail/on/../../settings")).toBe(false);
    const got = decodeInbox(inboxOf([{ ...OFFER, accept: act("Turn it on", "/settings") }]));
    expect(got.items[0].accept).toBeNull();
    expect(got.items[0].decline?.path).toBe("/notices/mail/decline");
  });
});

describe("Yes on mail waiting for a reply", () => {
  it("opens a new chat with the request in the box, from the route's own door", async () => {
    H.inbox = inboxOf([MAIL]);
    H.postAnswer = {
      status: "opened",
      door: ASK_DOOR,
      session_id: null,
      note: "A new chat opens with the request in the box. Nothing is sent until you send it.",
    };
    render(<ImprovementsInbox />);
    const card = await screen.findByTestId("improvement-noticed:prop_a1");
    expect(within(card).getByTestId("improvement-evidence").textContent).toContain("Subject: “Proposal”");
    fireEvent.click(within(card).getByTestId("improvement-accept"));
    await waitFor(() => expect(went).toEqual([ASK_DOOR]));
    expect(H.posts).toEqual([{ path: "/proposals/prop_a1/approve", body: {} }]);
    expect(await screen.findByText("A new chat opens with the request in the box. Nothing is sent until you send it.")).toBeTruthy();
  });

  it("only the ask door's own shape is opened", () => {
    expect(noticeDoor({ door: ASK_DOOR })).toBe(ASK_DOOR);
    expect(noticeDoor({ door: "/chat?new=1&ask=hi&folder=a" })).toBe("");
    expect(noticeDoor({ door: "/chat?new=1&folder=a&ask=send%20it" })).toBe("");
    expect(noticeDoor({ door: "/chat?new=1&ask=" })).toBe("");
    expect(noticeDoor({ door: "/chat?new=1&ask=a b" })).toBe("");
    expect(noticeDoor({ door: "/chat?ask=hi" })).toBe("");
    expect(noticeDoor({ door: "https://example.test/chat?new=1&ask=hi" })).toBe("");
  });
});

describe("when the mail or the calendar can't be read", () => {
  it("each health row opens the page that fixes it: Channels for the mail, Rules for the calendar link", async () => {
    const { loopWords } = await import("@/lib/loopWords");
    expect(loopWords("notice_mail").problem).toBe("Your mail can't be read for suggestions");
    expect(loopWords("notice_mail").href).toBe("/channels");
    expect(loopWords("notice_calendar").problem).toBe("Your calendar can't be read for suggestions");
    expect(loopWords("notice_calendar").href).toBe("/reflex");
  });
});
