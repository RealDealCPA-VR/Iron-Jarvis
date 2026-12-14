/**
 * H-33 part A: Emergency stop's surfaces say, per paired computer that holds
 * coding work this computer sent, what the stop it was sent came to, in the
 * daemon's own words (`GET /autonomy`'s and the press's `other_computers`).
 *
 * Before, the Autonomy page's banner said phone tasks "had running was
 * stopped" and the strip said phone tasks "are skipped", while work a paired
 * computer had already taken kept running there. Now:
 *  - the banner and the flash say what stops on THIS computer, and list each
 *    other computer's line (asking, stopped, or that it did not answer or
 *    could not be reached and may still be running there);
 *  - the app-wide strip shows the same lines, and reads them again when the
 *    daemon says the computers answered (`peer.stop_answered`), no clock;
 *  - a line is shown as the daemon wrote it: never "stopped" here for a
 *    computer whose answer did not say so.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    gets: [] as string[],
    responses: {} as Record<string, unknown>,
    postResponses: {} as Record<string, unknown>,
    events: [] as { id: string; type: string; session_id: null; ts: string; payload: Record<string, unknown> }[],
    path: "/chat",
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://api.test",
  ijToken: () => "tok",
  wsUrl: (p: string) => `ws://api.test${p}`,
  api: () => Promise.resolve({}),
  get: (path: string) => {
    H.gets.push(path);
    const r = H.responses[path];
    if (r === undefined) return Promise.reject(new H.FakeApiError(`unmocked GET ${path}`, 0));
    return Promise.resolve(r);
  },
  post: (path: string) => {
    const r = H.postResponses[path];
    return Promise.resolve(r === undefined ? {} : r);
  },
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: H.events, connected: true }),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, health: null, checking: false, refresh: () => {}, provided: true }),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => H.path,
  useRouter: () => ({ push: () => {}, replace: () => {} }),
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: React.ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});

import { EmergencyStopStrip, otherComputerStops, resetEmergencyStopForTests } from "@/components/EmergencyStopStrip";
import AutonomyPage from "@/app/autonomy/page";

const NO_ANSWER =
  "desk did not answer, so Iron Jarvis cannot tell whether the coding work this computer sent it stopped. " +
  "It may still be running there. To stop it, open Iron Jarvis on desk: Coding sessions › Tonight, or turn on " +
  "Emergency stop there.";
const STOPPED = "studio stopped the coding work this computer sent it, so it will not start there.";
const ASKING = "Asking desk to stop the coding work this computer sent it…";
const NOT_ASKED_OLD =
  "Iron Jarvis did not ask old-pc to stop the coding work this computer sent it (it asks about the newest 1 " +
  "only), so it may still be running there. To stop it, open Iron Jarvis on old-pc: Coding sessions › Tonight, " +
  "or turn on Emergency stop there.";
const ASKING_SOME =
  "Asking desk to stop 1 of the 2 coding tasks this computer sent it… Iron Jarvis did not ask desk to stop 1 of " +
  "the 2 coding tasks this computer sent it (it asks about the newest 1 only), so it may still be running there. " +
  "To stop it, open Iron Jarvis on desk: Coding sessions › Tonight, or turn on Emergency stop there.";

function autonomy(kill: boolean, others: unknown = []) {
  H.responses["/autonomy"] = {
    enabled: true, level: "suggest", dry_run: false, kill_switch: kill, tick_seconds: 900,
    max_actions_per_day: 20, max_tokens_per_day: 200000, used_actions_24h: 0, used_tokens_24h: 0,
    active_goals: 0, pending_proposals: 0, other_computers: others,
  };
}

function primePage(kill: boolean, others: unknown = []) {
  autonomy(kill, others);
  H.responses["/goals"] = { goals: [] };
  H.responses["/goals/digest?hours=24"] = { digest: { goals: [], since: "2026-12-14T09:00:00Z" } };
  H.responses["/autonomy/goals"] = { goals: [] };
  H.responses["/proposals?status=pending"] = { proposals: [] };
  H.responses["/autonomy/briefing"] = {
    text: "quiet morning", active_goals: 0, recent_actions: 0, pending_proposals: 0, pushed: null,
  };
  H.responses["/grants?live=1"] = { grants: [] };
}

beforeEach(() => {
  window.scrollTo = vi.fn();
  window.HTMLElement.prototype.scrollTo = vi.fn();
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  cleanup();
  resetEmergencyStopForTests();
  H.gets = [];
  H.responses = {};
  H.postResponses = {};
  H.events = [];
  H.path = "/chat";
});

describe("the app-wide strip", () => {
  it("lists each other computer's line as the daemon wrote it", async () => {
    autonomy(true, [
      { computer: "desk", state: "no_answer", words: NO_ANSWER },
      { computer: "studio", state: "stopped", words: STOPPED },
    ]);
    render(<EmergencyStopStrip />);
    const strip = await screen.findByTestId("emergency-stop-strip");
    expect(strip.textContent).toMatch(/phone tasks are skipped on this computer/);
    const lines = await screen.findAllByTestId("emergency-stop-other");
    expect(lines.map((l) => l.textContent)).toEqual([NO_ANSWER, STOPPED]);
    expect(lines[0].getAttribute("data-state")).toBe("no_answer");
    // Never "stopped" for the computer that did not answer.
    expect(lines[0].textContent).not.toMatch(/\bstopped,|\bwas stopped/);
  });

  it("shows no list when no computer holds work this computer sent (control)", async () => {
    autonomy(true, []);
    render(<EmergencyStopStrip />);
    await screen.findByTestId("emergency-stop-strip");
    expect(screen.queryByTestId("emergency-stop-others")).toBeNull();
  });

  it("reads the lines again when the daemon says the computers answered, never on a clock", async () => {
    autonomy(true, [{ computer: "desk", state: "asking", words: ASKING }]);
    const { rerender } = render(<EmergencyStopStrip />);
    await screen.findByText(ASKING);
    const reads = H.gets.filter((g) => g === "/autonomy").length;
    autonomy(true, [{ computer: "desk", state: "no_answer", words: NO_ANSWER }]);
    H.events = [{ id: "e1", type: "peer.stop_answered", session_id: null, ts: "2026-12-14T10:00:00Z",
      payload: { computers: 1 } }];
    rerender(<EmergencyStopStrip />);
    await screen.findByText(NO_ANSWER);
    expect(H.gets.filter((g) => g === "/autonomy").length).toBe(reads + 1);
    expect(screen.queryByText(ASKING)).toBeNull();
  });
});

describe("the Autonomy page", () => {
  it("the banner says what stops on this computer and lists each other computer's line", async () => {
    primePage(true, [{ computer: "desk", state: "unreached", words: "desk could not be reached, so the coding work this computer sent it was not stopped." }]);
    H.path = "/autonomy";
    render(<AutonomyPage />);
    const scope = await screen.findByTestId("kill-switch-scope");
    expect(scope.textContent).toMatch(/will not start on\s+this computer, and what they had running here was stopped/);
    const others = await screen.findByTestId("kill-switch-others");
    expect(others.textContent).toMatch(/Coding work this computer sent to your other computers:/);
    const [line] = screen.getAllByTestId("kill-switch-other");
    expect(line.textContent).toBe("desk could not be reached, so the coding work this computer sent it was not stopped.");
    expect(line.getAttribute("data-state")).toBe("unreached");
  });

  it("with no other computer asked, the banner lists none (control)", async () => {
    primePage(true, []);
    render(<AutonomyPage />);
    await screen.findByTestId("kill-switch-scope");
    expect(screen.queryByTestId("kill-switch-others")).toBeNull();
  });

  it("the press's flash says the other computers were asked, never that their work stopped", async () => {
    primePage(false);
    H.postResponses["/autonomy/kill"] = {
      kill_switch: true, stopped: 0,
      other_computers: [{ computer: "desk", state: "asking", words: ASKING }],
    };
    render(<AutonomyPage />);
    const btn = await screen.findByRole("button", { name: /^\s*Emergency stop\s*$/ });
    await waitFor(() => expect(btn).toBeEnabled());
    fireEvent.click(btn);
    await screen.findByText(
      "Emergency stop is on — schedules, goals, rules, phone tasks and autonomy will not start on this computer. " +
        "Asked 1 other computer to stop the coding work this computer sent it: see below.",
    );
  });

  // Review 4 of H-33: a press with more open work than it asks about. The
  // computer none of whose work was asked about is never counted as asked,
  // and the flash says some work was not asked about.
  const ENGAGED = "Emergency stop is on — schedules, goals, rules, phone tasks and autonomy will not start on this computer.";
  const SOME_LEFT =
    " Some coding work this computer sent to your other computers was not asked about, so it may still be running: see below.";

  async function pressWith(others: unknown[]) {
    primePage(false);
    H.postResponses["/autonomy/kill"] = { kill_switch: true, stopped: 0, other_computers: others };
    render(<AutonomyPage />);
    const btn = await screen.findByRole("button", { name: /^\s*Emergency stop\s*$/ });
    await waitFor(() => expect(btn).toBeEnabled());
    fireEvent.click(btn);
  }

  it("the flash never counts a computer it did not ask as asked", async () => {
    await pressWith([
      { computer: "desk", state: "asking", words: ASKING },
      { computer: "old-pc", state: "not_asked", unasked: 2, words: NOT_ASKED_OLD },
    ]);
    await screen.findByText(`${ENGAGED} Asked 1 other computer to stop coding work this computer sent it.${SOME_LEFT}`);
    expect(document.body.textContent).not.toMatch(/Asked 2 other computers/);
  });

  it("a computer asked about only some of its work: the flash says the rest was not asked about", async () => {
    await pressWith([{ computer: "desk", state: "asking", unasked: 1, words: ASKING_SOME }]);
    await screen.findByText(`${ENGAGED} Asked 1 other computer to stop coding work this computer sent it.${SOME_LEFT}`);
    expect(document.body.textContent).not.toMatch(/to stop the coding work this computer sent it: see below/);
  });
});

describe("otherComputerStops", () => {
  it("keeps only rows with words, in the daemon's order", () => {
    expect(otherComputerStops(null)).toEqual([]);
    expect(otherComputerStops([{ computer: "desk", state: "asking", words: "" }, "x", { words: " w " }])).toEqual([
      { computer: "", state: "", words: "w" },
    ]);
  });
});
