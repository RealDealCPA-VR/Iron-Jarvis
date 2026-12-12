/**
 * Leap 08-a — a goal has an owner, finishes itself, and stops at its budget.
 *
 * What carries weight here (the daemon's half is pinned by
 * tests/test_leap08a_*.py):
 *
 *  - the chat's goal card has the two new lines: "Who works on it" (Iron
 *    Jarvis, or one of YOUR agents — never a supervisor-based or paused one,
 *    which the daemon would refuse) and "Done when"; Create sends
 *    `agent_name` and `done_when` and NO verifier (the daemon decides who
 *    checks it, D-08.1), and after Create the card says the daemon's own
 *    words on who decides it is done ("Only you can mark this done.");
 *  - the Autonomy card says who works on it, what done means, who decides,
 *    and the checker's part of the spend, counted against the budget;
 *  - a goal paused AT ITS BUDGET says "Budget reached: … Add more?" with one
 *    press, Add budget (PATCH /goals/{id}, the goal's other bounds kept); a
 *    goal the user paused says nothing of the kind;
 *  - the Overview strip shows a goal paused at its budget (it paused itself,
 *    not by your hand) and the bell's one row opens Autonomy.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    calls: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    patches: [] as { path: string; body: unknown }[],
    responses: {} as Record<string, unknown>,
    postResponses: {} as Record<string, unknown>,
    patchError: null as unknown,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  wsUrl: (p: string) => `ws://api.test${p}`,
  api: (path: string) => {
    api.calls.push(path);
    return Promise.resolve({});
  },
  get: (path: string) => {
    api.calls.push(path);
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    const r = api.postResponses[path];
    if (r instanceof api.FakeApiError) return Promise.reject(r);
    return Promise.resolve(r ?? { goal: {} });
  },
  patch: (path: string, body?: unknown) => {
    api.patches.push({ path, body });
    if (api.patchError) return Promise.reject(api.patchError);
    return Promise.resolve({ goal: {} });
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

import AutonomyPage from "@/app/autonomy/page";
import { GoalBudgetAdd, suggestedBudget } from "@/components/GoalBudgetAdd";
import { GoalMarkDone, MARKED_DONE_SAID, MARK_DONE_LABEL, offersMarkDone } from "@/components/GoalMarkDone";
import {
  GoalsStrip,
  budgetPause,
  checkerCost,
  whoWorksOnIt,
  type GoalRecord,
  type GoalState,
} from "@/components/GoalsStrip";
import { toActivity } from "@/components/NotificationBell";
import { GOAL_DONE_WHEN_NOTE, GoalBirth, goalAgents } from "@/components/chat/GoalContractCard";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  api.calls.length = 0;
  api.posts.length = 0;
  api.patches.length = 0;
  api.patchError = null;
  for (const k of Object.keys(api.responses)) delete api.responses[k];
  for (const k of Object.keys(api.postResponses)) delete api.postResponses[k];
});

const PAUSED_WORDS = "Budget reached: $5.00 of $5.00. Add more?";

function goal(over: Partial<GoalRecord> & { id: string; name: string; state: GoalState }): GoalRecord {
  return {
    contract_text: "Get every supplier quote in.",
    schedule: "0 9 * * *",
    budget: { max_dollars: 5 },
    spent: { tokens: 1200, dollars: 0.41, wallclock_s: 60, iterations: 3 },
    last_run_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    project_id: null,
    verifier: { kind: "manual", checks: [] },
    ...over,
  };
}

function openCard() {
  render(<GoalBirth userText="every morning chase the supplier quotes" toolsUsed={[]} />);
  fireEvent.click(screen.getByRole("button", { name: /keep doing this\? → make it a goal/i }));
  return screen.getByTestId("goal-contract-card");
}

/* ------------------------------------------------------------- the card */
describe("the chat's goal card: Who works on it and Done when", () => {
  it("offers Iron Jarvis and your own agents, never a supervisor-based or paused one", async () => {
    expect(
      goalAgents([
        { name: "remy", base_type: "builder" },
        { name: "boss", base_type: "supervisor" },
        { name: "sleepy", base_type: "builder", paused: { reason: "day off" } },
        { name: "  ", base_type: "builder" },
        { name: "remy", base_type: "builder" },
      ]),
    ).toEqual(["remy"]);
    api.responses["/agents"] = {
      dynamic: [
        { name: "remy", base_type: "builder" },
        { name: "boss", base_type: "supervisor" },
      ],
    };
    openCard();
    const who = screen.getByLabelText("Who works on it") as HTMLSelectElement;
    // Leap 08-d: the team is offered too, after Iron Jarvis.
    await waitFor(() =>
      expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual(["Iron Jarvis", "The team", "remy"]),
    );
    expect(who.value).toBe("");
    expect(screen.getByLabelText("Done when")).toHaveValue("");
    // Who decides it is done is said BEFORE Create (D-08.1).
    expect(screen.getByTestId("goal-done-when-note").textContent).toContain(GOAL_DONE_WHEN_NOTE);
    expect(GOAL_DONE_WHEN_NOTE).toContain("counted in the budget");
    expect(GOAL_DONE_WHEN_NOTE).toContain("only you can mark it done");
  });

  it("Create sends the agent and Done when, NO verifier, and then says who decides", async () => {
    api.responses["/agents"] = { dynamic: [{ name: "remy", base_type: "builder" }] };
    api.postResponses["/goals"] = {
      goal: {
        reports_to: null,
        checker_words:
          "Jarvis checks it after each try: its report says “all quotes in”, then a second model tries to prove it is not done (one small model call per try, counted in the budget).",
      },
    };
    openCard();
    const who = screen.getByLabelText("Who works on it") as HTMLSelectElement;
    await waitFor(() => expect(within(who).getAllByRole("option")).toHaveLength(3));
    fireEvent.change(who, { target: { value: "remy" } });
    fireEvent.change(screen.getByLabelText("Done when"), { target: { value: 'it says "all quotes in"' } });
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));
    await waitFor(() => expect(api.posts.length).toBe(1));
    const body = api.posts[0].body as Record<string, unknown>;
    expect(body.agent_name).toBe("remy");
    expect(body.done_when).toBe('it says "all quotes in"');
    expect("verifier" in body).toBe(false);
    const said = await screen.findByTestId("goal-checker-words");
    expect(said.textContent).toContain("a second model tries to prove it is not done");
  });

  it("with no agent picked, no agent is sent, and the daemon's 'Only you' is shown", async () => {
    api.postResponses["/goals"] = { goal: { checker_words: "Only you can mark this done." } };
    openCard();
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));
    await waitFor(() => expect(api.posts.length).toBe(1));
    const body = api.posts[0].body as Record<string, unknown>;
    expect("agent_name" in body).toBe(false);
    expect(body.done_when).toBe("");
    expect((await screen.findByTestId("goal-checker-words")).textContent).toBe("Only you can mark this done.");
  });
});

/* ------------------------------------------------- words on a goal card */
describe("the card's words", () => {
  it("who works on it, the checker's part of the spend, and the budget pause", () => {
    expect(whoWorksOnIt({ agent_name: "remy" })).toBe("remy");
    expect(whoWorksOnIt({ agent_name: "" })).toBe("Iron Jarvis");
    expect(whoWorksOnIt({})).toBe("Iron Jarvis");
    expect(
      checkerCost({ spent: { dollars: 0.41, checker_dollars: 0.03, checker_calls: 4 } }),
    ).toBe("Checker: $0.03 of the $0.41 used, 4 checks");
    expect(
      checkerCost({ spent: { tokens: 12000, checker_tokens: 1100, checker_calls: 1 } }),
    ).toBe("Checker: 1.1k of the 12k tokens used, 1 check");
    expect(checkerCost({ spent: { dollars: 0.41 } })).toBeNull();
    expect(budgetPause({ state: "paused", paused_reason: PAUSED_WORDS })).toBe(PAUSED_WORDS);
    expect(budgetPause({ state: "paused", paused_reason: null })).toBeNull();
    expect(budgetPause({ state: "active", paused_reason: PAUSED_WORDS })).toBeNull();
  });
});

/* ------------------------------------------------------------- Add budget */
describe("Add budget, on a goal paused at its budget", () => {
  const paused = goal({
    id: "g1",
    name: "quotes",
    state: "paused",
    paused_reason: PAUSED_WORDS,
    budget: { max_dollars: 5, max_tokens: 900000 },
    spent: { dollars: 5, tokens: 1000 },
  });

  it("says the sentence, offers twice the budget, and PATCHes it keeping the other bounds", async () => {
    const changed = vi.fn();
    expect(suggestedBudget(paused)).toBe(10);
    render(<GoalBudgetAdd goal={paused} onChanged={changed} />);
    const box = screen.getByTestId("goal-budget-paused-g1");
    expect(box.textContent).toContain(PAUSED_WORDS);
    expect(screen.getByLabelText("Budget in all, in dollars")).toHaveValue("10");
    fireEvent.change(screen.getByLabelText("Budget in all, in dollars"), { target: { value: "12.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Add budget" }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(api.patches).toEqual([
      { path: "/goals/g1", body: { budget: { max_dollars: 12.5, max_tokens: 900000 } } },
    ]);
  });

  it("shows the daemon's refusal verbatim, and a zero budget cannot be sent", async () => {
    api.patchError = new api.FakeApiError(
      "That goal's budget was not changed: that budget is not more than this goal has already used ($5.00 of $5.00); give it more than that",
      400,
    );
    render(<GoalBudgetAdd goal={paused} />);
    fireEvent.click(screen.getByRole("button", { name: "Add budget" }));
    expect(await screen.findByText(/not more than this goal has already used/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Budget in all, in dollars"), { target: { value: "0" } });
    expect(screen.getByRole("button", { name: "Add budget" })).toBeDisabled();
  });

  it("is not there for a goal the user paused", () => {
    const { container } = render(
      <GoalBudgetAdd goal={goal({ id: "g2", name: "inbox", state: "paused", paused_reason: null })} />,
    );
    expect(container.firstChild).toBeNull();
  });
});

/* ----------------------------------------------------- the Autonomy page */
describe("the Autonomy page's goal card", () => {
  function prime(goals: GoalRecord[]) {
    api.responses["/goals/digest?hours=24"] = { digest: { goals: [], since: "2026-12-01T09:00:00Z" } };
    api.responses["/autonomy"] = {
      enabled: true, level: "suggest", dry_run: false, kill_switch: false, tick_seconds: 900,
      max_actions_per_day: 20, max_tokens_per_day: 200000, used_actions_24h: 0, used_tokens_24h: 0,
      active_goals: 1, pending_proposals: 0,
    };
    api.responses["/autonomy/goals"] = { goals: [] };
    api.responses["/proposals?status=pending"] = { proposals: [] };
    api.responses["/autonomy/briefing"] = {
      text: "quiet", active_goals: 0, recent_actions: 0, pending_proposals: 0, pushed: null,
    };
    api.responses["/goals"] = { goals };
  }

  it("says who works on it, Done when, who decides, the checker's cost, and Add budget", async () => {
    prime([
      goal({
        id: "g_a",
        name: "quotes",
        state: "active",
        agent_name: "remy",
        done_when: 'it says "all quotes in"',
        verifier: { kind: "adversarial", checks: [{ summary_contains: ["all quotes in"] }] },
        checker_words: "Jarvis checks it after each try: its report says “all quotes in”, then a second model tries to prove it is not done (one small model call per try, counted in the budget).",
        spent: { dollars: 0.41, checker_dollars: 0.03, checker_calls: 4 },
      }),
      goal({ id: "g_p", name: "inbox", state: "paused", paused_reason: PAUSED_WORDS, spent: { dollars: 5 } }),
      // The loud judge-only label (G2) stays beside the sentence.
      goal({
        id: "g_j",
        name: "judged",
        state: "satisfied",
        verifier: { kind: "adversarial", checks: [], judged_note: "satisfied by model judgment — no deterministic checks" },
        checker_words: "After each try, a second model tries to prove it is not done (one small model call per try, counted in the budget).",
      }),
    ]);
    render(<AutonomyPage />);
    const lines = await screen.findByTestId("goal-lines-g_a");
    expect(lines.textContent).toContain("Who works on it: remy");
    expect(lines.textContent).toContain('Done when: it says "all quotes in"');
    expect(screen.getByTestId("goal-checker-g_a").textContent).toContain("counted in the budget");
    expect(screen.getByTestId("goal-checker-cost-g_a").textContent).toBe("Checker: $0.03 of the $0.41 used, 4 checks");
    // Review (G8): one phrasing of who decides: the sentence, not the old chip beside it.
    expect(screen.queryByTestId("verifier-g_a")).toBeNull();
    expect(screen.getByTestId("verifier-g_j").textContent).toBe(
      "adversarially verified — judge-only (no deterministic checks)",
    );
    expect(screen.getByTestId("goal-lines-g_p").textContent).toContain("Who works on it: Iron Jarvis");
    const pausedBox = screen.getByTestId("goal-budget-paused-g_p");
    expect(pausedBox.textContent).toContain(PAUSED_WORDS);
    expect(within(pausedBox).getByRole("button", { name: "Add budget" })).toBeInTheDocument();
    expect(screen.queryByTestId("goal-budget-paused-g_a")).toBeNull();
  });

  it("a goal paused AT ITS BUDGET has one answer, Add budget: no Resume beside it (review, G4)", async () => {
    prime([
      goal({ id: "g_p", name: "inbox", state: "paused", paused_reason: PAUSED_WORDS, spent: { dollars: 5 } }),
      goal({ id: "g_u", name: "resting", state: "paused", paused_reason: null }),
    ]);
    render(<AutonomyPage />);
    const budgeted = await screen.findByTestId("goal-card-g_p");
    expect(within(budgeted).getByRole("button", { name: "Add budget" })).toBeInTheDocument();
    expect(within(budgeted).queryByRole("button", { name: /resume/i })).toBeNull();
    // A goal you paused by hand keeps its Resume.
    const mine = screen.getByTestId("goal-card-g_u");
    expect(within(mine).getByRole("button", { name: /resume/i })).toBeInTheDocument();
  });
});

/* ------------------------------------------------------------- Mark done */
describe("Mark done, for a goal only you can finish (review)", () => {
  const only = goal({
    id: "g_m",
    name: "quotes",
    state: "active",
    can_mark_done: true,
    checker_words: "Only you can mark this done. Press Mark done on Autonomy, or say it is done in chat.",
  });

  it("is a real press: POST /goals/{id}/done, then Undo through the record of changes", async () => {
    api.postResponses["/goals/g_m/done"] = { goal: { id: "g_m", state: "satisfied" }, action_id: "act_9" };
    const changed = vi.fn();
    render(<GoalMarkDone goal={only} onChanged={changed} />);
    fireEvent.click(screen.getByRole("button", { name: MARK_DONE_LABEL }));
    const said = await screen.findByTestId("goal-marked-done-g_m");
    expect(said.textContent).toContain(MARKED_DONE_SAID);
    expect(api.posts.map((p) => p.path)).toEqual(["/goals/g_m/done"]);
    expect(changed).toHaveBeenCalledTimes(1);
    fireEvent.click(within(said).getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(api.posts.map((p) => p.path)).toEqual(["/goals/g_m/done", "/undo/act_9"]));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("button", { name: MARK_DONE_LABEL })).toBeInTheDocument();
  });

  it("shows the daemon's refusal verbatim", async () => {
    api.postResponses["/goals/g_m/done"] = new api.FakeApiError("a satisfied goal cannot be marked done", 409);
    render(<GoalMarkDone goal={only} />);
    fireEvent.click(screen.getByRole("button", { name: MARK_DONE_LABEL }));
    expect(await screen.findByText("a satisfied goal cannot be marked done")).toBeInTheDocument();
  });

  it("is never offered for a goal Jarvis checks, nor one already done", () => {
    expect(offersMarkDone({ can_mark_done: false })).toBe(false);
    expect(offersMarkDone({})).toBe(false);
    const { container } = render(
      <GoalMarkDone goal={goal({ id: "g_c", name: "checked", state: "active", can_mark_done: false })} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("sits on the Autonomy card of a goal only you can finish", async () => {
    api.responses["/goals/digest?hours=24"] = { digest: { goals: [], since: "2026-12-01T09:00:00Z" } };
    api.responses["/autonomy"] = {
      enabled: true, level: "suggest", dry_run: false, kill_switch: false, tick_seconds: 900,
      max_actions_per_day: 20, max_tokens_per_day: 200000, used_actions_24h: 0, used_tokens_24h: 0,
      active_goals: 1, pending_proposals: 0,
    };
    api.responses["/autonomy/goals"] = { goals: [] };
    api.responses["/proposals?status=pending"] = { proposals: [] };
    api.responses["/autonomy/briefing"] = {
      text: "quiet", active_goals: 0, recent_actions: 0, pending_proposals: 0, pushed: null,
    };
    api.responses["/goals"] = {
      goals: [only, goal({ id: "g_c", name: "checked", state: "active", can_mark_done: false })],
    };
    render(<AutonomyPage />);
    const card = await screen.findByTestId("goal-card-g_m");
    expect(within(card).getByRole("button", { name: MARK_DONE_LABEL })).toBeInTheDocument();
    expect(within(screen.getByTestId("goal-card-g_c")).queryByRole("button", { name: MARK_DONE_LABEL })).toBeNull();
  });
});

/* ------------------------------------------------- strip and bell */
describe("the Overview strip and the bell", () => {
  it("the strip shows a goal paused AT ITS BUDGET, warn first, and not one the user paused", async () => {
    api.responses["/goals"] = {
      goals: [
        goal({ id: "g_a", name: "Alpha", state: "active" }),
        goal({ id: "g_b", name: "Budgeted", state: "paused", paused_reason: PAUSED_WORDS }),
        goal({ id: "g_u", name: "Resting", state: "paused", paused_reason: null }),
      ],
    };
    render(<GoalsStrip />);
    const strip = await screen.findByTestId("goals-strip");
    const pills = within(strip).getAllByRole("link");
    expect(pills.map((p) => p.textContent)).toEqual([
      expect.stringContaining("Budgeted"),
      expect.stringContaining("Alpha"),
    ]);
    expect(pills[0]).toHaveAttribute("data-tone", "warn");
    expect(pills[0].textContent).toContain("Budget reached");
    expect(pills[0].getAttribute("title")).toContain(PAUSED_WORDS);
    expect(strip.textContent).not.toContain("Resting");
  });

  it("the bell's one row opens Autonomy and says the sentence", () => {
    const ev = (payload: Record<string, unknown>) => ({
      id: "e1", type: "goal.budget_reached", session_id: null, ts: "2026-12-01T09:00:00Z", payload,
    });
    const item = toActivity(ev({ goal_id: "g1", name: "quotes", words: PAUSED_WORDS }));
    expect(item).toMatchObject({
      href: "/autonomy",
      title: "Your goal quotes paused at its budget",
      body: `${PAUSED_WORDS} Add budget on Autonomy, or keep it paused.`,
      attention: true,
    });
    // A goal Local only work made comes with no name (H-1): none is shown.
    expect(toActivity(ev({ goal_id: "g1", name: "", words: PAUSED_WORDS }))?.title).toBe(
      "A goal paused at its budget",
    );
  });

  it("the bell reads the kind (a type added to toActivity is in the bell's list)", () => {
    const src = readFileSync(join(__dirname, "..", "components", "NotificationBell.tsx"), "utf-8");
    const list = src.slice(src.indexOf("export const BELL_ACTIVITY_TYPES"), src.indexOf("];", src.indexOf("export const BELL_ACTIVITY_TYPES")));
    expect(list).toContain('"goal.budget_reached"');
  });
});
