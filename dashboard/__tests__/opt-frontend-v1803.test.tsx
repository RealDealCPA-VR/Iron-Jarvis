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
import { useEffect } from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, onNetworkError } from "@/lib/api";
import { __resetApiCache } from "@/lib/apiCache";
import { readDraft, writeDraft, clearDraft } from "@/lib/chatDrafts";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { EventsHub, EventsProvider, useEvents } from "@/lib/useEvents";
import { useChatStream } from "@/lib/useChatStream";
import { useRunStream } from "@/lib/useRunStream";
import { DocPreview } from "@/components/chat/DocPreview";
import { NotificationBell } from "@/components/NotificationBell";
import { useInterruptedJobs } from "@/components/InterruptedJobs";
import { DaemonEpochContext } from "@/lib/daemonEpoch";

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
  window.localStorage.clear();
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

  it("PaneChat, SessionDetailPage, and TimeTravelFeed wire store/event isolation properly", () => {
    const pane = readDash("components/terminal/PaneChat.tsx");
    expect(pane).toContain("useChatStream({ textInState: false, clockInState: false })");
    expect(pane).toContain("textStore.subscribe");
    expect(pane).toContain("settledSplit(text)");

    const sessionPage = readDash("app/sessions/[id]/page.tsx");
    expect(sessionPage).toContain("useRunStream({ textInState: false })");
    expect(sessionPage).toContain("useEvents(100, { sessionId: id })");
    expect(sessionPage).toContain("const LiveRunText = memo(");

    const feed = readDash("components/TimeTravelFeed.tsx");
    expect(feed).toContain("const LIVE_TYPE_LIST: readonly string[] = [...LIVE_TYPES]");
    expect(feed).toContain("const TimelineRow = memo(function TimelineRow(");
    expect(feed).toContain("onUndo={handleUndo}");
  });
});

// --------------------------------------------------------------------------- //
// FE-P1-7 — CommandPalette dynamic DocPreview + chat mount cache/dedup
// --------------------------------------------------------------------------- //

describe("FE-P1-7: CommandPalette dynamic DocPreview & Chat catalog reuse", () => {
  it("CommandPalette loads DocPreview dynamically and revalidates stale threads/projects", () => {
    const src = readDash("components/CommandPalette.tsx");
    expect(src).not.toMatch(/^import\s+\{\s*DocPreview\s*\}\s+from\s+["']@\/components\/chat\/DocPreview["']/m);
    expect(src).toContain('import("@/components/chat/DocPreview")');
    expect(src).toContain("PALETTE_REVALIDATE_MS");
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

    delete (globalThis as unknown as { chrome?: unknown }).chrome;
  });
});

// --------------------------------------------------------------------------- //
// FE-P2-1 — Build › Code & Chat debounced draft persistence
// --------------------------------------------------------------------------- //

describe("FE-P2-1: Build › Code & Chat draft persistence helpers and wiring", () => {
  it("BuildCodeView wires readDraft/writeDraft/clearDraft with code:<id> and chat/page.tsx debounces & cancels on clear/send", () => {
    const buildCode = readDash("components/buildCode/BuildCodeView.tsx");
    expect(buildCode).toContain('writeDraft(`code:${id}`');
    expect(buildCode).toContain('clearDraft(`code:${id}`)');
    expect(buildCode).toContain('readDraft(`code:${openId}`)');

    const chatPage = readDash("app/chat/page.tsx");
    expect(chatPage).toContain("cancelDraftTimer()");
    expect(chatPage).toContain("composer.subscribe");

    // Functional round-trip on chatDrafts for "code:<sessionId>" key
    writeDraft("code:sess_1", "fix the parser");
    expect(readDraft("code:sess_1")).toBe("fix the parser");
    clearDraft("code:sess_1");
    expect(readDraft("code:sess_1")).toBe("");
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
