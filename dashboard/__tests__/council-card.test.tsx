/**
 * Next leaps 23-a — THE COUNCIL WITH TOOLS, FROM CHAT › CODE, on the screen
 * (components/council/CouncilStartCard, HarnessTryOn, HarnessSession,
 * HarnessAttempts; lib/council, lib/buildAttempts), driven through the REAL
 * session view against a fetch double and a mocked lib/api:
 *
 *  - the chip reads "Council…" and lists the signed-in coding tools ABOVE
 *    the models (never a signed-out one, none under Local only);
 *  - a council with a tool in it asks for its START CARD first (nothing is
 *    streamed): every seat with its place and cost words, the usage line,
 *    the check; Start sends ONLY the card's plan id to `/council/start`;
 *    Cancel leaves the words and the picks in the box; a refusal is said;
 *  - the result card shows a tool attempt's "Open its session" and the
 *    council's same check ("Same check passed (14 of 14)");
 *  - a council of models only starts at once, as before (`try_on`).
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
    gets: {} as Record<string, unknown | ((path: string) => unknown)>,
    calls: [] as { method: string; path: string; body?: unknown }[],
    postAnswers: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => {
  const answer = (method: string, path: string, body?: unknown) => {
    api.calls.push({ method, path, body });
    const hit = method === "GET" ? api.gets[path] : api.postAnswers[`${method} ${path}`];
    const value = typeof hit === "function" ? (hit as (p: string) => unknown)(path) : hit;
    if (value instanceof Error) return Promise.reject(value);
    if (value === undefined && method === "GET") return Promise.reject(new api.ApiError(`unmocked ${path}`, 404));
    return Promise.resolve(value ?? {});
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

const MODELS = [
  { provider: "codex-cli", model: "gpt-5.5", label: "GPT-5.5 (Codex)", available: true, on_this_network: false },
  { provider: "ollama", model: "glm-local", label: "glm-local", available: true, on_this_network: true },
  { provider: "mock", model: "mock-1", available: true },
];
vi.mock("@/lib/useModels", () => ({ useModels: () => ({ models: MODELS, usable: MODELS, loading: false }) }));
vi.mock("@/components/terminal/FilesPanel", () => ({
  FilesPanel: ({ folder }: { folder: string | null }) => <div data-testid="files-panel">{folder}</div>,
}));

import { HarnessSession } from "@/components/harness/HarnessSession";
import type { SessionTerminalApi } from "@/components/harness/HarnessPanes";
import { AttemptsCardView } from "@/components/harness/HarnessAttempts";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { decodeCouncilPlan, needsStartCard } from "@/lib/council";
import { tryOnBody, tryOnChipWords } from "@/lib/buildAttempts";
import { keepView, resetTurnCache } from "@/lib/turnCache";
import { clearComments, getComments, restoreComments } from "@/lib/codeComments";
import { COUNCIL_WORDS_ONLY } from "@/components/harness/HarnessSession";
import { decodeQueuedItem, queuedItemBody } from "@/lib/buildComposer";

const terminal: SessionTerminalApi = {
  find: () => null,
  open: async () => null,
  render: () => <div data-testid="term-body" />,
  close: () => {},
};

function view(over: Record<string, unknown> = {}) {
  return {
    id: "s1",
    title: "Fix add",
    updated_at: "2026-11-28T10:00:00",
    running: false,
    waiting: false,
    archived: false,
    folder: "C:\\work\\calc",
    folder_name: "calc",
    is_project: false,
    project_id: null,
    mode: "act",
    plan: null,
    setup: {},
    messages: [],
    session_id: "build:s1",
    queued: [],
    turn_id: "",
    ...over,
  };
}

const TOOLS = {
  harnesses: [
    { id: "claude-code", label: "Claude Code", installed: true, signed_in: true, models: [] },
    { id: "codex", label: "Codex", installed: true, signed_in: true, models: [] },
    { id: "pi", label: "Pi", installed: true, signed_in: false, models: [] },
    { id: "opencode", label: "OpenCode", installed: false, signed_in: null, models: [] },
  ],
};

/** The start card the daemon answers (harness/council.Prepared.card). */
const PLAN = {
  plan_id: "cp_abc123",
  title: "The council",
  task: "fix add in calc.py",
  lead:
    "The council will do this task 3 times: Claude Code on your plan (42% of this window used), Codex on your plan " +
    "(10% of this window used) and Jarvis on glm-local (free).",
  seats: [
    { key: "tool:claude-code", label: "Claude Code", kind: "tool", tool: "claude-code", where: "cloud",
      where_words: "cloud", cost: "plan", cost_words: "your plan", line: "Claude Code on your plan", percent: 42 },
    { key: "tool:codex", label: "Codex", kind: "tool", tool: "codex", where: "cloud", where_words: "cloud",
      cost: "plan", cost_words: "your plan", line: "Codex on your plan", percent: 10 },
    { key: "model:ollama/glm-local", label: "glm-local", kind: "model", provider: "ollama", model: "glm-local",
      where: "this_pc", where_words: "this PC", cost: "free", cost_words: "free", line: "Jarvis on glm-local (free)" },
  ],
  times: 3,
  usage_line: "About three times the usage of one reply.",
  check: { state: "run", command: "pytest -q", words: "Every attempt is checked the same way: Iron Jarvis runs `pytest -q` in its copy." },
  handoff_words: "Claude Code and Codex are given your words only: this session has no earlier messages.",
};

function controlledStream() {
  let ctl!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      ctl = c;
    },
  });
  const enc = new TextEncoder();
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    push: (event: string, data: unknown) => ctl.enqueue(enc.encode(`event: ${event}
data: ${JSON.stringify(data)}

`)),
    end: () => ctl.close(),
  };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  api.gets = {
    "/build/sessions/s1": view(),
    "/build/accounts": new api.ApiError("no such route", 404),
    "/build/app/harnesses": TOOLS,
  };
  api.calls = [];
  api.postAnswers = {};
  localStorage.clear();
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  resetTurnCache();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderSession() {
  return render(
    <HarnessSession threadId="s1" terminal={terminal} listRunning={false} onChanged={() => {}} onGone={() => {}} />,
  );
}

const box = () => screen.getByTestId("harness-input") as HTMLTextAreaElement;
async function send(text: string) {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.keyDown(box(), { key: "Enter" });
}

async function pickToolAndModel() {
  fireEvent.click(screen.getByTestId("harness-try-on"));
  const tools = await screen.findByTestId("council-tools");
  fireEvent.click(within(tools).getAllByRole("checkbox")[0]);
  fireEvent.click(screen.getAllByTestId("harness-try-on-group").find((g) => g.getAttribute("data-group") === "ollama")!);
  fireEvent.click(screen.getAllByTestId("harness-try-on-row").find((r) => r.getAttribute("data-model") === "glm-local")!);
  fireEvent.click(screen.getByTestId("harness-try-on-done"));
}

/* ---------------------------------------------------------------- tests */

describe("the start card", () => {
  it("lists every seat with where it runs and what it costs, and Start sends the card's plan id", () => {
    const plan = decodeCouncilPlan(PLAN)!;
    const onStart = vi.fn();
    const onCancel = vi.fn();
    render(<CouncilStartCard plan={plan} onStart={onStart} onCancel={onCancel} />);
    const seats = screen.getAllByTestId("council-seat");
    expect(seats.map((s) => s.textContent)).toEqual([
      "Claude Codecloudyour plan · 42% of this window used",
      "Codexcloudyour plan · 10% of this window used",
      "glm-localthis PCfree",
    ]);
    expect(screen.getByTestId("council-start-lead")).toHaveTextContent(PLAN.lead);
    expect(screen.getByTestId("council-usage")).toHaveTextContent("About three times the usage of one reply.");
    expect(screen.getByTestId("council-check")).toHaveTextContent("pytest -q");
    fireEvent.click(screen.getByTestId("council-start"));
    expect(onStart).toHaveBeenCalledWith("cp_abc123");
    fireEvent.click(screen.getByTestId("council-cancel"));
    expect(onCancel).toHaveBeenCalled();
    for (const b of screen.getAllByRole("button")) expect(b).toHaveAttribute("type", "button");
  });

  it("a pay-per-use seat is marked, and junk is not a card", () => {
    const plan = decodeCouncilPlan({ ...PLAN, seats: [{ ...PLAN.seats[0], cost: "pay", cost_words: "pay per use" }] })!;
    render(<CouncilStartCard plan={plan} onStart={() => {}} onCancel={() => {}} />);
    expect(screen.getByTestId("council-seat")).toHaveAttribute("data-cost", "pay");
    expect(screen.getByTestId("council-seat-cost").className).toContain("text-tone-warn");
    expect(decodeCouncilPlan({ seats: PLAN.seats })).toBeNull();
    expect(decodeCouncilPlan({ ...PLAN, seats: [] })).toBeNull();
  });
});

describe("the chip is the council", () => {
  it("reads Council… and words its picks", () => {
    expect(tryOnChipWords([])).toBe("Council…");
    expect(tryOnChipWords([{ provider: "", model: "", label: "Codex", tool: "codex" }])).toBe("Council: Codex");
    expect(tryOnChipWords([
      { provider: "", model: "", label: "Codex", tool: "codex" },
      { provider: "ollama", model: "glm-local", label: "glm-local" },
    ])).toBe("Council of 2");
    // A tool is never a model pick on the turn route.
    const picks = [{ provider: "", model: "", label: "Codex", tool: "codex" }, { provider: "ollama", model: "glm-local", label: "glm" }];
    expect(tryOnBody(picks)).toEqual([{ provider: "ollama", model: "glm-local" }]);
    expect(needsStartCard(picks)).toBe(true);
    expect(needsStartCard([picks[1]])).toBe(false);
  });

  it("lists the signed-in coding tools above the models, never a signed-out or missing one", async () => {
    renderSession();
    await screen.findByTestId("harness-empty");
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council…");
    fireEvent.click(screen.getByTestId("harness-try-on"));
    const tools = await screen.findByTestId("council-tools");
    expect(within(tools).getAllByTestId("council-tool").map((t) => t.getAttribute("data-tool"))).toEqual([
      "claude-code",
      "codex",
    ]);
    // Above the models.
    const menu = screen.getByTestId("harness-try-on-menu");
    const order = Array.from(menu.querySelectorAll('[data-testid="council-tools"], [data-testid="harness-try-on-list"]'))
      .map((el) => el.getAttribute("data-testid"));
    expect(order).toEqual(["council-tools", "harness-try-on-list"]);
  });

  it("offers no coding tool under Local only", async () => {
    api.gets["/build/sessions/s1"] = view({ setup: { local_only: true } });
    renderSession();
    await screen.findByTestId("harness-empty");
    fireEvent.click(screen.getByTestId("harness-try-on"));
    await waitFor(() => expect(api.calls.some((c) => c.path === "/build/app/harnesses")).toBe(true));
    await act(async () => {});
    expect(screen.queryByTestId("council-tools")).toBeNull();
  });
});

describe("a council with a tool starts from its start card", () => {
  it("Send asks for the card (nothing streams); Start sends ONLY the plan id to /council/start", async () => {
    api.postAnswers["POST /build/sessions/s1/council/plan"] = PLAN;
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    renderSession();
    await screen.findByTestId("harness-empty");
    await pickToolAndModel();
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council of 2");
    await send("fix add in calc.py");
    await screen.findByTestId("council-start-card");
    expect(api.calls).toContainEqual({
      method: "POST",
      path: "/build/sessions/s1/council/plan",
      body: { task: "fix add in calc.py", seats: [{ tool: "claude-code" }, { provider: "ollama", model: "glm-local" }] },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    // The box keeps the words until Start.
    expect(box().value).toBe("fix add in calc.py");
    fireEvent.click(screen.getByTestId("council-start"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/build/sessions/s1/council/start");
    const body = JSON.parse(String(init.body));
    expect(body.plan_id).toBe("cp_abc123");
    expect(body.text).toBeUndefined();
    expect(body.try_on).toBeUndefined();
    expect(screen.queryByTestId("council-start-card")).toBeNull();
    expect(box().value).toBe("");
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council…");
    s.end();
  });

  it("Cancel leaves the words and the picks in the box; a refusal is said and nothing starts", async () => {
    api.postAnswers["POST /build/sessions/s1/council/plan"] = PLAN;
    renderSession();
    await screen.findByTestId("harness-empty");
    await pickToolAndModel();
    await send("fix add in calc.py");
    await screen.findByTestId("council-start-card");
    fireEvent.click(screen.getByTestId("council-cancel"));
    expect(screen.queryByTestId("council-start-card")).toBeNull();
    expect(box().value).toBe("fix add in calc.py");
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council of 2");
    // The daemon refuses (a tool signed out since): its words, nothing streams.
    api.postAnswers["POST /build/sessions/s1/council/plan"] = new api.ApiError(
      "Codex is not signed in on this PC, so it cannot be one of the council. Sign in to it in Settings › Connections; nothing started.",
      400,
    );
    await send("fix add in calc.py");
    await screen.findByText(/Codex is not signed in on this PC/);
    expect(screen.queryByTestId("council-start-card")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("Cancel on a card from the new-session box puts its words and picks in the session's box", async () => {
    // The new-session box hands its first message over and closes: the card
    // holds the only copy of the words and the picks. (It opens the session
    // on the create's own answer, kept for the window: IjHarnessView.)
    api.postAnswers["POST /build/sessions/s1/council/plan"] = PLAN;
    keepView("s1", view());
    render(
      <HarnessSession
        threadId="s1"
        terminal={terminal}
        listRunning={false}
        onChanged={() => {}}
        onGone={() => {}}
        freshView={view() as never}
        firstMessage={{
          text: "fix add in calc.py",
          files: [],
          tryOn: [
            { provider: "", model: "", label: "Claude Code", tool: "claude-code" },
            { provider: "ollama", model: "glm-local", label: "glm-local" },
          ],
        }}
      />,
    );
    await screen.findByTestId("council-start-card");
    expect(box().value).toBe("");
    fireEvent.click(screen.getByTestId("council-cancel"));
    expect(screen.queryByTestId("council-start-card")).toBeNull();
    await waitFor(() => expect(box().value).toBe("fix add in calc.py"));
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council of 2");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("a council of models only starts at once, as before", async () => {
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    renderSession();
    await screen.findByTestId("harness-empty");
    fireEvent.click(screen.getByTestId("harness-try-on"));
    fireEvent.click(screen.getAllByTestId("harness-try-on-group").find((g) => g.getAttribute("data-group") === "ollama")!);
    fireEvent.click(screen.getAllByTestId("harness-try-on-row").find((r) => r.getAttribute("data-model") === "glm-local")!);
    fireEvent.click(screen.getByTestId("harness-try-on-done"));
    await send("fix add");
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/build/sessions/s1/turn");
    expect(JSON.parse(String(init.body)).try_on).toEqual([{ provider: "ollama", model: "glm-local" }]);
    expect(api.calls.some((c) => c.path.endsWith("/council/plan"))).toBe(false);
    s.end();
  });
});

describe("a waiting council message never loses what rides it (23-a review)", () => {
  afterEach(() => clearComments("s1"));
  const COMMENT = { path: "calc.py", side: "new" as const, start: 3, end: 3, quote: "+  return a - b", words: "add, not subtract" };

  it("Ctrl+Enter with a coding tool and a comment waiting says so at once, and the box keeps everything", async () => {
    api.gets["/build/sessions/s1"] = view({ takes_comments: true });
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    renderSession();
    await screen.findByTestId("harness-empty");
    await send("look at calc.py first");
    await screen.findByTestId("harness-stop");
    // While the reply runs: a comment waits above the box, a coding tool is picked.
    act(() => restoreComments("s1", [COMMENT]));
    await pickToolAndModel();
    fireEvent.change(box(), { target: { value: "fix add in calc.py" } });
    fireEvent.keyDown(box(), { key: "Enter", ctrlKey: true });
    await screen.findByText(COUNCIL_WORDS_ONLY);
    expect(screen.queryByTestId("harness-queued")).toBeNull();
    expect(box().value).toBe("fix add in calc.py");
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council of 2");
    expect(getComments("s1")).toHaveLength(1);
    expect(api.calls.some((c) => c.method === "PUT" && c.path.endsWith("/queue"))).toBe(false);
    await act(async () => {
      s.push("done", { reply: "done" });
      s.end();
    });
    await act(async () => {});
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(box().value).toBe("fix add in calc.py");
  });

  it("a waiting council kept from before (a tool and a file) comes back in the box when it comes out of the queue", async () => {
    api.gets["/build/sessions/s1"] = view({
      queued: [
        {
          text: "fix add in calc.py",
          files: [{ path: "C:\work\calc\calc.py", rel: "calc.py", name: "calc.py" }],
          try_on: [{ provider: "", model: "", label: "Claude Code", tool: "claude-code" }],
        },
      ],
    });
    fetchMock.mockImplementation(async () =>
      new Response(
        new ReadableStream<Uint8Array>({
          start(c) {
            c.enqueue(new TextEncoder().encode(`event: done
data: ${JSON.stringify({ reply: "done" })}

`));
            c.close();
          },
        }),
        { status: 200, headers: { "Content-Type": "text/event-stream" } },
      ),
    );
    renderSession();
    await screen.findByTestId("harness-queued");
    await send("hello");
    await screen.findByText(COUNCIL_WORDS_ONLY);
    // Nothing else went out: the waiting council was never sent as a plain message.
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(api.calls.some((c) => c.path.endsWith("/council/plan"))).toBe(false);
    await waitFor(() => expect(box().value).toBe("fix add in calc.py"));
    expect(screen.getAllByTestId("harness-at-chip").map((c) => c.textContent)).toEqual(["calc.py"]);
    expect(screen.getByTestId("harness-try-on")).toHaveTextContent("Council: Claude Code");
    expect(screen.queryByTestId("harness-queued")).toBeNull();
  });

  it("a waiting council keeps its coding tool across a reload", () => {
    const item = { text: "fix add", tryOn: [{ provider: "", model: "", label: "Codex", tool: "codex" }] };
    const back = decodeQueuedItem(JSON.parse(JSON.stringify(queuedItemBody(item))));
    expect(back?.tryOn).toEqual([{ provider: "", model: "", label: "Codex", tool: "codex" }]);
  });
});

describe("the council's card", () => {
  const GIT = (name: string) => ({
    repo: "C:\\work\\calc", main: "C:\\work\\calc", checkout: "C:\\work\\calc",
    worktree: `C:\\work\\calc.ij-worktrees\\${name}`, branch: `ij/${name}`, base: "ij/session-ab12",
    base_commit: "abc123", name,
  });
  const CARD = {
    task: "fix add", base: "ij/session-ab12", base_commit: "abc123", adopt: false, council: true, check: "pytest -q",
    items: [
      { id: "try1", kind: "tool", tool: "codex", session: "app_123", label: "Codex", provider: "codex-cli", model: "",
        cost: "plan", state: "done", why: "finished", words: "Finished", files: ["calc.py"], ms: 40_000,
        usage: { input_tokens: 120, output_tokens: 30 }, git: GIT("try-codex"),
        proof: { tests: "passed", ran: 14, passed: 14, command: "pytest -q" } },
      { id: "try2", label: "glm-local", provider: "ollama", model: "glm-local", cost: "free", state: "done",
        why: "finished", words: "Finished", tests: "passed", files: ["calc.py"], ms: 30_000,
        usage: { input_tokens: 90, output_tokens: 20 }, git: GIT("try-glm"),
        proof: { tests: "failed", ran: 14, passed: 12, command: "pytest -q" } },
    ],
  };

  it("shows the same check for every attempt and Open its session for a tool", () => {
    render(<AttemptsCardView raw={CARD} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.getByTestId("council-card-title")).toHaveTextContent("The council");
    expect(screen.getByTestId("council-card-title")).toHaveTextContent("pytest -q");
    const cols = screen.getAllByTestId("attempt-column");
    expect(within(cols[0]).getByTestId("attempt-tests")).toHaveTextContent("Same check passed (14 of 14)");
    // The model's own finish check said passed; the council's same check is what counts here.
    expect(within(cols[1]).getByTestId("attempt-tests")).toHaveTextContent("Same check failed (12 of 14)");
    const open = within(cols[0]).getByTestId("attempt-open");
    expect(open.getAttribute("href")).toContain("app_123");
    expect(within(cols[1]).queryByTestId("attempt-open")).toBeNull();
    // At 390 px the attempts stack in one column: one track below `sm`.
    const grid = cols[0].parentElement!;
    expect(grid.className).toMatch(/(^|\s)grid(\s|$)/);
    expect(grid.className).not.toMatch(/(^|\s)grid-cols-/);
  });
});
