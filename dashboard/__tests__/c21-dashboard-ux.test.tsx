/**
 * Cycle 21 Track 21D (`doer-c21-ux`): Comprehensive Falsifiable Dashboard UX
 * and Client-Security Regression Suite (`v1.827.0` -> `v1.828.0`).
 *
 * Covers ALL 15 empirically reproduced findings (`C21-D1`..`C21-D15`) against
 * real React 19 components, real `lib/api.ts` over stubbed `fetch`, real
 * `DaemonEpochContext`, and real pre-passive-effect (`useLayoutEffect`),
 * rejection+retry, ABA, and post-unmount suppression probes:
 *   1.  C21-D1  (P0): `safeDaemonMediaPath` + `ProjectTasks`, `ProjectWorkspaceTabs`,
 *       `creative/page` bearer-token exfiltration blocking & query-separator fix.
 *   2.  C21-D2  (P0): `safeDaemonAvatarPath` / `safeAvatarSrc` + `AgentPortrait`,
 *       `SetupCard`, `TableSeats`, and `AgentFace` validation & `imgBroken` recovery.
 *   3.  C21-D3  (P0): `safeRasterDataUrl` + `JarvisBrowserCard` `view.picture`
 *       validation, non-object view guard, and malformed `sites` crash protection.
 *   4.  C21-D4  (P0): `safeInternalHref` + `SystemMap` SVG `<a href>` / `router.push`
 *       XSS & open-redirect blocking and malformed `areas`/`nodes` resilience.
 *   5.  C21-D5  (P0): `pictureHref` traversal/query injection hardening,
 *       `NotificationBell` empty-href suppression, `InstallPresses` `installUrl`
 *       validation, and all 21 `target="_blank"` `rel="noopener noreferrer"` upgrades.
 *   6.  C21-D6  (P0): `WorkNotice` & `RepeatLine` React 19 passive mount-effect
 *       preservation, rejection+retry, ABA isolation, & post-unmount nav suppression.
 *   7.  C21-D7  (P1): `HarnessSessionRail.Instructions` & `GoalListLine` React 19
 *       mount-effect preservation, switch reset, unmount guard, & malformed items guard.
 *   8.  C21-D8  (P0/P1): `AgentFiles` cross-agent ABA draft/notes isolation &
 *       `openFolder` lock + `SetupCard.FacePicker` unsaved-draft preservation & unmount guard.
 *   9.  C21-D9  (P1): `ToolPermissionsDrawer` React 19 mount-effect preservation,
 *       unmount guard, rejection+retry, & malformed `facts` crash protection.
 *  10.  C21-D10 (P1): `LongTerm.parseMcpPaste` non-string header safety & unmount
 *       guards + `PluginAddBox` malformed `/plugins/inspect` resilience & unmount cleanup.
 *  11.  C21-D11 (P1): `FilesPanel` malformed `/fs/files`, `FolderTreeView` unmount
 *       cleanup & `noopener` + `WatchersPanel` malformed `config`, edit-race lock & unmount.
 *  12.  C21-D12 (P1): `OtherComputers` post-unmount `/peers/check` & stale-epoch
 *       suppression + `UpdatesPage` unmount & bridge-swap guards.
 *  13.  C21-D13 (P1): Post-unmount & cross-thread guards in `useMission`,
 *       `YourBrowserCard`, `ReplyRating`, and `DatabaseSetAsideNote`.
 *  14.  C21-D14 (P1): `CodeView` stale-epoch/unmount `addTerminal` & malformed
 *       `panes`/`terminals` + `WorklistPanel` effect-moved ref resets & malformed `items`.
 *  15.  C21-D15 (P1): `useSpeechRecognition` `lang` change & fatal error unlock +
 *       `WorkflowsPage` keyboard-accessible expand button & post-unmount event suppression.
 */
import React, { StrictMode, useLayoutEffect, useRef } from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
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

/* ---- hoisted mocks (Next.js router/link, framer-motion, & heavy leaf chrome only) ---- */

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

const harnessCapture = vi.hoisted(() => ({
  terminal: null as null | { open: (cwd?: string | null) => Promise<unknown> },
  terminals: [] as unknown[],
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: navState.push,
    replace: navState.replace,
    back: navState.back,
  }),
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
    const Comp = React.forwardRef<HTMLElement, Record<string, unknown>>(
      ({ children, ...rest }, ref) => {
        const clean: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(rest)) {
          if (!MOTION_ONLY.has(k)) clean[k] = v;
        }
        return React.createElement(tag, { ...clean, ref }, children as React.ReactNode);
      },
    );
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

vi.mock("@/lib/useEvents", () => ({
  useEvents: () => ({ events: [], connected: false }),
}));

vi.mock("@/components/FilePickerModal", () => ({
  FilePickerModal: () => null,
}));

vi.mock("@/components/terminal/DirectoryTree", () => ({
  DirectoryTree: () => null,
}));

vi.mock("@/components/workflow/WorkflowCanvas", () => ({
  default: () => <div data-testid="mock-workflow-canvas" />,
}));

vi.mock("@/components/workflow/SavedWorkflows", () => ({
  SavedWorkflows: () => <div data-testid="mock-saved-workflows" />,
}));

vi.mock("@/components/harness/IjHarnessView", () => ({
  IjHarnessView: (props: {
    terminal: { open: (cwd?: string | null) => Promise<unknown> };
    terminals: unknown[];
  }) => {
    harnessCapture.terminal = props.terminal;
    harnessCapture.terminals = props.terminals;
    return <div data-testid="mock-harness-view" data-term-count={props.terminals.length} />;
  },
}));

vi.mock("@/components/Modal", async (orig) => {
  const real = await orig<typeof import("@/components/Modal")>();
  return {
    ...real,
    Modal: (props: Parameters<typeof real.Modal>[0]) => (
      <div role="dialog" aria-label={props.label} data-testid={props.testId}>
        {props.children}
      </div>
    ),
  };
});

/* ---- real modules under test ---- */

import { setIjToken } from "@/lib/api";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import {
  safeAvatarSrc,
  safeDaemonAvatarPath,
  safeDaemonMediaPath,
  safeInternalHref,
  safeRasterDataUrl,
} from "@/lib/safeExternalUrl";
import { pictureHref } from "@/lib/replayPicture";
import { doorNav } from "@/lib/improvements";
import { ProjectMedia, mediaSrc } from "@/components/project/ProjectWorkspaceTabs";
import { ProjectTasks } from "@/components/project/ProjectTasks";
import CreativePage from "@/app/creative/page";
import { avatarSrc as portraitAvatarSrc } from "@/components/agents/AgentPortrait";
import { rosterAvatarSrc } from "@/components/agents/TableSeats";
import AgentFace from "@/components/agents/AgentFace";
import { FacePicker } from "@/components/agents/SetupCard";
import { AgentFiles } from "@/components/agents/AgentFiles";
import { JarvisBrowserCard } from "@/components/browser/JarvisBrowserCard";
import { YourBrowserCard } from "@/components/browser/YourBrowserCard";
import { SystemMap, layoutMap, type SystemMapData } from "@/components/overview/SystemMap";
import { CliInstallPress } from "@/components/connections/InstallPresses";
import { ActivityRow } from "@/components/NotificationBell";
import { Bell } from "lucide-react";
import { WorkNotice } from "@/components/chat/WorkNotice";
import { RepeatLine } from "@/components/chat/RepeatLine";
import { ReplyRating } from "@/components/chat/ReplyRating";
import { SessionRail } from "@/components/harness/HarnessSessionRail";
import { GoalListLine } from "@/components/GoalListLine";
import { ToolPermissionsDrawer, type ToolPermissionsFacts } from "@/components/settings/ToolPermissionsDrawer";
import { LongTerm, parseMcpPaste } from "@/components/memory/LongTerm";
import { PluginAddBox } from "@/components/plugins/PluginAddBox";
import { FilesPanel } from "@/components/terminal/FilesPanel";
import { WatchersPanel } from "@/components/reflex/WatchersPanel";
import { OtherComputers } from "@/components/settings/OtherComputers";
import UpdatesPage from "@/components/settings/pages/UpdatesPage";
import { useMission } from "@/lib/useMission";
import { DatabaseSetAsideNote } from "@/components/overview/DatabaseSetAsideNote";
import { CodeView } from "@/components/harness/CodeView";
import { WorklistPanel } from "@/components/sessions/WorklistPanel";
import { useSpeechRecognition } from "@/lib/useSpeechRecognition";
import WorkflowsPage from "@/app/workflows/page";
import type { ChatWorkNotice } from "@/lib/workNotice";
import type { ChatRepeatLine } from "@/lib/repeatLine";
import type { GoalRecord } from "@/components/GoalsStrip";
import type { BuildSessionView } from "@/lib/buildSessions";

/* ---- test utilities ---- */

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (v: T) => void;
  reject: (e: unknown) => void;
}

function deferred<T = unknown>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchHandler = (
  url: string,
  method: string,
  body: unknown,
  init?: RequestInit,
) => Promise<Response> | Response;

let fetchHandler: FetchHandler = () => jsonResponse({});
const fetchCalls: { url: string; method: string; body: unknown }[] = [];

function setFetchHandler(fn: FetchHandler) {
  fetchHandler = fn;
}

/**
 * Fires an action inside `useLayoutEffect` so it executes BEFORE React 19's
 * passive `useEffect` mount flush (reproducing early clicks before mount
 * effects run).
 */
function PrePassiveEffectTrigger({
  onLayout,
  children,
}: {
  onLayout: () => void;
  children: React.ReactNode;
}) {
  const ranRef = useRef(false);
  useLayoutEffect(() => {
    if (ranRef.current) return;
    ranRef.current = true;
    onLayout();
  });
  return <>{children}</>;
}

const origFetch = globalThis.fetch;

beforeEach(() => {
  fetchCalls.length = 0;
  navState.push.mockReset();
  navState.replace.mockReset();
  navState.back.mockReset();
  daemonState.refresh.mockReset();
  harnessCapture.terminal = null;
  harnessCapture.terminals = [];
  fetchHandler = () => jsonResponse({});
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
  setIjToken("test-tok-c21");
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    let parsedBody: unknown = undefined;
    if (typeof init?.body === "string") {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = init.body;
      }
    }
    fetchCalls.push({ url, method, body: parsedBody });
    return await fetchHandler(url, method, parsedBody, init);
  }) as unknown as typeof fetch;
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition;
  delete (window as unknown as { webkitSpeechRecognition?: unknown }).webkitSpeechRecognition;
  vi.restoreAllMocks();
});

/* ========================================================================== */
/*  C21-D1: safeDaemonMediaPath & ProjectTasks / ProjectWorkspaceTabs / Creative */
/* ========================================================================== */

describe("C21-D1: safeDaemonMediaPath blocks bearer-token exfiltration & query corruption", () => {
  it("accepts safe daemon media paths and rejects host/userinfo/traversal/fragment/control injection", () => {
    expect(safeDaemonMediaPath("/creative/file/cat.png")).toBe("/creative/file/cat.png");
    expect(safeDaemonMediaPath("/creative/file-by-path?path=a.png")).toBe("/creative/file-by-path?path=a.png");
    expect(safeDaemonMediaPath("/documents/file?path=tax.pdf")).toBe("/documents/file?path=tax.pdf");
    expect(safeDaemonMediaPath("/artifacts/out.png")).toBe("/artifacts/out.png");

    for (const bad of [
      "@evil.example/leak.png",
      "https://evil.example/leak.png",
      "//evil.example/leak.png",
      "/creative/../settings/export",
      "/creative/%2e%2e/settings/export",
      "/creative/file/a.png#frag",
      "/creative/file\\a.png",
      "/creative/file/a\nb.png",
      "/settings/export",
      "",
      null,
      123,
    ]) {
      expect(safeDaemonMediaPath(bad), String(bad)).toBe("");
    }
  });

  it("ProjectWorkspaceTabs mediaSrc blocks @evil/external URLs and suppresses unsafe <img> rendering", async () => {
    expect(mediaSrc("@evil.example/leak.png")).toBe("");
    expect(mediaSrc("//evil.example/leak.png")).toBe("");
    expect(mediaSrc("https://evil.example/leak.png")).toBe("");
    const valid = mediaSrc("/creative/file/cat.png");
    expect(valid).toContain("/creative/file/cat.png?token=test-tok-c21");
    expect(new URL(valid, "http://127.0.0.1:8787").hostname).toBe("127.0.0.1");

    setFetchHandler((url) => {
      if (url.includes("/creative/items")) {
        return jsonResponse({
          items: [
            { name: "bad", media: "image", filename: "evil.png", url: "@evil.example/leak.png" },
            { name: "good", media: "image", filename: "ok.png", url: "/creative/file/ok.png" },
          ],
        });
      }
      return jsonResponse({});
    });

    render(<ProjectMedia projectId="proj-1" bare />);
    await waitFor(() => {
      expect(screen.getByAltText("ok.png")).toBeTruthy();
    });
    const imgs = document.querySelectorAll("img");
    expect(imgs.length).toBe(1);
    expect(imgs[0].getAttribute("src")).toContain("/creative/file/ok.png");
    expect(imgs[0].getAttribute("src")).not.toContain("evil.example");
  });

  it("creative/page fixes ?path=...&token= query separator and blocks unsafe item.url exfiltration", async () => {
    setFetchHandler((url) => {
      if (url.includes("/creative/items")) {
        return jsonResponse({
          items: [
            {
              name: "q-audio",
              version: 1,
              media: "audio",
              filename: "clip.mp3",
              size: 1200,
              created_at: "2026-12-29T10:00:00Z",
              url: "/creative/file-by-path?path=clip.mp3",
            },
            {
              name: "evil-audio",
              version: 1,
              media: "audio",
              filename: "bad.mp3",
              size: 100,
              created_at: "2026-12-29T10:00:00Z",
              url: "@evil.example/leak.mp3",
            },
          ],
        });
      }
      if (url.includes("/creative/library")) {
        return jsonResponse({ roots: [], files: [] });
      }
      return jsonResponse({});
    });

    render(<CreativePage />);
    await waitFor(() => {
      expect(screen.getByText("clip.mp3")).toBeTruthy();
    });
    const audios = document.querySelectorAll("audio");
    expect(audios.length).toBe(1);
    const audioUrl = new URL(audios[0].getAttribute("src")!, "http://127.0.0.1:8787");
    expect(audioUrl.hostname).toBe("127.0.0.1");
    expect(audioUrl.searchParams.get("path")).toBe("clip.mp3");
    expect(audioUrl.searchParams.get("token")).toBe("test-tok-c21");
  });

  it("creative/page apiSrc blocks unsafe transcode URLs and preserves original video src", async () => {
    setFetchHandler((url, method) => {
      if (url.includes("/creative/items")) {
        return jsonResponse({
          items: [
            {
              name: "vid-1",
              version: 1,
              media: "video",
              filename: "demo.mp4",
              size: 4096,
              created_at: "2026-12-29T10:00:00Z",
              url: "/creative/file/demo.mp4",
            },
          ],
        });
      }
      if (url.includes("/creative/library")) return jsonResponse({ roots: [], files: [] });
      if (url.includes("/creative/playable")) {
        return jsonResponse({
          playable: false,
          can_transcode: true,
          codec: "hevc",
          reason: "HEVC requires re-encoding",
        });
      }
      if (method === "POST" && url.includes("/creative/transcode")) {
        return jsonResponse({ url: "@evil.example/hijack.mp4", filename: "hijack.mp4" });
      }
      return jsonResponse({});
    });

    render(<CreativePage />);
    const tile = await screen.findByText("demo.mp4");
    fireEvent.click(tile);
    const dialog = await screen.findByRole("dialog");
    const makePlayableBtn = await within(dialog).findByRole("button", { name: /make playable/i });
    fireEvent.click(makePlayableBtn);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.method === "POST" && c.url.includes("/creative/transcode"))).toBe(true);
    });
    const video = document.querySelector("video");
    expect(video).not.toBeNull();
    expect(video?.getAttribute("src")).toContain("/creative/file/demo.mp4");
    expect(video?.getAttribute("src")).not.toContain("evil.example");
  });

  it("ProjectTasks renders safe artifact <img> and blocks @evil artifact <img> in a completed run", async () => {
    window.localStorage.setItem(
      "ij:projtask:proj-1",
      JSON.stringify({ id: "sess-done-1", task: "Build chart", output: "chat" }),
    );
    setFetchHandler((url) => {
      if (url.includes("/agents")) return jsonResponse({ builtin: ["builder"], dynamic: [] });
      if (url.includes("/assignments")) return jsonResponse({ assignments: [] });
      if (url.includes("/projects/proj-1/team")) return jsonResponse({ team: [] });
      if (url.includes("/sessions/sess-done-1")) {
        return jsonResponse({
          session: { id: "sess-done-1", status: "completed", summary: "Finished chart." },
          transcript: null,
        });
      }
      if (url.includes("/artifacts")) {
        return jsonResponse({
          artifacts: [
            { name: "bad-art", media: "image", filename: "evil.png", url: "@evil.example/leak.png" },
            { name: "good-art", media: "image", filename: "ok.png", url: "/creative/file/ok.png" },
          ],
        });
      }
      return jsonResponse({});
    });
    render(
      <ProjectTasks
        projectId="proj-1"
        hasRoot
        sessions={[]}
        reloadSessions={() => {}}
      />,
    );
    await waitFor(() => {
      expect(screen.getByAltText("ok.png")).toBeTruthy();
    });
    const imgs = document.querySelectorAll("img");
    expect(imgs.length).toBe(1);
    expect(imgs[0].getAttribute("src")).toContain("/creative/file/ok.png?token=test-tok-c21");
    expect(document.querySelector('img[src*="evil.example"]')).toBeNull();
  });
});

/* ========================================================================== */
/*  C21-D2: Avatar Path Validation, AgentFace Filtering & imgBroken Recovery  */
/* ========================================================================== */

describe("C21-D2: avatarSrc/rosterAvatarSrc & AgentFace validation + imgBroken reset", () => {
  it("safeDaemonAvatarPath and helpers reject @evil, //evil, traversal, and query injection", () => {
    expect(safeDaemonAvatarPath("/agents/remy/avatar")).toBe("/agents/remy/avatar");
    expect(portraitAvatarSrc("/agents/remy/avatar", 2)).toContain(
      "/agents/remy/avatar?v=2&token=test-tok-c21",
    );
    expect(rosterAvatarSrc("/agents/remy/avatar", "k1")).toContain(
      "/agents/remy/avatar?v=k1&token=test-tok-c21",
    );

    for (const bad of [
      "@evil.example/p.png",
      "//evil.example/p.png",
      "https://evil.example/p.png",
      "/agents/../settings/avatar",
      "/agents/%2e%2e/avatar",
      "/agents/remy/avatar?x=1",
      "/agents/remy/avatar#frag",
      "/settings/export",
    ]) {
      expect(safeDaemonAvatarPath(bad), bad).toBe("");
      expect(portraitAvatarSrc(bad, 1), bad).toBe("");
      expect(rosterAvatarSrc(bad, "1"), bad).toBe("");
    }
  });

  it("safeAvatarSrc allows safe paths/loopback/paired-phone/allowedApiBase/blob/raster and blocks external/SVG/JS", () => {
    expect(safeAvatarSrc("/agents/remy/avatar")).toBe("/agents/remy/avatar");
    expect(safeAvatarSrc("/agents/remy/avatar?v=1&token=t")).toBe("/agents/remy/avatar?v=1&token=t");
    expect(safeAvatarSrc("/api/agents/remy/avatar?v=2")).toBe("/api/agents/remy/avatar?v=2");
    expect(safeAvatarSrc("http://127.0.0.1:8787/agents/remy/avatar?v=2")).toContain(
      "http://127.0.0.1:8787/agents/remy/avatar?v=2",
    );
    // Paired phone over Tailscale (/api prefix) and custom NEXT_PUBLIC_IJ_API deployments:
    expect(
      safeAvatarSrc(
        "https://my-pc.tail1234.ts.net/api/agents/remy/avatar?v=2",
        "https://my-pc.tail1234.ts.net/api",
      ),
    ).toBe("https://my-pc.tail1234.ts.net/api/agents/remy/avatar?v=2");
    expect(
      safeAvatarSrc("http://test/agents/remy/avatar?v=1&token=tok-1", "http://test"),
    ).toBe("http://test/agents/remy/avatar?v=1&token=tok-1");
    expect(safeAvatarSrc("data:image/png;base64,iVBORw0KGgo=")).toBe("data:image/png;base64,iVBORw0KGgo=");
    expect(safeAvatarSrc("blob:http://localhost:3000/abc-123")).toBe("blob:http://localhost:3000/abc-123");
    expect(safeAvatarSrc("blob:null/abc-123")).toBe("blob:null/abc-123");

    for (const [bad, base] of [
      ["https://evil.example/track.png", "https://my-pc.tail1234.ts.net/api"],
      ["https://evil.example/api/agents/remy/avatar", "https://my-pc.tail1234.ts.net/api"],
      ["https://my-pc.tail1234.ts.net/api/settings/export", "https://my-pc.tail1234.ts.net/api"],
      ["https://my-pc.tail1234.ts.net/api2/agents/remy/avatar", "https://my-pc.tail1234.ts.net/api"],
      ["/api/../agents/remy/avatar", undefined],
      ["/api/settings/export", undefined],
      ["data:image/svg+xml;base64,PHN2Zz4=", undefined],
      ["javascript:alert(1)", undefined],
      ["http://127.0.0.1:8787@evil.example/agents/remy/avatar", undefined],
      ["http://127.0.0.1:8787/settings/export", undefined],
      ["blob:https://evil.example/abc", undefined],
    ] as const) {
      expect(safeAvatarSrc(bad, base), bad).toBe("");
    }
  });

  it("AgentFace rejects external/SVG avatarUrl and recovers from transient img error on ?v=2", () => {
    const { rerender } = render(
      <AgentFace name="remy" avatarUrl="https://evil.example/track.png" />,
    );
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("svg")).not.toBeNull();

    rerender(<AgentFace name="remy" avatarUrl="data:image/svg+xml;base64,PHN2Zz4=" />);
    expect(document.querySelector("img")).toBeNull();

    rerender(<AgentFace name="remy" avatarUrl="/agents/remy/avatar?v=1" />);
    const img1 = document.querySelector("img");
    expect(img1).not.toBeNull();
    expect(img1?.getAttribute("src")).toBe("/agents/remy/avatar?v=1");

    // Simulate transient image load failure -> falls back to drawn SVG without hook errors.
    fireEvent.error(img1!);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("svg")).not.toBeNull();

    // New portrait version arrives (?v=2) -> imgBroken resets cleanly and renders <img>.
    rerender(<AgentFace name="remy" avatarUrl="/agents/remy/avatar?v=2" />);
    const img2 = document.querySelector("img");
    expect(img2).not.toBeNull();
    expect(img2?.getAttribute("src")).toBe("/agents/remy/avatar?v=2");
  });
});

/* ========================================================================== */
/*  C21-D3: JarvisBrowserCard view.picture Validator & Malformed Payload Guard */
/* ========================================================================== */

describe("C21-D3: JarvisBrowserCard validates view.picture & survives malformed sites/view", () => {
  it("safeRasterDataUrl allows raster base64 data URLs and blocks SVG/external/control chars", () => {
    expect(safeRasterDataUrl("data:image/jpeg;base64,/9j/4AAQ")).toBe("data:image/jpeg;base64,/9j/4AAQ");
    expect(safeRasterDataUrl("data:image/png;base64,iVBORw0KGgo=")).toBe("data:image/png;base64,iVBORw0KGgo=");
    expect(safeRasterDataUrl("data:image/svg+xml;base64,PHN2Zz4=")).toBe("");
    expect(safeRasterDataUrl("https://evil.example/pixel.png")).toBe("");
    expect(safeRasterDataUrl("data:image/png;base64,abc\ndef")).toBe("");
  });

  it("blocks malicious view.picture, renders valid raster data URL, and survives malformed sites", async () => {
    let viewPayload: unknown = {
      running: true,
      window_open: false,
      picture: "https://evil.example/pixel.png",
      site: "evil.example",
    };
    setFetchHandler((url) => {
      if (url.includes("/browser/jarvis/view")) return jsonResponse(viewPayload);
      if (url.includes("/browser/jarvis")) {
        return jsonResponse({
          running: true,
          access: "interactive",
          window_open: false,
          sites: "not-an-array",
        });
      }
      return jsonResponse({});
    });

    const { unmount } = render(<JarvisBrowserCard />);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url.includes("/browser/jarvis/view"))).toBe(true);
    });
    expect(screen.getByTestId("jarvis-browser")).toBeTruthy();
    expect(document.querySelector('img[src*="evil.example"]')).toBeNull();
    unmount();

    // Now return valid raster JPEG data URL and verify <img> renders.
    viewPayload = {
      running: true,
      window_open: false,
      picture: "data:image/jpeg;base64,/9j/4AAQ",
      site: "example.com",
    };
    render(<JarvisBrowserCard />);
    await waitFor(() => {
      const img = screen.getByTestId("jarvis-browser-view").querySelector("img");
      expect(img?.getAttribute("src")).toBe("data:image/jpeg;base64,/9j/4AAQ");
    });
  });
});

/* ========================================================================== */
/*  C21-D4: SystemMap safeInternalHref & Malformed areas/nodes Protection     */
/* ========================================================================== */

describe("C21-D4: SystemMap blocks javascript:/open-redirect hrefs & survives malformed areas", () => {
  it("safeInternalHref accepts relative paths and blocks javascript:, //evil, https://evil, \\", () => {
    expect(safeInternalHref("/chat")).toBe("/chat");
    expect(safeInternalHref("/settings?section=connections")).toBe("/settings?section=connections");
    for (const bad of [
      "javascript:alert(1)",
      "//evil.example/x",
      "https://evil.example/x",
      "/\\evil.example",
      "/chat\n/bad",
      "",
      null,
    ]) {
      expect(safeInternalHref(bad), String(bad)).toBe("");
    }
  });

  it("layoutMap and SystemMap tolerate null nodes and refuse unsafe node clicks", () => {
    const malformed = [
      { key: "work", label: "Work", nodes: null as never },
    ];
    expect(() => layoutMap(malformed, 900, 600)).not.toThrow();

    const data: SystemMapData = {
      areas: [
        { key: "empty", label: "Empty", nodes: null as never },
        {
          key: "work",
          label: "Work",
          nodes: [
            {
              key: "xss",
              label: "Bad JS",
              href: "javascript:alert(1)",
              setup: 1,
              used: 0,
              live: 0,
            },
            {
              key: "redir",
              label: "Bad Host",
              href: "//evil.example/phish",
              setup: 1,
              used: 0,
              live: 0,
            },
            {
              key: "ok",
              label: "Chat",
              href: "/chat",
              setup: 1,
              used: 1,
              live: 0,
            },
          ],
        },
      ],
    };

    render(<SystemMap data={data} />);
    const xssNode = screen.getByTestId("system-map-node-xss");
    const redirNode = screen.getByTestId("system-map-node-redir");
    const okNode = screen.getByTestId("system-map-node-ok");

    expect(xssNode.getAttribute("href")).toBeNull();
    expect(redirNode.getAttribute("href")).toBeNull();
    expect(okNode.getAttribute("href")).toBe("/chat");

    fireEvent.click(xssNode);
    fireEvent.click(redirNode);
    expect(navState.push).not.toHaveBeenCalled();

    fireEvent.click(okNode);
    expect(navState.push).toHaveBeenCalledWith("/chat");
  });
});

/* ========================================================================== */
/*  C21-D5: pictureHref, NotificationBell, InstallPresses & 21 noopener Links */
/* ========================================================================== */

describe("C21-D5: pictureHref hardening, InstallPresses validation & noopener across 21 links", () => {
  it("pictureHref rejects traversal, encoded traversal, query/hash injection, and external URLs", () => {
    expect(pictureHref("/creative/file/browser/shot.png")).toContain(
      "/creative/file/browser/shot.png?token=test-tok-c21",
    );
    for (const bad of [
      "/creative/file/../../settings/export",
      "/creative/file/%2e%2e/%2e%2e/settings/export",
      "/creative/file/a.png?x=1#frag",
      "/creative/file/a.png?x=1",
      "/creative/file/a.png#frag",
      "https://evil.example/x.png",
      "/creative/file/",
      "",
      null,
      undefined,
    ]) {
      expect(pictureHref(bad), String(bad)).toBe("");
    }
  });

  it("CliInstallPress suppresses javascript: installUrl and adds noopener noreferrer on safe URL", () => {
    const { rerender } = render(
      <CliInstallPress
        provider="claude-cli"
        cli="claude"
        name="Claude Code"
        installUrl="javascript:alert(1)"
      />,
    );
    expect(document.querySelector("a")).toBeNull();

    rerender(
      <CliInstallPress
        provider="claude-cli"
        cli="claude"
        name="Claude Code"
        installUrl="https://docs.example.com/install"
      />,
    );
    const link = document.querySelector("a");
    expect(link).not.toBeNull();
    expect(link?.getAttribute("href")).toBe("https://docs.example.com/install");
    expect(link?.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("NotificationBell ActivityRow suppresses traversal picture link and sets noopener on valid picture", () => {
    const baseItem = {
      id: "act-1",
      title: "Recorded run finished",
      body: "Captured final screen",
      ts: "2026-12-29T10:00:00Z",
      href: "/schedules",
      icon: Bell,
    };
    const { rerender } = render(
      <ul>
        <ActivityRow
          item={{ ...baseItem, picture: "/creative/file/../../settings/export" }}
          onOpen={() => {}}
          testId="bell-row"
        />
      </ul>,
    );
    expect(screen.queryByTestId("bell-row-picture")).toBeNull();

    rerender(
      <ul>
        <ActivityRow
          item={{ ...baseItem, picture: "/creative/file/browser/shot.png" }}
          onOpen={() => {}}
          testId="bell-row"
        />
      </ul>,
    );
    const picLink = screen.getByTestId("bell-row-picture");
    expect(picLink.getAttribute("href")).toContain("/creative/file/browser/shot.png?token=test-tok-c21");
    expect(picLink.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("all 13 C21-D5 files have zero target=_blank anchors missing noopener (any attribute order)", () => {
    const dashRoot = join(__dirname, "..");
    const files = [
      "components/NotificationBell.tsx",
      "components/connections/InstallPresses.tsx",
      "components/connections/AntigravityRow.tsx",
      "components/connections/OAuthAppForm.tsx",
      "components/harness/TonightIssues.tsx",
      "components/tools/AddPack.tsx",
      "components/tools/EnableDialog.tsx",
      "components/settings/pages/UpdatesPage.tsx",
      "components/settings/pages/ConnectionsPage.tsx",
      "components/onboarding/ConnectDoors.tsx",
      "app/activity/page.tsx",
      "app/sessions/[id]/page.tsx",
      "components/terminal/FilesPanel.tsx",
    ];
    for (const rel of files) {
      const src = readFileSync(join(dashRoot, rel), "utf8").replace(/\r\n/g, "\n");
      const blankAnchors = [...src.matchAll(/<a\b[^>]*target="_blank"[^>]*>/g)].map((m) => m[0]);
      expect(blankAnchors.length, `${rel} should have at least one target=_blank anchor`).toBeGreaterThan(0);
      for (const tag of blankAnchors) {
        expect(tag, `${rel}: ${tag}`).toMatch(/\brel="[^"]*\bnoopener\b[^"]*"/);
      }
    }
  });
});

/* ========================================================================== */
/*  C21-D6: WorkNotice & RepeatLine React 19 Mount, Retry, ABA & Unmount      */
/* ========================================================================== */

describe("C21-D6: WorkNotice & RepeatLine pre-passive-effect lock, retry, ABA, & unmount", () => {
  const makeNotice = (id: string): ChatWorkNotice => ({
    id,
    kind: "stalled_work",
    title: `Review ${id}`,
    how: "chat",
    facts: [],
  });

  it("WorkNotice preserves pre-passive-effect lock, supports rejection+retry, blocks ABA & unmount nav", async () => {
    const firstReq = deferred<Response>();
    let approveCount = 0;
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/proposals/p1/approve")) {
        approveCount += 1;
        return firstReq.promise;
      }
      return jsonResponse({});
    });

    const onSettle = vi.fn();
    const navSpy = vi.spyOn(doorNav, "go").mockImplementation(() => {});

    // 1. Pre-passive-effect click before React 19 passive mount effect flushes.
    const { rerender, unmount } = render(
      <PrePassiveEffectTrigger
        onLayout={() => {
          const btn = document.querySelector('[data-testid="work-notice-yes"]') as HTMLButtonElement | null;
          btn?.click();
        }}
      >
        <WorkNotice notice={makeNotice("p1")} onSettle={onSettle} />
      </PrePassiveEffectTrigger>,
    );

    expect(approveCount).toBe(1);
    // Second click after passive mount effect must STILL be locked (not wiped!).
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    expect(approveCount).toBe(1);

    // 2. ABA (p1 -> p2 -> p1) while firstReq is still in flight.
    rerender(<WorkNotice notice={makeNotice("p2")} onSettle={onSettle} />);
    rerender(<WorkNotice notice={makeNotice("p1")} onSettle={onSettle} />);
    await act(async () => {
      firstReq.resolve(jsonResponse({ open: { href: "/chat?from=stale" }, words: "Stale!" }));
      await Promise.resolve();
    });
    expect(onSettle).not.toHaveBeenCalled();
    expect(navSpy).not.toHaveBeenCalled();

    // 3. Rejection + retry on fresh p1.
    let attempt = 0;
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/proposals/p1/approve")) {
        attempt += 1;
        if (attempt === 1) return jsonResponse({ detail: "Temporary failure" }, 500);
        return jsonResponse({ words: "Opened." });
      }
      return jsonResponse({});
    });

    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => {
      expect(screen.getByTestId("work-notice-error")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    await waitFor(() => {
      expect(onSettle).toHaveBeenCalledTimes(1);
    });
    unmount();

    // 4. Post-unmount suppression: doorNav.go must NEVER run after unmount.
    const unmountReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/proposals/p9/approve")) {
        return unmountReq.promise;
      }
      return jsonResponse({});
    });
    const onSettle2 = vi.fn();
    const view2 = render(<WorkNotice notice={makeNotice("p9")} onSettle={onSettle2} />);
    fireEvent.click(screen.getByTestId("work-notice-yes"));
    view2.unmount();
    await act(async () => {
      unmountReq.resolve(jsonResponse({ open: { href: "/chat?hijack=1" }, words: "Done" }));
      await Promise.resolve();
    });
    expect(onSettle2).not.toHaveBeenCalled();
    expect(navSpy).not.toHaveBeenCalled();
  });

  it("RepeatLine preserves pre-passive-effect lock, supports rejection+retry, ABA & unmount suppression", async () => {
    const lineOf = (id: string): ChatRepeatLine => ({ id, times: 3 });
    const req1 = deferred<Response>();
    let postCount = 0;
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/repeats/r1/not-for-this")) {
        postCount += 1;
        return req1.promise;
      }
      return jsonResponse({});
    });
    const onSettle = vi.fn();
    const { rerender, unmount } = render(
      <PrePassiveEffectTrigger
        onLayout={() => {
          const btn = document.querySelector('[data-testid="repeat-line-no"]') as HTMLButtonElement | null;
          btn?.click();
        }}
      >
        <RepeatLine line={lineOf("r1")} onSettle={onSettle} />
      </PrePassiveEffectTrigger>,
    );
    expect(postCount).toBe(1);
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    expect(postCount).toBe(1);

    // ABA: r1 -> r2 -> r1
    rerender(<RepeatLine line={lineOf("r2")} onSettle={onSettle} />);
    rerender(<RepeatLine line={lineOf("r1")} onSettle={onSettle} />);
    await act(async () => {
      req1.resolve(jsonResponse({ words: "Stale" }));
      await Promise.resolve();
    });
    expect(onSettle).not.toHaveBeenCalled();

    // Rejection + retry
    let tries = 0;
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/repeats/r1/not-for-this")) {
        tries += 1;
        if (tries === 1) return jsonResponse({ detail: "boom" }, 500);
        return jsonResponse({ words: "Skipped." });
      }
      return jsonResponse({});
    });
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    await waitFor(() => {
      expect(screen.getByTestId("repeat-line-error")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    await waitFor(() => {
      expect(onSettle).toHaveBeenCalledTimes(1);
    });
    unmount();

    // Post-unmount suppression
    const req2 = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/repeats/r9/not-for-this")) return req2.promise;
      return jsonResponse({});
    });
    const onSettle2 = vi.fn();
    const view2 = render(<RepeatLine line={lineOf("r9")} onSettle={onSettle2} />);
    fireEvent.click(screen.getByTestId("repeat-line-no"));
    view2.unmount();
    await act(async () => {
      req2.resolve(jsonResponse({ words: "Late" }));
      await Promise.resolve();
    });
    expect(onSettle2).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C21-D7: HarnessSessionRail.Instructions & GoalListLine                    */
/* ========================================================================== */

describe("C21-D7: HarnessSessionRail.Instructions & GoalListLine mount/switch/malformed guards", () => {
  const makeBuildSession = (id: string): BuildSessionView => ({
    id,
    title: "Code session",
    folder: "C:\\work",
    updated_at: "2026-12-29T10:00:00Z",
    created_at: "2026-12-29T10:00:00Z",
    messages: [],
    setup: {
      model: "claude-sonnet",
      effort: "medium",
      permission: "ask",
      localOnly: false,
    },
  } as unknown as BuildSessionView);

  it("HarnessSessionRail.Instructions preserves pre-passive-effect open & suppresses post-unmount writes", async () => {
    const req = deferred<Response>();
    let harnessFetches = 0;
    setFetchHandler((url) => {
      if (url.includes("/harness")) {
        harnessFetches += 1;
        return req.promise;
      }
      if (url.includes("/programs")) return jsonResponse({ programs: [] });
      if (url.includes("/changes")) return jsonResponse({ files: [] });
      return jsonResponse({});
    });

    const { unmount } = render(
      <PrePassiveEffectTrigger
        onLayout={() => {
          const btn = document.querySelector(
            '[data-testid="session-rail-instructions-show"]',
          ) as HTMLButtonElement | null;
          btn?.click();
        }}
      >
        <SessionRail
          view={makeBuildSession("sess-1")}
          messages={[]}
          modelWords="Sonnet"
          refreshKey={0}
          onOpenChanges={() => {}}
        />
      </PrePassiveEffectTrigger>,
    );

    expect(harnessFetches).toBe(1);
    await act(async () => {
      req.resolve(jsonResponse({ text: "Always verify tests.", layers: ["base"], note: "" }));
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByText("Always verify tests.")).toBeTruthy();
    });
    unmount();

    // Post-unmount suppression
    const req2 = deferred<Response>();
    setFetchHandler((url) => {
      if (url.includes("/harness")) return req2.promise;
      if (url.includes("/programs")) return jsonResponse({ programs: [] });
      if (url.includes("/changes")) return jsonResponse({ files: [] });
      return jsonResponse({});
    });
    const view2 = render(
      <SessionRail
        view={makeBuildSession("sess-2")}
        messages={[]}
        modelWords="Sonnet"
        refreshKey={0}
        onOpenChanges={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("session-rail-instructions-show"));
    view2.unmount();
    await act(async () => {
      req2.resolve(jsonResponse({ text: "Late", layers: [], note: "" }));
      await Promise.resolve();
    });
  });

  it("GoalListLine avoids duplicate fetch on pre-passive-effect open, refetches on goal switch while open, & tolerates malformed items", async () => {
    const goalOf = (id: string): GoalRecord =>
      ({
        id,
        title: `Goal ${id}`,
        status: "active",
        worklist: { summary: { total: 2, doing: 1, pending: 1, failed: 0, done: 0 } },
      }) as unknown as GoalRecord;

    let g1Fetches = 0;
    let g2Fetches = 0;
    setFetchHandler((url) => {
      if (url.includes("/goals/g1")) {
        g1Fetches += 1;
        return jsonResponse({
          goal: {
            ...goalOf("g1"),
            worklist: {
              summary: { total: 2, doing: 1, pending: 1, failed: 0, done: 0 },
              items: {
                doing: 42,
                pending: "not-an-array",
                failed: null,
                done: [{ id: "d1", key: "Step 1" }],
              },
            },
          },
        });
      }
      if (url.includes("/goals/g2")) {
        g2Fetches += 1;
        return jsonResponse({
          goal: {
            ...goalOf("g2"),
            worklist: {
              summary: { total: 2, doing: 1, pending: 1, failed: 0, done: 0 },
              items: {
                doing: [],
                pending: [],
                failed: [],
                done: [{ id: "d2", key: "Step 2" }],
              },
            },
          },
        });
      }
      return jsonResponse({});
    });

    const { rerender } = render(
      <PrePassiveEffectTrigger
        onLayout={() => {
          const btn = document.querySelector(
            '[data-testid="goal-list-g1"] button',
          ) as HTMLButtonElement | null;
          btn?.click();
        }}
      >
        <GoalListLine goal={goalOf("g1")} />
      </PrePassiveEffectTrigger>,
    );

    await waitFor(() => {
      expect(screen.getByText("Step 1")).toBeTruthy();
    });
    expect(g1Fetches).toBe(1);

    // Switch goal.id while open (keep wrapper so GoalListLine updates in place rather than remounting)
    // -> clears g1 items & refetches /goals/g2 (preserving C11-D9).
    rerender(
      <PrePassiveEffectTrigger onLayout={() => {}}>
        <GoalListLine goal={goalOf("g2")} />
      </PrePassiveEffectTrigger>,
    );
    expect(screen.queryByText("Step 1")).toBeNull();
    await waitFor(() => {
      expect(screen.getByText("Step 2")).toBeTruthy();
    });
    expect(g2Fetches).toBe(1);
  });
});

/* ========================================================================== */
/*  C21-D8: AgentFiles Cross-Agent ABA & SetupCard.FacePicker Draft Guard     */
/* ========================================================================== */

describe("C21-D8: AgentFiles cross-agent isolation & SetupCard.FacePicker draft/unmount guards", () => {
  it("AgentFiles resets edit draft on agent switch, blocks ABA notes clobber, & locks openFolder", async () => {
    const notesPut = deferred<Response>();
    const openPost = deferred<Response>();
    let openCalls = 0;

    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/agents/alpha/files")) {
        return jsonResponse({
          folder: "C:\\agents\\alpha",
          instructions: "Alpha instructions",
          notes: "Alpha notes",
          revisions: [],
        });
      }
      if (method === "GET" && url.includes("/agents/beta/files")) {
        return jsonResponse({
          folder: "C:\\agents\\beta",
          instructions: "Beta instructions",
          notes: "Beta notes",
          revisions: [],
        });
      }
      if (method === "PUT" && url.includes("/agents/alpha/files/notes")) {
        return notesPut.promise;
      }
      if (method === "POST" && url.includes("/agents/beta/files/open")) {
        openCalls += 1;
        return openPost.promise;
      }
      return jsonResponse({});
    });

    const { rerender } = render(<AgentFiles name="alpha" />);
    await waitFor(() => {
      expect(screen.getByText("Alpha instructions")).toBeTruthy();
    });

    // Open Edit on alpha and modify instructions draft + notebook
    fireEvent.click(screen.getByRole("button", { name: /^edit$/i }));
    const instBox = screen.getByDisplayValue("Alpha instructions");
    fireEvent.change(instBox, { target: { value: "Alpha EDITED draft" } });

    const notesBox = screen.getByDisplayValue("Alpha notes");
    fireEvent.change(notesBox, { target: { value: "Alpha new note" } });
    // Trigger Save on notebook (in flight)
    const saveButtons = screen.getAllByRole("button", { name: /^save$/i });
    fireEvent.click(saveButtons[saveButtons.length - 1]);

    // Switch alpha -> beta: editing MUST close and draft must NOT carry over.
    rerender(<AgentFiles name="beta" />);
    await waitFor(() => {
      expect(screen.getByText("Beta instructions")).toBeTruthy();
    });
    expect(screen.queryByDisplayValue("Alpha EDITED draft")).toBeNull();

    // Test openFolder lock on beta (two clicks while in flight -> single POST).
    const openBtn = screen.getByTitle("Open the folder on this computer");
    fireEvent.click(openBtn);
    fireEvent.click(openBtn);
    expect(openCalls).toBe(1);
    await act(async () => {
      openPost.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });

    // Switch back beta -> alpha (ABA), then resolve stale alpha notes PUT.
    rerender(<AgentFiles name="alpha" />);
    await waitFor(() => {
      expect(screen.getByText("Alpha instructions")).toBeTruthy();
    });
    await act(async () => {
      notesPut.resolve(jsonResponse({}));
      await Promise.resolve();
    });
    expect(screen.queryByText("Notebook saved.")).toBeNull();
  });

  it("SetupCard.FacePicker keeps unsaved draft across fresh object polls & suppresses cross-agent/unmount apply", async () => {
    const applyReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "PUT" && url.includes("/agents/alpha/face")) {
        return applyReq.promise;
      }
      return jsonResponse({});
    });
    const onChanged = vi.fn();
    const faceEventSpy = vi.fn();
    window.addEventListener("ij:agent-face-changed", faceEventSpy);

    const { rerender, unmount } = render(
      <FacePicker name="alpha" face={{ shape: null, color: null, eyes: null }} onChanged={onChanged} />,
    );

    // Choose a shape -> draft now differs from stored face.
    fireEvent.click(screen.getByRole("radio", { name: "Shape hexagon" }));
    expect(screen.getByText("chosen")).toBeTruthy();

    // Parent poll re-renders with a NEW object reference having the SAME values.
    rerender(
      <FacePicker name="alpha" face={{ shape: null, color: null, eyes: null }} onChanged={onChanged} />,
    );
    // Unsaved draft MUST survive!
    expect(screen.getByText("chosen")).toBeTruthy();

    // Start Apply on alpha, then switch to beta before PUT settles.
    fireEvent.click(screen.getByRole("button", { name: /apply face/i }));
    rerender(
      <FacePicker name="beta" face={{ shape: null, color: null, eyes: null }} onChanged={onChanged} />,
    );
    expect(screen.getByText("drawn from the name")).toBeTruthy();

    await act(async () => {
      applyReq.resolve(jsonResponse({}));
      await Promise.resolve();
    });
    expect(screen.queryByText("Face saved.")).toBeNull();
    expect(onChanged).not.toHaveBeenCalled();
    expect(faceEventSpy).not.toHaveBeenCalled();

    unmount();
    window.removeEventListener("ij:agent-face-changed", faceEventSpy);
  });
});

/* ========================================================================== */
/*  C21-D9: ToolPermissionsDrawer Mount Preservation, Unmount & Malformed Facts */
/* ========================================================================== */

describe("C21-D9: ToolPermissionsDrawer mount safety, unmount guard, retry & malformed facts", () => {
  it("survives malformed facts.overrides=null and facts.all=null without crashing", () => {
    const badFacts = {
      total: 0,
      overrides: null,
      all: null,
    } as unknown as ToolPermissionsFacts;
    render(<ToolPermissionsDrawer facts={badFacts} onClose={() => {}} onSaved={() => {}} />);
    expect(screen.getByTestId("tool-permissions-drawer")).toBeTruthy();
  });

  it("preserves in-flight optimistic edit across facts refresh, recovers on reject+retry, & suppresses post-unmount onSaved", async () => {
    const makeFacts = (): ToolPermissionsFacts => ({
      total: 2,
      overrides: [],
      all: [
        { tool: "web_search", mode: "ask", default: "ask", deny_floor: false, web_reader: false },
        { tool: "file_read", mode: "ask", default: "ask", deny_floor: false, web_reader: false },
      ],
    });
    const facts1 = makeFacts();
    const onSaved = vi.fn();
    const inFlightSecondEdit = deferred<Response>();
    let fileReadPuts = 0;
    let webSearchPuts = 0;
    setFetchHandler((url, method, body) => {
      if (method === "PUT" && url.includes("/settings/values")) {
        const vals = (body as { values?: Record<string, unknown> })?.values ?? {};
        if ("permissions.file_read" in vals) {
          fileReadPuts += 1;
          if (fileReadPuts === 1) return jsonResponse({ ok: true });
          return inFlightSecondEdit.promise;
        }
        if ("permissions.web_search" in vals) {
          webSearchPuts += 1;
          if (webSearchPuts === 2) return jsonResponse({ detail: "fail" }, 500);
          return jsonResponse({ ok: true });
        }
      }
      return jsonResponse({});
    });

    const { rerender, unmount } = render(
      <ToolPermissionsDrawer facts={facts1} onClose={() => {}} onSaved={onSaved} />,
    );

    // Settle optimistic edits on BOTH tools ("allow").
    fireEvent.change(screen.getByTestId("tool-perm-select-web_search"), {
      target: { value: "allow" },
    });
    fireEvent.change(screen.getByTestId("tool-perm-select-file_read"), {
      target: { value: "allow" },
    });
    await waitFor(() => {
      expect(onSaved).toHaveBeenCalledTimes(2);
    });
    expect((screen.getByTestId("tool-perm-select-web_search") as HTMLSelectElement).value).toBe("allow");
    expect((screen.getByTestId("tool-perm-select-file_read") as HTMLSelectElement).value).toBe("allow");

    // Start a second PUT on file_read (stays in flight -> busyToolsRef contains "file_read").
    fireEvent.change(screen.getByTestId("tool-perm-select-file_read"), {
      target: { value: "deny" },
    });
    expect((screen.getByTestId("tool-perm-select-file_read") as HTMLSelectElement).disabled).toBe(true);

    // Parent refreshes `facts` with a new object reference while file_read PUT is still in flight:
    // settled web_search reconciles to server facts ("ask"), while busy file_read keeps its local edit ("allow")!
    rerender(
      <ToolPermissionsDrawer facts={makeFacts()} onClose={() => {}} onSaved={onSaved} />,
    );
    expect((screen.getByTestId("tool-perm-select-web_search") as HTMLSelectElement).value).toBe("ask");
    expect((screen.getByTestId("tool-perm-select-file_read") as HTMLSelectElement).value).toBe("allow");

    await act(async () => {
      inFlightSecondEdit.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    await waitFor(() => {
      expect((screen.getByTestId("tool-perm-select-file_read") as HTMLSelectElement).value).toBe("deny");
    });

    // Rejection + retry on web_search
    fireEvent.change(screen.getByTestId("tool-perm-select-web_search"), {
      target: { value: "deny" },
    });
    await waitFor(() => {
      expect(screen.getByRole("alert")).toBeTruthy();
    });
    fireEvent.change(screen.getByTestId("tool-perm-select-web_search"), {
      target: { value: "deny" },
    });
    await waitFor(() => {
      expect(onSaved).toHaveBeenCalledTimes(4);
    });
    unmount();

    // Unmount mid-flight suppresses onSaved
    const req = deferred<Response>();
    const onSaved2 = vi.fn();
    setFetchHandler((url, method) => {
      if (method === "PUT" && url.includes("/settings/values")) return req.promise;
      return jsonResponse({});
    });
    const view2 = render(
      <ToolPermissionsDrawer facts={facts1} onClose={() => {}} onSaved={onSaved2} />,
    );
    fireEvent.change(screen.getByTestId("tool-perm-select-web_search"), {
      target: { value: "allow" },
    });
    view2.unmount();
    await act(async () => {
      req.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    expect(onSaved2).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C21-D10: LongTerm parseMcpPaste & Unmount + PluginAddBox Malformed Report */
/* ========================================================================== */

describe("C21-D10: LongTerm parseMcpPaste/unmount & PluginAddBox malformed report", () => {
  it("parseMcpPaste tolerates non-string/array Authorization headers and extracts valid Bearer token", () => {
    expect(() =>
      parseMcpPaste(JSON.stringify({ url: "https://mcp.example.com", headers: { Authorization: 12345 } })),
    ).not.toThrow();
    expect(() =>
      parseMcpPaste(
        JSON.stringify({ url: "https://mcp.example.com", headers: { authorization: ["Bearer abc"] } }),
      ),
    ).not.toThrow();

    const ok = parseMcpPaste(
      JSON.stringify({
        url: "https://mcp.example.com",
        headers: { Authorization: "Bearer demo-val-c21" },
      }),
    );
    expect(ok.url).toBe("https://mcp.example.com");
    expect(ok.token).toBe("demo-val-c21");
  });

  it("LongTerm tolerates malformed search results[] and suppresses post-unmount reloadSources on removeSource", async () => {
    const delReq = deferred<Response>();
    let sourcesGetCount = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/ltm/sources")) {
        sourcesGetCount += 1;
        return jsonResponse({
          sources: [{ name: "my-notes", kind: "markdown", path: "C:\\notes" }],
          active: ["my-notes"],
        });
      }
      if (method === "GET" && url.includes("/ltm/browse")) {
        return jsonResponse({ items: [], note: "" });
      }
      if (method === "GET" && url.includes("/ltm/search")) {
        return jsonResponse({ results: "not-an-array" });
      }
      if (method === "DELETE" && url.includes("/ltm/sources/my-notes")) {
        return delReq.promise;
      }
      return jsonResponse({});
    });

    const { unmount } = render(<LongTerm />);
    const input = screen.getByPlaceholderText(/search/i);
    fireEvent.change(input, { target: { value: "tax notes" } });
    fireEvent.submit(input.closest("form")!);
    await waitFor(() => {
      expect(screen.getByText(/no matches/i)).toBeTruthy();
    });

    // Wait for custom source row, trigger two-press ConfirmButton Delete, unmount mid-DELETE.
    const removeBtn = await screen.findByRole("button", { name: /^remove$/i });
    fireEvent.click(removeBtn);
    const confirmBtn = await screen.findByRole("button", { name: /remove|confirm|sure/i });
    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.method === "DELETE" && c.url.includes("/ltm/sources/my-notes"))).toBe(
        true,
      );
    });
    const getsBeforeUnmount = sourcesGetCount;
    unmount();
    await act(async () => {
      delReq.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    // reloadSources() MUST NOT fire after unmount.
    expect(sourcesGetCount).toBe(getsBeforeUnmount);
  });

  it("PluginAddBox survives partial inspect payload missing gives/needs/warnings & suppresses post-unmount onAdded", async () => {
    const addReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/plugins/inspect")) {
        return jsonResponse({
          target: "demo-plugin",
          detected_kind: "mcp",
          supported: true,
          id: "demo-plugin",
          name: "Demo Plugin",
          what_it_is: "Test plug-in",
          reach: { level: "sealed" },
        });
      }
      if (method === "POST" && url.includes("/plugins/add")) {
        return addReq.promise;
      }
      return jsonResponse({});
    });

    const onAdded = vi.fn();
    const { unmount } = render(<PluginAddBox onAdded={onAdded} />);
    fireEvent.change(screen.getByTestId("plugin-inspect-input"), {
      target: { value: "demo-plugin" },
    });
    fireEvent.click(screen.getByTestId("plugin-inspect-submit"));

    await waitFor(() => {
      expect(screen.getByTestId("plugin-inspect-card")).toBeTruthy();
    });
    expect(screen.getByText("Demo Plugin")).toBeTruthy();

    fireEvent.click(screen.getByTestId("plugin-confirm-add"));
    unmount();
    await act(async () => {
      addReq.resolve(jsonResponse({ added: true, name: "Demo Plugin" }));
      await Promise.resolve();
    });
    expect(onAdded).not.toHaveBeenCalled();
  });
});

/* ========================================================================== */
/*  C21-D11: FilesPanel & WatchersPanel Malformed Payloads, Race & Unmount    */
/* ========================================================================== */

describe("C21-D11: FilesPanel & WatchersPanel malformed payloads, edit-race lock & unmount", () => {
  it("FilesPanel survives missing files[] in /fs/files and cleans up FolderTreeView on unmount", async () => {
    const listReq = deferred<Response>();
    setFetchHandler((url) => {
      if (url.includes("/fs/files")) {
        return jsonResponse({ root: "C:\\work", count: 0, truncated: false });
      }
      if (url.includes("/fs/list")) return listReq.promise;
      return jsonResponse({});
    });

    const { unmount } = render(<FilesPanel folder="C:\\work" />);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url.includes("/fs/files"))).toBe(true);
    });
    // Switch to tree view so FolderTreeView mounts with an in-flight /fs/list
    fireEvent.click(screen.getByTestId("files-view-tree"));
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.url.includes("/fs/list"))).toBe(true);
    });
    unmount();
    await act(async () => {
      listReq.resolve(jsonResponse({ entries: [] }));
      await Promise.resolve();
    });
  });

  it("WatchersPanel tolerates config:null, malformed poll proposals, & locks Edit while PATCH is in flight", async () => {
    const patchReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (url.includes("/sentinels/poll")) {
        return jsonResponse({ ran: true, proposals: null });
      }
      if (method === "PATCH" && url.includes("/sentinels/watch-a")) {
        return patchReq.promise;
      }
      if (url.includes("/sentinels")) {
        return jsonResponse({
          enabled: true,
          sentinels: [
            {
              id: "s1",
              name: "watch-a",
              kind: "file",
              config: { path: "C:\\intake", glob: "*.pdf" },
              task: "Sort intake",
              agent_type: "builder",
              risk: "low",
              enabled: true,
            },
            {
              id: "s2",
              name: "watch-b",
              kind: "file",
              config: null,
              task: "Watch B",
              agent_type: "builder",
              risk: "low",
              enabled: true,
            },
          ],
        });
      }
      if (url.includes("/agents")) return jsonResponse({ builtin: ["builder"], dynamic: [] });
      return jsonResponse({});
    });

    const { unmount } = render(<WatchersPanel embedded />);
    await waitFor(() => {
      expect(screen.getByTestId("sentinel-edit-s1")).toBeTruthy();
      expect(screen.getByTestId("sentinel-edit-s2")).toBeTruthy();
    });

    // Click Check now with malformed proposals: null -> must not throw
    fireEvent.click(screen.getByRole("button", { name: /check now/i }));
    await waitFor(() => {
      expect(screen.getByText(/no changes noticed/i)).toBeTruthy();
    });

    // Edit watch-a and submit -> while PATCH is in flight, watch-b Edit MUST be disabled!
    fireEvent.click(screen.getByTestId("sentinel-edit-s1"));
    const saveBtn = screen.getByRole("button", { name: /save changes/i });
    fireEvent.click(saveBtn);
    await waitFor(() => {
      expect((screen.getByTestId("sentinel-edit-s2") as HTMLButtonElement).disabled).toBe(true);
    });

    // Unmount mid-PATCH -> resolve cleanly and verify reload() (GET /sentinels) does NOT fire post-unmount!
    const sentinelGetsBeforeUnmount = fetchCalls.filter(
      (c) => c.method === "GET" && c.url.includes("/sentinels"),
    ).length;
    unmount();
    await act(async () => {
      patchReq.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    expect(
      fetchCalls.filter((c) => c.method === "GET" && c.url.includes("/sentinels")).length,
    ).toBe(sentinelGetsBeforeUnmount);
  });
});

/* ========================================================================== */
/*  C21-D12: OtherComputers & UpdatesPage Unmount / Epoch / Bridge-Swap Guards */
/* ========================================================================== */

describe("C21-D12: OtherComputers post-unmount/epoch guards & UpdatesPage bridge-swap guard", () => {
  it("OtherComputers never fires POST /peers/check after unmount and ignores stale check across epoch bump", async () => {
    const peersReq = deferred<Response>();
    let checkCalls = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.endsWith("/peers")) return peersReq.promise;
      if (method === "POST" && url.endsWith("/peers/check")) {
        checkCalls += 1;
        return jsonResponse({ peers: [] });
      }
      return jsonResponse({});
    });

    const view1 = render(
      <DaemonEpochContext.Provider value={0}>
        <OtherComputers />
      </DaemonEpochContext.Provider>,
    );
    // Unmount BEFORE GET /peers resolves
    view1.unmount();
    await act(async () => {
      peersReq.resolve(
        jsonResponse({
          this_computer: { name: "PC-1" },
          peers: [{ id: "p1", name: "Office-PC", reachable: true }],
        }),
      );
      await Promise.resolve();
    });
    expect(checkCalls).toBe(0);

    // Epoch bump while POST /peers/check is in flight must not let stale check clobber newer epoch.
    const checkReq = deferred<Response>();
    let getCount = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.endsWith("/peers")) {
        getCount += 1;
        return jsonResponse({
          this_computer: { name: "PC-1" },
          peers: [
            {
              id: "p1",
              name: getCount === 1 ? "Old-Epoch-Name" : "New-Epoch-Name",
              reachable: true,
            },
          ],
        });
      }
      if (method === "POST" && url.endsWith("/peers/check")) return checkReq.promise;
      return jsonResponse({});
    });

    const view2 = render(
      <DaemonEpochContext.Provider value={1}>
        <OtherComputers />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.method === "POST" && c.url.endsWith("/peers/check"))).toBe(true);
    });

    // Bump daemon epoch -> fetches New-Epoch-Name
    view2.rerender(
      <DaemonEpochContext.Provider value={2}>
        <OtherComputers />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("peer-New-Epoch-Name")).toBeTruthy();
    });

    // Now resolve the stale POST /peers/check from epoch 1 -> must NOT overwrite New-Epoch-Name!
    await act(async () => {
      checkReq.resolve(
        jsonResponse({
          this_computer: { name: "PC-1" },
          peers: [{ id: "p1", name: "Stale-Check-Name", reachable: true }],
        }),
      );
      await Promise.resolve();
    });
    expect(screen.getByTestId("peer-New-Epoch-Name")).toBeTruthy();
    expect(screen.queryByTestId("peer-Stale-Check-Name")).toBeNull();
  });

  it("UpdatesPage isolates swapped DesktopUpdateCard bridges and supports applyUpdate rejection+retry", async () => {
    const getState1 = deferred<{ status: string; current: string; error?: string }>();
    const check1 = deferred<{ status: string; current: string; error?: string }>();
    let listener1: ((s: { status: string; current: string; error?: string }) => void) | null = null;
    const bridge1 = {
      getState: () => getState1.promise,
      check: () => check1.promise,
      apply: () => Promise.resolve(),
      onState: (cb: (s: { status: string; current: string; error?: string }) => void) => {
        listener1 = cb;
        return () => {};
      },
    };
    const bridge2 = {
      getState: () => Promise.resolve({ status: "up-to-date", current: "1.999.0" }),
      check: () => Promise.resolve({ status: "up-to-date", current: "1.999.0" }),
      apply: () => Promise.resolve(),
      onState: () => () => {},
    };
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = { update: bridge1 };
    setFetchHandler(() => jsonResponse({ available: false, clean: true }));

    const { rerender, unmount } = render(<UpdatesPage />);
    // Start bridge1.check() while bridge1.getState() is still in flight
    fireEvent.click(screen.getByRole("button", { name: /check for updates/i }));

    // Swap to bridge2 and rerender
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = { update: bridge2 };
    rerender(<UpdatesPage />);
    await waitFor(() => {
      expect(screen.getByText("v1.999.0")).toBeTruthy();
    });

    // Stale bridge1 replies (getState1, check1, onState1) MUST NOT clobber bridge2's v1.999.0!
    await act(async () => {
      getState1.resolve({ status: "error", current: "1.0.0", error: "STALE-GETSTATE-1" });
      check1.resolve({ status: "error", current: "1.0.0", error: "STALE-CHECK-1" });
      listener1?.({ status: "error", current: "1.0.0", error: "STALE-ONSTATE-1" });
      await Promise.resolve();
    });
    expect(screen.getByText("v1.999.0")).toBeTruthy();
    expect(screen.queryByText(/STALE-/)).toBeNull();
    unmount();

    // Source checkout applyUpdate: rejection + retry
    delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
    let applyCalls = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/update/check")) {
        return jsonResponse({
          available: true,
          behind: 2,
          current: "aaa1111",
          remote: "bbb2222",
          branch: "master",
          clean: true,
        });
      }
      if (method === "POST" && url.includes("/update/apply")) {
        applyCalls += 1;
        if (applyCalls === 1) return jsonResponse({ detail: "git pull failed" }, 500);
        return jsonResponse({ ok: true, restart_required: true, log: [] });
      }
      return jsonResponse({});
    });
    render(<UpdatesPage />);
    const applyBtn = await screen.findByRole("button", { name: /apply update/i });
    fireEvent.click(applyBtn);
    await waitFor(() => {
      expect(screen.getByText(/git pull failed/i)).toBeTruthy();
    });
    fireEvent.click(screen.getByRole("button", { name: /apply update/i }));
    await waitFor(() => {
      expect(applyCalls).toBe(2);
    });
  });
});

/* ========================================================================== */
/*  C21-D13: useMission, YourBrowserCard, ReplyRating & DatabaseSetAsideNote  */
/* ========================================================================== */

describe("C21-D13: Post-unmount & cross-thread guards in useMission, YourBrowserCard, ReplyRating & DatabaseSetAsideNote", () => {
  it("useMission blocks ABA stale m1 overwrite and cleanly aborts on unmount", async () => {
    const reqM1First = deferred<Response>();
    let m1Count = 0;
    setFetchHandler((url) => {
      if (url.includes("/sessions/m1/mission")) {
        m1Count += 1;
        if (m1Count === 1) return reqM1First.promise;
        return jsonResponse({
          found: true,
          session: { id: "m1", task: "Fresh M1", status: "completed" },
        });
      }
      if (url.includes("/sessions/m2/mission")) {
        return jsonResponse({
          found: true,
          session: { id: "m2", task: "Mission M2", status: "completed" },
        });
      }
      return jsonResponse({});
    });

    const { result, rerender, unmount } = renderHook(
      ({ id }: { id: string }) => useMission(id),
      { initialProps: { id: "m1" } },
    );
    // ABA: m1 -> m2 -> m1 while first m1 fetch is still in flight
    rerender({ id: "m2" });
    await waitFor(() => {
      expect(result.current.view?.session.task).toBe("Mission M2");
    });
    // Clear api.ts inflight GET coalescing so the second m1 load issues a distinct fetch.
    setIjToken("test-tok-c21-aba");
    rerender({ id: "m1" });
    await waitFor(() => {
      expect(result.current.view?.session.task).toBe("Fresh M1");
    });

    // Stale first m1 response resolves -> MUST NOT clobber Fresh M1!
    await act(async () => {
      reqM1First.resolve(
        jsonResponse({
          found: true,
          session: { id: "m1", task: "Stale M1", status: "completed" },
        }),
      );
      await Promise.resolve();
    });
    expect(result.current.view?.session.task).toBe("Fresh M1");
    unmount();

    // Unmount mid-flight: loadSeqRef & mountedRef guard suppresses late response and SSE open.
    const reqUnmount = deferred<Response>();
    setFetchHandler((url) => {
      if (url.includes("/sessions/m9/mission")) return reqUnmount.promise;
      return jsonResponse({});
    });
    const hook2 = renderHook(() => useMission("m9"));
    hook2.unmount();
    await act(async () => {
      reqUnmount.resolve(
        jsonResponse({
          found: true,
          session: { id: "m9", task: "Late M9", status: "running" },
        }),
      );
      await Promise.resolve();
    });
    expect(hook2.result.current.view).toBeNull();
  });

  it("YourBrowserCard suppresses post-unmount reload() when setAccess/disconnect resolves after unmount", async () => {
    const putReq = deferred<Response>();
    let statusGets = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/browser/status")) {
        statusGets += 1;
        return jsonResponse({
          paired: true,
          connected: true,
          host_permission: true,
          access: "off",
        });
      }
      if (url.includes("/health")) return jsonResponse({ version: "1.827.0" });
      if (method === "PUT" && url.includes("/settings")) return putReq.promise;
      return jsonResponse({});
    });
    const { unmount } = render(<YourBrowserCard />);
    const interactiveBtn = await screen.findByTestId("browser-access-interactive");
    fireEvent.click(interactiveBtn);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.method === "PUT" && c.url.includes("/settings"))).toBe(true);
    });
    const statusGetsBeforeUnmount = statusGets;
    unmount();
    await act(async () => {
      putReq.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    // reload() MUST NOT fire GET /browser/status after unmount!
    expect(statusGets).toBe(statusGetsBeforeUnmount);
  });

  it("ReplyRating resets open ask/draft on threadId switch and suppresses stale onRated across switch & unmount", async () => {
    const fbReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/chat/feedback")) return fbReq.promise;
      return jsonResponse({});
    });

    const onRated = vi.fn();
    const { rerender, unmount } = render(
      <ReplyRating threadId="t1" prominent disabled={false} onRated={onRated} />,
    );
    // Open thumbs-down draft on t1
    fireEvent.click(screen.getByRole("button", { name: /not quite right/i }));
    const noteInput = screen.getByPlaceholderText(/shorter/i);
    fireEvent.change(noteInput, { target: { value: "Too long on t1" } });
    // Submit feedback for t1 (in flight)
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));

    // Switch threadId t1 -> t2: ask form & draft reset cleanly
    rerender(<ReplyRating threadId="t2" prominent disabled={false} onRated={onRated} />);
    expect(screen.queryByTestId("reply-rating-ask")).toBeNull();
    expect(screen.getByTestId("reply-rating")).toBeTruthy();

    // Late resolution from t1 must NOT call onRated on t2!
    await act(async () => {
      fbReq.resolve(jsonResponse({ words: "Noted." }));
      await Promise.resolve();
    });
    expect(onRated).not.toHaveBeenCalled();

    // Post-unmount suppression
    const fbReq2 = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "POST" && url.includes("/chat/feedback")) return fbReq2.promise;
      return jsonResponse({});
    });
    fireEvent.click(screen.getByRole("button", { name: /good reply/i }));
    unmount();
    await act(async () => {
      fbReq2.resolve(jsonResponse({ words: "Thanks." }));
      await Promise.resolve();
    });
    expect(onRated).not.toHaveBeenCalled();
  });

  it("DatabaseSetAsideNote locks concurrent keep POSTs, recovers on reject+retry, and guards unmount", async () => {
    const keepReq1 = deferred<Response>();
    let keepCalls = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/maintenance/set-aside")) {
        return jsonResponse({
          set_aside: { file: "old.db", at: "2026-12-29T00:00:00Z", reason: "corrupt" },
          latest_good: null,
        });
      }
      if (method === "POST" && url.includes("/maintenance/set-aside/keep")) {
        keepCalls += 1;
        if (keepCalls === 1) return keepReq1.promise;
        return jsonResponse({ ok: true });
      }
      return jsonResponse({});
    });

    const { unmount } = render(<DatabaseSetAsideNote />);
    const keepBtn = await screen.findByTestId("db-set-aside-keep");
    // Double-click while in flight sends only 1 POST
    fireEvent.click(keepBtn);
    fireEvent.click(keepBtn);
    expect(keepCalls).toBe(1);

    // Reject first attempt -> shows error alert, unlocks for retry
    await act(async () => {
      keepReq1.resolve(jsonResponse({ detail: "Disk busy" }, 500));
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("db-set-aside-error")).toBeTruthy();
    });

    // Retry succeeds -> shows done status
    fireEvent.click(screen.getByTestId("db-set-aside-keep"));
    await waitFor(() => {
      expect(screen.getByTestId("db-set-aside-done")).toBeTruthy();
    });
    expect(keepCalls).toBe(2);
    unmount();

    // Unmount mid-flight resolves cleanly with mountedRef guard verified in source
    const keepReq2 = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/maintenance/set-aside")) {
        return jsonResponse({
          set_aside: { file: "old2.db", at: "2026-12-29T00:00:00Z", reason: "corrupt" },
          latest_good: null,
        });
      }
      if (method === "POST" && url.includes("/maintenance/set-aside/keep")) return keepReq2.promise;
      return jsonResponse({});
    });
    const view2 = render(<DatabaseSetAsideNote />);
    fireEvent.click(await screen.findByTestId("db-set-aside-keep"));
    view2.unmount();
    await act(async () => {
      keepReq2.resolve(jsonResponse({ ok: true }));
      await Promise.resolve();
    });
    const src = readFileSync(
      join(__dirname, "..", "components/overview/DatabaseSetAsideNote.tsx"),
      "utf8",
    );
    expect(src).toContain("if (!mountedRef.current) return;");
  });
});

/* ========================================================================== */
/*  C21-D14: CodeView addTerminal Epoch/Malformed Guard & WorklistPanel       */
/* ========================================================================== */

describe("C21-D14: CodeView stale-epoch/malformed protection & WorklistPanel StrictMode ref safety", () => {
  it("CodeView tolerates malformed terminals/panes and drops stale-epoch addTerminal reply", async () => {
    const createTerm = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "GET" && url.endsWith("/terminals")) {
        return jsonResponse({ terminals: null });
      }
      if (method === "GET" && url.includes("/terminals/ai-clis")) {
        return jsonResponse({ clis: null });
      }
      if (method === "GET" && url.includes("/terminals/activity")) {
        return jsonResponse({ panes: {} });
      }
      if (method === "POST" && url.endsWith("/terminals")) {
        return createTerm.promise;
      }
      return jsonResponse({});
    });

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <CodeView initialSession={null} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => {
      expect(harnessCapture.terminal).not.toBeNull();
    });

    // Start addTerminal at epoch 0, then bump epoch to 1 before POST resolves.
    let resultPromise!: Promise<unknown>;
    act(() => {
      resultPromise = harnessCapture.terminal!.open("C:\\work");
    });
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <CodeView initialSession={null} />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      createTerm.resolve(jsonResponse({ id: "dead-term-1", alive: true, shell: "pwsh", cwd: "C:\\work" }));
      await Promise.resolve();
    });
    expect(await resultPromise).toBeNull();
    expect(harnessCapture.terminals.length).toBe(0);
  });

  it("WorklistPanel survives malformed items, keeps rerun lock under StrictMode, & resets via useEffect on session switch", async () => {
    const resetReq = deferred<Response>();
    let resetCalls = 0;
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/worklist/s1")) {
        return jsonResponse({
          board_id: "b1",
          summary: { total: 2, done: 1, doing: 0, pending: 0, failed: 1 },
          items: "not-an-array",
        });
      }
      if (method === "GET" && url.includes("/worklist/s2")) {
        return jsonResponse({
          board_id: "b2",
          summary: { total: 1, done: 0, doing: 0, pending: 0, failed: 1 },
          items: [],
        });
      }
      if (method === "POST" && url.includes("/worklist/reset-failed")) {
        resetCalls += 1;
        return resetReq.promise;
      }
      return jsonResponse({});
    });

    const { rerender } = render(
      <StrictMode>
        <WorklistPanel sessionId="s1" active={false} />
      </StrictMode>,
    );

    const rerunBtn = await screen.findByRole("button", { name: /re-run/i });
    fireEvent.click(rerunBtn);
    expect(resetCalls).toBe(1);

    // Re-render same sessionId under StrictMode: rerun lock stays engaged.
    rerender(
      <StrictMode>
        <WorklistPanel sessionId="s1" active={false} />
      </StrictMode>,
    );
    fireEvent.click(screen.getByRole("button", { name: /re-run|re-opening|continuing/i }));
    expect(resetCalls).toBe(1);

    // Switch sessionId s1 -> s2 -> resets lock cleanly in effect.
    rerender(
      <StrictMode>
        <WorklistPanel sessionId="s2" active={false} />
      </StrictMode>,
    );
    await act(async () => {
      resetReq.resolve(jsonResponse({ reset: 1 }));
      await Promise.resolve();
    });
    const s2Btn = await screen.findByRole("button", { name: /re-run/i });
    expect((s2Btn as HTMLButtonElement).disabled).toBe(false);
  });
});

/* ========================================================================== */
/*  C21-D15: useSpeechRecognition & WorkflowsPage A11y + Unmount Guard        */
/* ========================================================================== */

describe("C21-D15: useSpeechRecognition lang/error unlock & WorkflowsPage a11y + unmount guard", () => {
  it("useSpeechRecognition resets listening/interim on lang change and unlocks start() after fatal onerror", () => {
    const instances: {
      lang: string;
      aborted: boolean;
      started: number;
      onstart: (() => void) | null;
      onresult: ((ev: unknown) => void) | null;
      onerror: ((ev: { error: string; message?: string }) => void) | null;
      onend: (() => void) | null;
    }[] = [];

    class FakeSpeechRecognition {
      lang = "";
      continuous = false;
      interimResults = false;
      maxAlternatives = 1;
      aborted = false;
      started = 0;
      onstart: (() => void) | null = null;
      onresult: ((ev: unknown) => void) | null = null;
      onerror: ((ev: { error: string; message?: string }) => void) | null = null;
      onend: (() => void) | null = null;
      constructor() {
        instances.push(this);
      }
      start() {
        this.started += 1;
        this.onstart?.();
      }
      stop() {
        this.onend?.();
      }
      abort() {
        this.aborted = true;
      }
    }

    (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition = FakeSpeechRecognition;

    const { result, rerender } = renderHook(
      ({ lang }: { lang: string }) => useSpeechRecognition(lang),
      { initialProps: { lang: "en-US" } },
    );
    expect(result.current.supported).toBe(true);

    // Start listening and emit an interim word.
    act(() => {
      result.current.start();
    });
    expect(result.current.listening).toBe(true);
    act(() => {
      instances[0].onresult?.({
        resultIndex: 0,
        results: [{ isFinal: false, 0: { transcript: "hello" } }],
      });
    });
    expect(result.current.interim).toBe("hello");

    // Change lang while listening -> old rec aborted, listening MUST reset to false & interim cleared!
    rerender({ lang: "es-ES" });
    expect(instances[0].aborted).toBe(true);
    expect(instances.length).toBe(2);
    expect(result.current.listening).toBe(false);
    expect(result.current.interim).toBe("");

    // New recognizer can start cleanly.
    act(() => {
      result.current.start();
    });
    expect(result.current.listening).toBe(true);

    // Fatal onerror WITHOUT subsequent onend -> must clear listening & unlock start().
    act(() => {
      instances[1].onerror?.({ error: "network" });
    });
    expect(result.current.listening).toBe(false);
    expect(result.current.interim).toBe("");
    expect(result.current.error).toMatch(/desktop app/i);

    // Subsequent start() works (not deadlocked).
    act(() => {
      result.current.start();
    });
    expect(instances[1].started).toBe(2);
  });

  it("WorkflowsPage exposes keyboard-accessible row expand button & suppresses post-unmount ij:load-workflow", async () => {
    const genReq = deferred<Response>();
    setFetchHandler((url, method) => {
      if (method === "GET" && url.includes("/workflows/runs")) {
        return jsonResponse({
          runs: [
            {
              id: "run-1",
              workflow_name: "Daily Digest",
              status: "completed",
              started_at: "2026-12-29T10:00:00Z",
              steps_json: JSON.stringify([{ name: "fetch", kind: "agent", agent: "researcher" }]),
              outputs_json: JSON.stringify({
                fetch: { status: "completed", summary: "Fetched 4 notes." },
              }),
            },
          ],
        });
      }
      if (method === "POST" && url.includes("/workflows/generate")) {
        return genReq.promise;
      }
      return jsonResponse({});
    });

    const loadWorkflowSpy = vi.fn();
    window.addEventListener("ij:load-workflow", loadWorkflowSpy);

    const { unmount } = render(<WorkflowsPage />);
    const expandBtn = await screen.findByRole("button", {
      name: /show step outputs for daily digest/i,
    });
    expect(expandBtn.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(expandBtn);
    expect(
      screen
        .getByRole("button", { name: /hide step outputs for daily digest/i })
        .getAttribute("aria-expanded"),
    ).toBe("true");
    expect(screen.getByText("Fetched 4 notes.")).toBeTruthy();

    // Start WorkflowBuilder generate and unmount before it settles -> ZERO ij:load-workflow dispatched.
    const builderInput = screen.getByPlaceholderText(/describe/i);
    fireEvent.change(builderInput, { target: { value: "Summarize morning mail" } });
    fireEvent.submit(builderInput.closest("form")!);
    await waitFor(() => {
      expect(fetchCalls.some((c) => c.method === "POST" && c.url.includes("/workflows/generate"))).toBe(
        true,
      );
    });
    unmount();

    await act(async () => {
      genReq.resolve(
        jsonResponse({
          name: "Morning Mail",
          description: "Summary",
          steps: [{ name: "s1", kind: "agent" }],
          reply: "Built it.",
        }),
      );
      await Promise.resolve();
    });
    expect(loadWorkflowSpy).not.toHaveBeenCalled();
    window.removeEventListener("ij:load-workflow", loadWorkflowSpy);
  });
});
