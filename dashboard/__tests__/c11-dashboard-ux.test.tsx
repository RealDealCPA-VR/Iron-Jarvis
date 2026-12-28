/**
 * Cycle 11 Track 11D (`doer-c11-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 11D findings (`C11-D1`..`C11-D14`) using real React
 * components, real hooks, real `EventsHub`/`EventsProvider`, real `DaemonEpochContext`,
 * real fetch/timer/WebSocket stubs, and source assertions:
 *   1.  C11-D1  (P0): `AskUserCard` uncaught rejection recovery + alert, `SamplingCard` /
 *       `PeerQuestion` / `ClientQuestion` same-tick double-submit locks & prop-id reset.
 *   2.  C11-D2  (P0): `ReviewPanel` ref lock + `encodeURIComponent` + `sessionId` reset;
 *       `KanbanBoard` per-id busy set + `clearLane` lock; `SessionCard` `FailedActions`
 *       shared Retry+Dismiss lock; `RewindControl` double-click lock & `turnId` reset.
 *   3.  C11-D3  (P0): `LastNightList` disables `Throw away` during `Push`/`Keep`,
 *       recovers rejected `keepAttempt`, shows `Try again` + epoch recovery on initial 500,
 *       and preserves rendered rows on transient background poll failure.
 *   4.  C11-D4  (P0): `EnableDialog` resets `auto`/`values` on `plan.id` switch + locks
 *       double-submit; `ConnectorSetupModal` deduplicates submit & disables `X`; `EditPack`
 *       & `ExtensionSettings` deduplicate saves (`EditPack` disables `Cancel`,
 *       `ExtensionSettings` re-syncs on `name` switch).
 *   5.  C11-D5  (P0): `CliUpdatesModal` prevents `Check for updates` + `Refresh` deadlock,
 *       deduplicates `Update in terminal` PTY spawn, and recovers initial error on epoch bump.
 *   6.  C11-D6  (P1): `RoomTranscript` clears error on `thread` switch + Retry/epoch;
 *       `MissionOutput` resets draft/notes on `sid` change & locks actions; `MissionComposer`
 *       locks double-start + `role="alert"`; `TeamScreen` surfaces `/agents/roster` 500 via
 *       `LoadFailedLine`; `TeamEditor` resets draft on `projectId` switch + Retry; `useFaces`
 *       recovers on epoch bump.
 *   7.  C11-D7  (P1): `useEvents` prunes stale session events on `sessionId` change;
 *       `EventsHub.checkAliveOrReconnect()` force-reconnects a socket stuck in `CONNECTING`
 *       past `CONNECT_STALE_MS` while preserving `FakeWS` (`readyState === undefined`);
 *       `useReviews` reloads on epoch bump & surfaces error; `useRemoteDownloadsPoll` and
 *       `CheckedWithDoubleCheck` pause while hidden and catch up on visible; `DoubleCheckOffer`
 *       locks double-submit.
 *   8.  C11-D8  (P1): `ReflexPage` stops `/reflex/rules` 15s polling on `watchers`/`webhooks`,
 *       retries `/rehearsals?kind=rule` on epoch bump, locks `Run now`; `WatchersPanel` locks
 *       `Check now`; `WebhooksPanel` locks `Test` & isolates concurrent A/B tests.
 *   9.  C11-D9  (P1): `RehearsalReport` clears transient poll error on 200, offers Retry +
 *       epoch recovery, locks `keep`+`stop`, resets on `id`; `GoalListLine` includes `goal.id`
 *       in `listKey` + Retry/epoch; `GoalBudgetAdd`/`GoalMarkDone`/`ReportsTo`/`GoalContractCard`
 *       reset on id change and lock double-submits (`GoalContractCard` has `role="alert"` +
 *       `/agents` epoch recovery).
 *  10.  C11-D10 (P1): `DesktopPrograms` reloads on very first `desktop.acting` event after
 *       mount; `ToolPermissionsDrawer` keeps `X` and Tool B disabled when Tool A settles first;
 *       `MaintenanceCard` disables `Restart Iron Jarvis` while `Back up now` is in flight.
 *  11.  C11-D11 (P1): `SetupCard` tool catalog recovers after initial 500 via `Try again`;
 *       `SkillCurator` locks row actions during `Sweep now` & deduplicates `Sweep now`;
 *       `SuggestedSkills` deduplicates `Distill now` & disables sibling rows during `decide`;
 *       `JarvisBrowserCard` avoids overlapping `fetchView`; `SaveAsSkillButton`, `ClientReview`,
 *       `OAuthAppForm`, and `RestHookups` deduplicate double-submits.
 *  12.  C11-D12 (P1): `SidebarChats` deduplicates same-tick double-archive; `CodingRecordPanel`
 *       renders `Try again` beside exact `record-panel-failed` text & auto-recovers on epoch;
 *       `AgentBrowserView` clears previous screenshot immediately on `threadId` switch & recovers
 *       transient 500 on epoch bump; `FolderDefaultsPanel` locks Save; `ModelRoutingCard` reloads
 *       `/models` on epoch bump.
 *  13.  C11-D13 (P2): IME composition (`isComposing: true` / `keyCode: 229`) blocks Enter on
 *       `PreferenceSuggestion`, `SessionFeedback` (plus `sessionId` reset), `PreferenceSections`,
 *       `SetupCard`, `PiConfigModal`, and `MissionOutput`, plus source pin for all 14 sites.
 *  14.  C11-D14 (P2): Zero spaced em/en dashes in all 22 cleaned copy strings across the 6
 *       surfaces while preserving all pinned excluded strings.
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

vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
  usePathname: () => "/",
  useSearchParams: () => new URLSearchParams(window.location.search),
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

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "default" as const,
    notify: vi.fn(),
  }),
}));

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (prev: string, chunk: string) => prev + chunk,
}));

import { __resetApiCache } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import {
  CONNECT_STALE_MS,
  EventsHub,
  EventsProvider,
  useEvents,
} from "@/lib/useEvents";
import { useReviews } from "@/lib/useReviews";
import {
  REMOTE_POLL_MS,
  useRemoteDownloadsPoll,
} from "@/lib/modelLibrary";
import type { MissionView } from "@/lib/mission";
import type { MissionLiveStore } from "@/lib/useMission";
import { AskUserCard } from "@/components/chat/AskUserCard";
import { SamplingCard } from "@/components/chat/SamplingCard";
import { PeerQuestion } from "@/components/chat/PeerQuestion";
import { ClientQuestion } from "@/components/chat/ClientQuestion";
import { ReviewPanel } from "@/components/ReviewPanel";
import { KanbanBoard } from "@/components/kanban/KanbanBoard";
import {
  KanbanActionsContext,
  SessionCard,
} from "@/components/kanban/SessionCard";
import { RewindControl } from "@/components/harness/RewindControl";
import { LastNightList } from "@/components/harness/LastNightList";
import {
  ConnectorSetupModal,
  type ConnectorSetupItem,
} from "@/components/plugins/ConnectorSetupModal";
import { EnableDialog, type EnablePlan } from "@/components/tools/EnableDialog";
import { EditPack } from "@/components/tools/EditPack";
import { ExtensionSettings } from "@/components/tools/ExtensionSettings";
import { CliUpdatesModal } from "@/components/buildCode/CliUpdatesModal";
import { RoomTranscript } from "@/components/agents/mission/RoomTranscript";
import { MissionOutput } from "@/components/agents/mission/MissionOutput";
import { MissionComposer } from "@/components/agents/mission/MissionComposer";
import { TeamScreen } from "@/components/agents/mission/TeamScreen";
import { useFaces } from "@/components/agents/AgentsModal";
import { TeamEditor } from "@/components/agents/world/TeamEditor";
import {
  CheckedWithDoubleCheck,
  DoubleCheckOffer,
} from "@/components/chat/DoubleCheck";
import ReflexPage from "@/app/reflex/page";
import { WatchersPanel } from "@/components/reflex/WatchersPanel";
import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { RehearsalReport, REHEARSAL_POLL_MS } from "@/components/RehearsalReport";
import { GoalListLine } from "@/components/GoalListLine";
import { GoalBudgetAdd } from "@/components/GoalBudgetAdd";
import { GoalMarkDone } from "@/components/GoalMarkDone";
import { ReportsTo } from "@/components/ReportsTo";
import { GoalContractCard } from "@/components/chat/GoalContractCard";
import { DesktopPrograms } from "@/components/settings/DesktopPrograms";
import { ToolPermissionsDrawer } from "@/components/settings/ToolPermissionsDrawer";
import { MaintenanceCard } from "@/components/settings/MaintenanceCard";
import {
  YourAgentsSection,
  type DynamicAgentFull,
} from "@/components/agents/SetupCard";
import { SkillCurator } from "@/components/skills/SkillCurator";
import { SuggestedSkills } from "@/components/skills/SuggestedSkills";
import {
  JarvisBrowserCard,
  VIEW_EVERY_MS,
} from "@/components/browser/JarvisBrowserCard";
import { OAuthAppForm } from "@/components/connections/OAuthAppForm";
import { RestHookups } from "@/components/connections/RestHookups";
import { ClientReview } from "@/components/clients/ClientReview";
import { SaveAsSkillButton } from "@/components/chat/SaveAsSkillButton";
import SidebarChats from "@/components/chat/SidebarChats";
import { CodingRecordPanel } from "@/components/CodingRecordPanel";
import { AgentBrowserView } from "@/components/harness/BrowserPreview";
import { FolderDefaultsPanel } from "@/components/folders/FolderDefaultsPanel";
import { ModelRoutingCard } from "@/components/settings/ModelRoutingCard";
import { PreferenceSuggestion } from "@/components/chat/PreferenceSuggestion";
import { SessionFeedback } from "@/components/SessionFeedback";
import { PreferenceSections } from "@/components/memory/PreferenceSections";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import type { Review, SessionView } from "@/lib/types";
import type { GoalRecord } from "@/components/GoalsStrip";
import { readableCopy } from "./helpers/retiredWords";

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

function makeSession(overrides: Partial<SessionView> = {}): SessionView {
  return {
    id: "sess-1",
    task: "Fix auth flow",
    status: "waiting_review",
    agent_type: "coder",
    created_at: "2026-10-01T10:00:00Z",
    updated_at: "2026-10-01T10:01:00Z",
    ...overrides,
  } as SessionView;
}

function makeReview(overrides: Partial<Review> = {}): Review {
  return {
    session_id: "sess-1",
    branch: "ij/fix-auth",
    risk: "low",
    changed_files: ["app.ts"],
    diff: "+ok",
    ...overrides,
  } as Review;
}

function makeGoal(overrides: Partial<GoalRecord> = {}): GoalRecord {
  return {
    id: "goal-a",
    name: "Keep docs fresh",
    contract: "Update docs",
    status: "active",
    ...overrides,
  } as GoalRecord;
}

function makeLiveStore(): MissionLiveStore {
  const empty = {
    coordinator: "",
    coordinatorPhase: "",
    coordinatorNarration: "",
    members: {},
    latest: null,
  };
  return {
    get: () => empty,
    subscribe: () => () => {},
  };
}

function makeMissionView(id: string, status = "completed"): MissionView {
  return {
    session: {
      id,
      status,
      objective: `Objective for ${id}`,
      project_id: "proj-1",
      created_at: "2026-10-01T10:00:00Z",
      updated_at: "2026-10-01T10:01:00Z",
      continued_as: null,
      goal_id: null,
    },
    coordinator: {
      name: "Jarvis",
      role: "coordinator",
      status,
    },
    deliverable: {
      text: `Report body for ${id}`,
      documents: [],
      worklist: { total: 1, done: 1, doing: 0, pending: 0, failed: 0 },
    },
    workers: [],
    waiting: null,
    plan: null,
  } as unknown as MissionView;
}

class FakeIntersectionObserver {
  private cb: IntersectionObserverCallback;
  constructor(cb: IntersectionObserverCallback) {
    this.cb = cb;
  }
  observe(target: Element) {
    this.cb(
      [{ isIntersecting: true, target } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver,
    );
  }
  unobserve() {}
  disconnect() {}
}

beforeEach(() => {
  __resetApiCache();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  setDocHidden(false);
  window.history.replaceState({}, "", "/");
  try {
    localStorage.clear();
    sessionStorage.clear();
  } catch {
    /* ignore */
  }
  vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setDocHidden(false);
  window.history.replaceState({}, "", "/");
});

/* ========================================================================== */
/* C11-D1 (P0): Interactive Decision Cards                                    */
/* ========================================================================== */

describe("C11-D1 (P0): AskUserCard, SamplingCard, PeerQuestion & ClientQuestion", () => {
  it("AskUserCard recovers from rejected onAnswer with alert, allows retry, and resets on ask.id switch", async () => {
    const firstTry = deferred<string | null>();
    const secondTry = deferred<string | null>();
    let calls = 0;
    const onAnswer = vi.fn(() => {
      calls += 1;
      return calls === 1 ? firstTry.promise : secondTry.promise;
    });

    const ask1 = {
      id: "ask-1",
      callId: "call-1",
      questions: [
        {
          id: "q1",
          header: "",
          question: "Which target?",
          multi: false,
          options: [
            { label: "Alpha", description: "" },
            { label: "Beta", description: "" },
          ],
        },
      ],
    };
    const ask2 = {
      id: "ask-2",
      callId: "call-2",
      questions: [
        {
          id: "q2",
          header: "",
          question: "Next step?",
          multi: false,
          options: [
            { label: "Ship", description: "" },
            { label: "Hold", description: "" },
          ],
        },
      ],
    };

    const { rerender } = render(<AskUserCard ask={ask1} onAnswer={onAnswer} />);
    fireEvent.click(screen.getByTestId("ask-user-choice-q1-A"));

    const sendBtn = screen.getByRole("button", { name: /^Send$/i });
    const skipBtn = screen.getByRole("button", { name: /^Skip$/i });

    // Same-tick double submit (Send + Skip) must only fire once.
    fireEvent.click(sendBtn);
    fireEvent.click(skipBtn);
    expect(onAnswer).toHaveBeenCalledTimes(1);

    // Reject first attempt: busy must clear, error alert appears, retry works.
    await act(async () => {
      firstTry.reject(new Error("Daemon unreachable"));
      await Promise.resolve();
    });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Daemon unreachable");
    expect((screen.getByRole("button", { name: /^Send$/i }) as HTMLButtonElement).disabled).toBe(false);

    // Retry while in flight, then switch to ask-2 before settling.
    fireEvent.click(screen.getByRole("button", { name: /^Send$/i }));
    expect(onAnswer).toHaveBeenCalledTimes(2);

    rerender(<AskUserCard ask={ask2} onAnswer={onAnswer} />);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("Next step?")).toBeTruthy();

    // Late rejection from ask-1 must not pollute ask-2.
    await act(async () => {
      secondTry.reject(new Error("Stale ask-1 error"));
      await Promise.resolve();
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("SamplingCard blocks same-tick Allow+Deny and clears decided state on ask.id change", async () => {
    const first = deferred<boolean>();
    const onDecide = vi.fn().mockImplementationOnce(() => first.promise);
    const makeAsk = (id: string) => ({
      kind: "sampling" as const,
      id,
      callId: `call-${id}`,
      pack: "DesignApp",
      model: "anthropic",
      modelId: "claude-sonnet-4-5",
      system: "",
      messages: [{ role: "user" as const, text: `Question for ${id}` }],
      more: 0,
      maxTokens: 256,
    });

    const { rerender } = render(<SamplingCard ask={makeAsk("samp-1")} onDecide={onDecide} />);
    const allowBtn = screen.getByRole("button", { name: /Allow once/i });
    const denyBtn = screen.getByRole("button", { name: /Deny/i });

    fireEvent.click(allowBtn);
    fireEvent.click(denyBtn);
    expect(onDecide).toHaveBeenCalledTimes(1);
    expect(onDecide).toHaveBeenCalledWith("approve");

    await act(async () => {
      first.resolve(true);
      await Promise.resolve();
    });
    expect(screen.getByTestId("mcp-sampling-card").getAttribute("data-outcome")).toBe("approved");

    // Switching to samp-2 must reveal fresh Allow/Deny buttons instead of hiding them.
    rerender(<SamplingCard ask={makeAsk("samp-2")} onDecide={onDecide} />);
    expect(screen.getByTestId("mcp-sampling-card").getAttribute("data-outcome")).toBe("");
    expect(screen.getByRole("button", { name: /Allow once/i })).toBeTruthy();
  });

  it("PeerQuestion blocks same-tick dual choice submits and resets settled state on question.id change", async () => {
    const first = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqMethod(init) === "POST") {
          posts.push(reqUrl(input));
          return first.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const q1 = {
      id: "pq-1",
      peer: "desk",
      session: "ps-1",
      question: "Which list?",
      choices: ["Blue list", "Red list"],
      state: "open" as const,
      waitUntil: "2026-10-01T14:32:00Z",
    };
    const q2 = {
      id: "pq-2",
      peer: "desk",
      session: "ps-2",
      question: "Which folder?",
      choices: ["Docs", "Src"],
      state: "open" as const,
      waitUntil: "2026-10-01T14:40:00Z",
    };

    const { rerender } = render(<PeerQuestion question={q1} chatThreadId={() => "th-1"} />);
    fireEvent.click(screen.getByRole("button", { name: "Blue list" }));
    fireEvent.click(screen.getByRole("button", { name: "Red list" }));
    expect(posts).toHaveLength(1);

    await act(async () => {
      first.resolve(jsonRes({ said: "Sent to desk." }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Blue list" })).toBeNull());

    // Switching to q2 must clear q1's local settled state and show q2 choices.
    rerender(<PeerQuestion question={q2} chatThreadId={() => "th-1"} />);
    expect(screen.getByRole("button", { name: "Docs" })).toBeTruthy();
  });

  it("ClientQuestion blocks same-tick Yes+No and resets on question.id change", async () => {
    const first = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqMethod(init) === "POST") {
          posts.push(reqUrl(input));
          return first.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const q1 = {
      id: "client_000000000001",
      name: "Hartleys",
      folders: 2,
      work: 5,
    };
    const q2 = {
      id: "client_000000000002",
      name: "Acme Co",
      folders: 1,
      work: 3,
    };

    const { rerender } = render(<ClientQuestion question={q1} />);
    fireEvent.click(screen.getByRole("button", { name: /Yes, a client/i }));
    fireEvent.click(screen.getByRole("button", { name: /^No$/i }));
    expect(posts).toHaveLength(1);

    await act(async () => {
      first.resolve(jsonRes({ client: { id: "client_000000000001", name: "Hartleys" } }));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByRole("button", { name: /Yes, a client/i })).toBeNull());

    rerender(<ClientQuestion question={q2} />);
    expect(screen.getByRole("button", { name: /Yes, a client/i })).toBeTruthy();
  });
});

/* ========================================================================== */
/* C11-D2 (P0): Destructive Git Review & Rewind Flows                         */
/* ========================================================================== */

describe("C11-D2 (P0): ReviewPanel, KanbanBoard, SessionCard & RewindControl", () => {
  it("ReviewPanel guards same-tick Approve+Reject, encodes sessionId, sets type=button, and resets on sessionId change", async () => {
    const first = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqMethod(init) === "POST") {
          posts.push(reqUrl(input));
          return first.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <ReviewPanel sessionId="sess/a" review={makeReview({ session_id: "sess/a" })} />,
    );
    const approveBtn = screen.getByRole("button", { name: /Approve & merge/i }) as HTMLButtonElement;
    const rejectBtn = screen.getByRole("button", { name: /Reject/i }) as HTMLButtonElement;
    expect(approveBtn.type).toBe("button");
    expect(rejectBtn.type).toBe("button");

    fireEvent.click(approveBtn);
    fireEvent.click(rejectBtn);
    expect(posts).toHaveLength(1);
    expect(posts[0]).toContain("/reviews/sess%2Fa/approve");

    await act(async () => {
      first.resolve(jsonRes({ merged: "abc123" }));
      await Promise.resolve();
    });
    await screen.findByText(/Approved: merged abc123/);

    rerender(<ReviewPanel sessionId="sess-b" review={makeReview({ session_id: "sess-b" })} />);
    expect(screen.getByRole("button", { name: /Approve & merge/i })).toBeTruthy();
  });

  it("KanbanBoard locks same-tick Approve+Reject and isolates concurrent busy cards", async () => {
    const reqA = deferred<Response>();
    const reqB = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        if (url.includes("/sessions/teams")) return Promise.resolve(jsonRes({ parents: {} }));
        if (reqMethod(init) === "POST") {
          posts.push(url);
          if (url.includes("sess-a")) return reqA.promise;
          if (url.includes("sess-b")) return reqB.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const sA = makeSession({ id: "sess-a", task: "Task A", status: "waiting_review" });
    const sB = makeSession({ id: "sess-b", task: "Task B", status: "waiting_review" });
    render(
      <KanbanBoard
        sessions={[sA, sB]}
        reviews={{
          "sess-a": makeReview({ session_id: "sess-a" }),
          "sess-b": makeReview({ session_id: "sess-b" }),
        }}
        reload={vi.fn()}
      />,
    );

    const approveBtns = screen.getAllByRole("button", { name: /Approve/i });
    const rejectBtns = screen.getAllByRole("button", { name: /Reject/i });

    // Same-tick Approve + Reject on Card A fires only 1 POST.
    fireEvent.click(approveBtns[0]);
    fireEvent.click(rejectBtns[0]);
    expect(posts.filter((u) => u.includes("sess-a"))).toHaveLength(1);

    // Card B starts concurrently.
    fireEvent.click(approveBtns[1]);
    expect(posts.filter((u) => u.includes("sess-b"))).toHaveLength(1);

    // Card A settles first; Card B's Approve/Reject must remain disabled until Card B settles.
    await act(async () => {
      reqA.resolve(jsonRes({ merged: "111" }));
      await Promise.resolve();
    });
    await waitFor(() => {
      expect((screen.getAllByRole("button", { name: /Reject/i })[1] as HTMLButtonElement).disabled).toBe(true);
    });

    await act(async () => {
      reqB.resolve(jsonRes({ merged: "222" }));
      await Promise.resolve();
    });
  });

  it("SessionCard FailedActions blocks same-tick Retry+Dismiss race", async () => {
    const pending = deferred<Response>();
    const mutations: { method: string; url: string }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const m = reqMethod(init);
        if (m === "POST" || m === "DELETE") {
          mutations.push({ method: m, url: reqUrl(input) });
          return pending.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const failed = makeSession({ id: "sess/fail", status: "failed", task: "Broken task" });
    render(
      <KanbanActionsContext.Provider
        value={{ reload: vi.fn(), notify: vi.fn(), busyIds: new Set() }}
      >
        <SessionCard session={failed} lane="failed" onApprove={vi.fn()} onReject={vi.fn()} />
      </KanbanActionsContext.Provider>,
    );

    // Arm the 2-step ConfirmButton ("Dismiss" -> "Confirm?") first, then fire
    // Retry + armed Confirm? in the same tick to test the real DELETE/rerun race.
    fireEvent.click(screen.getByRole("button", { name: /Dismiss/i }));
    const confirmDismissBtn = screen.getByRole("button", { name: /Confirm\?/i }) as HTMLButtonElement;
    const retryBtn = screen.getByTestId("failed-retry") as HTMLButtonElement;

    fireEvent.click(retryBtn);
    fireEvent.click(confirmDismissBtn);

    expect(mutations).toHaveLength(1);
    expect(mutations[0].method).toBe("POST");
    expect(mutations[0].url).toContain("/sessions/sess%2Ffail/rerun");
    expect(mutations.some((m) => m.method === "DELETE")).toBe(false);
    expect(retryBtn.disabled).toBe(true);
    expect(confirmDismissBtn.disabled).toBe(true);

    await act(async () => {
      pending.resolve(jsonRes({ id: "sess-new" }));
      await Promise.resolve();
    });
  });

  it("RewindControl deduplicates double-click Rewind and resets preview phase on turnId change", async () => {
    const rewindPending = deferred<Response>();
    const rewindPosts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "GET" && url.includes("/rewind")) {
          return Promise.resolve(
            jsonRes({
              can_rewind: true,
              question: "Old prompt",
              files: [{ path: "a.ts", action: "restore" }],
              problems: [],
              note: "",
            }),
          );
        }
        if (m === "POST" && url.includes("/rewind")) {
          rewindPosts.push(url);
          return rewindPending.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <RewindControl threadId="t1" turnId="turn-1" shown onRewound={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Rewind to here/i }));
    const confirmBtn = await screen.findByRole("button", { name: /^Rewind$/i });

    // Switch turnId mid-preview -> must reset back to idle ("Rewind to here").
    rerender(<RewindControl threadId="t1" turnId="turn-2" shown onRewound={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /^Rewind$/i })).toBeNull();
    expect(screen.getByRole("button", { name: /Rewind to here/i })).toBeTruthy();

    // Now open preview for turn-2 and double-click Rewind in the same tick.
    fireEvent.click(screen.getByRole("button", { name: /Rewind to here/i }));
    const confirm2 = await screen.findByRole("button", { name: /^Rewind$/i });
    fireEvent.click(confirm2);
    fireEvent.click(confirm2);
    expect(rewindPosts).toHaveLength(1);

    await act(async () => {
      rewindPending.resolve(jsonRes({ ok: true, question: "Old prompt" }));
      await Promise.resolve();
    });
    expect(confirmBtn).toBeTruthy();
  });
});

/* ========================================================================== */
/* C11-D3 (P0): LastNightList                                                 */
/* ========================================================================== */

describe("C11-D3 (P0): LastNightList worktree lock, keep error recovery & poll resilience", () => {
  const sampleSummary = {
    night: "2026-10-01",
    label: "Last night",
    counts: { done: 1 },
    rows: [
      {
        id: "nt-1",
        thread_id: "thr-1",
        title: "Refactor billing",
        folder: "/repo",
        branch: "ij/billing",
        state: "done",
        commit: { sha: "abc1234", message: "Refactor billing" },
        files_changed: ["billing.ts"],
        try_on: 2,
        session: {
          exists: true,
          archived: false,
          has_branch: true,
          removed: false,
          pushed: false,
        },
      },
    ],
  };

  it("disables Throw away while Push is in flight and recovers rejected keepAttempt", async () => {
    const pushReq = deferred<Response>();
    const keepReq = deferred<Response>();
    let throwCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const method = reqMethod(init);
        if (url.includes("/build/night/summaries")) {
          return Promise.resolve(jsonRes({ nights: [sampleSummary] }));
        }
        if (url.includes("/build/night/land")) {
          return Promise.resolve(jsonRes({ can_land: false, tasks: [] }));
        }
        if (url.includes("/build/sessions/thr-1") && method === "GET") {
          return Promise.resolve(
            jsonRes({
              id: "thr-1",
              thread_id: "thr-1",
              folder: "/repo",
              running: false,
              archived: false,
              messages: [
                {
                  id: "m1",
                  turnId: "turn-9",
                  role: "assistant",
                  content: "Finished billing refactor.",
                  attempts: {
                    task: "Refactor billing",
                    base: "ij/billing",
                    items: [
                      {
                        id: "a1",
                        label: "Claude",
                        state: "done",
                        why: "finished",
                        words: "Finished",
                        files: ["billing.ts"],
                        git: { worktree: "/w/a1", branch: "ij/try-a1" },
                      },
                    ],
                  },
                },
              ],
            }),
          );
        }
        if (method === "POST" && url.includes("/git/push")) return pushReq.promise;
        if (method === "POST" && url.includes("/attempts/keep")) return keepReq.promise;
        if (method === "POST" && (url.includes("/discard") || url.includes("/throw"))) {
          throwCalls += 1;
          return Promise.resolve(jsonRes({ ok: true }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<LastNightList onOpenSession={vi.fn()} />);
    await screen.findByText("Refactor billing");

    const pushBtn = screen.getByRole("button", { name: /^Push$/i });
    const throwBtn = screen.getByRole("button", { name: /Throw away/i }) as HTMLButtonElement;
    expect(throwBtn.disabled).toBe(false);

    fireEvent.click(pushBtn);
    await waitFor(() => expect(throwBtn.disabled).toBe(true));
    fireEvent.click(throwBtn);
    expect(throwCalls).toBe(0);

    await act(async () => {
      pushReq.resolve(jsonRes({ ok: true, line: "Pushed." }));
      await Promise.resolve();
    });
    await waitFor(() => expect(throwBtn.disabled).toBe(false));

    // Reject keepAttempt -> must clear keeping lock and render error, NOT deadlock.
    const keepBtn = await screen.findByTestId("last-night-keep-nt-1-a1");
    fireEvent.click(keepBtn);
    await waitFor(() => expect((keepBtn as HTMLButtonElement).disabled).toBe(true));

    await act(async () => {
      keepReq.resolve(jsonRes({ detail: "Keep failed cleanly" }, 500));
      await Promise.resolve();
    });
    await screen.findByText(/Keep failed cleanly/);
    expect((keepBtn as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows Try again + epoch recovery on initial 500 and preserves rows on background poll 500", async () => {
    let summariesAttempt = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/build/night/summaries")) {
          summariesAttempt += 1;
          if (summariesAttempt === 1) {
            return Promise.resolve(jsonRes({ detail: "Temporary failure" }, 500));
          }
          if (summariesAttempt === 2) {
            return Promise.resolve(jsonRes({ nights: [sampleSummary] }));
          }
          return Promise.resolve(jsonRes({ detail: "Transient poll failure" }, 500));
        }
        return Promise.resolve(jsonRes({ can_land: false, tasks: [] }));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <LastNightList onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByRole("button", { name: /Try again/i });

    // Daemon epoch bump auto-recovers the initial failure.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LastNightList onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Refactor billing");

    // Triggering a failing background reload via focus/epoch must NOT wipe out the loaded rows.
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <LastNightList onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("last-night-refresh-error");
    expect(screen.getByText("Refactor billing")).toBeTruthy();
  });
});

/* ========================================================================== */
/* C11-D4 (P0): ConnectorSetupModal, EnableDialog, EditPack, ExtensionSettings*/
/* ========================================================================== */

describe("C11-D4 (P0): Extension enable/setup modals & pack editors", () => {
  it("EnableDialog resets auto-approve and field values on plan.id change and deduplicates Enable", () => {
    const onEnable = vi.fn();
    const planA: EnablePlan = {
      kind: "extension",
      title: "Alpha Pack",
      id: "alpha",
      summary: "Alpha summary",
      caps: [],
      fields: [{ key: "API_KEY", label: "API key", kind: "text" }],
      offerAutoApprove: true,
    };
    const planB: EnablePlan = {
      ...planA,
      title: "Beta Pack",
      id: "beta",
      summary: "Beta summary",
    };

    const { rerender } = render(
      <EnableDialog plan={planA} busy={false} onCancel={vi.fn()} onEnable={onEnable} />,
    );

    const keyInput = screen.getByRole("textbox") as HTMLInputElement;
    fireEvent.change(keyInput, { target: { value: "secret-alpha-key" } });
    const allowRadio = screen.getByTestId("enable-allow") as HTMLInputElement;
    fireEvent.click(allowRadio);
    expect(allowRadio.checked).toBe(true);

    // Same-tick double click on Enable must invoke onEnable once.
    const enableBtn = screen.getByTestId("enable-confirm");
    fireEvent.click(enableBtn);
    fireEvent.click(enableBtn);
    expect(onEnable).toHaveBeenCalledTimes(1);

    // Switching to planB must wipe both API_KEY and auto=false!
    rerender(<EnableDialog plan={planB} busy={false} onCancel={vi.fn()} onEnable={onEnable} />);
    expect((screen.getByRole("textbox") as HTMLInputElement).value).toBe("");
    expect((screen.getByTestId("enable-allow") as HTMLInputElement).checked).toBe(false);
  });

  it("EnableDialog handles rejecting async onEnable with zero unhandledRejection and unlocks for retry", async () => {
    const unhandled: unknown[] = [];
    const onUnhandled = (reason: unknown) => unhandled.push(reason);
    process.on("unhandledRejection", onUnhandled);
    try {
      const first = deferred<void>();
      let calls = 0;
      const onEnable = vi.fn(() => {
        calls += 1;
        return calls === 1 ? first.promise : Promise.resolve();
      });
      const plan: EnablePlan = {
        kind: "extension",
        title: "Gamma Pack",
        id: "gamma",
        summary: "Gamma summary",
        caps: [],
      };
      render(<EnableDialog plan={plan} busy={false} onCancel={vi.fn()} onEnable={onEnable} />);

      const enableBtn = screen.getByTestId("enable-confirm");
      fireEvent.click(enableBtn);
      fireEvent.click(enableBtn);
      expect(onEnable).toHaveBeenCalledTimes(1);

      await act(async () => {
        first.reject(new Error("Enable failed"));
        await new Promise((r) => setTimeout(r, 10));
      });
      expect(unhandled).toHaveLength(0);

      // Lock must have cleared on rejection so retry invokes onEnable again.
      fireEvent.click(enableBtn);
      expect(onEnable).toHaveBeenCalledTimes(2);
    } finally {
      process.off("unhandledRejection", onUnhandled);
    }
  });

  it("ConnectorSetupModal deduplicates double-submit and disables header X while submitting", async () => {
    const pending = deferred<Response>();
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqMethod(init) === "POST") {
          posts.push(reqUrl(input));
          return pending.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const item: ConnectorSetupItem = {
      id: "linear",
      name: "Linear",
      category: "work",
      group: "popular",
      glyph: "L",
      blurb: "Issues",
      unlocks: "Issues",
      maker: "Linear",
      kind_label: "App",
      verified: true,
      verified_note: "",
      connect_via: "api_key",
      hosted: true,
      hosted_url: "https://mcp.linear.app",
      connected: false,
      fields: [{ name: "LINEAR_API_KEY", label: "API key", kind: "secret" }],
      needs: "",
      scopes: [],
      provider: "linear",
      docs_url: "",
    };

    const onClose = vi.fn();
    render(<ConnectorSetupModal item={item} onClose={onClose} onConnected={vi.fn()} />);

    const input = document.querySelector("input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "lin_api_123" } });

    const connectBtn = screen.getByTestId("popular-connect-submit");
    fireEvent.click(connectBtn);
    fireEvent.click(connectBtn);
    expect(posts).toHaveLength(1);

    const closeBtn = screen.getByRole("button", { name: /Close/i }) as HTMLButtonElement;
    expect(closeBtn.disabled).toBe(true);

    await act(async () => {
      pending.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });

  it("EditPack deduplicates Save and disables Cancel while saving; ExtensionSettings deduplicates Save and re-syncs on name switch", async () => {
    const patchReq = deferred<Response>();
    const putReq = deferred<Response>();
    const patches: string[] = [];
    const puts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const m = reqMethod(init);
        if (m === "PATCH") {
          patches.push(reqUrl(input));
          return patchReq.promise;
        }
        if (m === "PUT") {
          puts.push(reqUrl(input));
          return putReq.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(
      <EditPack
        row={{ name: "my-pack", transport: "http", url: "https://old.example.com" }}
        onSaved={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    const urlInput = screen.getByDisplayValue("https://old.example.com");
    fireEvent.change(urlInput, { target: { value: "https://new.example.com" } });

    const saveBtn = screen.getByTestId("edit-save-my-pack");
    const cancelBtn = screen.getByTestId("edit-cancel-my-pack") as HTMLButtonElement;
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(patches).toHaveLength(1);
    expect(cancelBtn.disabled).toBe(true);

    await act(async () => {
      patchReq.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });

    cleanup();
    const { rerender } = render(
      <ExtensionSettings
        name="ext-a"
        policy={{ approval: "ask" }}
        toolNames={["tool_one"]}
      />,
    );
    const approvalSelect = screen.getByRole("combobox");
    fireEvent.change(approvalSelect, { target: { value: "writes" } });
    const extSave = screen.getByTestId("extension-settings-save-ext-a");
    fireEvent.click(extSave);
    fireEvent.click(extSave);
    expect(puts).toHaveLength(1);

    // Switch name to ext-b while ext-a save is in flight -> must reset cleanly.
    rerender(
      <ExtensionSettings
        name="ext-b"
        policy={{ approval: "deny" }}
        toolNames={["tool_two"]}
      />,
    );
    await act(async () => {
      putReq.resolve(jsonRes({ policy: { approval: "allow" } }));
      await Promise.resolve();
    });
    expect(screen.queryByText(/Saved/i)).toBeNull();
  });
});

/* ========================================================================== */
/* C11-D5 (P0): CliUpdatesModal                                               */
/* ========================================================================== */

describe("C11-D5 (P0): CliUpdatesModal deadlock guard, PTY dedupe & epoch recovery", () => {
  const sampleTools = [
    {
      id: "claude",
      label: "Claude Code",
      installed: true,
      installed_version: "1.0.0",
      latest_version: "1.1.0",
      update_available: true,
      update_command: "npm install -g @anthropic-ai/claude-code",
      binary_path: "/usr/bin/claude",
    },
  ];

  it("prevents Check for updates + Refresh deadlock, deduplicates Update in terminal, and recovers initial error on epoch bump", async () => {
    let statusCalls = 0;
    const refreshDeferred = deferred<Response>();
    const termDeferred = deferred<Response>();
    let termPosts = 0;
    let checkLatestCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/build/app/cli-status/refresh") && m === "POST") {
          return refreshDeferred.promise;
        }
        if (url.includes("/build/app/cli-status/claude/update") && m === "POST") {
          termPosts += 1;
          return termDeferred.promise;
        }
        if (url.includes("/build/app/cli-status") && m === "GET") {
          statusCalls += 1;
          if (statusCalls === 1) {
            return Promise.resolve(jsonRes({ detail: "Daemon booting" }, 500));
          }
          if (url.includes("check_latest=1")) {
            checkLatestCalls += 1;
          }
          return Promise.resolve(jsonRes({ tools: sampleTools }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <CliUpdatesModal open onClose={vi.fn()} onOpenedTerminal={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText(/Daemon booting/);

    // Epoch bump retries failed initial load while open.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <CliUpdatesModal open onClose={vi.fn()} onOpenedTerminal={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/Claude Code/);

    // Trigger Refresh and Check for updates in the same tick -> Check for updates is blocked by busyRef,
    // and when Refresh resolves, buttons MUST re-enable (zero permanent deadlock!).
    const refreshBtn = screen.getByRole("button", { name: /Refresh models/i });
    const checkBtn = screen.getByRole("button", { name: /Check for updates/i });
    fireEvent.click(refreshBtn);
    fireEvent.click(checkBtn);
    expect(checkLatestCalls).toBe(0);

    await act(async () => {
      refreshDeferred.resolve(jsonRes({ ok: true, tools: sampleTools, refreshed: ["claude"] }));
      await Promise.resolve();
    });
    await waitFor(() => expect((checkBtn as HTMLButtonElement).disabled).toBe(false));

    // Same-tick double-click on Update in terminal spawns exactly 1 PTY.
    const updateBtn = screen.getByRole("button", { name: /Update in terminal/i });
    fireEvent.click(updateBtn);
    fireEvent.click(updateBtn);
    expect(termPosts).toBe(1);

    await act(async () => {
      termDeferred.resolve(jsonRes({ ok: true, terminal_id: "term-1", command: "npm install -g ..." }));
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/* C11-D6 (P1): Agents Mission & Team Surfaces                                */
/* ========================================================================== */

describe("C11-D6 (P1): RoomTranscript, MissionOutput, MissionComposer, TeamScreen, TeamEditor & useFaces", () => {
  it("RoomTranscript clears Thread A error when switching to healthy Thread B, retries 500 on epoch, and never blanks a healthy room on epoch bump", async () => {
    let t1Calls = 0;
    let t2Calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/agents/threads/t1")) {
          t1Calls += 1;
          return Promise.resolve(jsonRes({ detail: "Boom" }, 500));
        }
        if (url.includes("/agents/threads/t2")) {
          t2Calls += 1;
          return Promise.resolve(
            jsonRes({
              id: "t2",
              title: "Healthy Room",
              participants: [],
              messages: [{ who: "user", content: "Hello healthy room", at: "2026-10-01T10:00:00Z" }],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <RoomTranscript thread="t1" onRail={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("room-load-error");
    expect(screen.getByRole("button", { name: /Try again/i })).toBeTruthy();

    rerender(
      <DaemonEpochContext.Provider value={1}>
        <RoomTranscript thread="t1" onRail={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(t1Calls).toBeGreaterThanOrEqual(2));

    rerender(
      <DaemonEpochContext.Provider value={1}>
        <RoomTranscript thread="t2" onRail={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("Hello healthy room");
    expect(screen.queryByTestId("room-load-error")).toBeNull();
    expect(t2Calls).toBe(1);

    // Bumping daemon epoch on a loaded healthy room must NOT blank or refetch it.
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <RoomTranscript thread="t2" onRail={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("Hello healthy room")).toBeTruthy();
    expect(t2Calls).toBe(1);
  });

  it("MissionOutput resets followup draft on sid change & locks actions; MissionComposer locks double-start with alert", async () => {
    const startReq = deferred<Response>();
    const missionPosts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        if (reqMethod(init) === "POST") {
          missionPosts.push(url);
          if (url.endsWith("/missions")) return startReq.promise;
          return Promise.resolve(jsonRes({ id: "m-next" }));
        }
        if (url.includes("/models")) return Promise.resolve(jsonRes({ models: [] }));
        return Promise.resolve(jsonRes({ projects: [], missions: [] }));
      }),
    );

    const liveStore = makeLiveStore();
    const { rerender } = render(
      <MissionOutput
        view={makeMissionView("m-1", "completed")}
        liveStore={liveStore}
        objective="Obj 1"
        onChanged={vi.fn()}
        onOpen={vi.fn()}
      />,
    );

    const followupInput = screen.getByTestId("mission-followup-input") as HTMLInputElement;
    fireEvent.change(followupInput, { target: { value: "Mission 1 draft note" } });
    expect(followupInput.value).toBe("Mission 1 draft note");

    // Switching mission view id must reset followup input immediately.
    rerender(
      <MissionOutput
        view={makeMissionView("m-2", "completed")}
        liveStore={liveStore}
        objective="Obj 2"
        onChanged={vi.fn()}
        onOpen={vi.fn()}
      />,
    );
    expect((screen.getByTestId("mission-followup-input") as HTMLInputElement).value).toBe("");

    cleanup();

    render(<MissionComposer onStarted={vi.fn()} onOpen={vi.fn()} />);
    const input = screen.getByTestId("mission-input");
    fireEvent.change(input, { target: { value: "Audit quarterly invoices" } });
    const startBtn = screen.getByTestId("mission-start");
    fireEvent.click(startBtn);
    fireEvent.click(startBtn);
    expect(missionPosts.filter((u) => u.endsWith("/missions"))).toHaveLength(1);

    await act(async () => {
      startReq.resolve(jsonRes({ detail: "Budget exceeded" }, 500));
      await Promise.resolve();
    });
    const errEl = await screen.findByTestId("mission-start-error");
    expect(errEl.getAttribute("role")).toBe("alert");
  });

  it("TeamScreen shows LoadFailedLine on /agents/roster 500 instead of false empty state; TeamEditor resets draft & exposes Retry; useFaces recovers on epoch", async () => {
    let rosterCalls = 0;
    let teamCalls = 0;
    let faceCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/agents/roster")) {
          rosterCalls += 1;
          if (rosterCalls === 1) return Promise.resolve(jsonRes({ detail: "DB busy" }, 500));
          return Promise.resolve(
            jsonRes({
              roster: [{ name: "coder", kind: "builtin", role: "builder", delegable: true }],
            }),
          );
        }
        if (url.includes("/agents/faces")) {
          faceCalls += 1;
          if (faceCalls === 1) return Promise.resolve(jsonRes({ detail: "offline" }, 500));
          return Promise.resolve(jsonRes({ faces: { coder: { style: "glyph" } } }));
        }
        if (url.includes("/projects/p-err/team")) {
          teamCalls += 1;
          if (teamCalls === 1) return Promise.resolve(jsonRes({ detail: "Broken" }, 500));
          return Promise.resolve(jsonRes({ team: [], suggestions: [] }));
        }
        if (url.includes("/projects/p-a/team")) {
          return Promise.resolve(jsonRes({ team: [{ name: "coder", role: "builder" }], suggestions: [] }));
        }
        if (url.includes("/projects/p-b/team")) {
          return Promise.resolve(jsonRes({ team: [{ name: "reviewer", role: "critic" }], suggestions: [] }));
        }
        return Promise.resolve(jsonRes({ dynamic: [], agents: [], models: [] }));
      }),
    );

    render(<TeamScreen onRail={vi.fn()} />);
    const errBox = await screen.findByTestId("team-load-error");
    expect(screen.queryByText(/lists no agents/i)).toBeNull();
    fireEvent.click(within(errBox).getByRole("button", { name: /Try again/i }));
    await waitFor(() => expect(rosterCalls).toBeGreaterThanOrEqual(2));
    cleanup();

    // TeamEditor: Retry button works & switching projectId resets draft.
    const { rerender } = render(
      <TeamEditor
        projectId="p-err"
        roster={[{ name: "coder", kind: "builtin", role: "builder", delegable: true } as never]}
        mode="edit"
        onSaved={vi.fn()}
      />,
    );
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    fireEvent.click(retryBtn);
    await waitFor(() => expect(teamCalls).toBeGreaterThanOrEqual(2));

    rerender(
      <TeamEditor
        projectId="p-a"
        roster={[]}
        mode="edit"
        onSaved={vi.fn()}
      />,
    );
    await screen.findByText("coder");

    rerender(
      <TeamEditor
        projectId="p-b"
        roster={[]}
        mode="edit"
        onSaved={vi.fn()}
      />,
    );
    await screen.findByText("reviewer");
    expect(screen.queryByText("coder")).toBeNull();
    cleanup();

    // TeamEditor edge cases:
    // (1) Switching loaded p1 -> failing p2 (500) must show ErrorNote + Try again and ZERO p1 suggestions.
    // (2) Switching loaded p1 -> pending p3 -> back to p1 (identical JSON) must restore p1's team.
    const pendingP3 = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/projects/p1/team")) {
          return Promise.resolve(
            jsonRes({
              team: [{ name: "alice", kind: "builtin" }],
              suggestions: [{ name: "bob", kind: "builtin", why: "worked on p1" }],
            }),
          );
        }
        if (url.includes("/projects/p2/team")) {
          return Promise.resolve(jsonRes({ detail: "p2 boom" }, 500));
        }
        if (url.includes("/projects/p3/team")) {
          return pendingP3.promise;
        }
        if (url.includes("/agents/faces")) {
          faceCalls += 1;
          if (faceCalls === 1) return Promise.resolve(jsonRes({ detail: "offline" }, 500));
          return Promise.resolve(jsonRes({ faces: { coder: { style: "glyph" } } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender: rerenderEdge } = render(
      <TeamEditor projectId="p1" roster={[]} mode="edit" onSaved={vi.fn()} />,
    );
    await screen.findByText("alice");
    expect(screen.getByText("bob")).toBeTruthy();

    // Switch p1 -> p2 (500): must render Try again, never p1's suggestion "bob" or "Nobody yet".
    rerenderEdge(<TeamEditor projectId="p2" roster={[]} mode="edit" onSaved={vi.fn()} />);
    await screen.findByRole("button", { name: /Try again/i });
    expect(screen.queryByText("bob")).toBeNull();
    expect(screen.queryByTestId("team-empty")).toBeNull();

    // Switch back to p1 -> then p3 (pending) -> back to p1 (identical JSON): alice MUST restore!
    rerenderEdge(<TeamEditor projectId="p1" roster={[]} mode="edit" onSaved={vi.fn()} />);
    await screen.findByText("alice");

    rerenderEdge(<TeamEditor projectId="p3" roster={[]} mode="edit" onSaved={vi.fn()} />);
    expect(screen.queryByText("alice")).toBeNull();
    expect(screen.queryByText("bob")).toBeNull();

    rerenderEdge(<TeamEditor projectId="p1" roster={[]} mode="edit" onSaved={vi.fn()} />);
    await screen.findByText("alice");
    await act(async () => {
      pendingP3.resolve(jsonRes({ team: [], suggestions: [] }));
      await Promise.resolve();
    });
    cleanup();

    // useFaces: recovers on epoch bump.
    faceCalls = 0;
    let epochVal = 0;
    const { result, rerender: rerenderHook } = renderHook(() => useFaces(), {
      wrapper: ({ children }) => (
        <DaemonEpochContext.Provider value={epochVal}>{children}</DaemonEpochContext.Provider>
      ),
    });
    await waitFor(() => expect(faceCalls).toBe(1));
    epochVal = 1;
    rerenderHook();
    await waitFor(() => expect(result.current.faces).toEqual({ coder: { style: "glyph" } }));
  });
});

/* ========================================================================== */
/* C11-D7 (P1): Live Transport & Polling Lifecycle                            */
/* ========================================================================== */

describe("C11-D7 (P1): useEvents, EventsHub, useReviews, useRemoteDownloadsPoll & DoubleCheck", () => {
  it("useEvents prunes prior session events immediately on sessionId switch", () => {
    const sockets: Array<{
      onmessage?: (e: { data: string }) => void;
      onopen?: () => void;
      close: () => void;
    }> = [];
    class FakeWS {
      onmessage?: (e: { data: string }) => void;
      onopen?: () => void;
      close() {}
      constructor() {
        sockets.push(this);
      }
    }
    vi.stubGlobal("WebSocket", FakeWS);

    const hub = new EventsHub();
    let sid = "sess-A";
    const { result, rerender } = renderHook(() => useEvents(50, { sessionId: sid }), {
      wrapper: ({ children }) => <EventsProvider hub={hub}>{children}</EventsProvider>,
    });

    expect(sockets).toHaveLength(1);
    act(() => {
      sockets[0].onopen?.();
      sockets[0].onmessage?.({
        data: JSON.stringify({ id: "e1", type: "session.step", session_id: "sess-A" }),
      });
    });
    expect(result.current.events).toHaveLength(1);

    sid = "sess-B";
    rerender();
    expect(result.current.events).toHaveLength(0);
  });

  it("EventsHub.checkAliveOrReconnect force-reconnects a stale CONNECTING socket and stays safe with undefined readyState FakeWS", () => {
    vi.useFakeTimers();
    const realSockets: Array<{ readyState: number; closed: boolean; close: () => void }> = [];
    class RealishWS {
      static CONNECTING = 0;
      static OPEN = 1;
      readyState = 0;
      closed = false;
      close() {
        this.closed = true;
      }
      constructor() {
        realSockets.push(this);
      }
    }
    vi.stubGlobal("WebSocket", RealishWS);

    const hub = new EventsHub();
    const unsub = hub.subscribe({});
    expect(realSockets).toHaveLength(1);

    // Before CONNECT_STALE_MS -> still connecting, must NOT force-reconnect.
    vi.advanceTimersByTime(CONNECT_STALE_MS - 1_000);
    hub.checkAliveOrReconnect();
    expect(realSockets).toHaveLength(1);

    // Past CONNECT_STALE_MS -> force-reconnects stuck CONNECTING socket!
    vi.advanceTimersByTime(2_000);
    hub.checkAliveOrReconnect();
    expect(realSockets).toHaveLength(2);
    expect(realSockets[0].closed).toBe(true);
    unsub();

    // Minimal FakeWS where readyState & WebSocket.CONNECTING are both undefined.
    const minimalSockets: Array<{ close: () => void }> = [];
    class MinimalFakeWS {
      close() {}
      constructor() {
        minimalSockets.push(this);
      }
    }
    vi.stubGlobal("WebSocket", MinimalFakeWS);
    const hub2 = new EventsHub();
    const unsub2 = hub2.subscribe({});
    expect(minimalSockets).toHaveLength(1);
    vi.advanceTimersByTime(CONNECT_STALE_MS + 1_000);
    hub2.checkAliveOrReconnect();
    expect(minimalSockets).toHaveLength(2);
    unsub2();
  });

  it("useReviews surfaces fetch errors and reloads on DaemonEpochContext bump", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        calls += 1;
        if (calls === 1) return Promise.resolve(jsonRes({ detail: "offline" }, 500));
        return Promise.resolve(jsonRes({ reviews: [makeReview({ session_id: "s1" })] }));
      }),
    );

    let epochVal = 0;
    const sessions = [makeSession({ id: "s1", status: "waiting_review" })];
    const { result, rerender } = renderHook(() => useReviews(sessions), {
      wrapper: ({ children }) => (
        <DaemonEpochContext.Provider value={epochVal}>{children}</DaemonEpochContext.Provider>
      ),
    });

    await waitFor(() => expect(result.current.error).toBeTruthy());
    epochVal = 1;
    rerender();
    await waitFor(() => expect(result.current.reviews.s1).toBeTruthy());
    expect(result.current.error).toBeNull();
  });

  it("useRemoteDownloadsPoll & CheckedWithDoubleCheck pause timers while hidden and catch up on visible; DoubleCheckOffer locks double-click", async () => {
    vi.useFakeTimers();
    const onRefresh = vi.fn();
    let dlGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/fleet/downloads")) {
          dlGets += 1;
          return Promise.resolve(jsonRes({ downloads: [], read: {} }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    setDocHidden(true);
    renderHook(() => useRemoteDownloadsPoll(true, onRefresh));
    await act(async () => {
      vi.advanceTimersByTime(REMOTE_POLL_MS * 3);
    });
    expect(dlGets).toBe(0);
    expect(onRefresh).toHaveBeenCalledTimes(0);

    // Becoming visible immediately catches up!
    await act(async () => {
      setDocHidden(false);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(dlGets).toBe(1);
    expect(onRefresh).toHaveBeenCalledTimes(1);
    cleanup();

    // CheckedWithDoubleCheck: pauses while hidden, catches up on visible, resets on token switch.
    let runCalls = 0;
    const answerDeferred = deferred<Response>();
    let answerPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/checks/double-check/run/")) {
          runCalls += 1;
          return Promise.resolve(jsonRes({ running: true }));
        }
        if (url.includes("/checks/double-check") && m === "GET") {
          return Promise.resolve(
            jsonRes({
              state: "unset",
              words: "",
              choice: null,
              offer: {
                choice: "acc1",
                model: "claude-sonnet",
                account: "primary",
                words: "Let Sonnet double-check?",
              },
            }),
          );
        }
        if (url.includes("/checks/double-check") && m === "POST") {
          answerPosts += 1;
          return answerDeferred.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    setDocHidden(true);
    const { rerender } = render(
      <CheckedWithDoubleCheck
        mark={null}
        doubleCheck={{ token: "aaaa1111", who: "Sonnet" }}
      />,
    );
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(runCalls).toBe(0);

    await act(async () => {
      setDocHidden(false);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(runCalls).toBe(1);

    rerender(
      <CheckedWithDoubleCheck
        mark={null}
        doubleCheck={{ token: "bbbb2222", who: "Sonnet" }}
      />,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(runCalls).toBe(2);
    cleanup();
    vi.useRealTimers();

    // DoubleCheckOffer same-tick double-click Yes+No fires 1 POST.
    render(<DoubleCheckOffer />);
    const yesBtn = await screen.findByRole("button", { name: /Yes, double-check/i });
    const noBtn = screen.getByRole("button", { name: /^No$/i });
    fireEvent.click(yesBtn);
    fireEvent.click(noBtn);
    expect(answerPosts).toBe(1);

    await act(async () => {
      answerDeferred.resolve(jsonRes({ note: "Turned on." }));
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/* C11-D8 (P1): Rules, Watchers & Webhooks                                    */
/* ========================================================================== */

describe("C11-D8 (P1): ReflexPage, WatchersPanel & WebhooksPanel", () => {
  it("ReflexPage gates /reflex/rules polling on view, retries rehearsals on epoch, and locks Run now", async () => {
    vi.useFakeTimers();
    let rulesGets = 0;
    let rehearsalGets = 0;
    let testPosts = 0;
    const testDeferred = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/reflex/rules/r1/test") && m === "POST") {
          testPosts += 1;
          return testDeferred.promise;
        }
        if (url.includes("/reflex/rules") && m === "GET") {
          rulesGets += 1;
          return Promise.resolve(
            jsonRes({
              rules: [
                {
                  id: "r1",
                  name: "Alert rule",
                  source: "webhook",
                  match: "deploy",
                  action: "session",
                  target: "coder",
                  task_template: "Handle change",
                  project_id: null,
                  enabled: true,
                  created_at: "2026-10-01T10:00:00Z",
                  last_fired_at: null,
                  fire_count: 0,
                },
              ],
            }),
          );
        }
        if (url.includes("/rehearsals?kind=rule")) {
          rehearsalGets += 1;
          if (rehearsalGets === 1) return Promise.resolve(jsonRes({ detail: "fail" }, 500));
          return Promise.resolve(jsonRes({ rehearsals: [] }));
        }
        return Promise.resolve(
          jsonRes({
            workflows: [],
            projects: [],
            agents: [],
            remotes: [],
            sentinels: [],
            webhooks: [],
            enabled: true,
          }),
        );
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ReflexPage />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(rulesGets).toBeGreaterThanOrEqual(1);
    expect(rehearsalGets).toBe(1);

    // Epoch bump retries failed /rehearsals?kind=rule.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ReflexPage />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(rehearsalGets).toBeGreaterThanOrEqual(2);

    // Same-tick double-click Run now (in row menu) sends 1 POST.
    fireEvent.click(screen.getByTestId("reflex-more-r1"));
    const runNowBtn = screen.getByTestId("reflex-run-now-r1");
    fireEvent.click(runNowBtn);
    fireEvent.click(runNowBtn);
    expect(testPosts).toBe(1);
    await act(async () => {
      testDeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });

    // Switch to Watchers tab -> /reflex/rules 15s polling MUST stop.
    fireEvent.click(screen.getByTestId("reflex-view-watchers"));
    await act(async () => {
      await Promise.resolve();
    });
    const beforeAdvance = rulesGets;
    await act(async () => {
      vi.advanceTimersByTime(45_000);
    });
    expect(rulesGets).toBe(beforeAdvance);
  });

  it("WatchersPanel locks Check now and WebhooksPanel locks Test with per-slug isolation", async () => {
    const pollDeferred = deferred<Response>();
    let pollPosts = 0;
    const hookADeferred = deferred<Response>();
    const hookBDeferred = deferred<Response>();
    const hookTests: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/sentinels/poll") && m === "POST") {
          pollPosts += 1;
          return pollDeferred.promise;
        }
        if (url.includes("/sentinels")) {
          return Promise.resolve(
            jsonRes({
              enabled: true,
              sentinels: [
                {
                  id: "s1",
                  name: "w1",
                  kind: "folder",
                  config: { path: "/tmp" },
                  task: "Check files",
                  agent_type: "general",
                  risk: "low",
                  enabled: true,
                  last_checked_at: null,
                },
              ],
            }),
          );
        }
        if (url.includes("/webhooks/hook-a/test") && m === "POST") {
          hookTests.push("hook-a");
          return hookADeferred.promise;
        }
        if (url.includes("/webhooks/hook-b/test") && m === "POST") {
          hookTests.push("hook-b");
          return hookBDeferred.promise;
        }
        if (url.includes("/webhooks")) {
          return Promise.resolve(
            jsonRes({
              webhooks: [
                { slug: "hook-a", name: "Hook A", event_type: "hook.a", enabled: true },
                { slug: "hook-b", name: "Hook B", event_type: "hook.b", enabled: true },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<WatchersPanel />);
    const checkNowBtn = await screen.findByRole("button", { name: /Check now/i });
    fireEvent.click(checkNowBtn);
    fireEvent.click(checkNowBtn);
    expect(pollPosts).toBe(1);
    await act(async () => {
      pollDeferred.resolve(jsonRes({ fired: 0 }));
      await Promise.resolve();
    });
    cleanup();

    render(<WebhooksPanel />);
    const testBtns = await screen.findAllByRole("button", { name: /^Test$/i });
    expect(testBtns).toHaveLength(2);

    // Same-tick double-click on Hook A -> 1 POST.
    fireEvent.click(testBtns[0]);
    fireEvent.click(testBtns[0]);
    expect(hookTests.filter((s) => s === "hook-a")).toHaveLength(1);

    // Trigger Hook B concurrently; settle Hook A first -> Hook B stays disabled!
    fireEvent.click(testBtns[1]);
    expect(hookTests.filter((s) => s === "hook-b")).toHaveLength(1);

    await act(async () => {
      hookADeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect((testBtns[1] as HTMLButtonElement).disabled).toBe(true));

    await act(async () => {
      hookBDeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/* C11-D9 (P1): Goals & Rehearsals                                            */
/* ========================================================================== */

describe("C11-D9 (P1): RehearsalReport, GoalListLine, GoalBudgetAdd, GoalMarkDone, ReportsTo & GoalContractCard", () => {
  it("RehearsalReport recovers from initial 500 on epoch bump, clears transient running-poll 500 on next 200, guards Keep, and resets on id", async () => {
    vi.useFakeTimers();
    let getCalls = 0;
    const actionDeferred = deferred<Response>();
    const actionPosts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" && url.includes("/rehearsals/reh-1/")) {
          actionPosts.push(url);
          return actionDeferred.promise;
        }
        if (url.includes("/rehearsals/reh-1")) {
          getCalls += 1;
          if (getCalls === 1) return Promise.resolve(jsonRes({ detail: "Temporary down" }, 500));
          if (getCalls === 2) {
            return Promise.resolve(
              jsonRes({
                id: "reh-1",
                status: "running",
                kind: "rule",
                name: "Watch invoices",
                summary: "Running rehearsal",
                entries: [],
              }),
            );
          }
          if (getCalls === 3) {
            return Promise.resolve(jsonRes({ detail: "Transient poll hiccup" }, 500));
          }
          return Promise.resolve(
            jsonRes({
              id: "reh-1",
              status: "ready",
              kind: "rule",
              name: "Watch invoices",
              summary: "0 drafts",
              days_left: 5,
              entries: [],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <RehearsalReport id="reh-1" />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(screen.getByRole("button", { name: /Try again/i })).toBeTruthy();

    // Daemon epoch bump 0 -> 1 auto-recovers into running state!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <RehearsalReport id="reh-1" />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20);
    });
    expect(getCalls).toBe(2);
    expect(screen.queryByText(/Temporary down/)).toBeNull();

    // Poll #1 while running fails with 500 -> transient poll error renders.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REHEARSAL_POLL_MS);
    });
    expect(getCalls).toBe(3);
    expect(screen.getByText(/Transient poll hiccup/)).toBeTruthy();

    // Poll #2 succeeds with 200 (status: "ready") -> transient poll error CLEARS and Keep it appears!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REHEARSAL_POLL_MS);
    });
    expect(getCalls).toBe(4);
    expect(screen.queryByText(/Transient poll hiccup/)).toBeNull();
    const keepBtn = screen.getByTestId("rehearsal-keep-reh-1");

    // Same-tick double-click Keep it fires only 1 POST.
    fireEvent.click(keepBtn);
    fireEvent.click(keepBtn);
    expect(actionPosts).toHaveLength(1);

    await act(async () => {
      actionDeferred.resolve(jsonRes({ id: "reh-1", status: "kept", entries: [] }));
      await Promise.resolve();
    });

    // Switching id resets stale view.
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <RehearsalReport id="reh-2" />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText("Watch invoices")).toBeNull();
  });

  it("GoalListLine refetches when goal.id changes with identical counts and recovers via Retry", async () => {
    const requestedGoals: string[] = [];
    let failGoalB = true;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        requestedGoals.push(url);
        if (url.includes("/goals/goal-a")) {
          return Promise.resolve(
            jsonRes({
              goal: {
                id: "goal-a",
                worklist: { items: { pending: [{ id: "i1", key: "Alpha item" }] } },
              },
            }),
          );
        }
        if (url.includes("/goals/goal-b")) {
          if (failGoalB) {
            failGoalB = false;
            return Promise.resolve(jsonRes({ detail: "fail" }, 500));
          }
          return Promise.resolve(
            jsonRes({
              goal: {
                id: "goal-b",
                worklist: { items: { pending: [{ id: "i2", key: "Beta item" }] } },
              },
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const identicalWorklist = { summary: { total: 1, done: 0, doing: 0, pending: 1, failed: 0 } };
    const { rerender } = render(
      <GoalListLine goal={makeGoal({ id: "goal-a", worklist: identicalWorklist })} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Show the list/i }));
    await screen.findByText("Alpha item");

    // Same counts, different goal.id -> MUST refetch goal-b!
    rerender(<GoalListLine goal={makeGoal({ id: "goal-b", worklist: identicalWorklist })} />);
    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    fireEvent.click(retryBtn);
    await screen.findByText("Beta item");
    expect(requestedGoals.some((u) => u.includes("/goals/goal-b"))).toBe(true);
  });

  it("GoalBudgetAdd, GoalMarkDone, ReportsTo reset on id change; GoalContractCard deduplicates Create, shows alert & retries /agents on epoch", async () => {
    const createDeferred = deferred<Response>();
    let goalPosts = 0;
    let agentGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/agents") && m === "GET") {
          agentGets += 1;
          return Promise.resolve(jsonRes({ dynamic: [{ name: "analyst" }] }));
        }
        if (url.endsWith("/goals") && m === "POST") {
          goalPosts += 1;
          return createDeferred.promise;
        }
        return Promise.resolve(jsonRes({ ok: true, action_id: "act-1" }));
      }),
    );

    // GoalBudgetAdd resets input when goal.id changes.
    const { rerender: rerenderBudget } = render(
      <GoalBudgetAdd
        goal={makeGoal({
          id: "g1",
          state: "paused",
          paused_reason: "Budget reached: $5.00 of $5.00.",
          budget: { max_dollars: 5 },
          spent: { dollars: 5 },
        })}
      />,
    );
    const budgetInput = screen.getByLabelText(/Budget in all/i) as HTMLInputElement;
    expect(budgetInput.value).toBe("10");
    rerenderBudget(
      <GoalBudgetAdd
        goal={makeGoal({
          id: "g2",
          state: "paused",
          paused_reason: "Budget reached: $20.00 of $20.00.",
          budget: { max_dollars: 20 },
          spent: { dollars: 20 },
        })}
      />,
    );
    expect((screen.getByLabelText(/Budget in all/i) as HTMLInputElement).value).toBe("40");
    cleanup();

    // GoalMarkDone resets on goal.id change.
    const { rerender: rerenderDone } = render(
      <GoalMarkDone goal={makeGoal({ id: "g1", can_mark_done: true })} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Mark done/i }));
    await screen.findByText(/Marked done/i);
    rerenderDone(<GoalMarkDone goal={makeGoal({ id: "g2", can_mark_done: true })} />);
    expect(screen.getByRole("button", { name: /Mark done/i })).toBeTruthy();
    cleanup();

    // ReportsTo resets stopped state on id change.
    const { rerender: rerenderRep } = render(
      <ReportsTo kind="goal" id="g1" to={{ thread_id: "th-1", title: "Main chat" }} />,
    );
    expect(screen.getByText("Main chat")).toBeTruthy();
    rerenderRep(<ReportsTo kind="goal" id="g2" to={{ thread_id: "th-2", title: "Ops chat" }} />);
    expect(screen.getByText("Ops chat")).toBeTruthy();
    cleanup();

    // GoalContractCard double-click Create sends 1 POST, error has role=alert, /agents retries on epoch.
    const { rerender: rerenderCard } = render(
      <DaemonEpochContext.Provider value={0}>
        <GoalContractCard userText="Check pricing daily" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(agentGets).toBe(1));

    const createBtn = screen.getByRole("button", { name: /Create goal/i });
    fireEvent.click(createBtn);
    fireEvent.click(createBtn);
    expect(goalPosts).toBe(1);

    await act(async () => {
      createDeferred.resolve(jsonRes({ detail: "Invalid schedule" }, 400));
      await Promise.resolve();
    });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Invalid schedule");

    rerenderCard(
      <DaemonEpochContext.Provider value={1}>
        <GoalContractCard userText="Check pricing daily" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(agentGets).toBe(2));
  });
});

/* ========================================================================== */
/* C11-D10 (P1): Settings & Safety Controls                                   */
/* ========================================================================== */

describe("C11-D10 (P1): DesktopPrograms, ToolPermissionsDrawer & MaintenanceCard", () => {
  it("DesktopPrograms reloads on the very first live desktop.acting event after mount", async () => {
    let programGets = 0;
    const sockets: Array<{
      onopen?: () => void;
      onmessage?: (e: { data: string }) => void;
      close: () => void;
    }> = [];
    class FakeWS {
      onopen?: () => void;
      onmessage?: (e: { data: string }) => void;
      close() {}
      constructor() {
        sockets.push(this);
      }
    }
    vi.stubGlobal("WebSocket", FakeWS);
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/desktop/programs")) {
          programGets += 1;
          return Promise.resolve(
            jsonRes({
              available: true,
              programs: [
                {
                  program_path: "C:\\Apps\\Code.exe",
                  publisher: "Microsoft",
                  name: "VS Code",
                  access: "read",
                  last_used_at: null,
                },
              ],
              never: [],
              never_yours: [],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const hub = new EventsHub();
    render(
      <EventsProvider hub={hub}>
        <DesktopPrograms />
      </EventsProvider>,
    );

    await screen.findByText("VS Code");
    expect(programGets).toBe(1);

    // Emit the VERY FIRST desktop.acting event -> must trigger reload()!
    await act(async () => {
      sockets[0].onopen?.();
      sockets[0].onmessage?.({
        data: JSON.stringify({ id: "ev-first-1", type: "desktop.acting" }),
      });
    });
    await waitFor(() => expect(programGets).toBe(2));
  });

  it("ToolPermissionsDrawer disables close X while saving and preserves Tool B busy when Tool A settles first", async () => {
    const reqA = deferred<Response>();
    const reqB = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
        const body = String(init?.body ?? "");
        if (body.includes("permissions.tool_a")) return reqA.promise;
        if (body.includes("permissions.tool_b")) return reqB.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );

    const onClose = vi.fn();
    render(
      <ToolPermissionsDrawer
        facts={{
          total: 2,
          overrides: [],
          all: [
            { tool: "tool_a", mode: "ask", default: "ask", deny_floor: false, web_reader: false },
            { tool: "tool_b", mode: "ask", default: "ask", deny_floor: false, web_reader: false },
          ],
        }}
        onClose={onClose}
        onSaved={vi.fn()}
      />,
    );

    const closeBtn = screen.getByRole("button", { name: /Close tool rules/i }) as HTMLButtonElement;
    const selects = screen.getAllByRole("combobox") as HTMLSelectElement[];
    expect(selects).toHaveLength(2);

    fireEvent.change(selects[0], { target: { value: "deny" } });
    fireEvent.change(selects[1], { target: { value: "deny" } });
    expect(closeBtn.disabled).toBe(true);

    // Tool A settles first; Tool B AND close X must remain disabled until Tool B settles!
    await act(async () => {
      reqA.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect(selects[0].disabled).toBe(false));
    expect(selects[1].disabled).toBe(true);
    expect(closeBtn.disabled).toBe(true);

    await act(async () => {
      reqB.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => expect(closeBtn.disabled).toBe(false));
  });

  it("MaintenanceCard disables Restart Iron Jarvis while Back up now is in flight", async () => {
    const backupReq = deferred<Response>();
    let shutdownCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/diagnostics/repair") && m === "POST") return backupReq.promise;
        if (url.includes("/shutdown") && m === "POST") {
          shutdownCalls += 1;
          return Promise.resolve(jsonRes({ ok: true }));
        }
        return Promise.resolve(jsonRes({ backups: [], set_aside: null }));
      }),
    );

    render(<MaintenanceCard />);
    const backupBtn = screen.getByRole("button", { name: /Back up now/i });
    const restartBtn = screen.getByRole("button", { name: /Restart Iron Jarvis/i }) as HTMLButtonElement;

    fireEvent.click(backupBtn);
    expect(restartBtn.disabled).toBe(true);
    fireEvent.click(restartBtn);
    expect(shutdownCalls).toBe(0);

    await act(async () => {
      backupReq.resolve(jsonRes({ ok: true, result: "backup.db" }));
      await Promise.resolve();
    });
    await waitFor(() => expect(restartBtn.disabled).toBe(false));
  });
});

/* ========================================================================== */
/* C11-D11 (P1): Skills, Browser, Agents Setup & Integrations                 */
/* ========================================================================== */

describe("C11-D11 (P1): SetupCard, SkillCurator, SuggestedSkills, JarvisBrowserCard & Integrations", () => {
  it("SetupCard DynamicRow tool catalog recovers after initial 500 via Try again", async () => {
    let toolCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/tools")) {
          toolCalls += 1;
          if (toolCalls === 1) return Promise.resolve(jsonRes({ detail: "Tools temporarily unavailable" }, 500));
          return Promise.resolve(jsonRes({ tools: [{ name: "web_search" }, { name: "read_file" }] }));
        }
        return Promise.resolve(jsonRes({ accounts: [] }));
      }),
    );

    const agent: DynamicAgentFull = {
      name: "researcher",
      description: "Researches topics",
      base_type: "general",
      system_prompt: "Research carefully",
      tools: [],
      effective_tools: ["web_search"],
    } as DynamicAgentFull;

    render(
      <YourAgentsSection
        dynamic={[agent]}
        models={[]}
        faces={{}}
        facesSupported={false}
        onChanged={vi.fn()}
        onFaceChanged={vi.fn()}
      />,
    );

    // Open edit on the dynamic agent row and switch tools mode to explicit to trigger loadCatalog().
    fireEvent.click(screen.getByRole("button", { name: /Edit the persona of "researcher"/i }));
    const explicitBtn = screen.getByRole("button", { name: /Choose specific tools/i });
    fireEvent.click(explicitBtn);

    const retryBtn = await screen.findByRole("button", { name: /Try again/i });
    fireEvent.click(retryBtn);
    await screen.findByText("read_file");
    expect(toolCalls).toBe(2);
  });

  it("SkillCurator locks row actions during Sweep now & deduplicates Sweep; SuggestedSkills locks Distill now & sibling rows", async () => {
    const sweepDeferred = deferred<Response>();
    const distillDeferred = deferred<Response>();
    const decideDeferred = deferred<Response>();
    let sweepPosts = 0;
    let distillPosts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" && url.includes("/skills/curator/run")) {
          sweepPosts += 1;
          return sweepDeferred.promise;
        }
        if (m === "POST" && url.includes("/skills/learning/distill")) {
          distillPosts += 1;
          return distillDeferred.promise;
        }
        if (m === "POST" && url.includes("/skills/learning/proposals/")) {
          return decideDeferred.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(
      <SkillCurator
        view={{
          candidates: [{ name: "old-skill", reason: "idle", days_idle: 40 }],
          archived: [],
          last_sweep_at: null,
          settings: {},
        } as never}
        onRefresh={vi.fn()}
        onSkillsChanged={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Tidy-up/i }));
    const sweepBtn = screen.getByRole("button", { name: /Run dry run|Sweep now/i });
    const pinBtn = screen.getByRole("button", { name: /Pin/i }) as HTMLButtonElement;

    fireEvent.click(sweepBtn);
    fireEvent.click(sweepBtn);
    expect(sweepPosts).toBe(1);
    expect(pinBtn.disabled).toBe(true);

    await act(async () => {
      sweepDeferred.resolve(jsonRes({ would_archive: ["old-skill"], kept: [] }));
      await Promise.resolve();
    });
    cleanup();

    render(
      <SuggestedSkills
        overview={{
          enabled: true,
          auto_approve: false,
          pending_candidates: 2,
          proposals: [
            {
              id: "prop-1",
              name: "Skill One",
              kind: "create",
              status: "pending",
              summary: "Draft 1",
              body_md: "# One",
            },
            {
              id: "prop-2",
              name: "Skill Two",
              kind: "create",
              status: "pending",
              summary: "Draft 2",
              body_md: "# Two",
            },
          ],
        } as never}
        onRefresh={vi.fn()}
        onSkillsChanged={vi.fn()}
      />,
    );

    const distillBtn = screen.getByRole("button", { name: /Distill now/i });
    fireEvent.click(distillBtn);
    fireEvent.click(distillBtn);
    expect(distillPosts).toBe(1);
    await act(async () => {
      distillDeferred.resolve(jsonRes({ distilled: 0 }));
      await Promise.resolve();
    });

    const approveBtns = screen.getAllByRole("button", { name: /^Approve$/i }) as HTMLButtonElement[];
    fireEvent.click(approveBtns[0]);
    expect(approveBtns[1].disabled).toBe(true);
    await act(async () => {
      decideDeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });

  it("JarvisBrowserCard does not stack overlapping /browser/jarvis/view fetches across intervals", async () => {
    vi.useFakeTimers();
    const slowView = deferred<Response>();
    let viewGets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/browser/jarvis/view")) {
          viewGets += 1;
          return slowView.promise;
        }
        if (url.includes("/browser/jarvis")) {
          return Promise.resolve(
            jsonRes({ running: true, access: "ask", window_open: true, sites: [] }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<JarvisBrowserCard />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(viewGets).toBe(1);

    // Advance 3 polling ticks while first fetchView is still unresolved -> still 1!
    await act(async () => {
      vi.advanceTimersByTime(VIEW_EVERY_MS * 3);
    });
    expect(viewGets).toBe(1);

    await act(async () => {
      slowView.resolve(jsonRes({ running: true, window_open: true }));
      await Promise.resolve();
    });
  });

  it("SaveAsSkillButton, ClientReview, OAuthAppForm & RestHookups deduplicate same-tick double-submits", async () => {
    const saveSkillReq = deferred<Response>();
    const clientReq = deferred<Response>();
    const oauthReq = deferred<Response>();
    const hookupReq = deferred<Response>();
    const posts: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" || m === "PATCH" || m === "PUT") {
          posts.push(url);
          if (url.includes("/skills/capture-from-turn")) return saveSkillReq.promise;
          if (url.includes("/clients/")) return clientReq.promise;
          if (url.includes("/secrets")) return oauthReq.promise;
          if (url.includes("/integrations")) return hookupReq.promise;
        }
        if (url.includes("/integrations")) {
          return Promise.resolve(
            jsonRes({
              integrations: [
                {
                  id: "crm",
                  kind: "rest",
                  name: "CRM",
                  enabled: true,
                  config: { base_url: "https://crm.example.com" },
                  required_secrets: [],
                  missing_secrets: [],
                  config_fields: [],
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    // SaveAsSkillButton
    render(<SaveAsSkillButton threadId="th-1" turnId="turn-1" />);
    const skillBtn = screen.getByTestId("reply-save-as-skill");
    fireEvent.click(skillBtn);
    fireEvent.click(skillBtn);
    expect(posts.filter((u) => u.includes("/skills/capture-from-turn"))).toHaveLength(1);
    await act(async () => {
      saveSkillReq.resolve(jsonRes({ skill_name: "invoice-flow", saved_directly: true }));
      await Promise.resolve();
    });
    cleanup();

    // ClientReview same-tick Confirm + Decline fires 1 POST.
    render(
      <ClientReview
        waiting={[
          {
            id: "client_000000000001",
            name: "Hartleys",
            folders: 2,
            work: 4,
            preTicked: true,
            evidence: [],
            rule: "",
            about: "",
            createdAt: "2026-10-01T10:00:00Z",
          },
        ]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /These are clients/i }));
    fireEvent.click(screen.getByRole("button", { name: /Not a client/i }));
    expect(posts.filter((u) => u.includes("/clients/"))).toHaveLength(1);
    await act(async () => {
      clientReq.resolve(jsonRes({ confirmed: ["c1"], skipped: [] }));
      await Promise.resolve();
    });
    cleanup();

    // OAuthAppForm double-submit saves once.
    const { unmount } = render(<OAuthAppForm provider="dropbox" appName="Dropbox" />);
    const inputs = document.querySelectorAll("input");
    fireEvent.change(inputs[0], { target: { value: "client-id-123" } });
    const saveOauth = screen.getByRole("button", { name: /Save/i });
    fireEvent.click(saveOauth);
    fireEvent.click(saveOauth);
    expect(posts.filter((u) => u.includes("/secrets"))).toHaveLength(1);
    await act(async () => {
      oauthReq.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    unmount();

    // RestHookups IntegrationCard double-click Test fires 1 POST.
    render(<RestHookups />);
    const testBtn = await screen.findByRole("button", { name: /^Test$/i });
    fireEvent.click(testBtn);
    fireEvent.click(testBtn);
    expect(posts.filter((u) => u.includes("/integrations"))).toHaveLength(1);
    await act(async () => {
      hookupReq.resolve(jsonRes({ ok: true, status: 200 }));
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/* C11-D12 (P1): SidebarChats, CodingRecordPanel, BrowserPreview, Folder/Model*/
/* ========================================================================== */

describe("C11-D12 (P1): SidebarChats, CodingRecordPanel, AgentBrowserView, FolderDefaultsPanel & ModelRoutingCard", () => {
  it("SidebarChats deduplicates same-tick double-archive on a chat row", async () => {
    const archiveDeferred = deferred<Response>();
    let archivePosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" && url.includes("/archive")) {
          archivePosts += 1;
          return archiveDeferred.promise;
        }
        if (url.includes("/chat/threads")) {
          return Promise.resolve(
            jsonRes({
              threads: [
                {
                  id: "th-arch-1",
                  title: "Weekly standup",
                  updated_at: "2026-10-01T10:00:00Z",
                },
              ],
              has_more: false,
            }),
          );
        }
        return Promise.resolve(jsonRes({ projects: [], statuses: {} }));
      }),
    );

    render(<SidebarChats />);
    await screen.findByText("Weekly standup");
    const archiveBtn = screen.getByTestId("sidebar-archive-button-th-arch-1");
    fireEvent.click(archiveBtn);
    fireEvent.click(archiveBtn);
    expect(archivePosts).toBe(1);

    await act(async () => {
      archiveDeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });

  it("CodingRecordPanel renders Try again beside exact record-panel-failed text & auto-recovers on epoch bump", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/build/scoreboard")) {
          calls += 1;
          if (calls <= 2) return Promise.resolve(jsonRes({ detail: "fail" }, 500));
          return Promise.resolve(
            jsonRes({
              folder: "/repo",
              rows: [],
              members: [],
              sentence: "No runs yet.",
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <CodingRecordPanel folder="/repo" open onClose={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    const failed = await screen.findByTestId("record-panel-failed");
    expect(failed.textContent).toBe("The record could not be read just now.");
    const retryBtn = screen.getByTestId("record-panel-retry");
    fireEvent.click(retryBtn);
    await waitFor(() => expect(calls).toBe(2));

    // Daemon epoch bump auto-recovers!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <CodingRecordPanel folder="/repo" open onClose={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("No runs yet.");
  });

  it("AgentBrowserView clears Session A screenshot immediately on threadId switch and recovers transient 500 on epoch bump", async () => {
    const bPending = deferred<Response>();
    let bCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = reqUrl(input);
        if (url.includes("/build/sessions/thr-a/browser")) {
          return Promise.resolve(
            jsonRes({
              view: {
                open: true,
                where: "localhost:3000/a",
                shot: true,
                shot_at: "2026-10-01T10:00:00Z",
                at: "2026-10-01T10:00:00Z",
              },
            }),
          );
        }
        if (url.includes("/build/sessions/thr-b/browser")) {
          bCalls += 1;
          if (bCalls === 1) return bPending.promise;
          return Promise.resolve(
            jsonRes({
              view: {
                open: true,
                where: "localhost:3000/b",
                shot: true,
                shot_at: "2026-10-01T10:01:00Z",
                at: "2026-10-01T10:01:00Z",
              },
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <AgentBrowserView threadId="thr-a" />
      </DaemonEpochContext.Provider>,
    );
    const shotA = await screen.findByTestId("agent-browser-shot");
    expect(shotA.getAttribute("src")).toContain("thr-a");

    // Switching to thr-b must immediately clear thr-a's screenshot (zero flash!).
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <AgentBrowserView threadId="thr-b" />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByTestId("agent-browser-shot")).toBeNull();

    // Transient 500 on thr-b must NOT permanently suppress; epoch bump recovers!
    await act(async () => {
      bPending.resolve(jsonRes({ detail: "500" }, 500));
      await Promise.resolve();
    });
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <AgentBrowserView threadId="thr-b" />
      </DaemonEpochContext.Provider>,
    );
    const shotB = await screen.findByTestId("agent-browser-shot");
    expect(shotB.getAttribute("src")).toContain("thr-b");
  });

  it("FolderDefaultsPanel deduplicates Save and ModelRoutingCard reloads /models on epoch bump", async () => {
    const saveDeferred = deferred<Response>();
    let saveCalls = 0;
    let modelCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (url.includes("/folders/defaults") && (m === "PUT" || m === "POST" || m === "PATCH")) {
          saveCalls += 1;
          return saveDeferred.promise;
        }
        if (url.includes("/folders/defaults")) {
          return Promise.resolve(jsonRes({ defaults: { code: null, tool: null } }));
        }
        if (url.includes("/models")) {
          modelCalls += 1;
          return Promise.resolve(jsonRes({ models: [{ provider: "anthropic", model: "claude-sonnet" }] }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(
      <FolderDefaultsPanel
        folder="/repo"
        view="code"
        describe={(d) => d.model ?? ""}
        current={{ model: "claude" } as never}
        testId="fd-panel"
      />,
    );
    const useBtn = await screen.findByTestId("fd-panel-use");
    fireEvent.click(useBtn);
    fireEvent.click(useBtn);
    expect(saveCalls).toBe(1);
    await act(async () => {
      saveDeferred.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    cleanup();

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ModelRoutingCard
          form={{}}
          availableKeys={new Set(["routing_tiers_json"])}
          onChange={vi.fn()}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(modelCalls).toBe(1));
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ModelRoutingCard
          form={{}}
          availableKeys={new Set(["routing_tiers_json"])}
          onChange={vi.fn()}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(modelCalls).toBe(2));
  });
});

/* ========================================================================== */
/* C11-D13 (P2): IME Composition Guards & SessionFeedback Prop-Switch Reset   */
/* ========================================================================== */

describe("C11-D13 (P2): IME composition guards on Enter inputs & SessionFeedback reset", () => {
  it("blocks Enter during IME composition (isComposing / keyCode 229) and submits on plain Enter across representative surfaces", async () => {
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = reqUrl(input);
        const m = reqMethod(init);
        if (m === "POST" || m === "PUT" || m === "PATCH") {
          posts.push(url);
        }
        if (url.includes("/build/pi/config")) {
          return Promise.resolve(
            jsonRes({
              providers: [],
              settings: { packages: [] },
              local_providers: [],
            }),
          );
        }
        return Promise.resolve(jsonRes({ ok: true, id: "m-new", text: "Keep concise" }));
      }),
    );

    // 1. PreferenceSuggestion
    render(
      <PreferenceSuggestion
        suggestion={{
          id: "pref-1",
          text: "Keep concise",
          state: "open",
          count: 2,
          since: "2026-10-01T10:00:00Z",
          quotes: [],
        }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const prefInput = screen.getByTestId("pref-suggestion-input");
    fireEvent.keyDown(prefInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(prefInput, { key: "Enter", keyCode: 229 });
    expect(posts.filter((u) => u.includes("/memory/preferences/pref-1/keep"))).toHaveLength(0);
    fireEvent.keyDown(prefInput, { key: "Enter" });
    await waitFor(() =>
      expect(posts.filter((u) => u.includes("/memory/preferences/pref-1/keep"))).toHaveLength(1),
    );
    cleanup();

    // 2. SessionFeedback (IME guard + sessionId-switch reset!)
    const { rerender: rerenderFb } = render(<SessionFeedback sessionId="sf-1" />);
    fireEvent.click(screen.getByRole("button", { name: /Nailed it/i }));
    const fbInput = screen.getByPlaceholderText(/keep summaries to 3 bullets/i);
    fireEvent.change(fbInput, { target: { value: "Great job" } });
    fireEvent.keyDown(fbInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(fbInput, { key: "Enter", keyCode: 229 });
    expect(posts.filter((u) => u.includes("/sessions/sf-1/feedback"))).toHaveLength(0);
    fireEvent.keyDown(fbInput, { key: "Enter" });
    await screen.findByText(/Thanks\. I'll remember that for next time\./);

    // Switching sessionId must reset done/rating/comment cleanly.
    rerenderFb(<SessionFeedback sessionId="sf-2" />);
    expect(screen.getByRole("button", { name: /Nailed it/i })).toBeTruthy();
    expect((screen.getByPlaceholderText(/keep summaries to 3 bullets/i) as HTMLInputElement).value).toBe("");
    cleanup();

    // 3. PreferenceSections inline editor
    const onSaveApply = vi.fn();
    render(
      <PreferenceSections
        view={{
          kept: [{ id: "p1", text: "Be brief", origin: "user", source: "user", quotes: [] }],
          suggested: [],
          never: [],
          scanSources: [],
        } as never}
        onChanged={vi.fn()}
        apply={onSaveApply}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Edit/i }));
    const editInput = screen.getByTestId("prefs-edit-input");
    fireEvent.change(editInput, { target: { value: "Be very brief" } });
    fireEvent.keyDown(editInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(editInput, { key: "Enter", keyCode: 229 });
    expect(posts.filter((u) => u.includes("/memory/preferences/p1"))).toHaveLength(0);
    fireEvent.keyDown(editInput, { key: "Enter" });
    await waitFor(() =>
      expect(posts.filter((u) => u.includes("/memory/preferences/p1"))).toHaveLength(1),
    );
    cleanup();

    // 4. MissionOutput followup input (Safari/WebKit keyCode 229 guard)
    render(
      <MissionOutput
        view={makeMissionView("m-ime", "completed")}
        liveStore={makeLiveStore()}
        objective="Obj"
        onChanged={vi.fn()}
        onOpen={vi.fn()}
      />,
    );
    const follow = screen.getByTestId("mission-followup-input");
    fireEvent.change(follow, { target: { value: "Add tests" } });
    fireEvent.keyDown(follow, { key: "Enter", keyCode: 229 });
    expect(posts.filter((u) => u.includes("/sessions/m-ime/continue"))).toHaveLength(0);
    fireEvent.keyDown(follow, { key: "Enter" });
    await waitFor(() =>
      expect(posts.filter((u) => u.includes("/sessions/m-ime/continue"))).toHaveLength(1),
    );
    cleanup();

    // 5. PiConfigModal packages input
    render(<PiConfigModal open onClose={vi.fn()} />);
    const settingsTab = await screen.findByTestId("pi-config-tab-settings");
    fireEvent.click(settingsTab);
    const pkgInput = await screen.findByTestId("pi-settings-package-input");
    fireEvent.change(pkgInput, { target: { value: "npm:my-pkg" } });
    fireEvent.keyDown(pkgInput, { key: "Enter", isComposing: true });
    fireEvent.keyDown(pkgInput, { key: "Enter", keyCode: 229 });
    expect(screen.queryByText("npm:my-pkg")).toBeNull();
    fireEvent.keyDown(pkgInput, { key: "Enter" });
    await screen.findByText("npm:my-pkg");
  });

  it("pins IME isComposing + keyCode === 229 guards across all 14 listed files", () => {
    const imeFiles = [
      "components/chat/PreferenceSuggestion.tsx",
      "components/SessionFeedback.tsx",
      "components/agents/SetupCard.tsx",
      "components/workflow/WorkflowCanvas.tsx",
      "components/memory/PreferenceSections.tsx",
      "components/terminal/PaneRail.tsx",
      "components/terminal/TerminalPane.tsx",
      "components/terminal/DirectoryTree.tsx",
      "components/harness/HarnessSession.tsx",
      "components/harness/HarnessSidebar.tsx",
      "components/buildCode/BuildCodeView.tsx",
      "components/buildCode/PiConfigModal.tsx",
      "app/schedules/page.tsx",
      "components/agents/mission/MissionOutput.tsx",
    ];
    for (const rel of imeFiles) {
      const src = readFileSync(resolve(__dirname, "..", rel), "utf8");
      expect(src, `${rel} must guard isComposing`).toMatch(/isComposing/);
      expect(src, `${rel} must guard keyCode 229`).toMatch(/keyCode\s*[!=]==\s*229/);
    }
  });
});

/* ========================================================================== */
/* C11-D14 (P2): Verified Zero-Collision Plain-English Copy Sweep             */
/* ========================================================================== */

describe("C11-D14 (P2): Zero spaced em/en dashes across the 21 collision-free cleaned copy strings", () => {
  it("replaces all 21 collision-free spaced em-dash strings cleanly while preserving pinned strings", () => {
    const expectedClean: Array<[string, RegExp[]]> = [
      [
        "app/reflex/page.tsx",
        [
          /Enabled\. Click to disable/,
          /Disabled\. Click to enable/,
          /Rule saved\. The change applies to the next signal\./,
          /No remote agents yet\. Add one on the/,
          /Grounds the run in that project's context\./,
          /Every fired rule still runs through the normal permission engine\.\s+Nothing acts\s+unreviewed\./,
          /workflow: runs a saved\s+multi-step process/,
          // L1857 (`agent — Jarvis takes the task\n on this PC`) is pinned by one-word-wave-e-review-v1455.test.ts:18.
          /agent — Jarvis takes the task\s+on this PC/,
          /Calendar polling on\. Upcoming events will fire matching rules\./,
          /Let the world start the work\. These sources fire the same rules above; each still runs/,
          /•••••• saved\. Paste a new URL to replace/,
        ],
      ],
      [
        "components/reflex/WatchersPanel.tsx",
        [
          /Its first check records a baseline, so pre-existing files never fire\./,
          /The name is the watcher's key\. Delete and re-add to rename it/,
          /Carried onto the suggestion\. A noticed change is never marked high risk\./,
          /Adding never scans or fires\. The first check records a baseline/,
        ],
      ],
      [
        "components/skills/SuggestedSkills.tsx",
        [
          /After a task finishes, draft a reusable skill from what worked\. You review every draft here\./,
          /As tasks finish, Iron Jarvis drafts skills from what worked\. They show up here for your review\./,
        ],
      ],
      [
        "components/SessionFeedback.tsx",
        [
          /Thanks\. I&apos;ll remember that for next time\./,
          /Your call helps me get better\. Was this run helpful\?/,
          /e\.g\. keep summaries to 3 bullets \(optional, but I learn fast from it\)/,
        ],
      ],
      [
        "components/agents/world/TeamEditor.tsx",
        [
          /Nobody yet\. Add a suggestion or anyone from your agents below\./,
          /The team applies to the next objective you start in this project\. Jarvis hands\s+that work only to these agents\./,
        ],
      ],
      [
        "components/ReviewPanel.tsx",
        [/Approved: merged \$\{res\?\.merged \?\? ""\}/],
      ],
    ];

    for (const [rel, patterns] of expectedClean) {
      const src = readFileSync(resolve(__dirname, "..", rel), "utf8");
      for (const rx of patterns) {
        expect(src, `${rel} should contain cleaned copy matching ${rx}`).toMatch(rx);
      }
    }

    // Files whose user-visible copy now has zero spaced em/en dashes at all
    // (SuggestedSkills.tsx intentionally keeps its pinned line "No suggestions to review right now — ").
    for (const rel of [
      "components/SessionFeedback.tsx",
      "components/agents/world/TeamEditor.tsx",
      "components/ReviewPanel.tsx",
    ]) {
      const copy = readableCopy(rel);
      const hits = copy.filter((s) => /\s[—–]\s/.test(s.text)).map((s) => `${s.line}:${s.text}`);
      expect(hits, `${rel} has leftover spaced dashes: ${hits.join(" | ")}`).toEqual([]);
    }
  });
});
