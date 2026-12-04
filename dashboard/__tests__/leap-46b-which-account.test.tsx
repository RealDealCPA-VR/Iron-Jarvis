/**
 * Next leaps 46-b (R3.31): before a long task, which account will run out.
 *
 * Where the start is seen, the daemon's one sentence is shown un-folded:
 * - Coding sessions › Tonight: a task that started on another account of its
 *   group says so on its row; a task HELD because its account would run out
 *   says why and offers the owner's two presses, Start anyway and Wait for
 *   the reset (lib/nightShift, components/harness/TonightList). The row says
 *   what happens with no answer (it starts by itself when a read shows room,
 *   or after the reset unless a read then still finds it short), and what an
 *   answer changes: the words of the daemon's twin, held_words (review).
 * - A coding session: the first message's line says which account it starts
 *   on, and why (lib/buildAccounts decodeForecastLine, HarnessMessageRow).
 * A row or a line with nothing to say shows nothing; an older Iron Jarvis
 * that sends no field reads as nothing to say.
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
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const hit = method === "GET" ? api.gets[path] : undefined;
    if (hit === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(hit ?? {});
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
vi.mock("@/lib/useModels", () => ({
  useModels: () => ({ models: [], usable: [], data: { models: [] }, loading: false, error: null, reload: () => {} }),
}));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));

import { AssignmentRow, forecastPresses, rowForecast } from "@/components/agents/AgentInbox";
import { AllowanceMeter } from "@/components/agents/RosterStrip";
import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { TonightList } from "@/components/harness/TonightList";
import { decodeForecastLine } from "@/lib/buildAccounts";
import { decodeMessage } from "@/lib/buildSessions";
import { allowancePaceWords, ordinalDay } from "@/lib/format";
import { localTime } from "@/lib/ironProxy";
import type { AgentAllowance, Assignment } from "@/lib/types";
import {
  START_ANYWAY,
  WAIT_FOR_RESET,
  asksForecast,
  asksWait,
  decodeForecast,
  decodeTask,
  forecastWords,
} from "@/lib/nightShift";

const HELD_WORDS =
  "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). " +
  "Account A has 25% left (measured 3 minutes ago), so it will likely run out about halfway. It resets at 3:40 PM.";
const MOVED_WORDS =
  "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). " +
  "Account A has 25% left (measured 3 minutes ago). Starting on Account B.";
const RESET = "2030-01-01T20:40:00Z";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    folder: "C:\\code\\website",
    words: `Task ${id}`,
    provider: "",
    model: "",
    team: false,
    try_on: [],
    position: 1,
    state: "queued",
    thread_id: "",
    turn_id: "",
    branch: "",
    notes: [],
    created_at: "2026-11-25T15:00:00Z",
    updated_at: "2026-11-25T15:00:00Z",
    started_at: null,
    ended_at: null,
    ...over,
  };
}

function listOf(tasks: unknown[]) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: true, words: "On until 7:00 AM.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
  };
}

const HELD = { words: HELD_WORDS, held: true, moved: false, account: "acct-a", account_name: "Account A", resets_at: RESET };
/** 46-b review: what a held row says happens with nobody's answer: what the
 *  night pass does (providers/forecast.decide_queued), never "waits for your
 *  press". The daemon's twin (held_words) says the same words. */
const NO_ANSWER = (at: string) =>
  `It starts by itself when a read shows room, or after Account A's reset at ${at} unless a read then still finds it short.`;

beforeEach(() => {
  api.gets = { "/build/night": listOf([]) };
  api.calls = [];
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Tonight: which account a task starts on", () => {
  it("a held task says why, un-folded, and offers the owner's two presses", async () => {
    api.gets["/build/night"] = listOf([task("h1", { forecast: HELD }), task("t2")]);
    render(<TonightList folders={["C:\\code\\website"]} onOpenSession={vi.fn()} />);
    const line = await screen.findByTestId("tonight-forecast-h1");
    // Review: the row says what happens if nobody answers, not only why.
    expect(line.textContent).toBe(`${HELD_WORDS} ${NO_ANSWER(localTime(RESET))}`);
    expect(line.closest("details")).toBeNull();
    const row = screen.getByTestId("tonight-task-h1");
    expect(within(row).getByTestId("tonight-start-anyway-h1").textContent).toBe(START_ANYWAY);
    expect(within(row).getByTestId("tonight-wait-reset-h1").textContent).toBe(WAIT_FOR_RESET);
    // A task with nothing to say shows nothing.
    expect(screen.queryByTestId("tonight-forecast-t2")).toBeNull();
    expect(screen.queryByTestId("tonight-start-anyway-t2")).toBeNull();
    fireEvent.click(within(row).getByTestId("tonight-wait-reset-h1"));
    await waitFor(() =>
      expect(api.calls).toContainEqual({ method: "POST", path: "/build/night/h1/forecast", body: { choice: "wait" } }),
    );
    fireEvent.click(within(row).getByTestId("tonight-start-anyway-h1"));
    await waitFor(() =>
      expect(api.calls).toContainEqual({ method: "POST", path: "/build/night/h1/forecast", body: { choice: "anyway" } }),
    );
  });

  it("after Wait for the reset the row says it starts by itself, and the presses go", async () => {
    api.gets["/build/night"] = listOf([task("h1", { forecast: { ...HELD, choice: "wait" } })]);
    render(<TonightList folders={["C:\\code\\website"]} onOpenSession={vi.fn()} />);
    const line = await screen.findByTestId("tonight-forecast-h1");
    expect(line.textContent).toBe(
      `${HELD_WORDS} You chose Wait for the reset: it starts by itself after Account A's reset at ${localTime(RESET)}, or sooner when a read shows room.`,
    );
    expect(screen.queryByTestId("tonight-start-anyway-h1")).toBeNull();
    expect(screen.queryByTestId("tonight-wait-reset-h1")).toBeNull();
  });

  it("with no reset time known only Start anyway is offered (review: nothing to wait for)", async () => {
    const noReset = { ...HELD, resets_at: undefined };
    api.gets["/build/night"] = listOf([task("h2", { forecast: noReset })]);
    render(<TonightList folders={["C:\\code\\website"]} onOpenSession={vi.fn()} />);
    expect((await screen.findByTestId("tonight-forecast-h2")).textContent).toBe(
      `${HELD_WORDS} Waits for your Start anyway, or for a new read that shows room.`,
    );
    expect(screen.getByTestId("tonight-start-anyway-h2").textContent).toBe(START_ANYWAY);
    expect(screen.queryByTestId("tonight-wait-reset-h2")).toBeNull();
    const decoded = decodeTask(task("h2", { forecast: noReset }))!;
    expect(asksForecast(decoded)).toBe(true);
    expect(asksWait(decoded)).toBe(false);
    expect(asksWait(decodeTask(task("h1", { forecast: HELD }))!)).toBe(true);
  });

  it("a task that started on another account of its group says so, with no presses", async () => {
    api.gets["/build/night"] = listOf([
      task("m1", { state: "running", thread_id: "s1", forecast: { words: MOVED_WORDS, moved: true, to: "acct-b", to_name: "Account B" } }),
    ]);
    render(<TonightList folders={["C:\\code\\website"]} onOpenSession={vi.fn()} />);
    expect((await screen.findByTestId("tonight-forecast-m1")).textContent).toBe(MOVED_WORDS);
    expect(screen.queryByTestId("tonight-start-anyway-m1")).toBeNull();
  });

  it("decodes only what the daemon keeps, and an older Iron Jarvis reads as nothing to say", () => {
    expect(decodeTask(task("o1"))?.forecast).toBeNull();
    expect(decodeForecast({ held: true })).toBeNull();
    expect(decodeForecast({ ...HELD, choice: "later", junk: 1 })).toEqual({
      words: HELD_WORDS,
      held: true,
      moved: false,
      choice: "",
      accountName: "Account A",
      toName: "",
      resetsAt: RESET,
    });
    expect(decodeForecast({ ...HELD, held: "yes" })?.held).toBe(false);
    const held = decodeTask(task("h1", { forecast: HELD }))!;
    expect(asksForecast(held)).toBe(true);
    // Only a queued task asks.
    expect(asksForecast({ ...held, state: "running" })).toBe(false);
    expect(forecastWords(null)).toBe("");
    expect(forecastWords({ ...held.forecast!, choice: "anyway" })).toBe(
      `${HELD_WORDS} Starts on its account at the next chance (you chose Start anyway).`,
    );
    // A task that is not held says only the daemon's sentence.
    expect(forecastWords({ ...held.forecast!, held: false })).toBe(HELD_WORDS);
  });
});

/* ------------------------------------------- an agent's queued task (inbox) */

function queued(id: string, over: Partial<Assignment> = {}): Assignment {
  return {
    id,
    project_id: null,
    assignee: "custom:writer",
    task: "Write the summary",
    title: "Write the summary",
    priority: 0,
    status: "queued",
    source: "user",
    reason: "",
    payload: {},
    idempotency_key: null,
    coalesced_count: 0,
    attempts: 0,
    failure_count: 0,
    blocked_reason: null,
    held_reason: null,
    depth: 0,
    session_id: null,
    last_error: null,
    created_at: "2026-12-03T15:00:00Z",
    claimed_at: null,
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-03T15:00:00Z",
    ...over,
  };
}

describe("an agent's inbox: a queued task held for its account", () => {
  const HELD_REASON = `${HELD_WORDS} ${NO_ANSWER("3:40 PM")}`;

  it("says why on its row and offers the owner's two presses", async () => {
    const onChanged = vi.fn();
    render(
      <ul>
        <AssignmentRow assignment={queued("q1", { held_reason: HELD_REASON, forecast: HELD })} onChanged={onChanged} />
      </ul>,
    );
    expect(screen.getByTestId("inbox-held-q1").textContent).toBe(`held: ${HELD_REASON}`);
    expect(screen.getByTestId("inbox-start-anyway-q1").textContent).toBe(START_ANYWAY);
    expect(screen.getByTestId("inbox-wait-reset-q1").textContent).toBe(WAIT_FOR_RESET);
    fireEvent.click(screen.getByTestId("inbox-wait-reset-q1"));
    await waitFor(() =>
      expect(api.calls).toContainEqual({ method: "POST", path: "/assignments/q1/forecast", body: { choice: "wait" } }),
    );
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId("inbox-start-anyway-q1"));
    await waitFor(() =>
      expect(api.calls).toContainEqual({ method: "POST", path: "/assignments/q1/forecast", body: { choice: "anyway" } }),
    );
  });

  it("offers Wait for the reset only when the reset time is known, and nothing once answered", () => {
    expect(forecastPresses(queued("q2", { forecast: { ...HELD, resets_at: undefined } }))).toEqual({ anyway: true, wait: false });
    expect(forecastPresses(queued("q3", { forecast: { ...HELD, choice: "anyway" } }))).toEqual({ anyway: false, wait: false });
    expect(forecastPresses(queued("q4", { status: "running", forecast: HELD }))).toEqual({ anyway: false, wait: false });
    // An older Iron Jarvis sends no field: nothing to say, no presses.
    expect(rowForecast(queued("q5"))).toBeNull();
    expect(forecastPresses(queued("q5"))).toEqual({ anyway: false, wait: false });
  });

  it("a task that started on another account of its group says so on its row", () => {
    const moved = { words: MOVED_WORDS, held: false, moved: true, to_name: "Account B" };
    render(
      <ul>
        <AssignmentRow assignment={queued("r1", { status: "running", forecast: moved })} onChanged={() => {}} />
      </ul>,
    );
    expect(screen.getByTestId("inbox-forecast-r1").textContent).toBe(MOVED_WORDS);
    expect(screen.queryByTestId("inbox-start-anyway-r1")).toBeNull();
  });
});

/* ------------------------------------------------------ a coding session */

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

function view(messages: unknown[]) {
  return {
    id: "s1",
    title: "Write the report",
    updated_at: "2026-10-22T10:00:00",
    running: false,
    waiting: false,
    archived: false,
    folder: "C:\\work\\shop",
    folder_name: "shop",
    is_project: false,
    project_id: null,
    mode: "act",
    plan: null,
    setup: { provider: "claude-cli", account: "spare", account_name: "Spare" },
    messages,
    session_id: "build:s1",
    queued: [],
    turn_id: "",
    account: null,
    account_vendor: "claude",
    account_limit: null,
    account_wait: null,
  };
}

describe("a coding session: the first line says which account it starts on", () => {
  const SESSION_WORDS =
    "This task needs about 40% of a 5-hour window (estimated from the last 3 replies in this folder). " +
    "TSI has 25% left (measured 3 minutes ago). Starting on Spare.";

  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 200 })));
  });

  it("shows the sentence under the first message, once", async () => {
    api.gets["/build/sessions/s1"] = view([
      {
        role: "user",
        content: "Write the report",
        turnId: "t1",
        forecast: { words: SESSION_WORDS, from: "work", fromName: "TSI", to: "spare", toName: "Spare", group: "Work" },
      },
      { role: "assistant", content: "Finished the report.", turnId: "t1" },
      { role: "user", content: "And the summary", turnId: "t2" },
      { role: "assistant", content: "Done.", turnId: "t2" },
    ]);
    api.gets["/build/accounts"] = { claude: [], codex: [], iron_proxy: { enabled: true, running: true } };
    render(<HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />);
    expect(await screen.findByText("Finished the report.")).toBeInTheDocument();
    const lines = screen.getAllByTestId("harness-forecast-line");
    expect(lines).toHaveLength(1);
    expect(lines[0].textContent).toBe(SESSION_WORDS);
  });

  it("the line survives the message whitelist, and junk says nothing", () => {
    const m = decodeMessage({ role: "user", content: "x", forecast: { words: SESSION_WORDS }, junk: 1 });
    expect(decodeForecastLine(m?.forecast)).toBe(SESSION_WORDS);
    expect(decodeForecastLine(undefined)).toBe("");
    expect(decodeForecastLine({ words: 7 })).toBe("");
    expect(decodeForecastLine(["words"])).toBe("");
  });
});

/* ---------------------------------------------------- an agent's card */

describe("an agent's card: when its allowance runs out at this rate", () => {
  const allowance = (over: Partial<AgentAllowance> = {}): AgentAllowance => ({
    month: "2026-12",
    tokens: 1000,
    usd: 0,
    spent_tokens: 500,
    spent_usd: 0,
    runs: 5,
    pct: 50,
    left_tokens: 500,
    left_usd: null,
    status: "ok",
    runs_out_day: 20,
    ...over,
  });

  it("says the day under the meter, and nothing when the daemon has nothing to say", () => {
    const { rerender } = render(<AllowanceMeter allowance={allowance()} bare="Writer" testId="am" />);
    expect(screen.getByTestId("am-pace").textContent).toBe(
      "At this rate it uses its allowance about the 20th (estimated from this month so far).",
    );
    rerender(<AllowanceMeter allowance={allowance({ runs_out_day: null })} bare="Writer" testId="am" />);
    expect(screen.queryByTestId("am-pace")).toBeNull();
    // An older Iron Jarvis sends no field.
    const older = allowance();
    delete older.runs_out_day;
    rerender(<AllowanceMeter allowance={older} bare="Writer" testId="am" />);
    expect(screen.queryByTestId("am-pace")).toBeNull();
  });

  it("the words: ordinals, junk and a used-up month say nothing", () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 31].map(ordinalDay)).toEqual([
      "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "31st",
    ]);
    expect(allowancePaceWords(allowance({ runs_out_day: 0 }))).toBe("");
    expect(allowancePaceWords(allowance({ runs_out_day: 2.5 }))).toBe("");
    expect(allowancePaceWords(allowance({ status: "exhausted" }))).toBe("");
    expect(allowancePaceWords(null)).toBe("");
  });
});
