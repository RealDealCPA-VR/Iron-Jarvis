/**
 * v1.798.0 — Milestone 1 Build Smoothness Finishers:
 *  1. streamSSE `onEventId` captures SSE `id:` lines cleanly without breaking chat callers.
 *  2. BuildCodeView incremental `?after=` cursor on reconnects, reset on new turn / session switch.
 *  3. Opt-in "Pre-warm on open" preference (default OFF -> zero requests; ON -> quiet POST /prewarm).
 *  4. Measured cols/rows estimation on open-terminal & POST /terminals with graceful 0px fallback.
 *  5. One-click "Open in Code view" adopt button in TerminalPane header + TerminalsPage wiring.
 *  6. Guarded Build › Terminal keyboard shortcuts (Alt+1..9, Ctrl+Tab, Ctrl+Shift+Tab, Ctrl+Shift+T).
 */

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

type FakeFrame = { event?: string; data: Record<string, unknown>; id?: string; yieldEvent?: Record<string, unknown> };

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
    streams: [] as { path: string; body: unknown }[],
    scripts: [] as FakeFrame[][],
    adoptCallbacks: {} as Record<string, (() => Promise<string | null>) | undefined>,
    FakeApiError,
  };
});

vi.mock("@/lib/api", () => ({
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "test-tok",
  flattenDetail: (d: unknown) => String(d ?? ""),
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
    const r = H.postReply[path];
    const v = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (v instanceof Error) return Promise.reject(v);
    return Promise.resolve(v ?? { ok: true });
  },
  patch: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

vi.mock("@/lib/useChatStream", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/useChatStream")>();
  return {
    ...actual,
    streamSSE: async function* (
      path: string,
      body?: unknown,
      signal?: AbortSignal,
      opts?: {
        onFrame?: (e: string, d: Record<string, unknown>, id?: string) => void;
        onEventId?: (id: string) => void;
      },
    ) {
      // Allow direct unit tests of real streamSSE when path starts with /__real__
      if (path.startsWith("/__real__")) {
        yield* actual.streamSSE(path.replace("/__real__", ""), body, signal, opts);
        return;
      }
      H.streams.push({ path, body });
      const frames = H.scripts.shift() ?? [];
      for (const f of frames) {
        if (signal?.aborted) return;
        if (f.yieldEvent) {
          yield f.yieldEvent as never;
          continue;
        }
        opts?.onFrame?.(f.event ?? "message", f.data, f.id);
        if (f.id !== undefined) opts?.onEventId?.(f.id);
      }
    },
  };
});

vi.mock("@/lib/buildWatching", () => ({
  LOOKING_BEAT_MS: 60_000,
  noteLooking: () => {},
  stopLooking: () => {},
}));

vi.mock("@/components/RemoteChip", () => ({
  RemoteChip: ({ testId }: { testId?: string }) => <span data-testid={testId ?? "remote-chip"} />,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => ({ online: true, health: { version: "1.798.0" } }),
}));

vi.mock("@/components/terminal/paneHost", () => ({
  acquirePaneHost: () => new Promise(() => {}),
  flowWanted: () => true,
  disposePaneHost: () => {},
  retainPaneHosts: () => {},
}));

vi.mock("next/dynamic", () => ({
  default: () =>
    function DynamicStub(props: Record<string, unknown>) {
      if (typeof props.onOpenedTerminal === "function") {
        return (
          <div
            data-testid="stub-code-view"
            data-initial={String(props.initialSession ?? "")}
            data-active={String(props.active)}
          />
        );
      }
      if (typeof props.paneId === "string") {
        return <div data-testid={`pane-chat-${String(props.paneId)}`} />;
      }
      const info = props.info as { id: string; shell: string };
      H.adoptCallbacks[info.id] = props.onAdoptToCode as (() => Promise<string | null>) | undefined;
      return (
        <div
          data-testid={`terminal-pane-${info.id}`}
          data-focused={String(Boolean(props.focused))}
          data-parked={String(Boolean(props.parked))}
        >
          <div className="xterm">
            <textarea className="xterm-helper-textarea" data-testid={`xterm-textarea-${info.id}`} />
          </div>
          <button
            type="button"
            data-testid={`stub-adopt-${info.id}`}
            onClick={() => void H.adoptCallbacks[info.id]?.()}
          >
            Adopt
          </button>
        </div>
      );
    },
}));

vi.mock("@/components/motion", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  Reveal: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ center, actions }: { center?: React.ReactNode; actions?: React.ReactNode }) => (
    <div>
      <div data-testid="page-header-center">{center}</div>
      <div data-testid="page-header-actions">{actions}</div>
    </div>
  ),
}));
vi.mock("@/components/ui", () => ({
  Card: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  OfflineHint: () => <div />,
  Spinner: ({ label }: { label?: string }) => <div>{label}</div>,
  ConfirmButton: ({ label }: { label: string }) => <button type="button">{label}</button>,
  Empty: ({ title }: { title?: React.ReactNode }) => <div>{title}</div>,
}));
vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => <div /> }));
vi.mock("@/components/terminal/FilesPanel", () => ({ FilesPanel: () => <div /> }));

import { streamSSE } from "@/lib/useChatStream";
import {
  BuildCodeView,
  CODE_LOST_REREAD_MS,
  CODE_RUNNING_REREAD_MS,
  estimateTerminalSize,
  isFallbackReplayFrame,
} from "@/components/buildCode/BuildCodeView";
import { PREWARM_ON_OPEN_KEY } from "@/components/buildCode/SessionControls";
import { TerminalPane, isAdoptableCli } from "@/components/terminal/TerminalPane";
import TerminalsPage from "@/app/terminals/page";
import { resetBuildViewMemory } from "@/lib/buildApp";

const TOOLS_RAW = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      models: [{ id: "sonnet", label: "Sonnet" }],
      efforts: ["low", "high"],
    },
  ],
};

function sessRaw(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    harness: "claude-code",
    folder: "C:\\work\\shop",
    title: `Session ${id}`,
    account: "",
    model: "sonnet",
    effort: "",
    mode: "ask",
    harness_session_id: "",
    created_at: "2026-10-31T09:00:00Z",
    updated_at: "2026-10-31T09:00:00Z",
    archived_at: null,
    last_error: "",
    ...over,
  };
}

const term = (id: string, cwd: string) => ({
  id,
  cwd,
  shell: "pwsh",
  argv: [],
  cols: 120,
  rows: 30,
  alive: true,
  exit_code: null,
  created_at: "2026-10-20T00:00:00Z",
});

beforeEach(() => {
  localStorage.clear();
  resetBuildViewMemory();
  H.gets = {};
  H.getCalls = [];
  H.posts = [];
  H.postReply = {};
  H.streams = [];
  H.scripts = [];
  H.adoptCallbacks = {};
  window.history.replaceState({}, "", "/terminals");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/* =========================================================================
 * 1. streamSSE onEventId
 * ========================================================================= */
describe("streamSSE onEventId", () => {
  it("surfaces SSE id: lines cleanly for both decoded chat events and onFrame-only events", async () => {
    const encoder = new TextEncoder();
    const ssePayload =
      "id: 101\nevent: token\ndata: {\"text\":\"hi\"}\n\n" +
      "id: 102\nevent: custom_build\ndata: {\"type\":\"text\",\"delta\":\"yo\"}\n\n";
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(ssePayload));
        controller.close();
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    const ids: string[] = [];
    const frameIds: Array<string | undefined> = [];
    const frames: string[] = [];
    const yielded: string[] = [];
    for await (const ev of streamSSE("/__real__/build/app/sessions/s1/turns/t1/stream", undefined, undefined, {
      onFrame: (name, _data, id) => {
        frames.push(name);
        frameIds.push(id);
      },
      onEventId: (id) => ids.push(id),
    })) {
      yielded.push(ev.type);
    }
    expect(ids).toEqual(["101", "102"]);
    expect(frameIds).toEqual(["101", "102"]);
    expect(frames).toEqual(["token", "custom_build"]);
    expect(yielded).toEqual(["token"]);
  });
});

/* =========================================================================
 * 2. BuildCodeView incremental ?after= cursor + pre-warm + measured cols/rows
 * ========================================================================= */
describe("BuildCodeView SSE cursor, opt-in pre-warm, and measured open-terminal size", () => {
  function seedCodeSessions(extra: Record<string, unknown> = {}) {
    H.gets = {
      "/build/app/harnesses": TOOLS_RAW,
      "/build/app/sessions": { sessions: [sessRaw("s1"), sessRaw("s2")] },
      "/build/app/sessions/s1": {
        session: sessRaw("s1"),
        events: [{ type: "user", at: "t1", text: "Hello" }],
        running: null,
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s2": {
        session: sessRaw("s2"),
        events: [{ type: "user", at: "t1", text: "Second" }],
        running: null,
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s1/changes": { changes: [], folder: "C:\\work\\shop" },
      "/build/app/sessions/s2/changes": { changes: [], folder: "C:\\work\\shop" },
      "/build/app/disk?folder=C%3A%5Cwork%5Cshop": { sessions: [] },
      "/editor/options": { editors: [], preferred: "" },
      "/peers": { peers: [] },
      ...extra,
    };
  }

  it("resumes the same running turn with ?after=<lastEventId> after offline drop and resets cursor on session switch", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    seedCodeSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1"),
        events: [{ type: "user", at: "t1", text: "Stream me", turn: "turn_1" }],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
      "/build/app/sessions/s2": {
        session: sessRaw("s2"),
        events: [{ type: "user", at: "t1", text: "Other", turn: "turn_2" }],
        running: "turn_2",
        pending: [],
        queued: [],
        queue_held: false,
      },
    });
    // First follow receives event id 42 then drops offline.
    H.scripts.push([
      { event: "text", data: { type: "text", at: "t2", item: "m1", delta: "Part 1 " }, id: "42" },
      { yieldEvent: { type: "error", detail: "offline", status: 0, offline: true }, data: {} },
    ]);
    // Second follow (rejoin) receives Part 2 with id 43.
    H.scripts.push([
      { event: "text", data: { type: "text", at: "t3", item: "m1", delta: "Part 2" }, id: "43" },
    ]);
    // Third follow (switching to s2) must have NO ?after=.
    H.scripts.push([]);

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await waitFor(() => expect(H.streams).toHaveLength(1));
    expect(H.streams[0].path).toBe("/build/app/sessions/s1/turns/turn_1/stream");
    await screen.findByTestId("code-lost");

    // Advance lost-rejoin interval -> reconnects with ?after=42 and preserves Part 1!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(CODE_LOST_REREAD_MS + 100);
    });
    await waitFor(() => expect(H.streams).toHaveLength(2));
    expect(H.streams[1].path).toBe("/build/app/sessions/s1/turns/turn_1/stream?after=42");
    await waitFor(() => {
      const txt = screen.getByTestId("code-transcript").textContent ?? "";
      expect(txt).toContain("Part 1");
      expect(txt).toContain("Part 2");
    });

    // Switch to session s2 -> cursor resets; s2's stream has NO ?after= param!
    fireEvent.click(screen.getByTestId("code-row-s2"));
    await waitFor(() => expect(H.streams).toHaveLength(3));
    expect(H.streams[2].path).toBe("/build/app/sessions/s2/turns/turn_2/stream");
  });

  it("deduplicates fallback full-turn replays on ?after= rejoin and clears cursor after non-offline reconcile", async () => {
    // Pure helper checks for i:c and user fallback detection.
    expect(
      isFallbackReplayFrame("2:5", "0:0", { type: "text", at: "t1", item: "m1", delta: "hi" }),
    ).toBe(true);
    expect(
      isFallbackReplayFrame("2:5", "2:5", { type: "text", at: "t1", item: "m1", delta: "hi" }),
    ).toBe(true);
    expect(
      isFallbackReplayFrame("2:5", "2:6", { type: "text", at: "t1", item: "m1", delta: "hi" }),
    ).toBe(false);
    expect(
      isFallbackReplayFrame("2:5", "3:0", { type: "user", at: "t1", text: "Prompt", files: [] }),
    ).toBe(true);

    vi.useFakeTimers({ shouldAdvanceTime: true });
    seedCodeSessions({
      "/build/app/sessions/s1": {
        session: sessRaw("s1"),
        events: [
          { type: "user", at: "t0", text: "Earlier prompt" },
          { type: "text_done", at: "t0b", item: "m0", text: "Earlier reply" },
          { type: "user", at: "t1", text: "Current prompt", turn: "turn_1" },
        ],
        running: "turn_1",
        pending: [],
        queued: [],
        queue_held: false,
      },
    });
    // 1) Initial stream receives user + Part 1 (id 1:6), then drops offline.
    H.scripts.push([
      { event: "user", data: { type: "user", at: "t1", text: "Current prompt", turn: "turn_1" }, id: "0:0" },
      { event: "text", data: { type: "text", at: "t2", item: "m1", delta: "Part 1 " }, id: "1:6" },
      { yieldEvent: { type: "error", detail: "offline", status: 0, offline: true }, data: {} },
    ]);
    // 2) Rejoin sends ?after=1:6, but daemon falls back to FULL replay from id 0:0!
    // Must reset to fallbackBase so "Current prompt" and "Part 1 " appear ONCE, never twice!
    H.scripts.push([
      { event: "user", data: { type: "user", at: "t1", text: "Current prompt", turn: "turn_1" }, id: "0:0" },
      { event: "text", data: { type: "text", at: "t2", item: "m1", delta: "Part 1 Part 2" }, id: "1:12" },
    ]);
    // 3) After stream 2 ends normally (non-offline) while turn_1 is still running,
    // load({ follow: false }) reconciles and MUST clear cursor so next rejoin omits ?after=!
    H.scripts.push([]);

    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await waitFor(() => expect(H.streams).toHaveLength(1));
    await screen.findByTestId("code-lost");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(CODE_LOST_REREAD_MS + 100);
    });
    await waitFor(() => expect(H.streams).toHaveLength(2));
    expect(H.streams[1].path).toBe("/build/app/sessions/s1/turns/turn_1/stream?after=1%3A6");
    await waitFor(() => {
      const txt = screen.getByTestId("code-transcript").textContent ?? "";
      expect(txt).toContain("Part 1 Part 2");
      expect(txt.match(/Current prompt/g)?.length).toBe(1);
      expect(txt.match(/Part 1/g)?.length).toBe(1);
    });

    // Advance CODE_RUNNING_REREAD_MS -> rejoin 3 must NOT carry stale ?after= after reconcile!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(CODE_RUNNING_REREAD_MS + 100);
    });
    await waitFor(() => expect(H.streams).toHaveLength(3));
    expect(H.streams[2].path).toBe("/build/app/sessions/s1/turns/turn_1/stream");
  });

  it("pre-warm defaults OFF (zero requests) and quietly POSTs /prewarm when enabled via session ⋯ menu", async () => {
    seedCodeSessions();
    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session-more");
    // Default OFF: zero prewarm calls!
    expect(H.posts.some((p) => p.path.includes("/prewarm"))).toBe(false);

    // Toggle ON inside session ⋯ menu -> persists localStorage & POSTs /prewarm once.
    fireEvent.click(screen.getByTestId("code-session-more"));
    const toggle = screen.getByTestId("code-prewarm-toggle");
    expect(toggle).toHaveAttribute("aria-checked", "false");
    fireEvent.click(toggle);
    expect(localStorage.getItem(PREWARM_ON_OPEN_KEY)).toBe("1");
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/build/app/sessions/s1/prewarm")).toBe(true),
    );
  });

  it("estimateTerminalSize falls back safely on 0px and open-terminal passes measured cols/rows when stage is sized", async () => {
    expect(estimateTerminalSize(null)).toBeNull();
    expect(estimateTerminalSize({ getBoundingClientRect: () => ({ width: 0, height: 0 } as DOMRect) })).toBeNull();
    const sized = estimateTerminalSize({ getBoundingClientRect: () => ({ width: 960, height: 620 } as DOMRect) });
    expect(sized).toEqual({ cols: 122, rows: 37 });

    seedCodeSessions();
    H.postReply["/build/app/sessions/s1/open-terminal"] = { terminal_id: "t5" };
    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-session-more");

    // Mock non-zero bounding box on code-stage -> open-terminal sends { cols, rows }.
    const stage = screen.getByTestId("code-stage");
    vi.spyOn(stage, "getBoundingClientRect").mockReturnValue({
      width: 960,
      height: 620,
      top: 0,
      left: 0,
      right: 960,
      bottom: 620,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    fireEvent.click(screen.getByTestId("code-session-more"));
    fireEvent.click(screen.getByTestId("code-open-terminal"));
    await waitFor(() =>
      expect(H.posts.some((p) => p.path === "/build/app/sessions/s1/open-terminal")).toBe(true),
    );
    const call = H.posts.find((p) => p.path === "/build/app/sessions/s1/open-terminal")!;
    expect(call.body).toEqual({ cols: 122, rows: 37 });
  });
});

/* =========================================================================
 * 3. TerminalPane one-click Adopt-to-Code button + inline busy/error state
 * ========================================================================= */
describe("TerminalPane one-click Open in Code view button", () => {
  it("isAdoptableCli matches all 6 coding CLIs and rejects plain shells", () => {
    for (const cli of ["claude", "codex", "pi", "opencode", "grok", "agy"]) {
      expect(isAdoptableCli(cli), cli).toBe(true);
    }
    for (const plain of ["", null, undefined, "pwsh", "bash", "cmd"]) {
      expect(isAdoptableCli(plain), String(plain)).toBe(false);
    }
  });

  it("shows quiet header button only for supported CLIs with onAdoptToCode, and shows inline error on failure", async () => {
    const tInfo = term("t1", "C:\\proj\\alpha");
    // Plain shell -> NO adopt button.
    const { rerender } = render(
      <TerminalPane
        info={tInfo}
        focused
        agentCli={null}
        onFocus={() => {}}
        onClose={() => {}}
        onAdoptToCode={async () => null}
      />,
    );
    expect(screen.queryByTestId("pane-adopt-code-t1")).toBeNull();

    // Supported CLI ("claude") -> quiet button appears; returning an error shows inline alert!
    let resolveAdopt!: (err: string | null) => void;
    const onAdopt = vi.fn(
      () =>
        new Promise<string | null>((res) => {
          resolveAdopt = res;
        }),
    );
    rerender(
      <TerminalPane
        info={tInfo}
        focused
        agentCli="claude"
        onFocus={() => {}}
        onClose={() => {}}
        onAdoptToCode={onAdopt}
      />,
    );
    const btn = screen.getByTestId("pane-adopt-code-t1") as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(onAdopt).toHaveBeenCalledTimes(1);
    expect(btn.disabled).toBe(true);

    await act(async () => {
      resolveAdopt("Claude Code did not exit cleanly.");
      await Promise.resolve();
    });
    expect(btn.disabled).toBe(false);
    expect(screen.getByTestId("pane-adopt-error-t1").textContent).toContain("Claude Code did not exit cleanly.");
  });
});

/* =========================================================================
 * 4. TerminalsPage: measured cols/rows, adopt wiring, guarded shortcuts
 * ========================================================================= */
describe("TerminalsPage measured cols/rows, adopt-to-Code wiring, and guarded keyboard shortcuts", () => {
  function seedTerminals() {
    H.gets = {
      "/terminals": { terminals: [term("t1", "C:\\proj\\alpha"), term("t2", "C:\\proj\\beta"), term("t3", "C:\\proj\\gamma")] },
      "/terminals/shells": { shells: [{ name: "pwsh", argv: ["pwsh"] }], default: "pwsh" },
      "/models": { models: [] },
      "/terminals/ai-clis": { clis: [] },
      "/skills": { skills: [] },
      "/terminals/activity": {
        panes: [
          { id: "t1", name: "one", agent_cli: "claude", state: "working", state_line: "", alive: true },
          { id: "t2", name: "two", agent_cli: null, state: "unknown", state_line: "", alive: true },
          { id: "t3", name: "three", agent_cli: null, state: "unknown", state_line: "", alive: true },
        ],
      },
    };
  }

  it("wires Alt+1..9, Ctrl+Tab, Ctrl+Shift+Tab, and Ctrl+Shift+T in Terminal view and guards Code view, inputs, and modals", async () => {
    seedTerminals();
    H.postReply["/terminals"] = term("t4", "C:\\proj\\alpha");
    render(<TerminalsPage />);
    await screen.findByTestId("terminal-pane-t1");

    // Stage has real dimensions -> POST /terminals receives measured cols/rows!
    const stage = screen.getByTestId("build-stage");
    vi.spyOn(stage, "getBoundingClientRect").mockReturnValue({
      width: 960,
      height: 620,
      top: 0,
      left: 0,
      right: 960,
      bottom: 620,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    // Alt+2 switches to t2; works inside xterm's helper textarea AND calls stopPropagation
    // so xterm's own keydown listener never receives leaked escape/control bytes!
    const xtermArea = screen.getByTestId("xterm-textarea-t1");
    const leaked = vi.fn();
    xtermArea.addEventListener("keydown", leaked);
    fireEvent.keyDown(xtermArea, { key: "2", altKey: true });
    expect(screen.getByTestId("rail-pane-t2").style.visibility).toBe("visible");
    expect(leaked).not.toHaveBeenCalled();

    // Ctrl+Tab cycles forward t2 -> t3; Ctrl+Shift+Tab cycles back t3 -> t2.
    fireEvent.keyDown(window, { key: "Tab", ctrlKey: true });
    expect(screen.getByTestId("rail-pane-t3").style.visibility).toBe("visible");
    fireEvent.keyDown(window, { key: "Tab", ctrlKey: true, shiftKey: true });
    expect(screen.getByTestId("rail-pane-t2").style.visibility).toBe("visible");

    // Guard 1: typing inside a normal non-xterm <input> or contenteditable must NOT switch tabs!
    const externalInput = document.createElement("input");
    document.body.appendChild(externalInput);
    fireEvent.keyDown(externalInput, { key: "1", altKey: true });
    expect(screen.getByTestId("rail-pane-t2").style.visibility).toBe("visible");
    externalInput.remove();

    const editableDiv = document.createElement("div");
    editableDiv.setAttribute("contenteditable", "plaintext-only");
    document.body.appendChild(editableDiv);
    fireEvent.keyDown(editableDiv, { key: "1", altKey: true });
    expect(screen.getByTestId("rail-pane-t2").style.visibility).toBe("visible");
    editableDiv.remove();

    // Guard 2: open dialog/modal blocks shortcuts!
    const fakeModal = document.createElement("div");
    fakeModal.setAttribute("role", "dialog");
    document.body.appendChild(fakeModal);
    fireEvent.keyDown(window, { key: "1", altKey: true });
    expect(screen.getByTestId("rail-pane-t2").style.visibility).toBe("visible");
    fireEvent.keyDown(window, { key: "T", ctrlKey: true, shiftKey: true });
    expect(H.posts.some((p) => p.path === "/terminals")).toBe(false);
    fakeModal.remove();

    // Guard 3: repeat keydown on Ctrl+Shift+T does NOT spawn terminals (and still stops propagation)!
    fireEvent.keyDown(xtermArea, { key: "T", ctrlKey: true, shiftKey: true, repeat: true });
    expect(H.posts.some((p) => p.path === "/terminals")).toBe(false);
    expect(leaked).not.toHaveBeenCalled();
    xtermArea.removeEventListener("keydown", leaked);

    // Ctrl+Shift+T creates a new terminal with measured cols/rows!
    fireEvent.keyDown(window, { key: "T", ctrlKey: true, shiftKey: true });
    await waitFor(() => expect(H.posts.some((p) => p.path === "/terminals")).toBe(true));
    const createCall = H.posts.find((p) => p.path === "/terminals")!;
    expect(createCall.body).toMatchObject({ cols: 122, rows: 37 });

    // Guard 4: in Code view, Ctrl+Shift+T must NOT create a terminal!
    fireEvent.click(screen.getByTestId("build-view-code"));
    await screen.findByTestId("stub-code-view");
    const countBefore = H.posts.filter((p) => p.path === "/terminals").length;
    fireEvent.keyDown(window, { key: "T", ctrlKey: true, shiftKey: true });
    expect(H.posts.filter((p) => p.path === "/terminals").length).toBe(countBefore);
  });

  it("adoptTerminalToCode POSTs /build/app/terminals/{tid}/adopt and opens the returned session in Build › Code", async () => {
    seedTerminals();
    H.postReply["/build/app/terminals/t1/adopt"] = {
      session: sessRaw("adopted-77"),
      handed_off: true,
    };
    render(<TerminalsPage />);
    await screen.findByTestId("terminal-pane-t1");

    fireEvent.click(screen.getByTestId("stub-adopt-t1"));
    await screen.findByTestId("stub-code-view");
    expect(H.posts.some((p) => p.path === "/build/app/terminals/t1/adopt")).toBe(true);
    expect(screen.getByTestId("stub-code-view")).toHaveAttribute("data-initial", "adopted-77");
    expect(screen.getByTestId("build-view-code")).toHaveAttribute("aria-selected", "true");
  });
});
