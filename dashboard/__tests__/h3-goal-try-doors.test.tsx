/**
 * H-3 (fix 2): a goal's list is worked only by the goal's own tries.
 *
 * Each try the GOAL starts checks its budget first, reads its list as it is
 * now and counts what it spends. Continue, Run again and "Re-run the N failed
 * items" on a try's run page worked that list outside the goal (uncounted, a
 * paused goal included). So, one rule for all three: they are not offered on
 * a goal's try, and ONE sentence says where its work goes on
 * (GOAL_TRY_DOORS_WORDS, the daemon's own refusal, VOCABULARY.md). Pinned:
 *
 *  - the sentence IS the daemon's (read from goal_list.py) and VOCABULARY's;
 *  - the run page of a goal's try: no Rerun, no follow-up box, no "Re-run the
 *    failed items" on its list, the sentence once, "Autonomy" a link; no
 *    redirect on its ask card (it would post a Continue);
 *  - H-3 review 3: its failed items are still OPENED again ("Open the N
 *    failed items again", the daemon's `failed_door`), which posts the reset
 *    only, never a Continue, and says the goal's next try takes them up;
 *  - a try a restart cut off: its card (the bell's and the run page's) offers
 *    Dismiss and the sentence, never Continue;
 *  - the board's card of a failed try: no Retry; of a try waiting for review:
 *    no Add context (it posts a Continue), the sentence instead;
 *  - every other run keeps all of them.
 *
 * Harness: the run page's (leap-08b-goal-try-words) mocks.
 */
import type { ReactNode } from "react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    responses: {} as Record<string, unknown>,
    postAnswers: {} as Record<string, unknown>,
    posts: [] as string[],
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  sseUrl: (p: string) => p,
  get: (p: string) => {
    const r = api.responses[p];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${p}`, 404));
    return Promise.resolve(r);
  },
  post: (p: string) => {
    api.posts.push(p);
    return Promise.resolve(api.postAnswers[p] ?? {});
  },
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));
vi.mock("@/lib/useApi", () => {
  const read = (p: string | null) => ({
    data: p ? api.responses[p] ?? null : null,
    error: null,
    loading: false,
    reload: () => {},
  });
  return { useApi: read, usePolledApi: read };
});
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: [], connected: true }) }));
vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({ enabled: false, supported: false, toggle: () => {}, speak: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useReviews", () => ({ useReviews: () => ({ reviews: {}, loading: false, reload: () => {} }) }));
vi.mock("@/lib/useDocumentVisible", () => ({ useDocumentVisible: () => true }));
vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, checking: false, health: null, refresh: () => {}, epoch: 0 }),
}));
vi.mock("@/components/NewSessionForm", () => ({ NewSessionForm: () => null, NEW_SESSION_TASK_ID: "new-task" }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {}, back: () => {}, replace: () => {}, refresh: () => {} }),
  useSearchParams: () => new URLSearchParams(""),
  usePathname: () => "/sessions",
}));
vi.mock("@/components/ReviewPanel", () => ({ ReviewPanel: () => null }));
vi.mock("@/components/TracesPanel", () => ({ TracesPanel: () => null }));
vi.mock("@/components/SessionFeedback", () => ({ SessionFeedback: () => null }));
vi.mock("@/components/TimeTravelFeed", () => ({ TimeTravelFeed: () => null }));
vi.mock("@/components/chat/DocPreview", () => ({ DocPreview: () => null, appLabelFor: () => "app" }));
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const MOTION_ONLY = new Set([
    "initial", "animate", "exit", "transition", "variants", "layout",
    "whileHover", "whileTap", "whileInView", "viewport",
  ]);
  const tagFor = (tag: string) => (props: Record<string, unknown>) => {
    const rest: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(props)) if (!MOTION_ONLY.has(k)) rest[k] = v;
    return createElement(tag, rest);
  };
  const cache = new Map<string, unknown>();
  return {
    // Mock contract (v1.250.0): every framer-motion mock exports `m`.
    get m() {
      return (this as unknown as { motion: unknown }).motion;
    },
    AnimatePresence: ({ children }: { children?: ReactNode }) => createElement(Fragment, null, children),
    motion: new Proxy({} as Record<string, unknown>, {
      get: (_t, tag) => {
        const key = String(tag);
        if (!cache.has(key)) cache.set(key, tagFor(key));
        return cache.get(key);
      },
    }),
  };
});

import { DndContext } from "@dnd-kit/core";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { InterruptedJobActions } from "@/components/InterruptedJobs";
import { KanbanActionsContext, SessionCard } from "@/components/kanban/SessionCard";
import { GOAL_TRY_DOORS_HREF, GOAL_TRY_DOORS_WORDS, isGoalTry } from "@/lib/goalTryWords";
import { openAgainLabel, openedAgainWords } from "@/components/sessions/WorklistPanel";
import type { SessionView } from "@/lib/types";

const readRepo = (rel: string) =>
  readFileSync(path.join(__dirname, "..", "..", rel), "utf8").replace(/\r\n/g, "\n");

const ID = "session_goal_try";

function run(origin: string | null, over: Record<string, unknown> = {}): SessionView {
  return {
    id: ID,
    task: "Chase every supplier quote.",
    agent_type: "builder",
    provider: "openai",
    model: "gpt-x",
    status: "completed",
    workspace_path: "C:/Users/me/Documents/Quotes",
    summary: "Asked two suppliers.",
    origin,
    created_at: "2026-12-01T09:00:00.000000",
    finished_at: "2026-12-01T09:02:05.000000",
    ...over,
  } as unknown as SessionView;
}

function fakeParams(id: string): Promise<{ id: string }> {
  const p = Promise.resolve({ id });
  Object.assign(p as object, { status: "fulfilled", value: { id } });
  return p;
}

function openRunPage(session: SessionView, board: string, failedDoor?: string, waitingOn?: unknown) {
  api.responses[`/sessions/${ID}`] = {
    session: waitingOn ? { ...session, status: "active", finished_at: null, waiting_on: waitingOn } : session,
    transcript: {
      runs: [{ id: "run_1", agent_type: "builder", state: "completed", steps: 2, parent_id: null, result: "done" }],
      tools: [],
    },
  };
  api.responses[`/worklist/${ID}`] = {
    board_id: board,
    summary: { board_id: board, total: 2, done: 1, failed: 1, pending: 0, doing: 0, remaining: 0, complete: false },
    items: [
      { id: "wl_b", key: "supplier B", status: "failed", label: "", note: "no reply", claimed_by: "", result_key: "", updated_at: "2026-12-01T09:01:00Z" },
    ],
    clipped: false,
    ...(failedDoor === undefined ? {} : { failed_door: failedDoor }),
  };
  return render(<SessionDetailPage params={fakeParams(ID)} />);
}

afterEach(() => {
  cleanup();
  api.responses = {};
  api.postAnswers = {};
  api.posts = [];
});

describe("one sentence, the daemon's own", () => {
  it("is goal_list.GOAL_TRY_DOORS_WORDS and VOCABULARY's", () => {
    const py = readRepo("src/iron_jarvis/goals/goal_list.py");
    const at = py.indexOf("GOAL_TRY_DOORS_WORDS = (");
    expect(at).toBeGreaterThan(0);
    const body = py.slice(at, py.indexOf(")", at));
    const parts = Array.from(body.matchAll(/"((?:[^"\\]|\\.)*)"/g)).map((m) => m[1]);
    expect(parts.join("")).toBe(GOAL_TRY_DOORS_WORDS);
    expect(readRepo("VOCABULARY.md")).toContain(`**${GOAL_TRY_DOORS_WORDS}**`);
  });

  // H-3 review: the run page does not know the goal's state, and Autonomy
  // shows Run now only on an ACTIVE goal (a paused one shows Rehearse and the
  // budget card, a finished one Reopen, a deleted one no card). So the words
  // promise no press on the goal's card: they are true in every state.
  it("promises no press on the goal's card, so it is true whatever the goal's state", () => {
    for (const press of ["Run now", "Reopen", "Rehearse", "Add budget", "Resume", "starts one"]) {
      expect(GOAL_TRY_DOORS_WORDS).not.toContain(press);
    }
    expect(GOAL_TRY_DOORS_WORDS.endsWith("Autonomy.")).toBe(true);
  });

  it("knows a goal's try by its origin", () => {
    expect(isGoalTry("goal:goal_1a2b")).toBe(true);
    for (const o of [null, undefined, "", "goal:", "chat", "schedule:goal:x", "job:mission"]) {
      expect(isGoalTry(o)).toBe(false);
    }
  });
});

describe("a goal's try on its run page", () => {
  it("offers no Continue, Run again or Re-run of its list, and says where it goes on, once", async () => {
    const { container } = openRunPage(run("goal:g1"), "goal:g1", "open_again");
    await screen.findByText(/The goal's list · 1 of 2 done/);
    const said = screen.getAllByTestId("goal-try-doors");
    expect(said).toHaveLength(1);
    expect(said[0].textContent).toBe(GOAL_TRY_DOORS_WORDS);
    expect(said[0].querySelector("a")?.getAttribute("href")).toBe(GOAL_TRY_DOORS_HREF);
    expect(screen.queryByRole("button", { name: /Rerun/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Re-run the 1 failed item/ })).toBeNull();
    expect(screen.queryByPlaceholderText(/Send a follow-up/)).toBeNull();
    expect(container.textContent ?? "").not.toMatch(/Continue picks up/);
  });

  // H-3 review 3: its failed items are still opened again, and nothing starts.
  it("opens its failed items again, starts no run, and says the goal's next try takes them up", async () => {
    api.postAnswers[`/sessions/${ID}/worklist/reset-failed`] = { reset: 1, board_id: "goal:g1" };
    openRunPage(run("goal:g1"), "goal:g1", "open_again");
    const press = await screen.findByRole("button", { name: openAgainLabel(1) });
    expect(press.textContent).toBe("Open the 1 failed item again");
    fireEvent.click(press);
    const note = await screen.findByTestId("worklist-rerun-note");
    expect(note.textContent?.trim()).toBe(openedAgainWords(1));
    expect(note.textContent).toBe("Opened 1 item again: the goal's next try takes it up. ");
    expect(note.querySelector("a")).toBeNull();
    expect(api.posts).toEqual([`/sessions/${ID}/worklist/reset-failed`]);
  });

  // H-3 review 4: a press that opens nothing (another window opened them
  // first) never says "re-run"; it says nothing and reads the list again.
  it("opening nothing says nothing, reads the list again, and the press goes", async () => {
    api.postAnswers[`/sessions/${ID}/worklist/reset-failed`] = { reset: 0, board_id: "goal:g1" };
    const { container } = openRunPage(run("goal:g1"), "goal:g1", "open_again");
    const press = await screen.findByRole("button", { name: openAgainLabel(1) });
    api.responses[`/worklist/${ID}`] = {
      board_id: "goal:g1",
      summary: { board_id: "goal:g1", total: 2, done: 1, failed: 0, pending: 1, doing: 0, remaining: 1, complete: false },
      items: [
        { id: "wl_b", key: "supplier B", status: "pending", label: "", note: "no reply", claimed_by: "", result_key: "", updated_at: "2026-12-01T09:03:00Z" },
      ],
      clipped: false,
      failed_door: "open_again",
    };
    fireEvent.click(press);
    await waitFor(() => expect(screen.queryByRole("button", { name: /failed item/ })).toBeNull());
    expect(screen.queryByTestId("worklist-rerun-note")).toBeNull();
    expect(container.textContent ?? "").not.toMatch(/re-run|re-open/i);
    expect(api.posts).toEqual([`/sessions/${ID}/worklist/reset-failed`]);
  });

  it("no press on a list the daemon gives none (a finished, deleted or rehearsed goal's), nor from an older daemon", async () => {
    for (const door of ["", undefined]) {
      openRunPage(run("goal:g1"), "goal:g1", door);
      await screen.findByText(/The goal's list · 1 of 2 done/);
      expect(screen.queryByRole("button", { name: /failed item/ })).toBeNull();
      cleanup();
    }
  });

  it("its words are VOCABULARY's", () => {
    const vocab = readRepo("VOCABULARY.md");
    expect(vocab).toContain("**Open the N failed items again**");
    expect(vocab).toContain("**Opened N items again: the goal's next try takes them up.**");
    expect(openAgainLabel(3)).toBe("Open the 3 failed items again");
    expect(openedAgainWords(3)).toBe("Opened 3 items again: the goal's next try takes them up.");
  });

  it("waiting on an ask: the card offers no redirect (it would post a Continue)", async () => {
    const ask = { approval_id: "ap_1", tool: "shell", why: "Running a command can change files in your folder.", asker: "model" };
    openRunPage(run("goal:g1"), "goal:g1", "open_again", ask);
    await screen.findByTestId("session-approval");
    expect(screen.queryByTestId("approval-redirect")).toBeNull();
    cleanup();
    openRunPage(run("project:p1"), "job:abc", "rerun", ask);
    await screen.findByTestId("session-approval");
    expect(screen.getByTestId("approval-redirect")).toBeTruthy();
  });

  it("cut off by a restart: Dismiss and the sentence, never Continue", async () => {
    openRunPage(
      run("goal:g1", { status: "failed", interrupted_at: "2026-12-01T09:02:05.000000", summary: "Stopped when Iron Jarvis restarted." }),
      "goal:g1",
    );
    await screen.findByText(/The goal's list · 1 of 2 done/);
    expect(screen.getAllByTestId("goal-try-doors")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /^Continue$/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Dismiss/ })).toBeTruthy();
    expect(screen.queryByPlaceholderText(/Send a follow-up/)).toBeNull();
  });

  it("a helper's run under a try keeps its own doors; on the goal's list it only opens items again", async () => {
    openRunPage(run("job:mission-member"), "goal:g1", "open_again");
    await screen.findByText(/The goal's list · 1 of 2 done/);
    expect(screen.queryByRole("button", { name: /Re-run the 1 failed item/ })).toBeNull();
    expect(screen.getByRole("button", { name: openAgainLabel(1) })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Rerun/ })).toBeTruthy();
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
  });

  it("every other run keeps Rerun, the follow-up and Re-run the failed items", async () => {
    // An older daemon (no failed_door): a job's list still re-runs.
    openRunPage(run("project:p1"), "job:abc");
    await screen.findByText(/Worklist · 1 of 2 done/);
    expect(screen.getByRole("button", { name: /Re-run the 1 failed item/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Open the 1 failed item again/ })).toBeNull();
    cleanup();
    openRunPage(run("project:p1"), "job:abc", "rerun");
    await screen.findByText(/Worklist · 1 of 2 done/);
    expect(screen.getByRole("button", { name: /Rerun/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Re-run the 1 failed item/ })).toBeTruthy();
    expect(screen.getByPlaceholderText(/Send a follow-up/)).toBeTruthy();
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
  });
});

describe("the bell's and the Overview's restart card", () => {
  const job = (origin: string | null) => ({
    id: ID, task: "Chase every supplier quote.", agentType: "builder",
    interruptedAt: "2026-12-01T09:02:05Z", origin, projectId: null,
  });

  it("a goal's try: the sentence and Dismiss, no Continue", () => {
    render(<InterruptedJobActions job={job("goal:g1")} onGone={() => {}} />);
    expect(screen.getByTestId("goal-try-doors").textContent).toBe(GOAL_TRY_DOORS_WORDS);
    expect(screen.queryByRole("button", { name: /^Continue$/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Dismiss/ })).toBeTruthy();
  });

  it("any other job keeps Continue", () => {
    render(<InterruptedJobActions job={job("chat")} onGone={() => {}} />);
    expect(screen.getByRole("button", { name: /^Continue$/ })).toBeTruthy();
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
  });
});

describe("the board's card of a failed run", () => {
  const card = (origin: string | null) =>
    render(
      <KanbanActionsContext.Provider value={{ reload: () => {}, notify: () => {} }}>
        <DndContext>
          <SessionCard session={run(origin, { status: "failed" })} lane="failed" onApprove={() => {}} onReject={() => {}} />
        </DndContext>
      </KanbanActionsContext.Provider>,
    );

  it("a goal's try: no Retry, the sentence instead", () => {
    card("goal:g1");
    expect(screen.queryByTestId("failed-retry")).toBeNull();
    expect(screen.getByTestId("goal-try-doors").textContent).toBe(GOAL_TRY_DOORS_WORDS);
  });

  it("any other run keeps Retry", () => {
    card("user");
    expect(screen.getByTestId("failed-retry")).toBeTruthy();
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
  });
});

// H-3 review: "Add context" posts /sessions/{id}/continue, a Continue door.
describe("the board's card of a run waiting for review", () => {
  const card = (origin: string | null) =>
    render(
      <KanbanActionsContext.Provider value={{ reload: () => {}, notify: () => {} }}>
        <DndContext>
          <SessionCard session={run(origin, { status: "completed" })} lane="review" onApprove={() => {}} onReject={() => {}} />
        </DndContext>
      </KanbanActionsContext.Provider>,
    );

  it("a goal's try: no Add context, the sentence instead, nothing posted", () => {
    card("goal:g1");
    expect(screen.queryByRole("button", { name: /Add context/ })).toBeNull();
    expect(screen.queryByPlaceholderText(/extra context/)).toBeNull();
    expect(screen.getAllByTestId("goal-try-doors")).toHaveLength(1);
    expect(screen.getByTestId("goal-try-doors").textContent).toBe(GOAL_TRY_DOORS_WORDS);
    expect(api.posts.filter((p) => p.endsWith("/continue"))).toEqual([]);
  });

  it("any other run keeps Add context, and it posts a Continue", async () => {
    card("user");
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Add context/ }));
    fireEvent.change(screen.getByPlaceholderText(/extra context/), { target: { value: "Use the 2025 rates." } });
    fireEvent.click(screen.getByRole("button", { name: /Send/ }));
    await waitFor(() => expect(api.posts).toContain(`/sessions/${ID}/continue`));
  });
});
