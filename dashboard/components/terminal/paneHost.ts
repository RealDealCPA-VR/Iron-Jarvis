// Build's terminals OUTLIVE the Build page (v1.243.0).
//
// THE REPORT: "when I'm working in Build and switch module and go back, the
// terminals sometimes disconnect or show a strange string of characters, and
// it takes a while to come back to what I was working on. It looks and works
// great as long as I don't leave."
//
// THE MECHANISM. Every TerminalPane owned its xterm AND its WebSocket inside a
// mount effect, so leaving the page — or flipping Rail ⇄ Canvas, which swaps
// the element the pane is rendered in — DISPOSED both. Coming back rebuilt
// each terminal from nothing: a fresh socket, a full scrollback replay (up to
// 256 KB of raw TUI bytes, re-parsed), and the daemon's repaint wiggle, which
// makes a running Claude/Codex redraw its whole screen. Three defects rode
// that rebuild:
//  1. THE STRANGE STRING. A replay re-parses every QUERY the programs in the
//     pane ever sent (a live pane's saved scrollback held Codex's OSC 10/11
//     colour queries and a DA1). xterm answers each one again, and the answer
//     is typed into whatever is running NOW. The old filter knew only CSI
//     answers ending c/n/R/t, for 800 ms by the clock — an OSC colour reply
//     (`ESC ] 11 ; rgb:0a0a/0c0c/1111 ESC \`), a DECRPM (`ESC [ ? 2026 ; 2 $ y`)
//     or a DCS reply went straight into the shell as typed text.
//  2. THE STALL. A pane with no socket had no reader, and a PTY nobody reads
//     fills its output pipe — so the Claude you left working STOPPED until
//     you came back. (The daemon half of this ship drains it now.)
//  3. THE WAIT. The rebuild itself: import, settle, connect, replay, redraw.
//
// THE FIX IS TO NOT REBUILD. A PaneHost is one pane's terminal and socket,
// held in a module-level registry the page's unmount does not touch. xterm is
// opened ONCE, into a wrapper element; a mounted pane ADOPTS the host (the
// wrapper moves into its holder) and an unmount PARKS it (the wrapper moves to
// an off-screen lot, the socket stays open, output keeps landing in the
// buffer). Coming back is a DOM move: no replay, no wiggle, no redraw, and the
// program never noticed anyone left. (VS Code keeps its terminals alive across
// panel moves the same way.)
//
// A REAL re-attach still happens — a reload, a daemon restart, a dropped link
// — and for that the replay is now DELIMITED: the daemon ends it with an empty
// frame, and every report xterm generates while parsing up to that frame is
// dropped, whatever its shape and however long the parse takes.

import type { Terminal } from "@xterm/xterm";
import type { FitAddon } from "@xterm/addon-fit";
import { wsUrl } from "@/lib/api";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import { terminalReconnectDelayMs } from "@/components/terminal/paneStatusCore";

export type ConnState = "connecting" | "open" | "reconnecting" | "closed";

/** WebSocket.OPEN, spelled out so a test's fake socket needs no real class. */
const WS_OPEN = 1;

/** The daemon's close for an attach that fell too far behind (8 MB queued):
 *  "try again later" (routes/terminals.py ATTACH_OVERFLOW). */
export const ATTACH_OVERFLOW = 1013;

function pageHidden(): boolean {
  return typeof document !== "undefined" && document.hidden === true;
}

/** A daemon too old to send the end-of-replay frame must not keep xterm's
 *  answers muted forever — a LIVE query would go unanswered. */
export const REPLAY_FALLBACK_MS = 5000;

// ---- flow control (v1.248.0) ------------------------------------------------
//
// THE FLOOD. A command that prints a lot (a 100 MB log, a test run's progress
// bars) reached the pane as fast as the daemon could read the PTY, and every
// frame went straight into `term.write`. xterm queues what it has not parsed
// yet, so the queue grew by megabytes, the parser ate the main thread in
// slices, and the whole page — typing included — lagged behind a stream
// nobody could read anyway. The host now counts the bytes it has handed xterm
// that xterm has not finished parsing, asks the daemon to HOLD the stream
// above FLOW_HIGH and to RESUME below FLOW_LOW (hysteresis, so it never
// flaps). The daemon keeps reading the PTY while held — a PTY nobody reads
// blocks the program in it — and buffers, bounded, on its side.

/** Ask the daemon to hold the stream when this many bytes are queued in xterm. */
export const FLOW_HIGH = 512 * 1024;
/** ...and to resume it once the queue has drained below this. */
export const FLOW_LOW = 128 * 1024;

/**
 * The first daemon that understands a `{"type":"flow"}` frame. An OLDER one
 * TYPES every text frame that is not a resize into the shell
 * (`routes/terminals.py`: `else: session.write(text)`), so sending it one
 * would put `{"type":"flow","paused":true}` on the user's command line. A host
 * sends flow frames only when the pane has confirmed the daemon is this
 * version or newer (`flowWanted`).
 */
export const FLOW_MIN_DAEMON = "1.248.0";

/** localStorage override: "off" never sends flow frames; "on" sends them
 *  whatever the daemon's version (diagnostics only). */
export const FLOW_PREF_KEY = "ij.build.flow";

function versionParts(v: string): number[] | null {
  const m = /^\s*v?(\d+)\.(\d+)\.(\d+)/.exec(v);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

/** Does a daemon reporting `version` understand flow frames? Unknown or
 *  unparsable is NO: the safe answer is the one that types nothing. */
export function daemonSupportsFlow(version: string | null | undefined): boolean {
  const have = versionParts(version ?? "");
  const need = versionParts(FLOW_MIN_DAEMON);
  if (!have || !need) return false;
  for (let i = 0; i < 3; i += 1) {
    if (have[i] !== need[i]) return have[i] > need[i];
  }
  return true;
}

function readPref(key: string): string | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** Should this window's panes send flow frames to a daemon reporting
 *  `version`? The override wins; otherwise the version decides. */
export function flowWanted(version: string | null | undefined): boolean {
  const pref = readPref(FLOW_PREF_KEY);
  if (pref === "off") return false;
  if (pref === "on") return true;
  return daemonSupportsFlow(version);
}

// ---- GPU rendering (v1.248.0) -----------------------------------------------
//
// xterm's default renderer draws with the DOM; its WebGL renderer draws the
// same cells from a glyph atlas on the GPU, so a busy TUI or a scrolling log
// costs a fraction of the main-thread time. Browsers cap LIVE WebGL contexts
// per page (~16 — past that the oldest is lost), so a host holds a context
// only while its terminal is on screen: loaded on adopt/unpark, disposed on
// park/release. A lost context (a driver reset, the cap) disposes the addon
// and xterm falls back to the DOM renderer on the SAME buffer and socket.

/** localStorage switch: "off" keeps every pane on the DOM renderer. */
export const WEBGL_PREF_KEY = "ij.build.webgl";

/** A host stops trying the GPU after this many lost contexts. */
export const GPU_MAX_LOSSES = 3;

/** Small LRU pool of live WebGL2 contexts kept warm across rail tab switches
 *  so clicking between active terminals never flashes through a context
 *  teardown/recreate while staying well under browser per-page WebGL limits. */
export const GPU_POOL_MAX = 4;

/** Maximum base64 payload accepted from OSC 52 clipboard write sequences. */
export const OSC52_MAX_B64_CHARS = 1024 * 1024;

const stdinEncoder = typeof TextEncoder !== "undefined" ? new TextEncoder() : null;
const osc52Decoder = typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8") : null;

/** Decode an OSC 52 payload (`<selection>;<base64>`) for clipboard WRITE only.
 *  Read queries (`?`), empty/invalid payloads, and oversize payloads return null. */
export function decodeOsc52Write(data: string): string | null {
  if (typeof data !== "string") return null;
  const sep = data.indexOf(";");
  if (sep < 0) return null;
  const b64 = data.slice(sep + 1).trim();
  if (!b64 || b64 === "?" || b64.length > OSC52_MAX_B64_CHARS) return null;
  try {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    return osc52Decoder ? osc52Decoder.decode(bytes) : bin;
  } catch {
    return null;
  }
}

/** Parse an OSC 7 working-directory URI (`file://<host>/<encoded-path>`) into a
 *  displayable local path, or null if malformed / non-file / contains controls. */
export function parseOsc7Cwd(data: string): string | null {
  if (typeof data !== "string") return null;
  const trimmed = data.trim();
  if (!/^file:\/\//i.test(trimmed)) return null;
  const rest = trimmed.slice(7);
  const slash = rest.indexOf("/");
  if (slash < 0) return null;
  let path = rest.slice(slash);
  try {
    path = decodeURIComponent(path);
  } catch {
    return null;
  }
  if (!path || /[\x00-\x1f\x7f]/.test(path)) return null;
  // Windows drive path encoded in a file:// URI: `/C:/Users/...` or `/C:\Users\...` -> `C:\Users\...`
  if (/^\/[A-Za-z]:(?:[\\/]|$)/.test(path)) {
    path = path.slice(1).replace(/\//g, "\\");
  }
  return path;
}

const URL_LINK_RE = /https?:\/\/[^\s<>"'`\x00-\x1f\x7f]+/g;

/** Find clickable `http://` / `https://` URLs on a single terminal line,
 *  trimming trailing sentence punctuation and unbalanced closing brackets. */
export function findUrlsInLine(
  line: string,
): Array<{ start: number; end: number; url: string }> {
  const out: Array<{ start: number; end: number; url: string }> = [];
  if (!line || !line.includes("://")) return out;
  URL_LINK_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = URL_LINK_RE.exec(line)) !== null) {
    let url = m[0];
    while (url.length > 0) {
      const last = url[url.length - 1];
      if (last === "." || last === "," || last === ";" || last === ":" || last === "!" || last === "?") {
        url = url.slice(0, -1);
        continue;
      }
      if (last === ")" || last === "]" || last === "}") {
        const open = last === ")" ? "(" : last === "]" ? "[" : "{";
        let opens = 0;
        let closes = 0;
        for (let i = 0; i < url.length; i += 1) {
          if (url[i] === open) opens += 1;
          else if (url[i] === last) closes += 1;
        }
        if (closes > opens) {
          url = url.slice(0, -1);
          continue;
        }
      }
      break;
    }
    if (url.length > 8 && /^https?:\/\/[^/\s]+/i.test(url)) {
      out.push({ start: m.index, end: m.index + url.length, url });
    }
  }
  return out;
}

function writeHostClipboard(text: string): void {
  if (typeof window === "undefined") return;
  const bridge = (
    window as unknown as {
      ironjarvis?: { clipboardWriteText?: (t: string) => Promise<unknown> };
    }
  ).ironjarvis;
  if (bridge?.clipboardWriteText) {
    bridge.clipboardWriteText(text).catch(() => {});
  } else if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(text).catch(() => {});
  }
}

/** LRU set of hosts currently holding a live WebGL2 addon (oldest first). */
const gpuPool = new Set<PaneHost>();

export function gpuPoolSize(): number {
  return gpuPool.size;
}

export function webglWanted(): boolean {
  return readPref(WEBGL_PREF_KEY) !== "off";
}

/** The slice of @xterm/addon-webgl a host uses. */
export interface GpuAddon {
  activate(terminal: unknown): void;
  dispose(): void;
  onContextLoss?: (listener: () => void) => unknown;
}

/** Resolves a factory for a GPU addon, or null when this machine should not
 *  have one (switched off, or no WebGL2 at all — jsdom, a GPU-less VM). The
 *  import is lazy for the same reason xterm's is: never during SSR / build. */
export type GpuLoader = () => Promise<(() => GpuAddon) | null>;

const loadWebgl: GpuLoader = async () => {
  if (!webglWanted()) return null;
  if (typeof window === "undefined") return null;
  if (typeof (window as { WebGL2RenderingContext?: unknown }).WebGL2RenderingContext === "undefined") {
    return null;
  }
  const { WebglAddon } = await import("@xterm/addon-webgl");
  return () => new WebglAddon() as unknown as GpuAddon;
};

/**
 * Is this onData payload an answer xterm GENERATED for a query in the stream
 * it was parsing, rather than something the user typed?
 *
 * The shapes are read off @xterm/xterm 6's own emitters (the
 * `triggerDataEvent` sites in InputHandler and CoreBrowserTerminal), not
 * guessed:
 *  - CSI reports: DA1 `ESC[?1;2c`, DA2 `ESC[>0;276;0c`, DSR `ESC[0n`, CPR
 *    `ESC[12;40R` and DECXCPR `ESC[?12;40R`, window reports `ESC[8;24;80t`,
 *    DECRPM `ESC[?2026;2$y`, focus `ESC[I` / `ESC[O`;
 *  - OSC colour reports: `ESC]11;rgb:0a0a/0c0c/1111` + ST or BEL;
 *  - DCS replies (DECRQSS): `ESC P … ESC \`.
 * No keystroke has these shapes: arrows and function keys end in A–D, H, F
 * or `~`, or ride SS3 (`ESC O`); bracketed paste ends in `~`; a mouse report
 * starts `ESC[<` or `ESC[M`.
 */
const REPORT_RE =
  /^(?:\x1b\[[?>=]?[0-9;]*\$?[cnRtyIO]|\x1b\][0-9]+;[^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\)+$/;

export function isTerminalReport(data: string): boolean {
  return REPORT_RE.test(data);
}

/** Cross-realm ArrayBuffer check (works across iframes, workers, and jsdom). */
function isArrayBuffer(value: unknown): value is ArrayBuffer {
  if (typeof ArrayBuffer === "undefined") return false;
  return (
    value instanceof ArrayBuffer ||
    Object.prototype.toString.call(value) === "[object ArrayBuffer]"
  );
}

/** The daemon's end-of-replay frame: one EMPTY binary frame. PTY output is
 *  never empty, so nothing else has this shape. */
export function isReplayEnd(data: unknown): boolean {
  return isArrayBuffer(data) && data.byteLength === 0;
}

/** xterm theme tuned to the arc-reactor cyan / near-black aesthetic. */
const XTERM_THEME = {
  background: "#0a0c11",
  foreground: "#cdd3df",
  cursor: "#22d3ee",
  cursorAccent: "#0a0c11",
  selectionBackground: "rgba(34,211,238,0.28)",
  black: "#0b0d11",
  red: "#fb7185",
  green: "#34d399",
  yellow: "#fbbf24",
  blue: "#38bdf8",
  magenta: "#a78bfa",
  cyan: "#22d3ee",
  white: "#cdd3df",
  brightBlack: "#475569",
  brightRed: "#fda4af",
  brightGreen: "#6ee7b7",
  brightYellow: "#fcd34d",
  brightBlue: "#7dd3fc",
  brightMagenta: "#c4b5fd",
  brightCyan: "#67e8f9",
  brightWhite: "#f4f4f5",
} as const;

export type TerminalFactory = () => Promise<{ term: Terminal; fit: FitAddon }>;
export type SocketFactory = (id: string) => WebSocket;

/** The real terminal. xterm is imported HERE, lazily, so it never runs during
 *  SSR / `next build` — the page imports this module statically. */
const createXterm: TerminalFactory = async () => {
  const [{ Terminal: XTerm }, { FitAddon: XFit }] = await Promise.all([
    import("@xterm/xterm"),
    import("@xterm/addon-fit"),
  ]);
  const term = new XTerm({
    cursorBlink: true,
    cursorStyle: "bar",
    fontSize: 12.5,
    lineHeight: 1.15,
    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace',
    theme: { ...XTERM_THEME },
    scrollback: 5000,
    allowProposedApi: true,
  });
  const fit = new XFit();
  term.loadAddon(fit);
  return { term, fit };
};

const openAttachSocket: SocketFactory = (id) =>
  new WebSocket(wsUrl(`/terminals/${encodeURIComponent(id)}/ws`));

let lot: HTMLDivElement | null = null;

/**
 * Where a parked terminal waits: IN the document, so it keeps real layout and
 * xterm's glyph measurements stay valid, but OFF-SCREEN. xterm's renderer
 * pauses itself when its element stops intersecting the viewport, so a parked
 * pane keeps PARSING (its buffer stays current) and paints nothing. Never
 * `display:none` — the v1.190.0 rule: a terminal with no box measures zero.
 * `inert` keeps a parked terminal out of the tab order.
 */
function parkingLot(): HTMLDivElement {
  if (lot && lot.isConnected) return lot;
  lot = document.createElement("div");
  lot.setAttribute("aria-hidden", "true");
  lot.setAttribute("inert", "");
  lot.dataset.ijTerminalParking = "true";
  Object.assign(lot.style, {
    position: "fixed",
    left: "-100000px",
    top: "0",
    width: "100vw",
    height: "100vh",
    overflow: "hidden",
    visibility: "hidden",
    pointerEvents: "none",
  });
  document.body.appendChild(lot);
  return lot;
}

/** What the mounted pane listens to. Absent while parked. */
export interface PaneHostView {
  /** The connection changed. `lostLink` = a link that dropped, as opposed to
   *  a shell that exited (only the former earns a Reconnect button). */
  onConn(state: ConnState, lostLink: boolean): void;
  /** A frame of PTY output was written to the terminal. `replaying` = it is
   *  the (re)attach catch-up, not something the program just printed. */
  onOutput(data: unknown, replaying: boolean): void;
  /** The socket just opened. Fit and send the size — the daemon's repaint
   *  wiggle keys off an attach's first resize. */
  onOpen(): void;
  /** Live working directory reported by the shell via OSC 7 (optional). */
  onCwd?(cwd: string): void;
}

export class PaneHost {
  readonly id: string;
  readonly term: Terminal;
  readonly fit: FitAddon;
  /** The element xterm was opened into, ONCE. It moves between a pane's
   *  holder and the parking lot; xterm is never re-opened (a second `open()`
   *  is a no-op in xterm 6, so moving the element is the way to re-home it). */
  readonly wrapper: HTMLDivElement;
  state: ConnState = "connecting";
  lostLink = false;
  /** Latest /health verdict, written by the mounted pane. While parked it
   *  keeps its last value — and a link lost while parked heals on the next
   *  adopt, so a stale "online" costs nothing. */
  daemonOnline = true;
  /** The mounted pane's keyboard handler (clipboard, scrollback keys). Null
   *  while parked: nothing can be typed into a parked terminal. */
  keyHandler: ((e: KeyboardEvent) => boolean) | null = null;
  /** Latest live working directory reported via OSC 7, or null if never sent. */
  cwd: string | null = null;
  /** The last size the mounted pane sent the daemon ("COLSxROWS"), so a
   *  ResizeObserver tick that changed nothing sends nothing (v1.245.0). A
   *  fresh attach always sends: the pane forces its open-time resize. */
  sentSize = "";

  private readonly openSocket: SocketFactory;
  private readonly gpuLoader: GpuLoader | null;
  private gpu: GpuAddon | null = null;
  private gpuLoading = false;
  private gpuLosses = 0;
  private readonly termDisposables: Array<{ dispose(): void }> = [];
  /** The terminal is in a pane's holder (not in the lot). */
  private onScreen = false;
  /** Parked BY a still-mounted pane — a rail pane behind the focused one. */
  private paneParked = false;
  private flowOn = false;
  private flowPending = 0;
  private flowPaused = false;
  private flowGen = 0;
  private view: PaneHostView | null = null;
  private owner: object | null = null;
  private ws: WebSocket | null = null;
  private attempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private replaying = false;
  private replayGen = 0;
  private replayFallback: ReturnType<typeof setTimeout> | null = null;
  private started = false;
  private exited = false;
  private disposed = false;
  private parkedAt: { viewportY: number; atBottom: boolean } | null = null;
  /** Removes the visibility listener of a reconnect deferred by a 1013
   *  while hidden (v1.333.0); null when none is waiting. */
  private deferred: (() => void) | null = null;

  constructor(
    id: string,
    term: Terminal,
    fit: FitAddon,
    wrapper: HTMLDivElement,
    openSocket: SocketFactory,
    gpuLoader: GpuLoader | null = null,
  ) {
    this.id = id;
    this.term = term;
    this.fit = fit;
    this.wrapper = wrapper;
    this.openSocket = openSocket;
    this.gpuLoader = gpuLoader;
    // Keystrokes AND xterm's own answers go out over whichever socket is live
    // — parked or not, because a program may query the terminal while nobody
    // is looking and will wait for the answer. While a REPLAY is being
    // parsed, though, the answers are to questions asked in the past: drop
    // those (see isTerminalReport).
    term.onData((d) => {
      if (this.replaying && isTerminalReport(d)) return;
      this.send(d);
    });
    term.attachCustomKeyEventHandler((e) => (this.keyHandler ? this.keyHandler(e) : true));
    // OSC 52 clipboard write (never read `?`, never during scrollback replay).
    const parser = (
      term as unknown as {
        parser?: {
          registerOscHandler?: (
            ident: number,
            callback: (data: string) => boolean,
          ) => { dispose(): void };
        };
      }
    ).parser;
    const osc52 = parser?.registerOscHandler?.(52, (data: string) => {
      if (this.replaying) return true;
      const text = decodeOsc52Write(data);
      if (text !== null) writeHostClipboard(text);
      return true;
    });
    if (osc52) this.termDisposables.push(osc52);
    // OSC 7 live working directory tracking.
    const osc7 = parser?.registerOscHandler?.(7, (data: string) => {
      const next = parseOsc7Cwd(data);
      if (next && next !== this.cwd) {
        this.cwd = next;
        this.view?.onCwd?.(next);
      }
      return true;
    });
    if (osc7) this.termDisposables.push(osc7);
    // Zero-dependency clickable http(s):// URL link provider.
    const registerLink = (
      term as unknown as {
        registerLinkProvider?: (provider: {
          provideLinks(
            bufferLineNumber: number,
            callback: (
              links:
                | Array<{
                    range: {
                      start: { x: number; y: number };
                      end: { x: number; y: number };
                    };
                    text: string;
                    activate: (event: MouseEvent, text: string) => void;
                  }>
                | undefined,
            ) => void,
          ): void;
        }) => { dispose(): void };
      }
    ).registerLinkProvider;
    const linkDisp = registerLink?.call(term, {
      provideLinks: (bufferLineNumber, callback) => {
        try {
          const line = term.buffer?.active?.getLine?.(bufferLineNumber - 1);
          const text = line?.translateToString?.(true) ?? "";
          const found = findUrlsInLine(text);
          if (!found.length) {
            callback(undefined);
            return;
          }
          callback(
            found.map((m) => ({
              range: {
                start: { x: m.start + 1, y: bufferLineNumber },
                end: { x: m.end, y: bufferLineNumber },
              },
              text: m.url,
              activate: (_ev, url) => {
                const safe = safeExternalUrl(url);
                if (typeof window !== "undefined" && safe) {
                  window.open(safe, "_blank", "noopener,noreferrer");
                }
              },
            })),
          );
        } catch {
          callback(undefined);
        }
      },
    });
    if (linkDisp) this.termDisposables.push(linkDisp);
  }

  /** True while the (re)attach replay is still being parsed. */
  get isReplaying(): boolean {
    return this.replaying;
  }

  /** True when the socket is open and typing would land. */
  get isOpen(): boolean {
    return this.ws?.readyState === WS_OPEN;
  }

  get hasExited(): boolean {
    return this.exited;
  }

  get isDisposed(): boolean {
    return this.disposed;
  }

  /** True once start() (or reconnectNow()) has opened a socket for this host. */
  get isStarted(): boolean {
    return this.started;
  }

  /** Parked by a still-mounted pane (the rail): off-screen, view kept. */
  get isParked(): boolean {
    return this.paneParked;
  }

  /** Currently displayed on screen (not parked and not released). */
  get isOnScreen(): boolean {
    return this.onScreen;
  }

  /** A WebGL renderer is live on this terminal right now. */
  get gpuActive(): boolean {
    return this.gpu !== null;
  }

  /** The daemon was asked to hold the stream and has not been told to resume. */
  get isFlowPaused(): boolean {
    return this.flowPaused;
  }

  /** Bytes handed to xterm that it has not finished parsing. */
  get flowPendingBytes(): number {
    return this.flowPending;
  }

  /** May this host send flow frames? Set by the pane from the daemon's
   *  version (`flowWanted`). Switching it OFF while the daemon is holding the
   *  stream first tells it to resume — a hold nobody lifts freezes the pane. */
  get flowEnabled(): boolean {
    return this.flowOn;
  }

  set flowEnabled(on: boolean) {
    if (!on && this.flowPaused) this.sendFlow(false);
    this.flowOn = on;
    if (!on) this.flowPaused = false;
  }

  /**
   * A pane takes this host: the terminal moves into `holder` and `view` hears
   * about the connection from now on. `owner` is the mount's own token — a
   * later adopt by another mount wins, and the earlier mount's release is then
   * ignored (a Rail ⇄ Canvas flip mounts the new pane before React is done
   * with the old one).
   */
  adopt(
    holder: HTMLElement,
    owner: object,
    view: PaneHostView,
    opts?: { parked?: boolean },
  ): void {
    if (this.disposed) return;
    const startParked = Boolean(opts?.parked);
    this.owner = owner;
    this.view = view;
    this.paneParked = false;
    if (this.wrapper.parentElement !== holder) holder.appendChild(this.wrapper);
    this.onScreen = !startParked;
    if (!startParked) this.attachGpu();
    view.onConn(this.state, this.lostLink);
    if (this.cwd) view.onCwd?.(this.cwd);
    // A link that dropped while nobody was looking (the daemon restarted for
    // an update while you were on another page) heals on return — never a
    // Reconnect button for an outage that is already over.
    if (this.started && this.lostLink && !this.exited) this.reconnectNow();
  }

  /** After the pane has fitted a just-adopted terminal: put the reader back
   *  where they were, and repaint every row once (a pane coming back from
   *  the lot has rows the paused renderer never painted). */
  settle(): void {
    // Parked by its pane: the reader's place is kept for the unpark.
    if (this.paneParked || !this.onScreen) return;
    const at = this.parkedAt;
    this.parkedAt = null;
    try {
      if (at) {
        if (at.atBottom) this.term.scrollToBottom();
        else this.term.scrollToLine(at.viewportY);
      }
      this.term.refresh(0, Math.max(0, this.term.rows - 1));
    } catch {
      /* disposed mid-settle — nothing to repaint */
    }
  }

  /** The mount is going away: PARK, never dispose. The shell, its socket and
   *  every line it prints stay alive for the next visit. */
  release(owner: object): void {
    if (this.owner !== owner) return; // a newer mount already holds it
    this.owner = null;
    this.view = null;
    this.keyHandler = null;
    if (this.disposed) return;
    // A pane that was already parked or never shown on screen keeps the
    // reader's place it recorded when it was last visible.
    if (!this.paneParked && this.onScreen) this.rememberPlace();
    this.paneParked = false;
    this.onScreen = false;
    this.detachGpu();
    parkingLot().appendChild(this.wrapper);
  }

  /**
   * PARK WITHOUT LETTING GO (v1.248.0). A rail pane behind the focused one is
   * still MOUNTED — its header shows the pane's state and its output still
   * badges the rail — but nobody can see its terminal. The terminal moves to
   * the lot; the VIEW and OWNER stay, so output and connection changes keep
   * reaching the pane, and nothing reconnects or replays.
   *
   * Live WebGL2 contexts are kept warm in a small LRU pool (`GPU_POOL_MAX`)
   * across tab switches to eliminate teardown/recreate flashes, evicting the
   * oldest parked context when over cap. Pass `{ detachGpu: true }` to release
   * the WebGL context immediately (and `release()` / `dispose()` always do).
   */
  park(owner: object, opts?: { detachGpu?: boolean }): void {
    if (this.owner !== owner || this.disposed || this.paneParked) return;
    if (this.onScreen) this.rememberPlace();
    this.paneParked = true;
    this.onScreen = false;
    if (opts?.detachGpu) this.detachGpu();
    parkingLot().appendChild(this.wrapper);
  }

  /** The pane is the focused one again: back into its holder, GPU and all.
   *  The pane then waits for a stable size, fits, and calls `settle`. */
  unpark(holder: HTMLElement, owner: object): void {
    if (this.owner !== owner || this.disposed) return;
    if (!this.paneParked && this.onScreen) return;
    this.paneParked = false;
    if (this.wrapper.parentElement !== holder) holder.appendChild(this.wrapper);
    this.onScreen = true;
    this.attachGpu();
  }

  /** Transition a host adopted with `{ parked: true }` onto screen if `parked`
   *  flips false mid-mount, restoring any unsettled scroll place cleanly. */
  reveal(holder: HTMLElement, owner: object): void {
    this.unpark(holder, owner);
    this.settle();
  }

  private rememberPlace(): void {
    try {
      const b = this.term.buffer.active;
      this.parkedAt = { viewportY: b.viewportY, atBottom: b.viewportY >= b.baseY };
    } catch {
      this.parkedAt = null;
    }
  }

  /** Connect for the first time. A no-op on a host that is already live, so a
   *  returning pane can call it unconditionally. */
  start(): void {
    if (this.started || this.disposed) return;
    this.started = true;
    this.setConn("connecting", false);
    this.connect();
  }

  /** A fresh attempt counter and one more connect on the SAME terminal (the
   *  replay lands on it) — the overlay's Reconnect, and the heal on adopt. */
  reconnectNow(): void {
    if (this.disposed || this.exited) return;
    this.clearDeferred();
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const old = this.ws;
    this.ws = null; // its close is old news — the handlers check identity
    if (old) {
      try {
        old.close();
      } catch {
        /* already closing */
      }
    }
    this.attempts = 0;
    this.started = true;
    this.setConn("reconnecting", false);
    this.connect();
  }

  /** Type into the live shell as a WebSocket BINARY frame so user pastes
   *  (including literal JSON like `{"type":"flow","paused":true}`) can never
   *  be mistaken for in-band control frames. HONEST when down: a closed or
   *  absent socket sends nothing and returns false. */
  send(text: string): boolean {
    const live = this.ws;
    if (!live || live.readyState !== WS_OPEN) return false;
    live.send(stdinEncoder ? stdinEncoder.encode(text) : text);
    return true;
  }

  /** Send a JSON control frame (`resize`, `flow`) as a WebSocket TEXT frame,
   *  strictly separated from binary stdin frames. */
  sendControl(text: string): boolean {
    const live = this.ws;
    if (!live || live.readyState !== WS_OPEN) return false;
    live.send(text);
    return true;
  }

  /** The pane was closed (or the daemon no longer has it). The only path
   *  that ends a host. */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.clearDeferred();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.replayFallback) clearTimeout(this.replayFallback);
    this.reconnectTimer = null;
    this.replayFallback = null;
    const ws = this.ws;
    this.ws = null;
    try {
      ws?.close();
    } catch {
      /* noop */
    }
    this.onScreen = false;
    this.detachGpu();
    for (const d of this.termDisposables.splice(0)) {
      try {
        d.dispose();
      } catch {
        /* already disposed */
      }
    }
    try {
      this.term.dispose();
    } catch {
      /* noop */
    }
    this.wrapper.remove();
    this.view = null;
    this.owner = null;
    this.keyHandler = null;
    if (hosts.get(this.id) === this) hosts.delete(this.id);
    cleanupRecoveryListenersIfEmpty();
  }

  private setConn(state: ConnState, lostLink: boolean): void {
    this.state = state;
    this.lostLink = lostLink;
    this.view?.onConn(state, lostLink);
  }

  private connect(): void {
    if (this.disposed) return;
    // A new socket is a new stream: the daemon starts it unpaused, and bytes
    // still queued for the OLD one no longer count against it.
    this.flowGen += 1;
    this.flowPending = 0;
    this.flowPaused = false;
    let ws: WebSocket;
    try {
      ws = this.openSocket(this.id);
    } catch {
      this.ws = null;
      this.cancelReplay();
      if (this.disposed) return;
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.attempts = 0;
      // Every (re)attach replays the session's scrollback — reset so it lands
      // on a clean screen instead of appending to a buffer that already holds
      // the same history, and so a full-screen app's stale modes don't
      // corrupt the replay.
      this.term.reset();
      this.beginReplay();
      this.setConn("open", false);
      this.view?.onOpen();
    };
    ws.onmessage = (ev: MessageEvent) => {
      if (this.ws !== ws) return;
      const data: unknown = ev.data;
      if (isReplayEnd(data)) {
        this.endReplay();
        return;
      }
      // Server -> client: PTY output as binary (ArrayBuffer); text just in case.
      if (typeof data === "string") {
        this.writeCounted(data, data.length);
      } else if (isArrayBuffer(data)) {
        this.writeCounted(new Uint8Array(data), data.byteLength);
      } else if (ArrayBuffer.isView(data)) {
        this.writeCounted(
          new Uint8Array(data.buffer, data.byteOffset, data.byteLength),
          data.byteLength,
        );
      } else {
        return;
      }
      this.view?.onOutput(data, this.replaying);
    };
    ws.onclose = (ev: CloseEvent) => {
      if (this.ws !== ws) return; // a superseded socket's close is old news
      this.ws = null;
      this.cancelReplay();
      if (this.disposed) return;
      // 4000 = the SHELL ITSELF exited (the daemon's explicit signal). There is
      // nothing to reconnect to — retrying re-attached to a dead PTY in a crash
      // loop that also stole focus every cycle.
      if (ev.code === 4000) {
        this.exited = true;
        this.setConn("closed", false);
        return;
      }
      // v1.333.0: 1013 = this attach fell 8 MB behind. While the page is
      // HIDDEN (a minimized window, a background browser tab; closing to the
      // tray destroys the page outright) xterm parses on throttled timers, so a
      // busy pane paused its stream, the daemon queued 8 MB, cut the link,
      // and the reconnect replayed 256 KB into a terminal that fell behind
      // again — all night. Reconnect when the window is SEEN instead.
      if (ev.code === ATTACH_OVERFLOW && pageHidden()) {
        this.deferReconnectUntilVisible();
        return;
      }
      // v1.226.0: quick retries, then keep going with capped backoff while the
      // daemon is offline (a restart rehydrates this same terminal id); see
      // terminalReconnectDelayMs for the schedule.
      this.scheduleReconnect();
    };
    ws.onerror = () => {
      try {
        ws.close();
      } catch {
        /* noop */
      }
    };
  }

  private scheduleReconnect(): void {
    const delay = terminalReconnectDelayMs(this.attempts, this.daemonOnline);
    if (delay !== null) {
      this.attempts += 1;
      this.setConn("reconnecting", false);
      if (this.reconnectTimer !== null) {
        clearTimeout(this.reconnectTimer);
        this.reconnectTimer = null;
      }
      this.reconnectTimer = setTimeout(() => {
        this.reconnectTimer = null;
        this.connect();
      }, delay);
    } else {
      this.setConn("closed", true);
    }
  }

  /** A 1013 while hidden (v1.333.0): no timer, no replay — one listener
   *  that reconnects the moment the window is visible again. The output the
   *  pane missed is UNSEEN: the view hears one empty-line frame, so a pane
   *  showing its chat layer badges its terminal exactly as it would have. */
  private deferReconnectUntilVisible(): void {
    this.setConn("reconnecting", false);
    this.view?.onOutput("\n", false);
    if (this.deferred || typeof document === "undefined") return;
    const onVisible = () => {
      if (pageHidden()) return;
      this.clearDeferred();
      if (!this.disposed && !this.exited && !this.ws) this.reconnectNow();
    };
    document.addEventListener("visibilitychange", onVisible);
    this.deferred = () => document.removeEventListener("visibilitychange", onVisible);
  }

  private clearDeferred(): void {
    const undo = this.deferred;
    this.deferred = null;
    undo?.();
  }

  /** A reconnect is waiting for the window to be visible (v1.333.0). */
  get isReconnectDeferred(): boolean {
    return this.deferred !== null;
  }

  /** Hand xterm a frame and count it until the parser is done with it — the
   *  replay included, since it lands in the same queue (v1.248.0). */
  private writeCounted(payload: string | Uint8Array, size: number): void {
    const gen = this.flowGen;
    this.flowPending += size;
    this.term.write(payload, () => {
      if (gen !== this.flowGen) return; // bytes of a superseded socket
      this.flowPending -= size;
      if (this.flowPaused && this.flowPending < FLOW_LOW) this.sendFlow(false);
    });
    if (!this.flowPaused && this.flowPending > FLOW_HIGH) this.sendFlow(true);
  }

  /** One flow frame — only to a daemon that understands it, only on an open
   *  socket; the state changes only when the frame was actually sent. */
  private sendFlow(paused: boolean): void {
    if (!this.flowOn) return;
    if (!this.sendControl(JSON.stringify({ type: "flow", paused }))) return;
    this.flowPaused = paused;
  }

  private attachGpu(): void {
    if (this.gpu) {
      // Already warm in the LRU pool: promote to MRU with zero teardown flash.
      gpuPool.delete(this);
      gpuPool.add(this);
      return;
    }
    if (this.gpuLoading || this.disposed || !this.gpuLoader) return;
    if (this.gpuLosses >= GPU_MAX_LOSSES) return;
    this.gpuLoading = true;
    this.gpuLoader().then(
      (make) => {
        this.gpuLoading = false;
        // Parked (or closed) while the renderer was loading: a hidden pane
        // must not hold one of the page's few GPU contexts.
        if (!make || this.disposed || !this.onScreen || this.gpu) return;
        // Enforce LRU pool cap before allocating a new WebGL2 context.
        while (gpuPool.size >= GPU_POOL_MAX) {
          let victim: PaneHost | null = null;
          for (const h of gpuPool) {
            if (h !== this && !h.onScreen) {
              victim = h;
              break;
            }
          }
          if (!victim) {
            for (const h of gpuPool) {
              if (h !== this) {
                victim = h;
                break;
              }
            }
          }
          if (!victim) break;
          victim.detachGpu();
        }
        let addon: GpuAddon | null = null;
        try {
          addon = make();
          this.term.loadAddon(addon as never);
        } catch {
          // No WebGL2 context here (a blocklisted GPU, a remote session): the
          // DOM renderer for good — a retry would fail the same way.
          try {
            addon?.dispose();
          } catch {
            /* never activated */
          }
          this.gpuLosses = GPU_MAX_LOSSES;
          return;
        }
        this.gpu = addon;
        gpuPool.delete(this);
        gpuPool.add(this);
        const live = addon;
        addon.onContextLoss?.(() => {
          if (this.gpu !== live) return;
          this.gpuLosses += 1;
          this.detachGpu(); // xterm is back on the DOM renderer, same buffer
          this.repaint();
        });
      },
      () => {
        this.gpuLoading = false;
        this.gpuLosses = GPU_MAX_LOSSES;
      },
    );
  }

  private detachGpu(): void {
    gpuPool.delete(this);
    const addon = this.gpu;
    this.gpu = null;
    if (!addon) return;
    try {
      addon.dispose();
    } catch {
      /* already gone with its context */
    }
  }

  private repaint(): void {
    try {
      this.term.refresh(0, Math.max(0, this.term.rows - 1));
    } catch {
      /* disposed */
    }
  }

  private beginReplay(): void {
    this.replaying = true;
    const gen = ++this.replayGen;
    if (this.replayFallback) clearTimeout(this.replayFallback);
    this.replayFallback = setTimeout(() => this.finishReplay(gen), REPLAY_FALLBACK_MS);
  }

  private endReplay(): void {
    // The marker arrives on the socket, but the replay bytes before it may
    // still be queued in xterm's parser. `write("", cb)` calls back once
    // EVERYTHING written before it has been parsed — so every answer xterm
    // generated for the replay has been emitted (and dropped) by then.
    const gen = this.replayGen;
    this.term.write("", () => this.finishReplay(gen));
  }

  private finishReplay(gen: number): void {
    if (gen !== this.replayGen || !this.replaying) return; // a newer attach owns it
    this.replaying = false;
    if (this.replayFallback) {
      clearTimeout(this.replayFallback);
      this.replayFallback = null;
    }
    // One full repaint once the replay has landed (v1.190.0): the replay
    // arrives as one burst, and any cell painted from transitional metrics
    // stays stale until something repaints it.
    try {
      this.term.refresh(0, Math.max(0, this.term.rows - 1));
    } catch {
      /* disposed mid-parse — nothing to repaint */
    }
  }

  private cancelReplay(): void {
    this.replayGen += 1;
    this.replaying = false;
    if (this.replayFallback) {
      clearTimeout(this.replayFallback);
      this.replayFallback = null;
    }
  }
}

// ---- the registry ---------------------------------------------------------

const hosts = new Map<string, PaneHost>();
const building = new Map<string, Promise<PaneHost>>();
/** Closed while still being built — disposed the moment the build lands. */
const doomed = new Set<string>();

let removeRecoveryListeners: (() => void) | null = null;

function ensureRecoveryListeners(): void {
  if (removeRecoveryListeners || typeof window === "undefined") return;
  const onTokenChanged = () => {
    for (const host of Array.from(hosts.values())) {
      if (host.isDisposed || host.hasExited || !host.isStarted) continue;
      if (host.lostLink || host.state !== "open") host.reconnectNow();
    }
  };
  const onPowerResume = () => {
    for (const host of Array.from(hosts.values())) {
      if (host.isDisposed || host.hasExited || !host.isStarted) continue;
      host.reconnectNow();
    }
  };
  const onServiceReady = (ev: Event) => {
    const reason = (ev as CustomEvent<{ reason?: unknown }> | undefined)?.detail?.reason;
    const force = reason === "resume";
    for (const host of Array.from(hosts.values())) {
      if (host.isDisposed || host.hasExited || !host.isStarted) continue;
      if (!force && host.isReconnectDeferred && pageHidden()) continue;
      if (force || host.lostLink || host.state !== "open") host.reconnectNow();
    }
  };
  window.addEventListener("ij-token-changed", onTokenChanged);
  window.addEventListener("ij-power-resume", onPowerResume);
  window.addEventListener("ij-service-ready", onServiceReady);
  removeRecoveryListeners = () => {
    window.removeEventListener("ij-token-changed", onTokenChanged);
    window.removeEventListener("ij-power-resume", onPowerResume);
    window.removeEventListener("ij-service-ready", onServiceReady);
  };
}

function cleanupRecoveryListenersIfEmpty(): void {
  if (hosts.size === 0 && removeRecoveryListeners) {
    const undo = removeRecoveryListeners;
    removeRecoveryListeners = null;
    undo();
  }
}

export interface AcquireDeps {
  createTerminal?: TerminalFactory;
  openSocket?: SocketFactory;
  /** GPU renderer loader; null = never (tests). Default: the WebGL addon. */
  loadGpu?: GpuLoader | null;
}

/** The host for this pane: the live one when it exists, else a new one
 *  (built once, however many mounts ask at the same time). A new host is
 *  NOT connected — the pane calls `start()` once it has a real size, so the
 *  first replay lands at the true width (v1.190.0). */
export function acquirePaneHost(id: string, deps: AcquireDeps = {}): Promise<PaneHost> {
  const live = hosts.get(id);
  if (live) return Promise.resolve(live);
  const inflight = building.get(id);
  if (inflight) return inflight;
  const made = (async () => {
    const { term, fit } = await (deps.createTerminal ?? createXterm)();
    const wrapper = document.createElement("div");
    wrapper.className = "h-full w-full";
    wrapper.dataset.paneHost = id;
    // Opened INSIDE the document (the parking lot), so xterm measures its
    // glyphs against real layout; the pane adopts it a moment later.
    parkingLot().appendChild(wrapper);
    term.open(wrapper);
    return new PaneHost(
      id,
      term,
      fit,
      wrapper,
      deps.openSocket ?? openAttachSocket,
      deps.loadGpu === undefined ? loadWebgl : deps.loadGpu,
    );
  })();
  const tracked = made.then(
    (host) => {
      building.delete(id);
      if (doomed.delete(id)) {
        host.dispose();
        throw new Error(`terminal ${id} was closed`);
      }
      hosts.set(id, host);
      ensureRecoveryListeners();
      return host;
    },
    (err: unknown) => {
      building.delete(id);
      doomed.delete(id);
      throw err;
    },
  );
  // A build nobody is still waiting for (its pane closed) must not surface as
  // an unhandled rejection; awaiting callers still see the error.
  tracked.catch(() => {});
  building.set(id, tracked);
  return tracked;
}

/** The pane was closed: end its host for good (or as soon as it is built). */
export function disposePaneHost(id: string): void {
  hosts.get(id)?.dispose();
  if (building.has(id)) doomed.add(id);
}

/** Keep only the hosts for panes the daemon still has. The page calls this
 *  with its fresh list, so a pane closed from elsewhere — an agent, another
 *  window, an exited shell the list no longer offers — does not keep a socket
 *  open in the background forever. */
export function retainPaneHosts(liveIds: Iterable<string>): void {
  const keep = new Set(liveIds);
  for (const [id, host] of Array.from(hosts)) if (!keep.has(id)) host.dispose();
  for (const id of Array.from(building.keys())) if (!keep.has(id)) doomed.add(id);
}

/** The ids with a live host, for tests and diagnostics. */
export function paneHostIds(): string[] {
  return Array.from(hosts.keys());
}

/** Tests only: forget every host (disposing each). */
export function resetPaneHostsForTests(): void {
  for (const host of Array.from(hosts.values())) host.dispose();
  hosts.clear();
  building.clear();
  doomed.clear();
  gpuPool.clear();
  cleanupRecoveryListenersIfEmpty();
}
