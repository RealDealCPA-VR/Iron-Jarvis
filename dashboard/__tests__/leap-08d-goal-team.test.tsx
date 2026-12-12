/**
 * Leap 08-d: a goal given to the TEAM (the daemon's half is pinned by
 * tests/test_leap08d_goal_team.py).
 *
 *  - the chat's goal card offers "The team" under "Who works on it" (after
 *    Iron Jarvis), and picking it sends `agent_name: "team"`; an agent of
 *    your own literally named "team" is not listed (the word is the team's);
 *  - the goal's card says "Who works on it: The team";
 *  - each try is one objective on the Agents page: the list's row and the
 *    objective's screen carry the goal (`goal_id`), the row is tagged "A
 *    goal's try" (drawn by the REAL composer), and the screen of a finished try offers the goal's note in
 *    place of Continue / Run it again / Retry / Ask for changes, which would
 *    start work outside the goal's budget and list.
 *
 * Driven through the REAL card, the REAL decoders and the REAL panel; the
 * only stand-in is lib/api.
 */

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
    posts: [] as { path: string; body: unknown }[],
    responses: {} as Record<string, unknown>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: api.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  wsUrl: (p: string) => `ws://api.test${p}`,
  api: () => Promise.resolve({}),
  get: (path: string) => {
    const r = api.responses[path];
    if (r === undefined) return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    return Promise.resolve({ goal: { checker_words: "Only you can mark this done." } });
  },
  patch: () => Promise.resolve({}),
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

import { GOAL_TEAM_LABEL, GOAL_TEAM_VALUE, GoalBirth, goalAgents } from "@/components/chat/GoalContractCard";
import { GOAL_TEAM_WORKER, whoWorksOnIt } from "@/components/GoalsStrip";
import { GOAL_TRY_TAG, MissionComposer } from "@/components/agents/mission/MissionComposer";
import { MissionOutput } from "@/components/agents/mission/MissionOutput";
import { decodeMission, decodeMissions, type MissionView } from "@/lib/mission";
import { GOAL_TRY_DOORS_WORDS } from "@/lib/goalTryWords";
import type { MissionLiveStore } from "@/lib/useMission";
import { __resetApiCache } from "@/lib/apiCache";

afterEach(() => {
  cleanup();
  api.posts.length = 0;
  for (const k of Object.keys(api.responses)) delete api.responses[k];
  __resetApiCache();
});

describe("the chat's goal card: the team", () => {
  it("offers The team after Iron Jarvis, and picking it sends agent_name 'team'", async () => {
    api.responses["/agents"] = {
      dynamic: [
        { name: "remy", base_type: "builder" },
        { name: "Team", base_type: "builder" },
      ],
    };
    render(<GoalBirth userText="every morning chase the supplier quotes" toolsUsed={[]} />);
    fireEvent.click(screen.getByRole("button", { name: /keep doing this\? → make it a goal/i }));
    const who = screen.getByLabelText("Who works on it") as HTMLSelectElement;
    await waitFor(() =>
      expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual([
        "Iron Jarvis",
        GOAL_TEAM_LABEL,
        "remy",
      ]),
    );
    expect(GOAL_TEAM_LABEL).toBe("The team");
    fireEvent.change(who, { target: { value: GOAL_TEAM_VALUE } });
    fireEvent.click(screen.getByRole("button", { name: "Create goal" }));
    await waitFor(() => expect(api.posts.length).toBe(1));
    expect((api.posts[0].body as Record<string, unknown>).agent_name).toBe("team");
  });

  it("an agent of your own named 'team' is not listed: the word is the team's", () => {
    expect(goalAgents([{ name: "team" }, { name: "The Team" }, { name: "remy" }])).toEqual(["remy"]);
  });

  it("the goal's card says who works on it: The team", () => {
    expect(whoWorksOnIt({ agent_name: "team" })).toBe(GOAL_TEAM_WORKER);
    expect(GOAL_TEAM_WORKER).toBe("The team");
    expect(whoWorksOnIt({ agent_name: "remy" })).toBe("remy");
  });
});

/* -------------------------------------------- each try is one objective */

const EMPTY = { coordinator: "", coordinatorPhase: "", coordinatorNarration: "", members: {}, latest: null };
const LIVE: MissionLiveStore = { get: () => EMPTY, subscribe: () => () => {} };

function view(goalId: string, status = "completed"): MissionView {
  return decodeMission({
    found: true,
    session: {
      id: "m1",
      task: "Keep the price list current.",
      objective: "Keep the price list current.",
      status,
      outcome: status === "completed" ? "completed" : null,
      project_id: null,
      created_at: "2026-12-11T10:00:00",
      finished_at: "2026-12-11T10:05:00",
      interrupted: false,
      continued_as: null,
      provider: "",
      model: "",
      route_note: "",
      goal_id: goalId,
    },
    coordinator: { name: "Jarvis", status: "done", waiting_on: null, steps: 3 },
    members: [],
    progress: { done: 1, total: 1 },
    activity: [],
    deliverable: { text: "# Prices", documents: [], worklist: null },
  })!;
}

function show(v: MissionView) {
  render(<MissionOutput view={v} liveStore={LIVE} objective="x" onChanged={() => {}} onOpen={() => {}} />);
}

describe("a team try on the Agents page", () => {
  it("the list's rows and the screen carry the goal", () => {
    const rows = decodeMissions({
      missions: [
        { id: "m1", objective: "Keep the price list current.", status: "completed", goal_id: "goal_1" },
        { id: "m2", objective: "Sort the receipts", status: "completed", goal_id: "" },
      ],
    });
    expect(rows.map((r) => r.goal_id)).toEqual(["goal_1", ""]);
    expect(view("goal_1").session.goal_id).toBe("goal_1");
    expect(GOAL_TRY_TAG).toBe("A goal's try");
  });

  it("the Recent objectives list tags a goal's try, and only a goal's try", async () => {
    // Review 2: drawn through the REAL composer from GET /missions' rows.
    api.responses["/projects"] = { projects: [] };
    api.responses["/missions"] = {
      missions: [
        { id: "m1", objective: "Keep the price list current.", status: "completed", outcome: "completed", waiting: false, project_id: null, goal_id: "goal_1", created_at: "2026-12-11T10:00:00", finished_at: "2026-12-11T10:05:00" },
        { id: "m2", objective: "Sort the receipts", status: "completed", outcome: "completed", waiting: false, project_id: null, goal_id: "", created_at: "2026-12-11T09:00:00", finished_at: "2026-12-11T09:05:00" },
      ],
    };
    render(<MissionComposer onStarted={() => {}} onOpen={() => {}} />);
    const tag = await screen.findByTestId("mission-recent-goal-m1");
    expect(tag.textContent).toBe(GOAL_TRY_TAG);
    // Anti-vacuity: the user's own objective is listed, untagged.
    expect(screen.getByTestId("mission-recent-status-m2")).toBeTruthy();
    expect(screen.queryByTestId("mission-recent-goal-m2")).toBeNull();
  });

  it("a finished try shows the goal's note, never Run it again or Ask for changes", () => {
    show(view("goal_1"));
    expect(screen.getByTestId("goal-try-doors").textContent).toBe(GOAL_TRY_DOORS_WORDS);
    expect(screen.queryByTestId("mission-followup")).toBeNull();
    expect(screen.queryByTestId("mission-rerun")).toBeNull();
  });

  it("a failed try offers no Run it again either", () => {
    show(view("goal_1", "failed"));
    expect(screen.getByTestId("goal-try-doors")).toBeTruthy();
    expect(screen.queryByTestId("mission-rerun")).toBeNull();
  });

  it("control: an objective you started keeps its doors", () => {
    show(view("", "failed"));
    expect(screen.queryByTestId("goal-try-doors")).toBeNull();
    expect(screen.getByTestId("mission-rerun")).toBeTruthy();
    expect(screen.getByTestId("mission-followup")).toBeTruthy();
  });
});
