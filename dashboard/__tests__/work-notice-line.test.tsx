/**
 * 03-b (build-out plan R3.35, idea 03): A SUGGESTION RIDES UNDER ONE REPLY IN
 * THE CHAT FOR ITS FOLDER.
 *
 *  - the reply's `work_notice` is decoded by a whitelist (a suggestion id,
 *    its sentence, at most four facts with an in-app link or none, a kind and
 *    what a Yes does) in the stream hook and on the chat page, for BOTH
 *    lanes, saved on the message with its answer;
 *  - the line shows the sentence, the facts and three quiet answers, Yes, No
 *    and Stop suggesting this kind, each pressing the suggestion's OWN route
 *    (a Yes that opens a chat goes there; a Yes that starts work names this
 *    chat, so its result comes back here; a refusal says the route's words);
 *  - "a suggestion shown in chat marks its bell row read": on screen, the
 *    real bell shows that suggestion's quiet row as read, another's not;
 *  - it wraps at 390 px (no fixed widths, every run of words may break).
 *
 * Driven through the REAL WorkNotice, NotificationBell and the stream hook's
 * decode; only lib/api, the event socket and the desktop notification hook
 * are stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const { getMock, postMock, eventsRef } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  eventsRef: { current: [] as unknown[] },
}));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: getMock,
    post: postMock,
    put: vi.fn(async () => ({})),
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: eventsRef.current, connected: true }),
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: true,
    permission: "granted" as const,
    requestPermission: async () => "granted" as const,
    notify: vi.fn(),
  }),
}));

import { ApiError } from "@/lib/api";
import { NotificationBell, NOTICED_ROW_TITLE } from "@/components/NotificationBell";
import { WorkNotice } from "@/components/chat/WorkNotice";
import { doorNav } from "@/lib/improvements";
import {
  NOTICES_SEEN_KEY,
  WORK_NOTICE_AFTER_NO,
  WORK_NOTICE_AFTER_RUN,
  WORK_NOTICE_GONE,
  WORK_NOTICE_STOP,
  applySettledNotices,
  decodeWorkNotice,
  noteNoticeSeen,
  noticeSeen,
  resetNoticesSeen,
  type ChatWorkNotice,
} from "@/lib/workNotice";
import { sseEventFrom } from "@/lib/useChatStream";
import { __resetApiCache } from "@/lib/apiCache";
import type { IJEvent } from "@/lib/types";

const ID = "prop_0a1b2c3d4e5f";
const LINE: ChatWorkNotice = {
  id: ID,
  title: "“Tidy the intake folder” failed on Nov 29, 2026 and was not picked up again. Look at it?",
  facts: [
    { text: "Run in Intake: Tidy the intake folder", link: "/sessions/session_0123456789ab" },
    { text: "Ended: failed, Nov 29, 2026", link: "" },
  ],
  kind: "stalled_work",
  how: "chat",
};
const RUN: ChatWorkNotice = { ...LINE, id: "prop_00112233aabb", kind: "new_files", how: "run",
  title: "Your watcher Inbox saw 2 new or changed files in Inbox" };
const NOTICED: IJEvent = {
  id: "e-noticed",
  type: "autonomy.proposed",
  ts: "2026-12-02T09:05:00+00:00",
  session_id: null,
  payload: { proposal_id: ID, source: "notice", kind: "stalled_work", title: LINE.title, risk: "low" },
} as IJEvent;

beforeEach(() => {
  __resetApiCache();
  getMock.mockReset();
  postMock.mockReset();
  getMock.mockImplementation(async (path: unknown) => {
    const p = String(path);
    if (p.startsWith("/audit")) return { entries: [], next_cursor: null, total: 0 };
    if (p === "/chat/approvals/pending") return { approvals: [] };
    return {};
  });
  postMock.mockImplementation(async () => ({ status: "rejected" }));
  eventsRef.current = [];
  window.localStorage.clear();
  resetNoticesSeen();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("the reply's work_notice (both lanes)", () => {
  it("is decoded by a whitelist", () => {
    expect(decodeWorkNotice(LINE)).toEqual(LINE);
    expect(decodeWorkNotice({ ...LINE, state: "no", note: "OK." })).toEqual({ ...LINE, state: "no", note: "OK." });
    for (const junk of [
      null,
      "a suggestion",
      { ...LINE, id: "../etc" },
      { ...LINE, id: "client_000000000001" },
      { ...LINE, title: "" },
      { ...LINE, kind: "anything" },
      { ...LINE, how: "shell" },
    ]) {
      expect(decodeWorkNotice(junk), JSON.stringify(junk)).toBeNull();
    }
    // A link that leaves the app is dropped (the fact stays, without it).
    const out = decodeWorkNotice({ ...LINE, facts: [{ text: "x", link: "https://example.com" }, { text: "y", link: "//e" },
      { text: "" }, "z", { text: "a" }, { text: "b" }, { text: "c" }, { text: "d" }] });
    expect(out?.facts).toEqual([{ text: "x", link: "" }, { text: "y", link: "" }, { text: "a", link: "" },
      { text: "b", link: "" }]);
    // A state that is not one of the answers is not kept.
    expect(decodeWorkNotice({ ...LINE, state: "maybe" })?.state).toBeUndefined();
  });

  it("the stream hook keeps it only in its own shape", () => {
    const done = sseEventFrom("done", { reply: "Hi", work_notice: LINE }) as { work_notice?: unknown };
    expect(done.work_notice).toEqual(LINE);
    const junk = sseEventFrom("done", { reply: "Hi", work_notice: { ...LINE, how: "shell" } }) as object;
    expect("work_notice" in junk).toBe(false);
    expect("work_notice" in (sseEventFrom("done", { reply: "Hi", work_notice: null }) as object)).toBe(false);
  });

  it("the chat page decodes it from BOTH lanes, saves it on the message with its answer, and draws it", () => {
    const page = readSrc("app/chat/page.tsx");
    expect(page).toContain("decodeWorkNotice(res.work_notice)");
    expect(page).toContain("(streamRes as unknown as { workNotice?: unknown }).workNotice");
    expect(page).toContain("...(workNoticeStream ? { workNotice: workNoticeStream } : {})");
    expect(page).toContain("...(workNoticePost ? { workNotice: workNoticePost } : {})");
    expect(page).toContain("const workNotice = decodeWorkNotice(m.workNotice);");
    expect(page).toContain("onSettle={(next) => h.settleWorkNotice(i, next)}");
    expect(page).toContain("chatThreadId={() => h.chatScope().threadId}");
    expect(page).toContain("msgs = applySettledNotices(msgs, settledWorkNoticesRef.current);");
    const hook = readSrc("lib/useChatStream.ts");
    expect(hook).toContain("...(ev.work_notice ? { workNotice: ev.work_notice } : {})");
  });

  it("an answer given in this window is kept by every later save", () => {
    const msgs = [{ role: "assistant", workNotice: LINE }, { role: "user" }];
    expect(applySettledNotices(msgs, new Map())).toBe(msgs);
    const done = { ...LINE, state: "no" as const, note: WORK_NOTICE_AFTER_NO };
    const out = applySettledNotices(msgs, new Map([[ID, done]]));
    expect(out[0].workNotice).toEqual(done);
    expect(applySettledNotices(out, new Map([[ID, done]]))).toBe(out);
  });
});

describe("the line under the reply", () => {
  it("shows the sentence, its facts and three quiet answers, and takes no focus", () => {
    render(<WorkNotice notice={LINE} />);
    const line = screen.getByTestId("work-notice");
    expect(line.getAttribute("data-state")).toBe("open");
    expect(line.className).toContain("text-[11px]");
    expect(screen.getByTestId("work-notice-title").textContent).toBe(LINE.title);
    expect(screen.getByTestId("work-notice-yes").textContent).toBe("Yes");
    expect(screen.getByTestId("work-notice-no").textContent).toBe("No");
    expect(screen.getByTestId("work-notice-stop").textContent).toBe(WORK_NOTICE_STOP);
    const facts = screen.getByTestId("work-notice-facts");
    expect(facts.textContent).toContain("Ended: failed, Nov 29, 2026");
    expect(screen.getByRole("link", { name: LINE.facts[0].text }).getAttribute("href")).toBe(LINE.facts[0].link);
    expect(document.activeElement).toBe(document.body);
  });

  it("Yes on one that opens a chat goes to the new chat in that folder", async () => {
    const go = vi.spyOn(doorNav, "go").mockImplementation(() => {});
    const door = "/chat?new=1&folder=C%3A%2FWork%2FIntake";
    postMock.mockResolvedValueOnce({ status: "opened", door, session_id: null,
      note: "A new chat opens in that folder. Nothing starts until you send." });
    const settle = vi.fn();
    render(<WorkNotice notice={LINE} chatThreadId={() => "chat_1"} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => expect(go).toHaveBeenCalledWith(door));
    // A chat Yes names no chat: nothing runs to report back.
    expect(postMock).toHaveBeenCalledWith(`/proposals/${ID}/approve`, {});
    expect(settle).toHaveBeenCalledWith({ ...LINE, state: "yes",
      note: "A new chat opens in that folder. Nothing starts until you send." });
  });

  it("Yes on one that starts work names this chat, so the result comes back here", async () => {
    postMock.mockResolvedValueOnce({ status: "executed", session_id: "session_000000000001" });
    const settle = vi.fn();
    render(<WorkNotice notice={RUN} chatThreadId={() => "chat_1"} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => expect(settle).toHaveBeenCalled());
    expect(postMock).toHaveBeenCalledWith(`/proposals/${RUN.id}/approve`, { chat_thread_id: "chat_1" });
    expect(settle).toHaveBeenCalledWith({ ...RUN, state: "yes", note: WORK_NOTICE_AFTER_RUN });
    expect(screen.getByTestId("work-notice").getAttribute("data-state")).toBe("yes");
    expect(screen.getByTestId("work-notice-answered").textContent).toBe(WORK_NOTICE_AFTER_RUN);
  });

  it("No and Stop press the suggestion's own reject route", async () => {
    const settle = vi.fn();
    const { unmount } = render(<WorkNotice notice={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-no"));
    await waitFor(() => expect(settle).toHaveBeenCalledWith({ ...LINE, state: "no", note: WORK_NOTICE_AFTER_NO }));
    expect(postMock).toHaveBeenLastCalledWith(`/proposals/${ID}/reject`, {});
    unmount();
    const stopNote = "Iron Jarvis won't suggest work that did not finish again. Turn them back on in Settings › Automation.";
    postMock.mockResolvedValueOnce({ status: "rejected", stopped_kind: "stalled_work", note: stopNote });
    render(<WorkNotice notice={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-stop"));
    await waitFor(() => expect(settle).toHaveBeenLastCalledWith({ ...LINE, state: "stop", note: stopNote }));
    expect(postMock).toHaveBeenLastCalledWith(`/proposals/${ID}/reject`, { stop_kind: true });
  });

  it.each([
    [409, "proposal is already withdrawn"],
    [404, "proposal not found"],
  ])("answered elsewhere, or no longer true (%i): the line's own sentence, stored, never the route's", async (status, raw) => {
    postMock.mockRejectedValueOnce(new ApiError(raw, status));
    const settle = vi.fn();
    render(<WorkNotice notice={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => expect(screen.getByTestId("work-notice").getAttribute("data-state")).toBe("gone"));
    const shown = screen.getByTestId("work-notice-answered").textContent ?? "";
    expect(shown).toBe(WORK_NOTICE_GONE);
    expect(shown.toLowerCase()).not.toContain("proposal");
    expect(settle).toHaveBeenCalledWith({ ...LINE, state: "gone", note: WORK_NOTICE_GONE });
  });

  it("Emergency stop refuses a Yes in the route's words (the app's word), and the line stays open", async () => {
    // The approve route's 403 detail (motivation/engine.EMERGENCY_STOP_YES,
    // pinned there by tests/test_work_notice_line.py).
    const stopped = "Emergency stop is on, so nothing starts. Turn it off on the Autonomy page first.";
    postMock.mockRejectedValueOnce(new ApiError(stopped, 403));
    const settle = vi.fn();
    render(<WorkNotice notice={RUN} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => expect(screen.getByTestId("work-notice-error").textContent).toBe(stopped));
    expect(screen.getByTestId("work-notice-error").textContent?.toLowerCase()).not.toContain("kill switch");
    expect(settle).not.toHaveBeenCalled();
    expect(screen.getByTestId("work-notice").getAttribute("data-state")).toBe("open");
  });

  it("a reopened chat shows the answer, never the question", () => {
    render(<WorkNotice notice={{ ...LINE, state: "no", note: WORK_NOTICE_AFTER_NO }} />);
    expect(screen.queryByTestId("work-notice-yes")).toBeNull();
    expect(screen.getByTestId("work-notice-answered").textContent).toBe(WORK_NOTICE_AFTER_NO);
  });

  it("wraps at 390 px: no fixed width, and every run of words may break", () => {
    const src = readSrc("components/chat/WorkNotice.tsx");
    expect(src).not.toMatch(/\bw-\[\d+px\]|\bmin-w-\[\d+px\]|whitespace-nowrap/);
    expect(src).toContain("flex-wrap");
    expect(src).toContain("min-w-0 break-words");
  });
});

describe("03-d: the third No in a row asks once, under the line", () => {
  const STOP_NOTE = "Iron Jarvis won't suggest work that did not finish again. Turn them back on in Settings › Automation.";
  const ASK = {
    kind: "stalled_work",
    question: "Stop suggesting this kind?",
    why: "That is your third No in a row to work that did not finish.",
    stop: { label: "Stop suggesting this kind", method: "POST", path: "/notices/kinds/stalled_work/stop", body: {},
            note: STOP_NOTE, confirm: false, blocked: "" },
    keep: { label: "Keep suggesting" },
  };

  it("the No that carries it asks once; Stop presses that kind's own stop route", async () => {
    postMock.mockResolvedValueOnce({ status: "rejected", ask_stop: ASK });
    postMock.mockResolvedValueOnce({ ok: true, stopped_kind: "stalled_work", note: STOP_NOTE });
    const settle = vi.fn();
    render(<WorkNotice notice={LINE} onSettle={settle} />);
    fireEvent.click(screen.getByTestId("work-notice-no"));
    const ask = await screen.findByTestId("work-notice-ask");
    expect(ask.textContent).toContain("That is your third No in a row to work that did not finish. Stop suggesting this kind?");
    expect(screen.getByTestId("work-notice-ask-keep").textContent).toBe("Keep suggesting");
    fireEvent.click(screen.getByTestId("work-notice-ask-stop"));
    await waitFor(() => expect(settle).toHaveBeenLastCalledWith({ ...LINE, state: "stop", note: STOP_NOTE }));
    expect(postMock).toHaveBeenLastCalledWith("/notices/kinds/stalled_work/stop", {});
    expect(screen.queryByTestId("work-notice-ask")).toBeNull();
  });

  it("Keep suggesting presses nothing; a plain No and a reopened chat ask nothing", async () => {
    postMock.mockResolvedValueOnce({ status: "rejected", ask_stop: ASK });
    const { unmount } = render(<WorkNotice notice={LINE} />);
    fireEvent.click(screen.getByTestId("work-notice-no"));
    fireEvent.click(await screen.findByTestId("work-notice-ask-keep"));
    await waitFor(() => expect(screen.queryByTestId("work-notice-ask")).toBeNull());
    expect(postMock).toHaveBeenCalledTimes(1);
    unmount();
    render(<WorkNotice notice={LINE} />);
    fireEvent.click(screen.getByTestId("work-notice-no"));
    await waitFor(() => expect(screen.getByTestId("work-notice").getAttribute("data-state")).toBe("no"));
    expect(screen.queryByTestId("work-notice-ask")).toBeNull();
    cleanup();
    render(<WorkNotice notice={{ ...LINE, state: "no", note: WORK_NOTICE_AFTER_NO }} />);
    expect(screen.queryByTestId("work-notice-ask")).toBeNull();
  });
});

describe("a suggestion shown in chat marks its bell row read (the real bell)", () => {
  async function openBell() {
    fireEvent.click(await screen.findByRole("button", { name: "Notifications" }));
    const title = await screen.findByText(NOTICED_ROW_TITLE);
    return title.closest("li") as HTMLElement;
  }

  it("on screen, the line notes its suggestion in every window of the app", () => {
    expect(noticeSeen(ID)).toBe(false);
    render(<WorkNotice notice={LINE} />);
    expect(noticeSeen(ID)).toBe(true);
    expect(JSON.parse(window.localStorage.getItem(NOTICES_SEEN_KEY) ?? "[]")).toEqual([ID]);
  });

  it("the quiet row reads as read once its line showed, and another's line leaves it alone", async () => {
    eventsRef.current = [NOTICED];
    render(<NotificationBell />);
    const row = await openBell();
    expect(row.getAttribute("data-read")).toBeNull();
    act(() => noteNoticeSeen("prop_ffffffffffff"));
    expect(row.getAttribute("data-read")).toBeNull();
    act(() => noteNoticeSeen(ID));
    await waitFor(() => expect(row.getAttribute("data-read")).toBe("true"));
    // Quiet as before: it never counted on the badge.
    expect(screen.getByRole("button", { name: "Notifications" })).toBeTruthy();
  });
});
