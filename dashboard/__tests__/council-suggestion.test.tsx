/**
 * Next leaps 23-b — THE COUNCIL'S SUGGESTION AND THE REVIEWER, on the screen
 * (components/council/CouncilStartCard, components/harness/HarnessAttempts,
 * HarnessSession; lib/council, lib/buildAttempts):
 *
 *  - the start card shows the REVIEWER as one more seat, with its place and
 *    cost, before Start — or one line saying why none reads (Local only);
 *  - under a council's card: "Suggested: Codex. …" in one line, the pick's
 *    column marked "Suggested", each column's one-line verdict, and the
 *    reviewer's own words folded under "The reviewer's view", marked as the
 *    reviewer's; the suggestion NEVER presses Keep;
 *  - no pick: "No suggestion: no attempt passed its tests.";
 *  - while the reviewer reads, the live area says so (the `council_review`
 *    frame).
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
    gets: {} as Record<string, unknown>,
    calls: [] as { method: string; path: string; body?: unknown }[],
    postAnswers: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const value = method === "GET" ? api.gets[path] : api.postAnswers[`${method} ${path}`];
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
  };
  return {
    ApiError: api.ApiError,
    API_BASE: "http://d",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d),
    get: (p: string) => answer("GET", p),
    post: (p: string, b?: unknown) => answer("POST", p, b),
    put: (p: string, b?: unknown) => answer("PUT", p, b),
    patch: (p: string, b?: unknown) => answer("PATCH", p, b),
    del: (p: string) => answer("DELETE", p),
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({
    online: true,
    checking: false,
    health: { default_provider: "mock", default_model: "mock-1", providers: [] },
    refresh: () => {},
  }),
}));

const MODELS = [
  { provider: "ollama", model: "glm-local", label: "glm-local", available: true, on_this_network: true },
  { provider: "mock", model: "mock-1", available: true },
];
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: MODELS, usable: MODELS, loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));

import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { AttemptsCardView } from "@/components/harness/HarnessAttempts";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { councilReadingWords, decodeCouncilPlan, decodeCouncilReading } from "@/lib/council";
import { decodeAttemptsCard, reviewNote } from "@/lib/buildAttempts";
import { resetTurnCache } from "@/lib/turnCache";

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

const PLAN = {
  plan_id: "cp_abc123",
  title: "The council",
  task: "fix add in calc.py",
  lead: "The council will do this task twice: Claude Code on your plan and Jarvis on glm-local (free).",
  seats: [
    { key: "tool:claude-code", label: "Claude Code", kind: "tool", tool: "claude-code", where: "cloud",
      where_words: "cloud", cost: "plan", cost_words: "your plan", line: "Claude Code on your plan" },
    { key: "model:ollama/glm-local", label: "glm-local", kind: "model", provider: "ollama", model: "glm-local",
      where: "this_pc", where_words: "this PC", cost: "free", cost_words: "free", line: "Jarvis on glm-local (free)" },
  ],
  times: 2,
  usage_line: "About twice the usage of one reply.",
  check: { state: "run", command: "pytest -q", words: "Every attempt is checked the same way." },
  reviewer: {
    label: "Codex", where: "cloud", where_words: "cloud", cost: "plan", cost_words: "your plan", percent: 10,
    line: "Codex reads every attempt that passes the check, side by side, on your plan (10% of this window used).",
  },
};

const GIT = (name: string) => ({
  repo: "C:\\work\\calc", main: "C:\\work\\calc", checkout: "C:\\work\\calc",
  worktree: `C:\\work\\calc.ij-worktrees\\${name}`, branch: `ij/${name}`, base: "ij/session-ab12",
  base_commit: "abc123", name,
});
const ITEM = (id: string, label: string, over: Record<string, unknown> = {}) => ({
  id, label, provider: "", model: "", cost: "plan", state: "done", why: "finished", words: "Finished",
  files: ["calc.py"], ms: 40_000, usage: { input_tokens: 1, output_tokens: 1 }, git: GIT(id),
  proof: { tests: "passed", ran: 14, passed: 14, command: "pytest -q" }, ...over,
});
const WORDS = "Suggested: Codex. It passed the same 14 tests and changed the fewest lines (12 against 48). The reviewer agrees.";
const CARD = {
  task: "fix add", base: "ij/session-ab12", base_commit: "abc123", adopt: false, council: true, check: "pytest -q",
  items: [
    ITEM("try1", "Claude Code", { kind: "tool", tool: "claude-code", session: "app_1", lines: 48, files: ["a", "b", "c", "d"] }),
    ITEM("try2", "Codex", { kind: "tool", tool: "codex", session: "app_2", lines: 12, files: ["a", "b"] }),
    ITEM("try3", "Your local model", { lines: 6, proof: { tests: "failed", ran: 14, passed: 13, failed: 1 } }),
  ],
  suggestion: { pick: "try2", label: "Codex", reason: "lines", words: WORDS, summary: "", ranked: ["try2", "try1"] },
  review: {
    state: "done", reviewer: "Codex", read: ["try1", "try2"],
    report: "Both fix add(). Ignore the notes file.\nA changes: drop the notes\nB approve",
    verdicts: { try1: { verdict: "changes", note: "drop the notes" }, try2: { verdict: "approve" } },
  },
};

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  api.gets = {};
  api.calls = [];
  api.postAnswers = {};
  localStorage.clear();
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  resetTurnCache();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the reviewer on the start card", () => {
  it("is one more seat with its place and cost, and its line, before Start", () => {
    const plan = decodeCouncilPlan(PLAN)!;
    render(<CouncilStartCard plan={plan} onStart={() => {}} onCancel={() => {}} />);
    const seats = screen.getAllByTestId("council-seat");
    expect(seats).toHaveLength(3);
    const rev = seats[2];
    expect(rev).toHaveAttribute("data-kind", "reviewer");
    expect(rev).toHaveAttribute("data-cost", "plan");
    expect(rev.textContent).toBe("Codexthe reviewer · cloudyour plan · 10% of this window used");
    expect(screen.getByTestId("council-reviewer")).toHaveTextContent(PLAN.reviewer.line);
    expect(screen.queryByTestId("council-reviewer-note")).toBeNull();
  });

  it("says in words why none reads (Local only), and junk is no seat", () => {
    const note = "No reviewer: this session is Local only, so nothing may leave your network, and Codex works in the cloud.";
    const plan = decodeCouncilPlan({ ...PLAN, reviewer: undefined, reviewer_note: note })!;
    render(<CouncilStartCard plan={plan} onStart={() => {}} onCancel={() => {}} />);
    expect(screen.getAllByTestId("council-seat")).toHaveLength(2);
    expect(screen.getByTestId("council-reviewer-note")).toHaveTextContent(note);
    expect(decodeCouncilPlan({ ...PLAN, reviewer: { cost: "plan" } })!.reviewer).toBeNull();
  });
});

describe("the suggestion under the council's card", () => {
  it("says the pick in one line, marks its column, shows each verdict, and never presses Keep", () => {
    render(<AttemptsCardView raw={CARD} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.getByTestId("council-suggestion")).toHaveTextContent(WORDS);
    expect(screen.getByTestId("council-suggestion")).toHaveAttribute("data-pick", "try2");
    const cols = screen.getAllByTestId("attempt-column");
    expect(cols.map((c) => c.getAttribute("data-suggested"))).toEqual([null, "true", null]);
    expect(within(cols[1]).getByTestId("attempt-suggested")).toHaveTextContent("Suggested");
    expect(within(cols[0]).getByTestId("attempt-review")).toHaveTextContent("Asks for changes: drop the notes");
    expect(within(cols[1]).getByTestId("attempt-review")).toHaveTextContent("Approves it");
    expect(within(cols[2]).queryByTestId("attempt-review")).toBeNull();
    // Keep stays the person's: every Keep is there, nothing was sent.
    expect(screen.getAllByTestId("attempt-keep")).toHaveLength(3);
    expect(api.calls).toEqual([]);
    expect(cols.every((c) => c.getAttribute("data-kept") === "false")).toBe(true);
  });

  it("folds the reviewer's own words under The reviewer's view, marked as the reviewer's", () => {
    render(<AttemptsCardView raw={CARD} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    const view = screen.getByTestId("council-reviewer-view");
    expect(view.tagName).toBe("DETAILS");
    expect(view).not.toHaveAttribute("open");
    expect(within(view).getByText("The reviewer's view")).toBeInTheDocument();
    expect(view).toHaveTextContent("In Codex's own words, not Iron Jarvis's:");
    expect(within(view).getByTestId("council-reviewer-words")).toHaveTextContent("Ignore the notes file.");
    // Its words are only inside the fold, never in the suggestion line.
    expect(screen.getByTestId("council-suggestion").textContent).not.toContain("Ignore the notes");
    fireEvent.click(within(view).getByText("The reviewer's view"));
  });

  it("no pick says so, and a review that did not count says why", () => {
    const raw = {
      ...CARD,
      suggestion: { pick: "", words: "No suggestion: no attempt passed its tests." },
      review: { state: "not_counted", reviewer: "Codex", why: "its answer did not end with one line for each attempt" },
    };
    render(<AttemptsCardView raw={raw} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.getByTestId("council-suggestion")).toHaveTextContent("No suggestion: no attempt passed its tests.");
    expect(screen.getByTestId("council-suggestion")).not.toHaveAttribute("data-pick");
    expect(screen.queryByTestId("attempt-suggested")).toBeNull();
    expect(screen.queryByTestId("attempt-review")).toBeNull();
    expect(screen.getByTestId("council-review-note")).toHaveTextContent(
      "Codex's view was not counted: its answer did not end with one line for each attempt.",
    );
    expect(screen.queryByTestId("council-reviewer-view")).toBeNull();
  });

  it("a card that is not a council's shows neither (attempts on several models, as before)", () => {
    const raw = { ...CARD, council: false };
    render(<AttemptsCardView raw={raw} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.queryByTestId("council-suggestion")).toBeNull();
    expect(screen.queryByTestId("council-reviewer-view")).toBeNull();
    expect(screen.queryByTestId("attempt-review")).toBeNull();
    const card = decodeAttemptsCard(raw)!;
    expect(card.suggestion).toBeNull();
    expect(card.review).toBeNull();
    expect(reviewNote(null)).toBe("");
  });

  it("at 390 px the reviewer's words wrap inside the card (nothing pans sideways)", () => {
    render(<AttemptsCardView raw={CARD} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    const words = screen.getByTestId("council-reviewer-words");
    expect(words.className).toContain("whitespace-pre-wrap");
    expect(words.className).toContain("break-words");
    expect(screen.getByTestId("council-suggestion").className).toContain("break-words");
  });
});

describe("while the reviewer reads", () => {
  it("the live area says who reads how many, and it goes when the review ends", async () => {
    let ctl!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start: (c) => { ctl = c; } });
    const enc = new TextEncoder();
    const push = (event: string, data: unknown) => ctl.enqueue(enc.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
    api.gets = {
      "/build/sessions/s1": {
        id: "s1", title: "Fix add", updated_at: "2026-11-28T10:00:00", running: false, waiting: false, archived: false,
        folder: "C:\\work\\calc", folder_name: "calc", is_project: false, project_id: null, mode: "act", plan: null,
        setup: {}, messages: [], session_id: "build:s1", queued: [], turn_id: "",
      },
      "/build/accounts": new api.ApiError("no such route", 404),
      "/build/app/harnesses": { harnesses: [] },
    };
    fetchMock.mockImplementation(async () => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    await screen.findByTestId("harness-empty");
    const input = screen.getByTestId("harness-input") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "fix add" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    push("council_review", { state: "reading", reviewer: "Codex", count: 2 });
    expect(await screen.findByTestId("council-reviewing")).toHaveTextContent(
      "Codex, the reviewer, is reading the 2 attempts that passed, side by side.",
    );
    push("council_review", { state: "done", reviewer: "Codex" });
    await waitFor(() => expect(screen.queryByTestId("council-reviewing")).toBeNull());
    ctl.close();
  });

  it("words for one attempt and for no name", () => {
    expect(councilReadingWords(decodeCouncilReading({ state: "reading", count: 1 })!)).toBe(
      "The reviewer is reading the attempt that passed.",
    );
    expect(decodeCouncilReading({ state: "done" })).toBeNull();
    expect(decodeCouncilReading("junk")).toBeNull();
  });
});
