/**
 * 24-a (R3.6) — THE BOARD'S CODING VIEW (components/kanban/CodingBoard,
 * CodingCard, components/sessions/SessionBoard, lib/codingBoard; the daemon's
 * harness/board.py and GET /board/coding).
 *
 *  - the page is "Board" with two views, Coding and Agent runs; `?work=coding`
 *    opens Coding; only the view on screen reads its records (Coding never
 *    reads /sessions, Agent runs never reads /board/coding);
 *  - Coding has five lanes in the words of the one status table and
 *    VOCABULARY.md (Queued, Working, Needs you, Ready to review, Merged), each
 *    with the daemon's count;
 *  - a card names its tool, folder, branch, pull request and checks, the
 *    newest check line and why it is where it is, and opens where it lives;
 *  - attempts nest under their session's card and fold with one press;
 *  - at phone width one lane at a time: a lane picker opens on the lane where
 *    the user is needed, and a pick shows that lane alone below md;
 *  - a coding session's event reads the board again (once for a burst);
 *  - the Code views reach it through their menus (never a new header button),
 *    and Ctrl K finds it as "Board" (and by its old name).
 */
import React from "react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, calls: [] as string[], board: null as unknown, events: [] as unknown[] };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(p);
    if (p === "/board/coding") return Promise.resolve(api.board);
    if (p.startsWith("/sessions/teams")) return Promise.resolve({ parents: {} });
    if (p.startsWith("/sessions")) return Promise.resolve({ sessions: [] });
    if (p.startsWith("/reviews")) return Promise.resolve({ reviews: [] });
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: api.events, connected: true }) }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { CodingBoard } from "@/components/kanban/CodingBoard";
import BoardPage from "@/components/sessions/SessionBoard";
import { CODING_BOARD_HREF, defaultLane } from "@/lib/codingBoard";
import { NON_RAIL_ENTRIES, labelForPath } from "@/lib/nav";

const DASH = path.join(__dirname, "..");
const src = (...p: string[]) => readFileSync(path.join(DASH, ...p), "utf-8");

function boardData() {
  return {
    cards: [
      {
        id: "tool:app_1", kind: "tool", lane: "ready", title: "Add CSV export", tool: "codex",
        folder: "D:\\code\\shop", folder_name: "shop", branch: "ij/csv",
        pr: { url: "https://github.com/o/r/pull/12", number: "12", checks: "passing" },
        check: "14 of 14 passed", why: "Its tests passed. Not merged yet.", at: "2026-11-28T10:00:00Z",
        session_id: "app_1",
      },
      {
        id: "code:chat_1", kind: "code", lane: "needs_you", title: "Fix the cart", tool: "jarvis",
        folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
        why: "Waiting for your answer.", at: "2026-11-28T11:00:00Z", thread_id: "chat_1",
      },
      {
        id: "code:chat_2", kind: "code", lane: "ready", title: "Council", tool: "jarvis",
        folder: "D:\\code\\shop", folder_name: "shop", pr: null, check: "",
        why: "Its attempts are ready: keep the one you want.", at: "2026-11-28T09:00:00Z", thread_id: "chat_2",
      },
      {
        id: "attempt:chat_2:try1", kind: "attempt", lane: "ready", title: "Attempt: Claude", tool: "jarvis",
        folder: "D:\\code\\shop", why: "It finished.", at: "2026-11-28T09:00:00Z", thread_id: "chat_2",
      },
      {
        id: "attempt:chat_2:try2", kind: "attempt", lane: "ready", title: "Attempt: GPT", tool: "jarvis",
        folder: "D:\\code\\shop", why: "It did not finish.", at: "2026-11-28T09:00:00Z", thread_id: "chat_2",
      },
      {
        id: "night:n1", kind: "night", lane: "queued", title: "Update the changelog", tool: "jarvis",
        folder: "D:\\code\\shop", folder_name: "shop", why: "Queued for tonight.", task_id: "n1", night: true,
      },
    ],
    parents: { "attempt:chat_2:try1": "code:chat_2", "attempt:chat_2:try2": "code:chat_2" },
    counts: { queued: 1, working: 0, needs_you: 1, ready: 2, merged: 0 },
    truncated: false,
  };
}

beforeEach(() => {
  api.calls = [];
  api.board = boardData();
  api.events = [];
  window.history.replaceState(null, "", "/sessions?view=board");
});
afterEach(() => cleanup());

describe("the Coding view's lanes and cards", () => {
  it("shows five lanes in the one table's words, each with the daemon's count", async () => {
    render(<CodingBoard />);
    await screen.findByText("Add CSV export");
    const titles = ["Queued", "Working", "Needs you", "Ready to review", "Merged"];
    for (const t of titles) expect(screen.getByRole("heading", { level: 2, name: t })).toBeInTheDocument();
    const ready = screen.getByTestId("coding-lane-ready");
    expect(within(ready).getByRole("heading", { level: 2 }).parentElement?.textContent).toBe("Ready to review2");
    const queued = screen.getByTestId("coding-lane-queued");
    expect(within(queued).getByText("Update the changelog")).toBeInTheDocument();
    // Never the retired words.
    expect(document.body.textContent).not.toMatch(/Landed|\bgreen\b/);
  });

  it("a card names its tool, folder, branch, pull request and checks, its check and why, and opens where it lives", async () => {
    render(<CodingBoard />);
    const card = (await screen.findByText("Add CSV export")).closest("[data-testid^='coding-card-']") as HTMLElement;
    expect(within(card).getByText("Coding session (Codex)")).toBeInTheDocument();
    expect(within(card).getByText("shop")).toBeInTheDocument();
    expect(within(card).getByText("ij/csv")).toBeInTheDocument();
    expect(within(card).getByText("14 of 14 passed")).toBeInTheDocument();
    expect(within(card).getByText("Its tests passed. Not merged yet.")).toBeInTheDocument();
    expect(within(card).getByTestId("coding-card-pr").textContent).toContain("Pull request #12 · checks pass");
    expect(within(card).getAllByRole("link")[0].getAttribute("href")).toBe("/terminals?view=code&code=app_1");
    const jarvis = (await screen.findByText("Fix the cart")).closest("[data-testid^='coding-card-']") as HTMLElement;
    expect(within(jarvis).getByText("Coding session (Jarvis)")).toBeInTheDocument();
    expect(within(jarvis).getAllByRole("link")[0].getAttribute("href")).toContain("session=chat_1");
  });

  it("attempts nest under their session's card and fold with one press", async () => {
    render(<CodingBoard />);
    await screen.findByText("Council");
    expect(screen.getByText("Attempt: Claude")).toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: /2 attempts/ });
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.queryByText("Attempt: Claude")).toBeNull());
    // A nested attempt is not counted as its own work: the lane still says 2.
    const ready = screen.getByTestId("coding-lane-ready");
    expect(within(ready).getByRole("heading", { level: 2 }).parentElement?.textContent).toBe("Ready to review2");
  });
});

describe("at phone width, one lane at a time", () => {
  it("opens on the lane where the user is needed, and a pick shows that lane alone below md", async () => {
    render(<CodingBoard />);
    await screen.findByText("Add CSV export");
    const picker = screen.getByTestId("coding-lane-picker");
    expect(picker.className).toContain("md:hidden");
    const tabs = within(picker).getAllByRole("tab");
    expect(tabs).toHaveLength(5);
    expect(screen.getByTestId("coding-lane-pick-needs_you").getAttribute("aria-selected")).toBe("true");
    // Below md only the picked lane shows; from md every lane shows.
    expect(screen.getByTestId("coding-lane-needs_you").className).toMatch(/(^|\s)flex(\s|$)/);
    expect(screen.getByTestId("coding-lane-merged").className).toMatch(/(^|\s)hidden(\s|$)/);
    expect(screen.getByTestId("coding-lane-merged").className).toContain("md:flex");
    fireEvent.click(screen.getByTestId("coding-lane-pick-merged"));
    expect(screen.getByTestId("coding-lane-pick-merged").getAttribute("aria-selected")).toBe("true");
    expect(screen.getByTestId("coding-lane-merged").className).toMatch(/(^|\s)flex(\s|$)/);
    expect(screen.getByTestId("coding-lane-needs_you").className).toMatch(/(^|\s)hidden(\s|$)/);
  });

  it("the default lane follows where work is", () => {
    expect(defaultLane({ needs_you: 1, working: 3 })).toBe("needs_you");
    expect(defaultLane({ working: 3, ready: 1 })).toBe("working");
    expect(defaultLane({ ready: 1 })).toBe("ready");
    expect(defaultLane({})).toBe("working");
  });
});

describe("read only while on screen, and again on a coding session's event", () => {
  it("a build event reads the board again", async () => {
    const view = render(<CodingBoard />);
    await screen.findByText("Add CSV export");
    const before = api.calls.filter((c) => c === "/board/coding").length;
    api.events = [{ id: "e1", type: "build.turn_finished", session_id: null, ts: "", payload: {} }];
    view.rerender(<CodingBoard />);
    await waitFor(() => expect(api.calls.filter((c) => c === "/board/coding").length).toBeGreaterThan(before), {
      timeout: 4000,
    });
  });

  it("the Board page opens Coding with ?work=coding and only the view on screen reads", async () => {
    window.history.replaceState(null, "", "/sessions?view=board&work=coding");
    render(<BoardPage />);
    await screen.findByText("Add CSV export");
    expect(screen.getAllByRole("heading", { level: 1, name: "Board" }).length).toBeGreaterThan(0);
    expect(screen.getByTestId("board-work-coding").getAttribute("aria-selected")).toBe("true");
    expect(api.calls.some((c) => c.startsWith("/sessions"))).toBe(false);
    api.calls = [];
    fireEvent.click(screen.getByTestId("board-work-runs"));
    await waitFor(() => expect(api.calls.some((c) => c.startsWith("/sessions"))).toBe(true));
    expect(api.calls).not.toContain("/board/coding");
    expect(window.location.search).not.toContain("work=coding");
    fireEvent.click(screen.getByTestId("board-work-coding"));
    expect(window.location.search).toContain("work=coding");
  });

  it("the Board page opens on Agent runs by default (as before)", async () => {
    render(<BoardPage />);
    await waitFor(() => expect(api.calls.some((c) => c.startsWith("/sessions"))).toBe(true));
    expect(screen.getByTestId("board-work-runs").getAttribute("aria-selected")).toBe("true");
    expect(api.calls).not.toContain("/board/coding");
  });
});

describe("how it is reached", () => {
  it("both Code views have a menu link to the Coding view, not a header button", () => {
    expect(CODING_BOARD_HREF).toBe("/sessions?view=board&work=coding");
    const chat = src("components", "harness", "HarnessSession.tsx");
    const build = src("components", "buildCode", "BuildCodeView.tsx");
    // Inside the session's own menu (after the menu opens), as a link.
    const chatMenu = chat.slice(chat.indexOf('data-testid="harness-session-menu"'));
    expect(chatMenu.indexOf('data-testid="harness-open-board"')).toBeGreaterThan(0);
    expect(chatMenu.indexOf('data-testid="harness-open-board"')).toBeLessThan(chatMenu.indexOf('data-testid="harness-archive"'));
    const buildMenu = build.slice(build.indexOf('aria-label="More for this session"'));
    expect(buildMenu.indexOf('data-testid="code-open-board"')).toBeGreaterThan(0);
    expect(buildMenu.indexOf('data-testid="code-open-board"')).toBeLessThan(buildMenu.indexOf('data-testid="code-archive"'));
  });

  it("Ctrl K finds it as Board, and the old name still finds it", () => {
    expect(labelForPath("/kanban")).toBe("Board");
    const entry = NON_RAIL_ENTRIES.find((e) => e.href === "/kanban");
    expect(entry?.label).toBe("Board");
    expect(entry?.aliases).toEqual(expect.arrayContaining(["session board", "kanban", "coding board"]));
  });
});
