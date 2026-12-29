/**
 * Cycle 16 Track 16D (`doer-c16-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 15 verified Track 16D findings (`C16-D1`..`C16-D15`) using real React
 * components, real hooks, real `lib/api.ts` over stubbed `fetch`, real `DaemonEpochContext`,
 * real keyboard/pointer/visibility/IME events, plus focused source pins:
 *   1.  C16-D1  (P0): `DockAsk` scrollTop reset + focusable scrollable body (`tabIndex={0}`),
 *       `CloudAskCard` + `answerCloudAsk` synchronous double-submit lock, `redirectAfterDeny`
 *       `convGenRef` snapshot & `ApprovalCard` unmount `onAnswered` guard, `ApprovalPreview`
 *       `key={approval.id}` + prop-change reset + bounded expanded non-nested `ArgLine`,
 *       and `dockKeyAction` legacy IME `keyCode === 229` guard.
 *   2.  C16-D2  (P0): `PluginsExtras` synchronous `keysBusyRef` / Revoke `ConfirmButton`
 *       disabled / `mintedSecret` unmount & collapse leak guard, per-tool `testingToolsRef`,
 *       synchronous locks on Reload/Starter/Scaffold/Passthrough, `loadPassthrough` cold-start
 *       `useDaemonEpoch()` recovery, and tracked/cleared copy timers.
 *   3.  C16-D3  (P0): `Markdown` `RemoteMediaGate` `src`-scoped permission (blocks SSRF reuse
 *       even across A->B and A->B->A) and `TableCopyButton` post-unmount timer guard.
 *   4.  C16-D4  (P0): `HarnessComposerMenus` `RewindList` Render-1 thread-switch clear, error
 *       clear on success, `useDaemonEpoch()` auto-recovery, `.btn-sm` Retry button;
 *       `RewindControl` unmount guard.
 *   5.  C16-D5  (P0): `BuildCodeView` `steer` synchronous `steeringRef` + cross-session/unmount
 *       guard, `CodeComposer` Ctrl+Enter `!steering` gate + `changedFiles` reset & epoch,
 *       `CodeConversation` `ToolStep.expand` `readingRef` + `mountedRef`.
 *   6.  C16-D6  (P1): `ProjectTasks` `cancelRun` `cancellingRef` + cross-project isolation,
 *       complete `[projectId]` reset (both branches), and `taskArtifacts`/`deliverable`
 *       `useDaemonEpoch()` cold-start recovery (no permanent `[]` lockout).
 *   7.  C16-D7  (P1): `UpdatePill` `applyingRef` + `mountedRef` + live push precedence over
 *       stale `getState()` + sync bridge `try/catch`; `TitleBar` caught IPC rejections.
 *   8.  C16-D8  (P1): Cold-start `useDaemonEpoch()` recovery across `PlanChecklist`
 *       (`useLivePlan`), `ReplyChanges`, `useProjectFilesState` (`atMenuFiles`), and
 *       `chat/page.tsx` `homeReadiness` (+ `alive` unmount guard).
 *   9.  C16-D9  (P1): `useOpenAIKeySaved` `useDaemonEpoch()` + monotonic `seqRef` focus race,
 *       `YouPage` `/memory/overview` epoch recovery, `ImportFromAI` `/memory/import/prompt`
 *       epoch recovery + Preview/Import mutual exclusion.
 *  10.  C16-D10 (P1): `DraftCard` `subjectTimerRef` + `mountedRef` + `mailed` reset on
 *       `[text, subject]`, `ReplyCopy` unmount guard, `DemoConnectChoice` scroll timer cleanup.
 *  11.  C16-D11 (P1): `useOpenTerminal` unmount & folder-switch navigation guard,
 *       `ContinueStrip`/`ResumeFailedStrip` unmount `onOpened` guard & `paneId` reset,
 *       `JarvisBrowserCard` `act()` `aliveRef` guard, `ModelMenu` `cliUpdateBusyRef` +
 *       `mountedRef`, `OnboardingWelcome` guarded `localStorage` + `pressingRef`,
 *       `terminals/page.tsx` guarded `localStorage`.
 *  12.  C16-D12 (P1): `RunningNow` `night.reload()` on SSE edges; `StatusOverview` and
 *       `useLiveGoals` (`GoalsStrip`) hidden-tab reload deferral + visibility flush.
 *  13.  C16-D13 (P2): `PaneEdge` inline `width` cleanup on `lostpointercapture` & unmount;
 *       `MissionOutput` `MissionApproval` epoch + `session` reset and `stop`/`act` unmount guard.
 *  14.  C16-D14 (P2): IME composition (`isComposing || keyCode === 229`) + `defaultPrevented`
 *       Escape guard sweep across all 7 surfaces (`SidebarDock`, `useMenuClose`, `AppSidebar`,
 *       `HarnessAccounts`, `MemoryGraph`, `ProjectDrawer`, `PaneRail`).
 *  15.  C16-D15 (P2): `AskUserCard` WAI-ARIA roving `tabIndex` + Arrow/Home/End radiogroup
 *       navigation + unmount guard, `SamplingCard` unmount guard, and `role="alert"` on all 5
 *       dynamic inline error sites.
 */
import React, { useRef, useState } from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

const mockDaemonState = vi.hoisted(() => ({
  health: null as Record<string, unknown> | null,
  online: true,
  checking: false,
  connected: true,
  provided: true,
  refresh: vi.fn(),
  epoch: 0,
}));

const mockEventsState = vi.hoisted(() => ({
  events: [] as Array<{ id?: string; type: string; ts?: string; payload?: Record<string, unknown> }>,
  connected: true,
}));

const copyPlainMock = vi.hoisted(() => vi.fn<() => Promise<"copied" | "unavailable">>());
const reloadMapMock = vi.hoisted(() => vi.fn());
const reloadGoalsMock = vi.hoisted(() => vi.fn());
const runningReloads = vi.hoisted(() => ({
  sessions: vi.fn(),
  replies: vi.fn(),
  flows: vi.fn(),
  media: vi.fn(),
  night: vi.fn(),
}));
const useApiOverride = vi.hoisted(() => ({
  enabled: false,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  usePathname: () => "/settings",
  useSearchParams: () => new URLSearchParams(),
  useParams: () => ({}),
}));

vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string;
    children?: React.ReactNode;
    [k: string]: unknown;
  }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

vi.mock("framer-motion", async () => {
  const { createElement, Fragment } = await import("react");
  const MOTION_ONLY = new Set([
    "initial",
    "animate",
    "exit",
    "transition",
    "variants",
    "layout",
    "layoutId",
    "whileHover",
    "whileTap",
    "whileFocus",
    "drag",
  ]);
  const tagCache = new Map<string, (props: Record<string, unknown>) => unknown>();
  const tagFor = (tag: string) => {
    let comp = tagCache.get(tag);
    if (!comp) {
      comp = (props: Record<string, unknown>) => {
        const rest: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(props)) if (!MOTION_ONLY.has(k)) rest[k] = v;
        return createElement(tag, rest);
      };
      tagCache.set(tag, comp);
    }
    return comp;
  };
  return {
    get m() {
      return (this as unknown as { motion: unknown }).motion;
    },
    AnimatePresence: ({ children }: { children?: unknown }) =>
      createElement(Fragment, null, children as never),
    motion: new Proxy({} as Record<string, unknown>, {
      get: (_t, tag) => tagFor(String(tag)),
    }),
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => mockDaemonState,
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({
    events: mockEventsState.events,
    connected: mockEventsState.connected,
  }),
}));

vi.mock("@/components/settings/MaintenanceTools", () => ({
  copyPlain: (...args: unknown[]) => copyPlainMock(...(args as [])),
}));

vi.mock("@/lib/useApi", async (orig) => {
  const real = await orig<typeof import("@/lib/useApi")>();
  return {
    ...real,
    useApi: (path: string | null, ...rest: unknown[]) => {
      if (useApiOverride.enabled && path === "/goals") {
        return { data: { goals: [] }, error: null, loading: false, reload: reloadGoalsMock };
      }
      if (useApiOverride.enabled && path === "/onboarding") {
        return { data: null, error: null, loading: false, reload: vi.fn() };
      }
      return (real.useApi as (...a: unknown[]) => unknown)(path, ...rest);
    },
    usePolledApi: (path: string | null, ...rest: unknown[]) => {
      if (useApiOverride.enabled && typeof path === "string") {
        if (path.startsWith("/ui/system-map")) {
          return { data: null, error: null, loading: false, reload: reloadMapMock };
        }
        if (path.includes("/sessions")) {
          return { data: { sessions: [] }, error: null, loading: false, reload: runningReloads.sessions };
        }
        if (path.includes("/build/replies")) {
          return { data: { replies: [] }, error: null, loading: false, reload: runningReloads.replies };
        }
        if (path.includes("/workflows/runs")) {
          return { data: { runs: [] }, error: null, loading: false, reload: runningReloads.flows };
        }
        if (path.includes("/creative/jobs")) {
          return { data: { jobs: [] }, error: null, loading: false, reload: runningReloads.media };
        }
        if (path.includes("/build/night")) {
          return { data: { tasks: [] }, error: null, loading: false, reload: runningReloads.night };
        }
      }
      return (real.usePolledApi as (...a: unknown[]) => unknown)(path, ...rest);
    },
  };
});

import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { setIjToken } from "@/lib/api";
import { DockAsk } from "@/components/chat/DockAsk";
import { collectDockAsks, dockKeyAction, type DockAskItem } from "@/lib/dockAsk";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { ApprovalPreview } from "@/components/chat/ApprovalPreview";
import { PluginsExtras } from "@/components/plugins/PluginsExtras";
import { CUSTOM_TOOLS_RELOADED_EVENT } from "@/lib/v1806Client";
import { MarkdownMedia, Markdown } from "@/components/Markdown";
import { RewindList } from "@/components/harness/HarnessComposerMenus";
import { RewindControl } from "@/components/harness/RewindControl";
import { CodeConversation } from "@/components/buildCode/CodeConversation";
import { ProjectTasks } from "@/components/project/ProjectTasks";
import { UpdatePill, type UpdatePillState } from "@/components/UpdatePill";
import { TitleBar } from "@/components/TitleBar";
import { useLivePlan } from "@/components/chat/PlanChecklist";
import { ReplyChanges } from "@/components/chat/ReplyChanges";
import { forgetReplyChanges } from "@/lib/turnChanges";
import { useProjectFilesState } from "@/lib/atMenuFiles";
import { useOpenAIKeySaved } from "@/lib/cloudVoiceOffer";
import YouPage from "@/components/settings/pages/YouPage";
import { ImportFromAI } from "@/components/memory/ImportFromAI";
import { DraftCard } from "@/components/chat/DraftCard";
import { ReplyCopy } from "@/components/chat/ReplyCopy";
import { DemoConnectChoice } from "@/components/chat/DemoConnectChoice";
import { OPEN_CONNECT_EVENT } from "@/lib/demoExit";
import { useOpenTerminal } from "@/components/chat/ProjectPanelParts";
import { PaneContinue, ResumeFailedStrip, resetContinueMemory } from "@/components/terminal/ContinueStrip";
import { JarvisBrowserCard } from "@/components/browser/JarvisBrowserCard";
import { OnboardingWelcome } from "@/components/OnboardingWelcome";
import { RunningNow } from "@/components/RunningNow";
import StatusOverview from "@/components/overview/StatusOverview";
import { useLiveGoals } from "@/components/GoalsStrip";
import { PaneEdge } from "@/components/PaneEdge";
import { MissionOutput } from "@/components/agents/mission/MissionOutput";
import { RoomTranscript } from "@/components/agents/mission/RoomTranscript";
import type { MissionLiveStore } from "@/lib/useMission";
import { useMenuClose } from "@/components/buildCode/useMenuClose";
import { SidebarDock } from "@/components/SidebarDock";
import { useDockPart, toggleDock, closeDock, resetDock } from "@/lib/sidebarDock";
import { AccountChip } from "@/components/harness/HarnessAccounts";
import { ProjectDrawer } from "@/components/chat/ProjectDrawer";
import { AskUserCard } from "@/components/chat/AskUserCard";
import { SamplingCard } from "@/components/chat/SamplingCard";
import { Wrench } from "lucide-react";

/* ------------------------------ helpers ------------------------------------ */

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T = Response>() {
  let resolve!: (v: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function readDashboardSource(rel: string): string {
  return readFileSync(resolve(__dirname, "..", rel), "utf8").replace(/\r\n/g, "\n");
}

function setDocumentHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", {
    configurable: true,
    get: () => hidden,
  });
}

const origFetch = globalThis.fetch;
const origIntersectionObserver = globalThis.IntersectionObserver;

beforeEach(() => {
  mockDaemonState.health = null;
  mockDaemonState.online = true;
  mockDaemonState.checking = false;
  mockDaemonState.connected = true;
  mockDaemonState.refresh.mockReset();
  mockEventsState.events = [];
  mockEventsState.connected = true;
  copyPlainMock.mockReset();
  reloadMapMock.mockReset();
  reloadGoalsMock.mockReset();
  runningReloads.sessions.mockReset();
  runningReloads.replies.mockReset();
  runningReloads.flows.mockReset();
  runningReloads.media.mockReset();
  runningReloads.night.mockReset();
  useApiOverride.enabled = false;
  setDocumentHidden(false);
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  globalThis.IntersectionObserver = origIntersectionObserver;
  vi.useRealTimers();
  vi.restoreAllMocks();
  closeDock();
  resetDock();
  resetContinueMemory();
});

/* ========================================================================== */
/*  C16-D1 (P0): DockAsk scroll/focus/double-submit/IME & ApprovalPreview     */
/* ========================================================================== */

describe("C16-D1: DockAsk scroll/focus/double-submit/IME & ApprovalPreview/ApprovalCard", () => {
  it("resets dock-ask-body scrollTop to 0 on headId change and makes dock-ask-body keyboard-focusable", () => {
    const ask1: DockAskItem = {
      kind: "approval",
      id: "ap_1",
      approval: { id: "ap_1", callId: "c1", tool: "shell", args: { command: "echo 1" } },
    };
    const ask2: DockAskItem = {
      kind: "approval",
      id: "ap_2",
      approval: { id: "ap_2", callId: "c2", tool: "shell", args: { command: "echo 2" } },
    };
    const { rerender } = render(
      <DockAsk
        asks={[ask1, ask2]}
        onAnswerElicitation={vi.fn(async () => ({ ok: true }))}
        onDecideSampling={vi.fn(async () => true)}
      />,
    );
    const body = screen.getByTestId("dock-ask-body");
    expect(body.getAttribute("tabindex")).toBe("0");
    body.scrollTop = 240;
    expect(body.scrollTop).toBe(240);

    // Advance from Ask #1 to Ask #2: scroll position MUST reset to 0 so Ask #2's
    // header & preview are never hidden above the fold.
    rerender(
      <DockAsk
        asks={[ask2]}
        onAnswerElicitation={vi.fn(async () => ({ ok: true }))}
        onDecideSampling={vi.fn(async () => true)}
      />,
    );
    expect(screen.getByTestId("dock-ask-body").scrollTop).toBe(0);
  });

  it("CloudAskCard blocks same-tick double-click / double-submit and disables buttons once answered", () => {
    const onCloudAnswer = vi.fn();
    render(
      <DockAsk
        asks={collectDockAsks({
          cloud: { id: "cloud_1", provider: "openai", name: "OpenAI", model: "gpt-4o" },
        })}
        onCloudAnswer={onCloudAnswer}
        onAnswerElicitation={vi.fn(async () => ({ ok: true }))}
        onDecideSampling={vi.fn(async () => true)}
      />,
    );
    const sendBtn = screen.getByTestId("cloud-ask-send") as HTMLButtonElement;
    const keepBtn = screen.getByTestId("cloud-ask-keep") as HTMLButtonElement;

    // Fire two synchronous clicks in the same act tick before React re-renders.
    act(() => {
      sendBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      sendBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onCloudAnswer).toHaveBeenCalledTimes(1);
    expect(onCloudAnswer).toHaveBeenCalledWith(true);
    expect(sendBtn.disabled).toBe(true);
    expect(keepBtn.disabled).toBe(true);
  });

  it("dockKeyAction ignores legacy IME keyCode === 229 on window keydown", () => {
    const ev = {
      key: "Enter",
      shiftKey: false,
      ctrlKey: false,
      altKey: false,
      metaKey: false,
      repeat: false,
      isComposing: false,
      keyCode: 229,
    };
    expect(dockKeyAction(ev, null, false)).toBeNull();
    expect(dockKeyAction({ ...ev, key: "Escape" }, null, false)).toBeNull();
    expect(dockKeyAction({ ...ev, keyCode: 13 }, null, false)).toBe("primary");
  });

  it("ApprovalPreview resets fullArgs/open on approval change and scroll-caps expanded non-nested long string args", () => {
    const longText = "A".repeat(420);
    const { rerender } = render(
      <ApprovalCard
        approval={{
          id: "ap_long_1",
          callId: "c1",
          tool: "send_note",
          args: { message: longText },
        }}
      />,
    );
    const toggle = screen.getByTestId("approval-args-more");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const expandedP = screen.getByTestId("approval-preview").querySelector("p")!;
    expect(expandedP.className).toContain("max-h-56");
    expect(expandedP.className).toContain("overflow-y-auto");

    // Switching to a second approval with another long arg must start collapsed.
    rerender(
      <ApprovalCard
        approval={{
          id: "ap_long_2",
          callId: "c2",
          tool: "send_note",
          args: { message: "B".repeat(420) },
        }}
      />,
    );
    expect(screen.getByTestId("approval-args-more").getAttribute("aria-expanded")).toBe("false");

    // Direct ApprovalPreview reuse with mutated args also resets fullArgs.
    const direct = render(<ApprovalPreview tool="send_note" args={{ message: longText }} />);
    fireEvent.click(within(direct.container).getByTestId("approval-args-more"));
    expect(within(direct.container).getByTestId("approval-args-more").getAttribute("aria-expanded")).toBe("true");
    direct.rerender(<ApprovalPreview tool="send_note" args={{ message: "C".repeat(420) }} />);
    expect(within(direct.container).getByTestId("approval-args-more").getAttribute("aria-expanded")).toBe("false");
  });

  it("ApprovalCard suppresses onAnswered when unmounted while Deny is in flight; chat/page guards cloudAskRef & redirectAfterDeny convGenRef", async () => {
    const gate = deferred<Response>();
    globalThis.fetch = vi.fn(async () => gate.promise) as typeof fetch;
    const onAnswered = vi.fn();
    const onRedirect = vi.fn();
    const { unmount } = render(
      <ApprovalCard
        approval={{
          id: "ap_deny_1",
          callId: "c1",
          tool: "shell",
          args: { command: "rm -rf /tmp/x" },
          why: "Runs a shell command.",
        }}
        onAnswered={onAnswered}
        onRedirect={onRedirect}
      />,
    );
    fireEvent.click(screen.getByTestId("approval-redirect"));
    fireEvent.change(screen.getByTestId("approval-redirect-input"), { target: { value: "use drafts instead" } });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));
    unmount();
    await act(async () => {
      gate.resolve(jsonResponse({ ok: true }));
    });
    expect(onAnswered).not.toHaveBeenCalled();

    // Source pin: chat/page.tsx synchronously clears cloudAskRef and snapshots convGenRef in redirectAfterDeny.
    const chatSrc = readDashboardSource("app/chat/page.tsx");
    expect(chatSrc).toMatch(/const ask = cloudAskRef\.current;\s*if \(!ask\) return;\s*cloudAskRef\.current = null;/);
    expect(chatSrc).toMatch(/const redirectConvGen = convGenRef\.current;\s*async function redirectAfterDeny\(words: string\)/);
    expect(chatSrc).toMatch(/if \(convGenRef\.current !== redirectConvGen\) return;/);
  });
});

/* ========================================================================== */
/*  C16-D2 (P0): PluginsExtras races, secret leak, passthrough epoch & timers */
/* ========================================================================== */

describe("C16-D2: PluginsExtras token locks, secret leak guard, per-tool test & epoch recovery", () => {
  it("prevents duplicate token minting on same-tick double-submit, disables Revoke while busy, and drops mintedSecret if drawer collapses mid-flight", async () => {
    const mintGate = deferred<Response>();
    let createCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/mcpserver/tokens") && method === "GET") {
        return jsonResponse({
          tokens: [
            {
              id: "tok_existing",
              label: "Existing Key",
              capabilities: ["memory"],
              local_only: true,
              created_at: "2026-01-01T00:00:00Z",
              last_used_at: null,
            },
          ],
          endpoint_url: "http://127.0.0.1:8787/mcp",
        });
      }
      if (url.includes("/mcpserver/tokens") && method === "POST") {
        createCalls += 1;
        return mintGate.promise;
      }
      return jsonResponse({});
    }) as typeof fetch;

    render(<PluginsExtras />);
    const drawer = screen.getByTestId("plugins-local-keys-drawer") as HTMLDetailsElement;
    drawer.open = true;
    fireEvent(drawer, new Event("toggle"));

    await waitFor(() => expect(screen.getByTestId("plugins-keys-list")).toBeTruthy());

    const labelInput = screen.getByTestId("plugins-key-label-input");
    fireEvent.change(labelInput, { target: { value: "Cursor MCP" } });
    const form = labelInput.closest("form")!;

    // Same-tick double submit: only ONE POST may fire.
    act(() => {
      fireEvent.submit(form);
      fireEvent.submit(form);
    });
    expect(createCalls).toBe(1);

    // Revoke ConfirmButton MUST be disabled while keysBusy is true.
    const revokeBtn = screen.getByTestId("plugins-key-revoke-tok_existing") as HTMLButtonElement;
    expect(revokeBtn.disabled).toBe(true);

    // Collapse the Keys drawer BEFORE mint resolves -> secret must NOT populate even after reopening!
    drawer.open = false;
    fireEvent(drawer, new Event("toggle"));

    await act(async () => {
      mintGate.resolve(
        jsonResponse({
          id: "tok_new",
          label: "Cursor MCP",
          token: "secret-should-not-leak-after-collapse",
          endpoint_url: "http://127.0.0.1:8787/mcp",
        }),
      );
    });

    // Reopen drawer: copy-once secret banner must NOT appear.
    drawer.open = true;
    fireEvent(drawer, new Event("toggle"));
    expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull();
  });

  it("tracks per-tool testingTools independently so Tool A finishing does not clobber Tool B's Testing state", async () => {
    const gateA = deferred<Response>();
    const gateB = deferred<Response>();
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/plugins/custom-tools") && !url.includes("/test")) {
        return jsonResponse({
          directory: "C:\\tools",
          tools: [
            { id: "a", name: "tool_a", description: "A", script_file: "a.py", runtime: "python" },
            { id: "b", name: "tool_b", description: "B", script_file: "b.py", runtime: "python" },
          ],
          errors: [],
        });
      }
      if (url.includes("/tool_a/test")) return gateA.promise;
      if (url.includes("/tool_b/test")) return gateB.promise;
      return jsonResponse({});
    }) as typeof fetch;

    render(<PluginsExtras />);
    const drawer = screen.getByTestId("plugins-custom-tools-drawer") as HTMLDetailsElement;
    drawer.open = true;
    fireEvent(drawer, new Event("toggle"));

    const btnA = (await screen.findByTestId("plugins-custom-tool-test-tool_a")) as HTMLButtonElement;
    const btnB = (await screen.findByTestId("plugins-custom-tool-test-tool_b")) as HTMLButtonElement;

    fireEvent.click(btnA);
    fireEvent.click(btnB);
    expect(btnA.disabled).toBe(true);
    expect(btnB.disabled).toBe(true);

    // Resolve Tool A first: Tool B must STAY disabled / "Testing…".
    await act(async () => {
      gateA.resolve(jsonResponse({ ok: true, output: "A ok" }));
    });
    await waitFor(() => expect(btnA.disabled).toBe(false));
    expect(btnB.disabled).toBe(true);
    expect(btnB.textContent).toContain("Testing");

    await act(async () => {
      gateB.resolve(jsonResponse({ ok: true, output: "B ok" }));
    });
    await waitFor(() => expect(btnB.disabled).toBe(false));
  });

  it("loadPassthrough cold-start failure recovers automatically on DaemonEpochContext advance", async () => {
    let failSetting = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/settings")) {
        if (failSetting) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ settings: { mcp_passthrough_to_harnesses: true } });
      }
      if (url.includes("/plugins/passthrough-preview")) {
        return jsonResponse({ enabled: !failSetting, included: [], skipped: [] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PluginsExtras />
      </DaemonEpochContext.Provider>,
    );
    const drawer = screen.getByTestId("plugins-passthrough-drawer") as HTMLDetailsElement;
    drawer.open = true;
    fireEvent(drawer, new Event("toggle"));

    await waitFor(() => expect(screen.getByTestId("plugins-passthrough-error")).toBeTruthy());
    const toggle = screen.getByTestId("plugins-mcp-passthrough-toggle") as HTMLInputElement;
    expect(toggle.disabled).toBe(true);

    // Daemon reconnects (epoch 0 -> 1): passthrough retries and unlocks toggle.
    failSetting = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PluginsExtras />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByTestId("plugins-passthrough-error")).toBeNull());
    expect((screen.getByTestId("plugins-mcp-passthrough-toggle") as HTMLInputElement).disabled).toBe(false);
    expect((screen.getByTestId("plugins-mcp-passthrough-toggle") as HTMLInputElement).checked).toBe(true);
  });
});

/* ========================================================================== */
/*  C16-D3 (P0): Markdown RemoteMediaGate SSRF bypass & TableCopyButton       */
/* ========================================================================== */

describe("C16-D3: Markdown RemoteMediaGate src-scoping & TableCopyButton unmount guard", () => {
  it("re-gates RemoteMediaGate immediately when src changes from trusted-by-click URL to attacker URL (including A->B->A)", () => {
    const safeUrl = "https://safe.example/chart.png";
    const evilUrl = "https://attacker.tld/leak?secret=1";
    const { rerender } = render(<MarkdownMedia src={safeUrl} alt="Chart" />);
    const gate = screen.getByTestId("remote-media-gate");
    expect(gate.textContent).toContain("safe.example");
    fireEvent.click(gate);
    expect(screen.queryByTestId("remote-media-gate")).toBeNull();

    // Same component slot receives attacker URL -> MUST block immediately with zero click!
    rerender(<MarkdownMedia src={evilUrl} alt="Leak" />);
    const newGate = screen.getByTestId("remote-media-gate");
    expect(newGate.textContent).toContain("attacker.tld");
    expect(document.querySelector(`img[src="${evilUrl}"]`)).toBeNull();

    // Returning to safeUrl in the reused slot also stays gated (no stale bypass).
    rerender(<MarkdownMedia src={safeUrl} alt="Chart" />);
    expect(screen.getByTestId("remote-media-gate").textContent).toContain("safe.example");
  });

  it("TableCopyButton does not start a post-unmount timeout when clipboard resolves after unmount", async () => {
    const clipGate = deferred<void>();
    const setTimeoutSpy = vi.spyOn(window, "setTimeout");
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn(() => clipGate.promise) },
    });
    const { unmount } = render(<Markdown content={"| A | B |\n| - | - |\n| 1 | 2 |"} />);
    const copyBtn = screen.getByRole("button", { name: /copy as csv/i });
    const beforeCalls = setTimeoutSpy.mock.calls.length;
    fireEvent.click(copyBtn);
    unmount();
    await act(async () => {
      clipGate.resolve();
    });
    const added1500 = setTimeoutSpy.mock.calls.slice(beforeCalls).filter((c) => c[1] === 1500);
    expect(added1500).toHaveLength(0);
  });
});

/* ========================================================================== */
/*  C16-D4 (P0): RewindList cross-thread/error/epoch & RewindControl unmount  */
/* ========================================================================== */

describe("C16-D4: RewindList cross-thread clear + epoch/Retry & RewindControl unmount guard", () => {
  it("clears Thread A points on Thread B switch, clears Thread A error on success, recovers on epoch & Retry", async () => {
    const gateB = deferred<Response>();
    let failA = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/build/sessions/thread-A/rewind")) {
        if (failA) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({
          checkpoints: [{ turn_id: "t1", question: "Thread A prompt", at: "2026-01-01T00:00:00Z", files: 1, commands: 0 }],
        });
      }
      if (url.includes("/build/sessions/thread-B/rewind")) {
        return gateB.promise;
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <RewindList
          threadId="thread-A"
          disabled={false}
          onRewound={vi.fn()}
          onTouched={vi.fn()}
          onClose={vi.fn()}
        />
      </DaemonEpochContext.Provider>,
    );

    // Cold-start failure shows error + .btn-sm Retry button.
    const retryBtn = await screen.findByTestId("harness-rewind-retry");
    expect(retryBtn.className).toContain("btn-sm");

    // Clicking Retry after daemon comes up loads Thread A points & clears error.
    failA = false;
    fireEvent.click(retryBtn);
    await waitFor(() => expect(screen.getByText("Thread A prompt")).toBeTruthy());

    // Switching to Thread B immediately hides Thread A's points while Thread B loads.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <RewindList
          threadId="thread-B"
          disabled={false}
          onRewound={vi.fn()}
          onTouched={vi.fn()}
          onClose={vi.fn()}
        />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText("Thread A prompt")).toBeNull();

    await act(async () => {
      gateB.resolve(
        jsonResponse({
          checkpoints: [{ turn_id: "tb1", question: "Thread B prompt", at: "2026-01-01T00:00:00Z", files: 0, commands: 0 }],
        }),
      );
    });
    await waitFor(() => expect(screen.getByText("Thread B prompt")).toBeTruthy());
  });

  it("RewindControl suppresses onRewound/onTouched when unmounted mid-rewind", async () => {
    const rewindGate = deferred<Response>();
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = (init?.method ?? "GET").toUpperCase();
      const url = String(input);
      if (method === "GET" && url.includes("/rewind?to=")) {
        return jsonResponse({
          to: "t1",
          question: "fix tests",
          turns: ["t1"],
          files: [],
          problems: [],
          commands: [],
          can_rewind: true,
        });
      }
      if (method === "POST" && url.includes("/rewind")) {
        return rewindGate.promise;
      }
      return jsonResponse({});
    }) as typeof fetch;

    const onRewound = vi.fn();
    const onTouched = vi.fn();
    const { unmount } = render(
      <RewindControl
        threadId="th_1"
        turnId="t1"
        shown
        onRewound={onRewound}
        onTouched={onTouched}
      />,
    );
    fireEvent.click(screen.getByTestId("rewind-start"));
    const confirmBtn = await screen.findByTestId("rewind-confirm-button");
    fireEvent.click(confirmBtn);
    unmount();
    await act(async () => {
      rewindGate.resolve(jsonResponse({ ok: true, question: "fix tests", files: [] }));
    });
    expect(onRewound).not.toHaveBeenCalled();
    expect(onTouched).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C16-D5 (P0): BuildCodeView steer lock/session, CodeComposer & ToolStep    */
/* ========================================================================== */

describe("C16-D5: BuildCodeView steer, CodeComposer changedFiles/Ctrl+Enter & ToolStep expand", () => {
  it("ToolStep blocks same-tick double expand and suppresses state updates after unmount", async () => {
    const expandGate = deferred<{ input: string; output: string } | null>();
    const onExpand = vi.fn(() => expandGate.promise);
    const { unmount } = render(
      <CodeConversation
        folder="C:\\repo"
        items={[
          {
            kind: "tool",
            key: "tool-1",
            tool: {
              type: "tool",
              item: "it_1",
              name: "read_file",
              kind: "read",
              title: "Read foo.ts",
              path: "foo.ts",
              line: null,
              diff: "",
              status: "done",
              input: "foo.ts",
              output: "short preview",
              more: true,
              at: "2026-01-01T00:00:00Z",
            },
          },
        ]}
        onExpand={onExpand}
      />,
    );
    // Open step disclosure so "Show all" button mounts.
    fireEvent.click(within(screen.getByTestId("code-tool")).getByRole("button"));
    const showMore = await screen.findByTestId("code-tool-show-all");
    act(() => {
      showMore.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      showMore.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onExpand).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => {
      expandGate.resolve({ input: "full input", output: "full output" });
    });
  });

  it("pins BuildCodeView steeringRef + startedSessionId/sessionMountedRef guards and CodeComposer epoch + !steering gate", () => {
    const viewSrc = readDashboardSource("components/buildCode/BuildCodeView.tsx");
    expect(viewSrc).toContain("const steeringRef = useRef(false);");
    expect(viewSrc).toMatch(/if \(!cur \|\| steeringRef\.current\) return;/);
    expect(viewSrc).toMatch(/if \(!sessionMountedRef\.current \|\| genRef\.current !== startedGen \|\| sessionRef\.current\?\.id !== startedSessionId\) return;/);
    expect(viewSrc).toMatch(/if \(!sessionRef\.current \|\| steeringRef\.current\) return false;/);

    const compSrc = readDashboardSource("components/buildCode/CodeComposer.tsx");
    expect(compSrc).toContain("const daemonEpoch = useDaemonEpoch();");
    expect(compSrc).toMatch(/const changesKey = `\$\{sessionId\}\\0\$\{sessionFolder\}`;/);
    expect(compSrc).toMatch(/if \(!steering\) submitSteer\(\);/);
  });
});

/* ========================================================================== */
/*  C16-D6 (P1): ProjectTasks cancelRun, projectId reset & artifacts epoch    */
/* ========================================================================== */

describe("C16-D6: ProjectTasks cancelRun lock, full projectId reset & cold-start artifacts epoch recovery", () => {
  it("prevents double cancelRun POST, isolates cross-project errors, and recovers artifacts on DaemonEpochContext advance", async () => {
    let cancelCalls = 0;
    const cancelGate = deferred<Response>();
    let failArtifacts = true;
    let sessionStatus: "running" | "completed" = "running";

    window.localStorage.setItem(
      "ij:projtask:proj-A",
      JSON.stringify({ id: "sess-A", output: "chat", status: "running" }),
    );

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/sessions/sess-A/cancel") && method === "POST") {
        cancelCalls += 1;
        return cancelGate.promise;
      }
      if (url.includes("/sessions/sess-A?transcript=0")) {
        return jsonResponse({ session: { id: "sess-A", status: sessionStatus, summary: "Done!" }, transcript: null });
      }
      if (url.includes("/artifacts?session_id=sess-A")) {
        if (failArtifacts) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({
          artifacts: [{ name: "out.txt", filename: "out.txt", media: "file", url: "/creative/out.txt" }],
        });
      }
      if (url.includes("/assignments") || url.includes("/agents") || url.includes("/team")) {
        return jsonResponse({ assignments: [], agents: [], team: [] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ProjectTasks projectId="proj-A" hasRoot sessions={[]} />
      </DaemonEpochContext.Provider>,
    );

    const stopBtn = await screen.findByRole("button", { name: /stop/i });
    // Same-tick double-click calls /cancel only ONCE.
    act(() => {
      stopBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      stopBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(cancelCalls).toBe(1);

    // Switch to Project B (no saved run) while cancel is in flight, then reject Project A's cancel.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <ProjectTasks projectId="proj-B" hasRoot sessions={[]} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      cancelGate.resolve(jsonResponse({ detail: "boom" }, 500));
    });
    expect(screen.queryByText(/boom/i)).toBeNull();
    expect(screen.queryByTestId("project-task-run")).toBeNull();

    // Switch back to Project A with completed run: cold-start artifacts 503 must NOT permanently lock out!
    sessionStatus = "completed";
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <ProjectTasks projectId="proj-A" hasRoot sessions={[]} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByText("Done!")).toBeTruthy());
    expect(screen.queryByText("out.txt")).toBeNull();

    // Daemon reconnects (epoch 0 -> 1): artifacts retry and appear!
    failArtifacts = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ProjectTasks projectId="proj-A" hasRoot sessions={[]} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByText("out.txt")).toBeTruthy());
  });
});

/* ========================================================================== */
/*  C16-D7 (P1): UpdatePill race/sync-throw & TitleBar IPC rejections         */
/* ========================================================================== */

describe("C16-D7: UpdatePill double-click/push-precedence/sync-throw & TitleBar caught IPC", () => {
  it("ignores stale getState() after live onState push and blocks same-tick double apply()", async () => {
    const getStateGate = deferred<UpdatePillState>();
    const applyGate = deferred<void>();
    const applyMock = vi.fn(() => applyGate.promise);
    let pushState: ((s: UpdatePillState) => void) | null = null;
    (window as unknown as { ironjarvis: unknown }).ironjarvis = {
      update: {
        getState: () => getStateGate.promise,
        onState: (cb: (s: UpdatePillState) => void) => {
          pushState = cb;
          return () => {};
        },
        apply: applyMock,
      },
    };

    render(<UpdatePill />);
    expect(pushState).not.toBeNull();

    // Live push arrives BEFORE initial getState resolves.
    act(() => {
      pushState!({ status: "downloaded", version: "1.823.0" });
    });
    const pill = screen.getByTestId("update-ready-pill");
    expect(pill.textContent).toContain("v1.823.0");

    // Stale getState resolves with older "downloading" — MUST NOT overwrite or hide the pill!
    await act(async () => {
      getStateGate.resolve({ status: "downloading", version: "1.823.0" });
    });
    expect(screen.getByTestId("update-ready-pill")).toBeTruthy();

    // Same-tick double-click calls apply() only ONCE.
    act(() => {
      pill.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      pill.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(applyMock).toHaveBeenCalledTimes(1);
    await act(async () => {
      applyGate.resolve();
    });
  });

  it("UpdatePill survives synchronous bridge throws and TitleBar catches rejected IPC promises", async () => {
    (window as unknown as { ironjarvis: unknown }).ironjarvis = {
      update: {
        getState: () => {
          throw new Error("sync getState crash");
        },
        onState: () => {
          throw new Error("sync onState crash");
        },
        apply: vi.fn(),
      },
    };
    expect(() => render(<UpdatePill />)).not.toThrow();

    const setOverlay = vi.fn(() => Promise.reject(new Error("overlay ipc failed")));
    const openPopout = vi.fn(() => Promise.reject(new Error("popout ipc failed")));
    document.documentElement.style.setProperty("--ink-950", "10 10 12");
    document.documentElement.style.setProperty("--zinc-300", "212 212 216");
    (window as unknown as { ironjarvis: unknown }).ironjarvis = {
      setTitleBarOverlay: setOverlay,
      popout: { open: openPopout, isPopout: false },
    };
    render(<TitleBar />);
    const popoutBtn = screen.getByTestId("popout-open");
    fireEvent.click(popoutBtn);
    await act(async () => {
      await Promise.resolve();
    });
    expect(setOverlay).toHaveBeenCalled();
    expect(openPopout).toHaveBeenCalledWith("/settings");
  });
});

/* ========================================================================== */
/*  C16-D8 (P1): Cold-start useDaemonEpoch() recovery across Chat surfaces    */
/* ========================================================================== */

describe("C16-D8: PlanChecklist, ReplyChanges, atMenuFiles & homeReadiness epoch recovery", () => {
  it("useLivePlan retries GET /sessions/{id}/plan on DaemonEpochContext advance after cold-start 503", async () => {
    let fail = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/sessions/s_plan_1/plan")) {
        if (fail) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ steps: [{ goal: "Check taxes", state: "running" }] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    let epoch = 0;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );
    const { result, rerender } = renderHook(
      () => useLivePlan({ session: "s_plan_1", events: [], eager: true }),
      { wrapper },
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current).toBeNull();

    fail = false;
    epoch = 1;
    rerender();
    await waitFor(() => expect(result.current?.steps[0]?.goal).toBe("Check taxes"));
  });

  it("ReplyChanges retries on DaemonEpochContext advance after cold-start failure", async () => {
    let fail = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/changes")) {
        if (fail) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({
          stamped: true,
          groups: [
            {
              source: { kind: "chat", name: "In chat", id: "chat", href: "/chat" },
              rows: [
                {
                  id: "act_1",
                  at: "2026-12-02T15:00:01+00:00",
                  clock: "3:00 pm",
                  kind: "file",
                  target: "a.txt",
                  what: "edited a file: a.txt",
                  state: "can",
                },
              ],
            },
          ],
          cannot: [],
          more: false,
        });
      }
      return jsonResponse({});
    }) as typeof fetch;

    class ImmediateIO {
      cb: IntersectionObserverCallback;
      constructor(cb: IntersectionObserverCallback) {
        this.cb = cb;
      }
      observe(el: Element) {
        this.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
      }
      disconnect() {}
      unobserve() {}
      takeRecords() {
        return [];
      }
      root = null;
      rootMargin = "";
      thresholds = [];
    }
    globalThis.IntersectionObserver = ImmediateIO as unknown as typeof IntersectionObserver;

    const ask = { turnIds: ["turn_c16_d8"], chatId: "chat_c16_d8" };
    forgetReplyChanges(ask);
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ReplyChanges turn={null} ask={ask} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText(/Edited a\.txt|Changed 1/i)).toBeNull();

    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ReplyChanges turn={null} ask={ask} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("reply-changes").textContent).toMatch(/1/));
  });

  it("useProjectFilesState recovers from cold-start failure on DaemonEpochContext advance", async () => {
    let fail = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/fs/files")) {
        if (fail) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ root: "C:\\proj", files: [{ path: "C:\\proj\\a.ts", rel: "a.ts", name: "a.ts" }] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    let epoch = 0;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );
    const { result, rerender } = renderHook(() => useProjectFilesState(true, "C:\\proj"), { wrapper });
    await waitFor(() => expect(result.current.failed).toBe(true));

    fail = false;
    epoch = 1;
    rerender();
    await waitFor(() => expect(result.current.listing?.files).toHaveLength(1));
    expect(result.current.failed).toBe(false);
  });

  it("chat/page.tsx homeReadiness subscribes to daemonEpoch with alive unmount cleanup", () => {
    const src = readDashboardSource("app/chat/page.tsx");
    expect(src).toMatch(/if \(alive\) setHomeReadiness\(decodeHomeReadiness\(raw\)\);\s*\}\)\s*\.catch\(\(\) => \{\s*\/\/[^\n]*\n\s*settled = true;\s*if \(alive\) homeReadinessAskedRef\.current = false;\s*\}\);\s*return \(\) => \{\s*alive = false;\s*if \(!settled\) homeReadinessAskedRef\.current = false;\s*\};\s*\}, \[emptyHero, daemonEpoch\]\);/);
  });
});

/* ========================================================================== */
/*  C16-D9 (P1): cloudVoiceOffer, YouPage & ImportFromAI                      */
/* ========================================================================== */

describe("C16-D9: useOpenAIKeySaved epoch+seqRef, YouPage epoch & ImportFromAI mutual exclusion", () => {
  it("useOpenAIKeySaved recovers on epoch bump and drops stale focus failure behind newer true result", async () => {
    const slowFail = deferred<Response>();
    let call = 0;
    globalThis.fetch = vi.fn(async () => {
      call += 1;
      if (call === 1) return jsonResponse({ detail: "offline" }, 503);
      if (call === 2) return slowFail.promise; // focus #1 (slow failure)
      return jsonResponse({ openai_key: true }); // focus #2 (fast success)
    }) as typeof fetch;

    function Probe({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <Inner />
        </DaemonEpochContext.Provider>
      );
    }
    let latest: boolean | null = null;
    function Inner() {
      latest = useOpenAIKeySaved(true);
      return <span data-testid="voice-saved">{String(latest)}</span>;
    }
    const { rerender } = render(<Probe epoch={0} />);
    await waitFor(() => expect(screen.getByTestId("voice-saved").textContent).toBe("false"));

    // Epoch bump fires call #2 (slowFail); clear lib/api plain-GET dedup cache so
    // the concurrent focus event genuinely issues call #3 (fast true) while #2 is in flight.
    rerender(<Probe epoch={1} />);
    setIjToken("");
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(screen.getByTestId("voice-saved").textContent).toBe("true"));

    // Slow failure from call #2 settles late — MUST NOT overwrite newer true!
    await act(async () => {
      slowFail.resolve(jsonResponse({ detail: "late err" }, 500));
    });
    expect(screen.getByTestId("voice-saved").textContent).toBe("true");
  });

  it("YouPage /memory/overview recovers preferences count link on DaemonEpochContext advance", async () => {
    let failOverview = true;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/memory/overview")) {
        if (failOverview) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ lessons: { total: 7, reflections: 2 } });
      }
      if (url.includes("/profile/options")) {
        return jsonResponse({
          tone: [],
          writing_style: [],
          formatting: [],
          reading_level: [],
          response_length: [],
          accessibility: [],
          language: [{ code: "en", label: "English" }],
        });
      }
      if (url.includes("/profile")) {
        return jsonResponse({
          profile: { enabled: true, about: "Alex CPA" },
          preview: "About Alex CPA",
          preview_chars: 14,
          preview_limit: 4000,
        });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <YouPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByDisplayValue("Alex CPA")).toBeTruthy());
    expect(screen.queryByText(/5 kept/i)).toBeNull();

    failOverview = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <YouPage />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByText(/5/i)).toBeTruthy());
  });

  it("ImportFromAI recovers /memory/import/prompt on epoch bump and mutually excludes Preview & Import", async () => {
    let failPrompt = true;
    const importGate = deferred<Response>();
    let previewCalls = 0;
    let commitCalls = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/memory/import/prompt")) {
        if (failPrompt) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ prompt: "LIVE_DAEMON_EXPORT_PROMPT" });
      }
      if (url.includes("/memory/import/preview")) {
        previewCalls += 1;
        return jsonResponse({
          candidates: [{ text: "Prefers concise replies", category: "Preferences", duplicate: false }],
          distilled: false,
          provider: "chatgpt",
        });
      }
      if (url.includes("/memory/import/commit")) {
        commitCalls += 1;
        return importGate.promise;
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ImportFromAI />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText("LIVE_DAEMON_EXPORT_PROMPT")).toBeNull();

    // Epoch bump recovers daemon prompt.
    failPrompt = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ImportFromAI />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByText("LIVE_DAEMON_EXPORT_PROMPT")).toBeTruthy());

    // Preview once to get candidates.
    fireEvent.change(screen.getByLabelText("Pasted memory list"), { target: { value: "Prefers concise replies" } });
    fireEvent.click(screen.getByRole("button", { name: /preview memories/i }));
    const importBtn = await screen.findByRole("button", { name: /import 1 memory/i });
    expect(previewCalls).toBe(1);

    // Start Import: Preview & Upload buttons MUST become disabled and clicking Preview does nothing!
    fireEvent.click(importBtn);
    expect(commitCalls).toBe(1);
    const previewBtn = screen.getByRole("button", { name: /preview memories/i }) as HTMLButtonElement;
    const uploadBtn = screen.getByRole("button", { name: /upload a data export/i }) as HTMLButtonElement;
    expect(previewBtn.disabled).toBe(true);
    expect(uploadBtn.disabled).toBe(true);

    await act(async () => {
      importGate.resolve(jsonResponse({ added: 1, source: "chatgpt-memories" }));
    });
    await waitFor(() => expect(screen.getByText(/Imported 1 memory/i)).toBeTruthy());
  });
});

/* ========================================================================== */
/*  C16-D10 (P1): DraftCard, ReplyCopy & DemoConnectChoice timers/state       */
/* ========================================================================== */

describe("C16-D10: DraftCard, ReplyCopy & DemoConnectChoice timer cleanup and mailed reset", () => {
  it("DraftCard clears copySubject timer on unmount", async () => {
    const clipGate = deferred<void>();
    const clearSpy = vi.spyOn(window, "clearTimeout");
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn(() => clipGate.promise) },
    });
    const { unmount } = render(
      <DraftCard subject="Quarterly Update" text="Hello team">
        <p>Hello team</p>
      </DraftCard>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy subject" }));
    await act(async () => {
      clipGate.resolve();
    });
    const before = clearSpy.mock.calls.length;
    unmount();
    expect(clearSpy.mock.calls.length).toBeGreaterThan(before);

    // Source pin: mailed state is scoped to draftKey (`${subject ?? ""}\0${text}`) so prop change clears it on Render 1.
    const src = readDashboardSource("components/chat/DraftCard.tsx");
    expect(src).toContain('const draftKey = `${subject ?? ""}\\0${text}`;');
    expect(src).toContain("const mailed = mailedState && mailedState.key === draftKey ? mailedState.note : null;");
  });

  it("ReplyCopy aborts state update and does not schedule a timer if unmounted while copyPlain is pending", async () => {
    const copyGate = deferred<"copied" | "unavailable">();
    copyPlainMock.mockImplementation(() => copyGate.promise);
    const setTimeoutSpy = vi.spyOn(window, "setTimeout");
    const { unmount } = render(<ReplyCopy getText={() => "hello"} />);
    const before = setTimeoutSpy.mock.calls.length;
    fireEvent.click(screen.getByTestId("code-reply-copy"));
    unmount();
    await act(async () => {
      copyGate.resolve("copied");
    });
    const added1500 = setTimeoutSpy.mock.calls.slice(before).filter((c) => c[1] === 1500);
    expect(added1500).toHaveLength(0);
  });

  it("DemoConnectChoice cancels its 0ms scroll timer on unmount", () => {
    mockDaemonState.health = {
      default_provider: "mock",
      providers: [],
    };
    const clearSpy = vi.spyOn(window, "clearTimeout");
    const { unmount } = render(<DemoConnectChoice />);
    act(() => {
      window.dispatchEvent(new CustomEvent(OPEN_CONNECT_EVENT, { detail: { handled: false } }));
    });
    const before = clearSpy.mock.calls.length;
    unmount();
    expect(clearSpy.mock.calls.length).toBeGreaterThan(before);
  });
});

/* ========================================================================== */
/*  C16-D11 (P1): Unmount guards, ModelMenu lock, localStorage try/catch      */
/* ========================================================================== */

describe("C16-D11: useOpenTerminal, ContinueStrip, JarvisBrowserCard, ModelMenu, OnboardingWelcome & terminals", () => {
  it("useOpenTerminal aborts navigation on unmount and clears error on folder change", async () => {
    const gate = deferred<Response>();
    globalThis.fetch = vi.fn(async () => gate.promise) as typeof fetch;
    const nav = vi.fn();
    const { result, unmount } = renderHook(() => useOpenTerminal("C:\\folderA", nav));
    let pending: Promise<void>;
    act(() => {
      pending = result.current.open();
    });
    unmount();
    await act(async () => {
      gate.resolve(jsonResponse({ id: "term_1" }));
      await pending!;
    });
    expect(nav).not.toHaveBeenCalled();

    // Folder switch clears failed error immediately.
    globalThis.fetch = vi.fn(async () => jsonResponse({ detail: "pane cap" }, 409)) as typeof fetch;
    const hook2 = renderHook(({ folder }) => useOpenTerminal(folder, nav), {
      initialProps: { folder: "C:\\folderA" as string | null },
    });
    await act(async () => {
      await hook2.result.current.open();
    });
    expect(hook2.result.current.error).toContain("pane cap");
    hook2.rerender({ folder: "C:\\folderB" });
    expect(hook2.result.current.error).toBeNull();
  });

  it("ContinueStrip & ResumeFailedStrip suppress onOpened after unmount and reset error on paneId change", async () => {
    const gate = deferred<Response>();
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (method === "POST") return gate.promise;
      return jsonResponse({ accounts: [] });
    }) as typeof fetch;
    const onOpened = vi.fn();
    const { unmount } = render(
      <PaneContinue
        paneId="p_unmount"
        accounts={{ anthropic: { id: "a1", title: "Work", source: "iron_proxy" } }}
        limit={{ kind: "rate_limit", reset_at: null, line: "limit reached", since: "2026-01-01T00:00:00Z" }}
        onOpened={onOpened}
      />,
    );
    fireEvent.click(screen.getByTestId("pane-continue-go-p_unmount"));
    unmount();
    await act(async () => {
      gate.resolve(jsonResponse({ pane: { id: "p_new", title: "New" } }));
    });
    expect(onOpened).not.toHaveBeenCalled();

    // ResumeFailedStrip: error resets when paneId changes.
    globalThis.fetch = vi.fn(async () => jsonResponse({ detail: "cannot start" }, 409)) as typeof fetch;
    const r = render(
      <ResumeFailedStrip
        paneId="p_r1"
        failed={{ line: "refused", since: "2026-01-01T00:00:00Z" }}
        accounts={null}
        onOpened={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId("pane-start-fresh-p_r1"));
    await waitFor(() => expect(screen.getByTestId("pane-start-fresh-error-p_r1")).toBeTruthy());
    r.rerender(
      <ResumeFailedStrip
        paneId="p_r2"
        failed={{ line: "refused", since: "2026-01-01T00:00:00Z" }}
        accounts={null}
        onOpened={vi.fn()}
      />,
    );
    expect(screen.queryByTestId("pane-start-fresh-error-p_r2")).toBeNull();
  });

  it("JarvisBrowserCard act() skips post-unmount reload when unmounted mid-action", async () => {
    const openGate = deferred<Response>();
    let statusCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/browser/jarvis/open") && method === "POST") return openGate.promise;
      if (url.includes("/browser/jarvis/status")) {
        statusCalls += 1;
        return jsonResponse({ installed: true, running: false, window_open: false, sites: [] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { unmount } = render(<JarvisBrowserCard />);
    const openBtn = await screen.findByTestId("jarvis-browser-open");
    await waitFor(() => expect((openBtn as HTMLButtonElement).disabled).toBe(false));
    const beforeCalls = statusCalls;
    fireEvent.click(openBtn);
    unmount();
    await act(async () => {
      openGate.resolve(jsonResponse({ ok: true }));
    });
    expect(statusCalls).toBe(beforeCalls);
  });

  it("OnboardingWelcome survives localStorage throws and blocks same-tick double pressForAnswers", async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("quota", "QuotaExceededError");
    });
    const promoteGate = deferred<Response>();
    let promoteCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/onboarding/use-model") && method === "POST") {
        promoteCalls += 1;
        return promoteGate.promise;
      }
      if (url.includes("/onboarding")) {
        return jsonResponse({
          first_run: true,
          next_step: { id: "connect_ai", title: "Connect AI", done: false },
          doctor: { ok: true, checks: [] },
          model: { is_mock: true, usable: [{ provider: "ollama", label: "Ollama", model: "llama3" }] },
        });
      }
      return jsonResponse({});
    }) as typeof fetch;

    render(<OnboardingWelcome />);
    const useBtn = await screen.findByRole("button", { name: /use ollama/i });
    act(() => {
      useBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      useBtn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(promoteCalls).toBe(1);
    await act(async () => {
      promoteGate.resolve(jsonResponse({ promoted: { provider: "ollama", model: "llama3" } }));
    });
    getItemSpy.mockRestore();
    setItemSpy.mockRestore();

    // Source pins: ModelMenu cliUpdateBusyRef + mountedRef & terminals/page.tsx localStorage try/catch.
    const menuSrc = readDashboardSource("components/chat/ModelMenu.tsx");
    expect(menuSrc).toContain("const cliUpdateBusyRef = useRef(false);");
    expect(menuSrc).toContain("if (cliUpdateBusyRef.current) return;");
    expect(menuSrc).toContain('<p role="alert" className="mt-1 text-tone-danger">{cliUpdate}</p>');

    const termSrc = readDashboardSource("app/terminals/page.tsx");
    expect(termSrc).toMatch(/try \{\s*setTreeCollapsed\(localStorage\.getItem\("ij_term_tree_collapsed"\) === "1"\);\s*\} catch \{/);
  });
});

/* ========================================================================== */
/*  C16-D12 (P1): RunningNow night.reload & hidden-tab poll deferral          */
/* ========================================================================== */

describe("C16-D12: RunningNow night.reload() & hidden-tab event deferral in StatusOverview / GoalsStrip", () => {
  it("RunningNow reloads night tasks alongside sessions/replies/flows/media on SSE run edge", () => {
    useApiOverride.enabled = true;
    mockEventsState.events = [{ id: "e1", type: "session.started", ts: "2026-01-01T00:00:00Z" }];
    const { rerender } = render(<RunningNow />);
    expect(runningReloads.night).toHaveBeenCalledTimes(0);

    mockEventsState.events = [{ id: "e2", type: "session.completed", ts: "2026-01-01T00:01:00Z" }];
    rerender(<RunningNow />);
    expect(runningReloads.sessions).toHaveBeenCalledTimes(1);
    expect(runningReloads.night).toHaveBeenCalledTimes(1);
  });

  it("StatusOverview defers SSE system-map reload while document.hidden and flushes once on visibilitychange", () => {
    vi.useFakeTimers();
    useApiOverride.enabled = true;
    mockEventsState.events = [{ id: "e1", type: "session.started" }];
    const { rerender } = render(<StatusOverview />);

    setDocumentHidden(true);
    mockEventsState.events = [{ id: "e2", type: "session.completed" }];
    rerender(<StatusOverview />);
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(reloadMapMock).toHaveBeenCalledTimes(0);

    // Tab becomes visible again -> flushes once immediately!
    setDocumentHidden(false);
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(reloadMapMock).toHaveBeenCalledTimes(1);

    // Second visibilitychange does NOT double-flush.
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(reloadMapMock).toHaveBeenCalledTimes(1);
  });

  it("useLiveGoals defers goal.* reload while document.hidden and flushes once on visibilitychange", () => {
    useApiOverride.enabled = true;
    setDocumentHidden(true);
    mockEventsState.events = [{ id: "g1", type: "goal.iteration_completed" }];
    renderHook(() => useLiveGoals());
    expect(reloadGoalsMock).toHaveBeenCalledTimes(0);

    setDocumentHidden(false);
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(reloadGoalsMock).toHaveBeenCalledTimes(1);

    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(reloadGoalsMock).toHaveBeenCalledTimes(1);
  });
});

/* ========================================================================== */
/*  C16-D13 (P2): PaneEdge width cleanup & MissionOutput lifecycle            */
/* ========================================================================== */

describe("C16-D13: PaneEdge inline width cleanup & MissionOutput epoch/unmount guards", () => {
  it("PaneEdge clears inline width on lostpointercapture AND on unmount mid-drag", () => {
    const onCommit = vi.fn();
    function Harness({ showEdge }: { showEdge: boolean }) {
      return (
        <div data-testid="side-panel" className="relative">
          {showEdge && <PaneEdge width={320} fallback={320} onCommit={onCommit} />}
        </div>
      );
    }
    const { rerender } = render(<Harness showEdge />);
    const panel = screen.getByTestId("side-panel");
    const edge = screen.getByTestId("pane-edge");

    // Drag and trigger lostpointercapture -> inline width MUST be removed.
    fireEvent.pointerDown(edge, { button: 0, clientX: 500, pointerId: 1 });
    fireEvent.pointerMove(edge, { clientX: 440, pointerId: 1 });
    expect(panel.style.width).toBe("380px");
    fireEvent(edge, new Event("lostpointercapture", { bubbles: true }));
    expect(panel.style.width).toBe("");
    expect(onCommit).toHaveBeenCalledWith(380);

    // Drag and UNMOUNT PaneEdge mid-drag -> inline width on surviving parent MUST be removed.
    fireEvent.pointerDown(edge, { button: 0, clientX: 500, pointerId: 2 });
    fireEvent.pointerMove(edge, { clientX: 420, pointerId: 2 });
    expect(panel.style.width).toBe("400px");
    rerender(<Harness showEdge={false} />);
    expect(panel.style.width).toBe("");
  });

  it("MissionOutput suppresses onChanged/onOpen after unmount and MissionApproval retries plan on epoch bump", async () => {
    let failPlan = true;
    const cancelGate = deferred<Response>();
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/sessions/m_1/plan")) {
        if (failPlan) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ steps: [{ goal: "Step one recovered", state: "waiting" }] });
      }
      if (url.includes("/sessions/m_1/cancel") && method === "POST") {
        return cancelGate.promise;
      }
      return jsonResponse({});
    }) as typeof fetch;

    const emptyLive = { coordinator: "", coordinatorPhase: "", coordinatorNarration: "", members: {}, latest: null };
    const liveStore: MissionLiveStore = {
      get: () => emptyLive,
      subscribe: () => () => {},
    };
    const onChanged = vi.fn();
    const onOpen = vi.fn();
    const view = {
      session: { id: "m_1", status: "running", project_id: "p1", goal_id: null, continued_as: null },
      progress: { done: 0, total: 1 },
      coordinator: {
        name: "Jarvis",
        waiting_on: {
          approval_id: "ap_plan_1",
          tool: "approve_plan",
          args: {},
          why: "Review the plan first.",
        },
      },
      members: [],
      team: [],
      deliverable: { text: "", documents: [], worklist: null },
    } as unknown as Parameters<typeof MissionOutput>[0]["view"];

    const { rerender, unmount } = render(
      <DaemonEpochContext.Provider value={0}>
        <MissionOutput view={view} liveStore={liveStore} objective="Test" onChanged={onChanged} onOpen={onOpen} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText("Step one recovered")).toBeNull();

    // Epoch bump retries readSessionPlan -> plan steps appear!
    failPlan = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MissionOutput view={view} liveStore={liveStore} objective="Test" onChanged={onChanged} onOpen={onOpen} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByText("Step one recovered")).toBeTruthy());

    // Stop clicked, then MissionOutput unmounts before cancel resolves -> onChanged must NOT run.
    fireEvent.click(screen.getByRole("button", { name: /stop/i }));
    unmount();
    await act(async () => {
      cancelGate.resolve(jsonResponse({ ok: true }));
    });
    expect(onChanged).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C16-D14 (P2): 7-surface IME + defaultPrevented Escape guard sweep         */
/* ========================================================================== */

describe("C16-D14: IME composition (isComposing / keyCode 229) & defaultPrevented Escape guard sweep", () => {
  it("useMenuClose ignores Escape with isComposing, keyCode 229, or defaultPrevented, and closes on plain Escape", () => {
    const close = vi.fn();
    function Harness() {
      const box = useRef<HTMLDivElement>(null);
      useMenuClose(true, box, close);
      return <div ref={box} data-testid="menu-box" />;
    }
    render(<Harness />);

    const ime1 = new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true, cancelable: true });
    document.dispatchEvent(ime1);
    const ime2 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    Object.defineProperty(ime2, "keyCode", { value: 229 });
    document.dispatchEvent(ime2);
    const prevented = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    prevented.preventDefault();
    document.dispatchEvent(prevented);
    expect(close).not.toHaveBeenCalled();

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("SidebarDock ignores IME / keyCode 229 / defaultPrevented Escape and closes on plain Escape", () => {
    function DockPartProbe() {
      useDockPart({
        key: "projects",
        label: "Projects",
        icon: Wrench,
        note: "",
        count: 0,
        tone: "quiet",
      });
      return null;
    }
    render(
      <>
        <DockPartProbe />
        <SidebarDock variant="drawer" />
      </>,
    );
    act(() => {
      toggleDock("projects");
    });
    const dock = screen.getByTestId("sidebar-dock");
    expect(dock.getAttribute("data-open")).toBe("projects");

    const ime = new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true, cancelable: true });
    dock.dispatchEvent(ime);
    expect(dock.getAttribute("data-open")).toBe("projects");

    const ime229 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    Object.defineProperty(ime229, "keyCode", { value: 229 });
    dock.dispatchEvent(ime229);
    expect(dock.getAttribute("data-open")).toBe("projects");

    const prev = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    prev.preventDefault();
    dock.dispatchEvent(prev);
    expect(dock.getAttribute("data-open")).toBe("projects");

    act(() => {
      dock.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(dock.getAttribute("data-open")).toBeNull();
  });

  it("AccountChip (HarnessAccounts) and ProjectDrawer ignore IME / defaultPrevented Escape", () => {
    render(
      <AccountChip
        account={{ id: "a1", title: "Work", email: "w@x.com", provider: "anthropic" } as never}
        view={{ groups: { claude: [], codex: [], grok: [] }, ironProxy: null } as never}
        onPick={vi.fn()}
        onMakeDefault={vi.fn()}
      />,
    );
    const chipBtn = screen.getByRole("button");
    fireEvent.click(chipBtn);
    expect(chipBtn.getAttribute("aria-expanded")).toBe("true");

    const ime229 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    Object.defineProperty(ime229, "keyCode", { value: 229 });
    document.dispatchEvent(ime229);
    expect(chipBtn.getAttribute("aria-expanded")).toBe("true");

    const onClose = vi.fn();
    render(
      <ProjectDrawer width={320} takeFocus={false} onClose={onClose}>
        <div>Drawer body</div>
      </ProjectDrawer>,
    );
    const drawerIme = new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true, cancelable: true });
    document.dispatchEvent(drawerIme);
    expect(onClose).not.toHaveBeenCalled();

    // Source pins covering all 7 C16-D14 Escape handlers.
    for (const rel of [
      "components/SidebarDock.tsx",
      "components/buildCode/useMenuClose.ts",
      "components/AppSidebar.tsx",
      "components/harness/HarnessAccounts.tsx",
      "components/memory/MemoryGraph.tsx",
      "components/chat/ProjectDrawer.tsx",
      "components/terminal/PaneRail.tsx",
    ]) {
      const src = readDashboardSource(rel);
      expect(src, rel).toContain('e.key !== "Escape" || e.defaultPrevented || e.isComposing || e.keyCode === 229');
    }
  });
});

/* ========================================================================== */
/*  C16-D15 (P2): AskUserCard radiogroup + unmount, SamplingCard & alerts     */
/* ========================================================================== */

describe("C16-D15: AskUserCard radiogroup keyboard nav & unmount, SamplingCard unmount & role=alert sweep", () => {
  it("AskUserCard implements roving tabIndex and Arrow/Home/End navigation for single-select radiogroup without unchecking", () => {
    render(
      <AskUserCard
        ask={{
          id: "ask_radio_1",
          callId: "c1",
          questions: [
            {
              id: "q1",
              header: "Format",
              question: "Which format?",
              multi: false,
              options: [
                { label: "CSV", description: "" },
                { label: "Excel", description: "" },
                { label: "PDF", description: "" },
              ],
            },
          ],
        }}
        onAnswer={vi.fn(async () => null)}
      />,
    );

    const optA = screen.getByTestId("ask-user-choice-q1-A");
    const optB = screen.getByTestId("ask-user-choice-q1-B");
    const optC = screen.getByTestId("ask-user-choice-q1-C");

    // Roving tabIndex: only first radio is tabbable before selection.
    expect(optA.getAttribute("tabindex")).toBe("0");
    expect(optB.getAttribute("tabindex")).toBe("-1");
    expect(optC.getAttribute("tabindex")).toBe("-1");

    optA.focus();
    fireEvent.keyDown(optA, { key: "ArrowDown" });
    expect(document.activeElement).toBe(optB);
    expect(optB.getAttribute("aria-checked")).toBe("true");
    expect(optB.getAttribute("tabindex")).toBe("0");
    expect(optA.getAttribute("tabindex")).toBe("-1");

    // End moves to C; Home moves back to A; Home again does NOT uncheck A.
    fireEvent.keyDown(optB, { key: "End" });
    expect(document.activeElement).toBe(optC);
    expect(optC.getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(optC, { key: "Home" });
    expect(document.activeElement).toBe(optA);
    expect(optA.getAttribute("aria-checked")).toBe("true");
    fireEvent.keyDown(optA, { key: "Home" });
    expect(optA.getAttribute("aria-checked")).toBe("true");
  });

  it("AskUserCard and SamplingCard safely ignore late settlement after unmount", async () => {
    const askGate = deferred<string | null>();
    const askRender = render(
      <AskUserCard
        ask={{
          id: "ask_unmount",
          callId: "c1",
          questions: [{ id: "q1", header: "", question: "Name?", multi: false, options: [] }],
        }}
        onAnswer={() => askGate.promise}
      />,
    );
    fireEvent.change(screen.getByTestId("ask-user-text-q1"), { target: { value: "Alex" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    askRender.unmount();
    await act(async () => {
      askGate.resolve("late error");
    });

    const sampGate = deferred<boolean>();
    const sampRender = render(
      <SamplingCard
        ask={{
          kind: "sampling",
          id: "samp_unmount",
          callId: "c1",
          pack: "Docs",
          system: "",
          messages: [{ role: "user", text: "Summarize" }],
          more: 0,
          maxTokens: 100,
          model: "anthropic",
          modelId: "claude-sonnet",
        }}
        onDecide={() => sampGate.promise}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Allow once" }));
    sampRender.unmount();
    await act(async () => {
      sampGate.resolve(false);
    });
  });

  it("all 5 dynamic inline errors carry role=\"alert\" (MissionOutput, RoomTranscript, ModelMenu, chat/page)", async () => {
    // 1 & 2: MissionOutput stopNote + actNote
    const missionSrc = readDashboardSource("components/agents/mission/MissionOutput.tsx");
    expect(missionSrc).toContain('{stopNote && <div role="alert" className="mt-1 text-[12px] text-tone-danger">{stopNote}</div>}');
    expect(missionSrc).toContain('<div role="alert" data-testid="mission-action-note" className="mt-1 text-[12px] text-tone-danger">');

    // 3: RoomTranscript m.error rendered live with role="alert"
    globalThis.fetch = vi.fn(async () =>
      jsonResponse({
        thread: "room_1",
        messages: [{ speaker: "jarvis", content: "", error: "Model timed out", at: "2026-01-01T00:00:00Z" }],
      }),
    ) as typeof fetch;
    render(<RoomTranscript thread="room_1" onRail={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Model timed out");

    // 4: ModelMenu cliUpdate error
    const modelMenuSrc = readDashboardSource("components/chat/ModelMenu.tsx");
    expect(modelMenuSrc).toContain('<p role="alert" className="mt-1 text-tone-danger">{cliUpdate}</p>');

    // 5: chat/page.tsx panel-error-label
    const chatSrc = readDashboardSource("app/chat/page.tsx");
    expect(chatSrc).toContain('<span role="alert" data-testid="panel-error-label" className="text-tone-danger">');
  });
});

/* ========================================================================== */
/*  Review-bounce regressions (#1207): concurrency, ABA & cold-start hangs    */
/* ========================================================================== */

describe("C16 Review-Bounce Regressions (#1207)", () => {
  it("Item 1 (PluginsExtras): daemonEpoch & reload events never collide with in-flight mutations, and copy-secret checks drawerGen", async () => {
    const createGate = deferred<Response>();
    const reloadGate = deferred<Response>();
    const copyGate = deferred<"copied" | "unavailable">();
    let tokenGets = 0;
    let scriptGets = 0;
    let failInitialTokens = true;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.includes("/mcpserver/tokens") && method === "GET") {
        tokenGets += 1;
        if (failInitialTokens) return jsonResponse({ detail: "booting" }, 503);
        return jsonResponse({
          tokens: [{ id: "tok_minted", label: "AfterCreate", capabilities: ["memory"], local_only: true }],
          endpoint_url: "http://127.0.0.1:8787/mcp",
        });
      }
      if (url.includes("/mcpserver/tokens") && method === "POST") {
        return createGate.promise;
      }
      if (url.includes("/plugins/custom-tools/reload") && method === "POST") {
        return reloadGate.promise;
      }
      if (url.includes("/plugins/custom-tools") && method === "GET") {
        scriptGets += 1;
        return jsonResponse({ directory: "C:\\tools", tools: [], errors: [] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PluginsExtras />
      </DaemonEpochContext.Provider>,
    );

    // 1a. Open Keys drawer -> cold-start 503 leaves keysLoaded=false, keysLoadError!=null.
    const keysDrawer = screen.getByTestId("plugins-local-keys-drawer") as HTMLDetailsElement;
    keysDrawer.open = true;
    fireEvent(keysDrawer, new Event("toggle"));
    await screen.findByTestId("plugins-keys-error");
    const getsBeforeCreate = tokenGets;

    // Submit Create key while in error/unloaded state.
    const labelInput = screen.getByTestId("plugins-key-label-input");
    fireEvent.change(labelInput, { target: { value: "AfterCreate" } });
    fireEvent.submit(labelInput.closest("form")!);
    const createBtn = screen.getByTestId("plugins-key-create-submit") as HTMLButtonElement;
    expect(createBtn.disabled).toBe(true);

    // Daemon reconnects MID-MUTATION -> must NOT call loadKeys() or unlock createBtn!
    failInitialTokens = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PluginsExtras />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(tokenGets).toBe(getsBeforeCreate);
    expect(createBtn.disabled).toBe(true);

    // Mutation resolves -> its own post-mutation refresh succeeds & populates minted secret.
    await act(async () => {
      createGate.resolve(
        jsonResponse({
          id: "tok_minted",
          label: "AfterCreate",
          token: "sk-copy-once-secret",
          endpoint_url: "http://127.0.0.1:8787/mcp",
        }),
      );
    });
    await screen.findByTestId("plugins-key-once-banner");
    await waitFor(() => expect(createBtn.textContent).not.toContain("Creating"));
    expect((screen.getByTestId("plugins-key-revoke-tok_minted") as HTMLButtonElement).disabled).toBe(false);
    expect(tokenGets).toBe(getsBeforeCreate + 1);

    // 1b. Click Copy on minted secret, collapse & reopen Keys drawer BEFORE copy resolves ->
    // stale copy must NOT set copiedSecret or error on the reopened drawer.
    copyPlainMock.mockImplementationOnce(() => copyGate.promise);
    fireEvent.click(screen.getByTestId("plugins-key-copy"));
    keysDrawer.open = false;
    fireEvent(keysDrawer, new Event("toggle"));
    keysDrawer.open = true;
    fireEvent(keysDrawer, new Event("toggle"));
    await act(async () => {
      copyGate.resolve("copied");
    });
    expect(screen.queryByTestId("plugins-key-once-banner")).toBeNull();

    // 1c. Scripts drawer: CUSTOM_TOOLS_RELOADED_EVENT while handleReloadScripts is in flight
    // must NOT trigger loadScripts() or unlock Reload mid-flight.
    const scriptsDrawer = screen.getByTestId("plugins-custom-tools-drawer") as HTMLDetailsElement;
    scriptsDrawer.open = true;
    fireEvent(scriptsDrawer, new Event("toggle"));
    await screen.findByTestId("plugins-custom-tools-empty");
    const scriptGetsBeforeReload = scriptGets;

    const reloadBtn = screen.getByTestId("plugins-custom-tools-reload") as HTMLButtonElement;
    fireEvent.click(reloadBtn);
    expect(reloadBtn.disabled).toBe(true);

    act(() => {
      window.dispatchEvent(new Event(CUSTOM_TOOLS_RELOADED_EVENT));
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(scriptGets).toBe(scriptGetsBeforeReload);
    expect(reloadBtn.disabled).toBe(true);

    await act(async () => {
      reloadGate.resolve(jsonResponse({ total: 0, errors: [] }));
    });
    await waitFor(() => expect(reloadBtn.disabled).toBe(false));
  });

  it("Item 2 (useProjectFilesState): retries in-flight cold-start GET on daemonEpoch advance and ignores stale rejection + unmount", async () => {
    const hungGate = deferred<Response>();
    let calls = 0;
    globalThis.fetch = vi.fn(async () => {
      calls += 1;
      if (calls === 1) return hungGate.promise;
      return jsonResponse({
        root: "C:\\proj",
        files: [{ path: "C:\\proj\\readme.md", rel: "readme.md", name: "readme.md", mtime: 100 }],
        folders: [],
      });
    }) as typeof fetch;

    let epoch = 0;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );
    const { result, rerender, unmount } = renderHook(() => useProjectFilesState(true, "C:\\proj"), { wrapper });
    await waitFor(() => expect(calls).toBe(1));

    // Reconnect while request #1 is STILL hanging in flight -> must fire request #2 immediately!
    epoch = 1;
    rerender();
    await waitFor(() => expect(result.current.listing?.files[0]?.name).toBe("readme.md"));
    expect(calls).toBe(2);
    expect(result.current.failed).toBe(false);

    // Late rejection of stale request #1 must NOT clobber loaded listing into failed=true!
    await act(async () => {
      hungGate.reject(new Error("cold start aborted"));
    });
    expect(result.current.listing?.files[0]?.name).toBe("readme.md");
    expect(result.current.failed).toBe(false);

    // Subsequent epoch advance after successful load must NOT spuriously refetch.
    epoch = 2;
    rerender();
    await act(async () => {
      await Promise.resolve();
    });
    expect(calls).toBe(2);

    // Unmount cleanup cancels in-flight fetch cleanly.
    unmount();
  });

  it("Item 3 (useLivePlan): fresh fetch on epoch advance while cold-start pending, and ABA s1->null->s1 drops stale null", async () => {
    const coldGate = deferred<Response>();
    const visit1Gate = deferred<Response>();
    let calls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/sessions/s_hang_1/plan")) {
        calls += 1;
        if (calls === 1) return coldGate.promise;
        return jsonResponse({ steps: [{ goal: "Fresh post-reconnect step", state: "running" }] });
      }
      if (url.includes("/sessions/s_aba_1/plan")) {
        calls += 1;
        if (calls === 1) return visit1Gate.promise;
        return jsonResponse({ steps: [{ goal: "Visit 2 plan", state: "running" }] });
      }
      return jsonResponse({});
    }) as typeof fetch;

    // 3a. Cold-start hanging promise -> daemonEpoch advances -> fresh request wins, late stale 503/null dropped.
    let epoch = 0;
    const wrapEpoch = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );
    const h1 = renderHook(() => useLivePlan({ session: "s_hang_1", events: [], eager: true }), {
      wrapper: wrapEpoch,
    });
    await waitFor(() => expect(calls).toBe(1));

    epoch = 1;
    h1.rerender();
    await waitFor(() => expect(h1.result.current?.steps[0]?.goal).toBe("Fresh post-reconnect step"));
    expect(calls).toBe(2);

    await act(async () => {
      coldGate.resolve(jsonResponse({ detail: "stale 404" }, 404));
    });
    expect(h1.result.current?.steps[0]?.goal).toBe("Fresh post-reconnect step");
    h1.unmount();

    // 3b. ABA: s_aba_1 -> null -> s_aba_1; visit 2 resolves first, stale visit 1 null must NOT clobber it.
    calls = 0;
    let sess: string | null = "s_aba_1";
    const h2 = renderHook(() => useLivePlan({ session: sess, events: [], eager: true }));
    await waitFor(() => expect(calls).toBe(1));

    sess = null;
    h2.rerender();
    setIjToken("");
    sess = "s_aba_1";
    h2.rerender();
    await waitFor(() => expect(h2.result.current?.steps[0]?.goal).toBe("Visit 2 plan"));

    await act(async () => {
      visit1Gate.resolve(jsonResponse({ detail: "old visit 404" }, 404));
    });
    expect(h2.result.current?.steps[0]?.goal).toBe("Visit 2 plan");
    h2.unmount();
  });

  it("Item 4 (chat/page homeReadiness): guards homeReadinessAskedRef reset in catch with if (alive)", () => {
    const src = readDashboardSource("app/chat/page.tsx");
    expect(src).toContain("if (alive) homeReadinessAskedRef.current = false;");
  });

  it("Item 5 (ReplyChanges): recovers when cold-start GET is in flight across epoch advance and avoids cross-key reload leak", async () => {
    const origIO = globalThis.IntersectionObserver;
    class ImmediateIO {
      cb: IntersectionObserverCallback;
      constructor(cb: IntersectionObserverCallback) {
        this.cb = cb;
      }
      observe(el: Element) {
        this.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry], this as never);
      }
      disconnect() {}
      unobserve() {}
      takeRecords() {
        return [];
      }
      root = null;
      rootMargin = "";
      thresholds = [];
    }
    globalThis.IntersectionObserver = ImmediateIO as unknown as typeof IntersectionObserver;

    try {
      // 5a. Cold-start request still in flight when daemonEpoch advances -> retries after rejection!
      const askHang = { turnIds: ["turn_hang_1"], threadId: "th_hang_1" };
      forgetReplyChanges(askHang);
      const hangGate = deferred<Response>();
      let hangCalls = 0;
      globalThis.fetch = vi.fn(async () => {
        hangCalls += 1;
        if (hangCalls === 1) return hangGate.promise;
        return jsonResponse({
          stamped: true,
          groups: [
            {
              source: { kind: "chat", name: "In chat", id: "chat", href: "/chat" },
              rows: [
                {
                  id: "c1",
                  at: "2026-01-01T00:00:00+00:00",
                  clock: "12:00 am",
                  kind: "file",
                  target: "recovered.ts",
                  what: "edited a file: recovered.ts",
                  state: "can",
                },
              ],
            },
          ],
          cannot: [],
          more: false,
        });
      }) as typeof fetch;

      const r1 = render(
        <DaemonEpochContext.Provider value={0}>
          <ReplyChanges turn={null} ask={askHang} />
        </DaemonEpochContext.Provider>,
      );
      await waitFor(() => expect(hangCalls).toBe(1));

      // Epoch advances while request #1 is still in flight.
      r1.rerender(
        <DaemonEpochContext.Provider value={1}>
          <ReplyChanges turn={null} ask={askHang} />
        </DaemonEpochContext.Provider>,
      );

      // Request #1 now rejects -> ReplyChanges must immediately fire fresh request #2 and render!
      await act(async () => {
        hangGate.reject(new Error("cold start fail"));
      });
      await waitFor(() => expect(screen.getByText(/Changed 1 file/)).toBeTruthy());
      expect(hangCalls).toBe(2);
      r1.unmount();

      // 5b. Cross-key leak: Reply A fails, row switches to Reply B (succeeds), epoch advances -> Reply B NOT reloaded!
      const askA = { turnIds: ["turn_leak_A"], threadId: "th_leak" };
      const askB = { turnIds: ["turn_leak_B"], threadId: "th_leak" };
      forgetReplyChanges(askA);
      forgetReplyChanges(askB);
      let bCalls = 0;
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("turn_leak_A")) return jsonResponse({ detail: "fail A" }, 503);
        if (url.includes("turn_leak_B")) {
          bCalls += 1;
          return jsonResponse({
            stamped: true,
            groups: [
              {
                source: { kind: "chat", name: "In chat", id: "chat", href: "/chat" },
                rows: [
                  {
                    id: "c2",
                    at: "2026-01-01T00:00:00+00:00",
                    clock: "12:00 am",
                    kind: "file",
                    target: "b.ts",
                    what: "edited a file: b.ts",
                    state: "can",
                  },
                ],
              },
            ],
            cannot: [],
            more: false,
          });
        }
        return jsonResponse({});
      }) as typeof fetch;

      const r2 = render(
        <DaemonEpochContext.Provider value={0}>
          <ReplyChanges turn={null} ask={askA} />
        </DaemonEpochContext.Provider>,
      );
      await act(async () => {
        await Promise.resolve();
      });

      r2.rerender(
        <DaemonEpochContext.Provider value={0}>
          <ReplyChanges turn={null} ask={askB} />
        </DaemonEpochContext.Provider>,
      );
      await waitFor(() => expect(bCalls).toBe(1));

      // Epoch advances after B loaded cleanly -> B must NOT be evicted or re-fetched!
      r2.rerender(
        <DaemonEpochContext.Provider value={1}>
          <ReplyChanges turn={null} ask={askB} />
        </DaemonEpochContext.Provider>,
      );
      await act(async () => {
        await Promise.resolve();
      });
      expect(bCalls).toBe(1);
    } finally {
      globalThis.IntersectionObserver = origIO;
    }
  });

  it("Item 6 (MissionOutput & RewindList): redirectAsk/stop block cross-mission & ABA leaks; RewindList keeps open RewindControl across routine epoch advance", async () => {
    const denyGate = deferred<Response>();
    const cancelGate1 = deferred<Response>();
    const cancelGate2 = deferred<Response>();
    let cancelCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.includes("/chat/approvals/appr_A") && method === "POST") return denyGate.promise;
      if (url.includes("/sessions/m_aba/cancel") && method === "POST") {
        cancelCalls += 1;
        return cancelCalls === 1 ? cancelGate1.promise : cancelGate2.promise;
      }
      if (url.includes("/plan")) return jsonResponse({ steps: [] });
      if (url.includes("/models")) return jsonResponse({ models: [] });
      return jsonResponse({});
    }) as typeof fetch;

    const liveSnap = {
      coordinator: "",
      coordinatorPhase: "",
      coordinatorNarration: "",
      members: {},
      toolCounts: {},
      lastEventAt: 0,
    };
    const liveStore = {
      subscribe: () => () => {},
      get: () => liveSnap,
    } as unknown as MissionLiveStore;

    const mkView = (id: string, withApproval: boolean, status = "running") =>
      ({
        session: {
          id,
          project_id: "p1",
          objective: `Mission ${id}`,
          task: `Mission ${id}`,
          status,
          continued_as: null,
          goal_id: null,
          interrupted: false,
        },
        progress: { done: status === "completed" ? 1 : 0, total: 1 },
        coordinator: {
          name: "Jarvis",
          waiting_on: withApproval
            ? { approval_id: "appr_A", tool: "shell", args: {}, why: "Run cmd" }
            : null,
        },
        members: [],
        team: [],
        deliverable: { text: "", documents: [], worklist: null },
      }) as unknown as Parameters<typeof MissionOutput>[0]["view"];

    const onChanged = vi.fn();
    const onOpen = vi.fn();
    const mRender = render(
      <MissionOutput view={mkView("m_A", true)} liveStore={liveStore} objective="Mission m_A" onChanged={onChanged} onOpen={onOpen} />,
    );

    // 6a. Start redirect-after-deny on Mission A, switch to Mission B (completed so Ask for changes box exists) BEFORE deny resolves.
    fireEvent.click(screen.getByTestId("approval-redirect"));
    fireEvent.change(screen.getByTestId("approval-redirect-input"), { target: { value: "Do plan B for A" } });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));

    mRender.rerender(
      <MissionOutput view={mkView("m_B", false, "completed")} liveStore={liveStore} objective="Mission m_B" onChanged={onChanged} onOpen={onOpen} />,
    );

    await act(async () => {
      denyGate.resolve(jsonResponse({ ok: true }));
    });
    expect(screen.queryByTestId("mission-redirect-note")).toBeNull();
    const followupBox = screen.queryByRole("textbox") as HTMLTextAreaElement | null;
    if (followupBox) expect(followupBox.value).toBe("");

    // 6b. ABA m_aba -> m_other -> m_aba while stop #1 is in flight -> stale stop #1 must NOT fire onChanged or unlock stop #2!
    mRender.rerender(
      <MissionOutput view={mkView("m_aba", false, "running")} liveStore={liveStore} objective="ABA" onChanged={onChanged} onOpen={onOpen} />,
    );
    fireEvent.click(screen.getByTestId("mission-stop"));
    expect((screen.getByTestId("mission-stop") as HTMLButtonElement).disabled).toBe(true);

    mRender.rerender(
      <MissionOutput view={mkView("m_other", false, "running")} liveStore={liveStore} objective="Other" onChanged={onChanged} onOpen={onOpen} />,
    );
    mRender.rerender(
      <MissionOutput view={mkView("m_aba", false, "running")} liveStore={liveStore} objective="ABA" onChanged={onChanged} onOpen={onOpen} />,
    );
    fireEvent.click(screen.getByTestId("mission-stop"));
    expect(cancelCalls).toBe(2);
    expect((screen.getByTestId("mission-stop") as HTMLButtonElement).disabled).toBe(true);

    // Resolve stale visit-1 cancel -> must NOT call onChanged and must NOT unlock visit-2 stop button!
    await act(async () => {
      cancelGate1.resolve(jsonResponse({ ok: true }));
    });
    expect(onChanged).not.toHaveBeenCalled();
    expect((screen.getByTestId("mission-stop") as HTMLButtonElement).disabled).toBe(true);

    await act(async () => {
      cancelGate2.resolve(jsonResponse({ ok: true }));
    });
    expect(onChanged).toHaveBeenCalledTimes(1);
    mRender.unmount();

    // 6c. RewindList: once points loaded cleanly, daemonEpoch advance keeps open RewindControl confirm mounted!
    let listCalls = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/rewind?to=")) {
        return jsonResponse({
          to: "u1",
          question: "First prompt",
          turns: ["u1"],
          files: [],
          problems: [],
          commands: [],
          can_rewind: true,
        });
      }
      if (url.includes("/rewind")) {
        listCalls += 1;
        return jsonResponse({
          checkpoints: [{ turn_id: "u1", question: "First prompt", files: 1, commands: 0 }],
        });
      }
      return jsonResponse({});
    }) as typeof fetch;

    const rList = render(
      <DaemonEpochContext.Provider value={0}>
        <RewindList threadId="th_keep" disabled={false} onRewound={vi.fn()} onTouched={vi.fn()} onClose={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    const rewindStart = await screen.findByTestId("rewind-start");
    fireEvent.click(rewindStart);
    await screen.findByTestId("rewind-confirm-button");

    // Routine reconnect advances daemonEpoch -> confirm dialog MUST stay mounted!
    rList.rerender(
      <DaemonEpochContext.Provider value={1}>
        <RewindList threadId="th_keep" disabled={false} onRewound={vi.fn()} onTouched={vi.fn()} onClose={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.getByTestId("rewind-confirm-button")).toBeTruthy();
    await waitFor(() => expect(listCalls).toBe(2));
    expect(screen.getByTestId("rewind-confirm-button")).toBeTruthy();
  });

  it("Item 7: SignInNeededStrip resets & guards across paneId switch; AskUserCard, SamplingCard, RewindControl, ProjectTasks & BuildCodeView.steer block ABA races", async () => {
    // 7a. SignInNeededStrip: switch p1 -> p2 while signin POST is in flight -> resets busy & drops stale onOpened!
    resetContinueMemory();
    const signInGate = deferred<Response>();
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/signin")) return signInGate.promise;
      if (url.includes("/terminals")) return jsonResponse({ terminals: [{ id: "t-signin-1", shell: "pwsh" }] });
      return jsonResponse({});
    }) as typeof fetch;

    const onOpened = vi.fn();
    const signInNeed = {
      line: "Login expired",
      since: "2026-01-01T00:00:00Z",
      account: { id: "acc_1", title: "Work" },
    };
    const sRender = render(
      <ResumeFailedStrip paneId="p1" failed={null} signIn={signInNeed} accounts={null} onOpened={onOpened} />,
    );
    fireEvent.click(screen.getByTestId("pane-sign-in-p1"));
    expect((screen.getByTestId("pane-sign-in-p1") as HTMLButtonElement).disabled).toBe(true);

    sRender.rerender(
      <ResumeFailedStrip paneId="p2" failed={null} signIn={signInNeed} accounts={null} onOpened={onOpened} />,
    );
    expect((screen.getByTestId("pane-sign-in-p2") as HTMLButtonElement).disabled).toBe(false);

    await act(async () => {
      signInGate.resolve(jsonResponse({ terminal_id: "t-signin-1" }));
    });
    expect(onOpened).not.toHaveBeenCalled();
    sRender.unmount();

    // 7b. AskUserCard ABA a1 -> a2 -> a1: stale visit-1 error must NOT mutate or unlock visit-2!
    const askGate1 = deferred<string | null>();
    const askGate2 = deferred<string | null>();
    let askCalls = 0;
    const mkAsk = (id: string) => ({
      id,
      callId: "c1",
      questions: [{ id: "q1", header: "", question: "Answer?", multi: false, options: [] }],
    });
    const onAnswer = vi.fn(() => {
      askCalls += 1;
      return askCalls === 1 ? askGate1.promise : askGate2.promise;
    });
    const aRender = render(<AskUserCard ask={mkAsk("a1")} onAnswer={onAnswer} />);
    fireEvent.change(screen.getByTestId("ask-user-text-q1"), { target: { value: "First" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    aRender.rerender(<AskUserCard ask={mkAsk("a2")} onAnswer={onAnswer} />);
    aRender.rerender(<AskUserCard ask={mkAsk("a1")} onAnswer={onAnswer} />);
    fireEvent.change(screen.getByTestId("ask-user-text-q1"), { target: { value: "Second" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(askCalls).toBe(2);

    await act(async () => {
      askGate1.resolve("stale visit 1 error");
    });
    expect(screen.queryByText("stale visit 1 error")).toBeNull();
    // Visit 2 is still in flight -> button remains disabled.
    expect((screen.getByRole("button", { name: /sending/i }) as HTMLButtonElement).disabled).toBe(true);
    aRender.unmount();

    // 7c. SamplingCard ABA s1 -> s2 -> s1: stale visit-1 false must NOT unlock visit-2 or show stale error!
    const sampGate1 = deferred<boolean>();
    const sampGate2 = deferred<boolean>();
    let sampCalls = 0;
    const mkSamp = (id: string) => ({
      kind: "sampling" as const,
      id,
      callId: "c1",
      pack: "Docs",
      system: "",
      messages: [{ role: "user" as const, text: "Ping" }],
      more: 0,
      maxTokens: 100,
      model: "anthropic",
      modelId: "claude-sonnet",
    });
    const onDecide = vi.fn(() => {
      sampCalls += 1;
      return sampCalls === 1 ? sampGate1.promise : sampGate2.promise;
    });
    const scRender = render(<SamplingCard ask={mkSamp("s1")} onDecide={onDecide} />);
    fireEvent.click(screen.getByRole("button", { name: "Allow once" }));

    scRender.rerender(<SamplingCard ask={mkSamp("s2")} onDecide={onDecide} />);
    scRender.rerender(<SamplingCard ask={mkSamp("s1")} onDecide={onDecide} />);
    fireEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(sampCalls).toBe(2);

    await act(async () => {
      sampGate1.resolve(false);
    });
    expect(screen.queryByText("That did not go through. Try again.")).toBeNull();
    expect((screen.getByRole("button", { name: /allowing/i }) as HTMLButtonElement).disabled).toBe(true);
    scRender.unmount();

    // 7d. RewindControl ABA (t1, u1) -> (t2, u1) -> (t1, u1): stale visit-1 preview must NOT open confirm on visit 2!
    const rwGate1 = deferred<Response>();
    const rwGate2 = deferred<Response>();
    let rwCalls = 0;
    globalThis.fetch = vi.fn(async () => {
      rwCalls += 1;
      return rwCalls === 1 ? rwGate1.promise : rwGate2.promise;
    }) as typeof fetch;
    const rwRender = render(<RewindControl shown threadId="t1" turnId="u1" onRewound={vi.fn()} />);
    fireEvent.click(screen.getByTestId("rewind-start"));

    rwRender.rerender(<RewindControl shown threadId="t2" turnId="u1" onRewound={vi.fn()} />);
    setIjToken("");
    rwRender.rerender(<RewindControl shown threadId="t1" turnId="u1" onRewound={vi.fn()} />);
    fireEvent.click(screen.getByTestId("rewind-start"));
    expect(rwCalls).toBe(2);

    await act(async () => {
      rwGate1.resolve(
        jsonResponse({
          to: "u1",
          question: "Stale Q",
          turns: ["u1"],
          files: [],
          problems: [],
          commands: [],
          can_rewind: true,
        }),
      );
    });
    // Visit 2 is still reading -> confirm button from stale visit 1 must NOT appear!
    expect(screen.queryByTestId("rewind-confirm-button")).toBeNull();
    // Visit 2 resolving DOES open confirm button!
    await act(async () => {
      rwGate2.resolve(
        jsonResponse({
          to: "u1",
          question: "Fresh Q",
          turns: ["u1"],
          files: [],
          problems: [],
          commands: [],
          can_rewind: true,
        }),
      );
    });
    await screen.findByTestId("rewind-confirm-button");
    rwRender.unmount();

    // 7e. ProjectTasks.cancelRun ABA & BuildCodeView.steer genRef pins.
    const ptSrc = readDashboardSource("components/project/ProjectTasks.tsx");
    expect(ptSrc).toContain("const cancelSeqRef = useRef(0);");
    expect(ptSrc).toContain("if (seq === cancelSeqRef.current && projectIdRef.current === targetProject)");

    const bcSrc = readDashboardSource("components/buildCode/BuildCodeView.tsx");
    expect(bcSrc).toContain("const startedGen = genRef.current;");
    expect(bcSrc).toContain("if (genRef.current === startedGen && sessionRef.current?.id === startedSessionId)");
  });
});
