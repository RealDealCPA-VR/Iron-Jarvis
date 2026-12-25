/**
 * Falsifiable optimization proof tests for frontend & Chrome sidepanel (FE-P0 / FE-P1 / FE-P2, v1.803).
 *
 * Covers:
 *   - FE-P0-1: ChatConversation `clockInState: false` + `lastEventStore` leaf (`LiveQuietNote`) + >=500ms throttle w/ trailing flush + zero new exports on `lib/useChatStream.ts`
 *   - FE-P0-2: NotificationBell one-shot failing-loop timer on unchanged `diag.data`; CodeView `/terminals/activity` gated on `terminals.length > 0`; `useInterruptedJobs` pauses ONLY while `jobs.length === 0` (waking on epoch / `sessions.interrupted`) and polls while `jobs.length > 0`; HomeLine aligned with NotificationBell
 *   - FE-P1-2: HarnessSession `LiveText` `settledSplit` + `MemoMarkdown` wrapped in `<MediaGroup>` (without touching `finishedPageSteps`)
 *   - FE-P1-6: `PaneChat` (`textInState: false, clockInState: false`, `textStore` peek/scroll), `useEvents` `opts.sessionId` filtering, `SessionDetailPage` (`textInState: false` + `LiveRunText`), `TimeTravelFeed` (`types` filter + `React.memo(TimelineRow)` + stable `onUndo(id)`)
 *   - FE-P1-7: `CommandPalette` dynamically imports `DocPreview` + revalidates stale threads/projects; `chatList.ts` preserves `ProjectOption` fields & resets with `apiCache`; `app/chat/page.tsx` caches mount catalogs & reuses `useChatProjects`
 *   - FE-P1-8: `lib/api.ts` combines caller `AbortSignal` with `timeoutMs` (both `AbortSignal.any` and listener fallback, zero export changes); `DocPreview.load()` aborts & drops stale loads
 *   - FE-P1-9: Built Chrome `dist/sidepanel.js` rAF delta batching + `atBottom` scroll guard + synchronous flush/clear on `reset`/`tool`/`done`/`error`
 *   - FE-P2-1: Build › Code (`code:<id>`) & Chat debounced draft persistence with timer cancellation on clear/send
 *   - FE-P2-2: `useChatStream` & `useRunStream` unmount rAF/timeout cleanup + lazy `seedOf()` snapshots
 *   - FE-P2-3: `useDocumentVisible` shares ONE `document` `visibilitychange` listener and detaches at 0 subscribers
 */
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { Profiler, useEffect } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => routerMock,
  usePathname: () => "/",
  useSearchParams: () => new URLSearchParams(window.location.search),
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
  // Memoize per HTML tag so `motion.div === motion.div` across renders; a fresh
  // component per property lookup would unmount/remount `<Reveal>` subtrees on
  // every parent re-render and detach active inputs mid-test.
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

import { api, onNetworkError } from "@/lib/api";
import { MAX_ENTRIES, __resetApiCache, cacheSet, cacheSize, cachedGet } from "@/lib/apiCache";
import { __resetChatList, useChatProjects } from "@/lib/chatList";
import { readDraft, writeDraft, clearDraft } from "@/lib/chatDrafts";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { EventsHub, EventsProvider, useEvents } from "@/lib/useEvents";
import { useChatStream } from "@/lib/useChatStream";
import { useRunStream } from "@/lib/useRunStream";
import { CommandPalette } from "@/components/CommandPalette";
import { DocPreview } from "@/components/chat/DocPreview";
import { NotificationBell } from "@/components/NotificationBell";
import { useInterruptedJobs } from "@/components/InterruptedJobs";
import { PaneChat } from "@/components/terminal/PaneChat";
import { TimeTravelFeed } from "@/components/TimeTravelFeed";
import { BuildCodeView } from "@/components/buildCode/BuildCodeView";
import ChatPage from "@/app/chat/page";
import { DaemonEpochContext } from "@/lib/daemonEpoch";
import type { PaneChatStatus } from "@/components/terminal/paneStatusCore";

const DASHBOARD = resolve(__dirname, "..");
const ADDON = resolve(DASHBOARD, "..", "extensions", "chrome");
const PANEL_HTML = join(ADDON, "dist", "sidepanel.html");
const PANEL_JS = join(ADDON, "dist", "sidepanel.js");

function readDash(rel: string): string {
  return readFileSync(join(DASHBOARD, rel), "utf8").replace(/\r\n/g, "\n");
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  __resetApiCache();
  __resetChatList();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
});

// --------------------------------------------------------------------------- //
// FE-P0-1 — clockInState: false + >=500ms lastEventStore throttle + zero exports
// --------------------------------------------------------------------------- //

describe("FE-P0-1: ChatConversation clockInState:false & lastEventStore throttling", () => {
  it("app/chat/page.tsx passes clockInState: false and subscribes QuietNote to lastEventStore", () => {
    const src = readDash("app/chat/page.tsx");
    expect(src).toContain("useChatStream({ textInState: false, clockInState: false })");
    expect(src).toContain("stream.lastEventStore");
    expect(src).toContain("<LiveQuietNote stream={stream} />");
  });

  it("useChatStream({ textInState: false, clockInState: false }) causes zero parent renders across 25 tokens and throttles lastEventStore notifications >= 500ms with trailing flush", async () => {
    vi.useFakeTimers();
    const baseTime = 1_700_000_000_000;
    vi.setSystemTime(baseTime);

    let now = baseTime;
    const origNow = Date.now;
    vi.spyOn(Date, "now").mockImplementation(() => now);

    // Emit 25 token frames separated by 20ms (total 480ms < 500ms throttle window)
    const encoder = new TextEncoder();
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        streamController = c;
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    let renders = 0;
    let hookRef: ReturnType<typeof useChatStream> | null = null;
    function Harness() {
      renders += 1;
      hookRef = useChatStream({ textInState: false, clockInState: false });
      return null;
    }

    render(<Harness />);
    expect(hookRef).not.toBeNull();
    const storeNotifies: Array<number | null> = [];
    const unsub = hookRef!.lastEventStore!.subscribe(() => {
      storeNotifies.push(hookRef!.lastEventStore!.get());
    });

    let runPromise!: Promise<unknown>;
    await act(async () => {
      runPromise = hookRef!.run({ message: "hi" });
      await Promise.resolve();
    });
    const rendersBeforeTokens = renders;
    const notifiesBeforeTokens = storeNotifies.length;

    await act(async () => {
      for (let i = 0; i < 25; i++) {
        now += 15; // 25 * 15ms = 375ms (< 500ms throttle window)
        streamController!.enqueue(
          encoder.encode(`event: token\ndata: ${JSON.stringify({ text: `w${i} ` })}\n\n`),
        );
        await Promise.resolve();
      }
      await Promise.resolve();
    });

    // Zero parent re-renders while 25 tokens streamed!
    expect(renders).toBe(rendersBeforeTokens);
    // lastEventStore.get() is synchronously exact...
    expect(hookRef!.lastEventStore!.get()).toBe(now);
    // ...while notifications were throttled (far fewer than 25!).
    const burstNotifies = storeNotifies.length - notifiesBeforeTokens;
    expect(burstNotifies).toBeLessThanOrEqual(2);

    // Advance past 500ms -> trailing flush delivers the final burst timestamp!
    await act(async () => {
      now += 600;
      vi.advanceTimersByTime(600);
    });
    expect(storeNotifies.at(-1)).toBe(baseTime + 25 * 15);

    // Close cleanly
    await act(async () => {
      streamController!.enqueue(
        encoder.encode(`event: done\ndata: ${JSON.stringify({ reply: "done" })}\n\n`),
      );
      streamController!.close();
      await runPromise;
    });
    unsub();
    Date.now = origNow;
  });

  it("handles a backward wall-clock step (at < prev) immediately without stalling past 500ms", async () => {
    vi.useFakeTimers();
    let now = 1_700_000_100_000;
    const origNow = Date.now;
    vi.spyOn(Date, "now").mockImplementation(() => now);

    const encoder = new TextEncoder();
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        streamController = c;
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    );

    let hookRef: ReturnType<typeof useChatStream> | null = null;
    function Harness() {
      hookRef = useChatStream({ textInState: false, clockInState: false });
      return null;
    }

    render(<Harness />);
    const notified: Array<number | null> = [];
    const unsub = hookRef!.lastEventStore!.subscribe(() => {
      notified.push(hookRef!.lastEventStore!.get());
    });

    let runPromise!: Promise<unknown>;
    await act(async () => {
      runPromise = hookRef!.run({ message: "clock step" });
      await Promise.resolve();
    });

    // First token past initial run() 500ms window notifies immediately at t0 + 600
    await act(async () => {
      now += 600;
      streamController!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "a" })}\n\n`));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(notified.at(-1)).toBe(1_700_000_100_600);

    // Second token inside 500ms throttle window queues trailing timer
    await act(async () => {
      now += 20;
      streamController!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "b" })}\n\n`));
      await Promise.resolve();
      await Promise.resolve();
    });

    // NTP backward step of 60 seconds: MUST notify immediately, never stall 60.5s!
    const steppedBack = 1_700_000_040_000;
    await act(async () => {
      now = steppedBack;
      streamController!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "c" })}\n\n`));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(notified.at(-1)).toBe(steppedBack);

    // Subsequent token +500ms from the new stepped-back baseline notifies normally
    await act(async () => {
      now = steppedBack + 500;
      streamController!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "d" })}\n\n`));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(notified.at(-1)).toBe(steppedBack + 500);

    await act(async () => {
      streamController!.enqueue(
        encoder.encode(`event: done\ndata: ${JSON.stringify({ reply: "abcd" })}\n\n`),
      );
      streamController!.close();
      await runPromise;
    });
    unsub();
    Date.now = origNow;
  });

  it("lib/useChatStream.ts export surface is unchanged (no new exports)", async () => {
    const mod = await import("@/lib/useChatStream");
    const keys = Object.keys(mod).sort();
    // Exact v1.802.0 exports (verifies FE-P0-1 added zero exports)
    expect(keys).toEqual([
      "PRIOR_ARGS_SUMMARY_MAX",
      "PRIOR_OUTPUT_HEAD_MAX",
      "PRIOR_TOOL_RESULTS_CHARS",
      "PRIOR_TOOL_RESULTS_MAX",
      "STREAM_PREP_MS",
      "STREAM_STALL_MS",
      "StreamError",
      "decodePriorToolResults",
      "decodeSSE",
      "prepDetail",
      "sseEventFrom",
      "stallDetail",
      "stepsFromTools",
      "streamSSE",
      "upsertTool",
      "useChatStream",
      "useLiveText",
      "useLiveThinking",
    ]);
  });
});

// --------------------------------------------------------------------------- //
// FE-P0-2 — NotificationBell loop timer, CodeView gate, HomeLine, InterruptedJobs
// --------------------------------------------------------------------------- //

describe("FE-P0-2: NotificationBell failing-loop timer & idle polling gates", () => {
  it("CodeView gates /terminals/activity on hasTerminals and NotificationBell gates panesApi on !onBuildPage", () => {
    const codeView = readDash("components/harness/CodeView.tsx");
    expect(codeView).toContain("const pollTerminals = hasTerminals && (dock.open === \"terminals\" || dock.host === null);");
    const bell = readDash("components/NotificationBell.tsx");
    expect(bell).toContain('onBuildPage(pathname) ? null : "/terminals/activity"');
    expect(bell).toContain("LOOP_FAILING_AFTER_MS - age");
    expect(bell).toContain("[diag.data, loopTick]");
  });

  it("HomeLine aligns /chat/approvals/pending with NotificationBell's 15s boundary (not out-of-phase 20s)", () => {
    const homeLine = readDash("components/chat/HomeLine.tsx");
    expect(homeLine).toContain("HOME_APPROVAL_POLL_MS = 15000");
    expect(homeLine).not.toContain('"/chat/approvals/pending", 20000');
  });

  it("NotificationBell fires a one-shot timer to surface a failing loop at 5m even when diag.data identity never changes", async () => {
    vi.useFakeTimers();
    const base = 1_700_000_600_000;
    vi.setSystemTime(base);
    // Loop started failing 4m 58s ago (2s shy of LOOP_FAILING_AFTER_MS = 300_000ms)
    const sinceIso = new Date(base - 298_000).toISOString();
    const diagPayload = {
      pending_reviews: 0,
      background_loops: {
        calendar: { ok: false, since: sinceIso, last_error: "network timeout" },
      },
    };
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = String(url);
      if (u.includes("/diagnostics")) {
        return Promise.resolve(new Response(JSON.stringify(diagPayload), { status: 200 }));
      }
      if (u.includes("/sessions/interrupted")) {
        return Promise.resolve(new Response(JSON.stringify({ sessions: [] }), { status: 200 }));
      }
      if (u.includes("/workflows/runs")) {
        return Promise.resolve(new Response(JSON.stringify({ runs: [] }), { status: 200 }));
      }
      if (u.includes("/chat/approvals/pending")) {
        return Promise.resolve(new Response(JSON.stringify({ approvals: [] }), { status: 200 }));
      }
      if (u.includes("/terminals/activity")) {
        return Promise.resolve(new Response(JSON.stringify({ panes: [] }), { status: 200 }));
      }
      if (u.includes("/computeruse")) {
        return Promise.resolve(new Response(JSON.stringify({ pending_approvals: 0 }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    render(<NotificationBell />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    // At 4m 58s: button label has no failing-loop count yet (not matured)
    const bellBtn = screen.getByRole("button");
    expect(bellBtn.getAttribute("aria-label")).not.toContain("1 ");

    // Advance clock by 2.5s (well BEFORE any 15s/60s poll, so diag.data identity is 100% unchanged!)
    await act(async () => {
      vi.advanceTimersByTime(2_500);
    });
    // One-shot timer matured the failing loop -> button aria-label now reports 1 notification!
    expect(bellBtn.getAttribute("aria-label")).toBe("1 notifications");
  });

  it("useInterruptedJobs pauses polling while jobs===0, wakes on daemon.epoch, and polls while jobs>0", async () => {
    vi.useFakeTimers();
    let fetchCount = 0;
    let sessionsResp: unknown[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      if (String(url).includes("/sessions/interrupted")) {
        fetchCount += 1;
        return Promise.resolve(new Response(JSON.stringify({ sessions: sessionsResp }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    function Probe() {
      const { jobs } = useInterruptedJobs(1000);
      return <span data-testid="job-count">{jobs.length}</span>;
    }

    const { rerender } = render(
      <DaemonEpochContext.Provider value={0}>
        <Probe />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchCount).toBe(1);
    expect(screen.getByTestId("job-count").textContent).toBe("0");

    // 5 seconds pass with 0 jobs -> ZERO additional polls!
    await act(async () => {
      vi.advanceTimersByTime(5_000);
    });
    expect(fetchCount).toBe(1);

    // Daemon reconnects (epoch 0 -> 1) with an interrupted job -> wakes immediately!
    sessionsResp = [{ id: "s_1", task: "Tax batch", agent_type: "coder", interrupted_at: "2026-12-25T00:00:00Z" }];
    rerender(
      <DaemonEpochContext.Provider value={1}>
        <Probe />
      </DaemonEpochContext.Provider>,
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchCount).toBe(2);
    expect(screen.getByTestId("job-count").textContent).toBe("1");

    // While jobs.length > 0, active polling resumes at 1000ms so pop-out badges stay fresh!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_050);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_050);
    });
    expect(fetchCount).toBeGreaterThanOrEqual(4);
  });

  it("useInterruptedJobs pauses polling ONLY while jobs.length === 0 and keeps polling when jobs > 0", () => {
    const src = readDash("components/InterruptedJobs.tsx");
    expect(src).toContain("hasJobs ? intervalMs : null");
    expect(src).toContain("useDaemonEpoch");
    expect(src).toContain("sessions.interrupted");
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-2 — HarnessSession LiveText settledSplit + MemoMarkdown + MediaGroup
// --------------------------------------------------------------------------- //

describe("FE-P1-2: HarnessSession LiveText settledSplit + MediaGroup", () => {
  it("splits active streaming block with settledSplit + MemoMarkdown inside MediaGroup", () => {
    const src = readDash("components/harness/HarnessSession.tsx");
    const start = src.indexOf("function LiveText(");
    const end = src.indexOf("const LiveQuietNote", start);
    const body = src.slice(start, end);
    expect(body).toContain("settledSplit(it.text)");
    expect(body).toContain("<MediaGroup>");
    expect(body).toContain("<MemoMarkdown content={it.text.slice(0, cut)} />");
    expect(body).toContain("<Markdown content={tail} />");
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-6 — useEvents sessionId filter, PaneChat, SessionDetailPage, TimeTravelFeed
// --------------------------------------------------------------------------- //

describe("FE-P1-6: useEvents sessionId filter & streaming/event isolation", () => {
  it("useEvents({ sessionId }) drops other sessions' frames with zero re-renders while keeping all event types for the target session", () => {
    const hub = new EventsHub();
    // Inject a mock WebSocket so EventsHub receives frames deterministically
    let latestWs: {
      onopen: (() => void) | null;
      onmessage: ((ev: { data: string }) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      readyState: number;
    } | null = null;
    class FakeWS {
      static CONNECTING = 0;
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      close() {}
      constructor() {
        latestWs = this;
      }
    }
    vi.stubGlobal("WebSocket", FakeWS as unknown as typeof WebSocket);

    let renders = 0;
    let seenTypes: string[] = [];
    function Subscriber() {
      renders += 1;
      const { events } = useEvents(50, { sessionId: "sess_target" });
      seenTypes = events.map((e) => e.type);
      return null;
    }

    render(
      <EventsProvider hub={hub}>
        <Subscriber />
      </EventsProvider>,
    );
    expect(latestWs).not.toBeNull();
    const rendersAfterMount = renders;

    // 10 noisy events for OTHER sessions -> 0 re-renders!
    act(() => {
      for (let i = 0; i < 10; i++) {
        latestWs!.onmessage?.({
          data: JSON.stringify({ id: `other_${i}`, type: "tool.executed", session_id: "sess_other" }),
        });
      }
    });
    expect(renders).toBe(rendersAfterMount);
    expect(seenTypes).toEqual([]);

    // Arbitrary event types for target session ALL pass through (not narrowly type-filtered!)
    act(() => {
      latestWs!.onmessage?.({
        data: JSON.stringify({ id: "t1", type: "custom.note", session_id: "sess_target" }),
      });
      latestWs!.onmessage?.({
        data: JSON.stringify({ id: "t2", type: "plan.updated", session_id: "sess_target" }),
      });
    });
    expect(renders).toBeGreaterThan(rendersAfterMount);
    expect(seenTypes).toEqual(["plan.updated", "custom.note"]);
  });

  it("PaneChat renders 0 parent updates across streamed tokens, updates onStatus peek, and scrolls post-commit", async () => {
    const encoder = new TextEncoder();
    let streamCtrl: ReadableStreamDefaultController<Uint8Array> | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const u = String(url);
      if (u.includes("/chat/stream")) {
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            streamCtrl = c;
          },
        });
        return Promise.resolve(
          new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
        );
      }
      if (u.includes("/projects")) return Promise.resolve(new Response(JSON.stringify({ projects: [] }), { status: 200 }));
      if (u.includes("/models")) return Promise.resolve(new Response(JSON.stringify({ models: [] }), { status: 200 }));
      if (u.includes("/chat/threads/")) {
        return Promise.resolve(new Response(JSON.stringify({ id: "pt_1", title: "Build" }), { status: 200 }));
      }
      if (u.includes("/undo")) return Promise.resolve(new Response(JSON.stringify({ actions: [] }), { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    const scrollDomSnapshots: string[] = [];
    Element.prototype.scrollIntoView = vi.fn(() => {
      const liveEl = document.querySelector('[data-testid="pane-chat-live"]');
      if (liveEl) scrollDomSnapshots.push(liveEl.textContent ?? "");
    });

    const statuses: PaneChatStatus[] = [];
    render(<PaneChat paneId="p-opt" cwd="C:/work/proj" onStatus={(s) => statuses.push(s)} />);

    const box = (await screen.findByPlaceholderText(/Build in proj/i)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "explain module" } });
    fireEvent.keyDown(box, { key: "Enter" });

    await waitFor(() => expect(streamCtrl).not.toBeNull());
    await screen.findByTestId("pane-chat-live");

    // Helper: inspect the React closure attached to PaneChat's root element.
    // Every PaneChat re-render allocates a fresh inline `onDragEnter` closure;
    // leaf-only PaneLiveReply updates leave it strictly reference-identical.
    const rootEl = screen.getByTestId("pane-chat") as unknown as Record<string, Record<string, unknown>>;
    const getDragHandler = () => {
      const propsKey = Object.keys(rootEl).find((k) => k.startsWith("__reactProps$"))!;
      return rootEl[propsKey]?.onDragEnter;
    };

    // Stream first token so PaneLiveReply enters text mode, then record baseline.
    await act(async () => {
      streamCtrl!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "START " })}\n\n`));
      await new Promise((r) => setTimeout(r, 30));
    });
    await waitFor(() => expect(screen.getByTestId("pane-chat-live").textContent).toContain("START"));
    const handlerBeforeBurst = getDragHandler();
    scrollDomSnapshots.length = 0;

    // Stream 10 more tokens -> PaneLiveReply commits each frame, PaneChat does NOT re-render!
    for (let i = 0; i < 10; i++) {
      await act(async () => {
        streamCtrl!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: `TOK${i} ` })}\n\n`));
        await new Promise((r) => setTimeout(r, 20));
      });
    }
    await waitFor(() => expect(screen.getByTestId("pane-chat-live").textContent).toContain("TOK9"));
    expect(getDragHandler()).toBe(handlerBeforeBurst);

    // Post-commit scrollIntoView: the last scroll saw TOK9 ALREADY committed in the DOM!
    expect(scrollDomSnapshots.length).toBeGreaterThan(0);
    expect(scrollDomSnapshots.at(-1)).toContain("TOK9");

    // onStatus peek pacer received streamed textTail without parent re-renders
    await waitFor(() => expect(statuses.some((s) => s.textTail.includes("TOK"))).toBe(true));

    // Falsifiability check: finishing the stream DOES re-render PaneChat -> handler ref changes
    await act(async () => {
      streamCtrl!.enqueue(
        encoder.encode(
          `event: done\ndata: ${JSON.stringify({ reply: "START TOK0 TOK1 TOK2 TOK3 TOK4 TOK5 TOK6 TOK7 TOK8 TOK9 " })}\n\n`,
        ),
      );
      streamCtrl!.close();
    });
    await waitFor(() => expect(screen.queryByTestId("pane-chat-live")).toBeNull());
    expect(getDragHandler()).not.toBe(handlerBeforeBurst);
  });

  it("TimeTravelFeed triggers 0 re-renders and 0 /audit fetches on unrelated or other-session WS events", async () => {
    const hub = new EventsHub();
    let latestWs: {
      onopen: (() => void) | null;
      onmessage: ((ev: { data: string }) => void) | null;
      onclose: (() => void) | null;
      onerror: (() => void) | null;
      close: () => void;
      readyState: number;
    } | null = null;
    class FakeWS {
      static CONNECTING = 0;
      static OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((ev: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      close() {}
      constructor() {
        latestWs = this;
      }
    }
    vi.stubGlobal("WebSocket", FakeWS as unknown as typeof WebSocket);

    let auditFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      if (String(url).includes("/audit")) {
        auditFetches += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              entries: [
                {
                  id: "ev_1",
                  at: "2026-12-25T00:00:00Z",
                  kind: "tool",
                  event_type: "tool.executed",
                  summary: "Edited report.md",
                  session_id: "sess_A",
                  ok: true,
                },
              ],
              total: 1,
              next_cursor: null,
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    let feedRenders = 0;
    render(
      <EventsProvider hub={hub}>
        <Profiler
          id="feed"
          onRender={() => {
            feedRenders += 1;
          }}
        >
          <TimeTravelFeed sessionId="sess_A" />
        </Profiler>
      </EventsProvider>,
    );

    await screen.findByText(/Edited report\.md/);
    expect(auditFetches).toBe(1);
    const rendersAtRest = feedRenders;

    // 10 unrelated event types + matching types for ANOTHER session -> 0 renders, 0 fetches!
    act(() => {
      for (let i = 0; i < 6; i++) {
        latestWs!.onmessage?.({
          data: JSON.stringify({ id: `noise_${i}`, type: "browser.tab_switched", session_id: "sess_A" }),
        });
      }
      for (let i = 0; i < 4; i++) {
        latestWs!.onmessage?.({
          data: JSON.stringify({ id: `other_${i}`, type: "tool.executed", session_id: "sess_B" }),
        });
      }
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(feedRenders).toBe(rendersAtRest);
    expect(auditFetches).toBe(1);

    // Matching live event for sess_A DOES refresh /audit (falsifiable!)
    act(() => {
      latestWs!.onmessage?.({
        data: JSON.stringify({ id: "live_a", type: "tool.executed", session_id: "sess_A" }),
      });
    });
    await waitFor(() => expect(auditFetches).toBe(2));
    expect(feedRenders).toBeGreaterThan(rendersAtRest);
  });

  it("SessionDetailPage wires useRunStream({ textInState: false }), LiveRunText, and useEvents({ sessionId })", () => {
    const sessionPage = readDash("app/sessions/[id]/page.tsx");
    expect(sessionPage).toContain("useRunStream({ textInState: false })");
    expect(sessionPage).toContain("useEvents(100, { sessionId: id })");
    expect(sessionPage).toContain("const LiveRunText = memo(");
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-7 — CommandPalette dynamic DocPreview + 15s revalidation + chatList LRU
// --------------------------------------------------------------------------- //

describe("FE-P1-7: CommandPalette dynamic DocPreview, 15s revalidation & chatList LRU survival", () => {
  it("CommandPalette loads DocPreview dynamically, skips re-fetch within 15s, and revalidates threads/projects after 15s", async () => {
    const src = readDash("components/CommandPalette.tsx");
    expect(src).not.toMatch(/^import\s+\{\s*DocPreview\s*\}\s+from\s+["']@\/components\/chat\/DocPreview["']/m);
    expect(src).toContain('import("@/components/chat/DocPreview")');

    vi.useFakeTimers();
    let now = 1_700_000_000_000;
    vi.setSystemTime(now);
    const origNow = Date.now;
    vi.spyOn(Date, "now").mockImplementation(() => now);

    const counts: Record<string, number> = {};
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const path = new URL(String(url), "http://127.0.0.1:8787").pathname;
      counts[path] = (counts[path] ?? 0) + 1;
      if (path === "/chat/threads") return Promise.resolve(new Response(JSON.stringify({ threads: [] }), { status: 200 }));
      if (path === "/projects") return Promise.resolve(new Response(JSON.stringify({ projects: [] }), { status: 200 }));
      if (path === "/skills") return Promise.resolve(new Response(JSON.stringify({ skills: [] }), { status: 200 }));
      if (path === "/settings/schema") return Promise.resolve(new Response(JSON.stringify({ settings: [] }), { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    render(<CommandPalette />);

    // Open #1 -> loads threads, projects, skills once
    await act(async () => {
      window.dispatchEvent(new Event("ij:open-palette"));
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(counts["/chat/threads"]).toBe(1);
    expect(counts["/projects"]).toBe(1);
    expect(counts["/skills"]).toBe(1);

    // Close + reopen after 5s (< 15s) -> ZERO extra fetches
    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    await act(async () => {
      now += 5_000;
      vi.advanceTimersByTime(5_000);
      window.dispatchEvent(new Event("ij:open-palette"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(counts["/chat/threads"]).toBe(1);
    expect(counts["/projects"]).toBe(1);
    expect(counts["/skills"]).toBe(1);

    // Close + reopen after 16s (>= 15s) -> threads & projects revalidate, skills stays cached
    await act(async () => {
      fireEvent.keyDown(window, { key: "Escape" });
    });
    await act(async () => {
      now += 16_000;
      vi.advanceTimersByTime(16_000);
      window.dispatchEvent(new Event("ij:open-palette"));
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(counts["/chat/threads"]).toBe(2);
    expect(counts["/projects"]).toBe(2);
    expect(counts["/skills"]).toBe(1);
    Date.now = origNow;
  });

  it("useChatProjects survives >MAX_ENTRIES apiCache LRU evictions without resetting to null, and refetches on full cache reset", async () => {
    let projectFetches = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      if (String(url).includes("/projects")) {
        projectFetches += 1;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              projects: [{ id: "p_acme", name: `Acme v${projectFetches}`, root: "C:/acme", root_exists: true }],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });

    function Probe({ tick }: { tick: number }) {
      const list = useChatProjects();
      return (
        <span data-testid="proj-probe" data-tick={tick}>
          {list === null ? "NULL" : list.map((p) => p.name).join(",")}
        </span>
      );
    }

    const { rerender } = render(<Probe tick={0} />);
    await waitFor(() => expect(screen.getByTestId("proj-probe").textContent).toBe("Acme v1"));
    expect(projectFetches).toBe(1);

    // Push > MAX_ENTRIES (120) unrelated keys so "/projects" is evicted by LRU!
    for (let i = 0; i < MAX_ENTRIES + 15; i++) {
      cacheSet(`/lru/evict/${i}`, { i });
    }
    expect(cachedGet("/projects")).toBeUndefined();
    expect(cacheSize()).toBe(MAX_ENTRIES);

    // Re-rendering MUST keep live projects intact (never wipe to null!).
    rerender(<Probe tick={1} />);
    expect(screen.getByTestId("proj-probe").textContent).toBe("Acme v1");
    expect(projectFetches).toBe(1);

    // Full apiCache reset (cacheSize() === 0) drops adopted snapshot AND triggers automatic refetch.
    __resetApiCache();
    expect(cacheSize()).toBe(0);
    rerender(<Probe tick={2} />);
    await waitFor(() => expect(screen.getByTestId("proj-probe").textContent).toBe("Acme v2"));
    expect(projectFetches).toBe(2);
  });

  it("chat/page.tsx reuses useChatProjects() and seeds/caches mount catalogs via apiCache", () => {
    const src = readDash("app/chat/page.tsx");
    expect(src).toContain("const sharedProjects = useChatProjects();");
    expect(src).not.toContain('get<{ projects: ProjectOption[] }>("/projects")');
    expect(src).toContain('cachedGet<{ personas: PersonaOption[] }>("/chat/personas")');
    expect(src).toContain('cacheSet("/chat/personas", d)');
    expect(src).toContain('cacheSet("/settings", d)');
    expect(src).toContain('cachedGet<{ agents: MentionableAgent[] }>("/agents/mentionable")');
    expect(src).toContain('cacheSet("/agents/mentionable", d)');
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-8 — lib/api.ts AbortSignal + timeoutMs composition & DocPreview.load() race
// --------------------------------------------------------------------------- //

describe("FE-P1-8: AbortSignal composition in lib/api.ts & DocPreview.load() race", () => {
  it("caller abort cancels fetch even when timeoutMs is also set, without triggering offline network signal", async () => {
    let networkSignalled = false;
    const unsub = onNetworkError(() => {
      networkSignalled = true;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation((_url, init) => {
      return new Promise((_resolve, reject) => {
        const sig = init?.signal;
        if (sig?.aborted) {
          reject(new DOMException("Aborted", "AbortError"));
          return;
        }
        sig?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), {
          once: true,
        });
      });
    });

    const caller = new AbortController();
    const p = api("/test-both", { signal: caller.signal, timeoutMs: 30_000 });
    caller.abort();
    await expect(p).rejects.toMatchObject({ cancelled: true, status: 0 });
    expect(networkSignalled).toBe(false);

    // Also test fallback path when AbortSignal.any is unavailable
    const origAny = AbortSignal.any;
    Object.defineProperty(AbortSignal, "any", { value: undefined, configurable: true });
    try {
      const caller2 = new AbortController();
      const p2 = api("/test-fallback", { signal: caller2.signal, timeoutMs: 30_000 });
      caller2.abort();
      await expect(p2).rejects.toMatchObject({ cancelled: true, status: 0 });
      expect(networkSignalled).toBe(false);
    } finally {
      Object.defineProperty(AbortSignal, "any", { value: origAny, configurable: true });
    }
    unsub();
  });

  it("DocPreview.load() aborts superseded fetch and drops stale out-of-order response", async () => {
    const calls: Array<{ url: string; signal?: AbortSignal; resolve: (r: Response) => void }> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const u = String(url);
      if (u.includes("/documents/preview")) {
        return new Promise<Response>((resolve) => {
          calls.push({ url: u, signal: init?.signal ?? undefined, resolve });
        });
      }
      return Promise.resolve(new Response(JSON.stringify({ files: [], places: [] }), { status: 200 }));
    });

    const { rerender } = render(<DocPreview path="C:/work/first.txt" onClose={() => {}} />);
    await waitFor(() => expect(calls.length).toBe(1));
    const first = calls[0];

    rerender(<DocPreview path="C:/work/second.txt" onClose={() => {}} />);
    await waitFor(() => expect(calls.length).toBe(2));
    // First load's AbortSignal was aborted on path change!
    expect(first.signal?.aborted).toBe(true);

    // Second finishes first, then stale first finishes late -> second MUST win!
    calls[1].resolve(
      new Response(
        JSON.stringify({ kind: "text", name: "second.txt", content: "FRESH_SECOND_BODY" }),
        { status: 200 },
      ),
    );
    await waitFor(() => expect(screen.getByText(/FRESH_SECOND_BODY/)).toBeInTheDocument());

    first.resolve(
      new Response(
        JSON.stringify({ kind: "text", name: "first.txt", content: "STALE_FIRST_BODY" }),
        { status: 200 },
      ),
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText(/FRESH_SECOND_BODY/)).toBeInTheDocument();
    expect(screen.queryByText(/STALE_FIRST_BODY/)).toBeNull();
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-9 — Built Chrome dist/sidepanel.js rAF delta batching + atBottom + flush
// --------------------------------------------------------------------------- //

describe("FE-P1-9: built Chrome sidepanel rAF delta batching & scroll guard", () => {
  it("batches rapid deltas in 1 rAF, skips scroll-yank when scrolled up, discards on reset, flushes sync on tool/done/error", async () => {
    expect(existsSync(PANEL_HTML) && existsSync(PANEL_JS)).toBe(true);

    const origHead = document.head.innerHTML;
    const origBody = document.body.innerHTML;
    const addedBodyAttrs: string[] = [];
    try {
      const html = readFileSync(PANEL_HTML, "utf8").replace(/\r\n/g, "\n");
      const head = /<head>([\s\S]*?)<\/head>/.exec(html)!;
      const bodyOpen = /<body([^>]*)>/.exec(html)!;
      document.head.innerHTML = head[1];
      document.body.innerHTML = html.slice(
        (bodyOpen.index ?? 0) + bodyOpen[0].length,
        html.lastIndexOf("</body>"),
      );
      for (const [, name, value] of bodyOpen[1].matchAll(/([\w-]+)="([^"]*)"/g)) {
        document.body.setAttribute(name, value);
        addedBodyAttrs.push(name);
      }

      let listener: ((m: unknown) => void) | null = null;
      (globalThis as unknown as { chrome: unknown }).chrome = {
        runtime: {
          id: "test-ext-id",
          getManifest: () => JSON.parse(readFileSync(join(ADDON, "manifest.json"), "utf8")),
          sendMessage: async (m: Record<string, unknown>) =>
            m["kind"] === "status"
              ? { state: "connected", paired: true, hostPermission: true, access: "read_only", lastError: "", pendingCommands: 0 }
              : { sent: true },
          onMessage: { addListener: (fn: (m: unknown) => void) => { listener = fn; } },
        },
        storage: { local: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
      };

      const transcriptEl = document.getElementById("transcript")!;
      let scrollCalls = 0;
      let fakeScrollTop = 800;
      const fakeScrollHeight = 1000;
      const fakeClientHeight = 200;
      Object.defineProperty(transcriptEl, "scrollTop", {
        get: () => fakeScrollTop,
        set: (v: number) => { fakeScrollTop = v; },
        configurable: true,
      });
      Object.defineProperty(transcriptEl, "scrollHeight", { get: () => fakeScrollHeight, configurable: true });
      Object.defineProperty(transcriptEl, "clientHeight", { get: () => fakeClientHeight, configurable: true });
      transcriptEl.scrollTo = () => {
        scrollCalls += 1;
      };

      // Controlled rAF queue so we can prove batching & synchronous flush deterministically
      const rafQueue: FrameRequestCallback[] = [];
      vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
        rafQueue.push(cb);
        return rafQueue.length;
      });
      vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation(() => {});

      new Function(readFileSync(PANEL_JS, "utf8"))();
      const emit = (event: string, payload: Record<string, unknown> = {}) =>
        listener?.({ kind: "panel_event", event, payload });

      // 1. 15 rapid deltas -> only 1 rAF scheduled, 0 mid-frame text appends, 1 scrollTo on flush
      scrollCalls = 0;
      for (let i = 0; i < 15; i++) emit("delta", { text: `t${i} ` });
      expect(rafQueue).toHaveLength(1);
      const bubble = transcriptEl.querySelector<HTMLElement>('p.turn[data-who="jarvis"]')!;
      expect(bubble.textContent).toBe("");
      // Note: initial say() scrolled once while atBottom=true; reset counter before flush
      scrollCalls = 0;
      rafQueue.shift()!(16);
      expect(bubble.textContent).toBe(Array.from({ length: 15 }, (_, i) => `t${i} `).join(""));
      expect(scrollCalls).toBe(1);

      // 2. User scrolls UP -> subsequent deltas do NOT yank scrollTo
      fakeScrollTop = 100; // far above bottom (1000 - 100 - 200 = 700 > 32)
      scrollCalls = 0;
      emit("delta", { text: "more" });
      rafQueue.shift()!(32);
      expect(bubble.textContent).toContain("more");
      expect(scrollCalls).toBe(0);

      // 3. Synchronous flush on `tool` BEFORE streaming = null
      emit("delta", { text: " BEFORE_TOOL" });
      expect(rafQueue).toHaveLength(1);
      emit("tool", { name: "read_page", text: "Reading…" });
      expect(bubble.textContent).toContain("BEFORE_TOOL");

      // 4. Synchronous discard on `reset` BEFORE rAF fires -> no stale text leaks
      emit("delta", { text: "STALE_RESET_TEXT" });
      emit("reset", { reason: "language" });
      while (rafQueue.length) rafQueue.shift()!(48);
      expect(transcriptEl.textContent).not.toContain("STALE_RESET_TEXT");

      // 5. Synchronous flush on `done` BEFORE streaming = null
      emit("delta", { text: "FINAL_WORD" });
      emit("done", {});
      expect(transcriptEl.textContent).toContain("FINAL_WORD");
    } finally {
      delete (globalThis as unknown as { chrome?: unknown }).chrome;
      document.head.innerHTML = origHead;
      document.body.innerHTML = origBody;
      for (const attr of addedBodyAttrs) document.body.removeAttribute(attr);
    }
  });
});

// --------------------------------------------------------------------------- //
// FE-P2-1 — Build › Code & Chat debounced draft persistence
// --------------------------------------------------------------------------- //

describe("FE-P2-1: Build › Code & Chat debounced draft persistence (runtime)", () => {
  it("BuildCodeView debounces code:<id> writes by 500ms, restores on remount, and cancels on clear", async () => {
    const sess = {
      id: "s1",
      harness: "claude-code",
      folder: "C:\\work\\shop",
      title: "Alpha Session",
      account: "",
      model: "sonnet",
      effort: "medium",
      mode: "ask",
      harness_session_id: "",
      created_at: "2026-10-31T09:00:00Z",
      updated_at: "2026-10-31T09:00:00Z",
      archived_at: null,
      last_error: "",
    };
    const harnesses = {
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
    vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
      const path = new URL(String(url), "http://127.0.0.1:8787").pathname;
      if (path === "/build/app/harnesses") return Promise.resolve(new Response(JSON.stringify(harnesses), { status: 200 }));
      if (path === "/build/app/sessions") return Promise.resolve(new Response(JSON.stringify({ sessions: [sess] }), { status: 200 }));
      if (path === "/build/app/sessions/s1") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              session: sess,
              events: [{ type: "user", at: "t1", text: "Hello Alpha" }],
              running: null,
              pending: [],
              queued: [],
              queue_held: false,
            }),
            { status: 200 },
          ),
        );
      }
      if (path === "/build/app/sessions/s1/changes") return Promise.resolve(new Response(JSON.stringify({ changes: [], folder: sess.folder }), { status: 200 }));
      if (path === "/build/app/sessions/s1/commands") return Promise.resolve(new Response(JSON.stringify({ commands: [] }), { status: 200 }));
      if (path === "/build/app/sessions/s1/usage") return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
      if (path === "/editor/options") return Promise.resolve(new Response(JSON.stringify({ editors: [], preferred: "" }), { status: 200 }));
      if (path === "/peers") return Promise.resolve(new Response(JSON.stringify({ peers: [] }), { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });
    Element.prototype.scrollIntoView = vi.fn();

    const first = render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByText("Hello Alpha");
    const box = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;

    vi.useFakeTimers();
    fireEvent.change(box, { target: { value: "fix the parser" } });
    // Debounced: not persisted yet at 200ms
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    expect(readDraft("code:s1")).toBe("");
    // Persisted once 500ms elapses
    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    expect(readDraft("code:s1")).toBe("fix the parser");

    // Remount restores persisted code:s1 draft into the composer
    vi.useRealTimers();
    first.unmount();
    render(<BuildCodeView initialSession="s1" onOpenedTerminal={() => {}} />);
    await screen.findByText("Hello Alpha");
    const restoredBox = (await screen.findByTestId("code-box")) as HTMLTextAreaElement;
    await waitFor(() => expect(restoredBox.value).toBe("fix the parser"));

    // Editing then clearing before 500ms cancels the pending timer (no resurrection!)
    vi.useFakeTimers();
    fireEvent.change(restoredBox, { target: { value: "ephemeral" } });
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    fireEvent.change(restoredBox, { target: { value: "" } });
    expect(readDraft("code:s1")).toBe("");
    await act(async () => {
      vi.advanceTimersByTime(600);
    });
    expect(readDraft("code:s1")).toBe("");
  });

  it("ChatPage debounces thread draft by 500ms, preserves Thread A on switch to Thread B with its own draft, and cancels on send", async () => {
    const encoder = new TextEncoder();
    const threads = {
      threads: [
        { id: "t1", title: "Thread Alpha", updated_at: "2026-12-25T10:00:00Z" },
        { id: "t2", title: "Thread Beta", updated_at: "2026-12-25T09:00:00Z" },
      ],
    };
    const t1 = {
      id: "t1",
      title: "Thread Alpha",
      updated_at: "2026-12-25T10:00:00Z",
      messages: [
        { role: "user", content: "q1" },
        { role: "assistant", content: "Reply Alpha" },
      ],
    };
    const t2 = {
      id: "t2",
      title: "Thread Beta",
      updated_at: "2026-12-25T09:00:00Z",
      messages: [
        { role: "user", content: "q2" },
        { role: "assistant", content: "Reply Beta" },
      ],
    };
    const fetchedPaths: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
      const path = new URL(String(url), "http://127.0.0.1:8787").pathname;
      fetchedPaths.push(`${init?.method ?? "GET"} ${path}`);
      if (path === "/chat/threads") return Promise.resolve(new Response(JSON.stringify(threads), { status: 200 }));
      if (path === "/chat/threads/t1") return Promise.resolve(new Response(JSON.stringify(t1), { status: 200 }));
      if (path === "/chat/threads/t2") return Promise.resolve(new Response(JSON.stringify(t2), { status: 200 }));
      if (path === "/chat/stream") {
        const body = new ReadableStream<Uint8Array>({
          start(c) {
            c.enqueue(encoder.encode(`event: done\ndata: ${JSON.stringify({ reply: "Sent ok" })}\n\n`));
            c.close();
          },
        });
        return Promise.resolve(new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
      }
      if (path === "/chat") return Promise.resolve(new Response(JSON.stringify({ reply: "Sent ok" }), { status: 200 }));
      if (path === "/projects") return Promise.resolve(new Response(JSON.stringify({ projects: [] }), { status: 200 }));
      if (path === "/chat/personas") return Promise.resolve(new Response(JSON.stringify({ personas: [] }), { status: 200 }));
      if (path === "/settings") return Promise.resolve(new Response(JSON.stringify({ settings: {} }), { status: 200 }));
      if (path === "/agents/mentionable") return Promise.resolve(new Response(JSON.stringify({ agents: [] }), { status: 200 }));
      if (path === "/models") return Promise.resolve(new Response(JSON.stringify({ models: [] }), { status: 200 }));
      if (path === "/tools") return Promise.resolve(new Response(JSON.stringify({ tools: [] }), { status: 200 }));
      if (path === "/skills") return Promise.resolve(new Response(JSON.stringify({ skills: [] }), { status: 200 }));
      if (path === "/workflows") return Promise.resolve(new Response(JSON.stringify({ workflows: [] }), { status: 200 }));
      if (path === "/chat/approvals/pending") return Promise.resolve(new Response(JSON.stringify({ approvals: [] }), { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });
    Element.prototype.scrollIntoView = vi.fn();

    // Pre-seed Thread Beta with its own draft so switching t1 -> t2 tests BOTH
    // non-clobbering of t1 AND non-leakage of t2's draft onto t1's key!
    writeDraft("t2", "beta preexisting draft");
    window.history.replaceState({}, "", "/chat?thread=t1");
    render(<ChatPage />);
    await screen.findByText("Reply Alpha");
    const box = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;

    // 1. Debounced 500ms write on t1
    vi.useFakeTimers();
    fireEvent.change(box, { target: { value: "alpha draft words" } });
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    expect(readDraft("t1")).toBe("");
    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    expect(readDraft("t1")).toBe("alpha draft words");

    // 2. Edit again (timer pending) then switch to t2 BEFORE 500ms ->
    //    t1 keeps its latest typed words, t2's restored draft is NOT written onto t1!
    fireEvent.change(box, { target: { value: "alpha updated before switch" } });
    vi.useRealTimers();
    fireEvent.click(await screen.findByText("Thread Beta"));
    await screen.findByText("Reply Beta");
    const box2 = (await screen.findByPlaceholderText(/Message Iron Jarvis/)) as HTMLTextAreaElement;
    await waitFor(() => expect(box2.value).toBe("beta preexisting draft"));
    // Even after advancing past 500ms, t1 still has its own draft (never cleared, never overwritten by t2's!)
    vi.useFakeTimers();
    await act(async () => {
      vi.advanceTimersByTime(600);
    });
    expect(readDraft("t1")).toBe("alpha updated before switch");
    expect(readDraft("t2")).toBe("beta preexisting draft");

    // 3. Edit on t2 then send BEFORE 500ms -> timer cancelled, draft cleared, never resurrects!
    const liveBox = screen.getByLabelText("Message") as HTMLTextAreaElement;
    fireEvent.change(liveBox, { target: { value: "send this now" } });
    fireEvent.keyDown(liveBox, { key: "Enter" });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe("");
    expect(readDraft("t2")).toBe("");
    expect(fetchedPaths).toContain("POST /chat/stream");
    await act(async () => {
      vi.advanceTimersByTime(600);
    });
    expect(readDraft("t2")).toBe("");
    clearDraft("t1");
  });
});

// --------------------------------------------------------------------------- //
// FE-P2-2 — Unmount rAF/timeout cleanup & lazy seedOf snapshots
// --------------------------------------------------------------------------- //

describe("FE-P2-2: useChatStream & useRunStream unmount cleanup & lazy seedOf", () => {
  it("unmounting useChatStream cancels queued animation frame cleanly", async () => {
    const cancelled: number[] = [];
    let nextId = 100;
    vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation(() => ++nextId);
    vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation((id) => {
      cancelled.push(id);
    });

    const encoder = new TextEncoder();
    let ctrl: ReadableStreamDefaultController<Uint8Array> | null = null;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        new ReadableStream({
          start(c) {
            ctrl = c;
          },
        }),
        { status: 200, headers: { "Content-Type": "text/event-stream" } },
      ),
    );

    let streamApi: ReturnType<typeof useChatStream> | null = null;
    function Box() {
      streamApi = useChatStream({ textInState: false, clockInState: false });
      return null;
    }

    const { unmount } = render(<Box />);
    act(() => {
      void streamApi!.run({ message: "hi" });
    });
    await act(async () => {
      await Promise.resolve();
      ctrl!.enqueue(encoder.encode(`event: token\ndata: ${JSON.stringify({ text: "hello" })}\n\n`));
      await Promise.resolve();
      await Promise.resolve();
    });

    // Lazy seedOf() returns live accumulated text on demand
    expect(streamApi!.seedOf?.()?.text).toBe("hello");

    unmount();
    expect(cancelled.length).toBeGreaterThanOrEqual(1);
    ctrl!.close();
  });

  it("unmounting useRunStream cancels queued animation frame cleanly", () => {
    const cancelled: number[] = [];
    let nextId = 200;
    vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation(() => ++nextId);
    vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation((id) => {
      cancelled.push(id);
    });

    const listeners: Record<string, (e: MessageEvent) => void> = {};
    class FakeES {
      addEventListener(type: string, fn: (e: MessageEvent) => void) {
        listeners[type] = fn;
      }
      close() {}
    }
    vi.stubGlobal("EventSource", FakeES as unknown as typeof EventSource);

    let runApi: ReturnType<typeof useRunStream> | null = null;
    function Box() {
      runApi = useRunStream({ textInState: false });
      return null;
    }

    const { unmount } = render(<Box />);
    act(() => {
      runApi!.start("sess_1");
      listeners["token"]?.({ data: JSON.stringify({ text: "chunk" }) } as MessageEvent);
    });
    unmount();
    expect(cancelled.length).toBeGreaterThanOrEqual(1);
  });
});

// --------------------------------------------------------------------------- //
// FE-P2-3 — Shared useDocumentVisible listener (1 listener, detaches at 0)
// --------------------------------------------------------------------------- //

describe("FE-P2-3: shared useDocumentVisible listener", () => {
  it("attaches exactly ONE visibilitychange listener for 5 subscribers and detaches when all unmount", () => {
    const addSpy = vi.spyOn(document, "addEventListener");
    const removeSpy = vi.spyOn(document, "removeEventListener");

    let hidden = false;
    Object.defineProperty(document, "hidden", {
      get: () => hidden,
      configurable: true,
    });

    const seen: boolean[] = [true, true, true, true, true];
    function Reader({ idx }: { idx: number }) {
      const v = useDocumentVisible();
      useEffect(() => {
        seen[idx] = v;
      }, [idx, v]);
      return <span data-testid={`vis-${idx}`}>{String(v)}</span>;
    }

    const { unmount } = render(
      <>
        <Reader idx={0} />
        <Reader idx={1} />
        <Reader idx={2} />
        <Reader idx={3} />
        <Reader idx={4} />
      </>,
    );

    const visAdds = addSpy.mock.calls.filter(([ev]) => ev === "visibilitychange");
    expect(visAdds).toHaveLength(1);

    act(() => {
      hidden = true;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(seen).toEqual([false, false, false, false, false]);

    unmount();
    const visRemoves = removeSpy.mock.calls.filter(([ev]) => ev === "visibilitychange");
    expect(visRemoves).toHaveLength(1);
  });
});
