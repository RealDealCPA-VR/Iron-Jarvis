/**
 * Idea 39, phase 39-b: big tasks start inside the chat, as a live card.
 *
 *  - The doors row draws "Start it here" (an objective) / "Start a coding
 *    session here" as the main button of a door that carries `start`, beside
 *    the old link; no `onStart` (an earlier message, a started request): the
 *    link alone. The decoder keeps a well-formed `start` only.
 *  - LiveRunCard (objective): the teammates and the steps render from the
 *    run's view, the headline is the run's status and the ledger's verdict,
 *    the note box sends POST /sessions/{id}/note, Stop calls
 *    POST /sessions/{id}/cancel; an ended run has no note and no Stop; the
 *    link to the full page stays.
 *  - LiveRunCard (coding): working while the turn runs, Stop and the note go
 *    to that turn; a finished reply settles the card.
 *  - It refreshes only while on screen and while the work goes (G7).
 *  - The chat page draws a `liveRun` line as the card, sends the user's own
 *    request on the press, and the words are the canon's (VOCABULARY.md).
 *
 * Only the network (lib/api) is a double.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  answers: {} as Record<string, unknown>,
}));

vi.mock("@/lib/api", () => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    get: vi.fn(async (path: string) => {
      H.gets.push(path);
      const a = H.answers[path];
      if (a instanceof Error) throw a;
      return a ?? {};
    }),
    post: vi.fn(async (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      const a = H.answers[`POST ${path}`];
      if (a instanceof Error) throw a;
      return a ?? { ok: true };
    }),
  };
});

import { DoorsStrip, decodeDoors } from "@/components/chat/DoorsStrip";
import { LiveRunCard } from "@/components/chat/LiveRunCard";
import {
  LIVE_RUN_REFRESH_MS,
  LIVE_RUN_WORDS,
  START_CODING_HERE_LABEL,
  START_HERE_LABEL,
  codingEndedWords,
  codingStartBody,
  decodeCodingView,
  decodeDoorStart,
  decodeLiveRun,
  liveResultBelow,
  objectiveStartBody,
  reportKeysOf,
} from "@/lib/liveRun";

const DASH = join(__dirname, "..");
const read = (p: string) => readFileSync(join(DASH, p), "utf-8").replace(/\r\n/g, "\n");

function missionView(status: string, outcome: string | null = null) {
  return {
    found: true,
    session: {
      id: "run_1", task: "t", objective: "t", status, outcome, project_id: null,
      created_at: null, finished_at: null, interrupted: false, continued_as: null,
      provider: "anthropic", model: "m", route_note: "",
    },
    coordinator: { name: "Jarvis", status: status === "active" ? "working" : "done", waiting_on: null, steps: 2 },
    members: [
      {
        session_id: "m1", agent: "researcher", name: "Researcher", kind: "builtin", task: "research",
        status: status === "active" ? "working" : "done",
        progress: { pct: null, label: "", basis: "steps" }, activity: "Reading the price pages",
        waiting_on: null, steps: 3, result: "", files: [], started_at: null, finished_at: null,
        provider: "", model: "",
      },
    ],
    progress: { done: 0, total: 1 },
    activity: [
      { at: "2026-11-30T10:00:00", who: "Jarvis", session_id: null, text: "Jarvis gave Researcher a task: research", tone: "info" },
      { at: "2026-11-30T10:00:05", who: "Researcher", session_id: "m1", text: "Researcher looked through a folder", tone: "info" },
    ],
    deliverable: { text: "", documents: [], worklist: null },
  };
}

beforeEach(() => {
  H.gets.length = 0;
  H.posts.length = 0;
  H.answers = {};
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the decoders", () => {
  it("keep a card and a start only in their shape", () => {
    expect(decodeLiveRun({ kind: "objective", id: " run_1 ", fromTurn: "t1", evil: 1 })).toEqual({
      kind: "objective", id: "run_1", fromTurn: "t1",
    });
    expect(decodeLiveRun({ kind: "coding", id: "s1", turn: "bt_1" })).toEqual({ kind: "coding", id: "s1", turn: "bt_1" });
    expect(decodeLiveRun({ kind: "rocket", id: "x" })).toBeNull();
    expect(decodeLiveRun({ kind: "objective" })).toBeNull();
    expect(decodeLiveRun("objective")).toBeNull();
    expect(decodeDoorStart({ kind: "objective", request_turn: "t9" })).toEqual({ kind: "objective", requestTurn: "t9" });
    expect(decodeDoorStart({ kind: "nuke" })).toBeNull();
    const doors = decodeDoors([
      { href: "/agents?from=chat", label: "Give this to the team as an objective", start: { kind: "objective", request_turn: "t9" } },
      { href: "/x", label: "X", start: { kind: "bad" } },
    ]);
    expect(doors?.[0].start).toEqual({ kind: "objective", requestTurn: "t9" });
    expect(doors?.[1].start).toBeUndefined();
  });

  it("the press sends the user's own request, the chat and the request turn", () => {
    expect(objectiveStartBody({ request: "Research A, compare B, draft C", chatId: "chat_1", requestTurn: "t1", folder: "C:/w", projectId: "p1" }))
      .toEqual({ objective: "Research A, compare B, draft C", chat_thread_id: "chat_1", request_turn: "t1", workspace_root: "C:/w", project_id: "p1" });
    expect(codingStartBody({ request: "build me a todo app\nwith react", chatId: "chat_1", requestTurn: "t2", folder: "", localOnly: true }))
      .toEqual({ folder: "", title: "build me a todo app", chat_thread_id: "chat_1", first_message: "build me a todo app\nwith react", request_turn: "t2", local_only: true });
  });

  it("read how a coding reply ended from its saved line", () => {
    expect(decodeCodingView({ running: true, messages: [] }, "bt_1")?.state).toBe("working");
    expect(decodeCodingView({ running: false, messages: [{ role: "assistant", turnId: "bt_1", content: "ok" }] }, "bt_1")?.state).toBe("done");
    expect(decodeCodingView({ running: false, messages: [{ role: "assistant", turnId: "bt_1", content: "half", interrupted: true }] }, "bt_1")?.state).toBe("unfinished");
    expect(decodeCodingView({ running: false, messages: [] }, "bt_1")?.state).toBe("unfinished");
  });

  it("follow a reply carried on under a new turn (a restart's pass)", () => {
    // 39-b review. MUTATION (red): drop `carriedTurns` (match the card's turn only).
    const msgs = [
      { role: "user", turnId: "bt_1", content: "build it" },
      { role: "assistant", turnId: "bt_1", content: "half", interrupted: true },
      { role: "user", turnId: "bt_2", resumedFrom: "bt_1", content: "" },
      { role: "assistant", turnId: "bt_2", resumedFrom: "bt_1", content: "Built it." },
    ];
    expect(decodeCodingView({ running: false, messages: msgs }, "bt_1")?.state).toBe("done");
    // Another reply of the session is not the card's.
    const other = [...msgs.slice(0, 2), { role: "assistant", turnId: "bt_9", content: "Something else." }];
    expect(decodeCodingView({ running: false, messages: other }, "bt_1")?.state).toBe("unfinished");
  });

  it("send Stop and the note to the pass that carries the turn on, never to a later reply", () => {
    // 39-b review. MUTATION (red): make `liveTurn` the card's turn always;
    // count any running turn as the card's.
    const resumed = [
      { role: "user", turnId: "bt_1", content: "build it" },
      { role: "assistant", turnId: "bt_1", content: "half", interrupted: true },
      { role: "user", turnId: "bt_2", resumedFrom: "bt_1", content: "" },
    ];
    const carried = decodeCodingView({ running: true, turn_id: "bt_2", messages: resumed }, "bt_1");
    expect(carried?.state).toBe("working");
    expect(carried?.liveTurn).toBe("bt_2");
    // Starting (no turn named yet): the card's own turn.
    expect(decodeCodingView({ running: true, turn_id: "", messages: [] }, "bt_1")?.liveTurn).toBe("bt_1");
    // A later reply runs: the card's own reply ended, and it says how.
    const later = [
      { role: "user", turnId: "bt_1", content: "build it" },
      { role: "assistant", turnId: "bt_1", content: "Built it." },
      { role: "user", turnId: "bt_7", content: "now add tests" },
    ];
    const other = decodeCodingView({ running: true, turn_id: "bt_7", messages: later }, "bt_1");
    expect(other?.state).toBe("done");
    expect(other?.liveTurn).toBe("");
  });

  it("say the reply is below only when its report came home in the chat", () => {
    // 39-b review. MUTATION (red): make `codingEndedWords` ignore `resultBelow`.
    const keys = reportKeysOf([{ role: "assistant", content: "x", reportKey: "coding:bt_1" }, { role: "user", content: "y" }]);
    expect(liveResultBelow({ kind: "coding", id: "s1", turn: "bt_1" }, keys)).toBe(true);
    expect(liveResultBelow({ kind: "coding", id: "s1", turn: "bt_2" }, keys)).toBe(false);
    expect(liveResultBelow({ kind: "objective", id: "run_1" }, keys)).toBe(false);
    // A Local only reply whose words stayed home (`coding-home:<turn>`) is not below.
    const home = reportKeysOf([{ role: "assistant", content: "x", reportKey: "coding-home:bt_1" }]);
    expect(liveResultBelow({ kind: "coding", id: "s1", turn: "bt_1" }, home)).toBe(false);
    expect(codingEndedWords("done", true)).toBe(LIVE_RUN_WORDS.codingDone);
    expect(codingEndedWords("done", false)).toBe(LIVE_RUN_WORDS.codingDoneElsewhere);
    expect(codingEndedWords("unfinished", true)).toBe(LIVE_RUN_WORDS.codingUnfinished);
    expect(codingEndedWords("unfinished", false)).toBe(LIVE_RUN_WORDS.codingUnfinishedElsewhere);
    for (const w of [LIVE_RUN_WORDS.codingDoneElsewhere, LIVE_RUN_WORDS.codingUnfinishedElsewhere]) {
      expect(w).not.toContain("below");
    }
  });
});

describe("Start it here on the doors row", () => {
  const team = { href: "/agents?from=chat", label: "Give this to the team as an objective", start: { kind: "objective" as const, requestTurn: "t1" } };
  const code = { href: "/chat?view=code", label: "Work on this in a coding session (Chat › Code)", start: { kind: "coding" as const, requestTurn: "t2" } };

  it("is the main button beside the link, and the press is the host's", () => {
    const onStart = vi.fn();
    render(<DoorsStrip doors={[team, code]} onStart={onStart} />);
    const presses = screen.getAllByTestId("door-start-here");
    expect(presses.map((b) => b.textContent)).toEqual([START_HERE_LABEL, START_CODING_HERE_LABEL]);
    // The old links stay.
    expect(screen.getByText("Give this to the team as an objective").closest("a")?.getAttribute("href")).toBe("/agents?from=chat");
    fireEvent.click(presses[0]);
    expect(onStart).toHaveBeenCalledWith(team);
    expect(H.posts).toEqual([]);
  });

  it("waits, disabled and busy, while the host's start is on its way", async () => {
    // 39-b review. MUTATION (red): drop `setPending(true)` (the press looks like nothing).
    let settle: () => void = () => {};
    const onStart = vi.fn(() => new Promise<void>((r) => { settle = r; }));
    render(<DoorsStrip doors={[team]} onStart={onStart} />);
    const press = screen.getByTestId("door-start-here") as HTMLButtonElement;
    expect(press.disabled).toBe(false);
    fireEvent.click(press);
    await waitFor(() => expect(press.disabled).toBe(true));
    expect(press.getAttribute("aria-busy")).toBe("true");
    fireEvent.click(press);
    expect(onStart).toHaveBeenCalledTimes(1);
    await act(async () => { settle(); });
    await waitFor(() => expect(press.disabled).toBe(false));
    expect(press.getAttribute("aria-busy")).toBeNull();
  });

  it("is absent without a host press (an earlier message, a started request)", () => {
    render(<DoorsStrip doors={[team]} />);
    expect(screen.queryByTestId("door-start-here")).toBeNull();
    expect(screen.getByText("Give this to the team as an objective")).toBeTruthy();
  });
});

describe("LiveRunCard: an objective", () => {
  it("renders its teammates and steps, sends a note and stops it", async () => {
    H.answers["/sessions/run_1/mission"] = missionView("active");
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => expect(screen.getByTestId("live-run-members").textContent).toContain("Researcher"));
    expect(screen.getByTestId("live-run-members").textContent).toContain("Reading the price pages");
    expect(screen.getByTestId("live-run-steps").textContent).toContain("Researcher looked through a folder");
    expect(screen.getByTestId("live-run-headline").textContent).toContain("0 of 1 teammate done");
    expect(screen.getByTestId("live-run-open").getAttribute("href")).toContain("run_1");

    fireEvent.change(screen.getByTestId("live-run-note"), { target: { value: "Keep it short" } });
    fireEvent.click(screen.getByTestId("live-run-note-send"));
    await waitFor(() => expect(screen.getByTestId("live-run-note-said").textContent).toBe(LIVE_RUN_WORDS.noteSent));
    expect(H.posts).toContainEqual({ path: "/sessions/run_1/note", body: { text: "Keep it short" } });

    H.answers["/sessions/run_1/mission"] = missionView("cancelled");
    fireEvent.click(screen.getByTestId("live-run-stop"));
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain("/sessions/run_1/cancel"));
    // Ended: the headline is the run's own word, no note, no Stop.
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain("Stopped"));
    expect(screen.queryByTestId("live-run-note")).toBeNull();
    expect(screen.queryByTestId("live-run-stop")).toBeNull();
    expect(screen.getByTestId("live-run-open")).toBeTruthy();
  });

  it("says a refused note in the daemon's words", async () => {
    const { ApiError } = await import("@/lib/api");
    H.answers["/sessions/run_1/mission"] = missionView("active");
    H.answers["POST /sessions/run_1/note"] = new ApiError(
      "This task has ended, so the note was not sent. Start a new one from the chat.", 409,
    );
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => screen.getByTestId("live-run-note"));
    fireEvent.change(screen.getByTestId("live-run-note"), { target: { value: "late" } });
    fireEvent.click(screen.getByTestId("live-run-note-send"));
    await waitFor(() => expect(screen.getByTestId("live-run-note-said").textContent).toContain("This task has ended"));
  });

  it("says, once the run ended, that a note it never read was not read", async () => {
    // 39-b review: a note sent during the last step is never read.
    // MUTATION (red): drop the ended card's notes read.
    const words = "Your note arrived after the last step, so it was not read. Start a new task with it from the chat.";
    H.answers["/sessions/run_1/mission"] = missionView("completed");
    H.answers["/sessions/run_1/notes"] = { notes: [{ id: "n1", text: "late", read_at: null }], left_unread: 1, left_unread_words: words };
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => expect(screen.getByTestId("live-run-note-unread").textContent).toBe(words));
  });

  it("says nothing of notes while the run goes, or when every note was read", async () => {
    H.answers["/sessions/run_1/mission"] = missionView("active");
    H.answers["/sessions/run_1/notes"] = { notes: [], left_unread: 0, left_unread_words: "" };
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => screen.getByTestId("live-run-note"));
    expect(H.gets).not.toContain("/sessions/run_1/notes");
    cleanup();
    H.answers["/sessions/run_1/mission"] = missionView("completed");
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => expect(H.gets).toContain("/sessions/run_1/notes"));
    expect(screen.queryByTestId("live-run-note-unread")).toBeNull();
  });

  it("a finished run's headline is the ledger's verdict, never the model's words", async () => {
    H.answers["/sessions/run_1/mission"] = missionView("completed", "completed_with_failures");
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain("Finished, but part of it failed"));
  });

  it("refreshes only while on screen and while the work goes", async () => {
    vi.useFakeTimers();
    let report: ((e: { isIntersecting: boolean }[]) => void) | null = null;
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(cb: (e: { isIntersecting: boolean }[]) => void) {
          report = cb;
        }
        observe() {}
        disconnect() {}
      },
    );
    H.answers["/sessions/run_1/mission"] = missionView("active");
    render(<LiveRunCard run={{ kind: "objective", id: "run_1" }} />);
    await act(async () => {});
    expect(H.gets.length).toBe(1);
    await act(async () => {
      vi.advanceTimersByTime(LIVE_RUN_REFRESH_MS * 2 + 10);
    });
    expect(H.gets.length).toBe(3);
    // Scrolled away: no more reads.
    await act(async () => report?.([{ isIntersecting: false }]));
    await act(async () => {
      vi.advanceTimersByTime(LIVE_RUN_REFRESH_MS * 5);
    });
    expect(H.gets.length).toBe(3);
    // Back on screen, and the run ends: one read sees it ended, then none.
    H.answers["/sessions/run_1/mission"] = missionView("completed");
    await act(async () => report?.([{ isIntersecting: true }]));
    await act(async () => {
      vi.advanceTimersByTime(LIVE_RUN_REFRESH_MS + 10);
    });
    const after = H.gets.length;
    await act(async () => {
      vi.advanceTimersByTime(LIVE_RUN_REFRESH_MS * 5);
    });
    expect(H.gets.length).toBe(after);
  });
});

describe("LiveRunCard: a coding session", () => {
  it("shows the turn working, stops it and steers it", async () => {
    H.answers["/build/sessions/s1"] = { running: true, title: "build me a todo app", folder_name: "todo", messages: [] };
    render(<LiveRunCard run={{ kind: "coding", id: "s1", turn: "bt_1" }} />);
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain(LIVE_RUN_WORDS.codingWorking));
    expect(screen.getByText("todo")).toBeTruthy();
    expect(screen.getByTestId("live-run-open").getAttribute("href")).toBe("/chat?view=code&session=s1");
    fireEvent.change(screen.getByTestId("live-run-note"), { target: { value: "use plain CSS" } });
    fireEvent.click(screen.getByTestId("live-run-note-send"));
    await waitFor(() => expect(H.posts).toContainEqual({ path: "/chat/turns/bt_1/steer", body: { text: "use plain CSS" } }));
    H.answers["/build/sessions/s1"] = {
      running: false, title: "t", folder_name: "todo",
      messages: [{ role: "user", content: "x" }, { role: "assistant", turnId: "bt_1", content: "Done." }],
    };
    fireEvent.click(screen.getByTestId("live-run-stop"));
    await waitFor(() => expect(H.posts.map((p) => p.path)).toContain("/chat/turns/bt_1/stop"));
    // No report of it in the chat: the card never says it is below.
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain(LIVE_RUN_WORDS.codingDoneElsewhere));
    expect(screen.queryByTestId("live-run-stop")).toBeNull();
  });

  it("says the reply is below once its report is in the chat", async () => {
    H.answers["/build/sessions/s1"] = {
      running: false, title: "t", folder_name: "todo",
      messages: [{ role: "assistant", turnId: "bt_1", content: "half", interrupted: true }],
    };
    const run = { kind: "coding" as const, id: "s1", turn: "bt_1" };
    const { rerender } = render(<LiveRunCard run={run} />);
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain(LIVE_RUN_WORDS.codingUnfinishedElsewhere));
    rerender(<LiveRunCard run={run} resultBelow />);
    await waitFor(() => expect(screen.getByTestId("live-run-headline").textContent).toContain(LIVE_RUN_WORDS.codingUnfinished));
  });
});

describe("the chat page and the words", () => {
  const page = read("app/chat/page.tsx");
  it("draws a liveRun line as the card and starts from the user's own request", () => {
    expect(page).toContain("<LiveRunCard run={liveRun} readOnly={readOnly} resultBelow={resultBelow} />");
    expect(page).toContain("resultBelow={liveResultBelow(m.liveRun, reportKeys)}");
    expect(page).toContain("const request = requestBefore(messagesRef.current, index);");
    // The press answers its post, so the button waits until it settles.
    expect(page).toContain('return post(coding ? "/build/sessions" : "/missions", body)');
    expect(page).toContain("onStart={startedHere ? undefined : (d) => h.startHere(i, d)}");
  });
  it("puts every new word in VOCABULARY.md", () => {
    const vocab = readFileSync(join(DASH, "..", "VOCABULARY.md"), "utf-8");
    for (const w of [START_HERE_LABEL, START_CODING_HERE_LABEL, LIVE_RUN_WORDS.noteSend, LIVE_RUN_WORDS.openObjective]) {
      expect(vocab).toContain(`**${w}**`);
    }
  });
});
