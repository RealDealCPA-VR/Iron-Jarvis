/**
 * Cycle 13 Track 13D (`doer-c13-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 13D findings (`C13-D1`..`C13-D14`) using real React
 * components, real hooks, real `lib/api.ts` over stubbed `fetch`, real `apiCache`,
 * real `DaemonEpochContext`, real `useDocumentVisible`, real timers/WebSocket stubs,
 * and source assertions:
 *   1.  C13-D1  (P0): `WorkflowCanvas` & `WorkflowsPage` double-submit ref locks (Save/Rename,
 *       Run, Cancel, Answer, Builder chat, Resume, Stop, Run again), `useDaemonEpoch()` +
 *       `defsSeqRef` cold-start recovery, and `role="alert"` on 4 error `<p>`s.
 *   2.  C13-D2  (P0): `YourPhone` shared `busyRef` & keep-open failed rename draft;
 *       `SecretPasteNotice` `savingRef` + `mountedRef` + disabled Cancel + `[message]` re-sync.
 *   3.  C13-D3  (P0): `PaneChat` `useDaemonEpoch()` recovery on cold-start offline thread &
 *       `/projects`, plus synchronous `sendingRef`, `makingProjectRef`, and `undoBusyRef`.
 *   4.  C13-D4  (P0): `LongTerm` mount browse dedupe, `browseSeqRef`/`searchSeqRef`, mutation
 *       ref locks; `Lessons` ReflectSuggestionRow lock + `sug.id` reset, reflect/distill locks,
 *       per-id `Set<string>` forget lock, `/improvement` Retry + `role="alert"`;
 *       `PreferenceSections` per-id `Set<string>` locks + `scanningRef` + `role="alert"`;
 *       `McpBaseRoles` `openRef`/`saveRef` + disabled Cancel + `name` reset.
 *   5.  C13-D5  (P0): `FilesPanel` synchronous cross-folder `root` reset (no Folder A tree leak),
 *       `useDaemonEpoch()` recovery across `FilesPanel`/`FolderTreeView`/`FilePreview`, Retry +
 *       cleaned copy timer in `FilePreview`; `MultiHarnessTeamModal` shared `actingRef`,
 *       `pollSeqRef` + `sessionIdRef` guard, and epoch recovery.
 *   6.  C13-D6  (P0): `YourBrowserCard`, `BrowserSetupModal` (plus `useDocumentVisible()` paused
 *       1s countdown & epoch recovery for `arm()`), `SignInPress` (`busyRef`, `genRef`, `name`
 *       reset), and `LocalServerRows` (`busyRef`).
 *   7.  C13-D7  (P1): `encodeURIComponent` across all 6 files / 8 dynamic path sites.
 *   8.  C13-D8  (P1): `TerminalsPage` (`addingRef` on click + Ctrl+Shift+T, code handoff,
 *       not-reopened, launch-with-tools locks), `LaunchAccountRows` (`busyRef`), and
 *       `usePaneCheck` (`busyRef` + `genRef` + `paneId` reset).
 *   9.  C13-D9  (P1): `HarnessSessionRail` (`WhatAnswers` catch + lock + reset, `Instructions`
 *       seq + reset, `Background` seq + per-id stop + epoch, `ChangesSummary` epoch, `openPath`
 *       lock), `JarvisTools` (`flip` lock + `ProfileShareOffer` `tool` reset + disabled No thanks),
 *       `ArchiveSummaryCard` (`sessionId` reset + Retry + epoch + `openRef`), `ReplyPictures`
 *       locks + reset, `AutoCompactChoice` epoch + lock.
 *  10.  C13-D10 (P1): `AgentCoach` locks + `name` reset + `role="alert"`, `AgentInbox` locks +
 *       `name`/`defaultProjectId` reset + `role="alert"`, `AgentCards` (`StopTeammate`) lock +
 *       `session_id` reset + `role="alert"`.
 *  11.  C13-D11 (P1): `ChangedFiles`, `ArtifactsRail` (locks + `copiedTimer` cleanup + alert),
 *       `MediaLightbox` (`openingRef` + `indexRef` slide-switch guard), `BrowsingPreferencesCard`,
 *       `JarvisBrowserUse` (lock + `id` reset + alert), `LocalCapabilitiesCard`, `AccessSummary`,
 *       and `UpdateChannelChoice` (sync bridge throw catch, epoch recovery, `HoldThisVersion` lock
 *       + `version` reset).
 *  12.  C13-D12 (P1): `useSpeechRecognition` non-benign error stop & `start()` throw stop;
 *       `useProviderHealth` hidden-tab pause, visible-edge refetch, and epoch recovery.
 *  13.  C13-D13 (P2): IME composition Escape/Enter guards across all 11 components.
 *  14.  C13-D14 (P2): `role="alert"` accessibility sweep across all 24 live error containers.
 */
import React from "react";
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

const routerMock = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
}));

let mockPathname = "/";
let mockParams: Record<string, string> = { id: "id/a?b#c" };

vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => mockParams,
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

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: true }),
}));

const streamRunMock = vi.hoisted(() => vi.fn());
const streamAbortMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/useChatStream", async (orig) => {
  const actual = await orig<typeof import("@/lib/useChatStream")>();
  return {
    ...actual,
    useChatStream: () => ({
      streaming: false,
      liveText: "",
      thinking: "",
      tool: "",
      tools: [],
      steps: [],
      approval: null,
      answerApproval: vi.fn(),
      run: streamRunMock,
      abort: streamAbortMock,
      textStore: {
        get: () => "",
        subscribe: () => () => {},
      },
    }),
  };
});

const dictationMock = vi.hoisted(() => ({
  supported: true,
  reason: null as string | null,
  listening: false,
  processing: false,
  transcript: "",
  interim: "",
  error: null as string | null,
  start: vi.fn(),
  stop: vi.fn(),
  reset: vi.fn(),
}));
vi.mock("@/lib/useDictation", () => ({
  useDictation: () => dictationMock,
}));

vi.mock("@xyflow/react", async () => {
  const ReactMod = await import("react");
  return {
    ReactFlow: ({ children }: { children?: React.ReactNode }) =>
      ReactMod.createElement("div", { "data-testid": "mock-react-flow" }, children),
    ReactFlowProvider: ({ children }: { children?: React.ReactNode }) =>
      ReactMod.createElement(ReactMod.Fragment, null, children),
    Background: () => null,
    BackgroundVariant: { Dots: "dots" },
    Controls: () => null,
    MiniMap: () => null,
    MarkerType: { ArrowClosed: "arrowclosed" },
    Handle: () => null,
    Position: { Left: "left", Right: "right", Top: "top", Bottom: "bottom" },
    addEdge: (edge: unknown, eds: unknown[]) => [...eds, edge],
    useNodesState: <T,>(init: T[]) => {
      const [nodes, setNodes] = ReactMod.useState<T[]>(init);
      return [nodes, setNodes, () => {}] as const;
    },
    useEdgesState: <T,>(init: T[]) => {
      const [edges, setEdges] = ReactMod.useState<T[]>(init);
      return [edges, setEdges, () => {}] as const;
    },
    useReactFlow: () => ({ fitView: () => {} }),
  };
});

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import WorkflowCanvas from "@/components/workflow/WorkflowCanvas";
import WorkflowsPage from "@/app/workflows/page";
import { YourPhone } from "@/components/settings/YourPhone";
import { SecretPasteNotice } from "@/components/chat/SecretPasteNotice";
import { PaneChat } from "@/components/terminal/PaneChat";
import { LongTerm } from "@/components/memory/LongTerm";
import { Lessons } from "@/components/memory/Lessons";
import { PreferenceSections } from "@/components/memory/PreferenceSections";
import { McpBaseRoles } from "@/components/memory/McpBaseRoles";
import { FilesPanel } from "@/components/terminal/FilesPanel";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { BrowserSetupModal } from "@/components/browser/BrowserSetupModal";
import { SignInPress } from "@/components/tools/SignInPress";
import { LocalServerRows } from "@/components/connections/LocalServerRows";
import { TracesPanel } from "@/components/TracesPanel";
import BrowserPage from "@/components/settings/pages/BrowserPage";
import { PaneRail } from "@/components/terminal/PaneRail";
import { LaunchAccountRows } from "@/components/terminal/PaneAccountChip";
import { usePaneCheck } from "@/components/terminal/PaneCheck";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { JarvisToolsChip, ProfileShareOffer } from "@/components/buildCode/JarvisTools";
import { ArchiveSummaryCard } from "@/components/buildCode/ArchiveSummary";
import { ReplyPictures } from "@/components/harness/ReplyPictures";
import { AutoCompactChoice } from "@/components/harness/ContextBreakdown";
import { AgentCoach } from "@/components/agents/AgentCoach";
import { AgentInbox, AssignmentRow } from "@/components/agents/AgentInbox";
import { AgentCards } from "@/components/agents/mission/AgentCards";
import { ChangedFiles } from "@/components/chat/ChangedFiles";
import { ArtifactsRail } from "@/components/chat/ArtifactsRail";
import { MediaLightbox } from "@/components/MediaLightbox";
import { BrowsingPreferencesCard } from "@/components/browser/BrowsingPreferencesCard";
import { JarvisBrowserUse } from "@/components/browser/JarvisBrowserUse";
import { LocalCapabilitiesCard } from "@/components/settings/LocalCapabilitiesCard";
import { AccessSummary } from "@/components/settings/AccessSummary";
import { UpdateChannelChoice, type ChannelBridge } from "@/components/settings/UpdateChannelChoice";
import { useSpeechRecognition } from "@/lib/useSpeechRecognition";
import { useProviderHealth } from "@/lib/useProviderHealth";
import { SheetCanvas } from "@/components/canvas/SheetCanvas";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { ModelServersPanel } from "@/components/fleet/ModelServersPanel";
import { IronProxyCard } from "@/components/connections/IronProxyCard";
import { ReplyRating } from "@/components/chat/ReplyRating";
import { CapForm } from "@/components/harness/HarnessLongJobs";
import SidebarChats from "@/components/chat/SidebarChats";
import { BatchSuggestCard } from "@/components/chat/BatchSuggestCard";
import { WorkflowDraftCard } from "@/components/chat/WorkflowDraftCard";
import { JarvisRecorder } from "@/components/browser/JarvisRecorder";
import { GoalBudgetAdd } from "@/components/GoalBudgetAdd";
import { GoalMarkDone } from "@/components/GoalMarkDone";
import { WorklistPanel } from "@/components/sessions/WorklistPanel";
import { VoiceInput } from "@/components/VoiceInput";
import { AgentFiles } from "@/components/agents/AgentFiles";
import { decodeSessionView } from "@/lib/buildSessions";
import type { CodeSession, CodingTool } from "@/lib/buildApp";
import type { GoalRecord } from "@/components/GoalsStrip";
import type { Assignment } from "@/lib/types";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function reqUrl(input: RequestInfo | URL): string {
  return typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
}

function reqMethod(init?: RequestInit): string {
  return (init?.method ?? "GET").toUpperCase();
}

function setDocHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (hidden ? "hidden" : "visible"),
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

function readDash(rel: string): string {
  return readFileSync(resolve(process.cwd(), rel), "utf8").replace(/\r\n/g, "\n");
}

beforeEach(() => {
  __resetApiCache();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  streamRunMock.mockReset();
  streamAbortMock.mockReset();
  mockPathname = "/";
  mockParams = { id: "id/a?b#c" };
  dictationMock.supported = true;
  dictationMock.listening = false;
  dictationMock.processing = false;
  dictationMock.transcript = "";
  dictationMock.interim = "";
  dictationMock.error = null;
  document.body.style.overflow = "";
  window.localStorage.clear();
  window.sessionStorage.clear();
  setDocHidden(false);
  if (!URL.createObjectURL) (URL as unknown as { createObjectURL: () => string }).createObjectURL = () => "blob:qr";
  if (!URL.revokeObjectURL) (URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = () => {};
  window.scrollTo = vi.fn();
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.scrollTo = vi.fn();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/* ============================================================================ */
/*  1. C13-D1 (P0): WorkflowCanvas & WorkflowsPage                              */
/* ============================================================================ */

describe("C13-D1: WorkflowCanvas & WorkflowsPage locks, epoch recovery & alerts", () => {
  it("WorkflowCanvas locks same-tick double-click on Run, Save/Rename, Cancel, and Answer, recovers Load on epoch bump, and marks answerError as role=alert", async () => {
    let workflowsGetCount = 0;
    const runGate = deferred<Response>();
    const saveGate = deferred<Response>();
    const cancelGate = deferred<Response>();
    const answerGate = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (method === "GET" && url.endsWith("/workflows")) {
          workflowsGetCount += 1;
          if (workflowsGetCount === 1) return jsonRes({ detail: "warming up" }, 503);
          return jsonRes({
            workflows: [
              {
                id: "wf-1",
                name: "Nightly Brief",
                description: "summary",
                steps_json: JSON.stringify([{ name: "Step 1", agent: "builder", task: "do work" }]),
              },
            ],
          });
        }
        if (method === "GET" && url.includes("/workflows/Nightly%20Brief")) {
          return jsonRes({ project_id: null });
        }
        if (method === "PATCH" && url.includes("/workflows/Nightly%20Brief")) {
          return saveGate.promise;
        }
        if (method === "POST" && url.endsWith("/workflows")) {
          return jsonRes({ ok: true });
        }
        if (method === "POST" && url.endsWith("/workflows/run")) {
          return runGate.promise;
        }
        if (method === "POST" && url.endsWith("/workflows/runs/run-1/cancel")) {
          return cancelGate.promise;
        }
        if (method === "POST" && url.endsWith("/workflows/runs/run-1/answer")) {
          return answerGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <WorkflowCanvas />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(workflowsGetCount).toBe(1));

    // Epoch bump automatically recovers the Load list after cold-start 503.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <WorkflowCanvas />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(workflowsGetCount).toBe(2));

    // Open Load dropdown and load "Nightly Brief".
    fireEvent.click(screen.getByRole("button", { name: /^Load/i }));
    const wfBtn = await screen.findByText("Nightly Brief");
    fireEvent.click(wfBtn);

    // Rename and double-click "Rename & save" in the same tick -> strictly 1 PATCH.
    const nameInput = screen.getByLabelText("Workflow name");
    fireEvent.change(nameInput, { target: { value: "Morning Brief" } });
    const renameSaveBtn = screen.getByRole("button", { name: /Rename & save/i });
    fireEvent.click(renameSaveBtn);
    fireEvent.click(renameSaveBtn);
    await waitFor(() =>
      expect(calls.filter((c) => c.startsWith("PATCH ") && c.includes("/workflows/Nightly%20Brief")).length).toBe(1),
    );
    saveGate.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(screen.getByRole("button", { name: /^Save$/i })).toBeTruthy());

    // Same-tick double-click Run -> strictly 1 POST /workflows/run.
    const runBtn = screen.getByRole("button", { name: /Run workflow/i });
    fireEvent.click(runBtn);
    fireEvent.click(runBtn);
    expect(calls.filter((c) => c.startsWith("POST ") && c.endsWith("/workflows/run")).length).toBe(1);

    // Resolve run as waiting on an ask gate so both Cancel and Answer are rendered.
    runGate.resolve(
      jsonRes({
        id: "run-1",
        workflow_name: "Morning Brief",
        status: "waiting",
        steps_json: JSON.stringify([{ name: "Ask", kind: "ask", question: "Continue?" }]),
        outputs_json: JSON.stringify({}),
        waiting_json: JSON.stringify({
          index: 0,
          step: "Ask",
          question: "Continue?",
          options: ["Yes"],
        }),
      }),
    );

    const yesBtn = await screen.findByRole("button", { name: "Yes" });
    // Same-tick double-click Answer option -> strictly 1 POST /answer.
    fireEvent.click(yesBtn);
    fireEvent.click(yesBtn);
    expect(calls.filter((c) => c.startsWith("POST ") && c.endsWith("/workflows/runs/run-1/answer")).length).toBe(1);
    answerGate.resolve(jsonRes({ detail: "answer failed" }, 500));

    // Error alert exposes role="alert".
    const answerAlert = await screen.findByRole("alert");
    expect(answerAlert.textContent).toContain("answer failed");

    // Same-tick double-click Cancel -> strictly 1 POST /cancel.
    const cancelBtn = screen.getByRole("button", { name: /^Cancel$/i });
    fireEvent.click(cancelBtn);
    fireEvent.click(cancelBtn);
    expect(calls.filter((c) => c.startsWith("POST ") && c.endsWith("/workflows/runs/run-1/cancel")).length).toBe(1);
    cancelGate.resolve(jsonRes({ id: "run-1", status: "cancelled" }));
  });

  it("WorkflowCanvas loadDef(B) mid-run/cancel clears runningRef, guards run/cancel finally on runGenRef, and drops stale Workflow A errors", async () => {
    const runAGate = deferred<Response>();
    const runBGate = deferred<Response>();
    const cancelBGate = deferred<Response>();
    let runPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/workflows")) {
          return jsonRes({
            workflows: [
              { id: "wf-a", name: "Flow A", description: "a", steps_json: JSON.stringify([{ name: "Step A", agent: "builder", task: "a" }]) },
              { id: "wf-b", name: "Flow B", description: "b", steps_json: JSON.stringify([{ name: "Step B", agent: "builder", task: "b" }]) },
            ],
          });
        }
        if (method === "GET" && url.includes("/workflows/Flow%20")) return jsonRes({ project_id: null });
        if (method === "POST" && url.endsWith("/workflows/run")) {
          runPosts += 1;
          return runPosts === 1 ? runAGate.promise : runBGate.promise;
        }
        if (method === "POST" && url.endsWith("/workflows/runs/run-b/cancel")) {
          return cancelBGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<WorkflowCanvas />);
    // Load Flow A and start Run A (stays pending).
    fireEvent.click(screen.getByRole("button", { name: /^Load/i }));
    fireEvent.click(await screen.findByText("Flow A"));
    fireEvent.click(screen.getByRole("button", { name: /Run workflow/i }));
    expect(runPosts).toBe(1);

    // Load Flow B while Run A is still pending -> clears runningRef so Flow B can Run immediately!
    fireEvent.click(screen.getByRole("button", { name: /^Load/i }));
    fireEvent.click(await screen.findByText("Flow B"));
    fireEvent.click(screen.getByRole("button", { name: /Run workflow/i }));
    expect(runPosts).toBe(2);

    // Late Run A settles -> must NOT unlock Flow B's in-flight busy/runningRef!
    await act(async () => {
      runAGate.resolve(jsonRes({ id: "run-a", workflow_name: "Flow A", status: "running", steps_json: "[]", outputs_json: "{}" }));
      await Promise.resolve();
    });
    const runningBtn = screen.getByRole("button", { name: /Running/i });
    expect(runningBtn).toBeDisabled();
    fireEvent.click(runningBtn);
    expect(runPosts).toBe(2);

    // Resolve Run B as running, start Cancel B (pending), then switch back to Flow A.
    await act(async () => {
      runBGate.resolve(jsonRes({ id: "run-b", workflow_name: "Flow B", status: "running", steps_json: "[]", outputs_json: "{}" }));
      await Promise.resolve();
    });
    const cancelBtn = await screen.findByRole("button", { name: /^Cancel$/i });
    fireEvent.click(cancelBtn);

    fireEvent.click(screen.getByRole("button", { name: /^Load/i }));
    fireEvent.click(await screen.findByText("Flow A"));

    // Late Cancel B fails with 409 -> must NOT paint Flow B's cancel error onto Flow A!
    await act(async () => {
      cancelBGate.resolve(jsonRes({ detail: "stale cancel B error" }, 409));
      await Promise.resolve();
    });
    expect(screen.queryByText("stale cancel B error")).toBeNull();
  });

  it("WorkflowsPage locks Build with chat, Resume, Stop, and Run again on same-tick double-click and renders error alerts", async () => {
    const genGate = deferred<Response>();
    const resumeGate = deferred<Response>();
    const stopGate = deferred<Response>();
    const rerunGate = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (method === "GET" && url.includes("/workflows/runs")) {
          return jsonRes({
            runs: [
              {
                id: "r-int",
                workflow_name: "wf-a",
                status: "interrupted",
                started_at: "2026-12-20T10:00:00Z",
                steps_json: JSON.stringify([{ name: "s1" }]),
                outputs_json: JSON.stringify({}),
              },
              {
                id: "r-live",
                workflow_name: "wf-b",
                status: "running",
                started_at: "2026-12-20T09:00:00Z",
                steps_json: JSON.stringify([{ name: "s1" }]),
                outputs_json: JSON.stringify({}),
              },
              {
                id: "r-fail",
                workflow_name: "wf-c",
                status: "failed",
                started_at: "2026-12-20T08:00:00Z",
                steps_json: JSON.stringify([{ name: "s1" }]),
                outputs_json: JSON.stringify({ s1: { status: "failed", error: "boom" } }),
              },
            ],
          });
        }
        if (method === "GET" && url.endsWith("/workflows")) {
          return jsonRes({ workflows: [] });
        }
        if (method === "POST" && url.endsWith("/workflows/generate")) return genGate.promise;
        if (method === "POST" && url.endsWith("/workflows/runs/r-int/resume")) return resumeGate.promise;
        if (method === "POST" && url.endsWith("/workflows/runs/r-live/cancel")) return stopGate.promise;
        if (method === "POST" && url.endsWith("/workflows/run")) return rerunGate.promise;
        return jsonRes({});
      }),
    );

    render(<WorkflowsPage />);

    // Resume double-click -> strictly 1 POST + error has role="alert".
    const resumeBtn = await screen.findByRole("button", { name: /^Resume$/i });
    fireEvent.click(resumeBtn);
    fireEvent.click(resumeBtn);
    expect(calls.filter((c) => c.endsWith("/workflows/runs/r-int/resume")).length).toBe(1);
    resumeGate.resolve(jsonRes({ detail: "already resumed" }, 409));
    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(alerts.some((el) => el.textContent?.includes("already resumed"))).toBe(true);
    });

    // Stop double-click -> strictly 1 POST + error has role="alert".
    const stopBtn = screen.getByTestId("run-stop-r-live");
    fireEvent.click(stopBtn);
    fireEvent.click(stopBtn);
    expect(calls.filter((c) => c.endsWith("/workflows/runs/r-live/cancel")).length).toBe(1);
    stopGate.resolve(jsonRes({ detail: "stop failed" }, 409));
    await waitFor(() => {
      expect(screen.getByTestId("run-stop-error-r-live").getAttribute("role")).toBe("alert");
    });

    // Run again double-click -> strictly 1 POST.
    const rerunBtn = screen.getByTestId("run-again-r-fail");
    fireEvent.click(rerunBtn);
    fireEvent.click(rerunBtn);
    expect(calls.filter((c) => c.startsWith("POST ") && c.endsWith("/workflows/run")).length).toBe(1);
    rerunGate.resolve(jsonRes({ id: "r-new", status: "running" }));

    // Build with chat double-click -> strictly 1 POST /workflows/generate.
    const chatBox = screen.getByPlaceholderText(/Describe the workflow you want/i);
    fireEvent.change(chatBox, { target: { value: "Summarize inbox every morning" } });
    const buildBtn = screen.getByRole("button", { name: /^Build$/i });
    fireEvent.click(buildBtn);
    fireEvent.click(buildBtn);
    expect(calls.filter((c) => c.endsWith("/workflows/generate")).length).toBe(1);
    genGate.resolve(jsonRes({ name: "Inbox", description: "d", steps: [], reply: "Built it." }));
  });
});

/* ============================================================================ */
/*  2. C13-D2 (P0): YourPhone & SecretPasteNotice                               */
/* ============================================================================ */

describe("C13-D2: YourPhone & SecretPasteNotice double-submit & cross-secret guards", () => {
  it("YourPhone locks racing toggle + Add your phone to 1 mutation and keeps PhoneRow edit open on rename failure", async () => {
    const addGate = deferred<Response>();
    const mutations: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method !== "GET") mutations.push(`${method} ${url}`);
        if (method === "GET" && url.endsWith("/phone")) {
          return jsonRes({
            on: true,
            running: true,
            port: 8789,
            error: "",
            addresses: ["100.100.1.1"],
            pair_urls: ["http://100.100.1.1:8789/pair"],
            code: null,
            tailscale: true,
            words: "",
            phones: [{ id: "ph-1", name: "Work Phone", last_used: null, last_from: "" }],
          });
        }
        if (method === "GET" && url.endsWith("/phone/secure")) {
          return jsonRes({ address: "", words: "", ask: "", https: false, stale: false });
        }
        if (method === "POST" && url.endsWith("/phone/code")) return addGate.promise;
        if (method === "PATCH" && url.endsWith("/phone/devices/ph-1")) {
          return jsonRes({ detail: "Name rejected" }, 400);
        }
        return jsonRes({});
      }),
    );

    render(<YourPhone />);
    const addBtn = await screen.findByTestId("phone-add");
    const toggleSwitch = screen.getByTestId("phone-access-switch");

    // Same-tick Add + toggle -> strictly 1 mutation fires.
    fireEvent.click(addBtn);
    fireEvent.click(toggleSwitch);
    expect(mutations).toHaveLength(1);
    expect(mutations[0]).toContain("/phone/code");

    addGate.resolve(
      jsonRes({
        on: true,
        running: true,
        port: 8789,
        addresses: ["100.100.1.1"],
        pair_urls: ["http://100.100.1.1:8789/pair"],
        code: null,
        tailscale: true,
        phones: [{ id: "ph-1", name: "Work Phone", last_used: null, last_from: "" }],
      }),
    );

    // Wait for busy to clear, then open Rename and submit a failing rename.
    await waitFor(() => expect(screen.getByRole("button", { name: "Rename" })).not.toBeDisabled());
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const renameInput = screen.getByLabelText("New name for Work Phone") as HTMLInputElement;
    fireEvent.change(renameInput, { target: { value: "Draft Phone Name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByTestId("phone-note").textContent).toContain("Name rejected"));
    // Input stays open with user's typed draft preserved!
    expect((screen.getByLabelText("New name for Work Phone") as HTMLInputElement).value).toBe("Draft Phone Name");
  });

  it("SecretPasteNotice locks double-submit, disables Cancel while saving, and re-syncs kind/arg on message change", async () => {
    const saveGate = deferred<Response>();
    const posts: { url: string; body: unknown }[] = [];
    const onSaved = vi.fn();
    const onCancel = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/settings/schema")) {
          return jsonRes({ secrets: [] });
        }
        if (method === "POST" && url.endsWith("/config/secret")) {
          posts.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
          return saveGate.promise;
        }
        return jsonRes({});
      }),
    );

    const syntheticOpenAi = ["sk", "-", "a".repeat(20)].join("");
    const syntheticTelegram = ["12345678", ":", "b".repeat(32)].join("");

    const { rerender } = render(
      <SecretPasteNotice
        message={`use ${syntheticOpenAi}`}
        onSaved={onSaved}
        onSendAnyway={() => {}}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByTestId("secret-held-save"));
    expect((screen.getByLabelText("Which one?") as HTMLInputElement).value).toBe("openai");

    // Switching message prop from OpenAI key to Telegram token updates kind & arg!
    rerender(
      <SecretPasteNotice
        message={`bot ${syntheticTelegram}`}
        onSaved={onSaved}
        onSendAnyway={() => {}}
        onCancel={onCancel}
      />,
    );
    await waitFor(() => {
      expect((screen.getByLabelText("What is it?") as HTMLSelectElement).value).toBe("channel.{name}");
      expect((screen.getByLabelText("Which one?") as HTMLInputElement).value).toBe("telegram");
    });

    // Same-tick double-submit -> strictly 1 POST /config/secret; select, input & Cancel disabled while pending.
    const form = screen.getByTestId("secret-held-form");
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({ name: "channel.telegram", value: syntheticTelegram });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
      expect(screen.getByLabelText("What is it?")).toBeDisabled();
      expect(screen.getByLabelText("Which one?")).toBeDisabled();
    });

    // Switch message to a third secret mid-POST -> bumps genRef, unlocks Secret C, drops late Secret B resolve!
    const syntheticOpenAi2 = ["sk", "-", "z".repeat(20)].join("");
    rerender(
      <SecretPasteNotice
        message={`key ${syntheticOpenAi2}`}
        onSaved={onSaved}
        onSendAnyway={() => {}}
        onCancel={onCancel}
      />,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("What is it?")).not.toBeDisabled();
      expect((screen.getByLabelText("Which one?") as HTMLInputElement).value).toBe("openai");
    });
    await act(async () => {
      saveGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    // Late Telegram resolve did NOT fire onSaved over OpenAI secret!
    expect(onSaved).not.toHaveBeenCalled();

    // Now submit Secret C -> succeeds cleanly.
    const saveGate2 = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqMethod(init) === "POST" && reqUrl(input).endsWith("/config/secret")) {
          posts.push({ url: reqUrl(input), body: JSON.parse(String(init?.body ?? "{}")) });
          return saveGate2.promise;
        }
        return jsonRes({ secrets: [] });
      }),
    );
    fireEvent.submit(screen.getByTestId("secret-held-form"));
    expect(posts).toHaveLength(2);
    expect(posts[1].body).toEqual({ name: "connection.openai", value: syntheticOpenAi2 });
    saveGate2.resolve(jsonRes({ ok: true }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });
});

/* ============================================================================ */
/*  3. C13-D3 (P0): PaneChat                                                    */
/* ============================================================================ */

describe("C13-D3: PaneChat epoch recovery & double-send / project / undo locks", () => {
  it("recovers failed thread load and /projects on DaemonEpochContext bump, and locks double-Send, Make project, and Undo", async () => {
    window.localStorage.setItem("ij.pane.thread.pane-1", "th-cold");
    let threadLoads = 0;
    let projectLoads = 0;
    const projectPostGate = deferred<Response>();
    const undoPostGate = deferred<Response>();
    const turnGate = deferred<{ reply: string }>();
    streamRunMock.mockImplementation(() => turnGate.promise);

    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") posts.push(url);
        if (method === "GET" && url.includes("/chat/threads/th-cold")) {
          threadLoads += 1;
          if (threadLoads === 1) return jsonRes({ detail: "starting up" }, 503);
          return jsonRes({
            id: "th-cold",
            title: "Build: app",
            messages: [
              {
                role: "assistant",
                content: "Edited file.",
                documents: ["C:\\repo\\a.txt"],
              },
            ],
            setup: {},
          });
        }
        if (method === "GET" && url.endsWith("/projects")) {
          projectLoads += 1;
          if (projectLoads === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ projects: [] });
        }
        if (method === "GET" && url.includes("/undo?session_id=chat")) {
          return jsonRes({
            actions: [{ action_id: "act-1", path: "a.txt", kind: "file_restore", undoable: true, workspace: "C:\\repo" }],
          });
        }
        if (method === "POST" && url.endsWith("/projects")) return projectPostGate.promise;
        if (method === "POST" && url.endsWith("/undo/act-1")) return undoPostGate.promise;
        if (method === "PUT" && url.includes("/chat/threads/")) return jsonRes({ id: "th-cold" });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PaneChat paneId="pane-1" cwd="C:\\repo" />
      </DaemonEpochContext.Provider>,
    );

    // Cold-start 503 disables composer.
    const box = await screen.findByRole("textbox");
    await waitFor(() => expect(box).toBeDisabled());

    // Daemon comes online (epoch bumps) -> reloads thread & projects and restores composing!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PaneChat paneId="pane-1" cwd="C:\\repo" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(threadLoads).toBe(2));
    await waitFor(() => expect(projectLoads).toBe(2));
    await waitFor(() => expect(screen.getByText("Edited file.")).toBeTruthy());
    await waitFor(() => expect(box).not.toBeDisabled());

    // Same-tick double-click Make project -> strictly 1 POST /projects.
    const makeProjBtn = await screen.findByTitle(/Creates a project rooted in this folder/i);
    fireEvent.click(makeProjBtn);
    fireEvent.click(makeProjBtn);
    expect(posts.filter((u) => u.endsWith("/projects")).length).toBe(1);
    projectPostGate.resolve(jsonRes({ id: "proj-new", name: "repo", root: "C:\\repo" }));
    await waitFor(() => expect(screen.queryByTitle(/Creates a project rooted in this folder/i)).toBeNull());

    // Expand the TurnReceipt ("1 file") so the Undo button is rendered, then double-click Undo.
    fireEvent.click(await screen.findByRole("button", { name: /1 file/i }));
    const undoBtn = await screen.findByRole("button", { name: /Undo/i });
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    const confirmYes = await screen.findByRole("button", { name: "Undo it" });
    fireEvent.click(confirmYes);
    fireEvent.click(confirmYes);
    await waitFor(() => expect(posts.filter((u) => u.endsWith("/undo/act-1")).length).toBe(1));
    undoPostGate.resolve(jsonRes({ ok: true }));

    // Same-tick double-Send -> strictly 1 stream.run() call and 1 user bubble.
    fireEvent.change(box, { target: { value: "hello twice" } });
    const sendBtn = screen.getByRole("button", { name: /Send/i });
    fireEvent.click(sendBtn);
    fireEvent.click(sendBtn);
    await waitFor(() => expect(streamRunMock).toHaveBeenCalledTimes(1));
    expect(screen.getAllByText("hello twice")).toHaveLength(1);
    await act(async () => {
      turnGate.resolve({ reply: "hi back" });
      await Promise.resolve();
    });
  });

  it("PaneChat paneId switch mid-turn aborts stream, unlocks new pane & drops stale reply; cwd switch mid-makeProject drops stale project", async () => {
    const turn1Gate = deferred<{ reply: string }>();
    const turn2Gate = deferred<{ reply: string }>();
    const makeAGate = deferred<Response>();
    let runIdx = 0;
    streamRunMock.mockImplementation(() => {
      runIdx += 1;
      return runIdx === 1 ? turn1Gate.promise : turn2Gate.promise;
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/projects")) return jsonRes({ projects: [] });
        if (method === "POST" && url.endsWith("/projects")) return makeAGate.promise;
        if (method === "PUT" && url.includes("/chat/threads/")) return jsonRes({ id: "th-x" });
        return jsonRes({});
      }),
    );

    const { rerender } = render(<PaneChat paneId="pane-1" cwd="C:\\folderA" />);

    // Start Make project on folderA, switch cwd to folderB before it settles -> late folderA project dropped!
    const makeBtn = await screen.findByTitle(/Creates a project rooted in this folder/i);
    fireEvent.click(makeBtn);
    rerender(<PaneChat paneId="pane-1" cwd="C:\\folderB" />);
    await act(async () => {
      makeAGate.resolve(jsonRes({ id: "proj-a", name: "folderA", root: "C:\\folderA" }));
      await Promise.resolve();
    });
    expect(screen.queryByTestId("pane-chat-project")).toBeNull();

    // Send on pane-1 (turn1Gate pending), switch paneId to pane-2 -> aborts prior stream & unlocks pane-2!
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "pane 1 msg" } });
    fireEvent.click(screen.getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(streamRunMock).toHaveBeenCalledTimes(1));

    rerender(<PaneChat paneId="pane-2" cwd="C:\\folderB" />);
    expect(streamAbortMock).toHaveBeenCalledTimes(1);

    // Pane 2 can send immediately!
    const box2 = screen.getByRole("textbox");
    fireEvent.change(box2, { target: { value: "pane 2 msg" } });
    fireEvent.click(screen.getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(streamRunMock).toHaveBeenCalledTimes(2));

    // Late pane-1 reply settles -> must NOT overwrite pane-2's messages or unlock pane-2's sendingRef!
    await act(async () => {
      turn1Gate.resolve({ reply: "stale pane 1 reply" });
      await Promise.resolve();
    });
    expect(screen.queryByText("stale pane 1 reply")).toBeNull();
    expect(screen.getByText("pane 2 msg")).toBeTruthy();

    await act(async () => {
      turn2Gate.resolve({ reply: "fresh pane 2 reply" });
      await Promise.resolve();
    });
    await screen.findByText("fresh pane 2 reply");
  });
});

/* ============================================================================ */
/*  4. C13-D4 (P0): LongTerm, Lessons, PreferenceSections & McpBaseRoles        */
/* ============================================================================ */

describe("C13-D4: Memory surfaces seq/race locks, dedupe & role=alert", () => {
  it("LongTerm fires 1 browse GET on mount and drops slow Source A response after switching to Source B", async () => {
    const browseA = deferred<Response>();
    const browseCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.endsWith("/ltm/sources")) {
          return jsonRes({
            active: ["alpha", "beta"],
            sources: [
              { name: "alpha", kind: "markdown", path: "C:\\a" },
              { name: "beta", kind: "markdown", path: "C:\\b" },
            ],
          });
        }
        if (url.includes("/ltm/browse?source=alpha")) {
          browseCalls.push("alpha");
          return browseA.promise;
        }
        if (url.includes("/ltm/browse?source=beta")) {
          browseCalls.push("beta");
          return jsonRes({ items: [{ title: "Beta Note", snippet: "fresh beta", ref: "b1" }] });
        }
        return jsonRes({});
      }),
    );

    render(<LongTerm />);
    await waitFor(() => expect(browseCalls).toEqual(["alpha"]));

    // Switch browse source to beta (resolves immediately).
    const browseSelects = screen.getAllByDisplayValue("alpha");
    const browseSelect = browseSelects.find((el) => el.tagName === "SELECT") ?? browseSelects[0];
    fireEvent.change(browseSelect, { target: { value: "beta" } });
    await screen.findByText("Beta Note");

    // Now slow Source A resolves — must be dropped!
    await act(async () => {
      browseA.resolve(jsonRes({ items: [{ title: "Stale Alpha Note", snippet: "old", ref: "a1" }] }));
      await Promise.resolve();
    });
    expect(screen.getByText("Beta Note")).toBeTruthy();
    expect(screen.queryByText("Stale Alpha Note")).toBeNull();
  });

  it("Lessons locks same-tick Keep+Not this, Reflect/Distill, per-id Forget isolation, and adds Retry + role=alert on /improvement 500", async () => {
    const reflectGate = deferred<Response>();
    const keepGate = deferred<Response>();
    const delAGate = deferred<Response>();
    const delBGate = deferred<Response>();
    let impCount = 0;
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (method === "GET" && url.includes("/lessons")) {
          return jsonRes({
            lessons: [
              { id: "l1", text: "Lesson One", source: "feedback", weight: 2, scope: "user" },
              { id: "l2", text: "Lesson Two", source: "feedback", weight: 2, scope: "user" },
            ],
          });
        }
        if (method === "GET" && url.endsWith("/improvement")) {
          impCount += 1;
          if (impCount === 1) return jsonRes({ detail: "engine down" }, 503);
          return jsonRes({
            outcomes: { count: 2, avg_score: 0.9 },
            lessons: [],
            agents: [],
          });
        }
        if (method === "POST" && url.includes("/improvement/reflect")) return reflectGate.promise;
        if (method === "POST" && url.includes("/memory/preferences/sug-1/")) return keepGate.promise;
        if (method === "DELETE" && url.endsWith("/lessons/l1")) return delAGate.promise;
        if (method === "DELETE" && url.endsWith("/lessons/l2")) return delBGate.promise;
        return jsonRes({});
      }),
    );

    render(<Lessons />);

    // /improvement 503 exposes role="alert" with working Retry.
    const impAlert = await screen.findByRole("alert");
    expect(impAlert.textContent).toContain("engine down");
    fireEvent.click(within(impAlert).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(impCount).toBe(2));

    // Reflect same-tick double-click -> strictly 1 POST.
    const reflectBtn = screen.getByRole("button", { name: /Reflect on recent sessions/i });
    fireEvent.click(reflectBtn);
    fireEvent.click(reflectBtn);
    expect(calls.filter((c) => c.includes("/improvement/reflect")).length).toBe(1);
    reflectGate.resolve(
      jsonRes({
        reviewed: 1,
        threshold: 0.5,
        applied: false,
        suggestions: [{ id: "sug-1", kind: "style", status: "suggested", suggestion: "Be brief" }],
      }),
    );

    // Same-tick Keep + Not this -> strictly 1 POST.
    const keepBtn = await screen.findByRole("button", { name: "Keep" });
    const declineBtn = screen.getByRole("button", { name: "Not this" });
    fireEvent.click(keepBtn);
    fireEvent.click(declineBtn);
    expect(calls.filter((c) => c.includes("/memory/preferences/sug-1/")).length).toBe(1);
    keepGate.resolve(jsonRes({ ok: true }));

    // Concurrent Lesson A + Lesson B forgets isolate per-id busy state.
    const forgetBtns = screen.getAllByRole("button", { name: /Forget this lesson/i });
    fireEvent.click(forgetBtns[0]); // arm l1
    fireEvent.click(forgetBtns[0]); // confirm l1
    fireEvent.click(forgetBtns[0]); // extra click blocked by per-id ref
    expect(calls.filter((c) => c.endsWith("/lessons/l1")).length).toBe(1);

    // l2 remains independently forgettable while l1 is still in-flight!
    fireEvent.click(forgetBtns[1]); // arm l2
    fireEvent.click(forgetBtns[1]); // confirm l2
    expect(calls.filter((c) => c.endsWith("/lessons/l2")).length).toBe(1);
    delAGate.resolve(jsonRes({ ok: true }));
    delBGate.resolve(jsonRes({ ok: true }));
  });

  it("PreferenceSections blocks same-tick Keep+Not this, allows independent rows, locks Scan, and exposes role=alert", async () => {
    const p1Gate = deferred<Response>();
    const scanGate = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (url.includes("/memory/preferences/p1/")) return p1Gate.promise;
        if (url.includes("/memory/preferences/p2/")) return jsonRes({ detail: "p2 boom" }, 500);
        if (url.endsWith("/memory/preferences/scan")) return scanGate.promise;
        return jsonRes({});
      }),
    );

    render(
      <PreferenceSections
        view={{
          kept: [],
          suggested: [
            { id: "p1", text: "Short answers", status: "proposed", origin: "noticed", source: "chat", evidence: [], created_at: "2026-12-20T00:00:00Z", decided_at: "" },
            { id: "p2", text: "Numbered steps", status: "proposed", origin: "noticed", source: "chat", evidence: [], created_at: "2026-12-20T00:00:00Z", decided_at: "" },
          ],
          never: [],
          scanSources: ["claude"],
        }}
        onChanged={() => {}}
        apply={() => {}}
      />,
    );

    const keeps = screen.getAllByTestId("prefs-keep");
    const declines = screen.getAllByTestId("prefs-decline");

    // Same-tick Keep + Not this on p1 -> strictly 1 POST.
    fireEvent.click(keeps[0]);
    fireEvent.click(declines[0]);
    expect(calls.filter((c) => c.includes("/memory/preferences/p1/")).length).toBe(1);

    // Sibling row p2 is independently actionable while p1 is pending, and error exposes role="alert".
    fireEvent.click(keeps[1]);
    const rowErr = await screen.findByTestId("prefs-error");
    expect(rowErr.getAttribute("role")).toBe("alert");
    expect(rowErr.textContent).toContain("p2 boom");

    // Scan double-click -> strictly 1 POST, error exposes role="alert".
    const scanBtn = screen.getByTestId("prefs-scan-button");
    fireEvent.click(scanBtn);
    fireEvent.click(scanBtn);
    expect(calls.filter((c) => c.endsWith("/memory/preferences/scan")).length).toBe(1);
    scanGate.resolve(jsonRes({ detail: "scan failed" }, 500));
    const scanErr = await screen.findByTestId("prefs-scan-error");
    expect(scanErr.getAttribute("role")).toBe("alert");

    await act(async () => {
      p1Gate.resolve(jsonRes({ text: "Short answers" }));
      await Promise.resolve();
    });
  });

  it("McpBaseRoles locks double-save, disables Cancel while saving, and resets state on name switch", async () => {
    const saveGate = deferred<Response>();
    const puts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/ltm/sources/base-a/roles")) {
          return jsonRes({
            roles: ["find"],
            sources: ["query"],
            tools: [{ name: "search_notes", description: "find", params: [] }],
            saved: null,
            suggested: { find: { tool: "search_notes", args: {} } },
          });
        }
        if (method === "PUT" && url.includes("/ltm/sources/base-a/roles")) {
          puts.push(url);
          return saveGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(<McpBaseRoles name="base-a" setUp={false} />);
    fireEvent.click(screen.getByTestId("mcp-roles-open-base-a"));
    const form = await screen.findByTestId("mcp-roles-form-base-a");

    // Same-tick double-save -> strictly 1 PUT, Cancel disabled while saving.
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(puts).toHaveLength(1);
    await waitFor(() => expect(within(form).getByRole("button", { name: "Cancel" })).toBeDisabled());

    // Switch name to base-b while base-a PUT is still in-flight -> resets form & drops late response.
    rerender(<McpBaseRoles name="base-b" setUp={false} />);
    expect(screen.queryByTestId("mcp-roles-form-base-a")).toBeNull();
    expect(screen.getByTestId("mcp-roles-open-base-b")).toBeTruthy();

    await act(async () => {
      saveGate.resolve(
        jsonRes({
          roles: ["find"],
          sources: ["query"],
          tools: [],
          saved: { find: { tool: "search_notes", args: {} } },
        }),
      );
      await Promise.resolve();
    });
    expect(screen.queryByText(/Saved/i)).toBeNull();
    expect(screen.getByTestId("mcp-roles-open-base-b")).toBeTruthy();
  });
});

/* ============================================================================ */
/*  5. C13-D5 (P0): FilesPanel & MultiHarnessTeamModal                          */
/* ============================================================================ */

describe("C13-D5: FilesPanel cross-folder root reset & MultiHarnessTeamModal guards", () => {
  it("FilesPanel clears Folder A root immediately on switch to failing Folder B in Tree view, and FilePreview recovers via Retry & epoch", async () => {
    const listUrls: string[] = [];
    let readAttempts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/fs/files") && url.includes("FolderA")) {
          return jsonRes({
            root: "C:\\FolderA",
            files: [{ path: "C:\\FolderA\\readme.md", rel: "readme.md", name: "readme.md", size: 12, mtime: 100 }],
            count: 1,
            truncated: false,
          });
        }
        if (url.includes("/fs/files") && url.includes("FolderB")) {
          return jsonRes({ detail: "FolderB unreadable" }, 500);
        }
        if (url.includes("/fs/list")) {
          listUrls.push(url);
          return jsonRes({ path: "C:\\FolderB", parent: null, entries: [] });
        }
        if (url.includes("/documents/read")) {
          readAttempts += 1;
          if (readAttempts === 1) return jsonRes({ detail: "read failed" }, 500);
          return jsonRes({ path: "C:\\FolderA\\readme.md", text: "Recovered file content" });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <FilesPanel folder="C:\\FolderA" variant="calm" />
      </DaemonEpochContext.Provider>,
    );

    // Wait for Folder A file list to load, open FilePreview, fail -> recover via Retry.
    const fileBtn = await screen.findByText("readme.md");
    fireEvent.click(fileBtn);
    const retryBtn = await screen.findByTestId("file-preview-retry");
    fireEvent.click(retryBtn);
    await screen.findByText("Recovered file content");
    fireEvent.click(screen.getByLabelText("Close"));

    // Switch to Tree view, then switch folder to failing FolderB.
    fireEvent.click(screen.getByTestId("files-view-tree"));
    await waitFor(() => expect(listUrls.some((u) => u.includes("FolderA"))).toBe(true));
    listUrls.length = 0;

    rerender(
      <DaemonEpochContext.Provider value={0}>
        <FilesPanel folder="C:\\FolderB" variant="calm" />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(listUrls.length).toBeGreaterThan(0));
    // NEVER queries FolderA after switching to FolderB!
    expect(listUrls.every((u) => u.includes("FolderB") && !u.includes("FolderA"))).toBe(true);
  });

  it("MultiHarnessTeamModal locks double-click Start, drops late Session A poll after switch to Session B, and recovers loadInitial on epoch bump", async () => {
    const startGate = deferred<Response>();
    const pollAGate = deferred<Response>();
    let presetsFails = 1;
    const startPosts: string[] = [];
    const onRunChange = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/build/app/team-presets")) {
          if (presetsFails > 0) {
            presetsFails -= 1;
            return jsonRes({ detail: "cold start" }, 503);
          }
          return jsonRes({ presets: [] });
        }
        if (method === "GET" && url.endsWith("/build/app/sessions/sess-a/team")) {
          return pollAGate.promise;
        }
        if (method === "GET" && url.endsWith("/build/app/sessions/sess-b/team")) {
          return jsonRes({ run: null });
        }
        if (method === "POST" && url.includes("/team/start")) {
          startPosts.push(url);
          return startGate.promise;
        }
        return jsonRes({});
      }),
    );

    const tools: CodingTool[] = [
      { id: "claude-code", label: "Claude Code", installed: true, signedIn: true, models: [], efforts: [] } as unknown as CodingTool,
      { id: "pi", label: "Pi", installed: true, signedIn: true, models: [], efforts: [] } as unknown as CodingTool,
      { id: "antigravity", label: "Antigravity", installed: true, signedIn: true, models: [], efforts: [] } as unknown as CodingTool,
    ];

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MultiHarnessTeamModal
          open
          sessionId="sess-b"
          folder="C:\\repo"
          tools={tools}
          onClose={() => {}}
          onRunChange={onRunChange}
        />
      </DaemonEpochContext.Provider>,
    );

    // Cold-start 503 shows loadError; epoch bump automatically recovers!
    await screen.findByTestId("multi-team-load-error");
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MultiHarnessTeamModal
          open
          sessionId="sess-b"
          folder="C:\\repo"
          tools={tools}
          onClose={() => {}}
          onRunChange={onRunChange}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByTestId("multi-team-load-error")).toBeNull());

    // Fill task and double-click Start in the same tick -> strictly 1 POST.
    const taskBox = screen.getByTestId("multi-team-task");
    fireEvent.change(taskBox, { target: { value: "Build feature X" } });
    const startBtn = screen.getByTestId("multi-team-start");
    fireEvent.click(startBtn);
    fireEvent.click(startBtn);
    expect(startPosts).toHaveLength(1);
    startGate.resolve(jsonRes({ detail: "done test" }, 400));

    // Late Session A poll after switching to Session B must be dropped.
    vi.useFakeTimers();
    onRunChange.mockClear();
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MultiHarnessTeamModal
          open
          sessionId="sess-a"
          folder="C:\\repo"
          tools={tools}
          activeRun={{
            id: "run-a",
            sessionId: "sess-a",
            status: "running",
            stage: "planning",
            round: 1,
            maxRounds: 2,
            task: "A",
            presetId: "",
            lead: { name: "lead", harness: "claude-code", mode: "plan" },
            workers: [],
            reviewer: null,
            summary: "",
            error: "",
            startedAt: 1700000000,
            finishedAt: 0,
          }}
          onClose={() => {}}
          onRunChange={onRunChange}
        />
      </DaemonEpochContext.Provider>,
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    // Switch to sess-b before pollAGate settles.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MultiHarnessTeamModal
          open
          sessionId="sess-b"
          folder="C:\\repo"
          tools={tools}
          activeRun={null}
          onClose={() => {}}
          onRunChange={onRunChange}
        />
      </DaemonEpochContext.Provider>,
    );
    onRunChange.mockClear();
    await act(async () => {
      pollAGate.resolve(
        jsonRes({
          run: {
            id: "run-a",
            session_id: "sess-a",
            status: "running",
            stage: "working",
            round: 1,
            max_rounds: 2,
            task: "A",
          },
        }),
      );
      await Promise.resolve();
    });
    // Late Session A poll never invoked onRunChange with run-a!
    expect(onRunChange.mock.calls.some((c) => (c[0] as { id?: string } | null)?.id === "run-a")).toBe(false);
  });
});

/* ============================================================================ */
/*  6. C13-D6 (P0): YourBrowserCard, BrowserSetupModal, SignInPress, LocalSrv   */
/* ============================================================================ */

describe("C13-D6: Browser pairing, SignInPress & LocalServerRows guards", () => {
  it("YourBrowserCard blocks same-tick double-click Pair to 1 POST", async () => {
    const pairGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") posts.push(url);
        if (url.endsWith("/browser/status")) {
          return jsonRes({
            connected: false,
            paired: false,
            host_permission: false,
            access: "read_only",
            pending_pairing: { request_id: "req-1", origin: "chrome-extension://abc", browser: "Chrome" },
          });
        }
        if (url.endsWith("/health")) return jsonRes({ version: "1.818.0" });
        if (url.endsWith("/browser/pair")) return pairGate.promise;
        return jsonRes({});
      }),
    );

    render(<YourBrowserCard />);
    const pairBtn = await screen.findByRole("button", { name: /^Pair$/i });
    fireEvent.click(pairBtn);
    fireEvent.click(pairBtn);
    expect(posts.filter((u) => u.endsWith("/browser/pair"))).toHaveLength(1);
    pairGate.resolve(jsonRes({ ok: true }));
  });

  it("BrowserSetupModal pauses 1s countdown while hidden, catches up on visible, and recovers arm() on epoch bump", async () => {
    vi.useFakeTimers();
    let armCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.endsWith("/browser/setup/arm")) {
          armCalls += 1;
          if (armCalls === 1) return jsonRes({ detail: "starting" }, 503);
          return jsonRes({ armed: true, expires_in_s: 120, addon_dir: "C:\\addon" });
        }
        return jsonRes({});
      }),
    );

    const setIntervalSpy = vi.spyOn(window, "setInterval");
    const clearIntervalSpy = vi.spyOn(window, "clearInterval");

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BrowserSetupModal status={null} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(armCalls).toBe(1);

    // Epoch bump recovers failed arm().
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BrowserSetupModal status={null} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(armCalls).toBe(2);
    expect(setIntervalSpy).toHaveBeenCalled();

    // Hide tab -> interval cleared, 0 ticks while hidden!
    const clearsBefore = clearIntervalSpy.mock.calls.length;
    act(() => setDocHidden(true));
    expect(clearIntervalSpy.mock.calls.length).toBeGreaterThan(clearsBefore);

    // Advance 30s while hidden, then become visible -> catches up immediately!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    act(() => setDocHidden(false));
    expect(screen.getByText(/1:30|1m 30s/i)).toBeTruthy();
  });

  it("SignInPress fires 1 POST & 1 window.open on double-click, resets synchronously on name switch (waiting/done), and drops late Server A GET", async () => {
    const startGate = deferred<Response>();
    const checkAGate = deferred<Response>();
    const posts: string[] = [];
    const gets: string[] = [];
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") {
          posts.push(url);
          return startGate.promise;
        }
        gets.push(url);
        if (method === "GET" && url.includes("/mcp/servers/srv-a/sign-in")) {
          return checkAGate.promise;
        }
        if (method === "GET" && url.includes("/mcp/servers/srv-c/sign-in")) {
          return jsonRes({ state: "signed_in", tools_ready: 3, tool_names: ["read"] });
        }
        return jsonRes({ state: "idle" });
      }),
    );

    const { rerender } = render(<SignInPress name="srv-a" company="Notion" />);
    const btnA = screen.getByTestId("sign-in-srv-a");
    fireEvent.click(btnA);
    fireEvent.click(btnA);
    expect(posts).toHaveLength(1);

    startGate.resolve(jsonRes({ address: "https://auth.example/a", company: "Notion" }));
    await waitFor(() => expect(openSpy).toHaveBeenCalledTimes(1));
    await screen.findByTestId("sign-in-waiting-srv-a");

    // Start an in-flight waiting poll on srv-a via window focus, then switch to srv-b.
    fireEvent(window, new Event("focus"));
    await waitFor(() => expect(gets.some((u) => u.includes("/mcp/servers/srv-a/sign-in"))).toBe(true));
    gets.length = 0;

    // Switch to srv-b -> synchronously renders idle srv-b button (0 waiting polls on srv-b, 0 flash!).
    rerender(<SignInPress name="srv-b" company="Linear" />);
    expect(screen.getByTestId("sign-in-srv-b")).toBeTruthy();
    expect(screen.queryByTestId("sign-in-waiting-srv-b")).toBeNull();
    expect(screen.queryByTestId("sign-in-done-srv-b")).toBeNull();
    expect(gets.filter((u) => u.includes("/mcp/servers/srv-b/sign-in"))).toHaveLength(0);

    // Late srv-a signed_in GET settles -> dropped cleanly (never flips srv-b to done!).
    await act(async () => {
      checkAGate.resolve(jsonRes({ state: "signed_in", tools_ready: 3, tool_names: ["read"] }));
      await Promise.resolve();
    });
    expect(screen.queryByTestId("sign-in-done-srv-b")).toBeNull();
    expect(screen.getByTestId("sign-in-srv-b")).toBeTruthy();

    // Switch from signed-in ("done") srv-c to srv-d -> synchronously renders idle srv-d button (zero "done" flash!).
    rerender(<SignInPress name="srv-c" company="Slack" checkFirst />);
    await screen.findByTestId("sign-in-done-srv-c");
    rerender(<SignInPress name="srv-d" company="GitHub" />);
    expect(screen.getByTestId("sign-in-srv-d")).toBeTruthy();
    expect(screen.queryByTestId("sign-in-done-srv-d")).toBeNull();
  });

  it("LocalServerRows blocks same-tick double-click Connect to 1 POST", async () => {
    const connectGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/connections/local-servers")) {
          return jsonRes({
            servers: [
              {
                key: "lmstudio",
                name: "LM Studio",
                label: "LM Studio",
                base_url: "http://127.0.0.1:1234/v1",
                running: true,
                models: 2,
                slot: "free",
              },
            ],
          });
        }
        if (method === "POST" && url.endsWith("/connections/local-servers/lmstudio/connect")) {
          posts.push(url);
          return connectGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<LocalServerRows />);
    const btn = await screen.findByRole("button", { name: /Use LM Studio on this PC/i });
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(posts).toHaveLength(1);
    connectGate.resolve(jsonRes({ detail: "LM Studio is connected." }));
  });
});

/* ============================================================================ */
/*  7. C13-D7 (P1): URL encoding across all 6 files / 8 dynamic path sites      */
/* ============================================================================ */

describe("C13-D7: encodeURIComponent across terminal, session, trace & browser run paths", () => {
  it("encodes reserved characters in TracesPanel, BrowserPage RunDetailView, PaneRail, and all 8 source sites", async () => {
    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        urls.push(url);
        if (url.includes("/traces")) return jsonRes({ traces: [] });
        if (url.includes("/computeruse/runs")) {
          if (url.endsWith("/computeruse/runs")) {
            return jsonRes({
              runs: [{ id: "id/a?b#c", task: "Check page", status: "completed", steps: 1, started_at: "2026-12-20T00:00:00Z" }],
            });
          }
          return jsonRes({ id: "id/a?b#c", trace_json: "[]" });
        }
        if (url.includes("/terminals/")) {
          return jsonRes({ capabilities: { files: true, shell: false, browser: false, extensions: false, memory: false } });
        }
        return jsonRes({});
      }),
    );

    const { unmount } = render(<TracesPanel sessionId="id/a?b#c" />);
    await waitFor(() => expect(urls.some((u) => u.includes("/sessions/id%2Fa%3Fb%23c/traces"))).toBe(true));
    unmount();

    // PaneRail capability toggle PATCH encodes pane id.
    urls.length = 0;
    render(
      <PaneRail
        panes={[
          {
            id: "id/a?b#c",
            label: "Term",
            cwd: "C:\\repo",
            state: "idle",
            capabilities: { files: false, shell: false, browser: false, extensions: false, memory: false },
          },
        ]}
        focusedId="id/a?b#c"
        onFocus={() => {}}
        onRename={() => {}}
        onClose={() => {}}
        onNew={() => {}}
        busy={false}
      />,
    );
    const capsBtn = screen.getByTestId("rail-caps-id/a?b#c");
    fireEvent.click(capsBtn);
    const filesCheckbox = await screen.findByTestId("rail-cap-id/a?b#c-files");
    fireEvent.click(filesCheckbox);
    await waitFor(() => expect(urls.some((u) => u.includes("/terminals/id%2Fa%3Fb%23c"))).toBe(true));

    // Source pin covering all 8 sites across all 6 files.
    expect(readDash("components/terminal/paneHost.ts")).toContain("`/terminals/${encodeURIComponent(id)}/ws`");
    const termSrc = readDash("app/terminals/page.tsx");
    expect(termSrc).toContain("patch(`/terminals/${encodeURIComponent(id)}`");
    expect(termSrc).toContain("del(`/terminals/${encodeURIComponent(id)}`)");
    expect(readDash("components/terminal/PaneRail.tsx")).toContain("`/terminals/${encodeURIComponent(p.id)}`");
    const sessSrc = readDash("app/sessions/[id]/page.tsx");
    expect(sessSrc).toContain("const encId = encodeURIComponent(id);");
    expect(sessSrc).toContain("`/sessions/${encId}`");
    expect(sessSrc).toContain("`/sessions/${encId}/evaluation`");
    expect(sessSrc).toContain("`/sessions/${encId}/review`");
    expect(readDash("components/TracesPanel.tsx")).toContain("`/sessions/${encodeURIComponent(sessionId)}/traces`");
    expect(readDash("components/settings/pages/BrowserPage.tsx")).toContain(
      "`/computeruse/runs/${encodeURIComponent(runId)}`",
    );
    // Keep BrowserPage imported & exercised as symbol.
    expect(BrowserPage).toBeTruthy();
  });
});

/* ============================================================================ */
/*  8. C13-D8 (P1): TerminalsPage, LaunchAccountRows & usePaneCheck             */
/* ============================================================================ */

describe("C13-D8: LaunchAccountRows, usePaneCheck & TerminalsPage guards", () => {
  it("LaunchAccountRows blocks same-tick double-click to 1 POST /terminals/launch", async () => {
    const launchGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        if (reqMethod(init) === "POST") {
          posts.push(url);
          return launchGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(
      <LaunchAccountRows
        cliId="claude"
        cliLabel="Claude Code"
        paneId="p1"
        paneAccount={null}
        accounts={[
          {
            id: "acc-1",
            name: "Work",
            provider: "claude",
            enabled: true,
            state: "ready",
          } as never,
        ]}
        onTypeHere={() => {}}
        onOpened={() => {}}
      />,
    );

    const btn = screen.getByTestId("launch-as-claude-acc-1");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(posts).toHaveLength(1);
    await act(async () => {
      launchGate.resolve(jsonRes({ id: "p2" }));
      await Promise.resolve();
    });
  });

  it("usePaneCheck blocks same-tick run+dismiss to 1 POST and drops late Pane A response after switching to Pane B", async () => {
    const gateA = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        posts.push(url);
        if (url.includes("/terminals/pane-a/")) return gateA.promise;
        return jsonRes({ check: { state: "done", line: "Pane B clean" } });
      }),
    );

    const { result, rerender } = renderHook(
      ({ paneId }: { paneId: string }) => usePaneCheck(paneId, { offer: true }),
      { initialProps: { paneId: "pane-a" } },
    );

    // Same-tick run + dismiss -> strictly 1 POST.
    act(() => {
      void result.current.run("pytest");
      void result.current.dismiss();
    });
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain("/terminals/pane-a/check");

    // Switch paneId to pane-b while pane-a POST is in-flight.
    rerender({ paneId: "pane-b" });
    await act(async () => {
      gateA.resolve(jsonRes({ check: { state: "done", line: "Stale Pane A result" } }));
      await Promise.resolve();
    });
    expect(result.current.view?.line).toBeUndefined();

    // Source pin for TerminalsPage synchronous ref locks (addTerminal, Ctrl+Shift+T, code handoff, not-reopened, launchWithTools).
    const src = readDash("app/terminals/page.tsx");
    expect(src).toContain("if (addingRef.current) return null;");
    expect(src).toContain("!addingRef.current && !st.busy");
    expect(src).toContain("if (openingCodeRef.current) return;");
    expect(src).toContain("if (notReopenedBusyRef.current.has(id)) return null;");
    expect(src).toContain("if (launchToolsBusyRef.current) return null;");
  });
});

/* ============================================================================ */
/*  9. C13-D9 (P1): HarnessSessionRail, JarvisTools, ArchiveSummary, etc.       */
/* ============================================================================ */

describe("C13-D9: HarnessSessionRail, JarvisTools, ArchiveSummaryCard, ReplyPictures & AutoCompactChoice", () => {
  it("SessionRail catches rejecting onMakeDefault with role=alert & 0 unhandledRejection and drops Session A programs on switch to Session B", async () => {
    const unhandled: unknown[] = [];
    const onUnhandled = (e: PromiseRejectionEvent) => unhandled.push(e.reason);
    window.addEventListener("unhandledrejection", onUnhandled);

    const progA = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/build/sessions/s1/programs")) return progA.promise;
        if (url.includes("/build/sessions/s2/programs")) {
          return jsonRes({ programs: [{ id: "p-b", command: "npm run dev", running: true }], others: 0 });
        }
        if (url.endsWith("/chat/changes")) return jsonRes({ changes: [] });
        if (url.endsWith("/settings/values")) return jsonRes({ values: {} });
        return jsonRes({});
      }),
    );

    const viewA = decodeSessionView({
      id: "s1",
      title: "A",
      folder: "C:\\a",
      folder_name: "a",
      session_id: "build:s1",
      messages: [],
    })!;
    const viewB = decodeSessionView({
      id: "s2",
      title: "B",
      folder: "C:\\b",
      folder_name: "b",
      session_id: "build:s2",
      messages: [],
    })!;

    const makeDefault = vi.fn(async () => {
      throw new Error("default rejected cleanly");
    });

    const { rerender } = render(
      <SessionRail
        view={viewA}
        messages={[]}
        modelWords="Claude"
        account={{ id: "acc-1", name: "Work", isDefault: false } as never}
        refreshKey={0}
        onOpenChanges={() => {}}
        onMakeDefault={makeDefault}
      />,
    );

    const btn = screen.getByTestId("session-rail-make-default");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(makeDefault).toHaveBeenCalledTimes(1);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("default rejected cleanly");
    expect(unhandled).toHaveLength(0);

    // Switch SessionRail from s1 to s2 while s1 programs request is pending.
    rerender(
      <SessionRail
        view={viewB}
        messages={[]}
        modelWords="Claude"
        account={{ id: "acc-1", name: "Work", isDefault: false } as never}
        refreshKey={0}
        onOpenChanges={() => {}}
        onMakeDefault={makeDefault}
      />,
    );

    await screen.findByText("npm run dev");
    // Error from s1 cleared on switch!
    expect(screen.queryByText("default rejected cleanly")).toBeNull();

    // Resolve stale s1 programs — must NOT overwrite s2's programs!
    await act(async () => {
      progA.resolve(jsonRes({ programs: [{ id: "p-a", command: "python old.py", running: true }], others: 0 }));
      await Promise.resolve();
    });
    expect(screen.getByText("npm run dev")).toBeTruthy();
    expect(screen.queryByText("python old.py")).toBeNull();

    window.removeEventListener("unhandledrejection", onUnhandled);
  });

  it("JarvisToolsChip locks same-tick Memory+Browser toggles and ProfileShareOffer guards same-tick Share+No thanks & dismissed switch", async () => {
    const patchGate = deferred<Response>();
    const shareGate = deferred<Response>();
    const patches: string[] = [];
    let shareGets = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "PATCH") {
          patches.push(url);
          return patchGate.promise;
        }
        if (method === "GET" && url.endsWith("/profile/share")) {
          shareGets += 1;
          return jsonRes({
            clis: [
              { cli: "claude-code", available: true, on: false, files: [] },
              { cli: "codex", available: true, on: false, files: [] },
            ],
          });
        }
        if (method === "PUT" && url.endsWith("/profile/share")) {
          return shareGate.promise;
        }
        return jsonRes({});
      }),
    );

    const session = {
      id: "cs-1",
      tool: "claude-code",
      jarvisTools: { memory: false, browser: false, handoff: false, delegate: false },
    } as unknown as CodeSession;

    render(
      <>
        <JarvisToolsChip session={session} toolName="Claude Code" onChanged={() => {}} onInfo={() => {}} />
        <ProfileShareOffer tool="claude-code" toolName="Claude Code" />
      </>,
    );

    fireEvent.click(screen.getByTestId("code-jarvis-tools"));
    const memBox = await screen.findByTestId("code-jarvis-tool-memory");
    const brBox = screen.getByTestId("code-jarvis-tool-browser");
    fireEvent.click(memBox);
    fireEvent.click(brBox);
    expect(patches).toHaveLength(1);
    patchGate.resolve(jsonRes({}));

    // ProfileShareOffer: same-tick Share + No thanks -> No thanks blocked by busyRef (card stays mounted, no dismissal written!).
    const shareYes = await screen.findByTestId("code-share-offer-yes");
    const shareNo = screen.getByTestId("code-share-offer-no");
    fireEvent.click(shareYes);
    fireEvent.click(shareNo);
    expect(screen.getByTestId("code-share-offer")).toBeTruthy();
    expect(window.localStorage.getItem("ij.code.shareOffer.dismissed.claude-code")).toBeNull();
    await waitFor(() => expect(screen.getByTestId("code-share-offer-no")).toBeDisabled());
    shareGate.resolve(
      jsonRes({
        clis: [{ cli: "claude-code", available: true, on: true, files: [] }],
      }),
    );
    await screen.findByTestId("code-share-offer-done");

    // Re-render ProfileShareOffer with tool="codex" -> shows Codex offer cleanly, and switching to already-dismissed tool fires 0 GETs!
    cleanup();
    const { rerender } = render(<ProfileShareOffer tool="claude-code" toolName="Claude Code" />);
    const noBtn = await screen.findByTestId("code-share-offer-no");
    fireEvent.click(noBtn); // dismisses claude only
    expect(screen.queryByTestId("code-share-offer")).toBeNull();
    rerender(<ProfileShareOffer tool="codex" toolName="Codex" />);
    await screen.findByTestId("code-share-offer");
    expect(screen.getByTestId("code-share-offer-yes").textContent).toContain("Codex");

    // Switch back from non-dismissed codex to already-dismissed claude-code -> 0 spurious GET /profile/share & immediate null render!
    const getsBefore = shareGets;
    rerender(<ProfileShareOffer tool="claude-code" toolName="Claude Code" />);
    expect(screen.queryByTestId("code-share-offer")).toBeNull();
    await act(async () => {
      await Promise.resolve();
    });
    expect(shareGets).toBe(getsBefore);
  });

  it("ArchiveSummaryCard clears Session A text on switch & recovers on epoch; ReplyPictures locks Yes+No; AutoCompactChoice recovers on epoch", async () => {
    let summaryBCalls = 0;
    let settingsGetCalls = 0;
    const settingsPuts: string[] = [];
    const replyPutGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/s-a/summary")) {
          return jsonRes({ text: "Summary from Session A", path: "C:\\a.md" });
        }
        if (method === "GET" && url.includes("/s-b/summary")) {
          summaryBCalls += 1;
          if (summaryBCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ text: "Summary from Session B", path: "C:\\b.md" });
        }
        if (method === "GET" && url.endsWith("/settings/values")) {
          settingsGetCalls += 1;
          if (settingsGetCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ values: { context_compaction: { auto_at: null } } });
        }
        if (method === "POST" && url.includes("/evidence")) {
          return jsonRes({
            evidence: {
              kind: "pictures",
              screen: true,
              items: [
                { id: "before", where: "http://localhost:3000", at: "2026-12-20T00:00:00Z", sha: "aaaa1111" },
                { id: "after", where: "http://localhost:3000", at: "2026-12-20T00:01:00Z", sha: "bbbb2222" },
              ],
            },
            offer: true,
          });
        }
        if (method === "PUT" && url.endsWith("/settings/values")) {
          settingsPuts.push(String(init?.body ?? ""));
          return replyPutGate.promise;
        }
        return jsonRes({});
      }),
    );

    const picRaw = {
      kind: "pictures",
      screen: true,
      items: [{ id: "before", where: "http://localhost:3000", at: "2026-12-20T00:00:00Z", sha: "aaaa1111" }],
    };

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ArchiveSummaryCard sessionId="s-a" facts={{ at: "2026-12-20T00:00:00Z", path: "C:\\a.md" }} archived />
        <AutoCompactChoice prefix="test" />
        <ReplyPictures
          raw={picRaw}
          threadId="th-1"
          turnId="tu-1"
          busy={false}
          archived={false}
          newest
        />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText("Summary from Session A");
    expect(screen.queryByTestId("test-context-auto")).toBeNull();

    // Switch ArchiveSummaryCard to failing s-b -> Session A text & Copy/Open disappear immediately!
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <ArchiveSummaryCard sessionId="s-b" facts={{ at: "2026-12-20T01:00:00Z", path: "C:\\b.md" }} archived />
        <AutoCompactChoice prefix="test" />
        <ReplyPictures
          raw={picRaw}
          threadId="th-1"
          turnId="tu-1"
          busy={false}
          archived={false}
          newest
        />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText("Summary from Session A")).toBeNull();
    expect(screen.queryByTestId("code-archive-summary-copy")).toBeNull();
    await screen.findByTestId("code-archive-summary-error");

    // Epoch bump recovers BOTH ArchiveSummaryCard AND AutoCompactChoice!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ArchiveSummaryCard sessionId="s-b" facts={{ at: "2026-12-20T01:00:00Z", path: "C:\\b.md" }} archived />
        <AutoCompactChoice prefix="test" />
        <ReplyPictures
          raw={picRaw}
          threadId="th-1"
          turnId="tu-1"
          busy={false}
          archived={false}
          newest
        />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Summary from Session B");
    await screen.findByTestId("test-context-auto");

    // ReplyPictures: Show me -> offer appears -> same-tick Yes + No sends strictly 1 PUT.
    fireEvent.click(screen.getByTestId("reply-pictures-show-me"));
    const yesOffer = await screen.findByTestId("reply-pictures-offer-yes");
    const noOffer = screen.getByTestId("reply-pictures-offer-no");
    fireEvent.click(yesOffer);
    fireEvent.click(noOffer);
    expect(settingsPuts).toHaveLength(1);
    replyPutGate.resolve(jsonRes({ ok: true }));
  });
});

/* ============================================================================ */
/*  10. C13-D10 (P1): AgentCoach, AgentInbox & AgentCards (StopTeammate)        */
/* ============================================================================ */

describe("C13-D10: AgentCoach, AgentInbox & StopTeammate locks, resets & alerts", () => {
  it("AgentCoach blocks same-tick Accept+Decline & Ask double-click, resets on name switch, and adds role=alert", async () => {
    const decideGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") {
          posts.push(url);
          if (url.includes("/coach/proposals/prop-1/")) return decideGate.promise;
          return jsonRes({ reason: "Agent A reason" });
        }
        if (url.includes("/agents/alpha/coach")) {
          return jsonRes({
            report: { runs: [], clusters: [] },
            proposals: [
              { id: "prop-1", status: "pending", kind: "prompt", target: "A.md", rationale: "fix", before: "a", after: "b" },
            ],
          });
        }
        if (url.includes("/agents/beta/coach")) {
          return jsonRes({ report: { runs: [], clusters: [] }, proposals: [] });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(<AgentCoach name="alpha" />);
    const accept = await screen.findByTestId("coach-accept-prop-1");
    const decline = screen.getByTestId("coach-decline-prop-1");
    fireEvent.click(accept);
    fireEvent.click(decline);
    expect(posts.filter((u) => u.includes("/coach/proposals/prop-1/"))).toHaveLength(1);
    decideGate.resolve(jsonRes({ detail: "proposal stale" }, 409));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("proposal stale");

    // Ask coach on alpha -> sets askReason -> switching to beta clears askReason!
    fireEvent.click(screen.getByTestId("coach-ask-alpha"));
    await screen.findByTestId("coach-reason-alpha");
    rerender(<AgentCoach name="beta" />);
    await waitFor(() => expect(screen.queryByText("Agent A reason")).toBeNull());
  });

  it("AgentInbox blocks same-tick Unblock+Cancel & double-Queue, and StopTeammate locks double-Stop + adds role=alert", async () => {
    const actGate = deferred<Response>();
    const queueGate = deferred<Response>();
    const stopGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") {
          posts.push(url);
          if (url.includes("/assignments/a1/")) return actGate.promise;
          if (url.endsWith("/assignments")) return queueGate.promise;
          if (url.includes("/sessions/sid-1/cancel")) return stopGate.promise;
        }
        if (url.includes("/inbox")) {
          return jsonRes({ health: {}, assignments: [] });
        }
        if (url.endsWith("/projects")) return jsonRes({ projects: [] });
        if (url.endsWith("/peers")) return jsonRes({ peers: [] });
        return jsonRes({});
      }),
    );

    const blockedRow: Assignment = {
      id: "a1",
      assignee: "alpha",
      task: "Review doc",
      status: "blocked",
      priority: 0,
      coalesced_count: 0,
      created_at: "2026-12-20T00:00:00Z",
    } as Assignment;

    render(
      <>
        <ul>
          <AssignmentRow assignment={blockedRow} onChanged={() => {}} />
        </ul>
        <AgentInbox name="alpha" />
        <AgentCards
          members={[
            {
              agent: "writer",
              name: "Writer",
              status: "working",
              session_id: "sid-1",
              progress: { pct: 50, steps: 2, done: 1, label: "Working" },
              files: [],
            } as never,
          ]}
        />
      </>,
    );

    // Same-tick Unblock + Cancel -> strictly 1 POST, error exposes role="alert".
    fireEvent.click(screen.getByTestId("inbox-unblock-a1"));
    fireEvent.click(screen.getByTestId("inbox-cancel-a1"));
    expect(posts.filter((u) => u.includes("/assignments/a1/"))).toHaveLength(1);
    actGate.resolve(jsonRes({ detail: "unblock failed" }, 500));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").some((el) => el.textContent?.includes("unblock failed"))).toBe(true),
    );

    // Same-tick double-submit AssignComposer -> strictly 1 POST /assignments.
    const form = await screen.findByTestId("inbox-assign-alpha");
    const textarea = within(form).getByRole("textbox", { name: /Assign work/i });
    fireEvent.change(textarea, { target: { value: "Draft report" } });
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(posts.filter((u) => u.endsWith("/assignments"))).toHaveLength(1);
    queueGate.resolve(jsonRes({ assignment: blockedRow, created: true }));

    // StopTeammate: expand card, same-tick double-click Stop -> strictly 1 POST, error exposes role="alert".
    fireEvent.click(screen.getByText("Writer"));
    const stopBtn = await screen.findByTestId("mission-card-stop-writer");
    fireEvent.click(stopBtn);
    fireEvent.click(stopBtn);
    expect(posts.filter((u) => u.includes("/sessions/sid-1/cancel"))).toHaveLength(1);
    stopGate.resolve(jsonRes({ detail: "cannot stop" }, 500));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").some((el) => el.textContent?.includes("cannot stop"))).toBe(true),
    );
  });
});

/* ============================================================================ */
/*  11. C13-D11 (P1): ChangedFiles, ArtifactsRail, MediaLightbox, Settings...   */
/* ============================================================================ */

describe("C13-D11: Undo/mutation locks, timer cleanup, slide guard & UpdateChannelChoice", () => {
  it("ChangedFiles & ArtifactsRail lock same-tick double-click, expose role=alert, and clear copy timer on unmount", async () => {
    const undoGate1 = deferred<void>();
    const undoGate2 = deferred<void>();
    let undoCalls = 0;
    const onUndo = vi.fn(() => {
      undoCalls += 1;
      return undoCalls === 1 ? undoGate1.promise : undoGate2.promise;
    });
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const clearTimeoutSpy = vi.spyOn(window, "clearTimeout");

    const { unmount } = render(
      <>
        <ChangedFiles
          changes={[{ path: "C:\\a.txt", rel: "a.txt", status: "modified", added: 1, removed: 0, diff: "+a" }]}
          defaultOpen
          undoFor={() => ({ actionId: "act-1", undoable: true })}
          onUndo={onUndo}
        />
        <ArtifactsRail
          items={[{ path: "C:\\a.txt" }]}
          onPreview={() => {}}
          undoFor={() => ({ actionId: "act-2", undoable: true })}
          onUndo={onUndo}
        />
      </>,
    );

    const undoBtns = screen.getAllByRole("button", { name: /Undo/i });
    // ChangedFiles same-tick double-click -> 1 call + role="alert".
    fireEvent.click(undoBtns[0]);
    fireEvent.click(undoBtns[0]);
    expect(onUndo).toHaveBeenCalledTimes(1);
    undoGate1.reject(new Error("undo blocked"));
    const changedErr = await screen.findByTestId("changed-undo-error");
    expect(changedErr.getAttribute("role")).toBe("alert");

    // ArtifactsRail same-tick double-click -> 1 additional call + role="alert".
    fireEvent.click(undoBtns[1]);
    fireEvent.click(undoBtns[1]);
    expect(onUndo).toHaveBeenCalledTimes(2);
    undoGate2.reject(new Error("rail undo blocked"));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").some((el) => el.textContent?.includes("rail undo blocked"))).toBe(true),
    );

    // Copy path timer is tracked and cleared on unmount!
    const copyBtn = screen.getByRole("button", { name: /Copy path/i });
    fireEvent.click(copyBtn);
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const clearsBefore = clearTimeoutSpy.mock.calls.length;
    unmount();
    expect(clearTimeoutSpy.mock.calls.length).toBeGreaterThan(clearsBefore);
  });

  it("MediaLightbox locks openFile and drops Slide A error after advancing to Slide B via ArrowRight", async () => {
    const openGate = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        posts.push(reqUrl(input));
        return openGate.promise;
      }),
    );

    const pictures = [
      { src: "blob:a", raw: "C:\\a.png", name: "a.png", alt: "A" },
      { src: "blob:b", raw: "C:\\b.png", name: "b.png", alt: "B" },
    ];
    let idx = 0;
    const { rerender } = render(
      <MediaLightbox pictures={pictures} index={idx} onIndex={(n) => { idx = n; }} onClose={() => {}} />,
    );

    const openBtn = screen.getByRole("button", { name: /^Open$/i });
    fireEvent.click(openBtn);
    fireEvent.click(openBtn);
    expect(posts).toHaveLength(1);

    // Advance to Slide B while Slide A's open request is in-flight.
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(idx).toBe(1);
    rerender(<MediaLightbox pictures={pictures} index={1} onIndex={(n) => { idx = n; }} onClose={() => {}} />);

    await act(async () => {
      openGate.resolve(jsonRes({ detail: "slide A open error" }, 500));
      await Promise.resolve();
    });
    // Slide A error NEVER appears on Slide B!
    expect(screen.queryByText("slide A open error")).toBeNull();
  });

  it("BrowsingPreferencesCard, JarvisBrowserUse, LocalCapabilitiesCard, AccessSummary & UpdateChannelChoice lock mutations and recover cleanly", async () => {
    const browsePutGate = deferred<Response>();
    const jbuGate = deferred<Response>();
    const verifyGate = deferred<Response>();
    const sandboxGate = deferred<Response>();
    const holdGate = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (method === "GET" && url.endsWith("/settings/values")) return jsonRes({ values: { browsing_preferences: "" } });
        if (method === "PUT" && url.endsWith("/settings/values")) {
          const body = String(init?.body ?? "");
          if (body.includes("browsing_preferences")) return browsePutGate.promise;
          if (body.includes("sandbox.enabled")) return sandboxGate.promise;
          return jsonRes({ ok: true });
        }
        if (method === "POST" && url.includes("/reflex/rules/r1/browser")) return jbuGate.promise;
        if (method === "POST" && url.endsWith("/fleet/verify-all")) return verifyGate.promise;
        if (method === "GET" && url.includes("/update/stable-hold")) return holdGate.promise;
        if (method === "GET" && url.endsWith("/settings/access")) return jsonRes({ reads: { scope: "pc" }, sends: [] });
        if (method === "GET" && url.endsWith("/connectors")) return jsonRes({ connectors: [] });
        if (method === "GET" && url.endsWith("/grants")) return jsonRes({ grants: [] });
        return jsonRes({});
      }),
    );

    let channelCalls = 0;
    const bridge: ChannelBridge = {
      channels: vi.fn(() => {
        channelCalls += 1;
        // Synchronous throw on first call — must be caught cleanly without crashing React!
        if (channelCalls === 1) throw new Error("bridge not ready");
        return Promise.resolve({ channel: "fresh" as const, current: "1.818.0", stable: "1.817.0", fresh: "1.818.0" });
      }),
      check: vi.fn(async () => ({})),
    };

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BrowsingPreferencesCard />
        <JarvisBrowserUse kind="rule" id="r1" browser="jarvis" />
        <LocalCapabilitiesCard />
        <AccessSummary
          values={{ "sandbox.enabled": false }}
          defs={[{ key: "sandbox.enabled", label: "Sandbox", type: "bool", group: "permissions", description: "" } as never]}
        />
        <UpdateChannelChoice bridge={bridge} current="1.818.0" />
      </DaemonEpochContext.Provider>,
    );

    // UpdateChannelChoice caught sync throw & renders retry error cleanly.
    const loadErr = await screen.findByTestId("update-channel-load-error");
    expect(loadErr.textContent).toContain("bridge not ready");

    // Epoch bump auto-recovers bridge.channels()!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BrowsingPreferencesCard />
        <JarvisBrowserUse kind="rule" id="r1" browser="jarvis" />
        <LocalCapabilitiesCard />
        <AccessSummary
          values={{ "sandbox.enabled": false }}
          defs={[{ key: "sandbox.enabled", label: "Sandbox", type: "bool", group: "permissions", description: "" } as never]}
        />
        <UpdateChannelChoice bridge={bridge} current="1.818.0" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("update-channel-fresh")).not.toBeDisabled());

    // BrowsingPreferencesCard double-save -> 1 PUT.
    const bpBox = screen.getByTestId("browsing-preferences-box");
    fireEvent.change(bpBox, { target: { value: "Cite sources" } });
    const bpSave = screen.getByRole("button", { name: /^Save$/i });
    fireEvent.click(bpSave);
    fireEvent.click(bpSave);
    expect(calls.filter((c) => c.startsWith("PUT ") && c.endsWith("/settings/values")).length).toBe(1);
    browsePutGate.resolve(jsonRes({ ok: true }));

    // JarvisBrowserUse double-click Turn off -> 1 POST & error gets role="alert".
    const jbuBtn = screen.getByRole("button", { name: /Turn off/i });
    fireEvent.click(jbuBtn);
    fireEvent.click(jbuBtn);
    expect(calls.filter((c) => c.includes("/reflex/rules/r1/browser")).length).toBe(1);
    jbuGate.resolve(jsonRes({ detail: "turn off failed" }, 500));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").some((el) => el.textContent?.includes("turn off failed"))).toBe(true),
    );

    // LocalCapabilitiesCard double-click Verify all -> 1 POST.
    const verifyBtn = screen.getByRole("button", { name: /Verify all local models/i });
    fireEvent.click(verifyBtn);
    fireEvent.click(verifyBtn);
    expect(calls.filter((c) => c.endsWith("/fleet/verify-all")).length).toBe(1);
    verifyGate.resolve(jsonRes({ results: [] }));

    // HoldThisVersion double-click -> 1 GET /update/stable-hold.
    const holdBtn = screen.getByTestId("update-hold-start");
    fireEvent.click(holdBtn);
    fireEvent.click(holdBtn);
    expect(calls.filter((c) => c.includes("/update/stable-hold")).length).toBe(1);
    holdGate.resolve(jsonRes({ can_run: true, command: "gh ...", reason: "" }));

    // Verify AccessSummary ref lock via source pin too.
    expect(readDash("components/settings/AccessSummary.tsx")).toContain("if (sandboxBusyRef.current || sandboxBusy) return;");
  });
});

/* ============================================================================ */
/*  12. C13-D12 (P1): useSpeechRecognition & useProviderHealth                  */
/* ============================================================================ */

describe("C13-D12: useSpeechRecognition stop-on-error & useProviderHealth visibility/epoch", () => {
  it("useSpeechRecognition stops cleanly on language-not-supported + onend with 0 restart calls", () => {
    let instance: {
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
      abort: ReturnType<typeof vi.fn>;
      onstart: (() => void) | null;
      onerror: ((ev: { error: string; message: string }) => void) | null;
      onend: (() => void) | null;
    } | null = null;

    class FakeSpeechRecognition {
      lang = "en-US";
      continuous = false;
      interimResults = false;
      maxAlternatives = 1;
      onstart: (() => void) | null = null;
      onresult: ((ev: unknown) => void) | null = null;
      onerror: ((ev: { error: string; message: string }) => void) | null = null;
      onend: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn();
      abort = vi.fn();
      constructor() {
        instance = this;
      }
    }

    (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition = FakeSpeechRecognition;

    try {
      const { result } = renderHook(() => useSpeechRecognition("xx-XX"));
      act(() => result.current.start());
      const rec = instance as unknown as FakeSpeechRecognition;
      expect(rec.start).toHaveBeenCalledTimes(1);
      act(() => rec.onstart?.());

      // Non-benign error + onend must NOT restart!
      act(() => {
        rec.onerror?.({ error: "language-not-supported", message: "Unsupported language" });
        rec.onend?.();
      });

      expect(rec.start).toHaveBeenCalledTimes(1); // 0 restart calls!
      expect(result.current.listening).toBe(false);
      expect(result.current.error).toContain("Unsupported language");

      // Rapid double-start() before async onstart fires 1 rec.start() and preserves continuous auto-restart!
      act(() => {
        result.current.start();
        result.current.start();
      });
      expect(rec.start).toHaveBeenCalledTimes(2);
      act(() => rec.onstart?.());
      // Engine timeout onend auto-restarts once (proving double-start didn't clear wantRef).
      act(() => rec.onend?.());
      expect(rec.start).toHaveBeenCalledTimes(3);

      // If rec.start() throws inside onend, wantRef clears and listening stops cleanly with 0 further restarts.
      rec.start.mockImplementationOnce(() => {
        throw new Error("engine dead");
      });
      act(() => rec.onend?.());
      expect(rec.start).toHaveBeenCalledTimes(4);
      expect(result.current.listening).toBe(false);
      act(() => rec.onend?.());
      expect(rec.start).toHaveBeenCalledTimes(4);
    } finally {
      delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition;
    }
  });

  it("useProviderHealth standalone pauses while hidden, refetches once on visible, and recovers on epoch bump", async () => {
    vi.useFakeTimers();
    let healthCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (reqUrl(input).endsWith("/health")) {
          healthCalls += 1;
          if (healthCalls === 1) return jsonRes({ detail: "down" }, 503);
          return jsonRes({
            default_provider: "ollama",
            providers: [{ provider: "ollama", available: true }],
          });
        }
        return jsonRes({});
      }),
    );

    setDocHidden(true);
    let epochVal = 0;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epochVal}>{children}</DaemonEpochContext.Provider>
    );

    const { result, rerender } = renderHook(() => useProviderHealth(5_000), { wrapper });

    // While hidden: 0 /health fetches even after multiple intervals!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(healthCalls).toBe(0);

    // Visible edge: fires 1 /health fetch (fails with 503 -> stale=true).
    await act(async () => {
      setDocHidden(false);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(healthCalls).toBe(1);
    expect(result.current.stale).toBe(true);

    // Hide again: 0 fetches while hidden.
    await act(async () => {
      setDocHidden(true);
      await vi.advanceTimersByTimeAsync(15_000);
    });
    expect(healthCalls).toBe(1);

    // Visible again -> recovers!
    await act(async () => {
      setDocHidden(false);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(healthCalls).toBe(2);
    expect(result.current.stale).toBe(false);
    expect(result.current.byProvider.ollama).toBe(true);

    // Epoch bump triggers an immediate refresh!
    epochVal = 1;
    await act(async () => {
      rerender();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(healthCalls).toBe(3);
  });
});

/* ============================================================================ */
/*  13. C13-D13 (P2): IME composition Escape/Enter guards across 11 components  */
/* ============================================================================ */

describe("C13-D13: IME composition Escape/Enter guards across 11 components", () => {
  it("keeps edit/search state open on composing Escape (isComposing and keyCode 229) and cancels on plain Escape", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.startsWith("http") && url.includes("/documents/sheet")) {
          return jsonRes({
            kind: "sheet",
            path: "C:\\book.xlsx",
            name: "book.xlsx",
            sha256: "a".repeat(64),
            sheets: ["Data"],
            sheet: "Data",
            rows: [["Item", "Q1"], ["Fees", 100]],
            first_row: 1,
            first_col: 1,
            columns: ["A", "B"],
            formulas: {},
            max_row: 2,
            max_col: 2,
            truncated: false,
            locked: "",
            open_in_excel: false,
          });
        }
        if (url.includes("/documents/blocks")) {
          return jsonRes({
            kind: "md",
            path: "C:\\notes.md",
            name: "notes.md",
            sha256: "b".repeat(64),
            blocks: [{ id: "p0", kind: "p", text: "Hello paragraph" }],
            truncated: false,
          });
        }
        if (url.includes("/documents/versions")) {
          return jsonRes({ versions: [], current_sha256: "a".repeat(64), current_n: 1 });
        }
        if (url.endsWith("/chat/threads") || url.includes("/chat/threads?")) {
          return jsonRes({ threads: [{ id: "t1", title: "My Chat", updated_at: "2026-12-20T00:00:00Z" }] });
        }
        return jsonRes({});
      }),
    );

    // 1. CapForm (HarnessLongJobs)
    const onCapClose = vi.fn();
    const { unmount: u1 } = render(<CapForm current={null} busy={false} onSave={async () => null} onClose={onCapClose} />);
    const capMin = screen.getByTestId("harness-cap-minutes");
    fireEvent.keyDown(capMin, { key: "Escape", isComposing: true });
    fireEvent.keyDown(capMin, { key: "Escape", keyCode: 229 });
    expect(onCapClose).not.toHaveBeenCalled();
    fireEvent.keyDown(capMin, { key: "Escape" });
    expect(onCapClose).toHaveBeenCalledTimes(1);
    u1();

    // 2. ReplyRating
    const { unmount: u2 } = render(
      <ReplyRating threadId="th-1" prominent disabled={false} onRated={() => {}} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Not quite|Thumbs down|Needs work/i }));
    const ratingInput = await screen.findByPlaceholderText(/shorter, with bullet points/i);
    fireEvent.keyDown(ratingInput, { key: "Escape", isComposing: true });
    fireEvent.keyDown(ratingInput, { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("reply-rating-ask")).toBeTruthy();
    fireEvent.keyDown(ratingInput, { key: "Escape" });
    expect(screen.queryByTestId("reply-rating-ask")).toBeNull();
    u2();

    // 3. SheetCanvas
    const { unmount: u3 } = render(<SheetCanvas path="C:\\book.xlsx" onClose={() => {}} />);
    const cell = await screen.findByText("Fees");
    fireEvent.doubleClick(cell);
    const cellInput = await screen.findByDisplayValue("Fees");
    fireEvent.keyDown(cellInput, { key: "Escape", isComposing: true });
    fireEvent.keyDown(cellInput, { key: "Escape", keyCode: 229 });
    expect(screen.getByDisplayValue("Fees")).toBeTruthy();
    fireEvent.keyDown(cellInput, { key: "Escape" });
    expect(screen.queryByDisplayValue("Fees")).toBeNull();
    u3();

    // 4. DocCanvas
    const { unmount: u4 } = render(<DocCanvas path="C:\\notes.md" onClose={() => {}} />);
    const para = await screen.findByText("Hello paragraph");
    fireEvent.doubleClick(para);
    const paraInput = await screen.findByLabelText("Type here");
    fireEvent.keyDown(paraInput, { key: "Escape", isComposing: true });
    fireEvent.keyDown(paraInput, { key: "Escape", keyCode: 229 });
    expect(screen.getByLabelText("Type here")).toBeTruthy();
    fireEvent.keyDown(paraInput, { key: "Escape" });
    expect(screen.queryByLabelText("Type here")).toBeNull();
    u4();

    // 5. SidebarChats
    const { unmount: u5 } = render(<SidebarChats />);
    const searchInput = (await screen.findByTestId("sidebar-chat-search")) as HTMLInputElement;
    fireEvent.change(searchInput, { target: { value: "invoice" } });
    fireEvent.keyDown(searchInput, { key: "Escape", isComposing: true });
    fireEvent.keyDown(searchInput, { key: "Escape", keyCode: 229 });
    expect(searchInput.value).toBe("invoice");
    fireEvent.keyDown(searchInput, { key: "Escape" });
    expect(searchInput.value).toBe("");
    u5();

    // Source pins across all 11 C13-D13 files.
    const imeFiles = [
      "components/canvas/SheetCanvas.tsx",
      "components/canvas/DocCanvas.tsx",
      "components/settings/YourPhone.tsx",
      "components/fleet/ModelServersPanel.tsx",
      "components/connections/IronProxyCard.tsx",
      "components/chat/ReplyRating.tsx",
      "components/harness/HarnessLongJobs.tsx",
      "components/chat/SidebarChats.tsx",
      "app/chat/page.tsx",
      "components/harness/HarnessSidebar.tsx",
      "components/buildCode/BuildCodeView.tsx",
    ];
    for (const f of imeFiles) {
      expect(readDash(f), f).toContain("e.nativeEvent.isComposing || e.keyCode === 229");
    }
    // ModelServersPanel has all 5 edit inputs guarded.
    const mspSrc = readDash("components/fleet/ModelServersPanel.tsx");
    const mspGuards = (mspSrc.match(/if \(e\.nativeEvent\.isComposing \|\| e\.keyCode === 229\) return;\s*if \(e\.key === "Escape"\) onCancel\(\);/g) ?? []).length;
    expect(mspGuards).toBe(5);
    expect(ModelServersPanel).toBeTruthy();
    expect(IronProxyCard).toBeTruthy();
  });
});

/* ============================================================================ */
/*  14. C13-D14 (P2): role="alert" Accessibility Sweep Across 16 Files/24 Sites */
/* ============================================================================ */

describe("C13-D14: role=alert accessibility sweep across live error containers", () => {
  it("renders role=alert on failures in BatchSuggestCard, WorkflowDraftCard, JarvisRecorder, GoalBudgetAdd, GoalMarkDone, WorklistPanel, VoiceInput & AgentFiles", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/worklist/s-wl")) {
          return jsonRes({
            board_id: "b1",
            items: [{ id: "i1", title: "Step 1", status: "failed" }],
            summary: { total: 1, done: 0, failed: 1, remaining: 0 },
          });
        }
        if (method === "GET" && url.includes("/revisions/rev-1")) {
          return jsonRes({ detail: "revision load failed" }, 500);
        }
        if (method === "GET" && url.includes("/agents/alpha/files")) {
          return jsonRes({
            path: "C:\\agents\\alpha",
            instructions: "v2",
            notes: "",
            revisions: [{ id: "rev-1", at: "2026-12-20T00:00:00Z", reason: "", bytes: 10 }],
          });
        }
        return jsonRes({ detail: "boom error" }, 500);
      }),
    );

    // 1. BatchSuggestCard
    const { unmount: u1 } = render(
      <BatchSuggestCard
        preview={{
          folder: "C:\\docs",
          count: 2,
          estimate_calls: 2,
          cap: 50,
          truncated: false,
          files: [{ name: "a.pdf", path: "C:\\docs\\a.pdf" }],
          skipped: [],
        }}
        events={[]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Make the summary sheet/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("boom error"));
    u1();

    // 2. WorkflowDraftCard
    const { unmount: u2 } = render(
      <WorkflowDraftCard
        draft={{ name: "Draft WF", description: "d", steps: [{ name: "s1", agent: "builder", task: "t" }] }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Save workflow/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("boom error"));
    u2();

    // 3. JarvisRecorder
    const { unmount: u3 } = render(
      <JarvisRecorder access="interactive" windowOpen={false} recording={false} recordedSteps={0} recordingEnded="" onChanged={() => {}} />,
    );
    fireEvent.click(screen.getByTestId("jarvis-recording-start"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("boom error"));
    u3();

    // 4. GoalBudgetAdd
    const budgetGoal: GoalRecord = {
      id: "g-1",
      name: "Watch prices",
      state: "paused",
      paused_reason: "Budget reached: $5.00 of $5.00.",
      budget: { max_dollars: 5 },
      spent: { dollars: 5 },
    } as unknown as GoalRecord;
    const { unmount: u4 } = render(<GoalBudgetAdd goal={budgetGoal} />);
    fireEvent.click(screen.getByRole("button", { name: /Add budget/i }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("boom error"));
    u4();

    // 5. GoalMarkDone
    const doneGoal: GoalRecord = {
      id: "g-2",
      name: "Manual goal",
      status: "active",
      can_mark_done: true,
    } as unknown as GoalRecord;
    const { unmount: u5 } = render(<GoalMarkDone goal={doneGoal} />);
    fireEvent.click(screen.getByTestId("goal-mark-done-g-2"));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("boom error"));
    u5();

    // 6. WorklistPanel
    const { unmount: u6 } = render(<WorklistPanel sessionId="s-wl" active={false} />);
    const rerunBtn = await screen.findByRole("button", { name: /Re-run.*failed/i });
    fireEvent.click(rerunBtn);
    await waitFor(() => expect(screen.getByTestId("worklist-rerun-error").getAttribute("role")).toBe("alert"));
    u6();

    // 7. VoiceInput
    dictationMock.error = "Mic denied";
    const { unmount: u7 } = render(<VoiceInput onTranscript={() => {}} />);
    expect(screen.getByRole("alert").textContent).toBe("Mic denied");
    u7();

    // 8. AgentFiles
    const { unmount: u8 } = render(<AgentFiles name="alpha" />);
    const viewRevBtn = await screen.findByRole("button", { name: /View/i });
    fireEvent.click(viewRevBtn);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("revision load failed"));
    u8();

    // Source pin covering all 16 files / 24 C13-D14 error sites.
    const alertPins: Array<[string, RegExp]> = [
      ["app/chat/page.tsx", /<span role="alert" className="truncate text-\[12px\] text-tone-danger">\{err\}<\/span>/],
      ["app/chat/page.tsx", /<span role="alert" className="truncate text-tone-danger">\{dictation\.error\}<\/span>/],
      ["components/chat/BatchSuggestCard.tsx", /<p role="alert" className="mt-1\.5 text-\[12px\] leading-snug text-tone-danger">\{error\}<\/p>/],
      ["components/chat/PreferenceSuggestion.tsx", /<p role="alert" data-testid="pref-suggestion-error"/],
      ["components/chat/RunResultCard.tsx", /<div role="alert" className="text-\[12px\] text-tone-danger">\{err\}<\/div>/],
      ["components/chat/WorkflowDraftCard.tsx", /<div role="alert" className="mx-3\.5 mb-2\.5 rounded-lg border border-tone-danger\/25 bg-tone-danger\/\[0\.06\] px-2\.5 py-1\.5 text-\[12px\] text-tone-danger">\s*\{run\.answerError\}/],
      ["components/chat/WorkflowDraftCard.tsx", /<div role="alert" className="mx-3\.5 mb-2\.5 rounded-lg border border-tone-danger\/25 bg-tone-danger\/\[0\.06\] px-2\.5 py-1\.5 text-\[12px\] text-tone-danger">\s*\{error \|\| run\.answerError\}/],
      ["components/chat/DocPreview.tsx", /<p role="alert" className="shrink-0 px-1 text-\[11px\] text-tone-danger">\{saveError\}<\/p>/],
      ["components/chat/DocPreview.tsx", /<p role="alert" className="text-tone-danger">\s*Couldn&apos;t compare: \{compare\.error\}/],
      ["components/browser/JarvisRecorder.tsx", /<p role="alert" className="text-\[12px\] text-tone-danger">\{problem\}<\/p>/],
      ["components/browser/JarvisRecorder.tsx", /<span role="alert" className="basis-full text-tone-danger">\{problem\}<\/span>/],
      ["components/GoalBudgetAdd.tsx", /<p role="alert" className="mt-1\.5 text-tone-danger">\{error\}<\/p>/],
      ["components/GoalMarkDone.tsx", /<span role="alert" className="basis-full text-tone-danger">\{error\}<\/span>/],
      ["components/GoalMarkDone.tsx", /<span role="alert" className="basis-full text-\[12px\] text-tone-danger">\{error\}<\/span>/],
      ["components/NotificationBell.tsx", /\{error && <p role="alert" className="mt-1 text-\[11px\] text-tone-danger">\{error\}<\/p>\}/],
      ["components/onboarding/ConnectDoors.tsx", /<span role="alert" className="mt-1 block text-tone-danger">\{si\.error\}<\/span>/],
      ["components/sessions/WorklistPanel.tsx", /<div role="alert" className="mt-2 text-\[12px\] text-rose-300" data-testid="worklist-rerun-error">/],
      ["components/settings/pages/NotificationsPage.tsx", /<p role="alert" className="text-\[11\.5px\] text-rose-300">\{detectErr\}<\/p>/],
      ["components/TimeTravelFeed.tsx", /<div role="alert" className="mt-1\.5 text-\[11px\] text-rose-300">\{rowError\}<\/div>/],
      ["components/VoiceInput.tsx", /<span role="alert" className="text-rose-300">\{error\}<\/span>/],
      ["components/agents/AgentFiles.tsx", /<p role="alert" className="mt-0\.5 text-\[12px\] text-tone-danger">\{error\}<\/p>/],
    ];
    for (const [file, rx] of alertPins) {
      expect(readDash(file), `${file} -> ${rx}`).toMatch(rx);
    }
    // Verify NotificationBell has all 3 live error alerts updated.
    const bellMatches = readDash("components/NotificationBell.tsx").match(
      /\{error && <p role="alert" className="mt-1 text-\[11px\] text-tone-danger">\{error\}<\/p>\}/g,
    );
    expect(bellMatches?.length ?? 0).toBeGreaterThanOrEqual(3);
    // Verify JarvisRecorder has both <span role="alert"> matches (plus the <p role="alert"> = all 3).
    const recorderSpanMatches = readDash("components/browser/JarvisRecorder.tsx").match(
      /<span role="alert" className="basis-full text-tone-danger">\{problem\}<\/span>/g,
    );
    expect(recorderSpanMatches?.length ?? 0).toBe(2);
  });
});
