/**
 * 17-b (build-out plan R3.22, idea 17): THE MORNING LINE REACHES YOU WHERE
 * YOU ARE.
 *
 *  - the reply's `review_line` is decoded by a whitelist (a night key, a
 *    count above 0, the Improvements link) in the stream hook and on the
 *    chat page, for BOTH lanes, and saved on the message;
 *  - the line reads "3 suggestions from last night. Open Improvements", in
 *    the preference line's quiet family, and links to Improvements;
 *  - "reading either clears both": a line on screen marks its night's bell
 *    row read (the real bell's badge drops it), and opening the bell with
 *    the row in it tells the daemon (`POST /improvements/night/seen`), once;
 *  - the phone switch sits on the Notifications card, "On your phone", off
 *    until turned on (not set reads off).
 *
 * Driven through the REAL NotificationBell, ReviewLine, BellNotices and the
 * stream hook's decode; only lib/api, the event socket and the desktop
 * notification hook are stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readSrc } from "./helpers/dashGuard";

const { getMock, postMock, putMock, eventsRef } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
  putMock: vi.fn(),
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
    put: putMock,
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

import { NotificationBell } from "@/components/NotificationBell";
import { ReviewLine } from "@/components/chat/ReviewLine";
import {
  BellNotices,
  BELL_SWITCHES,
  PHONE_CARD_TITLE,
  PHONE_TARGETS_PATH,
  decodePhoneTargets,
} from "@/components/settings/BellNotices";
import {
  NIGHTS_SEEN_KEY,
  decodeReviewLine,
  nightSeen,
  noteNightSeen,
  resetNightsSeen,
  reviewLineWords,
} from "@/lib/reviewLine";
import { sseEventFrom } from "@/lib/useChatStream";
import { __resetApiCache } from "@/lib/apiCache";
import type { IJEvent } from "@/lib/types";

const NIGHT = "2026-11-30";
const LINE = { night: NIGHT, made: 3, href: "/improvements" };
const RANG: IJEvent = {
  id: "e-night",
  type: "improvement.night_review",
  ts: "2026-12-01T07:05:00+00:00",
  session_id: null,
  payload: { night: NIGHT, made: 3, by_kind: { coach: 3 }, title: "3 suggestions from yesterday's review",
             body: "Accept or decline each one on Improvements." },
} as IJEvent;

beforeEach(() => {
  __resetApiCache();
  getMock.mockReset();
  postMock.mockReset();
  putMock.mockReset();
  getMock.mockImplementation(async (path: unknown) => {
    const p = String(path);
    if (p.startsWith("/audit")) return { entries: [], next_cursor: null, total: 0 };
    if (p === "/chat/approvals/pending") return { approvals: [] };
    return {};
  });
  postMock.mockImplementation(async () => ({ ok: true }));
  eventsRef.current = [];
  window.localStorage.clear();
  resetNightsSeen();
  document.title = "Iron Jarvis";
});

afterEach(() => cleanup());

describe("the reply's review_line (both lanes)", () => {
  it("is decoded by a whitelist", () => {
    expect(decodeReviewLine(LINE)).toEqual(LINE);
    for (const junk of [
      null,
      "3 suggestions",
      { ...LINE, made: 0 },
      { ...LINE, made: 2.5 },
      { ...LINE, made: "3" },
      { ...LINE, href: "https://example.com/improvements" },
      { ...LINE, href: "/settings" },
      { ...LINE, night: "last night" },
    ]) {
      expect(decodeReviewLine(junk), JSON.stringify(junk)).toBeNull();
    }
    expect(reviewLineWords(1)).toBe("1 suggestion from last night");
  });

  it("the stream hook keeps it only in its own shape", () => {
    const done = sseEventFrom("done", { reply: "Hi", review_line: LINE }) as { review_line?: unknown };
    expect(done.review_line).toEqual(LINE);
    const junk = sseEventFrom("done", { reply: "Hi", review_line: { ...LINE, href: "javascript:x" } }) as object;
    expect("review_line" in junk).toBe(false);
    expect("review_line" in (sseEventFrom("done", { reply: "Hi", review_line: null }) as object)).toBe(false);
  });

  it("the chat page decodes it from BOTH lanes, saves it on the message and draws it", () => {
    const page = readSrc("app/chat/page.tsx");
    expect(page).toContain("decodeReviewLine(res.review_line)");
    expect(page).toContain("(streamRes as unknown as { reviewLine?: unknown }).reviewLine");
    expect(page).toContain("...(reviewLineStream ? { reviewLine: reviewLineStream } : {})");
    expect(page).toContain("...(reviewLinePost ? { reviewLine: reviewLinePost } : {})");
    expect(page).toContain("const reviewLine = decodeReviewLine(m.reviewLine);");
    expect(page).toContain("<ReviewLine line={reviewLine} />");
    // Chat beside (an ordinary chat on any page) draws it too.
    const beside = readSrc("components/ChatBesidePanel.tsx");
    expect(beside).toContain("...(res.reviewLine ? { reviewLine: res.reviewLine } : {})");
    expect(beside).toContain("<ReviewLine line={decodeReviewLine(m.reviewLine)} />");
  });
});

describe("the line under the reply", () => {
  it("says the count and opens Improvements, quietly", () => {
    render(<ReviewLine line={LINE} />);
    const line = screen.getByTestId("review-line");
    expect(line.textContent).toBe("3 suggestions from last night.Open Improvements");
    expect(screen.getByTestId("review-line-words").textContent).toBe("3 suggestions from last night.");
    const link = screen.getByRole("link", { name: "Open Improvements" });
    expect(link.getAttribute("href")).toBe("/improvements");
    expect(line.className).toContain("text-[11px]");
    // No focus taken.
    expect(document.activeElement).toBe(document.body);
  });

  it("draws nothing without a line", () => {
    const { container } = render(<ReviewLine line={null} />);
    expect(container.innerHTML).toBe("");
    expect(window.localStorage.getItem(NIGHTS_SEEN_KEY)).toBeNull();
  });

  it("on screen, it is the night's bell row read (in every window of the app)", () => {
    expect(nightSeen(NIGHT)).toBe(false);
    render(<ReviewLine line={LINE} />);
    expect(nightSeen(NIGHT)).toBe(true);
    expect(JSON.parse(window.localStorage.getItem(NIGHTS_SEEN_KEY) ?? "[]")).toEqual([NIGHT]);
  });
});

async function badge(name: string) {
  return screen.findByRole("button", { name });
}

describe("reading either clears both (the real bell)", () => {
  it("the night's bell row counts until the chat line shows, then it is read", async () => {
    eventsRef.current = [RANG];
    render(<NotificationBell />);
    await badge("1 notifications");
    await waitFor(() => expect(document.title).toBe("(1) Iron Jarvis"));
    // The line shows under a reply in this window.
    act(() => noteNightSeen(NIGHT));
    await badge("Notifications");
    await waitFor(() => expect(document.title).toBe("Iron Jarvis"));
    // Nothing was posted: the daemon already counted the line as told.
    expect(postMock).not.toHaveBeenCalledWith("/improvements/night/seen", expect.anything());
  });

  it("another night's line leaves this row counted", async () => {
    eventsRef.current = [RANG];
    render(<NotificationBell />);
    await badge("1 notifications");
    act(() => noteNightSeen("2026-11-29"));
    await badge("1 notifications");
  });

  it("opening the bell with the row tells the daemon, once", async () => {
    eventsRef.current = [RANG];
    render(<NotificationBell />);
    fireEvent.click(await badge("1 notifications"));
    await waitFor(() => expect(postMock).toHaveBeenCalledWith("/improvements/night/seen", { night: NIGHT }));
    // Closed and opened again: not told twice.
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(postMock.mock.calls.filter((c) => c[0] === "/improvements/night/seen")).toHaveLength(1);
  });

  it("a bell with no night-review row tells the daemon nothing", async () => {
    render(<NotificationBell />);
    fireEvent.click(await badge("Notifications"));
    await act(async () => {
      await Promise.resolve();
    });
    expect(postMock.mock.calls.filter((c) => c[0] === "/improvements/night/seen")).toEqual([]);
  });
});

describe("the phone message's switch (D-17.3)", () => {
  it("is off until turned on, on its own card, and saves through the writer", async () => {
    getMock.mockImplementation(async (p: unknown) => {
      if (String(p) === "/settings/values") return { values: { night_review_notice: true } };
      return {};
    });
    putMock.mockImplementation(async () => ({ updated: ["night_review_phone"] }));
    render(<BellNotices />);
    expect(await screen.findByText(PHONE_CARD_TITLE)).toBeTruthy();
    const phone = BELL_SWITCHES.find((s) => s.key === "night_review_phone")!;
    expect(phone.defaultOn).toBe(false);
    const sw = await screen.findByRole("switch", { name: phone.label });
    expect(sw.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(sw);
    await waitFor(() => expect(sw.getAttribute("aria-checked")).toBe("true"));
    expect(putMock).toHaveBeenCalledWith("/settings/values", { values: { night_review_phone: true } });
  });

  it("names where the message goes, and a destination limited to chosen alerts as left out", async () => {
    getMock.mockImplementation(async (p: unknown) => {
      if (String(p) === "/settings/values") return { values: {} };
      if (String(p) === PHONE_TARGETS_PATH)
        return {
          to: [
            { name: "Iron-Jarvis", service: "slack" },
            { name: "telegram", service: "telegram" },
          ],
          left_out: [{ name: "alerts", service: "discord" }],
        };
      return {};
    });
    render(<BellNotices />);
    const line = await screen.findByTestId("phone-targets");
    expect(line.textContent).toBe(
      "Goes to: Iron-Jarvis (Slack), telegram. Left out: alerts (Discord) (it gets only the alerts you chose).",
    );
    // Under the phone switch, on its own card.
    expect(screen.getByTestId("phone-notices").contains(line)).toBe(true);
  });

  it("says when nothing can take it, and draws no line when the list cannot be read", async () => {
    getMock.mockImplementation(async (p: unknown) => {
      if (String(p) === "/settings/values") return { values: {} };
      if (String(p) === PHONE_TARGETS_PATH) return { to: [], left_out: [] };
      return {};
    });
    render(<BellNotices />);
    expect((await screen.findByTestId("phone-targets")).textContent).toBe(
      "No destination to send it to yet. Add one above.",
    );
    cleanup();
    getMock.mockClear();
    getMock.mockImplementation(async (p: unknown) => {
      if (String(p) === "/settings/values") return { values: {} };
      throw new Error("offline");
    });
    render(<BellNotices />);
    await screen.findByRole("switch", { name: "Send the night review's count to my phone" });
    await waitFor(() => expect(getMock).toHaveBeenCalledWith(PHONE_TARGETS_PATH));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("phone-targets")).toBeNull();
    expect(decodePhoneTargets({ to: [{ name: "x" }], left_out: [] })).toBeNull();
    expect(decodePhoneTargets({ to: [], left_out: "none" })).toBeNull();
  });

  it("a failed save says so under its own card only", async () => {
    getMock.mockImplementation(async () => ({ values: {} }));
    putMock.mockImplementation(async () => {
      throw new Error("boom");
    });
    render(<BellNotices />);
    const sw = await screen.findByRole("switch", { name: "Send the night review's count to my phone" });
    fireEvent.click(sw);
    const err = await screen.findByText("Couldn't change the setting. Try again.");
    expect(screen.getByTestId("phone-notices").parentElement?.contains(err) ?? false).toBe(true);
    expect(screen.getAllByText("Couldn't change the setting. Try again.")).toHaveLength(1);
    expect(sw.getAttribute("aria-checked")).toBe("false");
  });
});
