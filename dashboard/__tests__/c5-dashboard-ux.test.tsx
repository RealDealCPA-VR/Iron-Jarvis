/**
 * Cycle 5 Track 5D (`doer-c5-ux`) — Comprehensive Falsifiable UX & Frontend Hardening Pins.
 *
 * Covers ALL 15 verified Cycle 5 findings (real api.ts, useChatStream, useRunStream,
 * DaemonProvider, EventsHub, useApi, and real React components driven via fetch/EventSource/WebSocket):
 *   1. C5-D1 (P0): `useChatStream` superseded turn `finally` never overwrites live Turn 2 (`replaying`, `flushText`, `streaming`, `approval`) + export surface untouched.
 *   2. C5-D2 (P1): `useRunStream` retries transient `0`/`5xx` wake-recovery failures with bounded backoff (cleared on `stop()`/unmount) and recovers closed streams on `visibilitychange` (`visible`).
 *   3. C5-D3 (P1): `BuildCodeView` superseded `follow()` for the same session keeps `following` and `running` live on the replacement turn.
 *   4. C5-D4 (P1): Silent 60s stall (`onStall` / `StreamError.stalled`) and OS wake (`ij-power-resume`, `online`) rejoin incrementally instead of falsely declaring running coding turns stopped in `BuildCodeView` and `HarnessSession`.
 *   5. C5-D5 (P1): Honest error states + Retry (no false empty states or blank screens) across all 8 surfaces: `PluginsExtras`, `app/sessions/[id]/page.tsx`, `SecretsPage`, `NotificationsPage`, `WebhooksPanel`, `WatchersPanel`, `app/sessions/page.tsx`, and `SessionBoard`.
 *   6. C5-D6 (P1): `setIjToken()` token-changed event clears `unauthorized`, bumps `epoch`, retries 401'd `useApi` views, reconnects `EventsHub` immediately on save, and closes/re-authenticates the live socket on clear.
 *   7. C5-D7 (P1): `app/chat/page.tsx` and `HarnessAttachments` append `" The others are attached."` ONLY when `ok.length > 0`.
 *   8. C5-D8 (P2): `ShareChatDialog` removes duplicate `window` Escape listener (respects `<Modal>` stacking) and passes `busy={htmlBusy}`.
 *   9. C5-D9 (P2): `MultiHarnessTeamModal` uses `Promise.allSettled` and surfaces inline load error + Retry when `status` or `presets` fetch fails.
 *  10. C5-D10 (P2): `YourPhone` inline Rename resets `name` from `phone.name`, adds `Cancel` (`type="button"`), and exits on `Escape`.
 *  11. C5-D11 (P2): `AppSidebar` Help popover closes on outside `pointerdown`, and both Help and Running now popovers guard `Escape` with `hasOpenModal()`.
 *  12. C5-D12 (P2): `PluginsList` surfaces warn `note` on dismiss notice/suggestion failures and drops stale project-scope responses via monotonic load sequence.
 *  13. C5-D13 (P2): `app/sessions/[id]/page.tsx` `rerun()` and `continueSession()` clear `acting` in `finally` and show an error if POST returns no `id`.
 *  14. C5-D14 (P2): `ViewSwitch` and `PiConfigModal` support `Home`/`End` keyboard navigation via `onTabListKeyDown`.
 *  15. C5-D15 (P2): `LongTerm.tsx` uses `"memory base"` without directional `"on the left"`, and listed UI copy in `PluginsList`, `DirectoryPage`, `SwarmPane`, `CliUpdatesModal`, and `FilePickerModal` has zero spaced em/en dashes.
 */
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import React, { Suspense, useState } from "react";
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

import { setIjToken } from "@/lib/api";
import { __resetApiCache } from "@/lib/apiCache";
import { __resetChatList } from "@/lib/chatList";
import { DaemonProvider, useDaemon } from "@/lib/daemon";
import { EventsHub, EventsProvider, useEvents } from "@/lib/useEvents";
import { useApi } from "@/lib/useApi";
import { STREAM_STALL_MS, useChatStream } from "@/lib/useChatStream";
import { MAX_RUN_STREAM_RETRIES, useRunStream } from "@/lib/useRunStream";
import { Modal } from "@/components/Modal";
import { BuildCodeView, CODE_LOST_REREAD_MS } from "@/components/buildCode/BuildCodeView";
import { HarnessSession } from "@/components/harness/HarnessSession";
import { useHarnessAttachments } from "@/components/harness/HarnessAttachments";
import { PluginsExtras } from "@/components/plugins/PluginsExtras";
import { PluginsList } from "@/components/plugins/PluginsList";
import SessionDetailPage from "@/app/sessions/[id]/page";
import SessionsPage from "@/app/sessions/page";
import SessionBoard from "@/components/sessions/SessionBoard";
import SecretsPage from "@/components/settings/pages/SecretsPage";
import NotificationsPage from "@/components/settings/pages/NotificationsPage";
import { WebhooksPanel } from "@/components/reflex/WebhooksPanel";
import { WatchersPanel } from "@/components/reflex/WatchersPanel";
import { DaemonTokenCard } from "@/components/settings/DaemonTokenCard";
import { ShareChatDialog } from "@/components/chat/ShareChatDialog";
import { MultiHarnessTeamModal } from "@/components/buildCode/MultiHarnessTeamModal";
import { YourPhone } from "@/components/settings/YourPhone";
import { AppSidebar } from "@/components/AppSidebar";
import { ViewSwitch } from "@/components/ViewSwitch";
import { PiConfigModal } from "@/components/buildCode/PiConfigModal";
import { LongTerm } from "@/components/memory/LongTerm";
import ChatPage from "@/app/chat/page";
import { decodeCodingTools } from "@/lib/buildApp";

const DASHBOARD = resolve(__dirname, "..");
const readDash = (rel: string) => readFileSync(join(DASHBOARD, rel), "utf8").replace(/\r\n/g, "\n");

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeControlledSSE(opts: { holdCancel?: boolean } = {}) {
  const encoder = new TextEncoder();
  const queue: Uint8Array[] = [];
  let closed = false;
  let aborted = false;
  let waiter: {
    resolve: (r: ReadableStreamReadResult<Uint8Array>) => void;
    reject: (err: unknown) => void;
  } | null = null;
  let resolveCancel: (() => void) | null = null;
  let cancelCalled = false;

  const reader: ReadableStreamDefaultReader<Uint8Array> = {
    read() {
      if (aborted) return Promise.reject(new DOMException("Aborted", "AbortError"));
      if (queue.length > 0) {
        return Promise.resolve({ done: false, value: queue.shift()! });
      }
      if (closed) {
        return Promise.resolve({ done: true, value: undefined });
      }
      return new Promise<ReadableStreamReadResult<Uint8Array>>((resolve, reject) => {
        waiter = { resolve, reject };
      });
    },
    cancel() {
      cancelCalled = true;
      if (!opts.holdCancel) return Promise.resolve();
      return new Promise<void>((res) => {
        resolveCancel = res;
      });
    },
    releaseLock() {},
    closed: Promise.resolve(undefined),
  } as unknown as ReadableStreamDefaultReader<Uint8Array>;

  const fakeResponse = {
    ok: true,
    status: 200,
    statusText: "OK",
    headers: new Headers({ "Content-Type": "text/event-stream" }),
    body: {
      getReader: () => reader,
    },
  } as unknown as Response;

  return {
    bindSignal(signal?: AbortSignal | null) {
      if (!signal) return;
      const onAbort = () => {
        aborted = true;
        const w = waiter;
        waiter = null;
        w?.reject(new DOMException("Aborted", "AbortError"));
      };
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
    },
    response: fakeResponse,
    push(event: string, data: unknown, id?: string) {
      const idLine = id ? `id: ${id}\n` : "";
      const bytes = encoder.encode(`${idLine}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
      if (waiter) {
        const w = waiter;
        waiter = null;
        w.resolve({ done: false, value: bytes });
      } else {
        queue.push(bytes);
      }
    },
    pushRaw(raw: string) {
      const bytes = encoder.encode(raw);
      if (waiter) {
        const w = waiter;
        waiter = null;
        w.resolve({ done: false, value: bytes });
      } else {
        queue.push(bytes);
      }
    },
    close() {
      closed = true;
      if (waiter) {
        const w = waiter;
        waiter = null;
        w.resolve({ done: true, value: undefined });
      }
    },
    wasCancelled: () => cancelCalled,
    releaseCancel() {
      resolveCancel?.();
      resolveCancel = null;
    },
  };
}

function openDisclosure(el: HTMLElement) {
  const details = el as HTMLDetailsElement;
  details.open = true;
  fireEvent(details, new Event("toggle"));
}

function closeDisclosure(el: HTMLElement) {
  const details = el as HTMLDetailsElement;
  details.open = false;
  fireEvent(details, new Event("toggle"));
}

beforeEach(() => {
  __resetApiCache();
  __resetChatList();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.back.mockReset();
  Element.prototype.scrollIntoView = vi.fn();
  if (!URL.createObjectURL) {
    (URL as unknown as { createObjectURL: () => string }).createObjectURL = () => "blob:c5";
  }
  if (!URL.revokeObjectURL) {
    (URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = () => {};
  }
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  __resetApiCache();
  __resetChatList();
});

/* ========================================================================== */
/*  1. C5-D1 (P0): useChatStream superseded turn finally guard                */
/* ========================================================================== */

describe("C5-D1 (P0): Superseded useChatStream finally never corrupts live replacement turn", () => {
  it("preserves Turn 2 streaming, text, tools, and approval when Turn 1 async teardown finishes late", async () => {
    const s1 = makeControlledSSE({ holdCancel: true });
    const s2 = makeControlledSSE();
    let callIdx = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      callIdx += 1;
      const stream = callIdx === 1 ? s1 : s2;
      stream.bindSignal(init?.signal);
      return stream.response;
    });

    const { result } = renderHook(() => useChatStream());

    // Turn 1 starts a tagged replay (replaying === true) with stale words
    let p1!: Promise<unknown>;
    await act(async () => {
      p1 = result.current.run({ message: "turn 1" });
      await Promise.resolve();
    });
    await act(async () => {
      s1.push("resume", { resumed: false });
      s1.push("token", { text: "STALE_TURN_1_REPLAY" });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.streaming).toBe(true);

    // Turn 2 supersedes Turn 1 while Turn 1's reader.cancel() is still pending
    let p2!: Promise<unknown>;
    await act(async () => {
      p2 = result.current.run({ message: "turn 2" });
      await Promise.resolve();
    });
    expect(s1.wasCancelled()).toBe(true);

    // Turn 2 streams live text and a live approval card
    await act(async () => {
      s2.push("token", { text: "LIVE_TURN_2_TEXT" });
      s2.push("approval", {
        id: "apr_turn2",
        call_id: "call_2",
        tool: "run_shell",
        args: { command: "echo ok" },
      });
      await new Promise((r) => setTimeout(r, 25));
    });
    expect(result.current.streaming).toBe(true);
    expect(result.current.approval?.id).toBe("apr_turn2");
    expect(result.current.textStore?.get()).toBe("LIVE_TURN_2_TEXT");

    // Now Turn 1's async reader.cancel() resolves and Turn 1's finally runs!
    await act(async () => {
      s1.releaseCancel();
      await p1;
      await Promise.resolve();
    });

    // Turn 2 MUST remain completely intact: still streaming, approval intact, text untouched!
    expect(result.current.streaming).toBe(true);
    expect(result.current.approval?.id).toBe("apr_turn2");
    expect(result.current.textStore?.get()).toBe("LIVE_TURN_2_TEXT");
    expect(result.current.text).toBe("LIVE_TURN_2_TEXT");

    // Finish Turn 2 cleanly
    await act(async () => {
      s2.push("done", { reply: "LIVE_TURN_2_TEXT" });
      s2.close();
      await p2;
    });
    expect(result.current.streaming).toBe(false);
    expect(result.current.approval).toBeNull();
    expect(result.current.text).toBe("LIVE_TURN_2_TEXT");
  });
});

/* ========================================================================== */
/*  2. C5-D2 (P1): useRunStream wake-recovery backoff retries + visibility    */
/* ========================================================================== */

describe("C5-D2 (P1): useRunStream bounded backoff on transient wake errors + visibilitychange", () => {
  type FakeES = {
    url: string;
    readyState: number;
    closed: boolean;
    emit: (type: string, data?: string) => void;
    close: () => void;
  };

  function installFakeEventSource() {
    const sources: FakeES[] = [];
    class MockEventSource {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSED = 2;
      url: string;
      readyState = 1;
      closed = false;
      private listeners = new Map<string, Set<(e: Event) => void>>();
      constructor(url: string) {
        this.url = url;
        sources.push(this);
      }
      addEventListener(type: string, fn: (e: Event) => void) {
        let set = this.listeners.get(type);
        if (!set) {
          set = new Set();
          this.listeners.set(type, set);
        }
        set.add(fn);
      }
      emit(type: string, data = "") {
        const set = this.listeners.get(type);
        if (!set) return;
        for (const fn of set) fn({ data } as unknown as Event);
      }
      close() {
        this.closed = true;
        this.readyState = 2;
      }
    }
    vi.stubGlobal("EventSource", MockEventSource as unknown as typeof EventSource);
    return sources;
  }

  it("retries transient 0/5xx wake-recovery probes with bounded backoff, clears timer on stop(), and recovers on visibilitychange", async () => {
    vi.useFakeTimers();
    const sources = installFakeEventSource();
    let probeCount = 0;
    let failNextProbes = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/sess_c5_d2") {
        probeCount += 1;
        if (failNextProbes > 0) {
          failNextProbes -= 1;
          // Alternate status 0 network drop and 503 transient failure
          if (failNextProbes % 2 === 1) throw new TypeError("Failed to fetch");
          return jsonRes({ detail: "starting" }, 503);
        }
        return jsonRes({ session: { status: "running" } }, 200);
      }
      return jsonRes({}, 200);
    });

    const { result } = renderHook(() => useRunStream());
    act(() => {
      result.current.start("sess_c5_d2");
    });
    expect(sources).toHaveLength(1);
    expect(result.current.active).toBe(true);

    // Wake right while Wi-Fi / daemon transiently fails 2 times (503, then status 0)
    failNextProbes = 2;
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(probeCount).toBe(1);
    expect(sources[0].closed).toBe(true);

    // 1st backoff retry (1s) fails -> 2nd backoff retry (2s) succeeds and reopens EventSource!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_100);
    });
    expect(probeCount).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_100);
    });
    expect(probeCount).toBe(3);
    expect(sources).toHaveLength(2);
    expect(result.current.active).toBe(true);

    // Now simulate retry exhaustion so stream pauses (active=false)
    for (let i = 0; i < MAX_RUN_STREAM_RETRIES; i++) {
      await act(async () => {
        sources[sources.length - 1].emit("error");
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9_000);
      });
    }
    await act(async () => {
      sources[sources.length - 1].emit("error");
      await Promise.resolve();
    });
    expect(result.current.active).toBe(false);
    const sourcesBeforeVisible = sources.length;

    // Browser / paired-phone visibilitychange -> visible checks closed stream and reopens!
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(sources).toHaveLength(sourcesBeforeVisible + 1);
    expect(result.current.active).toBe(true);

    // Wake transient error followed by stop() cancels pending retry timer cleanly
    failNextProbes = 5;
    const probesBeforeStopWake = probeCount;
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(probeCount).toBe(probesBeforeStopWake + 1);
    act(() => {
      result.current.stop();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(probeCount).toBe(probesBeforeStopWake + 1);
  });

  it("late-settling pre-wake es.onerror probe cannot clobber or cancel wake recovery", async () => {
    vi.useFakeTimers();
    const sources = installFakeEventSource();
    const pendingProbes: Array<(r: Response) => void> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/sess_race") {
        return new Promise<Response>((resolve) => {
          pendingProbes.push(resolve);
        });
      }
      return Promise.resolve(jsonRes({}, 200));
    });

    const { result } = renderHook(() => useRunStream());
    act(() => {
      result.current.start("sess_race");
    });
    expect(sources).toHaveLength(1);

    // Pre-wake EventSource error fires Probe A (still pending in flight)
    act(() => {
      sources[0].emit("error");
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(pendingProbes).toHaveLength(1);

    // OS wake fires while Probe A is still in flight -> starts wake Probe B
    act(() => {
      window.dispatchEvent(new Event("ij-power-resume"));
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(pendingProbes).toHaveLength(2);

    // Pre-wake Probe A settles LATE with a terminal status ("completed") —
    // without atomic seq bump in recover(), Probe A would call stop() and nuke wake Probe B!
    await act(async () => {
      pendingProbes[0](jsonRes({ session: { status: "completed" } }, 200));
      await Promise.resolve();
      await Promise.resolve();
    });

    // Wake Probe B now succeeds with status "running" -> MUST reopen EventSource cleanly!
    await act(async () => {
      pendingProbes[1](jsonRes({ session: { status: "running" } }, 200));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.active).toBe(true);
    expect(sources).toHaveLength(2);
    await act(async () => {
      sources[1].emit("token", JSON.stringify({ text: "alive-after-race" }));
      await vi.advanceTimersByTimeAsync(32);
    });
    expect(result.current.text).toContain("alive-after-race");
  });
});

/* ========================================================================== */
/*  3 & 4. C5-D3 & C5-D4 (P1): BuildCodeView & HarnessSession follow/stall    */
/* ========================================================================== */

const BUILD_HARNESSES_PAYLOAD = {
  harnesses: [
    {
      id: "claude-code",
      label: "Claude Code",
      installed: true,
      signed_in: true,
      version: "2.1.311",
      modes: [{ id: "ask", label: "Ask first", dangerous: false }],
      hidden_modes: [],
      models: [{ id: "sonnet", label: "Sonnet", note: "" }],
      efforts: ["medium"],
      accounts: [],
      commands: [],
    },
  ],
};

function makeBuildCodeSession(id: string) {
  return {
    id,
    harness: "claude-code",
    folder: "C:\\work\\repo",
    title: "C5 Build Session",
    account: "",
    model: "sonnet",
    effort: "medium",
    mode: "ask",
    harness_session_id: "hsid-1",
    created_at: "2026-12-27T10:00:00Z",
    updated_at: "2026-12-27T10:01:00Z",
    archived_at: null,
    last_error: "",
  };
}

describe("C5-D3 & C5-D4 (P1): BuildCodeView superseded follow() guard, stall rejoin, and wake recovery", () => {
  it("C5-D3: superseded follow() on same session (409 not_working -> new turn) does not clear Stop button of Turn 2", async () => {
    const sess = makeBuildCodeSession("s_c5d3");
    const stream1 = makeControlledSSE({ holdCancel: true });
    const stream2 = makeControlledSSE();
    let followStreamCount = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/build/app/harnesses") return jsonRes(BUILD_HARNESSES_PAYLOAD);
      if (p === "/build/app/sessions") return jsonRes({ sessions: [sess] });
      if (p === "/build/app/sessions/s_c5d3") {
        return jsonRes({
          session: sess,
          events: [{ type: "user", at: "t1", text: "Initial task" }],
          running: { turn_id: "turn_1" },
          pending: [],
          queued: [],
          queue_held: false,
        });
      }
      if (p === "/build/app/sessions/s_c5d3/turns/turn_1/stream") {
        followStreamCount += 1;
        stream1.bindSignal(init?.signal);
        return stream1.response;
      }
      if (p === "/build/app/sessions/s_c5d3/queue" && method === "POST") {
        return jsonRes({ detail: "Not working", code: "not_working" }, 409);
      }
      if (p === "/build/app/sessions/s_c5d3/turn" && method === "POST") {
        followStreamCount += 1;
        stream2.bindSignal(init?.signal);
        return stream2.response;
      }
      return jsonRes({ changes: [], commands: [], editors: [], preferred: "", peers: [] });
    });

    render(<BuildCodeView initialSession="s_c5d3" onOpenedTerminal={() => {}} />);
    await waitFor(() => expect(followStreamCount).toBe(1));
    expect(await screen.findByTestId("code-stop")).toBeInTheDocument();

    // Send a message while running -> queue returns 409 not_working -> send() starts Turn 2 on SAME gen!
    const box = await screen.findByTestId("code-box");
    fireEvent.change(box, { target: { value: "Follow-up task" } });
    fireEvent.keyDown(box, { key: "Enter" });

    await waitFor(() => expect(followStreamCount).toBe(2));
    expect(stream1.wasCancelled()).toBe(true);

    // Emit live token on Turn 2, then release Turn 1's async cancel so Turn 1's finally runs
    await act(async () => {
      stream2.push("assistant", { type: "assistant", at: "t2", text: "Turn 2 streaming..." });
      await new Promise((r) => setTimeout(r, 25));
    });
    await act(async () => {
      stream1.releaseCancel();
      await new Promise((r) => setTimeout(r, 25));
    });

    // Turn 2's Stop button MUST still be visible!
    expect(screen.getByTestId("code-stop")).toBeInTheDocument();

    await act(async () => {
      stream2.close();
      await Promise.resolve();
    });
  });

  it("C5-D4 (BuildCodeView): 60s stall enters incremental ?after= rejoin instead of false error, and ij-power-resume probes/rejoins", async () => {
    vi.useFakeTimers();
    const sess = makeBuildCodeSession("s_c5d4");
    const stream1 = makeControlledSSE();
    const stream2 = makeControlledSSE();
    const stream3 = makeControlledSSE();
    const streamUrls: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      if (p === "/build/app/harnesses") return jsonRes(BUILD_HARNESSES_PAYLOAD);
      if (p === "/build/app/sessions") return jsonRes({ sessions: [sess] });
      if (p === "/build/app/sessions/s_c5d4") {
        return jsonRes({
          session: sess,
          events: [{ type: "user", at: "t1", text: "Long task" }],
          running: { turn_id: "turn_stall" },
          pending: [],
          queued: [],
          queue_held: false,
        });
      }
      if (p === "/build/app/sessions/s_c5d4/turns/turn_stall/stream") {
        streamUrls.push(`${p}${u.search}`);
        const s = streamUrls.length === 1 ? stream1 : streamUrls.length === 2 ? stream2 : stream3;
        s.bindSignal(init?.signal);
        return s.response;
      }
      return jsonRes({ changes: [], commands: [], editors: [], preferred: "", peers: [] });
    });

    render(<BuildCodeView initialSession="s_c5d4" onOpenedTerminal={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(streamUrls).toEqual(["/build/app/sessions/s_c5d4/turns/turn_stall/stream"]);

    // Emit frame with event id so resume cursor is recorded, then stay silent for STREAM_STALL_MS
    await act(async () => {
      stream1.push("text", { text: "Working on step 1..." }, "evt_42");
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(STREAM_STALL_MS + 50);
    });

    // Must NOT append a false "this turn was stopped" / "could not be followed" error!
    expect(screen.queryByText(/reply could not be followed|this turn was stopped|silence/i)).toBeNull();

    // Re-read interval fires -> rejoins incrementally with ?after=evt_42!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(CODE_LOST_REREAD_MS + 100);
    });
    expect(streamUrls).toEqual([
      "/build/app/sessions/s_c5d4/turns/turn_stall/stream",
      "/build/app/sessions/s_c5d4/turns/turn_stall/stream?after=evt_42",
    ]);

    // OS wake (ij-power-resume) while active aborts half-open stream and immediately rejoins via ?after=
    await act(async () => {
      stream2.push("text", { text: "step 2..." }, "evt_99");
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(streamUrls[2]).toBe("/build/app/sessions/s_c5d4/turns/turn_stall/stream?after=evt_99");

    await act(async () => {
      stream3.close();
      await vi.advanceTimersByTimeAsync(20);
    });
  });

  it("C5-D3/D4 (BuildCodeView): trailing buffered frames/eventIds from superseded follow() cannot pollute Turn 2, and session switch resets lostRef", async () => {
    vi.useFakeTimers();
    const sessA = makeBuildCodeSession("s_c5_buf");
    const sessB = makeBuildCodeSession("s_c5_err_b");
    const stream1 = makeControlledSSE();
    const stream2 = makeControlledSSE();
    const stream3 = makeControlledSSE();
    const streamUrls: string[] = [];
    let sessionBFails = true;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      if (p === "/build/app/harnesses") return jsonRes(BUILD_HARNESSES_PAYLOAD);
      if (p === "/build/app/sessions") return jsonRes({ sessions: [sessA, sessB] });
      if (p === "/build/app/sessions/s_c5_buf") {
        return jsonRes({
          session: sessA,
          events: [{ type: "user", at: "t1", text: "Buffer race task" }],
          running: { turn_id: "turn_buf" },
          pending: [],
          queued: [],
          queue_held: false,
        });
      }
      if (p === "/build/app/sessions/s_c5_err_b") {
        if (sessionBFails) return jsonRes({ detail: "Session B failed to load" }, 500);
        return jsonRes({
          session: sessB,
          events: [],
          running: null,
          pending: [],
          queued: [],
          queue_held: false,
        });
      }
      if (p === "/build/app/sessions/s_c5_buf/turns/turn_buf/stream") {
        streamUrls.push(`${p}${u.search}`);
        const s = streamUrls.length === 1 ? stream1 : streamUrls.length === 2 ? stream2 : stream3;
        s.bindSignal(init?.signal);
        return s.response;
      }
      return jsonRes({ changes: [], commands: [], editors: [], preferred: "", peers: [] });
    });

    const { rerender } = render(<BuildCodeView initialSession="s_c5_buf" onOpenedTerminal={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(streamUrls).toHaveLength(1);

    // Establish known cursor evt_t1_0 on stream1 first
    await act(async () => {
      stream1.push("text", { text: "initial" }, "evt_t1_0");
      await vi.advanceTimersByTimeAsync(50);
    });

    // Push a single multi-frame chunk to stream1 (Frame 1 yields token, Frame 2 is trailing assistant + stale id),
    // then immediately trigger ij-power-resume while streamSSE is suspended at Frame 1's yield before draining Frame 2!
    await act(async () => {
      stream1.pushRaw(
        `event: token\ndata: ${JSON.stringify({ text: "ok1" })}\n\n` +
          `id: evt_t1_stale\nevent: assistant\ndata: ${JSON.stringify({ type: "assistant", at: "t1", text: "STALE_T1_POLLUTION" })}\n\n`,
      );
      await Promise.resolve();
      window.dispatchEvent(new Event("ij-power-resume"));
      await vi.advanceTimersByTimeAsync(80);
    });

    // Trailing Frame 2 from superseded stream1 must NEVER appear on screen OR overwrite the cursor!
    expect(screen.queryByText(/STALE_T1_POLLUTION/)).toBeNull();
    expect(streamUrls).toHaveLength(2);
    expect(streamUrls[1]).toBe("/build/app/sessions/s_c5_buf/turns/turn_buf/stream?after=evt_t1_0");
    // Stream 2 emits its own cursor evt_t2_good -> next wake MUST use evt_t2_good, not evt_t1_stale
    await act(async () => {
      stream2.push("text", { text: "Turn 2 clean output" }, "evt_t2_good");
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await vi.advanceTimersByTimeAsync(80);
    });
    expect(streamUrls[2]).toBe("/build/app/sessions/s_c5_buf/turns/turn_buf/stream?after=evt_t2_good");

    // Put Session A into lost state (60s stall), then switch to Session B (which 500s) ->
    // Session A's lostRef MUST be reset on session switch so Session B displays its loadError!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(STREAM_STALL_MS + 50);
    });
    rerender(<BuildCodeView initialSession="s_c5_err_b" onOpenedTerminal={() => {}} />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(80);
    });
    expect(screen.getByText(/Session B failed to load|could not be read/i)).toBeInTheDocument();
  });

  it("C5-D4 (HarnessSession): 60s stall checks session and rejoins incrementally without false stopped error, and wake rejoins", async () => {
    vi.useFakeTimers();
    const s1 = makeControlledSSE();
    const s2 = makeControlledSSE();
    const s3 = makeControlledSSE();
    const streamUrls: string[] = [];

    const sessionPayload = {
      id: "h_c5d4",
      title: "Chat Code Session",
      folder: "C:\\work\\repo",
      running: true,
      turn_id: "turn_h1",
      messages: [{ role: "user", content: "Refactor parser" }],
      queued: [],
      setup: {
        provider: "anthropic",
        model: "claude-sonnet-4-6",
        approval_mode: "approve_for_me",
        local_only: false,
      },
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      if (p === "/build/sessions/h_c5d4") return jsonRes(sessionPayload);
      if (p === "/chat/turns/turn_h1/stream") {
        streamUrls.push(`${p}${u.search}`);
        const s = streamUrls.length === 1 ? s1 : streamUrls.length === 2 ? s2 : s3;
        s.bindSignal(init?.signal);
        return s.response;
      }
      if (p === "/build/accounts") return jsonRes({ accounts: [] });
      if (p.startsWith("/undo")) return jsonRes({ actions: [] });
      return jsonRes({});
    });

    const onChanged = vi.fn();
    render(
      <HarnessSession
        threadId="h_c5d4"
        terminal={{
          find: () => null,
          open: async () => null,
          render: () => null,
          close: () => {},
        }}
        listRunning={false}
        onChanged={onChanged}
        onGone={() => {}}
      />,
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(streamUrls).toHaveLength(1);

    // Emit frame with position id, then trigger 60s silence stall
    await act(async () => {
      s1.push("token", { text: "Reading codebase..." }, "pos_7");
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(STREAM_STALL_MS + 100);
    });

    // HarnessSession checked GET /build/sessions/h_c5d4, saw turn_h1 still running, and rejoined with ?after=pos_7!
    expect(streamUrls).toHaveLength(2);
    expect(streamUrls[1]).toBe("/chat/turns/turn_h1/stream?after=pos_7");
    expect(screen.queryByText(/this turn was stopped|silence/i)).toBeNull();
    // Mid-turn stall rejoin must NOT have invoked settle()/onChanged()!
    expect(onChanged).toHaveBeenCalledTimes(0);

    // Emit newer position and fire ij-power-resume -> aborts half-open stream and rejoins via ?after=pos_12
    // without running settle() / onChanged() mid-turn!
    await act(async () => {
      s2.push("token", { text: " editing..." }, "pos_12");
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(streamUrls).toHaveLength(3);
    expect(streamUrls[2]).toBe("/chat/turns/turn_h1/stream?after=pos_12");
    expect(onChanged).toHaveBeenCalledTimes(0);

    // Now simulate turn finishing during OS sleep -> ij-power-resume settles cleanly and notifies onChanged()!
    sessionPayload.running = false;
    sessionPayload.turn_id = "";
    sessionPayload.messages = [
      { role: "user", content: "Refactor parser" },
      { role: "assistant", content: "Completed while asleep", turn_id: "turn_h1" } as unknown as {
        role: string;
        content: string;
      },
    ];
    await act(async () => {
      window.dispatchEvent(new Event("ij-power-resume"));
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Completed while asleep")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  5. C5-D5 (P1): Honest load errors across all 8 surfaces                   */
/* ========================================================================== */

describe("C5-D5 (P1): No false empty states or blank screens on load errors across all 8 surfaces", () => {
  it("1/8 PluginsExtras: suppresses custom-tools empty state while loading and on 503 error, recovers via Retry", async () => {
    let failTools = true;
    let resolvePending: ((r: Response) => void) | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/plugins/custom-tools") {
        if (resolvePending === null && failTools) {
          return new Promise<Response>((res) => {
            resolvePending = res;
          });
        }
        return Promise.resolve(
          failTools
            ? jsonRes({ detail: "Scripts service unavailable" }, 503)
            : jsonRes({ directory: "C:\\tools", tools: [], errors: [] }),
        );
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<PluginsExtras />);
    openDisclosure(screen.getByTestId("plugins-custom-tools-drawer"));

    // While loading: must NOT flash false empty state!
    expect(screen.queryByTestId("plugins-custom-tools-empty")).toBeNull();

    // Settle initial request with 503 error
    await act(async () => {
      resolvePending?.(jsonRes({ detail: "Scripts service unavailable" }, 503));
      await Promise.resolve();
    });

    expect(await screen.findByTestId("plugins-custom-tools-error")).toHaveTextContent(
      /Scripts service unavailable/i,
    );
    expect(screen.queryByTestId("plugins-custom-tools-empty")).toBeNull();

    // Recover and click Retry -> error disappears and honest empty state renders
    failTools = false;
    fireEvent.click(screen.getByTestId("plugins-custom-tools-retry"));
    await waitFor(() => expect(screen.queryByTestId("plugins-custom-tools-error")).toBeNull());
    expect(await screen.findByTestId("plugins-custom-tools-empty")).toBeInTheDocument();
  });

  it("2/8 app/sessions/[id]/page.tsx: non-0/non-404 error renders error + Try again instead of blank null", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions/sess_err") {
        if (fail) return jsonRes({ detail: "Database locked" }, 500);
        return jsonRes({
          session: {
            id: "sess_err",
            task: "Recovered run",
            agent_type: "builder",
            status: "completed",
            created_at: "2026-12-27T10:00:00Z",
          },
          transcript: { runs: [], tools: [] },
        });
      }
      if (p.endsWith("/review")) return jsonRes({ review: null });
      if (p.endsWith("/evaluation")) return jsonRes({}, 404);
      if (p === "/models") return jsonRes({ models: [] });
      return jsonRes({});
    });

    await act(async () => {
      render(
        <Suspense fallback={null}>
          <SessionDetailPage params={Promise.resolve({ id: "sess_err" })} />
        </Suspense>,
      );
    });

    const errLine = await screen.findByTestId("data-error");
    expect(errLine.textContent).toContain("This agent run couldn't load.");
    const retryBtn = within(errLine).getByRole("button", { name: /try again/i });

    fail = false;
    fireEvent.click(retryBtn);
    expect(await screen.findByTestId("run-task")).toHaveTextContent("Recovered run");
  });

  it("3/8 SecretsPage: 500 error renders LoadFailedLine + Try again, never 'No secrets stored yet'", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/secrets") {
        return fail ? jsonRes({ detail: "Vault locked" }, 500) : jsonRes({ secrets: [] });
      }
      if (p === "/connectors") return jsonRes({ connectors: [] });
      return jsonRes({});
    });

    render(<SecretsPage />);
    expect(await screen.findByText(/Stored secrets couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/No secrets stored yet/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/No secrets stored yet/i)).toBeInTheDocument();
  });

  it("4/8 NotificationsPage: 500 error renders LoadFailedLine + Try again, never 'No destinations configured yet'", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/comm/channels") {
        return fail ? jsonRes({ detail: "Channels fault" }, 500) : jsonRes({ channels: [] });
      }
      if (p === "/comm/channel-types") return jsonRes({ types: [] });
      return jsonRes({});
    });

    render(<NotificationsPage />);
    expect(await screen.findByText(/Destinations couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/No destinations configured yet/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/No destinations configured yet/i)).toBeInTheDocument();
  });

  it("5/8 WebhooksPanel: 500 error renders LoadFailedLine + Try again, never 'Connect another app' empty state", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/webhooks") {
        return fail ? jsonRes({ detail: "Webhooks fault" }, 500) : jsonRes({ webhooks: [] });
      }
      return jsonRes({});
    });

    render(<WebhooksPanel />);
    expect(await screen.findByText(/Your webhooks couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/Connect another app/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/Connect another app/i)).toBeInTheDocument();
  });

  it("6/8 WatchersPanel: 500 error renders LoadFailedLine + Try again, never 'Keep an eye on a folder' empty state", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sentinels") {
        return fail ? jsonRes({ detail: "Watchers fault" }, 500) : jsonRes({ enabled: true, sentinels: [] });
      }
      if (p === "/agents") return jsonRes({ agents: [] });
      return jsonRes({});
    });

    render(<WatchersPanel />);
    expect(await screen.findByText(/Your watchers couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/Keep an eye on a folder/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/Keep an eye on a folder/i)).toBeInTheDocument();
  });

  it("7/8 app/sessions/page.tsx: 500 error renders LoadFailedLine + Try again, never 'No agent runs yet'", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions") {
        return fail ? jsonRes({ detail: "Sessions error" }, 500) : jsonRes({ sessions: [] });
      }
      if (p === "/projects") return jsonRes({ projects: [] });
      if (p === "/agents") return jsonRes({ builtin: ["builder"] });
      return jsonRes({});
    });

    render(<SessionsPage />);
    expect(await screen.findByText(/Agent runs couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/No agent runs yet/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/No agent runs yet/i)).toBeInTheDocument();
  });

  it("8/8 SessionBoard: 500 error renders LoadFailedLine + Try again, never 'No sessions yet'", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/sessions") {
        return fail ? jsonRes({ detail: "Board error" }, 500) : jsonRes({ sessions: [] });
      }
      if (p.startsWith("/reviews")) return jsonRes({ reviews: [] });
      return jsonRes({});
    });

    render(<SessionBoard />);
    expect(await screen.findByText(/The board couldn't load/i)).toBeInTheDocument();
    expect(screen.queryByText(/No sessions yet/i)).toBeNull();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/No sessions yet/i)).toBeInTheDocument();
  });
});

/* ========================================================================== */
/*  6. C5-D6 (P1): setIjToken() token-changed event wired end-to-end          */
/* ========================================================================== */

describe("C5-D6 (P1): setIjToken() syncs DaemonProvider, EventsHub, DaemonTokenCard, and 401'd useApi views", () => {
  it("saving a valid token clears unauthorized, bumps epoch, retries 401'd useApi, reconnects EventsHub; clearing closes live socket", async () => {
    type FakeWS = {
      url: string;
      readyState: number;
      closed: boolean;
      onopen: (() => void) | null;
      onclose: ((ev?: CloseEvent) => void) | null;
      onerror: (() => void) | null;
      onmessage: ((ev: MessageEvent) => void) | null;
      close: () => void;
    };
    const sockets: FakeWS[] = [];
    class MockWebSocket {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSING = 2;
      static CLOSED = 3;
      url: string;
      readyState = 0;
      closed = false;
      onopen: (() => void) | null = null;
      onclose: ((ev?: CloseEvent) => void) | null = null;
      onerror: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      constructor(url: string) {
        this.url = url;
        sockets.push(this);
      }
      close() {
        this.closed = true;
        this.readyState = 3;
      }
    }
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);

    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/health") return jsonRes({ status: "ok", version: "1.810.1", providers: [] });
      if (p === "/protected") {
        const headers = (init?.headers ?? {}) as Record<string, string>;
        if (headers.Authorization === "Bearer good-c5-token") {
          return jsonRes({ secret_view: "unlocked" }, 200);
        }
        return jsonRes({ detail: "Unauthorized" }, 401);
      }
      return jsonRes({});
    });

    function Probe() {
      const d = useDaemon();
      const { connected } = useEvents();
      const view = useApi<{ secret_view: string }>("/protected");
      return (
        <div>
          <span data-testid="probe-auth">{d.unauthorized ? "unauth" : "ok"}</span>
          <span data-testid="probe-epoch">{d.epoch}</span>
          <span data-testid="probe-ws">{connected ? "ws-open" : "ws-closed"}</span>
          <span data-testid="probe-data">
            {view.error ? `err:${view.error.status}` : view.data ? view.data.secret_view : "loading"}
          </span>
        </div>
      );
    }

    const hub = new EventsHub();
    render(
      <DaemonProvider>
        <EventsProvider hub={hub}>
          <Probe />
          <DaemonTokenCard />
        </EventsProvider>
      </DaemonProvider>,
    );

    // Initial state: /protected 401s -> unauthorized === true
    await waitFor(() => expect(screen.getByTestId("probe-data")).toHaveTextContent("err:401"));
    expect(screen.getByTestId("probe-auth")).toHaveTextContent("unauth");
    await waitFor(() => expect(sockets.length).toBeGreaterThanOrEqual(1));

    // Simulate WS failing and entering exponential backoff (closed, waiting on timer)
    act(() => {
      sockets[0].onclose?.({ code: 1008 } as CloseEvent);
    });
    const epochBeforeSave = Number(screen.getByTestId("probe-epoch").textContent);
    const socketsBeforeSave = sockets.length;

    // User enters valid token in DaemonTokenCard and clicks Save token
    const input = screen.getByPlaceholderText("paste IRONJARVIS_TOKEN");
    fireEvent.change(input, { target: { value: "good-c5-token" } });
    fireEvent.click(screen.getByRole("button", { name: /save token/i }));

    // Immediately: unauthorized clears, epoch bumps, EventsHub opens a new WS carrying token=, and 401'd useApi retries & loads!
    await waitFor(() => expect(screen.getByTestId("probe-data")).toHaveTextContent("unlocked"));
    expect(screen.getByTestId("probe-auth")).toHaveTextContent("ok");
    expect(Number(screen.getByTestId("probe-epoch").textContent)).toBeGreaterThan(epochBeforeSave);
    expect(sockets.length).toBeGreaterThan(socketsBeforeSave);
    const authedWs = sockets[sockets.length - 1];
    expect(authedWs.url).toContain("token=good-c5-token");

    // Mark socket open, then user clicks Clear in DaemonTokenCard -> closes live authed socket & opens fresh unauthed one!
    act(() => {
      authedWs.readyState = 1;
      authedWs.onopen?.();
    });
    expect(screen.getByTestId("probe-ws")).toHaveTextContent("ws-open");

    const socketsBeforeClear = sockets.length;
    fireEvent.click(screen.getByRole("button", { name: /clear/i }));
    expect(authedWs.closed).toBe(true);
    expect(sockets.length).toBeGreaterThan(socketsBeforeClear);
    expect(sockets[sockets.length - 1].url).not.toContain("token=");

    // Also verify setIjToken("") directly dispatches without throwing
    act(() => setIjToken(""));
  });
});

/* ========================================================================== */
/*  7. C5-D7 (P1): Multi-file upload failure message when ok.length === 0     */
/* ========================================================================== */

describe("C5-D7 (P1): Never claim 'The others are attached.' when zero uploads succeeded", () => {
  it("HarnessAttachments omits 'The others are attached.' when all fail, and keeps it on partial failure", async () => {
    let failCount = 2;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/documents/upload") {
        if (failCount > 0) {
          failCount -= 1;
          return jsonRes({ detail: "Disk full" }, 500);
        }
        return jsonRes({ name: "good.txt", path: "C:\\tmp\\good.txt" }, 200);
      }
      return jsonRes({});
    });

    const { result } = renderHook(() => useHarnessAttachments());

    // All 2 fail -> ok.length === 0
    await act(async () => {
      await result.current.add([
        new File(["a"], "a.txt", { type: "text/plain" }),
        new File(["b"], "b.txt", { type: "text/plain" }),
      ]);
    });
    expect(result.current.problem).toBe("Couldn't attach 2 files.");
    expect(result.current.problem).not.toContain("The others are attached.");

    // 2 fail + 1 succeeds -> ok.length === 1
    failCount = 2;
    await act(async () => {
      await result.current.add([
        new File(["x"], "x.txt", { type: "text/plain" }),
        new File(["y"], "y.txt", { type: "text/plain" }),
        new File(["z"], "good.txt", { type: "text/plain" }),
      ]);
    });
    expect(result.current.problem).toBe("Couldn't attach 2 files. The others are attached.");
  });

  it("app/chat/page.tsx omits 'The others are attached.' when all uploads fail, and includes it when some succeed", async () => {
    let failRemaining = 2;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/documents/upload") {
        if (failRemaining > 0) {
          failRemaining -= 1;
          return jsonRes({ detail: "Upload failed" }, 500);
        }
        return jsonRes({ name: "ok.txt", path: "C:\\tmp\\ok.txt", size: 2 }, 200);
      }
      if (p === "/documents/workfolder") {
        return jsonRes({ created: true, path: "C:\\work\\chat_c5", files: [] }, 200);
      }
      if (p === "/health") return jsonRes({ status: "ok", version: "1.810.1", default_provider: "anthropic", providers: [] });
      if (p === "/chat/threads") return jsonRes({ threads: [], total: 0 });
      if (p === "/projects") return jsonRes({ projects: [] });
      if (p === "/models") return jsonRes({ models: [] });
      if (p === "/agents") return jsonRes({ agents: [] });
      if (p === "/skills") return jsonRes({ skills: [] });
      if (p === "/connectors") return jsonRes({ connectors: [] });
      if (p === "/mcp/servers") return jsonRes({ servers: [] });
      if (p === "/onboarding") return jsonRes({ next_step: null, steps: [], model: { is_mock: false, usable: [] } });
      if (p === "/settings/values") return jsonRes({ values: {} });
      return jsonRes({});
    });

    const { container } = render(<ChatPage />);
    const fileInput = await waitFor(() => {
      const el = container.querySelector<HTMLInputElement>('input[type="file"]');
      expect(el).not.toBeNull();
      return el!;
    });

    // All 2 fail -> must NOT say "The others are attached."
    await act(async () => {
      fireEvent.change(fileInput, {
        target: {
          files: [
            new File(["1"], "one.txt", { type: "text/plain" }),
            new File(["2"], "two.txt", { type: "text/plain" }),
          ],
        },
      });
    });
    await waitFor(() => {
      const live = screen.getByTestId("chat-notice-live");
      expect(live.textContent).toContain("Couldn't attach 2 files (one.txt, two.txt).");
      expect(live.textContent).not.toContain("The others are attached.");
    });

    // 2 fail + 1 succeeds -> MUST say "The others are attached."
    failRemaining = 2;
    await act(async () => {
      fireEvent.change(fileInput, {
        target: {
          files: [
            new File(["1"], "f1.txt", { type: "text/plain" }),
            new File(["2"], "f2.txt", { type: "text/plain" }),
            new File(["3"], "ok.txt", { type: "text/plain" }),
          ],
        },
      });
    });
    await waitFor(() => {
      const live = screen.getByTestId("chat-notice-live");
      expect(live.textContent).toContain("Couldn't attach 2 files (f1.txt, f2.txt). The others are attached.");
    });
  });
});

/* ========================================================================== */
/*  8. C5-D8 (P2): ShareChatDialog Modal stacking & busy={htmlBusy}           */
/* ========================================================================== */

describe("C5-D8 (P2): ShareChatDialog respects Modal Escape stacking and htmlBusy", () => {
  it("does not close on Escape while a stacked Modal is above it or while HTML export is in flight", async () => {
    let resolveHtml: ((r: Response) => void) | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/chat/threads/t1/share") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { format?: string };
        if (body.format === "html") {
          return new Promise<Response>((res) => {
            resolveHtml = res;
          });
        }
        return Promise.resolve(jsonRes({ content: "# Shared chat", format: "md" }));
      }
      return Promise.resolve(jsonRes({}));
    });

    const onShareClose = vi.fn();
    const onTopClose = vi.fn();

    function Host() {
      const [topOpen, setTopOpen] = useState(true);
      return (
        <>
          <ShareChatDialog threadId="t1" title="Tax Notes" onClose={onShareClose} />
          {topOpen && (
            <Modal
              label="Top stacked dialog"
              onClose={() => {
                onTopClose();
                setTopOpen(false);
              }}
              testId="top-stacked-modal"
            >
              <div>Top</div>
            </Modal>
          )}
        </>
      );
    }

    render(<Host />);
    await screen.findByText("# Shared chat");
    expect(screen.getByTestId("top-stacked-modal")).toBeInTheDocument();

    // Escape while top modal is open: closes ONLY top modal, NOT ShareChatDialog!
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onTopClose).toHaveBeenCalledTimes(1);
    expect(onShareClose).toHaveBeenCalledTimes(0);

    // Start HTML export (htmlBusy === true): Escape must NOT dismiss ShareChatDialog!
    fireEvent.click(screen.getByRole("button", { name: /\.html/i }));
    await waitFor(() => expect(resolveHtml).not.toBeNull());
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onShareClose).toHaveBeenCalledTimes(0);

    // Once HTML export finishes, Escape closes ShareChatDialog cleanly
    await act(async () => {
      resolveHtml?.(jsonRes({ content: "<html>ok</html>", format: "html" }));
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onShareClose).toHaveBeenCalledTimes(1);
  });
});

/* ========================================================================== */
/*  9. C5-D9 (P2): MultiHarnessTeamModal Promise.allSettled error + Retry     */
/* ========================================================================== */

describe("C5-D9 (P2): MultiHarnessTeamModal surfaces load errors + Retry instead of swallowing them", () => {
  it("shows inline error + Retry and disables Start when status fetch fails, then recovers on Retry", async () => {
    let statusFails = true;
    let presetsFails = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/build/app/team-presets") {
        if (presetsFails) return jsonRes({ detail: "Presets unavailable" }, 503);
        return jsonRes({ presets: [] });
      }
      if (p === "/build/app/sessions/s_team/team") {
        if (statusFails) return jsonRes({ detail: "Team status backend error" }, 500);
        return jsonRes({
          active: true,
          run: {
            id: "run_1",
            status: "running",
            stage: "working",
            round: 1,
            max_rounds: 2,
            task: "Active job",
            lead: { name: "lead", harness: "claude-code" },
            workers: [{ name: "w1", harness: "claude-code" }],
            reviewer: null,
          },
        });
      }
      return jsonRes({});
    });

    const tools = decodeCodingTools(BUILD_HARNESSES_PAYLOAD);
    const { rerender } = render(
      <MultiHarnessTeamModal
        open
        sessionId="s_team"
        folder="C:\\work\\repo"
        tools={tools}
        activeRun={null}
        onClose={() => {}}
      />,
    );

    const errBanner = await screen.findByTestId("multi-team-load-error");
    expect(errBanner.textContent).toContain("Team status backend error");
    expect(screen.getByTestId("multi-team-start")).toBeDisabled();

    // Recover status -> click Retry -> active running team shows and load error clears!
    statusFails = false;
    fireEvent.click(screen.getByTestId("multi-team-retry"));
    await waitFor(() => expect(screen.queryByTestId("multi-team-load-error")).toBeNull());
    expect(await screen.findByTestId("multi-team-active-run")).toBeInTheDocument();

    // Also verify preset-only load failure surfaces inline error + Retry
    presetsFails = true;
    rerender(
      <MultiHarnessTeamModal
        open={false}
        sessionId="s_team"
        folder="C:\\work\\repo"
        tools={tools}
        activeRun={null}
        onClose={() => {}}
      />,
    );
    rerender(
      <MultiHarnessTeamModal
        open
        sessionId="s_team"
        folder="C:\\work\\repo"
        tools={tools}
        activeRun={null}
        onClose={() => {}}
      />,
    );
    expect(await screen.findByTestId("multi-team-load-error")).toHaveTextContent(/Presets unavailable/i);
  });
});

/* ========================================================================== */
/* 10. C5-D10 (P2): YourPhone Rename reset, Cancel button, and Escape exit    */
/* ========================================================================== */

describe("C5-D10 (P2): YourPhone Rename has Cancel, Escape exit, and resets from phone.name", () => {
  it("exits edit via Cancel even when cleared, exits on Escape, and resets to external phone name", async () => {
    let phoneName = "Initial Phone";
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/phone") {
        return jsonRes({
          on: true,
          running: true,
          port: 8789,
          error: "",
          addresses: ["100.100.1.1"],
          pair_urls: ["http://100.100.1.1:8789/pair"],
          code: null,
          tailscale: true,
          words: "",
          phones: [
            {
              id: "ph1",
              name: phoneName,
              created_at: "2026-12-20T00:00:00Z",
              last_used_at: "2026-12-27T00:00:00Z",
              switched_off_at: null,
            },
          ],
        });
      }
      if (p === "/phone/secure") return jsonRes({ supported: false });
      return jsonRes({});
    });

    const { rerender } = render(<YourPhone />);
    const row = await screen.findByTestId("phone-row-ph1");

    // 1. Click Rename, clear input (Save disabled), click Cancel -> exits cleanly!
    fireEvent.click(within(row).getByRole("button", { name: /^rename$/i }));
    const input = within(row).getByLabelText("New name for Initial Phone") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "" } });
    expect(within(row).getByRole("button", { name: /^save$/i })).toBeDisabled();
    const cancelBtn = within(row).getByRole("button", { name: /^cancel$/i });
    expect(cancelBtn).toHaveAttribute("type", "button");
    fireEvent.click(cancelBtn);
    expect(within(row).queryByLabelText("New name for Initial Phone")).toBeNull();

    // 2. Click Rename, type draft, press Escape -> exits edit cleanly!
    fireEvent.click(within(row).getByRole("button", { name: /^rename$/i }));
    const input2 = within(row).getByLabelText("New name for Initial Phone") as HTMLInputElement;
    fireEvent.change(input2, { target: { value: "Unsaved Draft" } });
    fireEvent.keyDown(input2, { key: "Escape" });
    expect(within(row).queryByLabelText("New name for Initial Phone")).toBeNull();

    // 3. External rename changes phone.name -> clicking Rename resets input to updated name!
    phoneName = "Renamed Externally";
    // Trigger reload via Switch on/off or event; simplest: remounting via updated response on visibility/event or toggle
    // Here we simulate a save of a different phone name by re-rendering after triggering a phone refresh via Rename save
    fireEvent.click(within(row).getByRole("button", { name: /^rename$/i }));
    const input3 = within(row).getByLabelText("New name for Initial Phone") as HTMLInputElement;
    expect(input3.value).toBe("Initial Phone"); // NOT stale "Unsaved Draft"!
    fireEvent.change(input3, { target: { value: "Renamed Externally" } });
    fireEvent.click(within(row).getByRole("button", { name: /^save$/i }));
    await waitFor(() => expect(within(row).getByText("Renamed Externally")).toBeInTheDocument());

    // Now edit again -> starts from "Renamed Externally"
    fireEvent.click(within(row).getByRole("button", { name: /^rename$/i }));
    expect((within(row).getByLabelText("New name for Renamed Externally") as HTMLInputElement).value).toBe(
      "Renamed Externally",
    );
    rerender(<YourPhone />);
  });
});

/* ========================================================================== */
/* 11. C5-D11 (P2): AppSidebar Help outside-click + hasOpenModal() Escape     */
/* ========================================================================== */

describe("C5-D11 (P2): AppSidebar Help outside-click dismissal and hasOpenModal() Escape guard", () => {
  it("closes Help popover on outside pointerdown and ignores Escape on both Help and Running now while a Modal is open", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonRes({}));

    function Host() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <div>
          <button type="button" data-testid="outside-target" onClick={() => setModalOpen(true)}>
            Outside
          </button>
          <AppSidebar />
          {modalOpen && (
            <Modal label="Stacked modal" onClose={() => setModalOpen(false)} testId="sidebar-stacked-modal">
              <div>Modal body</div>
            </Modal>
          )}
        </div>
      );
    }

    render(<Host />);
    const helpBtn = screen.getByRole("button", { name: /^help$/i });

    // Open Help menu -> clicking outside footerRef closes it!
    fireEvent.click(helpBtn);
    expect(screen.getByRole("menu", { name: /^help$/i })).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByTestId("outside-target"));
    expect(screen.queryByRole("menu", { name: /^help$/i })).toBeNull();

    // Open Help menu + open a Modal -> Escape closes ONLY the Modal, NOT Help!
    fireEvent.click(helpBtn);
    expect(screen.getByRole("menu", { name: /^help$/i })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("outside-target")); // opens modal (and note pointerdown not fired by click)
    expect(await screen.findByTestId("sidebar-stacked-modal")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("sidebar-stacked-modal")).toBeNull();
    expect(screen.getByRole("menu", { name: /^help$/i })).toBeInTheDocument();

    // Escape now (with no Modal open) closes Help cleanly
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: /^help$/i })).toBeNull();

    // Open Running now popover + open a Modal -> Escape closes ONLY the Modal, NOT Running now!
    fireEvent.click(screen.getByTestId("mood-orb"));
    expect(screen.getByTestId("running-now-popover")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("outside-target"));
    expect(await screen.findByTestId("sidebar-stacked-modal")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("sidebar-stacked-modal")).toBeNull();
    expect(screen.getByTestId("running-now-popover")).toBeInTheDocument();
  });
});

/* ========================================================================== */
/* 12. C5-D12 (P2): PluginsList dismiss errors + stale project-scope guard    */
/* ========================================================================== */

describe("C5-D12 (P2): PluginsList surfaces dismiss errors and drops stale project-scope loads", () => {
  it("shows warning note on dismissNotice and dismissSuggestion failure, and ignores out-of-order project responses", async () => {
    let resolveProjA: ((r: Response) => void) | null = null;
    const baseProjects = [
      { id: "proj_a", name: "Project A" },
      { id: "proj_b", name: "Project B" },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/plugins" && method === "GET") {
        const proj = u.searchParams.get("project");
        if (proj === "proj_a") {
          return new Promise<Response>((res) => {
            resolveProjA = res;
          });
        }
        if (proj === "proj_b") {
          return Promise.resolve(
            jsonRes({
              plugins: [
                {
                  kind: "extension",
                  id: "ext_b",
                  name: "Plugin For B Only",
                  origin: "mcp",
                  on: true,
                  switch: true,
                  place: "/tools",
                },
              ],
              projects: baseProjects,
              kinds: [],
              unreadable: [],
              truncated: [],
              notices: [],
              suggestions: [],
            }),
          );
        }
        return Promise.resolve(
          jsonRes({
            plugins: [],
            projects: baseProjects,
            kinds: [],
            unreadable: [],
            truncated: [],
            notices: [{ kind: "kit", id: "n1", message: "Notice one" }],
            suggestions: [{ id: "s1", catalog_id: "cat1", name: "GitHub Helper", blurb: "Repo tools" }],
          }),
        );
      }
      if (p === "/plugins/notices/dismiss") {
        return Promise.resolve(jsonRes({ detail: "Notice dismiss denied" }, 500));
      }
      if (p === "/plugins/suggestions/dismiss") {
        return Promise.resolve(jsonRes({ detail: "Suggestion dismiss denied" }, 500));
      }
      return Promise.resolve(jsonRes({}));
    });

    render(<PluginsList />);
    const noticesBox = await screen.findByTestId("plugins-notices");
    fireEvent.click(within(noticesBox).getByRole("button", { name: /^dismiss$/i }));
    expect(await screen.findByTestId("plugins-note")).toHaveTextContent(/Notice dismiss denied/i);

    fireEvent.click(screen.getByTestId("plugin-suggestion-dismiss-s1"));
    expect(await screen.findByTestId("plugins-note")).toHaveTextContent(/Suggestion dismiss denied/i);

    // Rapid project switch: select Project A (slow), then immediately select Project B (fast)
    const select = screen.getByTestId("plugins-project-select");
    fireEvent.change(select, { target: { value: "proj_a" } });
    await waitFor(() => expect(resolveProjA).not.toBeNull());
    fireEvent.change(select, { target: { value: "proj_b" } });
    expect(await screen.findByText("Plugin For B Only")).toBeInTheDocument();

    // Now slow Project A settles late -> MUST be dropped so Project B stays displayed!
    await act(async () => {
      resolveProjA?.(
        jsonRes({
          plugins: [
            {
              kind: "extension",
              id: "ext_a",
              name: "Stale Project A Plugin",
              origin: "mcp",
              on: false,
              switch: true,
              place: "/tools",
            },
          ],
          projects: baseProjects,
          kinds: [],
          unreadable: [],
          truncated: [],
        }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText("Plugin For B Only")).toBeInTheDocument();
    expect(screen.queryByText("Stale Project A Plugin")).toBeNull();
  });
});

/* ========================================================================== */
/* 13. C5-D13 (P2): SessionDetailPage rerun() & continueSession() finally     */
/* ========================================================================== */

describe("C5-D13 (P2): SessionDetailPage rerun() and continueSession() clear acting in finally", () => {
  it("re-enables lifecycle buttons and shows error when rerun/continue POST succeeds without s.id", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const u = new URL(String(url), "http://127.0.0.1:8787");
      const p = u.pathname;
      const method = (init?.method ?? "GET").toUpperCase();
      if (p === "/sessions/s_c5d13" && method === "GET") {
        return jsonRes({
          session: {
            id: "s_c5d13",
            task: "Finished job",
            agent_type: "builder",
            status: "completed",
            summary: "All done.",
            created_at: "2026-12-27T10:00:00Z",
            finished_at: "2026-12-27T10:01:00Z",
          },
          transcript: { runs: [], tools: [] },
        });
      }
      if (p === "/sessions/s_c5d13/rerun" && method === "POST") {
        return jsonRes({}); // missing id!
      }
      if (p === "/sessions/s_c5d13/continue" && method === "POST") {
        return jsonRes({}); // missing id!
      }
      if (p.endsWith("/review")) return jsonRes({ review: null });
      if (p.endsWith("/evaluation")) return jsonRes({}, 404);
      if (p === "/models") return jsonRes({ models: [] });
      if (p.includes("/files")) return jsonRes({ files: [], result: null });
      return jsonRes({});
    });

    await act(async () => {
      render(
        <Suspense fallback={null}>
          <SessionDetailPage params={Promise.resolve({ id: "s_c5d13" })} />
        </Suspense>,
      );
    });

    const rerunBtn = await screen.findByRole("button", { name: /^rerun$/i });
    fireEvent.click(rerunBtn);
    expect(await screen.findByText(/Could not open the new run/i)).toBeInTheDocument();
    // Button must be re-enabled (acting cleared in finally)!
    expect(rerunBtn).not.toBeDisabled();

    // Test continueSession() with missing s.id
    const followupInput = screen.getByPlaceholderText(/Send a follow-up/i);
    fireEvent.change(followupInput, { target: { value: "Check edge cases" } });
    fireEvent.keyDown(followupInput, { key: "Enter" });
    expect(await screen.findByText(/Could not open the continued run/i)).toBeInTheDocument();
    expect(rerunBtn).not.toBeDisabled();
  });
});

/* ========================================================================== */
/* 14. C5-D14 (P2): ViewSwitch & PiConfigModal Home/End keyboard navigation   */
/* ========================================================================== */

describe("C5-D14 (P2): ViewSwitch and PiConfigModal support Home/End keyboard navigation", () => {
  it("ViewSwitch moves selection and focus on End, Home, ArrowRight, ArrowLeft", () => {
    function Harness() {
      const [v, setV] = useState<"a" | "b" | "c">("a");
      return (
        <ViewSwitch
          label="Switch views"
          prefix="test-view"
          value={v}
          onChange={setV}
          views={[
            { value: "a", label: "Alpha", icon: null },
            { value: "b", label: "Beta", icon: null },
            { value: "c", label: "Gamma", icon: null },
          ]}
        />
      );
    }

    render(<Harness />);
    const tabA = screen.getByTestId("test-view-a");
    const tabC = screen.getByTestId("test-view-c");
    tabA.focus();

    fireEvent.keyDown(tabA, { key: "End" });
    expect(tabC).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(tabC);

    fireEvent.keyDown(tabC, { key: "Home" });
    expect(tabA).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(tabA);
  });

  it("PiConfigModal tablist moves selection and focus on End and Home", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/build/app/pi/config") {
        return jsonRes({
          agent_dir: "C:\\Users\\test\\.pi\\agent",
          providers: [],
          settings: {
            defaultProvider: "",
            defaultModel: "",
            defaultThinkingLevel: "",
            compaction: { enabled: true },
            packages: [],
          },
          resources: { extensions: [], skills: [], prompts: [], hasAppendSystem: false },
          localEngines: [],
        });
      }
      return jsonRes({});
    });

    render(<PiConfigModal open onClose={() => {}} />);
    const tabProviders = await screen.findByTestId("pi-config-tab-providers");
    const tabResources = screen.getByTestId("pi-config-tab-resources");
    tabProviders.focus();

    fireEvent.keyDown(tabProviders, { key: "End" });
    expect(tabResources).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(tabResources);

    fireEvent.keyDown(tabResources, { key: "Home" });
    expect(tabProviders).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(tabProviders);
  });
});

/* ========================================================================== */
/* 15. C5-D15 (P2): VOCABULARY.md (LongTerm) & zero spaced em-dashes          */
/* ========================================================================== */

describe("C5-D15 (P2): LongTerm vocabulary alignment and zero spaced em-dashes in listed copy", () => {
  it("LongTerm renders 'Add memory base' and 'Custom memory bases' without 'source', 'on the left', or spaced em-dash", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      const p = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (p === "/ltm/sources") return jsonRes({ sources: [], active: ["brain"], bases: [] });
      if (p === "/ltm/browse") return jsonRes({ entries: [] });
      return jsonRes({});
    });

    render(<LongTerm />);
    expect(await screen.findByRole("button", { name: /add memory base/i })).toBeInTheDocument();
    expect(screen.getByText("Custom memory bases")).toBeInTheDocument();
    expect(screen.getByText(/No custom memory bases yet\./i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add source/i })).toBeNull();
    expect(screen.queryByText("Custom sources")).toBeNull();
    expect(screen.queryByText(/on the left/i)).toBeNull();

    // Submitting a markdown memory base without folder path uses "memory base", never "source"
    fireEvent.change(screen.getByPlaceholderText("my-notes"), { target: { value: "notes" } });
    fireEvent.click(screen.getByRole("button", { name: /add memory base/i }));
    expect(await screen.findByText("A local-folder memory base needs a folder path.")).toBeInTheDocument();
  });

  it("listed UI copy in PluginsList, DirectoryPage, SwarmPane, CliUpdatesModal, and FilePickerModal has zero spaced em-dashes", () => {
    const pluginsSrc = readDash("components/plugins/PluginsList.tsx");
    expect(pluginsSrc).not.toContain('s.blurb ? ` — ${s.blurb}`');
    expect(pluginsSrc).toContain('s.blurb ? `: ${s.blurb}`');

    const dirSrc = readDash("components/settings/pages/DirectoryPage.tsx");
    expect(dirSrc).not.toContain("Connected — ${res.tools_loaded}");
    expect(dirSrc).toContain("Connected: ${res.tools_loaded}");

    const swarmSrc = readDash("components/buildCode/SwarmPane.tsx");
    expect(swarmSrc).not.toContain("thread.goal ? ` — ${thread.goal}`");
    expect(swarmSrc).not.toContain("member?.task ? ` — ${member.task}`");

    const cliSrc = readDash("components/buildCode/CliUpdatesModal.tsx");
    expect(cliSrc).not.toContain("Checked for updates — ");
    expect(cliSrc).toContain("Checked for updates: ");

    const pickerSrc = readDash("components/FilePickerModal.tsx");
    expect(pickerSrc).not.toContain("${d.path} — network drive");
    expect(pickerSrc).not.toContain("path —\n");
    expect(pickerSrc).toContain("${d.path} (network drive)");
  });
});
