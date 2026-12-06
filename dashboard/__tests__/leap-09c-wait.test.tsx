/**
 * Idea 09, phase 09-c: "Wait until" (master plan R4.21, D-09.2).
 *
 * A Wait until step waits for a time, a new file in a folder, something that
 * arrives, or a check that passes, at most 30 days (also the default), and
 * the run carries on by itself. On screen: a step kind in the step panel
 * with its own fields and the calm note; the canvas card, the draft card and
 * Run history say what it waits for in the daemon's words; a run that waits
 * reads "Waiting" (calm cyan), never "Waiting for you", and is read once a
 * minute, never every 2 seconds.
 */

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

const { getMock, postMock } = vi.hoisted(() => ({ getMock: vi.fn(), postMock: vi.fn() }));

vi.mock("@/lib/api", () => {
  class MockApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  return {
    ApiError: MockApiError,
    get: getMock,
    post: postMock,
    patch: vi.fn(async () => ({})),
    del: vi.fn(async () => ({})),
    put: vi.fn(async () => ({})),
    API_BASE: "",
    ijToken: () => "",
  };
});
vi.mock("@/lib/useApi", () => ({
  useApi: () => ({ data: null, error: null, loading: false, reload: () => {} }),
}));
vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (text: string, chunk: string) => (text ? `${text} ${chunk}` : chunk),
}));
vi.mock("@xyflow/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@xyflow/react")>();
  const { createElement } = await import("react");
  return {
    ...actual,
    ReactFlow: ({ children }: { children?: ReactNode }) => createElement("div", { "data-testid": "rf-canvas" }, children),
    ReactFlowProvider: ({ children }: { children?: ReactNode }) => createElement("div", null, children),
    Background: () => null,
    Controls: () => null,
    MiniMap: () => null,
    Handle: () => null,
    useReactFlow: () => ({ fitView: async () => false }),
  };
});
vi.mock("next/link", async () => {
  const { createElement } = await import("react");
  return {
    default: ({ href, children, ...rest }: { href: string; children?: ReactNode }) =>
      createElement("a", { href, ...rest }, children),
  };
});
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

import { RunProgress, buildGraph, runStepViews, stepsFromGraph, type CanvasStep } from "@/components/workflow/WorkflowCanvas";
import { NodeInspector } from "@/components/workflow/NodeInspector";
import { StepNode } from "@/components/workflow/StepNode";
import { KIND_META, STEP_KINDS, type StepNodeData } from "@/components/workflow/agents";
import {
  WAIT_CALM_NOTE,
  WAIT_POLL_MS,
  minutesWords,
  waitLeastLimit,
  waitLimitUnit,
  waitLimitWords,
  waitWhatWords,
  waitingUntilLine,
} from "@/components/workflow/wait";
import { WorkflowDraftCard, WorkflowRunChip } from "@/components/chat/WorkflowDraftCard";
import { scheduleRunWords, statusWords } from "@/lib/statusWords";
import { LIVE_WORKFLOW_STATUSES } from "@/lib/runningNow";
import { WORKFLOW_RUN_TERMINAL, type WorkflowDraft, type WorkflowRun } from "@/lib/types";

afterEach(() => {
  cleanup();
  getMock.mockReset();
  postMock.mockReset();
  vi.useRealTimers();
});

const WAIT: CanvasStep = {
  name: "Wait for the file",
  agent: "builder",
  task: "",
  tool: null,
  kind: "wait_until",
  on_failure: "halt",
  group: null,
  args: {},
  message: "",
  until: { file: { folder: "C:/inbox", glob: "*.pdf" } },
  timeout_minutes: 2880,
  on_timeout: "continue",
};
const NOTE: CanvasStep = {
  name: "Tell me",
  agent: "builder",
  task: "",
  tool: null,
  kind: "notify",
  on_failure: "halt",
  group: null,
  args: {},
  message: "It came: {{Wait for the file}}",
};

describe("a Wait until step on the canvas", () => {
  it("is a step kind, and its fields survive load → save unchanged", () => {
    expect(STEP_KINDS).toContain("wait_until");
    expect(KIND_META.wait_until.label).toBe("Wait until");
    const { nodes, edges } = buildGraph([WAIT, NOTE]);
    const back = stepsFromGraph(nodes, edges);
    expect(back[0]).toEqual(WAIT);
    expect(back[1]).toEqual(NOTE);
  });

  it("a wait never carries a group (the save check refuses one)", () => {
    const { nodes, edges } = buildGraph([{ ...WAIT, group: "g" }]);
    expect(stepsFromGraph(nodes, edges)[0].group).toBeNull();
  });

  it("its card says what it waits for, in the daemon's words", () => {
    const data = { ...WAIT, index: 1 } as unknown as StepNodeData;
    // StepNode reads only `data` and `selected`.
    render(<StepNode {...({ id: "s1", data, selected: false } as unknown as Parameters<typeof StepNode>[0])} />);
    expect(screen.getByTestId("wait-card-words").textContent).toBe(
      "Wait until a new file named *.pdf is in C:/inbox",
    );
  });

  it("says each kind the way workflows/waits.what_words does", () => {
    expect(waitWhatWords({ time: { after_minutes: 30 } })).toBe("30 minutes have passed");
    // One unit "has passed" (the canvas's default wait is an hour).
    expect(waitWhatWords({ time: { after_minutes: 60 } })).toBe("1 hour has passed");
    expect(waitWhatWords({ time: { after_minutes: 1 } })).toBe("1 minute has passed");
    expect(waitWhatWords({ time: { after_minutes: 1440 } })).toBe("1 day has passed");
    expect(waitWhatWords({ time: { after_minutes: 1500 } })).toBe("1 day and 1 hour have passed");
    expect(waitWhatWords({ time: { at: "2026-12-06 15:00" } })).toBe("2026-12-06 15:00");
    expect(waitWhatWords({ file: { folder: "X", glob: "*" } })).toBe("a new file is in X");
    expect(waitWhatWords({ start: { kind: "email", match: "invoice" } })).toBe("an email arrives that says “invoice”");
    expect(waitWhatWords({ start: { kind: "webhook" } })).toBe("a webhook call arrives");
    expect(waitWhatWords({ time: {}, file: {} })).toBe("something");
    expect(minutesWords(43200)).toBe("30 days");
    expect(waitLimitWords(undefined, "fail")).toBe("Stops waiting after 30 days; the run then fails.");
  });
});

describe("the step panel for a Wait until", () => {
  const data = (over: Partial<StepNodeData> = {}): StepNodeData =>
    ({ name: "Wait", agent: "builder", task: "", kind: "wait_until", until: { time: { after_minutes: 60 } }, index: 1, ...over }) as StepNodeData;

  it("asks what it waits for, the limit and what happens after, and says the calm note", () => {
    const onChange = vi.fn();
    render(<NodeInspector data={data()} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    expect(screen.getByTestId("wait-fields")).toBeTruthy();
    expect(screen.getByTestId("wait-calm-note").textContent).toBe(WAIT_CALM_NOTE);
    expect(WAIT_CALM_NOTE).toBe(
      "Checks at most every 15 minutes, each counted against the run's limits, and stop near account limits.",
    );
    expect(screen.getByTestId("wait-what").textContent).toBe("Waits until 1 hour has passed.");
    // 30 days is the most, and the default.
    const days = screen.getByLabelText("Stop waiting after") as HTMLInputElement;
    expect(days.value).toBe("30");
    expect(days.max).toBe("30");
    fireEvent.change(days, { target: { value: "99" } });
    expect(onChange).toHaveBeenLastCalledWith({ timeout_minutes: 30 * 1440 });
    fireEvent.change(screen.getByLabelText("If it never happens"), { target: { value: "continue" } });
    expect(onChange).toHaveBeenLastCalledWith({ on_timeout: "continue" });
    fireEvent.change(screen.getByLabelText("Wait until"), { target: { value: "file" } });
    expect(onChange).toHaveBeenLastCalledWith({ until: { file: { folder: "", glob: "*" } } });
    // A wait is never tried again and has no group.
    const fails = screen.getByLabelText("If this step fails") as HTMLSelectElement;
    expect(Array.from(fails.options).map((o) => o.value)).toEqual(["halt", "skip"]);
    expect(screen.queryByText("Parallel group (optional)")).toBeNull();
  });

  it("shows the limit the step really has, never a rounded number of days", () => {
    expect(waitLimitUnit(43200)).toBe("days");
    expect(waitLimitUnit(120)).toBe("hours");
    expect(waitLimitUnit(2000)).toBe("minutes");
    const onChange = vi.fn();
    // A chat draft keeps 120 minutes: the panel says 2 hours, not "1 days".
    const { unmount } = render(
      <NodeInspector data={data({ timeout_minutes: 120 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />,
    );
    const n = screen.getByLabelText("Stop waiting after") as HTMLInputElement;
    const unit = screen.getByLabelText("Stop waiting after, in") as HTMLSelectElement;
    expect(n.value).toBe("2");
    expect(unit.value).toBe("hours");
    expect(n.max).toBe("720");
    fireEvent.change(n, { target: { value: "5" } });
    expect(onChange).toHaveBeenLastCalledWith({ timeout_minutes: 300 });
    // Changing the unit keeps the number: 2 hours -> 2 days.
    fireEvent.change(unit, { target: { value: "days" } });
    expect(onChange).toHaveBeenLastCalledWith({ timeout_minutes: 2880 });
    unmount();
    render(<NodeInspector data={data({ timeout_minutes: 2000 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    expect((screen.getByLabelText("Stop waiting after") as HTMLInputElement).value).toBe("2000");
    expect((screen.getByLabelText("Stop waiting after, in") as HTMLSelectElement).value).toBe("minutes");
  });

  it("a file or a check never gets a limit shorter than its looks (waits.least_limit)", () => {
    const check = (every?: number) => ({
      check: { tool: "read_file", args: {}, condition: { left: "{{result}}", op: "contains", right: "done" }, ...(every ? { every_minutes: every } : {}) },
    });
    expect(waitLeastLimit({ time: { after_minutes: 5 } })).toBe(1);
    expect(waitLeastLimit({ start: { kind: "email" } })).toBe(1);
    expect(waitLeastLimit({ file: { folder: "C:/inbox" } })).toBe(15);
    expect(waitLeastLimit(check())).toBe(15);
    expect(waitLeastLimit(check(60))).toBe(60);
    const onChange = vi.fn();
    // A file wait of 2 hours: switching to minutes gives 15, not 2.
    const file = { file: { folder: "C:/inbox", glob: "*" } };
    const { unmount } = render(
      <NodeInspector data={data({ until: file, timeout_minutes: 120 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />,
    );
    fireEvent.change(screen.getByLabelText("Stop waiting after, in"), { target: { value: "minutes" } });
    expect(onChange).toHaveBeenLastCalledWith({ timeout_minutes: 15 });
    unmount();
    render(<NodeInspector data={data({ until: file, timeout_minutes: 20 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    const n = screen.getByLabelText("Stop waiting after") as HTMLInputElement;
    expect(n.min).toBe("15");
    fireEvent.change(n, { target: { value: "5" } });
    expect(onChange).toHaveBeenLastCalledWith({ timeout_minutes: 15 });
    cleanup();
    // A time wait of 5 minutes turned into a file wait is raised to 15.
    render(<NodeInspector data={data({ timeout_minutes: 5 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    expect((screen.getByLabelText("Stop waiting after") as HTMLInputElement).min).toBe("1");
    fireEvent.change(screen.getByLabelText("Wait until"), { target: { value: "file" } });
    expect(onChange).toHaveBeenLastCalledWith({ until: { file: { folder: "", glob: "*" } }, timeout_minutes: 15 });
    cleanup();
    // A check every 60 minutes with a 60-minute limit, set to every 90: the limit follows.
    render(<NodeInspector data={data({ until: check(60), timeout_minutes: 60 })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Minutes between checks"), { target: { value: "90" } });
    expect(onChange).toHaveBeenLastCalledWith({ until: check(90), timeout_minutes: 90 });
  });

  it("a check is made no more often than every 15 minutes", () => {
    const onChange = vi.fn();
    const until = { check: { tool: "read_file", args: {}, condition: { left: "{{result}}", op: "contains", right: "done" }, every_minutes: 15 } };
    render(<NodeInspector data={data({ until })} onChange={onChange} onDelete={() => {}} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Minutes between checks"), { target: { value: "2" } });
    expect(onChange).toHaveBeenLastCalledWith({ until: { check: { ...until.check, every_minutes: 15 } } });
  });

  it("choosing Wait until on another step starts it waiting an hour, with no group or retry", () => {
    const onChange = vi.fn();
    render(
      <NodeInspector
        data={{ name: "S", agent: "builder", task: "", kind: "agent", group: "g", on_failure: "retry" } as StepNodeData}
        onChange={onChange}
        onDelete={() => {}}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /^Wait until/ }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "wait_until",
      until: { time: { after_minutes: 60 } },
      group: null,
      on_failure: "halt",
    });
  });
});

describe("a run that waits", () => {
  const run = (status: string): WorkflowRun =>
    ({
      id: "r9",
      workflow_name: "after the file",
      status,
      steps_json: JSON.stringify([WAIT, NOTE]),
      outputs_json: JSON.stringify({ "Wait for the file": { status: "waiting", kind: "wait_until", summary: "Waiting until a new file named *.pdf is in C:/inbox." } }),
      waiting_json: JSON.stringify({ kind: "until", until: "file", line: "Waiting until a new file named *.pdf is in C:/inbox." }),
    }) as unknown as WorkflowRun;

  it("reads Waiting in calm cyan, is still live, and never reads as a question", () => {
    expect(statusWords("waiting_until")).toEqual({ word: "Waiting", tone: "cyan" });
    expect(statusWords("waiting").word).toBe("Waiting for you");
    expect(scheduleRunWords("waiting")).toEqual({ word: "Waiting", tone: "cyan" });
    expect(LIVE_WORKFLOW_STATUSES.has("waiting_until")).toBe(true);
    expect(WORKFLOW_RUN_TERMINAL.has("waiting_until")).toBe(false);
    expect(waitingUntilLine(run("waiting_until"))).toBe("Waiting until a new file named *.pdf is in C:/inbox.");
    expect(waitingUntilLine(run("waiting"))).toBeNull();
  });

  it("the live strip says what it waits for, and the step reads Waiting, not waiting on you", () => {
    expect(runStepViews(run("waiting_until")).map((v) => [v.name, v.status])).toEqual([
      ["Wait for the file", "waiting_until"],
      ["Tell me", "pending"],
    ]);
    render(<RunProgress run={run("waiting_until")} onCancel={() => {}} cancelling={false} />);
    expect(screen.getByTestId("run-wait-line").textContent).toBe(
      "Waiting until a new file named *.pdf is in C:/inbox. It carries on by itself.",
    );
    expect(screen.queryByText(/waiting on you/)).toBeNull();
    expect(screen.queryByTestId("run-ask-gate")).toBeNull();
    // It can still be stopped from here.
    expect(screen.getByRole("button", { name: /Cancel/ })).toBeTruthy();
  });

  it("the chat's run card says Waiting and the line, and reads the run once a minute", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    getMock.mockResolvedValue(run("waiting_until"));
    render(<WorkflowRunChip runId="r9" name="after the file" events={[]} />);
    await waitFor(() => expect(screen.getByTestId("draft-wait-line").textContent).toContain("It carries on by itself."));
    expect(screen.getByText("Waiting")).toBeTruthy();
    const reads = getMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(getMock.mock.calls.length, "a waiting run was read every 2 seconds").toBe(reads);
    await vi.advanceTimersByTimeAsync(WAIT_POLL_MS);
    expect(getMock.mock.calls.length).toBeGreaterThan(reads);
  });

  it("the draft card says what a wait waits for before anything runs", () => {
    const draft = { name: "after-the-file", description: "", steps: [WAIT, NOTE] } as unknown as WorkflowDraft;
    render(<WorkflowDraftCard draft={draft} events={[]} />);
    expect(screen.getByText("Wait until")).toBeTruthy();
    expect(screen.getByText("Wait until a new file named *.pdf is in C:/inbox")).toBeTruthy();
    expect(screen.queryByText("Unknown step")).toBeNull();
  });
});
