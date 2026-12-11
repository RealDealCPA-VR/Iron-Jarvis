/**
 * Next leaps 23-d — THE COUNCIL IN A FOLDER THAT IS NOT A REPOSITORY, on the
 * screen (components/council/CouncilStartCard, CouncilCard, HarnessSession;
 * lib/council, lib/buildAttempts), driven through the REAL session view
 * against a fetch double and a mocked lib/api:
 *
 *  - in a plain folder, picks of MODELS alone go through the start card too
 *    (in a repository they still start at once, as before);
 *  - the start card says the folder is not a repository, offers "Make this
 *    folder a repository" (POST /build/git/init, then the card is read
 *    again) and says how plain copies work; inside chat's approval card the
 *    offer is words only;
 *  - the result card on plain copies: Keep copies files in (its tooltip says
 *    so), and a kept card offers Undo Keep (two presses, then the press
 *    posts `/attempts/undo-keep`); an undone card offers nothing more.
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


const FOLDER = "C:\\work\\calc";
const gitPath = (p: string) => `/build/git/folder?path=${encodeURIComponent(p)}`;
const PLAIN_GIT = { git: true, repo: false, branch: "", can_branch: false, note: "", worktrees_dir: "" };
const REPO_GIT = { git: true, repo: true, branch: "main", can_branch: true, note: "", worktrees_dir: "" };
const PLAIN = {
  lead: "This folder is not a repository.",
  offer: "Make this folder a repository",
  words:
    "Each attempt works on a plain copy. Keep copies its changed files into your folder, and your replaced files go to the trash first.",
  folder: FOLDER,
};
const PLAIN_PLAN = {
  ...PLAN,
  plan_id: "cp_plain1",
  seats: PLAN.seats.slice(2),
  plain: PLAIN,
};

async function pickModelOnly() {
  fireEvent.click(screen.getByTestId("harness-try-on"));
  fireEvent.click(screen.getAllByTestId("harness-try-on-group").find((g) => g.getAttribute("data-group") === "ollama")!);
  fireEvent.click(screen.getAllByTestId("harness-try-on-row").find((r) => r.getAttribute("data-model") === "glm-local")!);
  fireEvent.click(screen.getByTestId("harness-try-on-done"));
}

describe("models alone in a plain folder start from the start card", () => {
  it("Send asks for the card; it offers to make the folder a repository and says how plain copies work", async () => {
    api.gets[gitPath(FOLDER)] = PLAIN_GIT;
    api.postAnswers["POST /build/sessions/s1/council/plan"] = PLAIN_PLAN;
    renderSession();
    await screen.findByTestId("harness-empty");
    await waitFor(() => expect(api.calls.some((c) => c.path === gitPath(FOLDER))).toBe(true));
    await pickModelOnly();
    await send("fix add in calc.py");
    await screen.findByTestId("council-start-card");
    expect(api.calls).toContainEqual({
      method: "POST",
      path: "/build/sessions/s1/council/plan",
      body: { task: "fix add in calc.py", seats: [{ provider: "ollama", model: "glm-local" }] },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    const plain = screen.getByTestId("council-plain");
    expect(plain).toHaveTextContent("This folder is not a repository.");
    expect(screen.getByTestId("council-plain-words")).toHaveTextContent(
      "Or start anyway: each attempt works on a plain copy. Keep copies its changed files into your folder, and your replaced files go to the trash first.",
    );
    // The offer: the existing press, then the card is read again.
    api.postAnswers["POST /build/git/init"] = { made: true, can_branch: true, left_out: [], note: "" };
    api.postAnswers["POST /build/sessions/s1/council/plan"] = { ...PLAN, plan_id: "cp_git2", seats: PLAN.seats.slice(2) };
    const press = within(plain).getByTestId("council-make-repo");
    expect(press).toHaveAttribute("type", "button");
    expect(press).toHaveTextContent("Make this folder a repository");
    fireEvent.click(press);
    await waitFor(() => expect(screen.queryByTestId("council-plain")).toBeNull());
    expect(api.calls).toContainEqual({ method: "POST", path: "/build/git/init", body: { path: FOLDER } });
    expect(api.calls.filter((c) => c.path === "/build/sessions/s1/council/plan")).toHaveLength(2);
    // Start sends the card read again.
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    fireEvent.click(screen.getByTestId("council-start"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(JSON.parse(String((fetchMock.mock.calls[0] as [string, RequestInit])[1].body)).plan_id).toBe("cp_git2");
    s.end();
  });

  it("CONTROL: in a repository the same picks start at once, as before", async () => {
    api.gets[gitPath(FOLDER)] = REPO_GIT;
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    renderSession();
    await screen.findByTestId("harness-empty");
    await waitFor(() => expect(api.calls.some((c) => c.path === gitPath(FOLDER))).toBe(true));
    await pickModelOnly();
    await send("fix add");
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(String((fetchMock.mock.calls[0] as [string, RequestInit])[0])).toContain("/build/sessions/s1/turn");
    expect(api.calls.some((c) => c.path.endsWith("/council/plan"))).toBe(false);
    s.end();
  });

  it("a session on its own branch never reads its folder for this", async () => {
    api.gets["/build/sessions/s1"] = view({
      git: { repo: FOLDER, main: FOLDER, checkout: FOLDER, worktree: `${FOLDER}.ij-worktrees\\s`, branch: "ij/s",
             base: "main", base_commit: "abc", name: "s" },
    });
    const s = controlledStream();
    fetchMock.mockImplementation(async () => s.response);
    renderSession();
    await screen.findByTestId("harness-empty");
    await pickModelOnly();
    await send("fix add");
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(api.calls.some((c) => c.path.startsWith("/build/git/folder"))).toBe(false);
    s.end();
  });
});

describe("the start card inside chat's approval card", () => {
  it("says the offer in words, with no press", () => {
    const plan = decodeCouncilPlan(PLAIN_PLAN)!;
    expect(plan.plain).toEqual(PLAIN);
    render(<CouncilStartCard plan={plan} />);
    expect(screen.queryByTestId("council-make-repo")).toBeNull();
    expect(screen.getByTestId("council-plain")).toHaveTextContent(
      "This folder is not a repository. Make this folder a repository first, or start anyway.",
    );
    expect(screen.getByTestId("council-plain-words")).toHaveTextContent(PLAIN.words);
  });

  it("review 2: on a PC without Git the card claims nothing about the folder and offers no press", () => {
    const noGit = { ...PLAIN, lead: "Git is not installed on this PC.", offer: "" };
    const plan = decodeCouncilPlan({ ...PLAIN_PLAN, plain: noGit })!;
    expect(plan.plain).toEqual(noGit);
    for (const onRepoMade of [undefined, () => {}]) {
      const { unmount } = render(<CouncilStartCard plan={plan} onRepoMade={onRepoMade} />);
      expect(screen.queryByTestId("council-make-repo")).toBeNull();
      const card = screen.getByTestId("council-plain");
      expect(card).toHaveTextContent("Git is not installed on this PC.");
      expect(card.textContent).not.toMatch(/not a repository|Make this folder|start anyway/);
      expect(screen.getByTestId("council-plain-words")).toHaveTextContent(PLAIN.words);
      unmount();
    }
  });

  it("a card with no plain line, or a plain line with no folder, draws none", () => {
    expect(decodeCouncilPlan(PLAN)!.plain).toBeNull();
    expect(decodeCouncilPlan({ ...PLAIN_PLAN, plain: { ...PLAIN, folder: "" } })!.plain).toBeNull();
  });
});

describe("the council's card on plain copies", () => {
  const COPY = (n: number) => ({
    copy: `C:\\Users\\me\\.ironjarvis\\workspaces\\council\\cc_1\\${n}`,
    manifest: `C:\\Users\\me\\.ironjarvis\\workspaces\\council\\cc_1\\${n}.json`,
    manifest_sha: "a".repeat(64),
    folder: FOLDER,
  });
  const CARD = {
    task: "fix add", base: "", adopt: false, council: true, plain: true, check: "pytest -q",
    items: [
      { id: "try1", kind: "tool", tool: "codex", session: "app_1", label: "Codex", provider: "codex-cli", model: "",
        cost: "plan", state: "done", why: "finished", words: "Finished", files: ["calc.py"], copy: COPY(1),
        proof: { tests: "passed", ran: 3, passed: 3, command: "pytest -q" } },
      { id: "try2", label: "glm-local", provider: "ollama", model: "glm-local", cost: "free", state: "done",
        why: "finished", words: "Finished", files: ["calc.py"], copy: COPY(2),
        proof: { tests: "failed", ran: 3, passed: 1, command: "pytest -q" } },
    ],
  };
  const KEPT = {
    ...CARD,
    kept: "try1",
    items: CARD.items.map((i) => ({ ...i, trashed: true })),
    plain_keep: { record: "C:\\h\\trash\\s\\council\\keep.json", record_sha: "b".repeat(64), trash: "C:\\h\\trash\\s\\council" },
  };

  it("Keep copies files in, and says so (no branches)", () => {
    render(<AttemptsCardView raw={CARD} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.getByTestId("attempts-lead")).toHaveTextContent(
      "Keep one: its changed files are copied into your folder, and your replaced files go to the trash first.",
    );
    expect(screen.getByTestId("attempts-lead").textContent).not.toMatch(/branch/);
    const keep = screen.getAllByTestId("attempt-keep")[0];
    expect(keep.getAttribute("title")).toMatch(/copied into your folder/);
    expect(within(screen.getByTestId("attempts-discard")).getByRole("button")).toHaveAttribute(
      "title",
      "Every attempt's copy goes to the trash; your folder is not changed",
    );
    expect(screen.queryByTestId("attempts-undo-keep")).toBeNull();
  });

  it("a kept card offers Undo Keep: two presses, then it posts and the card is read again", async () => {
    const kept = vi.fn();
    api.postAnswers["POST /build/sessions/s1/attempts/undo-keep"] = {
      words: "Undid Keep: every file it wrote or removed is back as it was.",
    };
    render(<AttemptsCardView raw={KEPT} threadId="s1" turnId="t1" canKeep onKept={kept} />);
    expect(screen.getAllByTestId("attempt-after")[0]).toHaveTextContent("Kept: its changed files are in your folder");
    expect(screen.getAllByTestId("attempt-after")[1]).toHaveTextContent("Copy in the trash");
    const press = within(screen.getByTestId("attempts-undo-keep")).getByRole("button");
    expect(press).toHaveAttribute("type", "button");
    expect(press).toHaveTextContent("Undo Keep");
    fireEvent.click(press);
    expect(api.calls.filter((c) => c.path.endsWith("/undo-keep"))).toHaveLength(0);
    expect(press).toHaveTextContent("Put my files back");
    fireEvent.click(press);
    await waitFor(() => expect(kept).toHaveBeenCalledTimes(1));
    expect(api.calls).toContainEqual({ method: "POST", path: "/build/sessions/s1/attempts/undo-keep", body: { turn_id: "t1" } });
    expect(screen.getByTestId("attempts-said")).toHaveTextContent("back as it was");
  });

  it("a refused Undo says the daemon's sentence and reads nothing again", async () => {
    const kept = vi.fn();
    api.postAnswers["POST /build/sessions/s1/attempts/undo-keep"] = new api.ApiError(
      "Undo Keep would change files you have changed since Keep: calc.py. Nothing was changed.",
      409,
    );
    render(<AttemptsCardView raw={KEPT} threadId="s1" turnId="t1" canKeep onKept={kept} />);
    const press = within(screen.getByTestId("attempts-undo-keep")).getByRole("button");
    fireEvent.click(press);
    fireEvent.click(press);
    await waitFor(() => expect(screen.getByTestId("attempts-said")).toHaveTextContent("Nothing was changed."));
    expect(kept).not.toHaveBeenCalled();
  });

  it("no Undo Keep once undone, on a branched copy's card, or while anything runs", () => {
    const one = render(<AttemptsCardView raw={{ ...KEPT, undone_at: "2026-12-11T10:00:00" }} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.queryByTestId("attempts-undo-keep")).toBeNull();
    expect(screen.getAllByTestId("attempt-after")[0]).toHaveTextContent("Kept, then undone");
    one.unmount();
    const two = render(<AttemptsCardView raw={{ ...KEPT, from_session: "s0" }} threadId="s1" turnId="t1" canKeep onKept={() => {}} />);
    expect(screen.queryByTestId("attempts-undo-keep")).toBeNull();
    two.unmount();
    render(<AttemptsCardView raw={KEPT} threadId="s1" turnId="t1" canKeep={false} onKept={() => {}} />);
    expect(screen.queryByTestId("attempts-undo-keep")).toBeNull();
  });
});
