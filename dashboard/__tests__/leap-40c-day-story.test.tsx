/**
 * Next leaps 40-c (master plan R5.33, idea 40 "Rewind the day"): the day as
 * it happened.
 *
 *  - Your day has two ways to show the day: **By place** (40-a's, the first
 *    view) and **As it happened** (`?order=time`, the door chat's "what did
 *    you do today?" opens), which reads `/changes/day?date=…&story=1`.
 *  - As it happened: one list, oldest first, split by hour: what you asked,
 *    what ran and how it ended, the reports, what cannot be undone in its
 *    place, each linked to its chat or run (a page of this app only).
 *  - A change keeps its own row (tick, Before and after, Undo), so "Undo
 *    these" works the same in either view.
 *  - Calm: in order, a run's start or end refreshes today after the pause;
 *    by place it does not (only a change or an Undo does).
 *  - The words are the canon's (VOCABULARY.md); every row stacks at 390 px.
 *
 * The REAL page and DayRewind; only the transport is mocked.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const hooks = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    gets: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    day: {} as Record<string, unknown>,
    undo: {} as Record<string, unknown>,
    events: [] as { id: string; type: string; payload: Record<string, unknown>; session_id: null; ts: string }[],
    /** The types the page last asked useEvents for (null: every frame). */
    types: null as string[] | null,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: hooks.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => null,
  sseUrl: (p: string) => p,
  wsUrl: (p: string) => p,
  onUnauthorizedChange: () => () => {},
  onRequestErrorChange: () => () => {},
  get: vi.fn((path: string) => {
    hooks.gets.push(path);
    if (path.startsWith("/changes/day")) {
      // A read without story=1 gets 40-a's shape, never a story.
      if (!path.includes("story=1")) {
        const { story: _s, story_more: _m, ...rest } = hooks.day;
        return Promise.resolve(rest);
      }
      return Promise.resolve(hooks.day);
    }
    return Promise.resolve({});
  }),
  post: vi.fn((path: string, body?: unknown) => {
    hooks.posts.push({ path, body });
    if (path === "/changes/undo") return Promise.resolve(hooks.undo);
    return Promise.resolve({ ok: true });
  }),
  put: vi.fn(() => Promise.resolve({})),
  patch: vi.fn(() => Promise.resolve({})),
  del: vi.fn(() => Promise.resolve({})),
}));
vi.mock("@/lib/useEvents", () => ({
  useEvents: (_max: number, opts?: { types?: readonly string[] }) => {
    hooks.types = opts?.types ? [...opts.types] : null;
    return { events: hooks.events, connected: true };
  },
}));
vi.mock("@/components/TimeTravelFeed", () => ({ TimeTravelFeed: () => <div data-testid="timeline-feed" /> }));
vi.mock("@/components/SafetyChecks", () => ({ SafetyChecksCard: () => <div /> }));
vi.mock("@/components/AgentHistory", () => ({ AgentHistoryCard: () => <div /> }));
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, replace: () => {}, prefetch: () => {}, back: () => {} }),
  usePathname: () => "/activity",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

import ActivityPage from "@/app/activity/page";
import { DayRewind, NOTHING_HAPPENED_LINE, STORY_MORE_LINE, STORY_UNREAD_LINE } from "@/components/activity/DayRewind";
import {
  DAY_EVENT_TYPES,
  DAY_REFRESH_MS,
  decodeStoryEntry,
  orderFromSearch,
  STORY_EVENT_TYPES,
  todayLocal,
} from "@/lib/dayChanges";

const DASH = join(__dirname, "..");
const TODAY = todayLocal();

function seedDay(date = TODAY) {
  hooks.day = {
    date,
    words: "Sunday 14 December",
    today: date === TODAY,
    count: 2,
    more: false,
    cleared: null,
    cannot: [
      {
        id: "tool_sent", ids: ["tool_sent"], at: "x", clock: "3:04 pm", first_clock: "3:04 pm",
        what: "sent a notification", why: "it left this PC (a message sent)", count: 1,
        source: { kind: "run", name: "Tidy the reports", id: "session_1", href: "/sessions/session_1" },
      },
    ],
    groups: [
      {
        source: { kind: "run", name: "Tidy the reports", id: "session_1", href: "/sessions/session_1", started: null },
        rows: [
          { id: "tool_b", at: "x", hour: 15, clock: "3:03 pm", kind: "file", target: "summary.txt",
            what: "made 1 file: summary.txt", state: "can", why: "", has_before_after: true },
          { id: "tool_a", at: "x", hour: 2, clock: "2:01 am", kind: "file", target: "backup.log",
            what: "made 1 file: backup.log", state: "can", why: "", has_before_after: true },
        ],
      },
    ],
    story: [
      { kind: "run", ref: "session_n", at: "a", clock: "2:00 am", hour: 2,
        words: "The schedule “Nightly backup” ran", href: "/sessions/session_n", ending: "Done" },
      { kind: "change", ref: "tool_a", at: "b", clock: "2:01 am", hour: 2, words: "made 1 file: backup.log",
        href: "/sessions/session_n", place: "Nightly backup", state: "can" },
      { kind: "report", ref: "chat_sp", at: "c", clock: "2:04 am", hour: 2,
        words: "A report came into “Supplier prices”", href: "/chat?thread=chat_sp" },
      { kind: "asked", ref: "chat_sp", at: "d", clock: "9:00 am", last_clock: "9:02 am", count: 2, hour: 9,
        words: "You asked in “Supplier prices”", href: "/chat?thread=chat_sp" },
      { kind: "run", ref: "session_1", at: "e", clock: "3:00 pm", hour: 15,
        words: "The run “Tidy the reports” started", href: "/sessions/session_1", ending: "Needs you" },
      { kind: "change", ref: "tool_b", at: "f", clock: "3:03 pm", hour: 15, words: "made 1 file: summary.txt",
        href: "/sessions/session_1", place: "Tidy the reports", state: "can" },
      { kind: "cannot", ref: "tool_sent", at: "g", clock: "3:04 pm", hour: 15, words: "sent a notification",
        why: "it left this PC (a message sent)", href: "/sessions/session_1", count: 1 },
      { kind: "run", ref: "session_x", at: "h", clock: "4:00 pm", hour: 16,
        words: "The run “Long tidy” started", href: "//elsewhere.example/x", ending: "Still going" },
    ],
    story_more: false,
  };
}

beforeEach(() => {
  hooks.gets.length = 0;
  hooks.posts.length = 0;
  hooks.events = [];
  hooks.undo = {};
  seedDay();
  window.history.replaceState(null, "", "/activity");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("As it happened is a way to show Your day", () => {
  it("the door's address opens it, and it reads the day's story", async () => {
    window.history.replaceState(null, "", "/activity?view=day&order=time");
    render(<ActivityPage />);
    await screen.findByTestId("day-story");
    expect(hooks.gets).toContain(`/changes/day?date=${TODAY}&story=1`);
    expect(screen.getByTestId("day-order-time").getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByTestId("day-order-place").getAttribute("aria-pressed")).toBe("false");
    expect(orderFromSearch("?view=day&order=time")).toBe("time");
    expect(orderFromSearch("?view=day&order=nope")).toBe("place");
  });

  it("By place stays the first view; choosing each writes the address", async () => {
    window.history.replaceState(null, "", "/activity?view=day");
    render(<ActivityPage />);
    await screen.findByTestId("day-group");
    expect(screen.queryByTestId("day-story")).toBeNull();
    expect(hooks.gets).toContain(`/changes/day?date=${TODAY}`);
    expect(hooks.gets.some((g) => g.includes("story=1"))).toBe(false);
    fireEvent.click(screen.getByTestId("day-order-time"));
    await screen.findByTestId("day-story");
    expect(window.location.search).toBe("?view=day&order=time");
    fireEvent.click(screen.getByTestId("day-order-place"));
    await screen.findByTestId("day-group");
    expect(window.location.search).toBe("?view=day");
    // Leaving for the Timeline drops the day's address, order included.
    fireEvent.click(screen.getByTestId("day-order-time"));
    await screen.findByTestId("day-story");
    fireEvent.click(screen.getByTestId("activity-view-timeline"));
    await screen.findByTestId("timeline-feed");
    expect(window.location.search).toBe("");
  });
});

describe("the day in order", () => {
  it("lists every entry oldest first, by hour, each linked to its chat or run, the changes in place", async () => {
    render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    const list = await screen.findByTestId("day-story");
    const rows = Array.from(list.querySelectorAll('[data-testid="day-story-entry"], [data-testid="day-change"]'));
    expect(rows.map((r) => r.getAttribute("data-kind") ?? `change:${r.textContent?.includes("backup.log") ? "a" : "b"}`)).toEqual([
      "run", "change:a", "report", "asked", "run", "change:b", "cannot", "run",
    ]);
    expect(list.textContent).toContain("2 am");
    expect(list.textContent).toContain("3 pm");
    const link = (words: string) => within(list).getByText(words).closest("a")?.getAttribute("href");
    expect(link("The schedule “Nightly backup” ran")).toBe("/sessions/session_n");
    expect(link("You asked in “Supplier prices”")).toBe("/chat?thread=chat_sp");
    expect(link("A report came into “Supplier prices”")).toBe("/chat?thread=chat_sp");
    // An address that is not a page of this app is never a link.
    expect(within(list).getByText("The run “Long tidy” started").closest("a")).toBeNull();
    // What you asked spans its replies; each run says how it ended.
    expect(list.textContent).toContain("9:00 am to 9:02 am");
    expect(within(list).getAllByTestId("day-story-ending").map((e) => e.textContent)).toEqual([
      "Done", "Needs you", "Still going",
    ]);
    // What cannot be undone sits in its place, with why; no separate list.
    expect(list.textContent).toContain("Can't be undone: it left this PC (a message sent)");
    expect(screen.queryByTestId("day-cannot")).toBeNull();
    // A change keeps its own row: Before and after, Undo.
    const changes = within(list).getAllByTestId("day-change");
    expect(changes).toHaveLength(2);
    expect(within(changes[0]).getByTestId("day-change-open")).toBeTruthy();
    expect(within(changes[0]).getByTestId("day-change-undo")).toBeTruthy();
    // 40-c review: each change names its run (or chat) beside its time, linked.
    const places = changes.map((c) => within(c).getByTestId("day-change-place"));
    expect(places.map((p) => [p.textContent, p.getAttribute("href")])).toEqual([
      ["Nightly backup", "/sessions/session_n"],
      ["Tidy the reports", "/sessions/session_1"],
    ]);
  });

  it("a change's place that is not a page of this app is its name, never a link; By place names none per row", async () => {
    const story = hooks.day.story as Record<string, unknown>[];
    hooks.day = {
      ...hooks.day,
      story: story.map((e) => (e.ref === "tool_b" ? { ...e, href: "//elsewhere.example/x" } : e)),
    };
    const { unmount } = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    const list = await screen.findByTestId("day-story");
    const places = within(list).getAllByTestId("day-change-place");
    expect(places[1].textContent).toBe("Tidy the reports");
    expect(places[1].tagName).toBe("SPAN");
    unmount();
    render(<DayRewind date={TODAY} onDate={() => {}} order="place" onOrder={() => {}} />);
    await screen.findByTestId("day-group");
    expect(screen.queryAllByTestId("day-change-place")).toHaveLength(0);
  });

  it("what cannot be undone shows its own time (calls in a row as a span) and names its chat or run", async () => {
    // 40-c review: each call sits at its own time; calls in a row are one entry.
    const story = hooks.day.story as Record<string, unknown>[];
    hooks.day = {
      ...hooks.day,
      story: [
        ...story.map((e) => (e.ref === "tool_sent" ? { ...e, place: "Tidy the reports" } : e)),
        { kind: "cannot", ref: "tool_typed", at: "i", clock: "4:10 pm", last_clock: "4:12 pm", count: 3, hour: 16,
          words: "typed into a terminal 3 times", why: "it was typed into a terminal on this PC",
          href: "/chat?thread=chat_sp", place: "Supplier prices" },
      ],
    };
    render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    const list = await screen.findByTestId("day-story");
    const cannot = Array.from(list.querySelectorAll('[data-testid="day-story-entry"][data-kind="cannot"]'));
    expect(cannot).toHaveLength(2);
    expect(cannot[0].textContent).toContain("3:04 pm");
    expect(cannot[0].textContent).not.toContain(" to ");
    expect(within(cannot[0] as HTMLElement).getByTestId("day-story-place").textContent).toBe("Tidy the reports");
    expect(cannot[1].textContent).toContain("4:10 pm to 4:12 pm");
    expect(within(cannot[1] as HTMLElement).getByTestId("day-story-place").textContent).toBe("Supplier prices");
    expect(within(cannot[1] as HTMLElement).getByText("typed into a terminal 3 times").closest("a")?.getAttribute("href")).toBe(
      "/chat?thread=chat_sp",
    );
  });

  it("Undo these works in order: one confirmation lists every change by name", async () => {
    hooks.undo = { reverted: [{ id: "tool_a" }, { id: "tool_b" }], skipped: [], words: "2 changes put back." };
    render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    const list = await screen.findByTestId("day-story");
    for (const tick of within(list).getAllByTestId("day-change-tick")) fireEvent.click(tick);
    fireEvent.click(screen.getByTestId("day-undo-these"));
    const confirm = await screen.findByTestId("day-confirm-list");
    expect(confirm.textContent).toContain("backup.log");
    expect(confirm.textContent).toContain("summary.txt");
    fireEvent.click(screen.getByTestId("day-confirm-go"));
    await waitFor(() => expect(hooks.posts.some((p) => p.path === "/changes/undo")).toBe(true));
    const sent = hooks.posts.find((p) => p.path === "/changes/undo")?.body as { action_ids: string[] };
    expect([...sent.action_ids].sort()).toEqual(["tool_a", "tool_b"]);
    expect((await screen.findByTestId("day-result")).textContent).toBe("2 changes put back.");
  });

  it("an empty day says so; more than is shown says so; a cleared day says its own words", async () => {
    hooks.day = { ...hooks.day, groups: [], cannot: [], story: [], story_more: false };
    const { unmount } = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await screen.findByText(NOTHING_HAPPENED_LINE);
    unmount();
    seedDay();
    hooks.day = { ...hooks.day, story_more: true };
    const second = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await screen.findByText(STORY_MORE_LINE);
    second.unmount();
    hooks.day = {
      ...hooks.day, groups: [], cannot: [], story: [], story_more: false,
      cleared: { days: 30, before: "x", whole: true, words: "Iron Jarvis keeps what it changed for 30 days." },
    };
    render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    expect((await screen.findByTestId("day-cleared")).textContent).toContain("30 days");
    expect(screen.queryByText(NOTHING_HAPPENED_LINE)).toBeNull();
  });

  it("a day whose runs and reports could not be read says so: never nothing, never only more", async () => {
    hooks.day = { ...hooks.day, groups: [], cannot: [], story: [], story_more: false, story_unread: true };
    const { unmount } = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    expect((await screen.findByTestId("day-story-unread")).textContent).toBe(STORY_UNREAD_LINE);
    expect(screen.queryByText(NOTHING_HAPPENED_LINE)).toBeNull();
    expect(screen.queryByText(STORY_MORE_LINE)).toBeNull();
    unmount();
    seedDay();
    hooks.day = { ...hooks.day, story_unread: true };
    render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await screen.findByTestId("day-story");
    expect(screen.getByTestId("day-story-unread").textContent).toBe(STORY_UNREAD_LINE);
  });

  it("the page's words under As it happened never promise an Undo for every change", async () => {
    window.history.replaceState(null, "", "/activity?view=day&order=time");
    render(<ActivityPage />);
    await screen.findByTestId("day-story");
    expect(document.body.textContent).toContain("what changed, with Undo where there is one.");
    expect(document.body.textContent).not.toContain("each with its Undo");
  });

  it("decodes only the entries it knows, and only addresses of this app", () => {
    expect(decodeStoryEntry({ kind: "nope", words: "x" })).toBeNull();
    expect(decodeStoryEntry({ kind: "run", words: "" })).toBeNull();
    expect(decodeStoryEntry({ kind: "run", words: "x", href: "javascript:alert(1)" })?.href).toBe("");
    expect(decodeStoryEntry({ kind: "run", words: "x", href: "/sessions/s" })?.href).toBe("/sessions/s");
  });
});

describe("calm", () => {
  it("in order, a run's end refreshes today after the pause; by place it does not", async () => {
    vi.useFakeTimers();
    const reads = () => hooks.gets.filter((g) => g.startsWith("/changes/day")).length;
    const ended = (id: string) => [{ id, type: "session.completed", payload: {}, session_id: null, ts: "x" }];
    const placed = render(<DayRewind date={TODAY} onDate={() => {}} order="place" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads()).toBe(1);
    hooks.events = ended("e1");
    placed.rerender(<DayRewind date={TODAY} onDate={() => {}} order="place" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS * 2);
    });
    expect(reads()).toBe(1);
    placed.unmount();

    hooks.events = [];
    const inOrder = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads()).toBe(2);
    hooks.events = ended("e2");
    inOrder.rerender(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS - 100);
    });
    expect(reads()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(reads()).toBe(3);
  });

  it("by place, an event that is not a change inside the pause never drops the refresh a change set", async () => {
    vi.useFakeTimers();
    const reads = () => hooks.gets.filter((g) => g.startsWith("/changes/day")).length;
    const ev = (id: string, type: string) => ({ id, type, payload: {}, session_id: null, ts: "x" });
    const view = (order: "place" | "time") => <DayRewind date={TODAY} onDate={() => {}} order={order} onOrder={() => {}} />;
    const placed = render(view("place"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads()).toBe(1);
    // a run's last change, then its end (or a chat's update) a second later
    hooks.events = [ev("t1", "tool.executed")];
    placed.rerender(view("place"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    hooks.events = [ev("c1", "chat.thread_updated"), ev("t1", "tool.executed")];
    placed.rerender(view("place"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS * 3);
    });
    expect(reads()).toBe(2);
    // a new window holding the same events moves nothing either
    hooks.events = [...hooks.events];
    placed.rerender(view("place"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS * 3);
    });
    expect(reads()).toBe(2);
    placed.unmount();

    // in order: a change, then the same window again inside the pause
    hooks.events = [];
    const inOrder = render(view("time"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads()).toBe(3);
    hooks.events = [ev("t2", "tool.executed")];
    inOrder.rerender(view("time"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    hooks.events = [...hooks.events];
    inOrder.rerender(view("time"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS * 3);
    });
    expect(reads()).toBe(4);
  });

  it("by place listens to the changes alone, as 40-a did; as it happened, to the day's runs and reports too", async () => {
    const placed = render(<DayRewind date={TODAY} onDate={() => {}} order="place" onOrder={() => {}} />);
    await screen.findByTestId("day-group");
    expect(hooks.types).toEqual([...DAY_EVENT_TYPES]);
    placed.rerender(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await screen.findByTestId("day-story");
    expect(hooks.types).toEqual([...STORY_EVENT_TYPES]);
  });

  it("switching the view reads it once; the other view's older events never refresh it", async () => {
    vi.useFakeTimers();
    const reads = () => hooks.gets.filter((g) => g.startsWith("/changes/day")).length;
    hooks.events = [
      { id: "s1", type: "session.completed", payload: {}, session_id: null, ts: "x" },
      { id: "t0", type: "tool.executed", payload: {}, session_id: null, ts: "x" },
    ];
    const r = render(<DayRewind date={TODAY} onDate={() => {}} order="time" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reads()).toBe(1);
    r.rerender(<DayRewind date={TODAY} onDate={() => {}} order="place" onOrder={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DAY_REFRESH_MS * 3);
    });
    expect(reads()).toBe(2);
  });

  it("at 390 px each entry stacks and wraps: nothing has a fixed width", () => {
    const src = readFileSync(join(DASH, "components", "activity", "DayRewind.tsx"), "utf-8");
    expect(src).toContain("flex min-w-0 flex-col gap-0.5 py-2 sm:flex-row sm:items-baseline sm:gap-3");
    expect(src).not.toMatch(/\bw-\[\d{3,}px\]/);
    expect(src).not.toMatch(/\bmin-w-\[\d{3,}px\]/);
  });

  it("the new words are in VOCABULARY.md", () => {
    const vocab = readFileSync(join(DASH, "..", "VOCABULARY.md"), "utf-8");
    for (const w of ["**As it happened**", "**By place**", "**You asked in “Supplier prices”**",
      "**The run “Tidy the reports” started**", "**The schedule “Nightly backup” ran**", "**Still going**",
      "**A report came into “Supplier prices”**", "**Nothing is recorded for this day.**"]) {
      expect(vocab).toContain(w);
    }
    // 40-c review: every sentence the view shows on its own is in the row too.
    const page = readFileSync(join(DASH, "app", "activity", "page.tsx"), "utf-8");
    const subtitle = "One day as it happened: what you asked, what ran, and what changed, with Undo where there is one.";
    expect(page).toContain(subtitle);
    for (const line of [subtitle, STORY_MORE_LINE, STORY_UNREAD_LINE, NOTHING_HAPPENED_LINE]) {
      expect(vocab).toContain(`**${line}**`);
    }
  });
});
