/**
 * 26-d (R4.34): review comments answered while you sleep, on screen
 * (lib/nightIssues, components/harness/TonightIssues, lib/nightShift,
 * components/harness/LastNightList).
 *
 *  - each folder in Tonight's GitHub fold has a second switch, "Answer review
 *    comments overnight", off until pressed; pressing it posts {folder, on}
 *    to /build/night/comments and nothing else; a folder where it is on shows
 *    it on and the fold open;
 *  - Last night lists each coding session's answers in the daemon's own words
 *    ("2 review comments answered on ij/fix (2 commits), not pushed.") with
 *    Open to the session (where Push and reply waits); a night with only
 *    answers says so in its head line, never "No task ran that night.";
 *  - an older Iron Jarvis that sends no `answers` and no `comments` shows
 *    neither.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    list: null as unknown,
    summaries: null as unknown,
    calls: [] as [string, string, unknown][],
  };
});
vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(["GET", p, undefined]);
    if (p === "/build/night") return Promise.resolve(api.list);
    if (p === "/build/night/summaries") return Promise.resolve(api.summaries);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    api.calls.push(["POST", p, b]);
    return Promise.resolve({ label: "jarvis", folders: [], offers: [] });
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
}));
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));

import { TonightList } from "@/components/harness/TonightList";
import { LastNightList } from "@/components/harness/LastNightList";
import { COMMENTS_SWITCH_WORDS, decodeIssuesPart } from "@/lib/nightIssues";
import { answersWords, decodeSummary, nightLine } from "@/lib/nightShift";

function listOf(folders: unknown[]) {
  return {
    tasks: [],
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
    room: { on: true, ready: null, engine: "", reason: "", asks: [] },
    issues: { label: "jarvis", folders, offers: [] },
  };
}

// A session with a pull request was pushed once already (Push sets it, and
// so does Open a pull request): never `pushed: false` beside a `pr_url`.
const SESSION = {
  exists: true, archived: false, has_branch: true, removed: false, pushed: true, pr_url: "https://github.com/acme/proj/pull/7",
  merged: false, merged_into: "", merge_reversed: false, pressed: [],
};

function nightWith(answers: unknown[], rows: unknown[] = []) {
  return {
    nights: [{
      night: "2026-11-20", label: "Friday, November 20", rows, counts: {}, words: { title: "", body: "" },
      ready_at: null, notified: true, land: null, answers,
    }],
    keep: 14,
  };
}

const ENTRY = {
  id: "na_1", night: "2026-11-20", thread_id: "bs_1", folder: "C:\\work\\shop", branch: "ij/fix",
  title: "Fix the cart", local_only: false, state: "done", n: 2, done: 2, commits: 2, rest: 0, stop: "",
  words: "2 review comments answered on ij/fix (2 commits), not pushed.", waiting: 2, pushed_since: false,
  session: SESSION,
};

beforeEach(() => {
  api.calls = [];
  api.list = listOf([]);
  api.summaries = nightWith([]);
});
afterEach(() => cleanup());

const posts = (p: string) => api.calls.filter(([m, path]) => m === "POST" && path === p).map(([, , b]) => b);

describe("Answer review comments overnight", () => {
  it("each folder has the second switch, off until pressed; pressing posts only the folder and on", async () => {
    render(<TonightList folders={["C:\\work\\shop", "D:\\code\\api"]} onOpenSession={vi.fn()} />);
    const sw = await screen.findByTestId("tonight-comments-switch-api");
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(screen.getByTestId("tonight-comments-switch-shop").getAttribute("aria-checked")).toBe("false");
    expect(screen.getByTestId("tonight-issue-switches").textContent).toContain(`${COMMENTS_SWITCH_WORDS} · api`);
    fireEvent.click(sw);
    await waitFor(() => expect(posts("/build/night/comments")).toEqual([{ folder: "D:\\code\\api", on: true }]));
    expect(posts("/build/night/issues")).toEqual([]);
  });

  it("a folder where it is on shows it on, and the fold open", async () => {
    api.list = listOf([{ folder: "C:\\work\\shop", on: false, label: "jarvis", repo: "", last_read_at: null, problem: "", comments: true }]);
    render(<TonightList folders={["C:\\work\\shop"]} onOpenSession={vi.fn()} />);
    const sw = await screen.findByTestId("tonight-comments-switch-shop");
    expect(sw.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByTestId("tonight-issue-switch-shop").getAttribute("aria-checked")).toBe("false");
    expect((screen.getByTestId("tonight-issue-switches") as HTMLDetailsElement).open).toBe(true);
    fireEvent.click(sw);
    await waitFor(() => expect(posts("/build/night/comments")).toEqual([{ folder: "C:\\work\\shop", on: false }]));
  });

  it("Last night lists the answers in the daemon's words, with Open to the session", async () => {
    api.summaries = nightWith([ENTRY]);
    const onOpen = vi.fn();
    render(<LastNightList onOpenSession={onOpen} />);
    const list = await screen.findByTestId("last-night-answers-2026-11-20");
    expect(list.textContent).toContain("Fix the cart");
    expect(list.textContent).toContain("2 review comments answered on ij/fix (2 commits), not pushed.");
    expect(list.textContent).toContain("Push and reply waits in the session.");
    expect(screen.getByTestId("last-night-counts").textContent).toBe("2 review comments answered, not pushed.");
    expect(screen.queryByText("No task ran that night.")).toBeNull();
    fireEvent.click(screen.getByTestId("last-night-answer-open-na_1"));
    expect(onOpen).toHaveBeenCalledWith("bs_1");
    // Nothing here pushes or replies.
    expect(api.calls.filter(([m]) => m === "POST")).toEqual([]);
  });

  it("after Push and reply: no 'waits' line and no 'not pushed', from the daemon's record", async () => {
    api.summaries = nightWith([{
      ...ENTRY, waiting: 0, pushed_since: true,
      words: "2 review comments answered on ij/fix (2 commits), pushed since.",
    }]);
    render(<LastNightList onOpenSession={vi.fn()} />);
    const list = await screen.findByTestId("last-night-answers-2026-11-20");
    expect(list.textContent).toContain("2 review comments answered on ij/fix (2 commits), pushed since.");
    expect(screen.queryByTestId("last-night-answer-waits-na_1")).toBeNull();
    expect(list.textContent).not.toContain("Push and reply waits");
    expect(screen.getByTestId("last-night-counts").textContent).toBe("2 review comments answered.");
  });

  it("an older Iron Jarvis sends neither part: no answers, no second switch turned on", () => {
    const s = decodeSummary({ night: "2026-11-20", rows: [], counts: {}, words: {} });
    expect(s?.answers).toEqual([]);
    expect(nightLine(s!)).toBe("0 tasks: no tasks.");
    expect(decodeIssuesPart({ folders: [{ folder: "C:\\a", on: true }] }).folders[0].comments).toBe(false);
    expect(answersWords([])).toBe("");
    expect(answersWords([{ done: 0 }])).toBe("no review comment answered");
    expect(answersWords([{ done: 1 }, { done: 3 }])).toBe("4 review comments answered");
    const old = decodeSummary({ night: "2026-11-20", rows: [], counts: {}, words: {}, answers: [{ id: "na_1", done: 1, n: 1 }] });
    expect(old?.answers[0].waiting).toBe(0);
    expect(old?.answers[0].pushedSince).toBe(false);
  });
});
