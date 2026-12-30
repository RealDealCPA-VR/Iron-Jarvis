"use client";

import {
  createContext,
  createElement,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import * as apiClient from "./api";
import { useDaemon } from "./daemon";
import { apiBase, onPhoneDoor } from "./phoneDoor";
import type { IJEvent } from "./types";

function optionalPhoneSignedOut(): typeof apiClient.phoneSignedOut | undefined {
  try {
    if (!Object.prototype.hasOwnProperty.call(apiClient, "phoneSignedOut")) return undefined;
    return typeof apiClient.phoneSignedOut === "function" ? apiClient.phoneSignedOut : undefined;
  } catch {
    return undefined;
  }
}

export interface EventsState {
  events: IJEvent[];
  connected: boolean;
}

/* ---- Reconnect schedule (v1.230.0, audit Wave 4, FP6) -------------------- */

export const RECONNECT_BASE_MS = 2_500;
export const RECONNECT_CAP_MS = 30_000;
export const RECONNECT_JITTER = 0.2;
/** Server emits a lightweight keepalive ping roughly every 25 s; if an open
 *  socket hears nothing for 65 s (>2.5x), treat it as half-open (e.g. after
 *  OS sleep/wake or a dropped mobile tunnel) and reconnect cleanly. */
export const HEARTBEAT_STALE_MS = 65_000;
/** If a WebSocket handshake stays stuck in CONNECTING past this threshold
 *  (e.g. across sleep/wake or a stalled tunnel), allow visibility/online
 *  recovery to tear it down and connect cleanly. */
export const CONNECT_STALE_MS = 10_000;

/**
 * Delay before reconnect attempt number `attempt` (0 = the first retry after
 * a socket closed). The first retry is the flat 2.5 s, exact: a blip should
 * recover fast and identically everywhere. Every later attempt doubles up to
 * the 30 s cap and carries ±20% jitter, so the windows of one install do not
 * all knock on a restarting daemon in lock-step. A successful open resets
 * the counter (see `EventsHub`).
 */
export function reconnectDelay(attempt: number, random: () => number = Math.random): number {
  if (attempt <= 0) return RECONNECT_BASE_MS;
  const raw = Math.min(RECONNECT_CAP_MS, RECONNECT_BASE_MS * 2 ** attempt);
  const jitter = 1 + RECONNECT_JITTER * (2 * random() - 1);
  return Math.round(raw * jitter);
}

/* ---- The hub: one socket, many subscribers ------------------------------- */

interface Listener {
  frame?: (event: IJEvent) => void;
  state?: (connected: boolean) => void;
}

/**
 * Owns ONE WebSocket to `/events` and fans every frame out to its listeners.
 * Before v1.230.0 every `useEvents` call site opened its own socket (4–7 per
 * window) and each retried on a flat 2.5 s, so an outage cost ~26 sockets a
 * minute PER HOOK. The socket opens when the first listener subscribes and
 * closes when the last one leaves; `EventsProvider` holds a listener for the
 * life of the window so a route change never drops the connection or the
 * replay cursor. Replay semantics are unchanged: the id of the LAST frame is
 * sent as `?since=` on reconnect (never on the first connect — nothing to
 * resume) so the daemon replays what happened in the gap.
 */
export class EventsHub {
  private listeners = new Set<Listener>();
  private ws: WebSocket | null = null;
  private retry: ReturnType<typeof setTimeout> | null = null;
  private staleTimer: ReturnType<typeof setTimeout> | null = null;
  private lastActivityAt = 0;
  private connectStartedAt = 0;
  private attempts = 0;
  private lastId: string | null = null;
  private signedOut = false;
  private probingAuth = false;
  private hubGen = 0;
  private probeAbort: AbortController | null = null;
  connected = false;
  private readonly onTokenChanged = () => {
    this.signedOut = false;
    this.forceReconnect();
  };

  /** Subscribe; returns the unsubscribe. The first subscriber opens the socket. */
  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    if (this.listeners.size === 1) {
      this.signedOut = false;
      if (typeof window !== "undefined") {
        window.addEventListener("ij-token-changed", this.onTokenChanged);
      }
      this.connect();
    }
    listener.state?.(this.connected);
    return () => {
      if (!this.listeners.delete(listener)) return;
      if (this.listeners.size === 0) this.teardown();
    };
  }

  private clearStaleTimer() {
    if (this.staleTimer) {
      clearTimeout(this.staleTimer);
      this.staleTimer = null;
    }
  }

  private armStaleTimer() {
    this.clearStaleTimer();
    this.lastActivityAt = Date.now();
    const activeWs = this.ws;
    if (!activeWs) return;
    this.staleTimer = setTimeout(() => {
      this.staleTimer = null;
      if (this.ws !== activeWs || this.listeners.size === 0 || this.signedOut) return;
      this.forceReconnect();
    }, HEARTBEAT_STALE_MS);
  }

  private cancelAuthProbe() {
    if (this.probeAbort) {
      try {
        this.probeAbort.abort();
      } catch {
        /* ignore */
      }
      this.probeAbort = null;
    }
    this.probingAuth = false;
  }

  private async probePhoneAuth() {
    if (this.probingAuth || this.listeners.size === 0 || this.connected || this.ws !== null) return;
    const gen = this.hubGen;
    this.probingAuth = true;
    const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
    this.probeAbort = ac;
    try {
      const base = apiBase().replace(/\/$/, "");
      const res = await fetch(`${base}/health`, {
        credentials: "same-origin",
        ...(ac ? { signal: ac.signal } : {}),
      });
      if (gen !== this.hubGen || this.listeners.size === 0 || this.connected || this.ws !== null) return;
      let body: unknown = null;
      try {
        body = await res.json();
      } catch {
        /* ignore */
      }
      if (gen !== this.hubGen || this.listeners.size === 0 || this.connected || this.ws !== null) return;
      if (res.status === 401 || res.status === 403) {
        this.signedOut = true;
        const signOut = optionalPhoneSignedOut();
        if (signOut) {
          const redirected = signOut(res.status, body);
          if (!redirected) signOut(401, { code: "phone_signed_out" });
        }
        return;
      }
      // Still signed in — close 1008 was transient or policy-limited; retry cleanly.
      if (!this.signedOut) this.scheduleRetry();
    } catch {
      // Network offline while probing; retry cleanly rather than mis-signing out.
      if (
        gen === this.hubGen &&
        this.listeners.size > 0 &&
        !this.signedOut &&
        !this.connected &&
        this.ws === null
      ) {
        this.scheduleRetry();
      }
    } finally {
      if (this.probeAbort === ac) this.probeAbort = null;
      if (gen === this.hubGen) this.probingAuth = false;
    }
  }

  private connect() {
    if (this.listeners.size === 0 || this.signedOut) return;
    this.hubGen += 1;
    this.cancelAuthProbe();
    this.clearStaleTimer();
    const prev = this.ws;
    if (prev) {
      this.ws = null;
      try {
        prev.close();
      } catch {
        /* ignore */
      }
    }
    let ws: WebSocket;
    try {
      const since = this.lastId;
      ws = new WebSocket(
        apiClient.wsUrl(since ? `/events?since=${encodeURIComponent(since)}` : "/events"),
      );
    } catch {
      this.scheduleRetry();
      return;
    }
    this.ws = ws;
    this.connectStartedAt = Date.now();

    ws.onopen = () => {
      if (ws !== this.ws) return;
      this.attempts = 0;
      this.connectStartedAt = 0;
      this.signedOut = false;
      this.setConnected(true);
      this.armStaleTimer();
    };
    ws.onmessage = (ev) => {
      // v1.226.0 (F-D-7): a socket the hub no longer owns (closed on the last
      // unsubscribe, but its events are still in flight) must not feed the
      // listeners or schedule a retry that orphans the live socket.
      if (ws !== this.ws) return;
      this.armStaleTimer();
      let parsed: unknown;
      try {
        parsed = JSON.parse(ev.data);
      } catch {
        return; // malformed frame
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
      const data = parsed as IJEvent;
      // Ignore server heartbeat frames cleanly without advancing the replay cursor.
      if (data.type === "ping" || data.type === "keepalive") return;
      if (typeof data.id === "string" && data.id) this.lastId = data.id;
      for (const l of this.listeners) l.frame?.(data);
    };
    ws.onclose = (ev?: CloseEvent) => {
      if (ws !== this.ws) return;
      this.ws = null;
      this.connectStartedAt = 0;
      this.clearStaleTimer();
      this.setConnected(false);
      // On a paired phone, close code 1008 means the door rejected or turned off
      // this device: probe auth / redirect instead of retrying in an infinite loop.
      if (ev?.code === 1008 && onPhoneDoor()) {
        void this.probePhoneAuth();
        return;
      }
      this.scheduleRetry();
    };
    ws.onerror = () => {
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    };
  }

  private scheduleRetry() {
    if (this.listeners.size === 0 || this.signedOut) return;
    if (this.retry) clearTimeout(this.retry);
    const delay = reconnectDelay(this.attempts);
    this.attempts += 1;
    this.retry = setTimeout(() => {
      this.retry = null;
      this.connect();
    }, delay);
  }

  /** Last listener gone: close the socket and forget the cursor — nobody is
   * left to resume for. (Under `EventsProvider` this never runs.) */
  private teardown() {
    this.hubGen += 1;
    this.cancelAuthProbe();
    if (typeof window !== "undefined") {
      window.removeEventListener("ij-token-changed", this.onTokenChanged);
    }
    this.clearStaleTimer();
    if (this.retry) {
      clearTimeout(this.retry);
      this.retry = null;
    }
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    }
    this.attempts = 0;
    this.lastId = null;
    this.lastActivityAt = 0;
    this.connectStartedAt = 0;
    this.signedOut = false;
    this.connected = false;
  }

  private isConnecting(ws: WebSocket | null): boolean {
    if (!ws) return false;
    if (
      typeof WebSocket !== "undefined" &&
      typeof WebSocket.CONNECTING === "number" &&
      typeof ws.readyState === "number"
    ) {
      return ws.readyState === WebSocket.CONNECTING;
    }
    return !this.connected && typeof ws.readyState !== "number";
  }

  /** Close a stale/half-open socket and open a fresh connection immediately. */
  forceReconnect() {
    if (this.listeners.size === 0 || this.signedOut) return;
    this.hubGen += 1;
    this.cancelAuthProbe();
    this.clearStaleTimer();
    if (this.retry) {
      clearTimeout(this.retry);
      this.retry = null;
    }
    const old = this.ws;
    this.ws = null;
    this.connectStartedAt = 0;
    if (old) {
      try {
        old.close();
      } catch {
        /* ignore */
      }
    }
    this.setConnected(false);
    this.attempts = 0;
    this.connect();
  }

  /** Immediately retry connecting when the desktop shell signals that the
   *  daemon is ready (eliminates the up-to-2.5s reconnect wait on pre-warmed
   *  startup windows). No-op if already connected or actively connecting. */
  reconnectNow() {
    if (this.listeners.size === 0 || this.connected || this.signedOut) return;
    if (this.isConnecting(this.ws)) return;
    if (this.retry) {
      clearTimeout(this.retry);
      this.retry = null;
    }
    this.attempts = 0;
    this.connect();
  }

  /** Called on `visibilitychange` (visible) and `online`: reconnect if dropped
   *  or if the open socket has gone stale across sleep/wake. */
  checkAliveOrReconnect() {
    if (this.listeners.size === 0 || this.signedOut) return;
    if (!this.connected) {
      const ws = this.ws;
      const connectingStale =
        ws !== null &&
        this.connectStartedAt > 0 &&
        Date.now() - this.connectStartedAt >= CONNECT_STALE_MS;
      if (connectingStale && this.isConnecting(ws)) {
        this.forceReconnect();
        return;
      }
      this.reconnectNow();
      return;
    }
    const ws = this.ws;
    const isStale =
      this.lastActivityAt > 0 && Date.now() - this.lastActivityAt >= HEARTBEAT_STALE_MS;
    const notOpen =
      ws !== null &&
      typeof ws.readyState === "number" &&
      typeof WebSocket !== "undefined" &&
      typeof WebSocket.OPEN === "number" &&
      ws.readyState !== WebSocket.OPEN;
    if (!ws || notOpen || isStale) {
      this.forceReconnect();
    }
  }

  private setConnected(value: boolean) {
    if (this.connected === value) return;
    this.connected = value;
    for (const l of this.listeners) l.state?.(value);
  }
}

/* ---- Provider + hook ------------------------------------------------------ */

// A hook rendered outside any provider still shares this module-level hub
// (one socket per window either way); only the keep-alive across route
// changes needs the provider.
const defaultHub = new EventsHub();
const EventsContext = createContext<EventsHub | null>(null);

/**
 * Mounted ONCE in `app/layout.tsx`. Owns the window's hub and keeps its
 * socket open for the life of the window, so navigating between pages
 * neither reopens the connection nor loses the `?since=` cursor.
 */
export function EventsProvider({ children, hub }: { children?: ReactNode; hub?: EventsHub }) {
  const ref = useRef<EventsHub | null>(null);
  if (!ref.current) ref.current = hub ?? new EventsHub();
  const owned = ref.current;
  const daemon = useDaemon();
  const [serviceReady, setServiceReady] = useState(false);

  // Gate initial cold-start connect until DaemonProvider finishes its first
  // readiness check (or desktop signals `ij-service-ready`), avoiding doomed
  // WS errors while the pre-warmed window waits for the service to boot.
  // Outside DaemonProvider (e.g. isolated component tests), connect immediately.
  const canConnect =
    !daemon.provided || !daemon.checking || daemon.online || serviceReady;

  useEffect(() => {
    if (!canConnect) return;
    return owned.subscribe({});
  }, [owned, canConnect]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onReady = (ev?: Event) => {
      setServiceReady(true);
      const reason = (ev as CustomEvent<{ reason?: unknown }> | undefined)?.detail?.reason;
      if (reason === "resume") {
        owned.forceReconnect();
      } else {
        owned.reconnectNow();
      }
    };
    const onPowerResume = () => {
      setServiceReady(true);
      owned.forceReconnect();
    };
    const onOnline = () => owned.checkAliveOrReconnect();
    const onVisibility = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        owned.checkAliveOrReconnect();
      }
    };
    window.addEventListener("ij-service-ready", onReady);
    window.addEventListener("ij-power-resume", onPowerResume);
    window.addEventListener("online", onOnline);
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    return () => {
      window.removeEventListener("ij-service-ready", onReady);
      window.removeEventListener("ij-power-resume", onPowerResume);
      window.removeEventListener("online", onOnline);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [owned]);
  return createElement(EventsContext.Provider, { value: owned }, children);
}

/** Options for `useEvents` (v1.311.0, wave 3, events-unfiltered-page-subscribers). */
export interface UseEventsOptions {
  /** Only these event types reach the caller's window. An entry ending in
   *  `.*` matches by prefix (`"review.*"` takes `review.requested` and
   *  `review.approved`, never `reviewer.assigned`); every other entry is an
   *  exact type. Omitted = every frame (TimeTravelFeed). */
  types?: readonly string[];
  /** Only frames whose `session_id` equals this value reach the caller's window
   *  (FE-P1-6), so session detail views keep every event type for their run
   *  without re-rendering on events from other sessions. */
  sessionId?: string;
}

/** A matcher for a joined type list, or null for "everything". */
function typeMatcher(typesKey: string | null): ((type: unknown) => boolean) | null {
  if (typesKey === null) return null;
  const exact = new Set<string>();
  const prefixes: string[] = [];
  for (const t of typesKey ? typesKey.split("\n") : []) {
    if (t.endsWith(".*")) prefixes.push(t.slice(0, -1)); // keep the dot: "review."
    else if (t) exact.add(t);
  }
  return (type) =>
    typeof type === "string" && (exact.has(type) || prefixes.some((p) => type.startsWith(p)));
}

/**
 * Subscribe to the daemon's `/events` feed. Every call site keeps its OWN
 * window (`max` newest frames) and `connected` flag over the window's one
 * shared socket; it never throws — when the daemon is offline it simply
 * reports `connected:false`. A frame whose id the window already holds is
 * not appended twice (a replay after reconnect is idempotent).
 *
 * v1.311.0 (wave 3, events-unfiltered-page-subscribers): `opts.types` drops
 * a frame the caller never reads BEFORE any state update, so it costs that
 * caller no render. Every subscriber used to take every frame — the add-on's
 * tab switches, the router's provider.routed per LLM call — and the bell, the
 * MoodOrb, the desktop bridge, the Overview and the whole ChatPage
 * re-rendered for each one while a reply streamed. `max` counts MATCHING
 * frames, so noise can no longer push a wanted event out of the window. The
 * subscription is keyed on the list's CONTENT, so an inline array literal
 * does not resubscribe on every render. `connected` still updates for a
 * filtered caller.
 */
export function useEvents(max = 100, opts?: UseEventsOptions): EventsState {
  const hub = useContext(EventsContext) ?? defaultHub;
  const [events, setEvents] = useState<IJEvent[]>([]);
  const [connected, setConnected] = useState(false);
  // null = no filter; "" = an empty list (matches nothing). Types never hold
  // a newline, so it is a safe separator.
  const typesKey = opts?.types ? opts.types.join("\n") : null;
  const sessionId = opts?.sessionId;
  const prevFilterRef = useRef<{ typesKey: string | null; sessionId: string | undefined }>({
    typesKey,
    sessionId,
  });

  useEffect(() => {
    const matches = typeMatcher(typesKey);
    const prev = prevFilterRef.current;
    if (prev.typesKey !== typesKey || prev.sessionId !== sessionId) {
      const switchedSession = prev.sessionId !== sessionId;
      prevFilterRef.current = { typesKey, sessionId };
      setEvents((cur) => {
        if (cur.length === 0) return cur;
        if (switchedSession && !sessionId) return [];
        const next = cur.filter((e) => {
          if (matches && !matches(e.type)) return false;
          if (sessionId && e.session_id !== sessionId) return false;
          return true;
        });
        return next.length === cur.length ? cur : next;
      });
    }
    return hub.subscribe({
      frame: (data) => {
        if (matches && !matches(data.type)) return; // not read here: no update
        if (sessionId && data.session_id !== sessionId) return;
        setEvents((prevEvents) => {
          if (typeof data.id === "string" && data.id && prevEvents.some((e) => e.id === data.id)) {
            return prevEvents;
          }
          return [data, ...prevEvents].slice(0, max);
        });
      },
      state: setConnected,
    });
  }, [hub, max, typesKey, sessionId]);

  return { events, connected };
}
