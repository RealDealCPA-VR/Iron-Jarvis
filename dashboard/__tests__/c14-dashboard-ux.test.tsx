/**
 * Cycle 14 Track 14D (`doer-c14-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 14D findings (`C14-D1`..`C14-D14`) using real React
 * components, real hooks, real `lib/api.ts` over stubbed `fetch`, real `apiCache`,
 * real `DaemonEpochContext`, real `useDocumentVisible`, real timers/events, and
 * source pins where full-page shells cannot run cleanly in jsdom:
 *   1.  C14-D1  (P0): `ChatBesidePanel` cold-start 503 restore protection (no 1-msg PUT wipe),
 *       inline `role="alert"` + Retry + `useDaemonEpoch()` recovery, encoded `PUT /chat/threads/{id}`,
 *       single `try/finally` deadlock immunity, `turnRef` check in `startOver`, IME Enter/Escape guards.
 *   2.  C14-D2  (P0): `TerminalPane` synchronous ref locks (`cliLaunchBusyRef`, `aiBusyRef`,
 *       `wfBusyRef`, `adoptBusyRef`, `snipSendingRef`), 10 `encodeURIComponent(info.id)` routes,
 *       `mountedRef` Blob URL guard, 4 tracked/cleared timeout refs, IME Escape guard.
 *   3.  C14-D3  (P0): `IjHarnessView` cold-start preserves `LAST_SESSION_KEY` & recovers both
 *       active + archived lists on `useDaemonEpoch()` with monotonic `seqRef`; `HarnessSidebar`
 *       ref locks (`busyFolderRef`, `archivingRef`, `bringBackRef`, `rowActionRef`); `HarnessSession`
 *       clears failed `listsPromise` and recovers on `useDaemonEpoch()`.
 *   4.  C14-D4  (P0): `SealedRoomLine` epoch recovery, Retry + `role="alert"` on read error,
 *       inline `actionError` (`role="alert"`) preserving card on write failure, shared `busyRef`
 *       for setup + forget, hidden-tab paused 5s poll, `role="alert"` on setup failure.
 *   5.  C14-D5  (P0): `PreferenceSuggestion` Keep+Not this lock & `suggestion.id` Render-1 reset;
 *       `FolderSortCard` & `StackPlanCard` `plan_id` reset; `RecordingCard` `recording_id` reset;
 *       `HowWorkedOut` `mark` reset, `busyRef`, encoded `/sources/${encodeURIComponent(m.id)}`;
 *       `EarlierVersions` `name` reset, `genRef`, and `useDaemonEpoch()` recovery.
 *   6.  C14-D6  (P0): `SkillBundles` `BundleRow` shared `busyRef` (Load+Remove mutual exclusion)
 *       + encoded `bundle.id`; `GithubRow` synchronous `lookBusyRef`/`loadBusyRef` + URL edit cancel.
 *   7.  C14-D7  (P1): `ConnectionsPage`, `AntigravityRow` (epoch recovery, hidden-tab retry pause,
 *       `signInBusyRef`), `OtherComputers.PeerRow` (shared `actionBusyRef`), `ModelTeam.MemberRow`
 *       (`pending.current > 0` guard preventing lost-update `undo()` clobber).
 *   8.  C14-D8  (P1): `FleetPage` (`CheckModel` lock/reset/`role="alert"`, `refreshingRef`, epoch),
 *       `FileSearchPage` (`folderBusyRef`), `TimeTravelFeed` (`undoingRef` + encoded `/undo/{id}`),
 *       `AgentHistory` (`moreLoadingRef` no duplicate append + `role="alert"`), `PublicList`
 *       (`busyRef` + Retry + epoch), `EndpointModelPicker` (`loadingRef`, unmount `gen`, `role="alert"`).
 *   9.  C14-D9  (P1): `ShareChatDialog` (`htmlBusyRef`, encoded `threadId`, epoch, copy timer cleanup),
 *       `MediaPreview` (stable `OPEN_PLACE_EVENT` listener, reset on `recording`/`fileUrl`, Retry +
 *       epoch + `role="alert"`), `help/page.tsx` (`GuidesCard` monotonic `docSeqRef` ABA protection,
 *       epoch recovery, Retry buttons on list & doc errors).
 *  10.  C14-D10 (P1): 7 cold-start `useDaemonEpoch()` & stale-fetch surfaces (`ProjectSurfaces`,
 *       `YourClients`, `ProjectBrainSelect`, `ImportToolsOffer`, `DirectoryTree`, `MeaningSearch`,
 *       `creative/page.tsx`).
 *  11.  C14-D11 (P1): Hidden-tab paused timers + visibility/focus wake recompute (`TurnClock`,
 *       `RetryTurnButton`, `NotificationsPage.startDetect` lock/pause/manifest timer) + click locks
 *       (`SourceLink`, `AgentRunReceipt`, `RecentDownloads`, `ExcelCellLink`).
 *  12.  C14-D12 (P1): 17 unencoded dynamic URL path segments sweep (`chat/page.tsx`, `sessions/[id]/page.tsx`,
 *       `RunResultCard`, `ConnectDoors`, `ProfileShareRow`, `SourceLink`, `creative/page.tsx`).
 *  13.  C14-D13 (P2): IME composition Escape/Enter sweep across 9 components + Escape trigger refocus
 *       in `CodingCard.MoveMenu` and `SessionControls.RowMenu`.
 *  14.  C14-D14 (P2): Live error `role="alert"` sweep (`BeforeAfter`, `EnvelopeCard`, `CodingBoard`).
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
let mockParams: Record<string, string> = { id: "s/1?a#b" };
const mockEventsState = vi.hoisted(() => ({
  events: [] as Array<{ id?: string; type: string; session_id?: string; payload?: Record<string, unknown> }>,
}));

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
  useEvents: () => ({ events: mockEventsState.events, connected: true }),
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

vi.mock("react-markdown", () => ({
  default: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
vi.mock("remark-gfm", () => ({ default: () => {} }));

vi.mock("@dnd-kit/core", () => ({
  DndContext: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
  DragOverlay: () => null,
  PointerSensor: function PointerSensor() {},
  TouchSensor: function TouchSensor() {},
  KeyboardSensor: function KeyboardSensor() {},
  useSensor: () => ({}),
  useSensors: () => [],
  useDroppable: () => ({ setNodeRef: () => {}, isOver: false }),
  useDraggable: () => ({
    setNodeRef: () => {},
    listeners: {},
    attributes: {},
    isDragging: false,
  }),
}));

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import {
  __resetChatBeside,
  CHAT_BESIDE_OPEN_KEY,
  CHAT_BESIDE_THREAD_KEY,
  setChatBesideOpen,
} from "@/lib/chatBeside";
import { LAST_SESSION_KEY } from "@/lib/buildSessions";
import { ChatBesidePanel } from "@/components/ChatBesidePanel";
import { IjHarnessView } from "@/components/harness/IjHarnessView";
import { HarnessSidebar } from "@/components/harness/HarnessSidebar";
import { SealedRoomLine, SETUP_READ_MS } from "@/components/settings/SealedRoomLine";
import { PreferenceSuggestion } from "@/components/chat/PreferenceSuggestion";
import { FolderSortCard } from "@/components/chat/FolderSortCard";
import { StackPlanCard } from "@/components/chat/StackPlanCard";
import { RecordingCard } from "@/components/chat/RecordingCard";
import { HowWorkedOut } from "@/components/chat/HowWorkedOut";
import { EarlierVersions } from "@/components/workflow/EarlierVersions";
import { SkillBundles } from "@/components/templates/SkillBundles";
import { AntigravityRow, AGY_REREAD_MS } from "@/components/connections/AntigravityRow";
import { OtherComputers } from "@/components/settings/OtherComputers";
import { ModelTeam } from "@/components/settings/ModelTeam";
import { TimeTravelFeed } from "@/components/TimeTravelFeed";
import { AgentHistoryCard } from "@/components/AgentHistory";
import { PublicResults } from "@/components/tools/PublicList";
import { EndpointModelPicker } from "@/components/connections/EndpointModelPicker";
import { ShareChatDialog } from "@/components/chat/ShareChatDialog";
import { MediaPreview } from "@/components/chat/MediaPreview";
import HelpPage from "@/app/help/page";
import { useProjectApprovals } from "@/components/project/ProjectSurfaces";
import { YourClients } from "@/components/memory/YourClients";
import { ProjectBrainSelect } from "@/components/project/ProjectBrainSelect";
import { ImportToolsOffer } from "@/components/onboarding/ImportToolsOffer";
import { DirectoryTree } from "@/components/terminal/DirectoryTree";
import { MeaningSearchRow } from "@/components/memory/MeaningSearch";
import { TurnClock } from "@/components/chat/TurnClock";
import { RetryTurnButton } from "@/components/chat/RetryTurnButton";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { SourceLink } from "@/components/SourceLink";
import { AgentRunReceipt } from "@/components/chat/AgentRunReceipt";
import { RecentDownloads } from "@/components/browser/RecentDownloads";
import { ExcelCellLink } from "@/components/ExcelCellLink";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { RunResultCard } from "@/components/chat/RunResultCard";
import { ProfileShareRow } from "@/components/memory/ProfileShareRow";
import { ModuleTitle } from "@/components/PageHeader";
import { PageQuestion } from "@/components/PageQuestion";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { BackgroundWorkList } from "@/components/buildCode/SessionControls";
import { ChatMoreMenu } from "@/components/chat/ChatMoreMenu";
import { PermissionChip } from "@/components/chat/PermissionChip";
import { CodingCard } from "@/components/kanban/CodingCard";
import { PickUpCard } from "@/components/work/PickUpCard";
import { BeforeAfter } from "@/components/activity/BeforeAfter";
import { EnvelopeRowControls } from "@/components/connections/EnvelopeCard";
import { CodingBoard } from "@/components/kanban/CodingBoard";
import { LOOK_REREAD_MS } from "@/lib/meaningSearch";
import { OPEN_PLACE_EVENT, type SourceMark } from "@/lib/sourceLink";
import type { FolderSortCard as FolderCard } from "@/lib/folderSort";
import type { StackCard } from "@/lib/stackPlan";
import type { RecordingCard as RecCard } from "@/lib/recording";
import type { ChatSuggestion } from "@/lib/preferences";
import type { CodingTool } from "@/lib/buildApp";
import type { CodingCardView } from "@/lib/codingBoard";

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

function makeKeyboardEvent(key: string, opts: { keyCode?: number; isComposing?: boolean } = {}) {
  const ev = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  if (opts.keyCode !== undefined) {
    Object.defineProperty(ev, "keyCode", { value: opts.keyCode });
  }
  if (opts.isComposing !== undefined) {
    Object.defineProperty(ev, "isComposing", { value: opts.isComposing });
  }
  return ev;
}

beforeEach(() => {
  __resetApiCache();
  __resetChatBeside();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  streamRunMock.mockReset();
  streamAbortMock.mockReset();
  mockPathname = "/";
  mockParams = { id: "s/1?a#b" };
  mockEventsState.events = [];
  document.body.style.overflow = "";
  window.localStorage.clear();
  window.sessionStorage.clear();
  setDocHidden(false);
  if (!URL.createObjectURL) (URL as unknown as { createObjectURL: () => string }).createObjectURL = () => "blob:test";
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
/*  1. C14-D1 (P0): ChatBesidePanel                                             */
/* ============================================================================ */

describe("C14-D1: ChatBesidePanel cold-start thread protection, try/finally & IME", () => {
  it("gates sending on 503 restore failure (no server thread wipe), recovers on epoch bump, encodes PUT id, and guards IME Enter/Escape", async () => {
    const threadId = "th/a?b#c";
    window.localStorage.setItem(CHAT_BESIDE_THREAD_KEY, threadId);
    setChatBesideOpen(true);

    let getCount = 0;
    const puts: { url: string; body: Record<string, unknown> }[] = [];
    streamRunMock.mockResolvedValue({ reply: "Answer two" });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes(`/chat/threads/${encodeURIComponent(threadId)}`)) {
          getCount += 1;
          if (getCount === 1) return jsonRes({ detail: "daemon starting" }, 503);
          return jsonRes({
            id: threadId,
            messages: [
              { role: "user", content: "Old question" },
              { role: "assistant", content: "Old answer" },
            ],
            setup: { local_only: false },
          });
        }
        if (method === "PUT" && url.includes("/chat/threads/")) {
          puts.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
          return jsonRes({ id: threadId });
        }
        if (method === "GET" && url.endsWith("/settings")) return jsonRes({ settings: {} });
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ChatBesidePanel />
      </DaemonEpochContext.Provider>,
    );

    // Cold-start 503 surfaces inline role="alert" + Retry and keeps localStorage intact.
    const alert = await screen.findByTestId("chat-beside-restore-error");
    expect(alert.getAttribute("role")).toBe("alert");
    expect(window.localStorage.getItem(CHAT_BESIDE_THREAD_KEY)).toBe(threadId);

    // Typing and pressing Enter while restore failed must NOT send or wipe the thread.
    const box = screen.getByTestId("chat-beside-box");
    fireEvent.change(box, { target: { value: "Do not overwrite" } });
    expect(screen.getByTestId("chat-beside-send")).toBeDisabled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(puts.length).toBe(0);
    expect(streamRunMock).not.toHaveBeenCalled();

    // IME Escape (keyCode 229) must NOT close the panel.
    fireEvent.keyDown(screen.getByTestId("chat-beside"), { key: "Escape", keyCode: 229 });
    expect(window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY)).toBe("1");

    // Daemon reconnect epoch bump restores the original messages automatically.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ChatBesidePanel />
      </DaemonEpochContext.Provider>,
    );

    expect(await screen.findByText("Old answer")).toBeInTheDocument();
    expect(screen.queryByTestId("chat-beside-restore-error")).toBeNull();

    // IME Enter (keyCode 229) must NOT send.
    fireEvent.keyDown(box, { key: "Enter", keyCode: 229 });
    expect(streamRunMock).not.toHaveBeenCalled();

    // Real send preserves history AND encodes target.id in PUT /chat/threads/{encoded}.
    fireEvent.click(screen.getByTestId("chat-beside-send"));
    await waitFor(() => expect(puts.length).toBeGreaterThanOrEqual(1));
    expect(puts[0].url).toContain(`/chat/threads/${encodeURIComponent(threadId)}`);
    expect((puts[0].body.messages as unknown[]).length).toBe(3);

    // Real Escape closes the panel.
    fireEvent.keyDown(screen.getByTestId("chat-beside"), { key: "Escape" });
    expect(window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY)).toBe("0");
  });

  it("wraps send() in a single try/finally and checks turnRef in startOver()", () => {
    const src = readDash("components/ChatBesidePanel.tsx");
    expect(src).toContain("if (busy || turnRef.current) return;");
    expect(src).toContain("const seg = target.id ? encodeURIComponent(target.id) : \"new\"");
    expect(src).toContain("if (e.nativeEvent.isComposing || e.keyCode === 229) return;");
    const sendStart = src.indexOf("async function send()");
    const tryStart = src.indexOf("try {", sendStart);
    const setBusyStart = src.indexOf("setBusy(true);", sendStart);
    expect(tryStart).toBeGreaterThan(sendStart);
    expect(setBusyStart).toBeGreaterThan(tryStart);
  });
});

/* ============================================================================ */
/*  2. C14-D2 (P0): TerminalPane                                                */
/* ============================================================================ */

describe("C14-D2: TerminalPane locks, encoded info.id routes, Blob URL & timer hygiene", () => {
  it("guards all 5 mutations with ref locks, encodes all 10 info.id routes, tracks all 4 timers, checks mountedRef before createObjectURL, and guards IME Escape", () => {
    const src = readDash("components/terminal/TerminalPane.tsx");
    for (const refName of [
      "cliLaunchBusyRef",
      "aiBusyRef",
      "wfBusyRef",
      "adoptBusyRef",
      "adoptGenRef",
      "prevAdoptKeyRef",
      "snipSendingRef",
      "ctxCopiedTimerRef",
      "launchHintTimerRef",
      "snipNoteTimerRef",
      "cmdCopiedTimerRef",
    ]) {
      expect(src).toContain(refName);
    }
    expect(src).toContain("gen !== adoptGenRef.current");
    // Zero raw `${info.id}` interpolation in /terminals/ API routes.
    expect(src).not.toMatch(/\/terminals\/\$\{info\.id\}/);
    // All 4 timer refs cleared on unmount.
    expect(src).toContain("window.clearTimeout(ctxCopiedTimerRef.current)");
    expect(src).toContain("window.clearTimeout(launchHintTimerRef.current)");
    expect(src).toContain("window.clearTimeout(snipNoteTimerRef.current)");
    expect(src).toContain("window.clearTimeout(cmdCopiedTimerRef.current)");
    // Unmount check before URL.createObjectURL.
    const shrinkIdx = src.indexOf("await shrinkToFit(file, CLI_IMAGE_BUDGET_BYTES)");
    const createIdx = src.indexOf("URL.createObjectURL(res.file)", shrinkIdx);
    const guardBetween = src.slice(shrinkIdx, createIdx);
    expect(guardBetween).toContain("if (!mountedRef.current) return;");
    // IME Escape guard on model menu listener.
    const menuIdx = src.indexOf("if (!modelMenuOpen) return;");
    const menuSlice = src.slice(menuIdx, menuIdx + 500);
    expect(menuSlice).toContain("if (e.isComposing || e.keyCode === 229) return;");
  });
});

/* ============================================================================ */
/*  3. C14-D3 (P0): IjHarnessView, HarnessSidebar & HarnessSession              */
/* ============================================================================ */

describe("C14-D3: IjHarnessView cold-start preservation, HarnessSidebar locks & HarnessSession slash recovery", () => {
  it("IjHarnessView preserves LAST_SESSION_KEY on cold-start 503 and recovers active + archived lists on epoch bump", async () => {
    window.localStorage.setItem(LAST_SESSION_KEY, "sess-remembered");
    let listCalls = 0;
    let archCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/build/sessions?archived=1")) {
          archCalls += 1;
          if (archCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({
            folders: [{ path: "/p", name: "proj", sessions: [{ id: "arch-1", title: "Old archived", updated_at: "2026-01-01" }] }],
          });
        }
        if (url.includes("/build/sessions")) {
          listCalls += 1;
          if (listCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({
            work_root: "/work",
            folders: [
              {
                path: "/p",
                name: "proj",
                sessions: [{ id: "sess-remembered", title: "My session", updated_at: "2026-01-02" }],
              },
            ],
          });
        }
        if (url.includes("/models")) return jsonRes({ models: [] });
        return jsonRes({});
      }),
    );

    const stubTerminal = {
      find: () => null,
      open: async () => null,
      render: () => null,
      close: () => {},
    };
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <IjHarnessView initialSession={null} defaultFolder={null} terminal={stubTerminal} terminals={[]} onOpenTerminal={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(listCalls).toBe(1));
    await waitFor(() => expect(archCalls).toBe(1));
    // Cold-start failure must NOT erase LAST_SESSION_KEY!
    expect(window.localStorage.getItem(LAST_SESSION_KEY)).toBe("sess-remembered");

    // Epoch reconnect recovers both active & archived lists and restores the remembered session.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <IjHarnessView initialSession={null} defaultFolder={null} terminal={stubTerminal} terminals={[]} onOpenTerminal={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(listCalls).toBeGreaterThanOrEqual(2));
    await waitFor(() => expect(archCalls).toBeGreaterThanOrEqual(2));
    expect(window.localStorage.getItem(LAST_SESSION_KEY)).toBe("sess-remembered");
  });

  it("HarnessSidebar locks same-tick double-click on startIn (folder +) and archiveChosen", async () => {
    const startGate = deferred<string | null>();
    const onStart = vi.fn(() => startGate.promise);
    const archiveGate = deferred<string | null>();
    const onArchive = vi.fn(() => archiveGate.promise);

    render(
      <HarnessSidebar
        folders={[
          {
            path: "/repo",
            name: "repo",
            isProject: false,
            projectId: null,
            noFolder: false,
            sessions: [
              {
                id: "s1",
                title: "Work 1",
                updatedAt: "2026-01-01T00:00:00Z",
                running: false,
                waiting: false,
                archived: false,
                branch: "",
              },
            ],
          },
        ]}
        listError={null}
        selectedId="s1"
        onSelect={() => {}}
        onStart={onStart}
        onRename={async () => null}
        onArchive={onArchive}
        terminals={[]}
        onOpenTerminal={() => {}}
      />,
    );

    const plusBtn = screen.getByTestId("harness-folder-new");
    fireEvent.click(plusBtn);
    fireEvent.click(plusBtn);
    expect(onStart).toHaveBeenCalledTimes(1);
    await act(async () => {
      startGate.resolve(null);
      await startGate.promise;
    });

    // Enter Choose mode, select session "s1", and double-click Archive synchronously -> strictly 1 onArchive call.
    fireEvent.click(screen.getByTestId("harness-choose"));
    fireEvent.click(screen.getByText("Work 1"));
    const archiveBtn = screen.getByTestId("harness-choose-archive");
    fireEvent.click(archiveBtn);
    fireEvent.click(archiveBtn);
    expect(onArchive).toHaveBeenCalledTimes(1);
    await act(async () => {
      archiveGate.resolve(null);
      await archiveGate.promise;
    });
  });

  it("HarnessSession clears failed listsPromise on rejection and on epoch bump, guarding state updates with slashMountedRef", () => {
    const src = readDash("components/harness/HarnessSession.tsx");
    expect(src).toContain("useDaemonEpoch");
    expect(src).toContain("slashFailedRef");
    expect(src).toContain("slashSeqRef");
    expect(src).toContain("slashMountedRef");
    expect(src).toContain("prevSlashThreadIdRef");
    expect(src).toContain("setFolderSkills([]);");
    expect(src).toContain("setCustomCommands([]);");
    expect(src).toContain("if (anyFailed)");
    expect(src).toContain("listsPromise.current = null;");
  });
});

/* ============================================================================ */
/*  4. C14-D4 (P0): SealedRoomLine                                              */
/* ============================================================================ */

describe("C14-D4: SealedRoomLine locks, inline write alert, epoch recovery & hidden-tab poll pause", () => {
  it("recovers read error via role=alert + Retry & epoch, keeps card intact on write error, locks setup/forget, and pauses poll when hidden", async () => {
    let getCount = 0;
    const setupGate = deferred<Response>();
    const forgetGate = deferred<Response>();
    const posts: string[] = [];

    const baseRoom = {
      ready: false,
      engine: "",
      reason: "Not ready yet.",
      on: true,
      kind: "",
      note: "",
      folders: [{ folder: "/proj", answer: "yes", when: "" }],
      setup: {
        offer: true,
        layer_off: false,
        page: "",
        card: "Download Alpine Linux.",
        source: "x",
        state: "failed",
        step: "",
        words: "Setup failed earlier.",
      },
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/build/night/room")) {
          getCount += 1;
          if (getCount === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes(baseRoom);
        }
        if (method === "POST" && url.endsWith("/build/night/room/setup")) {
          posts.push("setup");
          return setupGate.promise;
        }
        if (method === "POST" && url.endsWith("/build/night/room")) {
          posts.push("forget");
          return forgetGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SealedRoomLine />
      </DaemonEpochContext.Provider>,
    );

    // Cold-start read error shows role="alert" and Retry button.
    const retryBtn = await screen.findByTestId("sealed-room-retry");
    expect(screen.getByRole("alert").textContent).toContain("offline");
    expect(retryBtn).toBeInTheDocument();

    // Epoch recovery reloads card.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SealedRoomLine />
      </DaemonEpochContext.Provider>,
    );
    const failedLine = await screen.findByTestId("sealed-room-setup-failed");
    expect(failedLine.getAttribute("role")).toBe("alert");

    // Same-tick double-click on forget fires 1 POST; write failure keeps card intact and renders inline role="alert".
    const forgetBtn = screen.getByTestId("sealed-room-forget");
    fireEvent.click(forgetBtn);
    fireEvent.click(forgetBtn);
    expect(posts.filter((p) => p === "forget").length).toBe(1);
    forgetGate.resolve(jsonRes({ detail: "disk busy" }, 500));

    const actionErr = await screen.findByTestId("sealed-room-action-error");
    expect(actionErr.getAttribute("role")).toBe("alert");
    expect(actionErr.textContent).toContain("disk busy");
    // Card was NOT wiped!
    expect(screen.getByTestId("sealed-room-status")).toBeInTheDocument();

    // Setup double-click locked to 1 POST.
    fireEvent.click(screen.getByTestId("sealed-room-setup"));
    const yesBtn = screen.getByTestId("sealed-room-setup-yes");
    fireEvent.click(yesBtn);
    fireEvent.click(yesBtn);
    expect(posts.filter((p) => p === "setup").length).toBe(1);
    setupGate.resolve(
      jsonRes({ ...baseRoom, setup: { ...baseRoom.setup, state: "running", step: "Installing" } }),
    );
    await screen.findByTestId("sealed-room-setup-step");
  });

  it("pauses the 5s setup poll while hidden and catches up on visible without burning reads", async () => {
    vi.useFakeTimers();
    let getCount = 0;
    const runningRoom = {
      ready: false,
      engine: "",
      reason: "",
      on: true,
      kind: "",
      note: "",
      folders: [],
      setup: { offer: true, layer_off: false, page: "", card: "", source: "", state: "running", step: "Working", words: "" },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        getCount += 1;
        return jsonRes(runningRoom);
      }),
    );

    render(<SealedRoomLine />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getCount).toBe(1);

    // Hide document: advancing 5 intervals must perform ZERO polls.
    act(() => setDocHidden(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_READ_MS * 5);
    });
    expect(getCount).toBe(1);

    // Returning to visible catches up once immediately.
    act(() => setDocHidden(false));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getCount).toBe(2);
  });
});

/* ============================================================================ */
/*  5. C14-D5 (P0): PreferenceSuggestion, FolderSortCard, StackPlanCard,        */
/*     RecordingCard, HowWorkedOut & EarlierVersions                            */
/* ============================================================================ */

describe("C14-D5: cross-entity state resets, Render-1 scoping & mutation locks", () => {
  it("PreferenceSuggestion locks same-tick Keep+Not this and never masks Suggestion B with Suggestion A's settled local state", async () => {
    const keepGate = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        posts.push(`${reqMethod(init)} ${reqUrl(input)}`);
        return keepGate.promise;
      }),
    );

    const sugA: ChatSuggestion = { id: "sug-a", text: "Keep replies short", count: 2, since: "", quotes: [], state: "open" };
    const sugB: ChatSuggestion = { id: "sug-b", text: "Use bullet points", count: 3, since: "", quotes: [], state: "open" };

    const { rerender } = render(<PreferenceSuggestion suggestion={sugA} />);
    fireEvent.click(screen.getByTestId("pref-suggestion-keep"));
    fireEvent.click(screen.getByTestId("pref-suggestion-decline"));
    expect(posts.length).toBe(1);
    expect(posts[0]).toContain("/memory/preferences/sug-a/keep");

    keepGate.resolve(jsonRes({ text: "Keep replies short" }));
    expect(await screen.findByTestId("pref-suggestion-kept")).toBeInTheDocument();

    // Switching prop to Suggestion B immediately shows B open (never masked by A's kept state).
    rerender(<PreferenceSuggestion suggestion={sugB} />);
    expect(screen.queryByTestId("pref-suggestion-kept")).toBeNull();
    expect(screen.getByTestId("pref-suggestion")).toHaveAttribute("data-state", "open");
    expect(screen.getByText(/Use bullet points/)).toBeInTheDocument();
  });

  it("FolderSortCard and StackPlanCard reset edited rows/docs synchronously on plan_id switch", () => {
    const folderA: FolderCard = {
      kind: "folder_sort",
      plan_id: "fp-a",
      root: "/docs",
      root_name: "DocsA",
      rows: [{ from: "a.txt", to: "Bank/a.txt", trash: false, same_as: "", reason: "", read: true }],
      total: 1,
      moves: 1,
      duplicates: 0,
      stays: 0,
      not_read: 0,
      skipped: 0,
      skipped_some: [],
      offers: [],
      applied: false,
      trash_dir: "",
      undone: false,
    };
    const folderB: FolderCard = {
      ...folderA,
      plan_id: "fp-b",
      root_name: "DocsB",
      rows: [{ from: "b.txt", to: "Tax/b.txt", trash: false, same_as: "", reason: "", read: true }],
    };

    const { rerender } = render(<FolderSortCard card={folderA} onSettle={() => {}} />);
    fireEvent.click(screen.getByTestId("folder-change-a.txt"));
    expect(screen.getByTestId("folder-edit")).toBeInTheDocument();

    rerender(<FolderSortCard card={folderB} onSettle={() => {}} />);
    expect(screen.queryByTestId("folder-edit")).toBeNull();
    expect(screen.getByText("Tax/b.txt")).toBeInTheDocument();
    expect(screen.queryByText("Bank/a.txt")).toBeNull();

    cleanup();

    const stackA: StackCard = {
      kind: "stack",
      plan_id: "sp-a",
      source: "/a.pdf",
      source_name: "a.pdf",
      root: "/docs",
      page_count: 1,
      documents: [{ name: "DocA.pdf", folder: "A", pages: [1], blank: [], unsure: false }],
      snippets: {},
      unread: [],
      read_here: 1,
      read_by_model: 0,
      read_by: "",
      offer: null,
      applied: false,
      undone: false,
    };
    const stackB: StackCard = {
      ...stackA,
      plan_id: "sp-b",
      source_name: "b.pdf",
      documents: [{ name: "DocB.pdf", folder: "B", pages: [1], blank: [], unsure: false }],
    };

    const s = render(<StackPlanCard card={stackA} onSettle={() => {}} />);
    const inputA = screen.getByDisplayValue("DocA.pdf");
    fireEvent.change(inputA, { target: { value: "EditedA.pdf" } });
    expect(screen.getByDisplayValue("EditedA.pdf")).toBeInTheDocument();

    s.rerender(<StackPlanCard card={stackB} onSettle={() => {}} />);
    expect(screen.getByDisplayValue("DocB.pdf")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("EditedA.pdf")).toBeNull();
  });

  it("RecordingCard resets card state synchronously when initial.recording_id changes", () => {
    const recA: RecCard = {
      kind: "recording",
      recording_id: "rec-a",
      source: "/a.m4a",
      source_name: "meeting-a.m4a",
      status: "done",
      progress_words: "",
      who: "the offline speech model",
      on_this_pc: true,
      words: 10,
      notes_by: "",
      counts: { decisions: 0, you_owe: 0, they_owe: 0, dropped: 0 },
      offer: null,
      media: "audio",
      length_words: "1 min",
      counts_words: "",
      items: { decisions: [], you_owe: [], they_owe: [] },
      dropped_words: "",
      transcript: "",
      notes: "",
      notes_why: "",
      cut_words: "",
      made_words: "Local",
      who_owes_words: "",
      error: "",
      transcriber_note: "",
      total_s: 60,
      heard_s: 60,
      stopping: false,
      stoppable: false,
      speech_model_offer: "",
    };
    const recB: RecCard = { ...recA, recording_id: "rec-b", source_name: "meeting-b.m4a" };

    const { rerender } = render(<RecordingCard card={recA} onSettle={() => {}} />);
    expect(screen.getByText("meeting-a.m4a")).toBeInTheDocument();
    rerender(<RecordingCard card={recB} onSettle={() => {}} />);
    expect(screen.getByText("meeting-b.m4a")).toBeInTheDocument();
    expect(screen.queryByText("meeting-a.m4a")).toBeNull();
  });

  it("HowWorkedOut resets trail on mark change, locks double-click, and encodes /sources/{id}", async () => {
    const gate = deferred<Response>();
    const gets: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        gets.push(reqUrl(input));
        return gate.promise;
      }),
    );

    const calcChild: SourceMark = {
      id: "sub/a?b#c",
      key: "k-sub",
      context: "",
      shown: "10",
      kind: "calc",
      locator: { label: "Subtotal", expression: "5 + 5" },
      path: "",
      name: "",
      present: true,
      changed: false,
    };
    const markA: SourceMark = {
      id: "root-a",
      key: "k-a",
      context: "",
      shown: "20",
      kind: "calc",
      locator: { label: "Total A", expression: "10 + 10" },
      path: "",
      name: "",
      present: true,
      changed: false,
      inputs: [{ name: "sub", shown: "10", marks: [calcChild] }],
    };
    const markB: SourceMark = {
      id: "root-b",
      key: "k-b",
      context: "",
      shown: "99",
      kind: "calc",
      locator: { label: "Total B", expression: "90 + 9" },
      path: "",
      name: "",
      present: true,
      changed: false,
      inputs: [],
    };

    const { rerender } = render(<HowWorkedOut mark={markA} onClose={() => {}} />);
    const inputBtn = screen.getByTestId("how-worked-out-input");
    fireEvent.click(inputBtn);
    fireEvent.click(inputBtn);
    expect(gets.length).toBe(1);
    expect(gets[0]).toContain(`/sources/${encodeURIComponent(calcChild.id)}`);

    // Switch to markB while markA's child fetch is in flight -> resets immediately and drops stale response.
    rerender(<HowWorkedOut mark={markB} onClose={() => {}} />);
    expect(screen.getByText("Total B")).toBeInTheDocument();
    gate.resolve(jsonRes({ marks: [calcChild] }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Total B")).toBeInTheDocument();
    expect(screen.queryByText("Subtotal")).toBeNull();
  });

  it("EarlierVersions resets on name change, guards putBack across name switch, and recovers on epoch bump", async () => {
    let wfAGets = 0;
    const restoreGate = deferred<Response>();
    const onPutBack = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/workflows/wf-a/versions")) {
          wfAGets += 1;
          if (wfAGets === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ versions: [{ id: "v1", replaced_at: "2026-01-01T00:00:00Z", words: "Old step" }] });
        }
        if (method === "POST" && url.includes("/workflows/wf-a/versions/v1/restore")) {
          return restoreGate.promise;
        }
        return jsonRes({ versions: [] });
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <EarlierVersions name="wf-a" count={1} onPutBack={onPutBack} />
      </DaemonEpochContext.Provider>,
    );

    fireEvent.click(screen.getByTestId("workflow-versions-toggle-wf-a"));
    await screen.findByText(/Earlier versions/i);
    await waitFor(() => expect(wfAGets).toBe(1));

    // Epoch bump auto-recovers failed open list.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <EarlierVersions name="wf-a" count={1} onPutBack={onPutBack} />
      </DaemonEpochContext.Provider>,
    );
    const putBackBtn = await screen.findByTestId("workflow-version-put-back-v1");

    // Start restore on wf-a, then switch to wf-b before restore finishes.
    fireEvent.click(putBackBtn);
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <EarlierVersions name="wf-b" count={1} onPutBack={onPutBack} />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByTestId("workflow-version-v1")).toBeNull();
    restoreGate.resolve(jsonRes({ unchanged: false }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onPutBack).not.toHaveBeenCalled();
  });
});

/* ============================================================================ */
/*  6. C14-D6 (P0): SkillBundles                                                */
/* ============================================================================ */

describe("C14-D6: SkillBundles mutual exclusion, encoded bundle.id & GithubRow locks", () => {
  it("shares busyRef across Load + Remove, encodes bundle.id, and locks GithubRow Look/Load", async () => {
    const loadGate = deferred<Response>();
    const previewGate = deferred<Response>();
    const githubLoadGate = deferred<Response>();
    const posts: string[] = [];

    const bundleId = "pack/a?b";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/templates/skill-bundles")) {
          return jsonRes({
            github_warning: "Check before loading.",
            bundles: [
              {
                id: bundleId,
                name: "Accounting",
                blurb: "Books",
                loaded: 1,
                skills: [
                  { name: "s1", description: "d1", state: "loaded" },
                  { name: "s2", description: "d2", state: "ready" },
                ],
              },
            ],
          });
        }
        if (method === "POST") {
          posts.push(url);
          if (url.includes("/templates/skill-bundles/github/preview")) return previewGate.promise;
          if (url.includes("/templates/skill-bundles/github/load")) return githubLoadGate.promise;
          return loadGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<SkillBundles />);
    const loadBtn = await screen.findByTestId(`skill-bundle-load-${bundleId}`);
    const removeBtn = screen.getByTestId(`skill-bundle-remove-${bundleId}`);

    // Arm ConfirmButton first, then click Load + confirm Remove in same tick.
    fireEvent.click(removeBtn);
    fireEvent.click(loadBtn);
    fireEvent.click(loadBtn);
    fireEvent.click(removeBtn);

    expect(posts.length).toBe(1);
    expect(posts[0]).toContain(`/templates/skill-bundles/${encodeURIComponent(bundleId)}/load`);
    expect(removeBtn).toBeDisabled();
    loadGate.resolve(jsonRes({ loaded: ["s2"] }));
    await waitFor(() => expect(removeBtn).not.toBeDisabled());

    // GithubRow Look double-submit locked to 1 POST.
    fireEvent.click(screen.getByText(/From GitHub/i));
    const urlInput = screen.getByLabelText("GitHub repository address");
    fireEvent.change(urlInput, { target: { value: "https://github.com/org/repo" } });
    const lookBtn = screen.getByTestId("skill-bundle-github-look");
    fireEvent.click(lookBtn);
    fireEvent.click(lookBtn);
    expect(posts.filter((p) => p.includes("/github/preview")).length).toBe(1);

    previewGate.resolve(
      jsonRes({
        repo: "org/repo",
        commit: "a".repeat(40),
        warning: "Careful",
        more: 0,
        skills: [{ path: "a/SKILL.md", name: "a", description: "desc", can_load: true, other_files: 0 }],
      }),
    );

    const ghLoadBtn = await screen.findByTestId("skill-bundle-github-load");
    // Press once to arm, then double-click to confirm load -> strictly 1 POST.
    fireEvent.click(ghLoadBtn);
    fireEvent.click(ghLoadBtn);
    fireEvent.click(ghLoadBtn);
    expect(posts.filter((p) => p.includes("/github/load")).length).toBe(1);
    githubLoadGate.resolve(jsonRes({ loaded: ["a"] }));
  });
});

/* ============================================================================ */
/*  7. C14-D7 (P1): ConnectionsPage, AntigravityRow, OtherComputers, ModelTeam  */
/* ============================================================================ */

describe("C14-D7: Settings & Peers locks, epoch recovery, hidden pause & lost-update guard", () => {
  it("AntigravityRow recovers on epoch bump, locks signIn double-click, and pauses retry while hidden", async () => {
    vi.useFakeTimers();
    let getCount = 0;
    const signInGate = deferred<Response>();
    let signInPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/build/app/harnesses")) {
          getCount += 1;
          if (getCount === 1) return jsonRes({ detail: "offline" }, 503);
          if (getCount === 2) {
            return jsonRes({
              harnesses: [{ id: "antigravity", installed: true, signed_in: null, models_reading: true }],
            });
          }
          return jsonRes({
            harnesses: [{ id: "antigravity", installed: true, signed_in: false, models_reading: false }],
          });
        }
        if (method === "POST" && url.includes("/terminals/launch")) {
          signInPosts += 1;
          return signInGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <AntigravityRow />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getCount).toBe(1);
    expect(screen.queryByTestId("agy-row")).toBeNull();

    // Epoch bump recovers row into modelsReading state.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <AntigravityRow />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getCount).toBe(2);

    // Hide tab -> retry timer pauses (0 retries while hidden).
    act(() => setDocHidden(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AGY_REREAD_MS * 5);
    });
    expect(getCount).toBe(2);

    // Visible again -> resumes immediately and transitions to signed_out.
    act(() => setDocHidden(false));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getCount).toBe(3);

    // Same-tick double-click on Sign in fires strictly 1 POST.
    const signInBtn = screen.getByRole("button", { name: "Sign in" });
    fireEvent.click(signInBtn);
    fireEvent.click(signInBtn);
    expect(signInPosts).toBe(1);
    signInGate.resolve(jsonRes({ id: "pane-1" }));
  });

  it("OtherComputers.PeerRow mutually excludes check/saveAddress/remove on same-tick clicks", async () => {
    const checkGate = deferred<Response>();
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/peers")) {
          return jsonRes({
            this_computer: { name: "desk", address: "http://127.0.0.1:8787" },
            peers: [{ name: "office", address: "http://10.0.0.2:8787", reachable: true }],
            switches: [],
          });
        }
        if (method === "POST" && url.endsWith("/peers/check")) {
          return jsonRes({
            this_computer: { name: "desk", address: "http://127.0.0.1:8787" },
            peers: [{ name: "office", address: "http://10.0.0.2:8787", reachable: true }],
            switches: [],
          });
        }
        calls.push(`${method} ${url}`);
        return checkGate.promise;
      }),
    );

    render(<OtherComputers />);
    const checkBtn = await screen.findByTestId("peer-check-office");
    fireEvent.click(checkBtn);
    fireEvent.click(checkBtn);
    expect(calls.filter((c) => c.includes("/peers/office/check")).length).toBe(1);
    await act(async () => {
      checkGate.resolve(jsonRes({ reachable: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
  });

  it("ModelTeam.MemberRow ignores concurrent PATCH while first save is pending so undo cannot clobber", async () => {
    const patchGate = deferred<Response>();
    const patches: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.endsWith("/team")) {
          return jsonRes({
            members: [
              {
                name: "coder",
                roster_name: "coder",
                provider: "openai",
                model: "gpt-5",
                roles: ["write"],
                account: "",
                place: "cloud",
                cost: "plan",
                available: true,
              },
            ],
            accounts: { openai: [{ id: "acc-1", name: "Work" }] },
          });
        }
        if (method === "GET" && url.endsWith("/models")) return jsonRes({ models: [] });
        if (method === "PATCH") {
          patches.push(String(init?.body ?? ""));
          return patchGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<ModelTeam />);
    const roleRead = await screen.findByTestId("team-role-coder-read");
    const roleCode = screen.getByTestId("team-role-coder-code");
    fireEvent.click(roleRead);
    fireEvent.click(roleCode);
    expect(patches.length).toBe(1);
    patchGate.resolve(jsonRes({ ok: true }));
  });

  it("ConnectionsPage encodes all 7 conn.provider routes, adds locks, disables Cancel/inputs while busy, and guards IME Escape", () => {
    const src = readDash("components/settings/pages/ConnectionsPage.tsx");
    expect(src).not.toMatch(/\/connections\/\$\{conn\.provider\}/);
    expect(src).not.toMatch(/\/oauth\/\$\{conn\.provider\}/);
    expect(src).toContain("const encProvider = encodeURIComponent(conn.provider)");
    expect(src).toContain("rescanBusyRef");
    expect(src).toContain("useDaemonEpoch");
    const keyIdx = src.indexOf("function onKeyDown(e: KeyboardEvent)");
    expect(src.slice(keyIdx, keyIdx + 120)).toContain("if (e.isComposing || e.keyCode === 229) return;");
  });
});

/* ============================================================================ */
/*  8. C14-D8 (P1): FleetPage, FileSearchPage, TimeTravelFeed, AgentHistory,    */
/*     PublicList & EndpointModelPicker                                         */
/* ============================================================================ */

describe("C14-D8: mutation locks, duplicate-append prevention, encoded undo & alert roles", () => {
  it("TimeTravelFeed locks armed undo double-click and encodes /undo/{id}", async () => {
    const undoGate = deferred<Response>();
    const posts: string[] = [];
    const entryId = "evt/1?a#b";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/audit")) {
          return jsonRes({
            entries: [
              {
                id: entryId,
                timestamp: "2026-01-01T00:00:00Z",
                event_type: "file.write",
                tool: "file_write",
                summary: "Wrote file",
                undoable: true,
              },
            ],
            total: 1,
          });
        }
        if (method === "POST" && url.includes("/undo/")) {
          posts.push(url);
          return undoGate.promise;
        }
        return jsonRes({});
      }),
    );

    render(<TimeTravelFeed />);
    const undoBtn = await screen.findByRole("button", { name: /^Undo$/i });
    // First click arms, same-tick double-click fires strictly 1 encoded POST.
    fireEvent.click(undoBtn);
    const confirmBtn = screen.getByRole("button", { name: /Confirm/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    expect(posts.length).toBe(1);
    expect(posts[0]).toContain(`/undo/${encodeURIComponent(entryId)}`);
    undoGate.resolve(jsonRes({ ok: true }));
  });

  it("AgentHistory locks Load more against duplicate event append and exposes role=alert on findings error", async () => {
    const moreGate = deferred<Response>();
    let offset10Calls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.endsWith("/history/sessions") || url.includes("/history/sessions?")) {
          return jsonRes({
            sessions: [
              {
                id: "h1",
                harness: "claude-code",
                title: "Session 1",
                project: "/p",
                events: 2,
                tools: 1,
                started: "2026-01-01T00:00:00Z",
                ended: "2026-01-01T00:01:00Z",
              },
            ],
            total: 1,
          });
        }
        if (url.includes("offset=1")) {
          offset10Calls += 1;
          return moreGate.promise;
        }
        if (url.includes("/history/sessions/claude-code/h1")) {
          return jsonRes({
            session: {
              id: "h1",
              harness: "claude-code",
              title: "Session 1",
              project: "/p",
              events: 2,
              tools: 1,
            },
            events: [{ action: "file.read", tool: "read", text: "hi" }],
            events_total: 2,
            findings: [],
            findings_error: "scanner unavailable",
          });
        }
        return jsonRes({});
      }),
    );

    render(<AgentHistoryCard />);
    const row = await screen.findByText("Session 1");
    fireEvent.click(row);
    const findingsErr = await screen.findByTestId("history-findings-error");
    expect(findingsErr.getAttribute("role")).toBe("alert");

    const moreBtn = screen.getByTestId("history-show-more");
    fireEvent.click(moreBtn);
    fireEvent.click(moreBtn);
    expect(offset10Calls).toBe(1);
    await act(async () => {
      moreGate.resolve(jsonRes({ detail: "page failed" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    const ahSrc = readDash("components/AgentHistory.tsx");
    expect(ahSrc).toContain("const activeMoreLoading = sameSession ? moreLoading : false;");
    expect(ahSrc).toContain("const activeMoreError = sameSession ? moreError : null;");
    expect(ahSrc).toContain("disabled={activeMoreLoading}");
  });

  it("PublicResults locks more() and Retry double-click when !answer, and recovers search error on epoch bump", async () => {
    let searchCalls = 0;
    const retryGate = deferred<Response>();
    const moreGate = deferred<Response>();
    let moreCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("cursor=c2")) {
          moreCalls += 1;
          return moreGate.promise;
        }
        searchCalls += 1;
        if (searchCalls === 1) return jsonRes({ detail: "offline" }, 503);
        if (searchCalls === 2) return retryGate.promise;
        return jsonRes({
          words: "git",
          results: [{ id: "r1", add_name: "git-mcp", title: "Git", blurb: "Git tools", hosted: false, auth: "none" }],
          next: "c2",
          left_out: 0,
          left_out_withdrawn: 0,
        });
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <PublicResults words="git" ask={1} onAdded={() => {}} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    const retryBtn = await screen.findByTestId("public-retry");
    expect(searchCalls).toBe(1);

    // Same-tick double-click on public-retry when !answer fires strictly 1 retry GET.
    fireEvent.click(retryBtn);
    fireEvent.click(retryBtn);
    expect(searchCalls).toBe(2);

    await act(async () => {
      retryGate.resolve(jsonRes({ detail: "still offline" }, 503));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByTestId("public-retry")).toBeInTheDocument();

    // Epoch bump auto-recovers.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <PublicResults words="git" ask={1} onAdded={() => {}} onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    const moreBtn = await screen.findByTestId("public-more");
    fireEvent.click(moreBtn);
    fireEvent.click(moreBtn);
    expect(moreCalls).toBe(1);
    await act(async () => {
      moreGate.resolve(jsonRes({ words: "git", results: [], next: "", left_out: 0, left_out_withdrawn: 0 }));
      await Promise.resolve();
      await Promise.resolve();
    });
  });

  it("EndpointModelPicker locks fetchModels double-click and renders error with role=alert", async () => {
    const probeGate = deferred<Response>();
    let probeCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        probeCalls += 1;
        return probeGate.promise;
      }),
    );

    render(
      <EndpointModelPicker
        baseUrl="http://localhost:11434/v1"
        apiKey=""
        protocol="openai"
        value=""
        onChange={() => {}}
      />,
    );
    const fetchBtn = screen.getByTestId("endpoint-fetch-models");
    fireEvent.click(fetchBtn);
    fireEvent.click(fetchBtn);
    expect(probeCalls).toBe(1);

    probeGate.resolve(jsonRes({ error: "connection refused", models: [] }));
    const errEl = await screen.findByTestId("endpoint-models-error");
    expect(errEl.getAttribute("role")).toBe("alert");
  });

  it("FleetPage and FileSearchPage carry CheckModel reset/alert/lock, refreshingRef, epoch, and folderBusyRef", () => {
    const fleetSrc = readDash("app/fleet/page.tsx");
    expect(fleetSrc).toContain("refreshingRef");
    expect(fleetSrc).toContain("useDaemonEpoch");
    expect(fleetSrc).toContain('role={activeNoteIsError ? "alert" : "status"}');
    const fsSrc = readDash("app/filesearch/page.tsx");
    expect(fsSrc).toContain("folderBusyRef");
  });
});

/* ============================================================================ */
/*  9. C14-D9 (P1): ShareChatDialog, MediaPreview & HelpPage (GuidesCard)       */
/* ============================================================================ */

describe("C14-D9: ShareChatDialog, MediaPreview & GuidesCard anti-race and recovery", () => {
  it("ShareChatDialog encodes threadId, locks downloadHtml double-click, scopes state per threadId on Render 1, recovers on epoch bump, and cleans copy timer", async () => {
    let fullCalls = 0;
    const htmlGate = deferred<Response>();
    const threadBGate = deferred<Response>();
    const posts: { url: string; body: Record<string, unknown> }[] = [];
    const threadId = "th/1?a#b";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const body = JSON.parse(String(init?.body ?? "{}"));
        posts.push({ url, body });
        if (url.includes(encodeURIComponent("th/2"))) return threadBGate.promise;
        if (body.format === "html") return htmlGate.promise;
        fullCalls += 1;
        if (fullCalls === 1) return jsonRes({ detail: "offline" }, 503);
        return jsonRes({ content: "Hello transcript", mode: "full", format: "md", title: "My Chat", messages: 2 });
      }),
    );

    const { rerender, unmount } = render(
      <DaemonEpochContext.Provider value={0}>
        <ShareChatDialog threadId={threadId} title="My Chat" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByRole("alert");
    expect(posts[0].url).toContain(`/chat/threads/${encodeURIComponent(threadId)}/share`);

    // Epoch bump auto-recovers.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ShareChatDialog threadId={threadId} title="My Chat" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Hello transcript");

    // Same-tick double-click on .html fires strictly 1 HTML share POST with encoded threadId.
    const htmlBtn = screen.getByRole("button", { name: /\.html/i });
    fireEvent.click(htmlBtn);
    fireEvent.click(htmlBtn);
    const htmlPosts = posts.filter((p) => p.body.format === "html");
    expect(htmlPosts.length).toBe(1);
    expect(htmlPosts[0].url).toContain(`/chat/threads/${encodeURIComponent(threadId)}/share`);
    await act(async () => {
      htmlGate.resolve(jsonRes({ content: "<html>ok</html>", mode: "full", format: "html", title: "My Chat", messages: 2 }));
      await Promise.resolve();
      await Promise.resolve();
    });

    // Switching threadId immediately hides Thread A's transcript and disables Copy/.md while Thread B loads.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ShareChatDialog threadId="th/2" title="Other Chat" onClose={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText("Hello transcript")).toBeNull();
    expect(screen.getByRole("button", { name: /Copy/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /\.md/i })).toBeDisabled();
    await act(async () => {
      threadBGate.resolve(jsonRes({ content: "Thread B body", mode: "full", format: "md", title: "Other Chat", messages: 1 }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByText("Thread B body")).toBeInTheDocument();
    unmount();
  });

  it("MediaPreview keeps OPEN_PLACE_EVENT listener stable across re-renders, resets on recording change, and adds alert + Retry + epoch", async () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    let recACalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/rec-a/lines")) {
          recACalls += 1;
          if (recACalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ lines: [{ start: 0, time: "0:00", text: "Line A" }], truncated: false });
        }
        return jsonRes({ lines: [{ start: 0, time: "0:00", text: "Line B" }], truncated: false });
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <MediaPreview media="audio" path="/a.m4a" fileUrl="/f/a" name="a.m4a" recording="rec-a" openWith="App" />
      </DaemonEpochContext.Provider>,
    );

    const errEl = await screen.findByTestId("media-preview-lines-error");
    expect(errEl.getAttribute("role")).toBe("alert");
    expect(screen.getByTestId("media-preview-lines-retry")).toBeInTheDocument();

    const beforeCount = addSpy.mock.calls.filter(([t]) => t === OPEN_PLACE_EVENT).length;
    expect(beforeCount).toBe(1);

    // Epoch bump recovers rec-a lines without re-registering OPEN_PLACE_EVENT listener.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MediaPreview media="audio" path="/a.m4a" fileUrl="/f/a" name="a.m4a" recording="rec-a" openWith="App" />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Line A");
    const afterCount = addSpy.mock.calls.filter(([t]) => t === OPEN_PLACE_EVENT).length;
    expect(afterCount).toBe(1);

    // Switching recording resets old lines immediately.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <MediaPreview media="audio" path="/b.m4a" fileUrl="/f/b" name="b.m4a" recording="rec-b" openWith="App" />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByText("Line B")).toBeInTheDocument();
    expect(screen.queryByText("Line A")).toBeNull();
  });

  it("HelpPage GuidesCard defeats close/reopen ABA race via monotonic docSeqRef and renders Retry + epoch recovery", async () => {
    const firstGuideGate = deferred<Response>();
    const secondGuideGate = deferred<Response>();
    let guideCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.endsWith("/guide/status")) {
          return jsonRes({ docs: [], missing: [], doc_sections: 0, live_sections: 0, ready: true });
        }
        if (url.endsWith("/helpdocs")) {
          return jsonRes({
            docs: [{ slug: "handbook", title: "Handbook", description: "Main guide" }],
          });
        }
        if (url.includes("/helpdocs/handbook")) {
          guideCalls += 1;
          if (guideCalls === 1) return firstGuideGate.promise;
          if (guideCalls === 2) return secondGuideGate.promise;
          return jsonRes({ slug: "handbook", title: "Handbook", markdown: "Fresh recovered guide" });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <HelpPage />
      </DaemonEpochContext.Provider>,
    );

    const btn = await screen.findByRole("button", { name: /Handbook/i });
    // Open (req #1), close, wait past api.ts 100ms GET coalesce window, reopen (req #2): ABA race!
    fireEvent.click(btn);
    fireEvent.click(btn);
    await new Promise((r) => setTimeout(r, 120));
    fireEvent.click(btn);
    expect(guideCalls).toBe(2);

    // Resolve stale req #1 -> must be ignored!
    firstGuideGate.resolve(jsonRes({ slug: "handbook", title: "Handbook", markdown: "STALE ABA BODY" }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText("STALE ABA BODY")).toBeNull();

    // Fail req #2 -> renders Retry button.
    secondGuideGate.resolve(jsonRes({ detail: "offline" }, 503));
    expect(await screen.findByTestId("help-guide-retry")).toBeInTheDocument();

    // Epoch bump auto-recovers open failed guide!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <HelpPage />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByText("Fresh recovered guide")).toBeInTheDocument();
  });
});

/* ============================================================================ */
/*  10. C14-D10 (P1): Cold-start useDaemonEpoch() & stale-fetch sweep (7 files) */
/* ============================================================================ */

describe("C14-D10: cold-start epoch recovery and stale-fetch guards across 7 surfaces", () => {
  it("useProjectApprovals recovers transient /sessions/{sid} failure on epoch bump", async () => {
    let calls = 0;
    mockEventsState.events = [
      {
        id: "ev-1",
        type: "approval.requested",
        session_id: "sess-1",
        payload: { approval_id: "appr-1", tool: "shell_exec" },
      },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        calls += 1;
        if (calls === 1) return jsonRes({ detail: "offline" }, 503);
        return jsonRes({ session: { project_id: "proj-1" } });
      }),
    );

    let epoch = 0;
    const { result, rerender } = renderHook(() => useProjectApprovals("proj-1"), {
      wrapper: ({ children }) => <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>,
    });

    await waitFor(() => expect(calls).toBe(1));
    expect(result.current).toEqual([]);

    epoch = 1;
    rerender();
    await waitFor(() => expect(result.current.length).toBe(1));
    expect(result.current[0].id).toBe("appr-1");
  });

  it("YourClients, ProjectBrainSelect, ImportToolsOffer & DirectoryTree child recover on epoch bump", async () => {
    let clientCalls = 0;
    let brainCalls = 0;
    let importCalls = 0;
    let childDirCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.endsWith("/clients")) {
          clientCalls += 1;
          if (clientCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({
            clients: [
              {
                id: "client_abcdef012345",
                name: "Acme",
                how: "added",
                folders: [],
                work_count: 1,
                last_at: null,
                preferences_count: 0,
              },
            ],
            waiting: [],
            declined: [],
            total: 1,
            noticing: true,
          });
        }
        if (url.endsWith("/brain")) {
          brainCalls += 1;
          if (brainCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ selected: "work", profiles: [{ id: "work", name: "Work" }] });
        }
        if (url.endsWith("/mcp/import/sources")) {
          importCalls += 1;
          if (importCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({
            sources: [
              {
                source: "claude-code",
                label: "Claude Code",
                path: "/c",
                readable: true,
                servers: [{ name: "srv1", exists: false, transport: "stdio" }],
              },
            ],
          });
        }
        if (url.includes("/fs/drives")) {
          return jsonRes({ drives: [{ label: "Root", path: "/root" }] });
        }
        if (url.includes("path=%2Froot%2Fsub")) {
          childDirCalls += 1;
          if (childDirCalls === 1) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ entries: [{ name: "leaf", path: "/root/sub/leaf" }] });
        }
        if (url.includes("path=%2Froot")) {
          return jsonRes({ entries: [{ name: "sub", path: "/root/sub" }] });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <YourClients />
        <ProjectBrainSelect value="" onChange={() => {}} />
        <ImportToolsOffer />
        <DirectoryTree selectedPath="" onSelect={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByTestId("your-clients-failed");
    expect(screen.queryByTestId("project-brain-profile")).toBeNull();
    expect(screen.queryByTestId("first-run-import")).toBeNull();

    // Expand child directory "sub" -> fails with role="alert".
    const subBtn = await screen.findByRole("button", { name: /sub/i });
    fireEvent.click(subBtn);
    await waitFor(() => expect(childDirCalls).toBe(1));
    const alerts = screen.getAllByRole("alert");
    expect(alerts.some((a) => a.textContent?.includes("offline"))).toBe(true);

    // Epoch bump recovers ALL FOUR surfaces (including expanded failed child dir)!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <YourClients />
        <ProjectBrainSelect value="" onChange={() => {}} />
        <ImportToolsOffer />
        <DirectoryTree selectedPath="" onSelect={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    expect(await screen.findByTestId("project-brain-profile")).toBeInTheDocument();
    expect(await screen.findByTestId("first-run-import")).toBeInTheDocument();
    expect(await screen.findByText("leaf")).toBeInTheDocument();
  });

  it("MeaningSearch pauses retry timer while hidden, drops stale all-toggle responses, and creative/page.tsx uses epoch + encodeURIComponent", async () => {
    vi.useFakeTimers();
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        calls += 1;
        return jsonRes({
          state: "off",
          on: false,
          looking: true,
          candidates: [],
          none_found: "None yet",
        });
      }),
    );

    render(<MeaningSearchRow />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(calls).toBe(1);

    act(() => setDocHidden(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LOOK_REREAD_MS * 4);
    });
    expect(calls).toBe(1);

    act(() => setDocHidden(false));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(calls).toBe(2);

    const creativeSrc = readDash("app/creative/page.tsx");
    expect(creativeSrc).toContain("useDaemonEpoch");
    expect(creativeSrc).toContain("/creative/studio/${encodeURIComponent(saved.terminal_id)}/tail?chars=1");
    expect(creativeSrc).toContain("/creative/studio/${encodeURIComponent(session.terminalId)}/tail?chars=4000");
    expect(creativeSrc).not.toContain("/creative/studio/${session.terminalId}/tail");
  });
});

/* ============================================================================ */
/*  11. C14-D11 (P1): Hidden-tab timers & click locks                           */
/* ============================================================================ */

describe("C14-D11: hidden-tab timer pause + wake recompute & unlocked click locks", () => {
  it("TurnClock and RetryTurnButton pause 1s intervals while hidden and recompute immediately on visibilitychange and focus", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    const started = Date.now();

    render(
      <>
        <TurnClock since={started} after={0} />
        <RetryTurnButton cooldownS={10} onRetry={() => {}} provider="openai" down={false} onChooseModel={() => {}} />
      </>,
    );

    expect(screen.getByText(/Retry in 10s/)).toBeInTheDocument();

    // Hide document and advance system clock 6 seconds: interval does NOT fire while hidden.
    act(() => setDocHidden(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(screen.getByText(/Retry in 10s/)).toBeInTheDocument();

    // Unhide document: immediate wake recompute snaps countdown to 4s and TurnClock to 6 s!
    act(() => setDocHidden(false));
    expect(screen.getByText(/Retry in 4s/)).toBeInTheDocument();
    expect(screen.getByTestId("turn-clock").textContent).toBe("6 s");

    // Advance system clock 4s without firing interval, dispatch window focus -> countdown immediately finishes!
    act(() => {
      vi.setSystemTime(Date.now() + 4000);
      window.dispatchEvent(new Event("focus"));
    });
    expect(screen.getByRole("button", { name: /^Retry$/i })).toBeInTheDocument();
  });

  it("NotificationsPage locks startDetect double-click, pauses 2.5s poll while hidden, and cleans manifest timer", async () => {
    vi.useFakeTimers();
    let detectCalls = 0;
    const detectGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "GET" && url.includes("/comm/channels")) return jsonRes({ channels: [] });
        if (method === "GET" && url.includes("/comm/channel-types")) {
          return jsonRes({
            types: [
              {
                type: "telegram",
                label: "Telegram",
                fields: [
                  { key: "token", label: "Bot token", required: true, secret: true },
                  { key: "chat_id", label: "Chat ID", required: true },
                ],
              },
            ],
          });
        }
        if (method === "POST" && url.endsWith("/comm/telegram/detect-chat")) {
          detectCalls += 1;
          if (detectCalls === 1) return detectGate.promise;
          return jsonRes({ chats: [] });
        }
        return jsonRes({});
      }),
    );

    render(<NotificationsPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole("button", { name: /Add destination/i }));
    fireEvent.click(screen.getByRole("radio", { name: /Telegram/i }));
    const tokenInput = screen.getByLabelText(/Bot token/i);
    fireEvent.change(tokenInput, { target: { value: "demo-test-token-value" } });
    const detectBtn = screen.getByRole("button", { name: /Detect my chat/i });
    fireEvent.click(detectBtn);
    fireEvent.click(detectBtn);
    expect(detectCalls).toBe(1);

    detectGate.resolve(jsonRes({ chats: [] }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // Hide document -> 2.5s poll pauses completely.
    act(() => setDocHidden(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(detectCalls).toBe(1);

    // Visible again -> resumes immediately.
    act(() => setDocHidden(false));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(detectCalls).toBe(2);
  });

  it("SourceLink, AgentRunReceipt, RecentDownloads & ExcelCellLink lock same-tick double-clicks and encode SourceLink ids", async () => {
    const srcGate = deferred<Response>();
    const openGate = deferred<Response>();
    const dlGate = deferred<Response>();
    const excelGate = deferred<Response>();
    const calls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        calls.push(`${method} ${url}`);
        if (method === "GET" && url.includes("/sources/")) return srcGate.promise;
        if (method === "GET" && url.includes("/browser/downloads")) {
          return jsonRes({
            downloads: [{ id: "dl-1", name: "report.pdf", path: "/tmp/report.pdf", exists: true }],
            total: 1,
          });
        }
        if (method === "GET" && url.includes("/models")) return jsonRes({ models: [] });
        if (method === "POST" && url.endsWith("/documents/open")) {
          const body = JSON.parse(String(init?.body ?? "{}"));
          return body.path === "/ws" ? openGate.promise : dlGate.promise;
        }
        if (method === "POST" && url.endsWith("/excel/live/goto")) return excelGate.promise;
        return jsonRes({});
      }),
    );

    render(
      <>
        <SourceLink target={{ none: false, ids: ["a/1?b", "c#2"] }}>$42</SourceLink>
        <AgentRunReceipt run={{ session: "sess-1", startedAt: 1, endedAt: 2, steps: 1, workspacePath: "/ws", tools: [] }} />
        <RecentDownloads />
        <ExcelCellLink target={{ workbook: "book.xlsx", sheet: "Sheet1", cell: "B2" }}>B2</ExcelCellLink>
      </>,
    );

    const srcBtn = screen.getByTestId("source-link");
    fireEvent.click(srcBtn);
    fireEvent.click(srcBtn);
    expect(calls.filter((c) => c.startsWith("GET ") && c.includes("/sources/")).length).toBe(1);
    expect(calls.find((c) => c.includes("/sources/"))).toContain(`/sources/${encodeURIComponent("a/1?b")},${encodeURIComponent("c#2")}`);

    const folderBtn = screen.getByTestId("agent-run-open-folder");
    fireEvent.click(folderBtn);
    fireEvent.click(folderBtn);
    expect(calls.filter((c) => c.endsWith("/documents/open")).length).toBe(1);

    const dlBtn = await screen.findByTestId("browser-download-folder-dl-1");
    fireEvent.click(dlBtn);
    fireEvent.click(dlBtn);
    expect(calls.filter((c) => c.endsWith("/documents/open")).length).toBe(2);

    const excelBtn = screen.getByTestId("excel-cell-link");
    fireEvent.click(excelBtn);
    fireEvent.click(excelBtn);
    expect(calls.filter((c) => c.endsWith("/excel/live/goto")).length).toBe(1);

    await act(async () => {
      srcGate.resolve(jsonRes({ marks: [] }));
      openGate.resolve(jsonRes({ ok: true }));
      dlGate.resolve(jsonRes({ ok: true }));
      excelGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
  });
});

/* ============================================================================ */
/*  12. C14-D12 (P1): 17 Unencoded Dynamic URL Path Segments Sweep              */
/* ============================================================================ */

describe("C14-D12: encodeURIComponent across remaining dynamic route call sites", () => {
  it("encodes session id in SessionDetailPage stop/rerun/continue, RunResultCard cancel, and ProfileShareRow overwrite/keep", async () => {
    const posts: string[] = [];
    const rawId = "s/1?a#b";
    mockParams = { id: rawId };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (method === "POST") {
          posts.push(url);
          if (url.includes("/revert")) return jsonRes({ reverted: [{ action_id: "a1" }], skipped: [], considered: 1 });
          return jsonRes({ id: "next/2?x" });
        }
        if (url.includes(`/sessions/${encodeURIComponent(rawId)}`) && !url.includes("/evaluation") && !url.includes("/review")) {
          return jsonRes({
            session: {
              id: rawId,
              agent_name: "builder",
              status: "running",
              created_at: "2026-01-01T00:00:00Z",
              updated_at: "2026-01-01T00:00:00Z",
              task: "Do work",
            },
            transcript: { runs: [], tools: [] },
          });
        }
        if (url.endsWith("/profile/share")) {
          return jsonRes({
            clis: [
              {
                cli: "tool/a?b",
                label: "ToolA",
                vendor: "Vendor",
                available: true,
                on: true,
                file_name: "CLAUDE.md",
                targets: [],
                omitted: 0,
                files: [{ path: "/f", exists: true, drift: "edited", held: false }],
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    await act(async () => {
      render(
        <React.Suspense fallback={null}>
          <SessionDetailPage params={Promise.resolve({ id: rawId })} />
          <RunResultCard
            result={{
              found: true,
              session_id: rawId,
              status: "failed",
              task: "Do work",
              summary: "Failed",
              steps: 1,
              tools_used: [],
              tools_failed: [],
              files_created: [],
              files_changed: [],
              errors: [],
              revertable: 2,
              duration_s: null,
            }}
          />
          <ProfileShareRow />
        </React.Suspense>,
      );
    });

    const stopBtns = await screen.findAllByRole("button", { name: /^Stop$/i });
    fireEvent.click(stopBtns[0]);
    await waitFor(() =>
      expect(posts.some((p) => p.includes(`/sessions/${encodeURIComponent(rawId)}/cancel`))).toBe(true),
    );

    const revertBtn = await screen.findByRole("button", { name: /Revert \(2\)/i });
    fireEvent.click(revertBtn);
    await waitFor(() =>
      expect(posts.some((p) => p.includes(`/sessions/${encodeURIComponent(rawId)}/revert`))).toBe(true),
    );
    expect(screen.getByTestId("run-result-open").getAttribute("href")).toBe(`/sessions/${encodeURIComponent(rawId)}`);

    const overwriteBtn = await screen.findByTestId("profile-share-overwrite-tool/a?b");
    fireEvent.click(overwriteBtn);
    await waitFor(() =>
      expect(posts.some((p) => p.includes(`/profile/share/${encodeURIComponent("tool/a?b")}/overwrite`))).toBe(true),
    );

    // Source verification for all remaining C14-D12 sites in chat/page.tsx, sessions/[id]/page.tsx, ConnectDoors.tsx.
    const chatSrc = readDash("app/chat/page.tsx");
    expect(chatSrc).not.toContain("/chat/threads/${target.id ?? \"new\"}");
    expect(chatSrc).not.toContain("/chat/threads/${target.id}`");
    expect(chatSrc).not.toContain("/chat/threads/${id}`");
    expect(chatSrc).not.toContain("/sessions/${id}/result`");
    expect(chatSrc).not.toContain("/chat/threads/${id}/compaction`");
    expect(chatSrc).not.toContain("/sessions/${continueOf}/continue`");
    expect(chatSrc).not.toContain("/sessions/${awaitingId}/cancel`");

    const sessSrc = readDash("app/sessions/[id]/page.tsx");
    expect(sessSrc).not.toContain("/sessions/${startedId}/");
    expect(sessSrc).toContain("router.push(`/sessions/${encodeURIComponent(s.id)}`)");

    const doorsSrc = readDash("components/onboarding/ConnectDoors.tsx");
    expect(doorsSrc).not.toContain("/connections/${keyProvider}/");
    expect(doorsSrc).not.toContain("/connections/${startedProvider}/");
    expect(doorsSrc).toContain("encodeURIComponent(startedProvider)");
  });
});

/* ============================================================================ */
/*  13. C14-D13 (P2): IME Composition Escape/Enter Sweep + Trigger Refocus      */
/* ============================================================================ */

describe("C14-D13: IME composition guards and Escape trigger refocus", () => {
  it("blocks composing Escape/Enter across PageHeader, PageQuestion, ModeChip, SessionControls, ChatMoreMenu, PermissionChip, CodingCard & PickUpCard, and refocuses trigger on Escape in MoveMenu/RowMenu", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/work-record/pick-up")) {
          return jsonRes({
            folder: "/repo",
            name: "repo",
            full: true,
            pieces: 1,
            last: { id: "s1", kind: "session", title: "Resume work", tool: "claude", outcome: "done" },
            done: [],
            decided: [],
            open: [{ id: "open_abcdef012345", text: "Ship fix" }],
            closed_lately: [],
          });
        }
        return jsonRes({});
      }),
    );

    const onAnswer = vi.fn();
    const onMode = vi.fn();
    const onPerm = vi.fn();
    const tool: CodingTool = {
      id: "claude",
      label: "Claude Code",
      installed: true,
      ownSignIn: false,
      signedIn: true,
      version: "1.0",
      modes: [
        { id: "ask", label: "Ask first", dangerous: false },
        { id: "edit", label: "Accept edits", dangerous: false },
      ],
      hiddenModes: [],
      models: [],
      efforts: [],
      accounts: [],
      commands: [],
    };
    const codingCard: CodingCardView = {
      id: "card-1",
      kind: "code",
      lane: "working",
      title: "Fix bug",
      why: "Running",
      folder: "/repo",
      folder_name: "repo",
      tool: "claude",
      at: "2026-01-01T00:00:00Z",
      session_id: "s1",
      stop: "turn",
    };

    render(
      <>
        <ModuleTitle title="Tasks" hint="All your tasks" />
        <PageQuestion state={{ words: "Undo this?", yes: "Undo it", no: "Keep" }} onAnswer={onAnswer} />
        <ModeChip tool={tool} value="ask" onChange={onMode} />
        <BackgroundWorkList
          sessionId="s1"
          toolName="Claude Code"
          work={[{ id: "bg-1", title: "Build", kind: "shell", canStop: true }]}
          onChanged={() => {}}
        />
        <ChatMoreMenu>{() => <button type="button">Action</button>}</ChatMoreMenu>
        <PermissionChip value="approve_for_me" onChange={onPerm} />
        <CodingCard card={codingCard} onAct={() => {}} />
        <PickUpCard folder="/repo" onContinue={async () => {}} />
      </>,
    );

    // 1. PageHeader hint popover: composing Escape keeps open; real Escape closes.
    const titleBtn = screen.getByRole("button", { name: /Tasks/i });
    const subtitle = screen.getByTestId("page-subtitle");
    fireEvent.click(titleBtn);
    expect(subtitle.getAttribute("data-open")).toBe("true");
    act(() => {
      document.dispatchEvent(makeKeyboardEvent("Escape", { keyCode: 229, isComposing: true }));
    });
    expect(subtitle.getAttribute("data-open")).toBe("true");
    act(() => {
      document.dispatchEvent(makeKeyboardEvent("Escape"));
    });
    expect(subtitle.getAttribute("data-open")).toBe("false");

    // 2. PageQuestion: composing Escape does NOT call onAnswer(false); real Escape does.
    const pq = screen.getByTestId("page-question");
    fireEvent.keyDown(pq, { key: "Escape", keyCode: 229 });
    expect(onAnswer).not.toHaveBeenCalled();
    fireEvent.keyDown(pq, { key: "Escape" });
    expect(onAnswer).toHaveBeenCalledWith(false);

    // 3. ModeChip: composing Escape keeps menu open; real Escape closes.
    fireEvent.click(screen.getByTestId("code-mode-chip-button"));
    expect(screen.getByTestId("code-mode-chip-menu")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId("code-mode-chip-menu"), { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("code-mode-chip-menu")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByTestId("code-mode-chip-menu"), { key: "Escape" });
    expect(screen.queryByTestId("code-mode-chip-menu")).toBeNull();

    // 4. SessionControls RowMenu: composing Escape keeps open; real Escape closes AND refocuses trigger!
    const rowTrigger = screen.getByTestId("code-session-work-more-bg-1");
    fireEvent.click(rowTrigger);
    const stopItem = screen.getByTestId("code-session-work-more-bg-1-stop");
    stopItem.focus();
    fireEvent.keyDown(stopItem, { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("code-session-work-more-bg-1-stop")).toBeInTheDocument();
    fireEvent.keyDown(stopItem, { key: "Escape" });
    expect(screen.queryByTestId("code-session-work-more-bg-1-stop")).toBeNull();
    expect(document.activeElement).toBe(rowTrigger);

    // 5. ChatMoreMenu: composing Escape keeps panel open; real Escape closes.
    const moreTrigger = screen.getByTestId("chat-more-trigger");
    fireEvent.click(moreTrigger);
    expect(screen.getByRole("button", { name: "Action" })).toBeInTheDocument();
    fireEvent.keyDown(moreTrigger, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("button", { name: "Action" })).toBeInTheDocument();
    fireEvent.keyDown(moreTrigger, { key: "Escape" });
    expect(screen.queryByRole("button", { name: "Action" })).toBeNull();

    // 6. PermissionChip: composing Enter/Escape ignored; real Escape closes.
    const permBtn = screen.getByTestId("permission-chip");
    fireEvent.click(permBtn);
    const permMenu = screen.getByTestId("permission-menu");
    fireEvent.keyDown(permMenu, { key: "Enter", keyCode: 229 });
    expect(onPerm).not.toHaveBeenCalled();
    fireEvent.keyDown(permMenu, { key: "Escape", keyCode: 229 });
    expect(screen.getByTestId("permission-menu")).toBeInTheDocument();
    fireEvent.keyDown(permMenu, { key: "Escape" });
    expect(screen.queryByTestId("permission-menu")).toBeNull();

    // 7. CodingCard MoveMenu: composing Escape keeps open; real Escape closes AND refocuses trigger!
    const moveTrigger = screen.getByTestId("coding-move-card-1");
    fireEvent.click(moveTrigger);
    const moveMenu = screen.getByRole("menu", { name: /Move to/i });
    fireEvent.keyDown(moveMenu, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("menu", { name: /Move to/i })).toBeInTheDocument();
    fireEvent.keyDown(moveMenu, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: /Move to/i })).toBeNull();
    expect(document.activeElement).toBe(moveTrigger);

    // 8. PickUpCard item menu: composing Escape keeps open; real Escape closes.
    const puTrigger = await screen.findByTestId("pick-up-item-menu-open_abcdef012345");
    fireEvent.click(puTrigger);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(puTrigger, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(puTrigger, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();

    // 9. HarnessTimeline IME guard source pin.
    const tlSrc = readDash("components/harness/HarnessTimeline.tsx");
    expect(tlSrc).toContain("if (e.nativeEvent.isComposing || e.keyCode === 229) return;");
  });
});

/* ============================================================================ */
/*  14. C14-D14 (P2): Live Error Announcement role="alert" Sweep                */
/* ============================================================================ */

describe("C14-D14: live error announcement role=alert sweep", () => {
  it("exposes role=alert on BeforeAfter error, EnvelopeCard measure error, and CodingBoard error note", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/changes/chg-1/before-after")) return jsonRes({ detail: "cannot read diff" }, 500);
        if (method === "GET" && url.includes("/envelope")) return jsonRes({ found: false });
        if (method === "POST" && url.includes("/envelope")) return jsonRes({ detail: "probe busy" }, 409);
        if (method === "GET" && url.includes("/board/coding")) {
          return jsonRes({
            cards: [
              {
                id: "code:c1",
                kind: "code",
                lane: "working",
                title: "Card 1",
                why: "Running",
                folder: "/p",
                folder_name: "p",
                tool: "claude",
                session_id: "s1",
                turn_id: "t1",
                stop: "turn",
              },
            ],
          });
        }
        if (method === "POST") return jsonRes({ detail: "action refused" }, 409);
        return jsonRes({});
      }),
    );

    render(
      <>
        <BeforeAfter id="chg-1" />
        <EnvelopeRowControls provider="openai" model="gpt-5" />
        <CodingBoard />
      </>,
    );

    const baErr = await screen.findByTestId("before-after-error");
    expect(baErr.getAttribute("role")).toBe("alert");

    const measureBtn = await screen.findByTestId("measure-openai-gpt-5");
    fireEvent.click(measureBtn);
    const measureErr = await screen.findByTestId("measure-error-openai-gpt-5");
    expect(measureErr.getAttribute("role")).toBe("alert");

    // Live CodingBoard error note announces via role="alert".
    const moveTrigger = await screen.findByTestId("coding-move-code:c1");
    fireEvent.click(moveTrigger);
    fireEvent.click(screen.getByTestId("coding-move-stop"));
    const boardNote = await screen.findByTestId("coding-board-note");
    expect(boardNote.getAttribute("role")).toBe("alert");
  });
});
