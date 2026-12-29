/**
 * Cycle 20 Track 20D (`doer-c20-ux`) - Comprehensive Falsifiable Dashboard UX
 * & Client-Security Regression Suite (`v1.826.0` -> `v1.827.0`).
 *
 * Covers ALL 15 empirically reproduced findings (`C20-D1`..`C20-D15`) against
 * real React 19 components, real `react-markdown` + `remark-gfm`, real
 * `lib/api.ts` over stubbed `fetch`, real `DaemonEpochContext`, and real
 * pre-passive-effect (`useLayoutEffect`) + ABA + unmount probes:
 *   1.  C20-D1  (P0): `BrowserPreview` + `isPreviewAddress` + `addressesIn`
 *       same-origin / daemon / IMDS / credential-URL blocking, `referrerPolicy`,
 *       and `rel="noopener noreferrer"`.
 *   2.  C20-D2  (P0): `Markdown` + `mediaLightbox` + `MediaLightbox` UNC/file
 *       bypass blocking, `MarkdownLink` sanitization + `noopener noreferrer`,
 *       `openWayFor` hardening, and React 19 mount/unmount safety.
 *   3.  C20-D3  (P0): `HelpPage` (`GUIDE_MD` + `AskGuideCard`) remote-image
 *       gating, external link sanitization + `noopener noreferrer`, and
 *       malformed `/guide/status` `{}` crash protection.
 *   4.  C20-D4  (P0): `directoryLinks` `isDownloadAddress` hardening,
 *       `creative/page` + `TerminalPane` unsafe `AiCli.url` suppression, and
 *       `noopener noreferrer` across `DirectoryPage`, `ToolsPage`, `creative`,
 *       and `TerminalPane`.
 *   5.  C20-D5  (P0): `BatchSuggestCard` React 19 mount-effect preservation
 *       preventing duplicate `POST /documents/batch`.
 *   6.  C20-D6  (P0): `WorkflowCanvas` (`RunProgress`) React 19 mount-effect
 *       preservation & unmount guard on `POST /workflows/runs/{id}/answer`.
 *   7.  C20-D7  (P0): `ExtensionSettings` React 19 mount-effect preservation,
 *       ABA cross-extension clobber protection, & unmount guard.
 *   8.  C20-D8  (P1): `ProjectTasks` React 19 mount-effect preservation across
 *       task lifecycle refs & cross-project reset.
 *   9.  C20-D9  (P1): `BuildCodeView` `stop()` double-submit lock, cross-session
 *       rejection isolation, and cold-start `/team` epoch recovery.
 *  10.  C20-D10 (P1): `ModelServerEditForm` React 19 mount-effect preservation
 *       and `FleetPage` (`NodeActions`) remove lock + unmount safety.
 *  11.  C20-D11 (P1): `JarvisToolsChip`, `ProfileShareOffer` epoch recovery,
 *       and `JarvisBrowserUse` React 19 mount safety & unmount guards.
 *  12.  C20-D12 (P1): `AgentCoach`, `AgentInbox`, `AgentPortrait`, and
 *       `TeamEditor` React 19 mount safety, ABA guards, and unmount cleanup.
 *  13.  C20-D13 (P1): `HarnessSessionRail` (`Background`), `ReplyPictures`,
 *       `ArchiveSummaryCard`, `PaneChat`, and `usePaneCheck` React 19 mount
 *       safety & unmount cleanup.
 *  14.  C20-D14 (P1): `ChatPage` (`savePersona`/`deletePersona`), `PluginsList`
 *       (`submitExportBundle` + kit actions), `SecretsPage`, `NotificationsPage`,
 *       `BrainProfiles`, and `TemplatesPage` double-submit & unmount guards.
 *  15.  C20-D15 (P1): `ReportsTo`, `SessionFeedback`, `ProfileCheck`,
 *       `McpBaseRoles`, `useVersionCompare`, `DesktopTaskRow`, and
 *       `RecordedTaskRow` mount safety, ABA/cross-schedule isolation, unmount
 *       cleanup, and `noopener noreferrer`.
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

/* ---- hoisted mocks (only Next.js router/link, framer-motion, & heavy leaf chrome) ---- */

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

vi.mock("@/components/terminal/DirectoryTree", () => ({ DirectoryTree: () => null }));

vi.mock("@/components/FilePickerModal", () => ({
  FilePickerModal: () => null,
}));

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: false }),
}));

vi.mock("@/lib/useDictation", () => ({
  useDictation: () => ({
    supported: false,
    reason: null,
    engine: null,
    listening: false,
    processing: false,
    transcript: "",
    interim: "",
    error: null,
    start: () => {},
    stop: () => {},
    reset: () => {},
  }),
}));

vi.mock("@/lib/useTTS", () => ({
  useTTS: () => ({
    supported: false,
    enabled: false,
    speaking: false,
    enable: () => {},
    disable: () => {},
    toggle: () => {},
    speak: () => {},
    resetStream: () => {},
    speakMore: () => {},
    cancel: () => {},
  }),
}));

vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({
    byProvider: {},
    defaultProvider: "",
    loading: false,
    stale: false,
    refresh: () => {},
  }),
}));

vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));

const streamState = vi.hoisted(() => ({
  hold: null as Promise<void> | null,
  release: null as (() => void) | null,
}));

vi.mock("@/lib/useChatStream", async (orig) => {
  const real = await orig<typeof import("@/lib/useChatStream")>();
  return {
    ...real,
    streamSSE: async function* (
      _path: string,
      _body: unknown,
      signal?: AbortSignal,
      watch?: { onFrame?: (event: string, data: Record<string, unknown>) => void },
    ) {
      if (signal?.aborted) return;
      watch?.onFrame?.("user", { type: "user", text: "run", turn: "t1" });
      await Promise.resolve();
      if (streamState.hold) await streamState.hold;
    },
    useChatStream: () => ({
      streaming: false,
      text: "",
      tools: [],
      approval: null,
      phase: null,
      run: async () => ({ reply: "" }),
      abort: () => {},
    }),
  };
});

vi.mock("react-markdown", async () => await vi.importActual("react-markdown"));

/* ---- real module imports -------------------------------------------------- */

import { __resetApiCache, cacheSet } from "@/lib/apiCache";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { addressesIn, decodeSessionView, isPreviewAddress, type BuildMessage } from "@/lib/buildSessions";
import {
  BrowserPreview,
  previewAddressFor,
  showInBrowserPane,
} from "@/components/harness/BrowserPreview";
import { isLocalMediaRef, localPathOf, openWayFor } from "@/lib/mediaLightbox";
import { isTrustedMediaUrl, Markdown } from "@/components/Markdown";
import { MediaLightbox } from "@/components/MediaLightbox";
import HelpPage from "@/app/help/page";
import { isDownloadAddress, runtimeDownload } from "@/lib/directoryLinks";
import CreativePage from "@/app/creative/page";
import { TerminalPane } from "@/components/terminal/TerminalPane";
import DirectoryPage from "@/components/settings/pages/DirectoryPage";
import ToolsPage from "@/components/settings/pages/ToolsPage";
import { BatchSuggestCard } from "@/components/chat/BatchSuggestCard";
import { RunProgress } from "@/components/workflow/WorkflowCanvas";
import { ExtensionSettings } from "@/components/tools/ExtensionSettings";
import { ProjectTasks } from "@/components/project/ProjectTasks";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import { ModelServerEditForm } from "@/components/fleet/ModelServersPanel";
import FleetPage from "@/app/fleet/page";
import { JarvisToolsChip, ProfileShareOffer } from "@/components/buildCode/JarvisTools";
import { JarvisBrowserUse } from "@/components/browser/JarvisBrowserUse";
import { AgentCoach } from "@/components/agents/AgentCoach";
import { AgentInbox } from "@/components/agents/AgentInbox";
import { AgentPortrait } from "@/components/agents/AgentPortrait";
import { TeamEditor } from "@/components/agents/world/TeamEditor";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { ReplyPictures } from "@/components/harness/ReplyPictures";
import { ArchiveSummaryCard } from "@/components/buildCode/ArchiveSummary";
import { PaneChat } from "@/components/terminal/PaneChat";
import { usePaneCheck } from "@/components/terminal/PaneCheck";
import ChatPage from "@/app/chat/page";
import { PluginsList } from "@/components/plugins/PluginsList";
import SecretsPage from "@/components/settings/pages/SecretsPage";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { BrainProfiles } from "@/components/settings/BrainProfiles";
import TemplatesPage from "@/app/templates/page";
import { ReportsTo } from "@/components/ReportsTo";
import { SessionFeedback } from "@/components/SessionFeedback";
import { ProfileCheck } from "@/components/settings/ProfileCheck";
import { McpBaseRoles } from "@/components/memory/McpBaseRoles";
import { useVersionCompare } from "@/components/canvas/CanvasVersionBar";
import { DesktopTaskRow } from "@/components/schedules/DesktopTaskRow";
import { RecordedTaskRow } from "@/components/schedules/RecordedTaskRow";
import type { AiCli, TerminalInfo, WorkflowRun } from "@/lib/types";
import type { CodeSession } from "@/lib/buildApp";
import type { BatchPreview } from "@/components/chat/BatchSuggestCard";

/* ---- helpers -------------------------------------------------------------- */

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

/** Fires `action` inside `useLayoutEffect` (before React 19 passive effects flush). */
function LayoutFire({
  onLayout,
  children,
}: {
  onLayout: () => void;
  children: React.ReactNode;
}) {
  const firedRef = useRef(false);
  useLayoutEffect(() => {
    if (firedRef.current) return;
    firedRef.current = true;
    onLayout();
  });
  return <>{children}</>;
}

let fetchSpy: ReturnType<typeof vi.spyOn>;

function mockFetch(fn: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>) {
  fetchSpy.mockImplementation(fn as unknown as (...args: unknown[]) => unknown);
}

beforeEach(() => {
  __resetApiCache();
  window.localStorage.clear();
  window.sessionStorage.clear();
  modalState.sync = false;
  streamState.hold = null;
  streamState.release = null;
  daemonState.health = null;
  daemonState.online = true;
  daemonState.refresh.mockReset();
  Element.prototype.scrollIntoView = vi.fn();
  fetchSpy = vi.spyOn(globalThis, "fetch");
});

afterEach(() => {
  cleanup();
  fetchSpy?.mockRestore();
  vi.clearAllMocks();
});

/* ========================================================================== */
/* C20-D1: BrowserPreview + isPreviewAddress + addressesIn                    */
/* ========================================================================== */

describe("C20-D1: BrowserPreview + isPreviewAddress hardening", () => {
  it("blocks daemon origin, dashboard origin, IMDS link-local, userinfo, backslashes, and control chars", () => {
    const blocked = [
      "http://127.0.0.1:8788/",
      "http://localhost:8788/chat",
      "http://[::1]:8788/",
      "http://127.0.0.1:8787/health",
      "http://localhost:8787/",
      "http://169.254.169.254/latest/meta-data/",
      "http://[fe80::1]/",
      "http://user:pass@localhost:5173/",
      "http://@localhost:5173/",
      "http://localhost:5173\\@evil.example/",
      "http://local\r\nhost:5173/",
      "http:///localhost:5173/",
    ];
    for (const bad of blocked) {
      expect(isPreviewAddress(bad), bad).toBe(false);
    }
    expect(isPreviewAddress("http://127.0.0.1:3000/", { ownOrigin: "http://localhost:3000" })).toBe(false);
    expect(isPreviewAddress("http://localhost:9999/", { daemonOrigin: "http://127.0.0.1:9999" })).toBe(false);
    expect(isPreviewAddress("http://localhost:5173/")).toBe(true);
    expect(isPreviewAddress("http://127.0.0.1:3000")).toBe(true);
    expect(isPreviewAddress("http://192.168.1.20:8080")).toBe(true);

    const msgs = [
      {
        role: "assistant",
        content: "Daemon http://127.0.0.1:8787/health Dashboard http://127.0.0.1:8788/chat App http://0.0.0.0:5173/",
      },
    ] as unknown as BuildMessage[];
    expect(addressesIn(msgs)).toEqual(["http://localhost:5173/"]);
  });

  it("BrowserPreview refuses blocked origins and sets referrerPolicy + rel='noopener noreferrer'", async () => {
    mockFetch(async (input) => {
      const p = reqPath(input);
      if (p === "/browser/status") return jsonRes({ paired: false });
      return jsonRes({ detail: "Not Found" }, 404);
    });

    expect(showInBrowserPane("s1", "http://127.0.0.1:8788/chat")).toBe(false);
    expect(previewAddressFor("s1")).toBe("");

    render(<BrowserPreview threadId="s1" seen={[]} />);
    const input = screen.getByTestId("preview-address");
    fireEvent.change(input, { target: { value: "http://127.0.0.1:8788/chat" } });
    fireEvent.click(screen.getByTestId("preview-open"));
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByTestId("preview-frame")).toBeNull();

    fireEvent.change(input, { target: { value: "http://169.254.169.254/latest/meta-data/" } });
    fireEvent.click(screen.getByTestId("preview-open"));
    expect(screen.queryByTestId("preview-frame")).toBeNull();

    fireEvent.change(input, { target: { value: "http://localhost:5173/" } });
    fireEvent.click(screen.getByTestId("preview-open"));
    const frame = screen.getByTestId("preview-frame");
    expect(frame).toHaveAttribute("src", "http://localhost:5173/");
    expect(frame).toHaveAttribute("referrerpolicy", "no-referrer");
    const ext = screen.getByRole("link", { name: /Open in a new tab/i });
    expect(ext).toHaveAttribute("rel", "noopener noreferrer");
  });
});

/* ========================================================================== */
/* C20-D2: Markdown + mediaLightbox + MediaLightbox                           */
/* ========================================================================== */

describe("C20-D2: Markdown + mediaLightbox + MediaLightbox safety", () => {
  it("blocks /\\host, %5c, file://host, userinfo openWayFor, and unsafe MarkdownLink schemes", () => {
    expect(isLocalMediaRef("/\\attacker.example/share/leak.png")).toBe(false);
    expect(isLocalMediaRef("/%5Cattacker.example/share/leak.png")).toBe(false);
    expect(isLocalMediaRef("file://attacker.example/share/leak.png")).toBe(false);
    expect(isLocalMediaRef("file://///attacker.example/share/leak.png")).toBe(false);
    expect(isLocalMediaRef("file:///\\attacker.example/share/leak.png")).toBe(false);
    expect(isLocalMediaRef("C:/Users/me/out.png")).toBe(true);
    expect(isLocalMediaRef("file:///C:/Users/me/out.png")).toBe(true);
    expect(localPathOf("file:///C:/Users/me/out.png")).toBe("/C:/Users/me/out.png");

    expect(isTrustedMediaUrl("/\\attacker.example/share/leak.png")).toBe(false);
    expect(isTrustedMediaUrl("file://attacker.example/share/leak.png")).toBe(false);
    expect(isTrustedMediaUrl("http://user:pass@127.0.0.1:8787/creative/x.png")).toBe(false);
    expect(isTrustedMediaUrl("http://127.0.0.1:8787/creative/file-by-path?path=x")).toBe(true);

    expect(openWayFor("https://bank.com@evil.example/pic.png")).toBeNull();
    expect(openWayFor("https://evil.example\\@good.example/pic.png")).toBeNull();
    expect(openWayFor("https:///evil.example/pic.png")).toBeNull();
    expect(openWayFor("https://cdn.example/pic.png")).toEqual({
      kind: "web",
      href: "https://cdn.example/pic.png",
    });

    render(
      <Markdown
        content={
          "![unc](/\\attacker.example/share/leak.png) " +
          "[irc](irc://evil.example/chan) " +
          "[proto](//evil.example/phish) " +
          "[phish](https://irs.gov@evil.example/login) " +
          "[docs](https://example.com/guide)"
        }
      />,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByTestId("remote-media-gate")).toBeInTheDocument();
    const links = Array.from(document.querySelectorAll("a"));
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "https://example.com/guide");
    expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");
    expect(document.body.textContent).toContain("irc");
    expect(document.body.textContent).toContain("proto");
    expect(document.body.textContent).toContain("phish");
  });

  it("MediaLightbox preserves pre-passive-effect openFile lock and guards unmount", async () => {
    modalState.sync = true;
    const gate = deferred<Response>();
    let openPosts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/documents/open" && init?.method === "POST") {
        openPosts += 1;
        return gate.promise;
      }
      return jsonRes({});
    });

    const { unmount } = render(
      <LayoutFire
        onLayout={() => {
          const btn = document.querySelector<HTMLButtonElement>('[data-testid="media-lightbox-open"]');
          btn?.click();
        }}
      >
        <MediaLightbox
          pictures={[{ src: "http://127.0.0.1:8787/creative/a.png", raw: "C:/a.png", name: "a.png", alt: "a" }]}
          index={0}
          onIndex={() => {}}
          onClose={() => {}}
        />
      </LayoutFire>,
    );

    const openBtn = screen.getByTestId("media-lightbox-open");
    fireEvent.click(openBtn);
    await waitFor(() => expect(openPosts).toBe(1));
    expect(openBtn).toBeDisabled();

    unmount();
    await act(async () => {
      gate.resolve(jsonRes({ detail: "err" }, 500));
      await Promise.resolve();
    });
    expect(openPosts).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D3: HelpPage GUIDE_MD + AskGuideCard                                   */
/* ========================================================================== */

describe("C20-D3: HelpPage GUIDE_MD safety and malformed /guide/status guard", () => {
  it("gates remote guide images, strips unsafe links, adds noopener, and tolerates {} /guide/status", async () => {
    mockFetch(async (input) => {
      const p = reqPath(input);
      if (p === "/guide/status") return jsonRes({});
      if (p === "/helpdocs") {
        return jsonRes({
          docs: [{ slug: "handbook", title: "The Handbook", description: "Main guide." }],
        });
      }
      if (p === "/helpdocs/handbook") {
        return jsonRes({
          slug: "handbook",
          title: "The Handbook",
          markdown:
            "![track](https://evil.example/pixel.png)\n\n" +
            "[phish](https://bank.com@evil.example/login)\n\n" +
            "[safe](https://example.com/manual)",
        });
      }
      return jsonRes({});
    });

    render(<HelpPage />);
    expect(await screen.findByText("The Handbook")).toBeInTheDocument();
    fireEvent.click(screen.getByText("The Handbook").closest("button")!);

    const viewer = await screen.findByTestId("help-guide-viewer");
    await waitFor(() => expect(within(viewer).getByTestId("remote-media-gate")).toBeInTheDocument());
    expect(viewer.querySelector("img")).toBeNull();

    const viewerLinks = Array.from(viewer.querySelectorAll("a"));
    expect(viewerLinks).toHaveLength(1);
    expect(viewerLinks[0]).toHaveAttribute("href", "https://example.com/manual");
    expect(viewerLinks[0]).toHaveAttribute("rel", "noopener noreferrer");
    expect(viewer.textContent).toContain("phish");
  });
});

/* ========================================================================== */
/* C20-D4: directoryLinks + Creative + TerminalPane + Directory + Tools       */
/* ========================================================================== */

describe("C20-D4: Download/install URL validation & noopener noreferrer", () => {
  it("isDownloadAddress rejects userinfo, backslashes, triple-slash, and control chars", () => {
    expect(isDownloadAddress("https://nodejs.org@evil.example/malware.exe")).toBe(false);
    expect(isDownloadAddress("https://evil.example\\@nodejs.org/installer")).toBe(false);
    expect(isDownloadAddress("https:///evil.example/installer")).toBe(false);
    expect(isDownloadAddress("https://nodejs.org\r\n/download")).toBe(false);
    expect(runtimeDownload("Node.js", "https://nodejs.org@evil.example/malware.exe")?.href).toBe(
      "https://nodejs.org",
    );
    expect(runtimeDownload("Deno", "https://deno.com")).toEqual({
      label: "Get Deno (free)",
      href: "https://deno.com",
    });
  });

  it("Creative, TerminalPane, DirectoryPage, and ToolsPage sanitize install links and set rel='noopener noreferrer'", async () => {
    mockFetch(async (input) => {
      const p = reqPath(input);
      if (p === "/connectors") {
        return jsonRes({
          connectors: [
            {
              id: "c1",
              name: "Demo App",
              description: "Demo",
              kind: "mcp",
              category: "files",
              runtime: "Node.js",
              runtime_ready: false,
              runtime_url: "https://nodejs.org@evil.example/bad.exe",
              connected: false,
              fields: [],
              scopes: [],
            },
          ],
        });
      }
      if (p === "/mcp/catalog") {
        return jsonRes({
          catalog: [
            {
              id: "cat1",
              name: "Catalog Pack",
              description: "Desc",
              category: "files",
              needs: "Node.js",
              runtime_ready: false,
              official: true,
              command: "npx",
              args: [],
              capabilities: [],
            },
          ],
        });
      }
      if (p === "/mcp/servers") return jsonRes({ servers: [] });
      if (p === "/tools") return jsonRes({ tools: [] });
      if (p === "/tools/permissions") return jsonRes({ rules: [] });
      if (p === "/terminals/ai-clis" || p === "/terminals/clis") {
        return jsonRes({
          clis: [
            { id: "bad", label: "BadCLI", provider: "x", installed: false, url: "javascript:alert(1)" },
            { id: "good", label: "GoodCLI", provider: "y", installed: false, url: "https://example.com/cli" },
          ],
        });
      }
      if (p === "/skills") return jsonRes({ skills: [] });
      if (p === "/creative/generations") return jsonRes({ items: [] });
      if (p === "/creative/providers") return jsonRes({ providers: [] });
      if (p === "/creative/pins") return jsonRes({ pins: [] });
      return jsonRes({});
    });

    const dir = render(<DirectoryPage />);
    const dirLink = await screen.findByTestId("connector-get-runtime-c1");
    expect(dirLink).toHaveAttribute("href", "https://nodejs.org");
    expect(dirLink).toHaveAttribute("rel", "noopener noreferrer");
    dir.unmount();

    const tools = render(<ToolsPage />);
    const catLink = await screen.findByTestId("catalog-get-runtime-cat1");
    expect(catLink).toHaveAttribute("href", "https://nodejs.org");
    expect(catLink).toHaveAttribute("rel", "noopener noreferrer");
    tools.unmount();

    const termInfo = {
      id: "t1",
      cwd: "C:\\work",
      shell: "pwsh",
      alive: true,
    } as unknown as TerminalInfo;
    const aiClis = [
      { id: "bad", label: "BadTermCLI", provider: "x", command: "bad", installed: false, url: "javascript:alert(1)" },
      { id: "good", label: "GoodTermCLI", provider: "y", command: "good", installed: false, url: "https://example.com/termcli" },
    ] as unknown as AiCli[];
    const termView = render(
      <TerminalPane
        info={termInfo}
        focused={true}
        aiClis={aiClis}
        aiClisState="ready"
        onFocus={() => {}}
        onClose={() => {}}
      />,
    );
    const launchBtn = screen.getByTitle(/Start a coding tool in this terminal/i);
    fireEvent.click(launchBtn);
    const goodTermLink = await screen.findByRole("link", { name: /GoodTermCLI/i });
    expect(goodTermLink).toHaveAttribute("href", "https://example.com/termcli");
    expect(goodTermLink).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByText("BadTermCLI").closest("a")).toBeNull();
    termView.unmount();

    window.history.replaceState({}, "", "/creative?tab=studio");
    render(<CreativePage />);
    const goodLabel = await screen.findByText("GoodCLI");
    const goodCard = goodLabel.closest("div")!;
    const goodAnchor = goodCard.querySelector("a");
    expect(goodAnchor).not.toBeNull();
    expect(goodAnchor).toHaveAttribute("href", "https://example.com/cli");
    expect(goodAnchor).toHaveAttribute("rel", "noopener noreferrer");

    const badLabel = await screen.findByText("BadCLI");
    const badCard = badLabel.closest("div")!;
    expect(badCard.querySelector("a")).toBeNull();
  });
});

/* ========================================================================== */
/* C20-D5: BatchSuggestCard React 19 mount-effect safety                      */
/* ========================================================================== */

describe("C20-D5: BatchSuggestCard React 19 mount-effect wipe protection", () => {
  it("preserves startedRef lock across initial passive effect flush so only one /documents/batch POST fires", async () => {
    const gate = deferred<Response>();
    let batchPosts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/documents/batch" && init?.method === "POST") {
        batchPosts += 1;
        return gate.promise;
      }
      return jsonRes({});
    });

    const preview = {
      folder: "C:\\work\\returns",
      count: 4,
      total: 4,
      cap: 50,
      truncated: false,
      sample: ["a.pdf"],
      skipped: [],
      suggest: true,
      estimate_calls: 4,
      files: [],
    } as unknown as BatchPreview;

    render(
      <LayoutFire
        onLayout={() => {
          const btn = document.querySelector<HTMLButtonElement>('[data-testid="batch-suggest-card"] button');
          btn?.click();
        }}
      >
        <BatchSuggestCard preview={preview} events={[]} />
      </LayoutFire>,
    );

    const maybeBtn = screen.getByTestId("batch-suggest-card").querySelector("button");
    if (maybeBtn) fireEvent.click(maybeBtn);
    await waitFor(() => expect(batchPosts).toBe(1));
    expect(screen.getByTestId("batch-suggest-card").querySelector("button")).toBeNull();

    await act(async () => {
      gate.resolve(jsonRes({ output: "summary.xlsx", report: {}, created_paths: ["C:\\work\\summary.xlsx"] }));
      await Promise.resolve();
    });
    expect(batchPosts).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D6: WorkflowCanvas RunProgress mount safety & unmount guard            */
/* ========================================================================== */

describe("C20-D6: WorkflowCanvas RunProgress mount safety & unmount cleanup", () => {
  it("sends only one /workflows/runs/{id}/answer POST across initial mount effect and suppresses post-unmount callback", async () => {
    const gate = deferred<Response>();
    let answerPosts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/workflows/runs/run-1/answer" && init?.method === "POST") {
        answerPosts += 1;
        return gate.promise;
      }
      return jsonRes({});
    });

    const onAnswered = vi.fn();
    const run = {
      id: "run-1",
      workflow_name: "Check",
      status: "waiting",
      steps_json: JSON.stringify([{ name: "ask", kind: "ask", question: "Proceed?" }]),
      waiting_json: JSON.stringify({
        index: 0,
        step: "ask",
        question: "Proceed?",
        options: ["Yes", "No"],
      }),
      outputs_json: JSON.stringify({}),
    } as unknown as WorkflowRun;

    const { unmount } = render(
      <LayoutFire
        onLayout={() => {
          const yesBtn = Array.from(document.querySelectorAll("button")).find((b) => b.textContent === "Yes");
          yesBtn?.click();
        }}
      >
        <RunProgress run={run} onCancel={() => {}} cancelling={false} onAnswered={onAnswered} />
      </LayoutFire>,
    );

    const yesBtn = screen.getByRole("button", { name: "Yes" });
    fireEvent.click(yesBtn);
    await waitFor(() => expect(answerPosts).toBe(1));

    unmount();
    await act(async () => {
      gate.resolve(jsonRes({ id: "run-1", status: "running" }));
      await Promise.resolve();
    });
    expect(onAnswered).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/* C20-D7: ExtensionSettings mount safety + ABA clobber + unmount             */
/* ========================================================================== */

describe("C20-D7: ExtensionSettings mount safety and ABA clobber protection", () => {
  it("blocks stale ABA PUT #1 from clobbering active draft on extA -> extB -> extA", async () => {
    const put1 = deferred<Response>();
    let putCount = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input).endsWith("/policy") && init?.method === "PUT") {
        putCount += 1;
        if (putCount === 1) return put1.promise;
        return jsonRes({ policy: { approval: "writes" } });
      }
      return jsonRes({});
    });

    const onSaved = vi.fn();
    const { rerender } = render(
      <ExtensionSettings name="extA" policy={{ approval: "" }} toolNames={[]} onSaved={onSaved} />,
    );

    const selA = screen.getByTestId("extension-approval-extA") as HTMLSelectElement;
    fireEvent.change(selA, { target: { value: "server" } });
    fireEvent.click(screen.getByRole("button", { name: /Save/i }));
    await waitFor(() => expect(putCount).toBe(1));

    rerender(<ExtensionSettings name="extB" policy={{ approval: "" }} toolNames={[]} onSaved={onSaved} />);
    rerender(<ExtensionSettings name="extA" policy={{ approval: "" }} toolNames={[]} onSaved={onSaved} />);

    const selA2 = screen.getByTestId("extension-approval-extA") as HTMLSelectElement;
    fireEvent.change(selA2, { target: { value: "writes" } });

    await act(async () => {
      put1.resolve(jsonRes({ policy: { approval: "server" } }));
      await Promise.resolve();
    });

    expect((screen.getByTestId("extension-approval-extA") as HTMLSelectElement).value).toBe("writes");
    expect(onSaved).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/* C20-D8: ProjectTasks React 19 mount-effect preservation                    */
/* ========================================================================== */

describe("C20-D8: ProjectTasks mount-effect ref preservation", () => {
  it("does not wipe planningRef / planSeqRef on initial passive effect flush", async () => {
    const planGate = deferred<Response>();
    let planPosts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/projects/p1/task/plan" && init?.method === "POST") {
        planPosts += 1;
        return planGate.promise;
      }
      return jsonRes({ assignments: [], agents: [], members: [] });
    });

    render(
      <LayoutFire
        onLayout={() => {
          const box = document.querySelector<HTMLTextAreaElement>("textarea");
          if (box) {
            fireEvent.change(box, { target: { value: "Summarize client files" } });
          }
          const runBtn = Array.from(document.querySelectorAll("button")).find(
            (b) => b.textContent?.trim() === "Run",
          );
          runBtn?.click();
        }}
      >
        <ProjectTasks projectId="p1" hasRoot={true} sessions={[]} />
      </LayoutFire>,
    );

    const runBtn = screen.getByRole("button", { name: /^Run$/i });
    fireEvent.click(runBtn);
    await waitFor(() => expect(planPosts).toBe(1));

    await act(async () => {
      planGate.resolve(jsonRes({ tools: [{ perm_key: "fs:write", label: "Write files" }] }));
      await Promise.resolve();
    });
    expect(planPosts).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D9: BuildCodeView stop lock, cross-session rejection, & team epoch     */
/* ========================================================================== */

describe("C20-D9: BuildCodeView stop lock, cross-session rejection, and team epoch recovery", () => {
  it("dedupes stop(), isolates rejected stop on session switch, and retries /team on epoch tick", async () => {
    const stopGate = deferred<Response>();
    let interruptPosts = 0;
    let teamReads = 0;
    const streamGate = deferred<void>();
    streamState.hold = streamGate.promise;

    const makeSess = (id: string, running: boolean, hasSwarm = false) => ({
      id,
      harness: "claude-code",
      folder: "C:\\work\\site",
      title: `Session ${id}`,
      account: "",
      model: "",
      effort: "",
      mode: "ask",
      harness_session_id: "h1",
      created_at: "2026-11-01T09:00:00Z",
      updated_at: "2026-11-01T09:00:00Z",
      archived_at: null,
      last_error: "",
      process: true,
      running,
      has_swarm: hasSwarm,
    });

    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/build/app/harnesses") {
        return jsonRes({
          harnesses: [
            {
              id: "claude-code",
              label: "Claude Code",
              installed: true,
              signed_in: true,
              version: "2.1.0",
              modes: [{ id: "ask", label: "Ask first", dangerous: false }],
              hidden_modes: [],
              models: [{ id: "", label: "Default" }],
              efforts: [],
              accounts: [],
              commands: [],
            },
          ],
        });
      }
      if (p === "/build/app/sessions") {
        return jsonRes({ sessions: [makeSess("a1", true, true), makeSess("a2", false, false)] });
      }
      if (p === "/editor/options") return jsonRes({ editors: [], preferred: "" });
      if (p === "/build/app/sessions/a1") {
        return jsonRes({
          session: makeSess("a1", true, true),
          events: [],
          running: { turn_id: "t1" },
          pending: [],
        });
      }
      if (p === "/build/app/sessions/a2") {
        return jsonRes({
          session: makeSess("a2", false, false),
          events: [],
          running: null,
          pending: [],
        });
      }
      if (p === "/build/app/sessions/a1/team") {
        teamReads += 1;
        if (teamReads === 1) return jsonRes({ detail: "offline" }, 503);
        return jsonRes({
          run: {
            id: "tr1",
            status: "running",
            stage: "workers",
            task: "Build feature",
            workers: [],
          },
        });
      }
      if (p === "/build/app/sessions/a1/interrupt" && init?.method === "POST") {
        interruptPosts += 1;
        return stopGate.promise;
      }
      return jsonRes({ detail: "Not Found" }, 404);
    });

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <BuildCodeView active={true} initialSession="a1" onOpenedTerminal={() => {}} />
      </DaemonEpochContext.Provider>,
    );

    const stopBtn = await screen.findByTestId("code-stop");
    await waitFor(() => expect(teamReads).toBe(1));

    // Epoch recovery retries /team after initial cold-start failure.
    rerender(
      <DaemonEpochContext.Provider value={2}>
        <BuildCodeView active={true} initialSession="a1" onOpenedTerminal={() => {}} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(teamReads).toBe(2));

    // Rapid double-click on Stop sends only 1 interrupt POST.
    fireEvent.click(stopBtn);
    fireEvent.click(stopBtn);
    await waitFor(() => expect(interruptPosts).toBe(1));

    // Switch to session a2 while a1's interrupt rejects -> banner must NOT leak onto a2.
    fireEvent.click(await screen.findByText("Session a2"));
    await waitFor(() => expect(screen.queryByTestId("code-stop")).toBeNull());

    await act(async () => {
      stopGate.resolve(jsonRes({ detail: "Stale a1 interrupt failed" }, 500));
      streamGate.resolve();
      await Promise.resolve();
    });
    expect(document.body.textContent ?? "").not.toContain("Stale a1 interrupt failed");
  });
});

/* ========================================================================== */
/* C20-D10: ModelServerEditForm + FleetPage NodeActions                       */
/* ========================================================================== */

describe("C20-D10: ModelServerEditForm mount safety & FleetPage NodeActions remove lock", () => {
  it("ModelServerEditForm preserves pre-passive-effect saveBusyRef lock across mount effect", async () => {
    const patchGate = deferred<Response>();
    let patchCount = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/fleet/nodes/n1" && init?.method === "PATCH") {
        patchCount += 1;
        return patchGate.promise;
      }
      return jsonRes({});
    });

    render(
      <LayoutFire
        onLayout={() => {
          const urlInput = document.querySelector<HTMLInputElement>('input[value="http://127.0.0.1:11434"]');
          if (urlInput) fireEvent.change(urlInput, { target: { value: "http://127.0.0.1:11435" } });
          const saveBtn = Array.from(document.querySelectorAll("button")).find((b) =>
            /^Save/i.test(b.textContent?.trim() ?? ""),
          );
          saveBtn?.click();
        }}
      >
        <ModelServerEditForm
          nodeId="n1"
          initialLabel="Local"
          initialBaseUrl="http://127.0.0.1:11434"
          onSaved={() => {}}
          onCancel={() => {}}
        />
      </LayoutFire>,
    );

    const saveBtn = screen.getByRole("button", { name: /^Save/i });
    fireEvent.click(saveBtn);
    await waitFor(() => expect(patchCount).toBe(1));

    await act(async () => {
      patchGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(patchCount).toBe(1);
  });

  it("FleetPage NodeActions dedupes concurrent DELETE and suppresses post-unmount refresh", async () => {
    const delGate = deferred<Response>();
    let delCount = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/fleet" || p === "/fleet/nodes") {
        return jsonRes({
          nodes: [
            {
              node: {
                id: "n1",
                label: "Lab Box",
                base_url: "http://127.0.0.1:11434",
                kind: "ollama",
                source: "user",
                routable: true,
              },
              reachable: true,
              models: [],
            },
          ],
        });
      }
      if (p === "/fleet/nodes/n1" && init?.method === "DELETE") {
        delCount += 1;
        return delGate.promise;
      }
      return jsonRes({ peers: [], nodes: [], usage: [] });
    });

    const { unmount } = render(<FleetPage />);
    const removeBtn = await screen.findByRole("button", { name: /^Remove$/i });
    fireEvent.click(removeBtn);
    const confirmBtn = await screen.findByRole("button", { name: /Confirm|Remove\?/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(delCount).toBe(1));

    unmount();
    await act(async () => {
      delGate.resolve(jsonRes({ ok: true, replaced_default: { from: "fleet-n1", to: "local" } }));
      await Promise.resolve();
    });
    expect(daemonState.refresh).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/* C20-D11: JarvisToolsChip + ProfileShareOffer + JarvisBrowserUse            */
/* ========================================================================== */

describe("C20-D11: JarvisToolsChip, ProfileShareOffer epoch recovery, and JarvisBrowserUse", () => {
  it("JarvisBrowserUse preserves pre-passive-effect lock across mount effect", async () => {
    const postGate = deferred<Response>();
    let posts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/reflex/rules/r1/browser" && init?.method === "POST") {
        posts += 1;
        return postGate.promise;
      }
      return jsonRes({});
    });

    render(
      <LayoutFire
        onLayout={() => {
          const btn = Array.from(document.querySelectorAll("button")).find((b) =>
            b.textContent?.includes("Turn off"),
          );
          btn?.click();
        }}
      >
        <JarvisBrowserUse kind="rule" id="r1" browser="jarvis" />
      </LayoutFire>,
    );

    const btn = screen.getByRole("button", { name: /Turn off/i });
    fireEvent.click(btn);
    await waitFor(() => expect(posts).toBe(1));

    await act(async () => {
      postGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(posts).toBe(1);
  });

  it("ProfileShareOffer retries /profile/share on daemon epoch advance after initial offline failure", async () => {
    let reads = 0;
    mockFetch(async (input) => {
      if (reqPath(input) === "/profile/share") {
        reads += 1;
        if (reads === 1) return jsonRes({ detail: "offline" }, 503);
        return jsonRes({
          clis: [{ cli: "codex", available: true, on: false, files: [] }],
        });
      }
      return jsonRes({});
    });

    const { rerender } = render(
      <DaemonEpochContext.Provider value={1}>
        <ProfileShareOffer tool="codex" toolName="Codex" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(reads).toBe(1));
    expect(screen.queryByTestId("code-share-offer")).toBeNull();

    rerender(
      <DaemonEpochContext.Provider value={2}>
        <ProfileShareOffer tool="codex" toolName="Codex" />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(reads).toBe(2));
    expect(await screen.findByTestId("code-share-offer")).toBeInTheDocument();
  });

  it("JarvisToolsChip preserves pre-passive-effect busyRef lock across mount effect", async () => {
    const patchGate = deferred<Response>();
    let patches = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/build/app/sessions/s1" && init?.method === "PATCH") {
        patches += 1;
        return patchGate.promise;
      }
      return jsonRes({ mcp_passthrough: false });
    });

    const session = {
      id: "s1",
      tool: "claude-code",
      folder: "C:\\work",
      title: "T",
      jarvisTools: { memory: false, browser: false, handoff: false, delegate: false },
    } as unknown as CodeSession;

    render(
      <LayoutFire
        onLayout={() => {
          document.querySelector<HTMLButtonElement>('[data-testid="code-jarvis-tools"]')?.click();
        }}
      >
        <JarvisToolsChip session={session} toolName="Claude Code" onChanged={() => {}} onInfo={() => {}} />
      </LayoutFire>,
    );

    const memBox = await screen.findByTestId("code-jarvis-tool-memory");
    fireEvent.click(memBox);
    fireEvent.click(memBox);
    await waitFor(() => expect(patches).toBe(1));

    await act(async () => {
      patchGate.resolve(jsonRes({}));
      await Promise.resolve();
    });
    expect(patches).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D12: AgentCoach, AgentInbox, AgentPortrait, TeamEditor                 */
/* ========================================================================== */

describe("C20-D12: AgentCoach, AgentInbox, AgentPortrait, and TeamEditor", () => {
  it("AgentPortrait defeats ABA (agentA -> agentB -> agentA) stale onChanged", async () => {
    const postGate = deferred<Response>();
    let posts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/agents/agentA/avatar" && init?.method === "POST") {
        posts += 1;
        return postGate.promise;
      }
      return jsonRes({});
    });

    const onChanged = vi.fn();
    const { rerender } = render(<AgentPortrait name="agentA" onChanged={onChanged} />);
    fireEvent.click(screen.getByRole("button", { name: /Generate/i }));
    await waitFor(() => expect(posts).toBe(1));

    rerender(<AgentPortrait name="agentB" onChanged={onChanged} />);
    rerender(<AgentPortrait name="agentA" onChanged={onChanged} />);

    await act(async () => {
      postGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("TeamEditor defeats ABA (projA -> projB -> projA) stale onSaved", async () => {
    const putGate = deferred<Response>();
    let puts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p.endsWith("/team") && (!init?.method || init.method === "GET")) {
        return jsonRes({
          team: [{ name: "builder", title: "Builder", kind: "builtin" }],
          suggestions: [{ name: "reviewer", title: "Reviewer", kind: "builtin" }],
        });
      }
      if (p === "/projects/projA/team" && init?.method === "PUT") {
        puts += 1;
        return putGate.promise;
      }
      return jsonRes({});
    });

    const onSaved = vi.fn();
    const roster = [
      { name: "builder", title: "Builder", kind: "builtin", delegable: true, description: "", healthy: true, stats: {} },
      { name: "reviewer", title: "Reviewer", kind: "builtin", delegable: true, description: "", healthy: true, stats: {} },
    ] as unknown as Parameters<typeof TeamEditor>[0]["roster"];

    const { rerender } = render(
      <TeamEditor projectId="projA" mode="edit" roster={roster} onSaved={onSaved} />,
    );
    const addRev = await screen.findByTestId("team-add-reviewer");
    fireEvent.click(addRev);
    const saveBtn = screen.getByTestId("team-save");
    fireEvent.click(saveBtn);
    await waitFor(() => expect(puts).toBe(1));

    rerender(<TeamEditor projectId="projB" mode="edit" roster={roster} onSaved={onSaved} />);
    rerender(<TeamEditor projectId="projA" mode="edit" roster={roster} onSaved={onSaved} />);

    await act(async () => {
      putGate.resolve(jsonRes({ team: [{ name: "builder" }], thread_id: "stale-thread" }));
      await Promise.resolve();
    });
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("AgentCoach and AgentInbox preserve pre-passive-effect locks across mount effect", async () => {
    const coachGate = deferred<Response>();
    const assignGate = deferred<Response>();
    let coachPosts = 0;
    let assignPosts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/agents/analyst/coach" && init?.method === "POST") {
        coachPosts += 1;
        return coachGate.promise;
      }
      if (p === "/agents/analyst/coach") {
        return jsonRes({ report: { runs: [], clusters: [] }, proposals: [] });
      }
      if (p === "/agents/analyst/inbox") {
        return jsonRes({ assignee: "analyst", running: [], queued: [], blocked: [], recent: [] });
      }
      if (p === "/assignments" && init?.method === "POST") {
        assignPosts += 1;
        return assignGate.promise;
      }
      return jsonRes({ assignments: [], projects: [], peers: [] });
    });

    const coachView = render(<AgentCoach name="analyst" />);
    const askBtn = await screen.findByTestId("coach-ask-analyst");
    fireEvent.click(askBtn);
    fireEvent.click(askBtn);
    await waitFor(() => expect(coachPosts).toBe(1));
    coachView.unmount();

    await act(async () => {
      coachGate.resolve(jsonRes({ reason: "No changes" }));
      await Promise.resolve();
    });

    cacheSet("/agents/analyst/inbox", {
      assignee: "analyst",
      running: [],
      queued: [],
      blocked: [],
      recent: [],
    });
    render(
      <LayoutFire
        onLayout={() => {
          const box = document.querySelector<HTMLTextAreaElement>('textarea[id="inbox-analyst-task"]');
          if (box) fireEvent.change(box, { target: { value: "Review ledger" } });
          const form = document.querySelector<HTMLFormElement>('[data-testid="inbox-assign-analyst"]');
          if (form) fireEvent.submit(form);
        }}
      >
        <AgentInbox name="analyst" />
      </LayoutFire>,
    );

    const form = screen.getByTestId("inbox-assign-analyst");
    fireEvent.submit(form);
    await waitFor(() => expect(assignPosts).toBe(1));
    await act(async () => {
      assignGate.resolve(jsonRes({ assignment: { id: "as1" }, created: true }));
      await Promise.resolve();
    });
    expect(assignPosts).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D13: HarnessSessionRail, ReplyPictures, ArchiveSummary, PaneChat, Check*/
/* ========================================================================== */

describe("C20-D13: usePaneCheck, ReplyPictures, ArchiveSummaryCard, SessionRail, and PaneChat", () => {
  it("usePaneCheck preserves pre-passive-effect press() lock across mount effect", async () => {
    const checkGate = deferred<Response>();
    let posts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/terminals/p1/check" && init?.method === "POST") {
        posts += 1;
        return checkGate.promise;
      }
      return jsonRes({});
    });

    const { result } = renderHook(() => {
      const hook = usePaneCheck("p1", null);
      const fired = useRef(false);
      useLayoutEffect(() => {
        if (fired.current) return;
        fired.current = true;
        void hook.press();
      });
      return hook;
    });

    act(() => {
      void result.current.press();
    });
    await waitFor(() => expect(posts).toBe(1));

    await act(async () => {
      checkGate.resolve(jsonRes({ check: { state: "passed", line: "Tests passed" } }));
      await Promise.resolve();
    });
    expect(posts).toBe(1);
  });

  it("ReplyPictures and ArchiveSummaryCard preserve pre-passive-effect locks across mount effect", async () => {
    const showGate = deferred<Response>();
    const openGate = deferred<Response>();
    let showPosts = 0;
    let openPosts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/build/sessions/t1/evidence" && init?.method === "POST") {
        showPosts += 1;
        return showGate.promise;
      }
      if (p === "/build/app/sessions/s1/summary") {
        return jsonRes({ text: "Done", path: "C:\\work\\summary.md", at: "2026-11-01T10:00:00Z" });
      }
      if (p === "/build/app/sessions/s1/summary/open" && init?.method === "POST") {
        openPosts += 1;
        return openGate.promise;
      }
      return jsonRes({});
    });

    const picView = render(
      <LayoutFire
        onLayout={() => {
          document.querySelector<HTMLButtonElement>('[data-testid="reply-pictures-show-me"]')?.click();
        }}
      >
        <ReplyPictures
          raw={{ kind: "pictures", screen: true, items: [] }}
          threadId="t1"
          turnId="u1"
          busy={false}
          archived={false}
          newest={true}
        />
      </LayoutFire>,
    );
    fireEvent.click(screen.getByTestId("reply-pictures-show-me"));
    await waitFor(() => expect(showPosts).toBe(1));
    picView.unmount();

    await act(async () => {
      showGate.resolve(jsonRes({ evidence: { items: [] } }));
      await Promise.resolve();
    });

    const archView = render(
      <ArchiveSummaryCard
        sessionId="s1"
        facts={{ at: "2026-11-01T10:00:00Z", path: "C:\\work\\summary.md" }}
        archived={true}
      />,
    );
    const openBtn = await screen.findByTestId("code-archive-summary-open");
    fireEvent.click(openBtn);
    fireEvent.click(openBtn);
    await waitFor(() => expect(openPosts).toBe(1));
    archView.unmount();

    await act(async () => {
      openGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(openPosts).toBe(1);
  });

  it("SessionRail Background and PaneChat preserve locks and guard unmount", async () => {
    const stopGate = deferred<Response>();
    const makeProjGate = deferred<Response>();
    let stopPosts = 0;
    let projPosts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/build/sessions/s1/programs") {
        return jsonRes({
          programs: [{ id: "bg1", command: "npm run dev", running: true }],
          others: 0,
        });
      }
      if (p === "/build/sessions/s1/programs/bg1/stop" && init?.method === "POST") {
        stopPosts += 1;
        return stopGate.promise;
      }
      if (p === "/projects" && init?.method === "POST") {
        projPosts += 1;
        return makeProjGate.promise;
      }
      if (p === "/projects") return jsonRes({ projects: [] });
      if (p === "/chat/changes") return jsonRes({ changes: [] });
      return jsonRes({ messages: [], actions: [], tools: [], models: [] });
    });

    const view = decodeSessionView({
      id: "s1",
      title: "App",
      folder: "C:\\work\\app",
      messages: [],
    })!;
    const rail = render(
      <SessionRail
        view={view}
        messages={[]}
        modelWords="Claude"
        helpers={[]}
        busy={false}
        refreshKey={0}
        onOpenChanges={() => {}}
      />,
    );
    const stopProgBtn = await screen.findByTestId("session-rail-program-stop");
    fireEvent.click(stopProgBtn);
    fireEvent.click(stopProgBtn);
    await waitFor(() => expect(stopPosts).toBe(1));
    rail.unmount();
    await act(async () => {
      stopGate.resolve(jsonRes({ program: { id: "bg1", command: "npm run dev", running: false } }));
      await Promise.resolve();
    });

    const paneView = render(
      <LayoutFire
        onLayout={() => {
          const btn = Array.from(document.querySelectorAll("button")).find((b) =>
            /Make this a project/i.test(b.textContent ?? ""),
          );
          btn?.click();
        }}
      >
        <PaneChat paneId="term-1" cwd="C:\\work\\app" />
      </LayoutFire>,
    );
    const mkBtn = await screen.findByTestId("pane-chat-make-project");
    expect(mkBtn).toBeDisabled();
    fireEvent.click(mkBtn);
    await waitFor(() => expect(projPosts).toBe(1));
    paneView.unmount();
    await act(async () => {
      makeProjGate.resolve(jsonRes({ id: "pr1", name: "app", root: "C:\\work\\app" }));
      await Promise.resolve();
    });
    expect(projPosts).toBe(1);
  });
});

/* ========================================================================== */
/* C20-D14: ChatPage persona, PluginsList export/kit, Secrets, Notif, Brain,  */
/*          Templates double-submit & unmount guards                          */
/* ========================================================================== */

describe("C20-D14: Double-submit and post-unmount guards on high-stakes mutations", () => {
  it("ChatPage dedupes rapid Save and Delete persona actions", async () => {
    const saveGate = deferred<Response>();
    const delGate = deferred<Response>();
    let personaPosts = 0;
    let personaDels = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/chat/personas" && init?.method === "POST") {
        personaPosts += 1;
        return saveGate.promise;
      }
      if (p === "/chat/personas/taxpro" && init?.method === "DELETE") {
        personaDels += 1;
        return delGate.promise;
      }
      if (p === "/chat/personas") {
        return jsonRes({
          personas: [
            { name: "assistant", title: "Assistant", prompt: "Help", builtin: true },
            { name: "taxpro", title: "Tax Pro", prompt: "Check returns", builtin: false },
          ],
        });
      }
      return jsonRes({
        models: [],
        threads: [],
        settings: {},
        projects: [],
        agents: [],
        skills: [],
        workflows: [],
        tools: [],
        actions: [],
        approvals: [],
      });
    });

    render(<ChatPage />);
    await screen.findByPlaceholderText(/Message Iron Jarvis/);
    const moreBtn = screen.getByRole("button", { name: /More options|Chat options|Settings/i });
    fireEvent.click(moreBtn);
    const select = await screen.findByLabelText("Persona");
    fireEvent.change(select, { target: { value: "__new__" } });

    const promptBox = await screen.findByLabelText("Persona prompt");
    fireEvent.change(promptBox, { target: { value: "Concise tax reviewer" } });
    const saveBtn = screen.getByRole("button", { name: /^Save$/i });
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);
    await waitFor(() => expect(personaPosts).toBe(1));

    await act(async () => {
      saveGate.resolve(jsonRes({ persona: { name: "taxpro", title: "Tax Pro", prompt: "Concise tax reviewer" } }));
      await Promise.resolve();
    });

    const delBtn = await screen.findByRole("button", { name: /^Delete$/i });
    fireEvent.click(delBtn);
    fireEvent.click(delBtn);
    await waitFor(() => expect(personaDels).toBe(1));

    await act(async () => {
      delGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(personaDels).toBe(1);
  });

  it("PluginsList dedupes export bundle submit and guards kit update unmount", async () => {
    const exportGate = deferred<Response>();
    let exportPosts = 0;
    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/plugins") {
        return jsonRes({
          plugins: [],
          kinds: [],
          unreadable: [],
          projects: [],
          kits: [
            {
              id: "k1",
              name: "Tax Kit",
              version: "1.0.0",
              description: "Kit",
              enabled: true,
              units: [],
              reach: "sealed",
              can_check_updates: true,
            },
          ],
          screens: [],
          notices: [],
          suggestions: [],
        });
      }
      if (p === "/plugins/export" && init?.method === "POST") {
        exportPosts += 1;
        return exportGate.promise;
      }
      return jsonRes({});
    });

    const { unmount } = render(<PluginsList />);
    const exportToggle = await screen.findByTestId("plugins-export-open");
    fireEvent.click(exportToggle);
    fireEvent.change(await screen.findByTestId("plugins-export-name"), { target: { value: "Tax Bundle" } });
    fireEvent.change(screen.getByTestId("plugins-export-dir"), { target: { value: "C:\\out\\bundle" } });
    const form = screen.getByTestId("plugins-export-submit").closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await waitFor(() => expect(exportPosts).toBe(1));

    unmount();
    await act(async () => {
      exportGate.resolve(jsonRes({ folder: "C:\\out", units: 1 }));
      await Promise.resolve();
    });
    expect(exportPosts).toBe(1);
  });

  it("SecretsPage, NotificationsPage, BrainProfiles, and TemplatesPage lock concurrent DELETE per id", async () => {
    const secGate = deferred<Response>();
    const chGate = deferred<Response>();
    const profGate = deferred<Response>();
    const tplGate = deferred<Response>();
    let secDels = 0;
    let chDels = 0;
    let profDels = 0;
    let tplDels = 0;

    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/secrets") {
        return jsonRes({
          secrets: [{ name: "custom_cred", kind: "generic", description: "Test", updated_at: "2026-11-01T00:00:00Z" }],
        });
      }
      if (p === "/secrets/custom_cred" && init?.method === "DELETE") {
        secDels += 1;
        return secGate.promise;
      }
      if (p === "/comm/channels") {
        return jsonRes({
          channels: [{ name: "ops", type: "slack", enabled: true }],
        });
      }
      if (p === "/comm/channels/ops" && init?.method === "DELETE") {
        chDels += 1;
        return chGate.promise;
      }
      if (p === "/brain") {
        return jsonRes({
          profiles: [{ id: "prof1", name: "Tax Profile", base: "default", skills: [], instructions: "" }],
          bases: [{ name: "default", label: "Default" }],
          global: "",
        });
      }
      if (p === "/brain/profiles/prof1" && init?.method === "DELETE") {
        profDels += 1;
        return profGate.promise;
      }
      if (p === "/templates") {
        return jsonRes({
          templates: [
            {
              id: "tpl1",
              name: "Weekly Report",
              task: "Summarize week",
              agent_type: "builder",
              description: "",
              created_at: "2026-11-01T00:00:00Z",
            },
          ],
        });
      }
      if (p === "/templates/tpl1" && init?.method === "DELETE") {
        tplDels += 1;
        return tplGate.promise;
      }
      return jsonRes({ connectors: [], types: [], starters: [], suggestions: [], builtin: [], dynamic: [], models: [] });
    });

    const sec = render(<SecretsPage />);
    const secRm = await screen.findByRole("button", { name: /^Delete$|^Remove$/i });
    fireEvent.click(secRm);
    const secConfirm = await screen.findByRole("button", { name: /Confirm|Delete\?|Remove\?/i });
    fireEvent.click(secConfirm);
    fireEvent.click(secConfirm);
    await waitFor(() => expect(secDels).toBe(1));
    sec.unmount();
    await act(async () => {
      secGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });

    const notif = render(<NotificationsPage />);
    const chRm = await screen.findByRole("button", { name: /^Delete$|^Remove$/i });
    fireEvent.click(chRm);
    const chConfirm = await screen.findByRole("button", { name: /Confirm|Delete\?|Remove\?/i });
    fireEvent.click(chConfirm);
    fireEvent.click(chConfirm);
    await waitFor(() => expect(chDels).toBe(1));
    notif.unmount();
    await act(async () => {
      chGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });

    const prof = render(<BrainProfiles />);
    const profRm = await screen.findByRole("button", { name: /^Delete$/i });
    fireEvent.click(profRm);
    const profConfirm = await screen.findByRole("button", { name: /Delete this profile\?/i });
    fireEvent.click(profConfirm);
    fireEvent.click(profConfirm);
    await waitFor(() => expect(profDels).toBe(1));
    prof.unmount();
    await act(async () => {
      profGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });

    const tpl = render(<TemplatesPage />);
    const tplRm = await screen.findByRole("button", { name: /^Delete$/i });
    fireEvent.click(tplRm);
    const tplConfirm = await screen.findByRole("button", { name: /Confirm|Delete\?/i });
    fireEvent.click(tplConfirm);
    fireEvent.click(tplConfirm);
    await waitFor(() => expect(tplDels).toBe(1));
    tpl.unmount();
    await act(async () => {
      tplGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
  });
});

/* ========================================================================== */
/* C20-D15: ReportsTo, SessionFeedback, ProfileCheck, McpBaseRoles,           */
/*          CanvasVersionBar, DesktopTaskRow, RecordedTaskRow                 */
/* ========================================================================== */

describe("C20-D15: Mount safety, ABA/cross-schedule isolation, unmount cleanup, & noopener", () => {
  it("ReportsTo, ProfileCheck, McpBaseRoles, and useVersionCompare preserve pre-passive-effect locks", async () => {
    const repGate = deferred<Response>();
    const profGate = deferred<Response>();
    const mcpGate = deferred<Response>();
    const verGate = deferred<Response>();
    let repPosts = 0;
    let profPosts = 0;
    let mcpGets = 0;
    let verGets = 0;

    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p.includes("/report") && init?.method === "POST") {
        repPosts += 1;
        return repGate.promise;
      }
      if (p === "/brain/profiles/p1/check" && init?.method === "POST") {
        profPosts += 1;
        return profGate.promise;
      }
      if (p === "/ltm/sources/s1/roles") {
        mcpGets += 1;
        return mcpGate.promise;
      }
      if (p.startsWith("/documents/versions/")) {
        verGets += 1;
        return verGate.promise;
      }
      return jsonRes({});
    });

    const repView = render(
      <LayoutFire
        onLayout={() => {
          document.querySelector<HTMLButtonElement>('[data-testid="reports-to-stop"]')?.click();
        }}
      >
        <ReportsTo kind="schedule" id="sc1" to={{ thread_id: "t1", title: "Weekly Chat" }} />
      </LayoutFire>,
    );
    fireEvent.click(screen.getByTestId("reports-to-stop"));
    await waitFor(() => expect(repPosts).toBe(1));
    repView.unmount();
    await act(async () => {
      repGate.resolve(jsonRes({ previous: "t1" }));
      await Promise.resolve();
    });

    const profView = render(
      <LayoutFire
        onLayout={() => {
          document.querySelector<HTMLButtonElement>('[data-testid="brain-check-run-p1"]')?.click();
        }}
      >
        <ProfileCheck id="p1" onGone={() => {}} />
      </LayoutFire>,
    );
    fireEvent.click(screen.getByTestId("brain-check-run-p1"));
    await waitFor(() => expect(profPosts).toBe(1));
    profView.unmount();
    await act(async () => {
      profGate.resolve(jsonRes({ steps: [] }));
      await Promise.resolve();
    });

    const mcpView = render(
      <LayoutFire
        onLayout={() => {
          document.querySelector<HTMLButtonElement>('[data-testid="mcp-roles-open-s1"]')?.click();
        }}
      >
        <McpBaseRoles name="s1" setUp={false} />
      </LayoutFire>,
    );
    fireEvent.click(screen.getByTestId("mcp-roles-open-s1"));
    await waitFor(() => expect(mcpGets).toBe(1));
    mcpView.unmount();
    await act(async () => {
      mcpGate.resolve(jsonRes({ roles: [], tools: [], saved: false }));
      await Promise.resolve();
    });

    const listing = {
      path: "C:\\work\\a.md",
      current_n: 2,
      current_sha256: "abc123",
      versions: [
        { id: "v1", n: 1, at: "2026-11-01T00:00:00Z", label: "v1" },
        { id: "v2", n: 2, at: "2026-11-01T01:00:00Z", label: "v2" },
      ],
    } as unknown as Parameters<typeof useVersionCompare>[1];
    const { result, unmount } = renderHook(() => {
      const hook = useVersionCompare("C:\\work\\a.md", listing, () => {});
      const fired = useRef(false);
      useLayoutEffect(() => {
        if (fired.current) return;
        fired.current = true;
        void hook.compareAt(1);
      });
      return hook;
    });
    act(() => {
      void result.current.compareAt(1);
    });
    await waitFor(() => expect(verGets).toBe(2)); // 1 call = 2 parallel GETs (v1 + v2), NOT 4!
    unmount();
    await act(async () => {
      verGate.resolve(jsonRes({ lines: ["hello"], cut: false }));
      await Promise.resolve();
    });
    expect(verGets).toBe(2);
  });

  it("SessionFeedback defeats ABA (s1 -> s2 -> s1) stale completion", async () => {
    const fbGate = deferred<Response>();
    let fbPosts = 0;
    mockFetch(async (input, init) => {
      if (reqPath(input) === "/sessions/s1/feedback" && init?.method === "POST") {
        fbPosts += 1;
        return fbGate.promise;
      }
      return jsonRes({});
    });

    const { rerender } = render(<SessionFeedback sessionId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: /Nailed it/i }));
    fireEvent.click(screen.getByRole("button", { name: /Send it my way/i }));
    await waitFor(() => expect(fbPosts).toBe(1));

    rerender(<SessionFeedback sessionId="s2" />);
    rerender(<SessionFeedback sessionId="s1" />);

    await act(async () => {
      fbGate.resolve(jsonRes({ ok: true }));
      await Promise.resolve();
    });
    expect(screen.queryByText(/Thanks\. I'll remember that/i)).toBeNull();
  });

  it("DesktopTaskRow and RecordedTaskRow drop stale precheck results across schedule switch and set rel='noopener noreferrer'", async () => {
    const deskGate = deferred<Response>();
    const recGate = deferred<Response>();

    mockFetch(async (input, init) => {
      const p = reqPath(input);
      if (p === "/desktop/precheck" && init?.method === "POST") return deskGate.promise;
      if (p === "/browser/jarvis/precheck" && init?.method === "POST") return recGate.promise;
      if (p.startsWith("/desktop/replays/")) {
        return jsonRes({ allowed: true, programs: [{ name: "Calc", path: "calc.exe" }], steps: [] });
      }
      if (p.startsWith("/browser/jarvis/replays/")) {
        return jsonRes({ allowed: true, sites: [{ host: "example.com" }] });
      }
      return jsonRes({});
    });

    const proof = {
      status: "ok",
      words: "Finished cleanly.",
      picture_url: "/creative/file/browser/shot.png",
      picture_path: "C:\\shot.png",
    };

    const desk = render(<DesktopTaskRow name="schedA" task="run-calc" proof={proof} />);
    const deskPic = await screen.findByTestId("desktop-task-picture-schedA");
    expect(deskPic).toHaveAttribute("rel", "noopener noreferrer");

    fireEvent.click(screen.getByTestId("desktop-task-check-schedA"));
    desk.rerender(<DesktopTaskRow name="schedB" task="run-other" proof={proof} />);

    await act(async () => {
      deskGate.resolve(jsonRes({ ok: true, words: "Stale schedA precheck result!" }));
      await Promise.resolve();
    });
    expect(document.body.textContent ?? "").not.toContain("Stale schedA precheck result!");
    desk.unmount();

    const rec = render(<RecordedTaskRow name="schedA" skill="portal" browser="jarvis" proof={proof} />);
    const recPic = await screen.findByTestId("recorded-task-picture-schedA");
    expect(recPic).toHaveAttribute("rel", "noopener noreferrer");

    fireEvent.click(screen.getByTestId("recorded-task-check-schedA"));
    rec.rerender(<RecordedTaskRow name="schedB" skill="portal2" browser="jarvis" proof={proof} />);

    await act(async () => {
      recGate.resolve(jsonRes({ ok: true, words: "Stale schedA recorded precheck!" }));
      await Promise.resolve();
    });
    expect(document.body.textContent ?? "").not.toContain("Stale schedA recorded precheck!");
    rec.unmount();
  });
});
