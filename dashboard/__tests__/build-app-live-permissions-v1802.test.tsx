/**
 * v1.802.0 — Non-clipping bounded CodeAskCard + portaled non-clipped ModeChip
 * + mid-run live permission mode switching (draining cleared asks immediately)
 * + Codex `$` cross-tool skill discovery polish.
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
    posts: [] as { path: string; body: unknown }[],
    postReply: {} as Record<string, unknown>,
    patches: [] as { path: string; body: unknown }[],
    patchReply: {} as Record<string, unknown>,
    scripts: [] as { event: string; data: Record<string, unknown> }[][],
    lastWatch: null as null | { onFrame?: (event: string, data: Record<string, unknown>) => void },
    hold: null as Promise<void> | null,
    release: null as (() => void) | null,
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "http://127.0.0.1:8787",
  ijToken: () => "",
  get: (path: string) => {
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
  patch: (path: string, body?: unknown) => {
    H.patches.push({ path, body });
    const r = H.patchReply[path];
    const val = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    if (val instanceof Error) return Promise.reject(val);
    return Promise.resolve(val ?? {});
  },
  del: () => Promise.resolve({ ok: true }),
  put: () => Promise.resolve({ ok: true }),
}));

vi.mock("@/lib/useChatStream", () => ({
  streamSSE: async function* (
    _path: string,
    _body: unknown,
    signal?: AbortSignal,
    watch?: { onFrame?: (event: string, data: Record<string, unknown>) => void },
  ) {
    H.lastWatch = watch ?? null;
    const frames = H.scripts.shift() ?? [];
    for (const f of frames) {
      if (signal?.aborted) return;
      watch?.onFrame?.(f.event, f.data);
      await Promise.resolve();
    }
    if (H.hold) await H.hold;
  },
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

import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { CodeAskCard, shouldShowApprovalDetail } from "@/components/buildCode/CodeAskCard";
import { FULL_ARM_GUARD_MS, ModeChip } from "@/components/buildCode/ModeChip";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { slashPoolForTrigger } from "@/components/buildCode/useToolCommands";
import { appliedNow, decodeCodingTools, resolvedAsksCount, type CodingTool, type OpenAsk } from "@/lib/buildApp";
import { nextMode } from "@/lib/buildAppHistory";

const ANTIGRAVITY_MODES = [
  { id: "own", label: "Its own rules", dangerous: false, about: "Uses Antigravity's default permission prompts." },
  { id: "edits", label: "Auto edits", dangerous: false, about: "Allows file edits in this folder without asking." },
  { id: "plan", label: "Plan", dangerous: false, about: "Researches and plans without editing files." },
  { id: "full", label: "Full access", dangerous: true, about: "Runs everything without asking." },
];

const ANTIGRAVITY = {
  id: "antigravity",
  label: "Antigravity",
  installed: true,
  own_sign_in: true,
  signed_in: true,
  version: "1.6.1",
  modes: ANTIGRAVITY_MODES,
  hidden_modes: [{ id: "auto", label: "Auto", reason: "Not available on Windows in this Antigravity version." }],
  models: [{ id: "", label: "Antigravity's default" }],
  efforts: [],
  accounts: [],
  commands: [],
};

const CODEX = {
  id: "codex",
  label: "Codex",
  installed: true,
  signed_in: true,
  version: "0.157.0",
  modes: [
    { id: "ask", label: "Ask first", dangerous: false },
    { id: "plan", label: "Plan", dangerous: false },
    { id: "full", label: "Full access", dangerous: true },
  ],
  hidden_modes: [],
  models: [{ id: "", label: "Codex's default" }],
  efforts: [],
  accounts: [],
  commands: [{ name: "compact", description: "Summarize the conversation" }],
};

const sess = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  harness: "antigravity",
  folder: "C:\\work\\shop",
  title: `Session ${id}`,
  account: "",
  model: "",
  effort: "",
  mode: "own",
  harness_session_id: "",
  created_at: "2026-12-24T09:00:00Z",
  updated_at: "2026-12-24T09:00:00Z",
  archived_at: null,
  last_error: "",
  ...over,
});

function multilinePsCommand(lines = 50): string {
  return Array.from({ length: lines }, (_, i) => `$line${i + 1} = Get-Content -Path "src/file_${i + 1}.css"`).join("\n");
}

beforeEach(() => {
  H.gets = {
    "/build/app/harnesses": { harnesses: [ANTIGRAVITY, CODEX] },
    "/build/app/sessions": { sessions: [], work_root: "C:\\Users\\me\\Documents\\Iron Jarvis" },
    "/editor/options": { editors: [], preferred: "" },
  };
  H.posts = [];
  H.postReply = {};
  H.patches = [];
  H.patchReply = {};
  H.scripts = [];
  H.lastWatch = null;
  H.hold = null;
  H.release = null;
  window.localStorage.clear();
});

afterEach(() => {
  H.release?.();
  cleanup();
});

/* ===================================================== 1. Bounded CodeAskCard + Detail Dedupe */

describe("CodeAskCard bounded 3-zone layout & detail dedupe", () => {
  it("deduplicates command/title echoes in ask.detail while keeping distinct notes", () => {
    const cmd = multilinePsCommand(50);
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run command",
        command: cmd,
        detail: cmd,
      }),
    ).toBe(false);

    // Normalized whitespace match (newlines vs spaces) and "Run <command>" prefix
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run command",
        command: "Get-Content a.css\nWrite-Output $x",
        detail: "Run Get-Content a.css   Write-Output $x",
      }),
    ).toBe(false);

    // Clipped duplicate detail (>1500 chars cut with "…" or "...") is also suppressed
    const hugeCmd = Array.from({ length: 45 }, (_, i) => `Get-Content -Path "src/components/module_${i + 1}.tsx"`).join("; ");
    expect(hugeCmd.length).toBeGreaterThan(1600);
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run command",
        command: hugeCmd,
        detail: `${hugeCmd.slice(0, 1499)}…`,
      }),
    ).toBe(false);
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run command",
        command: hugeCmd,
        detail: `Run ${hugeCmd.slice(0, 1490)}...`,
      }),
    ).toBe(false);
    // Distinct note ending in ellipsis is still shown
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run command",
        command: hugeCmd,
        detail: "Updates generated bundles and caches…",
      }),
    ).toBe(true);

    // Distinct helpful detail on a command card is preserved
    expect(
      shouldShowApprovalDetail({
        kind: "command",
        title: "Run PowerShell",
        command: "Get-ChildItem",
        detail: "Allow similar commands always allows PowerShell(Get-ChildItem *)",
      }),
    ).toBe(true);

    // Non-command card repeating title is suppressed; distinct detail is kept
    expect(
      shouldShowApprovalDetail({
        kind: "edit",
        title: "Edit app.tsx",
        command: "",
        detail: "Edit app.tsx",
      }),
    ).toBe(false);
    expect(
      shouldShowApprovalDetail({
        kind: "edit",
        title: "Edit app.tsx",
        command: "",
        detail: "Adds sticky action footer",
      }),
    ).toBe(true);
  });

  it("renders a 50-line multiline command in a bounded 3-zone flex column with pinned footer buttons and deduped detail", async () => {
    const longCmd = multilinePsCommand(50);
    const ask1 = {
      type: "approval",
      at: "2026-12-24T10:00:00Z",
      turn: "t1",
      request_id: "ask-tall-1",
      kind: "command",
      title: `Run ${longCmd.slice(0, 180)}`,
      detail: longCmd, // Duplicate of command — must not render twice!
      command: longCmd,
      can_session: true,
      can_all_commands: true,
      once_only: false,
    };
    const ask2 = {
      ...ask1,
      request_id: "ask-tall-2",
      command: "echo second",
      detail: "echo second",
    };

    const evs = [{ type: "user", at: "x", text: "run /swarm", turn: "t1" }, ask1, ask2];
    H.gets["/build/app/sessions"] = { sessions: [sess("ag1")] };
    H.gets["/build/app/sessions/ag1"] = {
      session: sess("ag1"),
      events: evs,
      running: "t1",
      pending: [ask1, ask2],
    };
    H.scripts = [evs.map((e) => ({ event: String(e.type), data: e }))];
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });

    render(<BuildCodeView initialSession="ag1" onOpenedTerminal={() => {}} />);
    const card = await screen.findByTestId("code-ask");

    // Card is a bounded 3-zone flex column
    expect(card.className).toContain("flex");
    expect(card.className).toContain("max-h-[min(58vh,460px)]");
    expect(card.className).toContain("flex-col");
    expect(card.className).toContain("overflow-hidden");

    // Zone 1: shrink-0 header with counter, Stop, and 2-line clamped heading
    const header = within(card).getByTestId("code-ask-header");
    expect(header.className).toContain("shrink-0");
    expect(within(header).getByTestId("code-ask-count").textContent).toBe("1 of 2");
    expect(within(header).getByTestId("code-ask-stop")).toBeInTheDocument();
    expect(header.querySelector(".line-clamp-2")).toBeTruthy();

    // Zone 2: scrollable body with capped command and NO duplicate detail block
    const body = within(card).getByTestId("code-ask-body");
    expect(body.className).toContain("min-h-0");
    expect(body.className).toContain("flex-1");
    expect(body.className).toContain("overflow-y-auto");
    expect(within(body).getByTestId("code-ask-command").className).toContain("max-h-40");
    expect(within(body).queryByTestId("code-ask-detail")).toBeNull();

    // Zone 3: shrink-0 sticky action footer with border-t and all action buttons
    const footer = within(card).getByTestId("code-ask-footer");
    expect(footer.className).toContain("shrink-0");
    expect(footer.className).toContain("border-t");
    expect(within(footer).getByTestId("code-ask-allow")).toBeInTheDocument();
    expect(within(footer).getByTestId("code-ask-allow-commands")).toBeInTheDocument();
    expect(within(footer).getByTestId("code-ask-allow-session")).toBeInTheDocument();
    expect(within(footer).getByTestId("code-ask-deny")).toBeInTheDocument();
    expect(within(footer).getByTestId("code-ask-keys")).toBeInTheDocument();

    // Bounded asking dock + always-visible shrink-0 ModeChip row
    const dock = screen.getByTestId("code-dock");
    expect(dock.getAttribute("data-asking")).toBe("true");
    expect(dock.className).toContain("max-h-[75%]");
    expect(dock.className).toContain("flex-col");
    const modeRow = screen.getByTestId("code-ask-mode-row");
    expect(modeRow.className).toContain("shrink-0");
    expect(within(modeRow).getByTestId("code-ask-mode-button")).toBeVisible();
  });

  it("caps non-duplicate ask.detail and bounds multi-question cards with sticky Send/Skip footer", () => {
    const distinctAsk: OpenAsk = {
      type: "approval",
      at: "x",
      requestId: "r-det",
      kind: "command",
      title: "Run build",
      detail: "This command updates local build artifacts.",
      command: "pnpm build",
      path: "",
      diff: "",
      canSession: false,
      onceOnly: false,
      tool: "Shell",
      canAllCommands: false,
      plan: "",
      onceReason: "",
    };
    render(
      <CodeAskCard
        asks={[distinctAsk]}
        toolName="Antigravity"
        dangerousMode={false}
        onAnswer={async () => {}}
      />,
    );
    const det = screen.getByTestId("code-ask-detail");
    expect(det.className).toContain("max-h-36");
    expect(det.className).toContain("overflow-auto");
    cleanup();

    const multiQuestion: OpenAsk = {
      type: "question",
      at: "x",
      requestId: "q-1",
      questions: Array.from({ length: 4 }, (_, i) => ({
        question: `Question ${i + 1}?`,
        header: `Q${i + 1}`,
        options: [
          { label: `Opt A${i + 1}`, description: "First" },
          { label: `Opt B${i + 1}`, description: "Second" },
        ],
        multi: false,
        freeText: true,
      })),
    };
    render(
      <CodeAskCard
        asks={[multiQuestion]}
        toolName="Antigravity"
        dangerousMode={false}
        onAnswer={async () => {}}
      />,
    );
    expect(screen.getByTestId("code-ask-body").className).toContain("overflow-y-auto");
    const qFooter = screen.getByTestId("code-ask-footer");
    expect(qFooter.className).toContain("shrink-0");
    expect(within(qFooter).getByTestId("code-ask-send")).toBeInTheDocument();
    expect(within(qFooter).getByTestId("code-ask-skip")).toBeInTheDocument();
  });
});

/* ===================================================== 2. Portaled ModeChip + Mid-Run Live Switching */

describe("Portaled non-clipped ModeChip & mid-run live ask draining", () => {
  it("portals ModeChip menu to document.body outside overflow-hidden ancestors and preserves two-press Full access guard", () => {
    vi.useFakeTimers();
    try {
      const tool: CodingTool = decodeCodingTools({ harnesses: [ANTIGRAVITY] })[0];
      const onChange = vi.fn();
      const { container } = render(
        <div data-testid="clipped-ancestor" className="overflow-hidden">
          <ModeChip tool={tool} value="own" testId="code-ask-mode" onChange={onChange} />
        </div>,
      );

      fireEvent.click(screen.getByTestId("code-ask-mode-button"));
      const menu = screen.getByTestId("code-ask-mode-menu");
      // Portaled directly under document.body (never clipped by overflow-hidden ancestor)
      expect(menu.parentElement).toBe(document.body);
      expect(container.contains(menu)).toBe(false);
      expect(menu.className).toContain("fixed");
      expect(menu.className).toContain("z-50");
      expect(menu.className).toContain("overflow-y-auto");

      // Mandatory two-press Full access guard still holds
      const fullBtn = screen.getByTestId("code-ask-mode-option-full");
      fireEvent.click(fullBtn);
      expect(onChange).not.toHaveBeenCalled();
      expect(fullBtn.getAttribute("data-armed")).toBe("true");
      // Immediate second click inside FULL_ARM_GUARD_MS is ignored
      fireEvent.click(fullBtn);
      expect(onChange).not.toHaveBeenCalled();

      // Deliberate click after guard succeeds with confirm: true
      act(() => {
        vi.advanceTimersByTime(FULL_ARM_GUARD_MS + 25);
      });
      fireEvent.click(fullBtn);
      expect(onChange).toHaveBeenCalledWith("full", true);
      expect(screen.queryByTestId("code-ask-mode-menu")).toBeNull();

      // Shift+Tab never steps into Full access
      let cur = "own";
      for (let i = 0; i < 6; i++) {
        cur = nextMode(tool, cur) ?? cur;
        expect(cur).not.toBe("full");
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("mid-run mode upgrade returning applied.mode='now' + resolved_asks>0 immediately clears waiting cards without flicker", async () => {
    expect(appliedNow({ applied: { mode: "now" } }, "mode")).toBe(true);
    expect(appliedNow({ applied: { mode: "next" } }, "mode")).toBe(false);
    expect(resolvedAsksCount({ resolved_asks: 2 })).toBe(2);
    expect(resolvedAsksCount({})).toBe(0);

    let drained = false;
    const ask1 = {
      type: "approval",
      at: "x",
      turn: "t1",
      request_id: "ask-1",
      kind: "command",
      title: "Run cmd 1",
      command: "echo 1",
      can_session: false,
      can_all_commands: true,
      once_only: false,
    };
    const ask2 = {
      type: "approval",
      at: "x",
      turn: "t1",
      request_id: "ask-2",
      kind: "command",
      title: "Run cmd 2",
      command: "echo 2",
      can_session: false,
      can_all_commands: true,
      once_only: false,
    };

    const openEvs = [{ type: "user", at: "x", text: "go", turn: "t1" }, ask1, ask2];
    H.gets["/build/app/sessions"] = { sessions: [sess("ag2")] };
    H.gets["/build/app/sessions/ag2"] = () => ({
      session: sess("ag2", drained ? { mode: "full" } : { mode: "own" }),
      events: drained
        ? [
            ...openEvs,
            { type: "resolved", at: "y", request_id: "ask-1", decision: "allow", turn: "t1" },
            { type: "resolved", at: "y", request_id: "ask-2", decision: "allow", turn: "t1" },
          ]
        : openEvs,
      running: "t1",
      pending: drained ? [] : [ask1, ask2],
    });
    H.scripts = [openEvs.map((e) => ({ event: String(e.type), data: e }))];
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });
    H.patchReply["/build/app/sessions/ag2"] = () => {
      drained = true;
      return {
        session: sess("ag2", { mode: "full" }),
        applied: { mode: "now" },
        resolved_asks: 2,
      };
    };

    render(<BuildCodeView initialSession="ag2" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-ask");
    expect(screen.getByTestId("code-ask-count").textContent).toBe("1 of 2");

    // Open portaled ModeChip while asking and arm + confirm Full access
    fireEvent.click(screen.getByTestId("code-ask-mode-button"));
    const fullOpt = await screen.findByTestId("code-ask-mode-option-full");
    fireEvent.click(fullOpt);
    await act(() => new Promise((r) => setTimeout(r, FULL_ARM_GUARD_MS + 30)));
    fireEvent.click(fullOpt);

    await waitFor(() =>
      expect(H.patches.find((p) => p.path === "/build/app/sessions/ag2")?.body).toEqual({
        mode: "full",
        confirm: true,
      }),
    );
    // Both waiting cards clear immediately and mode updates to Full access
    await waitFor(() => expect(screen.queryByTestId("code-ask")).toBeNull());
    expect(screen.getByTestId("code-mode-chip-button").textContent).toContain("Full access");
  });

  it("mid-run downgrade returning applied.mode='next' shows honest next-message notice without dropping open ask", async () => {
    const ask1 = {
      type: "approval",
      at: "x",
      turn: "t1",
      request_id: "ask-stay",
      kind: "command",
      title: "Run cmd",
      command: "echo stay",
      can_session: false,
      can_all_commands: false,
      once_only: false,
    };
    const evs3 = [{ type: "user", at: "x", text: "go", turn: "t1" }, ask1];
    H.gets["/build/app/sessions"] = { sessions: [sess("ag3", { mode: "full" })] };
    H.gets["/build/app/sessions/ag3"] = {
      session: sess("ag3", { mode: "full" }),
      events: evs3,
      running: "t1",
      pending: [ask1],
    };
    H.scripts = [evs3.map((e) => ({ event: String(e.type), data: e }))];
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });
    H.patchReply["/build/app/sessions/ag3"] = {
      session: sess("ag3", { mode: "own" }),
      applied: { mode: "next" },
    };

    render(<BuildCodeView initialSession="ag3" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-ask");
    fireEvent.click(screen.getByTestId("code-ask-mode-button"));
    fireEvent.click(await screen.findByTestId("code-ask-mode-option-own"));

    await waitFor(() =>
      expect(screen.getByTestId("code-info").textContent).toBe("The mode applies from your next message."),
    );
    expect(screen.getByTestId("code-ask")).toBeInTheDocument();
  });

  it("closes portaled ModeChip menu when CodeComposer hides on incoming ask, when Build parks (active={false}), or when disabled", async () => {
    const tool: CodingTool = decodeCodingTools({ harnesses: [ANTIGRAVITY] })[0];
    // 1) Direct disabled & active={false} transitions close portaled menu immediately
    const chipView = render(<ModeChip tool={tool} value="own" active disabled={false} onChange={() => {}} />);
    fireEvent.click(screen.getByTestId("code-mode-chip-button"));
    expect(screen.getByTestId("code-mode-chip-menu")).toBeInTheDocument();
    chipView.rerender(<ModeChip tool={tool} value="own" active={false} disabled={false} onChange={() => {}} />);
    expect(screen.queryByTestId("code-mode-chip-menu")).toBeNull();
    chipView.rerender(<ModeChip tool={tool} value="own" active disabled={false} onChange={() => {}} />);
    fireEvent.click(screen.getByTestId("code-mode-chip-button"));
    expect(screen.getByTestId("code-mode-chip-menu")).toBeInTheDocument();
    chipView.rerender(<ModeChip tool={tool} value="own" active disabled onChange={() => {}} />);
    expect(screen.queryByTestId("code-mode-chip-menu")).toBeNull();
    cleanup();

    // 2) Live BuildCodeView: opening CodeComposer's ModeChip while running, then an approval card arrives (asking -> true)
    const startEvs = [{ type: "user", at: "x", text: "run /swarm", turn: "t1" }];
    H.gets["/build/app/sessions"] = { sessions: [sess("ag4")] };
    H.gets["/build/app/sessions/ag4"] = {
      session: sess("ag4"),
      events: startEvs,
      running: "t1",
      pending: [],
    };
    H.scripts = [startEvs.map((e) => ({ event: String(e.type), data: e }))];
    H.hold = new Promise<void>((res) => {
      H.release = res;
    });

    const view = render(<BuildCodeView active initialSession="ag4" onOpenedTerminal={() => {}} />);
    await screen.findByTestId("code-working");
    fireEvent.click(screen.getByTestId("code-mode-chip-button"));
    expect(screen.getByTestId("code-mode-chip-menu")).toBeInTheDocument();

    // An approval card arrives on the stream -> CodeComposer hides -> composer's portaled ModeChip closes!
    await act(async () => {
      H.lastWatch?.onFrame?.("approval", {
        type: "approval",
        at: "y",
        turn: "t1",
        request_id: "ask-pop",
        kind: "command",
        title: "Run check",
        command: "echo hi",
        can_session: false,
        can_all_commands: false,
        once_only: false,
      });
    });
    await screen.findByTestId("code-ask");
    expect(screen.queryByTestId("code-mode-chip-menu")).toBeNull();

    // Open code-ask-mode menu, then park BuildCodeView (active={false}) -> menu closes immediately
    fireEvent.click(screen.getByTestId("code-ask-mode-button"));
    expect(screen.getByTestId("code-ask-mode-menu")).toBeInTheDocument();
    view.rerender(<BuildCodeView active={false} initialSession="ag4" onOpenedTerminal={() => {}} />);
    expect(screen.queryByTestId("code-ask-mode-menu")).toBeNull();
  });

  it("CodeAskCard ignores window approval/deny shortcuts while a portaled ModeChip menu (role='menu') is open", () => {
    const tool: CodingTool = decodeCodingTools({ harnesses: [ANTIGRAVITY] })[0];
    const onAnswer = vi.fn(async () => {});
    const ask: OpenAsk = {
      type: "approval",
      at: "x",
      requestId: "ask-guard",
      kind: "command",
      title: "Run check",
      detail: "",
      command: "echo hi",
      path: "",
      diff: "",
      canSession: true,
      onceOnly: false,
      tool: "Shell",
      canAllCommands: true,
      plan: "",
      onceReason: "",
    };

    render(
      <>
        <CodeAskCard
          asks={[ask]}
          toolName="Antigravity"
          dangerousMode={false}
          onAnswer={onAnswer}
          armDelayMs={0}
        />
        <ModeChip tool={tool} value="own" testId="code-ask-mode" onChange={() => {}} />
      </>,
    );

    // Open ModeChip menu (renders role="menu" in document.body) and move focus to body
    fireEvent.click(screen.getByTestId("code-ask-mode-button"));
    expect(screen.getByTestId("code-ask-mode-menu")).toBeInTheDocument();
    (document.activeElement as HTMLElement | null)?.blur();

    // Window keydown shortcuts must NOT approve or deny behind the open menu
    for (const key of ["y", "1", "2", "3", "4", "n", "Enter"]) {
      fireEvent.keyDown(window, { key });
    }
    expect(onAnswer).not.toHaveBeenCalled();

    // Close menu -> shortcuts work again
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("code-ask-mode-menu")).toBeNull();
    (document.activeElement as HTMLElement | null)?.blur();
    fireEvent.keyDown(window, { key: "y" });
    expect(onAnswer).toHaveBeenCalledTimes(1);
    expect(onAnswer).toHaveBeenCalledWith(ask, { decision: "allow" });
  });
});

/* ===================================================== 3. Codex `$` Cross-Tool Skills */

describe("Codex `$` shows Codex `$` skills first followed by cross-tool skills", () => {
  it("slashPoolForTrigger orders Codex $ skills first, then other skills, and excludes non-skill commands", () => {
    const cmds = [
      { name: "compact", description: "Compact" },
      { name: "research", description: "Builtin research", source: "skill" as const, origin: "builtin" },
      { name: "review-pr", description: "Codex review", source: "skill" as const, origin: "codex", prefix: "$" as const },
      { name: "pixio-skill", description: "Pixio", source: "skill" as const, origin: "claude-code" },
    ];
    expect(slashPoolForTrigger(cmds, undefined).map((c) => c.name)).toEqual([
      "compact",
      "research",
      "review-pr",
      "pixio-skill",
    ]);
    expect(slashPoolForTrigger(cmds, "$").map((c) => c.name)).toEqual([
      "review-pr",
      "research",
      "pixio-skill",
    ]);
  });

  it("StartComposer and CodeComposer surface Codex $ skills first + cross-tool skills on `$`", async () => {
    const skillsPayload = {
      skills: [
        { name: "research", description: "Deep research", source: "skill", origin: "builtin", prefix: "/" },
        { name: "review-pr", description: "Review PR", source: "skill", origin: "codex", prefix: "$" },
        { name: "pixio-skill", description: "Make images", source: "skill", origin: "claude-code", prefix: "/" },
      ],
    };
    H.gets["/build/app/commands?harness=codex"] = {
      commands: [{ name: "compact", description: "Compact" }],
      reading: false,
    };
    H.gets["/build/app/skills?harness=codex"] = skillsPayload;

    // 1) StartComposer
    render(
      <StartComposer
        tools={decodeCodingTools({ harnesses: [CODEX] })}
        toolsError={null}
        onStarted={() => {}}
      />,
    );
    await waitFor(() => expect(screen.getByTestId("code-start-tool").textContent).toContain("Codex"));
    const startBox = screen.getByTestId("code-start-box") as HTMLTextAreaElement;
    fireEvent.change(startBox, { target: { value: "please $", selectionStart: 8 } });
    const startMenu = await screen.findByTestId("code-start-slash-menu");
    await waitFor(() => expect(within(startMenu).getAllByRole("option")).toHaveLength(3));
    expect(within(startMenu).getAllByRole("option").map((el) => el.getAttribute("data-testid"))).toEqual([
      "code-start-command-review-pr",
      "code-start-command-research",
      "code-start-command-pixio-skill",
    ]);
    // Picking a cross-tool skill typed via `$` splices its `/` prefix cleanly
    fireEvent.click(within(startMenu).getByTestId("code-start-command-research"));
    expect(startBox.value).toBe("please /research ");
    cleanup();

    // 2) CodeComposer
    const folder = "C:\\work\\shop";
    H.gets["/build/app/sessions"] = { sessions: [sess("cx1", { harness: "codex", mode: "ask", folder })] };
    H.gets["/build/app/sessions/cx1"] = {
      session: sess("cx1", { harness: "codex", mode: "ask", folder }),
      events: [],
      running: false,
      pending: [],
      commands: [{ name: "compact", description: "Compact" }],
    };
    H.gets["/build/app/sessions/cx1/commands"] = {
      commands: [{ name: "compact", description: "Compact" }],
      reading: false,
    };
    H.gets[`/build/app/skills?harness=codex&folder=${encodeURIComponent(folder)}`] = skillsPayload;

    render(<BuildCodeView initialSession="cx1" onOpenedTerminal={() => {}} />);
    const codeBox = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;
    fireEvent.change(codeBox, { target: { value: "use $", selectionStart: 5 } });
    const codeMenu = await screen.findByTestId("code-slash-menu");
    await waitFor(() => expect(within(codeMenu).getAllByRole("option")).toHaveLength(3));
    expect(within(codeMenu).getAllByRole("option").map((el) => el.getAttribute("data-testid"))).toEqual([
      "code-command-review-pr",
      "code-command-research",
      "code-command-pixio-skill",
    ]);
    fireEvent.click(within(codeMenu).getByTestId("code-command-pixio-skill"));
    expect(codeBox.value).toBe("use /pixio-skill ");
  });
});
