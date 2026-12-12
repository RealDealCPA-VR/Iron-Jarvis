/**
 * 24-c (R5.16) — TERMINALS ON THE BOARD (components/kanban/CodingCard,
 * lib/codingBoard, lib/codingBoardActs; the daemon's harness/board terminal
 * cards).
 *
 *  - a coding tool in a Build terminal is a card named by its tool
 *    ("Terminal (Claude Code)") that opens the terminal on Build;
 *  - waiting on its question it is in Needs you, and its one main button,
 *    Answer, opens the terminal;
 *  - one Iron Jarvis cannot read says "Can't tell what it is doing." in
 *    Working;
 *  - 22-d's "Check this folder" is on the card while the daemon offers it:
 *    the press is the terminal's own route, a command not said yes to is
 *    shown first and Run sends back exactly that command;
 *  - a terminal's card is never dragged and has no Move to… menu: no drop
 *    acts on it (lib/kanban.codingDropAction reads its `tonight: false`);
 *  - a Build › Code session handed to a terminal is ONE card, the session's
 *    (the daemon folds the terminal into it): while the terminal holds it,
 *    it opens and answers in that terminal and carries "Check this folder";
 *    without a terminal it opens the session in Build › Code.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
    calls: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    answers: {} as Record<string, unknown>,
    board: null as unknown,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    api.calls.push(p);
    if (p === "/board/coding") return Promise.resolve(api.board);
    return Promise.reject(new api.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, body?: unknown) => {
    api.posts.push({ path: p, body });
    return Promise.resolve(api.answers[p] ?? {});
  },
  del: () => Promise.resolve({}),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

import { CodingBoard } from "@/components/kanban/CodingBoard";
import { buildCodeHref } from "@/lib/buildApp";
import { cardHref, cardToolWords, CODING_LANE_HINT, type CodingCardView } from "@/lib/codingBoard";
import { mainButton, moveChoices } from "@/lib/codingBoardActs";
import { codingDropAction } from "@/lib/kanban";

const ASKING: CodingCardView = {
  id: "terminal:term_1", kind: "terminal", lane: "needs_you", title: "Claude Code", tool: "claude",
  tool_name: "Claude Code", folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
  why: "Waiting for your answer.", at: "2026-12-12T10:00:00Z", terminal_id: "term_1", term_check: null,
  tonight: false, merge: false, stop: "",
};
const UNREAD: CodingCardView = {
  ...ASKING, id: "terminal:term_2", lane: "working", title: "Codex · api", tool: "codex", tool_name: "Codex",
  why: "Can't tell what it is doing.", terminal_id: "term_2",
};
const CHANGED: CodingCardView = {
  ...ASKING, id: "terminal:term_3", lane: "ready", title: "Claude Code · cart",
  why: "Its folder changed. No tests ran for it.", terminal_id: "term_3", term_check: { offer: true },
};

/** A Build › Code session whose conversation a terminal holds (24-c review). */
const HELD: CodingCardView = {
  id: "tool:app_t", kind: "tool", lane: "needs_you", title: "Fix the cart", tool: "claude-code",
  folder: "D:\\code\\shop", folder_name: "shop", branch: "", pr: null, check: "",
  why: "Waiting for your answer.", at: "2026-12-12T10:05:00Z", session_id: "app_t", terminal_id: "term_9",
  term_check: null, tonight: true, merge: false, stop: "",
};

function boardData() {
  return {
    cards: [ASKING, UNREAD, CHANGED],
    parents: {},
    counts: { queued: 0, working: 1, needs_you: 1, ready: 1, merged: 0 },
    truncated: false,
  };
}

function cardOf(title: string): HTMLElement {
  return screen.getByText(title).closest("[data-testid^='coding-card-']") as HTMLElement;
}

beforeEach(() => {
  api.calls = [];
  api.posts = [];
  api.answers = {};
  api.board = boardData();
});
afterEach(() => cleanup());

describe("a coding tool in a Build terminal on the board", () => {
  it("is named by its tool and opens the terminal on Build", () => {
    expect(cardToolWords(ASKING)).toBe("Terminal (Claude Code)");
    expect(cardToolWords(UNREAD)).toBe("Terminal (Codex)");
    expect(cardToolWords({ ...ASKING, tool_name: "" })).toBe("Terminal (claude)");
    expect(cardHref(ASKING)).toBe("/terminals?focus=term_1");
    expect(cardHref({ ...ASKING, terminal_id: "a b" })).toBe("/terminals?focus=a%20b");
    expect(CODING_LANE_HINT.working).toContain("a terminal");
  });

  it("waiting on its question is in Needs you, and Answer opens the terminal", async () => {
    render(<CodingBoard />);
    await screen.findByText("Claude Code");
    const lane = screen.getByTestId("coding-lane-needs_you");
    const card = within(lane).getByTestId("coding-card-terminal:term_1");
    expect(within(card).getByText("Terminal (Claude Code)")).toBeInTheDocument();
    expect(within(card).getByText("Waiting for your answer.")).toBeInTheDocument();
    expect(within(card).getByText("shop")).toBeInTheDocument();
    expect(within(card).getAllByRole("link")[0].getAttribute("href")).toBe("/terminals?focus=term_1");
    const answer = within(card).getByTestId("coding-main-terminal:term_1");
    expect(answer.textContent).toBe("Answer");
    expect(answer.getAttribute("href")).toBe("/terminals?focus=term_1");
    expect(mainButton(ASKING)).toEqual({ label: "Answer", act: "open" });
  });

  it("one Iron Jarvis cannot read says so, in Working", async () => {
    render(<CodingBoard />);
    await screen.findByText("Codex · api");
    const lane = screen.getByTestId("coding-lane-working");
    const card = within(lane).getByTestId("coding-card-terminal:term_2");
    expect(within(card).getByText("Can't tell what it is doing.")).toBeInTheDocument();
    expect(within(card).getByText("Terminal (Codex)")).toBeInTheDocument();
    expect(within(card).queryByTestId("coding-terminal-check-terminal:term_2")).toBeNull();
  });

  it("carries Check this folder while offered: the terminal's own route, the command shown before Run", async () => {
    api.answers["/terminals/term_3/check"] = {
      check: {
        state: "ask", command: "npm test", line: "Run `npm test` in this folder?",
        detail: "Iron Jarvis runs it once, itself, and writes what happened here.",
      },
    };
    render(<CodingBoard />);
    await screen.findByText("Claude Code · cart");
    const card = cardOf("Claude Code · cart");
    expect(card.getAttribute("data-lane")).toBe("ready");
    const press = within(card).getByTestId("pane-check-press-term_3");
    expect(press.textContent).toContain("Check this folder");
    fireEvent.click(press);
    const run = await within(card).findByTestId("pane-check-run-term_3");
    expect(api.posts).toEqual([{ path: "/terminals/term_3/check", body: undefined }]);
    expect(within(card).getByText("Run `npm test` in this folder?")).toBeInTheDocument();
    api.answers["/terminals/term_3/check"] = {
      check: { state: "checking", command: "npm test", line: "Iron Jarvis is checking this folder: running `npm test`." },
    };
    fireEvent.click(run);
    await within(card).findByTestId("pane-check-stop-term_3");
    expect(api.posts[1]).toEqual({ path: "/terminals/term_3/check", body: { command: "npm test" } });
    // Nothing else was asked of the daemon: no night task, no merge.
    expect(api.posts.every((p) => p.path === "/terminals/term_3/check")).toBe(true);
  });

  it("shows a check's line as the record says it, with its ×", async () => {
    api.board = {
      ...boardData(),
      cards: [{
        ...CHANGED, lane: "needs_you", why: "Its tests failed.",
        term_check: { state: "done", tests: "failed", line: "Checked by Iron Jarvis: 1 test ran, 0 passed." },
      }],
    };
    render(<CodingBoard />);
    await screen.findByText("Claude Code · cart");
    const card = cardOf("Claude Code · cart");
    expect(within(card).getByText("Checked by Iron Jarvis: 1 test ran, 0 passed.")).toBeInTheDocument();
    expect(within(card).queryByTestId("pane-check-press-term_3")).toBeNull();
    fireEvent.click(within(card).getByTestId("pane-check-close-term_3"));
    await waitFor(() => expect(api.posts.map((p) => p.path)).toEqual(["/terminals/term_3/check/dismiss"]));
  });

  it("is never dragged and has no Move to… menu: no drop acts on it", async () => {
    render(<CodingBoard />);
    await screen.findByText("Claude Code");
    for (const c of [ASKING, UNREAD, CHANGED]) {
      const card = screen.getByTestId(`coding-card-${c.id}`);
      expect(card.getAttribute("aria-roledescription")).toBeNull();
      expect(within(card).queryByTestId(`coding-move-${c.id}`)).toBeNull();
      expect(moveChoices(c)).toEqual([]);
      for (const to of ["queued", "working", "needs_you", "ready", "merged"]) {
        expect(codingDropAction(c.lane, to, c)).toBeNull();
      }
    }
    expect(mainButton(CHANGED)).toBeNull();
    expect(mainButton(UNREAD)).toBeNull();
  });

  it("a Build › Code session its terminal holds is one card that opens and answers in that terminal", async () => {
    expect(cardHref(HELD)).toBe("/terminals?focus=term_9");
    expect(cardHref({ ...HELD, terminal_id: undefined })).toBe(buildCodeHref("app_t"));
    expect(cardToolWords(HELD)).toBe("Coding session (Claude Code)");
    expect(mainButton(HELD)).toEqual({ label: "Answer", act: "open" });
    api.board = { cards: [HELD], parents: {}, counts: { needs_you: 1 }, truncated: false };
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    const lane = screen.getByTestId("coding-lane-needs_you");
    const card = within(lane).getByTestId("coding-card-tool:app_t");
    expect(within(card).getByText("Coding session (Claude Code)")).toBeInTheDocument();
    expect(within(card).getByTestId("coding-main-tool:app_t").getAttribute("href")).toBe("/terminals?focus=term_9");
    expect(screen.queryByText("Terminal (Claude Code)")).toBeNull();
  });

  it("a held session on its own branch: Open a pull request opens the session, Answer and the card the terminal", async () => {
    // 24-c review 5: the press is on the session's own page, never in the terminal.
    const onBranch: CodingCardView = { ...HELD, branch: "ij/fix-1", pr: null };
    for (const lane of ["ready", "needs_you"] as const) {
      const choice = moveChoices({ ...onBranch, lane }).find((c) => c.id === "open_pr");
      expect(choice?.href).toBe(buildCodeHref("app_t"));
    }
    const chat: CodingCardView = { ...onBranch, id: "code:t1", kind: "code", session_id: undefined, thread_id: "t1" };
    expect(moveChoices(chat).find((c) => c.id === "open_pr")?.href).toBe(cardHref({ ...chat, terminal_id: undefined }));
    api.board = { cards: [onBranch], parents: {}, counts: { needs_you: 1 }, truncated: false };
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    const card = cardOf("Fix the cart");
    expect(within(card).getByTestId("coding-main-tool:app_t").getAttribute("href")).toBe("/terminals?focus=term_9");
    expect(within(card).getAllByRole("link")[0].getAttribute("href")).toBe("/terminals?focus=term_9");
    fireEvent.click(within(card).getByTestId("coding-move-tool:app_t"));
    const item = await within(card).findByTestId("coding-move-open_pr");
    expect(item.textContent).toBe("Open a pull request");
    expect(item.getAttribute("href")).toBe(buildCodeHref("app_t"));
    expect(item.getAttribute("href")).not.toContain("term_9");
  });

  it("a held session carries its terminal's Check this folder; without a terminal it has none", async () => {
    api.board = {
      cards: [{ ...HELD, lane: "ready", why: "Its folder changed. No tests ran for it.", term_check: { offer: true } }],
      parents: {}, counts: { ready: 1 }, truncated: false,
    };
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    const card = cardOf("Fix the cart");
    expect(within(card).getByTestId("pane-check-press-term_9").textContent).toContain("Check this folder");
    cleanup();
    api.board = {
      cards: [{ ...HELD, lane: "ready", why: "Not merged yet. No tests ran for it.", terminal_id: undefined,
        term_check: undefined }],
      parents: {}, counts: { ready: 1 }, truncated: false,
    };
    render(<CodingBoard />);
    await screen.findByText("Fix the cart");
    expect(within(cardOf("Fix the cart")).queryByTestId("pane-check-press-term_9")).toBeNull();
  });
});
