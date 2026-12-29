/**
 * Cycle 18 Track 18D (`doer-c18-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 15 verified Track 18D findings (`C18-D1`..`C18-D15`) against real React
 * components, real `lib/api.ts` over stubbed `fetch`, real `EventsHub`/`EventsProvider`,
 * real `DaemonEpochContext`, real `useDictation`, real `acquirePaneHost`, and React 19
 * commit-before-passive-effect (`useLayoutEffect`) & StrictMode probes:
 *   1.  C18-D1  (P0): `buildGit`, `nightShift`, `nightIssues` (`issueLink`), `updateChannel`,
 *       `CodingCard`, `HarnessBranch`, `ReplyGit`, `LastNightList`, `UpdateChannelChoice`
 *       URL sanitization + `HoldThisVersion` React 19 mount-effect safety.
 *   2.  C18-D2  (P0): `SourcesRow` & `extractWebSources` + terminal `paneHost.ts` link
 *       activation gated through `safeExternalUrl`.
 *   3.  C18-D3  (P0): `ApprovalCard` React 19 passive-effect mount safety (`prevApprovalIdRef`)
 *       + unmount `reqIdRef` cleanup.
 *   4.  C18-D4  (P1): `NotificationBell` `BusyRunsRow` & `AgentApprovalRow` React 19 mount
 *       safety (`prevAskIdRef`) + cold-start `useDaemonEpoch()` retry on "While you were away".
 *   5.  C18-D5  (P1): `CodeAskCard` & `SessionControls` (`BackgroundWorkList`, `McpRowMenu`,
 *       `McpReloadButton`, `openableSignIn`) mount safety, unmount cleanup & URL validation.
 *   6.  C18-D6  (P1): `projects/[id]`, `sessions/[id]`, `ConnectorSetupModal`, `SecretPasteNotice`
 *       React 19 mount-effect safety + `SecretPasteNotice` cold-start `/settings/schema` retry.
 *   7.  C18-D7  (P1): `PaletteDoIt` & `ChatBesidePanel` pre-stream Stop cancellation + StrictMode
 *       remount recovery.
 *   8.  C18-D8  (P1): `HarnessTeam` cold-start recovery (network error never hides Team; only
 *       404 hides), cross-folder `folderTeam` clearing, synchronous `busyRef` & `genRef` guards.
 *   9.  C18-D9  (P1): `BuildCodeView` synchronous ref locks & cross-session `genRef`/`sessionIdRef`
 *       guards on `closeTool`, `restartCli`, `continueCut`, `cancelWait`, `openInTerminal`, `archive`.
 *  10.  C18-D10 (P1): `TerminalPane` (`LaunchToolsDialog`) cold-start `/browser/status` retry
 *       + synchronous `openBusyRef` / `mountedRef` launch guard.
 *  11.  C18-D11 (P1): `ConnectDoors` cross-tab clobber, ABA (`anthropic -> openai -> anthropic`),
 *       and unmount guard across `rescan`, `connectOllama`, `connectKey`.
 *  12.  C18-D12 (P1): `TimeTravelFeed` hidden-tab live audit refetch deferral (`visibilitychange`
 *       flush) + synchronous `loadingMoreRef` pagination lock.
 *  13.  C18-D13 (P1): `creative/page.tsx` `MakePlayable` cross-video transcode clobber guard,
 *       double-submit lock, cold-start probe retry, and `createSubfolder` synchronous lock.
 *  14.  C18-D14 (P1): `useDictation` utterance-order clip commit serialization, `clipInFlightRef`
 *       counter, `resetGenRef` stale-clip drop, and `srcRef` AudioNode disconnect on teardown.
 *  15.  C18-D15 (P1): Destructive/create double-submit locks & `mountedRef` guards in
 *       `sessions/page.tsx`, `ToolsPage.tsx`, `AddPack.tsx`, and `reflex/page.tsx`.
 */
import React, { useLayoutEffect, useRef } from "react";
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

/* ---- hoisted mocks -------------------------------------------------------- */

const navState = vi.hoisted(() => ({
  params: { id: "proj-a" } as Record<string, string>,
  pathname: "/projects/proj-a",
  search: "",
  push: vi.fn(),
  replace: vi.fn(),
  back: vi.fn(),
}));

const daemonState = vi.hoisted(() => ({
  health: null as Record<string, unknown> | null,
  online: true,
  checking: false,
  starting: false,
  unauthorized: false,
  requestError: null as string | null,
  connected: true,
  provided: true,
  refresh: vi.fn(),
}));

const streamMock = vi.hoisted(() => ({
  calls: [] as Record<string, unknown>[],
  aborts: 0,
  nextResult: { reply: "Done." } as Record<string, unknown>,
  gate: null as null | { promise: Promise<void>; resolve: () => void },
}));

const modalState = vi.hoisted(() => ({
  sync: false,
}));

vi.mock("@/components/Modal", async (orig) => {
  const real = await orig<typeof import("@/components/Modal")>();
  return {
    ...real,
    Modal: (props: Parameters<typeof real.Modal>[0]) => {
      if (modalState.sync) {
        return (
          <div role="dialog" aria-label={props.label} data-testid={props.testId}>
            {props.children}
          </div>
        );
      }
      return real.Modal(props);
    },
  };
});

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: navState.push, replace: navState.replace, back: navState.back }),
  usePathname: () => navState.pathname,
  useSearchParams: () => new URLSearchParams(navState.search),
  useParams: () => navState.params,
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

vi.mock("react-markdown", () => ({
  default: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

vi.mock("remark-gfm", () => ({
  default: () => {},
}));

vi.mock("@dnd-kit/core", () => ({
  useDraggable: () => ({
    attributes: {},
    listeners: {},
    setNodeRef: () => {},
    isDragging: false,
  }),
}));

vi.mock("framer-motion", async () => {
  const actual = await vi.importActual<typeof import("framer-motion")>("framer-motion");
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
  ]);
  const cache = new Map<string, React.ForwardRefExoticComponent<Record<string, unknown>>>();
  const makeTag = (tag: string) => {
    const existing = cache.get(tag);
    if (existing) return existing;
    const Comp = React.forwardRef<HTMLElement, Record<string, unknown>>(({ children, ...rest }, ref) => {
      const clean: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(rest)) {
        if (!MOTION_ONLY.has(k)) clean[k] = v;
      }
      return React.createElement(tag, { ...clean, ref }, children as React.ReactNode);
    });
    cache.set(tag, Comp);
    return Comp;
  };
  const motionProxy = new Proxy({} as Record<string, unknown>, {
    get: (_t, key) => makeTag(String(key)),
  });
  return {
    ...actual,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
    m: motionProxy,
    motion: motionProxy,
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => daemonState,
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "denied" as const,
    notify: vi.fn(),
  }),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: class StreamError extends Error {
    partial = "";
  },
  useLiveText: () => "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    run: async (body: Record<string, unknown>) => {
      streamMock.calls.push(body);
      if (streamMock.gate) await streamMock.gate.promise;
      return streamMock.nextResult;
    },
    abort: () => {
      streamMock.aborts += 1;
    },
  }),
}));

vi.mock("@/components/VoiceInput", () => ({
  VoiceInput: () => null,
  appendDictation: (text: string, chunk: string) => (text ? `${text} ${chunk}` : chunk),
}));

vi.mock("@/components/FilePickerModal", () => ({
  FilePickerModal: () => null,
}));

vi.mock("@/components/projects/ProjectTasks", () => ({
  ProjectTasks: () => <div data-testid="mock-project-tasks" />,
  useProjectTasksCount: () => 0,
}));

vi.mock("@/components/projects/ProjectKnowledge", () => ({
  ProjectKnowledge: () => <div data-testid="mock-project-knowledge" />,
}));

vi.mock("@/components/projects/ProjectDeliverables", () => ({
  ProjectDeliverables: () => <div data-testid="mock-project-deliverables" />,
}));

vi.mock("@/components/projects/ProjectChats", () => ({
  ProjectChats: () => <div data-testid="mock-project-chats" />,
}));

vi.mock("@/components/projects/ProjectMemoryPanel", () => ({
  ProjectMemoryPanel: () => <div data-testid="mock-project-memory" />,
}));

vi.mock("@/components/sessions/SessionFiles", () => ({
  SessionFiles: () => null,
}));

vi.mock("@/components/sessions/TeamTree", () => ({
  TeamTree: () => null,
}));

vi.mock("@/components/sessions/LiveRunStream", () => ({
  useLiveRunStream: () => ({
    entries: [],
    phase: null,
    connected: false,
    done: false,
    error: null,
  }),
}));

vi.mock("@/components/sessions/ApprovalCard", () => ({
  ApprovalCard: () => null,
}));

/* ---- real module imports -------------------------------------------------- */

import { __resetApiCache, cacheSet } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { EventsHub, EventsProvider } from "@/lib/useEvents";
import { createPr, decodeBranchStatus, decodePr, decodeSessionGit } from "@/lib/buildGit";
import { decodeRow, openNightPullRequest } from "@/lib/nightShift";
import { issueLink } from "@/lib/nightIssues";
import { asHoldView } from "@/lib/updateChannel";
import { useDictation } from "@/lib/useDictation";
import { CodingCard } from "@/components/kanban/CodingCard";
import { BranchView } from "@/components/harness/HarnessBranch";
import { ReplyGit } from "@/components/buildCode/ReplyGit";
import { LastNightList } from "@/components/harness/LastNightList";
import { UpdateChannelChoice, type ChannelBridge } from "@/components/settings/UpdateChannelChoice";
import { SourcesRow, extractWebSources } from "@/components/chat/SourcesRow";
import { acquirePaneHost, resetPaneHostsForTests } from "@/components/terminal/paneHost";
import { ApprovalCard, type ApprovalAsk } from "@/components/chat/ApprovalCard";
import {
  AgentApprovalRow,
  BusyRunsRow,
  NotificationBell,
  type BusyRunsAsk,
  type PendingAgentApproval,
} from "@/components/NotificationBell";
import { CodeAskCard } from "@/components/buildCode/CodeAskCard";
import {
  BackgroundWorkList,
  McpReloadButton,
  McpRowMenu,
  openableSignIn,
} from "@/components/buildCode/SessionControls";
import ProjectDetailPage from "@/app/projects/[id]/page";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { ConnectorSetupModal, type ConnectorSetupItem } from "@/components/plugins/ConnectorSetupModal";
import { SecretPasteNotice } from "@/components/chat/SecretPasteNotice";
import { PaletteDoIt } from "@/components/PaletteDoIt";
import { ChatBesidePanel } from "@/components/ChatBesidePanel";
import { TeamControl } from "@/components/harness/HarnessTeam";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { LaunchToolsDialog } from "@/components/terminal/TerminalPane";
import { ConnectDoors } from "@/components/onboarding/ConnectDoors";
import { TimeTravelFeed } from "@/components/TimeTravelFeed";
import CreativePage from "@/app/creative/page";
import SessionsPage from "@/app/sessions/page";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import { AddPack } from "@/components/tools/AddPack";
import ReflexPage from "@/app/reflex/page";

/* ---- test utilities ------------------------------------------------------- */

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function reqUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.toString();
  return input.url;
}

/**
 * Fires an action synchronously during React 19's `useLayoutEffect` commit
 * phase — strictly BEFORE passive `useEffect` hooks flush on initial mount.
 * Any unguarded `useEffect([key])` reset clobbers the in-flight click and
 * makes the test fail.
 */
function LayoutEffectTrigger({
  onLayout,
  children,
}: {
  onLayout: (container: HTMLDivElement) => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const firedRef = useRef(false);
  useLayoutEffect(() => {
    if (firedRef.current || !ref.current) return;
    firedRef.current = true;
    onLayout(ref.current);
  }, [onLayout]);
  return <div ref={ref}>{children}</div>;
}

class FakeWS {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeWS[] = [];
  readyState = 0;
  url: string;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWS.instances.push(this);
  }
  open() {
    this.readyState = FakeWS.OPEN;
    this.onopen?.();
  }
  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
  send(data: string) {
    this.sent.push(data);
  }
  close(code = 1000) {
    this.readyState = FakeWS.CLOSED;
    this.onclose?.({ code });
  }
}

beforeEach(() => {
  __resetApiCache();
  modalState.sync = false;
  navState.params = { id: "proj-a" };
  navState.pathname = "/projects/proj-a";
  navState.search = "";
  navState.push.mockReset();
  navState.replace.mockReset();
  navState.back.mockReset();
  daemonState.health = null;
  daemonState.online = true;
  daemonState.connected = true;
  daemonState.refresh.mockReset();
  streamMock.calls = [];
  streamMock.aborts = 0;
  streamMock.nextResult = { reply: "Done." };
  streamMock.gate = null;
  FakeWS.instances = [];
  vi.stubGlobal("WebSocket", FakeWS);
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
});

afterEach(() => {
  cleanup();
  resetPaneHostsForTests();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* ========================================================================== */
/*  C18-D1 (P0): PR / Compare / Actions URL XSS & issueLink spoofing          */
/* ========================================================================== */

describe("C18-D1: PR/compare/actions URL sanitization, issueLink host check & HoldThisVersion mount safety", () => {
  it("decoders reject javascript:, http:, userinfo, triple-slash, backslash, control chars & attacker lookalike hosts", () => {
    for (const bad of [
      "javascript:alert(1)",
      "http://github.com/acme/repo/pull/1",
      "https://user:pass@evil.com/pull/1",
      "https://@evil.com/pull/1",
      "https:///evil.com/pull/1",
      "https://evil.com\\foo/pull/1",
      "https://github.com/acme/repo/pull/1\nfoo",
    ]) {
      expect(decodeSessionGit({ branch: "feat", pr_url: bad })?.prUrl, bad).toBe("");
      expect(decodeBranchStatus({ compare_url: bad })?.compareUrl, bad).toBe("");
      expect(decodePr({ url: bad })?.url, bad).toBe("");
      expect(
        decodeRow({ id: "r1", folder: "C:\\w", words: "fix", state: "done", session: { pr_url: bad } })
          ?.session.prUrl,
        bad,
      ).toBe("");
      expect(
        asHoldView({ version: "1.825.0", can_run: false, reason: "no gh", command: "gh", actions_url: bad })
          ?.actions_url,
        bad,
      ).toBe("");
    }

    expect(decodeSessionGit({ branch: "feat", pr_url: "https://github.com/acme/repo/pull/42" })?.prUrl).toBe(
      "https://github.com/acme/repo/pull/42",
    );
    expect(
      decodeBranchStatus({ compare_url: "https://github.com/acme/repo/compare/main...feat" })?.compareUrl,
    ).toBe("https://github.com/acme/repo/compare/main...feat");
    expect(decodePr({ url: "https://github.com/acme/repo/pull/7" })?.url).toBe(
      "https://github.com/acme/repo/pull/7",
    );
    expect(
      decodeRow({
        id: "r1",
        folder: "C:\\w",
        words: "fix",
        state: "done",
        session: { pr_url: "https://github.com/acme/repo/pull/9" },
      })?.session.prUrl,
    ).toBe("https://github.com/acme/repo/pull/9");
    expect(
      asHoldView({
        version: "1.825.0",
        can_run: false,
        reason: "no gh",
        command: "gh",
        actions_url: "https://github.com/acme/repo/actions/workflows/stable.yml",
      })?.actions_url,
    ).toBe("https://github.com/acme/repo/actions/workflows/stable.yml");

    // issueLink host spoofing bypasses (including empty/malformed DNS labels)
    for (const spoof of [
      "https://github.evil.com/a/b/issues/12",
      "https://notgithub.attacker.org/a/b/issues/9",
      "https://evilgithub.com/a/b/issues/9",
      "https://.github.com/a/b/issues/1",
      "https://a..github.com/a/b/issues/1",
      "https://-a.github.com/a/b/issues/1",
      "https://a-.github.com/a/b/issues/1",
      "https://user:pass@github.com/a/b/issues/9",
      "https://github.com/a/b/issues/9?redirect=evil",
      "https://github.com/a/b/issues/9#frag",
      "https://github.com:8443/a/b/issues/9",
      "http://github.com/a/b/issues/12",
      "javascript:alert(1)",
    ]) {
      expect(issueLink(spoof), spoof).toBe("");
    }
    expect(issueLink("https://github.com/acme/proj/issues/12")).toBe(
      "https://github.com/acme/proj/issues/12",
    );
    expect(issueLink("https://ghe.github.com/acme/proj/issues/12")).toBe(
      "https://ghe.github.com/acme/proj/issues/12",
    );
  });

  it("createPr and openNightPullRequest sanitize returned PR URLs through safeHttpsUrl", async () => {
    const badPrUrls = [
      "javascript:alert(1)",
      "http://github.com/acme/repo/pull/1",
      "https://user:pass@evil.com/pull/1",
      "https:///evil.com/pull/1",
      "https://evil.com\\foo",
      "https://@evil.com/pull/1",
      "https://github.com/acme/repo/pull/1\nfoo",
    ];
    for (const bad of badPrUrls) {
      vi.stubGlobal(
        "fetch",
        vi.fn((input: RequestInfo | URL) => {
          if (reqUrl(input).endsWith("/pr")) return Promise.resolve(jsonRes({ url: bad, number: 5 }));
          return Promise.resolve(jsonRes({ pr_draft: { title: "Fix", body: "" } }));
        }),
      );
      expect((await createPr("s1", "Fix", "body")).url, `createPr(${bad})`).toBe("");
      expect(await openNightPullRequest("th1"), `openNightPullRequest(${bad})`).toBe("");
    }

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).endsWith("/pr")) {
          return Promise.resolve(jsonRes({ url: "https://github.com/acme/repo/pull/11", number: 11 }));
        }
        return Promise.resolve(jsonRes({ pr_draft: { title: "Fix", body: "" } }));
      }),
    );
    expect(await createPr("s1", "Fix", "body")).toEqual({
      url: "https://github.com/acme/repo/pull/11",
      number: 11,
    });
    expect(await openNightPullRequest("th1")).toBe("https://github.com/acme/repo/pull/11");
  });

  it("defensively suppresses unsafe PR/compare/actions links even when passed directly to JSX components", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/build/night/summaries")) {
          return Promise.resolve(
            jsonRes({
              nights: [
                {
                  night: "2026-12-28",
                  label: "Last night",
                  rows: [
                    {
                      id: "row-bad",
                      thread_id: "th-bad",
                      title: "Fix bug",
                      folder: "C:\\w",
                      folder_name: "w",
                      branch: "ij/fix",
                      state: "done",
                      commit: { sha: "abc1234", subject: "Fix bug" },
                      session: { exists: true, has_branch: true, pushed: false, pr_url: "javascript:alert(1)" },
                    },
                  ],
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    // CodingCard
    const { rerender } = render(
      <CodingCard
        card={{
          id: "tool:1",
          kind: "tool",
          lane: "ready",
          title: "Card",
          tool: "codex",
          folder: "C:\\w",
          folder_name: "w",
          branch: "ij/x",
          pr: { url: "javascript:alert(1)", number: "12", checks: "passing" },
          check: "",
          why: "Ready.",
          at: "",
          session_id: "s1",
        }}
      />,
    );
    expect(screen.queryByTestId("coding-card-pr")).toBeNull();
    rerender(
      <CodingCard
        card={{
          id: "tool:1",
          kind: "tool",
          lane: "ready",
          title: "Card",
          tool: "codex",
          folder: "C:\\w",
          folder_name: "w",
          branch: "ij/x",
          pr: { url: "https://github.com/o/r/pull/12", number: "12", checks: "passing" },
          check: "",
          why: "Ready.",
          at: "",
          session_id: "s1",
        }}
      />,
    );
    const cardLink = screen.getByTestId("coding-card-pr");
    expect(cardLink.getAttribute("href")).toBe("https://github.com/o/r/pull/12");
    expect(cardLink.getAttribute("rel")).toBe("noopener noreferrer");
    cleanup();

    // BranchView (HarnessBranch) with raw unvalidated prUrl prop
    render(
      <BranchView
        sessionId="s-hb"
        refreshKey={0}
        git={{
          branch: "ij/x",
          base: "main",
          baseCommit: "abc",
          worktree: "C:\\w",
          checkout: "C:\\w",
          repo: "C:\\w",
          merged: false,
          mergedInto: "",
          removed: false,
          prUrl: "javascript:alert(1)",
        }}
      />,
    );
    expect(screen.queryByTestId("branch-pr-link")).toBeNull();
    cleanup();

    // ReplyGit with raw malicious prUrl & compareUrl
    render(
      <ReplyGit
        sessionId="s-rg"
        readKey="k1"
        prUrl="javascript:alert(1)"
        api={{
          getGit: async () => ({
            kind: "folder",
            repo: "C:\\w",
            branch: "feat",
            main: "main",
            onMain: false,
            ahead: 1,
            uncommitted: 0,
            unpushed: 0,
            pushed: true,
            remote: "origin",
            remoteHost: "github.com",
            note: "",
            files: [],
            more: 0,
            draft: "",
            prDraft: { title: "Fix", body: "" },
            canPr: true,
            prNote: "",
            prUrl: "javascript:alert(1)",
            compareUrl: "https://user:pass@evil.com/compare",
            gh: { installed: false, signedIn: false, note: "Sign in" },
            status: null,
          }),
          commit: async () => ({ sha: "a", subject: "b", note: "", files: 1 }),
          openPr: async () => ({ url: "javascript:alert(1)", number: 1 }),
          push: async () => ({ branch: "feat", remote: "origin" }),
        }}
      />,
    );
    await waitFor(() => expect(screen.queryByTestId("code-git-pr-fallback")).toBeTruthy());
    expect(screen.queryByTestId("code-git-compare")).toBeNull();
    expect(screen.queryByTestId("code-git-pr-link")).toBeNull();
    cleanup();

    // LastNightList rejects malicious pr_url AND keeps Push + Open PR buttons consistent
    render(<LastNightList onOpenSession={() => {}} />);
    await screen.findByText("Fix bug");
    expect(screen.queryByTestId("last-night-pr-link-row-bad")).toBeNull();
    expect(screen.getByTestId("last-night-push-row-bad")).toBeTruthy();
    expect(screen.getByTestId("last-night-pr-row-bad")).toBeTruthy();
  });

  it("UpdateChannelChoice HoldThisVersion survives immediate React 19 mount click & suppresses unsafe actions_url", async () => {
    const holdDef = deferred<Response>();
    let holdGets = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/update/stable-hold")) {
          holdGets += 1;
          return holdDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const bridge: ChannelBridge = {
      channels: async () => ({
        channel: "fresh",
        current: "1.825.0",
        fresh: "1.825.0",
        stable: "1.824.0",
      }),
      check: async () => ({}),
    };

    render(<UpdateChannelChoice bridge={bridge} current="1.825.0" />);
    await screen.findByTestId("update-hold-start");
    cleanup();

    // Click immediately on mount during layout effect (before passive effects flush)
    let clicked = false;
    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          const btn = box.querySelector<HTMLButtonElement>("[data-testid='update-hold-start']");
          if (btn) {
            clicked = true;
            btn.click();
          }
        }}
      >
        <UpdateChannelChoice bridge={bridge} current="1.825.0" />
      </LayoutEffectTrigger>,
    );
    expect(clicked).toBe(true);
    expect(holdGets).toBe(1);

    // Resolve with unsafe actions_url -> should NOT be clobbered by mount effect AND should omit unsafe link
    await act(async () => {
      holdDef.resolve(
        jsonRes({
          version: "1.825.0",
          can_run: false,
          reason: "GitHub CLI not signed in.",
          command: "gh workflow run",
          actions_url: "javascript:alert(1)",
        }),
      );
    });
    const byHand = await screen.findByTestId("update-hold-by-hand");
    expect(byHand.querySelector("a")).toBeNull();
  });
});

/* ========================================================================== */
/*  C18-D2 (P0): SourcesRow & paneHost.ts safeExternalUrl gating              */
/* ========================================================================== */

describe("C18-D2: SourcesRow and terminal paneHost URL validation", () => {
  it("extractWebSources and SourcesRow strip javascript:/file:/userinfo/backslash/control-char URLs", () => {
    const extracted = extractWebSources([
      {
        id: "t1",
        name: "web_search",
        status: "done",
        ok: true,
        args: {},
        data: {
          results: [
            { url: "javascript:alert(1)", title: "xss" },
            { url: "file:///C:/Windows/win.ini", title: "local" },
            { url: "https://user:pass@evil.com/a", title: "cred" },
            { url: "https:///evil.com/b", title: "slash" },
            { url: "https://evil.com\\foo", title: "bs" },
            { url: "https://example.com/\nctrl", title: "ctrl" },
            { url: "https://docs.example.com/guide", title: "Guide" },
          ],
        },
      } as never,
    ]);
    expect(extracted).toEqual([{ url: "https://docs.example.com/guide", title: "Guide" }]);

    // All-malicious persisted sources -> returns null
    const { container, rerender } = render(
      <SourcesRow
        sources={[
          { url: "javascript:alert(1)", title: "bad" },
          { url: "file:///C:/Windows/win.ini", title: "bad2" },
          { url: "https://user:pass@evil.com/a", title: "bad3" },
        ]}
      />,
    );
    expect(container.firstChild).toBeNull();

    // Mixed persisted sources -> only safe link renders
    rerender(
      <SourcesRow
        sources={[
          { url: "javascript:alert(1)", title: "bad" },
          { url: "https://docs.example.com/guide", title: "Guide" },
        ]}
      />,
    );
    const links = container.querySelectorAll("a");
    expect(links).toHaveLength(1);
    expect(links[0]?.getAttribute("href")).toBe("https://docs.example.com/guide");
  });

  it("paneHost registerLinkProvider gates activate() through safeExternalUrl", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    let capturedProvider: {
      provideLinks: (
        line: number,
        cb: (links?: Array<{ text: string; activate: (ev: unknown, url: string) => void }>) => void,
      ) => void;
    } | null = null;

    const fakeTerm = {
      rows: 24,
      cols: 80,
      buffer: {
        active: {
          viewportY: 0,
          baseY: 0,
          type: "normal",
          getLine: () => ({
            translateToString: () =>
              "See https://user:pass@evil.com/a https:///evil.com/b https://evil.com\\c https://example.com/ok",
          }),
        },
      },
      open: (el: HTMLElement) => {
        const d = document.createElement("div");
        d.className = "xterm";
        el.appendChild(d);
      },
      loadAddon: () => {},
      write: (_d: unknown, cb?: () => void) => cb?.(),
      reset: () => {},
      refresh: () => {},
      focus: () => {},
      dispose: () => {},
      attachCustomKeyEventHandler: () => {},
      onData: () => ({ dispose: () => {} }),
      registerLinkProvider: (p: typeof capturedProvider) => {
        capturedProvider = p;
        return { dispose: () => {} };
      },
    };

    const host = await acquirePaneHost("pane-url-test", {
      createTerminal: async () => ({
        term: fakeTerm as never,
        fit: { fit: () => {} } as never,
      }),
      openSocket: (id: string) => new FakeWS(id) as unknown as WebSocket,
    });
    const mount = document.createElement("div");
    host.adopt(mount, {}, {
      onConn: () => {},
      onOutput: () => {},
      onOpen: () => {},
    });
    expect(capturedProvider).not.toBeNull();

    let links: Array<{ text: string; activate: (ev: unknown, url: string) => void }> = [];
    capturedProvider!.provideLinks(1, (res) => {
      links = res ?? [];
    });
    expect(links.length).toBeGreaterThan(0);

    // Activate unsafe URLs -> window.open MUST NOT fire
    const activator = links[0].activate;
    activator(null, "https://user:pass@evil.com/a");
    activator(null, "https:///evil.com/b");
    activator(null, "https://evil.com\\c");
    activator(null, "javascript:alert(1)");
    activator(null, "https://example.com/\nctrl");
    expect(openSpy).not.toHaveBeenCalled();

    // Activate valid URL -> window.open fires with normalized safe URL
    activator(null, "https://example.com/ok");
    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(openSpy).toHaveBeenCalledWith("https://example.com/ok", "_blank", "noopener,noreferrer");
  });
});

/* ========================================================================== */
/*  C18-D3 (P0): ApprovalCard React 19 passive-effect mount safety            */
/* ========================================================================== */

describe("C18-D3: ApprovalCard React 19 mount-effect safety & unmount cleanup", () => {
  const ASK: ApprovalAsk = {
    id: "appr-mount-1",
    callId: "c1",
    tool: "write_file",
    args: { path: "notes.md", content: "hi" },
    timeoutS: 0,
    reversible: true,
    why: "Needs your consent.",
  };

  it("immediate Allow click before passive effects flush keeps lock and delivers onAnswered", async () => {
    const postDef = deferred<Response>();
    let postCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqUrl(input).includes("/chat/approvals/appr-mount-1") && init?.method === "POST") {
          postCount += 1;
          return postDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const onAnswered = vi.fn();
    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          const allowBtn = Array.from(box.querySelectorAll("button")).find((b) =>
            /allow once/i.test(b.textContent || ""),
          );
          allowBtn?.click();
        }}
      >
        <ApprovalCard approval={ASK} scope="chat" onAnswered={onAnswered} />
      </LayoutEffectTrigger>,
    );

    expect(postCount).toBe(1);
    // After passive mount effect flushed, buttons MUST STILL be disabled and second click blocked!
    const denyBtn = screen.getByRole("button", { name: /^Deny$/i }) as HTMLButtonElement;
    expect(denyBtn.disabled).toBe(true);
    fireEvent.click(denyBtn);
    expect(postCount).toBe(1);

    await act(async () => {
      postDef.resolve(jsonRes({ ok: true }));
    });
    expect(onAnswered).toHaveBeenCalledTimes(1);
    expect(onAnswered).toHaveBeenCalledWith("once");
  });

  it("unmounting during decide drops callbacks, switching approval.id mid-redirect drops stale onRedirect, and unmount mid-redirect still preserves Wave A A3 redirect delivery", async () => {
    // 1. Unmount during decide() drops onAnswered & onConversation
    const decideDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => decideDef.promise),
    );
    const onAnswered1 = vi.fn();
    const onConversation1 = vi.fn();
    const u1 = render(
      <ApprovalCard
        approval={ASK}
        scope="chat"
        onAnswered={onAnswered1}
        onConversation={onConversation1}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /allow once/i }));
    u1.unmount();
    await act(async () => {
      decideDef.resolve(jsonRes({ ok: true }));
    });
    expect(onAnswered1).not.toHaveBeenCalled();
    expect(onConversation1).not.toHaveBeenCalled();

    // 2. Switching approval.id mid-flight during sendRedirect drops BOTH onAnswered and onRedirect
    const switchDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => switchDef.promise),
    );
    const onAnswered2 = vi.fn();
    const onRedirect2 = vi.fn();
    const u2 = render(
      <ApprovalCard
        approval={ASK}
        scope="chat"
        onAnswered={onAnswered2}
        onRedirect={onRedirect2}
      />,
    );
    fireEvent.click(screen.getByTestId("approval-redirect"));
    fireEvent.change(screen.getByTestId("approval-redirect-input"), {
      target: { value: "stale redirect" },
    });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));
    u2.rerender(
      <ApprovalCard
        approval={{ ...ASK, id: "appr-mount-2" }}
        scope="chat"
        onAnswered={onAnswered2}
        onRedirect={onRedirect2}
      />,
    );
    await act(async () => {
      switchDef.resolve(jsonRes({ ok: true }));
    });
    expect(onAnswered2).not.toHaveBeenCalled();
    expect(onRedirect2).not.toHaveBeenCalled();
    u2.unmount();

    // 3. Unmount mid-flight during sendRedirect (turn ended while Deny was in flight):
    //    suppresses onAnswered on the unmounted card, but preserves onRedirect delivery (A3 contract)
    const redirectDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => redirectDef.promise),
    );
    const onAnswered3 = vi.fn();
    const onRedirect3 = vi.fn();
    const u3 = render(
      <ApprovalCard
        approval={ASK}
        scope="chat"
        onAnswered={onAnswered3}
        onRedirect={onRedirect3}
      />,
    );
    fireEvent.click(screen.getByTestId("approval-redirect"));
    fireEvent.change(screen.getByTestId("approval-redirect-input"), {
      target: { value: "do something else" },
    });
    fireEvent.click(screen.getByTestId("approval-redirect-send"));
    u3.unmount();
    await act(async () => {
      redirectDef.resolve(jsonRes({ ok: true }));
    });
    expect(onAnswered3).not.toHaveBeenCalled();
    expect(onRedirect3).toHaveBeenCalledWith("do something else");
  });
});

/* ========================================================================== */
/*  C18-D4 (P1): NotificationBell mount safety & cold-start away recovery     */
/* ========================================================================== */

describe("C18-D4: NotificationBell BusyRunsRow/AgentApprovalRow mount safety & cold-start away retry", () => {
  it("retries 'While you were away' audit read on daemon epoch reconnect after cold-start failure", async () => {
    let auditCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/audit?")) {
          auditCalls += 1;
          if (auditCalls === 1) return Promise.reject(new TypeError("Failed to fetch"));
          return Promise.resolve(
            jsonRes({
              entries: [
                {
                  id: "away-ev-1",
                  type: "schedule.fired",
                  ts: "2026-12-28T05:00:00Z",
                  session_id: "s-away",
                  payload: { schedule_name: "Morning brief" },
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ approvals: [], runs: [], jobs: [], workflows: [] }));
      }),
    );

    const hub = new EventsHub();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <EventsProvider hub={hub}>
          <NotificationBell />
        </EventsProvider>
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(auditCalls).toBe(1));

    // Daemon boots -> epoch ticks 0 -> 1 -> retries and recovers away row
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <EventsProvider hub={hub}>
          <NotificationBell />
        </EventsProvider>
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(auditCalls).toBe(2));

    // Open bell and verify away feed rendered
    fireEvent.click(screen.getByRole("button", { name: /notification/i }));
    expect(await screen.findByText(/While you were away/i)).toBeTruthy();

    // Further reconnect tick 1 -> 2 MUST NOT re-fetch once loaded
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <EventsProvider hub={hub}>
          <NotificationBell />
        </EventsProvider>
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {});
    expect(auditCalls).toBe(2);
  });

  it("BusyRunsRow and AgentApprovalRow survive immediate clicks on mount without losing busy lock", async () => {
    const approvalDef = deferred<Response>();
    const busyDef = deferred<Response>();
    let approvalPosts = 0;
    let busyPuts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/chat/approvals/ag-m1") && m === "POST") {
          approvalPosts += 1;
          return approvalDef.promise;
        }
        if (u.includes("/settings/values") && m === "PUT") {
          busyPuts += 1;
          return busyDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const approvalAsk: PendingAgentApproval = {
      id: "ag-m1",
      tool: "run_shell",
      sessionId: "sess-m1",
      requestedAt: "2026-12-28T00:00:00Z",
      count: 1,
      reversible: false,
    };
    const busyAsk: BusyRunsAsk = {
      id: "ev-busy-m1",
      ts: "2026-12-28T00:00:00Z",
      running: 5,
      cap: 3,
    };
    const onAnswered = vi.fn();
    const onApprovalGone = vi.fn();
    const onBusyGone = vi.fn();
    let clickedAppr = false;
    let clickedBusy = false;

    // Fire immediate mount clicks inside useLayoutEffect — strictly BEFORE React 19
    // flushes passive `useEffect([ask.id])` on both BusyRunsRow and AgentApprovalRow.
    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          const allowBtn = Array.from(box.querySelectorAll("button")).find((b) =>
            /Allow once/i.test(b.textContent || ""),
          );
          if (allowBtn) {
            clickedAppr = true;
            allowBtn.click();
          }
          const queueBtn = Array.from(box.querySelectorAll("button")).find((b) =>
            /Queue extras/i.test(b.textContent || ""),
          );
          if (queueBtn) {
            clickedBusy = true;
            queueBtn.click();
          }
        }}
      >
        <ul>
          <AgentApprovalRow
            ask={approvalAsk}
            onGone={onApprovalGone}
            onAnswered={onAnswered}
          />
          <BusyRunsRow ask={busyAsk} onGone={onBusyGone} />
        </ul>
      </LayoutEffectTrigger>,
    );

    expect(clickedAppr).toBe(true);
    expect(clickedBusy).toBe(true);
    expect(approvalPosts).toBe(1);
    expect(busyPuts).toBe(1);

    // After passive mount `useEffect([ask.id])` flushed, BOTH rows MUST retain busy lock!
    const apprRow = screen.getByTestId("bell-agent-approval");
    const busyRow = screen.getByTestId("bell-busy-runs");
    const denyBtn = within(apprRow).getByRole("button", { name: /^Deny$/i }) as HTMLButtonElement;
    expect(denyBtn.disabled).toBe(true);
    fireEvent.click(denyBtn);
    expect(approvalPosts).toBe(1);

    const notNowBtn = within(busyRow).getByRole("button", { name: /Not now/i }) as HTMLButtonElement;
    expect(notNowBtn.disabled).toBe(true);
    fireEvent.click(notNowBtn);
    expect(busyPuts).toBe(1);

    await act(async () => {
      approvalDef.resolve(jsonRes({ ok: true }));
      busyDef.resolve(jsonRes({ updated: ["max_concurrent_sessions"] }));
    });
    expect(onAnswered).toHaveBeenCalledTimes(1);
    expect(onAnswered).toHaveBeenCalledWith(approvalAsk, "approved");
    expect(onBusyGone).toHaveBeenCalledTimes(1);
    expect(onBusyGone).toHaveBeenCalledWith("ev-busy-m1");
  });
});

/* ========================================================================== */
/*  C18-D5 (P1): CodeAskCard & SessionControls mount safety, unmount & URLs   */
/* ========================================================================== */

describe("C18-D5: CodeAskCard & SessionControls mount safety, unmount cleanup & openableSignIn", () => {
  it("CodeAskCard preserves busy lock on immediate React 19 mount click", async () => {
    const ansDef = deferred<void>();
    const onAnswer = vi.fn(() => ansDef.promise);
    const ask = {
      type: "approval" as const,
      at: "2026-12-28T00:00:00Z",
      requestId: "ask-m1",
      kind: "command" as const,
      title: "Run tests",
      detail: "",
      command: "pytest",
      path: "",
      diff: "",
      canSession: true,
      onceOnly: false,
      tool: "Bash",
      canAllCommands: false,
      plan: "",
      onceReason: "",
    };

    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          const btn = box.querySelector<HTMLButtonElement>("[data-testid='code-ask-allow']");
          btn?.click();
        }}
      >
        <CodeAskCard asks={[ask]} toolName="Claude Code" dangerousMode={false} onAnswer={onAnswer} />
      </LayoutEffectTrigger>,
    );

    expect(onAnswer).toHaveBeenCalledTimes(1);
    // Passive mount effect MUST NOT clear busyRef or re-enable buttons mid-flight
    const denyBtn = screen.getByTestId("code-ask-deny") as HTMLButtonElement;
    expect(denyBtn.disabled).toBe(true);
    fireEvent.click(denyBtn);
    expect(onAnswer).toHaveBeenCalledTimes(1);

    await act(async () => {
      ansDef.resolve();
    });
    await waitFor(() => expect((screen.getByTestId("code-ask-deny") as HTMLButtonElement).disabled).toBe(false));
  });

  it("SessionControls openableSignIn blocks unsafe URLs, mount clicks stay locked, and unmount drops callbacks", async () => {
    for (const bad of [
      "https:///evil.com",
      "https://@evil.com",
      "https://user:pass@evil.com/auth",
      "https://evil.com\\foo",
      "https://auth.example.com/\nctrl",
      "javascript:alert(1)",
    ]) {
      expect(openableSignIn(bad), bad).toBe("");
    }
    expect(openableSignIn("https://auth.example.com/login")).toBe("https://auth.example.com/login");

    // McpReloadButton: layout-effect immediate click survives mount effect & calls onChanged
    const reloadDef = deferred<Response>();
    let reloadPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/mcp-reload")) {
          reloadPosts += 1;
          return reloadDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );
    const onChanged = vi.fn();
    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          box.querySelector<HTMLButtonElement>("[data-testid='code-session-mcp-reload']")?.click();
        }}
      >
        <McpReloadButton sessionId="s1" toolName="Codex" onChanged={onChanged} />
      </LayoutEffectTrigger>,
    );
    expect(reloadPosts).toBe(1);
    expect((screen.getByTestId("code-session-mcp-reload") as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      reloadDef.resolve(jsonRes({ words: "Reloaded." }));
    });
    expect(onChanged).toHaveBeenCalledTimes(1);
    cleanup();

    // Unmount mid-flight drops onChanged for BackgroundWorkList & McpRowMenu
    const stopDef = deferred<Response>();
    const mcpDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/background/w1/stop")) return stopDef.promise;
        if (u.includes("/mcp/github")) return mcpDef.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );
    const onBgChanged = vi.fn();
    const onMcpChanged = vi.fn();
    const { unmount } = render(
      <>
        <BackgroundWorkList
          sessionId="s1"
          toolName="Claude Code"
          work={[{ id: "w1", title: "Server", kind: "task", canStop: true }]}
          onChanged={onBgChanged}
        />
        <McpRowMenu
          sessionId="s1"
          tool="claude"
          toolName="Claude Code"
          server={{ name: "github", state: "connected", words: "connected", error: "", signIn: "", actions: ["reconnect"] }}
          onChanged={onMcpChanged}
        />
      </>,
    );
    fireEvent.click(screen.getByTestId("code-session-work-more-w1"));
    fireEvent.click(screen.getByTestId("code-session-work-more-w1-stop"));
    fireEvent.click(screen.getByTestId("code-session-mcp-more-github"));
    fireEvent.click(screen.getByTestId("code-session-mcp-more-github-reconnect"));
    unmount();

    await act(async () => {
      stopDef.resolve(jsonRes({ ok: true }));
      mcpDef.resolve(jsonRes({ words: "Reconnected." }));
    });
    expect(onBgChanged).not.toHaveBeenCalled();
    expect(onMcpChanged).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C18-D6 (P1): Detail/Setup/Secret mount clobbers & cold-start schema retry */
/* ========================================================================== */

describe("C18-D6: ConnectorSetupModal, SecretPasteNotice, ProjectDetailPage & SessionDetailPage mount safety", () => {
  it("ConnectorSetupModal preserves immediate mount submit & values without mount-effect clobber", async () => {
    const postDef = deferred<Response>();
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (reqUrl(input).includes("/ltm/sources") && init?.method === "POST") {
          posts += 1;
          return postDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const item: ConnectorSetupItem = {
      id: "obsidian",
      name: "Obsidian",
      category: "notes",
      group: "popular",
      glyph: "obsidian",
      blurb: "Notes vault",
      unlocks: "Read notes",
      maker: "Obsidian",
      kind_label: "Local folder",
      verified: true,
      verified_note: "",
      connect_via: "folder",
      hosted: false,
      hosted_url: "",
      connected: false,
      needs: "",
      provider: "",
      docs_url: "",
      scopes: [],
      synced_folders: [{ label: "Vault", path: "C:\\Vault" }],
      fields: [{ name: "note", label: "Note", kind: "env" }],
    };
    modalState.sync = true;
    const onConnected = vi.fn(async () => {});
    const onClose = vi.fn();
    let clickedPreEffect = false;
    render(
      <LayoutEffectTrigger
        onLayout={(box) => {
          const input = box.querySelector<HTMLInputElement>("#popular-field-note");
          if (input) fireEvent.change(input, { target: { value: "keep-me" } });
          const btn = box.querySelector<HTMLButtonElement>('[data-testid="popular-use-local-obsidian"]');
          if (btn) {
            clickedPreEffect = true;
            btn.click();
          }
        }}
      >
        <ConnectorSetupModal item={item} onClose={onClose} onConnected={onConnected} />
      </LayoutEffectTrigger>,
    );

    expect(clickedPreEffect).toBe(true);
    expect(posts).toBe(1);
    // After passive mount `useEffect([item.id])` flushed, value & submitting lock MUST survive!
    expect((screen.getByLabelText("Note") as HTMLInputElement).value).toBe("keep-me");
    const useLocalBtn = screen.getByTestId("popular-use-local-obsidian") as HTMLButtonElement;
    expect(useLocalBtn.disabled).toBe(true);
    fireEvent.click(useLocalBtn);
    expect(posts).toBe(1);

    await act(async () => {
      postDef.resolve(jsonRes({ ok: true }));
    });
    expect(onConnected).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("SecretPasteNotice retries /settings/schema on daemon epoch after cold-start failure & guards mount save", async () => {
    let schemaCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/settings/schema")) {
          schemaCalls += 1;
          if (schemaCalls === 1) return Promise.reject(new TypeError("Failed to fetch"));
          return Promise.resolve(
            jsonRes({
              secrets: [
                { key: "connection.{provider}", label: "API key for an AI service", pattern: true },
                { key: "custom.vault_item", label: "Custom Vault Token", pattern: false },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ ok: true }));
      }),
    );

    const syntheticToken = ["tok", "test", "example", "1234567890abcdef1234567890"].join("_");
    const msg = `Bearer ${syntheticToken}`;
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SecretPasteNotice
          message={msg}
          onSaved={() => {}}
          onSendAnyway={() => {}}
          onCancel={() => {}}
        />
      </DaemonEpochContext.Provider>,
    );

    // Open the "Save it securely" form -> triggers cold-start /settings/schema (fails)
    fireEvent.click(screen.getByTestId("secret-held-save"));
    await waitFor(() => expect(schemaCalls).toBe(1));

    // Daemon comes online -> epoch ticks 0 -> 1 -> retries and renders custom secret option
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SecretPasteNotice
          message={msg}
          onSaved={() => {}}
          onSendAnyway={() => {}}
          onCancel={() => {}}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(schemaCalls).toBe(2));
    expect(await screen.findByText("Custom Vault Token")).toBeTruthy();

    // Further tick 1 -> 2 does NOT re-fetch once loaded
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <SecretPasteNotice
          message={msg}
          onSaved={() => {}}
          onSendAnyway={() => {}}
          onCancel={() => {}}
        />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {});
    expect(schemaCalls).toBe(2);
  });

  it("ProjectDetailPage and SessionDetailPage preserve pre-effect mount clicks and guard SessionDetailPage ABA (A->B->A)", async () => {
    const activateDef = deferred<Response>();
    let activatePosts = 0;
    let projectGets = 0;
    const cancelDef = deferred<Response>();
    let cancelPosts = 0;
    const rerunDef1 = deferred<Response>();
    const rerunDef2 = deferred<Response>();
    let rerunPosts = 0;

    const projPayload = {
      project: {
        id: "proj-a",
        name: "Alpha",
        status: "active",
        active: false,
        brief: "Brief A",
        instructions: "",
        memory_sources: "[]",
      },
      sessions: [],
      counts: {},
    };
    const makeRunPayload = (runId: string, task: string) => ({
      session: {
        id: runId,
        agent_type: "coder",
        task,
        status: "running",
        created_at: "2026-12-28T00:00:00Z",
      },
      transcript: { runs: [], tools: [] },
    });

    // Seed apiCache so both pages render action buttons on the synchronous initial commit
    // strictly BEFORE passive `useEffect([id])` flushes (falsifiable React 19 mount-clobber probe).
    cacheSet("/projects/proj-a", projPayload);
    cacheSet("/sessions/run-a", makeRunPayload("run-a", "Fix A"));
    cacheSet("/sessions/run-b", makeRunPayload("run-b", "Fix B"));

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/projects/proj-a/activate") && m === "POST") {
          activatePosts += 1;
          return activateDef.promise;
        }
        if (u.includes("/projects/proj-a") && m === "GET") {
          projectGets += 1;
          return Promise.resolve(jsonRes(projPayload));
        }
        if (u.includes("/sessions/run-a/cancel") && m === "POST") {
          cancelPosts += 1;
          return cancelDef.promise;
        }
        if (u.includes("/sessions/run-a/rerun") && m === "POST") {
          rerunPosts += 1;
          return rerunPosts === 1 ? rerunDef1.promise : rerunDef2.promise;
        }
        if (u.includes("/sessions/run-a")) {
          return Promise.resolve(jsonRes(makeRunPayload("run-a", "Fix A")));
        }
        if (u.includes("/sessions/run-b")) {
          return Promise.resolve(jsonRes(makeRunPayload("run-b", "Fix B")));
        }
        return Promise.resolve(jsonRes({ sources: [], items: [], sessions: [] }));
      }),
    );

    // 1. ProjectDetailPage: pass an already-fulfilled thenable so React 19 `use(params)`
    //    resolves synchronously on mount frame 0, then click "Set as focus" in useLayoutEffect
    //    strictly BEFORE passive useEffect([id]) flushes.
    const fulfilledParams = <T,>(value: T): Promise<T> =>
      Object.assign(Promise.resolve(value), { status: "fulfilled", value });

    let clickedFocus = false;
    const projParams = fulfilledParams({ id: "proj-a" });
    render(
      <React.Suspense fallback={null}>
        <LayoutEffectTrigger
          onLayout={(box) => {
            const btn = Array.from(box.querySelectorAll("button")).find((b) =>
              /Set as focus/i.test(b.textContent || ""),
            );
            if (btn) {
              clickedFocus = true;
              btn.click();
            }
          }}
        >
          <ProjectDetailPage params={projParams} />
        </LayoutEffectTrigger>
      </React.Suspense>,
    );
    expect(clickedFocus).toBe(true);
    expect(activatePosts).toBe(1);
    // Passive mount effect MUST NOT clear savingBusyRef or bump projectGenRef
    const getsBeforeResolve = projectGets;
    await act(async () => {
      activateDef.resolve(jsonRes({ ok: true }));
    });
    await waitFor(() => expect(projectGets).toBeGreaterThan(getsBeforeResolve));
    cleanup();

    // 2. SessionDetailPage: click "Stop" in useLayoutEffect BEFORE passive useEffect([id])
    navState.params = { id: "run-a" };
    navState.pathname = "/sessions/run-a";
    let clickedStop = false;
    const runAParams1 = fulfilledParams({ id: "run-a" });
    const renderedRun = render(
      <React.Suspense fallback={null}>
        <LayoutEffectTrigger
          onLayout={(box) => {
            const btn = Array.from(box.querySelectorAll("button")).find((b) =>
              /^Stop$/i.test((b.textContent || "").trim()),
            );
            if (btn) {
              clickedStop = true;
              btn.click();
            }
          }}
        >
          <SessionDetailPage params={runAParams1} />
        </LayoutEffectTrigger>
      </React.Suspense>,
    );
    const rerenderRun = renderedRun.rerender;
    expect(clickedStop).toBe(true);
    expect(cancelPosts).toBe(1);
    // After passive mount effect flushed, Stop lock MUST still hold (Rerun stays disabled)
    const rerunWhileStopping = screen.getByRole("button", { name: /Rerun/i }) as HTMLButtonElement;
    expect(rerunWhileStopping.disabled).toBe(true);
    fireEvent.click(rerunWhileStopping);
    expect(rerunPosts).toBe(0);
    await act(async () => {
      cancelDef.resolve(jsonRes({ ok: true }));
    });
    await waitFor(() =>
      expect((screen.getByRole("button", { name: /Rerun/i }) as HTMLButtonElement).disabled).toBe(false),
    );

    // 3. SessionDetailPage ABA (run-a -> run-b -> run-a):
    //    Start Rerun #1 on run-a, switch to run-b, switch back to run-a, start Rerun #2.
    //    Stale Rerun #1 settling MUST NOT navigate AND MUST NOT prematurely unlock actingRef!
    fireEvent.click(screen.getByRole("button", { name: /Rerun/i }));
    expect(rerunPosts).toBe(1);

    const runBParams = fulfilledParams({ id: "run-b" });
    rerenderRun(
      <React.Suspense fallback={null}>
        <SessionDetailPage params={runBParams} />
      </React.Suspense>,
    );
    expect((await screen.findByTestId("run-task")).textContent).toBe("Fix B");

    const runAParams2 = fulfilledParams({ id: "run-a" });
    rerenderRun(
      <React.Suspense fallback={null}>
        <SessionDetailPage params={runAParams2} />
      </React.Suspense>,
    );
    expect((await screen.findByTestId("run-task")).textContent).toBe("Fix A");

    fireEvent.click(screen.getByRole("button", { name: /Rerun/i }));
    expect(rerunPosts).toBe(2);

    // Stale Rerun #1 settles while Rerun #2 is still in flight
    await act(async () => {
      rerunDef1.resolve(jsonRes({ id: "stale-run" }));
    });
    expect(navState.push).not.toHaveBeenCalled();
    // Acting lock MUST still be held for Rerun #2 (button disabled, click blocked)
    const rerunDuringSecond = screen.getByRole("button", { name: /Rerunning/i }) as HTMLButtonElement;
    expect(rerunDuringSecond.disabled).toBe(true);
    fireEvent.click(rerunDuringSecond);
    expect(rerunPosts).toBe(2);

    // Active Rerun #2 settles -> navigates to fresh-run
    await act(async () => {
      rerunDef2.resolve(jsonRes({ id: "fresh-run" }));
    });
    expect(navState.push).toHaveBeenCalledTimes(1);
    expect(navState.push).toHaveBeenCalledWith("/sessions/fresh-run");
  });
});

/* ========================================================================== */
/*  C18-D7 (P1): PaletteDoIt & ChatBesidePanel Stop race & StrictMode         */
/* ========================================================================== */

describe("C18-D7: PaletteDoIt and ChatBesidePanel pre-stream Stop cancellation & StrictMode", () => {
  it("PaletteDoIt clicking Stop during pre-stream await cancels before queueSave/stream.run", async () => {
    const settingsDef = deferred<Response>();
    const putCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/settings")) return settingsDef.promise;
        if (m === "PUT") putCalls.push(u);
        return Promise.resolve(jsonRes({ id: "th_new" }));
      }),
    );

    const slot = document.createElement("div");
    document.body.appendChild(slot);
    const onBusy = vi.fn();

    render(
      <PaletteDoIt
        text="Turn off demo mode"
        slot={slot}
        onBusy={onBusy}
        onOpenChat={() => {}}
      />,
    );

    const stopBtn = within(slot).getByRole("button", { name: /Stop/i });
    fireEvent.click(stopBtn);

    // Resolve pre-stream /settings AFTER Stop -> MUST NOT save thread or call stream.run
    await act(async () => {
      settingsDef.resolve(jsonRes({ settings: { chat_new_local_only: false } }));
    });
    expect(putCalls).toEqual([]);
    expect(streamMock.calls).toHaveLength(0);
    expect(onBusy).toHaveBeenLastCalledWith(false);
    slot.remove();
  });

  it("PaletteDoIt clicking Stop before passive mount effect flushes never launches start/queueSave/stream.run", async () => {
    let settingsCalls = 0;
    const putCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/settings")) {
          settingsCalls += 1;
          return Promise.resolve(jsonRes({ settings: { chat_new_local_only: false } }));
        }
        if (m === "PUT") putCalls.push(u);
        return Promise.resolve(jsonRes({ id: "th_pre" }));
      }),
    );

    const slot = document.createElement("div");
    document.body.appendChild(slot);
    const onBusy = vi.fn();
    let clickedPreEffect = false;

    render(
      <LayoutEffectTrigger
        onLayout={() => {
          const btn = slot.querySelector<HTMLButtonElement>('[data-testid="palette-do-stop"]');
          if (btn) {
            clickedPreEffect = true;
            btn.click();
          }
        }}
      >
        <PaletteDoIt
          text="Turn off demo mode"
          slot={slot}
          onBusy={onBusy}
          onOpenChat={() => {}}
        />
      </LayoutEffectTrigger>,
    );

    await act(async () => {});
    expect(clickedPreEffect).toBe(true);
    expect(settingsCalls).toBe(0);
    expect(putCalls).toEqual([]);
    expect(streamMock.calls).toHaveLength(0);
    expect(onBusy).toHaveBeenLastCalledWith(false);
    slot.remove();
  });

  it("PaletteDoIt under React.StrictMode remounts cleanly instead of wedging busy=true forever", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/settings")) return Promise.resolve(jsonRes({ settings: {} }));
        if (u.includes("/chat/threads/new")) return Promise.resolve(jsonRes({ id: "th_sm" }));
        return Promise.resolve(jsonRes({}));
      }),
    );

    const slot = document.createElement("div");
    document.body.appendChild(slot);
    const onBusy = vi.fn();

    render(
      <React.StrictMode>
        <PaletteDoIt
          text="Check status"
          slot={slot}
          onBusy={onBusy}
          onOpenChat={() => {}}
        />
      </React.StrictMode>,
    );

    await waitFor(() => expect(within(slot).getByText("Done.")).toBeTruthy());
    expect(onBusy).toHaveBeenLastCalledWith(false);
    slot.remove();
  });

  it("ChatBesidePanel clicking Stop during pre-stream readNewChatsLocal restores input and never launches stream.run", async () => {
    const settingsDef = deferred<Response>();
    const putCalls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/settings")) return settingsDef.promise;
        if (m === "PUT") putCalls.push(u);
        return Promise.resolve(jsonRes({ id: "th_beside" }));
      }),
    );

    render(<ChatBesidePanel />);
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Summarize this page" } });
    fireEvent.keyDown(box, { key: "Enter" });

    // Click Stop while readNewChatsLocal() is still pending
    const stopBtn = await screen.findByRole("button", { name: /Stop/i });
    fireEvent.click(stopBtn);

    // Input should be restored immediately
    expect(box.value).toBe("Summarize this page");

    // Resolve /settings after Stop -> MUST NOT append message, PUT thread, or launch stream.run
    await act(async () => {
      settingsDef.resolve(jsonRes({ settings: { chat_new_local_only: false } }));
    });
    expect(putCalls).toEqual([]);
    expect(streamMock.calls).toHaveLength(0);
    expect(screen.queryByText("Summarize this page", { selector: "p, div" })).toBeNull();
  });
});

/* ========================================================================== */
/*  C18-D8 (P1): HarnessTeam cold-start, folder leak & mutation races         */
/* ========================================================================== */

describe("C18-D8: HarnessTeam cold-start retry, folder switch clear & concurrent mutation guard", () => {
  const MODELS = [
    { provider: "anthropic", model: "claude-sonnet", label: "Claude Sonnet", available: true },
    { provider: "openai", model: "gpt-5", label: "GPT-5", available: true },
  ];

  it("recovers from network TypeError on daemonEpoch (hides only on 404), clears folderTeam on switch, and guards mutations", async () => {
    let repoACalls = 0;
    const memberDef = deferred<Response>();
    let memberCalls = 0;
    const patchDef = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/build/folders/team") && m === "GET") {
          if (u.includes("repo-a")) {
            repoACalls += 1;
            if (repoACalls === 1) return Promise.reject(new TypeError("Failed to fetch"));
            return Promise.resolve(jsonRes({ team: { workers: ["w1"], reviewer: "" } }));
          }
          if (u.includes("repo-b")) {
            return Promise.reject(new TypeError("offline"));
          }
        }
        if (u.includes("/team/members/from-model") && m === "POST") {
          memberCalls += 1;
          return memberDef.promise;
        }
        if (u.includes("/build/sessions/") && m === "PATCH") {
          return patchDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const onView = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <TeamControl
          threadId="th-a"
          folder="/repo-a"
          noFolder={false}
          leadWords="Opus"
          team={null}
          teamSetup={null}
          models={MODELS as never}
          localOnly={false}
          draft={{ team: undefined, onChange: () => {} }}
          onView={onView}
        />
      </DaemonEpochContext.Provider>,
    );

    // Network error MUST NOT hide the Team chip!
    const chip = await screen.findByTestId("harness-team");
    expect(chip).toBeTruthy();

    // Daemon reconnect retries /build/folders/team -> loads repo-a's saved team (1 worker)
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TeamControl
          threadId="th-a"
          folder="/repo-a"
          noFolder={false}
          leadWords="Opus"
          team={null}
          teamSetup={null}
          models={MODELS as never}
          localOnly={false}
          draft={{ team: undefined, onChange: () => {} }}
          onView={onView}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("harness-team").textContent).toContain("Team · 2"));

    // Switch to /repo-b (which fails to load) -> MUST clear /repo-a's team immediately!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TeamControl
          threadId="th-a"
          folder="/repo-b"
          noFolder={false}
          leadWords="Opus"
          team={null}
          teamSetup={null}
          models={MODELS as never}
          localOnly={false}
          draft={{ team: undefined, onChange: () => {} }}
          onView={onView}
        />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("harness-team").textContent).toBe("Team"));

    // Non-draft mode: concurrent pick double-click fires 1 request, and session switch drops stale onView
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TeamControl
          threadId="th-a"
          folder="/repo-a"
          noFolder={false}
          leadWords="Opus"
          team={null}
          teamSetup={null}
          models={MODELS as never}
          localOnly={false}
          onView={onView}
        />
      </DaemonEpochContext.Provider>,
    );
    fireEvent.click(screen.getByTestId("harness-team"));
    fireEvent.click(await screen.findByTestId("harness-team-add-worker"));
    const groups = await screen.findAllByTestId("harness-team-group");
    fireEvent.click(groups[0]);
    const pickBtn = await screen.findByRole("button", { name: /Claude Sonnet/i });
    fireEvent.click(pickBtn);
    fireEvent.click(pickBtn);
    expect(memberCalls).toBe(1);

    // Switch threadId mid-flight before memberFromModel / patchSession settles
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <TeamControl
          threadId="th-b"
          folder="/repo-a"
          noFolder={false}
          leadWords="Opus"
          team={null}
          teamSetup={null}
          models={MODELS as never}
          localOnly={false}
          onView={onView}
        />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      memberDef.resolve(
        jsonRes({ member: { name: "m1", provider: "anthropic", model: "claude-sonnet", label: "Claude Sonnet" } }),
      );
      patchDef.resolve(jsonRes({ id: "th-a" }));
    });
    expect(onView).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C18-D9 (P1): BuildCodeView cross-session clobber & double-submit locks    */
/* ========================================================================== */

describe("C18-D9: BuildCodeView synchronous action locks & cross-session guards", () => {
  it("blocks duplicate open-terminal / archive / restartCli POSTs and drops stale callbacks after session switch", async () => {
    const openDef = deferred<Response>();
    const archiveDef = deferred<Response>();
    const restartDef = deferred<Response>();
    const postRestartLoadDef = deferred<Response>();
    let openCalls = 0;
    let archiveCalls = 0;
    let restartCalls = 0;
    let harnessesCalls = 0;
    let sessionAGets = 0;

    const makeSess = (id: string, extra: Record<string, unknown> = {}) => ({
      id,
      harness: "claude-code",
      folder: "C:\\work",
      title: `Session ${id}`,
      account: "",
      model: "",
      effort: "",
      mode: "ask",
      harness_session_id: "",
      created_at: "2026-12-28T00:00:00Z",
      updated_at: "2026-12-28T00:00:00Z",
      archived_at: null,
      last_error: "",
      ...extra,
    });

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/build/app/sessions/s-a/open-terminal") && m === "POST") {
          openCalls += 1;
          return openDef.promise;
        }
        if (u.includes("/build/app/sessions/s-a/archive") && m === "POST") {
          archiveCalls += 1;
          return archiveDef.promise;
        }
        if (u.includes("/build/app/sessions/s-a/restart-cli") && m === "POST") {
          restartCalls += 1;
          return restartDef.promise;
        }
        if (u.includes("/build/app/sessions/s-a")) {
          sessionAGets += 1;
          // Hold the reload GET triggered inside restartCli() after restart POST settles
          if (restartCalls > 0) return postRestartLoadDef.promise;
          return Promise.resolve(
            jsonRes({
              session: makeSess("s-a", { cli_updated_from: "2.0.0", cli_updated_to: "2.1.0" }),
              events: [],
              running: false,
              pending: [],
            }),
          );
        }
        if (u.includes("/build/app/sessions/s-b")) {
          return Promise.resolve(jsonRes({ session: makeSess("s-b"), events: [], running: false, pending: [] }));
        }
        if (u.includes("/build/app/harnesses")) {
          harnessesCalls += 1;
          return Promise.resolve(
            jsonRes({
              harnesses: [
                {
                  id: "claude-code",
                  label: "Claude Code",
                  installed: true,
                  signed_in: true,
                  version: "2.1.0",
                  modes: [{ id: "ask", label: "Ask first", dangerous: false, about: "" }],
                  hidden_modes: [],
                  models: [{ id: "", label: "Default" }],
                  efforts: [],
                  accounts: [],
                  commands: [],
                },
              ],
            }),
          );
        }
        if (u.includes("/build/app/sessions")) {
          return Promise.resolve(
            jsonRes({
              sessions: [
                makeSess("s-a", { cli_updated_from: "2.0.0", cli_updated_to: "2.1.0" }),
                makeSess("s-b"),
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ editors: [], preferred: "", peers: [] }));
      }),
    );

    const onOpenedTerminal = vi.fn();
    const { rerender } = render(
      <BuildCodeView initialSession="s-a" onOpenedTerminal={onOpenedTerminal} />,
    );

    // 1. Open the ⋯ menu and click "Open in terminal" twice synchronously -> 1 POST
    const moreBtn = await screen.findByTestId("code-session-more");
    fireEvent.click(moreBtn);
    const openBtn = await screen.findByTestId("code-open-terminal");
    fireEvent.click(openBtn);
    fireEvent.click(openBtn);
    expect(openCalls).toBe(1);

    // 2. Archive double-click synchronously -> 1 POST
    fireEvent.click(screen.getByTestId("code-session-more"));
    const archBtn = await screen.findByTestId("code-archive");
    fireEvent.click(archBtn);
    fireEvent.click(archBtn);
    expect(archiveCalls).toBe(1);

    // 3. restartCli double-click synchronously -> 1 POST, then switch to s-b during post-restart load()
    const restartBtn = await screen.findByTestId("code-cli-restart");
    fireEvent.click(restartBtn);
    fireEvent.click(restartBtn);
    expect(restartCalls).toBe(1);

    // Resolve restart POST -> restartCli now awaits load({ follow: false }) (postRestartLoadDef)
    const getsBeforeRestartResolve = sessionAGets;
    await act(async () => {
      restartDef.resolve(jsonRes({ restarted: true }));
    });
    await waitFor(() => expect(sessionAGets).toBeGreaterThan(getsBeforeRestartResolve));
    const harnessesBeforeSwitch = harnessesCalls;

    // Switch to session s-b BEFORE open-terminal, archive, and restartCli's post-load settle
    rerender(<BuildCodeView initialSession="s-b" onOpenedTerminal={onOpenedTerminal} />);
    await act(async () => {
      openDef.resolve(jsonRes({ terminal_id: "term-a" }));
      archiveDef.resolve(jsonRes({ ok: true }));
      postRestartLoadDef.resolve(jsonRes({ session: makeSess("s-a"), events: [], running: false, pending: [] }));
    });
    expect(onOpenedTerminal).not.toHaveBeenCalled();
    // Stale restartCli MUST NOT call onConfigSaved (rereadModels -> GET /build/app/harnesses) after session switch!
    expect(harnessesCalls).toBe(harnessesBeforeSwitch);
    // Stale archive MUST NOT show archived-note toast or clobber s-b
    expect(screen.queryByTestId("code-archived-note")).toBeNull();
  });
});

/* ========================================================================== */
/*  C18-D10 (P1): TerminalPane LaunchToolsDialog cold-start & double-launch   */
/* ========================================================================== */

describe("C18-D10: LaunchToolsDialog cold-start browser retry & synchronous launch guard", () => {
  it("retries /browser/status on daemonEpoch and blocks same-tick double-launch", async () => {
    let statusCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/browser/status")) {
          statusCalls += 1;
          if (statusCalls === 1) return Promise.reject(new TypeError("Failed to fetch"));
          return Promise.resolve(jsonRes({ access: "read_only" }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const openDef = deferred<string | null>();
    const onOpen = vi.fn(() => openDef.promise);
    const onCancel = vi.fn();
    const cli = {
      id: "claude",
      label: "Claude Code",
      command: "claude",
      installed: true,
    } as never;

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <LaunchToolsDialog cli={cli} onOpen={onOpen} onCancel={onCancel} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() => expect(statusCalls).toBe(1));
    const browserBox = screen.getByLabelText(/Browser/i) as HTMLInputElement;
    expect(browserBox.disabled).toBe(true);

    // Daemon boots -> epoch ticks 0 -> 1 -> retries and unlocks Browser checkbox
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <LaunchToolsDialog cli={cli} onOpen={onOpen} onCancel={onCancel} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(statusCalls).toBe(2));
    await waitFor(() => expect((screen.getByLabelText(/Browser/i) as HTMLInputElement).disabled).toBe(false));

    // Tick Browser and double-click Open synchronously -> strictly 1 onOpen call & Escape blocked
    fireEvent.click(screen.getByLabelText(/Browser/i));
    const openBtn = screen.getByRole("button", { name: /^Open$/i });
    fireEvent.click(openBtn);
    fireEvent.click(openBtn);
    expect(onOpen).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).not.toHaveBeenCalled();

    await act(async () => {
      openDef.resolve(null);
    });
  });
});

/* ========================================================================== */
/*  C18-D11 (P1): ConnectDoors cross-tab clobber, ABA & unmount leak          */
/* ========================================================================== */

describe("C18-D11: ConnectDoors cross-tab clobber, ABA & unmount guard", () => {
  it("drops stale Anthropic key settlement after switching to OpenAI (and on ABA back to Anthropic)", async () => {
    const anthDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/connections/anthropic/key")) return anthDef.promise;
        return Promise.resolve(jsonRes({ ok: true }));
      }),
    );

    daemonState.health = { default_provider: "demo", providers: [] };
    const onEnabled = vi.fn();
    const onChanged = vi.fn();

    render(<ConnectDoors onEnabled={onEnabled} onChanged={onChanged} />);

    // Open "I have an API key" door
    fireEvent.click(screen.getByRole("button", { name: /I have an API key/i }));
    const keyInput = screen.getByPlaceholderText(/sk-ant|key/i) as HTMLInputElement;
    fireEvent.change(keyInput, { target: { value: "demo-anth-placeholder-value" } });
    fireEvent.submit(keyInput.closest("form")!);

    // Switch to OpenAI tab and type OpenAI key BEFORE Anthropic resolves
    fireEvent.click(screen.getByRole("button", { name: /OpenAI/i }));
    fireEvent.change(keyInput, { target: { value: "demo-openai-typed-value" } });

    // Resolve Anthropic -> MUST NOT wipe OpenAI's typed input or call onEnabled("anthropic")!
    await act(async () => {
      anthDef.resolve(jsonRes({ saved: true, test: { ok: true, model: "claude" } }));
    });
    expect(keyInput.value).toBe("demo-openai-typed-value");
    expect(onEnabled).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();

    // ABA (anthropic -> openai -> anthropic): a fresh Anthropic submit starts clean after switch back
    const anthDef2 = deferred<Response>();
    let anthPosts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        if (reqUrl(input).includes("/connections/anthropic/key")) {
          anthPosts += 1;
          return anthDef2.promise;
        }
        return Promise.resolve(jsonRes({ ok: true }));
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: /Anthropic/i }));
    fireEvent.change(keyInput, { target: { value: "demo-anth-aba-1" } });
    fireEvent.submit(keyInput.closest("form")!);
    expect(anthPosts).toBe(1);
    // Switch OpenAI -> back to Anthropic before anthDef2 settles
    fireEvent.click(screen.getByRole("button", { name: /OpenAI/i }));
    fireEvent.click(screen.getByRole("button", { name: /Anthropic/i }));
    fireEvent.change(keyInput, { target: { value: "demo-anth-aba-2" } });
    await act(async () => {
      anthDef2.resolve(jsonRes({ saved: true, test: { ok: true, model: "claude" } }));
    });
    // Stale ABA #1 settlement MUST NOT wipe demo-anth-aba-2 or fire onEnabled
    expect(keyInput.value).toBe("demo-anth-aba-2");
    expect(onEnabled).not.toHaveBeenCalled();
  });

  it("suppresses rescan and connectOllama callbacks after unmount", async () => {
    // 1. Rescan now unmount: unconditional getByRole (never dead-branch)
    const rescanDef = deferred<Response>();
    let rescanCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/providers/rescan") && m === "POST") {
          rescanCalls += 1;
          return rescanDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );
    daemonState.health = { default_provider: "demo", providers: [] };
    const onChangedRescan = vi.fn();
    const r1 = render(<ConnectDoors onChanged={onChangedRescan} />);
    fireEvent.click(screen.getByRole("button", { name: /I already pay for Claude or ChatGPT/i }));
    const rescanBtn = screen.getByRole("button", { name: /Rescan now/i });
    fireEvent.click(rescanBtn);
    expect(rescanCalls).toBe(1);
    r1.unmount();
    await act(async () => {
      rescanDef.resolve(jsonRes({ detected: [] }));
    });
    expect(onChangedRescan).not.toHaveBeenCalled();

    // 2. connectOllama unmount: non-demo health renders "Connect to Ollama on this PC" -> PUT /settings
    __resetApiCache();
    const ollamaDef = deferred<Response>();
    let settingsPuts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/settings") && m === "PUT") {
          settingsPuts += 1;
          return ollamaDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );
    daemonState.health = { default_provider: "openai", providers: [] };
    const onEnabledOllama = vi.fn();
    const onChangedOllama = vi.fn();
    const r2 = render(<ConnectDoors onEnabled={onEnabledOllama} onChanged={onChangedOllama} />);
    fireEvent.click(screen.getByRole("button", { name: /Free & private on this PC/i }));
    const ollamaBtn = screen.getByRole("button", { name: /Connect to Ollama on this PC/i });
    fireEvent.click(ollamaBtn);
    expect(settingsPuts).toBe(1);
    r2.unmount();
    await act(async () => {
      ollamaDef.resolve(jsonRes({ ok: true }));
    });
    expect(onEnabledOllama).not.toHaveBeenCalled();
    expect(onChangedOllama).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C18-D12 (P1): TimeTravelFeed hidden-tab deferral & loadOlder lock         */
/* ========================================================================== */

describe("C18-D12: TimeTravelFeed hidden-tab deferral & concurrent loadOlder lock", () => {
  it("defers live audit refetches while document.hidden and flushes once on visibilitychange", async () => {
    vi.useFakeTimers();
    let auditCalls = 0;
    const olderDef = deferred<Response>();
    let olderCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("before=cur-1")) {
          olderCalls += 1;
          return olderDef.promise;
        }
        auditCalls += 1;
        return Promise.resolve(
          jsonRes({
            entries: [
              {
                id: `e-${auditCalls}`,
                ts: "2026-12-28T00:00:00Z",
                kind: "tool",
                tool: "read_file",
                actor: "user",
                ok: true,
              },
            ],
            next_cursor: "cur-1",
            total: 10,
          }),
        );
      }),
    );

    let hidden = false;
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => hidden,
    });

    const hub = new EventsHub();
    render(
      <EventsProvider hub={hub}>
        <TimeTravelFeed />
      </EventsProvider>,
    );

    // Flush initial GET /audit
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(auditCalls).toBe(1);
    expect(FakeWS.instances.length).toBeGreaterThan(0);

    // Same-tick double-click on Load older -> strictly 1 GET /audit?before=cur-1
    const loadOlderBtn = screen.getByRole("button", { name: /Load older/i });
    fireEvent.click(loadOlderBtn);
    fireEvent.click(loadOlderBtn);
    expect(olderCalls).toBe(1);
    await act(async () => {
      olderDef.resolve(jsonRes({ entries: [], next_cursor: null }));
    });

    // Hide the tab and fire live tool.executed events -> ZERO extra GET /audit while hidden!
    hidden = true;
    act(() => {
      FakeWS.instances[0].open();
      FakeWS.instances[0].emit({
        id: "ev-live-1",
        type: "tool.executed",
        session_id: null,
        ts: "2026-12-28T00:01:00Z",
        payload: {},
      });
      FakeWS.instances[0].emit({
        id: "ev-live-2",
        type: "llm.completed",
        session_id: null,
        ts: "2026-12-28T00:01:01Z",
        payload: {},
      });
    });
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    expect(auditCalls).toBe(1);

    // Tab becomes visible -> EXACTLY ONE catch-up GET /audit fires
    hidden = false;
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
    });
    expect(auditCalls).toBe(2);
  });
});

/* ========================================================================== */
/*  C18-D13 (P1): creative/page.tsx MakePlayable & createSubfolder            */
/* ========================================================================== */

describe("C18-D13: creative/page.tsx MakePlayable cross-video clobber, cold-start probe & createSubfolder lock", () => {
  it("retries cold-start probe on daemonEpoch and blocks cross-video transcode clobber", async () => {
    let probeACalls = 0;
    const transcodeDef = deferred<Response>();
    let transcodeCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/creative/items")) {
          return Promise.resolve(
            jsonRes({
              items: [
                {
                  name: "vid-a",
                  version: 1,
                  media: "video",
                  kind: "video",
                  filename: "clip-a.mkv",
                  size: 1024,
                  session_id: null,
                  created_at: "2026-12-28T00:00:00Z",
                  url: "/creative/file/vid-a",
                },
                {
                  name: "vid-b",
                  version: 1,
                  media: "video",
                  kind: "video",
                  filename: "clip-b.mkv",
                  size: 1024,
                  session_id: null,
                  created_at: "2026-12-27T00:00:00Z",
                  url: "/creative/file/vid-b",
                },
              ],
              count: 2,
            }),
          );
        }
        if (u.includes("/creative/playable") && u.includes("vid-a")) {
          probeACalls += 1;
          if (probeACalls === 1) return Promise.reject(new TypeError("Failed to fetch"));
          return Promise.resolve(
            jsonRes({ playable: false, can_transcode: true, reason: "HEVC codec", codec: "hevc", pix_fmt: "yuv420p10le" }),
          );
        }
        if (u.includes("/creative/playable") && u.includes("vid-b")) {
          return Promise.resolve(
            jsonRes({ playable: false, can_transcode: true, reason: "HEVC codec", codec: "hevc", pix_fmt: "yuv420p10le" }),
          );
        }
        if (u.includes("/creative/transcode") && m === "POST") {
          transcodeCalls += 1;
          return transcodeDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <CreativePage />
      </DaemonEpochContext.Provider>,
    );

    // Open vid-a in lightbox -> cold-start probe fails
    fireEvent.click(await screen.findByText("clip-a.mkv"));
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(probeACalls).toBe(1));
    expect(within(dialog).queryByRole("button", { name: /Make playable/i })).toBeNull();

    // Daemon boots -> epoch 0 -> 1 -> retries probe and shows Make playable button inside lightbox
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <CreativePage />
      </DaemonEpochContext.Provider>,
    );
    const convertBtn = await within(dialog).findByRole("button", { name: /Make playable/i });
    fireEvent.click(convertBtn);
    fireEvent.click(convertBtn);
    expect(transcodeCalls).toBe(1);

    // Switch lightbox to vid-b via Next item while vid-a transcode is in flight
    fireEvent.click(within(dialog).getByRole("button", { name: "Next item" }));
    await waitFor(() => {
      const activeDialog = screen.getByRole("dialog");
      expect(within(activeDialog).queryByText("clip-b.mkv")).toBeTruthy();
    });

    // Resolve vid-a's transcode -> MUST NOT replace vid-b's player or show Converted banner!
    await act(async () => {
      transcodeDef.resolve(
        jsonRes({ url: "/creative/file/vid-a-h264", filename: "clip-a.playable.mp4" }),
      );
    });
    expect(within(screen.getByRole("dialog")).queryByText(/clip-a\.playable\.mp4/i)).toBeNull();
  });

  it("createSubfolder blocks same-tick double-submit", async () => {
    const mkdirDef = deferred<Response>();
    let mkdirCalls = 0;
    window.localStorage.setItem("ironjarvis.creative.view", "create");
    window.localStorage.setItem("ironjarvis.creative.studio", JSON.stringify({ dir: "C:\\Media" }));

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/fs/mkdir") && m === "POST") {
          mkdirCalls += 1;
          return mkdirDef.promise;
        }
        if (u.includes("/fs/list")) {
          return Promise.resolve(jsonRes({ path: "C:\\Media", parent: "C:\\", entries: [] }));
        }
        if (u.includes("/creative/items")) return Promise.resolve(jsonRes({ items: [], count: 0 }));
        if (u.includes("/terminals/clis")) return Promise.resolve(jsonRes({ clis: [] }));
        return Promise.resolve(jsonRes({ drives: [], skills: [], terminals: [] }));
      }),
    );

    render(<CreativePage />);
    const input = await screen.findByPlaceholderText(/New subfolder name/i);
    fireEvent.change(input, { target: { value: "ClientA" } });
    const createBtn = screen.getByRole("button", { name: /^Create$/i });
    fireEvent.click(createBtn);
    fireEvent.click(createBtn);
    expect(mkdirCalls).toBe(1);

    await act(async () => {
      mkdirDef.resolve(jsonRes({ path: "C:\\Media\\ClientA", created: true }));
    });
  });
});

/* ========================================================================== */
/*  C18-D14 (P1): useDictation clip order, processing count, reset & node     */
/* ========================================================================== */

describe("C18-D14: useDictation utterance ordering, processing counter, reset generation & AudioNode cleanup", () => {
  it("serializes out-of-order clips, keeps processing=true until last finishes, drops pre-reset clips & disconnects AudioNode", async () => {
    const clip1Def = deferred<Response>();
    const clip2Def = deferred<Response>();
    const clip3Def = deferred<Response>();
    let transcribeCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/voice/status")) {
          return Promise.resolve(jsonRes({ available: true, mode: "clip" }));
        }
        if (u.includes("/voice/transcribe")) {
          transcribeCalls += 1;
          if (transcribeCalls === 1) return clip1Def.promise;
          if (transcribeCalls === 2) return clip2Def.promise;
          return clip3Def.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    // Fake browser media / audio primitives
    const createdSources: Array<{ connect: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }> = [];
    const createdRecorders: Array<{
      state: string;
      mimeType: string;
      ondataavailable: ((e: { data: Blob }) => void) | null;
      onstop: (() => void) | null;
      start: () => void;
      stop: () => void;
    }> = [];
    let throwOnNextStart = false;

    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((e: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      constructor() {
        createdRecorders.push(this);
      }
      start() {
        if (throwOnNextStart) {
          throwOnNextStart = false;
          throw new Error("start failed");
        }
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.onstop?.();
      }
    }

    class FakeAudioContext {
      createMediaStreamSource() {
        const node = { connect: vi.fn(), disconnect: vi.fn() };
        createdSources.push(node);
        return node;
      }
      createAnalyser() {
        return {
          fftSize: 512,
          getByteTimeDomainData: (arr: Uint8Array) => arr.fill(128),
        };
      }
      close() {
        return Promise.resolve();
      }
    }

    class FakeFileReader {
      result: string | null = null;
      onload: (() => void) | null = null;
      onloadend: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readAsDataURL() {
        this.result = "data:audio/webm;base64,AAAA";
        queueMicrotask(() => {
          this.onload?.();
          this.onloadend?.();
        });
      }
    }

    const trackStop = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn(async () => ({
          getTracks: () => [{ stop: trackStop }],
        })),
      },
    });
    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
    vi.stubGlobal("AudioContext", FakeAudioContext);
    vi.stubGlobal("FileReader", FakeFileReader);
    // Force server engine (no Web Speech)
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;

    const { result } = renderHook(() => useDictation("en-US"));
    await waitFor(() => expect(result.current.supported).toBe(true));

    await act(async () => {
      result.current.start();
    });
    await waitFor(() => expect(createdRecorders.length).toBe(1));

    // Finish clip 1 -> triggers transcribeClip #1 and immediately re-arms recorder #2
    const bigChunk = new Blob([new Uint8Array(2000)], { type: "audio/webm" });
    act(() => {
      const r1 = createdRecorders[0];
      r1.ondataavailable?.({ data: bigChunk });
      r1.stop();
    });
    await waitFor(() => expect(createdRecorders.length).toBe(2));

    // Finish clip 2 while clip 1 is still in flight
    act(() => {
      const r2 = createdRecorders[1];
      r2.ondataavailable?.({ data: bigChunk });
      r2.stop();
    });
    await waitFor(() => expect(transcribeCalls).toBe(2));
    expect(result.current.processing).toBe(true);

    // Clip 2 settles BEFORE clip 1 -> transcript must wait & processing stays TRUE!
    await act(async () => {
      clip2Def.resolve(jsonRes({ text: "second" }));
      await Promise.resolve();
    });
    expect(result.current.transcript).toBe("");
    expect(result.current.processing).toBe(true);

    // Clip 1 settles -> commits strictly in utterance order: "first second", processing -> false
    await act(async () => {
      clip1Def.resolve(jsonRes({ text: "first" }));
    });
    await waitFor(() => expect(result.current.transcript).toBe("first second"));
    expect(result.current.processing).toBe(false);

    // Trigger clip 3, call reset() while in flight -> clip 3 MUST NOT inject stale text!
    act(() => {
      const r3 = createdRecorders[2];
      r3.ondataavailable?.({ data: bigChunk });
      r3.stop();
    });
    await waitFor(() => expect(transcribeCalls).toBe(3));
    act(() => {
      result.current.reset();
    });
    expect(result.current.transcript).toBe("");
    expect(result.current.processing).toBe(false);

    await act(async () => {
      clip3Def.resolve(jsonRes({ text: "stale pre-reset text" }));
      await Promise.resolve();
    });
    expect(result.current.transcript).toBe("");

    // Stop early -> current MediaStreamAudioSourceNode MUST be disconnected by teardown()!
    const lastSource = createdSources[createdSources.length - 1];
    expect(lastSource.disconnect).not.toHaveBeenCalled();
    act(() => {
      result.current.stop();
    });
    expect(lastSource.disconnect).toHaveBeenCalledTimes(1);

    // recorder.start() throw -> teardown() ALSO disconnects the newly created source!
    throwOnNextStart = true;
    const beforeCount = createdSources.length;
    await act(async () => {
      result.current.start();
    });
    await waitFor(() => expect(createdSources.length).toBeGreaterThan(beforeCount));
    expect(createdSources[createdSources.length - 1].disconnect).toHaveBeenCalledTimes(1);
  });
});

/* ========================================================================== */
/*  C18-D15 (P1): Destructive & create double-submit locks                    */
/* ========================================================================== */

describe("C18-D15: Destructive & create double-submit locks across Sessions, Tools, AddPack & Reflex", () => {
  it("sessions/page.tsx blocks double-confirm on clearFinished and pruneWorktrees", async () => {
    const clearDef = deferred<Response>();
    const pruneDef = deferred<Response>();
    let clearCalls = 0;
    let pruneCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/sessions/clear") && m === "POST") {
          clearCalls += 1;
          return clearDef.promise;
        }
        if (u.includes("/worktrees/prune") && m === "POST") {
          pruneCalls += 1;
          return pruneDef.promise;
        }
        return Promise.resolve(jsonRes({ sessions: [], projects: [], builtin: [] }));
      }),
    );

    render(<SessionsPage />);
    // Arm & confirm Clear finished twice rapidly
    const clearBtn = await screen.findByRole("button", { name: /Clear finished/i });
    fireEvent.click(clearBtn); // arms
    const confirmClear = screen.getByRole("button", { name: /Move them to the trash/i });
    fireEvent.click(confirmClear);
    fireEvent.click(confirmClear);
    expect(clearCalls).toBe(1);

    // Arm & confirm Clean up leftover folders twice rapidly
    const pruneBtn = screen.getByRole("button", { name: /Clean up leftover folders/i });
    fireEvent.click(pruneBtn); // arms
    const confirmPrune = screen.getByRole("button", { name: /Clean up now/i });
    fireEvent.click(confirmPrune);
    fireEvent.click(confirmPrune);
    expect(pruneCalls).toBe(1);

    await act(async () => {
      clearDef.resolve(jsonRes({ cleared: 1 }));
      pruneDef.resolve(jsonRes({ pruned: [] }));
    });
  });

  it("ToolsPage blocks duplicate remove, removeServer, and suggest requests", async () => {
    const delToolDef = deferred<Response>();
    const delServerDef = deferred<Response>();
    const sugDef = deferred<Response>();
    let delToolCalls = 0;
    let delServerCalls = 0;
    let sugCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/tools/custom/my_tool") && m === "DELETE") {
          delToolCalls += 1;
          return delToolDef.promise;
        }
        if (u.includes("/mcp/servers/github") && m === "DELETE") {
          delServerCalls += 1;
          return delServerDef.promise;
        }
        if (u.includes("/mcp/suggest") && m === "POST") {
          sugCalls += 1;
          return sugDef.promise;
        }
        if (u.includes("/tools/custom")) {
          return Promise.resolve(
            jsonRes({
              tools: [
                {
                  name: "my_tool",
                  description: "A custom tool",
                  command: ["echo", "hi"],
                  parameters: [],
                  timeout_seconds: 30,
                },
              ],
            }),
          );
        }
        if (u.includes("/mcp/servers")) {
          return Promise.resolve(
            jsonRes({
              servers: [
                {
                  name: "github",
                  transport: "stdio",
                  command: "npx",
                  args: [],
                  enabled: true,
                  status: "connected",
                  tools: [],
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ sources: [], items: [], catalog: [], probes: [] }));
      }),
    );

    render(<ToolsPage />);
    // Suggest form double-submit
    const sugInput = await screen.findByPlaceholderText(/Postgres/i);
    fireEvent.change(sugInput, { target: { value: "Connect my database" } });
    const sugForm = sugInput.closest("form")!;
    fireEvent.submit(sugForm);
    fireEvent.submit(sugForm);
    expect(sugCalls).toBe(1);

    // Custom tool delete double-confirm
    const delBtn = await screen.findByRole("button", { name: /Delete tool "my_tool"|^Delete$/i });
    fireEvent.click(delBtn); // arms
    const delConfirm = screen.getByRole("button", { name: /Delete\?/i });
    fireEvent.click(delConfirm);
    fireEvent.click(delConfirm);
    expect(delToolCalls).toBe(1);

    // MCP server remove double-confirm
    const remBtns = screen.getAllByRole("button", { name: /^Remove$/i });
    fireEvent.click(remBtns[0]);
    const remConfirm = screen.getByRole("button", { name: /Remove\?/i });
    fireEvent.click(remConfirm);
    fireEvent.click(remConfirm);
    expect(delServerCalls).toBe(1);

    await act(async () => {
      delToolDef.resolve(jsonRes({ ok: true }));
      delServerDef.resolve(jsonRes({ ok: true }));
      sugDef.resolve(jsonRes({ suggestion: { name: "pg", reply: "Use pg", command: "npx", args: [] } }));
    });
  });

  it("AddPack blocks same-tick double-submit on import apply and HTTP server add", async () => {
    const applyDef = deferred<Response>();
    const addDef = deferred<Response>();
    let applyCalls = 0;
    let addCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/mcp/import/sources")) {
          return Promise.resolve(
            jsonRes({
              sources: [
                {
                  source: "claude_desktop",
                  label: "Claude Desktop",
                  readable: true,
                  servers: [{ name: "notes", exists: false, transport: "stdio", command: "npx", args: [] }],
                },
              ],
            }),
          );
        }
        if (u.includes("/mcp/import/apply") && m === "POST") {
          applyCalls += 1;
          return applyDef.promise;
        }
        if (u.includes("/mcp/servers") && m === "POST") {
          addCalls += 1;
          return addDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<AddPack onAdded={() => {}} />);
    const applyBtn = await screen.findByTestId("import-source-apply-claude_desktop");
    fireEvent.click(applyBtn);
    fireEvent.click(applyBtn);
    expect(applyCalls).toBe(1);

    // Switch to HTTP server door and double-click Add
    fireEvent.click(screen.getByRole("tab", { name: /Paste its address/i }));
    const urlInput = await screen.findByTestId("add-pack-url");
    fireEvent.change(urlInput, { target: { value: "https://mcp.example.com/mcp" } });
    const addBtn = screen.getByTestId("add-pack-http-add");
    fireEvent.click(addBtn);
    fireEvent.click(addBtn);
    expect(addCalls).toBe(1);

    await act(async () => {
      applyDef.resolve(jsonRes({ added: ["notes"], skipped: [], failed: [] }));
      addDef.resolve(jsonRes({ name: "mcp", tools_loaded: 2 }));
    });
  });

  it("reflex/page.tsx blocks same-tick double-submit on saveCalendar and removeCalendarUrl", async () => {
    const saveDef = deferred<Response>();
    const delDef = deferred<Response>();
    let saveCalls = 0;
    let delCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/triggers/calendar/url") && m === "DELETE") {
          delCalls += 1;
          return delDef.promise;
        }
        if (u.includes("/triggers/calendar") && m === "POST") {
          saveCalls += 1;
          return saveDef.promise;
        }
        if (u.includes("/triggers")) {
          return Promise.resolve(
            jsonRes({
              triggers: {
                calendar: { enabled: true, has_url: true, lead_minutes: 15 },
                email: { enabled: false },
                watchers: [],
              },
            }),
          );
        }
        return Promise.resolve(jsonRes({ rules: [], projects: [], agents: [], workflows: [] }));
      }),
    );

    render(<ReflexPage />);
    const saveBtn = await screen.findByRole("button", { name: /Save calendar trigger/i });
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(saveCalls).toBe(1);

    const calRemoveWrap = screen.getByTestId("calendar-url-remove");
    const armBtn = within(calRemoveWrap).getByRole("button", { name: /Remove/i });
    fireEvent.click(armBtn);
    const confirmBtn = within(calRemoveWrap).getByRole("button", { name: /Remove the link/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    expect(delCalls).toBe(1);

    await act(async () => {
      saveDef.resolve(jsonRes({ ok: true }));
      delDef.resolve(jsonRes({ removed: true }));
    });
  });
});
