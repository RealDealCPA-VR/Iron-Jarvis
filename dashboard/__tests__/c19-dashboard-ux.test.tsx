/**
 * Cycle 19 Track 19D (`doer-c19-ux`) — Comprehensive Falsifiable Dashboard UX
 * & Client-Security Regression Suite (`v1.825.0` -> `v1.826.0`).
 *
 * Covers ALL 15 verified findings (`C19-D1`..`C19-D15`) against real React
 * components, real `react-markdown` + `remark-gfm`, real `lib/api.ts` over
 * stubbed `fetch`, real `EventsHub`/`EventsProvider`, real `DaemonEpochContext`,
 * and React 19 pre-passive-effect (`useLayoutEffect` & `flushSync`) probes:
 *   1.  C19-D1  (P0): Markdown `DocPreview` + `DocLinkedText` remote-image gate,
 *       `safeExternalUrl` + `noopener noreferrer` link safety, percent-encoded
 *       backslash/control-char rejection, and React 19 mount-effect safety.
 *   2.  C19-D2  (P0): `ConnectionsPage` OAuth `postMessage` origin allowlist
 *       rejecting untrusted & `"null"` origins while accepting daemon loopback.
 *   3.  C19-D3  (P0): `lib/prComments.ts` `prUrl`/`comment.url` sanitization,
 *       `PrCommentsLine` `noopener noreferrer`, hidden-tab interval teardown +
 *       visible catch-up, and cross-thread reset/isolation.
 *   4.  C19-D4  (P0): `CodeCouncilAsk` & `CodeCouncilCard` double-submit lock,
 *       rejection unlock, cross-session drop, monotonic `readSeqRef`, and
 *       `stopBusyRef` / prop-change reset.
 *   5.  C19-D5  (P0): `BrowserPage` `ApprovalCard` React 19 mount safety,
 *       ABA `genRef` guard, and `mountedRef` guard.
 *   6.  C19-D6  (P0): `EnableDialog` React 19 mount safety + `prevBusyRef` +
 *       ABA `genRef` + `ToolsPage.confirmEnable` synchronous `confirmBusyRef`.
 *   7.  C19-D7  (P1): `promoteFileToKnowledge` bearer auth in `Authorization`
 *       header instead of `?token=` query string.
 *   8.  C19-D8  (P1): URL sanitization in `buildApp.ts`, `buildAppGit.ts`,
 *       `otherTools.ts`, `yourPhone.ts` + `StartComposer.NoToolHelp` epoch
 *       recovery & `noopener noreferrer`.
 *   9.  C19-D9  (P1): `TonightList` `TaskRow.act()` lock/disable, `TaskForm`
 *       cross-folder `makeRepo()` guard & epoch recovery, `TonightList.refresh()`
 *       epoch/seq/mounted guards.
 *  10.  C19-D10 (P1): `memoryUsed.ts`, `MemoryUsed.tsx`, `NotBroughtUp.tsx` URL
 *       hardening, React 19 mount safety, ABA guard, and stale-error list protection.
 *  11.  C19-D11 (P1): `CodePanes.tsx` triple React 19 mount-effect preservation
 *       (`CodeSessionTerminal`, `CodeChangesPane`, `CodeSessionPane`).
 *  12.  C19-D12 (P1): `HarnessPanes` `SessionChanges` cold-start epoch recovery +
 *       cross-session diff clearing; `HarnessSessionRail` `WhatAnswers` React 19
 *       mount-effect safety.
 *  13.  C19-D13 (P1): `DocCanvas`, `SheetCanvas`, `ChartCanvas` cross-document
 *       and post-unmount save/restore/`action.reverted` guards.
 *  14.  C19-D14 (P1): All 7 high-stakes gates (`ReviewPanel`, `InterruptedJobActions`,
 *       `GoalBudgetAdd`, `GoalMarkDone`, `AgentCards`/`StopTeammate`,
 *       `ClientQuestion`, `PeerQuestion`) React 19 mount safety + ABA + unmount.
 *  15.  C19-D15 (P1): `useChatRefSearch` epoch/abort/cleanup, `PaneRail` in-flight
 *       cap preservation & close/reopen ABA, `NaturalVoiceLine` `audio.onerror`
 *       ObjectURL revocation, `BrainProfiles` `loadSeqRef` + `/skills` epoch/cleanup,
 *       `YourPhone` `press()` `mountedRef`.
 */
import fs from "node:fs";
import path from "node:path";
import React, { useLayoutEffect, useRef } from "react";
import { flushSync } from "react-dom";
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
  pathname: "/chat",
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

const modalState = vi.hoisted(() => ({
  sync: false,
}));

const pickerState = vi.hoisted(() => ({
  onPick: null as null | ((p: string) => void),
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

vi.mock("@/components/FilePickerModal", () => ({
  FilePickerModal: ({
    onPick,
  }: {
    open?: boolean;
    onPick?: (p: string) => void;
  }) => {
    pickerState.onPick = onPick ?? null;
    return null;
  },
}));

vi.mock("@/components/terminal/TerminalPane", () => ({
  TerminalPane: ({ id }: { id: string }) => <div data-testid={`mock-terminal-pane-${id}`}>Terminal {id}</div>,
}));

/* ---- real module imports -------------------------------------------------- */

import { __resetApiCache, cacheSet } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { EventsHub, EventsProvider } from "@/lib/useEvents";
import { DocPreview } from "@/components/chat/DocPreview";
import { DocLinkedMarkdown } from "@/components/DocLinkedText";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { decodeComment, decodePrCommentsView } from "@/lib/prComments";
import { ANSWER_RUN_READ_MS, PrCommentsLine } from "@/components/harness/PrCommentsLine";
import { CodeCouncilAsk, CodeCouncilCard } from "@/components/council/CodeCouncil";
import BrowserPage from "@/components/settings/pages/BrowserPage";
import { EnableDialog, type EnablePlan } from "@/components/tools/EnableDialog";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import { decodeCodeSession, getToolLinks, type CodeEvent, type CodeSession, type CodingTool } from "@/lib/buildApp";
import { decodeAppGit, openAppPr } from "@/lib/buildAppGit";
import { decodeOtherTools } from "@/lib/otherTools";
import { decodeSecure, decodeView } from "@/lib/yourPhone";
import { StartComposer } from "@/components/buildCode/StartComposer";
import { TonightList } from "@/components/harness/TonightList";
import { decodeMemoryUsed } from "@/lib/memoryUsed";
import { MemoryUsed } from "@/components/chat/MemoryUsed";
import { decodeExcluded, NotBroughtUp } from "@/components/memory/NotBroughtUp";
import { CodePanes } from "@/components/buildCode/CodePanes";
import { choosePaneNext, HarnessPanes } from "@/components/harness/HarnessPanes";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { DocCanvas } from "@/components/canvas/DocCanvas";
import { SheetCanvas } from "@/components/canvas/SheetCanvas";
import { ChartCanvas } from "@/components/canvas/ChartCanvas";
import { ReviewPanel } from "@/components/ReviewPanel";
import { InterruptedJobActions } from "@/components/InterruptedJobs";
import { GoalBudgetAdd } from "@/components/GoalBudgetAdd";
import { GoalMarkDone } from "@/components/GoalMarkDone";
import { AgentCards } from "@/components/agents/mission/AgentCards";
import { ClientQuestion } from "@/components/chat/ClientQuestion";
import { PeerQuestion } from "@/components/chat/PeerQuestion";
import { useChatRefSearch } from "@/lib/chatRefs";
import { PaneRail, type RailPane } from "@/components/terminal/PaneRail";
import { NaturalVoiceLine } from "@/components/settings/NaturalVoiceLine";
import { BrainProfiles } from "@/components/settings/BrainProfiles";
import { YourPhone } from "@/components/settings/YourPhone";
import type { BuildSessionView } from "@/lib/buildSessions";
import type { BuildAccount } from "@/lib/buildAccounts";
import type { Review, TerminalInfo } from "@/lib/types";
import type { GoalRecord } from "@/components/GoalsStrip";
import type { MissionMember } from "@/lib/mission";
import type { ChatClientQuestion } from "@/lib/clients";
import type { ChatPeerQuestion } from "@/lib/peerQuestion";

/* ---- test helpers --------------------------------------------------------- */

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

function reqPath(input: RequestInfo | URL): string {
  const u = reqUrl(input);
  try {
    return new URL(u, "http://127.0.0.1:8787").pathname;
  } catch {
    return u;
  }
}

class FakeWS {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeWS[] = [];
  readyState = 0;
  url: string;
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
  send(_data: string) {}
  close(code = 1000) {
    this.readyState = FakeWS.CLOSED;
    this.onclose?.({ code });
  }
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

function readDash(rel: string): string {
  return fs.readFileSync(path.resolve(__dirname, "..", rel), "utf8").replace(/\r\n/g, "\n");
}

beforeEach(() => {
  __resetApiCache();
  FakeWS.instances = [];
  modalState.sync = false;
  pickerState.onPick = null;
  navState.pathname = "/chat";
  navState.search = "";
  navState.push.mockReset();
  navState.replace.mockReset();
  navState.back.mockReset();
  daemonState.health = null;
  daemonState.online = true;
  daemonState.connected = true;
  daemonState.refresh.mockReset();
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/* ========================================================================== */
/*  1. C19-D1 (P0): Markdown DocPreview remote images, links & mount safety   */
/* ========================================================================== */

describe("C19-D1 (P0): DocPreview & DocLinkedText media gate, safe links & mount safety", () => {
  const VALID_SRC = "src_aaaa1111aaaa1111";
  const FORGED_SRC = "src_ffffffffffffffff";

  it("gates remote tracking images and enforces safeExternalUrl + noopener noreferrer on both plain and linked markdown", async () => {
    const md = [
      "![tracker](https://attacker.invalid/track?doc=tax)",
      "[Open](https://attacker.invalid/report)",
      "[BadJs](javascript:alert(1))",
      "[ProtoRel](//evil.invalid/x)",
      "[Creds](https://user:pass@evil.invalid/x)",
      "[Local](/docs/guide)",
      "[Section](#summary)",
      `[RealFig](#source/${VALID_SRC})`,
      `[FakeFig](#source/${FORGED_SRC})`,
    ].join("\n\n");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = reqPath(input);
        if (p === "/documents/preview") {
          return jsonRes({
            kind: "markdown",
            name: "tax.md",
            path: "C:\\tax.md",
            suffix: ".md",
            content: md,
            linked_content: md,
            links: [{ shown: "RealFig", key: "1", where: { line: 1 }, ids: [VALID_SRC] }],
          });
        }
        if (p === "/documents/siblings") return jsonRes({ files: [] });
        if (p === "/documents/places") return jsonRes({ places: [] });
        return jsonRes({});
      }),
    );

    const { container, unmount } = render(<DocPreview path="C:\\tax.md" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByText("Open")).toBeInTheDocument());

    // Remote tracking pixel MUST NOT auto-fetch via raw <img>.
    expect(container.querySelector('img[src*="attacker.invalid"]')).toBeNull();
    // External https link gets target="_blank" + rel="noopener noreferrer".
    const ext = screen.getByRole("link", { name: "Open" });
    expect(ext).toHaveAttribute("href", "https://attacker.invalid/report");
    expect(ext).toHaveAttribute("target", "_blank");
    expect(ext).toHaveAttribute("rel", "noopener noreferrer");
    // Unsafe links render as plain text, never <a>.
    expect(screen.queryByRole("link", { name: "BadJs" })).toBeNull();
    expect(screen.queryByRole("link", { name: "ProtoRel" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Creds" })).toBeNull();
    expect(screen.getByText("BadJs")).toBeInTheDocument();
    expect(screen.getByText("ProtoRel")).toBeInTheDocument();
    expect(screen.getByText("Creds")).toBeInTheDocument();
    // Relative anchors stay local links (no target="_blank").
    const local = screen.getByRole("link", { name: "Local" });
    expect(local).toHaveAttribute("href", "/docs/guide");
    expect(local).not.toHaveAttribute("target");
    const hash = screen.getByRole("link", { name: "Section" });
    expect(hash).toHaveAttribute("href", "#summary");
    // Valid daemon figure stays a DocFigure SourceLink press; forged #source stays text.
    expect(screen.getByTestId("source-link")).toHaveTextContent("RealFig");
    expect(screen.queryByRole("link", { name: "FakeFig" })).toBeNull();
    expect(screen.getByText("FakeFig")).toBeInTheDocument();
    unmount();

    // Plain markdown branch (no linked_content) ALSO gates remote images and hardens links.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = reqPath(input);
        if (p === "/documents/preview") {
          return jsonRes({
            kind: "markdown",
            name: "plain.md",
            path: "C:\\plain.md",
            suffix: ".md",
            content: "![px](https://tracker.invalid/p.gif)\n\n[Go](https://safe.example/doc)\n\n[Xss](javascript:alert(1))",
          });
        }
        if (p === "/documents/siblings") return jsonRes({ files: [] });
        if (p === "/documents/places") return jsonRes({ places: [] });
        return jsonRes({});
      }),
    );

    const view2 = render(<DocPreview path="C:\\plain.md" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole("link", { name: "Go" })).toBeInTheDocument());
    expect(view2.container.querySelector('img[src*="tracker.invalid"]')).toBeNull();
    const go = screen.getByRole("link", { name: "Go" });
    expect(go).toHaveAttribute("target", "_blank");
    expect(go).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("link", { name: "Xss" })).toBeNull();
  });

  it("DocLinkedMarkdown rejects raw and percent-encoded backslash/control-char relative hrefs", () => {
    render(
      <DocLinkedMarkdown
        text={"[SlashBack](/\\evil.com) [EncCtrl](/ok%00bad) [Ctrl](https://ok.example/ok)"}
        allowed={new Set()}
      />,
    );
    expect(screen.queryByRole("link", { name: "SlashBack" })).toBeNull();
    expect(screen.queryByRole("link", { name: "EncCtrl" })).toBeNull();
    expect(screen.getByRole("link", { name: "Ctrl" })).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("preserves saveBusyRef and saveGenRef when Save is triggered before React 19 passive mount effects flush", async () => {
    const saveGate = deferred<Response>();
    let saveCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/documents/save-copy" && init?.method === "POST") {
          saveCalls += 1;
          return saveGate.promise;
        }
        if (p === "/documents/preview") {
          return jsonRes({ kind: "text", name: "a.txt", path: "C:\\a.txt", suffix: ".txt", content: "hello" });
        }
        if (p === "/documents/siblings") return jsonRes({ files: [] });
        if (p === "/documents/places") return jsonRes({ places: [] });
        return jsonRes({});
      }),
    );

    render(
      <LayoutEffectTrigger
        onLayout={() => {
          // Trigger saveTo directly during layout commit, strictly BEFORE passive mount effects flush.
          pickerState.onPick?.("C:\\DestFolder");
        }}
      >
        <DocPreview path="C:\\a.txt" onClose={vi.fn()} />
      </LayoutEffectTrigger>,
    );

    // Passive mount effects have now flushed; saveBusyRef MUST STILL lock out a second save,
    // and resolving the first save MUST land "Saved to ..." (saveGenRef was NOT bumped).
    expect(saveCalls).toBe(1);
    act(() => {
      pickerState.onPick?.("C:\\DestFolder");
    });
    expect(saveCalls).toBe(1);
    expect(screen.getByRole("button", { name: /Choose folder/i })).toBeDisabled();

    await act(async () => {
      saveGate.resolve(jsonRes({ path: "C:\\DestFolder\\a.txt", folder: "C:\\DestFolder" }));
      await Promise.resolve();
      await Promise.resolve();
    });

    await waitFor(() => expect(screen.getByText(/Saved to C:\\DestFolder\\a\.txt/)).toBeInTheDocument());
    expect(saveCalls).toBe(1);
  });
});

/* ========================================================================== */
/*  2. C19-D2 (P0): ConnectionsPage OAuth postMessage origin allowlist        */
/* ========================================================================== */

describe("C19-D2 (P0): ConnectionsPage OAuth postMessage origin validation", () => {
  it("rejects untrusted and 'null' origins and accepts only daemon/loopback origins", async () => {
    vi.useFakeTimers();
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    let connReads = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = reqPath(input);
        if (p === "/connections") {
          connReads += 1;
          return jsonRes({
            connections: [
              {
                provider: "google",
                display_name: "Google",
                method: "oauth",
                supports_oauth: true,
                connected: false,
                oauth_client_configured: true,
              },
            ],
          });
        }
        if (p === "/oauth/google/start") {
          return jsonRes({ authorization_url: "https://accounts.google.com/o/oauth2/v2/auth" });
        }
        if (p === "/routing/quality") return jsonRes({ bar: 0.7, min_samples: 3, rows: [] });
        if (p === "/fleet") return jsonRes({ nodes: [] });
        return jsonRes({});
      }),
    );

    render(<ConnectionsPage />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    const signInBtn = screen.getByRole("button", { name: /Log in with your account/i });
    await act(async () => {
      fireEvent.click(signInBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(openSpy).toHaveBeenCalled();

    // 1. Untrusted external origin MUST be ignored.
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "https://evil.example",
          data: { type: "ironjarvis-oauth", provider: "google", ok: true },
        }),
      );
    });
    expect(screen.queryByText(/Google connected via OAuth/i)).toBeNull();

    // 2. Sandboxed iframe `"null"` origin MUST be ignored (cannot spoof cancel/kill poll).
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "null",
          data: { type: "ironjarvis-oauth", provider: "google", ok: false },
        }),
      );
    });
    expect(screen.queryByText(/OAuth was cancelled or failed/i)).toBeNull();

    // Poll MUST still be running after spoofed messages.
    const beforePoll = connReads;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    expect(connReads).toBeGreaterThan(beforePoll);

    // 3. Legitimate daemon loopback origin IS accepted and stops polling.
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "http://127.0.0.1:8787",
          data: { type: "ironjarvis-oauth", provider: "google", ok: true },
        }),
      );
    });
    expect(screen.getByText(/Google connected via OAuth/i)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  3. C19-D3 (P0): prComments URL sanitization, hidden polling & threadId    */
/* ========================================================================== */

describe("C19-D3 (P0): lib/prComments URL safety & PrCommentsLine lifecycle", () => {
  it("sanitizes prUrl and comment.url strictly through safeExternalUrl (https only)", () => {
    expect(decodePrCommentsView({ pr_url: "javascript:alert(1)", comments: [] }).prUrl).toBe("");
    expect(decodePrCommentsView({ pr_url: "https://user:pass@evil.com/pr/1", comments: [] }).prUrl).toBe("");
    expect(decodePrCommentsView({ pr_url: "http://github.com/o/r/pull/1", comments: [] }).prUrl).toBe("");
    expect(decodePrCommentsView({ pr_url: "https://github.com/o/r/pull/1", comments: [] }).prUrl).toBe(
      "https://github.com/o/r/pull/1",
    );

    const base = { id: "c1", kind: "line", author: "sam", author_kind: "owner", body: "fix" };
    expect(decodeComment({ ...base, url: "https://user:pass@evil.com/x" })?.url).toBe("");
    expect(decodeComment({ ...base, url: "https://evil.com\\@github.com/x" })?.url).toBe("");
    expect(decodeComment({ ...base, url: "https://github.com/o/r/pull/1#r1" })?.url).toBe(
      "https://github.com/o/r/pull/1#r1",
    );
  });

  it("tears down polling while hidden (zero timer/render churn), catches up on visible, renders noopener noreferrer, and isolates threadId switches", async () => {
    vi.useFakeTimers();
    let reads = 0;
    let hidden = false;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => (hidden ? "hidden" : "visible"),
    });

    const answerGate = deferred<Response>();
    const onAnswered = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p.endsWith("/pr-comments/answer") && init?.method === "POST") {
          return answerGate.promise;
        }
        if (p.endsWith("/pr-comments")) {
          reads += 1;
          const isB = p.includes("thread-b");
          return jsonRes({
            pr_url: "https://github.com/acme/repo/pull/7",
            answering_run: !isB,
            comments: [
              {
                id: isB ? "cb" : "ca",
                kind: "line",
                author: isB ? "bob" : "sam",
                author_kind: "owner",
                ticked: true,
                path: "a.ts",
                line: 1,
                body: isB ? "Thread B comment" : "Thread A comment",
                url: "https://github.com/acme/repo/pull/7#discussion_r1",
                state: "new",
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const rawA = { ids: ["ca"], n: 1, authors: ["sam"], stopped: false, answered: false };
    const rawB = { ids: ["cb"], n: 1, authors: ["bob"], stopped: false, answered: false };

    try {
      const { rerender } = render(
        <PrCommentsLine
          card
          threadId="thread-a"
          raw={rawA}
          content=""
          archived={false}
          busy={false}
          onAnswered={onAnswered}
        />,
      );

      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });

      const openLink = screen.getByRole("link", { name: /Open on GitHub/i });
      expect(openLink).toHaveAttribute("rel", "noopener noreferrer");

      // Hide tab: zero reads while hidden across multiple intervals.
      hidden = true;
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      const readsWhenHidden = reads;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ANSWER_RUN_READ_MS * 4);
      });
      expect(reads).toBe(readsWhenHidden);

      // Show tab: immediate catch-up read on visible edge.
      hidden = false;
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve();
      });
      expect(reads).toBe(readsWhenHidden + 1);

      // Start Answer these on Thread A, switch to Thread B before it settles.
      fireEvent.click(screen.getByTestId("pr-comments-answer"));
      rerender(
        <PrCommentsLine
          card
          threadId="thread-b"
          raw={rawB}
          content=""
          archived={false}
          busy={false}
          onAnswered={onAnswered}
        />,
      );

      await act(async () => {
        answerGate.resolve(jsonRes({ turn_id: "turn-from-a" }));
        await Promise.resolve();
        await Promise.resolve();
      });

      // Thread A's response MUST NOT invoke onAnswered on Thread B, and Thread B loads cleanly.
      expect(onAnswered).not.toHaveBeenCalled();
      expect(screen.getByText("Thread B comment")).toBeInTheDocument();
      expect(screen.queryByText("Thread A comment")).toBeNull();
    } finally {
      delete (document as unknown as Record<string, unknown>).hidden;
      delete (document as unknown as Record<string, unknown>).visibilityState;
    }
  });
});

/* ========================================================================== */
/*  4. C19-D4 (P0): CodeCouncilAsk & CodeCouncilCard locks & stale reads      */
/* ========================================================================== */

describe("C19-D4 (P0): CodeCouncilAsk & CodeCouncilCard race hardening", () => {
  it("CodeCouncilAsk locks same-tick double Start, unlocks on rejection, and drops cross-session onStarted", async () => {
    let planCalls = 0;
    let startCalls = 0;
    const startGate = deferred<Response>();
    const onStarted = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/models") {
          return jsonRes({
            models: [
              { provider: "anthropic", model: "claude-sonnet", label: "Sonnet", local: false, available: true },
              { provider: "openai", model: "gpt-5", label: "GPT-5", local: false, available: true },
            ],
          });
        }
        if (p === "/build/app/harnesses") {
          return jsonRes({
            tools: [
              { id: "claude-code", label: "Claude Code", installed: true, signed_in: true },
              { id: "codex", label: "Codex", installed: true, signed_in: true },
            ],
          });
        }
        if (p.endsWith("/council/plan") && init?.method === "POST") {
          planCalls += 1;
          if (planCalls === 1) {
            throw new Error("Planner unavailable");
          }
          return jsonRes({
            plan_id: `plan-${planCalls}`,
            task: "Fix auth",
            folder: "C:\\repo",
            mode: "worktree",
            base: "main",
            can_branch: true,
            seats: [
              { id: "s1", label: "Claude Code", kind: "tool", tool: "claude-code", ok: true },
              { id: "s2", label: "Codex", kind: "tool", tool: "codex", ok: true },
            ],
          });
        }
        if (p.endsWith("/council/start") && init?.method === "POST") {
          startCalls += 1;
          if (startCalls === 1) {
            return jsonRes({ detail: "Start rejected by daemon" }, 500);
          }
          return startGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <CodeCouncilAsk sessionId="sess-a" onClose={vi.fn()} onStarted={onStarted} />,
    );
    const trigger = await screen.findByTestId("harness-try-on");
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByText("Anthropic API"));
    fireEvent.click(await screen.findByText("Sonnet"));
    fireEvent.click(await screen.findByText("OpenAI API"));
    fireEvent.click(await screen.findByText("GPT-5"));
    fireEvent.click(screen.getByTestId("harness-try-on-done"));

    // 1. Rejected plan surfaces error, unlocks busyRef, and allows retry.
    fireEvent.click(screen.getByTestId("code-council-show"));
    expect(await screen.findByTestId("code-council-refused")).toHaveTextContent(/not responding|isn't responding/i);
    expect(screen.getByTestId("code-council-show")).not.toBeDisabled();

    fireEvent.click(screen.getByTestId("code-council-show"));
    const firstStartBtn = await screen.findByTestId("council-start");
    expect(planCalls).toBe(2);

    // 2. Rejected start surfaces error, clears plan, unlocks busyRef, and allows retry.
    fireEvent.click(firstStartBtn);
    expect(await screen.findByTestId("code-council-refused")).toHaveTextContent(/Start rejected by daemon/i);
    expect(screen.getByTestId("code-council-show")).not.toBeDisabled();
    expect(startCalls).toBe(1);

    fireEvent.click(screen.getByTestId("code-council-show"));
    const startBtn = await screen.findByTestId("council-start");
    expect(planCalls).toBe(3);

    // 3. Same-tick double click MUST fire only 1 POST /council/start (total 2).
    act(() => {
      startBtn.click();
      startBtn.click();
    });
    expect(startCalls).toBe(2);

    // 4. Switch sessionId mid-flight -> resolving sess-a's start MUST NOT call onStarted.
    rerender(<CodeCouncilAsk sessionId="sess-b" onClose={vi.fn()} onStarted={onStarted} />);
    await act(async () => {
      startGate.resolve(jsonRes({ thread: "th-a", turn: "tu-a" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onStarted).not.toHaveBeenCalled();
  });

  it("CodeCouncilCard drops stale older poll, locks double Stop, and resets on key change", async () => {
    let fakeNow = 10_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const read1 = deferred<Response>();
    const read2 = deferred<Response>();
    const stopGate = deferred<Response>();
    let readCount = 0;
    let stopCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p.endsWith("/council") && (!init?.method || init.method === "GET")) {
          readCount += 1;
          if (readCount === 1) return read1.promise;
          if (readCount === 2) return read2.promise;
          return jsonRes({ running: false, archived: false, card: null });
        }
        if (p.endsWith("/stop") && init?.method === "POST") {
          stopCalls += 1;
          return stopGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <CodeCouncilCard sessionId="s1" thread="th1" turn="tu1" task="Refactor" readEveryMs={60_000} />
      </DaemonEpochContext.Provider>,
    );
    expect(readCount).toBe(1);

    // Advance past api.ts 500ms GET coalesce window and bump epoch while read1 is still pending.
    fakeNow += 2_000;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <CodeCouncilCard sessionId="s1" thread="th1" turn="tu1" task="Refactor" readEveryMs={60_000} />
      </DaemonEpochContext.Provider>,
    );
    expect(readCount).toBe(2);

    // Newer read2 settles first with running=true, then older read1 fails (null).
    await act(async () => {
      read2.resolve(jsonRes({ running: true, archived: false, card: null, attempts: [] }));
      await Promise.resolve();
      await Promise.resolve();
    });
    const stopBtn = await screen.findByTestId("code-council-stop");

    await act(async () => {
      read1.resolve(jsonRes({ detail: "stale failure" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    // Older failed read1 MUST NOT overwrite newer read2 with unread error!
    expect(screen.queryByText(/could not be read just now/i)).toBeNull();
    expect(screen.getByTestId("code-council-stop")).toBeInTheDocument();

    // Same-tick double click on Stop fires only 1 POST.
    act(() => {
      stopBtn.click();
      stopBtn.click();
    });
    expect(stopCalls).toBe(1);

    // Switching (sessionId, thread, turn) resets stale state.
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <CodeCouncilCard sessionId="s2" thread="th2" turn="tu2" task="New task" readEveryMs={60_000} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      stopGate.resolve(jsonRes({ ok: false }, 500));
      await Promise.resolve();
    });
    expect(screen.queryByText(/could not be stopped/i)).toBeNull();
  });
});

/* ========================================================================== */
/*  5. C19-D5 (P0): BrowserPage ApprovalCard mount safety, ABA & unmount      */
/* ========================================================================== */

describe("C19-D5 (P0): BrowserPage ApprovalCard React 19 mount & ABA safety", () => {
  it("preserves busyRef across React 19 mount effect flush and blocks concurrent opposite verdict", async () => {
    const verdictGate = deferred<Response>();
    const posted: string[] = [];

    cacheSet("/computeruse/approvals", {
      approvals: [
        {
          id: "apr-1",
          run_id: "run-1",
          action_json: JSON.stringify({ kind: "click", target: "Submit" }),
          reason: "Submit payment form",
          created_at: "2026-12-29T00:00:00Z",
        },
      ],
    });
    cacheSet("/computeruse/status", { enabled: true, headless: false, allowed_domains: [] });
    cacheSet("/computeruse/runs?limit=20", { runs: [] });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p.startsWith("/computeruse/approvals/apr-1/") && init?.method === "POST") {
          posted.push(p);
          return verdictGate.promise;
        }
        if (p === "/computeruse/approvals") {
          return jsonRes({
            approvals: [
              {
                id: "apr-1",
                run_id: "run-1",
                action_json: JSON.stringify({ kind: "click", target: "Submit" }),
                reason: "Submit payment form",
                created_at: "2026-12-29T00:00:00Z",
              },
            ],
          });
        }
        if (p === "/computeruse/status") return jsonRes({ enabled: true, headless: false, allowed_domains: [] });
        if (p === "/computeruse/runs") return jsonRes({ runs: [] });
        if (p === "/browser/status") return jsonRes({ access: "off", connected: false });
        if (p === "/settings/values") return jsonRes({ values: {} });
        return jsonRes({});
      }),
    );

    const hub = new EventsHub();
    const { unmount } = render(
      <EventsProvider hub={hub}>
        <LayoutEffectTrigger
          onLayout={(root) => {
            within(root).getByRole("button", { name: /Allow once/i }).click();
          }}
        >
          <BrowserPage />
        </LayoutEffectTrigger>
      </EventsProvider>,
    );

    // Passive mount effects have flushed. Allow once MUST STILL be disabled and locked.
    expect(posted).toEqual(["/computeruse/approvals/apr-1/approve"]);
    expect(screen.getByRole("button", { name: /Allowing/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Deny/i })).toBeDisabled();

    // Unmount mid-flight -> resolving must not throw or touch unmounted state.
    unmount();
    await act(async () => {
      verdictGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(posted).toHaveLength(1);
  });
});

/* ========================================================================== */
/*  6. C19-D6 (P0): EnableDialog & ToolsPage.confirmEnable lock hardening     */
/* ========================================================================== */

describe("C19-D6 (P0): EnableDialog mount/ABA safety & ToolsPage confirmBusyRef", () => {
  const planA: EnablePlan = {
    id: "ext-a",
    kind: "extension",
    title: "GitHub",
    summary: "Connect GitHub",
    official: true,
    caps: [],
    fields: [],
  };
  const planB: EnablePlan = { ...planA, id: "ext-b", title: "Notion" };

  it("EnableDialog keeps submittingRef locked across React 19 mount flush and defeats A->B->A ABA", async () => {
    modalState.sync = true;
    const gateA1 = deferred<void>();
    const gateA2 = deferred<void>();
    let calls = 0;
    const onEnable = vi.fn(() => {
      calls += 1;
      return calls === 1 ? gateA1.promise : gateA2.promise;
    });

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByTestId("enable-confirm").click();
        }}
      >
        <EnableDialog plan={planA} busy={false} onCancel={vi.fn()} onEnable={onEnable} />
      </LayoutEffectTrigger>,
    );

    // Mount effect flushed with busy=false: second click MUST STILL be blocked!
    fireEvent.click(screen.getByTestId("enable-confirm"));
    expect(onEnable).toHaveBeenCalledTimes(1);

    // ABA: A -> B -> A while A1's promise is still pending.
    rerender(<EnableDialog plan={planB} busy={false} onCancel={vi.fn()} onEnable={onEnable} />);
    rerender(<EnableDialog plan={planA} busy={false} onCancel={vi.fn()} onEnable={onEnable} />);

    // Start A2.
    fireEvent.click(screen.getByTestId("enable-confirm"));
    expect(onEnable).toHaveBeenCalledTimes(2);

    // Resolve stale A1 — MUST NOT unlock A2!
    await act(async () => {
      gateA1.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByTestId("enable-confirm"));
    expect(onEnable).toHaveBeenCalledTimes(2);

    // Resolve A2 -> unlocks cleanly.
    await act(async () => {
      gateA2.resolve();
      await Promise.resolve();
    });
  });

  it("ToolsPage.confirmEnable locks concurrent double submission with confirmBusyRef", async () => {
    modalState.sync = true;
    const addGate = deferred<Response>();
    let addCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/mcp/servers" && init?.method === "POST") {
          addCalls += 1;
          return addGate.promise;
        }
        if (p === "/mcp/servers") return jsonRes({ servers: [] });
        if (p === "/mcp/catalog") {
          return jsonRes({
            catalog: [
              {
                id: "fs-ext",
                name: "Filesystem",
                description: "Read files",
                command: "npx",
                args: ["-y", "mcp-fs"],
                official: true,
              },
            ],
          });
        }
        if (p === "/tools") return jsonRes({ tools: [] });
        if (p === "/tools/custom") return jsonRes({ tools: [] });
        if (p === "/tools/suite") return jsonRes({ tools: [] });
        if (p === "/packs") return jsonRes({ packs: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        return jsonRes({});
      }),
    );

    const { unmount } = render(<ToolsPage />);
    const enableBtn = await screen.findByTestId("pack-add-fs-ext");
    fireEvent.click(enableBtn);
    const confirmBtn = await screen.findByTestId("enable-confirm");
    act(() => {
      confirmBtn.click();
      confirmBtn.click();
    });
    expect(addCalls).toBe(1);

    // Unmount mid-enable -> resolving must not throw.
    unmount();
    await act(async () => {
      addGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(addCalls).toBe(1);
  });

  it("ToolsPage.confirmEnable keeps EnableDialog locked across POST /mcp/servers and auto=true PATCH /mcp/servers/{id}", async () => {
    modalState.sync = true;
    const patchGate = deferred<Response>();
    let addCalls = 0;
    let patchCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/mcp/servers" && init?.method === "POST") {
          addCalls += 1;
          return jsonRes({ ok: true, tools_loaded: 2 });
        }
        if (p === "/mcp/servers/fs-ext" && init?.method === "PATCH") {
          patchCalls += 1;
          return patchGate.promise;
        }
        if (p === "/mcp/servers") return jsonRes({ servers: [] });
        if (p === "/mcp/catalog") {
          return jsonRes({
            catalog: [
              {
                id: "fs-ext",
                name: "Filesystem",
                description: "Read files",
                command: "npx",
                args: ["-y", "mcp-fs"],
                official: true,
              },
              {
                id: "git-ext",
                name: "Git",
                description: "Inspect repo",
                command: "npx",
                args: ["-y", "mcp-git"],
                official: true,
              },
            ],
          });
        }
        if (p === "/tools") return jsonRes({ tools: [] });
        if (p === "/tools/custom") return jsonRes({ tools: [] });
        if (p === "/tools/suite") return jsonRes({ tools: [] });
        if (p === "/packs") return jsonRes({ packs: [] });
        if (p === "/skills") return jsonRes({ skills: [] });
        return jsonRes({});
      }),
    );

    render(<ToolsPage />);
    fireEvent.click(await screen.findByTestId("pack-add-fs-ext"));
    fireEvent.click(await screen.findByTestId("enable-allow"));
    fireEvent.click(screen.getByTestId("enable-confirm"));

    // addMcpServer has already resolved and cleared mcpBusy, while PATCH auto_approve is STILL pending.
    await waitFor(() => expect(patchCalls).toBe(1));
    expect(addCalls).toBe(1);

    // Dialog MUST stay busy/locked (Cancel & Enable disabled) so user cannot cancel or clobber another dialog!
    const confirmBtn = screen.getByTestId("enable-confirm");
    const cancelBtn = within(screen.getByTestId("enable-dialog")).getByRole("button", { name: /^Cancel$/i });
    expect(confirmBtn).toBeDisabled();
    expect(cancelBtn).toBeDisabled();

    // Even programmatic clicks on Cancel, Enable, or another pack's Add button MUST NOT close or clobber the dialog.
    fireEvent.click(cancelBtn);
    fireEvent.click(confirmBtn);
    fireEvent.click(screen.getByTestId("pack-add-git-ext"));
    expect(screen.getByTestId("enable-dialog")).toHaveAttribute("aria-label", "Enable Filesystem");
    expect(addCalls).toBe(1);
    expect(patchCalls).toBe(1);

    // Resolving PATCH closes the dialog cleanly and allows opening Git next.
    await act(async () => {
      patchGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByTestId("enable-dialog")).toBeNull());

    fireEvent.click(screen.getByTestId("pack-add-git-ext"));
    expect(await screen.findByTestId("enable-dialog")).toHaveAttribute("aria-label", "Enable Git");
  });
});

/* ========================================================================== */
/*  7. C19-D7 (P1): promoteFileToKnowledge Authorization header (no ?token=)  */
/* ========================================================================== */

describe("C19-D7 (P1): promoteFileToKnowledge uses Authorization header, never ?token=", () => {
  it("strips &token= from /documents/file fetch URL and passes Bearer header", () => {
    const src = readDash("app/chat/page.tsx");
    const idx = src.indexOf("async function promoteFileToKnowledge");
    expect(idx).toBeGreaterThan(-1);
    const body = src.slice(idx, idx + 800);
    expect(body).not.toContain("&token=");
    expect(body).toContain("Authorization: `Bearer ${tok}`");
  });
});

/* ========================================================================== */
/*  8. C19-D8 (P1): URL decoders & StartComposer NoToolHelp epoch recovery    */
/* ========================================================================== */

describe("C19-D8 (P1): URL sanitization & StartComposer NoToolHelp recovery", () => {
  it("blocks URL bypasses across buildApp, buildAppGit, otherTools, and yourPhone while preserving valid addresses", async () => {
    // buildApp.getToolLinks
    expect(getToolLinks([{ id: "claude", url: "https://evil.com\\@anthropic.com" }])).toEqual([]);
    expect(getToolLinks([{ id: "claude", url: "https://claude.com/claude-code" }]).map((l) => l.url)).toEqual([
      "https://claude.com/claude-code",
    ]);
    // buildApp.decodeCodeSession pull_request.url
    const badSess = decodeCodeSession({
      id: "s1",
      tool: "claude-code",
      folder: "C:\\w",
      pull_request: { url: "https://user:pass@evil.com/pr/1" },
    });
    expect(badSess?.pullRequestUrl).toBeUndefined();
    const okSess = decodeCodeSession({
      id: "s2",
      tool: "claude-code",
      folder: "C:\\w",
      pull_request: { url: "https://github.com/acme/repo/pull/9" },
    });
    expect(okSess?.pullRequestUrl).toBe("https://github.com/acme/repo/pull/9");

    // buildAppGit.decodeAppGit & openAppPr
    const gBad = decodeAppGit({
      kind: "branch",
      pr_url: "https:///evil.com",
      compare_url: "https://user:pass@evil.com/compare",
    });
    expect(gBad?.prUrl).toBe("");
    expect(gBad?.compareUrl).toBe("");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes({ url: "https://user:pass@evil.com/pr/2", number: 2 })),
    );
    expect((await openAppPr("s1", "t", "b")).url).toBe("");

    // otherTools.decodeOtherTools
    const chats = decodeOtherTools({
      tools: [
        {
          tool: "claude-chat",
          openable: false,
          folders: [
            {
              folder: "",
              chats: [
                { id: "c1", title: "Bad", link: "https://user:pass@evil.com\u0007" },
                { id: "c2", title: "Ok", link: "https://claude.ai/chat/123" },
              ],
            },
          ],
        },
      ],
    });
    expect(chats[0].folders[0].chats[0].link).toBe("");
    expect(chats[0].folders[0].chats[1].link).toBe("https://claude.ai/chat/123");

    // yourPhone.decodeSecure & decodeView
    expect(decodeSecure({ address: "https://user:pass@evil.com" }).address).toBe("");
    expect(decodeSecure({ address: "https://desk.tail1234.ts.net" }).address).toBe("https://desk.tail1234.ts.net");
    expect(decodeView({ secure_address: "https://user:pass@evil.com" }).secureAddress).toBe("");
    expect(decodeView({ secure_address: "https://desk.tail1234.ts.net" }).secureAddress).toBe(
      "https://desk.tail1234.ts.net",
    );
  });

  it("StartComposer NoToolHelp recovers /terminals/ai-clis on DaemonEpochContext bump and uses noopener noreferrer", async () => {
    let healthy = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = reqPath(input);
        if (p === "/terminals/ai-clis") {
          if (!healthy) return jsonRes({ detail: "starting" }, 503);
          return jsonRes({
            clis: [{ id: "claude", url: "https://daemon.example/install-claude" }],
          });
        }
        if (p === "/build/git/folder") return jsonRes({ git: true, repo: false, can_branch: false });
        return jsonRes({});
      }),
    );

    const tools: CodingTool[] = [
      {
        id: "claude-code",
        label: "Claude Code",
        installed: false,
        signedIn: null,
        ownSignIn: false,
        version: "",
        modes: [],
        hiddenModes: [],
        models: [],
        efforts: [],
        accounts: [],
        commands: [],
      },
    ];
    const props = {
      tools,
      toolsError: null,
      folders: [],
      onStarted: vi.fn(),
    };

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <StartComposer {...props} />
      </DaemonEpochContext.Provider>,
    );

    const link = await screen.findByTestId("code-start-get-claude-code");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");

    healthy = true;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <StartComposer {...props} />
      </DaemonEpochContext.Provider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("code-start-get-claude-code")).toHaveAttribute(
        "href",
        "https://daemon.example/install-claude",
      ),
    );
  });
});

/* ========================================================================== */
/*  9. C19-D9 (P1): TonightList row lock, makeRepo folder race & refresh seq  */
/* ========================================================================== */

describe("C19-D9 (P1): TonightList TaskRow lock, makeRepo folder guard & refresh epoch/seq", () => {
  it("locks rapid TaskRow mutations, prevents stale refresh error overwrite, and recovers on epoch bump", async () => {
    let fakeNow = 20_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const firstLoad = deferred<Response>();
    const moveGate = deferred<Response>();
    let listCalls = 0;
    let moveCalls = 0;

    const twoTasks = {
      window: { words: "Tonight 10pm–6am" },
      tasks: [
        { id: "t1", folder: "C:\\a", words: "First task", state: "queued", notes: [] },
        { id: "t2", folder: "C:\\b", words: "Second task", state: "queued", notes: [] },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/build/night" && (!init?.method || init.method === "GET")) {
          listCalls += 1;
          if (listCalls === 1) return firstLoad.promise;
          return jsonRes(twoTasks);
        }
        if (p.includes("/build/night/t2/move") && init?.method === "POST") {
          moveCalls += 1;
          return moveGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <TonightList folders={["C:\\a", "C:\\b"]} onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    expect(listCalls).toBe(1);

    // Advance past GET coalesce window & bump epoch while firstLoad is pending -> second load succeeds.
    fakeNow += 2_000;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <TonightList folders={["C:\\a", "C:\\b"]} onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    const upBtn = await screen.findByTestId("tonight-up-t2");

    // Older firstLoad rejects — MUST NOT overwrite loaded list with loadError!
    await act(async () => {
      firstLoad.resolve(jsonRes({ detail: "cold start" }, 503));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/cold start/i)).toBeNull();

    // Same-tick double click on Up fires ONLY 1 POST and disables row buttons while busy.
    act(() => {
      upBtn.click();
      upBtn.click();
    });
    expect(moveCalls).toBe(1);
    await waitFor(() => expect(screen.getByTestId("tonight-up-t2")).toBeDisabled());
    expect(screen.getByTestId("tonight-cancel-t2")).toBeDisabled();

    await act(async () => {
      moveGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });

  it("TaskForm.makeRepo clears stale repoState immediately on folder switch, resists epoch clobber, and TaskRow edit guards unmount", async () => {
    let fakeNow = 40_000;
    const nowSpy = vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    let initCalls = 0;
    const initGate1 = deferred<Response>();
    const initGate2 = deferred<Response>();
    const editGate = deferred<Response>();
    let nightReads = 0;
    let editCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/models") return jsonRes({ models: [] });
        if (p === "/build/night" && (!init?.method || init.method === "GET")) {
          nightReads += 1;
          return jsonRes({
            window: { words: "Tonight" },
            tasks: [
              {
                id: "t-edit",
                folder: "C:\\FolderA",
                words: "Fix tests",
                state: "queued",
                source: "github_issue",
                issue: 42,
                source_title: "Fix tests",
                source_url: "https://github.com/org/repo/issues/42",
              },
            ],
          });
        }
        if (p === "/build/night/t-edit" && init?.method === "PATCH") {
          editCalls += 1;
          return editGate.promise;
        }
        if (p === "/build/git/folder") {
          return jsonRes({ git: true, repo: false, can_branch: false, branch: "", note: "not a git repo" });
        }
        if (p === "/build/git/init" && init?.method === "POST") {
          initCalls += 1;
          return initCalls === 1 ? initGate1.promise : initGate2.promise;
        }
        return jsonRes({});
      }),
    );

    const { rerender, unmount } = render(
      <DaemonEpochContext.Provider value={1}>
        <TonightList folders={["C:\\FolderA", "C:\\FolderB"]} onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    // Issue link uses rel="noopener noreferrer".
    const ghLink = await screen.findByRole("link", { name: /On GitHub/i });
    expect(ghLink).toHaveAttribute("rel", "noopener noreferrer");

    const addBtn = await screen.findByTestId("tonight-add");
    fireEvent.click(addBtn);

    const folderInput = await screen.findByTestId("tonight-folder");
    fireEvent.change(folderInput, { target: { value: "C:\\FolderA" } });

    const makeBtn = await screen.findByTestId("tonight-make-repo", {}, { timeout: 3000 });
    act(() => {
      makeBtn.click();
      makeBtn.click();
    });
    expect(initCalls).toBe(1);
    expect(screen.getByTestId("tonight-make-repo")).toBeDisabled();

    // Bump daemon epoch while makeRepo(FolderA) is in flight -> debounced fetchFolderGit MUST NOT overwrite busy:true!
    fakeNow += 2_000;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <TonightList folders={["C:\\FolderA", "C:\\FolderB"]} onOpenSession={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await new Promise((r) => setTimeout(r, 500));
    });
    expect(screen.getByTestId("tonight-make-repo")).toBeDisabled();

    // Resolve makeRepo(FolderA) -> renders tonight-repo-made banner.
    await act(async () => {
      initGate1.resolve(jsonRes({ made: true, can_branch: true, branch: "main", skipped: [] }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByTestId("tonight-repo-made")).toBeInTheDocument();

    // Switching from FolderA -> FolderB MUST clear FolderA's tonight-repo-made IMMEDIATELY (before REPO_CHECK_MS)!
    fireEvent.change(folderInput, { target: { value: "C:\\FolderB" } });
    expect(screen.queryByTestId("tonight-repo-made")).toBeNull();

    // Now start makeRepo(FolderB), then switch back to FolderA mid-flight -> busy clears immediately & stale initGate2 is dropped!
    const makeBtnB = await screen.findByTestId("tonight-make-repo", {}, { timeout: 3000 });
    fireEvent.click(makeBtnB);
    expect(initCalls).toBe(2);
    expect(screen.getByTestId("tonight-make-repo")).toBeDisabled();

    fireEvent.change(folderInput, { target: { value: "C:\\FolderA" } });
    expect(screen.queryByTestId("tonight-make-repo")).toBeNull();
    await act(async () => {
      initGate2.resolve(jsonRes({ made: true, can_branch: true, branch: "main", skipped: [] }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("tonight-repo-made")).toBeNull();

    // TaskRow edit onSubmit drops post-unmount settlement without calling onChanged / refresh.
    fireEvent.click(screen.getByTestId("tonight-edit-t-edit"));
    const saveBtn = await screen.findByRole("button", { name: /^Save$/i });
    const readsBeforeEdit = nightReads;
    fireEvent.click(saveBtn);
    await waitFor(() => expect(editCalls).toBe(1));
    unmount();
    fakeNow += 2_000;
    await act(async () => {
      editGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(nightReads).toBe(readsBeforeEdit);
    nowSpy.mockRestore();
  });
});

/* ========================================================================== */
/*  10. C19-D10 (P1): MemoryUsed & NotBroughtUp URL, mount, ABA & list guard  */
/* ========================================================================== */

describe("C19-D10 (P1): MemoryUsed & NotBroughtUp hardening", () => {
  it("blocks URL bypasses in decodeMemoryUsed and decodeExcluded", () => {
    const items = decodeMemoryUsed([
      {
        kind: "note",
        id: "n1",
        label: "Bad note",
        href: "/\\evil.com",
        where: "https://evil.com\\@notion.so",
      },
      {
        kind: "note",
        id: "n2",
        label: "Good note",
        href: "/memory/n2",
        where: "https://notion.so/page-1",
      },
    ]);
    expect(items[0].href).toBe("");
    expect(items[0].where).toBeUndefined();
    expect(items[1].href).toBe("/memory/n2");
    expect(items[1].where).toBe("https://notion.so/page-1");

    const ex = decodeExcluded({
      count: 3,
      items: [
        { id: "e1", kind: "note", label: "Bad1", href: "https://@evil.com\u0000" },
        { id: "e2", kind: "note", label: "Bad2", href: "/\\evil.com" },
        { id: "e3", kind: "note", label: "Good", href: "https://notion.so/page-2" },
      ],
    });
    expect(ex?.items[0].href).toBe("");
    expect(ex?.items[1].href).toBe("");
    expect(ex?.items[2].href).toBe("https://notion.so/page-2");
  });

  it("MemoryUsed preserves in-flight fix across React 19 mount effect flush and defeats turnId A->B->A ABA", async () => {
    const fixGateMount = deferred<Response>();
    const fixGateA1 = deferred<Response>();
    let fixCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input) === "/memory/used/fix" && init?.method === "POST") {
          fixCalls += 1;
          return fixCalls === 1 ? fixGateMount.promise : fixGateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const items = [
      {
        kind: "note" as const,
        id: "note-1",
        label: "Tax note",
        when: "today",
        href: "",
        fix: ["exclude" as const],
        shaped: true,
      },
    ];

    // Step through line -> That's wrong -> Don't bring up synchronously inside commitLayoutEffects
    // BEFORE React 19's passive useEffect([contextKey]) ever runs on mount!
    function PreEffectMemoryFix({ children }: { children: React.ReactNode }) {
      const [step, setStep] = React.useState(0);
      useLayoutEffect(() => {
        if (step === 0) {
          const line = document.querySelector<HTMLButtonElement>('[data-testid="memory-used-line"]');
          if (line) {
            line.click();
            setStep(1);
          }
          return;
        }
        if (step === 1) {
          const wrong = document.querySelector<HTMLButtonElement>('[data-testid="memory-used-wrong"]');
          if (wrong) {
            wrong.click();
            setStep(2);
          }
          return;
        }
        if (step === 2) {
          const forget = document.querySelector<HTMLButtonElement>('[data-testid="memory-used-forget"]');
          if (forget) {
            forget.click();
            setStep(3);
          }
        }
      }, [step]);
      return <>{children}</>;
    }

    const { rerender } = render(
      <PreEffectMemoryFix>
        <MemoryUsed items={items} turnId="turn-mount" threadId="th-1" />
      </PreEffectMemoryFix>,
    );

    // Passive mount useEffect([contextKey]) has now flushed!
    // Without prevContextKeyRef, it would have wiped fixing/pendingRef and bumped genRef.
    expect(fixCalls).toBe(1);
    const forgetMountBtn = screen.getByTestId("memory-used-forget");
    expect(forgetMountBtn).toBeDisabled();
    fireEvent.click(forgetMountBtn);
    expect(fixCalls).toBe(1);

    // Resolving fixGateMount MUST land memory-used-done (genRef was NOT bumped on mount!).
    await act(async () => {
      fixGateMount.resolve(jsonRes({ state: "excluded", action_id: "act-mount" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByTestId("memory-used-done")).toBeInTheDocument();

    // Now test real in-place turnId change (turn-mount -> turn-a) + A->B->A ABA on the same mounted instance.
    rerender(
      <PreEffectMemoryFix>
        <MemoryUsed items={items} turnId="turn-a" threadId="th-1" />
      </PreEffectMemoryFix>,
    );
    expect(screen.queryByTestId("memory-used-done")).toBeNull();
    fireEvent.click(await screen.findByTestId("memory-used-wrong"));
    const excludeBtn = await screen.findByTestId("memory-used-forget");
    act(() => {
      excludeBtn.click();
      excludeBtn.click();
    });
    expect(fixCalls).toBe(2);

    // ABA: turn-a -> turn-b -> turn-a while turn-a #1 is still pending.
    rerender(
      <PreEffectMemoryFix>
        <MemoryUsed items={items} turnId="turn-b" threadId="th-1" />
      </PreEffectMemoryFix>,
    );
    rerender(
      <PreEffectMemoryFix>
        <MemoryUsed items={items} turnId="turn-a" threadId="th-1" />
      </PreEffectMemoryFix>,
    );

    // Resolve stale turn-a #1 -> MUST NOT stamp done state onto fresh turn-a #2!
    await act(async () => {
      fixGateA1.resolve(jsonRes({ state: "excluded", action_id: "act-stale" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("memory-used-done")).toBeNull();
  });

  it("NotBroughtUp slow cold-start failure never wipes newer daemonEpoch-loaded list", async () => {
    let fakeNow = 30_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const slowFail = deferred<Response>();
    let calls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (reqPath(input) === "/memory/excluded") {
          calls += 1;
          if (calls === 1) return slowFail.promise;
          return jsonRes({
            count: 1,
            items: [{ id: "ex-1", kind: "note", label: "Old tax note", href: "", created_at: "2026-12-29T00:00:00Z" }],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <NotBroughtUp />
      </DaemonEpochContext.Provider>,
    );
    expect(calls).toBe(1);

    // Advance past api.ts GET coalesce window and bump epoch.
    fakeNow += 2_000;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <NotBroughtUp />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/Old tax note/);

    // Slow first request rejects AFTER list loaded -> list MUST remain intact!
    await act(async () => {
      slowFail.resolve(jsonRes({ detail: "offline" }, 503));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/Old tax note/)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  11. C19-D11 (P1): CodePanes triple React 19 mount-effect preservation     */
/* ========================================================================== */

describe("C19-D11 (P1): CodePanes React 19 mount safety across Terminal, Changes & Session", () => {
  const session = {
    id: "code-s1",
    tool: "claude-code",
    folder: "C:\\work\\app",
    title: "App",
    account: "",
    accountName: "",
    model: "claude-sonnet",
    effort: "",
    mode: "ask",
    running: false,
    updatedAt: "2026-12-29T00:00:00Z",
    noFolder: false,
  } as unknown as CodeSession;

  it("CodeSessionTerminal keeps openingRef locked and lands termId when opened before mount effect flushes", async () => {
    const madeTerm = {
      id: "term-99",
      cwd: "C:\\work\\app",
      alive: true,
      name: "Shell",
      shell: "pwsh",
      argv: [],
      cols: 80,
      rows: 24,
      created_at: "2026-12-29T00:00:00Z",
      exit_code: null,
    } as unknown as TerminalInfo;
    const openGate = deferred<TerminalInfo | null>();
    const openFn = vi.fn(async (_cwd: string) => openGate.promise);
    const findFn = vi.fn((id: string) => (id === "term-99" ? madeTerm : null));

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes({ changes: [], session_id: "code-s1" })),
    );

    render(
      <CodePanes
        session={session}
        tools={[]}
        events={[]}
        running={false}
        terminal={{
          open: openFn,
          find: findFn,
          close: vi.fn(),
          render: (info) => <div data-testid={`mock-terminal-pane-${info.id}`}>Terminal {info.id}</div>,
        }}
      />,
    );

    const termTab = screen.getByRole("tab", { name: /Terminal/i });
    await act(async () => {
      flushSync(() => {
        termTab.click();
      });
      // CodeSessionTerminal just committed; passive useEffect([session.id]) has NOT flushed yet!
      screen.getByTestId("code-pane-terminal-open").click();
    });

    // Passive mount effect has now flushed: openFn MUST have been called once and button MUST stay disabled!
    expect(openFn).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("code-pane-terminal-open")).toBeDisabled();

    // Resolving api.open MUST land setTermId("term-99") (openGenRef was NOT bumped by mount effect).
    await act(async () => {
      openGate.resolve(madeTerm);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByTestId("mock-terminal-pane-term-99")).toBeInTheDocument();
  });

  it("SessionPaneTab keeps openPathBusyRef locked and surfaces result across React 19 mount flush, and drops cross-session errors", async () => {
    const openGate1 = deferred<Response>();
    const openGate2 = deferred<Response>();
    let openCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/documents/open" && init?.method === "POST") {
          openCalls += 1;
          return openCalls === 1 ? openGate1.promise : openGate2.promise;
        }
        return jsonRes({ changes: [], session_id: "code-s1" });
      }),
    );

    const events = [
      {
        type: "user",
        id: "u1",
        text: "Check notes",
        files: ["C:\\work\\app\\notes.txt"],
        at: "2026-12-29T00:00:00Z",
      },
    ] as unknown as CodeEvent[];

    const { rerender } = render(
      <CodePanes session={session} tools={[]} events={events} running={false} />,
    );

    const sessionTab = screen.getByRole("tab", { name: /^Session$/i });
    await act(async () => {
      flushSync(() => {
        sessionTab.click();
      });
      // SessionPaneTab just committed with Last attachment Open button BEFORE passive useEffect([session.id]) flushes!
      const openBtn = within(screen.getByTestId("code-session-attachment")).getByRole("button", { name: /^Open$/i });
      openBtn.click();
    });

    // Passive mount effect has flushed: button MUST stay disabled and second click blocked!
    const openBtnAfter = within(screen.getByTestId("code-session-attachment")).getByRole("button", { name: /^Open$/i });
    expect(openCalls).toBe(1);
    expect(openBtnAfter).toBeDisabled();
    fireEvent.click(openBtnAfter);
    expect(openCalls).toBe(1);

    // Rejecting openGate1 MUST surface openError (proving openPathGenRef was NOT bumped on mount!).
    await act(async () => {
      openGate1.resolve(jsonRes({ detail: "Cannot open file" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByText(/Cannot open file/i)).toBeInTheDocument();
    expect(openBtnAfter).not.toBeDisabled();

    // Start a second open, switch session.id mid-flight -> stale rejection MUST NOT render on session 2!
    fireEvent.click(openBtnAfter);
    expect(openCalls).toBe(2);
    rerender(
      <CodePanes session={{ ...session, id: "code-s2" }} tools={[]} events={events} running={false} />,
    );
    await act(async () => {
      openGate2.resolve(jsonRes({ detail: "Stale session open error" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/Stale session open error/i)).toBeNull();
  });

  it("ChangesPane locks double Revert, survives StrictMode mount, and drops stale revert across scope & session switch", async () => {
    const revertGate1 = deferred<Response>();
    const revertGate2 = deferred<Response>();
    let revertCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p.endsWith("/changes/revert") && init?.method === "POST") {
          revertCalls += 1;
          return revertCalls === 1 ? revertGate1.promise : revertGate2.promise;
        }
        if (p.includes("/changes")) {
          return jsonRes({
            source: "git",
            scope: p.includes("scope=turn") ? "turn" : "session",
            turn: 1,
            words: "1 file changed",
            can_revert: true,
            changes: [
              {
                path: "C:\\work\\app\\a.ts",
                rel: "a.ts",
                name: "a.ts",
                kind: "modified",
                diff: "+const x = 1;",
              },
            ],
          });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <React.StrictMode>
        <CodePanes session={session} tools={[]} events={[]} running={false} />
      </React.StrictMode>,
    );

    // Wait for Changes tab to load revert row under StrictMode.
    const revertWrap = await screen.findByTestId("code-revert-0");
    // ConfirmButton: first click arms, second click confirms revert().
    fireEvent.click(within(revertWrap).getByRole("button"));
    const confirmRevert = within(revertWrap).getByRole("button");
    act(() => {
      confirmRevert.click();
      confirmRevert.click();
    });
    expect(revertCalls).toBe(1);

    await act(async () => {
      revertGate1.resolve(jsonRes({ words: "a.ts was put back." }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByTestId("code-changes-revert-note")).toHaveTextContent("a.ts was put back.");

    // Trigger a second revert, then switch scope to "turn" mid-flight -> stale result MUST be dropped!
    fireEvent.click(within(screen.getByTestId("code-revert-0")).getByRole("button"));
    fireEvent.click(within(screen.getByTestId("code-revert-0")).getByRole("button"));
    expect(revertCalls).toBe(2);

    fireEvent.click(screen.getByTestId("code-changes-scope-turn"));
    expect(screen.queryByTestId("code-changes-revert-note")).toBeNull();
    await act(async () => {
      revertGate2.resolve(jsonRes({ words: "Stale session-scope revert note" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("code-changes-revert-note")).toBeNull();

    // Switching session.id cleanly resets scope/revert state without errors.
    rerender(
      <React.StrictMode>
        <CodePanes session={{ ...session, id: "code-s2" }} tools={[]} events={[]} running={false} />
      </React.StrictMode>,
    );
    expect(screen.queryByTestId("code-changes-revert-note")).toBeNull();
  });
});

/* ========================================================================== */
/*  12. C19-D12 (P1): HarnessPanes SessionChanges & HarnessSessionRail        */
/* ========================================================================== */

describe("C19-D12 (P1): HarnessPanes SessionChanges & HarnessSessionRail WhatAnswers", () => {
  const mkView = (id: string, sessionId: string): BuildSessionView => ({
    id,
    sessionId,
    title: `Title ${id}`,
    folder: "C:\\work",
    mode: "code",
    archived: false,
    updatedAt: "2026-12-29T00:00:00Z",
    messages: [{ id: "m1", role: "user", content: "hi", at: "2026-12-29T00:00:00Z" }],
    setup: { approvalMode: "ask", provider: "anthropic", model: "claude-sonnet", reasoning: "" },
    git: null,
    team: null,
    account: null,
    plan: null,
    usage: null,
    sealedRoom: null,
  } as unknown as BuildSessionView);

  it("SessionChanges recovers on DaemonEpochContext bump when idle and clears stale files on sessionId switch", async () => {
    let healthy = false;
    const sessBGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/chat/changes" && init?.method === "POST") {
          const body = JSON.parse(String(init.body ?? "{}")) as { session_id?: string };
          if (body.session_id === "sess-b") return sessBGate.promise;
          if (!healthy) return jsonRes({ detail: "booting" }, 503);
          return jsonRes({
            changes: [{ path: "C:\\work\\alpha.ts", rel: "alpha.ts", kind: "modified", diff: "+a" }],
            more: false,
          });
        }
        return jsonRes({});
      }),
    );

    choosePaneNext("changes");
    const termApi = {
      find: () => null,
      open: async () => null,
      close: () => {},
      render: () => null,
    };
    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <HarnessPanes
          view={mkView("th-a", "sess-a")}
          messages={mkView("th-a", "sess-a").messages}
          busy={false}
          refreshKey={0}
          terminal={termApi}
          undoFor={() => null}
          onUndo={async () => {}}
          modelWords="Sonnet"
          livePlan={null}
        />
      </DaemonEpochContext.Provider>,
    );

    await screen.findByText(/booting/i);

    // Daemon reconnects (epoch bump) while busy=false -> recovers automatically!
    healthy = true;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <HarnessPanes
          view={mkView("th-a", "sess-a")}
          messages={mkView("th-a", "sess-a").messages}
          busy={false}
          refreshKey={0}
          terminal={termApi}
          undoFor={() => null}
          onUndo={async () => {}}
          modelWords="Sonnet"
          livePlan={null}
        />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText(/alpha\.ts/);

    // Switch to sess-b while its fetch is pending -> sess-a's alpha.ts MUST clear immediately!
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <HarnessPanes
          view={mkView("th-b", "sess-b")}
          messages={mkView("th-b", "sess-b").messages}
          busy={false}
          refreshKey={0}
          terminal={termApi}
          undoFor={() => null}
          onUndo={async () => {}}
          modelWords="Sonnet"
          livePlan={null}
        />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText(/alpha\.ts/)).toBeNull();

    await act(async () => {
      sessBGate.resolve(jsonRes({ changes: [], more: false }));
      await Promise.resolve();
    });
  });

  it("SessionRail WhatAnswers preserves pre-effect mount click and surfaces refusal instead of discarding it", async () => {
    const defGate = deferred<string | null>();
    const onMakeDefault = vi.fn(() => defGate.promise);
    const account = {
      id: "acc-1",
      provider: "anthropic",
      name: "Work",
      isDefault: false,
      planLabel: "Pro",
    } as unknown as BuildAccount;

    vi.stubGlobal("fetch", vi.fn(async () => jsonRes({})));

    render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByTestId("session-rail-make-default").click();
        }}
      >
        <SessionRail
          view={mkView("th-1", "sess-1")}
          messages={[]}
          modelWords="Sonnet"
          account={account}
          refreshKey={0}
          onOpenChanges={vi.fn()}
          onMakeDefault={onMakeDefault}
        />
      </LayoutEffectTrigger>,
    );

    // Passive mount effects flushed: busyRef MUST still lock out a second click!
    fireEvent.click(screen.getByTestId("session-rail-make-default"));
    expect(onMakeDefault).toHaveBeenCalledTimes(1);

    // Refusal MUST render (genRef was NOT bumped on mount!).
    await act(async () => {
      defGate.resolve("Account is paused right now.");
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Account is paused right now.")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  13. C19-D13 (P1): DocCanvas, SheetCanvas & ChartCanvas path/unmount races */
/* ========================================================================== */

describe("C19-D13 (P1): Canvas editors cross-document & post-unmount guards", () => {
  it("DocCanvas drops stale saveTyping error when path switches mid-save", async () => {
    const saveGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const p = reqPath(input);
        if (p === "/documents/blocks/edit" && init?.method === "POST") {
          return saveGate.promise;
        }
        if (p === "/documents/blocks") {
          const isB = u.includes("docB");
          return jsonRes({
            kind: "md",
            path: isB ? "C:\\docB.md" : "C:\\docA.md",
            name: isB ? "docB.md" : "docA.md",
            sha256: isB ? "b".repeat(64) : "a".repeat(64),
            truncated: false,
            blocks: [{ id: "p:1", type: "paragraph", text: isB ? "Doc B text" : "Doc A text" }],
            links: [],
          });
        }
        if (p === "/documents/versions") return jsonRes({ versions: [], current_sha256: "", current_n: 0 });
        return jsonRes({});
      }),
    );

    const hub = new EventsHub();
    const { rerender } = render(
      <EventsProvider hub={hub}>
        <DocCanvas path="C:\\docA.md" onClose={vi.fn()} />
      </EventsProvider>,
    );

    const para = await screen.findByText("Doc A text");
    fireEvent.doubleClick(para);
    const editable = document.querySelector('[data-typing="1"]') as HTMLElement;
    expect(editable).toBeTruthy();
    editable.textContent = "Doc A edited";
    fireEvent.keyDown(editable, { key: "Enter" });

    // Switch to Doc B while Doc A's save is in flight.
    rerender(
      <EventsProvider hub={hub}>
        <DocCanvas path="C:\\docB.md" onClose={vi.fn()} />
      </EventsProvider>,
    );
    await screen.findByText("Doc B text");

    // Doc A's save fails -> Doc A's typeError MUST NOT appear on Doc B!
    await act(async () => {
      saveGate.resolve(jsonRes({ detail: "Doc A conflict" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/Doc A conflict/i)).toBeNull();
  });

  it("SheetCanvas drops stale saveTyping error when path switches mid-save", async () => {
    const saveGate = deferred<Response>();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const p = reqPath(input);
        if (p === "/documents/sheet/edit" && init?.method === "POST") {
          return saveGate.promise;
        }
        if (p === "/documents/sheet") {
          const isB = u.includes("bookB");
          return jsonRes({
            path: isB ? "C:\\bookB.xlsx" : "C:\\bookA.xlsx",
            name: isB ? "bookB.xlsx" : "bookA.xlsx",
            sha256: isB ? "b".repeat(64) : "a".repeat(64),
            sheets: [isB ? "SheetB" : "SheetA"],
            sheet: isB ? "SheetB" : "SheetA",
            columns: ["A"],
            rows: [[isB ? "B1val" : "A1val"]],
            first_row: 1,
            first_col: 1,
            max_row: 1,
            max_col: 1,
            truncated: false,
            links: [],
          });
        }
        if (p === "/documents/versions") return jsonRes({ versions: [], current_sha256: "", current_n: 0 });
        return jsonRes({});
      }),
    );

    const hub = new EventsHub();
    const { rerender } = render(
      <EventsProvider hub={hub}>
        <SheetCanvas path="C:\\bookA.xlsx" onClose={vi.fn()} />
      </EventsProvider>,
    );

    const cell = await screen.findByText("A1val");
    fireEvent.doubleClick(cell);
    const input = document.querySelector("input") as HTMLInputElement;
    expect(input).toBeTruthy();
    fireEvent.change(input, { target: { value: "A1edited" } });
    fireEvent.blur(input);

    rerender(
      <EventsProvider hub={hub}>
        <SheetCanvas path="C:\\bookB.xlsx" onClose={vi.fn()} />
      </EventsProvider>,
    );
    await screen.findByText("B1val");

    await act(async () => {
      saveGate.resolve(jsonRes({ detail: "Book A save error" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/Book A save error/i)).toBeNull();
  });

  it("ChartCanvas clears stale chart on path switch and ignores Chart A action.reverted probe after switching to Chart B", async () => {
    vi.stubGlobal("WebSocket", FakeWS as unknown as typeof WebSocket);
    let fakeNow = 40_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const revertProbeA = deferred<Response>();
    let chartBLoads = 0;
    let chartACalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const u = reqUrl(input);
        const p = reqPath(input);
        if (p === "/documents/chart") {
          if (u.includes("chartA")) {
            chartACalls += 1;
            if (chartACalls === 2) return revertProbeA.promise;
            return jsonRes({
              path: "C:\\chartA.json",
              name: "chartA.json",
              sha256: "sha-A",
              chart: { type: "bar", title: "Chart A Title", data: [{ x: "Q1", y: 10 }], x: "x", y: "y" },
            });
          }
          chartBLoads += 1;
          return jsonRes({
            path: "C:\\chartB.json",
            name: "chartB.json",
            sha256: "sha-B",
            chart: { type: "bar", title: "Chart B Title", data: [{ x: "Q1", y: 20 }], x: "x", y: "y" },
          });
        }
        if (p === "/documents/versions") return jsonRes({ versions: [], current_sha256: "", current_n: 0 });
        return jsonRes({});
      }),
    );

    const hub = new EventsHub();
    const { rerender } = render(
      <EventsProvider hub={hub}>
        <ChartCanvas path="C:\\chartA.json" onClose={vi.fn()} />
      </EventsProvider>,
    );
    await waitFor(() => expect(chartACalls).toBe(1));
    const ws = FakeWS.instances[0];
    expect(ws).toBeTruthy();

    // Advance past GET coalesce window & emit action.reverted while viewing Chart A -> starts revertProbeA.
    fakeNow += 2_000;
    act(() => {
      ws.open();
      ws.emit({
        id: "ev-rev-1",
        type: "action.reverted",
        session_id: null,
        ts: "2026-12-29T00:00:00Z",
        payload: {},
      });
    });
    await waitFor(() => expect(chartACalls).toBe(2));

    // Switch to Chart B before revertProbeA settles.
    await act(async () => {
      rerender(
        <EventsProvider hub={hub}>
          <ChartCanvas path="C:\\chartB.json" onClose={vi.fn()} />
        </EventsProvider>,
      );
      await Promise.resolve();
    });
    await waitFor(() => expect(chartBLoads).toBe(1));

    // Resolve Chart A's stale action.reverted probe (sha-A !== sha-B) -> MUST NOT trigger reload of Chart B!
    await act(async () => {
      revertProbeA.resolve(jsonRes({ path: "C:\\chartA.json", name: "chartA.json", sha256: "sha-A", chart: {} }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(chartBLoads).toBe(1);
    act(() => {
      ws.close();
    });
  });
});

/* ========================================================================== */
/*  14. C19-D14 (P1): 7 high-stakes gates React 19 mount safety & ABA         */
/* ========================================================================== */

describe("C19-D14 (P1): 7 high-stakes gates React 19 mount safety & ABA", () => {
  it("ReviewPanel preserves busyRef on mount flush and defeats sessionId A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    const gateA2 = deferred<Response>();
    let calls = 0;
    const onAction = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).includes("/approve") && init?.method === "POST") {
          calls += 1;
          return calls === 1 ? gateA1.promise : gateA2.promise;
        }
        return jsonRes({});
      }),
    );

    const review: Review = {
      status: "pending",
      branch: "ij/fix",
      risk: "low",
      changed_files: ["a.ts"],
      diff: "+ok",
    };

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByRole("button", { name: /Approve & merge/i }).click();
        }}
      >
        <ReviewPanel sessionId="rev-a" review={review} onAction={onAction} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByRole("button", { name: /Approving/i })).toBeDisabled();

    // ABA: rev-a -> rev-b -> rev-a
    rerender(<ReviewPanel sessionId="rev-b" review={review} onAction={onAction} />);
    rerender(<ReviewPanel sessionId="rev-a" review={review} onAction={onAction} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ merged: "main" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onAction).not.toHaveBeenCalled();
    expect(screen.queryByText(/Approved: merged/i)).toBeNull();
  });

  it("InterruptedJobActions preserves busyRef on mount flush and defeats job.id A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    let calls = 0;
    const onGone = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).endsWith("/continue") && init?.method === "POST") {
          calls += 1;
          return gateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const jobA = { id: "job-a", title: "Task A", origin: "chat" };
    const jobB = { id: "job-b", title: "Task B", origin: "chat" };

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByRole("button", { name: /^Continue$/i }).click();
        }}
      >
        <InterruptedJobActions job={jobA as never} onGone={onGone} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByRole("button", { name: /Continuing/i })).toBeDisabled();

    rerender(<InterruptedJobActions job={jobB as never} onGone={onGone} />);
    rerender(<InterruptedJobActions job={jobA as never} onGone={onGone} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ id: "job-a" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onGone).not.toHaveBeenCalled();
  });

  it("GoalBudgetAdd preserves busyRef on mount flush and defeats goal.id A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    let calls = 0;
    const onChanged = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).startsWith("/goals/") && init?.method === "PATCH") {
          calls += 1;
          return gateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const mkGoal = (id: string): GoalRecord =>
      ({
        id,
        name: "Ship",
        state: "paused",
        paused_reason: "Paused at $5.00 budget.",
        budget: { max_dollars: 5 },
        spent: { dollars: 5 },
      }) as unknown as GoalRecord;

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByRole("button", { name: /Add budget/i }).click();
        }}
      >
        <GoalBudgetAdd goal={mkGoal("g-a")} onChanged={onChanged} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByRole("button")).toBeDisabled();

    rerender(<GoalBudgetAdd goal={mkGoal("g-b")} onChanged={onChanged} />);
    rerender(<GoalBudgetAdd goal={mkGoal("g-a")} onChanged={onChanged} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("GoalMarkDone preserves busyRef on mount flush and defeats goal.id A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    let calls = 0;
    const onChanged = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).endsWith("/done") && init?.method === "POST") {
          calls += 1;
          return gateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const mkGoal = (id: string): GoalRecord =>
      ({
        id,
        name: "Finish report",
        state: "active",
        can_mark_done: true,
      }) as unknown as GoalRecord;

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByTestId("goal-mark-done-gm-a").click();
        }}
      >
        <GoalMarkDone goal={mkGoal("gm-a")} onChanged={onChanged} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByTestId("goal-mark-done-gm-a")).toBeDisabled();

    rerender(<GoalMarkDone goal={mkGoal("gm-b")} onChanged={onChanged} />);
    rerender(<GoalMarkDone goal={mkGoal("gm-a")} onChanged={onChanged} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ action_id: "act-1" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("AgentCards StopTeammate preserves busyRef and genRef across React 19 mount flush", async () => {
    const stopGate = deferred<Response>();
    let cancelCalls = 0;
    const onChanged = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).endsWith("/cancel") && init?.method === "POST") {
          cancelCalls += 1;
          return stopGate.promise;
        }
        if (reqPath(input) === "/models") return jsonRes({ models: [] });
        return jsonRes({});
      }),
    );

    const member: MissionMember = {
      agent: "researcher",
      name: "Researcher",
      role: "Research",
      status: "working",
      session_id: "ms-1",
      files: [],
      progress: { pct: 40, done: 2, total: 5, label: "Working" },
    } as unknown as MissionMember;

    render(<AgentCards members={[member]} onChanged={onChanged} />);
    const expandBtn = screen.getByRole("button", { name: /Researcher/i });
    await act(async () => {
      flushSync(() => {
        expandBtn.click();
      });
      // StopTeammate just committed; passive useEffect([m.session_id]) has NOT flushed yet!
      screen.getByTestId("mission-card-stop-researcher").click();
    });

    expect(cancelCalls).toBe(1);
    expect(screen.getByTestId("mission-card-stop-researcher")).toBeDisabled();

    // Resolving MUST call onChanged and show status note (genRef was NOT bumped on mount!).
    await act(async () => {
      stopGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Stopping\. Jarvis carries on/i)).toBeInTheDocument();
  });

  it("ClientQuestion preserves inFlightRef on mount flush and defeats id A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    let calls = 0;
    const onSettle = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).includes("/confirm") && init?.method === "POST") {
          calls += 1;
          return gateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const qA: ChatClientQuestion = { id: "client_111111111111", name: "Acme", folders: 0, work: 0 };
    const qB: ChatClientQuestion = { id: "client_222222222222", name: "Beta", folders: 0, work: 0 };

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByTestId("client-question-confirm").click();
        }}
      >
        <ClientQuestion question={qA} onSettle={onSettle} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByTestId("client-question-confirm")).toBeDisabled();

    rerender(<ClientQuestion question={qB} onSettle={onSettle} />);
    rerender(<ClientQuestion question={qA} onSettle={onSettle} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ client: { id: qA.id, name: "Acme" }, note: "" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onSettle).not.toHaveBeenCalled();
  });

  it("PeerQuestion preserves inFlightRef on mount flush and defeats id A->B->A ABA", async () => {
    const gateA1 = deferred<Response>();
    let calls = 0;
    const onSettle = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (reqPath(input).includes("/peers/") && init?.method === "POST") {
          calls += 1;
          return gateA1.promise;
        }
        return jsonRes({});
      }),
    );

    const qA: ChatPeerQuestion = {
      id: "pq-a",
      peer: "laptop",
      session: "sess-peer-1",
      state: "open",
      choices: ["Yes", "No"],
      until: "2026-12-30T00:00:00Z",
    };
    const qB: ChatPeerQuestion = { ...qA, id: "pq-b" };

    const { rerender } = render(
      <LayoutEffectTrigger
        onLayout={(root) => {
          within(root).getByRole("button", { name: "Yes" }).click();
        }}
      >
        <PeerQuestion question={qA} chatThreadId={() => "th-1"} onSettle={onSettle} />
      </LayoutEffectTrigger>,
    );

    expect(calls).toBe(1);
    expect(screen.getByRole("button", { name: "Yes" })).toBeDisabled();

    rerender(<PeerQuestion question={qB} chatThreadId={() => "th-1"} onSettle={onSettle} />);
    rerender(<PeerQuestion question={qA} chatThreadId={() => "th-1"} onSettle={onSettle} />);
    await act(async () => {
      gateA1.resolve(jsonRes({ said: "Sent." }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onSettle).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  15. C19-D15 (P1): chatRefs, PaneRail, NaturalVoiceLine, BrainProfiles,    */
/*      and YourPhone lifecycle & ABA races                                   */
/* ========================================================================== */

describe("C19-D15 (P1): chatRefs, PaneRail, NaturalVoiceLine, BrainProfiles & YourPhone", () => {
  it("useChatRefSearch recovers on DaemonEpochContext bump, aborts superseded queries, and cleans up on unmount", async () => {
    vi.useFakeTimers();
    let healthy = false;
    const signals: AbortSignal[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.signal) signals.push(init.signal);
        if (!healthy) return jsonRes({ detail: "offline" }, 503);
        return jsonRes({
          threads: [{ id: "t-1", title: "Tax Plan", updated_at: "2026-12-29T00:00:00Z" }],
        });
      }),
    );

    let epoch = 1;
    const Wrapper = ({ children }: { children: React.ReactNode }) => (
      <DaemonEpochContext.Provider value={epoch}>{children}</DaemonEpochContext.Provider>
    );

    const { result, rerender, unmount } = renderHook(
      ({ q }) => useChatRefSearch(true, q, null),
      { initialProps: { q: "tax" }, wrapper: Wrapper },
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
      await Promise.resolve();
    });
    expect(result.current).toEqual([]);
    expect(signals.length).toBe(1);

    // Rapid query change aborts prior request signal!
    rerender({ q: "tax 2026" });
    expect(signals[0].aborted).toBe(true);

    // Cold-start recovery on daemon epoch bump.
    healthy = true;
    epoch = 2;
    rerender({ q: "tax 2026" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current?.map((r) => r.id)).toEqual(["t-1"]);

    unmount();
    expect(signals.at(-1)?.aborted).toBe(true);
  });

  it("PaneRail drops stale /terminals after toggleCap and drops ABA close/reopen rollback on failed PATCH", async () => {
    let fakeNow = 70_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const termsGate = deferred<Response>();
    const patchGate = deferred<Response>();
    let termsCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/browser/status") return jsonRes({ access: "on" });
        if (p === "/terminals") {
          termsCalls += 1;
          if (termsCalls === 1) return termsGate.promise;
          return jsonRes({
            terminals: [{ id: "p1", capabilities: { browser: false, shell: true } }],
          });
        }
        if (p === "/terminals/p1" && init?.method === "PATCH") {
          return patchGate.promise;
        }
        return jsonRes({});
      }),
    );

    const pane: RailPane = {
      id: "p1",
      label: "Shell 1",
      cwd: "C:\\work",
      state: "idle",
      capabilities: { browser: false, shell: false },
    };

    render(
      <PaneRail
        panes={[pane]}
        focusedId="p1"
        onFocus={vi.fn()}
        onClose={vi.fn()}
        onRename={vi.fn()}
        onNew={vi.fn()}
      />,
    );

    const capBtn = screen.getByTestId("rail-caps-p1");
    fireEvent.click(capBtn);
    const shellBox = await screen.findByTestId("rail-cap-p1-shell");
    fireEvent.click(shellBox);
    expect(shellBox).toHaveAttribute("aria-checked", "true");

    // (a) Stale /terminals from before toggleCap resolves with shell:false -> MUST NOT clobber in-flight toggle!
    await act(async () => {
      termsGate.resolve(jsonRes({ terminals: [{ id: "p1", capabilities: { browser: false, shell: false } }] }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(shellBox).toHaveAttribute("aria-checked", "true");

    // (b) Advance past GET coalesce window, close and reopen same pane p1 (ABA) while patchGate is still pending.
    fakeNow += 2_000;
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(capBtn);
    await waitFor(() => expect(termsCalls).toBe(2));
    const reopenedShell = await screen.findByTestId("rail-cap-p1-shell");
    await waitFor(() => expect(reopenedShell).toHaveAttribute("aria-checked", "true"));

    // Stale patchGate rejects -> MUST NOT roll back reopened shell:true OR inject error!
    await act(async () => {
      patchGate.resolve(jsonRes({ detail: "stale fail" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("rail-cap-p1-shell")).toHaveAttribute("aria-checked", "true");
    expect(screen.queryByText(/Could not save that/i)).toBeNull();
  });

  it("NaturalVoiceLine revokes Blob ObjectURL and clears audioRef on audio.onerror", async () => {
    const revokeSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:voice-sample-1");
    let createdAudio: { onended: (() => void) | null; onerror: (() => void) | null; pause: () => void; play: () => Promise<void> } | null = null;

    class FakeAudio {
      onended: (() => void) | null = null;
      onerror: (() => void) | null = null;
      pause = vi.fn();
      play = vi.fn(async () => {});
      constructor() {
        createdAudio = this;
      }
    }
    vi.stubGlobal("Audio", FakeAudio);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/voice/speak/status") {
          return jsonRes({
            available: true,
            engine: "this_pc",
            backend: "this_pc",
            why: "",
            words: "Natural voice ready.",
            download: { state: "ready", percent: 100, size: "60 MB", words: "Ready" },
          });
        }
        if (p === "/voice/speak" && init?.method === "POST") {
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "Content-Type": "audio/wav" }),
            blob: async () => new Blob(["abc"], { type: "audio/wav" }),
          } as unknown as Response;
        }
        return jsonRes({});
      }),
    );

    render(<NaturalVoiceLine />);
    const sampleBtn = await screen.findByRole("button", { name: /Hear a sample/i });
    await act(async () => {
      fireEvent.click(sampleBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(createdAudio).not.toBeNull());
    expect(revokeSpy).not.toHaveBeenCalled();

    // Decode error fires audio.onerror -> ObjectURL MUST be revoked immediately!
    act(() => {
      createdAudio?.onerror?.();
    });
    expect(revokeSpy).toHaveBeenCalledWith("blob:voice-sample-1");
  });

  it("BrainProfiles drops stale /brain failure via loadSeqRef and recovers /skills on DaemonEpochContext bump", async () => {
    let fakeNow = 50_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const slowBrainFail = deferred<Response>();
    let brainCalls = 0;
    let skillsHealthy = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const p = reqPath(input);
        if (p === "/brain") {
          brainCalls += 1;
          if (brainCalls === 1) return slowBrainFail.promise;
          return jsonRes({
            selected: "default",
            bases: [{ name: "default", label: "Default", summary: "Default" }],
            profiles: [{ id: "p1", name: "Tax", primary: "default", skills: [] }],
            pending: 0,
          });
        }
        if (p === "/skills") {
          if (!skillsHealthy) return jsonRes({ detail: "offline" }, 503);
          return jsonRes({ skills: [{ name: "tax-review" }] });
        }
        return jsonRes({});
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <BrainProfiles />
      </DaemonEpochContext.Provider>,
    );
    expect(brainCalls).toBe(1);

    // Advance past GET coalesce window & bump epoch -> loads profiles cleanly.
    fakeNow += 2_000;
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <BrainProfiles />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByTestId("brain-row-p1");

    // Slow first /brain fails AFTER epoch 2 succeeded -> MUST NOT set loadError!
    await act(async () => {
      slowBrainFail.resolve(jsonRes({ detail: "stale brain error" }, 503));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText(/stale brain error/i)).toBeNull();

    // Open New profile form -> /skills fails cold-start, then recovers on epoch 3!
    fireEvent.click(screen.getByRole("button", { name: /New profile/i }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByText("tax-review")).toBeNull();

    fakeNow += 2_000;
    skillsHealthy = true;
    rerender(
      <DaemonEpochContext.Provider value={3}>
        <BrainProfiles />
      </DaemonEpochContext.Provider>,
    );
    await screen.findByText("tax-review");
  });

  it("YourPhone press() drops post-await callbacks after unmount", async () => {
    let fakeNow = 60_000;
    vi.spyOn(Date, "now").mockImplementation(() => fakeNow);

    const toggleGate = deferred<Response>();
    let phoneReads = 0;
    let putCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const p = reqPath(input);
        if (p === "/phone" && (!init?.method || init.method === "GET")) {
          phoneReads += 1;
          return jsonRes({
            on: false,
            running: false,
            port: 8789,
            error: "",
            addresses: [],
            pair_urls: [],
            secure_address: "",
            code: null,
            phones: [],
            tailscale: false,
            words: "",
            link_lines: [],
          });
        }
        if (p === "/settings/values" && init?.method === "PUT") {
          putCalls += 1;
          return toggleGate.promise;
        }
        return jsonRes({});
      }),
    );

    const { unmount } = render(<YourPhone />);
    const toggle = await screen.findByRole("switch");
    const readsBefore = phoneReads;
    expect(readsBefore).toBeGreaterThanOrEqual(1);
    fireEvent.click(toggle);
    expect(putCalls).toBe(1);
    unmount();

    // Advance past api.ts 500ms GET coalesce window so a leaked load() WOULD hit fetch!
    fakeNow += 2_000;
    await act(async () => {
      toggleGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    // No post-unmount reload triggered.
    expect(phoneReads).toBe(readsBefore);
  });
});
