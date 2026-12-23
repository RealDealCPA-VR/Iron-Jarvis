/**
 * Phase 3 (v1.791.0) comprehensive frontend regression suite —
 * Native Harness FORM & Frontier Desktop Craft (Tracks 1–7).
 */

import React, { useState } from "react";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const H = vi.hoisted(() => ({
  gets: {} as Record<string, unknown>,
  getCalls: [] as string[],
  posts: [] as { path: string; body: unknown }[],
  patches: [] as { path: string; body: unknown }[],
  copied: [] as string[],
}));

vi.mock("@/lib/api", () => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError: FakeApiError,
    API_BASE: "http://127.0.0.1:8787",
    ijToken: () => "",
    flattenDetail: (d: unknown) => String(d ?? ""),
    get: (path: string) => {
      H.getCalls.push(path);
      const hit = H.gets[path];
      if (hit === undefined) return Promise.reject(new FakeApiError(`unmocked GET ${path}`, 404));
      const val = typeof hit === "function" ? (hit as (p: string) => unknown)(path) : hit;
      if (val instanceof Error) return Promise.reject(val);
      return Promise.resolve(val);
    },
    post: (path: string, body?: unknown) => {
      H.posts.push({ path, body });
      return Promise.resolve({ sha: "abc1234", subject: "Commit from test", note: "", files: 1, ok: true, undone: true, action_id: "act_1" });
    },
    put: () => Promise.resolve({}),
    patch: (path: string, body?: unknown) => {
      H.patches.push({ path, body });
      return Promise.resolve({});
    },
    del: () => Promise.resolve({}),
  };
});

const MOCK_DAEMON = {
  online: true,
  checking: false,
  health: { default_provider: "mock", default_model: "mock-1", providers: [] as string[] },
  refresh: () => {},
};
const MOCK_MODELS_LIST = [
  { provider: "ollama", model: "qwen3:32b", name: "Qwen 3 32B", kind: "local", available: true, loaded: true, context_window: 32768, size_b: 32 },
];
const MOCK_MODELS = { models: MOCK_MODELS_LIST, usable: MOCK_MODELS_LIST, loading: false };
const MOCK_EVENTS = { events: [] as unknown[], connected: false };
const MOCK_RUN_STREAM = { text: "", tools: [] as unknown[], phase: null, active: false, start: () => {}, stop: () => {} };
const MOCK_DICTATION = {
  supported: false,
  reason: null,
  engine: null,
  listening: false,
  processing: false,
  transcript: "",
  interim: "",
  error: null,
  start: () => {},
  stop: () => {},
  reset: () => {},
};
const MOCK_TTS = {
  supported: false,
  enabled: false,
  speaking: false,
  enable: () => {},
  disable: () => {},
  speak: () => {},
  stop: () => {},
  readAloud: () => {},
  cancel: () => {},
  readingKey: null,
};

vi.mock("@/lib/daemon", () => ({ useDaemon: () => MOCK_DAEMON }));
vi.mock("@/lib/useModels", () => ({ useModels: () => MOCK_MODELS }));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => MOCK_EVENTS }));
vi.mock("@/lib/useRunStream", () => ({ useRunStream: () => MOCK_RUN_STREAM }));
vi.mock("@/lib/useDictation", () => ({ useDictation: () => MOCK_DICTATION }));
vi.mock("@/lib/useTTS", () => ({ useTTS: () => MOCK_TTS }));
vi.mock("@/components/harness/CodeView", () => ({
  CodeView: () => <div data-testid="mock-code-view" />,
}));

vi.mock("@/components/settings/MaintenanceTools", () => ({
  copyPlain: async (text: string) => {
    H.copied.push(text);
    return "copied" as const;
  },
}));

import { EXTRA_PHASE_LABEL, PHASE_LABEL, phaseLabel } from "@/lib/stepWords";
import { turnUsageFrom } from "@/lib/types";
import { ThinkingDisclosure } from "@/components/chat/ThinkingDisclosure";
import { harnessKeyAction, harnessKeysHint } from "@/lib/harnessKeys";
import { workingPlaceholder } from "@/lib/buildAppHistory";
import { STEER_PLACEHOLDER_WIDE } from "@/lib/composerFold";
import { ModelRowChips } from "@/components/ModelRowBits";
import { ModelMenu, modelTriggerOf } from "@/components/chat/ModelMenu";
import { ContextMeter } from "@/components/harness/ContextMeter";
import { DiffBody, DiffView, diffLangForPath, intraLineDiff } from "@/components/chat/DiffView";
import { ChangesReview } from "@/components/harness/ChangesReview";
import { FilesPanel } from "@/components/terminal/FilesPanel";
import { ReplyCopy } from "@/components/chat/ReplyCopy";
import { CHAT_CODE_REPLY_GIT, ReplyGit } from "@/components/buildCode/ReplyGit";
import { PANE_COMPOSER_CARD } from "@/components/terminal/paneChatLook";
import { PaneTabBar } from "@/components/harness/PaneTabBar";
import { HarnessStartFolder } from "@/components/harness/HarnessStartFolder";
import { FILES_DEPTH, FILES_LIMIT, projectFilesPath } from "@/lib/atMenuFiles";
import { atMenuRows, expandAtPick } from "@/lib/buildComposer";
import { AtMenu } from "@/components/harness/HarnessComposerMenus";
import { CODE_PANE_TABS, CodePanes } from "@/components/buildCode/CodePanes";
import { decodeCodeSession, decodeCodingTools } from "@/lib/buildApp";
import { SessionEditorProvider } from "@/components/harness/OpenInEditor";
import { StepDiffProvider, StepRun } from "@/components/chat/WorkLine";
import { HarnessSession } from "@/components/harness/HarnessSession";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import ChatPage from "@/app/chat/page";
import { FileDiff, SquareTerminal } from "lucide-react";

const DASH = join(__dirname, "..");
const readDash = (...parts: string[]) => readFileSync(join(DASH, ...parts), "utf-8").replace(/\r\n/g, "\n");

beforeEach(() => {
  H.gets = {};
  H.getCalls = [];
  H.posts = [];
  H.patches = [];
  H.copied = [];
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/* =========================================================================
 * Track 1 — Live Activity, Local-Model Phases, Ollama Telemetry & Thinking
 * ========================================================================= */
describe("Track 1 — live activity, local-model phases, telemetry & ThinkingDisclosure", () => {
  it("PHASE_LABEL keeps the 4 agent-run phases while phaseLabel covers every PrepStep and local-model phase cleanly", () => {
    expect(Object.keys(PHASE_LABEL).sort()).toEqual(["assembling", "planning", "running", "verifying"]);
    for (const key of [
      "recalling",
      "reading_files",
      "summarizing",
      "choosing_tools",
      "loading_model",
      "reading_conversation",
      "thinking",
      "writing",
      "checking",
    ]) {
      expect(EXTRA_PHASE_LABEL[key]).toBeTruthy();
      expect(phaseLabel(key)).toBe(EXTRA_PHASE_LABEL[key]);
    }
    expect(phaseLabel("loading_model")).toBe("Loading model…");
    expect(phaseLabel("reading_conversation")).toBe("Reading conversation…");
    expect(phaseLabel("writing")).toBe("Writing…");
    expect(phaseLabel("checking")).toBe("Checking…");
  });

  it("turnUsageFrom whitelists prefill_tok_s & decode_tok_s without touching plain turns", () => {
    const withRates = turnUsageFrom({
      input_tokens: 400,
      output_tokens: 100,
      prefill_tok_s: 198.4,
      decode_tok_s: 42.1,
    });
    expect(withRates?.prefill_tok_s).toBe(198.4);
    expect(withRates?.decode_tok_s).toBe(42.1);

    const plain = turnUsageFrom({ input_tokens: 100, output_tokens: 20 });
    expect(plain?.prefill_tok_s).toBeUndefined();
    expect(plain?.decode_tok_s).toBeUndefined();
  });

  it("ThinkingDisclosure shows live elapsed timer & 1-line rolling preview while collapsed, keeping summary exact", () => {
    const started = Date.now() - 5_000;
    render(
      <ThinkingDisclosure
        text={"First line of reasoning\nChecking edge cases in parser.ts\n   "}
        live
        startedAt={started}
      />,
    );
    expect(screen.getByTestId("thinking-summary").textContent).toBe("Thinking…");
    expect(screen.getByTestId("thinking-elapsed").textContent).toMatch(/\d+ s/);
    expect(screen.getByTestId("thinking-preview").textContent).toBe("Checking edge cases in parser.ts");
    // Expanding hides the 1-line preview so the full body reads cleanly.
    fireEvent.click(within(screen.getByTestId("thinking-disclosure")).getByRole("button"));
    expect(screen.queryByTestId("thinking-preview")).toBeNull();
  });
});

/* =========================================================================
 * Track 2 — Unified Composer Keybindings (App-Wide)
 * ========================================================================= */
describe("Track 2 — unified composer keybindings", () => {
  it("Ctrl+Shift+M opens model picker; Ctrl+K is NEVER swallowed by harness keys", () => {
    const ctx = { inside: true, busy: false, asking: false, popupOpen: false, inOtherField: false };
    expect(harnessKeyAction({ key: "M", ctrlKey: true, shiftKey: true, altKey: false, metaKey: false }, ctx)).toBe("model");
    expect(harnessKeyAction({ key: "k", ctrlKey: true, shiftKey: false, altKey: false, metaKey: false }, ctx)).toBeNull();
    expect(harnessKeyAction({ key: "k", ctrlKey: false, shiftKey: false, altKey: false, metaKey: true }, ctx)).toBeNull();
    expect(harnessKeysHint(false)).toContain("Ctrl+Shift+M model");
    expect(harnessKeysHint(false)).not.toContain("Ctrl+K");
    expect(harnessKeysHint(true)).toContain("Ctrl+N new session");
  });

  it("busy placeholders consistently teach Enter queues and Ctrl+Enter steers", () => {
    expect(workingPlaceholder("Claude Code")).toContain("Ctrl+Enter");
    expect(STEER_PLACEHOLDER_WIDE).toContain("Enter");
    expect(STEER_PLACEHOLDER_WIDE).toContain("Ctrl+Enter");
  });
});

/* =========================================================================
 * Track 3 — Model Picker & Local Capability Visibility
 * ========================================================================= */
describe("Track 3 — ModelRowChips local badges & ModelMenu keyboard navigation", () => {
  it("renders Loaded dot, no tools badge, <1M room, and size_b only when not already in model name", () => {
    const { rerender } = render(
      <ModelRowChips
        m={{
          model: "my-local-coder",
          kind: "local",
          loaded: true,
          tool_use: false,
          context_window: 32_768,
          size_b: 32,
        }}
      />,
    );
    expect(screen.getByTestId("model-loaded")).toHaveAttribute("title", "Loaded in memory");
    expect(screen.getByTestId("model-no-tools").textContent).toBe("no tools");
    expect(screen.getByTestId("model-context-room").textContent).toBe("32k");
    expect(screen.getByTestId("model-size-b").textContent).toBe("32B");

    // Local model whose name already carries its size suppresses redundant size_b chip.
    rerender(<ModelRowChips m={{ model: "qwen3:8b", kind: "local", size_b: 8 }} />);
    expect(screen.queryByTestId("model-size-b")).toBeNull();

    // Non-local <1M model stays quiet (preserving chat-words-v13560 contract).
    rerender(<ModelRowChips m={{ model: "haiku", context_window: 200_000 }} />);
    expect(screen.queryByTestId("model-context-room")).toBeNull();
    expect(screen.queryByTestId("model-loaded")).toBeNull();
  });

  it("supports ArrowDown / ArrowUp + Enter selection in ModelMenu search filter", () => {
    const picked: string[] = [];
    const models = [
      { provider: "ollama", model: "qwen3:8b", label: "Qwen 3 8B", kind: "local" as const, available: true },
      { provider: "ollama", model: "qwen3:32b", label: "Qwen 3 32B", kind: "local" as const, available: true },
    ];
    function Host() {
      const [open, setOpen] = useState(true);
      return (
        <ModelMenu
          open={open}
          onOpenChange={setOpen}
          choice=""
          models={models}
          trigger={modelTriggerOf("", models, "", "")}
          onPick={(v) => picked.push(v)}
        />
      );
    }
    render(<Host />);
    const filter = screen.getByTestId("model-filter");
    fireEvent.change(filter, { target: { value: "qwen" } });
    fireEvent.keyDown(filter, { key: "ArrowDown" });
    fireEvent.keyDown(filter, { key: "Enter" });
    expect(picked).toEqual(["ollama::qwen3:32b"]);
  });
});

/* =========================================================================
 * Track 4 — Clickable ContextMeter with Pre-Turn Room
 * ========================================================================= */
describe("Track 4 — clickable ContextMeter with pre-turn room", () => {
  it("returns null when both reading and configuredWindow are absent", () => {
    const { container } = render(
      <ContextMeter reading={null} offer={false} summarized={false} busy={false} onCompact={() => {}} onViewSummary={() => {}} />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders clickable pre-turn room pill when configuredWindow is known and opens popover with Escape close", () => {
    render(
      <ContextMeter
        reading={null}
        offer={false}
        summarized={false}
        busy={false}
        configuredWindow={32_000}
        cachedPct={65}
        onCompact={() => {}}
        onViewSummary={() => {}}
      />,
    );
    const btn = screen.getByTestId("harness-context-meter");
    expect(btn.tagName).toBe("BUTTON");
    expect(btn.getAttribute("data-state")).toBe("ready");
    expect(screen.getByTestId("harness-context-room").textContent).toBe("~32k room");

    fireEvent.click(btn);
    const pop = screen.getByTestId("harness-context-popover");
    expect(pop.getAttribute("role")).toBe("dialog");
    expect(screen.getByTestId("harness-context-remaining").textContent).toContain("32k");
    expect(screen.getByTestId("harness-context-cached").textContent).toContain("65%");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByTestId("harness-context-popover")).toBeNull();
  });
});

/* =========================================================================
 * Track 5 — Diffs, FilesPanel, ReplyCopy & Inline ReplyGit
 * ========================================================================= */
describe("Track 5 — DiffView, ChangesReview, FilesPanel, ReplyCopy & ReplyGit", () => {
  it("intraLineDiff highlights only changed words and diffLangForPath resolves common code extensions", () => {
    const diff = intraLineDiff("const total = a + b;", "const total = a * b;");
    expect(diff.left.some((s) => s.changed && s.text.includes("+"))).toBe(true);
    expect(diff.right.some((s) => s.changed && s.text.includes("*"))).toBe(true);
    expect(diff.left.some((s) => !s.changed && s.text.includes("const total"))).toBe(true);
    expect(diffLangForPath("src/app.tsx")).toBe("tsx");
    expect(diffLangForPath("tools/calc.py")).toBe("python");
  });

  it("DiffView defaults to horizontal scroll (no wrap) and supports Wrap & Unified/Split toggles", () => {
    const change = {
      path: "/work/app.ts",
      rel: "app.ts",
      name: "app.ts",
      status: "modified" as const,
      added: 1,
      removed: 1,
      diff: "@@ -1,2 +1,2 @@\n const a = 1;\n-const b = oldName;\n+const b = newName;\n",
      binary: false,
      truncated: false,
    };
    render(<DiffView change={change} onClose={() => {}} />);
    expect(screen.getByTestId("diff-unified").getAttribute("data-wrap")).toBe("false");
    expect(document.querySelector('[data-word-diff="removed"]')?.textContent).toBe("oldName");
    expect(document.querySelector('[data-word-diff="added"]')?.textContent).toBe("newName");

    fireEvent.click(screen.getByTestId("diff-wrap-toggle"));
    expect(screen.getByTestId("diff-unified").getAttribute("data-wrap")).toBe("true");

    fireEvent.click(screen.getByTestId("diff-mode-toggle"));
    expect(screen.queryByTestId("diff-split")).toBeNull();
    expect(screen.getByTestId("diff-unified")).toBeTruthy();
  });

  it("ChangesReview supports j/k hunk nav (guarded outside inputs) and renders per-hunk Undo ONLY when onUndoHunk is provided", async () => {
    const changes = [
      {
        path: "/work/a.py",
        rel: "a.py",
        name: "a.py",
        status: "modified" as const,
        added: 1,
        removed: 1,
        diff: "@@ -1,2 +1,2 @@\n x = 1\n-y = 2\n+y = 3\n@@ -10,2 +10,2 @@\n z = 1\n-w = 2\n+w = 4\n",
        binary: false,
        truncated: false,
      },
    ];
    // Without onUndoHunk (Build › Code): ZERO hunk undo buttons.
    const { rerender } = render(<ChangesReview changes={changes} sessionId="s_no_undo" />);
    expect(screen.queryByTestId("review-hunk-undo-0")).toBeNull();

    // With onUndoHunk (Chat › Code): per-hunk Undo fires payload cleanly.
    const undoHunk = vi.fn();
    rerender(
      <div>
        <input data-testid="outside-input" />
        <ChangesReview changes={changes} sessionId="s_with_undo" onUndoHunk={undoHunk} />
      </div>,
    );
    const hunkBtns = screen.getAllByTestId("review-hunk-undo-0");
    expect(hunkBtns).toHaveLength(2);
    fireEvent.click(hunkBtns[0]);
    expect(undoHunk).toHaveBeenCalledWith({
      path: "a.py",
      old_start: 1,
      new_start: 1,
      old_lines: ["x = 1", "y = 2"],
      new_lines: ["x = 1", "y = 3"],
    });

    // j/k hunk navigation works on window, ignored when focused inside <input>.
    const input = screen.getByTestId("outside-input");
    fireEvent.keyDown(input, { key: "j" });
    expect(document.querySelector('[data-active-hunk="true"]')).toBeNull();
    fireEvent.keyDown(window, { key: "j" });
    expect(document.querySelectorAll('[data-active-hunk="true"]')).toHaveLength(1);
  });

  it("FilesPanel switches Recent ⇄ Tree (/fs/list), filters rows, supports @ Mention, and previews code with CodeBlock", async () => {
    const folder = "/work/proj";
    H.gets[projectFilesPath(folder)] = {
      root: folder,
      count: 2,
      truncated: false,
      files: [
        { name: "main.py", path: `${folder}/main.py`, rel: "main.py", size: 120, mtime: Date.now() / 1000 },
        { name: "readme.md", path: `${folder}/readme.md`, rel: "readme.md", size: 80, mtime: Date.now() / 1000 - 100 },
      ],
    };
    H.gets[`/fs/list?path=${encodeURIComponent(folder)}`] = {
      path: folder,
      parent: "/work",
      entries: [
        { name: "src", path: `${folder}/src`, is_dir: true, size: null },
        { name: "main.py", path: `${folder}/main.py`, is_dir: false, size: 120 },
      ],
    };
    H.gets[`/documents/read?path=${encodeURIComponent(`${folder}/main.py`)}`] = {
      path: `${folder}/main.py`,
      text: "print('hello')\n",
    };
    const mentioned: string[] = [];
    render(<FilesPanel variant="calm" folder={folder} onMention={(f) => mentioned.push(f.rel)} />);
    await screen.findByText("main.py");

    // Filter narrows list.
    fireEvent.change(screen.getByTestId("files-filter"), { target: { value: "main" } });
    expect(screen.queryByText("readme.md")).toBeNull();
    expect(screen.getByText("main.py")).toBeTruthy();

    // Mention button fires callback.
    fireEvent.click(screen.getByTestId("files-mention-btn"));
    expect(mentioned).toEqual(["main.py"]);

    // Clicking file opens preview backed by lazy Shiki CodeBlock.
    fireEvent.click(screen.getByText("main.py"));
    await screen.findByTestId("file-preview-code");
    expect(screen.getByTestId("code-block")).toHaveAttribute("data-lang", "python");

    // Tree toggle lists folders + files via /fs/list.
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.change(screen.getByTestId("files-filter"), { target: { value: "" } });
    fireEvent.click(screen.getByTestId("files-view-tree"));
    await screen.findByTestId("files-tree-list");
    expect(screen.getByTestId("files-tree-dir")).toHaveTextContent("src");
  });

  it("ReplyCopy copies text and ReplyGit works with the Chat › Code adapter", async () => {
    render(<ReplyCopy testIdPrefix="harness-reply" inline getText={() => "Fixed the bug."} />);
    fireEvent.click(screen.getByTestId("harness-reply-copy"));
    await waitFor(() => expect(H.copied).toEqual(["Fixed the bug."]));
    expect(screen.getByTestId("harness-reply-copied").textContent).toBe("Copied");

    vi.useFakeTimers();
    H.gets["/build/sessions/s1/git/reply"] = {
      kind: "folder",
      branch: "main",
      main: "main",
      on_main: true,
      files: [{ rel: "app.py", status: "modified", ticked: true }],
      uncommitted: 1,
      draft: "Update app.py",
      ahead: 0,
      pushed: false,
      unpushed: 0,
      remote: "",
      can_pr: false,
      pr_note: "Start the next session on its own branch to open a pull request.",
      pr_url: "",
      pr_draft: { title: "", body: "" },
      compare_url: "",
      gh: null,
    };
    render(<ReplyGit sessionId="s1" readKey="t1" api={CHAT_CODE_REPLY_GIT} />);
    await act(async () => {
      vi.advanceTimersByTime(500);
    });
    expect(screen.getByTestId("code-git")).toHaveAttribute("data-kind", "folder");
    fireEvent.click(screen.getByTestId("code-git-commit"));
    await act(async () => {
      await Promise.resolve();
    });
    expect(H.posts.some((p) => p.path === "/build/sessions/s1/git/reply-commit")).toBe(true);
  });
});

/* =========================================================================
 * Track 6 — Visual Craft, Light-Theme Parity, Shared PaneTabBar & TerminalPane
 * ========================================================================= */
describe("Track 6 — light-theme parity, composer card, branch pill, PaneTabBar & TerminalPane", () => {
  it("eliminates hardcoded bg-zinc-900 across dashboard/components/harness/*.tsx", () => {
    const dir = join(DASH, "components", "harness");
    for (const file of readdirSync(dir)) {
      if (!file.endsWith(".tsx")) continue;
      const src = readDash("components", "harness", file);
      expect(src, `${file} still contains hardcoded bg-zinc-900`).not.toContain("bg-zinc-900");
    }
    expect(PANE_COMPOSER_CARD).toContain("rounded-[20px]");
    expect(PANE_COMPOSER_CARD).toContain("bg-ink-800");
    expect(PANE_COMPOSER_CARD).toContain("shadow-card");
  });

  it("PaneTabBar renders Changes badge ONLY when count > 0 and aria-hidden Terminal dot", () => {
    const tabsEmpty = [
      { value: "changes" as const, label: "Changes", icon: FileDiff, badge: 0 },
      { value: "terminal" as const, label: "Terminal", icon: SquareTerminal, liveDot: true },
    ];
    const { rerender } = render(
      <PaneTabBar tabs={tabsEmpty} active="changes" baseId="b1" prefix="test-pane" onSelect={() => {}} />,
    );
    expect(screen.queryByTestId("test-pane-badge-changes")).toBeNull();
    expect(screen.getByTestId("test-pane-tab-changes").textContent).toBe("Changes");
    expect(screen.getByTestId("test-pane-dot-terminal").getAttribute("aria-hidden")).toBe("true");
    expect(screen.getByTestId("test-pane-tab-terminal").textContent).toBe("Terminal");

    rerender(
      <PaneTabBar
        tabs={[{ ...tabsEmpty[0], badge: 3 }, tabsEmpty[1]]}
        active="changes"
        baseId="b1"
        prefix="test-pane"
        onSelect={() => {}}
      />,
    );
    expect(screen.getByTestId("test-pane-badge-changes").textContent).toBe("3");
  });

  it("HarnessStartFolder renders Own-branch pill chip with sr-only checkbox preserving .checked", async () => {
    H.gets[`/build/git/folder?path=${encodeURIComponent("/work/repo")}`] = {
      git: true,
      repo: true,
      branch: "main",
      can_branch: true,
      note: "",
      worktrees_dir: "/work/repo.wt",
    };
    const src = readDash("components", "harness", "HarnessStartFolder.tsx");
    expect(src).toContain('className="sr-only"');
    expect(src).toContain("GitBranch");
    const termSrc = readDash("components", "terminal", "TerminalPane.tsx");
    expect(termSrc).not.toMatch(/<select[^>]*aria-label="AI model for this terminal"/);
    expect(termSrc).toContain('data-testid="terminal-model-trigger"');
    expect(termSrc).toContain('data-testid="terminal-model-menu"');
    expect(termSrc).toContain("grid h-7 w-7");
  });
});

/* =========================================================================
 * Track 7 — @folder/@changes, Start-Screen @, Handoffs, Embedded Terminal & View Diff
 * ========================================================================= */
describe("Track 7 — @folder/@changes, start-screen @, handoffs, embedded Terminal & StepDiff jump", () => {
  it("raises @ files crawl defaults to depth=6 & limit=1200 and supports @folder + @changes rows", () => {
    expect(FILES_DEPTH).toBe(6);
    expect(FILES_LIMIT).toBe(1200);
    expect(projectFilesPath("/work/app")).toContain("depth=6&limit=1200");

    const listing = {
      root: "/work/app",
      files: [
        { name: "cart.ts", path: "/work/app/src/cart.ts", rel: "src/cart.ts", size: 40 },
        { name: "tax.ts", path: "/work/app/src/tax.ts", rel: "src/tax.ts", size: 50 },
      ],
    };
    const changed = [{ path: "/work/app/src/cart.ts", rel: "src/cart.ts", name: "cart.ts" }];
    const res = atMenuRows(listing, "", [], undefined, { includeFolders: true, changedFiles: changed });
    expect(res.rows.some((r) => r.kind === "folder" && r.name === "src")).toBe(true);
    expect(res.rows.some((r) => r.kind === "changes" && r.name === "changes")).toBe(true);

    render(
      <AtMenu
        listId="at-test"
        rows={res.rows}
        more={0}
        active={0}
        loading={false}
        failed={false}
        onPick={() => {}}
        onHover={() => {}}
      />,
    );
    expect(screen.getByTestId("harness-at-folder")).toHaveTextContent("src/");
    expect(screen.getByTestId("harness-at-changes")).toHaveTextContent("@changes");

    // Expanding @folder and @changes returns concrete files.
    const folderPick = res.rows.find((r) => r.kind === "folder")!;
    const changesPick = res.rows.find((r) => r.kind === "changes")!;
    expect(expandAtPick(folderPick, listing, changed).map((f) => f.name)).toEqual(["cart.ts", "tax.ts"]);
    expect(expandAtPick(changesPick, listing, changed).map((f) => f.name)).toEqual(["cart.ts"]);
  });

  it("includes all three workspace handoffs in Chat, Chat › Code, and Build › Code", () => {
    expect(readDash("app", "chat", "page.tsx")).toContain('data-testid="chat-more-continue-code"');
    expect(readDash("components", "harness", "HarnessSession.tsx")).toContain('data-testid="harness-continue-build-code"');
    expect(readDash("components", "buildCode", "BuildCodeView.tsx")).toContain('data-testid="code-continue-jarvis"');
  });

  it("Build › Code CodePanes includes embedded Terminal tab that mounts and parks via visibility: hidden", () => {
    expect(CODE_PANE_TABS.some((t) => t.value === "terminal")).toBe(true);
    const session = decodeCodeSession({
      id: "app_t1",
      harness: "claude-code",
      folder: "/work/shop",
      title: "Fix cart",
      account: "",
      model: "",
      effort: "",
      mode: "ask",
      harness_session_id: "",
      created_at: "2026-10-30T09:00:00Z",
      updated_at: "2026-10-30T09:00:00Z",
      archived_at: null,
      last_error: "",
      capabilities: { files: false, shell: false, browser: false, extensions: false, memory: false },
    })!;
    const tools = decodeCodingTools({ harnesses: [] });
    const termApi = {
      find: () => null,
      open: vi.fn(async () => null),
      render: () => <div data-testid="mock-embedded-term" />,
      close: () => {},
    };
    render(<CodePanes session={session} tools={tools} events={[]} running={false} terminal={termApi} />);
    fireEvent.click(screen.getByTestId("code-pane-tab-terminal"));
    const layer = screen.getByTestId("code-pane-terminal-layer");
    expect(layer.style.visibility).toBe("visible");
    // Switching away keeps it mounted and parks it via visibility: hidden.
    fireEvent.click(screen.getByTestId("code-pane-tab-files"));
    expect(screen.getByTestId("code-pane-terminal-layer").style.visibility).toBe("hidden");
  });

  it("StepDiffProvider renders quiet View diff jump on edit/create steps and invokes onViewDiff(path)", async () => {
    H.gets["/editor/options"] = { editors: [{ id: "vscode", label: "VS Code" }], preferred: "vscode" };
    const jumped: string[] = [];
    render(
      <SessionEditorProvider folder="/work/shop">
        <StepDiffProvider onViewDiff={(p) => jumped.push(p)}>
          <StepRun
            open
            steps={[
              { name: "read_file", ok: true, target: "src/read.ts" },
              { name: "edit_file", ok: true, target: "src/cart.ts" },
            ]}
          />
        </StepDiffProvider>
      </SessionEditorProvider>,
    );
    const btns = await screen.findAllByTestId("step-view-diff");
    // Only on change/make steps, never on read_file.
    expect(btns).toHaveLength(1);
    fireEvent.click(btns[0]);
    expect(jumped).toHaveLength(1);
    expect(jumped[0].replace(/\\/g, "/")).toContain("src/cart.ts");
  });
});

/* =========================================================================
 * Review Follow-up Behavioral Regressions (MUST-FIX #1–#12)
 * ========================================================================= */
describe("Review follow-up — behavioral regressions across security, privacy, handoffs, keys, diffs & tree", () => {
  const dummyTerm = {
    find: () => null,
    open: async () => null,
    render: () => <div data-testid="term-body" />,
    close: () => {},
  };

  function seedSession(over: Record<string, unknown> = {}) {
    return {
      id: "s1",
      title: "Fix cart",
      updated_at: "2026-10-30T10:00:00",
      running: false,
      waiting: false,
      archived: false,
      folder: "/work/shop",
      folder_name: "shop",
      is_project: false,
      project_id: null,
      mode: "act",
      plan: null,
      setup: { approval_mode: "approve_for_me" },
      messages: [],
      session_id: "build:s1",
      queued: [],
      turn_id: "",
      ...over,
    };
  }

  it("intraLineDiff caps >2000-char lines (50KB) without scanning and returns full-line changed spans", () => {
    const hugeA = "x".repeat(50_000) + "a";
    const hugeB = "x".repeat(50_000) + "b";
    const res = intraLineDiff(hugeA, hugeB);
    expect(res.left).toEqual([{ text: hugeA, changed: true }]);
    expect(res.right).toEqual([{ text: hugeB, changed: true }]);
  });

  it("ChangesReview hides per-hunk Undo on created & truncated files, starts Wide toggle at Unified (1-click), and j/k visits each hunk once in Wide view", () => {
    const twoHunkDiff = [
      "@@ -1,2 +1,2 @@",
      "-a = 1",
      "+a = 2",
      " keep",
      "@@ -10,2 +10,2 @@",
      "-b = 1",
      "+b = 2",
      " keep2",
    ].join("\n");
    const created = {
      path: "/work/new.ts",
      rel: "new.ts",
      name: "new.ts",
      status: "created" as const,
      diff: "@@ -0,0 +1,1 @@\n+export const x = 1;",
      added: 1,
      removed: 0,
      binary: false,
      truncated: false,
    };
    const truncated = {
      path: "/work/big.ts",
      rel: "big.ts",
      name: "big.ts",
      status: "modified" as const,
      diff: "@@ -1,1 +1,1 @@\n-old\n+new",
      added: 1,
      removed: 1,
      binary: false,
      truncated: true,
    };
    const ordinary = {
      path: "/work/app.ts",
      rel: "app.ts",
      name: "app.ts",
      status: "modified" as const,
      diff: twoHunkDiff,
      added: 2,
      removed: 2,
      binary: false,
      truncated: false,
    };
    render(
      <ChangesReview
        changes={[created, truncated, ordinary]}
        sessionId="s1"
        onUndoHunk={async () => {}}
      />,
    );
    // Created & truncated files MUST NOT offer per-hunk Undo; ordinary modified file DOES.
    expect(screen.queryByTestId("review-hunk-undo-0")).toBeNull();
    expect(screen.queryByTestId("review-hunk-undo-1")).toBeNull();
    expect(screen.getAllByTestId("review-hunk-undo-2")).toHaveLength(2);

    // Open Wide view: toggle starts at "Unified" (1 click switches to unified immediately).
    fireEvent.click(screen.getByTestId("review-wide-open"));
    const wideToggle = screen.getByTestId("review-wide-mode-toggle");
    expect(wideToggle.textContent).toContain("Unified");
    expect(wideToggle).toHaveAttribute("aria-pressed", "true");

    // In Wide split view, j/k visits ONLY the active split layout's hunks (never duplicates).
    const splitHunks = Array.from(
      screen.getByTestId("review-wide-files").querySelectorAll('[data-testid="diff-split"] [data-kind="hunk"]'),
    );
    expect(splitHunks).toHaveLength(4); // 1 + 1 + 2 hunks across the 3 files (NOT 8!)
    fireEvent.keyDown(window, { key: "j" });
    expect(splitHunks.filter((el) => el.getAttribute("data-active-hunk") === "true")).toHaveLength(1);

    // One click switches Wide view to Unified immediately.
    fireEvent.click(wideToggle);
    expect(wideToggle.textContent).toContain("Split");
    expect(wideToggle).toHaveAttribute("aria-pressed", "false");
  });

  it("FilesPanel FolderTreeView isolates subdir errors, offers root Retry, and re-fetches on Refresh in Tree mode", async () => {
    let rootReads = 0;
    H.gets[projectFilesPath("/work/app")] = { root: "/work/app", files: [] };
    H.gets[`/fs/list?path=${encodeURIComponent("/work/app")}`] = () => {
      rootReads += 1;
      return {
        path: "/work/app",
        entries: [
          { name: "locked", path: "/work/app/locked", is_dir: true },
          { name: "readme.md", path: "/work/app/readme.md", is_dir: false, size: 10 },
        ],
      };
    };
    H.gets[`/fs/list?path=${encodeURIComponent("/work/app/locked")}`] = new Error("Permission denied");

    render(<FilesPanel folder="/work/app" variant="calm" />);
    fireEvent.click(screen.getByTestId("files-view-tree"));
    await screen.findByText("readme.md");
    expect(rootReads).toBe(1);

    // Expanding an unreadable subdir shows an inline error under THAT subdir while keeping root intact.
    fireEvent.click(screen.getByText("locked"));
    expect(await screen.findByTestId("files-tree-dir-error")).toBeInTheDocument();
    expect(screen.getByText("readme.md")).toBeInTheDocument();
    expect(screen.queryByTestId("files-panel-error")).toBeNull();

    // Clicking Refresh in Tree mode re-fetches /fs/list for the root!
    fireEvent.click(screen.getByLabelText("Refresh files"));
    await waitFor(() => expect(rootReads).toBe(2));

    // Root failure renders root-level error + Retry button.
    cleanup();
    H.gets[`/fs/list?path=${encodeURIComponent("/work/bad")}`] = new Error("Folder missing");
    H.gets[projectFilesPath("/work/bad")] = { root: "/work/bad", files: [] };
    render(<FilesPanel folder="/work/bad" variant="calm" />);
    fireEvent.click(screen.getByTestId("files-view-tree"));
    expect(await screen.findByTestId("files-panel-error")).toBeInTheDocument();
    expect(screen.getByTestId("files-tree-retry")).toBeInTheDocument();
  });

  it("HarnessSession disables cloud CLI handoff under Local only and uses checkout path on removed branch", async () => {
    H.gets["/build/sessions/s1"] = seedSession({ setup: { local_only: true } });
    H.gets["/build/accounts"] = { accounts: [] };
    const first = render(
      <HarnessSession threadId="s1" listRunning={false} terminal={dummyTerm} onChanged={() => {}} onGone={() => {}} />,
    );
    const menuBtn = await screen.findByLabelText("Session actions");
    fireEvent.click(menuBtn);
    const blocked = await screen.findByTestId("harness-continue-build-code");
    expect(blocked.tagName).toBe("BUTTON");
    expect(blocked).toBeDisabled();
    expect(blocked.textContent).toContain("Local only is on");
    first.unmount();

    // When Local only is off and branch was removed, link uses git.checkout (never removed worktree).
    H.gets["/build/sessions/s1"] = seedSession({
      folder: "/work/removed-wt",
      setup: { local_only: false },
      git: {
        branch: "ij/feat",
        base: "main",
        base_commit: "abc",
        worktree: "/work/removed-wt",
        checkout: "/work/main-checkout",
        repo: "/work/main-checkout",
        merged: true,
        merged_into: "main",
        removed: true,
        pr_url: "",
      },
    });
    render(<HarnessSession threadId="s1" listRunning={false} terminal={dummyTerm} onChanged={() => {}} onGone={() => {}} />);
    fireEvent.click(await screen.findByLabelText("Session actions"));
    const link = await screen.findByTestId("harness-continue-build-code");
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("href")).toBe(
      `/terminals?view=code&folder=${encodeURIComponent("/work/main-checkout")}`,
    );
  });

  it("HarnessSession Shift+Tab ignores Ctrl+Shift+Tab and open '/' or '@' menus, and cycles safe mode otherwise", async () => {
    H.gets["/build/sessions/s1"] = seedSession({ mode: "act", setup: { approval_mode: "approve_for_me" } });
    H.gets["/build/accounts"] = { accounts: [] };
    H.gets[projectFilesPath("/work/shop")] = {
      root: "/work/shop",
      files: [{ name: "cart.ts", path: "/work/shop/cart.ts", rel: "cart.ts", size: 20 }],
    };
    render(<HarnessSession threadId="s1" listRunning={false} terminal={dummyTerm} onChanged={() => {}} onGone={() => {}} />);
    const box = (await screen.findByTestId("harness-input")) as HTMLTextAreaElement;

    // 1. Ctrl+Shift+Tab MUST NOT cycle mode.
    fireEvent.keyDown(box, { key: "Tab", shiftKey: true, ctrlKey: true });
    expect(H.patches).toHaveLength(0);

    // 2. While "/" menu is open, Shift+Tab MUST NOT cycle mode.
    fireEvent.change(box, { target: { value: "/co", selectionStart: 3 } });
    fireEvent.keyDown(box, { key: "Tab", shiftKey: true });
    expect(H.patches).toHaveLength(0);

    // 3. Plain Shift+Tab on clean box cycles to next safe mode (accept_edits).
    fireEvent.change(box, { target: { value: "", selectionStart: 0 } });
    fireEvent.keyDown(box, { key: "Tab", shiftKey: true });
    await waitFor(() =>
      expect(H.patches.some((p) => p.path === "/build/sessions/s1" && (p.body as Record<string, unknown>)?.approval_mode === "accept_edits")).toBe(true),
    );
  });

  it("BuildCodeView handoffFolder + handoffSeq opens StartComposer pre-bound to that folder even with existing sessions", async () => {
    H.gets["/build/app/sessions"] = {
      work_root: "/work/default",
      sessions: [
        {
          id: "existing_1",
          harness: "claude-code",
          folder: "/work/old-repo",
          title: "Old session",
          account: "",
          model: "",
          effort: "",
          mode: "ask",
          harness_session_id: "",
          created_at: "2026-10-30T09:00:00Z",
          updated_at: "2026-10-30T09:00:00Z",
          archived_at: null,
          last_error: "",
        },
      ],
    };
    H.gets["/build/app/harnesses"] = {
      harnesses: [
        { id: "claude-code", label: "Claude Code", installed: true, default_model: "sonnet", models: [] },
      ],
    };
    H.gets[`/build/git/folder?path=${encodeURIComponent("/work/handoff-app")}`] = {
      git: true,
      repo: true,
      branch: "main",
      can_branch: true,
      note: "",
      worktrees_dir: "/work/handoff-app.wt",
    };

    render(
      <BuildCodeView
        initialSession="existing_1"
        handoffFolder="/work/handoff-app"
        handoffSeq={1}
        onOpenedTerminal={() => {}}
      />,
    );

    // StartComposer opens immediately bound to "/work/handoff-app" (NOT existing_1).
    const folderBtn = await screen.findByTestId("code-start-folder");
    expect(folderBtn.textContent).toContain("handoff-app");
  });

  it("ChatPage Ctrl+Shift+M respects surfaceHidden and never opens hidden Chat model menu inside Chat › Code", async () => {
    const prevUrl = window.location.href;
    H.gets["/chat/threads"] = { threads: [] };
    H.gets["/personas"] = { personas: [] };
    H.gets["/projects"] = { projects: [] };
    H.gets["/skills"] = { skills: [] };
    H.gets["/agents"] = { agents: [] };
    H.gets["/settings"] = { settings: {} };
    H.gets["/models"] = { models: [] };
    H.gets["/build/accounts"] = { accounts: [] };

    try {
      window.history.replaceState(null, "", "/chat?view=code");
      render(<ChatPage />);
      await screen.findByTestId("mock-code-view");
      fireEvent.keyDown(window, { key: "M", ctrlKey: true, shiftKey: true });
      // Hidden ChatConversation MUST NOT open its ModelMenu portal while Code view is active!
      expect(screen.queryByTestId("model-menu")).toBeNull();
    } finally {
      window.history.replaceState(null, "", prevUrl);
    }
  });
});
