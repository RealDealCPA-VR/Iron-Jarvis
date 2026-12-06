/**
 * Next leaps 03-d (build-out plan R5.2, idea 03): the Autonomy page is a door
 * that says No to a suggestion noticed in your work (its Reject presses the
 * same reject route), so the third No in a row asks there too: "Stop
 * suggesting this kind?", once, through the one shared question
 * (components/improvements/AskStopLine), whose Stop is that kind's own route.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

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
    postResponses: {} as Record<string, unknown>,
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
    const r = api.postResponses[path];
    // 03-d review 2: a refusal is an Error the page catches.
    if (r instanceof Error) return Promise.reject(r);
    return Promise.resolve(r === undefined ? {} : r);
  },
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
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

import type React from "react";
import AutonomyPage from "@/app/autonomy/page";

const STOP_NOTE = "Iron Jarvis won't suggest work that did not finish again. Turn them back on in Settings › Automation.";
const ASK = {
  kind: "stalled_work",
  question: "Stop suggesting this kind?",
  why: "That is your third No in a row to work that did not finish.",
  stop: { label: "Stop suggesting this kind", method: "POST", path: "/notices/kinds/stalled_work/stop", body: {},
          note: STOP_NOTE, confirm: false, blocked: "" },
  keep: { label: "Keep suggesting" },
};

function prime() {
  api.responses["/autonomy"] = {
    enabled: true, level: "suggest", dry_run: false, kill_switch: false, tick_seconds: 900,
    max_actions_per_day: 20, max_tokens_per_day: 200000, used_actions_24h: 0, used_tokens_24h: 0,
    active_goals: 0, pending_proposals: 1,
  };
  api.responses["/goals"] = { goals: [] };
  api.responses["/goals/digest?hours=24"] = { digest: { goals: [], since: "2026-10-18T09:00:00Z" } };
  api.responses["/autonomy/goals"] = { goals: [] };
  api.responses["/proposals?status=pending"] = {
    proposals: [{
      id: "prop_0a1b2c3d4e5f", goal_id: null, title: "“Plan the beds” failed and was not picked up again. Look at it?",
      rationale: "", action: {}, risk: "low", source: "notice", status: "pending", session_id: null, tokens: 0,
      created_at: "2026-12-04T09:00:00Z",
    }],
  };
  api.responses["/autonomy/briefing"] = { text: "quiet morning", active_goals: 0, recent_actions: 0, pending_proposals: 1, pushed: null };
  api.responses["/grants?live=1"] = { grants: [] };
}

beforeEach(() => {
  window.scrollTo = vi.fn();
  window.HTMLElement.prototype.scrollTo = vi.fn();
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  cleanup();
  api.posts = [];
  api.responses = {};
  api.postResponses = {};
});

async function reject() {
  fireEvent.click(await screen.findByRole("button", { name: /^\s*Reject\s*$/ }));
  fireEvent.click(await screen.findByRole("button", { name: /Confirm\?/ }));
}

describe("03-d: the Autonomy page's Reject", () => {
  it("the third No in a row asks once there, and its Stop is that kind's own route", async () => {
    prime();
    api.postResponses["/proposals/prop_0a1b2c3d4e5f/reject"] = { status: "rejected", ask_stop: ASK };
    api.postResponses["/notices/kinds/stalled_work/stop"] = { ok: true, stopped_kind: "stalled_work", note: STOP_NOTE };
    render(<AutonomyPage />);
    await reject();
    const ask = await screen.findByTestId("improvements-ask-stop");
    expect(ask.textContent).toContain("That is your third No in a row to work that did not finish.");
    expect(ask.textContent).toContain("Stop suggesting this kind?");
    fireEvent.click(screen.getByTestId("improvements-ask-stop-yes"));
    expect(await screen.findByText(STOP_NOTE)).toBeInTheDocument();
    expect(api.posts.map((p) => p.path)).toEqual([
      "/proposals/prop_0a1b2c3d4e5f/reject",
      "/notices/kinds/stalled_work/stop",
    ]);
    await waitFor(() => expect(screen.queryByTestId("improvements-ask-stop")).toBeNull());
  });

  it("a plain Reject asks nothing", async () => {
    prime();
    api.postResponses["/proposals/prop_0a1b2c3d4e5f/reject"] = { status: "rejected" };
    render(<AutonomyPage />);
    await reject();
    expect(await screen.findByText(/^Rejected "/)).toBeInTheDocument();
    expect(screen.queryByTestId("improvements-ask-stop")).toBeNull();
  });
});

describe("03-d review 2: the Autonomy page", () => {
  const SECOND = {
    id: "prop_1a2b3c4d5e6f", goal_id: null, title: "“Water the beds” has been open for 9 days. Pick it up?",
    rationale: "", action: {}, risk: "low", source: "notice", status: "pending", session_id: null, tokens: 0,
    created_at: "2026-12-04T10:00:00Z",
  };

  it("the question shows in the Suggestions card, takes the focus, and a later Reject leaves it", async () => {
    prime();
    const listed = api.responses["/proposals?status=pending"] as { proposals: unknown[] };
    listed.proposals.push(SECOND);
    api.postResponses["/proposals/prop_0a1b2c3d4e5f/reject"] = { status: "rejected", ask_stop: ASK };
    api.postResponses["/proposals/prop_1a2b3c4d5e6f/reject"] = { status: "rejected" };
    render(<AutonomyPage />);
    fireEvent.click((await screen.findAllByRole("button", { name: /^\s*Reject\s*$/ }))[0]);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm\?/ }));
    const ask = await screen.findByTestId("improvements-ask-stop");
    const card = screen.getByText("“Water the beds” has been open for 9 days. Pick it up?").closest("[class*='rounded-xl']")!
      .parentElement!.parentElement!;
    expect(card.contains(screen.getByTestId("autonomy-ask-stop-spot"))).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(ask));
    // Another Reject that asks nothing leaves the question where it is.
    fireEvent.click((await screen.findAllByRole("button", { name: /^\s*Reject\s*$/ }))[1]);
    fireEvent.click(await screen.findByRole("button", { name: /Confirm\?/ }));
    await waitFor(() => expect(api.posts.map((p) => p.path)).toContain("/proposals/prop_1a2b3c4d5e6f/reject"));
    expect(await screen.findByText(/^Rejected "“Water the beds”/)).toBeInTheDocument();
    expect(screen.getByTestId("improvements-ask-stop")).toBeTruthy();
  });

  it("a Reject on a suggestion answered elsewhere says so in plain words", async () => {
    prime();
    const ANSWERED = "That suggestion was already answered, so nothing changed.";
    api.postResponses["/proposals/prop_0a1b2c3d4e5f/reject"] = new api.FakeApiError(ANSWERED, 409);
    render(<AutonomyPage />);
    await reject();
    expect(await screen.findByText(ANSWERED)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/proposal is already/);
  });
});
