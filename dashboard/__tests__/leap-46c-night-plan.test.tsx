/**
 * Next leaps 46-c (R5.39): the night planned across your accounts and local models.
 *
 * Coding sessions › Tonight shows tonight's plan before the window opens:
 * the daemon's one line ("3 tasks on Account A, 2 on Account B, 1 on the
 * local model …, 1 waits for Account A's reset at 3:40 PM.") and what it is
 * read from (measured, estimated); a queued row the plan moves, puts on a
 * local model or holds says the daemon's sentence, un-folded, unless the row
 * already says something of its own. "Any model" is a runs-on choice of its
 * own (D-46.2): never sent beside a model, an account, the team or the
 * council. An older Iron Jarvis that sends no plan shows none.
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
    return Promise.resolve(hit ?? { id: "new", state: "queued" });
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
vi.mock("@/lib/useModels", () => {
  const usable = [{ provider: "claude-cli", model: "claude-opus-4-8", label: "Opus 4.8", available: true }];
  return { useModels: () => ({ models: usable, usable, data: { models: usable }, loading: false, error: null, reload: () => {} }) };
});

import { ANY_MODEL_LINE, PLAN_LEAD, TonightList } from "@/components/harness/TonightList";
import { ANY_MODEL_WORDS, PLAN_FROM_WORDS, decodeList, decodePlan, decodeTask } from "@/lib/nightShift";

const PLAN_WORDS =
  "3 tasks on Account A, 2 on Account B, 1 on the local model qwen3-coder:30b on this PC, " +
  "1 waits for Account A's reset at 3:40 PM.";
const MOVED =
  "This task needs about 16% of a 5-hour window (estimated from the last 3 night tasks in this folder). " +
  "Account A has 50% left (measured 3 minutes ago), and tonight's tasks before it need about 48% of it. " +
  "Starting on Account B.";
const LOCAL =
  "This task needs about 16% of a 5-hour window (estimated from the last 3 night tasks in this folder). " +
  "Account A has 50% left (measured 3 minutes ago), and tonight's tasks before it need about 48% of it. " +
  "Starting on the local model qwen3-coder:30b on this PC, as this task may run on any model.";
const HELD_WORDS = "Held: its own words.";

function task(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    folder: "/work/site",
    words: `Task ${id}`,
    provider: "",
    model: "",
    team: false,
    try_on: [],
    state: "queued",
    thread_id: "",
    branch: "",
    notes: [],
    started_at: null,
    ended_at: null,
    ...over,
  };
}

function listOf(tasks: unknown[], plan: unknown = undefined) {
  return {
    tasks,
    window: { start: "23:00", end: "07:00", open: false, words: "Starts at 11:00 PM tonight.", next_start: null },
    limits: { at_once: 2, task_minutes: 90, card_wait_minutes: 15 },
    emergency_stop: false,
    ...(plan === undefined ? {} : { plan }),
  };
}

const PLAN = {
  words: PLAN_WORDS,
  tasks: {
    q4: { place: "account", where: "Account B", words: MOVED },
    q6: { place: "local", where: "the local model qwen3-coder:30b on this PC", words: LOCAL },
    q7: { place: "wait", where: "Account A", words: "waits" },
  },
};

beforeEach(() => {
  api.gets = { "/build/night": listOf([]) };
  api.calls = [];
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Tonight's plan", () => {
  it("shows the plan's line before the window opens, and each placed row's sentence un-folded", async () => {
    api.gets["/build/night"] = listOf(
      [task("q1"), task("q4"), task("q6", { any_model: true }), task("q7", { forecast: { words: HELD_WORDS, held: true } })],
      PLAN,
    );
    render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
    const plan = await screen.findByTestId("tonight-plan");
    expect(plan.textContent).toBe(`${PLAN_LEAD} ${PLAN_WORDS}${PLAN_FROM_WORDS}`);
    expect(plan.closest("details")).toBeNull();
    expect(screen.getByTestId("tonight-plan-q4").textContent).toBe(MOVED);
    expect(screen.getByTestId("tonight-plan-q6").textContent).toBe(LOCAL);
    // A row the plan leaves as it is set says nothing more.
    expect(screen.queryByTestId("tonight-plan-q1")).toBeNull();
    // A held row keeps its own words (and its presses), never the plan's.
    expect(screen.queryByTestId("tonight-plan-q7")).toBeNull();
    expect(screen.getByTestId("tonight-forecast-q7").textContent).toMatch(/^Held: its own words\./);
    // The "Any model" task says so where it says how it runs.
    expect(within(screen.getByTestId("tonight-task-q6")).getByText(new RegExp(ANY_MODEL_WORDS))).toBeTruthy();
    // Long words wrap at 390 px (never cut).
    expect(plan.querySelector("p")!.className).toContain("break-words");
    expect(screen.getByTestId("tonight-plan-q4").className).toContain("break-words");
  });

  it("an older Iron Jarvis, or nothing known, shows no plan", async () => {
    api.gets["/build/night"] = listOf([task("q1")]);
    render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-task-q1");
    expect(screen.queryByTestId("tonight-plan")).toBeNull();
    expect(decodeList(listOf([task("q1")], null)).plan).toBeNull();
    expect(decodeList(listOf([task("q1")])).plan).toBeNull();
  });

  it("decodes only the places the daemon says", () => {
    const got = decodePlan({ words: PLAN_WORDS, tasks: { a: { place: "moon", words: "x" }, b: { place: "wait", words: "" },
      c: { place: "local", where: "here", words: "said" }, d: "junk" } });
    expect(got).toEqual({ words: PLAN_WORDS, tasks: { c: { place: "local", where: "here", words: "said" } } });
    expect(decodePlan({ words: "  " })).toBeNull();
    expect(decodeTask(task("o1"))?.anyModel).toBe(false);
    expect(decodeTask(task("o1", { any_model: true }))?.anyModel).toBe(true);
  });
});

describe("Any model", () => {
  it("is a runs-on choice of its own: said, and sent alone", async () => {
    render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-empty");
    fireEvent.click(screen.getByTestId("tonight-add"));
    fireEvent.change(screen.getByTestId("tonight-words"), { target: { value: "Tidy the site" } });
    const how = screen.getByTestId("tonight-how") as HTMLSelectElement;
    expect(Array.from(how.options).map((o) => o.textContent)).toContain(ANY_MODEL_WORDS);
    expect(screen.queryByTestId("tonight-any-model")).toBeNull();
    fireEvent.change(how, { target: { value: "any" } });
    expect(screen.getByTestId("tonight-any-model").textContent).toBe(ANY_MODEL_LINE);
    fireEvent.click(screen.getByTestId("tonight-submit"));
    await waitFor(() => expect(api.calls.some((c) => c.method === "POST" && c.path === "/build/night")).toBe(true));
    expect(api.calls.find((c) => c.method === "POST" && c.path === "/build/night")!.body).toEqual({
      folder: "/work/site", words: "Tidy the site", provider: "", model: "", team: false, try_on: [], any_model: true,
    });
  });

  it("a new task on a model sends no Any model at all; an edit away from it sends false", async () => {
    api.gets["/build/night"] = listOf([task("q1", { any_model: true })]);
    render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-task-q1");
    fireEvent.click(screen.getByTestId("tonight-edit-q1"));
    const how = screen.getByTestId("tonight-how") as HTMLSelectElement;
    expect(how.value).toBe("any");
    fireEvent.change(how, { target: { value: "model:claude-cli::claude-opus-4-8" } });
    fireEvent.click(screen.getByTestId("tonight-submit"));
    await waitFor(() => expect(api.calls.some((c) => c.method === "PATCH")).toBe(true));
    const body = api.calls.find((c) => c.method === "PATCH")!.body as Record<string, unknown>;
    expect(body.any_model).toBe(false);
    expect(body.model).toBe("claude-opus-4-8");
    cleanup();
    api.calls = [];
    api.gets["/build/night"] = listOf([]);
    render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
    await screen.findByTestId("tonight-empty");
    fireEvent.click(screen.getByTestId("tonight-add"));
    fireEvent.change(screen.getByTestId("tonight-words"), { target: { value: "Fix it" } });
    fireEvent.change(screen.getByTestId("tonight-how"), { target: { value: "model:claude-cli::claude-opus-4-8" } });
    fireEvent.click(screen.getByTestId("tonight-submit"));
    await waitFor(() => expect(api.calls.some((c) => c.method === "POST" && c.path === "/build/night")).toBe(true));
    expect("any_model" in (api.calls.find((c) => c.method === "POST")!.body as object)).toBe(false);
  });

  it("an edit away from a model clears the account the form no longer shows", async () => {
    // 46-c review: the account choice shows only beside a model, so an edit
    // to Any model, your default model, the team or the council sends
    // account "" (never a hidden account kept, nor refused beside Any model).
    for (const choice of ["any", "default", "team", "try"]) {
      cleanup();
      api.calls = [];
      api.gets["/build/night"] = listOf([
        task("q1", { provider: "claude-cli", model: "claude-opus-4-8", account: "acct-a" }),
      ]);
      render(<TonightList folders={["/work/site"]} onOpenSession={vi.fn()} />);
      await screen.findByTestId("tonight-task-q1");
      fireEvent.click(screen.getByTestId("tonight-edit-q1"));
      const how = screen.getByTestId("tonight-how") as HTMLSelectElement;
      expect(how.value).toBe("model:claude-cli::claude-opus-4-8");
      expect(screen.queryByTestId("tonight-account")).not.toBeNull();
      fireEvent.change(how, { target: { value: choice } });
      expect(screen.queryByTestId("tonight-account")).toBeNull();
      fireEvent.click(screen.getByTestId("tonight-submit"));
      await waitFor(() => expect(api.calls.some((c) => c.method === "PATCH")).toBe(true));
      const body = api.calls.find((c) => c.method === "PATCH")!.body as Record<string, unknown>;
      expect([choice, body]).toEqual([choice, expect.objectContaining({ account: "" })]);
      expect(body.any_model).toBe(choice === "any");
      expect(body.model).toBe("");
      expect(body.team).toBe(choice === "team");
    }
  });
});
