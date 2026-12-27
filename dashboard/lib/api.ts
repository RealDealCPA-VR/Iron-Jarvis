// Tiny runtime API client. All calls happen in the browser ('use client'),
// so `next build` never touches the daemon.

import { NOT_MODIFIED, rememberEtag } from "./etag";
import { isFreshGet } from "./getCoalesce";
// v1.354.0 (G30): a status-0 error says the app's name, never "daemon
// offline" — every surface that prints `err.message` shows it.
import { OFFLINE_WORDS } from "./offlineWords";
// v1.455.0 (Wave F, item 8): a 500 on a press reads in plain words; the raw
// envelope rides as `technical` (lib/pressFailure.ts, outside this module
// because hundreds of tests mock it wholesale).
import { pressWords, rememberServerProblem } from "./pressFailure";
import { apiBase, onPhoneDoor } from "./phoneDoor";

const BUILT_API = (
  process.env.NEXT_PUBLIC_IJ_API || "http://127.0.0.1:8787"
).replace(/\/$/, "");

// Next leaps 11-a: on a paired phone the daemon is this page's own origin
// (lib/phoneDoor.ts, outside this module because many tests mock it whole).
export { apiBase, onPhoneDoor } from "./phoneDoor";

export const API_BASE = typeof window !== "undefined" ? apiBase() : BUILT_API;

// Optional bearer token for deployed daemons that set IRONJARVIS_TOKEN.
// Resolved at RUNTIME: a token saved in localStorage (via the Connections/login
// box) wins, so you can log into a deployed instance WITHOUT a rebuild; falls
// back to the build-time NEXT_PUBLIC_IJ_TOKEN. Unset (local) => no header.
const IJ_TOKEN_KEY = "ij_token";

export function ijToken(): string {
  // On a paired phone the door adds what the daemon needs; the phone holds
  // no token at all (next leaps 11-a).
  if (onPhoneDoor()) return "";
  if (typeof window !== "undefined") {
    try {
      const stored = window.localStorage.getItem(IJ_TOKEN_KEY);
      if (stored) return stored.trim();
    } catch {
      /* ignore */
    }
  }
  return (process.env.NEXT_PUBLIC_IJ_TOKEN || "").trim();
}

/** Save (or clear, when empty) the daemon auth token used by all requests. */
export function setIjToken(token: string): void {
  if (typeof window === "undefined") return;
  const trimmed = token.trim();
  try {
    if (trimmed) window.localStorage.setItem(IJ_TOKEN_KEY, trimmed);
    else window.localStorage.removeItem(IJ_TOKEN_KEY);
  } catch {
    /* ignore */
  }
  inflightPlainGets.clear();
  // Reset stale unauthorized banner immediately; listeners (DaemonProvider,
  // EventsHub, 401'd useApi hooks) re-verify / reconnect right away.
  signalAuth(false);
  try {
    window.dispatchEvent(
      new CustomEvent("ij-token-changed", { detail: { hasToken: trimmed.length > 0 } }),
    );
  } catch {
    /* ignore */
  }
}

/** Authorization header for the bearer token, or {} when none is configured. */
function authHeaders(): Record<string, string> {
  const t = ijToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

export function wsUrl(path: string): string {
  const url = API_BASE.replace(/^http/, "ws") + path;
  // Browsers can't set WS headers, so the token rides along as a query param.
  const t = ijToken();
  if (!t) return url;
  const sep = path.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(t)}`;
}

/** Absolute URL for an SSE endpoint consumed via EventSource. Like wsUrl, the
 * bearer token rides as a `?token=` query param because EventSource (unlike
 * fetch) cannot set an Authorization header. */
export function sseUrl(path: string): string {
  const url = `${API_BASE}${path}`;
  const t = ijToken();
  if (!t) return url;
  const sep = path.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(t)}`;
}

export const put = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "PUT", body: body ? JSON.stringify(body) : undefined });

export class ApiError extends Error {
  status: number;
  /** v1.230.0 (FP5): true when the CALLER aborted the request (its own
   *  AbortSignal fired). Status stays 0 so every "status 0 = no error UI"
   *  consumer keeps working, but this is not the daemon being unreachable
   *  and it fires no app-wide network signal. */
  cancelled: boolean;
  /** v1.332.0: the JSON body of a refused request, when it had one (a
   *  "local only" 409 names the provider and model it did not send to).
   *  Undefined otherwise; `message` stays the flattened `detail`. */
  body?: unknown;
  /** v1.455.0 (Wave F, item 8): the server's raw text when `message` was
   *  reworded (a 500 envelope "internal error [err_…]: …" becomes "Iron
   *  Jarvis hit a problem doing that. Try again."). Undefined otherwise. */
  technical?: string;
  constructor(
    message: string,
    status: number,
    cancelled = false,
    body?: unknown,
    technical?: string,
  ) {
    super(message);
    this.status = status;
    this.cancelled = cancelled;
    this.name = "ApiError";
    if (body !== undefined) this.body = body;
    if (technical !== undefined) this.technical = technical;
  }
}

/**
 * v1.226.0 (contract C4): a pydantic 422 from an older daemon carries a LIST
 * detail (`[{loc: ["body","steps"], msg: "..."}]`), which `String()` renders as
 * "[object Object]". Flatten it to "field: msg; field: msg" (loc minus the
 * leading "body"), the same string shape the daemon now emits itself.
 */
export function flattenDetail(detail: unknown): string {
  if (!Array.isArray(detail)) return String(detail);
  return detail
    .map((item) => {
      if (!item || typeof item !== "object") return String(item);
      const rec = item as { loc?: unknown; msg?: unknown };
      const loc = Array.isArray(rec.loc)
        ? rec.loc.filter((p, i) => !(i === 0 && p === "body")).map(String).join(".")
        : "";
      const msg = rec.msg === undefined ? JSON.stringify(item) : String(rec.msg);
      return loc ? `${loc}: ${msg}` : msg;
    })
    .join("; ");
}

// App-wide auth signal: a 401/403 from any DATA request means the bearer token is
// missing/stale. The /health poll is auth-EXEMPT so it can't detect this — without
// this, every page silently renders a false "empty install" on a bad token.
type AuthListener = (unauthorized: boolean) => void;
const authListeners = new Set<AuthListener>();
export function onUnauthorizedChange(fn: AuthListener): () => void {
  authListeners.add(fn);
  return () => authListeners.delete(fn);
}
function signalAuth(unauthorized: boolean): void {
  authListeners.forEach((fn) => fn(unauthorized));
}

// App-wide "the daemon returned an error" signal (a non-auth 4xx/5xx). Without it a
// 500 on a data page renders a misleading "No X yet" empty state (pages treat only
// status===0 as a problem). Cleared by the next successful data request.
type ErrorListener = (failing: boolean) => void;
const errorListeners = new Set<ErrorListener>();
export function onRequestErrorChange(fn: ErrorListener): () => void {
  errorListeners.add(fn);
  return () => errorListeners.delete(fn);
}
function signalError(failing: boolean): void {
  errorListeners.forEach((fn) => fn(failing));
}

// v1.226.0: "a request could not REACH the daemon" signal (the catch below
// that mints ApiError status 0). The /health poll alone misses a restart that
// falls BETWEEN two 5s polls: a page's one GET dies, the daemon is back before
// the next poll, and the offline->online edge never happens. DaemonProvider
// subscribes, marks itself offline and re-polls, so the next good poll walks
// the edge and status-0 hooks refetch.
type NetworkListener = () => void;
const networkListeners = new Set<NetworkListener>();
export function onNetworkError(fn: NetworkListener): () => void {
  networkListeners.add(fn);
  return () => networkListeners.delete(fn);
}
function signalNetworkError(): void {
  networkListeners.forEach((fn) => fn());
}

// OPT-IN request timeout. Applied ONLY when a caller passes `timeoutMs` (the
// /health poll + list polls, to detect a frozen-but-connected daemon). NEVER
// blanket-applied: a user-initiated GET like a whole-drive file search or the first
// cold-Ollama semantic search legitimately runs far longer than any poll timeout.
// `ifNoneMatch` (v1.230.0, FP3): send the ETag a previous response carried; a 304
// then resolves to the NOT_MODIFIED marker instead of a body (never an error).
export type ApiInit = RequestInit & { timeoutMs?: number; ifNoneMatch?: string; pageRead?: boolean };

/** A request a page makes to READ (no method, GET or HEAD), as against a
 *  press that changes something. v1.459.0: a READ that goes out as a POST
 *  (its question is a body — "what did this reply change?") says so with
 *  `pageRead`, so its server error raises the banner like any other read. */
function isPageRead(method: string | undefined, pageRead?: boolean): boolean {
  if (pageRead) return true;
  const m = (method || "GET").toUpperCase();
  return m === "GET" || m === "HEAD";
}

/** Next leaps 11-a: a paired phone the door signed out (switched off on the
 *  PC, or unused for 30 days) goes back to the door's own page, which says
 *  why. Exported for its test. */
export function phoneSignedOut(
  status: number,
  body: unknown,
  go: (to: string) => void = (to) => window.location.assign(to),
): boolean {
  const code = (body as { code?: unknown } | null | undefined)?.code;
  if (status !== 401 || code !== "phone_signed_out") return false;
  go("/");
  return true;
}

/** Plain-English fallback when the paired-phone door refuses a PC-only route
 *  (`code === "phone_refused"`). */
export const PHONE_REFUSED_WORDS = "Open this on your PC.";

/** True when a response or thrown ApiError carries `code === "phone_refused"`. */
export function isPhoneRefused(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const body = (err as { body?: unknown }).body;
  const code = (body as { code?: unknown } | null | undefined)?.code;
  return code === "phone_refused";
}

// Coalesce identical concurrent plain GETs (e.g. AppSidebar + ChatPage both
// requesting /projects, /backgrounds, /autonomy, or /settings/device during
// initial hydration). Entries expire from coalescing after COALESCE_WINDOW_MS
// so a hung request from an unmounted view never traps later readers, are
// cleared in `.finally()` so sequential reads are never cached, and are cleared
// on any mutating request so a post-write GET never joins a pre-write request.
const COALESCE_WINDOW_MS = 100;
interface InflightPlainGet {
  promise: Promise<unknown>;
  startedAt: number;
  fetchRef: typeof fetch;
}
const inflightPlainGets = new Map<string, InflightPlainGet>();

export async function api<T>(path: string, init?: ApiInit): Promise<T> {
  const { timeoutMs, ifNoneMatch, pageRead, ...rest } = init || {};
  if (!isPageRead(rest.method, pageRead)) {
    inflightPlainGets.clear();
  }
  const controller = timeoutMs ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  // FE-P1-8: never drop a caller-supplied AbortSignal when `timeoutMs` is set.
  let onCallerAbort: (() => void) | null = null;
  let signal: AbortSignal | undefined = rest.signal ?? undefined;
  if (controller) {
    if (rest.signal) {
      if (typeof AbortSignal !== "undefined" && typeof AbortSignal.any === "function") {
        signal = AbortSignal.any([rest.signal, controller.signal]);
      } else {
        if (rest.signal.aborted) {
          controller.abort();
        } else {
          onCallerAbort = () => controller.abort();
          rest.signal.addEventListener("abort", onCallerAbort, { once: true });
        }
        signal = controller.signal;
      }
    } else {
      signal = controller.signal;
    }
  }
  let res: Response;
  try {
    // v1.230.0 (FP1): NO `cache: "no-store"` here. It made Chromium bypass its
    // CORS preflight cache, so every GET cost an OPTIONS round-trip although the
    // daemon answers `access-control-max-age: 600` (measured in Edge: 10 GET ->
    // 10 OPTIONS with it, 1 without). Freshness is the DAEMON's job now: its
    // NoStoreMiddleware puts `Cache-Control: no-store` on every response, which
    // is what keeps session JSON (client file names) out of the Electron disk
    // cache. Do not put the client-side option back to "be safe" — both sides
    // were measured, and only the server header is load-bearing.
    res = await fetch(`${API_BASE}${path}`, {
      ...rest,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders(),
        ...(ifNoneMatch ? { "If-None-Match": ifNoneMatch } : {}),
        ...(rest.headers || {}),
      },
      ...(signal ? { signal } : {}),
    });
  } catch {
    // v1.230.0 (FP5): the CALLER's own abort (the command palette supersedes a
    // search on every keystroke) is not an outage. Reporting it as "daemon
    // offline" + the network signal restarted DaemonProvider's poll loop per
    // keystroke. A distinct, quiet rejection instead.
    if (rest.signal?.aborted) throw new ApiError("cancelled", 0, true);
    // Network error or (opt-in) timeout => daemon offline / not responding.
    // The /health poll is DaemonProvider's own probe: it judges misses itself
    // (FP4, two in a row), so its timeout must not restart that loop from here.
    if (path !== "/health") signalNetworkError();
    throw new ApiError(OFFLINE_WORDS, 0);
  } finally {
    if (timer) clearTimeout(timer);
    if (onCallerAbort && rest.signal) {
      rest.signal.removeEventListener("abort", onCallerAbort);
    }
  }
  // v1.230.0 (FP3): the daemon confirmed the caller's copy is current. Reachable
  // and authorised, so the data signals clear like any 2xx; no body to parse.
  if (res.status === 304 && ifNoneMatch) {
    if (path !== "/health") {
      signalAuth(false);
      signalError(false);
    }
    return NOT_MODIFIED as unknown as T;
  }
  if (!res.ok) {
    // Next leaps 11-a: on a paired phone a 401/403 is the door's own answer
    // (signed out, or "Open this on your PC"), never a wrong token.
    const phone = onPhoneDoor();
    if (!phone && (res.status === 401 || res.status === 403)) signalAuth(true);
    else if (res.status >= 500 && isPageRead(rest.method, pageRead)) signalError(true);
    // A SERVER error on a page READ surfaces globally ("Part of this page didn't
    // load"). v1.455.0 (Wave F, item 8): never for a PRESS (POST/PUT/PATCH/
    // DELETE) — the press says its own sentence where it was pressed, and the
    // banner's "It will try again in a moment" is untrue for a button.
    // (a 4xx like 404/400/422 is a normal per-request condition the page handles —
    //  never flash a global banner for it)
    let detail = `${res.status} ${res.statusText}`;
    let parsed: unknown;
    let hadDetail = false;
    try {
      const body = await res.json();
      parsed = body;
      if (body?.detail) {
        detail = flattenDetail(body.detail);
        hadDetail = true;
      }
    } catch {
      /* ignore */
    }
    if (phone) {
      phoneSignedOut(res.status, parsed);
      if ((parsed as { code?: unknown } | null | undefined)?.code === "phone_refused" && !hadDetail) {
        detail = PHONE_REFUSED_WORDS;
        hadDetail = true;
      }
    }
    const words = pressWords(res.status, detail, hadDetail);
    if (words.technical !== undefined) rememberServerProblem(words.technical);
    throw new ApiError(words.message, res.status, false, parsed, words.technical);
  }
  // A successful DATA response clears the error signals. Skip /health for BOTH: it
  // is auth-exempt (a bad token still 200s) AND it polls every 5s, so clearing on it
  // would race a real persistent data 500 away (self-clear + flicker).
  if (path !== "/health") {
    signalAuth(false);
    signalError(false);
  }
  if (res.status === 204) return undefined as T;
  const data = (await res.json()) as T;
  // The tag travels with the payload (lib/etag.ts) so a hook can send it back.
  rememberEtag(data, typeof res.headers?.get === "function" ? res.headers.get("etag") : null);
  return data;
}

export const get = <T>(
  path: string,
  opts?: { timeoutMs?: number; ifNoneMatch?: string; signal?: AbortSignal },
): Promise<T> => {
  if (!opts?.ifNoneMatch && !opts?.timeoutMs && !opts?.signal && path !== "/health" && !isFreshGet(path)) {
    const now = Date.now();
    const existing = inflightPlainGets.get(path);
    if (
      existing &&
      existing.fetchRef === globalThis.fetch &&
      now - existing.startedAt >= 0 &&
      now - existing.startedAt < COALESCE_WINDOW_MS
    ) {
      return existing.promise as Promise<T>;
    }
    const entry: InflightPlainGet = {
      promise: undefined as unknown as Promise<unknown>,
      startedAt: now,
      fetchRef: globalThis.fetch,
    };
    const p = api<T>(path, opts).finally(() => {
      if (inflightPlainGets.get(path) === entry) inflightPlainGets.delete(path);
    });
    entry.promise = p;
    inflightPlainGets.set(path, entry);
    return p;
  }
  return api<T>(path, opts);
};

export const post = <T>(
  path: string,
  body?: unknown,
  opts?: { timeoutMs?: number; signal?: AbortSignal; pageRead?: boolean },
) =>
  api<T>(path, {
    method: "POST",
    body: body ? JSON.stringify(body) : undefined,
    ...opts,
  });

export const patch = <T>(path: string, body?: unknown) =>
  api<T>(path, { method: "PATCH", body: body ? JSON.stringify(body) : undefined });

export const del = <T>(path: string) => api<T>(path, { method: "DELETE" });
