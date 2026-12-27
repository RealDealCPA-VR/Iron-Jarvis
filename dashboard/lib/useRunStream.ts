"use client";

// SSE consumer for AGENT-mode live tokens (FX-01). Where useChatStream drives a
// one-shot POST turn, an agent SESSION runs in the background and streams its
// tokens + tool activity over `GET /sessions/{id}/stream`. Because a GET stream
// is a natural fit for the browser's EventSource (auto-reconnect, event routing
// by name), we consume it that way — the bearer token rides in the URL via
// sseUrl() since EventSource can't set headers. Token/tool_call frames are
// normalised through the SAME decoder as the chat path; the stream closes on
// `done` (or any transport error).

import { useCallback, useEffect, useRef, useState } from "react";
import * as apiClient from "./api";
import { sseEventFrom, upsertTool, type TextStore, type ToolCard } from "./useChatStream";

function optionalApiGet(): typeof apiClient.get | undefined {
  try {
    if (!Object.prototype.hasOwnProperty.call(apiClient, "get")) return undefined;
    return typeof apiClient.get === "function" ? apiClient.get : undefined;
  } catch {
    return undefined;
  }
}

export const ACTIVE_SESSION_STATUSES = new Set([
  "active",
  "running",
  "pending",
  "queued",
  "waiting",
  "waiting_approval",
  "in_progress",
  "started",
]);
export const MAX_RUN_STREAM_RETRIES = 5;
export const RUN_STREAM_RETRY_BASE_MS = 1_000;

/** Extract normalized session status from GET /sessions/{id} (nested `{session}`
 *  or flat `{status}`). */
function readSessionStatus(raw: unknown): string {
  if (!raw || typeof raw !== "object") return "";
  const r = raw as { session?: { status?: unknown }; status?: unknown };
  const s = r.session && typeof r.session === "object" ? r.session.status : r.status;
  return typeof s === "string" ? s.trim().toLowerCase() : "";
}

/** Where a run is in its own lifecycle (v1.149.0), straight from the daemon. */
export interface RunPhase {
  phase: "planning" | "running" | "verifying" | "assembling" | string;
  detail: string;
}

export interface UseRunStream {
  /** Accumulated agent text so far for the active session. */
  text: string;
  /** Live tool cards for the active session, keyed by call id. */
  tools: ToolCard[];
  /** The run's current phase, or null before the first phase frame. The daemon
   *  is authoritative — the client never infers a phase from silence, which is
   *  what made a planning run look like a stuck one. */
  phase: RunPhase | null;
  /** True while an EventSource is open for a session. */
  active: boolean;
  /** Open the live stream for a session id (tears down any prior stream). */
  start: (sessionId: string) => void;
  /** Close the live stream. */
  stop: () => void;
  /** The growing text, for a child that subscribes instead of making the caller
   *  re-render per token. Absent on a mocked stream — `useLiveText` falls back
   *  to `text`, which is why the existing test mocks need no change. */
  textStore?: TextStore;
}

/** Options for {@link useRunStream}. Mirrors `UseChatStreamOptions` so the two
 *  streaming lanes read the same way at their call sites. */
export interface UseRunStreamOptions {
  /** Keep the live text in React state (default true). Pass false when a child
   *  renders it through `textStore`, so the caller does not re-render per token. */
  textInState?: boolean;
}

/** Parse an EventSource message's raw `data` string into a typed frame. */
function frameFrom(event: string, raw: string): ReturnType<typeof sseEventFrom> {
  try {
    return sseEventFrom(event, JSON.parse(raw) as Record<string, unknown>);
  } catch {
    return null;
  }
}

/**
 * Subscribe to an agent session's live token stream. Never throws — a transport
 * error simply closes the stream and flips `active` to false.
 */
export function useRunStream(opts: UseRunStreamOptions = {}): UseRunStream {
  // v1.257.0 (S-02): the chat page passes `textInState: false` and renders the
  // agent text in a child that subscribes to `textStore`. Before this, every
  // token called setText HERE, re-rendering an 8,177-line page and firing its
  // scroll effect once per token. `sessions/[id]` keeps the default.
  const textInState = opts.textInState ?? true;
  const [text, setText] = useState("");
  const [tools, setTools] = useState<ToolCard[]>([]);
  const [phase, setPhase] = useState<RunPhase | null>(null);
  const [active, setActive] = useState(false);
  const esRef = useRef<EventSource | null>(null);
  const accRef = useRef("");
  // `accRef` is the truth — a handler reads it synchronously. State and
  // subscriber notifications are published at most once per animation frame.
  const listenersRef = useRef<Set<() => void>>(new Set());
  const frameRef = useRef<number | null>(null);
  const frameKindRef = useRef<"raf" | "timeout" | null>(null);
  const storeRef = useRef<TextStore | null>(null);
  if (storeRef.current === null) {
    storeRef.current = {
      get: () => accRef.current,
      subscribe: (cb: () => void) => {
        listenersRef.current.add(cb);
        return () => listenersRef.current.delete(cb);
      },
    };
  }
  const cancelFrame = useCallback(() => {
    if (frameRef.current === null) return;
    const id = frameRef.current;
    const kind = frameKindRef.current;
    frameRef.current = null;
    frameKindRef.current = null;
    if (kind === "timeout") clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
    else if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
    else clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
  }, []);
  const publish = useCallback(() => {
    if (textInState) setText(accRef.current);
    for (const cb of [...listenersRef.current]) cb();
  }, [textInState]);
  /** Publish NOW, cancelling any queued frame. Used when the run ENDS: a queued
   *  frame would be cancelled by teardown and the final token would never be
   *  shown — the reply would stop one word short of what the agent said. */
  const flushText = useCallback(() => {
    cancelFrame();
    publish();
  }, [cancelFrame, publish]);
  const scheduleText = useCallback(() => {
    if (frameRef.current !== null) return; // a publish is already queued
    if (typeof requestAnimationFrame === "function") {
      frameKindRef.current = "raf";
      frameRef.current = requestAnimationFrame(() => {
        frameRef.current = null;
        frameKindRef.current = null;
        publish();
      });
    } else {
      frameKindRef.current = "timeout";
      frameRef.current = setTimeout(() => {
        frameRef.current = null;
        frameKindRef.current = null;
        publish();
      }, 16) as unknown as number;
    }
  }, [publish]);

  const closeSource = useCallback(() => {
    if (esRef.current) {
      try {
        esRef.current.close();
      } catch {
        /* already closed */
      }
      esRef.current = null;
    }
  }, []);

  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const runSeqRef = useRef(0);
  const wakeSeqRef = useRef(0);
  const retriesRef = useRef(0);
  const activeSessionIdRef = useRef<string | null>(null);

  const clearRetryTimer = useCallback(() => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
  }, []);

  /** Pause transport after bounded retries exhaust during sleep/disconnect,
   *  keeping `activeSessionIdRef` so wake listeners can probe and resume. */
  const pauseStream = useCallback(() => {
    runSeqRef.current += 1;
    clearRetryTimer();
    cancelFrame();
    closeSource();
    setActive(false);
  }, [cancelFrame, clearRetryTimer, closeSource]);

  const stop = useCallback(() => {
    activeSessionIdRef.current = null;
    wakeSeqRef.current += 1;
    runSeqRef.current += 1;
    clearRetryTimer();
    cancelFrame();
    closeSource();
    setActive(false);
  }, [cancelFrame, clearRetryTimer, closeSource]);

  const openStream = useCallback(
    (sessionId: string, seq: number) => {
      closeSource();
      let es: EventSource;
      try {
        es = new EventSource(apiClient.sseUrl(`/sessions/${encodeURIComponent(sessionId)}/stream`));
      } catch {
        if (runSeqRef.current === seq) setActive(false);
        return;
      }
      esRef.current = es;

      es.addEventListener("token", (e) => {
        if (runSeqRef.current !== seq) return;
        retriesRef.current = 0;
        const ev = frameFrom("token", (e as MessageEvent).data);
        if (ev?.type === "token") {
          accRef.current += ev.text;
          scheduleText(); // at most one publish per frame, not one per token
        }
      });
      es.addEventListener("tool_call", (e) => {
        if (runSeqRef.current !== seq) return;
        retriesRef.current = 0;
        const ev = frameFrom("tool_call", (e as MessageEvent).data);
        if (ev?.type === "tool_call") setTools((prev) => upsertTool(prev, ev));
      });
      // v1.149.0 — the run says what it is doing. Decoded here rather than via
      // sseEventFrom: an agent run's phases are its own vocabulary, distinct
      // from the chat lane's preparation phases (v1.312.0, decoded by
      // useChatStream), so this listener keeps its own shape.
      es.addEventListener("phase", (e) => {
        if (runSeqRef.current !== seq) return;
        retriesRef.current = 0;
        try {
          const d = JSON.parse((e as MessageEvent).data) as Record<string, unknown>;
          const name = typeof d.phase === "string" ? d.phase : "";
          if (name) {
            setPhase({ phase: name, detail: typeof d.detail === "string" ? d.detail : "" });
          }
        } catch {
          /* a malformed frame just leaves the previous phase showing */
        }
      });
      es.addEventListener("done", () => {
        if (runSeqRef.current !== seq) return;
        activeSessionIdRef.current = null;
        flushText(); // the final token must land BEFORE the stream is torn down
        stop();
      });
      // EventSource fires `error` on a transient transport drop (e.g. OS
      // sleep/wake) AND on a terminal stream end. Flush what arrived at once,
      // then verify session status before permanently stopping so a still-live
      // run reconnects cleanly instead of being abandoned.
      es.addEventListener("error", () => {
        if (runSeqRef.current !== seq) return;
        flushText(); // a dropped transport still keeps whatever did arrive
        closeSource();
        const getFn = optionalApiGet();
        if (!getFn) {
          stop();
          return;
        }
        if (retriesRef.current >= MAX_RUN_STREAM_RETRIES) {
          pauseStream();
          return;
        }
        const scheduleRetry = () => {
          if (runSeqRef.current !== seq) return;
          if (retriesRef.current >= MAX_RUN_STREAM_RETRIES) {
            pauseStream();
            return;
          }
          const attempt = retriesRef.current;
          retriesRef.current += 1;
          const delay = Math.min(8_000, RUN_STREAM_RETRY_BASE_MS * 2 ** attempt);
          clearRetryTimer();
          retryTimerRef.current = setTimeout(() => {
            retryTimerRef.current = null;
            if (runSeqRef.current !== seq) return;
            openStream(sessionId, seq);
          }, delay);
        };
        void getFn<unknown>(`/sessions/${encodeURIComponent(sessionId)}`, { timeoutMs: 8000 })
          .then((raw) => {
            if (runSeqRef.current !== seq) return;
            const status = readSessionStatus(raw);
            if (ACTIVE_SESSION_STATUSES.has(status)) {
              scheduleRetry();
              return;
            }
            stop();
          })
          .catch((err: unknown) => {
            if (runSeqRef.current !== seq) return;
            const httpStatus =
              err &&
              typeof err === "object" &&
              "status" in err &&
              typeof (err as { status?: unknown }).status === "number"
                ? (err as { status: number }).status
                : 0;
            // Retry with bounded exponential backoff on transient network drops
            // (status === 0) or 5xx responses; stop immediately on 4xx.
            if (httpStatus === 0 || httpStatus >= 500) {
              scheduleRetry();
              return;
            }
            stop();
          });
      });
    },
    [clearRetryTimer, closeSource, flushText, pauseStream, scheduleText, stop],
  );

  const start = useCallback(
    (sessionId: string) => {
      activeSessionIdRef.current = sessionId;
      wakeSeqRef.current += 1;
      const seq = ++runSeqRef.current;
      clearRetryTimer();
      closeSource();
      cancelFrame();
      retriesRef.current = 0;
      accRef.current = "";
      setText("");
      for (const cb of [...listenersRef.current]) cb(); // subscribers see the reset
      setTools([]);
      setPhase(null);
      setActive(true);
      openStream(sessionId, seq);
    },
    [cancelFrame, clearRetryTimer, closeSource, openStream],
  );

  // Resume a still-live agent stream after OS sleep/wake, daemon restart,
  // network return, or tab visibility change (mirroring `useMission.ts`).
  useEffect(() => {
    if (typeof window === "undefined") return;
    const CLOSED = typeof EventSource !== "undefined" ? EventSource.CLOSED : 2;
    const recover = (forceReopen: boolean, attempt = 0) => {
      const id = activeSessionIdRef.current;
      if (!id) return;
      const getFn = optionalApiGet();
      if (!getFn) return;
      const currentEs = esRef.current;
      const isClosedOrMissing = !currentEs || currentEs.readyState === CLOSED;
      if (!forceReopen && !isClosedOrMissing) return;
      if (forceReopen) closeSource();
      clearRetryTimer();
      if (attempt === 0) retriesRef.current = 0;
      const wakeSeq = ++wakeSeqRef.current;
      // Atomically supersede any prior EventSource handler or in-flight
      // es.onerror probe so a late-settling pre-wake probe cannot clobber us.
      const seqAtStart = ++runSeqRef.current;
      void getFn<unknown>(`/sessions/${encodeURIComponent(id)}`, { timeoutMs: 8000 })
        .then((raw) => {
          if (
            wakeSeqRef.current !== wakeSeq ||
            runSeqRef.current !== seqAtStart ||
            activeSessionIdRef.current !== id
          ) {
            return;
          }
          const status = readSessionStatus(raw);
          if (ACTIVE_SESSION_STATUSES.has(status)) {
            retriesRef.current = 0;
            const nextSeq = ++runSeqRef.current;
            setActive(true);
            openStream(id, nextSeq);
            return;
          }
          stop();
        })
        .catch((err: unknown) => {
          if (
            wakeSeqRef.current !== wakeSeq ||
            runSeqRef.current !== seqAtStart ||
            activeSessionIdRef.current !== id
          ) {
            return;
          }
          const httpStatus =
            err &&
            typeof err === "object" &&
            "status" in err &&
            typeof (err as { status?: unknown }).status === "number"
              ? (err as { status: number }).status
              : 0;
          if (httpStatus >= 400 && httpStatus < 500) {
            stop();
            return;
          }
          // Transient error (0 or 5xx) right on wake: no EventSource is open
          // right now, so report active=false honestly while scheduling bounded
          // backoff retries (keeping activeSessionIdRef so any earlier wake,
          // online, or visibilitychange event can also recover immediately).
          if (!esRef.current || esRef.current.readyState === CLOSED) {
            setActive(false);
          }
          if (attempt < MAX_RUN_STREAM_RETRIES) {
            const delay = Math.min(8_000, RUN_STREAM_RETRY_BASE_MS * 2 ** attempt);
            clearRetryTimer();
            retryTimerRef.current = setTimeout(() => {
              retryTimerRef.current = null;
              if (
                wakeSeqRef.current !== wakeSeq ||
                runSeqRef.current !== seqAtStart ||
                activeSessionIdRef.current !== id
              ) {
                return;
              }
              recover(false, attempt + 1);
            }, delay);
          }
        });
    };
    const onPowerResume = () => recover(true);
    const onReady = (ev?: Event) => {
      const reason = (ev as CustomEvent<{ reason?: unknown }> | undefined)?.detail?.reason;
      recover(reason === "resume");
    };
    const onOnline = () => recover(false);
    const onVisibility = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        recover(false);
      }
    };
    window.addEventListener("ij-power-resume", onPowerResume);
    window.addEventListener("ij-service-ready", onReady);
    window.addEventListener("online", onOnline);
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    return () => {
      window.removeEventListener("ij-power-resume", onPowerResume);
      window.removeEventListener("ij-service-ready", onReady);
      window.removeEventListener("online", onOnline);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [clearRetryTimer, closeSource, openStream, stop]);

  // Close the stream and cancel any queued frame/timer if the component unmounts mid-run (FE-P2-2).
  useEffect(
    () => () => {
      activeSessionIdRef.current = null;
      wakeSeqRef.current += 1;
      runSeqRef.current += 1;
      clearRetryTimer();
      cancelFrame();
      closeSource();
    },
    [cancelFrame, clearRetryTimer, closeSource],
  );

  return { text, tools, phase, active, start, stop, textStore: storeRef.current ?? undefined };
}
