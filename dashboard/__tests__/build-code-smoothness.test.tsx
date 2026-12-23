/**
 * Build › Code smoothness, zero-jank streaming, LRU session cache + draft
 * store, scroll physics, global Esc interrupt, menu/keyboard polish, and
 * clipboard fallback regressions.
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

type Frame = { event?: string; data: Record<string, unknown> };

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
    gets: {} as Record<string, unknown>,
    getCalls: [] as string[],
    posts: [] as { path: string; body: unknown }[],
    postReply: {} as Record<string, unknown>,
    postFail: {} as Record<string, string>,
    streams: [] as { path: string; body: unknown }[],
    scripts: [] as Frame[][],
    hold: null as Promise<void> | null,
    release: null as (() => void) | null,
    pushFrame: null as ((f: Frame) => void) | null,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  get: (path: string) => {
    H.getCalls.push(path);
    const r = H.gets[path];
    if (r === undefined) return Promise.reject(new H.FakeApiError(`unmocked GET ${path}`, 404));
    const v = typeof r === "function" ? (r as (p: string) => unknown)(path) : r;
    if (v instanceof Error) return Promise.reject(v);
    return Promise.resolve(v);
  },
  post: (path: string, body?: unknown) => {
    H.posts.push({ path, body });
    if (H.postFail[path]) return Promise.reject(new H.FakeApiError(H.postFail[path], 500));
    const reply = H.postReply[path];
    if (typeof reply === "function") return (reply as (b: unknown) => unknown)(body);
    return Promise.resolve(reply ?? { ok: true });
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* (
    path: string,
    body?: unknown,
    signal?: AbortSignal,
    opts?: { onFrame?: (e: string, d: Record<string, unknown>) => void },
  ) {
    H.streams.push({ path, body });
    const frames = H.scripts.shift() ?? [];
    for (const f of frames) {
      if (signal?.aborted) return;
      opts?.onFrame?.(f.event ?? "message", f.data);
      yield f;
    }
    if (H.hold) {
      const prevPush = H.pushFrame;
      H.pushFrame = (f: Frame) => {
        if (!signal?.aborted) opts?.onFrame?.(f.event ?? "message", f.data);
      };
      await H.hold;
      H.pushFrame = prevPush;
    }
  },
}));

vi.mock("@/lib/buildWatching", () => ({
  LOOKING_BEAT_MS: 60_000,
  noteLooking: () => {},
  stopLooking: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: ({ testId }: { testId?: string }) => <span data-testid={testId ?? "remote-chip"} />,
}));

import {
  BuildCodeView,
  lruGet,
  lruSet,
  sameCodeSessions,
} from "@/components/buildCode/BuildCodeView";
import { ModelPicker } from "@/components/buildCode/ModelPicker";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { CodeAskCard } from "@/components/buildCode/CodeAskCard";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { CodeConversation } from "@/components/buildCode/CodeConversation";
import { pastedFiles } from "@/components/harness/HarnessAttachments";
import {
  compactEvents,
  decodeCodeSession,
  decodeCodingTools,
  reconcileSettledEvents,
  slashMenuRows,
  type CodeEvent,
  type CodingTool,
  type OpenAsk,
} from "@/lib/buildApp";
import { slashAt } from "@/lib/buildAppHistory";
import { projectFilesPath } from "@/lib/atMenuFiles";
import { settledSplit, splitOpenFence } from "@/lib/streamSplit";
import { ENTER_BLOCKED_NOTE } from "@/lib/dockAsk";

const TOOLS_RAW = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      version: "2.1.311",
      modes: [
        { id: "ask", label: "Ask first", dangerous: false },
        { id: "auto", label: "Auto edits", dangerous: false },
        { id: "full", label: "Full access", dangerous: true },
      ],
      hidden_modes: [],
      models: [
        { id: "sonnet", label: "Sonnet", note: "" },
        { id: "opus", label: "Opus", note: "" },
      ],
      efforts: ["low", "medium", "high"],
      accounts: [
        { id: "work", name: "Work", status: "signed_in" },
        { id: "home", name: "Home", status: "signed_in" },
      ],
      commands: [
        { name: "review", description: "Review local git changes" },
        { name: "compact", description: "Compact conversation context" },
        { name: "reset-cache", description: "Clear build cache" },
      ],
    },
    {
      id: "codex",
      label: "Codex",
      installed: true,
      signed_in: true,
      version: "0.42.0",
      modes: [
        { id: "ask", label: "Ask first", dangerous: false },
        { id: "full", label: "Full access", dangerous: true },
      ],
      hidden_modes: [],
      models: [{ id: "o3", label: "o3", note: "" }],
      efforts: ["medium", "high"],
      accounts: [],
      commands: [
        { name: "review", description: "Review changes" },
        { name: "deploy", description: "Deploy skill", prefix: "$" },
        { name: "debug-ui", description: "Debug UI skill", prefix: "$" },
      ],
    },
  ],
};

const TOOLS: CodingTool[] = decodeCodingTools(TOOLS_RAW);

function sessRaw(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    harness: "claude-code",
    folder: "C:\\work\\shop",
    title: `Session ${id}`,
    account: "",
    model: "sonnet",
    effort: "medium",
    mode: "ask",
    harness_session_id: "",
    created_at: "2026-10-31T09:00:00Z",
    updated_at: "2026-10-31T09:00:00Z",
    archived_at: null,
    last_error: "",
    ...over,
  };
}

function seedSessions(extra: Record<string, unknown> = {}) {
  H.gets = {
    "/build/app/harnesses": TOOLS_RAW,
    "/build/app/sessions": { sessions: [sessRaw("s1", { title: "Alpha" }), sessRaw("s2", { title: "Beta" })] },
    "/build/app/sessions/s1": {
      session: sessRaw("s1", { title: "Alpha" }),
      events: [
        { type: "user", at: "t1", text: "Hello Alpha" },
        { type: "text_done", at: "t2", item: "m1", text: "Reply from Alpha" },
      ],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    },
    "/build/app/sessions/s2": {
      session: sessRaw("s2", { title: "Beta" }),
      events: [
        { type: "user", at: "t1", text: "Hello Beta" },
        { type: "text_done", at: "t2", item: "m1", text: "Reply from Beta" },
      ],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    },
    "/build/app/sessions/s1/changes": { changes: [], folder: "C:\\work\\shop" },
    "/build/app/sessions/s2/changes": { changes: [], folder: "C:\\work\\shop" },
    "/build/app/sessions/s1/commands": { commands: TOOLS_RAW.harnesses[0].commands },
    "/build/app/sessions/s2/commands": { commands: TOOLS_RAW.harnesses[0].commands },
    "/build/app/sessions/s1/usage": {},
    "/build/app/sessions/s2/usage": {},
    "/build/app/disk?folder=C%3A%5Cwork%5Cshop": { sessions: [] },
    "/editor/options": { editors: [], preferred: "" },
    "/peers": { peers: [] },
    ...extra,
  };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  H.gets = {};
  H.getCalls = [];
  H.posts = [];
  H.postReply = {};
  H.postFail = {};
  H.streams = [];
  H.scripts = [];
  H.hold = null;
  H.release = null;
  H.pushFrame = null;
  vi.useRealTimers();
});

afterEach(() => {
  H.release?.();
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/* =========================================================================
 * 1. LRU cache & sameCodeSessions & delta compaction & streamSplit
 * ========================================================================= */
describe("pure helpers: LRU cache, delta compaction, sameCodeSessions, streamSplit, fuzzy / & $", () => {
  it("lruGet promotes recency and lruSet evicts oldest past max", () => {
    const m = new Map<string, number>();
    lruSet(m, "a", 1, 2);
    lruSet(m, "b", 2, 2);
    expect(lruGet(m, "a")).toBe(1); // "a" is now MRU; "b" is oldest
    lruSet(m, "c", 3, 2);
    expect(m.has("b")).toBe(false);
    expect(m.has("a")).toBe(true);
    expect(m.has("c")).toBe(true);
  });

  it("sameCodeSessions preserves reference equality when rows are unchanged and detects updates", () => {
    const a = decodeCodeSession(sessRaw("s1"))!;
    const aCopy = decodeCodeSession(sessRaw("s1"))!;
    const aRunning = decodeCodeSession(sessRaw("s1", { running: true }))!;
    expect(sameCodeSessions([a], [aCopy])).toBe(true);
    expect(sameCodeSessions([a], [aRunning])).toBe(false);
    expect(sameCodeSessions(null, [a])).toBe(false);
  });

  it("compactEvents collapses 500 raw deltas and reconcileSettledEvents replaces them with disk record", () => {
    const raw: CodeEvent[] = [{ type: "user", at: "t0", text: "hi", files: [] }];
    for (let i = 0; i < 500; i += 1) {
      raw.push({ type: "text", at: "t1", item: "m1", delta: "a" });
    }
    raw.push({ type: "text_done", at: "t2", item: "m1", text: "a".repeat(500) });
    const compacted = compactEvents(raw);
    expect(compacted.length).toBe(2);
    expect(compacted[1]).toMatchObject({ type: "text_done", text: "a".repeat(500) });

    // Disk record caught up -> returns disk record directly + preserves newer notice.
    const drawnWithNotice: CodeEvent[] = [
      ...raw,
      { type: "notice", at: "t3", text: "Applied from your next message" },
    ];
    const saved: CodeEvent[] = [
      { type: "user", at: "t0", text: "hi", files: [] },
      { type: "text_done", at: "t2", item: "m1", text: "a".repeat(500) },
    ];
    const reconciled = reconcileSettledEvents(drawnWithNotice, saved);
    expect(reconciled.length).toBe(3);
    expect(reconciled[2]).toMatchObject({ type: "notice", text: "Applied from your next message" });

    // If disk lags behind, reconcileSettledEvents still compacts the raw deltas.
    const lagged = reconcileSettledEvents(raw, [{ type: "user", at: "t0", text: "hi", files: [] }]);
    expect(lagged.length).toBe(2);
  });

  it("splitOpenFence extracts unclosed streaming code blocks and skips closed or special card fences", () => {
    expect(splitOpenFence("Intro\n\n```ts\nconst x = 1;\nconst y = 2;")).toEqual({
      before: "Intro\n\n",
      lang: "ts",
      code: "const x = 1;\nconst y = 2;",
    });
    expect(splitOpenFence("Intro\n```ts\nconst x = 1;\n```\nDone")).toBeNull();
    expect(splitOpenFence("Intro\n```draft\nSubject: Hi")).toBeNull();
    expect(splitOpenFence("Intro\n```chart\n{}")).toBeNull();
    // Allocation-free settledSplit still splits cleanly on blank line outside fence.
    const sample = "Para one\n\n```js\nconst a = 1;\n\nconst b = 2;";
    expect(settledSplit(sample)).toBe("Para one\n\n".length);
  });

  it("CodeConversation renders streaming open fenced code blocks via CodeBlock", () => {
    const openFenceText = "Here is the fix:\n\n```python\ndef add(a, b):\n    return a + b";
    render(
      <CodeConversation
        items={[{ kind: "text", key: "t-live", text: openFenceText, done: false }]}
        folder="C:\\work\\shop"
        tool="claude-code"
      />,
    );
    const block = screen.getByTestId("code-block");
    expect(block).toHaveAttribute("data-lang", "python");
    expect(block.textContent).toContain("def add(a, b):");
  });

  it("slashMenuRows ranks exact > prefix > substring > fuzzy in-order and falls back to description only when no name matches", () => {
    const cmds = [
      { name: "other", description: "run rv tool" },
      { name: "review", description: "code review" },
      { name: "rv-extra", description: "extra" },
      { name: "my-rv-cmd", description: "sub" },
      { name: "rv", description: "exact" },
    ];
    expect(slashMenuRows(cmds, "rv", 10).map((c) => c.name)).toEqual([
      "rv",
      "rv-extra",
      "my-rv-cmd",
      "review",
    ]);
    // Concept query with no command-name match still discovers by description.
    expect(slashMenuRows(cmds, "code review", 10).map((c) => c.name)).toEqual(["review"]);
  });

  it("slashAt supports / commands (legacy shape) and $ Codex skills", () => {
    expect(slashAt("/rev", 4)).toEqual({ start: 0, query: "rev" });
    expect(slashAt("run $dep", 8, { dollar: true })).toEqual({ start: 4, query: "dep", trigger: "$" });
    expect(slashAt("run $dep", 8, { dollar: false })).toBeNull();
  });

  it("pastedFiles falls back to clipboardData.items when clipboardData.files is empty", () => {
    const png = new File(["png"], "clip.png", { type: "image/png" });
    const data = {
      files: [],
      items: [{ kind: "file", getAsFile: () => png }],
    } as unknown as DataTransfer;
    expect(pastedFiles(data)).toEqual([png]);
  });
});

/* =========================================================================
 * 2. ModelPicker listener stability & [inert] guard
 * ========================================================================= */
describe("ModelPicker listener stability & inert/hidden guard", () => {
  it("attaches window keydown listener once across re-renders and ignores Ctrl+Shift+M inside [inert]", () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    const onChange = vi.fn();
    const { rerender } = render(
      <ModelPicker
        tools={TOOLS}
        value={{ tool: "claude-code", model: "sonnet", effort: "medium" }}
        testId="model-picker"
        shortcut
        onChange={onChange}
      />,
    );
    const keydownAdds = () => addSpy.mock.calls.filter(([t]) => t === "keydown").length;
    const initialAdds = keydownAdds();
    expect(initialAdds).toBe(1);

    // Re-render 15 times with fresh objects/callbacks (simulating streaming parent):
    // keydown listener MUST NOT tear down / re-attach!
    for (let i = 0; i < 15; i += 1) {
      rerender(
        <ModelPicker
          tools={TOOLS}
          value={{ tool: "claude-code", model: i % 2 ? "opus" : "sonnet", effort: "medium" }}
          testId="model-picker"
          shortcut
          onChange={vi.fn()}
        />,
      );
    }
    expect(keydownAdds()).toBe(1);

    // Ctrl+Shift+M opens when visible & not inert.
    fireEvent.keyDown(window, { key: "M", ctrlKey: true, shiftKey: true });
    expect(screen.getByTestId("model-picker-tool-menu")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId("model-picker-tool-menu"), { key: "Escape" });
    expect(screen.queryByTestId("model-picker-tool-menu")).toBeNull();

    // When parked inside an [inert] container, Ctrl+Shift+M MUST be ignored!
    cleanup();
    render(
      <div inert>
        <ModelPicker
          tools={TOOLS}
          value={{ tool: "claude-code", model: "sonnet", effort: "medium" }}
          testId="model-picker"
          shortcut
          onChange={onChange}
        />
      </div>,
    );
    fireEvent.keyDown(window, { key: "M", ctrlKey: true, shiftKey: true });
    expect(screen.queryByTestId("model-picker-tool-menu")).toBeNull();
  });
});

/* =========================================================================
 * 3. CodeAskCard keyboard shortcuts, safety block flash & multi-question
 * ========================================================================= */
describe("CodeAskCard single-key bindings, safety block & multi-question", () => {
  const approvalAsk: OpenAsk = {
    type: "approval",
    at: "t1",
    requestId: "req1",
    kind: "command",
    title: "Run pytest",
    command: "pytest -q",
    path: "",
    detail: "",
    diff: "",
    canSession: true,
    canAllCommands: true,
    onceOnly: false,
    tool: "Bash",
    plan: "",
    onceReason: "",
  };

  it("supports 1/y, 2/s, 3/a, 4/n, r shortcuts after arm delay without changing button labels", async () => {
    const onAnswer = vi.fn(async () => {});
    const { rerender } = render(
      <CodeAskCard
        asks={[approvalAsk]}
        toolName="Claude Code"
        dangerousMode={false}
        onAnswer={onAnswer}
        takesWords
        armDelayMs={0}
      />,
    );
    // Visual labels stay clean (no injected [1]/[2] chrome).
    expect(screen.getByTestId("code-ask-allow").textContent).toBe("Allow once");
    expect(screen.getByTestId("code-ask-deny").textContent).toBe("Deny");

    // Focused inside the card (auto-focused on mount).
    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "1" });
    await waitFor(() =>
      expect(onAnswer).toHaveBeenLastCalledWith(expect.objectContaining({ requestId: "req1" }), { decision: "allow" }),
    );

    // Unfocused (document.body has focus) -> window listener handles single-key bindings too.
    rerender(
      <CodeAskCard
        asks={[{ ...approvalAsk, requestId: "req2" }]}
        toolName="Claude Code"
        dangerousMode={false}
        onAnswer={onAnswer}
        takesWords
        armDelayMs={0}
      />,
    );
    (document.activeElement as HTMLElement | null)?.blur?.();
    fireEvent.keyDown(window, { key: "s" });
    await waitFor(() =>
      expect(onAnswer).toHaveBeenLastCalledWith(
        expect.objectContaining({ requestId: "req2" }),
        { decision: "allow_session" },
      ),
    );

    rerender(
      <CodeAskCard
        asks={[{ ...approvalAsk, requestId: "req3" }]}
        toolName="Claude Code"
        dangerousMode={false}
        onAnswer={onAnswer}
        takesWords
        armDelayMs={0}
      />,
    );
    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "3" });
    await waitFor(() =>
      expect(onAnswer).toHaveBeenLastCalledWith(
        expect.objectContaining({ requestId: "req3" }),
        { decision: "allow_commands" },
      ),
    );

    rerender(
      <CodeAskCard
        asks={[{ ...approvalAsk, requestId: "req4" }]}
        toolName="Claude Code"
        dangerousMode={false}
        onAnswer={onAnswer}
        takesWords
        armDelayMs={0}
      />,
    );
    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "n" });
    await waitFor(() =>
      expect(onAnswer).toHaveBeenLastCalledWith(expect.objectContaining({ requestId: "req4" }), { decision: "deny" }),
    );

    rerender(
      <CodeAskCard
        asks={[{ ...approvalAsk, requestId: "req5" }]}
        toolName="Claude Code"
        dangerousMode={false}
        onAnswer={onAnswer}
        takesWords
        armDelayMs={0}
      />,
    );
    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "r" });
    expect(screen.getByTestId("code-ask-redirect-input")).toBeInTheDocument();
  });

  it("blocks Enter/1/y on Full access safety asks and flashes ENTER_BLOCKED_NOTE", () => {
    const onAnswer = vi.fn(async () => {});
    render(
      <CodeAskCard
        asks={[approvalAsk]}
        toolName="Claude Code"
        dangerousMode
        onAnswer={onAnswer}
        armDelayMs={0}
      />,
    );
    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "Enter" });
    expect(onAnswer).not.toHaveBeenCalled();
    expect(screen.getByTestId("code-ask-enter-blocked").textContent).toBe(ENTER_BLOCKED_NOTE);

    fireEvent.keyDown(screen.getByTestId("code-ask"), { key: "1" });
    expect(onAnswer).not.toHaveBeenCalled();
  });

  it("selects option with 1-4 and auto-advances focus on multi-question cards", () => {
    const qAsk: OpenAsk = {
      type: "question",
      at: "t1",
      requestId: "q1",
      questions: [
        {
          header: "",
          question: "First choice?",
          multi: false,
          freeText: false,
          options: [
            { label: "Option One", description: "" },
            { label: "Option Two", description: "" },
          ],
        },
        {
          header: "",
          question: "Second choice?",
          multi: false,
          freeText: false,
          options: [
            { label: "Alpha", description: "" },
            { label: "Beta", description: "" },
          ],
        },
      ],
    };
    const onAnswer = vi.fn(async () => {});
    render(
      <CodeAskCard asks={[qAsk]} toolName="Claude Code" dangerousMode={false} onAnswer={onAnswer} armDelayMs={0} />,
    );
    const firstOpt = screen.getByText("Option One");
    firstOpt.focus();
    fireEvent.keyDown(firstOpt, { key: "2" });
    // Option Two selected on Q1, and focus auto-advanced into Q2!
    const q2Fieldset = screen.getByText("Second choice?").closest("fieldset")!;
    expect(q2Fieldset.contains(document.activeElement)).toBe(true);
  });
});

/* =========================================================================
 * 4. ModeChip & StartComposer menu/keyboard polish
 * ========================================================================= */
describe("ModeChip & StartComposer menu close, Shift+Tab and $ trigger", () => {
  it("ModeChip closes on Escape and outside click", () => {
    render(
      <div>
        <div data-testid="outside">outside</div>
        <ModeChip tool={TOOLS[0]} value="ask" testId="code-mode" onChange={() => {}} />
      </div>,
    );
    fireEvent.click(screen.getByTestId("code-mode-button"));
    expect(screen.getByTestId("code-mode-menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("code-mode-menu")).toBeNull();

    fireEvent.click(screen.getByTestId("code-mode-button"));
    expect(screen.getByTestId("code-mode-menu")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByTestId("outside"));
    expect(screen.queryByTestId("code-mode-menu")).toBeNull();
  });

  it("StartComposer supports Shift+Tab mode cycling, account menu Escape/outside close, $ Codex skills, and Esc-dismiss staying shut", () => {
    render(
      <div>
        <div data-testid="outside-start">outside</div>
        <StartComposer tools={TOOLS} toolsError={null} onStarted={() => {}} />
      </div>,
    );
    const box = screen.getByTestId("code-start-box") as HTMLTextAreaElement;

    // Account menu opens automatically when multiple accounts exist; Escape closes it.
    expect(screen.getByTestId("code-start-account-menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("code-start-account-menu")).toBeNull();

    // Reopen and verify outside click closes it.
    fireEvent.click(screen.getByTestId("code-start-account"));
    expect(screen.getByTestId("code-start-account-menu")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByTestId("outside-start"));
    expect(screen.queryByTestId("code-start-account-menu")).toBeNull();

    // Shift+Tab cycles mode from Ask first -> Auto edits (never enters Full access).
    expect(screen.getByTestId("code-start-mode").textContent).toContain("Ask first");
    fireEvent.keyDown(box, { key: "Tab", shiftKey: true });
    expect(screen.getByTestId("code-start-mode").textContent).toContain("Auto edits");

    // Esc-dismissed `/` menu stays shut on next keystroke in the same token.
    fireEvent.change(box, { target: { value: "/re", selectionStart: 3 } });
    expect(screen.getByTestId("code-start-slash-menu")).toBeInTheDocument();
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByTestId("code-start-slash-menu")).toBeNull();
    fireEvent.change(box, { target: { value: "/rev", selectionStart: 4 } });
    expect(screen.queryByTestId("code-start-slash-menu")).toBeNull();

    // Switch to Codex via ModelPicker and test `$` skill trigger.
    fireEvent.click(screen.getByTestId("code-start-tool"));
    fireEvent.click(screen.getByTestId("code-start-tool-codex"));
    fireEvent.click(screen.getByTestId("code-start-model-o3"));
    fireEvent.change(box, { target: { value: "please $dep", selectionStart: 11 } });
    const menu = screen.getByTestId("code-start-slash-menu");
    expect(within(menu).getByText("$deploy")).toBeInTheDocument();
  });
});

/* =========================================================================
 * 5. BuildCodeView integration: LRU cache, drafts, scroll detach, global Esc,
 *    optimistic Queue/Steer rollback, @folder/@changes, and event-driven /changes
 * ========================================================================= */
describe("BuildCodeView end-to-end smoothness behaviors", () => {
  it("caches decoded session views (no spinner on return) and preserves per-session drafts across switches", async () => {
    seedSessions();
    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByText("Reply from Alpha");

    // Type an unsent draft in s1.
    const box1 = screen.getByTestId("code-box") as HTMLTextAreaElement;
    fireEvent.change(box1, { target: { value: "unsent draft for alpha" } });

    // Switch to s2, type a different draft.
    fireEvent.click(screen.getByTestId("code-row-s2"));
    await screen.findByText("Reply from Beta");
    const box2 = screen.getByTestId("code-box") as HTMLTextAreaElement;
    expect(box2.value).toBe("");
    fireEvent.change(box2, { target: { value: "unsent draft for beta" } });

    // Hold the background revalidation GET for s1 so we prove cached view renders IMMEDIATELY without spinner!
    let resolveS1!: (v: unknown) => void;
    H.gets["/build/app/sessions/s1"] = () =>
      new Promise((res) => {
        resolveS1 = res;
      });
    fireEvent.click(screen.getByTestId("code-row-s1"));
    // Cached transcript AND unsent draft are visible synchronously before GET resolves!
    expect(screen.getByText("Reply from Alpha")).toBeInTheDocument();
    expect(screen.queryByLabelText("Opening the session")).toBeNull();
    expect((screen.getByTestId("code-box") as HTMLTextAreaElement).value).toBe("unsent draft for alpha");

    resolveS1({
      session: sessRaw("s1", { title: "Alpha" }),
      events: [
        { type: "user", at: "t1", text: "Hello Alpha" },
        { type: "text_done", at: "t2", item: "m1", text: "Reply from Alpha" },
      ],
      running: null,
      pending: [],
      queued: [],
      queue_held: false,
    });
    await waitFor(() => expect(screen.getByText("Reply from Alpha")).toBeInTheDocument());
  });

  it("global Esc interrupts running turn with immediate Stopping… and respects open menus", async () => {
    let releaseInterrupt!: (v: unknown) => void;
    seedSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1", { title: "Alpha" }),
        events: [{ type: "user", at: "t1", text: "Do long task", turn: "turn_1" }],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
    });
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });
    H.postReply["/build/app/sessions/s1/interrupt"] = () =>
      new Promise((res) => {
        releaseInterrupt = res;
      });

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-working");

    // Open session header ⋯ menu: Esc must close the menu, NOT interrupt!
    fireEvent.click(screen.getByTestId("code-session-more"));
    expect(screen.getByTestId("code-open-terminal")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("code-open-terminal")).toBeNull();
    expect(H.posts.some((p) => p.path.endsWith("/interrupt"))).toBe(false);

    // Now press global Esc with no menu/modal open -> interrupts immediately + shows "Stopping…"!
    fireEvent.keyDown(window, { key: "Escape" });
    expect(H.posts.some((p) => p.path === "/build/app/sessions/s1/interrupt")).toBe(true);
    expect(screen.getByTestId("code-working").textContent).toContain("Stopping…");

    // Once /interrupt settles, Stopping… clears cleanly.
    await act(async () => {
      releaseInterrupt({ ok: true, running: true });
      await Promise.resolve();
    });
    expect(screen.getByTestId("code-working").textContent).not.toContain("Stopping…");
  });

  it("optimistically queues/steers and rolls back composer text on POST failure", async () => {
    seedSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1", { title: "Alpha" }),
        events: [{ type: "user", at: "t1", text: "Working", turn: "turn_1" }],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
    });
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });
    let rejectQueue!: (e: Error) => void;
    H.postReply["/build/app/sessions/s1/queue"] = () =>
      new Promise((_, rej) => {
        rejectQueue = rej;
      });

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-working");
    const box = screen.getByTestId("code-box") as HTMLTextAreaElement;

    // Optimistic Queue: text clears & appears in code-queued immediately.
    fireEvent.change(box, { target: { value: "queued follow-up" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(box.value).toBe("");
    expect(within(screen.getByTestId("code-queued")).getByText("queued follow-up")).toBeInTheDocument();

    // Reject POST -> optimistic item rolls back and text returns to composer!
    await act(async () => {
      rejectQueue(new H.FakeApiError("network hiccup", 500));
      await Promise.resolve();
    });
    await waitFor(() => expect(box.value).toBe("queued follow-up"));
    expect(screen.queryByTestId("code-queued")).toBeNull();

    // Optimistic Steer rollback on failure.
    H.postFail["/build/app/sessions/s1/steer"] = "steer failed";
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(box.value).toBe("queued follow-up"));
    expect(screen.getByTestId("code-note").textContent).toContain("steer failed");
  });

  it("detaches follow immediately on upward wheel without snapping back on new streaming frames", async () => {
    seedSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1", { title: "Alpha" }),
        events: [{ type: "user", at: "t1", text: "Stream me", turn: "turn_1" }],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
    });
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });
    const scrollIntoViewSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoViewSpy;

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-working");
    const transcript = screen.getByTestId("code-transcript");
    Object.defineProperty(transcript, "scrollHeight", { value: 1200, configurable: true });
    Object.defineProperty(transcript, "clientHeight", { value: 400, configurable: true });
    Object.defineProperty(transcript, "scrollTop", { value: 780, writable: true, configurable: true });

    scrollIntoViewSpy.mockClear();
    // Upward wheel immediately detaches follow even though user is still within 48px of bottom!
    fireEvent.wheel(transcript, { deltaY: -15 });
    // Even if a tiny scroll event fires within 20px of bottom, it stays detached.
    transcript.scrollTop = 780;
    fireEvent.scroll(transcript);

    // Stream a new delta -> MUST show "Jump to latest" and MUST NOT call scrollIntoView!
    await act(async () => {
      H.pushFrame?.({ data: { type: "text", at: "t2", item: "m1", delta: "New streamed chunk" } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(await screen.findByTestId("code-jump-to-latest")).toBeInTheDocument();
    expect(scrollIntoViewSpy).not.toHaveBeenCalled();
  });

  it("supports caret-aware @ with @folder and @changes parity and event-driven /changes refresh on tool completion", async () => {
    seedSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1", { title: "Alpha" }),
        events: [{ type: "user", at: "t1", text: "Work", turn: "turn_1" }],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s1/changes": {
        changes: [{ path: "C:\\work\\shop\\src\\cart.ts", rel: "src/cart.ts", name: "cart.ts", status: "modified", added: 1, removed: 0, diff: "" }],
        folder: "C:\\work\\shop",
      },
      [projectFilesPath("C:\\work\\shop")]: {
        root: "C:\\work\\shop",
        files: [
          { name: "cart.ts", path: "C:\\work\\shop\\src\\cart.ts", rel: "src/cart.ts", size: 42 },
        ],
      },
    });
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-working");

    // Caret-aware `@` in middle of sentence shows @folder and @changes alongside files!
    const box = screen.getByTestId("code-box") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "check @ please", selectionStart: 7 } });
    const atMenu = await screen.findByTestId("code-at-menu");
    await waitFor(() => expect(within(atMenu).getByText("src/")).toBeInTheDocument());
    expect(within(atMenu).getByText("@changes")).toBeInTheDocument();

    // Event-driven /changes: streaming text does NOT re-fetch /changes, completing an edit tool DOES!
    const changesReadsBefore = H.getCalls.filter((p) => p === "/build/app/sessions/s1/changes").length;
    await act(async () => {
      H.pushFrame?.({ data: { type: "text", at: "t2", item: "m1", delta: "just talking" } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(H.getCalls.filter((p) => p === "/build/app/sessions/s1/changes").length).toBe(changesReadsBefore);

    await act(async () => {
      H.pushFrame?.({
        data: {
          type: "tool",
          at: "t3",
          item: "edit_1",
          kind: "edit",
          name: "Edit",
          summary: "src/cart.ts",
          status: "done",
          ok: true,
        },
      });
      await new Promise((r) => setTimeout(r, 40));
    });
    await waitFor(() =>
      expect(H.getCalls.filter((p) => p === "/build/app/sessions/s1/changes").length).toBeGreaterThan(changesReadsBefore),
    );
  });
});
