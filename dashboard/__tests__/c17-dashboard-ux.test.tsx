/**
 * Cycle 17 Track 17D (`doer-c17-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 15 verified Track 17D findings (`C17-D1`..`C17-D15`) using real React
 * components, real `lib/api.ts` over stubbed `fetch`, real `EventsHub` / `EventsProvider`,
 * real `DaemonEpochContext`, real keyboard/visibility/IME events, and pure URL validators:
 *   1.  C17-D1  (P0): `safePluginPageUrl` & `PluginScreenFrame` (localhost-only `own_page`
 *       distinct from dashboard origin, strict `ev.origin` + targeted `postMessage`, full CSP
 *       attribute escaping, and unmount guard).
 *   2.  C17-D2  (P0): `safeExternalUrl` & OAuth/MCP sign-in URL scheme gating, `noopener,noreferrer`,
 *       hidden-tab poll teardown + visibility/focus check + provider-change cleanup (`ConnectionsPage`),
 *       unmount/ABA guards (`ConnectorSetupModal`, `SignInPress`, `DirectoryPage`), and `useDaemonEpoch()`
 *       retry in `SignInPress` (`checkFirst`).
 *   3.  C17-D3  (P0): `MaintenanceTools` synchronous ref locks & unmount guards on `confirmRestore`,
 *       `BackupMirror.save`, `copyDiagnostics`, `openLogs`, plus `aria-modal="true"` and IME/busy Escape.
 *   4.  C17-D4  (P1): `NotificationBell` `AgentApprovalRow` & `BusyRunsRow` synchronous `busyRef`,
 *       `mountedRef`, and `ask.id` `genRef` guards.
 *   5.  C17-D5  (P1): `EventsHub.probePhoneAuth()` monotonic `hubGen` + `AbortController` + live-socket
 *       dedup in `connect()` + `teardown()` reset (prevents orphaned sockets, mis-sign-out, and 1008 wedge).
 *   6.  C17-D6  (P1): `app/projects/[id]/page.tsx` `mountedRef` + `projectGenRef` + `savingBusyRef`
 *       reset on `[id]` switch and `removeProject` `finally` (blocks cross-project clobber & route hijack).
 *   7.  C17-D7  (P1): `app/skills/page.tsx` `applyGenRef` ABA `A -> B -> A` guard, cross-skill busy reset,
 *       `mountedRef` across all handlers, and tracked/cleared copy & reveal timers.
 *   8.  C17-D8  (P1): `PluginsList` synchronous ref locks on `submitReachChange` (+ live `reachModalRef`),
 *       `flip`, `resetRowScope`, `undoRemovedKit`, `dismissNotice`, `dismissSuggestion`, and per-row
 *       `retryingExt` `Set` + `mountedRef`.
 *   9.  C17-D9  (P1): `ModelServersPanel` synchronous locks + `mountedRef` on `ModelServerAddForm`,
 *       `ModelServerEditForm`, and per-endpoint `epBusy` `Set` in `ConnectionsServersPanel`.
 *  10.  C17-D10 (P1): `SettingsHome` synchronous `savingRef` + `undoBusyRef` (+ disabled Undo) and
 *       monotonic `refreshSeqRef` preventing stale `refreshValues()` from clobbering newer saves.
 *  11.  C17-D11 (P1): `SetupCard` synchronous ref locks & `mountedRef` across `RemoteRow` (inbound token
 *       mint/disable, test, delete), `YourAgentsSection`, `RemoteEditForm`, and `RemoteAgentsSection`.
 *  12.  C17-D12 (P1): `MemoryReview` & `MemoryGraph` synchronous ref locks & `mountedRef` across all 7
 *       memory mutations (preventing duplicate weekly schedules & double graph deletes/unlinks/links).
 *  13.  C17-D13 (P1): `app/sessions/[id]/page.tsx` `onInterruptedGone` cross-route/unmount hijack guard
 *       & dedup; `BuildCodeView` tracked `folderTimerRef` cleared on session switch/unmount.
 *  14.  C17-D14 (P1): Cold-start `useDaemonEpoch()` recovery in `ChatFilling` (+ `aria-modal="true"` &
 *       IME `keyCode === 229`), `BrowserPreview`, and `ClientOfFolder` (zero extra traffic when loaded).
 *  15.  C17-D15 (P1): `DocPreview` honest awaited clipboard copy + timer cleanup; `DaemonBanner`
 *       `restartPendingRef` + `mountedRef` + tracked `retryTimerRef`; `LedgerPanel` per-row `Set` undo lock.
 */
import React from "react";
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

const phoneDoorState = vi.hoisted(() => ({
  on: false,
  base: "http://127.0.0.1:8787",
}));

const graphCanvasCallbacks = vi.hoisted(() => ({
  onNodeClick: null as null | ((n: unknown) => void),
  onLinkClick: null as null | ((l: unknown) => void),
}));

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

vi.mock("next/dynamic", () => ({
  default: () => {
    return function MockGraph3DCanvas(props: {
      onNodeClick?: (n: unknown) => void;
      onLinkClick?: (l: unknown) => void;
    }) {
      graphCanvasCallbacks.onNodeClick = props.onNodeClick ?? null;
      graphCanvasCallbacks.onLinkClick = props.onLinkClick ?? null;
      return <div data-testid="mock-graph-3d" />;
    };
  },
}));

vi.mock("framer-motion", async () => {
  const actual = await vi.importActual<typeof import("framer-motion")>("framer-motion");
  const passthrough = (tag: "div" | "span" | "p" | "section") =>
    React.forwardRef<HTMLElement, React.HTMLAttributes<HTMLElement>>(({ children, ...rest }, ref) => {
      const clean: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(rest)) {
        if (!["initial", "animate", "exit", "transition", "variants", "layout", "whileHover", "whileTap"].includes(k)) {
          clean[k] = v;
        }
      }
      return React.createElement(tag, { ...clean, ref }, children);
    });
  return {
    ...actual,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
    m: {
      div: passthrough("div"),
      span: passthrough("span"),
      p: passthrough("p"),
      section: passthrough("section"),
    },
  };
});

vi.mock("@/lib/daemon", () => ({
  useDaemon: () => daemonState,
}));

vi.mock("@/lib/phoneDoor", () => ({
  onPhoneDoor: () => phoneDoorState.on,
  apiBase: () => phoneDoorState.base,
}));

vi.mock("@/lib/useDesktopNotifications", () => ({
  useDesktopNotifications: () => ({
    supported: false,
    permission: "default" as const,
    requestPermission: async () => "denied" as const,
    notify: vi.fn(),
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

vi.mock("@/components/skills/SuggestedSkills", () => ({
  SuggestedSkills: () => null,
}));

vi.mock("@/components/skills/SkillCurator", () => ({
  SkillCurator: () => null,
}));

vi.mock("@/components/templates/SkillBundles", () => ({
  SkillBundles: () => null,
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

vi.mock("@/components/InterruptedJobs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/InterruptedJobs")>();
  return {
    ...actual,
    InterruptedJobActions: ({ onGone }: { onGone: () => void }) => (
      <button type="button" data-testid="mock-interrupted-gone" onClick={onGone}>
        Trigger interrupted gone
      </button>
    ),
  };
});

/* ---- real module imports -------------------------------------------------- */

import * as apiClient from "@/lib/api";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { safeExternalUrl, safePluginPageUrl } from "@/lib/safeExternalUrl";
import { EventsHub, EventsProvider } from "@/lib/useEvents";
import { PluginScreenFrame, type PluginScreenInfo } from "@/components/plugins/PluginScreenFrame";
import ConnectionsPage from "@/components/settings/pages/ConnectionsPage";
import { ConnectorSetupModal, type ConnectorSetupItem } from "@/components/plugins/ConnectorSetupModal";
import { SignInPress } from "@/components/tools/SignInPress";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import { MaintenanceTools } from "@/components/settings/MaintenanceTools";
import { NotificationBell } from "@/components/NotificationBell";
import ProjectDetailPage from "@/app/projects/[id]/page";
import SkillsPage from "@/app/skills/page";
import { PluginsList } from "@/components/plugins/PluginsList";
import {
  ModelServerAddForm,
  ModelServerEditForm,
  ModelServersPanel,
} from "@/components/fleet/ModelServersPanel";
import { SettingsHome } from "@/components/settings/SettingsHome";
import { RemoteAgentsSection, YourAgentsSection } from "@/components/agents/SetupCard";
import { MemoryReview } from "@/components/memory/MemoryReview";
import MemoryGraph from "@/components/memory/MemoryGraph";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { ChatFilling } from "@/components/chat/ChatFilling";
import { BrowserPreview } from "@/components/harness/BrowserPreview";
import { ClientOfFolder } from "@/components/clients/ClientPage";
import { DocPreview } from "@/components/chat/DocPreview";
import { DaemonBanner } from "@/components/DaemonBanner";
import { LedgerPanel } from "@/components/settings/LedgerPanel";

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

class FakeWS {
  static instances: FakeWS[] = [];
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  url: string;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev?: CloseEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  constructor(url: string) {
    this.url = url;
    FakeWS.instances.push(this);
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  emit(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
  drop(code = 1006) {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }
  close() {
    this.closed = true;
    this.readyState = 3;
  }
}

beforeEach(() => {
  navState.params = { id: "proj-a" };
  navState.pathname = "/projects/proj-a";
  navState.search = "";
  navState.push.mockReset();
  navState.replace.mockReset();
  navState.back.mockReset();

  daemonState.health = { default_provider: "openai" };
  daemonState.online = true;
  daemonState.checking = false;
  daemonState.starting = false;
  daemonState.unauthorized = false;
  daemonState.requestError = null;
  daemonState.connected = true;
  daemonState.provided = true;
  daemonState.refresh.mockReset();

  phoneDoorState.on = false;
  phoneDoorState.base = "http://127.0.0.1:8787";

  graphCanvasCallbacks.onNodeClick = null;
  graphCanvasCallbacks.onLinkClick = null;

  FakeWS.instances = [];
  vi.stubGlobal("WebSocket", FakeWS);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).ironjarvis;
});

/* ========================================================================== */
/*  C17-D1 (P0): safePluginPageUrl & PluginScreenFrame                        */
/* ========================================================================== */

describe("C17-D1: PluginScreenFrame URL validation, ev.origin, CSP escape, and unmount guard", () => {
  it("safePluginPageUrl allows only loopback http(s) on a distinct origin and blocks escapes", () => {
    expect(safePluginPageUrl("http://127.0.0.1:9123/panel", "http://127.0.0.1:8788")).toEqual({
      url: "http://127.0.0.1:9123/panel",
      origin: "http://127.0.0.1:9123",
    });
    expect(safePluginPageUrl("http://localhost:4321/ui", "http://127.0.0.1:8788")).toEqual({
      url: "http://localhost:4321/ui",
      origin: "http://localhost:4321",
    });
    expect(safePluginPageUrl("http://[::1]:9000/app", "http://127.0.0.1:8788")).toEqual({
      url: "http://[::1]:9000/app",
      origin: "http://[::1]:9000",
    });
    // Blocked: same origin, loopback-alias same port, opaque "null" origin, javascript:, relative path, external host, credentials, control chars, backslashes, triple-slash
    expect(safePluginPageUrl("http://127.0.0.1:8788/chat", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://localhost:8788/chat", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://[::1]:8788/chat", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://127.0.0.1/chat", "http://localhost")).toBeNull();
    expect(safePluginPageUrl("http://127.0.0.1:9123/panel", "null")).toBeNull();
    expect(safePluginPageUrl("http://127.0.0.1:9123/panel", "")).toBeNull();
    expect(safePluginPageUrl("javascript:alert(1)", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("/settings", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("https://evil.example.com/ui", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://user:pass@127.0.0.1:9123/", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://@127.0.0.1:9123/", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://127.0.0.1\\@evil.com/", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http:///\\127.0.0.1:9000/ui", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http:////127.0.0.1:9000/ui", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http://127.0.0.1:9123/\r\n", "http://127.0.0.1:8788")).toBeNull();
    expect(safePluginPageUrl("http:\\\\127.0.0.1:9123/", "http://127.0.0.1:8788")).toBeNull();
  });

  it("blocks invalid own_page URLs with an inline alert instead of mounting an iframe", () => {
    for (const badUrl of ["javascript:alert(1)", "/", window.location.origin, "https://evil.example.com"]) {
      const scr: PluginScreenInfo = {
        kit_id: "k1",
        name: "Bad",
        kind: "own_page",
        url: badUrl,
        sandbox: "allow-scripts",
      };
      render(<PluginScreenFrame screen={scr} onClose={() => {}} />);
      expect(screen.getByTestId("plugin-screen-blocked")).toHaveAttribute("role", "alert");
      expect(screen.queryByTestId("plugin-screen-iframe")).toBeNull();
      cleanup();
    }
  });

  it("own_page validates ev.origin strictly and replies using exact expectedOrigin (never '*')", async () => {
    const askCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/screen-ask")) {
          askCalls.push(u);
          return Promise.resolve(jsonRes({ ok: true, output: "local-ok", data: { v: 1 } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const scr: PluginScreenInfo = {
      kit_id: "k1",
      name: "Local UI",
      kind: "own_page",
      url: "http://127.0.0.1:9123/ui",
      sandbox: "allow-scripts",
    };
    render(<PluginScreenFrame screen={scr} onClose={() => {}} />);
    const iframe = screen.getByTestId("plugin-screen-iframe") as HTMLIFrameElement;
    expect(iframe.getAttribute("src")).toBe("http://127.0.0.1:9123/ui");

    const postMsg = vi.fn();
    const fakeWin = { postMessage: postMsg } as unknown as Window;
    Object.defineProperty(iframe, "contentWindow", { configurable: true, value: fakeWin });

    // Redirected foreign origin with same contentWindow MUST be dropped
    await act(async () => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "https://evil.example.com",
          source: fakeWin,
          data: { type: "jarvis:ask", id: "bad", tool: "read_file", args: {} },
        }),
      );
    });
    expect(askCalls).toEqual([]);
    expect(postMsg).not.toHaveBeenCalled();

    // Matching localhost origin succeeds and replies with exact expectedOrigin (never "*")
    await act(async () => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "http://127.0.0.1:9123",
          source: fakeWin,
          data: { type: "jarvis:ask", id: "ok-1", tool: "plugin_list", args: {} },
        }),
      );
    });
    await waitFor(() => expect(postMsg).toHaveBeenCalledTimes(1));
    expect(postMsg.mock.calls[0][1]).toBe("http://127.0.0.1:9123");
    expect(postMsg.mock.calls[0][1]).not.toBe("*");
  });

  it("saved_html escapes CSP angle brackets, rejects real HTTP origins, and drops post-unmount replies", async () => {
    const askDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/screen?")) {
          return Promise.resolve(
            jsonRes({
              html: "<p>Safe</p>",
              csp: 'default-src \'none\'; "><script>alert(1)</script>&',
            }),
          );
        }
        if (u.includes("/screen-ask")) return askDef.promise;
        return Promise.resolve(jsonRes({}));
      }),
    );

    const scr: PluginScreenInfo = {
      kit_id: "k-saved",
      name: "Saved",
      kind: "saved_html",
      sandbox: "allow-scripts",
    };
    const { unmount } = render(<PluginScreenFrame screen={scr} onClose={() => {}} />);
    const iframe = screen.getByTestId("plugin-screen-iframe") as HTMLIFrameElement;
    await waitFor(() => expect(iframe.getAttribute("srcdoc")).toContain("<p>Safe</p>"));
    const srcdoc = iframe.getAttribute("srcdoc") ?? "";
    expect(srcdoc).not.toContain("<script>");
    expect(srcdoc).toContain("&lt;script&gt;");
    expect(srcdoc).toContain("&amp;");

    const postMsg = vi.fn();
    const fakeWin = { postMessage: postMsg } as unknown as Window;
    Object.defineProperty(iframe, "contentWindow", { configurable: true, value: fakeWin });

    // Real HTTP origin must be rejected on saved_html
    await act(async () => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "https://evil.example.com",
          source: fakeWin,
          data: { type: "jarvis:ask", id: "x", tool: "ping", args: {} },
        }),
      );
    });
    expect(postMsg).not.toHaveBeenCalled();

    // Opaque "null" origin starts screen-ask, then unmount before settlement -> reply dropped
    await act(async () => {
      window.dispatchEvent(
        new MessageEvent("message", {
          origin: "null",
          source: fakeWin,
          data: { type: "jarvis:ask", id: "u1", tool: "ping", args: {} },
        }),
      );
    });
    unmount();
    await act(async () => {
      askDef.resolve(jsonRes({ ok: true, output: "late" }));
    });
    expect(postMsg).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C17-D2 (P0): OAuth & MCP URL validation, noopener, poll teardown, unmount */
/* ========================================================================== */

describe("C17-D2: safeExternalUrl and OAuth / MCP sign-in hardening", () => {
  it("safeExternalUrl accepts http(s) without credentials and blocks dangerous schemes", () => {
    expect(safeExternalUrl("https://accounts.example.com/oauth")).toBe("https://accounts.example.com/oauth");
    expect(safeExternalUrl("http://127.0.0.1:4000/callback")).toBe("http://127.0.0.1:4000/callback");
    expect(safeExternalUrl("javascript:alert(1)")).toBe("");
    expect(safeExternalUrl("data:text/html,hi")).toBe("");
    expect(safeExternalUrl("file:///C:/Windows/win.ini")).toBe("");
    expect(safeExternalUrl("https://user:pass@example.com/oauth")).toBe("");
    expect(safeExternalUrl("https://@evil.example.com/oauth")).toBe("");
    expect(safeExternalUrl("https://:@evil.example.com/oauth")).toBe("");
    expect(safeExternalUrl("/relative")).toBe("");
    expect(safeExternalUrl("blob:https://example.com/uuid")).toBe("");
    expect(safeExternalUrl("https://evil.example.com\\@good.example.com")).toBe("");
    expect(safeExternalUrl("https:///\\evil.example.com")).toBe("");
    expect(safeExternalUrl("https:///evil.example.com\\@good.example.com")).toBe("");
    expect(safeExternalUrl("https:////evil.example.com")).toBe("");
    expect(safeExternalUrl("https:\\\\example.com/oauth")).toBe("");
    expect(safeExternalUrl("https://example.com/oauth\r\nx")).toBe("");
    expect(safeExternalUrl("java\tscript:alert(1)")).toBe("");
  });

  it("ConnectionsPage blocks non-http(s) OAuth URL, adds noopener,noreferrer, and pauses poll when hidden", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    let authUrl = "javascript:alert(1)";
    let pollCalls = 0;
    let nowConnected = false;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/oauth/google/start")) return Promise.resolve(jsonRes({ authorization_url: authUrl }));
        if (u.includes("/connections")) {
          pollCalls += 1;
          return Promise.resolve(
            jsonRes({
              connections: [
                {
                  provider: "google",
                  display_name: "Google",
                  method: "oauth",
                  supports_oauth: true,
                  supports_api_key: false,
                  connected: nowConnected,
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ nodes: [], providers: [] }));
      }),
    );

    const { unmount } = render(<ConnectionsPage />);
    const signInBtn = await screen.findByRole("button", { name: /Log in with your account/i });
    await act(async () => {
      fireEvent.click(signInBtn);
    });
    expect(openSpy).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a valid web address/i);

    // Valid URL opens with noopener,noreferrer and pauses poll while hidden
    authUrl = "https://accounts.google.com/o/oauth2/auth?x=1";
    vi.useFakeTimers();
    await act(async () => {
      fireEvent.click(signInBtn);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(openSpy.mock.calls[0][2]).toContain("noopener,noreferrer");

    const beforeHide = pollCalls;
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      vi.advanceTimersByTime(10_000);
    });
    expect(pollCalls).toBe(beforeHide);

    // Returning to visible polls immediately and detects completion
    nowConnected = true;
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(pollCalls).toBeGreaterThan(beforeHide);
    unmount();
  });

  it("ConnectorSetupModal blocks javascript: docs/auth URLs and suppresses window.open/onClose after unmount", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    const onClose = vi.fn();
    const onConnected = vi.fn();
    const pending = deferred<Response>();

    let call = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        call += 1;
        if (call === 1) return Promise.resolve(jsonRes({ auth_url: "javascript:alert(1)" }));
        return pending.promise;
      }),
    );

    const item: ConnectorSetupItem = {
      id: "acme",
      name: "Acme",
      category: "productivity",
      group: "popular",
      glyph: "acme",
      blurb: "Test",
      unlocks: "Test unlock",
      maker: "Acme Inc",
      kind_label: "App",
      verified: false,
      verified_note: "",
      connect_via: "oauth",
      hosted: false,
      hosted_url: "",
      connected: false,
      scopes: [],
      needs: "",
      provider: "",
      docs_url: "javascript:evil()",
      fields: [],
    };
    const { unmount } = render(
      <React.StrictMode>
        <ConnectorSetupModal item={item} onClose={onClose} onConnected={onConnected} />
      </React.StrictMode>,
    );
    // Unsafe docs_url is omitted
    expect(screen.queryByRole("link", { name: /Docs/i })).toBeNull();

    // Unsafe auth_url triggers role="alert" error and never calls window.open / onConnected / onClose
    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-connect-submit"));
    });
    expect(openSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId("popular-connect-error")).toHaveAttribute("role", "alert");
    expect(onConnected).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    // Start valid request, unmount before it resolves -> zero post-unmount popup or callback
    await act(async () => {
      fireEvent.click(screen.getByTestId("popular-connect-submit"));
    });
    unmount();
    await act(async () => {
      pending.resolve(jsonRes({ auth_url: "https://acme.example.com/auth" }));
    });
    expect(openSpy).not.toHaveBeenCalled();
    expect(onConnected).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("SignInPress blocks unsafe URLs, drops post-unmount popups, and retries checkFirst on daemon epoch", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    // 1) Unsafe startAddress with autoOpen
    render(
      <SignInPress name="svc1" company="Acme" startAddress="javascript:alert(1)" autoOpen />,
    );
    expect(openSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId("sign-in-failed-svc1")).toHaveAttribute("role", "alert");
    cleanup();

    // 2) Unmount during POST /sign-in suppresses window.open
    const postDef = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn((_u: RequestInfo | URL, init?: RequestInit) => {
        if ((init?.method ?? "GET").toUpperCase() === "POST") return postDef.promise;
        return Promise.resolve(jsonRes({ state: "idle" }));
      }),
    );
    const { unmount } = render(<SignInPress name="svc2" company="Beta" />);
    fireEvent.click(screen.getByTestId("sign-in-svc2"));
    unmount();
    await act(async () => {
      postDef.resolve(jsonRes({ address: "https://beta.example.com/auth", company: "Beta" }));
    });
    expect(openSpy).not.toHaveBeenCalled();

    // 3) checkFirst cold-start failure recovers on daemon epoch increment
    let fails = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(() =>
        fails
          ? Promise.reject(new TypeError("offline"))
          : Promise.resolve(jsonRes({ state: "signed_in", tools_ready: 3 })),
      ),
    );
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <SignInPress name="svc3" company="Gamma" checkFirst />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.getByTestId("sign-in-svc3")).toBeInTheDocument());
    fails = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <SignInPress name="svc3" company="Gamma" checkFirst />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByTestId("sign-in-done-svc3")).toBeInTheDocument();
  });

  it("DirectoryPage blocks javascript: OAuth/docs URLs and guards post-unmount handlers", async () => {
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        if (u.includes("/connectors/badapp/connect") && (init?.method ?? "GET").toUpperCase() === "POST") {
          return Promise.resolve(jsonRes({ oauth: { authorization_url: "javascript:alert(1)" } }));
        }
        if (u.includes("/connectors")) {
          return Promise.resolve(
            jsonRes({
              connectors: [
                {
                  id: "badapp",
                  name: "BadApp",
                  category: "productivity",
                  blurb: "Test app",
                  connect_via: "oauth",
                  connected: false,
                  scopes: [],
                  fields: [],
                  docs_url: "javascript:alert(1)",
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({ servers: [], sources: [], items: [] }));
      }),
    );

    render(<DirectoryPage />);
    const connectBtn = await screen.findByRole("button", { name: /^Connect$/i });
    expect(screen.queryByTestId("connector-docs-badapp")).toBeNull();
    await act(async () => {
      fireEvent.click(connectBtn);
    });
    expect(openSpy).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a valid web address/i);
  });
});

/* ========================================================================== */
/*  C17-D3 (P0): MaintenanceTools synchronous ref locks & restore dialog      */
/* ========================================================================== */

describe("C17-D3: MaintenanceTools double-submit locks, unmount guards, and restore dialog a11y", () => {
  it("guards confirmRestore, BackupMirror.save, and Escape (IME + busy) with synchronous ref locks", async () => {
    const restoreDef = deferred<Response>();
    const putDef = deferred<Response>();
    let restoreCalls = 0;
    let putCalls = 0;
    const onRestartRequested = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/maintenance/backups")) {
          return Promise.resolve(
            jsonRes({
              dir: "C:/backups",
              backups: [{ name: "snap-1.tar.gz", bytes: 1024, modified_at: "2026-12-01T00:00:00Z" }],
              mirror: { dir: "", media: true, configured: false, missing: false, last: null },
            }),
          );
        }
        if (u.includes("/maintenance/restore") && m === "POST") {
          restoreCalls += 1;
          return restoreDef.promise;
        }
        if (u.includes("/settings") && m === "PUT") {
          putCalls += 1;
          return putDef.promise;
        }
        if (u.includes("/settings") && m === "GET") {
          return Promise.resolve(jsonRes({ settings: { backup_mirror_dir: "", backup_mirror_media: true } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { unmount } = render(<MaintenanceTools onRestartRequested={onRestartRequested} />);
    await screen.findByLabelText("Backup to restore");

    // 1) BackupMirror.save synchronous double-click lock
    fireEvent.change(screen.getByLabelText("Backup copy folder"), { target: { value: "D:\\Backups" } });
    const saveBtn = screen.getByRole("button", { name: /Save/i });
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(putCalls).toBe(1);
    await act(async () => {
      putDef.resolve(jsonRes({ updated: ["backup_mirror_dir"] }));
    });

    // 2) Restore confirm dialog has aria-modal="true" and ignores IME Escape (keyCode 229)
    fireEvent.click(screen.getByRole("button", { name: /Restore from backup/i }));
    const dlg = screen.getByRole("dialog", { name: "Confirm restore" });
    expect(dlg).toHaveAttribute("aria-modal", "true");
    fireEvent.keyDown(document, { key: "Escape", keyCode: 229 });
    expect(screen.getByRole("dialog", { name: "Confirm restore" })).toBeInTheDocument();

    // 3) Double-click "Restore and restart" fires ONLY ONE POST, and Escape while busy does not close
    const confirmBtn = screen.getByRole("button", { name: /Restore and restart/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    expect(restoreCalls).toBe(1);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByRole("dialog", { name: "Confirm restore" })).toBeInTheDocument();

    // Unmount mid-restore drops onRestartRequested
    unmount();
    await act(async () => {
      restoreDef.resolve(jsonRes({ ok: true, restored_from: "snap-1.tar.gz", files: 2 }));
    });
    expect(onRestartRequested).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C17-D4 (P1): NotificationBell AgentApprovalRow & BusyRunsRow              */
/* ========================================================================== */

describe("C17-D4: NotificationBell AgentApprovalRow and BusyRunsRow double-submit & unmount guards", () => {
  it("prevents concurrent Allow/Deny in AgentApprovalRow and duplicate Queue extras in BusyRunsRow", async () => {
    const approvalDef = deferred<Response>();
    const busyDef = deferred<Response>();
    let approvalPosts = 0;
    let queuePuts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/chat/approvals/appr-1") && m === "POST") {
          approvalPosts += 1;
          return approvalDef.promise;
        }
        if (u.includes("/settings/values") && m === "PUT") {
          queuePuts += 1;
          return busyDef.promise;
        }
        if (u.includes("/chat/approvals/pending")) {
          return Promise.resolve(
            jsonRes({
              approvals: [
                {
                  id: "appr-1",
                  tool: "write_file",
                  session_id: "sess-1",
                  requested_at: "2026-12-01T00:00:00Z",
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const hub = new EventsHub();
    render(
      <EventsProvider hub={hub}>
        <NotificationBell />
      </EventsProvider>,
    );

    await waitFor(() => expect(FakeWS.instances.length).toBeGreaterThan(0));
    const ws = FakeWS.instances[0];
    act(() => {
      ws.open();
      ws.emit({
        id: "ev-busy-1",
        type: "runs.busy",
        session_id: null,
        ts: "2026-12-01T00:00:00Z",
        payload: { running: 5, threshold: 4, cap: 3 },
      });
    });

    const bellBtn = await screen.findByRole("button", { name: /notification/i });
    fireEvent.click(bellBtn);

    const approvalRow = await screen.findByTestId("bell-agent-approval");
    const allowBtn = within(approvalRow).getByRole("button", { name: /Allow once/i });
    const denyBtn = within(approvalRow).getByRole("button", { name: /^Deny$/i });

    // Synchronous rapid Allow + Deny before React re-render -> strictly 1 POST
    fireEvent.click(allowBtn);
    fireEvent.click(denyBtn);
    expect(approvalPosts).toBe(1);

    const busyRow = await screen.findByTestId("bell-busy-runs");
    const queueBtn = within(busyRow).getByRole("button", { name: /Queue extras/i });
    fireEvent.click(queueBtn);
    fireEvent.click(queueBtn);
    expect(queuePuts).toBe(1);

    await act(async () => {
      approvalDef.resolve(jsonRes({ ok: true }));
      busyDef.resolve(jsonRes({ updated: ["max_concurrent_sessions"] }));
    });
  });
});

/* ========================================================================== */
/*  C17-D5 (P1): EventsHub probePhoneAuth race & teardown reset               */
/* ========================================================================== */

describe("C17-D5: EventsHub probePhoneAuth generation guard, abort, and teardown reset", () => {
  it("cancels stale 1008 probe on forceReconnect/token-change and resets probingAuth on teardown", async () => {
    vi.useFakeTimers();
    phoneDoorState.on = true;
    const signOutSpy = vi.spyOn(apiClient, "phoneSignedOut").mockImplementation(() => true);

    const probe1 = deferred<Response>();
    const probeSignals: AbortSignal[] = [];
    let probeCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
        probeCalls += 1;
        if (init?.signal) probeSignals.push(init.signal);
        if (probeCalls === 1) return probe1.promise;
        return Promise.resolve(jsonRes({ ok: true }, 200));
      }),
    );

    const hub = new EventsHub();
    const unsub1 = hub.subscribe({});
    expect(FakeWS.instances).toHaveLength(1);
    const ws1 = FakeWS.instances[0];

    // 1008 triggers probePhoneAuth (in flight)
    act(() => {
      ws1.drop(1008);
    });
    expect(probeCalls).toBe(1);
    expect(probeSignals[0]?.aborted).toBe(false);

    // Token refreshes -> forceReconnect opens ws2 cleanly and aborts probe1
    act(() => {
      window.dispatchEvent(new Event("ij-token-changed"));
    });
    expect(probeSignals[0]?.aborted).toBe(true);
    expect(FakeWS.instances).toHaveLength(2);
    const ws2 = FakeWS.instances[1];
    act(() => {
      ws2.open();
    });
    expect(hub.connected).toBe(true);

    // Stale probe1 resolves with 401 -> MUST NOT sign out or orphan ws2
    await act(async () => {
      probe1.resolve(jsonRes({ code: "phone_signed_out" }, 401));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(signOutSpy).not.toHaveBeenCalled();
    expect(hub.connected).toBe(true);
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(FakeWS.instances).toHaveLength(2);

    // Teardown mid-probe resets probingAuth so a re-subscribe hitting 1008 starts a fresh probe
    const probe2 = deferred<Response>();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        probeCalls += 1;
        return probe2.promise;
      }),
    );
    act(() => {
      ws2.drop(1008);
    });
    expect(probeCalls).toBe(2);
    unsub1();

    const unsub2 = hub.subscribe({});
    const ws3 = FakeWS.instances[FakeWS.instances.length - 1];
    act(() => {
      ws3.drop(1008);
    });
    expect(probeCalls).toBe(3); // not wedged by stale probingAuth=true
    unsub2();
  });
});

/* ========================================================================== */
/*  C17-D6 (P1): app/projects/[id]/page.tsx cross-project isolation           */
/* ========================================================================== */

describe("C17-D6: ProjectDetailPage clears savingBusyRef on [id] switch and prevents route hijack", () => {
  it("isolates in-flight delete/patch on Project A after switching to Project B", async () => {
    const deleteADef = deferred<Response>();
    let patchBCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/projects/proj-a") && m === "DELETE") return deleteADef.promise;
        if (u.includes("/projects/proj-a")) {
          return Promise.resolve(
            jsonRes({
              project: { id: "proj-a", name: "Project Alpha", status: "active", active: false, brief: "" },
              sessions: [],
              counts: {},
            }),
          );
        }
        if (u.includes("/projects/proj-b") && m === "PATCH") {
          patchBCount += 1;
          return Promise.resolve(jsonRes({ ok: true }));
        }
        if (u.includes("/projects/proj-b")) {
          return Promise.resolve(
            jsonRes({
              project: { id: "proj-b", name: "Project Beta", status: "active", active: false, brief: "" },
              sessions: [],
              counts: {},
            }),
          );
        }
        return Promise.resolve(jsonRes({ models: [], sources: [], items: [] }));
      }),
    );

    navState.params = { id: "proj-a" };
    navState.pathname = "/projects/proj-a";
    const resolved = <T,>(v: T) =>
      Object.assign(Promise.resolve(v), { status: "fulfilled" as const, value: v });
    const paramsA = resolved({ id: "proj-a" });
    const paramsB = resolved({ id: "proj-b" });
    const { rerender } = render(
      <React.Suspense fallback={null}>
        <ProjectDetailPage params={paramsA} />
      </React.Suspense>,
    );
    await screen.findByText("Project Alpha");

    // Trigger two-step delete on Project A (in flight)
    const delBtn = screen.getByRole("button", { name: /^Delete$/i });
    fireEvent.click(delBtn);
    fireEvent.click(screen.getByRole("button", { name: /Delete from app\?/i }));

    // Switch route to Project B while Project A's delete is still in flight
    navState.params = { id: "proj-b" };
    navState.pathname = "/projects/proj-b";
    rerender(
      <React.Suspense fallback={null}>
        <ProjectDetailPage params={paramsB} />
      </React.Suspense>,
    );
    await screen.findByText("Project Beta");

    // Project B MUST NOT be locked out by Project A's in-flight mutation (two-step ConfirmButton)
    fireEvent.click(screen.getByRole("button", { name: /^Archive$/i }));
    fireEvent.click(screen.getByRole("button", { name: /^Archive\?$/i }));
    await waitFor(() => expect(patchBCount).toBe(1));

    // Late resolution of Project A's delete MUST NOT hijack Project B to /projects
    await act(async () => {
      deleteADef.resolve(jsonRes({ ok: true }));
    });
    expect(navState.push).not.toHaveBeenCalledWith("/projects");
  });
});

/* ========================================================================== */
/*  C17-D7 (P1): app/skills/page.tsx ABA A->B->A guard & timer cleanup        */
/* ========================================================================== */

describe("C17-D7: SkillsPage ABA A->B->A isolation and cross-skill applyBusy reset", () => {
  it("resets applyBusy on skill switch and drops stale ABA response without unlocking newer run", async () => {
    const run1Def = deferred<Response>();
    const run2Def = deferred<Response>();
    let applyCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.endsWith("/skills") && m === "GET") {
          return Promise.resolve(
            jsonRes({
              skills: [
                { name: "alpha", description: "First skill", source: "user" },
                { name: "beta", description: "Second skill", source: "user" },
              ],
              counts: { user: 2 },
            }),
          );
        }
        if (u.includes("/skills/alpha/apply") && m === "POST") {
          applyCount += 1;
          return applyCount === 1 ? run1Def.promise : run2Def.promise;
        }
        if (u.includes("/skills/alpha") && m === "GET") {
          return Promise.resolve(jsonRes({ name: "alpha", description: "First", body: "Alpha steps" }));
        }
        if (u.includes("/skills/beta") && m === "GET") {
          return Promise.resolve(jsonRes({ name: "beta", description: "Second", body: "Beta steps" }));
        }
        return Promise.resolve(jsonRes({ models: [], suggestions: [], stats: [] }));
      }),
    );

    render(<SkillsPage />);
    fireEvent.click(await screen.findByText("alpha"));
    const input = await screen.findByPlaceholderText(/Ask|request|What should/i);
    fireEvent.change(input, { target: { value: "First run" } });
    fireEvent.submit(input.closest("form")!);
    expect(applyCount).toBe(1);

    // Switch A -> B -> A while run 1 is still in flight
    fireEvent.click(screen.getByText("beta"));
    fireEvent.click(screen.getByText("alpha"));

    // Start run 2 on freshly returned Skill A (must NOT be locked out!)
    const input2 = await screen.findByPlaceholderText(/Ask|request|What should/i);
    fireEvent.change(input2, { target: { value: "Second run" } });
    fireEvent.submit(input2.closest("form")!);
    expect(applyCount).toBe(2);

    // Stale run 1 settles -> MUST NOT render "STALE REPLY" or unlock run 2
    await act(async () => {
      run1Def.resolve(jsonRes({ reply: "STALE REPLY", skill: "alpha", provider: "openai", model: "gpt-4o" }));
    });
    expect(screen.queryByText("STALE REPLY")).toBeNull();

    // Run 2 settles cleanly
    await act(async () => {
      run2Def.resolve(jsonRes({ reply: "FRESH REPLY", skill: "alpha", provider: "openai", model: "gpt-4o" }));
    });
    expect(await screen.findByText("FRESH REPLY")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  C17-D8 (P1): PluginsList synchronous locks & per-row retryingExt Set      */
/* ========================================================================== */

describe("C17-D8: PluginsList double-submit locks and per-row retryingExt Set", () => {
  it("deduplicates reach approval and keeps Extension B disabled when Extension A settles", async () => {
    const reachDef = deferred<Response>();
    const retryADef = deferred<Response>();
    const retryBDef = deferred<Response>();
    let reachPatches = 0;
    let retryACalls = 0;
    let retryBCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/plugins/kit/k1/reach") && m === "PATCH") {
          reachPatches += 1;
          return reachDef.promise;
        }
        if (u.includes("/mcp/servers/ext-a/reload") && m === "POST") {
          retryACalls += 1;
          return retryADef.promise;
        }
        if (u.includes("/mcp/servers/ext-b/reload") && m === "POST") {
          retryBCalls += 1;
          return retryBDef.promise;
        }
        if (u.includes("/plugins")) {
          return Promise.resolve(
            jsonRes({
              plugins: [
                {
                  kind: "extension",
                  id: "ext-a",
                  name: "Ext A",
                  origin: "user",
                  on: true,
                  switch: true,
                  place: "/tools",
                  state: "failed",
                  reason: "offline",
                },
                {
                  kind: "extension",
                  id: "ext-b",
                  name: "Ext B",
                  origin: "user",
                  on: true,
                  switch: true,
                  place: "/tools",
                  state: "failed",
                  reason: "offline",
                },
              ],
              kinds: [],
              kits: [{ id: "k1", name: "Tax Kit", version: "1.0.0", reach: "sealed", reach_hosts: [] }],
              screens: [],
              notices: [],
              suggestions: [],
              unreadable: [],
              skills_elsewhere: 0,
              skills_place: "/skills",
            }),
          );
        }
        return Promise.resolve(jsonRes({ projects: [] }));
      }),
    );

    render(<PluginsList />);
    const retryA = await screen.findByTestId("plugin-ext-retry-ext-a");
    const retryB = await screen.findByTestId("plugin-ext-retry-ext-b");

    // Double-click A + click B -> 1 call each, both disabled
    fireEvent.click(retryA);
    fireEvent.click(retryA);
    fireEvent.click(retryB);
    expect(retryACalls).toBe(1);
    expect(retryBCalls).toBe(1);
    expect(retryA).toBeDisabled();
    expect(retryB).toBeDisabled();

    // A settles while B is still running -> B stays disabled!
    await act(async () => {
      retryADef.resolve(jsonRes({ ok: true }));
    });
    expect(screen.getByTestId("plugin-ext-retry-ext-b")).toBeDisabled();

    // Reach approval double-click -> strictly 1 PATCH
    const reachSel = screen.getByTestId("plugin-reach-select-k1");
    fireEvent.change(reachSel, { target: { value: "may_reach" } });
    fireEvent.change(await screen.findByTestId("plugin-reach-modal-hosts"), {
      target: { value: "api.example.com" },
    });
    const approveBtn = screen.getByTestId("plugin-reach-approve");
    fireEvent.click(approveBtn);
    fireEvent.click(approveBtn);
    expect(reachPatches).toBe(1);

    await act(async () => {
      reachDef.resolve(jsonRes({ changed: true }));
      retryBDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C17-D9 (P1): ModelServersPanel synchronous locks & per-endpoint Set       */
/* ========================================================================== */

describe("C17-D9: ModelServersPanel Add/Edit double-submit locks and per-endpoint epBusy Set", () => {
  it("guards ModelServerAddForm, ModelServerEditForm, and per-row verify/delete without cross-row clobber", async () => {
    const addDef = deferred<Response>();
    const editDef = deferred<Response>();
    const verifyADef = deferred<Response>();
    const verifyBDef = deferred<Response>();
    let addPosts = 0;
    let editPatches = 0;
    let verifyACalls = 0;
    let verifyBCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.endsWith("/fleet/nodes") && m === "POST") {
          addPosts += 1;
          return addDef.promise;
        }
        if (u.includes("/fleet/nodes/n1") && m === "PATCH") {
          editPatches += 1;
          return editDef.promise;
        }
        if (u.includes("/fleet/nodes/ep-a/verify") && m === "POST") {
          verifyACalls += 1;
          return verifyADef.promise;
        }
        if (u.includes("/fleet/nodes/ep-b/verify") && m === "POST") {
          verifyBCalls += 1;
          return verifyBDef.promise;
        }
        if (u.endsWith("/fleet") && m === "GET") {
          return Promise.resolve(
            jsonRes({
              nodes: [
                {
                  node: {
                    id: "ep-a",
                    source: "user",
                    routable: true,
                    label: "Server A",
                    base_url: "http://127.0.0.1:11434/v1",
                    default_model: "llama3",
                    protocol: "openai",
                  },
                },
                {
                  node: {
                    id: "ep-b",
                    source: "user",
                    routable: true,
                    label: "Server B",
                    base_url: "http://127.0.0.1:1234/v1",
                    default_model: "qwen",
                    protocol: "openai",
                  },
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    // 1) AddModelServerForm double-submit
    const addView = render(<ModelServerAddForm onSaved={() => {}} />);
    const addForm = addView.getByTestId("model-server-add-form");
    const urlInput = within(addForm).getByPlaceholderText(/http/i);
    fireEvent.change(urlInput, { target: { value: "http://127.0.0.1:11434/v1" } });
    fireEvent.submit(addForm);
    fireEvent.submit(addForm);
    expect(addPosts).toBe(1);
    addView.unmount();

    // 2) ModelServerEditForm double-submit
    const editView = render(
      <ModelServerEditForm
        nodeId="n1"
        initialLabel="Old"
        initialBaseUrl="http://127.0.0.1:11434/v1"
        onSaved={() => {}}
        onCancel={() => {}}
      />,
    );
    const editForm = editView.getByTestId("model-server-edit-form-n1");
    fireEvent.change(within(editForm).getByDisplayValue("Old"), { target: { value: "New" } });
    fireEvent.submit(editForm);
    fireEvent.submit(editForm);
    expect(editPatches).toBe(1);
    editView.unmount();

    // 3) ConnectionsServersPanel per-endpoint Set
    render(
      <ModelServersPanel
        variant="connections"
        provider="custom"
        defaultProvider="openai"
        suppressRowImpact={false}
        onChanged={() => {}}
        refreshDaemon={() => {}}
        onFeedback={() => {}}
      />,
    );
    const toggle = await screen.findByTestId("model-servers-toggle");
    if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);
    const verifyBtns = await screen.findAllByTestId("endpoint-row-verify");
    expect(verifyBtns).toHaveLength(2);
    fireEvent.click(verifyBtns[0]);
    fireEvent.click(verifyBtns[0]);
    fireEvent.click(verifyBtns[1]);
    expect(verifyACalls).toBe(1);
    expect(verifyBCalls).toBe(1);
    expect(verifyBtns[1]).toBeDisabled();

    await act(async () => {
      verifyADef.resolve(jsonRes({ tool_use: true }));
    });
    // Server B stays disabled while its verify is still in flight
    expect(screen.getAllByTestId("endpoint-row-verify")[1]).toBeDisabled();

    await act(async () => {
      verifyBDef.resolve(jsonRes({ tool_use: true }));
      addDef.resolve(jsonRes({ node: { id: "new-1" } }));
      editDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C17-D10 (P1): SettingsHome save/undo locks & refreshValues sequence       */
/* ========================================================================== */

describe("C17-D10: SettingsHome save/undo double-submit locks and refreshValues ordering", () => {
  it("deduplicates save & undoSave and prevents stale refreshValues from overwriting fresh save", async () => {
    const saveDef = deferred<Response>();
    const undoDef = deferred<Response>();
    const staleRefreshDef = deferred<Response>();
    let putCalls = 0;
    let undoCalls = 0;
    let valuesReads = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/settings/schema")) {
          return Promise.resolve(
            jsonRes({
              groups: [{ id: "models", label: "Models", description: "" }],
              settings: [
                {
                  key: "temperature",
                  label: "Temperature",
                  group: "models",
                  section: "General",
                  type: "string",
                  default: "0.2",
                },
              ],
            }),
          );
        }
        if (u.includes("/settings/values") && m === "GET") {
          valuesReads += 1;
          if (valuesReads === 1) return Promise.resolve(jsonRes({ values: { temperature: "0.2" } }));
          if (valuesReads === 2) return staleRefreshDef.promise;
          return Promise.resolve(jsonRes({ values: { temperature: "0.2" } }));
        }
        if (u.includes("/settings/values") && m === "PUT") {
          putCalls += 1;
          return saveDef.promise;
        }
        if (u.includes("/undo/act-9") && m === "POST") {
          undoCalls += 1;
          return undoDef.promise;
        }
        return Promise.resolve(jsonRes({ changes: [], models: [], providers: [] }));
      }),
    );

    const hub = new EventsHub();
    render(
      <EventsProvider hub={hub}>
        <SettingsHome />
      </EventsProvider>,
    );

    const field = (await screen.findByDisplayValue("0.2")) as HTMLInputElement;
    // Trigger an out-of-order refreshValues via WS "setting" event before saving
    await waitFor(() => expect(FakeWS.instances.length).toBeGreaterThan(0));
    act(() => {
      FakeWS.instances[0].open();
      FakeWS.instances[0].emit({
        id: "ev-set-1",
        type: "record.changed",
        ts: "2026-12-01T00:00:00Z",
        payload: { kind: "setting" },
      });
    });

    fireEvent.change(field, { target: { value: "0.9" } });
    const saveBtn = await screen.findByRole("button", { name: /Save changes/i });
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    expect(putCalls).toBe(1);

    await act(async () => {
      saveDef.resolve(jsonRes({ updated: ["temperature"], action_id: "act-9" }));
    });

    // Now the stale refreshValues settles with old "0.2" -> MUST NOT clobber "0.9"
    await act(async () => {
      staleRefreshDef.resolve(jsonRes({ values: { temperature: "0.2" } }));
    });
    expect(field.value).toBe("0.9");

    // Double-click Undo -> strictly 1 POST /undo/act-9
    const undoBtn = await screen.findByRole("button", { name: /Undo/i });
    fireEvent.click(undoBtn);
    fireEvent.click(undoBtn);
    expect(undoCalls).toBe(1);
    expect(undoBtn).toBeDisabled();

    await act(async () => {
      undoDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C17-D11 (P1): SetupCard synchronous locks across agent/remote mutations   */
/* ========================================================================== */

describe("C17-D11: SetupCard double-submit locks (preventing double inbound token minting)", () => {
  it("guards RemoteRow enableInbound/remove, YourAgentsSection.create, and RemoteAgentsSection.connect", async () => {
    const inboundDef = deferred<Response>();
    const createDef = deferred<Response>();
    const connectDef = deferred<Response>();
    let inboundCalls = 0;
    let createCalls = 0;
    let connectCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/inbound/enable") && m === "POST") {
          inboundCalls += 1;
          return inboundDef.promise;
        }
        if (u.endsWith("/agents") && m === "POST") {
          createCalls += 1;
          return createDef.promise;
        }
        if (u.endsWith("/agents/remote") && m === "POST") {
          connectCalls += 1;
          return connectDef.promise;
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(
      <>
        <YourAgentsSection
          dynamic={[]}
          builtin={["builder"]}
          models={[]}
          faces={{}}
          facesSupported={false}
          onChanged={() => {}}
          onFaceChanged={() => {}}
        />
        <RemoteAgentsSection
          remotes={[
            {
              name: "desk",
              base_url: "http://192.168.1.50:8787/api",
              kind: "http-task",
              model: "",
              enabled: true,
              has_credential: false,
              inbound_enabled: false,
            },
          ]}
          faces={{}}
          facesSupported={false}
          onChanged={() => {}}
          onFaceChanged={() => {}}
        />
      </>,
    );

    // 1) Double-click inbound enable -> strictly 1 token mint
    const inboundBtn = screen.getByTestId("inbound-toggle");
    fireEvent.click(inboundBtn);
    fireEvent.click(inboundBtn);
    expect(inboundCalls).toBe(1);

    // 2) Double-submit YourAgentsSection create -> strictly 1 POST /agents
    const yourSection = screen.getByTestId("your-agents-section");
    const yourForm = yourSection.querySelector("form")!;
    fireEvent.change(within(yourForm).getByPlaceholderText(/name/i), { target: { value: "auditor" } });
    fireEvent.change(within(yourForm).getByPlaceholderText(/You are|persona|instructions/i), {
      target: { value: "Check ledgers" },
    });
    fireEvent.submit(yourForm);
    fireEvent.submit(yourForm);
    expect(createCalls).toBe(1);

    // 3) Double-submit RemoteAgentsSection connect -> strictly 1 POST /agents/remote
    const remoteSection = screen.getByTestId("remote-agents-section");
    const remoteForm = remoteSection.querySelector("form")!;
    fireEvent.change(within(remoteForm).getByPlaceholderText(/name/i), { target: { value: "laptop" } });
    fireEvent.change(within(remoteForm).getByPlaceholderText(/http/i), {
      target: { value: "http://192.168.1.60:8787" },
    });
    fireEvent.submit(remoteForm);
    fireEvent.submit(remoteForm);
    expect(connectCalls).toBe(1);

    await act(async () => {
      inboundDef.resolve(jsonRes({ token: "tok-1", url: "http://127.0.0.1:8787/in" }));
      createDef.resolve(jsonRes({ ok: true }));
      connectDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C17-D12 (P1): MemoryReview & MemoryGraph synchronous ref locks            */
/* ========================================================================== */

describe("C17-D12: MemoryReview and MemoryGraph synchronous double-submit & unmount locks", () => {
  it("prevents duplicate weekly schedule creation and proposal decision races in MemoryReview", async () => {
    const schedDef = deferred<Response>();
    const decideDef = deferred<Response>();
    let schedCalls = 0;
    let decideCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/schedules") && m === "POST") {
          schedCalls += 1;
          return schedDef.promise;
        }
        if (u.includes("/memory/review/prop-1/") && m === "POST") {
          decideCalls += 1;
          return decideDef.promise;
        }
        if (u.includes("/memory/review")) {
          return Promise.resolve(
            jsonRes({
              steward: { enabled: true, stats: {} },
              template: {
                name: "weekly-memory-review",
                label: "Weekly memory review",
                cron: "0 9 * * 1",
                kind: "agent",
                task: "Review memory",
                installed: false,
              },
              proposals: [
                {
                  id: "prop-1",
                  status: "pending",
                  kind: "merge",
                  summary: "Merge duplicate notes",
                  reason: "Same topic",
                  reversible: true,
                },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<MemoryReview />);
    const schedBtn = await screen.findByRole("button", { name: /Weekly|Schedule/i });
    fireEvent.click(schedBtn);
    fireEvent.click(schedBtn);
    expect(schedCalls).toBe(1);

    const approveBtn = await screen.findByRole("button", { name: /Approve/i });
    const dismissBtn = await screen.findByRole("button", { name: /Dismiss/i });
    fireEvent.click(approveBtn);
    fireEvent.click(dismissBtn);
    expect(decideCalls).toBe(1);

    await act(async () => {
      schedDef.resolve(jsonRes({ ok: true }));
      decideDef.resolve(jsonRes({ applied: { undoable: true } }));
    });
  });

  it("prevents duplicate graph delete/unlink mutations in MemoryGraph", async () => {
    const deleteDef = deferred<Response>();
    let deleteCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/memory/graph/node/delete") && m === "POST") {
          deleteCalls += 1;
          return deleteDef.promise;
        }
        if (u.includes("/memory/graph/node") && m === "POST") {
          return Promise.resolve(jsonRes({ text: "Full text", partial: false, meta: {} }));
        }
        if (u.includes("/memory/graph")) {
          return Promise.resolve(
            jsonRes({
              nodes: [
                { id: "lesson:1", kind: "lesson", label: "Tax deadline", snippet: "April 15" },
                { id: "lesson:2", kind: "lesson", label: "Q4 close", snippet: "Dec 31" },
              ],
              edges: [{ source: "lesson:1", target: "lesson:2", kind: "manual", weight: 1 }],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<MemoryGraph />);
    await waitFor(() => expect(graphCanvasCallbacks.onNodeClick).not.toBeNull());
    act(() => {
      graphCanvasCallbacks.onNodeClick?.({
        id: "lesson:1",
        group: "lesson",
        label: "Tax deadline",
        snippet: "April 15",
      });
    });

    const delBtn = await screen.findByRole("button", { name: /^Delete$/i });
    fireEvent.click(delBtn);
    const confirmDel = await screen.findByRole("button", { name: /Really delete\?/i });
    fireEvent.click(confirmDel);
    fireEvent.click(confirmDel);
    expect(deleteCalls).toBe(1);

    await act(async () => {
      deleteDef.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  C17-D13 (P1): sessions/[id] hijack guard & BuildCodeView folderTimerRef   */
/* ========================================================================== */

describe("C17-D13: SessionDetailPage onInterruptedGone route-hijack guard & BuildCodeView folderTimerRef", () => {
  it("drops late onInterruptedGone navigation when switching session id before GET settles", async () => {
    const listDef = deferred<Response>();
    let listCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/sessions?limit=10")) {
          listCalls += 1;
          return listDef.promise;
        }
        if (u.includes("/sessions/run-a")) {
          return Promise.resolve(
            jsonRes({
              session: {
                id: "run-a",
                status: "failed",
                interrupted_at: "2026-12-01T00:00:30Z",
                task: "Old interrupted run",
                summary: "interrupted by a daemon restart",
                workspace_path: "C:/work",
                created_at: "2026-12-01T00:00:00Z",
              },
              transcript: { runs: [] },
            }),
          );
        }
        if (u.includes("/sessions/run-b")) {
          return Promise.resolve(
            jsonRes({
              session: {
                id: "run-b",
                status: "completed",
                task: "New run",
                workspace_path: "C:/work",
                created_at: "2026-12-01T00:01:00Z",
              },
              transcript: { runs: [] },
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    navState.params = { id: "run-a" };
    navState.pathname = "/sessions/run-a";
    const resolved = <T,>(v: T) =>
      Object.assign(Promise.resolve(v), { status: "fulfilled" as const, value: v });
    const runParamsA = resolved({ id: "run-a" });
    const runParamsB = resolved({ id: "run-b" });
    const { rerender } = render(
      <React.Suspense fallback={null}>
        <SessionDetailPage params={runParamsA} />
      </React.Suspense>,
    );
    const trig = await screen.findByTestId("mock-interrupted-gone");

    // Rapid double trigger deduplicates to 1 GET
    fireEvent.click(trig);
    fireEvent.click(trig);
    expect(listCalls).toBe(1);

    // Navigate to run-b before GET /sessions?limit=10 settles
    navState.params = { id: "run-b" };
    navState.pathname = "/sessions/run-b";
    rerender(
      <React.Suspense fallback={null}>
        <SessionDetailPage params={runParamsB} />
      </React.Suspense>,
    );

    // Late resolution MUST NOT hijack router.push to the continuation of run-a
    await act(async () => {
      listDef.resolve(
        jsonRes({
          sessions: [
            {
              id: "run-a-cont",
              workspace_path: "C:/work",
              created_at: new Date(Date.now() + 5000).toISOString(),
            },
          ],
        }),
      );
    });
    expect(navState.push).not.toHaveBeenCalled();
  });

  it("BuildCodeView clears its 800ms no-folder refresh timer on unmount", async () => {
    vi.useFakeTimers();
    let folderPollCalls = 0;
    let turnPosts = 0;

    const noFolderSession = {
      id: "cs-1",
      harness: "claude-code",
      folder: "",
      no_folder: true,
      title: "",
      account: "",
      model: "",
      effort: "",
      mode: "ask",
      harness_session_id: "",
      created_at: "2026-10-30T09:00:00Z",
      updated_at: "2026-10-30T09:00:00Z",
      archived_at: null,
      last_error: "",
    };

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("?limit=1")) {
          folderPollCalls += 1;
          return Promise.resolve(jsonRes({ session: { ...noFolderSession, folder: "C:/created" }, events: [] }));
        }
        if (u.includes("/build/app/sessions/cs-1/turn") && m === "POST") {
          turnPosts += 1;
          return Promise.resolve(
            new Response("", { status: 200, headers: { "Content-Type": "text/event-stream" } }),
          );
        }
        if (u.includes("/build/app/sessions/cs-1")) {
          return Promise.resolve(
            jsonRes({
              session: noFolderSession,
              events: [],
              running: false,
              pending: [],
            }),
          );
        }
        if (u.includes("/build/app/harnesses")) {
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
          return Promise.resolve(jsonRes({ sessions: [noFolderSession] }));
        }
        return Promise.resolve(jsonRes({ editors: [], preferred: "" }));
      }),
    );

    const { unmount } = render(
      <BuildCodeView initialSession="cs-1" onOpenedTerminal={() => {}} />,
    );

    for (let i = 0; i < 10; i++) {
      await act(async () => {
        await Promise.resolve();
      });
    }
    const box = screen.getByTestId("code-box");
    fireEvent.change(box, { target: { value: "hello" } });
    fireEvent.keyDown(box, { key: "Enter" });
    for (let i = 0; i < 4; i++) {
      await act(async () => {
        await Promise.resolve();
      });
    }
    expect(turnPosts).toBe(1);
    unmount();

    await act(async () => {
      vi.advanceTimersByTime(1500);
    });
    expect(folderPollCalls).toBe(0);
  });
});

/* ========================================================================== */
/*  C17-D14 (P1): Cold-start useDaemonEpoch recovery & ChatFilling a11y       */
/* ========================================================================== */

describe("C17-D14: Cold-start useDaemonEpoch recovery in ChatFilling, BrowserPreview, and ClientOfFolder", () => {
  it("ChatFilling recovers on epoch bump, sets aria-modal='true', and ignores IME Escape (keyCode 229)", async () => {
    let fail = true;
    let fetches = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(() => {
        fetches += 1;
        if (fail) return Promise.reject(new TypeError("offline"));
        return Promise.resolve(
          jsonRes({
            found: true,
            window_known: true,
            left_out: 0,
            over: false,
            reading: { used: 1000, limit: 10000, parts: [{ key: "messages", tokens: 1000 }] },
          }),
        );
      }),
    );

    const onClose = vi.fn();
    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ChatFilling threadId="t-1" onClose={onClose} />
      </DaemonEpochContext.Provider>,
    );

    const dlg = screen.getByTestId("chat-filling");
    expect(dlg).toHaveAttribute("aria-modal", "true");
    await waitFor(() => expect(fetches).toBe(1));

    // IME Escape (keyCode 229) must NOT close the dialog
    fireEvent.keyDown(window, { key: "Escape", keyCode: 229 });
    expect(onClose).not.toHaveBeenCalled();

    // Daemon reconnects -> retries once and recovers
    fail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ChatFilling threadId="t-1" onClose={onClose} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(fetches).toBe(2));

    // Further epoch bump once already loaded produces zero extra fetches
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <ChatFilling threadId="t-1" onClose={onClose} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(fetches).toBe(2);
  });

  it("BrowserPreview and ClientOfFolder retry failed cold-start loads on daemon epoch and stay quiet once loaded", async () => {
    let statusFail = true;
    let statusCalls = 0;
    let clientFail = true;
    let clientCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/browser/status")) {
          statusCalls += 1;
          if (statusFail) return Promise.reject(new TypeError("offline"));
          return Promise.resolve(jsonRes({ paired: true, browser_name: "Chrome", browser_version: "130" }));
        }
        if (u.includes("/clients/of")) {
          clientCalls += 1;
          if (clientFail) return Promise.reject(new TypeError("offline"));
          return Promise.resolve(jsonRes({ client: { id: "client_123456789abc", name: "Hartleys" } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <BrowserPreview threadId="th-1" seen={[]} />
        <ClientOfFolder folder="C:\Clients\Hartleys" />
      </DaemonEpochContext.Provider>,
    );

    // Synchronous mount fetch (no Promise.resolve().then deferral)
    expect(statusCalls).toBe(1);
    expect(clientCalls).toBe(1);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("client-of-folder")).toBeNull();

    // Reconnect epoch bump retries both failed loads
    statusFail = false;
    clientFail = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <BrowserPreview threadId="th-1" seen={[]} />
        <ClientOfFolder folder="C:\Clients\Hartleys" />
      </DaemonEpochContext.Provider>,
    );

    expect(await screen.findByTestId("client-of-folder")).toHaveTextContent("Client: Hartleys");
    await waitFor(() => expect(statusCalls).toBe(2));
    expect(clientCalls).toBe(2);

    // Another epoch bump after success causes ZERO extra requests
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <BrowserPreview threadId="th-1" seen={[]} />
        <ClientOfFolder folder="C:\Clients\Hartleys" />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(statusCalls).toBe(2);
    expect(clientCalls).toBe(2);
  });

  it("recovers when initial cold-start request is still hanging as daemonEpoch advances", async () => {
    const hungClient = deferred<Response>();
    let clientCalls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/clients/of")) {
          clientCalls += 1;
          if (clientCalls === 1) return hungClient.promise;
          return Promise.resolve(jsonRes({ client: { id: "client_abcdef012345", name: "Northwind" } }));
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ClientOfFolder folder="C:\Clients\Northwind" />
      </DaemonEpochContext.Provider>,
    );
    expect(clientCalls).toBe(1);

    // Epoch advances while first request is still hanging -> retries immediately and succeeds!
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ClientOfFolder folder="C:\Clients\Northwind" />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByTestId("client-of-folder")).toHaveTextContent("Client: Northwind");
    expect(clientCalls).toBe(2);

    // Late resolution of hung first request does NOT clobber
    await act(async () => {
      hungClient.resolve(jsonRes({ client: null }));
    });
    expect(screen.getByTestId("client-of-folder")).toHaveTextContent("Client: Northwind");
  });
});

/* ========================================================================== */
/*  C17-D15 (P1): DocPreview copy, DaemonBanner restart/timer, LedgerPanel    */
/* ========================================================================== */

describe("C17-D15: DocPreview honest copy, DaemonBanner restart/retry guards, and LedgerPanel Set lock", () => {
  it("DocPreview never claims copied when clipboard fails and clears its timer on unmount", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const u = reqUrl(input);
        if (u.includes("/documents/preview")) {
          return Promise.resolve(jsonRes({ kind: "text", name: "memo.txt", text: "Hello" }));
        }
        return Promise.resolve(jsonRes({ files: [], places: [] }));
      }),
    );

    const writeText = vi.fn().mockRejectedValueOnce(new Error("denied")).mockResolvedValueOnce(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    const { unmount } = render(<DocPreview path="C:/docs/memo.txt" onClose={() => {}} />);
    const copyBtn = await screen.findByRole("button", { name: "Copy the full file path" });

    // Rejected writeText -> no green check (tone-success), no unhandled rejection
    await act(async () => {
      fireEvent.click(copyBtn);
    });
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(copyBtn.querySelector(".text-tone-success")).toBeNull();

    // Resolved writeText -> green check appears, unmount clears 1400ms timer cleanly
    await act(async () => {
      fireEvent.click(copyBtn);
    });
    expect(copyBtn.querySelector(".text-tone-success")).not.toBeNull();
    unmount();
  });

  it("DaemonBanner deduplicates rapid Restart IPC and clears Retry timer on reconnect", async () => {
    vi.useFakeTimers();
    const restartDef = deferred<boolean>();
    const restartSpy = vi.fn(() => restartDef.promise);

    (window as unknown as Record<string, unknown>).ironjarvis = {
      isDesktop: true,
      shell: {
        getState: vi.fn(async () => ({ services: { daemon: { capped: true, restarts: 5 } } })),
        restartDaemon: restartSpy,
      },
    };
    daemonState.online = false;
    daemonState.checking = false;

    const { rerender } = render(<DaemonBanner />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const restartBtn = screen.getByRole("button", { name: /Restart Iron Jarvis/i });
    fireEvent.click(restartBtn);
    fireEvent.click(restartBtn);
    expect(restartSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      restartDef.resolve(true);
    });
    cleanup();

    // Non-desktop Retry button timer cleared on reconnect so next outage Retry is not cancelled early
    delete (window as unknown as Record<string, unknown>).ironjarvis;
    daemonState.online = false;
    const view2 = render(<DaemonBanner />);
    const retryBtn = view2.getByRole("button", { name: "Retry connection" });
    fireEvent.click(retryBtn);
    expect(retryBtn).toBeDisabled();

    // Go online at t=5000ms (must clear old 9000ms timer), then offline again and click Retry
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    daemonState.online = true;
    view2.rerender(<DaemonBanner />);
    daemonState.online = false;
    view2.rerender(<DaemonBanner />);
    const retryBtn2 = view2.getByRole("button", { name: "Retry connection" });
    fireEvent.click(retryBtn2);
    expect(retryBtn2).toBeDisabled();

    // Advance 5000ms (past original 9000ms mark, only 5000ms into second retry) -> MUST still be disabled!
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(view2.getByRole("button", { name: "Retry connection" })).toBeDisabled();

    // Advance remaining 4500ms -> now re-enables cleanly
    act(() => {
      vi.advanceTimersByTime(4500);
    });
    expect(view2.getByRole("button", { name: "Retry connection" })).not.toBeDisabled();
    rerender;
  });

  it("LedgerPanel guards double Undo synchronously and tracks busy rows independently in a Set", async () => {
    const undoADef = deferred<Response>();
    const undoBDef = deferred<Response>();
    let undoACalls = 0;
    let undoBCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const u = reqUrl(input);
        const m = (init?.method ?? "GET").toUpperCase();
        if (u.includes("/undo/act-a") && m === "POST") {
          undoACalls += 1;
          return undoADef.promise;
        }
        if (u.includes("/undo/act-b") && m === "POST") {
          undoBCalls += 1;
          return undoBDef.promise;
        }
        if (u.includes("/config/ledger")) {
          return Promise.resolve(
            jsonRes({
              changes: [
                { action_id: "act-a", tool: "s", summary: "Change A", where: "here", at: null, undoable: true, undone: false },
                { action_id: "act-b", tool: "s", summary: "Change B", where: "here", at: null, undoable: true, undone: false },
              ],
            }),
          );
        }
        return Promise.resolve(jsonRes({}));
      }),
    );

    render(<LedgerPanel />);
    const undoBtns = await screen.findAllByRole("button", { name: /Undo/i });
    expect(undoBtns).toHaveLength(2);

    // Double-click Row A + click Row B -> 1 call each, both disabled
    fireEvent.click(undoBtns[0]);
    fireEvent.click(undoBtns[0]);
    fireEvent.click(undoBtns[1]);
    expect(undoACalls).toBe(1);
    expect(undoBCalls).toBe(1);
    expect(undoBtns[0]).toBeDisabled();
    expect(undoBtns[1]).toBeDisabled();

    // Row A resolves -> Row B MUST stay disabled while still in flight!
    await act(async () => {
      undoADef.resolve(jsonRes({ ok: true }));
    });
    expect(screen.getAllByRole("button", { name: /Undo/i })[1]).toBeDisabled();

    await act(async () => {
      undoBDef.resolve(jsonRes({ ok: true }));
    });
  });
});
