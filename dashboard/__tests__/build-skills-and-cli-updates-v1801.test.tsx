/**
 * v1.801.0 — Mid-Sentence `/skill` + Full Skill Discovery in Build › Code
 * + Coding Tool Updates Modal & Contextual Session CLI-Updated Restart Notice.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    body?: unknown;
    constructor(message: string, status = 0, body?: unknown) {
      super(message);
      this.status = status;
      this.body = body;
      this.name = "ApiError";
    }
  }
  return {
    FakeApiError,
    gets: {} as Record<string, unknown>,
    getCalls: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    postReply: {} as Record<string, unknown>,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "",
  get: (path: string) => {
    H.getCalls.push(path);
    const key = path.replace(/\?limit=1$/, "");
    const r = H.gets[key];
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
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({ ok: true }),
  put: () => Promise.resolve({ ok: true }),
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

import { SLASH_ROWS, pickCommand, slashAt } from "@/lib/buildAppHistory";
import { decodeBuildSkills, decodeCodeSession, decodeCodeSessionView } from "@/lib/buildApp";
import {
  cliUpdatedBannerWords,
  decodeCliRefreshResult,
  decodeCliStatusList,
  decodeCliUpdateResult,
  decodeRestartCliResult,
  formatCliVersion,
  mergeRefreshedCliTools,
} from "@/lib/buildCliUpdates";
import { buildSkillsPath, mergeCommandsAndSkills } from "@/components/buildCode/useToolCommands";
import { CliUpdatesModal } from "@/components/buildCode/CliUpdatesModal";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { decodeCodingTools } from "@/lib/buildApp";

const MODES = [
  { id: "ask", label: "Ask first", dangerous: false },
  { id: "full", label: "Full access", dangerous: true },
];

const CLAUDE = {
  id: "claude-code",
  label: "Claude Code",
  installed: true,
  signed_in: true,
  version: "2.1.311",
  modes: MODES,
  hidden_modes: [],
  models: [{ id: "", label: "Claude Code's default" }],
  efforts: [],
  accounts: [],
  commands: [],
};

const CODEX = {
  id: "codex",
  label: "Codex",
  installed: true,
  signed_in: true,
  version: "0.42.0",
  modes: MODES,
  hidden_modes: [],
  models: [{ id: "", label: "Codex's default" }],
  efforts: [],
  accounts: [],
  commands: [{ name: "compact", description: "Summarize the conversation" }],
};

const PI = {
  id: "pi",
  label: "Pi",
  installed: true,
  own_sign_in: true,
  signed_in: true,
  version: "1.4.0",
  modes: [{ id: "own", label: "Its own rules", dangerous: false }],
  hidden_modes: [],
  models: [{ id: "", label: "Pi's default" }],
  efforts: [],
  accounts: [],
  commands: [
    { name: "compact", description: "Compact", source: "pi" },
    { name: "skill:swarm-goal", description: "Swarm goal", source: "skill" },
  ],
};

const SIX_CLI_TOOLS = [
  {
    id: "claude-code",
    label: "Claude Code",
    installed: true,
    binaryPath: "C:\\Users\\me\\.local\\bin\\claude.exe",
    installedVersion: "2.1.311",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "npm install -g @anthropic-ai/claude-code@latest",
    fingerprintChanged: false,
    doctorOk: true,
    doctorNote: "Stream schema compatible",
    checkedAt: "2026-12-24T22:00:00Z",
  },
  {
    id: "codex",
    label: "Codex",
    installed: true,
    binaryPath: "C:\\Users\\me\\AppData\\Roaming\\npm\\codex.cmd",
    installedVersion: "0.42.0",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "npm install -g @openai/codex@latest",
    fingerprintChanged: true,
    doctorOk: true,
    doctorNote: "JSON-RPC protocol compatible",
    checkedAt: "2026-12-24T22:00:00Z",
  },
  {
    id: "pi",
    label: "Pi",
    installed: true,
    binaryPath: "C:\\Users\\me\\AppData\\Roaming\\npm\\pi.cmd",
    installedVersion: "1.4.0",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "npm install -g @mariozechner/pi-coding-agent@latest",
    fingerprintChanged: false,
    doctorOk: false,
    doctorNote: "Flag --rpc-v2 missing",
    checkedAt: "2026-12-24T22:00:00Z",
  },
  {
    id: "opencode",
    label: "OpenCode",
    installed: false,
    binaryPath: "",
    installedVersion: "",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "npm install -g opencode-ai@latest",
    fingerprintChanged: false,
    doctorOk: false,
    doctorNote: "OpenCode is not installed on this PC.",
    checkedAt: "",
  },
  {
    id: "grok",
    label: "Grok",
    installed: false,
    binaryPath: "",
    installedVersion: "",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "",
    fingerprintChanged: false,
    doctorOk: null,
    doctorNote: "",
    checkedAt: "",
  },
  {
    id: "antigravity",
    label: "Antigravity",
    installed: true,
    binaryPath: "C:\\Users\\me\\.gemini\\antigravity\\agy.exe",
    installedVersion: "1.5.2",
    latestVersion: "",
    updateAvailable: false,
    updateCommand: "agy update",
    fingerprintChanged: false,
    doctorOk: true,
    doctorNote: "ACP handshake OK",
    checkedAt: "2026-12-24T22:00:00Z",
  },
];

const sess = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  harness: "claude-code",
  folder: "C:\\work\\shop",
  title: `Session ${id}`,
  account: "",
  model: "",
  effort: "",
  mode: "ask",
  harness_session_id: "",
  created_at: "2026-12-24T09:00:00Z",
  updated_at: "2026-12-24T09:00:00Z",
  archived_at: null,
  last_error: "",
  ...over,
});

function seed(sessions: Record<string, unknown>[] = [], tools: Record<string, unknown>[] = [CLAUDE, CODEX, PI]) {
  H.gets = {
    "/build/app/harnesses": { harnesses: tools },
    "/build/app/sessions": { sessions, work_root: "C:\\Users\\me\\Documents\\Iron Jarvis" },
    "/editor/options": { editors: [], preferred: "" },
  };
}

beforeEach(() => {
  H.getCalls = [];
  H.posts = [];
  H.postReply = {};
  seed();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
});

/* ===================================================== 1. Pure slash & skill rules */

describe("mid-sentence /skill & $skill rules", () => {
  it("matches mid-sentence / and $ while rejecting URLs, file paths, and and/or", () => {
    // Positive cases
    expect(slashAt("/")).toEqual({ start: 0, query: "" });
    expect(slashAt("/swarm")).toEqual({ start: 0, query: "swarm" });
    expect(slashAt("please run /swarm")).toEqual({ start: 11, query: "swarm" });
    expect(slashAt("please run /swarm on this", 17)).toEqual({ start: 11, query: "swarm" });
    expect(slashAt("line one\n/pixio-skill")).toEqual({ start: 9, query: "pixio-skill" });
    expect(slashAt("use /skill:pixio-skill")).toEqual({ start: 4, query: "skill:pixio-skill" });
    expect(slashAt("run /plugin.foo_bar")).toEqual({ start: 4, query: "plugin.foo_bar" });
    expect(slashAt("please run $review-pr on this", 21, { dollar: true })).toEqual({
      start: 11,
      query: "review-pr",
      trigger: "$",
    });
    expect(slashAt("please run $review-pr", 21, { dollar: false })).toBeNull();

    // Negative cases: URLs, relative/absolute/Windows paths, prose slashes
    expect(slashAt("https://foo/bar")).toBeNull();
    expect(slashAt("http://example.com/path")).toBeNull();
    expect(slashAt("visit https://")).toBeNull();
    expect(slashAt("edit src/app/page.tsx")).toBeNull();
    expect(slashAt("open C:/Users")).toBeNull();
    expect(slashAt("/foo/bar")).toBeNull();
    expect(slashAt("check /etc/hosts")).toBeNull();
    expect(slashAt("use and/or")).toBeNull();
    expect(slashAt("see a/b")).toBeNull();
    expect(slashAt("cost $100/mo", 12, { dollar: true })).toBeNull();
    expect(slashAt("please run /swarm ")).toBeNull();
  });

  it("pickCommand replaces only the active token and avoids double-space mid-sentence", () => {
    const mid = pickCommand("please run /sw on this", { start: 11, query: "sw" }, "swarm");
    expect(mid).toEqual({ text: "please run /swarm on this", caret: 18 });
    // Caret lands past the space so slashAt closes the menu cleanly.
    expect(slashAt(mid.text, mid.caret)).toBeNull();

    const end = pickCommand("please run /sw", { start: 11, query: "sw" }, "swarm");
    expect(end).toEqual({ text: "please run /swarm ", caret: 18 });
    expect(slashAt(end.text, end.caret)).toBeNull();

    const dollarMid = pickCommand("check $rev right now", { start: 6, query: "rev" }, "review-pr", "$");
    expect(dollarMid).toEqual({ text: "check $review-pr right now", caret: 17 });
    expect(slashAt(dollarMid.text, dollarMid.caret, { dollar: true })).toBeNull();

    expect(SLASH_ROWS).toBe(200);
  });

  it("decodes /build/app/skills and merges + deduplicates against native commands and Pi skill: names", () => {
    expect(buildSkillsPath("claude-code", "C:\\work\\shop")).toBe(
      `/build/app/skills?harness=claude-code&folder=${encodeURIComponent("C:\\work\\shop")}`,
    );
    expect(buildSkillsPath("codex", null)).toBe("/build/app/skills?harness=codex");

    const decoded = decodeBuildSkills({
      skills: [
        { name: "/pixio-skill", description: "Make pictures", source: "skill", origin: "user", prefix: "/" },
        { name: "$review-pr", description: "Review PR", source: "skill", origin: "codex", prefix: "$" },
        { name: "Pixio-Skill", description: "Duplicate case", source: "skill", origin: "claude-code", prefix: "/" },
      ],
    });
    expect(decoded).toEqual([
      { name: "pixio-skill", description: "Make pictures", source: "skill", origin: "user" },
      { name: "review-pr", description: "Review PR", source: "skill", origin: "codex", prefix: "$" },
    ]);

    const merged = mergeCommandsAndSkills(
      [
        { name: "compact", description: "Compact", source: "pi" },
        { name: "skill:swarm-goal", description: "Native Pi skill", source: "skill" },
        { name: "pixio-skill", description: "Native Claude skill" },
      ],
      [
        { name: "swarm-goal", description: "Duplicate of Pi skill:swarm-goal", source: "skill", origin: "pi" },
        { name: "skill:pixio-skill", description: "Duplicate of native pixio-skill", source: "skill", origin: "user" },
        { name: "PIXIO-SKILL", description: "Duplicate case", source: "skill", origin: "user" },
        { name: "research", description: "Deep research", source: "skill", origin: "builtin" },
        { name: "review-pr", description: "Codex review", source: "skill", origin: "codex", prefix: "$" },
      ],
    );
    expect(merged.map((c) => c.name)).toEqual([
      "compact",
      "skill:swarm-goal",
      "pixio-skill",
      "research",
      "review-pr",
    ]);
    expect(merged[3]).toMatchObject({ name: "research", source: "skill", origin: "builtin" });
    expect(merged[4]).toMatchObject({ name: "review-pr", source: "skill", origin: "codex", prefix: "$" });
  });
});

/* ===================================================== 2. Composer skill discovery & >20 rows */

describe("Build › Code composers: mid-sentence pick, >20 skills, and /build/app/skills merge", () => {
  it("StartComposer merges /build/app/skills, shows >20 skills, and picks mid-sentence without double space", async () => {
    const manySkills = Array.from({ length: 30 }, (_, i) => ({
      name: `skill-${String(i + 1).padStart(2, "0")}`,
      description: `Skill number ${i + 1}`,
      source: "skill",
      origin: "user",
      prefix: "/",
    }));
    const folder = "C:\\work\\shop";
    H.gets[`/build/app/commands?harness=claude-code&folder=${encodeURIComponent(folder)}`] = {
      commands: [
        { name: "compact", description: "Compact context" },
        { name: "skill-01", description: "Native duplicate of skill-01" },
      ],
      reading: false,
    };
    H.gets[`/build/app/skills?harness=claude-code&folder=${encodeURIComponent(folder)}`] = {
      skills: manySkills,
    };

    render(
      <StartComposer
        tools={decodeCodingTools({ harnesses: [CLAUDE] })}
        toolsError={null}
        startFolder={folder}
        onStarted={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByTestId("code-start-tool").textContent).toContain("Claude Code"));
    const box = screen.getByTestId("code-start-box") as HTMLTextAreaElement;

    // Bare "/" lists all 31 deduplicated rows (1 native + 30 skills; >20 NOT truncated).
    fireEvent.change(box, { target: { value: "/" } });
    const menu = await screen.findByTestId("code-start-slash-menu");
    await waitFor(() => expect(within(menu).getAllByRole("option")).toHaveLength(31));
    expect(within(menu).getByTestId("code-start-command-skill-30")).toBeInTheDocument();

    // Mid-sentence "/skill-3" picks without inserting a double space.
    fireEvent.change(box, { target: { value: "please run /skill-3 on this", selectionStart: 19 } });
    const midMenu = await screen.findByTestId("code-start-slash-menu");
    fireEvent.click(within(midMenu).getByTestId("code-start-command-skill-30"));
    expect(box.value).toBe("please run /skill-30 on this");
    expect(screen.queryByTestId("code-start-slash-menu")).toBeNull();
  });

  it("CodeComposer merges /build/app/skills with Pi skill: dedup, tolerates missing /skills, and suppresses mid-sentence no-commands flash", async () => {
    const folder = "C:\\work\\shop";
    seed([sess("p1", { harness: "pi", mode: "own", folder })], [PI, CLAUDE]);
    H.gets["/build/app/sessions/p1"] = {
      session: sess("p1", { harness: "pi", mode: "own", folder }),
      events: [],
      running: false,
      pending: [],
      commands: PI.commands,
    };
    H.gets["/build/app/sessions/p1/commands"] = { commands: PI.commands, reading: false };
    H.gets[`/build/app/skills?harness=pi&folder=${encodeURIComponent(folder)}`] = {
      skills: [
        { name: "swarm-goal", description: "Should dedup against skill:swarm-goal", source: "skill", origin: "pi", prefix: "/" },
        { name: "pixio-skill", description: "Make images", source: "skill", origin: "user", prefix: "/" },
      ],
    };

    render(<BuildCodeView initialSession="p1" onOpenedTerminal={() => {}} />);
    const box = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;

    fireEvent.change(box, { target: { value: "please use /" } });
    const menu = await screen.findByTestId("code-slash-menu");
    await waitFor(() => expect(within(menu).getByTestId("code-command-pixio-skill")).toBeInTheDocument());
    // Pi native compact + skill:swarm-goal + discovered pixio-skill (swarm-goal deduplicated!)
    expect(within(menu).getAllByRole("option")).toHaveLength(3);
    expect(within(menu).queryByTestId("code-command-swarm-goal")).toBeNull();

    // Pick mid-sentence without double space
    fireEvent.change(box, { target: { value: "please use /pix here", selectionStart: 15 } });
    const m2 = await screen.findByTestId("code-slash-menu");
    fireEvent.click(within(m2).getByTestId("code-command-pixio-skill"));
    expect(box.value).toBe("please use /pixio-skill here");
    cleanup();

    // Mid-sentence typing with 0 commands does NOT flash "listed no commands"
    seed([sess("c1", { harness: "claude-code", folder })], [CLAUDE]);
    H.gets["/build/app/sessions/c1"] = {
      session: sess("c1", { harness: "claude-code", folder }),
      events: [],
      running: false,
      pending: [],
      commands: [],
    };
    H.gets["/build/app/sessions/c1/commands"] = { commands: [], reading: false };
    // /build/app/skills intentionally unmocked (404) — graceful fallback!
    render(<BuildCodeView initialSession="c1" onOpenedTerminal={() => {}} />);
    const box2 = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;
    fireEvent.change(box2, { target: { value: "a /foo" } });
    await act(async () => {});
    expect(screen.queryByTestId("code-slash-status")).toBeNull();

    // Whereas "/" at start of box DOES show the honest status line
    fireEvent.change(box2, { target: { value: "/" } });
    expect((await screen.findByTestId("code-slash-status")).textContent).toContain("Claude Code listed no commands");
  });

  it("StartComposer supports Codex mid-sentence $skill pick from /build/app/skills without double space", async () => {
    H.gets["/build/app/commands?harness=codex"] = {
      commands: [{ name: "compact", description: "Compact" }],
      reading: false,
    };
    H.gets["/build/app/skills?harness=codex"] = {
      skills: [
        { name: "review-pr", description: "Review PR", source: "skill", origin: "codex", prefix: "$" },
        { name: "research", description: "Deep research", source: "skill", origin: "builtin", prefix: "/" },
      ],
    };

    render(
      <StartComposer
        tools={decodeCodingTools({ harnesses: [CODEX] })}
        toolsError={null}
        onStarted={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByTestId("code-start-tool").textContent).toContain("Codex"));
    const box = screen.getByTestId("code-start-box") as HTMLTextAreaElement;

    fireEvent.change(box, { target: { value: "please run $rev on this", selectionStart: 15 } });
    const menu = await screen.findByTestId("code-start-slash-menu");
    await waitFor(() => expect(within(menu).getByTestId("code-start-command-review-pr")).toBeInTheDocument());
    // "$" trigger shows Codex "$" skills first and cross-tool skills after, excluding non-skill commands
    expect(within(menu).queryByTestId("code-start-command-compact")).toBeNull();
    fireEvent.click(within(menu).getByTestId("code-start-command-review-pr"));
    expect(box.value).toBe("please run $review-pr on this");
  });

  it("exact-name mid-sentence pick (done.text === text) advances DOM caret past the space and never leaks caretAfterPick in both composers", async () => {
    // 1) StartComposer
    H.gets["/build/app/commands?harness=claude-code"] = {
      commands: [{ name: "review", description: "Review code" }],
      reading: false,
    };
    render(
      <StartComposer
        tools={decodeCodingTools({ harnesses: [CLAUDE] })}
        toolsError={null}
        onStarted={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByTestId("code-start-tool").textContent).toContain("Claude Code"));
    const startBox = screen.getByTestId("code-start-box") as HTMLTextAreaElement;
    fireEvent.change(startBox, { target: { value: "Run /review on this", selectionStart: 11 } });
    startBox.setSelectionRange(11, 11);
    const startMenu = await screen.findByTestId("code-start-slash-menu");
    fireEvent.click(within(startMenu).getByTestId("code-start-command-review"));
    expect(startBox.value).toBe("Run /review on this");
    expect(startBox.selectionStart).toBe(12);
    expect(screen.queryByTestId("code-start-slash-menu")).toBeNull();
    // Subsequent unrelated edit at end of text must NOT jump cursor back to 12.
    fireEvent.change(startBox, { target: { value: "Run /review on this!", selectionStart: 20 } });
    expect(startBox.selectionStart).toBe(20);
    cleanup();

    // 2) CodeComposer
    seed([sess("r1", { harness: "claude-code" })], [CLAUDE]);
    H.gets["/build/app/sessions/r1"] = {
      session: sess("r1", { harness: "claude-code" }),
      events: [],
      running: false,
      pending: [],
      commands: [{ name: "review", description: "Review code" }],
    };
    H.gets["/build/app/sessions/r1/commands"] = {
      commands: [{ name: "review", description: "Review code" }],
      reading: false,
    };
    render(<BuildCodeView initialSession="r1" onOpenedTerminal={() => {}} />);
    const codeBox = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;
    fireEvent.change(codeBox, { target: { value: "Run /review on this", selectionStart: 11 } });
    codeBox.setSelectionRange(11, 11);
    const codeMenu = await screen.findByTestId("code-slash-menu");
    fireEvent.click(within(codeMenu).getByTestId("code-command-review"));
    expect(codeBox.value).toBe("Run /review on this");
    expect(codeBox.selectionStart).toBe(12);
    expect(screen.queryByTestId("code-slash-menu")).toBeNull();
    fireEvent.change(codeBox, { target: { value: "Run /review on this!", selectionStart: 20 } });
    expect(codeBox.selectionStart).toBe(20);
  });
});

/* ===================================================== 3. Pure CLI status decoders */

describe("buildCliUpdates pure decoders and banner copy", () => {
  it("decodes camelCase and snake_case payloads and formats update banner copy", () => {
    const tools = decodeCliStatusList({
      tools: [
        {
          id: "claude-code",
          installed: true,
          binary_path: "C:\\bin\\claude.exe",
          installed_version: "2.1.1",
          latest_version: "2.1.2",
          update_available: true,
          update_command: "npm i -g @anthropic-ai/claude-code",
          fingerprint_changed: true,
          doctor_ok: true,
          doctor_note: "OK",
          checked_at: 1766613600,
        },
        { id: "" },
      ],
    });
    expect(tools).toHaveLength(1);
    expect(tools[0]).toMatchObject({
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      binaryPath: "C:\\bin\\claude.exe",
      installedVersion: "2.1.1",
      latestVersion: "2.1.2",
      updateAvailable: true,
      fingerprintChanged: true,
      doctorOk: true,
      doctorNote: "OK",
    });
    expect(tools[0].checkedAt).toMatch(/^2025-|^2026-/);

    expect(decodeCliRefreshResult({ ok: true, refreshed: ["pi"], tools: SIX_CLI_TOOLS })).toMatchObject({
      ok: true,
      refreshed: ["pi"],
    });
    expect(decodeCliUpdateResult({ ok: true, terminal_id: "term-9", command: "agy update" })).toEqual({
      ok: true,
      terminalId: "term-9",
      command: "agy update",
    });
    expect(decodeRestartCliResult({ ok: true, restarted: true })).toEqual({ ok: true, restarted: true });

    expect(formatCliVersion("2.1.3")).toBe("v2.1.3");
    expect(formatCliVersion("v2.1.3")).toBe("v2.1.3");
    expect(formatCliVersion("previous version")).toBe("previous version");
    expect(formatCliVersion("updated version")).toBe("updated version");
    expect(formatCliVersion("nightly")).toBe("nightly");
    expect(cliUpdatedBannerWords("Claude Code", "2.1.311", "2.1.320")).toBe(
      "Claude Code updated on disk (v2.1.311 → v2.1.320).",
    );
    expect(cliUpdatedBannerWords("Claude Code", "previous version", "updated version")).toBe(
      "Claude Code updated on disk (previous version → updated version).",
    );
    expect(cliUpdatedBannerWords("Codex", "", "0.43.0")).toBe("Codex updated on disk (v0.43.0).");
    expect(cliUpdatedBannerWords("Codex", "0.42.0", "")).toBe("");

    // mergeRefreshedCliTools preserves checked latestVersion & updateAvailable when refresh returns empty latestVersion
    const prevChecked = decodeCliStatusList({
      tools: [
        { ...SIX_CLI_TOOLS[0], latestVersion: "2.1.320", updateAvailable: true },
        { ...SIX_CLI_TOOLS[1], latestVersion: "0.42.0", updateAvailable: false },
        { ...SIX_CLI_TOOLS[2], latestVersion: "1.5.0", updateAvailable: true },
      ],
    });
    const nextRefreshed = decodeCliStatusList({
      tools: [
        // Still on 2.1.311 -> preserve updateAvailable: true + latestVersion: "2.1.320"
        { ...SIX_CLI_TOOLS[0], latestVersion: "", updateAvailable: false },
        // Still on 0.42.0 -> preserve latestVersion: "0.42.0" + updateAvailable: false
        { ...SIX_CLI_TOOLS[1], latestVersion: "", updateAvailable: false },
        // Upgraded on disk to 1.5.0 (matches old latestVersion) -> preserve latestVersion, flip updateAvailable: false
        { ...SIX_CLI_TOOLS[2], installedVersion: "1.5.0", latestVersion: "", updateAvailable: false },
      ],
    });
    const mergedTools = mergeRefreshedCliTools(prevChecked, nextRefreshed);
    expect(mergedTools[0]).toMatchObject({ id: "claude-code", latestVersion: "2.1.320", updateAvailable: true });
    expect(mergedTools[1]).toMatchObject({ id: "codex", latestVersion: "0.42.0", updateAvailable: false });
    expect(mergedTools[2]).toMatchObject({ id: "pi", latestVersion: "1.5.0", updateAvailable: false });

    // Session decoders pick up cli_updated_from / cli_updated_to from both session & top-level view
    expect(decodeCodeSession(sess("s1", { cli_updated_from: "1.0", cli_updated_to: "1.1" }))).toMatchObject({
      cliUpdatedFrom: "1.0",
      cliUpdatedTo: "1.1",
    });
    const viewTop = decodeCodeSessionView({
      session: sess("s2"),
      events: [],
      running: false,
      pending: [],
      cli_updated_from: "2.0",
      cli_updated_to: "2.1",
    });
    expect(viewTop?.session).toMatchObject({ cliUpdatedFrom: "2.0", cliUpdatedTo: "2.1" });
  });
});

/* ===================================================== 4. CliUpdatesModal */

describe("CliUpdatesModal", () => {
  it("renders nothing and fetches nothing while closed", () => {
    render(<CliUpdatesModal open={false} onClose={() => {}} />);
    expect(screen.queryByTestId("cli-updates-modal")).toBeNull();
    expect(H.getCalls).toEqual([]);
  });

  it("loads all 6 tools with logos, checks latest versions, refreshes catalogs, and launches terminal update", async () => {
    H.gets["/build/app/cli-status?check_latest=0"] = { tools: SIX_CLI_TOOLS };
    H.gets["/build/app/cli-status?check_latest=1"] = {
      tools: SIX_CLI_TOOLS.map((t) =>
        t.id === "claude-code"
          ? { ...t, latestVersion: "2.1.320", updateAvailable: true }
          : t.installed
            ? { ...t, latestVersion: t.installedVersion, updateAvailable: false }
            : t,
      ),
    };
    H.postReply["/build/app/cli-status/refresh"] = {
      ok: true,
      refreshed: ["claude-code", "codex"],
      tools: SIX_CLI_TOOLS.map((t) => ({ ...t, fingerprintChanged: false })),
    };
    H.postReply["/build/app/cli-status/claude-code/update"] = {
      ok: true,
      terminal_id: "term-upd-1",
      pane: { id: "term-upd-1", title: "Update Claude Code" },
      command: "npm install -g @anthropic-ai/claude-code@latest",
    };

    const onClose = vi.fn();
    const onOpenedTerminal = vi.fn();
    const onRefreshed = vi.fn();
    render(
      <CliUpdatesModal
        open
        onClose={onClose}
        onOpenedTerminal={onOpenedTerminal}
        onRefreshed={onRefreshed}
      />,
    );

    const list = await screen.findByTestId("cli-updates-list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(6);
    for (const id of ["claude-code", "codex", "pi", "opencode", "grok", "antigravity"]) {
      const row = within(list).getByTestId(`cli-tool-row-${id}`);
      expect(row.querySelector(`[data-tool-mark="${id}"]`)).toBeTruthy();
    }
    expect(screen.getByTestId("cli-tool-version-claude-code").textContent).toBe("v2.1.311");
    expect(screen.getByTestId("cli-tool-version-opencode").textContent).toBe("Not installed");
    expect(screen.queryByTestId("cli-tool-doctor-opencode")).toBeNull();
    expect(screen.getByTestId("cli-tool-doctor-note-opencode").className).toContain("text-zinc-500");
    expect(screen.getByTestId("cli-tool-update-opencode").textContent).toContain("Install in terminal");
    expect(screen.getByTestId("cli-tool-doctor-claude-code").textContent).toContain("Compatible");
    expect(screen.getByTestId("cli-tool-doctor-pi").textContent).toContain("Check warning");
    expect(screen.getByTestId("cli-tool-doctor-note-pi").textContent).toContain("Flag --rpc-v2 missing");
    expect(screen.getByTestId("cli-tool-changed-codex")).toBeInTheDocument();

    // Check for updates -> GET /build/app/cli-status?check_latest=1
    fireEvent.click(screen.getByTestId("cli-updates-check-latest"));
    expect((await screen.findByTestId("cli-tool-update-badge-claude-code")).textContent).toContain("v2.1.320");
    expect(screen.getByTestId("cli-tool-uptodate-codex").textContent).toContain("v0.42.0");
    expect(screen.getByTestId("cli-updates-status").textContent).toContain("1 update available");
    expect(H.getCalls).toContain("/build/app/cli-status?check_latest=1");

    // Initial load(false) had codex.fingerprintChanged = true -> notified parent
    const refreshedBeforeClick = onRefreshed.mock.calls.length;
    expect(refreshedBeforeClick).toBeGreaterThanOrEqual(1);

    // Refresh models & commands -> POST /build/app/cli-status/refresh (returns latestVersion: "")
    // Previously checked Update available / Up to date badges MUST stay intact!
    fireEvent.click(screen.getByTestId("cli-updates-refresh-all"));
    await waitFor(() =>
      expect(screen.getByTestId("cli-updates-status").textContent).toContain("Claude Code, Codex"),
    );
    expect(H.posts.find((p) => p.path === "/build/app/cli-status/refresh")?.body).toEqual({ checkLatest: false });
    expect(onRefreshed).toHaveBeenCalledTimes(refreshedBeforeClick + 1);
    expect(screen.getByTestId("cli-tool-update-badge-claude-code").textContent).toContain("v2.1.320");
    expect(screen.getByTestId("cli-tool-uptodate-codex").textContent).toContain("v0.42.0");

    // Update in terminal -> POST /build/app/cli-status/claude-code/update -> closes modal & calls onOpenedTerminal
    fireEvent.click(screen.getByTestId("cli-tool-update-claude-code"));
    await waitFor(() => expect(onOpenedTerminal).toHaveBeenCalledWith("term-upd-1", { id: "term-upd-1", title: "Update Claude Code" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("handles per-tool refresh, load error recovery, and update terminal error alerts", async () => {
    const cleanTools = SIX_CLI_TOOLS.map((t) => ({ ...t, fingerprintChanged: false }));
    let failFirst = true;
    H.gets["/build/app/cli-status?check_latest=0"] = () =>
      failFirst ? new H.FakeApiError("Status check unavailable", 503) : { tools: cleanTools };
    H.postReply["/build/app/cli-status/refresh"] = {
      ok: true,
      refreshed: ["pi"],
      tools: cleanTools,
    };
    H.postReply["/build/app/cli-status/pi/update"] = new H.FakeApiError("Terminal limit reached", 429);

    const onClose = vi.fn();
    const onRefreshed = vi.fn();
    render(<CliUpdatesModal open onClose={onClose} onRefreshed={onRefreshed} />);

    expect((await screen.findByTestId("cli-updates-load-error")).textContent).toContain("Status check unavailable");
    failFirst = false;
    fireEvent.click(screen.getByRole("button", { name: /Try again/i }));
    await screen.findByTestId("cli-updates-list");
    expect(onRefreshed).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("cli-tool-refresh-pi"));
    await waitFor(() => expect(screen.getByTestId("cli-updates-status").textContent).toContain("Pi"));
    expect(H.posts.find((p) => p.path === "/build/app/cli-status/refresh")?.body).toEqual({
      tool: "pi",
      checkLatest: false,
    });
    expect(onRefreshed).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("cli-tool-update-pi"));
    expect((await screen.findByTestId("cli-updates-error")).textContent).toContain("Terminal limit reached");
    expect(onClose).not.toHaveBeenCalled();
  });
});

/* ===================================================== 5. BuildCodeView wiring & session banner */

describe("BuildCodeView: quiet triggers + contextual cliUpdatedTo restart banner", () => {
  it("shows ZERO cli-update banner and makes ZERO cli-status calls when idle/unchanged, and opens modal via ⋯ menu or StartComposer", async () => {
    seed([sess("a1")]);
    H.gets["/build/app/sessions/a1"] = {
      session: sess("a1"),
      events: [],
      running: false,
      pending: [],
    };
    H.gets["/build/app/cli-status?check_latest=0"] = { tools: SIX_CLI_TOOLS };

    render(<BuildCodeView initialSession="a1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-box");
    expect(screen.queryByTestId("code-cli-updated-banner")).toBeNull();
    expect(screen.queryByTestId("cli-updates-modal")).toBeNull();
    expect(H.getCalls.some((p) => p.includes("cli-status"))).toBe(false);

    // Quiet "Coding tool updates…" inside session ⋯ menu opens CliUpdatesModal
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(await screen.findByTestId("code-cli-updates"));
    expect(await screen.findByTestId("cli-updates-modal")).toBeInTheDocument();
    expect(H.getCalls).toContain("/build/app/cli-status?check_latest=0");
    fireEvent.click(screen.getByTestId("cli-updates-close"));
    await waitFor(() => expect(screen.queryByTestId("cli-updates-modal")).toBeNull());
    cleanup();

    // StartComposer quiet footer trigger also opens CliUpdatesModal
    H.getCalls = [];
    seed([]);
    H.gets["/build/app/cli-status?check_latest=0"] = { tools: SIX_CLI_TOOLS };
    render(<BuildCodeView initialSession={null} onOpenedTerminal={() => {}} />);
    const trigger = await screen.findByTestId("code-start-cli-updates");
    expect(H.getCalls.some((p) => p.includes("cli-status"))).toBe(false);
    fireEvent.click(trigger);
    expect(await screen.findByTestId("cli-updates-modal")).toBeInTheDocument();
  });

  it("renders quiet restart banner ONLY when cliUpdatedTo is non-empty, restarts CLI, and clears after refresh", async () => {
    let restarted = false;
    seed([sess("u1")]);
    H.gets["/build/app/sessions/u1"] = () => ({
      session: sess("u1", restarted ? {} : { cli_updated_from: "2.1.311", cli_updated_to: "2.1.320" }),
      events: [],
      running: false,
      pending: [],
    });
    let resolveRestart: ((v: unknown) => void) | null = null;
    H.postReply["/build/app/sessions/u1/restart-cli"] = () =>
      new Promise((res) => {
        resolveRestart = res;
      });

    render(<BuildCodeView initialSession="u1" onOpenedTerminal={() => {}} />);
    const banner = await screen.findByTestId("code-cli-updated-banner");
    expect(banner.textContent).toContain("Claude Code updated on disk (v2.1.311 → v2.1.320).");
    const btn = screen.getByTestId("code-cli-restart") as HTMLButtonElement;
    expect(btn.disabled).toBe(false);

    fireEvent.click(btn);
    expect(btn.disabled).toBe(true);
    expect(btn.textContent).toBe("Restarting…");

    restarted = true;
    await act(async () => {
      resolveRestart?.({ ok: true, restarted: true });
    });

    await waitFor(() => expect(screen.queryByTestId("code-cli-updated-banner")).toBeNull());
    expect(H.posts.some((p) => p.path === "/build/app/sessions/u1/restart-cli")).toBe(true);
    expect(screen.getByTestId("code-info").textContent).toContain("Claude Code restarted on v2.1.320.");
  });

  it("syncs newly detected on-disk CLI update into an already-open idle SessionPane and clears stale fields on restart", async () => {
    let upgradedOnDisk = false;
    let restarted = false;
    const currentSess = () =>
      sess(
        "live1",
        upgradedOnDisk && !restarted
          ? { cli_updated_from: "previous version", cli_updated_to: "updated version" }
          : {},
      );
    H.gets["/build/app/harnesses"] = { harnesses: [CLAUDE] };
    H.gets["/build/app/sessions"] = () => ({
      sessions: [currentSess()],
      work_root: "C:\\Users\\me\\Documents\\Iron Jarvis",
    });
    H.gets["/build/app/sessions/live1"] = () => ({
      session: currentSess(),
      events: [],
      running: false,
      pending: [],
    });
    H.gets["/build/app/cli-status?check_latest=0"] = () => {
      upgradedOnDisk = true;
      return {
        tools: SIX_CLI_TOOLS.map((t) =>
          t.id === "claude-code" ? { ...t, fingerprintChanged: true } : { ...t, fingerprintChanged: false },
        ),
      };
    };
    H.postReply["/build/app/sessions/live1/restart-cli"] = () => {
      restarted = true;
      return { ok: true, restarted: true };
    };

    render(<BuildCodeView initialSession="live1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-box");
    expect(screen.queryByTestId("code-cli-updated-banner")).toBeNull();

    // Open CliUpdatesModal -> fingerprintChanged auto-refreshes sessions list -> idle SessionPane immediately shows banner!
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(await screen.findByTestId("code-cli-updates"));
    await screen.findByTestId("cli-updates-list");
    fireEvent.click(screen.getByTestId("cli-updates-close"));

    const banner = await screen.findByTestId("code-cli-updated-banner");
    expect(banner.textContent).toContain("Claude Code updated on disk (previous version → updated version).");

    // Restart clears cliUpdatedTo from BOTH SessionPane and sessions list (no stale banner resurrection)
    fireEvent.click(screen.getByTestId("code-cli-restart"));
    await waitFor(() => expect(screen.queryByTestId("code-cli-updated-banner")).toBeNull());
    expect(screen.getByTestId("code-info").textContent).toContain("Claude Code restarted on updated version.");
  });

  it("re-checks cli-status and surfaces banner on an open idle session when returning from Update in terminal", async () => {
    let upgradedOnDisk = false;
    const currentSess = () =>
      sess(
        "live2",
        upgradedOnDisk ? { cli_updated_from: "2.1.311", cli_updated_to: "2.1.320" } : {},
      );
    H.gets["/build/app/harnesses"] = { harnesses: [CLAUDE] };
    H.gets["/build/app/sessions"] = () => ({
      sessions: [currentSess()],
      work_root: "C:\\Users\\me\\Documents\\Iron Jarvis",
    });
    H.gets["/build/app/sessions/live2"] = () => ({
      session: currentSess(),
      events: [],
      running: false,
      pending: [],
    });
    H.gets["/build/app/cli-status?check_latest=0"] = () => ({
      tools: SIX_CLI_TOOLS.map((t) => ({ ...t, fingerprintChanged: false })),
    });
    H.postReply["/build/app/cli-status/claude-code/update"] = {
      ok: true,
      terminal_id: "term-upd-2",
      command: "npm install -g @anthropic-ai/claude-code@latest",
    };

    const onOpenedTerminal = vi.fn();
    const view = render(<BuildCodeView active initialSession="live2" onOpenedTerminal={onOpenedTerminal} />);
    await screen.findByTestId("code-box");
    expect(screen.queryByTestId("code-cli-updated-banner")).toBeNull();

    // Launch "Update in terminal" -> Build parks Code view (`active={false}`)
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(await screen.findByTestId("code-cli-updates"));
    fireEvent.click(await screen.findByTestId("cli-tool-update-claude-code"));
    await waitFor(() => expect(onOpenedTerminal).toHaveBeenCalledWith("term-upd-2"));

    view.rerender(<BuildCodeView active={false} initialSession="live2" onOpenedTerminal={onOpenedTerminal} />);
    upgradedOnDisk = true;
    // User finishes update in Terminal and returns to Code (`active={true}`)
    view.rerender(<BuildCodeView active initialSession="live2" onOpenedTerminal={onOpenedTerminal} />);

    const banner = await screen.findByTestId("code-cli-updated-banner");
    expect(banner.textContent).toContain("Claude Code updated on disk (v2.1.311 → v2.1.320).");
  });

  it("shows error alert and preserves restart banner when restart-cli fails", async () => {
    seed([sess("u2")]);
    H.gets["/build/app/sessions/u2"] = {
      session: sess("u2", { cli_updated_from: "2.1.311", cli_updated_to: "2.1.320" }),
      events: [],
      running: false,
      pending: [],
    };
    H.postReply["/build/app/sessions/u2/restart-cli"] = new H.FakeApiError("Session busy", 409);

    render(<BuildCodeView initialSession="u2" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-cli-updated-banner");
    fireEvent.click(screen.getByTestId("code-cli-restart"));
    expect((await screen.findByTestId("code-note")).textContent).toContain("Session busy");
    expect(screen.getByTestId("code-cli-updated-banner")).toBeInTheDocument();
  });
});
