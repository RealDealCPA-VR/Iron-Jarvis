// The one WebSocket to the Iron Jarvis daemon, and the pairing state machine
// that runs over it.
//
// There is exactly one socket per browser (D08). It carries the pairing token as
// a QUERY PARAMETER because the daemon reads `?token=` and never a header — a
// browser cannot set headers on a WebSocket handshake at all, which is why the
// daemon's verifier was written that way. An unpaired add-on connects with
// `?pairing=1` instead and is held in a RESTRICTED state where the only frame it
// may send is `browser.pairing_ack`; anything else closes the socket with 1008.
//
// Four silent failures this file is shaped around:
//
//   * A token that outlives its grant. `POST /browser/forget` deletes the daemon's
//     hash, so a stored token then earns 1008 forever while the add-on believes it
//     is paired and the card sits on "Waiting to pair". So a 1008 on a
//     token-bearing connect DROPS the stored token and the next attempt pairs
//     afresh. Without that the only cure is reinstalling the add-on.
//   * A reconnect storm. A daemon that is not running refuses instantly, so a
//     fixed-interval retry is a busy loop inside a service worker. Backoff is
//     exponential with jitter and is reset only by a frame that proves the daemon
//     accepted us, never by the socket merely opening.
//   * A replaced connection that fights back. After `browser.connection_replaced`
//     another browser is authoritative; reconnecting immediately would take the
//     session straight back and the two would alternate forever. So replacement
//     parks the backoff at its ceiling.
//   * A frame too large to parse. The daemon refuses anything over
//     MAX_FRAME_BYTES rather than JSON-decoding it on its event loop, so this side
//     refuses to SEND one and says which method produced it. A response silently
//     dropped by the daemon reads to the model as a timeout on a call that worked.
//
// MV3 lifetime, and what holds it (v1.268.0). A service worker is torn down
// after ~30 s with no events, and its socket dies with it — the user's report was
// "it randomly disconnected and reconnected": the worker slept, the next tab
// switch woke it, and it paired back in. WebSocket traffic inside that window
// resets the idle timer (Chrome 116+), and the DAEMON supplies it: `browser.ping`
// every KEEPALIVE_S on a paired socket, answered here with `browser.pong`. A
// timer in this worker could not do the job (it dies with the worker), and the
// `alarms` permission stays out of the manifest (D26). A bridge that is silent
// for longer than that is a daemon that is gone, and the reconnect below is the
// right answer to that.

import {
  FRAME_COMMAND,
  FRAME_CONNECTION_REPLACED,
  FRAME_DIRECTIVE,
  FRAME_EVENT,
  FRAME_HELLO,
  FRAME_PAIRED,
  FRAME_PAIRING_ACK,
  FRAME_PAIRING_REQUIRED,
  FRAME_PANEL,
  FRAME_PANEL_EVENT,
  FRAME_PING,
  FRAME_PONG,
  FRAME_READY,
  FRAME_RESPONSE,
  KEEPALIVE_S,
  MAX_FRAME_BYTES,
  type CommandFrame,
  type DirectiveFrame,
  type ResponseFrame,
} from "../protocol";
import { browserError } from "./errors";
import type { Dispatcher } from "./dispatch";
import { currentBrowser } from "./browser-identity";

/** The daemon's loopback address. Not configurable at RUN time: the bridge is
 *  local-only. A developer BUILD may substitute another loopback port through
 *  esbuild's `define` (`IJ_ADDON_DAEMON_WS`), and the build script refuses
 *  anything that is not `ws://127.0.0.1:<port>/browser/ws` — so a verification
 *  build can dial an isolated daemon without ever being able to dial the
 *  network. The production bundle sets nothing and gets the address below. */
// Injected by esbuild's `define` in esbuild.config.mjs — the add-on's only build
// path — which supplies "ws://127.0.0.1:8787/browser/ws" unless a loopback dev
// override is set. Read directly (no in-source fallback) so a bundle carries
// exactly ONE daemon address: its own.
declare const __IJ_DAEMON_WS__: string;
export const DAEMON_WS_URL: string = __IJ_DAEMON_WS__;

/** `chrome.storage.local` keys. Namespaced so a future key cannot collide. */
export const STORAGE_TOKEN_KEY = "ij.browser.pairing_token";
/** v1.266.0: the browser-session id, in `chrome.storage.session` (lives as long as the browser). */
export const STORAGE_SESSION_KEY = "ij.browser.session";
export const STORAGE_SUSPENDED_KEY = "ij.browser.suspended";

/** Reconnect backoff, in milliseconds. Bounded at both ends. */
export const BACKOFF_MIN_MS = 1_000;
export const BACKOFF_MAX_MS = 30_000;
export const BACKOFF_FACTOR = 2;

/** P1-7: close a paired socket if no frame/ping arrives within 2.5x KEEPALIVE_S. */
export const STALENESS_FACTOR = 2.5;
export const STALENESS_DEADLINE_MS = Math.round(KEEPALIVE_S * STALENESS_FACTOR * 1_000);
export const CLOSE_KEEPALIVE_TIMEOUT = 4000;

/** The close code the daemon uses for every refusal (bad token, bad origin). */
export const CLOSE_POLICY_VIOLATION = 1008;

/** What the popup renders. Every field is observed, none is inferred. */
export type BridgeState = "offline" | "pairing" | "connected" | "replaced" | "suspended";

/** Every state a bridge can be in, so a new one cannot be left unhandled. */
export const BRIDGE_STATES = ["offline", "pairing", "connected", "replaced", "suspended"] as const;

/**
 * What the popup's one button will DO in a given state.
 *
 * The label and the action are read off THIS function by both sides — the popup
 * for the word, the service worker for the effect — because a per-branch label
 * written beside a per-branch handler is how a button ends up saying "Disconnect"
 * over a socket that is already down (and then PERSISTING a suspend flag the user
 * never asked for, which nothing else in the product explains). One mapping, so
 * the word and the effect cannot disagree.
 *
 * `"none"` is a real answer, not a gap: it renders no button at all. Until
 * v1.264.0 the offline state answered it ("the bridge is already retrying"); it
 * now offers Connect, because a press that resets the backoff IS something to do.
 */
export type ToggleAction = "connect" | "disconnect" | "none";

export function toggleAction(state: BridgeState): ToggleAction {
  switch (state) {
    case "connected":
    case "pairing":
      return "disconnect";
    case "suspended":
    case "replaced":
      // A suspended browser MUST always offer the way back: the flag is persisted
      // across worker eviction, so a state with no Connect button is a browser the
      // user cannot revive from the only add-on surface there is.
      return "connect";
    case "offline":
      // v1.264.0: offline offers Connect too. The bridge retries on its own, but
      // its backoff reaches 30 s — and the moment a user reads "did not answer"
      // is the moment they have just started the app. A press resets the backoff
      // and tries NOW (`resume` is exactly that), instead of leaving them to wait
      // for a timer they cannot see.
      return "connect";
    default:
      return "none";
  }
}

/** The word on the button for each action. `""` means: render no button. */
export const TOGGLE_LABELS: Record<ToggleAction, string> = {
  connect: "Connect",
  disconnect: "Disconnect",
  none: "",
};

export interface BridgeStatus {
  state: BridgeState;
  paired: boolean;
  hostPermission: boolean;
  /** P1-7: false when daemon sent `browser.ready {active: false}` (Browser access off). */
  active: boolean;
  /** Browser access mode, only if the daemon has told us. `""` means unknown. */
  access: string;
  /** The last refusal or socket error, in the daemon's own words where there is one. */
  lastError: string;
  pendingCommands: number;
}

export interface BridgeSocketOptions {
  dispatcher: Dispatcher;
  /** Read live, never cached: the user may grant site access at any moment. */
  hostPermission: () => Promise<boolean>;
  /** Handle one `browser.directive`. Resolves to the result the daemon gets back. */
  onDirective: (action: string, params: Record<string, unknown>) => Promise<Record<string, unknown>>;
  extensionId: string;
  extensionVersion: string;
  /** Optional override for keepalive staleness deadline in ms (default: 2.5x KEEPALIVE_S). */
  stalenessMs?: number;
  /** Called whenever the status the side panel shows changes. */
  onStatusChange?: (status: BridgeStatus) => void;
  /**
   * Hand one `browser.panel_event` to whoever is showing the side panel.
   *
   * Optional because the socket must work with nothing listening: the panel is a
   * page the user can close at any moment, and a bridge that depended on it would
   * be a bridge that stops carrying tool calls when a window is shut.
   */
  onPanelEvent?: (event: string, payload: Record<string, unknown>) => void;
}

export class BridgeSocket {
  private readonly opts: BridgeSocketOptions;
  private ws: WebSocket | null = null;
  /** C5-C2: monotonic per-socket generation so Dispatcher.inFlight scopes req_1 per connection. */
  private socketGen = 0;
  private readonly socketGens = new WeakMap<WebSocket, number>();
  private token = "";
  /** v1.266.0: minted once per BROWSER session; rides `browser.hello` so the daemon
   *  can end per-tab approval grants when the browser (and its tab ids) restarts. */
  private browserSession = "";
  private suspended = false;
  private state: BridgeState = "offline";
  private active = true;
  private access = "";
  private lastError = "";
  private hostPermission = false;
  private backoffMs = BACKOFF_MIN_MS;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private stalenessTimer: ReturnType<typeof setTimeout> | null = null;
  private pairingRequestId = "";
  /** C7-C8: single-flight initialization promise + lifecycle generation counter. */
  private initPromise: Promise<void> | null = null;
  private initialized = false;
  private startPromise: Promise<void> | null = null;
  private lifecycleGen = 0;

  constructor(opts: BridgeSocketOptions) {
    this.opts = opts;
  }

  status(): BridgeStatus {
    return {
      state: this.suspended ? "suspended" : this.state,
      paired: Boolean(this.token),
      hostPermission: this.hostPermission,
      active: this.active,
      access: this.access,
      lastError: this.lastError,
      pendingCommands: this.opts.dispatcher.pending,
    };
  }

  /** The pairing request id the daemon minted, or `""`. Read by the popup copy. */
  get pendingPairingId(): string {
    return this.pairingRequestId;
  }

  /**
   * Load the stored token and the suspend flag, then connect unless suspended.
   *
   * Reading storage before the first connect matters: connecting with `?pairing=1`
   * while a valid token sits in storage would ask the user to pair a browser that
   * is already paired, and the daemon would mint a second credential for it.
   */
  private ensureInit(): Promise<void> {
    if (this.initialized) {
      return Promise.resolve();
    }
    if (this.initPromise !== null) {
      return this.initPromise;
    }
    const genAtStart = this.lifecycleGen;
    const run = (async () => {
      const stored = await chrome.storage.local.get([STORAGE_TOKEN_KEY, STORAGE_SUSPENDED_KEY]);
      const token = stored[STORAGE_TOKEN_KEY];
      if (typeof token === "string" && !this.token) {
        this.token = token;
      }
      // Only adopt persisted suspend state if neither suspend() nor resume()
      // explicitly changed lifecycle intent while storage was loading.
      if (genAtStart === this.lifecycleGen) {
        this.suspended = stored[STORAGE_SUSPENDED_KEY] === true;
      }
      const hostPermission = await this.opts.hostPermission();
      this.hostPermission = hostPermission;
      const browserSession = await browserSessionId();
      if (!this.browserSession) {
        this.browserSession = browserSession;
      }
      this.initialized = true;
      // Publish loaded metadata (paired, hostPermission) so cached status in
      // background/index.ts never stays stuck on pre-init defaults if suspend()
      // interrupted initial boot.
      this.emitStatus();
    })().finally(() => {
      if (this.initPromise === run) {
        this.initPromise = null;
      }
    });
    this.initPromise = run;
    return run;
  }

  start(): Promise<void> {
    if (this.initialized) {
      return Promise.resolve();
    }
    if (this.startPromise !== null) {
      return this.startPromise;
    }
    const gen = this.lifecycleGen;
    const run = (async () => {
      await this.ensureInit();
      if (gen !== this.lifecycleGen) {
        return;
      }
      if (this.suspended) {
        this.setState("suspended");
        return;
      }
      this.connect();
    })().finally(() => {
      if (this.startPromise === run) {
        this.startPromise = null;
      }
    });
    this.startPromise = run;
    return run;
  }

  /** Open the socket now, cancelling any pending retry. Safe to call when open. */
  connect(): void {
    if (this.suspended) {
      this.setState("suspended");
      return;
    }
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    const live = this.ws;
    if (live && (live.readyState === WebSocket.OPEN || live.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const url = this.token
      ? `${DAEMON_WS_URL}?token=${encodeURIComponent(this.token)}`
      : `${DAEMON_WS_URL}?pairing=1`;
    let ws: WebSocket;
    try {
      ws = new WebSocket(url);
    } catch (err) {
      // `new WebSocket` throws synchronously when the runtime refuses the URL.
      // Retrying is still right, but the reason must be recorded or the popup
      // shows a bare "Not connected" with nothing behind it.
      this.lastError = err instanceof Error ? err.message : String(err);
      this.setState("offline");
      this.scheduleRetry();
      return;
    }
    this.ws = ws;
    this.socketGens.set(ws, ++this.socketGen);
    ws.addEventListener("open", () => {
      void this.onOpen(ws);
    });
    ws.addEventListener("message", (event: MessageEvent) => {
      void this.onMessage(ws, event);
    });
    ws.addEventListener("close", (event: CloseEvent) => {
      this.onClose(ws, event);
    });
    ws.addEventListener("error", () => {
      // C3-C6: ignore stale socket errors so a dying prior socket cannot
      // overwrite the live socket's lastError.
      if (ws !== this.ws) {
        return;
      }
      // The `error` event carries no detail by design (it would leak cross-origin
      // information), so the only honest words are that the socket failed.
      // `close` follows and drives the retry; this handler exists so the popup
      // has something true to show meanwhile.
      // v1.264.0: in words that say what to DO. The old "could not reach Iron
      // Jarvis on 127.0.0.1:8787" read as a broken add-on; the usual cause is
      // the app not running yet (it restarts during an update).
      this.lastError =
        this.lastError ||
        "Iron Jarvis did not answer at 127.0.0.1:8787. Make sure the Iron Jarvis app is " +
          "running on this PC (it restarts during an update), then press Connect.";
    });
  }

  /**
   * Stop reconnecting and close the live socket, remembering the choice.
   *
   * The flag is PERSISTED because a service worker is torn down when idle: a
   * suspend held only in memory would silently undo itself the next time Chrome
   * unloaded the worker, and the user would find the bridge connected again with
   * no action of their own.
   */
  async suspend(): Promise<void> {
    const gen = ++this.lifecycleGen;
    this.suspended = true;
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    this.clearStalenessTimer();
    this.closeSocket();
    this.setState("suspended");
    await chrome.storage.local.set({ [STORAGE_SUSPENDED_KEY]: true });
    if (gen !== this.lifecycleGen) {
      return;
    }
  }

  /** Clear the suspend flag and connect. The exact inverse of `suspend`. */
  async resume(): Promise<void> {
    const gen = ++this.lifecycleGen;
    this.suspended = false;
    await chrome.storage.local.set({ [STORAGE_SUSPENDED_KEY]: false });
    if (gen !== this.lifecycleGen) {
      return;
    }
    await this.ensureInit();
    if (gen !== this.lifecycleGen || this.suspended) {
      return;
    }
    this.backoffMs = BACKOFF_MIN_MS;
    this.lastError = "";
    this.connect();
  }

  /**
   * Re-send `browser.hello` so the daemon learns the current host-permission state.
   *
   * Called when the user grants or revokes site access. Without it the daemon's
   * card would keep showing "no site access" until something else happened to
   * send a frame, and the user who just pressed the button would conclude it
   * failed and press it again.
   */
  async announce(): Promise<void> {
    this.hostPermission = await this.opts.hostPermission();
    this.emitStatus();
    if (!this.token) {
      return;
    }
    this.sendHello();
  }

  /**
   * Send one `browser.panel` action. Returns whether it actually left.
   *
   * The boolean is the whole point. `emitEvent` may drop a frame in silence because
   * a browser event nobody heard costs nothing, but a panel action dropped in
   * silence is a user watching a question they typed go nowhere — so the caller is
   * told, and the panel says so in its own transcript.
   */
  sendPanel(action: string, params: Record<string, unknown>): boolean {
    if (!this.isOpen() || !this.token) {
      return false;
    }
    this.send({ type: FRAME_PANEL, action, params });
    return true;
  }

  /** Emit one `browser.event`. A no-op unless the socket is paired and open. */
  emitEvent(eventId: string, event: string, payload: Record<string, unknown>): void {
    if (!this.isOpen() || !this.token) {
      return;
    }
    this.send({ id: eventId, type: FRAME_EVENT, event, payload });
  }

  // --- socket lifecycle -------------------------------------------------

  private async onOpen(ws: WebSocket): Promise<void> {
    if (ws !== this.ws) {
      return;
    }
    this.lastError = "";
    this.active = true;
    this.hostPermission = await this.opts.hostPermission();
    // C6-C9: bail if this socket was replaced or closed while hostPermission()
    // was resolving — otherwise we would emit a stray browser.hello and clobber
    // "replaced" with "connected" (causing onClose() to drop into "offline").
    if (ws !== this.ws || this.state === "replaced" || ws.readyState !== WebSocket.OPEN) {
      return;
    }
    if (this.token) {
      // A paired socket greets first. An UNPAIRED socket must not: it is
      // RESTRICTED, and `browser.hello` is not `browser.pairing_ack`, so greeting
      // would close the very socket that is waiting to be paired with 1008.
      this.sendHello();
      this.resetStalenessTimer(ws);
      this.setState("connected");
      return;
    }
    this.setState("pairing");
  }

  private onClose(ws: WebSocket, event: CloseEvent): void {
    // C3-C6: guard against stale socket close events clobbering a newer live
    // socket or wiping a freshly paired token on a stale 1008 close.
    if (ws !== this.ws) {
      return;
    }
    this.clearStalenessTimer();
    this.ws = null;
    this.active = true;
    this.pairingRequestId = "";
    if (event.code === CLOSE_POLICY_VIOLATION && this.token) {
      // The daemon refused this credential — Forget was pressed, the pairing was
      // revoked, or the stored hash is gone. Keeping the token would earn the same
      // 1008 forever, so drop it and let the next attempt pair afresh.
      this.lastError = "Iron Jarvis refused this browser's pairing; pairing again.";
      void this.forgetToken();
    } else if (event.code === CLOSE_POLICY_VIOLATION) {
      this.lastError = event.reason || "Iron Jarvis refused the connection.";
    }
    if (this.suspended) {
      this.setState("suspended");
      return;
    }
    if (this.state !== "replaced") {
      this.setState("offline");
    }
    this.scheduleRetry();
  }

  private scheduleRetry(): void {
    if (this.suspended || this.retryTimer !== null) {
      return;
    }
    // Jitter, so many browsers restarting together do not arrive in lockstep.
    const base = Math.min(BACKOFF_MAX_MS, this.backoffMs);
    const delay = base + Math.floor(Math.random() * (base / 4));
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.connect();
    }, delay);
    this.backoffMs = Math.min(BACKOFF_MAX_MS, this.backoffMs * BACKOFF_FACTOR);
  }

  private closeSocket(): void {
    this.clearStalenessTimer();
    const ws = this.ws;
    this.ws = null;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      ws.close(1000, "closed by the user");
    }
  }

  private clearStalenessTimer(): void {
    if (this.stalenessTimer !== null) {
      clearTimeout(this.stalenessTimer);
      this.stalenessTimer = null;
    }
  }

  private resetStalenessTimer(ws: WebSocket | null = this.ws): void {
    this.clearStalenessTimer();
    if (!this.token || !ws || ws !== this.ws || ws.readyState !== WebSocket.OPEN) {
      return;
    }
    const deadlineMs =
      typeof this.opts.stalenessMs === "number" && this.opts.stalenessMs > 0
        ? this.opts.stalenessMs
        : STALENESS_DEADLINE_MS;
    this.stalenessTimer = setTimeout(() => {
      this.stalenessTimer = null;
      if (ws !== this.ws) {
        return;
      }
      this.lastError = "Connection to Iron Jarvis went silent; reconnecting.";
      this.emitStatus();
      try {
        ws.close(CLOSE_KEEPALIVE_TIMEOUT, "keepalive timeout");
      } catch {
        // Already closed; onClose drives reconnect.
      }
    }, deadlineMs);
  }

  private async forgetToken(): Promise<void> {
    this.token = "";
    await chrome.storage.local.remove(STORAGE_TOKEN_KEY);
    this.emitStatus();
  }

  // --- frames ------------------------------------------------------------

  private async onMessage(ws: WebSocket, event: MessageEvent): Promise<void> {
    if (ws !== this.ws) {
      return;
    }
    if (this.token) {
      this.resetStalenessTimer(ws);
    }
    const raw = typeof event.data === "string" ? event.data : "";
    if (!raw) {
      return;
    }
    let frame: Record<string, unknown>;
    try {
      frame = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      this.lastError = "Iron Jarvis sent a frame this add-on could not read.";
      this.emitStatus();
      return;
    }
    const kind = String(frame["type"] ?? "");
    switch (kind) {
      case FRAME_PAIRING_REQUIRED:
        this.onPairingRequired(String(frame["request_id"] ?? ""));
        return;
      case FRAME_PAIRED:
        await this.onPaired(ws, String(frame["token"] ?? ""));
        return;
      case FRAME_READY:
        this.onReady(frame);
        return;
      case FRAME_CONNECTION_REPLACED:
        this.onConnectionReplaced(frame);
        return;
      case FRAME_COMMAND:
        // Deliberately not awaited: concurrent in-flight commands are required, so
        // a slow read must not hold the read loop and delay the next command.
        void this.answerCommand(ws, frame as unknown as CommandFrame);
        return;
      case FRAME_DIRECTIVE:
        void this.answerDirective(ws, frame as unknown as DirectiveFrame);
        return;
      case FRAME_PING:
        // THE HEARTBEAT (v1.268.0). Answered at once, so both directions carry
        // traffic inside Chromium's 30 s idle window and this worker stays up.
        this.send(pongFor(frame));
        return;
      case FRAME_PANEL_EVENT:
        // Handed straight on, unread. The socket does not know what a turn is and
        // must not learn: this is the one frame whose meaning lives in a page.
        this.opts.onPanelEvent?.(
          String(frame["event"] ?? ""),
          (frame["payload"] ?? {}) as Record<string, unknown>,
        );
        return;
      default:
        // An unknown frame type is the daemon running ahead of this add-on.
        // Record it and carry on: closing the socket would break a bridge that
        // otherwise works.
        this.lastError = `Iron Jarvis sent an unsupported frame (${kind || "no type"}).`;
        this.emitStatus();
        return;
    }
  }

  private onPairingRequired(requestId: string): void {
    this.pairingRequestId = requestId;
    this.setState("pairing");
    // The one frame a restricted socket may send. Sent immediately, because the
    // daemon's five-minute pairing deadline is already running.
    this.send({ type: FRAME_PAIRING_ACK, request_id: requestId });
  }

  private async onPaired(ws: WebSocket, token: string): Promise<void> {
    if (!token) {
      this.lastError = "Iron Jarvis sent an empty pairing token.";
      this.emitStatus();
      return;
    }
    // The plaintext arrives exactly once, ever. Storing it before anything else
    // can throw is deliberate: losing it means the user must press Forget in Iron
    // Jarvis and pair again, and nothing in the add-on can recover it.
    this.token = token;
    await chrome.storage.local.set({ [STORAGE_TOKEN_KEY]: token });
    if (ws !== this.ws) {
      return;
    }
    this.backoffMs = BACKOFF_MIN_MS;
    this.lastError = "";
    this.resetStalenessTimer(ws);
    this.setState("connected");
    // The socket has just left RESTRICTED state, so this is the first moment a
    // greeting is legal — and the daemon holds no version or host-permission
    // state for this connection until one arrives.
    this.sendHello();
  }

  private onReady(frame: Record<string, unknown>): void {
    this.backoffMs = BACKOFF_MIN_MS;
    this.lastError = "";
    // P1-7 / C2-26 / C3-C5: honor `active: false` when Browser access is switched
    // off in Iron Jarvis so the side panel shows neutral "Browser access is off"
    // instead of green "Connected", and when promoted `false -> true` re-send
    // `browser.hello` (which the daemon discarded while waiting) so metadata and
    // host_permission are restored.
    const wasInactive = !this.active;
    this.active = frame["active"] !== false;
    const access = frame["access"];
    if (typeof access === "string") {
      // Only if the daemon actually said so. Inventing a mode here would put a
      // confident "Interactive" in the popup while the daemon refused every
      // acting call — the exact shape of dishonesty this product forbids.
      this.access = access;
    } else if (!this.active) {
      this.access = "off";
    } else if (this.access === "off") {
      this.access = "";
    }
    this.setState("connected");
    if (wasInactive && this.active && this.token) {
      void this.announce();
    }
  }

  private onConnectionReplaced(frame: Record<string, unknown>): void {
    const error = frame["error"] as { message?: string } | undefined;
    this.lastError = error?.message || "Another browser connected and replaced this one.";
    // Park the backoff at its ceiling: the other browser is authoritative now, and
    // an immediate reconnect would take the session straight back off it.
    this.backoffMs = BACKOFF_MAX_MS;
    this.setState("replaced");
  }

  private async answerCommand(ws: WebSocket, frame: CommandFrame): Promise<void> {
    const scope = this.socketGens.get(ws) ?? 0;
    const response = await this.opts.dispatcher.dispatch(frame, {
      scope,
      isCurrent: () => ws === this.ws,
    });
    // C4-4C-4: never send an in-flight command's response onto a newer socket
    // after reconnect (daemon restart resets request IDs to req_1).
    if (ws !== this.ws) {
      return;
    }
    this.sendResponse(ws, response, String(frame.method ?? ""));
  }

  private async answerDirective(ws: WebSocket, frame: DirectiveFrame): Promise<void> {
    const id = String(frame.id ?? "");
    const action = String(frame.action ?? "");
    try {
      const result = await this.opts.onDirective(action, { ...(frame.params ?? {}) });
      if (ws !== this.ws) {
        return;
      }
      this.sendResponse(ws, { id, type: FRAME_RESPONSE, success: true, result }, action);
    } catch (err) {
      if (ws !== this.ws) {
        return;
      }
      const detail = err instanceof Error ? err.message : String(err);
      this.sendResponse(
        ws,
        { id, type: FRAME_RESPONSE, success: false, error: browserError("EXTENSION_ERROR", { detail }) },
        action,
      );
    }
  }

  private sendResponse(ws: WebSocket, response: ResponseFrame, label: string): void {
    if (ws !== this.ws) {
      return;
    }
    const body = JSON.stringify(response);
    const size = byteLength(body);
    if (size > MAX_FRAME_BYTES) {
      // The daemon refuses an oversized frame BEFORE json.loads, so sending this
      // would be answered with nothing at all and the model would read a timeout
      // on a call that actually succeeded. Refusing here names the method and the
      // size, which is a fact the model can act on by asking for less.
      this.sendRaw(
        JSON.stringify({
          id: response.id,
          type: FRAME_RESPONSE,
          success: false,
          error: browserError("EXTENSION_ERROR", {
            detail: `${label || "the result"} produced ${size} bytes, over the ${MAX_FRAME_BYTES}-byte frame limit`,
          }),
        }),
      );
      return;
    }
    this.sendRaw(body);
  }

  private sendHello(): void {
    // v1.259.0: say which browser this is, when it can be said. The daemon's
    // card renders it ("Microsoft Edge 153"); an absent key reads as unknown.
    const browser = currentBrowser();
    this.send({
      type: FRAME_HELLO,
      extension_id: this.opts.extensionId,
      extension_version: this.opts.extensionVersion,
      host_permission: this.hostPermission,
      ...(browser ? { browser } : {}),
      // v1.266.0: which browser SESSION — tab ids are only meaningful within one.
      ...(this.browserSession ? { browser_session: this.browserSession } : {}),
    });
  }

  private send(frame: Record<string, unknown>): void {
    this.sendRaw(JSON.stringify(frame));
  }

  private sendRaw(body: string): void {
    if (!this.isOpen()) {
      return;
    }
    this.ws?.send(body);
  }

  private isOpen(): boolean {
    return this.ws !== null && this.ws.readyState === WebSocket.OPEN;
  }

  private setState(state: BridgeState): void {
    this.state = state;
    this.emitStatus();
  }

  private emitStatus(): void {
    this.opts.onStatusChange?.(this.status());
  }
}

/** The `browser.pong` for one `browser.ping`, echoing its `t` (v1.268.0). Pure, so it is pinned under node. */
export function pongFor(frame: Record<string, unknown>): { type: string; t: number } {
  const t = typeof frame["t"] === "number" ? (frame["t"] as number) : Date.now();
  return { type: FRAME_PONG, t };
}

/** UTF-8 byte length, which is what the daemon's cap counts. */
function byteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

/**
 * The id of THIS browser session (v1.266.0).
 *
 * `chrome.storage.session` is the primitive with exactly the right lifetime: it
 * survives service-worker restarts (the worker is torn down after ~30 s idle and
 * the socket reconnects — the tabs did NOT close, so a per-tab grant must not end
 * there) and is cleared when the browser exits (tab ids restart, so every grant
 * must). Where the area is missing, a fresh id per worker start is the safe
 * fallback: it only ever ends a grant sooner, never keeps one past its tab.
 */
async function browserSessionId(): Promise<string> {
  try {
    const area = chrome.storage.session;
    if (area) {
      const stored = await area.get(STORAGE_SESSION_KEY);
      const have = stored[STORAGE_SESSION_KEY];
      if (typeof have === "string" && have) {
        return have;
      }
      const fresh = crypto.randomUUID();
      await area.set({ [STORAGE_SESSION_KEY]: fresh });
      return fresh;
    }
  } catch {
    // Fall through to a per-worker id.
  }
  return crypto.randomUUID();
}
