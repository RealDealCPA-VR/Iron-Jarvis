/**
 * v1.800.0 — Multi-Tool Team Presets & Orchestration UI + Opt-in Cross-Tool
 * Delegation tests.
 *
 * Covers:
 * - Pure data layer (`lib/buildMultiTeam.ts`): decoders, stage helpers,
 *   validation (empty task, 1-3 workers, 1-4 rounds, unavailable tool), slugify
 * - MultiHarnessTeamModal: presets (builtin delete guard, select, save with
 *   folder scope, delete custom), per-role <ToolMark /> + model/effort pickers,
 *   unavailable tool dimming, worker add/remove 1-3 bounds + taskHint,
 *   optional reviewer + maxRounds, start run + live stages, stop run,
 *   finished/failed outcomes, error alerts
 * - JarvisTools opt-in `"delegate"` checkbox: OFF by default, plain-language
 *   hint, PATCHes `{ capabilities: { delegate: true } }`, hidden in helper
 *   sessions, backward-compatible decoding
 * - BuildCodeView + SessionControls guardrail: ZERO clutter & ZERO /team calls
 *   when idle, quiet `"Multi-tool team…"` in ⋯ menu, starting a team reveals
 *   the `"Team: <stage>"` header pill + automatically opens the Swarm Hive tab,
 *   polls while running, hides pill & stops polling once finished or parked.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
    FakeApiError,
    gets: {} as Record<string, unknown>,
    getCalls: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    postReply: {} as Record<string, unknown>,
    puts: [] as { path: string; body: unknown }[],
    putReply: {} as Record<string, unknown>,
    patches: [] as { path: string; body: unknown }[],
    patchReply: {} as Record<string, unknown>,
    dels: [] as string[],
    delReply: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  get: (path: string) => {
    H.getCalls.push(path);
    const r = H.gets[path];
    if (r === undefined) return Promise.reject(new H.FakeApiError(`unmocked GET ${path}`, 404));
    const val = typeof r === "function" ? (r as (p: string) => unknown)(path) : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val);
  },
  post: (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    const r = H.postReply[path];
    const val = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val ?? { ok: true });
  },
  put: (path: string, body?: unknown) => {
    H.puts.push({ path, body });
    const r = H.putReply[path];
    const val = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val ?? { ok: true });
  },
  patch: (path: string, body?: unknown) => {
    H.patches.push({ path, body });
    const r = H.patchReply[path];
    const val = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val ?? {});
  },
  del: (path: string) => {
    H.dels.push(path);
    const r = H.delReply[path];
    const val = typeof r === "function" ? (r as () => unknown)() : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val ?? { ok: true });
  },
  ijToken: () => "",
  API_BASE: "http://127.0.0.1:8787",
}));

vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* () {},
  useLiveText: (s: { text?: string }) => s?.text ?? "",
}));

vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

vi.mock("@/lib/buildWatching", () => ({
  LOOKING_BEAT_MS: 60_000,
  noteLooking: () => {},
  stopLooking: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: ({ testId }: { testId?: string }) => <span data-testid={testId ?? "remote-chip"} />,
}));

import {
  DEFAULT_TEAM_PRESET,
  TEAM_POLL_MS,
  decodeTeamPresets,
  decodeTeamRun,
  decodeTeamStatus,
  nextUniqueWorkerName,
  serializeTeamRoster,
  slugifyPresetId,
  teamPresetItemPath,
  teamStageIndex,
  teamStageLabel,
  validateTeamPresetSave,
  validateTeamStart,
  type TeamPreset,
  type TeamRun,
} from "@/lib/buildMultiTeam";
import {
  decodeCodeSession,
  decodeCodingTools,
  jarvisToolHint,
  jarvisToolsWords,
  type CodingTool,
} from "@/lib/buildApp";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { JarvisToolsChip } from "@/components/buildCode/JarvisTools";
import { MultiToolTeamMenuItem } from "@/components/buildCode/SessionControls";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";

const RAW_TOOLS = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      own_sign_in: false,
      modes: [{ id: "plan", label: "Plan", dangerous: false }],
      hidden_modes: [],
      models: [
        { id: "claude-opus-4-6", label: "Claude Opus 4.6", efforts: ["low", "medium", "high"] },
        { id: "claude-sonnet-4-6", label: "Claude Sonnet 4.6", efforts: ["low", "high"] },
      ],
      efforts: ["low", "medium", "high"],
      accounts: [],
      commands: [],
    },
    {
      id: "pi",
      label: "Pi",
      installed: true,
      signed_in: null,
      own_sign_in: true,
      modes: [{ id: "own", label: "Pi's own rules", dangerous: false }],
      hidden_modes: [],
      models: [
        { id: "gpt-5.4", label: "GPT-5.4", group: "openai", efforts: ["low", "high"] },
        { id: "qwen3-coder", label: "Qwen3 Coder", group: "local", efforts: [] },
      ],
      efforts: ["low", "high"],
      accounts: [],
      commands: [],
    },
    {
      id: "antigravity",
      label: "Antigravity",
      installed: true,
      signed_in: true,
      own_sign_in: true,
      modes: [{ id: "plan", label: "Plan", dangerous: false }],
      hidden_modes: [],
      models: [{ id: "gemini-3.1-pro", label: "Gemini 3.1 Pro", efforts: ["low", "high"] }],
      efforts: ["low", "high"],
      accounts: [],
      commands: [],
    },
    {
      id: "codex",
      label: "Codex",
      installed: false,
      signed_in: false,
      own_sign_in: false,
      modes: [],
      hidden_modes: [],
      models: [],
      efforts: [],
      accounts: [],
      commands: [],
    },
  ],
};

const TOOLS: CodingTool[] = decodeCodingTools(RAW_TOOLS);

const REPO_FOLDER = "C:\\work\\repo";

const BUILTIN_PRESET: TeamPreset = {
  id: "claude-pi-antigravity",
  name: "Claude Lead · Pi Worker · Antigravity Review",
  builtin: true,
  lead: { name: "lead", harness: "claude-code", mode: "plan" },
  workers: [
    {
      name: "worker-1",
      harness: "pi",
      mode: "own",
      taskHint: "Implement changes and run targeted tests",
    },
  ],
  reviewer: { name: "reviewer", harness: "antigravity", mode: "plan" },
  maxRounds: 2,
};

const CUSTOM_PRESET: TeamPreset = {
  id: "fast-duo",
  name: "Fast Duo",
  folder: REPO_FOLDER,
  builtin: false,
  lead: { name: "lead", harness: "claude-code", model: "claude-sonnet-4-6", effort: "high", mode: "plan" },
  workers: [
    { name: "worker-1", harness: "pi", model: "gpt-5.4", effort: "high", mode: "own", taskHint: "Backend + tests" },
    { name: "worker-2", harness: "antigravity", mode: "own", taskHint: "Frontend UI" },
  ],
  reviewer: null,
  maxRounds: 1,
};

function makeTeamRun(over: Partial<TeamRun> = {}): TeamRun {
  return {
    id: "team_run_1",
    sessionId: "app_team_1",
    status: "running",
    stage: "planning",
    round: 1,
    maxRounds: 2,
    task: "Add multi-tool team support",
    presetId: "claude-pi-antigravity",
    lead: { name: "lead", harness: "claude-code", mode: "plan" },
    workers: [{ name: "worker-1", harness: "pi", mode: "own", taskHint: "Implement changes and run targeted tests" }],
    reviewer: { name: "reviewer", harness: "antigravity", mode: "plan" },
    summary: "",
    error: "",
    startedAt: 1735000000,
    finishedAt: 0,
    ...over,
  };
}

function makeRawSession(over: Record<string, unknown> = {}) {
  return {
    id: "app_team_1",
    harness: "claude-code",
    folder: "C:\\work\\repo",
    title: "Multi-tool Session",
    account: "",
    model: "claude-opus-4-6",
    effort: "high",
    mode: "plan",
    harness_session_id: "sid-1",
    created_at: "2026-12-24T14:00:00Z",
    updated_at: "2026-12-24T14:05:00Z",
    archived_at: null,
    last_error: "",
    capabilities: { memory: false, browser: false, handoff: false, delegate: false },
    ...over,
  };
}

const SAMPLE_SWARM_SNAPSHOT = {
  active: true,
  source: "team",
  title: "Claude Lead · Pi Worker · Antigravity Review",
  live: true,
  goal: { title: "Add multi-tool team support", line: "Plan, implement, review" },
  threads: [{ id: "team", title: "Team", goal: "", tasks: ["worker-1", "reviewer"] }],
  members: [
    { name: "coordinator", role: "coordinator", harness: "claude-code", model: "", state: "working", killed: false, task: "Lead", last_read_seq: 1, last_post_seq: 1, last_post_time: "14:00:00" },
    { name: "worker-1", role: "worker", harness: "pi", model: "", state: "waiting", killed: false, task: "Implement", last_read_seq: 1, last_post_seq: 0, last_post_time: "" },
    { name: "reviewer", role: "worker", harness: "antigravity", model: "", state: "waiting", killed: false, task: "Review", last_read_seq: 1, last_post_seq: 0, last_post_time: "" },
  ],
  messages: [
    { seq: 1, agent: "coordinator", text: "@worker-1 Start implementing.", mentions: ["worker-1"], time: "14:00:00", done: false },
  ],
  head: 1,
  truncated: false,
  updated_at: 1735000001,
};

beforeEach(() => {
  window.localStorage.clear();
  H.getCalls = [];
  H.posts = [];
  H.postReply = {};
  H.puts = [];
  H.putReply = {};
  H.patches = [];
  H.patchReply = {};
  H.dels = [];
  H.delReply = {};
  H.gets = {
    "/build/app/harnesses": RAW_TOOLS,
    "/build/app/sessions": { sessions: [makeRawSession()] },
    "/build/app/sessions/app_team_1": {
      session: makeRawSession(),
      events: [{ type: "user", at: "t1", text: "Hello" }],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    },
    "/build/app/sessions/app_team_1/changes": { source: "git", words: "Changes", changes: [], files: 0 },
    "/build/app/sessions/app_team_1/usage": {
      harness: "claude-code",
      account: null,
      seen: null,
      totals: { replies: 0, input: 0, output: 0, cache_read: 0, cost_usd: null, list_price: false, cost_reported_by: "" },
    },
    "/build/app/sessions/app_team_1/overview": {
      folder: "C:\\work\\repo",
      folder_exists: true,
      git: { repo: true, branch: "main", detached: false },
      rules: [],
      tool_running: false,
      programs: [],
    },
    "/build/app/sessions/app_team_1/swarm": SAMPLE_SWARM_SNAPSHOT,
    "/build/app/sessions/app_team_1/team": { active: false, run: null },
    "/build/app/team-presets?folder=C%3A%5Cwork%5Crepo": { presets: [BUILTIN_PRESET, CUSTOM_PRESET] },
    "/build/app/team-presets": { presets: [BUILTIN_PRESET] },
    "/build/app/disk?folder=C%3A%5Cwork%5Crepo": { sessions: [] },
    "/editor/options": { editors: [], preferred: "" },
    "/peers": { peers: [] },
    "/profile/share": { clis: [], limit: 4000 },
  };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

// ── 1. Pure decoders, stage helpers, and validation ─────────────────────────

describe("lib/buildMultiTeam pure helpers", () => {
  it("decodes presets defensively, deduplicates ids, clamps maxRounds, and drops malformed rows", () => {
    const list = decodeTeamPresets({
      presets: [
        BUILTIN_PRESET,
        { ...BUILTIN_PRESET, name: "Duplicate" },
        {
          id: "snake-case",
          name: "Snake Case",
          builtin: false,
          lead: { harness: "claude-code" },
          workers: [{ harness: "pi", task_hint: "Do tests" }],
          reviewer: null,
          max_rounds: 99,
        },
        { id: "bad-no-workers", name: "Bad", lead: { harness: "claude-code" }, workers: [] },
        { id: "bad-no-lead", name: "Bad2", workers: [{ harness: "pi" }] },
        "not-an-object",
      ],
    });
    expect(list.map((p) => p.id)).toEqual(["claude-pi-antigravity", "snake-case"]);
    expect(list[0].builtin).toBe(true);
    expect(list[1].maxRounds).toBe(4);
    expect(list[1].workers[0].taskHint).toBe("Do tests");
    expect(list[1].reviewer).toBeNull();
  });

  it("decodes TeamRun & TeamStatus safely and fails honest on unknown status", () => {
    expect(decodeTeamRun(null)).toBeNull();
    expect(decodeTeamStatus(null)).toEqual({ active: false, run: null });

    const wrapped = decodeTeamRun({ ok: true, run: makeTeamRun({ stage: "reviewing", round: 2 }) })!;
    expect(wrapped.id).toBe("team_run_1");
    expect(wrapped.stage).toBe("reviewing");
    expect(wrapped.round).toBe(2);

    const badStatus = decodeTeamRun({ id: "r2", status: "bogus", stage: "bogus", lead: { harness: "pi" }, workers: [] })!;
    expect(badStatus.status).toBe("failed");
    expect(badStatus.stage).toBe("failed");

    const st = decodeTeamStatus({ active: false, run: makeTeamRun({ status: "done", stage: "done", summary: "All good." }) });
    expect(st.active).toBe(false);
    expect(st.run?.summary).toBe("All good.");
  });

  it("maps stage labels, pipeline indices, and non-colliding preset slugs", () => {
    expect(teamStageLabel("planning")).toBe("Planning");
    expect(teamStageLabel("working")).toBe("Working");
    expect(teamStageLabel("reviewing")).toBe("Reviewing");
    expect(teamStageLabel("summarizing")).toBe("Summarizing");
    expect(teamStageLabel("done")).toBe("Done");
    expect(teamStageLabel("stopped")).toBe("Stopped");
    expect(teamStageLabel("failed")).toBe("Failed");

    expect(teamStageIndex("planning")).toBe(0);
    expect(teamStageIndex("summarizing")).toBe(3);
    expect(teamStageIndex("done")).toBe(4);
    expect(teamStageIndex("failed")).toBe(-1);

    expect(slugifyPresetId("Claude Pi Antigravity", [BUILTIN_PRESET])).toBe("claude-pi-antigravity-2");
    expect(slugifyPresetId("My Fast Team!", [BUILTIN_PRESET])).toBe("my-fast-team");
  });

  it("validates task, folder, worker bounds (1-3), maxRounds (1-4), and tool availability", () => {
    const base = {
      task: "Ship feature",
      folder: "C:\\work\\repo",
      lead: DEFAULT_TEAM_PRESET.lead,
      workers: DEFAULT_TEAM_PRESET.workers,
      reviewer: DEFAULT_TEAM_PRESET.reviewer,
      maxRounds: 2,
    };
    expect(validateTeamStart(base, TOOLS)).toBeNull();
    expect(validateTeamStart({ ...base, task: "   " }, TOOLS)).toMatch(/task/i);
    expect(validateTeamStart({ ...base, folder: "" }, TOOLS)).toMatch(/folder/i);
    expect(validateTeamStart({ ...base, workers: [] }, TOOLS)).toMatch(/1 and 3/);
    expect(
      validateTeamStart(
        { ...base, workers: [base.workers[0], base.workers[0], base.workers[0], base.workers[0]] },
        TOOLS,
      ),
    ).toMatch(/1 and 3/);
    expect(validateTeamStart({ ...base, maxRounds: 5 }, TOOLS)).toMatch(/1 and 4/);
    expect(validateTeamStart({ ...base, lead: { harness: "codex" } }, TOOLS)).toMatch(/Codex is not installed/);

    expect(validateTeamPresetSave({ name: "", lead: base.lead, workers: base.workers, reviewer: null, maxRounds: 2 })).toMatch(/name/i);
    expect(validateTeamPresetSave({ name: "Ok", lead: base.lead, workers: base.workers, reviewer: null, maxRounds: 2 })).toBeNull();
  });

  it("serializes fallback name/mode when draft fields are empty, deduplicates worker names, and scopes preset item paths by folder", () => {
    expect(teamPresetItemPath("sprint-trio")).toBe("/build/app/team-presets/sprint-trio");
    expect(teamPresetItemPath("sprint-trio", REPO_FOLDER)).toBe(
      "/build/app/team-presets/sprint-trio?folder=C%3A%5Cwork%5Crepo",
    );

    expect(nextUniqueWorkerName([{ name: "worker-1" }, { name: "worker-3" }])).toBe("worker-2");

    const roster = serializeTeamRoster({
      lead: { name: "", harness: "claude-code", mode: "" },
      workers: [
        { name: "", harness: "pi", mode: "" },
        { name: "worker-1", harness: "antigravity", mode: "  " },
        { name: "lead", harness: "pi", mode: "own" },
      ],
      reviewer: { name: "", harness: "antigravity", mode: "" },
    });
    expect(roster.lead).toEqual({ name: "lead", harness: "claude-code", mode: "plan" });
    expect(roster.reviewer).toEqual({ name: "reviewer", harness: "antigravity", mode: "plan" });
    expect(roster.workers.map((w) => [w.name, w.mode])).toEqual([
      ["worker-1", "own"],
      ["worker-2", "own"],
      ["worker-3", "own"],
    ]);
  });
});

// ── 2. MultiHarnessTeamModal UI tests ───────────────────────────────────────

describe("MultiHarnessTeamModal UI", () => {
  it("loads presets, protects builtin delete, switches presets, saves custom preset with folder scope, and deletes custom preset", async () => {
    H.putReply["/build/app/team-presets/sprint-trio?folder=C%3A%5Cwork%5Crepo"] = {
      ok: true,
      preset: { ...BUILTIN_PRESET, id: "sprint-trio", name: "Sprint Trio", folder: REPO_FOLDER, builtin: false },
      presets: [
        BUILTIN_PRESET,
        CUSTOM_PRESET,
        { ...BUILTIN_PRESET, id: "sprint-trio", name: "Sprint Trio", folder: REPO_FOLDER, builtin: false },
      ],
    };
    H.delReply["/build/app/team-presets/fast-duo?folder=C%3A%5Cwork%5Crepo"] = {
      ok: true,
      presets: [BUILTIN_PRESET],
    };

    render(
      <MultiHarnessTeamModal
        open
        sessionId="app_team_1"
        folder={REPO_FOLDER}
        tools={TOOLS}
        onClose={() => {}}
      />,
    );

    const builtinBtn = await screen.findByTestId("multi-team-preset-claude-pi-antigravity");
    expect(builtinBtn.textContent).toContain("Claude Lead · Pi Worker · Antigravity Review");
    // Built-in preset MUST NOT have a delete button!
    expect(screen.queryByTestId("multi-team-preset-delete-claude-pi-antigravity")).toBeNull();
    // Custom preset has a delete button.
    expect(screen.getByTestId("multi-team-preset-delete-fast-duo")).toBeInTheDocument();

    // Selecting custom preset updates workers count (2 workers) and turns reviewer off!
    fireEvent.click(screen.getByTestId("multi-team-preset-fast-duo"));
    expect(screen.getByTestId("multi-team-worker-0")).toBeInTheDocument();
    expect(screen.getByTestId("multi-team-worker-1")).toBeInTheDocument();
    expect((screen.getByTestId("multi-team-reviewer-toggle") as HTMLInputElement).checked).toBe(false);

    // Save current roster as a folder-scoped custom preset.
    fireEvent.click(screen.getByTestId("multi-team-save-preset-toggle"));
    fireEvent.change(screen.getByTestId("multi-team-preset-name"), { target: { value: "Sprint Trio" } });
    fireEvent.click(screen.getByTestId("multi-team-preset-folder-scope"));
    fireEvent.click(screen.getByTestId("multi-team-preset-save"));

    await waitFor(() => expect(H.puts).toHaveLength(1));
    expect(H.puts[0].path).toBe("/build/app/team-presets/sprint-trio?folder=C%3A%5Cwork%5Crepo");
    expect(H.puts[0].body).toMatchObject({
      name: "Sprint Trio",
      folder: REPO_FOLDER,
      maxRounds: 1,
    });
    expect(await screen.findByTestId("multi-team-preset-sprint-trio")).toBeInTheDocument();

    // Delete custom preset (also passes ?folder= so returned presets stay folder-scoped).
    fireEvent.click(screen.getByTestId("multi-team-preset-delete-fast-duo"));
    await waitFor(() =>
      expect(H.dels).toEqual(["/build/app/team-presets/fast-duo?folder=C%3A%5Cwork%5Crepo"]),
    );
    await waitFor(() => expect(screen.queryByTestId("multi-team-preset-fast-duo")).toBeNull());
  });

  it("renders <ToolMark /> logos, dims unavailable tools, updates model/effort per role, and enforces 1-3 worker bounds", async () => {
    render(
      <MultiHarnessTeamModal
        open
        sessionId="app_team_1"
        folder={REPO_FOLDER}
        tools={TOOLS}
        onClose={() => {}}
      />,
    );

    const leadSection = await screen.findByTestId("multi-team-lead-section");
    expect(leadSection.querySelector('[data-tool-mark="claude-code"]')).not.toBeNull();
    expect(leadSection.querySelector('[data-tool-mark="pi"]')).not.toBeNull();
    expect(leadSection.querySelector('[data-tool-mark="antigravity"]')).not.toBeNull();

    // Unavailable tool (Codex) is disabled with an explanatory tooltip.
    const codexBtn = screen.getByTestId("multi-team-lead-tool-codex") as HTMLButtonElement;
    expect(codexBtn.disabled).toBe(true);
    expect(codexBtn.title).toContain("Codex is not installed");

    // Pick model & effort on Lead (Claude Code): Opus has medium, Sonnet does not -> switching model clears incompatible effort!
    const leadModel = screen.getByTestId("multi-team-lead-model") as HTMLSelectElement;
    const leadEffort = screen.getByTestId("multi-team-lead-effort") as HTMLSelectElement;
    fireEvent.change(leadModel, { target: { value: "claude-opus-4-6" } });
    fireEvent.change(leadEffort, { target: { value: "medium" } });
    expect(leadEffort.value).toBe("medium");

    fireEvent.change(leadModel, { target: { value: "claude-sonnet-4-6" } });
    expect(leadEffort.value).toBe("");

    // Switching Lead to Pi resets model/effort and populates Pi's models.
    fireEvent.click(screen.getByTestId("multi-team-lead-tool-pi"));
    expect((screen.getByTestId("multi-team-lead-model") as HTMLSelectElement).value).toBe("");
    expect(within(screen.getByTestId("multi-team-lead-model")).getByText("GPT-5.4")).toBeInTheDocument();

    // Workers bounds: starts at 1 (no remove button).
    expect(screen.queryByTestId("multi-team-worker-remove-0")).toBeNull();
    const addBtn = screen.getByTestId("multi-team-add-worker") as HTMLButtonElement;
    expect(addBtn.disabled).toBe(false);

    // Add up to 3 workers -> add button disables at 3!
    fireEvent.click(addBtn);
    fireEvent.click(addBtn);
    expect(screen.getByTestId("multi-team-worker-2")).toBeInTheDocument();
    expect(addBtn.disabled).toBe(true);

    // Edit worker focus note and remove one worker back down to 2.
    const hintInput = screen.getByTestId("multi-team-worker-hint-1") as HTMLInputElement;
    fireEvent.change(hintInput, { target: { value: "Write vitest coverage" } });
    expect(hintInput.value).toBe("Write vitest coverage");

    fireEvent.click(screen.getByTestId("multi-team-worker-remove-2"));
    expect(screen.queryByTestId("multi-team-worker-2")).toBeNull();
    expect(addBtn.disabled).toBe(false);

    // Reviewer maxRounds dropdown works and reviewer toggle hides/shows it.
    fireEvent.change(screen.getByTestId("multi-team-max-rounds"), { target: { value: "4" } });
    expect((screen.getByTestId("multi-team-max-rounds") as HTMLSelectElement).value).toBe("4");
    fireEvent.click(screen.getByTestId("multi-team-reviewer-toggle"));
    expect(screen.queryByTestId("multi-team-max-rounds")).toBeNull();
  });

  it("validates empty task, launches a Claude+Pi+Antigravity run, stops an active run, and handles API errors", async () => {
    const startedRun = makeTeamRun({ stage: "planning", round: 1, maxRounds: 2 });
    const stoppedRun = makeTeamRun({ status: "stopped", stage: "stopped", finishedAt: 1735000099 });
    H.postReply["/build/app/sessions/app_team_1/team/start"] = { ok: true, run: startedRun };
    H.postReply["/build/app/sessions/app_team_1/team/stop"] = { ok: true, run: stoppedRun };

    const onStarted = vi.fn();
    const onRunChange = vi.fn();
    const onViewHive = vi.fn();

    render(
      <MultiHarnessTeamModal
        open
        sessionId="app_team_1"
        folder={REPO_FOLDER}
        tools={TOOLS}
        onClose={() => {}}
        onStarted={onStarted}
        onRunChange={onRunChange}
        onViewHive={onViewHive}
      />,
    );

    await screen.findByTestId("multi-team-preset-claude-pi-antigravity");

    // Empty task -> inline error, zero POST calls!
    fireEvent.click(screen.getByTestId("multi-team-start"));
    expect(screen.getByTestId("multi-team-error").textContent).toMatch(/task/i);
    expect(H.posts).toHaveLength(0);

    // Enter task and launch!
    fireEvent.change(screen.getByTestId("multi-team-task"), {
      target: { value: "Implement feature with full test suite" },
    });
    fireEvent.click(screen.getByTestId("multi-team-start"));

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith(startedRun));
    expect(H.posts[0]).toEqual({
      path: "/build/app/sessions/app_team_1/team/start",
      body: {
        task: "Implement feature with full test suite",
        lead: { name: "lead", harness: "claude-code", mode: "plan" },
        workers: [
          {
            name: "worker-1",
            harness: "pi",
            mode: "own",
            taskHint: "Implement changes and run targeted tests",
          },
        ],
        reviewer: { name: "reviewer", harness: "antigravity", mode: "plan" },
        maxRounds: 2,
        presetId: "claude-pi-antigravity",
      },
    });

    // Live run progress view appears with stage stepper, Round badge, View Hive, Stop team.
    const activeSection = await screen.findByTestId("multi-team-active-run");
    expect(activeSection.textContent).toContain("Planning");
    expect(screen.getByTestId("multi-team-round-badge").textContent).toBe("Round 1 of 2");
    fireEvent.click(screen.getByTestId("multi-team-view-hive"));
    expect(onViewHive).toHaveBeenCalledTimes(1);

    // Stop team calls POST .../team/stop and shows Stopped last-run card.
    fireEvent.click(screen.getByTestId("multi-team-stop"));
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/build/app/sessions/app_team_1/team/stop")).toBe(true),
    );
    expect(await screen.findByTestId("multi-team-last-run")).toBeInTheDocument();
    expect(screen.getByTestId("multi-team-last-status").textContent).toContain("Stopped");

    // Start error (e.g. 409 Emergency stop) is surfaced cleanly in role="alert".
    H.postReply["/build/app/sessions/app_team_1/team/start"] = new H.FakeApiError("Emergency stop is active.", 409);
    fireEvent.change(screen.getByTestId("multi-team-task"), { target: { value: "Try again" } });
    fireEvent.click(screen.getByTestId("multi-team-start"));
    await waitFor(() =>
      expect(screen.getByTestId("multi-team-error").textContent).toContain("Emergency stop is active."),
    );
  });

  it("displays finished summary and failed error cleanly while allowing a new run", async () => {
    H.gets["/build/app/sessions/app_team_1/team"] = {
      active: false,
      run: makeTeamRun({
        status: "failed",
        stage: "failed",
        summary: "Worker completed partial draft.",
        error: "Reviewer timed out after 120s.",
      }),
    };

    render(
      <MultiHarnessTeamModal
        open
        sessionId="app_team_1"
        folder={REPO_FOLDER}
        tools={TOOLS}
        onClose={() => {}}
      />,
    );

    const lastRun = await screen.findByTestId("multi-team-last-run");
    expect(lastRun.textContent).toContain("Last run: Failed");
    expect(screen.getByTestId("multi-team-last-summary").textContent).toContain("Worker completed partial draft.");
    expect(screen.getByTestId("multi-team-last-error").textContent).toContain("Reviewer timed out after 120s.");
    // Start form is ready right below to run again.
    expect(screen.getByTestId("multi-team-start")).toBeInTheDocument();
  });

  it("assigns unique worker names after removing a middle worker and re-adding, and preserves fallback name/mode", async () => {
    H.gets["/build/app/team-presets?folder=C%3A%5Cwork%5Crepo"] = {
      presets: [
        {
          id: "blank-defaults",
          name: "Blank Defaults",
          builtin: false,
          lead: { harness: "claude-code" },
          workers: [{ harness: "pi" }],
          reviewer: { harness: "antigravity" },
          maxRounds: 2,
        },
      ],
    };
    H.postReply["/build/app/sessions/app_team_1/team/start"] = { ok: true, run: makeTeamRun() };

    render(
      <MultiHarnessTeamModal
        open
        sessionId="app_team_1"
        folder={REPO_FOLDER}
        tools={TOOLS}
        onClose={() => {}}
      />,
    );

    await screen.findByTestId("multi-team-preset-blank-defaults");

    // Add worker-2 and worker-3 -> remove middle worker (index 1, worker-2) -> add again!
    const addBtn = screen.getByTestId("multi-team-add-worker");
    fireEvent.click(addBtn);
    fireEvent.click(addBtn);
    fireEvent.click(screen.getByTestId("multi-team-worker-remove-1"));
    fireEvent.click(addBtn);

    fireEvent.change(screen.getByTestId("multi-team-task"), { target: { value: "Verify unique worker seats" } });
    fireEvent.click(screen.getByTestId("multi-team-start"));

    await waitFor(() => expect(H.posts).toHaveLength(1));
    const body = H.posts[0].body as {
      lead: { name?: string; mode?: string };
      workers: Array<{ name?: string; mode?: string }>;
      reviewer: { name?: string; mode?: string };
    };
    expect(body.lead.name).toBe("lead");
    expect(body.lead.mode).toBe("plan");
    expect(body.reviewer.name).toBe("reviewer");
    expect(body.reviewer.mode).toBe("plan");
    const workerNames = body.workers.map((w) => w.name);
    expect(new Set(workerNames).size).toBe(3);
    expect(workerNames).toEqual(["worker-1", "worker-3", "worker-2"]);
    expect(body.workers.every((w) => w.mode === "own")).toBe(true);
  });
});

// ── 3. Opt-in `"delegate"` capability checkbox in JarvisTools ───────────────

describe("JarvisTools opt-in delegate checkbox", () => {
  it("defaults OFF, shows plain-language description, PATCHes delegate=true, and stays hidden in helper sessions", async () => {
    const s = decodeCodeSession(makeRawSession())!;
    expect(s.jarvisTools?.delegate).toBe(false);

    // Backward-compatibility: sessions without `delegate` key omit it (preserving v1.414 tests).
    const legacy = decodeCodeSession({
      id: "legacy_1",
      harness: "codex",
      capabilities: { memory: false, browser: false },
    })!;
    expect(legacy.jarvisTools).toEqual({ memory: false, browser: false, handoff: false });

    const path = "/build/app/sessions/app_team_1";
    H.patchReply[path] = {
      session: makeRawSession({
        capabilities: { memory: false, browser: false, handoff: false, delegate: true },
      }),
      applied: { capabilities: "next" },
    };

    const changed = vi.fn();
    render(<JarvisToolsChip session={s} toolName="Claude Code" onChanged={changed} onInfo={() => {}} />);
    fireEvent.click(screen.getByTestId("code-jarvis-tools"));

    const box = screen.getByTestId("code-jarvis-tool-delegate") as HTMLInputElement;
    expect(box.checked).toBe(false);
    expect(screen.getByText("Delegate to other coding tools")).toBeInTheDocument();
    expect(screen.getByText(jarvisToolHint("delegate", "Claude Code", "claude-code"))).toBeInTheDocument();

    fireEvent.click(box);
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(H.patches).toEqual([{ path, body: { capabilities: { delegate: true } } }]);
    expect(changed.mock.calls[0][0].jarvisTools.delegate).toBe(true);
    expect(
      jarvisToolsWords({ memory: false, browser: false, handoff: false, delegate: true }),
    ).toBe("Iron Jarvis tools: Delegate to other coding tools");

    cleanup();

    // Helper sessions MUST NOT offer delegate (depth-1 recursion guard).
    const helper = decodeCodeSession(makeRawSession({ handed_from: "parent_1" }))!;
    render(<JarvisToolsChip session={helper} toolName="Pi" onChanged={() => {}} onInfo={() => {}} />);
    fireEvent.click(screen.getByTestId("code-jarvis-tools"));
    expect(screen.queryByTestId("code-jarvis-tool-delegate")).toBeNull();
    expect(screen.getByTestId("code-jarvis-tool-memory")).toBeInTheDocument();
  });
});

// ── 4. BuildCodeView integration & Zero Visual Clutter Guardrail ────────────

describe("BuildCodeView multi-tool team integration & calm idle guardrail", () => {
  it("MultiToolTeamMenuItem renders nothing when onOpenTeam is omitted", () => {
    const { container } = render(<MultiToolTeamMenuItem />);
    expect(container.innerHTML).toBe("");
  });

  it("shows ZERO team pill, ZERO Swarm tab, and makes ZERO /team requests when idle", async () => {
    render(<BuildCodeView initialSession="app_team_1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session");

    expect(screen.queryByTestId("code-session-team-pill")).toBeNull();
    expect(screen.queryByTestId("code-session-swarm-pill")).toBeNull();
    expect(screen.queryByTestId("code-pane-tab-swarm")).toBeNull();
    expect(screen.queryByTestId("multi-team-modal")).toBeNull();
    expect(H.getCalls.some((c) => c.includes("/team"))).toBe(false);
  });

  it("opens from ⋯ menu, starts Claude+Pi+Antigravity team, reveals live header pill + Swarm Hive tab, polls stage updates, and hides pill when done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    const planningRun = makeTeamRun({ status: "running", stage: "planning", round: 1, maxRounds: 2 });
    const workingRun = makeTeamRun({ status: "running", stage: "working", round: 1, maxRounds: 2 });
    const doneRun = makeTeamRun({
      status: "done",
      stage: "done",
      round: 1,
      maxRounds: 2,
      summary: "All tests pass.",
      finishedAt: 1735000100,
    });

    H.postReply["/build/app/sessions/app_team_1/team/start"] = { ok: true, run: planningRun };
    let pollIdx = 0;
    H.gets["/build/app/sessions/app_team_1/team"] = () => {
      // Call 0: modal initial GET -> no run yet.
      // Call 1: first live poll -> working.
      // Call 2+: second live poll -> done!
      const n = pollIdx++;
      if (n === 0) return { active: false, run: null };
      if (n === 1) return { active: true, run: workingRun };
      return { active: false, run: doneRun };
    };

    render(<BuildCodeView active initialSession="app_team_1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session-more");

    // Open quiet "Multi-tool team…" from ⋯ menu.
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(screen.getByTestId("code-multi-tool-team"));

    await screen.findByTestId("multi-team-modal");
    await screen.findByTestId("multi-team-preset-claude-pi-antigravity");

    // Enter task and launch.
    fireEvent.change(screen.getByTestId("multi-team-task"), {
      target: { value: "Build Milestone 3 team flow" },
    });
    fireEvent.click(screen.getByTestId("multi-team-start"));

    // Header immediately shows "Team: Planning" pill AND Swarm Hive tab opens automatically!
    const teamPill = await screen.findByTestId("code-session-team-pill");
    expect(teamPill.textContent).toContain("Team: Planning");
    expect(screen.getByTestId("code-pane-tab-swarm")).toBeInTheDocument();
    await screen.findByTestId("swarm-hive-svg");

    // Click "View Hive" inside modal to dismiss modal straight to the live Hive.
    fireEvent.click(screen.getByTestId("multi-team-view-hive"));
    expect(screen.queryByTestId("multi-team-modal")).toBeNull();

    // Flush passive effects so useVisibleInterval registers its timer deterministically.
    await act(async () => {});

    // First poll advances header pill to "Team: Working".
    await act(async () => {
      vi.advanceTimersByTime(TEAM_POLL_MS + 50);
    });
    await waitFor(() =>
      expect(screen.getByTestId("code-session-team-pill").textContent).toContain("Team: Working"),
    );

    // Second poll marks team "done": header pill disappears cleanly, Swarm tab remains available, polling stops!
    await act(async () => {
      vi.advanceTimersByTime(TEAM_POLL_MS + 50);
    });
    await waitFor(() => expect(screen.queryByTestId("code-session-team-pill")).toBeNull());
    expect(screen.getByTestId("code-pane-tab-swarm")).toBeInTheDocument();

    const teamPollsAfterDone = H.getCalls.filter((c) => c === "/build/app/sessions/app_team_1/team").length;
    await act(async () => {
      vi.advanceTimersByTime(TEAM_POLL_MS * 3);
    });
    expect(H.getCalls.filter((c) => c === "/build/app/sessions/app_team_1/team").length).toBe(
      teamPollsAfterDone,
    );
  });

  it("pauses /team polling and closes modal portal when BuildCodeView is parked (active={false})", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = makeTeamRun({ status: "running", stage: "working", round: 1, maxRounds: 2 });
    H.postReply["/build/app/sessions/app_team_1/team/start"] = { ok: true, run: running };
    H.gets["/build/app/sessions/app_team_1/team"] = { active: true, run: running };

    const view = render(<BuildCodeView active initialSession="app_team_1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session-more");
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(screen.getByTestId("code-multi-tool-team"));
    await screen.findByTestId("multi-team-active-run");
    await screen.findByTestId("code-session-team-pill");

    // Park behind Terminal -> modal closes & polling stops!
    const pollsBeforePark = H.getCalls.filter((c) => c === "/build/app/sessions/app_team_1/team").length;
    view.rerender(<BuildCodeView active={false} initialSession="app_team_1" onOpenedTerminal={() => {}} />);
    expect(screen.queryByTestId("multi-team-modal")).toBeNull();

    await act(async () => {
      vi.advanceTimersByTime(TEAM_POLL_MS * 4);
    });
    expect(H.getCalls.filter((c) => c === "/build/app/sessions/app_team_1/team").length).toBe(
      pollsBeforePark,
    );
  });

  it("hydrates an already-running team pill when returning to a has_swarm session without opening the modal", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reviewingRun = makeTeamRun({ status: "running", stage: "reviewing", round: 2, maxRounds: 2 });
    const doneRun = makeTeamRun({ status: "done", stage: "done", round: 2, maxRounds: 2, summary: "Approved." });
    H.gets["/build/app/sessions"] = { sessions: [makeRawSession({ has_swarm: true })] };
    H.gets["/build/app/sessions/app_team_1"] = {
      session: makeRawSession({ has_swarm: true }),
      events: [{ type: "user", at: "t1", text: "Hello" }],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
      has_swarm: true,
    };
    let calls = 0;
    H.gets["/build/app/sessions/app_team_1/team"] = () => {
      calls += 1;
      return calls === 1 ? { active: true, run: reviewingRun } : { active: false, run: doneRun };
    };

    render(<BuildCodeView active initialSession="app_team_1" onOpenedTerminal={() => {}} />);
    const pill = await screen.findByTestId("code-session-team-pill");
    expect(pill.textContent).toContain("Team: Reviewing");
    expect(screen.queryByTestId("multi-team-modal")).toBeNull();

    // Flush React passive effects so useVisibleInterval registers its interval before advancing fake timers.
    await act(async () => {});

    // Live polling continues automatically until finished.
    await act(async () => {
      vi.advanceTimersByTime(TEAM_POLL_MS + 50);
    });
    await waitFor(() => expect(screen.queryByTestId("code-session-team-pill")).toBeNull());
  });
});
