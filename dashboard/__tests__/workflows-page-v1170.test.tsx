import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

/**
 * v1.170.0 P7 — workflows page: starter catalog + run-history resume.
 *
 * What is guarded, each with a silent failure mode:
 *
 *  - the STARTER CATALOG is internally consistent: unique names, unique step
 *    names per starter (templating keys on them), every {{ref}} points at an
 *    EARLIER step in the same starter (a typo'd ref resolves to nothing at run
 *    time and the step silently gets an empty value), every starter teaches an
 *    ask/notify kind, and exactly one carries `expect` (contract 8);
 *  - loading a starter dispatches `ij:load-workflow` with a DEEP-copied
 *    detail — nothing is saved (suggest-don't-act), and canvas edits must
 *    never mutate the shared catalog;
 *  - prominence is honest: no saved workflows → expanded cards; some →
 *    collapsed Templates section; loading/offline → collapsed too, because
 *    "you have nothing yet" on an unanswered fetch is a guess, not a fact;
 *  - run history: `interrupted` rows get a Resume button that POSTs contract
 *    4's route and reloads; a 409 shows the server's message instead of
 *    pretending; `resuming` renders live (cyan) and `waiting`/`interrupted`
 *    amber while terminal statuses keep their shared tones;
 *  - the table keeps itself fresh while any run is LIVE per the shared
 *    WORKFLOW_RUN_TERMINAL set (a resumed run emits no completion event until
 *    the very end), and stops polling when everything is terminal;
 *  - the page actually MOUNTS the new section (deleting the call site must
 *    fail a test, not just the unit specs).
 */

const api = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    calls: [] as string[],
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
  get: (path: string) => {
    api.calls.push(path);
    const r = api.responses[path];
    if (r === undefined) {
      return Promise.reject(new api.FakeApiError(`unmocked GET ${path}`, 0));
    }
    if (r instanceof api.FakeApiError) return Promise.reject(r);
    return Promise.resolve(r);
  },
  post: (path: string, body?: unknown) => {
    api.posts.push({ path, body });
    const r = api.postResponses[path];
    if (r instanceof api.FakeApiError) return Promise.reject(r);
    return Promise.resolve(r ?? {});
  },
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

// The heavy neighbors — this file pins the page's new sections and their
// WIRING, not the reactflow editor or the arrival animation.
vi.mock("@/components/workflow/WorkflowCanvas", () => ({
  default: () => <div data-testid="canvas-stub" />,
}));
vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));

// A Next page file may export NOTHING beyond its default (the .next/types
// build check rejects extra exports), so the pure helpers live in starters.ts
// and the sections are exercised through the page's default export.
import WorkflowsPage from "@/app/workflows/page";
import {
  STARTERS,
  isLiveRun,
  runBadgeTone,
  starterKindSummary,
  starterLoadDetail,
  stepKindHint,
  type StarterStep,
} from "@/components/workflow/starters";
import { WORKFLOW_RUN_TERMINAL, type WorkflowRun } from "@/lib/types";
import { statusWords } from "@/lib/statusWords";

const RUNS_PATH = "/workflows/runs?limit=50";

beforeEach(() => {
  window.scrollTo = vi.fn();
  // jsdom elements have no scrollTo — the builder-chat thread autoscrolls.
  window.HTMLElement.prototype.scrollTo = vi.fn();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  api.calls = [];
  api.posts = [];
  api.responses = {};
  api.postResponses = {};
});

/* ------------------------------------------------------- catalog integrity */

/** Every step of a starter, the steps inside its blocks too (09-b). */
function everyStep(steps: StarterStep[]): StarterStep[] {
  return steps.flatMap((st) => [
    st,
    ...everyStep((st.steps ?? []) as StarterStep[]),
    ...everyStep((st.else_steps ?? []) as StarterStep[]),
  ]);
}

describe("starter catalog", () => {
  it("ships 6 starters with unique names and 2+ named steps each", () => {
    // 09-b added "look-at-every-file", the starter with each block.
    expect(STARTERS).toHaveLength(6);
    expect(new Set(STARTERS.map((s) => s.name)).size).toBe(6);
    for (const s of STARTERS) {
      expect(s.title).toBeTruthy();
      expect(s.description).toBeTruthy();
      expect(s.blurb).toBeTruthy();
      expect(s.steps.length).toBeGreaterThanOrEqual(2);
      for (const st of s.steps) expect(st.name.trim()).toBeTruthy();
    }
  });

  it("step names are unique within a starter — templating keys on them", () => {
    for (const s of STARTERS) {
      const names = everyStep(s.steps).map((st) => st.name);
      expect(new Set(names).size).toBe(names.length);
    }
  });

  it("every step kind is one of the engine's four, or an If or a For each (09-b)", () => {
    for (const s of STARTERS)
      for (const st of everyStep(s.steps))
        expect(["agent", "tool", "ask", "notify", "if", "for_each"]).toContain(st.kind ?? "agent");
  });

  it("every {{ref}} in a task/message/args points at an EARLIER step", () => {
    const rx = /\{\{\s*([^{}]+?)\s*\}\}/g;
    // 09-b: inside a block a step sees the steps before the block and the
    // ones before it in its own list; inside a For each, its item too.
    const walk = (name: string, steps: StarterStep[], before: Set<string>, inEach: boolean) => {
      const seen = new Set(before);
      for (const st of steps) {
        const cond = (st.condition ?? {}) as { left?: string; right?: string };
        const over = (st.over ?? {}) as { from?: string };
        const text = [
          st.task ?? "",
          st.message ?? "",
          JSON.stringify(st.args ?? {}),
          cond.left ?? "",
          cond.right ?? "",
          over.from ?? "",
        ].join("\n");
        for (const m of text.matchAll(rx)) {
          const head = m[1].split(".")[0];
          if (inEach && (head === "item" || head === "index")) continue;
          expect(seen, `${name} / ${st.name} references {{${m[1]}}}`).toContain(m[1]);
        }
        if (st.kind === "if" || st.kind === "for_each") {
          const each = inEach || st.kind === "for_each";
          walk(name, (st.steps ?? []) as StarterStep[], seen, each);
          walk(name, (st.else_steps ?? []) as StarterStep[], seen, each);
        }
        seen.add(st.name);
      }
    };
    for (const s of STARTERS) walk(s.name, s.steps, new Set(), false);
  });

  it("every starter includes an ask or notify step; tool steps name a tool", () => {
    for (const s of STARTERS) {
      expect(
        s.steps.some((st) => st.kind === "ask" || st.kind === "notify"),
        s.name,
      ).toBe(true);
      for (const st of everyStep(s.steps))
        if (st.kind === "tool") expect(st.tool, `${s.name} / ${st.name}`).toBeTruthy();
    }
  });

  it("exactly one starter carries an expect block (contract 8), on its writing step", () => {
    const withExpect = STARTERS.filter((s) => s.steps.some((st) => st.expect));
    expect(withExpect.map((s) => s.name)).toEqual(["client-intake-triage"]);
    const step = withExpect[0].steps.find((st) => st.expect)!;
    expect(step.expect).toEqual({ files: ["intake-summary.md"] });
    // The expectation names the very file the step's task promises to write.
    expect(step.task).toContain("intake-summary.md");
  });

  it("starterKindSummary tells the card what the run will do", () => {
    const intake = STARTERS.find((s) => s.name === "client-intake-triage")!;
    expect(starterKindSummary(intake)).toBe(
      "5 steps · asks you · notifies you · verified output",
    );
    const research = STARTERS.find((s) => s.name === "research-then-review")!;
    expect(starterKindSummary(research)).toBe("4 steps · asks you");
  });

  it("starterLoadDetail deep-copies — canvas edits can never mutate the catalog", () => {
    const s = STARTERS[0];
    const detail = starterLoadDetail(s);
    expect(detail.name).toBe(s.name);
    expect(detail.steps).toEqual(s.steps); // expect survives the copy
    expect(detail.steps).not.toBe(s.steps);
    detail.steps[0].name = "mutated";
    (detail.steps[0].args as Record<string, unknown>).path = "elsewhere";
    expect(s.steps[0].name).not.toBe("mutated");
    expect((s.steps[0].args as Record<string, unknown>).path).toBe(".");
  });

  it("every list_folder step points at the run workspace root ('.')", () => {
    // The engine gives an UNPINNED run a fresh empty temp dir as its tool
    // workspace (engine.py tool_workspace) and a pinned run the project's
    // folder — NEITHER contains a subfolder like "uploads", so a relative
    // subpath + on_failure halt deterministically kills the run at step 1 on
    // every default install. A starter must run out of the box: "." (the
    // workspace itself) is the only path that exists in both cases.
    for (const s of STARTERS)
      for (const st of everyStep(s.steps)) {
        if (st.kind === "tool" && st.tool === "list_folder")
          expect(
            (st.args as Record<string, unknown> | undefined)?.path,
            `${s.name} / ${st.name}`,
          ).toBe(".");
        // 09-b: a For each over a folder lists it the same way.
        const files = (st.over as { files?: { folder?: string } } | undefined)?.files;
        if (st.kind === "for_each" && files) expect(files.folder, `${s.name} / ${st.name}`).toBe(".");
      }
  });

  it("no template ever references a step that can be skipped over", () => {
    // render_template resolves {{Step}} to outputs[step].summary REGARDLESS of
    // status — a step with on_failure "skip" that fails leaves its ERROR text
    // as the summary, and any later step interpolating it ships that failure
    // text as if it were the deliverable (e.g. a notify labeled "Weekly
    // digest:" carrying "expectation failed: …"). Skippable steps therefore
    // must never be referenced downstream in the catalog.
    const rx = /\{\{\s*([^{}]+?)\s*\}\}/g;
    for (const s of STARTERS) {
      const skippable = new Set(
        s.steps.filter((st) => st.on_failure === "skip").map((st) => st.name),
      );
      for (const st of s.steps) {
        const text = [st.task ?? "", st.message ?? "", JSON.stringify(st.args ?? {})].join(
          "\n",
        );
        for (const m of text.matchAll(rx)) {
          const ref = m[1].replace(/\.data$/, "");
          expect(
            skippable.has(ref),
            `${s.name} / ${st.name} references skippable {{${ref}}}`,
          ).toBe(false);
        }
      }
    }
  });

  it("StepExpect has ONE declaration — starters re-exports P6's, no local copy", () => {
    // Two byte-identical interface copies drift exactly the way the five
    // WorkflowStep copies did; runtime can't see a type, so pin the SOURCE.
    // vitest runs with cwd = dashboard/ (import.meta.url is jsdom-rewritten
    // to an http: URL here, so resolve from cwd instead).
    const src = readFileSync(
      resolve(process.cwd(), "components", "workflow", "starters.ts"),
      "utf8",
    );
    expect(src).not.toMatch(/interface\s+StepExpect/);
    expect(src).toMatch(
      /export type \{ StepExpect \} from "@\/components\/workflow\/agents"/,
    );
  });
});

/* --------------------------------------------------------- pure page helpers */

describe("isLiveRun", () => {
  it("live for every non-terminal status, via the SHARED terminal set", () => {
    for (const s of ["running", "waiting", "resuming"]) {
      expect(isLiveRun({ status: s })).toBe(true);
      expect(WORKFLOW_RUN_TERMINAL.has(s)).toBe(false);
    }
    for (const s of WORKFLOW_RUN_TERMINAL) expect(isLiveRun({ status: s })).toBe(false);
  });

  it("absent/blank status is NOT live — a malformed row must not poll forever", () => {
    expect(isLiveRun({})).toBe(false);
    expect(isLiveRun({ status: "" })).toBe(false);
  });
});

describe("runBadgeTone", () => {
  it("resuming is live-cyan; waiting/interrupted need the user (amber)", () => {
    expect(runBadgeTone("resuming")).toBe("cyan");
    expect(runBadgeTone("waiting")).toBe("amber");
    expect(runBadgeTone("interrupted")).toBe("amber");
  });

  it("everything else keeps the shared default tone (returns undefined)", () => {
    expect(runBadgeTone("completed")).toBeUndefined();
    expect(runBadgeTone("running")).toBeUndefined();
    expect(runBadgeTone("failed")).toBeUndefined();
    expect(runBadgeTone(undefined)).toBeUndefined();
  });
});

describe("stepKindHint", () => {
  it("names what a non-agent step IS; agent steps get no hint", () => {
    expect(stepKindHint({ name: "s", kind: "tool", tool: "list_folder" })).toBe(
      "tool: list_folder",
    );
    expect(stepKindHint({ name: "s", kind: "tool" })).toBe("tool");
    expect(stepKindHint({ name: "s", kind: "ask" })).toBe("asks you");
    expect(stepKindHint({ name: "s", kind: "notify" })).toBe("notify");
    expect(stepKindHint({ name: "s", kind: "agent" })).toBeNull();
    expect(stepKindHint({ name: "s" })).toBeNull();
  });
});

/* -------------------------------------------------------- StarterTemplates */

describe("StarterTemplates (via the page)", () => {
  it("no saved workflows → expanded cards, and a click loads (NOT saves) a starter", async () => {
    api.responses["/workflows"] = { workflows: [] };
    api.responses[RUNS_PATH] = { runs: [] };
    const seen: unknown[] = [];
    const onLoad = (e: Event) => seen.push((e as CustomEvent).detail);
    window.addEventListener("ij:load-workflow", onLoad);
    try {
      render(<WorkflowsPage />);

      expect(await screen.findByText(/No saved workflows yet/)).toBeInTheDocument();
      const buttons = screen.getAllByText("Load into editor");
      expect(buttons).toHaveLength(STARTERS.length);
      // v1.316.0: scoped to the Templates card — the quick start above the
      // canvas now ALSO offers each starter by title (one press, same event).
      const templates = screen.getByRole("heading", { name: /^Templates/ }).closest("section")!;
      expect(within(templates as HTMLElement).getByText("Client intake triage")).toBeInTheDocument();
      expect(
        screen.getByText("5 steps · asks you · notifies you · verified output"),
      ).toBeInTheDocument();

      fireEvent.click(buttons[0]);
      expect(seen).toHaveLength(1);
      const detail = seen[0] as { name: string; steps: unknown[] };
      expect(detail.name).toBe("client-intake-triage");
      expect(detail.steps).toHaveLength(5);
      // Loading NEVER saves — no POST left this component.
      expect(api.posts).toHaveLength(0);
      expect(window.scrollTo).toHaveBeenCalled();
      // v1.329.0 (calm chat wave 9, K3): plain copy, no dash aside.
      expect(
        screen.getByText("Loaded above. Press Save to keep it."),
      ).toBeInTheDocument();
    } finally {
      window.removeEventListener("ij:load-workflow", onLoad);
    }
  });

  it("auto-expanded empty state can still be collapsed by hand", async () => {
    api.responses["/workflows"] = { workflows: [] };
    api.responses[RUNS_PATH] = { runs: [] };
    render(<WorkflowsPage />);
    expect(await screen.findByText(/No saved workflows yet/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Hide"));
    expect(screen.queryByText("Load into editor")).toBeNull();
    // v1.329.0 (calm chat wave 9, K3): plain copy, no dash aside.
    expect(screen.getByText(/starter workflows: client intake/)).toBeInTheDocument();
  });

  it("with saved workflows the section is collapsed but reachable", async () => {
    api.responses["/workflows"] = { workflows: [{ name: "mine" }] };
    api.responses[RUNS_PATH] = { runs: [] };
    render(<WorkflowsPage />);

    const show = await screen.findByText(`Show ${STARTERS.length}`);
    expect(screen.queryByText("Load into editor")).toBeNull();
    fireEvent.click(show);
    expect(screen.getAllByText("Load into editor")).toHaveLength(STARTERS.length);
    // The empty-state claim must NOT show — the user HAS workflows.
    expect(screen.queryByText(/No saved workflows yet/)).toBeNull();
  });

  it("offline stays collapsed — 'you have nothing yet' must not be guessed", async () => {
    // /workflows unmocked → the fetch rejects with status 0.
    render(<WorkflowsPage />);
    await waitFor(() => expect(api.calls).toContain("/workflows"));
    expect(screen.queryByText("Load into editor")).toBeNull();
    // Reachable by hand, but even then without the empty-state claim.
    fireEvent.click(screen.getByText(`Show ${STARTERS.length}`));
    expect(screen.getAllByText("Load into editor")).toHaveLength(STARTERS.length);
    expect(screen.queryByText(/No saved workflows yet/)).toBeNull();
  });
});

/* ------------------------------------------------------------- RunHistory */

function run(over: Partial<WorkflowRun> = {}): WorkflowRun {
  return {
    id: "r1",
    workflow_name: "intake",
    status: "completed",
    started_at: "2026-08-12T10:00:00Z",
    steps_json: JSON.stringify([
      { name: "Scan", kind: "tool", tool: "list_folder" },
      { name: "Triage", kind: "agent", agent: "planner" },
      { name: "Check", kind: "ask", message: "ok?" },
    ]),
    outputs_json: "{}",
    session_ids_json: "[]",
    ...over,
  } as WorkflowRun;
}

/** Render the page with the Templates section collapsed (saved defs exist) so
 *  only the run-history strings are on screen for these assertions. */
function renderHistory() {
  api.responses["/workflows"] = { workflows: [{ name: "mine" }] };
  return render(<WorkflowsPage />);
}

describe("RunHistory (via the page)", () => {
  it("interrupted rows get Resume: POST contract 4's route, then reload", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ status: "interrupted" })] };
    renderHistory();

    const resume = await screen.findByText("Resume");
    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    fireEvent.click(resume);
    await waitFor(() =>
      expect(api.posts.map((p) => p.path)).toContain("/workflows/runs/r1/resume"),
    );
    // Success reloads the table so the new status shows.
    await waitFor(() =>
      expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before),
    );
  });

  it("a 409 shows the server's honest message AND reloads the stale row", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ status: "interrupted" })] };
    api.postResponses["/workflows/runs/r1/resume"] = new api.FakeApiError(
      "run r1 is not interrupted (status: completed)",
      409,
    );
    renderHistory();

    const resume = await screen.findByText("Resume");
    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    fireEvent.click(resume);
    expect(
      await screen.findByText("run r1 is not interrupted (status: completed)"),
    ).toBeInTheDocument();
    // The 409 is proof the local record is stale ("interrupted" is terminal —
    // no poll ever corrects it): without a refetch the row keeps rendering an
    // active Resume button that contradicts the error message beside it.
    await waitFor(() =>
      expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before),
    );
  });

  it("completed rows offer no Resume button", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ status: "completed" })] };
    renderHistory();
    expect(await screen.findByText("intake")).toBeInTheDocument();
    expect(screen.queryByText("Resume")).toBeNull();
  });

  // Next leaps 44-b: a run another app started after the owner's card says
  // which app, in the origin chip's words; any other run says nothing.
  it("a run another app started says so under its name; a person's or a schedule's says nothing", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({ id: "r1", started_by: "app:claude-desktop" }),
        run({ id: "r2", started_by: "person" }),
        run({ id: "r3", started_by: "" }),
        run({ id: "r4", started_by: "app:not-an-app" }),
      ],
    };
    renderHistory();
    await waitFor(() => expect(screen.getAllByText("intake")).toHaveLength(4));
    expect(screen.getAllByTestId("run-from-app").map((n) => n.textContent)).toEqual(["From Claude desktop"]);
  });

  // v1.455.0 (Wave F, item 16): a failed row says why without being opened,
  // and starts again from here.
  it("a failed row shows its FIRST failed step's words collapsed, and Run again posts the saved workflow with its inputs", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({
          id: "r-fail",
          status: "failed",
          outputs_json: JSON.stringify({
            client: { status: "completed", summary: "Acme", kind: "input" },
            Scan: { status: "completed", summary: "12 files" },
            Triage: { status: "failed", summary: "The planner could not read the folder.\nMore detail here." },
            Check: { status: "failed", summary: "later failure" },
          }),
        }),
        run({ id: "r-ok", status: "completed" }),
      ],
    };
    renderHistory();
    const line = await screen.findByTestId("run-failed-step-r-fail");
    expect(line.textContent).toBe("Triage failed: The planner could not read the folder.");
    expect(screen.queryByTestId("run-failed-step-r-ok")).toBeNull();
    expect(screen.queryByTestId("run-again-r-ok")).toBeNull();
    fireEvent.click(screen.getByTestId("run-again-r-fail"));
    await waitFor(() =>
      expect(api.posts.find((p) => p.path === "/workflows/run")?.body).toEqual({
        name: "intake",
        inputs: { client: "Acme" },
      }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("run-again-note-r-fail").textContent).toBe(
        "Started again. The new run is at the top.",
      ),
    );
  });

  it("a part-failed row (a step failed, the rest went on) gets the same line and Run again", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({
          id: "r-part",
          status: "completed_with_failures",
          outputs_json: JSON.stringify({ Scan: { status: "failed", summary: "" } }),
        }),
      ],
    };
    renderHistory();
    expect((await screen.findByTestId("run-failed-step-r-part")).textContent).toBe("Scan failed.");
    expect(screen.getByTestId("run-again-r-part").textContent).toBe("Run again");
  });

  it("a Run again the server refuses says why in plain words (a 5xx never shows engine text)", async () => {
    api.responses[RUNS_PATH] = {
      runs: [run({ id: "r-fail", status: "failed", outputs_json: JSON.stringify({ Scan: { status: "failed", summary: "x" } }) })],
    };
    api.postResponses["/workflows/run"] = new api.FakeApiError("internal error [err_1]: KeyError: steps", 500);
    renderHistory();
    fireEvent.click(await screen.findByTestId("run-again-r-fail"));
    await waitFor(() =>
      expect(screen.getByTestId("run-again-note-r-fail").textContent).toBe("Couldn't run it again. Try again."),
    );
  });

  // v1.449.0 (plan 0h.5 item 12): Stop on every live row.
  it("a running row and a waiting row get Stop: POST the cancel route, then reload; terminal rows get none", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({ id: "r-run", status: "running" }),
        run({ id: "r-wait", status: "waiting", waiting_json: JSON.stringify({ step: "Approve", message: "Go?" }) }),
        run({ id: "r-done", status: "completed" }),
        run({ id: "r-part", status: "completed_with_failures" }),
        run({ id: "r-cut", status: "interrupted" }),
      ],
    };
    renderHistory();
    const stop = await screen.findByTestId("run-stop-r-run");
    expect(stop.textContent).toBe("Stop");
    expect(screen.getByTestId("run-stop-r-wait").textContent).toBe("Stop");
    // (review) a parked run is stopped without an answer: the press says so.
    expect(screen.getByTestId("run-stop-r-wait").getAttribute("title")).toMatch(/question .* dropped/);
    expect(stop.getAttribute("title")).toBe("Stops the run before its next step.");
    expect(screen.queryByTestId("run-stop-r-done")).toBeNull();
    expect(screen.queryByTestId("run-stop-r-part")).toBeNull();
    // An interrupted run has Resume, never Stop (nothing runs).
    expect(screen.queryByTestId("run-stop-r-cut")).toBeNull();
    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    fireEvent.click(stop);
    await waitFor(() => expect(api.posts.map((p) => p.path)).toContain("/workflows/runs/r-run/cancel"));
    await waitFor(() => expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before));
  });

  it("the row follows the Stop: a run the daemon now reports `cancelling` reads Stopping and offers no second Stop", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ id: "r-run", status: "running" })] };
    renderHistory();
    fireEvent.click(await screen.findByTestId("run-stop-r-run"));
    api.responses[RUNS_PATH] = { runs: [run({ id: "r-run", status: "cancelling" })] };
    await waitFor(() => expect(api.posts.map((p) => p.path)).toContain("/workflows/runs/r-run/cancel"));
    expect(await screen.findByText(statusWords("cancelling").word)).toBeInTheDocument();
    expect(statusWords("cancelling").word).toBe("Stopping");
    await waitFor(() => expect(screen.queryByTestId("run-stop-r-run")).toBeNull());
  });

  it("a 409 (the run already ended) shows the server's words beside the row AND reloads it", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ id: "r-run", status: "running" })] };
    api.postResponses["/workflows/runs/r-run/cancel"] = new api.FakeApiError("run already completed", 409);
    renderHistory();
    const stop = await screen.findByTestId("run-stop-r-run");
    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    fireEvent.click(stop);
    expect((await screen.findByTestId("run-stop-error-r-run")).textContent).toBe("run already completed");
    await waitFor(() => expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before));
  });

  it("resuming renders live-cyan; waiting amber; completed keeps green", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({ id: "a", status: "resuming" }),
        run({ id: "b", status: "waiting" }),
        run({ id: "c", status: "completed" }),
      ],
    };
    renderHistory();

    // v1.330.0 (calm chat wave 11): the run history draws the CALM Badge, so
    // the tone moved from the words to the dot (accent / warn / success
    // tokens, which deepen on the light Marks). The words are neutral.
    const dot = (word: string) => {
      const chip = screen.getByText(word);
      expect(chip.getAttribute("data-badge-variant"), word).toBe("calm");
      return chip.querySelector("span")?.className ?? "";
    };
    // v1.352.0 (G17, updated on purpose): the one status table's words
    // ("resuming" / "waiting" / "completed" were the raw ids); the tones are
    // unchanged.
    await screen.findByText("Resuming");
    expect(dot("Resuming")).toContain("bg-accent");
    expect(dot("Waiting for you")).toContain("bg-tone-warn");
    expect(dot("Done")).toContain("bg-tone-success");
  });

  it("v1.352.0 (G17): a stopped run reads Stopped in slate, a failed one Failed in red", async () => {
    api.responses[RUNS_PATH] = {
      runs: [run({ id: "a", status: "cancelled" }), run({ id: "b", status: "failed" })],
    };
    renderHistory();
    const chip = await screen.findByText("Stopped");
    expect(chip.getAttribute("data-badge-variant")).toBe("calm");
    expect(chip.querySelector("span")?.className ?? "").toContain("bg-zinc-500");
    expect(screen.getByText("Failed").querySelector("span")?.className ?? "").toContain("bg-tone-danger");
    expect(screen.queryByText("cancelled")).toBeNull();
  });

  it("v1.352.0 (G17, review): an opened run's STEP badges say the same words, never the raw ids", async () => {
    api.responses[RUNS_PATH] = {
      runs: [
        run({
          status: "interrupted",
          outputs_json: JSON.stringify({
            Scan: { status: "completed" },
            Triage: { status: "cancelled" },
          }),
        }),
      ],
    };
    renderHistory();
    fireEvent.click(await screen.findByText("intake"));
    // Scan finished, Triage was stopped, Check has no output yet.
    const stopped = await screen.findByText("Stopped");
    expect(stopped.getAttribute("data-badge-variant")).toBe("calm");
    expect(stopped.querySelector("span")?.className ?? "").toContain("bg-zinc-500");
    expect(screen.getByText("Done").querySelector("span")?.className ?? "").toContain("bg-tone-success");
    expect(screen.getByText("Pending")).toBeInTheDocument();
    for (const raw of ["completed", "cancelled", "pending"]) {
      expect(screen.queryByText(raw)).toBeNull();
    }
  });

  it("polls while a run is live, using the shared terminal set", async () => {
    // Fake timers BEFORE render — the interval must be scheduled on the fake
    // clock or advancing it proves nothing.
    vi.useFakeTimers();
    api.responses[RUNS_PATH] = { runs: [run({ status: "running" })] };
    renderHistory();
    await act(async () => {}); // flush the initial fetch
    expect(screen.getByText("intake")).toBeInTheDocument();

    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    await act(async () => {}); // flush the reload fetch
    expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before);
  });

  it("does NOT poll when every run is terminal", async () => {
    vi.useFakeTimers();
    api.responses[RUNS_PATH] = {
      runs: [run({ id: "a", status: "completed" }), run({ id: "b", status: "interrupted" })],
    };
    renderHistory();
    await act(async () => {});
    expect(screen.getAllByText("intake")).toHaveLength(2);

    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    await act(async () => {
      vi.advanceTimersByTime(12000);
    });
    await act(async () => {});
    expect(api.calls.filter((p) => p === RUNS_PATH).length).toBe(before);
  });

  it("09-c: a run that waits until something says what for, reads Waiting, and is read once a minute", async () => {
    vi.useFakeTimers();
    api.responses[RUNS_PATH] = {
      runs: [
        run({
          status: "waiting_until",
          steps_json: JSON.stringify([
            { name: "Wait", kind: "wait_until", until: { time: { after_minutes: 30 } } },
            { name: "Tell", kind: "notify", message: "done" },
          ]),
          outputs_json: JSON.stringify({ Wait: { status: "waiting", kind: "wait_until", summary: "Waiting until 30 minutes have passed." } }),
          waiting_json: JSON.stringify({ kind: "until", line: "Waiting until 30 minutes have passed." }),
        } as Partial<WorkflowRun>),
      ],
    };
    renderHistory();
    await act(async () => {});
    expect(screen.getByTestId("run-wait-line-r1").textContent).toBe(
      "Waiting until 30 minutes have passed. It carries on by itself.",
    );
    expect(screen.getByTestId("run-stop-r1").getAttribute("title")).toBe(
      "Stops the run now; it stops waiting and does nothing more.",
    );
    expect(screen.queryByText("Waiting for you")).toBeNull();
    expect(screen.getAllByText("Waiting").length).toBeGreaterThan(0);
    const before = api.calls.filter((p) => p === RUNS_PATH).length;
    await act(async () => {
      vi.advanceTimersByTime(12000);
    });
    await act(async () => {});
    expect(api.calls.filter((p) => p === RUNS_PATH).length, "a wait was read every 5 seconds").toBe(before);
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    await act(async () => {});
    expect(api.calls.filter((p) => p === RUNS_PATH).length).toBeGreaterThan(before);
  });

  it("an expanded row names what each step IS (tool / ask hints)", async () => {
    api.responses[RUNS_PATH] = { runs: [run({ status: "interrupted" })] };
    renderHistory();

    fireEvent.click(await screen.findByText("intake"));
    expect(await screen.findByText(/tool: list_folder/)).toBeInTheDocument();
    expect(screen.getByText(/asks you/)).toBeInTheDocument();
    expect(screen.getByText(/planner/)).toBeInTheDocument();
    expect(
      screen.getByText(/Resume continues from the first unfinished step/),
    ).toBeInTheDocument();
  });
});

/* ------------------------------------------------------------- page wiring */

describe("WorkflowsPage", () => {
  it("mounts canvas, templates, builder chat and run history", async () => {
    api.responses["/workflows"] = { workflows: [] };
    api.responses[RUNS_PATH] = { runs: [] };
    render(<WorkflowsPage />);

    expect(screen.getByTestId("canvas-stub")).toBeInTheDocument();
    expect(await screen.findByText(/No saved workflows yet/)).toBeInTheDocument();
    expect(screen.getByText("Build with chat")).toBeInTheDocument();
    expect(await screen.findByText(/No workflow runs yet/)).toBeInTheDocument();
  });
});

/* --------------------------------------------- v1.222.0: saved list mounts */

describe("saved workflows list (v1.222.0)", () => {
  it("the page MOUNTS the saved list with a visible Delete per row", async () => {
    api.responses["/workflows"] = {
      workflows: [{ name: "mine", steps_json: "[]" }],
    };
    api.responses[RUNS_PATH] = { runs: [] };
    render(<WorkflowsPage />);
    expect(await screen.findByTestId("saved-workflows")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete mine" })).toBeInTheDocument();
  });
});

/* ------------------------------------------- v1.225.0: run honesty notes */

describe("run notes (v1.225.0)", () => {
  it("a run whose pinned folder was missing says so when expanded", async () => {
    api.responses["/workflows"] = { workflows: [{ name: "mine", steps_json: "[]" }] };
    api.responses[RUNS_PATH] = {
      runs: [
        run({
          status: "completed",
          notes_json: JSON.stringify([
            "project “Acme” has no folder at C:\gone any more — its steps ran in a scratch workspace, NOT in the project folder; update the folder on the project page and run again",
          ]),
        }),
      ],
    };
    render(<WorkflowsPage />);
    expect(screen.queryByTestId("run-note")).not.toBeInTheDocument();
    fireEvent.click(await screen.findByText("intake"));
    expect(await screen.findByTestId("run-note")).toHaveTextContent(/scratch workspace/);
  });

  it("an older daemon without notes_json shows nothing extra", async () => {
    api.responses["/workflows"] = { workflows: [{ name: "mine", steps_json: "[]" }] };
    api.responses[RUNS_PATH] = { runs: [run({ status: "completed" })] };
    render(<WorkflowsPage />);
    fireEvent.click(await screen.findByText("intake"));
    await waitFor(() => expect(screen.getByText("Scan")).toBeInTheDocument());
    expect(screen.queryByTestId("run-note")).not.toBeInTheDocument();
  });
});
