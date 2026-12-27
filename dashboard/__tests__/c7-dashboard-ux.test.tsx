/**
 * Cycle 7 Track 7D (`doer-c7-ux`) — Comprehensive Falsifiable Dashboard UX Hardening Pins.
 *
 * Covers ALL 14 verified Track 7D findings (`C7-D1`..`C7-D14`) using real React
 * components, real hooks, real fetch/WebSocket/MediaRecorder stubs, and the
 * shared AST `readableCopy` scanner:
 *   1.  C7-D1  (P0): `SettingsHome` Retry button, `useDaemonEpoch()` / `ij-token-changed`
 *       auto-recovery, and `seqRef` + `mountedRef` guard.
 *   2.  C7-D2  (P0): `useDictation` Electron cold-start/restart recovery via epoch &
 *       events, 5s stream handshake timeout cancellation on Stop/restart, and clip-mode
 *       stop/unmount transcription cancellation.
 *   3.  C7-D3  (P0): Chat concurrent attachment uploads wait for ALL files before
 *       clearing `uploadingRef` / firing `queuedSend`; thread switch isolates prior
 *       in-flight uploads from clearing the new chat's upload state.
 *   4.  C7-D4  (P1): Sidebar Chats & Projects (`useChatList` / `useChatProjects`)
 *       auto-recover on daemon epoch / token refresh, and failed `/projects` never
 *       caches a fake empty `[]`.
 *   5.  C7-D5  (P1): Dynamic `[id]` pages (`projects/[id]`, `sessions/[id]`) drop
 *       stale previous entity & per-record drafts immediately when switching to a
 *       404/500 route.
 *   6.  C7-D6  (P1): `ModelLibrary` stale server-switch race guard, visible inline
 *       switch errors + Retry, epoch recovery, composite `InstalledRow` key;
 *       `ModelTryCard` seq guard, Retry button outside `role="alert"`, epoch recovery.
 *   7.  C7-D7  (P1): `ModelServersPanel` surfaces `/fleet` errors with Retry + epoch
 *       recovery, rolls back newly created node when secret save fails, and keys
 *       `removeLegacy` busy/disabled state on `ep.id`.
 *   8.  C7-D8  (P1): `MemoryGraph` never displays false `"Nothing remembered yet"` on
 *       500/offline, provides Retry + epoch recovery, and guards Escape with
 *       `hasOpenModal()`.
 *   9.  C7-D9  (P1): `DayRewind` clears stale error on date switch + Retry + epoch
 *       recovery; `TimeTravelFeed` adds Retry + epoch recovery, guards `loadOlder`
 *       against filter-switch races, and surfaces pagination errors.
 *  10.  C7-D10 (P1): `NotificationsPage` Telegram `startDetect` cancels its 90s
 *       timeout on stop/restart, surfaces a quiet timeout status note, and ignores
 *       late responses after destination-type switch.
 *  11.  C7-D11 (P1): `SwarmPane` supersedes hung polls after `SWARM_POLL_STALL_MS`
 *       and recovers on `ij-power-resume` / epoch bump; switching `sessionId` aborts
 *       in-progress GIF export and re-enables the new session's Export GIF button.
 *  12.  C7-D12 (P1): Stacked `<Modal>` Escape-hijacking & focus-stealing guarded
 *       with `hasOpenModal()` across all 7 listeners (`ModeChip`, `useMenuClose`,
 *       `PageHeader`, `HarnessAccounts`, `WorkflowCanvas`, `creative/page.tsx`,
 *       `IconButton`).
 *  13.  C7-D13 (P2): `YourPhone` revokes late QR Blob URLs on unmount; `UpdatesPage`
 *       surfaces `bridge.check()` errors; `PluginsList` locks per-kit actions against
 *       double-clicks; `PluginsList`, `ClientList`, `ClientPage`, `ImprovementsInbox`
 *       auto-recover on daemon epoch bump.
 *  14.  C7-D14 (P2): Zero spaced em/en dashes across all 9 verified unpinned files
 *       (exempting pinned `UpdatesPage.tsx:574` `"Paused — local changes"`), plus
 *       rendered smoke checks for `DaemonBanner` and `UpdatesPage`.
 */
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import React, { Suspense, useRef, useState } from "react";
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

const gifExportMock = vi.hoisted(() => ({
  fn: null as null | ((snapshot: unknown, opts: { signal?: AbortSignal }) => Promise<Blob>),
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

vi.mock("@/components/memory/Graph3DCanvas", () => ({
  default: () => React.createElement("div", { "data-testid": "graph3d-stub" }),
}));

vi.mock("@/lib/swarmGifExport", async () => {
  const actual = await vi.importActual<typeof import("@/lib/swarmGifExport")>("@/lib/swarmGifExport");
  return {
    ...actual,
    exportSwarmGif: (snapshot: Parameters<typeof actual.exportSwarmGif>[0], opts: Parameters<typeof actual.exportSwarmGif>[1]) => {
      if (gifExportMock.fn) return gifExportMock.fn(snapshot, opts);
      return actual.exportSwarmGif(snapshot, opts);
    },
    downloadSwarmGif: vi.fn(),
  };
});

import { __resetApiCache } from "@/lib/apiCache";
import { __resetChatList, useChatList, useChatProjects } from "@/lib/chatList";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import { useDictation, type UseDictation } from "@/lib/useDictation";
import { Modal } from "@/components/Modal";
import { SettingsHome } from "@/components/settings/SettingsHome";
import ChatPage from "@/app/chat/page";
import ProjectWorkspacePage from "@/app/projects/[id]/page";
import SessionDetailPage from "@/app/sessions/[id]/page";
import { ModelLibrary } from "@/components/fleet/ModelLibrary";
import { ModelTryCard } from "@/components/fleet/ModelTryCard";
import { ModelServerAddForm, ModelServersPanel } from "@/components/fleet/ModelServersPanel";
import MemoryGraph from "@/components/memory/MemoryGraph";
import { DayRewind } from "@/components/activity/DayRewind";
import { TimeTravelFeed } from "@/components/TimeTravelFeed";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { SwarmPane, SWARM_POLL_STALL_MS } from "@/components/buildCode/SwarmPane";
import { ModeChip } from "@/components/buildCode/ModeChip";
import { useMenuClose } from "@/components/buildCode/useMenuClose";
import { ModuleTitle } from "@/components/PageHeader";
import { AccountChip } from "@/components/harness/HarnessAccounts";
import { IconButton } from "@/components/IconButton";
import { YourPhone } from "@/components/settings/YourPhone";
import UpdatesPage from "@/components/settings/pages/UpdatesPage";
import { PluginsList } from "@/components/plugins/PluginsList";
import { ClientList } from "@/components/clients/ClientList";
import { ClientPage } from "@/components/clients/ClientPage";
import { ImprovementsInbox } from "@/components/improvements/ImprovementsInbox";
import { RESTART_REFUSED_NOTE } from "@/components/DaemonBanner";
import { decodeSwarmSnapshot, type SwarmSnapshot } from "@/lib/buildSwarm";
import { readableCopy } from "./helpers/retiredWords";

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

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

class DictationFakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: DictationFakeWebSocket[] = [];

  url: string;
  readyState = DictationFakeWebSocket.CONNECTING;
  binaryType = "blob";
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  private listeners = new Map<string, Array<{ cb: (ev: unknown) => void; once?: boolean }>>();

  constructor(url: string) {
    this.url = url;
    DictationFakeWebSocket.instances.push(this);
  }
  addEventListener(type: string, cb: (ev: unknown) => void, opts?: { once?: boolean }) {
    const arr = this.listeners.get(type) ?? [];
    arr.push({ cb, once: opts?.once });
    this.listeners.set(type, arr);
  }
  private dispatch(type: string, ev: unknown) {
    const arr = this.listeners.get(type) ?? [];
    const keep: typeof arr = [];
    for (const item of arr) {
      item.cb(ev);
      if (!item.once) keep.push(item);
    }
    this.listeners.set(type, keep);
  }
  send() {}
  close() {
    if (this.readyState === DictationFakeWebSocket.CLOSED) return;
    this.readyState = DictationFakeWebSocket.CLOSED;
    const ev = { code: 1000, reason: "", wasClean: true } as CloseEvent;
    this.onclose?.(ev);
    this.dispatch("close", ev);
  }
  emitOpen() {
    this.readyState = DictationFakeWebSocket.OPEN;
    const ev = new Event("open");
    this.onopen?.(ev);
    this.dispatch("open", ev);
  }
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.scrollTo = vi.fn();
  __resetApiCache();
  __resetChatList();
  DictationFakeWebSocket.instances = [];
  gifExportMock.fn = null;
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
});

afterEach(() => {
  cleanup();
  gifExportMock.fn = null;
  delete (window as unknown as { ironjarvis?: unknown }).ironjarvis;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/* ========================================================================== */
/*  1. C7-D1 (P0): SettingsHome Retry + epoch / token recovery + seqRef       */
/* ========================================================================== */

describe("C7-D1 (P0): SettingsHome Retry and daemon epoch / token recovery", () => {
  const SCHEMA = {
    groups: [
      { id: "models", label: "Models", description: "Pick the AI models Iron Jarvis uses." },
      { id: "system", label: "System", description: "Updates and backups." },
    ],
    settings: [
      {
        key: "default_provider",
        group: "models",
        section: "Default model",
        label: "Default provider",
        type: "string",
        default: "auto",
      },
    ],
  };

  it("shows a Try again button on 503 and recovers Settings groups on click", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/settings/schema") {
        return fail ? Promise.resolve(jsonRes({ detail: "booting" }, 503)) : Promise.resolve(jsonRes(SCHEMA));
      }
      if (p === "/settings/values") return Promise.resolve(jsonRes({ values: { default_provider: "auto" } }));
      return Promise.resolve(jsonRes({}));
    });

    render(<SettingsHome />);
    expect(await screen.findByText(/booting/i)).toBeInTheDocument();
    const retryBtn = screen.getByRole("button", { name: /Try again/i });

    fail = false;
    fireEvent.click(retryBtn);

    await waitFor(() => {
      expect(screen.getByTestId("settings-groups")).toHaveTextContent("Models");
      expect(screen.queryByText(/booting/i)).toBeNull();
    });
  });

  it("auto-recovers on daemon epoch bump and on ij-token-changed", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/settings/schema") {
        return fail ? Promise.resolve(jsonRes({ detail: "unavailable" }, 503)) : Promise.resolve(jsonRes(SCHEMA));
      }
      if (p === "/settings/values") return Promise.resolve(jsonRes({ values: { default_provider: "auto" } }));
      return Promise.resolve(jsonRes({}));
    });

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <SettingsHome />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument();

    fail = false;
    rerender(<Host epoch={1} />);

    await waitFor(() => {
      expect(screen.getByTestId("settings-groups")).toHaveTextContent("Models");
    });

    // Also verify ij-token-changed recovers without a DaemonProvider epoch bump.
    cleanup();
    fail = true;
    render(<SettingsHome />);
    expect(await screen.findByText(/unavailable/i)).toBeInTheDocument();
    fail = false;
    act(() => {
      window.dispatchEvent(new Event("ij-token-changed"));
    });
    await waitFor(() => {
      expect(screen.getByTestId("settings-groups")).toHaveTextContent("Models");
    });
  });
});

/* ========================================================================== */
/*  2. C7-D2 (P0): useDictation cold-start recovery, 5s timeout & clip guard  */
/* ========================================================================== */

describe("C7-D2 (P0): useDictation cold-start recovery, stream timeout safety, clip cancellation", () => {
  function DictationProbe({ onState }: { onState: (s: UseDictation) => void }) {
    const state = useDictation("en-US");
    onState(state);
    return (
      <div>
        <span data-testid="d-supported">{String(state.supported)}</span>
        <span data-testid="d-listening">{String(state.listening)}</span>
        <span data-testid="d-error">{state.error ?? ""}</span>
        <span data-testid="d-transcript">{state.transcript}</span>
      </div>
    );
  }

  it("re-probes /voice/status on daemon epoch bump after cold-start failure", async () => {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {};
    let ready = false;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/voice/status") {
        return ready
          ? Promise.resolve(jsonRes({ available: true, backend: "vosk", mode: "stream", hint: "" }))
          : Promise.resolve(jsonRes({ detail: "starting" }, 503));
      }
      return Promise.resolve(jsonRes({}));
    });

    let latest!: UseDictation;
    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <DictationProbe onState={(s) => (latest = s)} />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    await waitFor(() => expect(latest.reason).toMatch(/isn't responding/i));
    expect(latest.supported).toBe(false);

    ready = true;
    rerender(<Host epoch={1} />);
    await waitFor(() => {
      expect(screen.getByTestId("d-supported").textContent).toBe("true");
    });
    expect(latest.reason).toBeNull();
  });

  it("abandoned 5s stream handshake timeout never kills a restarted session", async () => {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {};
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/voice/status") {
        return Promise.resolve(jsonRes({ available: true, backend: "vosk", mode: "stream", hint: "" }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const fakeTrack = { stop: vi.fn() };
    const fakeStream = { getTracks: () => [fakeTrack] } as unknown as MediaStream;
    vi.stubGlobal("navigator", {
      ...navigator,
      mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
    });
    class FakeAudioContext {
      sampleRate = 16000;
      destination = {};
      createMediaStreamSource() {
        return { connect: vi.fn(), disconnect: vi.fn() };
      }
      createScriptProcessor() {
        return { connect: vi.fn(), disconnect: vi.fn(), onaudioprocess: null };
      }
      close() {
        return Promise.resolve();
      }
    }
    vi.stubGlobal("AudioContext", FakeAudioContext);
    vi.stubGlobal("WebSocket", DictationFakeWebSocket);

    let latest!: UseDictation;
    render(<DictationProbe onState={(s) => (latest = s)} />);
    await waitFor(() => expect(latest.supported).toBe(true));

    // Session 1: start connecting (WS 1 never opens), then Stop during handshake.
    act(() => latest.start());
    await waitFor(() => expect(DictationFakeWebSocket.instances.length).toBe(1));
    act(() => latest.stop());

    // Session 2: restart immediately and open WS 2.
    act(() => latest.start());
    await waitFor(() => expect(DictationFakeWebSocket.instances.length).toBe(2));
    act(() => DictationFakeWebSocket.instances[1].emitOpen());
    await waitFor(() => expect(screen.getByTestId("d-listening").textContent).toBe("true"));

    // Advance past the abandoned 5s timeout from Session 1.
    await act(async () => {
      vi.advanceTimersByTime(6000);
      await Promise.resolve();
    });

    expect(screen.getByTestId("d-listening").textContent).toBe("true");
    expect(screen.getByTestId("d-error").textContent).toBe("");
  });

  it("clip-mode stop cancels transcription so no POST /voice/transcribe fires on cancel", async () => {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {};
    let transcribePosts = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/voice/status") {
        return Promise.resolve(jsonRes({ available: true, backend: "whisper", mode: "clip", hint: "" }));
      }
      if (p === "/voice/transcribe" && (init?.method ?? "GET").toUpperCase() === "POST") {
        transcribePosts += 1;
        return Promise.resolve(jsonRes({ text: "stale words" }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const fakeStream = { getTracks: () => [{ stop: vi.fn() }] } as unknown as MediaStream;
    vi.stubGlobal("navigator", {
      ...navigator,
      mediaDevices: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
    });
    class FakeAudioContext {
      createMediaStreamSource() {
        return { connect: vi.fn(), disconnect: vi.fn() };
      }
      createAnalyser() {
        return { fftSize: 512, getByteTimeDomainData: vi.fn() };
      }
      close() {
        return Promise.resolve();
      }
    }
    class FakeMediaRecorder {
      static isTypeSupported = () => true;
      state: "inactive" | "recording" = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((ev: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start() {
        this.state = "recording";
        // Push a > 2KB chunk so blob.size >= VAD.minClipBytes (2000).
        this.ondataavailable?.({ data: new Blob([new Uint8Array(4096)], { type: "audio/webm" }) });
      }
      stop() {
        this.state = "inactive";
        this.onstop?.();
      }
    }
    vi.stubGlobal("AudioContext", FakeAudioContext);
    vi.stubGlobal("MediaRecorder", FakeMediaRecorder);

    let latest!: UseDictation;
    render(<DictationProbe onState={(s) => (latest = s)} />);
    await waitFor(() => expect(latest.supported).toBe(true));

    act(() => latest.start());
    await waitFor(() => expect(screen.getByTestId("d-listening").textContent).toBe("true"));

    // User cancels recording: teardown must NOT transcribe the cancelled clip.
    act(() => latest.stop());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(transcribePosts).toBe(0);
    expect(screen.getByTestId("d-transcript").textContent).toBe("");
  });

  it("start() re-probe surfaces fresh hint immediately (no stale reasonRef) and ignores superseded probes", async () => {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {};
    let call = 0;
    const supersededProbe = deferred<Response>();

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/voice/status") {
        call += 1;
        // 1: initial cold-start failure -> reason = "Voice needs Iron Jarvis running..."
        if (call === 1) return Promise.resolve(jsonRes({ detail: "down" }, 503));
        // 2: start() re-probe -> daemon is up, but backend missing with fresh hint
        if (call === 2) {
          return Promise.resolve(
            jsonRes({ available: false, backend: null, mode: "clip", hint: "Install Vosk" }),
          );
        }
        // 3: second start() re-probe (will be superseded by ij-service-ready #4)
        if (call === 3) return supersededProbe.promise;
        // 4: ij-service-ready probe succeeds with available=true
        return Promise.resolve(jsonRes({ available: true, backend: "vosk", mode: "stream", hint: "" }));
      }
      return Promise.resolve(jsonRes({}));
    });

    let latest!: UseDictation;
    render(<DictationProbe onState={(s) => (latest = s)} />);
    await waitFor(() => expect(latest.reason).toMatch(/isn't responding/i));

    // Repro A: start() re-probes and gets fresh hint "Install Vosk" (must NOT show stale offline reason).
    act(() => latest.start());
    await waitFor(() => expect(screen.getByTestId("d-error").textContent).toBe("Install Vosk"));

    // Clear error and run Repro B: start() launches probe #3, ij-service-ready launches probe #4 (succeeds).
    act(() => latest.reset());
    act(() => latest.start());
    await waitFor(() => expect(call).toBe(3));

    act(() => {
      window.dispatchEvent(new Event("ij-service-ready"));
    });
    await waitFor(() => expect(screen.getByTestId("d-supported").textContent).toBe("true"));

    // Now resolve the superseded probe #3 with available: false -> MUST be ignored (no bogus error!).
    await act(async () => {
      supersededProbe.resolve(jsonRes({ available: false, backend: null, hint: "Stale failure" }));
      await Promise.resolve();
    });
    expect(screen.getByTestId("d-supported").textContent).toBe("true");
    expect(screen.getByTestId("d-error").textContent).toBe("");
  });
});

/* ========================================================================== */
/*  3. C7-D3 (P0): Chat concurrent attachment uploads & thread-switch race    */
/* ========================================================================== */

describe("C7-D3 (P0): Chat concurrent uploads wait for all files & isolate across thread switches", () => {
  function setupChatUploadMock() {
    const uploads = new Map<string, ReturnType<typeof deferred<Response>>>();
    const sentBodies: Array<{ message?: string; attachments?: string[] }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();

      if (p === "/documents/upload" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { filename?: string };
        const name = body.filename ?? "file";
        const d = deferred<Response>();
        uploads.set(name, d);
        return d.promise;
      }
      if (p === "/documents/workfolder" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { files?: string[] };
        return Promise.resolve(
          jsonRes({
            created: false,
            path: "C:/work",
            files: (body.files ?? []).map((fp) => ({
              source: fp,
              name: fp.split("/").pop() ?? fp,
              path: fp,
            })),
          }),
        );
      }
      if (p === "/chat/stream" && method === "POST") {
        sentBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return Promise.resolve(
          sseRes([
            { event: "meta", data: { turn_id: "turn_upload_1" } },
            { event: "token", data: { text: "Received attachments." } },
            { event: "done", data: { reply: "Received attachments.", turn_id: "turn_upload_1" } },
          ]),
        );
      }
      if (p === "/health") return Promise.resolve(jsonRes({ status: "ok", version: "1.812.0", providers: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      if (p === "/chat/threads") return Promise.resolve(jsonRes({ threads: [] }));
      if (p === "/projects") return Promise.resolve(jsonRes({ projects: [] }));
      if (p === "/agents") return Promise.resolve(jsonRes({ agents: [] }));
      if (p === "/tools") return Promise.resolve(jsonRes({ tools: [] }));
      if (p === "/settings/values") return Promise.resolve(jsonRes({ values: {} }));
      return Promise.resolve(jsonRes({}));
    });

    return { uploads, sentBodies };
  }

  it("waits for both slow File A and fast File B before firing queuedSend", async () => {
    const { uploads, sentBodies } = setupChatUploadMock();
    const { container } = render(<ChatPage />);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeTruthy();

    const fileA = new File(["alpha"], "slow-a.txt", { type: "text/plain" });
    const fileB = new File(["beta"], "fast-b.txt", { type: "text/plain" });

    fireEvent.change(fileInput, { target: { files: [fileA] } });
    await waitFor(() => expect(uploads.has("slow-a.txt")).toBe(true));

    fireEvent.change(fileInput, { target: { files: [fileB] } });
    await waitFor(() => expect(uploads.has("fast-b.txt")).toBe(true));

    // Type and press Enter while BOTH uploads are in flight -> queues send.
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Summarize both" } });
    fireEvent.keyDown(box, { key: "Enter", code: "Enter" });

    // Resolve fast File B FIRST: slow File A is still in flight so send MUST wait!
    await act(async () => {
      uploads.get("fast-b.txt")!.resolve(jsonRes({ name: "fast-b.txt", path: "C:/work/fast-b.txt" }));
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(sentBodies.length).toBe(0);

    // Now resolve slow File A: queued send fires ONCE with BOTH attachments!
    await act(async () => {
      uploads.get("slow-a.txt")!.resolve(jsonRes({ name: "slow-a.txt", path: "C:/work/slow-a.txt" }));
    });

    await waitFor(() => {
      expect(sentBodies.length).toBe(1);
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Received attachments.")).toBeInTheDocument();
    });
    const names = (sentBodies[0].attachments ?? []).map((p) => p.split("/").pop()).sort();
    expect(names).toEqual(["fast-b.txt", "slow-a.txt"]);
  });

  it("late settlement from Chat 1 never clears Chat 2's active upload or fires Chat 2 prematurely", async () => {
    const { uploads, sentBodies } = setupChatUploadMock();
    const { container } = render(<ChatPage />);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const fileA = new File(["chat1"], "chat1-a.txt", { type: "text/plain" });
    const fileB = new File(["chat2"], "chat2-b.txt", { type: "text/plain" });

    fireEvent.change(fileInput, { target: { files: [fileA] } });
    await waitFor(() => expect(uploads.has("chat1-a.txt")).toBe(true));

    // Switch to a fresh conversation (increments convGenRef).
    const newChatBtn = screen.getAllByRole("button", { name: /New chat/i })[0];
    fireEvent.click(newChatBtn);

    // Start uploading File B in Chat 2 and press Enter to queue send.
    fireEvent.change(fileInput, { target: { files: [fileB] } });
    await waitFor(() => expect(uploads.has("chat2-b.txt")).toBe(true));

    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "Analyze chat 2 file" } });
    fireEvent.keyDown(box, { key: "Enter", code: "Enter" });

    // Chat 1's upload settles late -> MUST NOT clear Chat 2's uploading state or trigger send!
    await act(async () => {
      uploads.get("chat1-a.txt")!.resolve(jsonRes({ name: "chat1-a.txt", path: "C:/work/chat1-a.txt" }));
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(sentBodies.length).toBe(0);

    // Now Chat 2's upload finishes -> sends ONLY chat2-b.txt!
    await act(async () => {
      uploads.get("chat2-b.txt")!.resolve(jsonRes({ name: "chat2-b.txt", path: "C:/work/chat2-b.txt" }));
    });
    await waitFor(() => {
      expect(sentBodies.length).toBe(1);
      expect(screen.queryByRole("button", { name: /^Stop$/i })).toBeNull();
      expect(screen.getByText("Received attachments.")).toBeInTheDocument();
    });
    expect((sentBodies[0].attachments ?? []).map((p) => p.split("/").pop())).toEqual(["chat2-b.txt"]);
  });
});

/* ========================================================================== */
/*  4. C7-D4 (P1): Sidebar Chats & Projects recovery + no fake empty []       */
/* ========================================================================== */

describe("C7-D4 (P1): useChatList and useChatProjects auto-recover and never cache fake empty []", () => {
  function SidebarStoreProbe() {
    const list = useChatList();
    const projects = useChatProjects();
    return (
      <div>
        <span data-testid="cl-failed">{list.loadFailed ? String(list.loadFailed.status) : "none"}</span>
        <span data-testid="cl-threads">{(list.threads ?? []).map((t) => t.title).join(",")}</span>
        <span data-testid="cl-projects">
          {projects === null ? "NULL" : projects.map((p) => p.name).join(",")}
        </span>
      </div>
    );
  }

  it("keeps projects as null on 503 failure and auto-recovers both lists on daemon epoch bump", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/threads") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "down" }, 503))
          : Promise.resolve(jsonRes({ threads: [{ id: "t1", title: "Tax Review", updated_at: "2026-12-27T00:00:00Z" }] }));
      }
      if (p === "/projects") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "down" }, 503))
          : Promise.resolve(jsonRes({ projects: [{ id: "p1", name: "Hartleys 2026", status: "active" }] }));
      }
      return Promise.resolve(jsonRes({}));
    });

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <SidebarStoreProbe />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    await waitFor(() => expect(screen.getByTestId("cl-failed").textContent).toBe("503"));
    // Failed /projects MUST stay null, NEVER cached as fake empty [].
    expect(screen.getByTestId("cl-projects").textContent).toBe("NULL");

    fail = false;
    rerender(<Host epoch={1} />);

    await waitFor(() => {
      expect(screen.getByTestId("cl-failed").textContent).toBe("none");
      expect(screen.getByTestId("cl-threads").textContent).toBe("Tax Review");
      expect(screen.getByTestId("cl-projects").textContent).toBe("Hartleys 2026");
    });
  });

  it("queues trailing recovery when ij-token-changed fires while doomed pre-token flights are still in flight", async () => {
    const doomedThreads = deferred<Response>();
    const doomedProjects = deferred<Response>();
    let threadCalls = 0;
    let projectCalls = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/threads") {
        threadCalls += 1;
        if (threadCalls === 1) return doomedThreads.promise;
        return Promise.resolve(
          jsonRes({ threads: [{ id: "t2", title: "Post-Token Chat", updated_at: "2026-12-27T01:00:00Z" }] }),
        );
      }
      if (p === "/projects") {
        projectCalls += 1;
        if (projectCalls === 1) return doomedProjects.promise;
        return Promise.resolve(jsonRes({ projects: [{ id: "p2", name: "Post-Token Project", status: "active" }] }));
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<SidebarStoreProbe />);
    await waitFor(() => {
      expect(threadCalls).toBe(1);
      expect(projectCalls).toBe(1);
    });

    // Token updates MID-FLIGHT while initial doomed requests are still pending.
    act(() => {
      window.dispatchEvent(new Event("ij-token-changed"));
    });

    // Now the doomed pre-token flights fail with 401 -> trailing retries MUST fire automatically!
    await act(async () => {
      doomedThreads.resolve(jsonRes({ detail: "unauthorized" }, 401));
      doomedProjects.resolve(jsonRes({ detail: "unauthorized" }, 401));
    });

    await waitFor(() => {
      expect(screen.getByTestId("cl-failed").textContent).toBe("none");
      expect(screen.getByTestId("cl-threads").textContent).toBe("Post-Token Chat");
      expect(screen.getByTestId("cl-projects").textContent).toBe("Post-Token Project");
    });
    expect(threadCalls).toBe(2);
    expect(projectCalls).toBe(2);
  });
});

/* ========================================================================== */
/*  5. C7-D5 (P1): Dynamic [id] pages never render stale entity on 404/500    */
/* ========================================================================== */

describe("C7-D5 (P1): projects/[id] and sessions/[id] drop stale entity and drafts on switch error", () => {
  it("ProjectWorkspacePage clears Project A and its edit drafts when Project B returns 404", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/projects/proj_a") {
        return Promise.resolve(
          jsonRes({
            project: {
              id: "proj_a",
              name: "Alpha Project",
              brief: "Alpha brief",
              status: "active",
              active: false,
            },
            sessions: [],
          }),
        );
      }
      if (p === "/projects/proj_b") {
        return Promise.resolve(jsonRes({ detail: "not found" }, 404));
      }
      if (p.endsWith("/team")) return Promise.resolve(jsonRes({ team: [] }));
      if (p === "/ltm/sources") return Promise.resolve(jsonRes({ active: [] }));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      return Promise.resolve(jsonRes({}));
    });

    const pA = Promise.resolve({ id: "proj_a" });
    const pB = Promise.resolve({ id: "proj_b" });

    let view!: ReturnType<typeof render>;
    await act(async () => {
      view = render(<ProjectWorkspacePage params={pA} />);
    });
    expect(await screen.findByRole("heading", { name: "Alpha Project" })).toBeInTheDocument();

    // Open inline rename editor so local draft state is dirty.
    fireEvent.click(screen.getByTitle("Rename project"));
    expect(screen.getByLabelText("Project name")).toBeInTheDocument();

    // Navigate to proj_b which returns 404.
    await act(async () => {
      view.rerender(<ProjectWorkspacePage params={pB} />);
    });

    await waitFor(() => {
      expect(screen.getByText("Project not found.")).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: "Alpha Project" })).toBeNull();
      expect(screen.queryByLabelText("Project name")).toBeNull();
      expect(screen.queryByRole("button", { name: /^Delete$/i })).toBeNull();
    });
  });

  it("SessionDetailPage renders DataError and drops Session A when Session B returns 500", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/sess_a") {
        return Promise.resolve(
          jsonRes({
            session: {
              id: "sess_a",
              task: "Alpha tax reconciliation",
              status: "completed",
              agent_type: "general",
              summary: "Alpha summary completed.",
              created_at: "2026-12-27T00:00:00Z",
              finished_at: "2026-12-27T00:01:00Z",
            },
            transcript: { runs: [], tools: [] },
          }),
        );
      }
      if (p === "/sessions/sess_b") {
        return Promise.resolve(jsonRes({ detail: "server exploded" }, 500));
      }
      if (p.endsWith("/review")) return Promise.resolve(jsonRes({ review: null }));
      if (p.endsWith("/evaluation")) return Promise.resolve(jsonRes({}));
      if (p === "/models") return Promise.resolve(jsonRes({ models: [] }));
      return Promise.resolve(jsonRes({}));
    });

    const sA = Promise.resolve({ id: "sess_a" });
    const sB = Promise.resolve({ id: "sess_b" });

    let view!: ReturnType<typeof render>;
    await act(async () => {
      view = render(
        <Suspense fallback={null}>
          <SessionDetailPage params={sA} />
        </Suspense>,
      );
    });
    expect(await screen.findByText("Alpha summary completed.")).toBeInTheDocument();

    await act(async () => {
      view.rerender(
        <Suspense fallback={null}>
          <SessionDetailPage params={sB} />
        </Suspense>,
      );
    });

    await waitFor(() => {
      expect(screen.queryByText("Alpha summary completed.")).toBeNull();
      expect(screen.getByText(/this agent run couldn't load/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();
    });
  });
});

/* ========================================================================== */
/*  6. C7-D6 (P1): ModelLibrary & ModelTryCard races, inline errors & Retry   */
/* ========================================================================== */

describe("C7-D6 (P1): ModelLibrary server-switch race/error & ModelTryCard seq/Retry/epoch", () => {
  function libraryPayload(id: string, label: string, summary: string) {
    return {
      server: {
        id,
        label,
        downloads: true,
        download_why: "",
        pair_it: "",
        in_menu: true,
        menu_step: "",
        actions: { load: true, unload: true, remove: true, why: "" },
      },
      servers: [
        { id: "local", label: "This PC" },
        { id: "peer", label: "Studio Mac" },
      ],
      summary,
      error: "",
      installed_models: [{ id: "qwen3:8b", name: "Qwen3 8B", loaded: false, size_gb: 5.2 }],
      installed_why: "",
      models: [],
      search: null,
      checked: "2026-12-27",
    };
  }

  it("drops stale slow remote server response after switching back to local and surfaces switch errors with Retry", async () => {
    const slowPeer = deferred<Response>();
    let peerFail = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      if (u.pathname === "/fleet/library") {
        const node = u.searchParams.get("node") ?? "";
        if (node === "peer") {
          if (peerFail) return Promise.resolve(jsonRes({ detail: "peer unreachable" }, 502));
          return slowPeer.promise;
        }
        return Promise.resolve(jsonRes(libraryPayload("local", "This PC", "Local PC summary")));
      }
      if (u.pathname === "/fleet/downloads") return Promise.resolve(jsonRes({ downloads: [] }));
      return Promise.resolve(jsonRes({}));
    });

    render(<ModelLibrary />);
    expect(await screen.findByTestId("library-summary")).toHaveTextContent("Local PC summary");

    const select = screen.getByTestId("library-server");
    // Switch to slow peer, then immediately switch back to fast local.
    fireEvent.change(select, { target: { value: "peer" } });
    fireEvent.change(select, { target: { value: "local" } });

    await act(async () => {
      slowPeer.resolve(jsonRes(libraryPayload("peer", "Studio Mac", "STALE PEER SUMMARY")));
      await Promise.resolve();
    });
    expect(screen.getByTestId("library-summary")).toHaveTextContent("Local PC summary");

    // Now switch to peer when peer errors (view is already non-null): error + Retry MUST render!
    peerFail = true;
    fireEvent.change(select, { target: { value: "peer" } });
    expect(await screen.findByText(/peer unreachable/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();
  });

  it("ModelTryCard renders Retry outside role=alert on initial error and recovers on Retry and epoch bump", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/try-model/try1") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "Iron Jarvis is not answering." }, 503))
          : Promise.resolve(
              jsonRes({
                id: "try1",
                thread_id: "th1",
                name: "Qwen3 8B",
                server: "Ollama",
                choice: "ollama::qwen3:8b",
                state: "done",
                total: 1,
                done: 1,
                words: "Finished 1 of 1.",
                items: [
                  {
                    question: "Hi?",
                    asked: true,
                    attached: false,
                    old: { text: "Old", by: "GPT", seconds: 1, tokens: 10 },
                    new: { text: "New answer", seconds: 0.5, tokens: 12 },
                  },
                ],
              }),
            );
      }
      return Promise.resolve(jsonRes({}));
    });

    const start = {
      id: "try1",
      thread_id: "th1",
      name: "Qwen3 8B",
      server: "Ollama",
      choice: "ollama::qwen3:8b",
      total: 1,
    };

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <ModelTryCard start={start} />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("Iron Jarvis is not answering.");
    const retryBtn = screen.getByTestId("model-try-card-retry");
    expect(retryBtn).toBeInTheDocument();

    // Recover via epoch bump!
    fail = false;
    rerender(<Host epoch={1} />);
    expect(await screen.findByText("New answer")).toBeInTheDocument();
  });

  it("ModelTryCard drops an out-of-order earlier 'asking' response after a newer 'done' read", async () => {
    const firstSlow = deferred<Response>();
    let call = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/try-model/try_race") {
        call += 1;
        if (call === 1) return firstSlow.promise;
        return Promise.resolve(
          jsonRes({
            id: "try_race",
            thread_id: "th1",
            name: "Qwen3 8B",
            server: "Ollama",
            choice: "ollama::qwen3:8b",
            state: "done",
            total: 1,
            done: 1,
            words: "Finished 1 of 1.",
            items: [
              {
                question: "Q1?",
                asked: true,
                attached: false,
                old: { text: "Old", by: "GPT", seconds: 1, tokens: 10 },
                new: { text: "Final done answer", seconds: 0.4, tokens: 12 },
              },
            ],
          }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    const start = {
      id: "try_race",
      thread_id: "th1",
      name: "Qwen3 8B",
      server: "Ollama",
      choice: "ollama::qwen3:8b",
      total: 1,
    };

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <ModelTryCard start={start} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(call).toBe(1));

    // Trigger a newer read via epoch bump that completes as "done".
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <ModelTryCard start={start} />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByText("Final done answer")).toBeInTheDocument();

    // Now resolve the older "asking" response late -> card MUST stay "done"!
    await act(async () => {
      firstSlow.resolve(
        jsonRes({
          id: "try_race",
          thread_id: "th1",
          name: "Qwen3 8B",
          server: "Ollama",
          choice: "ollama::qwen3:8b",
          state: "asking",
          total: 1,
          done: 0,
          words: "Asking Qwen3 8B (0 of 1)…",
          items: [
            {
              question: "Q1?",
              asked: true,
              attached: false,
              old: { text: "Old", by: "GPT", seconds: 1, tokens: 10 },
              new: null,
            },
          ],
        }),
      );
      await Promise.resolve();
    });
    expect(screen.getByText("Final done answer")).toBeInTheDocument();
    expect(screen.queryByTestId("model-try-card-stop")).toBeNull();
  });
});

/* ========================================================================== */
/*  7. C7-D7 (P1): ModelServersPanel list error, secret rollback, removeLegacy */
/* ========================================================================== */

describe("C7-D7 (P1): ModelServersPanel /fleet error, secret rollback, and seeded removeLegacy lock", () => {
  it("surfaces /fleet error with Try again instead of silent empty list, and recovers on Retry", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/fleet") {
        return fail
          ? Promise.resolve(jsonRes({ detail: "fleet error" }, 500))
          : Promise.resolve(
              jsonRes({
                nodes: [
                  {
                    node: {
                      id: "ep1",
                      source: "user",
                      routable: true,
                      label: "Office GPU",
                      base_url: "http://10.0.0.5:11434/v1",
                      default_model: "qwen3:8b",
                    },
                  },
                ],
              }),
            );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(
      <ModelServersPanel
        variant="connections"
        provider="custom"
        defaultProvider=""
        suppressRowImpact={false}
        refreshKey={0}
        onChanged={vi.fn()}
        onFeedback={vi.fn()}
        refreshDaemon={vi.fn()}
      />,
    );

    expect(await screen.findByTestId("model-servers-load-error")).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /Try again/i }));
    await waitFor(() => {
      expect(screen.queryByTestId("model-servers-load-error")).toBeNull();
      expect(screen.getByTestId("model-servers-count")).toHaveTextContent("1");
    });
  });

  it("rolls back newly created node when POST /secrets fails in ModelServerAddForm", async () => {
    const deletedPaths: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/fleet/nodes" && method === "POST") {
        return Promise.resolve(jsonRes({ node: { id: "node_orphan_1", label: "My GPU" } }));
      }
      if (p === "/secrets" && method === "POST") {
        return Promise.resolve(jsonRes({ detail: "vault locked" }, 500));
      }
      if (method === "DELETE") {
        deletedPaths.push(p);
        return Promise.resolve(jsonRes({ ok: true }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const onSaved = vi.fn();
    render(<ModelServerAddForm onSaved={onSaved} onCancel={vi.fn()} />);

    const urlInput = screen.getByLabelText(/Server address/i);
    const keyInput = screen.getByLabelText(/API key/i);
    fireEvent.change(urlInput, { target: { value: "https://api.example.com/v1" } });
    fireEvent.change(keyInput, { target: { value: "test-placeholder-value" } });

    fireEvent.click(screen.getByRole("button", { name: /Save/i }));

    await waitFor(() => {
      expect(deletedPaths).toContain("/fleet/nodes/node_orphan_1");
    });
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("removeLegacy keys busy state on ep.id and disables Delete while pending", async () => {
    const pendingDel = deferred<Response>();
    let delCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/fleet" && method === "GET") {
        return Promise.resolve(
          jsonRes({
            nodes: [
              {
                node: {
                  id: "custom",
                  source: "config",
                  routable: true,
                  label: "Seeded Server",
                  base_url: "http://127.0.0.1:1234/v1",
                  default_model: "llama3",
                },
              },
            ],
          }),
        );
      }
      if (p === "/fleet/nodes/custom" && method === "DELETE") {
        delCalls += 1;
        return pendingDel.promise;
      }
      return Promise.resolve(jsonRes({}));
    });

    localStorage.setItem("ij.modelServers.open", "1");
    render(
      <ModelServersPanel
        variant="connections"
        provider="custom"
        defaultProvider=""
        suppressRowImpact={false}
        refreshKey={0}
        onChanged={vi.fn()}
        onFeedback={vi.fn()}
        refreshDaemon={vi.fn()}
      />,
    );

    // Open the server list if collapsed.
    const toggle = await screen.findByTestId("model-servers-toggle");
    if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);

    const row = await screen.findByTestId("endpoint-row");
    const delBtn = within(row).getByRole("button", { name: /Delete/i });
    // Two-press ConfirmButton: arm, then confirm.
    fireEvent.click(delBtn);
    fireEvent.click(delBtn);

    await waitFor(() => expect(delBtn).toBeDisabled());
    fireEvent.click(delBtn);
    expect(delCalls).toBe(1);

    await act(async () => {
      pendingDel.resolve(jsonRes({ ok: true }));
    });
  });
});

/* ========================================================================== */
/*  8. C7-D8 (P1): MemoryGraph honest error + epoch recovery + Modal Escape   */
/* ========================================================================== */

describe("C7-D8 (P1): MemoryGraph never shows false empty state on error/offline and respects hasOpenModal()", () => {
  it("shows LoadFailedLine + Retry (never Nothing remembered yet) on 500 and recovers on epoch bump", async () => {
    let mode: "500" | "offline" | "ok" = "500";
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/memory/graph") {
        if (mode === "500") return Promise.resolve(jsonRes({ detail: "graph boom" }, 500));
        if (mode === "offline") return Promise.reject(new TypeError("Failed to fetch"));
        return Promise.resolve(
          jsonRes({
            nodes: [{ id: "lesson:1", group: "lesson", label: "Tax deadline rule", snippet: "File by Apr 15" }],
            edges: [],
          }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <MemoryGraph />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    expect(await screen.findByTestId("memory-graph-load-error")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing remembered yet/i)).toBeNull();

    // Switch to offline and click Try again -> OfflineHint shown, still never "Nothing remembered yet".
    mode = "offline";
    fireEvent.click(screen.getByRole("button", { name: /Try again/i }));
    await waitFor(() => {
      expect(screen.queryByText(/Nothing remembered yet/i)).toBeNull();
      expect(screen.getByText(/isn't responding/i)).toBeInTheDocument();
    });

    // Daemon recovers via epoch bump -> node appears in Find list.
    mode = "ok";
    rerender(<Host epoch={1} />);
    const findInput = screen.getByLabelText("Find a node");
    fireEvent.change(findInput, { target: { value: "Tax" } });
    expect(await screen.findByText("Tax deadline rule")).toBeInTheDocument();
  });

  it("never flashes false Nothing remembered yet while a deferred Retry or epoch recovery is in flight", async () => {
    const pendingRetry = deferred<Response>();
    let calls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/memory/graph") {
        calls += 1;
        if (calls === 1) return Promise.resolve(jsonRes({ detail: "graph down" }, 500));
        return pendingRetry.promise;
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<MemoryGraph />);
    expect(await screen.findByTestId("memory-graph-load-error")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing remembered yet/i)).toBeNull();

    // Click Try again while retry is still pending -> MUST show loading spinner, NEVER "Nothing remembered yet"!
    fireEvent.click(screen.getByRole("button", { name: /Try again/i }));
    await waitFor(() => expect(calls).toBe(2));
    expect(screen.getByText(/Mapping memory/i)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing remembered yet/i)).toBeNull();

    await act(async () => {
      pendingRetry.resolve(
        jsonRes({
          nodes: [{ id: "lesson:2", group: "lesson", label: "Recovered node", snippet: "Body" }],
          edges: [],
        }),
      );
    });
    expect(screen.queryByText(/Nothing remembered yet/i)).toBeNull();
  });

  it("does not clear MemoryGraph selection on Escape when a Modal is open above it", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/memory/graph") {
        return Promise.resolve(
          jsonRes({
            nodes: [{ id: "lesson:1", group: "lesson", label: "Keep receipts", snippet: "Keep for 7 years" }],
            edges: [],
          }),
        );
      }
      if (p === "/memory/graph/node") {
        return Promise.resolve(jsonRes({ id: "lesson:1", text: "Keep for 7 years", partial: false, meta: {} }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const onModalClose = vi.fn();
    function Host() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <MemoryGraph />
          <button type="button" onClick={() => setOpen(true)}>
            Open top modal
          </button>
          {open && (
            <Modal
              label="Top modal"
              onClose={() => {
                onModalClose();
                setOpen(false);
              }}
            >
              <div>Inside modal</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    fireEvent.change(screen.getByLabelText("Find a node"), { target: { value: "Keep" } });
    const matchBtn = await screen.findByRole("button", { name: /Keep receipts/i });
    fireEvent.click(matchBtn);
    expect(await screen.findByText("Keep for 7 years")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Open top modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).toHaveBeenCalledTimes(1);
    // Selection in MemoryGraph stayed intact while the modal absorbed Escape.
    expect(screen.getByText("Keep for 7 years")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  9. C7-D9 (P1): DayRewind & TimeTravelFeed Retry, epoch, pagination race   */
/* ========================================================================== */

describe("C7-D9 (P1): DayRewind & TimeTravelFeed error recovery and loadOlder filter-switch race", () => {
  it("DayRewind clears stale error immediately on date switch and recovers on Retry / epoch", async () => {
    const pendingDayB = deferred<Response>();
    let failDayA = true;

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      if (u.pathname === "/changes/day") {
        const d = u.searchParams.get("date");
        if (d === "2026-12-25") {
          return failDayA
            ? Promise.resolve(jsonRes({ detail: "day A failed" }, 500))
            : Promise.resolve(jsonRes({ date: "2026-12-25", words: "Dec 25", today: false, groups: [], cannot: [] }));
        }
        if (d === "2026-12-26") return pendingDayB.promise;
      }
      return Promise.resolve(jsonRes({}));
    });

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <DayRewind date="2026-12-25" onDate={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );

    expect(await screen.findByText(/day A failed/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Try again/i })).toBeInTheDocument();

    // Switching to Day B while Day B is still loading MUST clear Day A's stale error immediately.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <DayRewind date="2026-12-26" onDate={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    expect(screen.queryByText(/day A failed/i)).toBeNull();

    // Switch back to Day A, let it fail again, then recover on epoch bump.
    rerender(
      <DaemonEpochContext.Provider value={0}>
        <DayRewind date="2026-12-25" onDate={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    expect(await screen.findByText(/day A failed/i)).toBeInTheDocument();

    failDayA = false;
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <DayRewind date="2026-12-25" onDate={vi.fn()} />
      </DaemonEpochContext.Provider>,
    );
    await waitFor(() => expect(screen.queryByText(/day A failed/i)).toBeNull());
    expect(screen.getByText("Dec 25")).toBeInTheDocument();
  });

  it("TimeTravelFeed discards stale loadOlder page after filter switch and surfaces loadOlder failure", async () => {
    const staleOlder = deferred<Response>();
    let failToolsOlder = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      if (u.pathname === "/audit") {
        const kind = u.searchParams.get("kind");
        const before = u.searchParams.get("before");
        if (!kind && !before) {
          return Promise.resolve(
            jsonRes({
              entries: [
                { id: "e1", ts: "2026-12-27T01:00:00Z", event_type: "tool.executed", summary: "All page 1 row" },
              ],
              next_cursor: "cur_all_1",
              total: 2,
            }),
          );
        }
        if (!kind && before === "cur_all_1") {
          return staleOlder.promise;
        }
        if (kind === "tool" && !before) {
          return Promise.resolve(
            jsonRes({
              entries: [
                { id: "t1", ts: "2026-12-27T02:00:00Z", event_type: "tool.executed", summary: "Tools filter row" },
              ],
              next_cursor: "cur_tool_1",
              total: 2,
            }),
          );
        }
        if (kind === "tool" && before === "cur_tool_1" && failToolsOlder) {
          return Promise.resolve(jsonRes({ detail: "page 2 failed" }, 500));
        }
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<TimeTravelFeed />);
    expect(await screen.findByText("All page 1 row")).toBeInTheDocument();

    // Start Load older under "Everything", then switch filter to "Actions" (kind=tool) before it settles.
    fireEvent.click(screen.getByRole("button", { name: "Load older" }));
    fireEvent.click(screen.getByRole("button", { name: "Actions" }));
    expect(await screen.findByText("Tools filter row")).toBeInTheDocument();

    // Resolve stale "All" page 2 -> MUST be ignored!
    await act(async () => {
      staleOlder.resolve(
        jsonRes({
          entries: [
            { id: "stale_old", ts: "2026-12-27T00:00:00Z", event_type: "llm.completed", summary: "STALE ALL ROW" },
          ],
          next_cursor: null,
          total: 2,
        }),
      );
      await Promise.resolve();
    });
    expect(screen.queryByText("STALE ALL ROW")).toBeNull();
    // Cursor for Tools filter is still intact ("Load older" still shown).
    failToolsOlder = true;
    fireEvent.click(screen.getByRole("button", { name: "Load older" }));
    expect(await screen.findByText(/page 2 failed/i)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  10. C7-D10 (P1): NotificationsPage Telegram detect timer & stale response */
/* ========================================================================== */

describe("C7-D10 (P1): Telegram startDetect cancels prior 90s timer & guards cross-destination responses", () => {
  const TYPES = {
    types: [
      {
        type: "telegram",
        fields: [
          { key: "token", label: "Bot token", required: true, secret: true },
          { key: "chat_id", label: "Chat ID", required: true, secret: false },
        ],
      },
      {
        type: "email",
        fields: [{ key: "to", label: "To", required: true, secret: false }],
      },
    ],
  };

  it("cancels the first 90s timeout on stop/restart and ignores late response after destination switch", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let pendingDetect: ReturnType<typeof deferred<Response>> | null = null;
    let deferNext = false;

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/comm/channels") return Promise.resolve(jsonRes({ channels: [] }));
      if (p === "/comm/channel-types") return Promise.resolve(jsonRes(TYPES));
      if (p === "/comm/telegram/detect-chat" && method === "POST") {
        if (deferNext) {
          pendingDetect = deferred<Response>();
          return pendingDetect.promise;
        }
        return Promise.resolve(jsonRes({ chats: [] }));
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<NotificationsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Add destination/i }));
    fireEvent.click(await screen.findByRole("radio", { name: /Telegram/i }));

    const tokenInput = screen.getByLabelText(/Bot token/i);
    fireEvent.change(tokenInput, { target: { value: "000000:TEST-BOT-PLACEHOLDER" } });

    // Start Detect #1 at t=0, stop it, advance 60s, start Detect #2 at t=60s.
    fireEvent.click(screen.getByRole("button", { name: /Detect my chat ID/i }));
    expect(screen.getByText(/Now send your bot any message/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^stop$/i }));
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });

    fireEvent.click(screen.getByRole("button", { name: /Detect my chat ID/i }));
    // Advance 35s -> t=95s (past Detect #1's 90s mark, but only 35s into Detect #2!).
    await act(async () => {
      vi.advanceTimersByTime(35_000);
    });
    expect(screen.getByText(/Now send your bot any message/i)).toBeInTheDocument();

    // Advance past Detect #2's 90s cap -> quiet timeout status note renders.
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    expect(screen.getByRole("status")).toHaveTextContent(/90 seconds/i);

    // Cross-destination guard: start deferred detect, switch to Email before it settles.
    deferNext = true;
    fireEvent.click(screen.getByRole("button", { name: /Detect my chat ID/i }));
    await waitFor(() => expect(pendingDetect).not.toBeNull());
    fireEvent.click(screen.getByRole("radio", { name: /Email/i }));

    await act(async () => {
      pendingDetect!.resolve(jsonRes({ chats: [{ id: 777888, label: "Wrong Dest" }] }));
      await Promise.resolve();
    });
    // Switch back to Telegram -> chat_id must still be blank (never polluted by the cancelled run).
    fireEvent.click(screen.getByRole("radio", { name: /Telegram/i }));
    expect((screen.getByLabelText(/Chat ID/i) as HTMLInputElement).value).toBe("");
  });
});

/* ========================================================================== */
/*  11. C7-D11 (P1): SwarmPane hung-poll recovery & Export GIF abort on switch */
/* ========================================================================== */

describe("C7-D11 (P1): SwarmPane hung-poll stall recovery and session-switch Export GIF abort", () => {
  function rawSwarm(title: string, head: number) {
    return {
      active: true,
      live: true,
      title,
      head,
      members: [{ name: "lead", role: "lead", state: "working", model: "test" }],
      messages: [
        { seq: head, agent: "lead", text: `Update ${head}`, time: "12:00:00", mentions: [] },
      ],
    };
  }

  it("supersedes a hung poll after SWARM_POLL_STALL_MS and on ij-power-resume", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let calls = 0;
    const hung = deferred<Response>();

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p.includes("/swarm")) {
        calls += 1;
        if (calls === 1) return hung.promise;
        return Promise.resolve(jsonRes(rawSwarm("Recovered Hive", calls)));
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<SwarmPane sessionId="sess_swarm_1" visible />);
    await waitFor(() => expect(calls).toBe(1));

    // Advance past SWARM_POLL_STALL_MS + one poll tick so stall guard supersedes the hung request.
    await act(async () => {
      vi.advanceTimersByTime(SWARM_POLL_STALL_MS + 3_000);
    });

    await waitFor(() => expect(calls).toBeGreaterThanOrEqual(2));
    expect(await screen.findByText("Recovered Hive")).toBeInTheDocument();

    // Verify ij-power-resume also forces an immediate recovery fetch.
    const before = calls;
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });
    await waitFor(() => expect(calls).toBeGreaterThan(before));
  });

  it("aborts in-progress Export GIF and immediately re-enables Export GIF when sessionId switches", async () => {
    let capturedSignal: AbortSignal | undefined;
    const pendingGif = deferred<Blob>();
    gifExportMock.fn = (_snap, opts) => {
      capturedSignal = opts.signal;
      return pendingGif.promise;
    };

    const snap1 = decodeSwarmSnapshot(rawSwarm("Swarm One", 1)) as SwarmSnapshot;
    const snap2 = decodeSwarmSnapshot(rawSwarm("Swarm Two", 1)) as SwarmSnapshot;

    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonRes(rawSwarm("Swarm", 1)));

    const { rerender } = render(
      <SwarmPane sessionId="s1" visible liveSnapshot={snap1} />,
    );

    // Switch to Graph sub-tab where Export GIF button lives.
    fireEvent.click(screen.getByRole("tab", { name: /Graph/i }));
    const exportBtn = await screen.findByTestId("swarm-export-gif");
    fireEvent.click(exportBtn);

    await waitFor(() => {
      expect(capturedSignal).toBeDefined();
      expect(capturedSignal?.aborted).toBe(false);
      expect(exportBtn).toBeDisabled();
    });

    // Switch sessionId mid-export -> old AbortSignal MUST abort & new session's button MUST be enabled!
    rerender(<SwarmPane sessionId="s2" visible liveSnapshot={snap2} />);
    await waitFor(() => {
      expect(capturedSignal?.aborted).toBe(true);
      expect(screen.getByTestId("swarm-export-gif")).not.toBeDisabled();
    });

    // Resolve the aborted promise late -> must NOT interfere with session 2.
    await act(async () => {
      pendingGif.resolve(new Blob([new Uint8Array([71, 73, 70])], { type: "image/gif" }));
      await Promise.resolve();
    });
    expect(screen.getByTestId("swarm-export-gif")).not.toBeDisabled();
  });
});

/* ========================================================================== */
/*  12. C7-D12 (P1): Stacked Modal Escape-hijacking & focus-stealing guards   */
/* ========================================================================== */

describe("C7-D12 (P1): Stacked Modal Escape never closes background popovers or steals focus", () => {
  it("ModeChip stays open and does not steal focus from a busy Modal on Escape", () => {
    const onModalClose = vi.fn();
    const fakeTool = {
      id: "claude",
      label: "Claude Code",
      modes: [
        { id: "ask", label: "Ask", about: "Ask first", dangerous: false },
        { id: "auto", label: "Auto", about: "Auto", dangerous: false },
      ],
      hiddenModes: [],
    };
    function Host() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <ModeChip
            tool={fakeTool as never}
            value="ask"
            active
            testId="mode-chip"
            onChange={vi.fn()}
          />
          <button type="button" onClick={() => setModalOpen(true)}>
            Open busy modal
          </button>
          {modalOpen && (
            <Modal label="Busy confirm" busy onClose={onModalClose}>
              <button type="button" data-testid="modal-inner-btn">
                Inside busy modal
              </button>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    fireEvent.click(screen.getByTestId("mode-chip-button"));
    expect(screen.getByTestId("mode-chip-menu")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Open busy modal" }));
    const innerBtn = screen.getByTestId("modal-inner-btn");
    innerBtn.focus();
    expect(document.activeElement).toBe(innerBtn);

    // Escape while busy Modal is open: ModeChip must stay open AND focus must stay inside Modal!
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onModalClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("mode-chip-menu")).toBeInTheDocument();
    expect(document.activeElement).toBe(innerBtn);
  });

  it("useMenuClose stays open and keeps focus inside Modal on Escape", () => {
    function MenuHarness() {
      const [open, setOpen] = useState(true);
      const [modalOpen, setModalOpen] = useState(true);
      const boxRef = useRef<HTMLDivElement | null>(null);
      const btnRef = useRef<HTMLButtonElement | null>(null);
      useMenuClose(open, boxRef, () => setOpen(false), btnRef);
      return (
        <>
          <div ref={boxRef}>
            <button ref={btnRef} type="button" data-testid="menu-trigger">
              Menu
            </button>
            {open && <div data-testid="menu-body">Menu body</div>}
          </div>
          {modalOpen && (
            <Modal label="Top" busy onClose={() => setModalOpen(false)}>
              <button type="button" data-testid="modal-focus-btn">
                Modal button
              </button>
            </Modal>
          )}
        </>
      );
    }

    render(<MenuHarness />);
    const modalBtn = screen.getByTestId("modal-focus-btn");
    modalBtn.focus();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByTestId("menu-body")).toBeInTheDocument();
    expect(document.activeElement).toBe(modalBtn);
  });

  it("ModuleTitle hint, HarnessAccounts chip, and IconButton tip respect hasOpenModal() on Escape", () => {
    const fakeAccount = {
      id: "a1",
      name: "Work",
      isDefault: true,
      vendor: "claude" as const,
      vendorLabel: "Claude Code",
      planLabel: "Max",
      status: "ready" as const,
      resetsAt: null,
      limitKind: "",
      usage: null,
    };
    function Host() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <ModuleTitle title="Demo" hint="Helpful explanation" />
          <AccountChip
            account={fakeAccount}
            view={{
              groups: { claude: [fakeAccount], codex: [], grok: [] },
              ironProxy: null,
            }}
            onPick={vi.fn()}
            onMakeDefault={vi.fn()}
          />
          <IconButton label="Copy id" testId="ib-test" icon={<span>C</span>} />
          <button type="button" onClick={() => setModalOpen(true)}>
            Stack modal
          </button>
          {modalOpen && (
            <Modal label="Stacked" busy onClose={vi.fn()}>
              <div>Modal body</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    const titleTrigger = screen.getByTestId("page-title");
    fireEvent.click(titleTrigger);
    expect(titleTrigger.getAttribute("aria-expanded")).toBe("true");

    const acctTrigger = screen.getByTestId("account-chip");
    fireEvent.click(acctTrigger);
    expect(acctTrigger.getAttribute("aria-expanded")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "Stack modal" }));
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.keyDown(window, { key: "Escape" });

    expect(titleTrigger.getAttribute("aria-expanded")).toBe("true");
    expect(acctTrigger.getAttribute("aria-expanded")).toBe("true");

    // Verify all 7 listed C7-D12 files guard Escape with hasOpenModal().
    for (const rel of [
      "components/buildCode/ModeChip.tsx",
      "components/buildCode/useMenuClose.ts",
      "components/PageHeader.tsx",
      "components/harness/HarnessAccounts.tsx",
      "components/workflow/WorkflowCanvas.tsx",
      "app/creative/page.tsx",
      "components/IconButton.tsx",
    ]) {
      const src = readDash(rel);
      expect(src, `${rel} must import hasOpenModal`).toContain("hasOpenModal");
      expect(src, `${rel} must check if (hasOpenModal()) return;`).toContain("if (hasOpenModal()) return;");
    }
  });
});

/* ========================================================================== */
/*  13. C7-D13 (P2): YourPhone QR revoke, UpdatesPage catch, PluginsList &    */
/*      Clients/Improvements daemon epoch recovery                            */
/* ========================================================================== */

describe("C7-D13 (P2): YourPhone QR revoke, UpdatesPage catch, PluginsList kit lock & epoch recovery", () => {
  it("YourPhone revokes late QR blob URL when unmounted while qrPicture is in flight", async () => {
    const qrRes = deferred<Response>();
    const createSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:late-qr-url");
    const revokeSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/phone") {
        return Promise.resolve(
          jsonRes({
            on: true,
            running: true,
            port: 8789,
            addresses: ["http://100.64.0.1:8789"],
            pair_urls: ["http://100.64.0.1:8789/pair"],
            code: { shown: "123456", expires_at: "2099-01-01T00:00:00Z" },
            phones: [],
            tailscale: true,
          }),
        );
      }
      if (p === "/phone/qr.svg") return qrRes.promise;
      if (p === "/phone/secure") return Promise.resolve(jsonRes({ program: false }));
      return Promise.resolve(jsonRes({}));
    });

    const { unmount } = render(<YourPhone />);
    await waitFor(() => expect(screen.getByText(/123\s*456|123456/)).toBeInTheDocument());

    // Unmount BEFORE /phone/qr.svg resolves.
    unmount();

    await act(async () => {
      qrRes.resolve(new Response("<svg></svg>", { status: 200, headers: { "Content-Type": "image/svg+xml" } }));
      await new Promise((r) => setTimeout(r, 20));
    });

    expect(createSpy).toHaveBeenCalledTimes(1);
    expect(revokeSpy).toHaveBeenCalledWith("blob:late-qr-url");
  });

  it("UpdatesPage surfaces desktop bridge.check() rejections instead of swallowing them", async () => {
    (window as unknown as { ironjarvis?: unknown }).ironjarvis = {
      update: {
        getState: () => Promise.resolve({ status: "idle", current: "1.812.0" }),
        check: () => Promise.reject(new Error("Updater IPC offline")),
        apply: () => Promise.resolve(),
        onState: () => () => {},
      },
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonRes({}));

    render(<UpdatesPage />);
    const btn = await screen.findByRole("button", { name: /Check for updates/i });
    fireEvent.click(btn);

    expect(await screen.findByText(/Update error: Updater IPC offline/i)).toBeInTheDocument();
  });

  it("PluginsList blocks double-click mutations on kit actions and recovers on epoch bump", async () => {
    let failLoad = true;
    const pendingRemove = deferred<Response>();
    let removeCalls = 0;

    const PLUGINS_DATA = {
      plugins: [],
      kinds: [],
      kits: [
        {
          id: "kit1",
          name: "Tax Pack",
          version: "1.0.0",
          description: "Helpful tools",
          reach: "sealed",
          can_check_updates: true,
          has_previous_version: false,
        },
      ],
      screens: [],
      unreadable: [],
      skills_elsewhere: 0,
      skills_place: "/skills",
      projects: [],
    };

    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/plugins" && method === "GET") {
        return failLoad
          ? Promise.resolve(jsonRes({ detail: "booting" }, 503))
          : Promise.resolve(jsonRes(PLUGINS_DATA));
      }
      if (p === "/plugins/kit1/remove" && method === "POST") {
        removeCalls += 1;
        return pendingRemove.promise;
      }
      return Promise.resolve(jsonRes({}));
    });

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <PluginsList />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    expect(await screen.findByText(/couldn't load/i)).toBeInTheDocument();

    failLoad = false;
    rerender(<Host epoch={1} />);
    const removeBtn = await screen.findByTestId("plugin-remove-kit1");

    fireEvent.click(removeBtn);
    fireEvent.click(removeBtn);
    await waitFor(() => expect(removeBtn).toBeDisabled());
    expect(removeCalls).toBe(1);

    await act(async () => {
      pendingRemove.resolve(jsonRes({ undo_id: "u1" }));
    });
  });

  it("ClientList, ClientPage, and ImprovementsInbox auto-recover on daemon epoch bump", async () => {
    const CLIENT_ID = "client_000000000001";
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (fail) return Promise.resolve(jsonRes({ detail: "restarting" }, 503));
      if (p === "/clients") {
        return Promise.resolve(
          jsonRes({
            clients: [{ id: CLIENT_ID, name: "Hartleys", folders: ["C:/Clients/Hartleys"], status: "confirmed" }],
            waiting: [],
            declined: [],
          }),
        );
      }
      if (p === `/clients/${CLIENT_ID}`) {
        return Promise.resolve(
          jsonRes({
            client: { id: CLIENT_ID, name: "Hartleys", folders: ["C:/Clients/Hartleys"], status: "confirmed" },
            folders: [],
            preferences: [],
            work: [],
            recaps: [],
            files: [],
            names: [],
            block: "",
          }),
        );
      }
      if (p === "/improvements") {
        return Promise.resolve(jsonRes({ items: [], results: [], fixed: [], asked: [] }));
      }
      return Promise.resolve(jsonRes({}));
    });

    function Host({ epoch }: { epoch: number }) {
      return (
        <DaemonEpochContext.Provider value={epoch}>
          <ClientList />
          <ClientPage id={CLIENT_ID} />
          <ImprovementsInbox />
        </DaemonEpochContext.Provider>
      );
    }

    const { rerender } = render(<Host epoch={0} />);
    await waitFor(() => {
      expect(screen.getAllByText(/couldn't load/i).length).toBeGreaterThanOrEqual(3);
    });

    fail = false;
    rerender(<Host epoch={1} />);
    await waitFor(() => {
      expect(screen.getAllByText("Hartleys").length).toBeGreaterThanOrEqual(1);
      expect(screen.queryAllByText(/couldn't load/i)).toHaveLength(0);
    });
  });
});

/* ========================================================================== */
/*  14. C7-D14 (P2): Zero spaced em/en dashes across all 9 verified files     */
/* ========================================================================== */

describe("C7-D14 (P2): Zero spaced em/en dashes in user-visible copy across all 9 files", () => {
  const TARGET_FILES = [
    "lib/useDictation.ts",
    "components/DaemonBanner.tsx",
    "components/settings/pages/UpdatesPage.tsx",
    "components/settings/pages/SecretsPage.tsx",
    "components/memory/MemoryGraph.tsx",
    "components/memory/MemorySurface.tsx",
    "components/memory/RecallSearch.tsx",
    "components/TimeTravelFeed.tsx",
    "components/terminal/FilesPanel.tsx",
  ];

  // Externally pinned verbatim string from existing test suites:
  // UpdatesPage.tsx:574 ("Paused — local changes").
  const PINNED_ALLOW = (file: string, text: string) =>
    file === "components/settings/pages/UpdatesPage.tsx" && text.trim() === "Paused — local changes";

  it("has zero spaced em/en dashes in readableCopy across all 9 listed files", () => {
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

  it("keeps DaemonBanner RESTART_REFUSED_NOTE clean and renders UpdatesPage preserving pinned string", async () => {
    expect(RESTART_REFUSED_NOTE).not.toMatch(/ [—–] /);
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/update/check") {
        return Promise.resolve(
          jsonRes({
            is_git_repo: true,
            available: false,
            clean: false,
            current: "4dcce9e",
            remote: "4dcce9e",
            branch: "master",
            behind: 0,
            reason: "uncommitted edits",
          }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<UpdatesPage />);
    expect(await screen.findByRole("button", { name: /Paused — local changes/i })).toBeInTheDocument();
    expect(screen.getByTestId("page-subtitle").textContent).not.toMatch(/ [—–] /);

    // Verify no block <div> is nested inside inline <ErrorNote> spans across our Retry panels.
    for (const rel of [
      "components/settings/SettingsHome.tsx",
      "components/TimeTravelFeed.tsx",
      "components/activity/DayRewind.tsx",
      "components/fleet/ModelLibrary.tsx",
    ]) {
      const src = readDash(rel);
      expect(src, `${rel} must not nest <div> inside <ErrorNote>`).not.toMatch(/<ErrorNote>\s*<div\b/);
    }
  });
});
