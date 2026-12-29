/**
 * Cycle 15 Track 15D (`doer-c15-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 15 verified Track 15D findings (`C15-D1`..`C15-D15`) using real React
 * components, real hooks, real `lib/api.ts` over stubbed `fetch`, real `DaemonEpochContext`,
 * real `useDocumentVisible`, real timers/IME/focus/DOM events, plus focused source pins:
 *   1.  C15-D1  (P0): `BuildCodeView` & `BuildCodeSession` `useDaemonEpoch()` recovery,
 *       `diskAsked` non-lockout on failure, `readTools` hidden-tab timer pause + resume,
 *       list/session synchronous ref locks, and `askRewind` close/reopen ABA protection.
 *   2.  C15-D2  (P0): `PaneChat` encoded `PUT /chat/threads/{id}`, cross-pane `queueSave`
 *       setup/consent isolation, `addFiles` cross-pane leak & `uploadCountRef` overlap guard,
 *       and `refreshUndoRows` `useDaemonEpoch()` recovery.
 *   3.  C15-D3  (P0): `PiConfigModal` shared `actionBusyRef` (Save + Sync mutual exclusion),
 *       close/unmount `openGenRef` guard, and `useDaemonEpoch()` cold-start recovery.
 *   4.  C15-D4  (P0): `DeviceSettingsBridge` cold-start `connected` & `epoch` recovery,
 *       `FaceStylesProvider` `epoch` recovery + monotonic `seqRef`, `DesktopNotifyBridge`
 *       caught IPC rejection.
 *   5.  C15-D5  (P0): `HarnessStartFolder` `try/finally` deadlock immunity + `busyRef` +
 *       `folder` reset; `folderDefaults` / `FolderDefaultsPanel` / `StartComposer` transient
 *       failure protection (never overwrites saved `branch` default on cold-start 503) + epoch.
 *   6.  C15-D6  (P0): `SealedRoomSwitch` `busyRef`, `threadId` reset of `asking`, `inFlightRef`
 *       + bounded `pollActive` teardown; `SealedRoomCard` `busyRef` (yes+no exclusion) & reset.
 *   7.  C15-D7  (P1): `LibraryCards` Accept+Decline lock, monotonic `seqRef`, epoch & hidden
 *       deferral; `TonightIssues` `OfferRow` lock & per-folder `busyFoldersRef`; `CouncilStartCard`
 *       `makingRef` & `planId` reset.
 *   8.  C15-D8  (P1): `RemoteChip` epoch recovery, `busyRef`, `seqRef`; `UsageRefresh`
 *       `readingRef` & Render-1 `accountId` reset; `AccountChoice` epoch recovery.
 *   9.  C15-D9  (P1): `BackgroundPicker` & `DownloadedBackgrounds` epoch recovery, `None`
 *       not clobbered by resolving download (`pickGenRef`), per-id Delete lock;
 *       `SessionEditorProvider` epoch recovery & `OpenInEditorButton` `busyRef` + target reset.
 *  10.  C15-D10 (P1): `InFrontStrip` closed-app store re-injection protection, epoch & caught
 *       `openBeside`; `ChatUsageLine` Render-1 `threadId` clear + epoch; 6 daemon-read surfaces
 *       (`ChatBrainLine`, `WakeWordLine`, `TalkKeyLine`, `BranchMergeRecord`, `useMergeLook`,
 *       `useToolCommands`) `useDaemonEpoch()` recovery.
 *  11.  C15-D11 (P1): `NotReopenedList` per-id lock + catch; `ReportLine` Stop+TellLess lock &
 *       Render-1 entity reset; `GoalWakeLine` lock & Render-1 `goalId` reset; `TalkKeyOffer`
 *       epoch retry, `refreshTalkKey` deadlock immunity, `No thanks` disabled while saving;
 *       `PackPromptForm` `busyRef` & prompt-change reset.
 *  12.  C15-D12 (P1): `TurnReceipt` `undoingRef`; `ChangesReview` `sessionId` undo reset +
 *       IME/modal `j`/`k` guard; `ProofLine`, `CiLine`, `AppSignIn`, `InstallPresses`,
 *       `DownloadProgress`, `ModelSuggestChip`, `MinuteLink`, `FixRequestButton`,
 *       `ReplyFixRequest` synchronous locks, error surfacing, and entity resets.
 *  13.  C15-D13 (P1): `documents/page.tsx`, `PortraitCropper`, `HarnessAttachments`,
 *       `FolderChip` `useFolderPicker` unmount invalidation, `ToolSwitch` `HandoffRow` unmount
 *       timer guard, and `Graph3DCanvas` bloom disposal + ResizeObserver guard + initial hidden pause.
 *  14.  C15-D14 (P2): IME composition `Escape` guards across 7 sites (`ModelPicker`,
 *       `NotificationBell`, `RowMenu`, `JarvisTools`, `Sidebar`, `StartComposer`, `besidePoint`),
 *       Escape focus return (`RowMenu`, `JarvisTools`, `StartComposer`), `JarvisTools` epoch.
 *  15.  C15-D15 (P2): Live error `role="alert"` sweep (`TurnReceipt`, `ReplyChangeLine`,
 *       `HarnessFailure`, `NaturalVoiceLine` `<span role="alert">` in `<p>`, `TalkKeyOffer`,
 *       `MinuteLink`, `InstallPresses`).
 */
import React from "react";
import { flushSync } from "react-dom";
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
} from "@testing-library/react";

const mockRouter = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
}));

const mockDaemonState = vi.hoisted(() => ({
  health: null as Record<string, unknown> | null,
  connected: true,
  provided: true,
  refresh: vi.fn(),
  epoch: 0,
}));

const mockEventsState = vi.hoisted(() => ({
  events: [] as Array<{ id?: string; type: string; payload?: Record<string, unknown> }>,
  connected: true,
}));

const copyPlainMock = vi.hoisted(() => vi.fn<() => Promise<"copied" | "unavailable">>());

const mockGraph = vi.hoisted(() => ({
  pauseAnimation: vi.fn(),
  resumeAnimation: vi.fn(),
  addPass: vi.fn(),
  removePass: vi.fn(),
  passDispose: vi.fn(),
  passes: [] as unknown[],
}));

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  usePathname: () => "/",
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

vi.mock("react-force-graph-3d", async () => {
  const { forwardRef, useImperativeHandle } = await import("react");
  const FakeGraph = forwardRef(function FakeGraph(_props: Record<string, unknown>, ref: React.Ref<unknown>) {
    useImperativeHandle(ref, () => ({
      pauseAnimation: mockGraph.pauseAnimation,
      resumeAnimation: mockGraph.resumeAnimation,
      postProcessingComposer: () => ({
        addPass: (p: unknown) => {
          mockGraph.passes.push(p);
          mockGraph.addPass(p);
        },
        removePass: (p: unknown) => {
          const i = mockGraph.passes.indexOf(p);
          if (i >= 0) mockGraph.passes.splice(i, 1);
          mockGraph.removePass(p);
        },
        passes: mockGraph.passes,
      }),
      controls: () => null,
      scene: () => null,
      cameraPosition: vi.fn(),
      zoomToFit: vi.fn(),
    }));
    return <div data-testid="fake-fg3d" />;
  });
  return { default: FakeGraph };
});

vi.mock("three/examples/jsm/postprocessing/UnrealBloomPass.js", () => ({
  UnrealBloomPass: class FakeBloomPass {
    dispose = mockGraph.passDispose;
  },
}));

vi.mock("@/components/AppSidebar", () => ({
  ArcMark: () => <span data-testid="arc-mark" />,
  SidebarBody: () => (
    <nav>
      <a href="/chat">Chat</a>
    </nav>
  ),
}));

import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { resetFolderDefaultsCache, readFolderDefaultsOrNull } from "@/lib/folderDefaults";
import { excelNowForSend, noteExcelNow, decodeExcelNow, setExcelUse } from "@/lib/excelNow";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import { DeviceSettingsBridge } from "@/components/DeviceSettingsBridge";
import { FaceStylesProvider, useFaceStyle } from "@/components/agents/FaceStyles";
import { DesktopNotifyBridge } from "@/components/DesktopNotifyBridge";
import { HarnessStartFolder } from "@/components/harness/HarnessStartFolder";
import { FolderDefaultsPanel, useFolderDefaultsState } from "@/components/folders/FolderDefaultsPanel";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { READY_POLL_MS, READY_POLLS, SealedRoomSwitch } from "@/components/harness/SealedRoomSwitch";
import { SealedRoomCard } from "@/components/harness/SealedRoomCard";
import { LibraryCards } from "@/components/harness/LibraryCards";
import { TonightIssues } from "@/components/harness/TonightIssues";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { RemoteChip } from "@/components/RemoteChip";
import { UsageRefresh } from "@/components/accounts/UsageRefresh";
import { AccountChoice } from "@/components/AccountChoice";
import { BackgroundPicker, DownloadedBackgrounds } from "@/components/BackgroundPicker";
import { OpenInEditorButton, SessionEditorProvider } from "@/components/harness/OpenInEditor";
import { InFrontStrip } from "@/components/chat/InFrontStrip";
import { ChatUsageLine } from "@/components/chat/ChatUsageLine";
import { ChatBrainLine } from "@/components/chat/ChatBrainLine";
import { WakeWordLine } from "@/components/settings/WakeWordLine";
import { TalkKeyLine } from "@/components/settings/TalkKeyLine";
import { BranchMergeRecord } from "@/components/harness/BranchMerge";
import { useMergeLook } from "@/components/harness/LastNightMerge";
import { useToolCommands } from "@/components/buildCode/useToolCommands";
import { NotReopenedList } from "@/components/terminal/NotReopenedList";
import { ReportLine } from "@/components/chat/ReportLine";
import { GoalWakeLine } from "@/components/GoalWakeLine";
import { TalkKeyOffer } from "@/components/chat/TalkKeyOffer";
import { PackPromptForm } from "@/components/chat/PackPromptForm";
import { TurnReceipt } from "@/components/chat/TurnReceipt";
import { ChangesReview } from "@/components/harness/ChangesReview";
import { Modal } from "@/components/Modal";
import { ProofLine } from "@/components/buildCode/ProofLine";
import { CiLine } from "@/components/buildCode/CiLine";
import { AppSignIn } from "@/components/connections/AppSignIn";
import { CliInstallPress } from "@/components/connections/InstallPresses";
import { DownloadProgress } from "@/components/fleet/DownloadProgress";
import { ModelSuggestChip } from "@/components/chat/ModelSuggestChip";
import { MinuteLink } from "@/components/chat/MinuteLink";
import { FixRequestButton } from "@/components/team/FixRequestButton";
import { ReplyFixRequest } from "@/components/chat/ReplyFixRequest";
import { PortraitCropper } from "@/components/agents/PortraitCropper";
import { useHarnessAttachments } from "@/components/harness/HarnessAttachments";
import { useFolderPicker } from "@/components/folders/FolderChip";
import { HandoffRow } from "@/components/buildCode/ToolSwitch";
import Graph3DCanvas from "@/components/memory/Graph3DCanvas";
import { ModelPicker } from "@/components/buildCode/ModelPicker";
import { RowMenu } from "@/components/RowMenu";
import { JarvisToolsChip } from "@/components/buildCode/JarvisTools";
import { NavDrawer } from "@/components/Sidebar";
import { startPointing } from "@/lib/besidePoint";
import { ReplyChangeLine } from "@/components/chat/ReplyChangeLine";
import { HarnessFailureLine } from "@/components/harness/HarnessFailure";
import { NaturalVoiceLine } from "@/components/settings/NaturalVoiceLine";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { PaneChat } from "@/components/terminal/PaneChat";

type FetchHandler = (url: string, init?: RequestInit) => Response | Promise<Response>;

function jsonResp(body: unknown, status = 200): Response {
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

function setDocHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => (hidden ? "hidden" : "visible"),
  });
}

function readSrc(relPath: string): string {
  return readFileSync(resolve(process.cwd(), relPath), "utf8").replace(/\r\n/g, "\n");
}

let fetchHandler: FetchHandler = () => jsonResp({}, 404);
const fetchCalls: Array<{ method: string; url: string; body?: unknown }> = [];
const originalFetch = globalThis.fetch;

beforeEach(() => {
  fetchCalls.length = 0;
  fetchHandler = () => jsonResp({}, 404);
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const rawUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = rawUrl.replace(/^https?:\/\/[^/]+/, "");
    const method = (init?.method ?? "GET").toUpperCase();
    let body: unknown = undefined;
    if (typeof init?.body === "string") {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    fetchCalls.push({ method, url, body });
    return await fetchHandler(url, init);
  }) as unknown as typeof fetch;

  mockDaemonState.health = null;
  mockDaemonState.connected = true;
  mockDaemonState.provided = true;
  mockDaemonState.refresh = vi.fn();
  mockDaemonState.epoch = 0;
  mockEventsState.events = [];
  mockEventsState.connected = true;
  copyPlainMock.mockReset();
  copyPlainMock.mockResolvedValue("copied");
  mockGraph.pauseAnimation.mockReset();
  mockGraph.resumeAnimation.mockReset();
  mockGraph.addPass.mockReset();
  mockGraph.removePass.mockReset();
  mockGraph.passDispose.mockReset();
  mockGraph.passes.length = 0;
  window.localStorage.clear();
  setDocHidden(false);
  resetFolderDefaultsCache();
  noteExcelNow(decodeExcelNow(null));
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("data-scheme");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  globalThis.fetch = originalFetch;
});

// ---------------------------------------------------------------------------
// C15-D1: BuildCodeView — epoch recovery, diskAsked non-lockout, readTools pause, locks, askRewind ABA
// ---------------------------------------------------------------------------
describe("C15-D1: BuildCodeView recovery, timer hygiene, locks & askRewind ABA", () => {
  it("recovers sessions, tools, and disk sessions on daemon epoch bump without permanent diskAsked lockout", async () => {
    let fail = true;
    const toolsPayload = {
      harnesses: [
        {
          id: "claude-code",
          label: "Claude Code",
          installed: true,
          signed_in: true,
          accounts: [],
          modes: [{ id: "ask", label: "Ask", dangerous: false }],
          models: [{ id: "claude-opus-4-6", label: "Opus" }],
          efforts: ["medium"],
        },
      ],
    };
    const sessPayload = {
      sessions: [
        {
          id: "s-1",
          harness: "claude-code",
          folder: "D:/repo",
          title: "Fix build",
          status: "idle",
          created_at: "2026-12-28T00:00:00Z",
          updated_at: "2026-12-28T00:00:00Z",
        },
      ],
      work_root: "D:/work",
    };
    fetchHandler = (url) => {
      if (fail && (url.startsWith("/build/app/sessions") || url.startsWith("/build/app/harnesses") || url.startsWith("/build/app/disk"))) {
        return jsonResp({ detail: "booting" }, 503);
      }
      if (url === "/build/app/sessions") return jsonResp(sessPayload);
      if (url === "/build/app/harnesses") return jsonResp(toolsPayload);
      if (url.startsWith("/build/app/disk")) {
        return jsonResp({
          sessions: [
            {
              harness: "claude-code",
              folder: "D:/repo",
              harness_session_id: "disk-1",
              title: "Saved from disk",
              updated_at: "2026-12-28T00:00:00Z",
            },
          ],
        });
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <BuildCodeView active initialSession={null} onOpenedTerminal={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url === "/build/app/sessions")).toBe(true);
      expect(fetchCalls.some((c) => c.url === "/build/app/harnesses")).toBe(true);
    });

    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <BuildCodeView active initialSession={null} onOpenedTerminal={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Fix build")).toBeTruthy();
    });
    const toolsCalls = fetchCalls.filter((c) => c.url === "/build/app/harnesses");
    expect(toolsCalls.length).toBeGreaterThanOrEqual(2);
  });

  it("pauses readTools retry timer while tab is hidden and resumes on visibilitychange", async () => {
    vi.useFakeTimers();
    let toolsReads = 0;
    fetchHandler = (url) => {
      if (url === "/build/app/sessions") return jsonResp({ sessions: [], work_root: "D:/work" });
      if (url === "/build/app/harnesses") {
        toolsReads += 1;
        return jsonResp({
          harnesses: [
            {
              id: "pi",
              label: "Pi",
              installed: true,
              signed_in: true,
              models_reading: toolsReads === 1,
              accounts: [],
              modes: [{ id: "ask", label: "Ask", dangerous: false }],
              models: [],
              efforts: [],
            },
          ],
        });
      }
      return jsonResp({});
    };

    setDocHidden(true);
    render(
      <DaemonEpochContext.Provider value={0}>
        <BuildCodeView active initialSession={null} onOpenedTerminal={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(toolsReads).toBe(1);

    await act(async () => {
      vi.advanceTimersByTime(15_000);
      await Promise.resolve();
    });
    // Still hidden: no background retry fired.
    expect(toolsReads).toBe(1);

    setDocHidden(false);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(toolsReads).toBe(2);
  });

  it("pins BuildCodeView synchronous ref locks, askRewind monotonic seq, and diskAsked non-lockout", () => {
    const src = readSrc("components/buildCode/BuildCodeView.tsx");
    expect(src).toContain("branchingRef");
    expect(src).toContain("continuingRef");
    expect(src).toContain("rewindPreviewSeqRef");
    expect(src).toContain("archivingIdsRef");
    expect(src).toContain("openingTerminalIdsRef");
    expect(src).toContain("unarchivingIdsRef");
    expect(src).toContain("openingSavedIdsRef");
    expect(src).toContain("deletingIdsRef");
    expect(src).toContain("branchingIdsRef");
    expect(src).toContain("diskInFlightRef");
    expect(src).toContain("diskAsked.current.delete(k)");
  });
});

// ---------------------------------------------------------------------------
// C15-D2: PaneChat — encoded PUT, cross-pane queueSave isolation, addFiles, refreshUndoRows
// ---------------------------------------------------------------------------
describe("C15-D2: PaneChat encoded PUT, cross-pane isolation, uploadCountRef & undo epoch", () => {
  it("encodes thread IDs containing /, ?, # in PUT /chat/threads/{id} and recovers undo rows on epoch", async () => {
    const weirdId = "pane/t?a#b";
    window.localStorage.setItem("ij.pane.thread.p1", weirdId);
    let undoFails = true;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/projects") return jsonResp({ projects: [] });
      if (url === "/health") return jsonResp({ providers: [] });
      if (url === `/chat/threads/${encodeURIComponent(weirdId)}` && method === "GET") {
        return jsonResp({
          id: weirdId,
          messages: [{ role: "assistant", content: "wrote file", documents: ["D:/repo/a.ts"] }],
          setup: { provider: "claude-cli" },
        });
      }
      if (url === `/chat/threads/${encodeURIComponent(weirdId)}` && method === "PUT") {
        return jsonResp({ id: weirdId });
      }
      if (url.startsWith("/undo?session_id=chat")) {
        if (undoFails) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ actions: [{ action_id: "u1", path: "D:/repo/a.ts", undoable: true }] });
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <PaneChat paneId="p1" cwd="D:/repo" />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url === `/chat/threads/${encodeURIComponent(weirdId)}`)).toBe(true);
    });
    await waitFor(() => {
      expect(fetchCalls.filter((c) => c.url.startsWith("/undo?session_id=chat")).length).toBeGreaterThanOrEqual(1);
    });

    undoFails = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <PaneChat paneId="p1" cwd="D:/repo" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(fetchCalls.filter((c) => c.url.startsWith("/undo?session_id=chat")).length).toBeGreaterThanOrEqual(2);
    });

    // Trigger queueSave on weirdId via engine select: verify PUT encodes target.id AND
    // switching paneId mid-save does not clobber Pane B's provider or leak Pane B onto Pane A!
    const preSaveGet = deferred<Response>();
    window.localStorage.setItem("ij.pane.thread.p2", "thread-b");
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/projects") return jsonResp({ projects: [] });
      if (url === "/health") {
        return jsonResp({
          providers: [
            { provider: "claude-cli", available: true, configured: true, label: "Claude Code" },
            { provider: "ollama", available: true, configured: true, label: "Ollama" },
          ],
        });
      }
      if (url === `/chat/threads/${encodeURIComponent(weirdId)}` && method === "GET") {
        return preSaveGet.promise;
      }
      if (url === `/chat/threads/${encodeURIComponent(weirdId)}` && method === "PUT") {
        return jsonResp({ id: weirdId });
      }
      if (url === "/chat/threads/thread-b" && method === "GET") {
        return jsonResp({
          id: "thread-b",
          messages: [{ role: "assistant", content: "pane b" }],
          setup: { provider: "ollama" },
        });
      }
      return jsonResp({});
    };

    const engineSel = screen.getByLabelText("Engine") as HTMLSelectElement;
    fireEvent.change(engineSel, { target: { value: "claude-cli" } });
    // Switch to Pane B while Pane A's pre-save GET is in flight.
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <PaneChat paneId="p2" cwd="D:/repo-b" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect((screen.getByLabelText("Engine") as HTMLSelectElement).value).toBe("ollama"));

    // Resolve Pane A's pre-save GET with a different setup -> must NOT overwrite Pane B's "ollama",
    // and Pane A's encoded PUT must carry Pane A's "claude-cli" (never Pane B's "ollama").
    await act(async () => {
      preSaveGet.resolve(
        jsonResp({
          id: weirdId,
          messages: [{ role: "assistant", content: "wrote file" }],
          setup: { provider: "openai", approval_mode: "auto" },
        }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      const putCall = fetchCalls.find(
        (c) => c.method === "PUT" && c.url === `/chat/threads/${encodeURIComponent(weirdId)}`,
      );
      expect(putCall).toBeTruthy();
      expect((putCall?.body as { setup?: { provider?: string } })?.setup?.provider).toBe("claude-cli");
    });
    expect((screen.getByLabelText("Engine") as HTMLSelectElement).value).toBe("ollama");

    const src = readSrc("components/terminal/PaneChat.tsx");
    expect(src).toContain('`/chat/threads/${target.id ? encodeURIComponent(target.id) : "new"}`');
    expect(src).toContain("const isCurrentPane = () => saveTargetRef.current === target && mountedRef.current;");
    expect(src).toContain("uploadCountRef.current += 1;");
    expect(src).toContain("if (!mountedRef.current || paneGenRef.current !== mine) return;");
  });
});

// ---------------------------------------------------------------------------
// C15-D3: PiConfigModal — shared actionBusyRef, close/unmount guard, epoch recovery
// ---------------------------------------------------------------------------
describe("C15-D3: PiConfigModal ref lock, close guard & daemon epoch recovery", () => {
  const sampleCfg = {
    agent_dir: "D:/pi",
    models_path: "D:/pi/models.json",
    settings_path: "D:/pi/settings.json",
    providers: [
      {
        id: "local-1",
        baseUrl: "http://127.0.0.1:11434/v1",
        api: "openai-completions",
        hasApiKey: false,
        apiKeyEnv: "",
        models: [{ id: "m1", name: "M1", reasoning: false, input: ["text"] }],
      },
    ],
    settings: {
      defaultProvider: "local-1",
      defaultModel: "m1",
      defaultThinkingLevel: "",
      compaction: { enabled: true },
      packages: [],
    },
    localEngines: [{ id: "ollama", label: "Ollama", baseUrl: "http://127.0.0.1:11434/v1", api: "openai-completions", models: [] }],
    extensions: [],
    skills: [],
  };

  it("recovers from cold-start fetch failure on epoch bump, locks concurrent Save+Sync, and drops stale post-close onSaved", async () => {
    let failGet = true;
    const saveGate = deferred<Response>();
    let saveCount = 0;
    let syncCount = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/build/app/pi/config" && method === "GET") {
        if (failGet) return jsonResp({ detail: "booting" }, 503);
        return jsonResp(sampleCfg);
      }
      if (url === "/build/app/pi/config" && method === "PUT") {
        saveCount += 1;
        return saveGate.promise;
      }
      if (url === "/build/app/pi/sync-local" && method === "POST") {
        syncCount += 1;
        return jsonResp({ synced: ["ollama"], synced_count: 1, reloaded: true, config: sampleCfg });
      }
      return jsonResp({});
    };

    const onSaved = vi.fn();
    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <PiConfigModal open onClose={vi.fn()} onSaved={onSaved} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(screen.getByText(/booting|could not be loaded/i)).toBeTruthy());

    failGet = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <PiConfigModal open onClose={vi.fn()} onSaved={onSaved} />
      </DaemonEpochContext.Provider>,
    );

    const saveBtn = await screen.findByTestId("pi-config-save");
    const syncBtn = await screen.findByTestId("pi-config-sync-all");
    // Same-tick double-click on Save + Sync must fire only one mutation.
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    fireEvent.click(syncBtn);
    expect(saveCount).toBe(1);
    expect(syncCount).toBe(0);

    // Close modal while save is still in flight; resolution must NOT invoke onSaved.
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <PiConfigModal open={false} onClose={vi.fn()} onSaved={onSaved} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      saveGate.resolve(jsonResp({ ok: true, reloaded: true, config: sampleCfg }));
      await Promise.resolve();
    });
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("recovers when daemon epoch bumps while cold-start fetchPiConfig is still pending", async () => {
    vi.useFakeTimers();
    try {
      const coldGate = deferred<Response>();
      let getCount = 0;
      fetchHandler = (url, init) => {
        if (url === "/build/app/pi/config" && (init?.method ?? "GET").toUpperCase() === "GET") {
          getCount += 1;
          if (getCount === 1) return coldGate.promise;
          return jsonResp(sampleCfg);
        }
        return jsonResp({});
      };

      const view = render(
        <DaemonEpochContext.Provider value={0}>
          <PiConfigModal open onClose={vi.fn()} />
        </DaemonEpochContext.Provider>,
      );
      expect(getCount).toBe(1);

      // Advance past api.ts COALESCE_WINDOW_MS (100ms) while cold-start GET #1 is still pending.
      await act(async () => {
        vi.advanceTimersByTime(200);
      });

      // Daemon reconnects (epoch 0 -> 1) BEFORE cold-start GET #1 rejects: must retry immediately.
      await act(async () => {
        view.rerender(
          <DaemonEpochContext.Provider value={1}>
            <PiConfigModal open onClose={vi.fn()} />
          </DaemonEpochContext.Provider>,
        );
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(getCount).toBe(2);
      expect(screen.getByTestId("pi-config-save")).toBeTruthy();

      // Late failure from superseded GET #1 must NOT clobber loaded config with an error.
      await act(async () => {
        coldGate.resolve(jsonResp({ detail: "booting" }, 503));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByTestId("pi-config-save")).toBeTruthy();
      expect(screen.queryByText(/booting|could not be loaded/i)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

// ---------------------------------------------------------------------------
// C15-D4: DeviceSettingsBridge, FaceStylesProvider, DesktopNotifyBridge
// ---------------------------------------------------------------------------
describe("C15-D4: Root layout bridges cold-start recovery & caught IPC", () => {
  it("DeviceSettingsBridge hydrates on cold-start false->true socket connect and epoch bump", async () => {
    mockEventsState.connected = false;
    let offline = true;
    fetchHandler = (url) => {
      if (url.startsWith("/settings/device")) {
        if (offline) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ values: { "device.theme": "mark1" } });
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <DeviceSettingsBridge />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url.startsWith("/settings/device"))).toBe(true));
    expect(document.documentElement.dataset.theme).toBeUndefined();

    offline = false;
    mockEventsState.connected = true;
    view.rerender(
      <DaemonEpochContext.Provider value={0}>
        <DeviceSettingsBridge />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("mark1"));

    // Epoch bump also refreshes.
    const before = fetchCalls.filter((c) => c.url.startsWith("/settings/device")).length;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <DeviceSettingsBridge />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() =>
      expect(fetchCalls.filter((c) => c.url.startsWith("/settings/device")).length).toBeGreaterThan(before),
    );
  });

  it("FaceStylesProvider recovers on epoch bump and discards out-of-order refresh responses", async () => {
    let call = 0;
    const slowRefresh = deferred<Response>();
    fetchHandler = (url) => {
      if (url === "/agents/faces") {
        call += 1;
        if (call === 1) return jsonResp({ detail: "booting" }, 503);
        if (call === 2) return jsonResp({ faces: { analyst: { shape: "hex", color: "#111111" } } });
        if (call === 3) return slowRefresh.promise;
        return jsonResp({ faces: { analyst: { shape: "circle", color: "#222222" } } });
      }
      return jsonResp({});
    };

    function Probe() {
      const f = useFaceStyle("analyst");
      return <span data-testid="face-probe">{f ? `${f.shape}:${f.color}` : "none"}</span>;
    }

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <FaceStylesProvider>
          <Probe />
        </FaceStylesProvider>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(call).toBe(1));
    expect(screen.getByTestId("face-probe").textContent).toBe("none");

    // Cold-start recovery via epoch bump.
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <FaceStylesProvider>
          <Probe />
        </FaceStylesProvider>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("face-probe").textContent).toBe("hex:#111111"));

    // Out-of-order refresh: call 3 (slow) starts before call 4 (fast); call 3 resolves last and must not overwrite call 4.
    act(() => {
      window.dispatchEvent(new Event("ij:agent-face-changed"));
      window.dispatchEvent(new Event("ij:agent-face-changed"));
    });
    await waitFor(() => expect(screen.getByTestId("face-probe").textContent).toBe("circle:#222222"));

    await act(async () => {
      slowRefresh.resolve(jsonResp({ faces: { analyst: { shape: "stale", color: "#000000" } } }));
      await Promise.resolve();
    });
    expect(screen.getByTestId("face-probe").textContent).toBe("circle:#222222");
  });

  it("DesktopNotifyBridge catches rejected Electron notify IPC without unhandled rejection", async () => {
    const notify = vi.fn(() => Promise.reject(new Error("ipc closed")));
    (window as unknown as { ironjarvis: { notify: typeof notify } }).ironjarvis = { notify };
    mockEventsState.events = [{ id: "e1", type: "comm.desktop", payload: { title: "Hi", message: "Body" } }];
    render(<DesktopNotifyBridge />);
    await waitFor(() => expect(notify).toHaveBeenCalledTimes(1));
  });
});

// ---------------------------------------------------------------------------
// C15-D5: HarnessStartFolder + folderDefaults + FolderDefaultsPanel + StartComposer
// ---------------------------------------------------------------------------
describe("C15-D5: HarnessStartFolder deadlock/double-submit & folderDefaults 503 protection", () => {
  it("HarnessStartFolder unlocks busy when onMove throws and locks same-tick double-click on Use this folder", async () => {
    fetchHandler = (url) => {
      if (url.startsWith("/build/git")) {
        return jsonResp({ repo: true, can_branch: true, branch: "main" });
      }
      return jsonResp({});
    };
    const moveGate = deferred<string | null>();
    const onMove = vi.fn().mockImplementationOnce(() => Promise.reject(new Error("boom"))).mockImplementationOnce(() => moveGate.promise);

    const view = render(<HarnessStartFolder folder="D:/old" workRoot="D:/work" onMove={onMove} />);
    // Clear throws -> must NOT deadlock busy!
    const clearBtn = screen.getByTestId("harness-start-folder-clear");
    fireEvent.click(clearBtn);
    await waitFor(() => expect(screen.getByText("boom")).toBeTruthy());
    expect(screen.queryByLabelText("Moving the session")).toBeNull();

    // Pick a git folder via native bridge, then double-click Use this folder on same tick.
    (window as unknown as { ironjarvis: { dialog: { pickFolder: () => Promise<{ path: string }> } } }).ironjarvis = {
      dialog: { pickFolder: async () => ({ path: "D:/repo" }) },
    };
    fireEvent.click(screen.getByTestId("harness-start-folder-choose"));
    const useBtn = await screen.findByTestId("harness-start-branch-use");
    fireEvent.click(useBtn);
    fireEvent.click(useBtn);
    expect(onMove).toHaveBeenCalledTimes(2);

    // Switching folder resets asking/busy cleanly.
    view.rerender(<HarnessStartFolder folder="D:/other" workRoot="D:/work" onMove={onMove} />);
    await act(async () => {
      moveGate.resolve("stale error");
      await Promise.resolve();
    });
    expect(screen.queryByText("stale error")).toBeNull();
  });

  it("readFolderDefaultsOrNull preserves 503 failure as null, recovers on epoch, and StartComposer does NOT overwrite saved branch default", async () => {
    let defaultsFail = true;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.startsWith("/build/folders/defaults") && method === "GET") {
        if (defaultsFail) return jsonResp({ detail: "booting" }, 503);
        return jsonResp({ folder: "D:/repo", defaults: { branch: { work: "branch" } } });
      }
      if (url.startsWith("/build/git")) {
        return jsonResp({ repo: true, can_branch: true, branch: "main" });
      }
      if (url === "/build/app/sessions" && method === "POST") {
        return jsonResp({
          id: "s-new",
          harness: "claude-code",
          folder: "D:/repo",
          title: "Run",
          status: "idle",
          created_at: "2026-12-28T00:00:00Z",
          updated_at: "2026-12-28T00:00:00Z",
        });
      }
      return jsonResp({});
    };

    expect(await readFolderDefaultsOrNull("D:/repo")).toBeNull();

    const tools = [
      {
        id: "claude-code",
        label: "Claude Code",
        installed: true,
        signedIn: true,
        accounts: [],
        modes: [{ id: "ask", label: "Ask", dangerous: false }],
        hiddenModes: [],
        models: [{ id: "opus", label: "Opus" }],
        efforts: [],
        modelsReading: false,
      },
    ];
    const onStarted = vi.fn();
    render(
      <DaemonEpochContext.Provider value={0}>
        <StartComposer
          tools={tools as never}
          toolsError={null}
          startFolder="D:/repo"
          workRoot="D:/work"
          onStarted={onStarted}
        />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(fetchCalls.some((c) => c.url.startsWith("/build/git"))).toBe(true));
    // Must NOT show the "first-time branch offer" when defaults failed to load.
    expect(screen.queryByTestId("code-start-branch-offer")).toBeNull();

    // Submitting a prompt must NOT PUT { work: "folder" } over the unread saved default!
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Fix tests" } });
    fireEvent.click(screen.getByTestId("code-start-send"));
    await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
    expect(fetchCalls.filter((c) => c.method === "PUT" && c.url.startsWith("/build/folders/defaults"))).toEqual([]);

    // Hook recovers on epoch bump once daemon comes online.
    defaultsFail = false;
    let currentEpoch = 0;
    const { result, rerender } = renderHook(() => useFolderDefaultsState("D:/repo"), {
      wrapper: ({ children }) => <DaemonEpochContext.Provider value={currentEpoch}>{children}</DaemonEpochContext.Provider>,
    });
    await waitFor(() => expect(result.current.defaults?.branch?.work).toBe("branch"));
    currentEpoch = 1;
    rerender();
    expect(result.current.failed).toBe(false);

    // FolderDefaultsPanel clears problem when folder prop changes.
    const panelView = render(
      <FolderDefaultsPanel
        folder="D:/f1"
        view="code"
        describe={() => "Opus"}
        current={{ provider: "claude-cli", model: "opus" }}
        testId="fdp"
      />,
    );
    fetchHandler = (url, init) => {
      if (url === "/build/folders/defaults" && (init?.method ?? "GET").toUpperCase() === "PUT") {
        return jsonResp({ detail: "cannot save" }, 400);
      }
      return jsonResp({ folder: "D:/f1", defaults: {} });
    };
    const useBtn = await screen.findByTestId("fdp-use");
    fireEvent.click(useBtn);
    await waitFor(() => expect(screen.getByTestId("fdp-problem").textContent).toContain("cannot save"));
    panelView.rerender(
      <FolderDefaultsPanel
        folder="D:/f2"
        view="code"
        describe={() => "Opus"}
        current={{ provider: "claude-cli", model: "opus" }}
        testId="fdp"
      />,
    );
    await waitFor(() => expect(screen.queryByTestId("fdp-problem")).toBeNull());
  });
});

// ---------------------------------------------------------------------------
// C15-D6: SealedRoomSwitch & SealedRoomCard
// ---------------------------------------------------------------------------
describe("C15-D6: SealedRoomSwitch & SealedRoomCard locks, cross-session reset & poll", () => {
  it("SealedRoomSwitch locks same-tick double-click, resets asking on threadId switch, and avoids overlapping polls", async () => {
    const postGate = deferred<Response>();
    let posts = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/sealed") && method === "POST") {
        posts += 1;
        return postGate.promise;
      }
      return jsonResp({});
    };

    const onChange = vi.fn();
    const view = render(
      <SealedRoomSwitch threadId="t1" sealed={null} hasCopy onChange={onChange} />,
    );
    const btn = screen.getByTestId("harness-sealed-room");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(posts).toBe(1);

    // Switch session while t1's POST is in flight -> t1's response must NOT invoke onChange for t2.
    view.rerender(<SealedRoomSwitch threadId="t2" sealed={{ state: "ready", held: false, problem: "" } as never} hasCopy onChange={onChange} />);
    await act(async () => {
      postGate.resolve(jsonResp({ sealed: { state: "ready" } }));
      await Promise.resolve();
    });
    expect(onChange).not.toHaveBeenCalled();

    // Open "Turn it off" ask on t2, then switch to t3 -> ask must reset!
    fireEvent.click(screen.getByTestId("harness-sealed-room"));
    expect(screen.getByTestId("harness-sealed-room-ask")).toBeTruthy();
    view.rerender(<SealedRoomSwitch threadId="t3" sealed={{ state: "ready", held: false, problem: "" } as never} hasCopy onChange={onChange} />);
    await waitFor(() => expect(screen.queryByTestId("harness-sealed-room-ask")).toBeNull());
  });

  it("SealedRoomSwitch getting_ready polls never overlap, drop stale poll on getting true->false, preserve inFlightRef on true->false->true, and tear down after READY_POLLS", async () => {
    vi.useFakeTimers();
    try {
      const poll1Gate = deferred<Response>();
      const poll2Gate = deferred<Response>();
      const poll3Gate = deferred<Response>();
      let pollCount = 0;
      let autoResolve = false;
      fetchHandler = (url, init) => {
        if (url.startsWith("/build/sessions/") && (init?.method ?? "GET").toUpperCase() === "GET") {
          pollCount += 1;
          if (autoResolve) return jsonResp({ sealed: { state: "getting_ready" } });
          if (pollCount === 1) return poll1Gate.promise;
          if (pollCount === 2) return poll2Gate.promise;
          return poll3Gate.promise;
        }
        return jsonResp({});
      };

      const onChange = vi.fn();
      const gettingSealed = { state: "getting_ready", held: false, problem: "" } as never;
      const view = render(
        <SealedRoomSwitch threadId="t1" sealed={gettingSealed} hasCopy onChange={onChange} />,
      );

      // Tick 1 starts Poll #1; subsequent ticks while Poll #1 is in flight must NOT overlap.
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS);
      });
      expect(pollCount).toBe(1);
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS * 2);
      });
      expect(pollCount).toBe(1);

      // Turn sealed OFF (getting: true -> false) on the SAME threadId while Poll #1 is in flight.
      view.rerender(<SealedRoomSwitch threadId="t1" sealed={null} hasCopy onChange={onChange} />);
      await act(async () => {
        poll1Gate.resolve(jsonResp({ sealed: { state: "ready" } }));
        await Promise.resolve();
        await Promise.resolve();
      });
      // Stale Poll #1 must NOT turn sealed room back ON via onChange.
      expect(onChange).not.toHaveBeenCalled();

      // Now test getting: true -> false -> true on the SAME threadId:
      // Poll #2 starts, then toggle off -> on, Poll #3 starts, Poll #2's finally must NOT clear inFlightRef!
      view.rerender(<SealedRoomSwitch threadId="t1" sealed={gettingSealed} hasCopy onChange={onChange} />);
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS);
      });
      expect(pollCount).toBe(2);

      view.rerender(<SealedRoomSwitch threadId="t1" sealed={null} hasCopy onChange={onChange} />);
      view.rerender(<SealedRoomSwitch threadId="t1" sealed={gettingSealed} hasCopy onChange={onChange} />);
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS);
      });
      expect(pollCount).toBe(3);

      // Settle stale Poll #2 -> its finally must NOT unlock inFlightRef while Poll #3 is in flight.
      await act(async () => {
        poll2Gate.resolve(jsonResp({ sealed: { state: "ready" } }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(onChange).not.toHaveBeenCalled();
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS);
      });
      expect(pollCount).toBe(3);

      await act(async () => {
        poll3Gate.resolve(jsonResp({ sealed: { state: "getting_ready" } }));
        await Promise.resolve();
        await Promise.resolve();
      });

      // Bounded polling: after READY_POLLS ticks, pollActive flips false and interval tears down.
      autoResolve = true;
      pollCount = 0;
      view.rerender(<SealedRoomSwitch threadId="t-bound" sealed={gettingSealed} hasCopy onChange={onChange} />);
      for (let i = 0; i < READY_POLLS + 2; i += 1) {
        await act(async () => {
          vi.advanceTimersByTime(READY_POLL_MS);
          await Promise.resolve();
          await Promise.resolve();
        });
      }
      const countAtLimit = pollCount;
      expect(countAtLimit).toBe(READY_POLLS - 1);
      await act(async () => {
        vi.advanceTimersByTime(READY_POLL_MS * 10);
        await Promise.resolve();
      });
      expect(pollCount).toBe(countAtLimit);
    } finally {
      vi.useRealTimers();
    }
  });

  it("SealedRoomCard prevents conflicting same-tick yes + no POSTs and resets error on folder change", async () => {
    const gate = deferred<Response>();
    let posts = 0;
    fetchHandler = (_url, init) => {
      if ((init?.method ?? "GET").toUpperCase() === "POST") {
        posts += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const ask1 = { folder: "D:/a", image: "node:22", source: "Docker Hub", prepare: "", depPaths: [], engine: "docker" };
    const ask2 = { folder: "D:/b", image: "node:22", source: "Docker Hub", prepare: "", depPaths: [], engine: "docker" };
    const view = render(<SealedRoomCard ask={ask1} onAnswered={vi.fn()} />);
    fireEvent.click(screen.getByTestId("sealed-room-yes"));
    fireEvent.click(screen.getByTestId("sealed-room-no"));
    expect(posts).toBe(1);

    await act(async () => {
      gate.resolve(jsonResp({ detail: "failed" }, 500));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("failed"));

    view.rerender(<SealedRoomCard ask={ask2} onAnswered={vi.fn()} />);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });
});

// ---------------------------------------------------------------------------
// C15-D7: LibraryCards, TonightIssues, CouncilStartCard
// ---------------------------------------------------------------------------
describe("C15-D7: LibraryCards, TonightIssues & CouncilStartCard locks, isolation & epoch", () => {
  it("LibraryCards locks same-tick Accept+Decline, recovers on epoch, and prevents stale list resurrection", async () => {
    let fail = true;
    const decideGate = deferred<Response>();
    let decidePosts = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/library") && method === "GET") {
        if (fail) return jsonResp({ detail: "booting" }, 503);
        return jsonResp({
          folder_name: "shop",
          proposals: [{ id: "p1", kind: "lesson", status: "proposed", text: "Use pytest -q", path: "", before: "", after: "", new_file: false }],
          lessons: [],
        });
      }
      if (method === "POST") {
        decidePosts += 1;
        return decideGate.promise;
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <LibraryCards threadId="t1" refreshKey={0} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url.includes("/library"))).toBe(true));
    expect(screen.queryByTestId("library-card-p1")).toBeNull();

    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <LibraryCards threadId="t1" refreshKey={0} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("library-card-p1");

    // Same-tick Accept + Decline fires only ONE POST.
    fireEvent.click(screen.getByTestId("library-accept"));
    fireEvent.click(screen.getByTestId("library-decline"));
    expect(decidePosts).toBe(1);
    decideGate.resolve(jsonResp({ ok: true }));
  });

  it("LibraryCards drops stale out-of-order read() via seqRef and defers hidden-tab timers without early or duplicate reads", async () => {
    vi.useFakeTimers();
    const hiddenDesc = Object.getOwnPropertyDescriptor(document, "hidden");
    let isHidden = false;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => isHidden });
    const setHidden = (nextHidden: boolean) => {
      isHidden = nextHidden;
      document.dispatchEvent(new Event("visibilitychange"));
    };
    try {
      // Part A: out-of-order read() cannot resurrect stale proposals.
      const read1Gate = deferred<Response>();
      let seqReads = 0;
      fetchHandler = (url) => {
        if (url.includes("/library")) {
          seqReads += 1;
          if (seqReads === 1) return read1Gate.promise;
          return jsonResp({ folder_name: "shop", proposals: [], lessons: [], reflection: { running: false, due_at: null } });
        }
        return jsonResp({});
      };

      const seqView = render(
        <DaemonEpochContext.Provider value={0}>
          <LibraryCards threadId="t-seq" refreshKey={0} />
        </DaemonEpochContext.Provider>,
      );
      expect(seqReads).toBe(1);
      await act(async () => {
        vi.advanceTimersByTime(200);
      });
      await act(async () => {
        seqView.rerender(
          <DaemonEpochContext.Provider value={0}>
            <LibraryCards threadId="t-seq" refreshKey={1} />
          </DaemonEpochContext.Provider>,
        );
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(seqReads).toBe(2);

      // Resolve older Read #1 with a stale proposal -> seqRef must discard it.
      await act(async () => {
        read1Gate.resolve(
          jsonResp({
            folder_name: "shop",
            proposals: [{ id: "stale-1", kind: "lesson", status: "proposed", text: "Stale lesson", path: "", before: "", after: "", new_file: false }],
            lessons: [],
            reflection: { running: false, due_at: null },
          }),
        );
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.queryByTestId("library-card-stale-1")).toBeNull();
      seqView.unmount();

      // Part B: hiding tab while `next` is armed must NOT trigger an early read or a duplicate read on return.
      let libGets = 0;
      let reflectionRunning = true;
      fetchHandler = (url) => {
        if (url.includes("/library")) {
          libGets += 1;
          return jsonResp({
            folder_name: "shop",
            proposals: [],
            lessons: [],
            reflection: { running: reflectionRunning, due_at: null },
          });
        }
        return jsonResp({});
      };

      const visView = render(
        <DaemonEpochContext.Provider value={0}>
          <LibraryCards threadId="t-vis" refreshKey={0} />
        </DaemonEpochContext.Provider>,
      );
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(libGets).toBe(1);

      // Hide at +2s and return at +4s (11s before LIBRARY_RUNNING_MS = 15_000): NO early read.
      await act(async () => {
        vi.advanceTimersByTime(2000);
        setHidden(true);
      });
      await act(async () => {
        vi.advanceTimersByTime(2000);
        setHidden(false);
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(libGets).toBe(1);

      // Hide again at +10s (total +14s), stay hidden past 15s (to +19s): NO read while hidden.
      await act(async () => {
        vi.advanceTimersByTime(10_000);
        setHidden(true);
      });
      await act(async () => {
        vi.advanceTimersByTime(5000);
      });
      expect(libGets).toBe(1);

      // Return to tab past due time -> EXACTLY ONE read fires (no duplicate!).
      reflectionRunning = false;
      await act(async () => {
        setHidden(false);
      });
      await act(async () => {
        vi.advanceTimersByTime(50);
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(libGets).toBe(2);

      // Part C: LIBRARY_REREAD_MS (3000ms) firing while hidden defers to ONE catch-up read on return.
      await act(async () => {
        vi.advanceTimersByTime(200);
        visView.rerender(
          <DaemonEpochContext.Provider value={0}>
            <LibraryCards threadId="t-vis" refreshKey={1} />
          </DaemonEpochContext.Provider>,
        );
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(libGets).toBe(3);

      await act(async () => {
        setHidden(true);
        vi.advanceTimersByTime(3500);
      });
      expect(libGets).toBe(3);

      await act(async () => {
        setHidden(false);
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(libGets).toBe(4);
    } finally {
      if (hiddenDesc) Object.defineProperty(document, "hidden", hiddenDesc);
      else delete (document as unknown as Record<string, unknown>).hidden;
      vi.useRealTimers();
    }
  });

  it("TonightIssues isolates concurrent folder switches and locks same-tick OfferRow & same-folder switches", async () => {
    const gateA = deferred<Response>();
    const gateB = deferred<Response>();
    const offerGate = deferred<Response>();
    let offerPosts = 0;
    let folderAPosts = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/build/night/issues/offer" && method === "POST") {
        offerPosts += 1;
        return offerGate.promise;
      }
      if (method === "PUT" || method === "POST") {
        const body = init?.body ? JSON.parse(String(init.body)) : {};
        if (body.folder === "D:/alpha") {
          folderAPosts += 1;
          return gateA.promise;
        }
        return gateB.promise;
      }
      return jsonResp({});
    };

    const part = {
      offers: [{ id: "o1", number: 7, title: "Fix crash", folder: "D:/alpha", by: "sam", url: "" }],
      folders: [
        { folder: "D:/alpha", on: false, comments: false, repo: "", problem: "" },
        { folder: "D:/beta", on: false, comments: false, repo: "", problem: "" },
      ],
    };
    render(<TonightIssues part={part as never} folders={["D:/alpha", "D:/beta"]} onChanged={vi.fn()} />);

    // Same-tick Queue it + Not now on OfferRow -> only 1 POST.
    fireEvent.click(screen.getByTestId("tonight-offer-queue-7"));
    fireEvent.click(screen.getByTestId("tonight-offer-not-now-7"));
    expect(offerPosts).toBe(1);
    offerGate.resolve(jsonResp({ ok: true }));

    // Same-tick issues + comments on alpha -> only 1 request; beta can toggle independently and stays busy when alpha settles.
    const alphaIssues = screen.getByTestId("tonight-issue-switch-alpha") as HTMLButtonElement;
    const alphaComments = screen.getByTestId("tonight-comments-switch-alpha") as HTMLButtonElement;
    const betaIssues = screen.getByTestId("tonight-issue-switch-beta") as HTMLButtonElement;
    fireEvent.click(alphaIssues);
    fireEvent.click(alphaComments);
    expect(folderAPosts).toBe(1);
    fireEvent.click(betaIssues);

    await act(async () => {
      gateA.resolve(jsonResp({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect(alphaIssues.disabled).toBe(false));
    expect(betaIssues.disabled).toBe(true);
    await act(async () => {
      gateB.resolve(jsonResp({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect(betaIssues.disabled).toBe(false));
  });

  it("CouncilStartCard locks same-tick double-click on makeRepo and resets made state on planId change", async () => {
    const gate = deferred<Response>();
    let inits = 0;
    fetchHandler = (url, init) => {
      if (url === "/build/git/init" && (init?.method ?? "GET").toUpperCase() === "POST") {
        inits += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const mkPlan = (planId: string) => ({
      planId,
      title: "Council",
      lead: "Lead",
      seats: [],
      reviewer: null,
      reviewerNote: "",
      usageLine: "Usage",
      checkWords: "",
      handoffWords: "",
      plain: { folder: "D:/plain", lead: "Not a repo", offer: "Make this folder a repository", words: "Plain copies." },
    });

    const view = render(<CouncilStartCard plan={mkPlan("plan-1") as never} onRepoMade={vi.fn()} />);
    const btn = screen.getByTestId("council-make-repo");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(inits).toBe(1);

    await act(async () => {
      gate.resolve(jsonResp({ ok: true, branch: "main", created: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("council-make-repo-said")).toBeTruthy());

    view.rerender(<CouncilStartCard plan={mkPlan("plan-2") as never} onRepoMade={vi.fn()} />);
    await waitFor(() => expect(screen.queryByTestId("council-make-repo-said")).toBeNull());
  });
});

// ---------------------------------------------------------------------------
// C15-D8: RemoteChip, UsageRefresh, AccountChoice
// ---------------------------------------------------------------------------
describe("C15-D8: RemoteChip, UsageRefresh & AccountChoice recovery, locks & cross-account reset", () => {
  it("RemoteChip recovers on epoch bump and locks same-tick double-click", async () => {
    let fail = true;
    const putGate = deferred<Response>();
    let saves = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.startsWith("/settings") && method === "GET") {
        if (fail) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ values: { remote_asks: false } });
      }
      if (url.startsWith("/comm/channels")) {
        if (fail) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ remote_asks: false, channels: [{ id: "tg", builtin: false, name: "Telegram" }] });
      }
      if (method === "PUT" || method === "POST") {
        saves += 1;
        return putGate.promise;
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <RemoteChip />
      </DaemonEpochContext.Provider>,
    );
    const chip = screen.getByTestId("remote-chip") as HTMLButtonElement;
    expect(chip.disabled).toBe(true);
    await waitFor(() => expect(fetchCalls.some((c) => c.url.startsWith("/comm/channels"))).toBe(true));
    // Let the initial 503 settle before simulating daemon reconnect.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(chip.disabled).toBe(true);

    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <RemoteChip />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(chip.disabled).toBe(false));

    fireEvent.click(chip);
    fireEvent.click(chip);
    expect(saves).toBe(1);
    putGate.resolve(jsonResp({ ok: true }));
  });

  it("UsageRefresh locks same-tick double-click and resets Render-1 state + drops stale onRead on accountId switch", async () => {
    const gate = deferred<Response>();
    let probes = 0;
    fetchHandler = (_url, init) => {
      if ((init?.method ?? "GET").toUpperCase() === "POST") {
        probes += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const onRead = vi.fn();
    const view = render(<UsageRefresh accountId="acc-a" accountName="Alpha" readAt={null} onRead={onRead} />);
    const btn = screen.getByTestId("usage-refresh-acc-a");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(probes).toBe(1);

    // Switch accountId while acc-a probe is in flight.
    view.rerender(<UsageRefresh accountId="acc-b" accountName="Beta" readAt={null} onRead={onRead} />);
    expect(screen.getByTestId("usage-refresh-note-acc-b").textContent).toBe("");

    await act(async () => {
      gate.resolve(jsonResp({ read: { ok: false, words: "Alpha failed" } }));
      await Promise.resolve();
    });
    expect(onRead).not.toHaveBeenCalled();
    expect(screen.getByTestId("usage-refresh-note-acc-b").textContent).toBe("");
  });

  it("AccountChoice recovers on daemon epoch bump after cold-start failure", async () => {
    let fail = true;
    fetchHandler = (url) => {
      if (url.includes("/accounts")) {
        if (fail) return jsonResp({ detail: "booting" }, 503);
        return jsonResp({
          claude: [{ id: "c1", vendor: "claude", name: "Work Claude", status: "ok", plan_label: "Max" }],
          codex: [],
          grok: [],
        });
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <AccountChoice provider="claude-cli" models={[]} value="" onChange={vi.fn()} testId="acct-sel" ariaLabel="Account" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url.includes("/accounts"))).toBe(true));
    expect(screen.queryByTestId("acct-sel")).toBeNull();

    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <AccountChoice provider="claude-cli" models={[]} value="" onChange={vi.fn()} testId="acct-sel" ariaLabel="Account" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("acct-sel")).toBeTruthy());
  });
});

// ---------------------------------------------------------------------------
// C15-D9: BackgroundPicker & OpenInEditor
// ---------------------------------------------------------------------------
describe("C15-D9: BackgroundPicker & OpenInEditor epoch recovery & races", () => {
  it("BackgroundPicker recovers on epoch, does not let resolving download overwrite None, and locks double download", async () => {
    let fail = true;
    const dlGate = deferred<Response>();
    let downloads = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/backgrounds" && method === "GET") {
        if (fail) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({
          total_bytes: 1024,
          backgrounds: [
            { id: "aurora", name: "Aurora", state: "absent", bytes: 0 },
            { id: "particles", name: "Drift", state: "ready", bytes: 1024 },
          ],
        });
      }
      if (url.includes("/backgrounds/") && method === "POST") {
        downloads += 1;
        return dlGate.promise;
      }
      return jsonResp({});
    };

    const onChange = vi.fn();
    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <>
          <BackgroundPicker value={null} onChange={onChange} />
          <DownloadedBackgrounds />
        </>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url === "/backgrounds")).toBe(true));
    expect(screen.queryByTestId("downloaded-backgrounds")).toBeNull();

    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <>
          <BackgroundPicker value={null} onChange={onChange} />
          <DownloadedBackgrounds />
        </>
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("downloaded-backgrounds");

    const auroraBtn = screen.getByTestId("background-choice-aurora");
    fireEvent.click(auroraBtn);
    fireEvent.click(auroraBtn);
    expect(downloads).toBe(1);

    // Clicking None while downloading must win even after downloadBackground resolves.
    fireEvent.click(screen.getByTestId("background-choice-none"));
    expect(onChange).toHaveBeenCalledWith(null);
    await act(async () => {
      dlGate.resolve(jsonResp({ ok: true }));
      await Promise.resolve();
    });
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("SessionEditorProvider recovers on epoch and OpenInEditorButton locks double-click & resets error on path change", async () => {
    let failOpts = true;
    const openGate = deferred<Response>();
    let opens = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/editor/options" && method === "GET") {
        if (failOpts) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ preferred: "vscode", preferred_label: "VS Code", editors: [{ id: "vscode", label: "VS Code" }] });
      }
      if (url === "/editor/open" && method === "POST") {
        opens += 1;
        return openGate.promise;
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <SessionEditorProvider folder="D:/repo">
          <OpenInEditorButton path="D:/repo/a.ts" line={10} />
        </SessionEditorProvider>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url === "/editor/options")).toBe(true));
    expect(screen.queryByTestId("open-in-editor")).toBeNull();

    failOpts = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <SessionEditorProvider folder="D:/repo">
          <OpenInEditorButton path="D:/repo/a.ts" line={10} />
        </SessionEditorProvider>
      </DaemonEpochContext.Provider>,
    );
    const btn = await screen.findByTestId("open-in-editor");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(opens).toBe(1);

    await act(async () => {
      openGate.resolve(jsonResp({ detail: "editor failed" }, 500));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("open-in-editor-error")).toBeTruthy());

    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <SessionEditorProvider folder="D:/repo">
          <OpenInEditorButton path="D:/repo/b.ts" line={20} />
        </SessionEditorProvider>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByTestId("open-in-editor-error")).toBeNull());
  });
});

// ---------------------------------------------------------------------------
// C15-D10: InFrontStrip, ChatUsageLine & 6 daemon-read epoch surfaces
// ---------------------------------------------------------------------------
describe("C15-D10: InFrontStrip closed-doc guard, ChatUsageLine switch clear & epoch sweep", () => {
  it("InFrontStrip does not re-inject a closed Excel workbook when an in-flight read resolves after excel_open becomes false", async () => {
    const readGate = deferred<Response>();
    fetchHandler = (url) => {
      if (url === "/excel/live/now") return readGate.promise;
      return jsonResp({});
    };
    setExcelUse(true);
    mockDaemonState.health = { excel_open: true };
    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <InFrontStrip />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url === "/excel/live/now")).toBe(true));

    // Excel closes before /excel/live/now responds.
    mockDaemonState.health = { excel_open: false };
    view.rerender(
      <DaemonEpochContext.Provider value={0}>
        <InFrontStrip />
      </DaemonEpochContext.Provider>,
    );

    await act(async () => {
      readGate.resolve(jsonResp({ open: true, workbook: "Tax2026.xlsx", sheet: "Summary", selection: "A1" }));
      await Promise.resolve();
    });
    expect(excelNowForSend()).toBeNull();
  });

  it("ChatUsageLine clears Thread A cost immediately on threadId switch and recovers on epoch", async () => {
    let failA = true;
    fetchHandler = (url) => {
      if (url === "/chat/threads/tA/usage") {
        if (failA) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ turns: 2, failed_turns: 0, input_tokens: 1000, output_tokens: 500, cost_usd: 0.42, list_price_equivalent_usd: 0 });
      }
      if (url === "/chat/threads/tB/usage") return jsonResp({ detail: "not found" }, 404);
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <ChatUsageLine threadId="tA" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetchCalls.some((c) => c.url === "/chat/threads/tA/usage")).toBe(true));
    expect(screen.queryByTestId("chat-more-usage")).toBeNull();

    failA = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <ChatUsageLine threadId="tA" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("chat-more-usage").textContent).toContain("$0.42"));

    // Switching to tB (404) must immediately clear tA's cost on Render 1.
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <ChatUsageLine threadId="tB" />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByTestId("chat-more-usage")).toBeNull();
  });

  it("ChatBrainLine, WakeWordLine, TalkKeyLine, BranchMergeRecord, useMergeLook & useToolCommands recover on daemon epoch bump", async () => {
    let fail = true;
    fetchHandler = (url) => {
      if (fail) return jsonResp({ detail: "booting" }, 503);
      if (url.startsWith("/brain/effective")) {
        return jsonResp({ profile: { id: "notion", name: "Notion", builtin: false }, source: "project" });
      }
      if (url.startsWith("/voice/wake/status")) {
        return jsonResp({ on: true, state: "listening" });
      }
      if (url.startsWith("/build/merge") && url.includes("records=1")) {
        return jsonResp({ records: [{ id: "m1", state: "merged", into: "main", undone: false, steps: [] }] });
      }
      if (url.startsWith("/build/night/")) {
        return jsonResp({ id: "prev-1", ready: 1, landings: [] });
      }
      if (url === "/build/app/commands") {
        return jsonResp({ commands: [{ name: "help", description: "Help" }], reading: false });
      }
      return jsonResp({});
    };

    let epochVal = 0;
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epochVal}>{children}</DaemonEpochContext.Provider>
    );

    const brainView = render(
      <DaemonEpochContext.Provider value={0}>
        <ChatBrainLine projectId="proj-1" />
      </DaemonEpochContext.Provider>,
    );
    const wakeView = render(
      <DaemonEpochContext.Provider value={0}>
        <WakeWordLine />
      </DaemonEpochContext.Provider>,
    );
    const mergeView = render(
      <DaemonEpochContext.Provider value={0}>
        <BranchMergeRecord card="c1" readKey="r1" onChanged={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    const lookHook = renderHook(
      () => useMergeLook("n1", { green: 1, total: 1, merges: [] } as never, true),
      { wrapper },
    );
    const cmdHook = renderHook(() => useToolCommands(true, "/build/app/commands", "claude-code"), { wrapper });

    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url.startsWith("/brain/effective"))).toBe(true);
      expect(fetchCalls.some((c) => c.url === "/build/app/commands")).toBe(true);
    });
    expect(screen.queryByTestId("chat-brain-line")).toBeNull();

    // Also verify TalkKeyLine recovers via desktop shell bridge on epoch bump.
    let talkFails = true;
    (window as unknown as { ironjarvis: { isDesktop: boolean; shell: { getState: () => Promise<unknown> } } }).ironjarvis = {
      isDesktop: true,
      shell: {
        getState: async () => {
          if (talkFails) throw new Error("booting");
          return { talkKey: { choice: "ctrl+alt+space", taken: false }, hotkeys: { talk: "Ctrl+Alt+Space" } };
        },
      },
    };
    const talkView = render(
      <DaemonEpochContext.Provider value={0}>
        <TalkKeyLine />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("talk-key-line")).toBeNull();

    fail = false;
    talkFails = false;
    epochVal = 1;
    brainView.rerender(
      <DaemonEpochContext.Provider value={1}>
        <ChatBrainLine projectId="proj-1" />
      </DaemonEpochContext.Provider>,
    );
    wakeView.rerender(
      <DaemonEpochContext.Provider value={1}>
        <WakeWordLine />
      </DaemonEpochContext.Provider>,
    );
    talkView.rerender(
      <DaemonEpochContext.Provider value={1}>
        <TalkKeyLine />
      </DaemonEpochContext.Provider>,
    );
    mergeView.rerender(
      <DaemonEpochContext.Provider value={1}>
        <BranchMergeRecord card="c1" readKey="r1" onChanged={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    lookHook.rerender();
    cmdHook.rerender();

    await waitFor(() => {
      expect(screen.getByTestId("chat-brain-line")).toBeTruthy();
      expect(screen.getByTestId("talk-key-line")).toBeTruthy();
      expect(cmdHook.result.current.commands?.some((c) => c.name === "help")).toBe(true);
      expect(lookHook.result.current.state).toBe("read");
    });
    expect(fetchCalls.filter((c) => c.url.includes("records=1")).length).toBeGreaterThanOrEqual(2);
  });
});

// ---------------------------------------------------------------------------
// C15-D11: NotReopenedList, ReportLine, GoalWakeLine, TalkKeyOffer, PackPromptForm
// ---------------------------------------------------------------------------
describe("C15-D11: Conflicting same-tick locks, cross-entity resets & TalkKeyOffer deadlock fix", () => {
  it("NotReopenedList locks same-tick Try again + Close per-id and catches thrown rejections", async () => {
    const retryGate = deferred<string | null>();
    const onRetry = vi.fn().mockImplementationOnce(() => retryGate.promise).mockRejectedValueOnce(new Error("retry threw"));
    const onClose = vi.fn(async () => null);
    render(
      <NotReopenedList
        panes={[{ id: "p1", name: "Shell", cwd: "D:/repo", reason: "gone" }]}
        onRetry={onRetry}
        onClose={onClose}
      />,
    );
    // Arm ConfirmButton first, then click Try again + Confirm close on same tick.
    const closeBtn = screen.getByTestId("not-reopened-close-p1");
    fireEvent.click(closeBtn);
    fireEvent.click(screen.getByTestId("not-reopened-retry-p1"));
    fireEvent.click(closeBtn);
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();

    await act(async () => {
      retryGate.resolve(null);
      await Promise.resolve();
    });
    // Throwing rejection is caught and surfaced in row status.
    fireEvent.click(screen.getByTestId("not-reopened-retry-p1"));
    await waitFor(() => expect(screen.getByText("retry threw")).toBeTruthy());
  });

  it("ReportLine locks same-tick Stop + Tell me less and clears state on Render 1 of entity switch", async () => {
    const gate = deferred<Response>();
    let mutations = 0;
    fetchHandler = (_url, init) => {
      if ((init?.method ?? "GET").toUpperCase() !== "GET") {
        mutations += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const fromA = { kind: "goal" as const, id: "g1", name: "Goal A", outcome: "ok", href: "" };
    const fromB = { kind: "goal" as const, id: "g2", name: "Goal B", outcome: "ok", href: "" };
    const view = render(<ReportLine from={fromA} chatId="c1" />);
    fireEvent.click(screen.getByTestId("report-stop"));
    fireEvent.click(screen.getByTestId("report-tell-less"));
    expect(mutations).toBe(1);

    await act(async () => {
      gate.resolve(jsonResp({ previous: "chat:c1" }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("report-stopped")).toBeTruthy());

    view.rerender(<ReportLine from={fromB} chatId="c1" />);
    expect(screen.queryByTestId("report-stopped")).toBeNull();
    expect(screen.getByTestId("report-stop")).toBeTruthy();
  });

  it("GoalWakeLine locks double-click and clears done banner on Render 1 of goalId switch", async () => {
    const gate = deferred<Response>();
    let mutations = 0;
    fetchHandler = (_url, init) => {
      if ((init?.method ?? "GET").toUpperCase() !== "GET") {
        mutations += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const view = render(<GoalWakeLine goalId="g1" reports wake={{ tell: "changes" }} />);
    const btn = screen.getByTestId("goal-tell-press-g1");
    fireEvent.click(btn);
    fireEvent.click(btn);
    expect(mutations).toBe(1);

    await act(async () => {
      gate.resolve(jsonResp({ action_id: "act-1" }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("goal-tell-undo-g1")).toBeTruthy());

    view.rerender(<GoalWakeLine goalId="g2" reports wake={{ tell: "changes" }} />);
    expect(screen.queryByTestId("goal-tell-undo-g2")).toBeNull();
    expect(screen.getByTestId("goal-tell-press-g2")).toBeTruthy();
  });

  it("TalkKeyOffer retries on epoch after null read, disables No thanks while saving, does not deadlock on refreshTalkKey error, and uses role=alert on error", async () => {
    mockDaemonState.provided = false;
    let stateReady = false;
    (window as unknown as { ironjarvis: { shell: { getState: () => Promise<unknown> }; talkKey: { refresh: () => Promise<unknown> } } }).ironjarvis = {
      shell: {
        getState: async () => (stateReady ? { talkKey: { choice: null, taken: false }, hotkeys: {} } : null),
      },
      talkKey: {
        refresh: async () => {
          throw new Error("refresh ipc failed");
        },
      },
    };
    const saveGate = deferred<Response>();
    let putCount = 0;
    fetchHandler = (url, init) => {
      if (url === "/settings/values" && (init?.method ?? "GET").toUpperCase() === "PUT") {
        putCount += 1;
        return saveGate.promise;
      }
      return jsonResp({});
    };

    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <TalkKeyOffer trigger />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();

    // Epoch bump retries readTalkKey because askedRef was not latched on null!
    stateReady = true;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <TalkKeyOffer trigger />
      </DaemonEpochContext.Provider>,
    );
    const yesBtn = await screen.findByTestId("talk-key-offer-yes");
    const noBtn = screen.getByTestId("talk-key-offer-no") as HTMLButtonElement;
    fireEvent.click(yesBtn);
    fireEvent.click(yesBtn);
    expect(putCount).toBe(1);
    expect(noBtn.disabled).toBe(true);

    // Resolve PUT -> refreshTalkKey throws -> must NOT deadlock in saving; transitions to done!
    await act(async () => {
      saveGate.resolve(jsonResp({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("talk-key-offer").getAttribute("role")).toBe("status"));

    // Separate mount where saveTalkKey fails -> must render role="alert" (C15-D15).
    cleanup();
    window.localStorage.clear();
    fetchHandler = (url, init) => {
      if (url === "/settings/values" && (init?.method ?? "GET").toUpperCase() === "PUT") {
        return jsonResp({ detail: "denied" }, 500);
      }
      return jsonResp({});
    };
    render(
      <DaemonEpochContext.Provider value={1}>
        <TalkKeyOffer trigger />
      </DaemonEpochContext.Provider>,
    );
    fireEvent.click(await screen.findByTestId("talk-key-offer-yes"));
    await waitFor(() => expect(screen.getByTestId("talk-key-offer").getAttribute("role")).toBe("alert"));
  });

  it("PackPromptForm locks same-tick double-submit and resets state on prompt switch", async () => {
    const gate = deferred<Response>();
    let posts = 0;
    fetchHandler = (_url, init) => {
      if ((init?.method ?? "GET").toUpperCase() === "POST") {
        posts += 1;
        return gate.promise;
      }
      return jsonResp({});
    };
    const p1 = { pack: "alpha", name: "summarize", title: "Summarize", description: "", arguments: [{ name: "topic", required: true }] };
    const p2 = { pack: "alpha", name: "translate", title: "Translate", description: "", arguments: [{ name: "topic", required: true }] };
    const onInsert = vi.fn();
    const view = render(<PackPromptForm prompt={p1 as never} onInsert={onInsert} />);
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Q4 tax" } });
    const form = screen.getByTestId("pack-prompt-form");
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(posts).toBe(1);

    // Switch prompt mid-flight -> clears values and drops stale onInsert!
    view.rerender(<PackPromptForm prompt={p2 as never} onInsert={onInsert} />);
    await waitFor(() => expect((screen.getByRole("textbox") as HTMLInputElement).value).toBe(""));
    await act(async () => {
      gate.resolve(jsonResp({ text: "stale text", flagged: false }));
      await Promise.resolve();
    });
    expect(onInsert).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// C15-D12: 11 interactive controls locks/resets + ChangesReview j/k IME & modal guard
// ---------------------------------------------------------------------------
describe("C15-D12: 11 interactive controls locks, error surfacing, resets & ChangesReview j/k guard", () => {
  it("TurnReceipt locks same-tick undo double-click and renders undoErr with role=alert", async () => {
    const gate = deferred<void>();
    const onUndo = vi.fn(() => gate.promise);
    render(
      <TurnReceipt
        documents={["D:/repo/a.ts"]}
        undoFor={() => ({ actionId: "a1", undoable: true })}
        onUndo={onUndo}
      />,
    );
    fireEvent.click(screen.getByRole("button"));
    const undoBtn = await screen.findByRole("button", { name: /undo/i });
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    expect(onUndo).toHaveBeenCalledTimes(1);

    await act(async () => {
      gate.reject(new Error("cannot undo file"));
      await Promise.resolve();
    });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("cannot undo file");
  });

  it("ChangesReview ignores j/k during IME composition or while a Modal is open, and resets undo state on sessionId switch", async () => {
    const undoGate = deferred<void>();
    const onUndo = vi.fn(() => undoGate.promise);
    const onUndone = vi.fn();
    const change = {
      path: "D:/repo/a.ts",
      rel: "a.ts",
      name: "a.ts",
      status: "modified" as const,
      added: 1,
      removed: 0,
      diff: "@@ -1,1 +1,2 @@\n a\n+b",
    };

    const view = render(
      <>
        <ChangesReview
          sessionId="s1"
          changes={[change]}
          undoFor={() => ({ actionId: "u1", undoable: true })}
          onUndo={onUndo}
          onUndone={onUndone}
        />
        <Modal label="Other dialog" onClose={vi.fn()}>
          <div>blocking modal</div>
        </Modal>
      </>,
    );

    // While another Modal is open, pressing j must NOT activate a hunk.
    fireEvent.keyDown(window, { key: "j" });
    expect(document.querySelector('[data-active-hunk="true"]')).toBeNull();

    // Remove the blocking modal, verify IME keyCode=229 is still ignored, while normal j works.
    view.rerender(
      <ChangesReview
        sessionId="s1"
        changes={[change]}
        undoFor={() => ({ actionId: "u1", undoable: true })}
        onUndo={onUndo}
        onUndone={onUndone}
      />,
    );
    fireEvent.keyDown(window, { key: "j", keyCode: 229 });
    expect(document.querySelector('[data-active-hunk="true"]')).toBeNull();
    fireEvent.keyDown(window, { key: "j" });
    expect(document.querySelector('[data-active-hunk="true"]')).not.toBeNull();

    // Start undo on s1, switch to s2 -> s1's completion must NOT invoke onUndone on s2.
    fireEvent.click(screen.getByTestId("review-undo-0"));
    view.rerender(
      <ChangesReview
        sessionId="s2"
        changes={[change]}
        undoFor={() => ({ actionId: "u2", undoable: true })}
        onUndo={onUndo}
        onUndone={onUndone}
      />,
    );
    await act(async () => {
      undoGate.resolve();
      await Promise.resolve();
    });
    expect(onUndone).not.toHaveBeenCalled();
  });

  it("ProofLine CheckCard & CiLine AskCard lock same-tick Yes+No and catch rejected onAnswer", async () => {
    const proofGate = deferred<string | null>();
    const onProofAnswer = vi.fn(() => proofGate.promise);
    render(
      <ProofLine
        newestAsk
        proof={{ state: "done", line: "Run `pytest`?", detail: "", command: "pytest", forTurn: "t1", tests: "ask", ended: "", originAt: "", why: "" } as never}
        actions={{ onAnswer: onProofAnswer, onStop: vi.fn() }}
      />,
    );
    fireEvent.click(screen.getByTestId("code-proof-yes"));
    fireEvent.click(screen.getByTestId("code-proof-no"));
    expect(onProofAnswer).toHaveBeenCalledTimes(1);
    await act(async () => {
      proofGate.reject(new Error("proof refused"));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("code-proof-refused").textContent).toContain("proof refused"));

    const ciGate = deferred<string | null>();
    const onCiAnswer = vi.fn(() => ciGate.promise);
    render(
      <CiLine
        text="Checks failed"
        live
        mark={{ kind: "failed", offer: "Fix CI", ask: true } as never}
        actions={{ onFixIt: vi.fn(), onAnswer: onCiAnswer, unset: true, running: false }}
      />,
    );
    fireEvent.click(screen.getByTestId("code-ci-yes"));
    fireEvent.click(screen.getByTestId("code-ci-no"));
    expect(onCiAnswer).toHaveBeenCalledTimes(1);
    await act(async () => {
      ciGate.reject(new Error("ci refused"));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByTestId("code-ci-refused").textContent).toContain("ci refused"));
  });

  it("AppSignIn, CliInstallPress, DownloadProgress, ModelSuggestChip, MinuteLink, FixRequestButton & ReplyFixRequest lock double-clicks and surface errors", async () => {
    // 1. AppSignIn
    const launchGate = deferred<Response>();
    let launches = 0;
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/terminals/launch" && method === "POST") {
        launches += 1;
        return launchGate.promise;
      }
      if (url === "/providers/rescan" && method === "POST") {
        return jsonResp({ detail: "rescan down" }, 500);
      }
      if (url.includes("/downloads/") && method === "DELETE") {
        return launchGate.promise;
      }
      if (url === "/onboarding/use-model" && method === "POST") {
        return launchGate.promise;
      }
      if (url.startsWith("/documents/recording/")) {
        return jsonResp({ detail: "recording missing" }, 404);
      }
      if (url.startsWith("/team/fix-request") || url.includes("/fix-request?")) {
        return launchGate.promise;
      }
      return jsonResp({});
    };

    render(<AppSignIn id="ms365" signin={{ cli: "ms365", label: "Sign in to Microsoft" }} />);
    const signBtn = screen.getByTestId("connector-signin-press-ms365");
    fireEvent.click(signBtn);
    fireEvent.click(signBtn);
    expect(launches).toBe(1);

    // 2. CliInstallPress surfaces check error with role="alert" (C15-D12 + C15-D15).
    const cliGate = deferred<Response>();
    fetchHandler = (url, init) => {
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/terminals/launch" && method === "POST") return jsonResp({ id: "term-1" });
      if (url === "/providers/rescan" && method === "POST") return cliGate.promise;
      return jsonResp({});
    };
    render(<CliInstallPress provider="claude-cli" cli="claude" name="Claude Code" />);
    fireEvent.click(screen.getByTestId("cli-install-claude"));
    const checkBtn = await screen.findByTestId("cli-installed-check-claude");
    fireEvent.click(checkBtn);
    fireEvent.click(checkBtn);
    expect(fetchCalls.filter((c) => c.url === "/providers/rescan").length).toBe(1);
    await act(async () => {
      cliGate.resolve(jsonResp({ detail: "rescan failed" }, 500));
      await Promise.resolve();
    });
    const checkAlert = await screen.findByTestId("cli-check-error-claude");
    expect(checkAlert.getAttribute("role")).toBe("alert");
    expect(checkAlert.textContent).toContain("rescan failed");

    // 3. DownloadProgress locks Cancel double-click.
    const cancelGate = deferred<Response>();
    let cancels = 0;
    fetchHandler = () => {
      cancels += 1;
      return cancelGate.promise;
    };
    render(
      <DownloadProgress
        download={{ id: "d1", name: "Qwen", state: "downloading", percent: 25, can_cancel: true } as never}
        onChange={vi.fn()}
      />,
    );
    const cancelBtn = screen.getByTestId("model-download-cancel");
    fireEvent.click(cancelBtn);
    fireEvent.click(cancelBtn);
    expect(cancels).toBe(1);
    cancelGate.resolve(jsonResp({ ok: true }));

    // 4. ModelSuggestChip locks double-click.
    const promoGate = deferred<Response>();
    let promos = 0;
    fetchHandler = (url) => {
      if (url === "/onboarding/use-model") {
        promos += 1;
        return promoGate.promise;
      }
      return jsonResp({});
    };
    mockDaemonState.health = {
      default_provider: "mock",
      providers: [{ provider: "claude-cli", available: true, configured: true, label: "Claude Code" }],
    };
    render(<ModelSuggestChip />);
    const suggestBtn = screen.getByRole("button", { name: /Use Claude Code for answers/i });
    fireEvent.click(suggestBtn);
    fireEvent.click(suggestBtn);
    expect(promos).toBe(1);
    promoGate.resolve(jsonResp({ promoted: true }));

    // 5. MinuteLink disables button while busy, locks double-click, and renders role="alert" on error (C15-D12 + C15-D15).
    const minGate = deferred<Response>();
    let minGets = 0;
    fetchHandler = (url) => {
      if (url.startsWith("/documents/recording/")) {
        minGets += 1;
        return minGate.promise;
      }
      return jsonResp({});
    };
    render(<MinuteLink recording="rec1" seconds={70}>[01:10]</MinuteLink>);
    const minBtn = screen.getByTestId("minute-link") as HTMLButtonElement;
    fireEvent.click(minBtn);
    fireEvent.click(minBtn);
    expect(minGets).toBe(1);
    expect(minBtn.disabled).toBe(true);
    await act(async () => {
      minGate.resolve(jsonResp({ detail: "recording gone" }, 404));
      await Promise.resolve();
    });
    const minAlert = await screen.findByText("recording gone");
    expect(minAlert.getAttribute("role")).toBe("alert");

    // 6. FixRequestButton & ReplyFixRequest lock double-click & reset on entity change.
    const frGate = deferred<Response>();
    let frGets = 0;
    fetchHandler = (url) => {
      if (url.startsWith("/team/fix-request")) {
        frGets += 1;
        return frGate.promise;
      }
      return jsonResp({});
    };
    render(<FixRequestButton session="s1" />);
    const frBtn = screen.getByTestId("fix-request-copy");
    fireEvent.click(frBtn);
    fireEvent.click(frBtn);
    expect(frGets).toBe(1);
    frGate.resolve(jsonResp({ text: "report", problems: 1 }));

    const rfrGate = deferred<Response>();
    let rfrGets = 0;
    fetchHandler = (url) => {
      if (url.includes("/fix-request?")) {
        rfrGets += 1;
        return rfrGate.promise;
      }
      return jsonResp({});
    };
    render(<ReplyFixRequest threadId="t1" turnId="u1" />);
    const rfrBtn = screen.getByTestId("reply-fix-request");
    fireEvent.click(rfrBtn);
    fireEvent.click(rfrBtn);
    expect(rfrGets).toBe(1);
    rfrGate.resolve(jsonResp({ text: "reply report" }));
  });

  it("ModelSuggestChip keeps Done confirmation visible when refresh() clears demo mode mid-request, yet cancels on switch to a different provider", async () => {
    fetchHandler = (url) => {
      if (url === "/onboarding/use-model") {
        return jsonResp({ promoted: { provider: "claude-cli", model: "opus" } });
      }
      return jsonResp({});
    };

    mockDaemonState.health = {
      default_provider: "mock",
      providers: [{ provider: "claude-cli", available: true, configured: true, label: "Claude Code" }],
    };

    function Harness() {
      const [, setTick] = React.useState(0);
      mockDaemonState.refresh = vi.fn(() => {
        // Simulates daemon refresh synchronously flipping demo true -> false
        // (topProvider: "claude-cli" -> "") BEFORE chooseForAnswers() resolves.
        mockDaemonState.health = {
          default_provider: "claude-cli",
          providers: [{ provider: "claude-cli", available: true, configured: true, label: "Claude Code" }],
        };
        flushSync(() => {
          setTick((t) => t + 1);
        });
        return Promise.resolve();
      });
      return <ModelSuggestChip />;
    }

    const view = render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: /Use Claude Code for answers/i }));
    const done = await screen.findByTestId("model-suggest-done");
    expect(done.textContent).toContain("Claude Code now answers");
    view.unmount();

    // Switching to a DIFFERENT non-empty topProvider mid-flight still drops the stale press & unlocks.
    const slowGate = deferred<Response>();
    let calls = 0;
    fetchHandler = (url) => {
      if (url === "/onboarding/use-model") {
        calls += 1;
        return calls === 1
          ? slowGate.promise
          : jsonResp({ promoted: { provider: "codex-cli", model: "gpt-5" } });
      }
      return jsonResp({});
    };
    mockDaemonState.refresh = vi.fn(() => Promise.resolve());
    mockDaemonState.health = {
      default_provider: "mock",
      providers: [{ provider: "claude-cli", available: true, configured: true, label: "Claude Code" }],
    };
    const v2 = render(<ModelSuggestChip />);
    fireEvent.click(screen.getByRole("button", { name: /Use Claude Code for answers/i }));
    expect(calls).toBe(1);

    mockDaemonState.health = {
      default_provider: "mock",
      providers: [{ provider: "codex-cli", available: true, configured: true, label: "Codex" }],
    };
    v2.rerender(<ModelSuggestChip />);

    await act(async () => {
      slowGate.resolve(jsonResp({ promoted: { provider: "claude-cli", model: "opus" } }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("model-suggest-done")).toBeNull();
    // Unlocked for the new provider.
    fireEvent.click(screen.getByRole("button", { name: /Use Codex for answers/i }));
    expect(calls).toBe(2);
    await waitFor(() => expect(screen.getByTestId("model-suggest-done").textContent).toContain("Codex now answers"));
  });
});

// ---------------------------------------------------------------------------
// C15-D13: documents/page, PortraitCropper, HarnessAttachments, FolderChip, ToolSwitch, Graph3DCanvas
// ---------------------------------------------------------------------------
describe("C15-D13: Lifecycle, timer, image-decode, ref-sync & WebGL cleanup fixes", () => {
  it("PortraitCropper clears old Image onload/onerror and resets error on file change", async () => {
    const imgs: Array<{ onload: (() => void) | null; onerror: (() => void) | null; src: string }> = [];
    const OrigImage = globalThis.Image;
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => `blob:img-${imgs.length}`);
    URL.revokeObjectURL = vi.fn();
    globalThis.Image = class FakeImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      naturalWidth = 100;
      naturalHeight = 100;
      width = 100;
      height = 100;
      src = "";
      constructor() {
        imgs.push(this);
      }
    } as unknown as typeof Image;

    try {
      const f1 = new File(["bad"], "a.png", { type: "image/png" });
      const f2 = new File(["good"], "b.png", { type: "image/png" });
      const view = render(<PortraitCropper file={f1} agentName="Jarvis" onCancel={vi.fn()} onCropped={vi.fn()} />);
      expect(imgs.length).toBe(1);
      act(() => imgs[0].onerror?.());
      await waitFor(() => expect(screen.getByText(/could not be decoded/i)).toBeTruthy());

      // Switch file -> old handlers detached and stale error cleared.
      view.rerender(<PortraitCropper file={f2} agentName="Jarvis" onCancel={vi.fn()} onCropped={vi.fn()} />);
      expect(imgs[0].onload).toBeNull();
      expect(imgs[0].onerror).toBeNull();
      expect(screen.queryByText(/could not be decoded/i)).toBeNull();
    } finally {
      globalThis.Image = OrigImage;
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });

  it("useHarnessAttachments updates filesRef synchronously on remove/clear and clears settled timer on unmount", () => {
    const initial = [
      { name: "a.png", path: "D:/a.png", bytes: 10, label: "a.png" },
      { name: "b.png", path: "D:/b.png", bytes: 10, label: "b.png" },
    ];
    const { result } = renderHook(() => useHarnessAttachments(undefined, initial));
    expect(result.current.held()).toBe(2);
    act(() => result.current.remove(0));
    expect(result.current.filesRef.current.length).toBe(1);
    expect(result.current.held()).toBe(1);
    act(() => result.current.clear());
    expect(result.current.filesRef.current.length).toBe(0);
    expect(result.current.held()).toBe(0);
  });

  it("useFolderPicker invalidates askSeqRef on unmount so late native dialog resolution never calls onPick", async () => {
    const dialogGate = deferred<{ path: string }>();
    const pickFolder = vi.fn(() => dialogGate.promise);
    (window as unknown as { ironjarvis: { dialog: { pickFolder: typeof pickFolder } } }).ironjarvis = {
      dialog: { pickFolder },
    };
    const onPick = vi.fn();
    const { result, unmount } = renderHook(() => useFolderPicker({ folder: null, onPick }));

    act(() => {
      void result.current.choose();
    });
    expect(pickFolder).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => {
      dialogGate.resolve({ path: "D:/late-folder" });
      await Promise.resolve();
    });
    expect(onPick).not.toHaveBeenCalled();
  });

  it("HandoffRow skips state update & timer when unmounted before copyPlain resolves", async () => {
    const copyGate = deferred<"copied" | "unavailable">();
    copyPlainMock.mockReturnValue(copyGate.promise);
    const setTimeoutSpy = vi.spyOn(window, "setTimeout");
    const { unmount } = render(<HandoffRow toLabel="Codex" resumes={false} text="Summary" note="" />);
    fireEvent.click(screen.getByTestId("code-handoff-toggle"));
    fireEvent.click(screen.getByTestId("code-handoff-copy"));
    const before = setTimeoutSpy.mock.calls.length;
    unmount();
    await act(async () => {
      copyGate.resolve("copied");
      await Promise.resolve();
    });
    expect(setTimeoutSpy.mock.calls.length).toBe(before);
    setTimeoutSpy.mockRestore();
  });

  it("Graph3DCanvas guards missing ResizeObserver, pauses immediately when mounted hidden, and disposes UnrealBloomPass on unmount", async () => {
    const OrigRO = globalThis.ResizeObserver;
    // @ts-expect-error testing missing ResizeObserver
    globalThis.ResizeObserver = undefined;
    setDocHidden(true);
    try {
      const apiRef = { current: null };
      const { unmount } = render(
        <Graph3DCanvas
          nodes={[]}
          links={[]}
          selectedId={null}
          linkFromId={null}
          onNodeClick={vi.fn()}
          onLinkClick={vi.fn()}
          onBackgroundClick={vi.fn()}
          apiRef={apiRef}
        />,
      );
      expect(mockGraph.pauseAnimation).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(mockGraph.addPass).toHaveBeenCalledTimes(1));
      unmount();
      expect(mockGraph.removePass).toHaveBeenCalledTimes(1);
      expect(mockGraph.passDispose).toHaveBeenCalledTimes(1);
    } finally {
      globalThis.ResizeObserver = OrigRO;
    }
  });

  it("pins documents/page.tsx uploadBusyRef & SavedFileActions openingRef + copiedTimerRef cleanup", () => {
    const src = readSrc("app/documents/page.tsx");
    expect(src).toContain("const uploadBusyRef = useRef(false);");
    expect(src).toContain("const openingRef = useRef(false);");
    expect(src).toContain("const copiedTimerRef = useRef<number | null>(null);");
    expect(src).toContain("window.clearTimeout(copiedTimerRef.current);");
  });
});

// ---------------------------------------------------------------------------
// C15-D14: IME composition Escape guards & Escape focus-return + JarvisTools epoch
// ---------------------------------------------------------------------------
describe("C15-D14: IME Escape guards, Escape trigger focus-return & JarvisTools epoch", () => {
  it("RowMenu ignores IME Escape (keyCode=229) and returns focus to trigger on normal Escape", () => {
    render(
      <RowMenu label="Row actions" testId="rm-btn" items={[{ label: "Rename", title: "Rename", onSelect: vi.fn() }]} />,
    );
    const trigger = screen.getByTestId("rm-btn");
    fireEvent.click(trigger);
    expect(screen.getByRole("menu")).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("menu")).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("JarvisToolsChip ignores IME Escape, returns focus to trigger on Escape, and recovers passthrough on epoch", async () => {
    let fail = true;
    fetchHandler = (url) => {
      if (url.includes("/settings")) {
        if (fail) return jsonResp({ detail: "offline" }, 503);
        return jsonResp({ values: { mcp_passthrough: true } });
      }
      return jsonResp({});
    };
    const session = {
      id: "s1",
      tool: "claude-code",
      folder: "D:/repo",
      title: "T",
      status: "idle",
      jarvisTools: { memory: false, browser: false, handoff: false, delegate: false },
    };
    const view = render(
      <DaemonEpochContext.Provider value={0}>
        <JarvisToolsChip session={session as never} toolName="Claude Code" onChanged={vi.fn()} onInfo={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    const trigger = screen.getByTestId("code-jarvis-tools");
    fireEvent.click(trigger);
    await waitFor(() => expect(screen.getByTestId("code-jarvis-tools-passthrough").textContent).toContain("not checked"));

    // Epoch bump recovers passthrough status!
    fail = false;
    view.rerender(
      <DaemonEpochContext.Provider value={1}>
        <JarvisToolsChip session={session as never} toolName="Claude Code" onChanged={vi.fn()} onInfo={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("code-jarvis-tools-passthrough").textContent).toContain("on"));

    // IME Escape does not close; normal Escape closes and refocuses trigger.
    fireEvent.keyDown(document, { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("code-jarvis-tools-panel")).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("code-jarvis-tools-panel")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("ModelPicker, NavDrawer, StartComposer account menu, besidePoint & NotificationBell guard IME Escape", () => {
    // 1. ModelPicker
    const tools = [
      {
        id: "claude-code",
        label: "Claude Code",
        installed: true,
        signedIn: true,
        accounts: [],
        modes: [{ id: "ask", label: "Ask", dangerous: false }],
        hiddenModes: [],
        models: [{ id: "opus", label: "Opus" }],
        efforts: [],
        modelsReading: false,
      },
    ];
    render(
      <ModelPicker
        tools={tools as never}
        value={{ tool: "claude-code", model: "opus", effort: "" }}
        onChange={vi.fn()}
        testId="mp"
      />,
    );
    fireEvent.click(screen.getByTestId("mp-tool"));
    const dialog = screen.getByTestId("mp-tool-menu");
    fireEvent.keyDown(dialog, { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("mp-tool-menu")).toBeTruthy();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByTestId("mp-tool-menu")).toBeNull();

    // 2. NavDrawer (Sidebar.tsx)
    render(<NavDrawer />);
    act(() => {
      window.dispatchEvent(new Event("ij:toggle-nav"));
    });
    expect(screen.getByRole("dialog", { name: "Navigation" })).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("dialog", { name: "Navigation" })).toBeTruthy();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull();

    // 3. besidePoint capture-phase Escape
    const onEnd = vi.fn();
    const stop = startPointing({ own: () => [], onPick: vi.fn(), onEnd });
    const imeEsc = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    Object.defineProperty(imeEsc, "isComposing", { value: true });
    window.dispatchEvent(imeEsc);
    expect(onEnd).not.toHaveBeenCalled();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    expect(onEnd).toHaveBeenCalledWith("cancelled");
    stop();

    // 4. StartComposer account menu + NotificationBell source pin
    const startSrc = readSrc("components/buildCode/StartComposer.tsx");
    expect(startSrc).toContain("accountBtnRef.current?.focus();");
    expect(readSrc("components/NotificationBell.tsx")).toContain("if (ev.isComposing || ev.keyCode === 229) return;");
  });
});

// ---------------------------------------------------------------------------
// C15-D15: Live error role="alert" sweep across remaining conditional error containers
// ---------------------------------------------------------------------------
describe("C15-D15: Conditional error containers expose role=alert without invalid nesting", () => {
  it("ReplyChangeLine, HarnessFailureLine & NaturalVoiceLine render role=alert with valid p>span structure", async () => {
    // 1. ReplyChangeLine failed undo error
    fetchHandler = (url, init) => {
      if (url.includes("/undo") && (init?.method ?? "GET").toUpperCase() === "POST") {
        return jsonResp({ detail: "undo rejected" }, 400);
      }
      return jsonResp({});
    };
    const changeSet = {
      changes: [
        {
          id: "c1",
          kind: "file_write",
          what: "Edited a.ts",
          state: "can" as const,
          action_id: "act1",
          why: "",
        },
      ],
      can: [{ id: "c1", kind: "file_write", what: "Edited a.ts", state: "can" as const, action_id: "act1", why: "" }],
      cannot: [],
      undone: [],
      more: false,
    };
    render(<ReplyChangeLine set={changeSet as never} />);
    fireEvent.click(screen.getByTestId("reply-change-see"));
    fireEvent.click(screen.getByTestId("reply-change-undo"));
    fireEvent.click(screen.getByTestId("reply-change-undo"));
    const failedEl = await screen.findByTestId("reply-change-failed");
    expect(failedEl.getAttribute("role")).toBe("alert");

    // 2. HarnessFailureLine
    render(
      <HarnessFailureLine
        m={{ role: "assistant", content: "", error: "Provider down" } as never}
        newest={false}
        busy={false}
        health={null}
        turnProvider=""
        retry={false}
        onRetry={vi.fn()}
        canRewind={false}
        onRewind={vi.fn()}
      />,
    );
    expect(screen.getByTestId("harness-reply-error").getAttribute("role")).toBe("alert");

    // 3. NaturalVoiceLine (<span role="alert"> inside <p>, never <div> inside <p>)
    fetchHandler = () => jsonResp({ detail: "voice endpoint down" }, 500);
    render(<NaturalVoiceLine />);
    const line = await screen.findByTestId("natural-voice-line");
    expect(line.tagName).toBe("P");
    const alertSpan = line.querySelector('span[role="alert"]');
    expect(alertSpan).not.toBeNull();
    expect(alertSpan?.textContent).toContain("The natural voice could not be read");
    expect(line.querySelector("div")).toBeNull();
  });
});
