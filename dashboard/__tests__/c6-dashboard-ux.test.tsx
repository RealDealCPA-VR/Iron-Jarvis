/**
 * Cycle 6 Track 6D (`doer-c6-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 12 verified Cycle 6D findings (real React components, hooks, PaneHost,
 * Modal, useMission, useChatStream, and AST vocabulary/em-dash scanners):
 *   1. C6-D1 (P0): Main Chat (`/chat`) aborts half-open streams on `ij-power-resume` /
 *      `ij-service-ready(resume)` and probes `lookupTurn` to rejoin; probes `lookupTurn`
 *      on `StreamError.offline` before failing; remembers unreachable `turnId` so
 *      `online` / `ij-service-ready` retries lookup and rejoins automatically.
 *   2. C6-D2 (P0): `PaneHost` live non-exited terminals recover on `ij-token-changed`,
 *      `ij-power-resume`, and `ij-service-ready` (skipping exited 4000 shells).
 *   3. C6-D3 (P1): `ShareChatDialog` caches in a ref (zero duplicate compaction POSTs),
 *      clears `error` on mode switch even on cache hit, ignores late/stale rejections,
 *      disables mode toggle while `htmlBusy`, and provides a working Retry button.
 *   4. C6-D4 (P1): `HarnessSession.recover(false)` clears stale offline `<ErrorNote>`
 *      when the daemon finished the reply; `BuildCodeView.probeWake(true)` cancels
 *      pending rAF frames and clears `pendingRef` before `load({ follow: true })`.
 *   5. C6-D5 (P1): `useMission`, `MissionScreen`, and `MissionOutput` preserve HTTP
 *      status, auto-recover on `ij-token-changed` (401/403) and daemon `epoch` (0),
 *      show honest `LoadFailedLine` + Retry without `"No result was written."` or
 *      `"Loading the team…"` when `error && !view`, and honest `role="alert"` + Retry
 *      when `error && view`.
 *   6. C6-D6 (P1): Contradictory `<Empty>` vs `<LoadFailedLine>` error states fixed
 *      across all verified daily-driver surfaces on HTTP 500/401/403.
 *   7. C6-D7 (P1): All 9 listed popover/drawer Escape listeners guard with
 *      `hasOpenModal()` so stacked `<Modal>` dismissal never gets hijacked or doubled.
 *   8. C6-D8 (P1): `ChatBesidePanel`, `PaneChat`, and `PaletteDoIt` abort live SSE
 *      streams on unmount and guard post-await state/save updates with `mountedRef`.
 *   9. C6-D9 (P1): `TerminalPane` snippet preview uses `<Modal>`, and
 *      `LaunchToolsDialog`, `ToolPermissionsDrawer`, and `MaintenanceTools` restore
 *      confirm dismiss on Escape (guarded by `hasOpenModal()` and busy state).
 *  10. C6-D10 (P2): Retired words (`Auto-approve`, `Integration id:`, `context window`)
 *      reworded and `auto-approve` added to `RETIRED_ON_SCREEN`.
 *  11. C6-D11 (P2): Spaced em/en dashes removed from user-visible copy across the 10
 *      listed Cycle 5D/6D & primary daily-driver files.
 *  12. C6-D12 (P2): `WorkflowCanvas` settles synchronous terminal cancel and resets
 *      polling/busy/cancelling on `loadDef`; `TracesPanel` renders `LoadFailedLine` +
 *      Retry; `MultiHarnessTeamModal.handleStart` guards `statusUnavailable`.
 */
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import React, { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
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

import { setIjToken } from "@/lib/api";
import { __resetApiCache } from "@/lib/apiCache";
import { __resetChatList } from "@/lib/chatList";
import { DaemonProvider } from "@/lib/daemon";
import { EventsProvider } from "@/lib/useEvents";
import { Modal } from "@/components/Modal";
import ChatPage from "@/app/chat/page";
import {
  acquirePaneHost,
  resetPaneHostsForTests,
  type PaneHostView,
} from "@/components/terminal/paneHost";
import { ShareChatDialog } from "@/components/chat/ShareChatDialog";
import { HarnessSession } from "@/components/harness/HarnessSession";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { MissionScreen } from "@/components/agents/mission/MissionScreen";
import WorkflowsPage from "@/app/workflows/page";
import CreativePage from "@/app/creative/page";
import UsagePage from "@/app/usage/page";
import FleetPage from "@/app/fleet/page";
import BrowserPage from "@/components/settings/pages/BrowserPage";
import DocumentsPage from "@/app/documents/page";
import SchedulesPage from "@/app/schedules/page";
import ReflexPage from "@/app/reflex/page";
import TemplatesPage from "@/app/templates/page";
import ArtifactsPage from "@/app/artifacts/page";
import SkillsPage from "@/app/skills/page";
import { Lessons } from "@/components/memory/Lessons";
import { LongTerm } from "@/components/memory/LongTerm";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import TrainPage from "@/components/settings/pages/TrainPage";
import { RestHookups } from "@/components/connections/RestHookups";
import { ChatFilling } from "@/components/chat/ChatFilling";
import { ContextMeter } from "@/components/harness/ContextMeter";
import { NotificationBell } from "@/components/NotificationBell";
import { ProjectDrawer } from "@/components/chat/ProjectDrawer";
import { JarvisToolsChip } from "@/components/buildCode/JarvisTools";
import { RowMenu } from "@/components/RowMenu";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { ChatBesidePanel } from "@/components/ChatBesidePanel";
import { PaneChat } from "@/components/terminal/PaneChat";
import { PaletteDoIt } from "@/components/PaletteDoIt";
import { LaunchToolsDialog } from "@/components/terminal/TerminalPane";
import {
  ToolPermissionsDrawer,
  type ToolPermissionsFacts,
} from "@/components/settings/ToolPermissionsDrawer";
import { MaintenanceTools } from "@/components/settings/MaintenanceTools";
import { TracesPanel } from "@/components/TracesPanel";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { readableCopy, retiredHits } from "./helpers/retiredWords";

const DASHBOARD = resolve(__dirname, "..");
const readDash = (rel: string) => readFileSync(join(DASHBOARD, rel), "utf8").replace(/\r\n/g, "\n");

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sseRes(frames: Array<{ event: string; data: unknown; id?: string }>): Response {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(ctrl) {
      for (const f of frames) {
        const idLine = f.id ? `id: ${f.id}\n` : "";
        ctrl.enqueue(enc.encode(`${idLine}event: ${f.event}\ndata: ${JSON.stringify(f.data)}\n\n`));
      }
      ctrl.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function hangingSse(signal?: AbortSignal | null): Response {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(ctrl) {
      ctrl.enqueue(enc.encode(`: keepalive\n\n`));
      if (signal) {
        if (signal.aborted) {
          ctrl.error(Object.assign(new Error("Aborted"), { name: "AbortError" }));
          return;
        }
        signal.addEventListener(
          "abort",
          () => {
            try {
              ctrl.error(Object.assign(new Error("Aborted"), { name: "AbortError" }));
            } catch {
              /* already errored */
            }
          },
          { once: true },
        );
      }
    },
  });
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  url: string;
  readyState = FakeWebSocket.CONNECTING;
  binaryType = "blob";
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  sent: unknown[] = [];

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  close(code = 1000, reason = "") {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason, wasClean: true } as CloseEvent);
  }
  emitOpen() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.(new Event("open"));
  }
  emitClose(code = 1006, reason = "") {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason, wasClean: code === 1000 } as CloseEvent);
  }
}

function fakeXtermFactory() {
  return async () => {
    const term = {
      rows: 24,
      cols: 80,
      buffer: { active: { viewportY: 0, baseY: 0, getLine: () => null } },
      open: vi.fn(),
      write: vi.fn((_data: unknown, cb?: () => void) => {
        cb?.();
      }),
      reset: vi.fn(),
      refresh: vi.fn(),
      scrollToBottom: vi.fn(),
      scrollToLine: vi.fn(),
      onData: vi.fn(() => ({ dispose: vi.fn() })),
      attachCustomKeyEventHandler: vi.fn(),
      dispose: vi.fn(),
      loadAddon: vi.fn(),
    };
    const fit = { fit: vi.fn(), proposeDimensions: () => ({ cols: 80, rows: 24 }) };
    return { term: term as never, fit: fit as never };
  };
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.scrollTo = vi.fn();
  __resetApiCache();
  __resetChatList();
  resetPaneHostsForTests();
  FakeWebSocket.instances = [];
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
});

afterEach(() => {
  cleanup();
  resetPaneHostsForTests();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

/* ========================================================================== */
/*  1. C6-D1 (P0): Main Chat sleep/wake abort + lookupTurn & offline rejoin   */
/* ========================================================================== */

describe("C6-D1 (P0): Main Chat sleep/wake recovery and StreamError.offline turn rejoin", () => {
  function setupChatFetch(opts: {
    mode: "hang-then-resume" | "offline-then-done" | "offline-unreachable-then-online";
  }) {
    let capturedTurnId = "";
    let streamSignal: AbortSignal | null = null;
    let turnLookupCalls = 0;
    let rejoinCalls = 0;
    let daemonReachable = opts.mode !== "offline-unreachable-then-online";

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();

      if (p === "/chat/stream" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { turn_id?: string };
        capturedTurnId = body.turn_id ?? "";
        streamSignal = init?.signal ?? null;
        if (opts.mode === "hang-then-resume") {
          return Promise.resolve(hangingSse(streamSignal));
        }
        // Network drop during stream -> StreamError with offline: true
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      if (capturedTurnId && p === `/chat/turns/${capturedTurnId}` && method === "GET") {
        turnLookupCalls += 1;
        if (!daemonReachable) {
          return Promise.reject(new TypeError("Failed to fetch"));
        }
        return Promise.resolve(
          jsonRes({ turn_id: capturedTurnId, status: "done", running: false }),
        );
      }
      if (capturedTurnId && p === `/chat/turns/${capturedTurnId}/stream` && method === "GET") {
        rejoinCalls += 1;
        return Promise.resolve(
          sseRes([
            { event: "token", data: { text: "Recovered answer from daemon." } },
            {
              event: "done",
              data: { reply: "Recovered answer from daemon.", provider: "anthropic", model: "claude" },
            },
          ]),
        );
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        return Promise.resolve(jsonRes({ id: "thr_c6d1", updated_at: "2026-12-27T00:00:00Z" }));
      }
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/skills") return Promise.resolve(jsonRes({ skills: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/connectors") return Promise.resolve(jsonRes({ connectors: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ builtin: [], dynamic: [] }));
      if (p === "/agents/roster") return Promise.resolve(jsonRes({ roster: [] }));
      if (p === "/health") {
        return Promise.resolve(
          jsonRes({ status: "ok", version: "1.811.0", default_provider: "anthropic", providers: {} }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    return {
      getTurnId: () => capturedTurnId,
      getStreamSignal: () => streamSignal,
      getTurnLookupCalls: () => turnLookupCalls,
      getRejoinCalls: () => rejoinCalls,
      setReachable: (v: boolean) => {
        daemonReachable = v;
      },
    };
  }

  async function sendOneChatMessage() {
    const box = await screen.findByPlaceholderText(/message|ask|type/i);
    fireEvent.change(box, { target: { value: "File the Q4 ledger" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: false });
  }

  it("aborts a half-open /chat/stream on ij-power-resume, probes lookupTurn, and rejoins immediately", async () => {
    const h = setupChatFetch({ mode: "hang-then-resume" });
    render(<ChatPage />);
    await sendOneChatMessage();
    await waitFor(() => expect(h.getTurnId()).not.toBe(""));
    expect(h.getStreamSignal()?.aborted).toBe(false);

    // OS sleep/wake fires while /chat/stream is half-open
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });

    await waitFor(() => expect(h.getStreamSignal()?.aborted).toBe(true));
    await waitFor(() => expect(h.getTurnLookupCalls()).toBeGreaterThanOrEqual(1));
    await waitFor(() => expect(h.getRejoinCalls()).toBe(1));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Recovered answer from daemon.")).toBeInTheDocument();
    });
  });

  it("probes lookupTurn and rejoins automatically when /chat/stream drops with StreamError.offline", async () => {
    const h = setupChatFetch({ mode: "offline-then-done" });
    render(<ChatPage />);
    await sendOneChatMessage();

    await waitFor(() => expect(h.getTurnLookupCalls()).toBeGreaterThanOrEqual(1));
    await waitFor(() => expect(h.getRejoinCalls()).toBe(1));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Recovered answer from daemon.")).toBeInTheDocument();
    });
  });

  it("remembers an unreachable turnId on offline failure and retries lookupTurn + rejoins on online", async () => {
    const h = setupChatFetch({ mode: "offline-unreachable-then-online" });
    render(<ChatPage />);
    await sendOneChatMessage();

    // First lookupTurn failed while unreachable -> wait until completeChat's
    // catch + setTimeout(0) + finally have settled (Retry visible => busyRef,
    // sendingRef, turnIdRef cleared and unreachableTurnRef recorded).
    await waitFor(() => expect(h.getTurnLookupCalls()).toBe(1));
    await screen.findByRole("button", { name: /^Retry$/i });
    expect(h.getRejoinCalls()).toBe(0);

    // Network/daemon comes back -> online event retries lookupTurn and rejoins!
    h.setReachable(true);
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    await waitFor(() => expect(h.getTurnLookupCalls()).toBeGreaterThanOrEqual(2));
    await waitFor(() => expect(h.getRejoinCalls()).toBe(1));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Recovered answer from daemon.")).toBeInTheDocument();
    });
  });

  it("ignores a stale in-flight online lookupTurn after the user sends and completes a newer turn Q2 -> A2", async () => {
    let streamCount = 0;
    let t1Id = "";
    let resolveStaleLookup: ((r: Response) => void) | null = null;
    let lookupCallsForT1 = 0;
    let rejoinCallsForT1 = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();

      if (p === "/chat/stream" && method === "POST") {
        streamCount += 1;
        const body = JSON.parse(String(init?.body ?? "{}")) as { turn_id?: string };
        if (streamCount === 1) {
          t1Id = body.turn_id ?? "";
          return Promise.reject(new TypeError("Failed to fetch"));
        }
        return Promise.resolve(
          sseRes([
            { event: "token", data: { text: "Fresh answer A2" } },
            { event: "done", data: { reply: "Fresh answer A2", provider: "anthropic", model: "claude" } },
          ]),
        );
      }
      if (t1Id && p === `/chat/turns/${t1Id}` && method === "GET") {
        lookupCallsForT1 += 1;
        if (lookupCallsForT1 === 1) {
          // Initial offline lookup fails -> records unreachableTurnRef = pending1
          return Promise.reject(new TypeError("Failed to fetch"));
        }
        // Slow online probe: held until AFTER Q2 -> A2 finishes!
        return new Promise<Response>((res) => {
          resolveStaleLookup = res;
        });
      }
      if (t1Id && p === `/chat/turns/${t1Id}/stream` && method === "GET") {
        rejoinCallsForT1 += 1;
        return Promise.resolve(
          sseRes([
            { event: "token", data: { text: "STALE_T1_OVERWRITE" } },
            { event: "done", data: { reply: "STALE_T1_OVERWRITE" } },
          ]),
        );
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        return Promise.resolve(jsonRes({ id: "thr_stale_q2", updated_at: "2026-12-27T00:00:00Z" }));
      }
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/skills") return Promise.resolve(jsonRes({ skills: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/connectors") return Promise.resolve(jsonRes({ connectors: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ builtin: [], dynamic: [] }));
      if (p === "/agents/roster") return Promise.resolve(jsonRes({ roster: [] }));
      if (p === "/health") {
        return Promise.resolve(
          jsonRes({ status: "ok", version: "1.811.0", default_provider: "anthropic", providers: {} }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<ChatPage />);
    await sendOneChatMessage();
    await waitFor(() => expect(lookupCallsForT1).toBe(1));
    // Wait until completeChat's catch + setTimeout(0) + finally have settled so
    // unreachableTurnRef is stored and busy/sending/turnId refs are cleared.
    await screen.findByRole("button", { name: /^Retry$/i });

    // Fire online -> starts slow lookupTurn(t1)
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    await waitFor(() => expect(resolveStaleLookup).not.toBeNull());

    // While lookupTurn(t1) is still in flight, user sends Q2 and gets A2 cleanly
    const box = await screen.findByPlaceholderText(/message|ask|type/i);
    fireEvent.change(box, { target: { value: "Second question Q2" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: false });
    await waitFor(() => {
      expect(streamCount).toBe(2);
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Fresh answer A2")).toBeInTheDocument();
    });

    // Now the stale lookupTurn(t1) resolves -> MUST NOT rejoin or overwrite Q2/A2!
    await act(async () => {
      resolveStaleLookup?.(jsonRes({ turn_id: t1Id, status: "done", running: false }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(rejoinCallsForT1).toBe(0);
    expect(screen.getByText("Fresh answer A2")).toBeInTheDocument();
    expect(screen.queryByText(/STALE_T1_OVERWRITE/)).toBeNull();
  });

  it("does not start a post-unmount rejoin when unmounted during in-flight wake or online lookupTurn, and registers wake listeners once (no per-render churn)", async () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    let tId = "";
    let resolveWakeLookup: ((r: Response) => void) | null = null;
    let rejoinCalls = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();

      if (p === "/chat/stream" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { turn_id?: string };
        tId = body.turn_id ?? "";
        return Promise.resolve(hangingSse(init?.signal));
      }
      if (tId && p === `/chat/turns/${tId}` && method === "GET") {
        return new Promise<Response>((res) => {
          resolveWakeLookup = res;
        });
      }
      if (tId && p === `/chat/turns/${tId}/stream` && method === "GET") {
        rejoinCalls += 1;
        return Promise.resolve(
          sseRes([
            { event: "token", data: { text: "SHOULD_NOT_REJOIN" } },
            { event: "done", data: { reply: "SHOULD_NOT_REJOIN" } },
          ]),
        );
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        return Promise.resolve(jsonRes({ id: "thr_unmount", updated_at: "2026-12-27T00:00:00Z" }));
      }
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/skills") return Promise.resolve(jsonRes({ skills: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/connectors") return Promise.resolve(jsonRes({ connectors: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ builtin: [], dynamic: [] }));
      if (p === "/agents/roster") return Promise.resolve(jsonRes({ roster: [] }));
      if (p === "/health") {
        return Promise.resolve(
          jsonRes({ status: "ok", version: "1.811.0", default_provider: "anthropic", providers: {} }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    const view = render(<ChatPage />);
    await screen.findByPlaceholderText(/message|ask|type/i);
    const resumeRegsAfterMount = addSpy.mock.calls.filter(([ev]) => ev === "ij-power-resume").length;
    expect(resumeRegsAfterMount).toBeGreaterThanOrEqual(1);

    await sendOneChatMessage();
    await waitFor(() => expect(tId).not.toBe(""));

    // Zero additional ij-power-resume registrations across composer edits & streaming re-renders
    const resumeRegsAfterSend = addSpy.mock.calls.filter(([ev]) => ev === "ij-power-resume").length;
    expect(resumeRegsAfterSend).toBe(resumeRegsAfterMount);

    // Fire ij-power-resume -> starts lookupTurn, then unmount BEFORE lookupTurn resolves
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });
    await waitFor(() => expect(resolveWakeLookup).not.toBeNull());

    view.unmount();

    await act(async () => {
      resolveWakeLookup?.(jsonRes({ turn_id: tId, status: "done", running: false }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(rejoinCalls).toBe(0);

    // Also cover unmount during an in-flight `online` lookupTurn (`recover(false)`)
    let onlineTid = "";
    let onlineLookupCount = 0;
    let resolveOnlineLookup: ((r: Response) => void) | null = null;
    let onlineRejoinCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/chat/stream" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { turn_id?: string };
        onlineTid = body.turn_id ?? "";
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      if (onlineTid && p === `/chat/turns/${onlineTid}` && method === "GET") {
        onlineLookupCount += 1;
        if (onlineLookupCount === 1) return Promise.reject(new TypeError("Failed to fetch"));
        return new Promise<Response>((res) => {
          resolveOnlineLookup = res;
        });
      }
      if (onlineTid && p === `/chat/turns/${onlineTid}/stream` && method === "GET") {
        onlineRejoinCalls += 1;
        return Promise.resolve(sseRes([{ event: "done", data: { reply: "SHOULD_NOT_REJOIN" } }]));
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        return Promise.resolve(jsonRes({ id: "thr_unmount_online", updated_at: "2026-12-27T00:00:00Z" }));
      }
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/skills") return Promise.resolve(jsonRes({ skills: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/connectors") return Promise.resolve(jsonRes({ connectors: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ builtin: [], dynamic: [] }));
      if (p === "/agents/roster") return Promise.resolve(jsonRes({ roster: [] }));
      if (p === "/health") {
        return Promise.resolve(jsonRes({ status: "ok", version: "1.811.0", default_provider: "anthropic", providers: {} }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const view2 = render(<ChatPage />);
    await sendOneChatMessage();
    await waitFor(() => expect(onlineLookupCount).toBe(1));
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    await waitFor(() => expect(resolveOnlineLookup).not.toBeNull());
    view2.unmount();
    await act(async () => {
      resolveOnlineLookup?.(jsonRes({ turn_id: onlineTid, status: "done", running: false }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onlineRejoinCalls).toBe(0);
  });

  it("preserves streamed partial text as an interrupted bubble when ij-power-resume finds the turn gone (404 -> SILENCE_GONE_WORDS)", async () => {
    let tId = "";
    const enc = new TextEncoder();

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();

      if (p === "/chat/stream" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { turn_id?: string };
        tId = body.turn_id ?? "";
        const signal = init?.signal;
        const streamBody = new ReadableStream<Uint8Array>({
          start(ctrl) {
            ctrl.enqueue(enc.encode(`event: token\ndata: ${JSON.stringify({ text: "Partial work kept before sleep." })}\n\n`));
            signal?.addEventListener(
              "abort",
              () => {
                try {
                  ctrl.error(Object.assign(new Error("Aborted"), { name: "AbortError" }));
                } catch {
                  /* noop */
                }
              },
              { once: true },
            );
          },
        });
        return Promise.resolve(
          new Response(streamBody, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
        );
      }
      if (tId && p === `/chat/turns/${tId}` && method === "GET") {
        // Daemon is reachable but no longer has this turn (404)
        return Promise.resolve(jsonRes({ detail: "not found" }, 404));
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        return Promise.resolve(jsonRes({ id: "thr_partial", updated_at: "2026-12-27T00:00:00Z" }));
      }
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/skills") return Promise.resolve(jsonRes({ skills: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/connectors") return Promise.resolve(jsonRes({ connectors: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ builtin: [], dynamic: [] }));
      if (p === "/agents/roster") return Promise.resolve(jsonRes({ roster: [] }));
      if (p === "/health") {
        return Promise.resolve(
          jsonRes({ status: "ok", version: "1.811.0", default_provider: "anthropic", providers: {} }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<ChatPage />);
    await sendOneChatMessage();
    expect(await screen.findByText("Partial work kept before sleep.")).toBeInTheDocument();

    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });

    expect(await screen.findByText(/What it already wrote is kept/i)).toBeInTheDocument();
    expect(screen.getByText("Partial work kept before sleep.")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  2. C6-D2 (P0): PaneHost token-changed & wake/service-ready recovery       */
/* ========================================================================== */

describe("C6-D2 (P0): PaneHost WebSocket recovers on ij-token-changed and ij-power-resume/ij-service-ready", () => {
  const noopView: PaneHostView = {
    onConn: () => {},
    onOutput: () => {},
    onOpen: () => {},
  };

  it("reconnects a closed lostLink host on ij-token-changed, forces reconnect on ij-power-resume, and never revives exited (4000) shells", async () => {
    vi.useFakeTimers();
    const openSocket = (id: string) =>
      new FakeWebSocket(`ws://127.0.0.1:8787/terminals/${id}/ws`) as unknown as WebSocket;

    const deadHost = await acquirePaneHost("pane_auth", {
      createTerminal: fakeXtermFactory(),
      openSocket,
      loadGpu: null,
    });
    const openHost = await acquirePaneHost("pane_live", {
      createTerminal: fakeXtermFactory(),
      openSocket,
      loadGpu: null,
    });
    const exitedHost = await acquirePaneHost("pane_exit", {
      createTerminal: fakeXtermFactory(),
      openSocket,
      loadGpu: null,
    });

    const holderA = document.createElement("div");
    const holderB = document.createElement("div");
    const holderC = document.createElement("div");
    deadHost.adopt(holderA, {}, noopView);
    openHost.adopt(holderB, {}, noopView);
    exitedHost.adopt(holderC, {}, noopView);

    deadHost.daemonOnline = true;
    openHost.daemonOnline = true;
    exitedHost.daemonOnline = true;

    deadHost.start();
    openHost.start();
    exitedHost.start();

    // Open openHost, exit exitedHost with 4000, and exhaust retries on deadHost
    const openWs1 = FakeWebSocket.instances.find((w) => w.url.includes("pane_live"))!;
    openWs1.emitOpen();
    expect(openHost.state).toBe("open");

    const exitWs1 = FakeWebSocket.instances.find((w) => w.url.includes("pane_exit"))!;
    exitWs1.emitClose(4000);
    expect(exitedHost.hasExited).toBe(true);
    expect(exitedHost.state).toBe("closed");

    // Exhaust deadHost retries while daemonOnline === true (401/bad token scenario)
    for (let i = 0; i < 15 && !deadHost.lostLink; i++) {
      const latest = FakeWebSocket.instances
        .filter((w) => w.url.includes("pane_auth"))
        .slice(-1)[0]!;
      latest.emitClose(1006);
      vi.advanceTimersByTime(60_000);
    }
    expect(deadHost.state).toBe("closed");
    expect(deadHost.lostLink).toBe(true);

    const authCountBefore = FakeWebSocket.instances.filter((w) => w.url.includes("pane_auth")).length;
    const liveCountBefore = FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length;
    const exitCountBefore = FakeWebSocket.instances.filter((w) => w.url.includes("pane_exit")).length;

    // 1) Token fixed in Settings -> ij-token-changed recovers deadHost ONLY (openHost untouched, exitedHost ignored)
    window.dispatchEvent(new Event("ij-token-changed"));
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_auth")).length).toBe(
      authCountBefore + 1,
    );
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length).toBe(
      liveCountBefore,
    );
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_exit")).length).toBe(
      exitCountBefore,
    );

    const recoveredAuthWs = FakeWebSocket.instances
      .filter((w) => w.url.includes("pane_auth"))
      .slice(-1)[0]!;
    recoveredAuthWs.emitOpen();
    expect(deadHost.state).toBe("open");
    expect(deadHost.lostLink).toBe(false);

    // 2) OS sleep/wake -> ij-power-resume forces fresh sockets on BOTH open non-exited hosts, still skips exitedHost
    const authBeforeResume = FakeWebSocket.instances.filter((w) => w.url.includes("pane_auth")).length;
    const liveBeforeResume = FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length;
    window.dispatchEvent(new Event("ij-power-resume"));
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_auth")).length).toBe(
      authBeforeResume + 1,
    );
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length).toBe(
      liveBeforeResume + 1,
    );
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_exit")).length).toBe(
      exitCountBefore,
    );

    // 3) ij-service-ready with reason:"resume" also forces reconnect
    const liveBeforeReadyResume = FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length;
    window.dispatchEvent(new CustomEvent("ij-service-ready", { detail: { reason: "resume" } }));
    expect(FakeWebSocket.instances.filter((w) => w.url.includes("pane_live")).length).toBe(
      liveBeforeReadyResume + 1,
    );
  });
});

/* ========================================================================== */
/*  3. C6-D3 (P1): ShareChatDialog error lock, stale race, duplicate POST     */
/* ========================================================================== */

describe("C6-D3 (P1): ShareChatDialog cache ref, mode-switch error clear, stale guard, htmlBusy lock & Retry", () => {
  it("clears Compacted error on switch back to cached Full chat, offers Retry, avoids duplicate compaction POST, and disables toggle while htmlBusy", async () => {
    let fullCalls = 0;
    let compactCalls = 0;
    let compactFail = true;
    let resolveHtml: ((r: Response) => void) | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/threads/t_c6d3/share") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { mode?: string; format?: string };
        if (body.format === "html") {
          return new Promise<Response>((res) => {
            resolveHtml = res;
          });
        }
        if (body.mode === "full") {
          fullCalls += 1;
          return Promise.resolve(
            jsonRes({ content: "Full verbatim transcript", mode: "full", format: "md", title: "T", messages: 2 }),
          );
        }
        if (body.mode === "compact") {
          compactCalls += 1;
          if (compactFail) {
            return Promise.resolve(jsonRes({ detail: "Compactor overloaded" }, 502));
          }
          return Promise.resolve(
            jsonRes({
              content: "Compacted digest ok",
              mode: "compact",
              format: "md",
              title: "T",
              messages: 2,
              provider: "anthropic",
            }),
          );
        }
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<ShareChatDialog threadId="t_c6d3" title="Client Memo" onClose={vi.fn()} />);
    expect(await screen.findByText("Full verbatim transcript")).toBeInTheDocument();
    expect(fullCalls).toBe(1);

    // Switch to Compacted -> fails with alert + Retry button
    fireEvent.click(screen.getByRole("button", { name: /Compacted/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Compactor overloaded");
    expect(within(alert).getByRole("button", { name: /Retry/i })).toBeInTheDocument();
    expect(compactCalls).toBe(1);

    // Switch back to cached Full chat -> error MUST clear and cached preview MUST show (no new full POST)
    fireEvent.click(screen.getByRole("button", { name: /Full chat/i }));
    expect(await screen.findByText("Full verbatim transcript")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(fullCalls).toBe(1);

    // Switch to Compacted again, let it succeed on Retry
    fireEvent.click(screen.getByRole("button", { name: /Compacted/i }));
    await screen.findByRole("alert");
    compactFail = false;
    fireEvent.click(screen.getByRole("button", { name: /Retry/i }));
    expect(await screen.findByText("Compacted digest ok")).toBeInTheDocument();

    // Start HTML export -> mode toggle buttons must be disabled while htmlBusy!
    fireEvent.click(screen.getByRole("button", { name: /\.html/i }));
    await waitFor(() => expect(resolveHtml).not.toBeNull());
    expect(screen.getByRole("button", { name: /Full chat/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Compacted/i })).toBeDisabled();

    await act(async () => {
      resolveHtml?.(jsonRes({ content: "<html>ok</html>", mode: "compact", format: "html", title: "T", messages: 2 }));
      await Promise.resolve();
    });
    expect(screen.getByRole("button", { name: /Full chat/i })).not.toBeDisabled();
  });

  it("does not fire a duplicate compaction POST when Full chat resolves mid-flight, and ignores late Compacted rejection after switching back", async () => {
    let resolveFull: ((r: Response) => void) | null = null;
    let resolveCompact: ((r: Response) => void) | null = null;
    let compactCalls = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/threads/t_race/share") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { mode?: string };
        if (body.mode === "full") {
          return new Promise<Response>((res) => {
            resolveFull = res;
          });
        }
        if (body.mode === "compact") {
          compactCalls += 1;
          return new Promise<Response>((res) => {
            resolveCompact = res;
          });
        }
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<ShareChatDialog threadId="t_race" title="Race Test" onClose={vi.fn()} />);
    await waitFor(() => expect(resolveFull).not.toBeNull());

    // Switch to Compacted while Full is still in flight
    fireEvent.click(screen.getByRole("button", { name: /Compacted/i }));
    await waitFor(() => expect(resolveCompact).not.toBeNull());
    expect(compactCalls).toBe(1);

    // Late Full response lands -> MUST NOT trigger a second Compacted POST
    await act(async () => {
      resolveFull?.(jsonRes({ content: "Stale full", mode: "full", format: "md", title: "R", messages: 1 }));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(compactCalls).toBe(1);

    // Switch back to Full chat (starts fresh Full request) and settle stale Compacted with 500
    let resolveFull2: ((r: Response) => void) | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementationOnce(
      () =>
        new Promise<Response>((res) => {
          resolveFull2 = res;
        }),
    );
    fireEvent.click(screen.getByRole("button", { name: /Full chat/i }));
    await waitFor(() => expect(resolveFull2).not.toBeNull());

    await act(async () => {
      resolveFull2?.(jsonRes({ content: "Fresh full", mode: "full", format: "md", title: "R", messages: 1 }));
      resolveCompact?.(jsonRes({ detail: "Stale compact failure" }, 500));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(await screen.findByText("Fresh full")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

/* ========================================================================== */
/*  4. C6-D4 (P1): HarnessSession stale ErrorNote + BuildCodeView rAF cancel  */
/* ========================================================================== */

describe("C6-D4 (P1): HarnessSession clears stale offline ErrorNote on recovery; BuildCodeView cancels pending rAF on wake", () => {
  it("HarnessSession.recover(false) clears stale offline ErrorNote when daemon completed the turn cleanly", async () => {
    let completed = false;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/build/sessions/h_c6d4" && method === "GET") {
        return Promise.resolve(
          jsonRes({
            id: "h_c6d4",
            title: "Refactor",
            folder: "C:/repo",
            running: false,
            turn_id: null,
            messages: completed
              ? [
                  { role: "user", content: "Fix bug", turn_id: "t1" },
                  { role: "assistant", content: "All fixed cleanly.", turn_id: "t1" },
                ]
              : [],
            queued: [],
          }),
        );
      }
      if (p === "/build/sessions/h_c6d4/turn" && method === "POST") {
        // Offline transport drop sets needsWakeProbeRef = true and error/errorTech
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/settings") return Promise.resolve(jsonRes({ settings: {} }));
      if (p === "/providers/accounts") return Promise.resolve(jsonRes({ accounts: [] }));
      return Promise.resolve(jsonRes({}));
    });

    render(
      <HarnessSession
        threadId="h_c6d4"
        terminal={{
          find: () => null,
          open: async () => null,
          render: () => null,
          close: () => {},
        }}
        listRunning={false}
        onChanged={vi.fn()}
        onGone={vi.fn()}
      />,
    );

    const box = await screen.findByRole("textbox");
    fireEvent.change(box, { target: { value: "Fix bug" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: false });

    // Offline failure renders red ErrorNote
    await screen.findByRole("alert");

    // Daemon actually completed the turn while offline -> network returns
    completed = true;
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    expect(await screen.findByText("All fixed cleanly.")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("BuildCodeView.probeWake(true) cancels queued rAF and clears pendingRef before reloading", async () => {
    const queuedFrames = new Map<number, FrameRequestCallback>();
    let nextFrameId = 1;
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      const id = nextFrameId++;
      queuedFrames.set(id, cb);
      return id;
    });
    const cancelSpy = vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => {
      queuedFrames.delete(id);
    });

    let loadCount = 0;
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const enc = new TextEncoder();

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      if (p === "/build/app/sessions/s_raf") {
        loadCount += 1;
        return Promise.resolve(
          jsonRes({
            session: {
              id: "s_raf",
              harness: "claude-code",
              folder: "C:/repo",
              title: "rAF race",
            },
            running: loadCount === 1 ? { turn_id: "turn_1" } : null,
            pending: [],
            queued: [],
            queue_held: false,
            events:
              loadCount === 1
                ? [{ type: "user", text: "Go", at: "2026-12-27T00:00:00Z", turn: "turn_1" }]
                : [
                    { type: "user", text: "Go", at: "2026-12-27T00:00:00Z", turn: "turn_1" },
                    {
                      type: "text_done",
                      item: "msg_clean",
                      text: "Clean settled answer",
                      at: "2026-12-27T00:00:02Z",
                      turn: "turn_1",
                    },
                  ],
          }),
        );
      }
      if (p === "/build/app/sessions/s_raf/turns/turn_1/stream") {
        const body = new ReadableStream<Uint8Array>({
          start(ctrl) {
            streamController = ctrl;
            ctrl.enqueue(
              enc.encode(
                `id: e1\nevent: text\ndata: ${JSON.stringify({
                  item: "msg_stale",
                  delta: "STALE_PRE_WAKE_CHUNK",
                })}\n\n`,
              ),
            );
          },
        });
        return Promise.resolve(
          new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
        );
      }
      if (p === "/build/app/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/build/app/sessions") return Promise.resolve(jsonRes({ sessions: [] }));
      return Promise.resolve(jsonRes({}));
    });

    render(<BuildCodeView initialSession="s_raf" onOpenedTerminal={vi.fn()} />);

    // Wait until the delta frame queued a rAF
    await waitFor(() => expect(streamController).not.toBeNull());
    await waitFor(() => expect(queuedFrames.size).toBeGreaterThan(0));

    // Fire ij-power-resume while the rAF is still pending
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });

    expect(cancelSpy).toHaveBeenCalled();
    expect(queuedFrames.size).toBe(0);
    expect(await screen.findByText("Clean settled answer")).toBeInTheDocument();
    expect(screen.queryByText(/STALE_PRE_WAKE_CHUNK/)).toBeNull();
  });
});

/* ========================================================================== */
/*  5. C6-D5 (P1): Mission error honesty + token/daemon recovery              */
/* ========================================================================== */

describe("C6-D5 (P1): useMission & MissionScreen honest error states and token/daemon auto-recovery", () => {
  const sampleMission = {
    found: true,
    session: {
      id: "m_ok",
      status: "completed",
      objective: "Audit ledger",
      created_at: "2026-12-27T00:00:00Z",
    },
    coordinator: { name: "Jarvis", status: "completed" },
    members: [],
    progress: { done: 1, total: 1 },
    deliverable: { text: "Ledger verified.", documents: [] },
    activity: [],
  };

  it("shows LoadFailedLine + Retry on 500 when view is null, hiding 'No result was written.' and 'Loading the team…'", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/m_500/mission") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "db locked" }, 500))
          : Promise.resolve(jsonRes({ ...sampleMission, session: { ...sampleMission.session, id: "m_500" } }));
      }
      return Promise.resolve(jsonRes({}));
    });

    render(
      <MissionScreen
        missionId="m_500"
        onOpen={vi.fn()}
        onNew={vi.fn()}
        onTeam={vi.fn()}
        onProject={vi.fn()}
      />,
    );

    const errBox = await screen.findByTestId("mission-load-error");
    expect(errBox).toHaveAttribute("role", "alert");
    expect(errBox.textContent).toContain("This objective couldn't load.");
    expect(errBox.textContent).not.toContain("Iron Jarvis isn't responding");
    expect(screen.queryByText(/No result was written/i)).toBeNull();
    expect(screen.queryByText(/Loading the team/i)).toBeNull();

    // Retry recovers cleanly
    fail = false;
    fireEvent.click(within(errBox).getByRole("button", { name: /Try again/i }));
    await waitFor(() => expect(screen.queryByTestId("mission-load-error")).toBeNull());
    expect(await screen.findByTestId("mission-coordinator")).toBeInTheDocument();
  });

  it("recovers automatically on ij-token-changed after 401 and on daemon recovery epoch after status 0", async () => {
    let authFail = true;
    let healthOk = false;
    let offlineFail = true;

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/health") {
        return healthOk
          ? Promise.resolve(jsonRes({ status: "ok", version: "1.811.0" }))
          : Promise.reject(new TypeError("Failed to fetch"));
      }
      if (p === "/sessions/m_401/mission") {
        return authFail
          ? Promise.resolve(jsonRes({ detail: "unauthorized" }, 401))
          : Promise.resolve(jsonRes({ ...sampleMission, session: { ...sampleMission.session, id: "m_401" } }));
      }
      if (p === "/sessions/m_off/mission") {
        return offlineFail
          ? Promise.reject(new TypeError("Failed to fetch"))
          : Promise.resolve(jsonRes({ ...sampleMission, session: { ...sampleMission.session, id: "m_off" } }));
      }
      return Promise.resolve(jsonRes({}));
    });

    // 1) 401 -> setIjToken() dispatches ij-token-changed -> reloads automatically
    const r1 = render(
      <MissionScreen
        missionId="m_401"
        onOpen={vi.fn()}
        onNew={vi.fn()}
        onTeam={vi.fn()}
        onProject={vi.fn()}
      />,
    );
    await screen.findByTestId("mission-load-error");
    authFail = false;
    act(() => {
      setIjToken("fresh-test-token");
    });
    expect(await screen.findByTestId("mission-coordinator")).toBeInTheDocument();
    r1.unmount();

    // 2) Status 0 -> DaemonProvider offline->online bumps epoch -> reloads automatically
    render(
      <DaemonProvider>
        <MissionScreen
          missionId="m_off"
          onOpen={vi.fn()}
          onNew={vi.fn()}
          onTeam={vi.fn()}
          onProject={vi.fn()}
        />
      </DaemonProvider>,
    );
    await screen.findByTestId("mission-load-error");
    healthOk = true;
    offlineFail = false;
    act(() => {
      window.dispatchEvent(new Event("ij-service-ready"));
    });
    expect(await screen.findByTestId("mission-coordinator")).toBeInTheDocument();
  });

  it("renders honest role=alert + Retry (not hardcoded offline text) when refresh fails with 500 on an already-loaded view", async () => {
    let calls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/m_stale/mission") {
        calls += 1;
        if (calls === 1) {
          return Promise.resolve(
            jsonRes({
              ...sampleMission,
              session: { ...sampleMission.session, id: "m_stale", status: "running" },
            }),
          );
        }
        return Promise.resolve(jsonRes({ detail: "boom 500" }, 500));
      }
      return Promise.resolve(jsonRes({}));
    });

    vi.useFakeTimers();
    render(
      <MissionScreen
        missionId="m_stale"
        onOpen={vi.fn()}
        onNew={vi.fn()}
        onTeam={vi.fn()}
        onProject={vi.fn()}
      />,
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("mission-coordinator")).toBeInTheDocument();

    // Advance 2s poll tick -> 500 failure while view is loaded
    await act(async () => {
      vi.advanceTimersByTime(2100);
      await Promise.resolve();
      await Promise.resolve();
    });

    const banner = screen.getByTestId("mission-refresh-error");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner.textContent).toContain("Couldn't refresh this objective");
    expect(banner.textContent).not.toContain("Iron Jarvis isn't responding");
    expect(within(banner).getByRole("button", { name: /Try again/i })).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  6. C6-D6 (P1): Honest LoadFailedLine (no contradictory Empty) on 500      */
/* ========================================================================== */

describe("C6-D6 (P1): 13+ surfaces show LoadFailedLine instead of contradictory Empty on HTTP 500", () => {
  function failAll500() {
    vi.spyOn(globalThis, "fetch").mockImplementation(() =>
      Promise.resolve(jsonRes({ detail: "internal server error" }, 500)),
    );
  }

  const cases: Array<{
    name: string;
    renderEl: () => React.ReactElement;
    forbiddenEmpty: RegExp;
    expectedFailed: RegExp;
  }> = [
    {
      name: "WorkflowsPage RunHistory",
      renderEl: () => (
        <EventsProvider>
          <WorkflowsPage />
        </EventsProvider>
      ),
      forbiddenEmpty: /No workflow runs yet/i,
      expectedFailed: /Run history couldn't load/i,
    },
    {
      name: "CreativePage",
      renderEl: () => <CreativePage />,
      forbiddenEmpty: /Nothing here yet/i,
      expectedFailed: /Your creations couldn't load/i,
    },
    {
      name: "UsagePage",
      renderEl: () => <UsagePage />,
      forbiddenEmpty: /No usage recorded in this window yet|No model usage in this window/i,
      expectedFailed: /Usage couldn't load/i,
    },
    {
      name: "FleetPage",
      renderEl: () => <FleetPage />,
      forbiddenEmpty: /No model servers yet/i,
      expectedFailed: /Your model servers couldn't load/i,
    },
    {
      name: "BrowserPage approvals",
      renderEl: () => <BrowserPage />,
      forbiddenEmpty: /No actions awaiting your approval/i,
      expectedFailed: /Pending approvals couldn't load/i,
    },
    {
      name: "DocumentsPage living docs",
      renderEl: () => <DocumentsPage />,
      forbiddenEmpty: /No living documents yet/i,
      expectedFailed: /Living documents couldn't load/i,
    },
    {
      name: "SchedulesPage",
      renderEl: () => <SchedulesPage />,
      forbiddenEmpty: /Run something on a timer/i,
      expectedFailed: /Schedules couldn't load/i,
    },
    {
      name: "ReflexPage",
      renderEl: () => <ReflexPage />,
      forbiddenEmpty: /Start work when something happens/i,
      expectedFailed: /Rules couldn't load/i,
    },
    {
      name: "TemplatesPage",
      renderEl: () => <TemplatesPage />,
      forbiddenEmpty: /No templates yet/i,
      expectedFailed: /Saved templates couldn't load/i,
    },
    {
      name: "ArtifactsPage",
      renderEl: () => <ArtifactsPage />,
      forbiddenEmpty: /No saved scripts yet/i,
      expectedFailed: /Saved scripts couldn't load/i,
    },
    {
      name: "SkillsPage",
      renderEl: () => <SkillsPage />,
      forbiddenEmpty: /No skills\./i,
      expectedFailed: /Skills couldn't load/i,
    },
    {
      name: "Lessons",
      renderEl: () => <Lessons />,
      forbiddenEmpty: /give a session a/i,
      expectedFailed: /Lessons couldn't load/i,
    },
    {
      name: "LongTerm",
      renderEl: () => <LongTerm />,
      forbiddenEmpty: /No custom memory bases yet/i,
      expectedFailed: /Custom memory bases couldn't load/i,
    },
    {
      name: "ToolsPage",
      renderEl: () => <ToolsPage />,
      forbiddenEmpty: /You haven't taught Iron Jarvis any commands yet/i,
      expectedFailed: /Your tools couldn't load/i,
    },
    {
      name: "DirectoryPage",
      renderEl: () => <DirectoryPage />,
      forbiddenEmpty: /No connections available/i,
      expectedFailed: /Directory couldn't load/i,
    },
    {
      name: "TrainPage",
      renderEl: () => <TrainPage />,
      forbiddenEmpty: /No samples yet/i,
      expectedFailed: /Writing samples couldn't load/i,
    },
    {
      name: "RestHookups",
      renderEl: () => <RestHookups />,
      forbiddenEmpty: /Most people never need this/i,
      expectedFailed: /Other connections couldn't load/i,
    },
  ];

  for (const c of cases) {
    it(`${c.name} renders LoadFailedLine + Try again and never contradictory Empty on 500`, async () => {
      failAll500();
      render(c.renderEl());
      expect(await screen.findByText(c.expectedFailed)).toBeInTheDocument();
      expect(screen.queryByText(c.forbiddenEmpty)).toBeNull();
    });
  }
});

/* ========================================================================== */
/*  7. C6-D7 (P1): Popover/Drawer Escape handlers respect hasOpenModal()      */
/* ========================================================================== */

describe("C6-D7 (P1): Capture & document Escape listeners guard with hasOpenModal()", () => {
  it("ChatFilling, ContextMeter, ProjectDrawer, JarvisToolsChip, RowMenu, NotificationBell, and ConnectionsPage ignore Escape while a Modal is stacked above", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(jsonRes({})));

    // 1) ChatFilling (capture-phase)
    const onFillingClose = vi.fn();
    const onModalClose = vi.fn();
    function FillingHost() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <ChatFilling threadId="t1" onClose={onFillingClose} />
          {modalOpen && (
            <Modal
              label="Top modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Modal content</div>
            </Modal>
          )}
        </>
      );
    }
    const r1 = render(<FillingHost />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(onFillingClose).toHaveBeenCalledTimes(0);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onFillingClose).toHaveBeenCalledTimes(1);
    r1.unmount();

    // 2) ContextMeter popover (capture-phase)
    onModalClose.mockReset();
    function MeterHost() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <ContextMeter
            reading={{
              used: 4000,
              window: 10000,
              percent: 40,
              level: "ok",
              suggestAt: 70,
              appSized: false,
              compactionOff: false,
            }}
            configuredWindow={10000}
            cachedPct={null}
            breakdown={null}
            offer={false}
            summarized={false}
            busy={false}
            onCompact={vi.fn()}
            onViewSummary={vi.fn()}
          />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open modal
          </button>
          {modalOpen && (
            <Modal
              label="Top meter modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Meter modal</div>
            </Modal>
          )}
        </>
      );
    }
    const r2 = render(<MeterHost />);
    fireEvent.click(screen.getByTestId("harness-context-meter"));
    expect(screen.getByTestId("harness-context-popover")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("harness-context-popover")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("harness-context-popover")).toBeNull();
    r2.unmount();

    // 3) ProjectDrawer (document listener)
    const onDrawerClose = vi.fn();
    onModalClose.mockReset();
    function DrawerHost() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <ProjectDrawer width={340} takeFocus onClose={onDrawerClose}>
            <div>Drawer body</div>
          </ProjectDrawer>
          {modalOpen && (
            <Modal
              label="Top drawer modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Modal over drawer</div>
            </Modal>
          )}
        </>
      );
    }
    const r3 = render(<DrawerHost />);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(onDrawerClose).toHaveBeenCalledTimes(0);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onDrawerClose).toHaveBeenCalledTimes(1);
    r3.unmount();

    // 4) RowMenu (document listener)
    onModalClose.mockReset();
    function MenuHost() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <RowMenu
            label="More actions"
            items={[{ label: "Run now", title: "Run now", onSelect: vi.fn() }]}
          />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open menu modal
          </button>
          {modalOpen && (
            <Modal
              label="Top menu modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Over menu</div>
            </Modal>
          )}
        </>
      );
    }
    const r4 = render(<MenuHost />);
    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open menu modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("menu")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    r4.unmount();

    // 5) JarvisToolsChip (document listener)
    onModalClose.mockReset();
    function ToolsHost() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <JarvisToolsChip
            session={{
              id: "s1",
              tool: "claude",
              folder: "C:/repo",
              title: "S1",
              running: false,
              runningTurn: null,
              jarvisTools: { memory: false, browser: false },
            } as never}
            toolName="Claude Code"
            disabled={false}
            onChanged={vi.fn()}
            onInfo={vi.fn()}
          />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open tools modal
          </button>
          {modalOpen && (
            <Modal
              label="Top tools modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Over tools</div>
            </Modal>
          )}
        </>
      );
    }
    const r5 = render(<ToolsHost />);
    fireEvent.click(screen.getByTestId("code-jarvis-tools"));
    expect(screen.getByTestId("code-jarvis-tools")).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("button", { name: "Open tools modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("code-jarvis-tools")).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByTestId("code-jarvis-tools")).toHaveAttribute("aria-expanded", "false");
    r5.unmount();

    // 6) NotificationBell (document listener)
    onModalClose.mockReset();
    function BellHost() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <EventsProvider>
          <NotificationBell />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open bell modal
          </button>
          {modalOpen && (
            <Modal
              label="Top bell modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Over bell</div>
            </Modal>
          )}
        </EventsProvider>
      );
    }
    const r6 = render(<BellHost />);
    fireEvent.click(screen.getByRole("button", { name: /Notifications/i }));
    expect(screen.getByRole("button", { name: /Notifications/i })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    fireEvent.click(screen.getByRole("button", { name: "Open bell modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /Notifications/i })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByRole("button", { name: /Notifications/i })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    r6.unmount();

    // 7) ConnectionsPage "+ Add connection" menu
    onModalClose.mockReset();
    function ConnHost() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <ConnectionsPage />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open conn modal
          </button>
          {modalOpen && (
            <Modal
              label="Top conn modal"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Over conn</div>
            </Modal>
          )}
        </>
      );
    }
    const r7 = render(<ConnHost />);
    const addBtn = await screen.findByRole("button", { name: /Add connection/i });
    fireEvent.click(addBtn);
    expect(addBtn).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("button", { name: "Open conn modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(addBtn).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(addBtn).toHaveAttribute("aria-expanded", "false");
    r7.unmount();

    // 8 & 9) Source pins for app/chat/page.tsx (both capture listeners) and TerminalPane model menu
    const chatSrc = readDash("app/chat/page.tsx");
    expect(chatSrc).toMatch(/if \(e\.key !== "Escape"\) return;\s*if \(hasOpenModal\(\)\) return;/);
    expect(chatSrc).toMatch(
      /if \(e\.key !== "Escape" \|\| e\.isComposing\) return;\s*if \(hasOpenModal\(\)\) return;/,
    );
    const termSrc = readDash("components/terminal/TerminalPane.tsx");
    expect(termSrc).toMatch(/if \(e\.key === "Escape"\) \{\s*if \(hasOpenModal\(\)\) return;\s*e\.preventDefault\(\);/);
  });
});

/* ========================================================================== */
/*  8. C6-D8 (P1): Unmount SSE stream abort & mountedRef guards               */
/* ========================================================================== */

describe("C6-D8 (P1): ChatBesidePanel, PaneChat, and PaletteDoIt abort live streams on unmount", () => {
  it("ChatBesidePanel aborts active /chat/stream on unmount and performs no post-unmount save", async () => {
    let streamSignal: AbortSignal | null = null;
    let putCountAfterUnmount = 0;
    let unmounted = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/chat/stream" && method === "POST") {
        streamSignal = init?.signal ?? null;
        return Promise.resolve(hangingSse(streamSignal));
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        if (unmounted) putCountAfterUnmount += 1;
        return Promise.resolve(jsonRes({ id: "beside_1" }));
      }
      return Promise.resolve(jsonRes({ settings: {} }));
    });

    const view = render(<ChatBesidePanel />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Summarize this page" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: false });

    await waitFor(() => expect(streamSignal).not.toBeNull());
    expect(streamSignal!.aborted).toBe(false);

    unmounted = true;
    view.unmount();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(streamSignal!.aborted).toBe(true);
    expect(putCountAfterUnmount).toBe(0);
  });

  it("PaneChat aborts active /chat/stream on unmount and performs no post-unmount save", async () => {
    let streamSignal: AbortSignal | null = null;
    let putCountAfterUnmount = 0;
    let unmounted = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/chat/stream" && method === "POST") {
        streamSignal = init?.signal ?? null;
        return Promise.resolve(hangingSse(streamSignal));
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        if (unmounted) putCountAfterUnmount += 1;
        return Promise.resolve(jsonRes({ id: "pane_thr_1" }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const view = render(
      <PaneChat
        paneId="p_unmount"
        cwd="C:/repo"
        onRunCommand={vi.fn()}
      />,
    );
    const box = await screen.findByRole("textbox");
    fireEvent.change(box, { target: { value: "Check build" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: false });

    await waitFor(() => expect(streamSignal).not.toBeNull());
    expect(streamSignal!.aborted).toBe(false);

    unmounted = true;
    view.unmount();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(streamSignal!.aborted).toBe(true);
    expect(putCountAfterUnmount).toBe(0);
  });

  it("PaletteDoIt aborts active /chat/stream on unmount and performs no post-unmount save", async () => {
    let streamSignal: AbortSignal | null = null;
    let putCountAfterUnmount = 0;
    let unmounted = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/chat/stream" && method === "POST") {
        streamSignal = init?.signal ?? null;
        return Promise.resolve(hangingSse(streamSignal));
      }
      if (p.startsWith("/chat/threads/") && method === "PUT") {
        if (unmounted) putCountAfterUnmount += 1;
        return Promise.resolve(jsonRes({ id: "pal_1" }));
      }
      return Promise.resolve(jsonRes({ settings: {} }));
    });

    const slot = document.createElement("div");
    document.body.appendChild(slot);
    const view = render(
      <PaletteDoIt text="Run quick task" slot={slot} onBusy={vi.fn()} onOpenChat={vi.fn()} />,
    );

    await waitFor(() => expect(streamSignal).not.toBeNull());
    expect(streamSignal!.aborted).toBe(false);

    unmounted = true;
    view.unmount();
    slot.remove();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(streamSignal!.aborted).toBe(true);
    expect(putCountAfterUnmount).toBe(0);
  });
});

/* ========================================================================== */
/*  9. C6-D9 (P1): Custom role="dialog" Escape, busy lock & Modal preview     */
/* ========================================================================== */

describe("C6-D9 (P1): Dialog Escape dismissal, busy locks, and TerminalPane snippet Modal", () => {
  it("LaunchToolsDialog closes on Escape when idle, respects hasOpenModal(), and disables Escape + Cancel while busy", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() =>
      Promise.resolve(jsonRes({ access: "on" })),
    );

    let resolveOpen: ((v: string | null) => void) | null = null;
    const onCancel = vi.fn();
    const onModalClose = vi.fn();

    function Host() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <LaunchToolsDialog
            cli={{
              id: "claude",
              label: "Claude Code",
              command: "claude",
              provider: "anthropic",
              url: "https://claude.ai",
              installed: true,
            }}
            onOpen={() =>
              new Promise<string | null>((res) => {
                resolveOpen = res;
              })
            }
            onCancel={onCancel}
          />
          {modalOpen && (
            <Modal
              label="Top over launch"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Top</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);

    // Stacked modal absorbs Escape first
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(onCancel).toHaveBeenCalledTimes(0);

    // Tick memory & start open (busy === true) -> Cancel disabled and Escape ignored
    fireEvent.click(screen.getByTestId("launch-tools-claude-memory"));
    fireEvent.click(screen.getByTestId("launch-tools-open-claude"));
    await waitFor(() => expect(resolveOpen).not.toBeNull());
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(0);

    // Finish busy -> Cancel re-enabled and Escape closes cleanly
    await act(async () => {
      resolveOpen?.("Failed to launch");
      await Promise.resolve();
    });
    expect(screen.getByRole("button", { name: "Cancel" })).not.toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("ToolPermissionsDrawer closes on Escape and respects hasOpenModal()", () => {
    const facts: ToolPermissionsFacts = {
      total: 1,
      overrides: [],
      all: [{ tool: "file_read", mode: "allow", default: "allow", deny_floor: false, web_reader: false }],
    };
    const onClose = vi.fn();
    const onModalClose = vi.fn();

    function Host() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <ToolPermissionsDrawer facts={facts} onClose={onClose} onSaved={vi.fn()} />
          {modalOpen && (
            <Modal
              label="Top over perms"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Top</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(0);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("MaintenanceTools restore confirmation dismisses on Escape and respects hasOpenModal()", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/maintenance/backups") {
        return Promise.resolve(
          jsonRes({
            backups: [{ name: "backup-2026-12-27.zip", bytes: 4096, modified_at: "2026-12-27T00:00:00Z" }],
          }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    const onModalClose = vi.fn();
    function Host() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <MaintenanceTools onRestartRequested={vi.fn()} />
          <button type="button" onClick={() => setModalOpen(true)}>
            Stack modal
          </button>
          {modalOpen && (
            <Modal
              label="Top over restore"
              onClose={() => {
                onModalClose();
                setModalOpen(false);
              }}
            >
              <div>Top</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    const restoreBtn = await screen.findByRole("button", { name: /Restore from backup/i });
    fireEvent.click(restoreBtn);
    expect(screen.getByRole("dialog", { name: "Confirm restore" })).toBeInTheDocument();

    // Stacked modal absorbs Escape first
    fireEvent.click(screen.getByRole("button", { name: "Stack modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog", { name: "Confirm restore" })).toBeInTheDocument();

    // Next Escape closes confirm restore dialog
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Confirm restore" })).toBeNull();
  });

  it("TerminalPane renders expanded snippet preview via <Modal> with a Close button", () => {
    const src = readDash("components/terminal/TerminalPane.tsx");
    const idx = src.indexOf('testId="terminal-snippet-preview"');
    expect(idx).toBeGreaterThan(-1);
    const block = src.slice(Math.max(0, idx - 250), idx + 600);
    expect(block).toContain("<Modal");
    expect(block).toContain('aria-label="Close"');
  });
});

/* ========================================================================== */
/*  10. C6-D10 (P2): Retired vocabulary fixes & auto-approve scanner rule     */
/* ========================================================================== */

describe("C6-D10 (P2): Retired words removed and auto-approve enforced by RETIRED_ON_SCREEN", () => {
  it("rewords ToolsPage, RestHookups, and PiConfigModal and catches auto-approve in retiredHits", () => {
    const tools = readDash("components/settings/pages/ToolsPage.tsx");
    expect(tools).toContain('`Run without asking ${next ? "on" : "off"}:');
    expect(tools).toContain("Connected, but run without asking could not be saved:");
    expect(retiredHits("components/settings/pages/ToolsPage.tsx", tools)).toEqual([]);

    const hookups = readDash("components/connections/RestHookups.tsx");
    expect(hookups).toContain("Connection id: ${integ.id}");
    expect(hookups).not.toContain("Integration id:");

    const pi = readDash("components/buildCode/PiConfigModal.tsx");
    expect(pi).toContain("nears its limit.");
    expect(pi).not.toContain("nears the context window");

    // Scanner catches auto-approve in user-visible prose
    const hits = retiredHits("components/probe.tsx", `export const X = () => <p>Auto-approve is on.</p>;`);
    expect(hits.map((h) => h.word)).toContain("auto-approve");
  });
});

/* ========================================================================== */
/*  11. C6-D11 (P2): Zero spaced em/en dashes in 10 daily-driver files        */
/* ========================================================================== */

describe("C6-D11 (P2): Zero spaced em/en dashes in user-visible copy of the 10 listed daily-driver files", () => {
  const TARGET_FILES = [
    "app/sessions/[id]/page.tsx",
    "components/AppSidebar.tsx",
    "components/chat/ShareChatDialog.tsx",
    "components/settings/DaemonTokenCard.tsx",
    "lib/useChatStream.ts",
    "components/EmergencyStopStrip.tsx",
    "components/onboarding/FirstRunStrip.tsx",
    "components/OnboardingWelcome.tsx",
    "components/buildCode/JarvisTools.tsx",
    "components/buildCode/BuildCodeView.tsx",
  ];

  // Externally pinned verbatim strings from prior release suites:
  // - EmergencyStopStrip.tsx: EMERGENCY_STOP_ON_WORDS (emergency-stop-strip-v1446.test.tsx)
  // - app/sessions/[id]/page.tsx: Time-travel hint (page-copy-v1232.test.tsx) and
  //   live-run-phase separator ` — ` (run-page-v13540.test.tsx).
  const PINNED_ALLOW = (file: string, text: string) =>
    (file === "components/EmergencyStopStrip.tsx" &&
      text.trim() === "Emergency stop is on — nothing starts on its own") ||
    (file === "app/sessions/[id]/page.tsx" &&
      (text.trim() === "every action this run took, newest first — undo what allows it" ||
        text === " — "));

  it("has zero spaced em/en dashes in readableCopy across all 10 listed files", () => {
    const violations: string[] = [];
    for (const rel of TARGET_FILES) {
      for (const piece of readableCopy(rel)) {
        if (PINNED_ALLOW(rel, piece.text)) continue;
        if (/ [—–] /.test(piece.text) || /^\s*[—–] /.test(piece.text)) {
          violations.push(`${rel}:${piece.line}: ${piece.text.trim()}`);
        }
      }
    }
    expect(violations).toEqual([]);
  });
});

/* ========================================================================== */
/*  12. C6-D12 (P2): TracesPanel, WorkflowCanvas cancel/loadDef, TeamModal    */
/* ========================================================================== */

describe("C6-D12 (P2): TracesPanel LoadFailedLine, WorkflowCanvas cancel/loadDef settle, MultiHarnessTeamModal guard", () => {
  it("TracesPanel renders LoadFailedLine + Try again on 500 and recovers on Retry", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/s_tr/traces") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "boom" }, 500))
          : Promise.resolve(
              jsonRes({ traces: [{ ts: "2026-12-27T00:00:00Z", type: "llm", payload: { ok: true } }] }),
            );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<TracesPanel sessionId="s_tr" />);
    expect(await screen.findByText(/Model calls couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/Model calls unavailable/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /Try again/i }));
    expect(await screen.findByText("llm")).toBeInTheDocument();
  });

  it("WorkflowCanvas settles synchronous terminal cancel responses with run-identity guard and resets polling/busy/cancelling in loadDef", () => {
    const src = readDash("components/workflow/WorkflowCanvas.tsx");
    const cancelAt = src.indexOf("const cancelRun = useCallback");
    expect(cancelAt).toBeGreaterThan(-1);
    const cancelBlock = src.slice(cancelAt, cancelAt + 1100);
    expect(cancelBlock).toContain("r && String(r.id) === id");
    expect(cancelBlock).toContain("pollRunRef.current === id || pollRunRef.current === null");
    expect(cancelBlock).toContain("WORKFLOW_RUN_TERMINAL.has(String(res.status ?? \"\"))");
    expect(cancelBlock).toContain("stopPolling();");
    expect(cancelBlock).toContain("setBusy(false);");
    expect(cancelBlock).toContain("setCancelling(false);");

    const loadAt = src.indexOf("const loadDef = useCallback");
    expect(loadAt).toBeGreaterThan(-1);
    const loadEnd = src.indexOf("\n  );", loadAt);
    expect(loadEnd).toBeGreaterThan(loadAt);
    const loadBlock = src.slice(loadAt, loadEnd);
    expect(loadBlock).toContain("stopPolling();");
    expect(loadBlock).toContain("setBusy(false);");
    expect(loadBlock).toContain("setCancelling(false);");
  });

  it("MultiHarnessTeamModal.handleStart guards against statusUnavailable at runtime", async () => {
    let startPosts = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p.includes("/team/start") && method === "POST") {
        startPosts += 1;
        return Promise.resolve(jsonRes({}));
      }
      if (p.includes("/team")) {
        return Promise.resolve(jsonRes({ detail: "status failed" }, 500));
      }
      return Promise.resolve(jsonRes({ presets: [] }));
    });

    render(
      <MultiHarnessTeamModal
        open
        sessionId="s_team"
        folder="C:/repo"
        tools={[
          { id: "claude", label: "Claude Code", installed: true, signedIn: true, models: [] },
        ] as never}
        activeRun={null}
        onClose={vi.fn()}
      />,
    );

    const startBtn = await screen.findByTestId("multi-team-start");
    await waitFor(() => expect(startBtn).toBeDisabled());
    expect(startPosts).toBe(0);

    const src = readDash("components/buildCode/MultiHarnessTeamModal.tsx");
    expect(src).toMatch(
      /async function handleStart\(\)\s*\{\s*if \((?:actingRef\.current \|\| )?busy \|\| isRunning \|\| statusUnavailable\) return;/,
    );
  });
});
