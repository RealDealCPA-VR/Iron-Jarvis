// The side panel's whole behaviour: ask the service worker what is true, render it,
// and drive a small state machine off the frames the daemon sends back.
//
// WHAT THIS FILE IS NOT. It is not a second Jarvis. There is no model here, no agent
// loop, no policy, no tool roster and no approval logic — an approval card is
// RENDERED here and ANSWERED in the daemon, over the same registry every other Jarvis
// surface uses. Everything below either paints a frame that arrived or posts an
// action the user pressed. If a change to this file needs a decision to be made in
// the browser, the change belongs in the daemon instead.
//
// The panel holds no socket, for the reason the popup held none: there is exactly one
// live connection per browser (D08), and a socket opened here would replace the
// worker's, take the session, and die the moment Chrome closed the panel — leaving
// the daemon's card "connected" to a window that no longer exists. So every fact
// comes from the worker and every press is a `chrome.runtime.sendMessage`.
//
// The status readout below is the popup's, moved rather than rewritten (D32). The
// popup is retired because Chrome ignores `openPanelOnActionClick` while
// `action.default_popup` is set, and its two findings came with it: the one button's
// word is derived from `toggleAction` so it can never do the opposite of what it
// says, and an unreported access mode is named as UNKNOWN rather than dressed as a
// value.

import {
  PANEL_ACTION_APPROVE,
  PANEL_ACTION_AUTO_ALLOW,
  PANEL_ACTION_CLOSE,
  PANEL_ACTION_DENY,
  PANEL_ACTION_OPEN,
  PANEL_ACTION_RESET,
  PANEL_ACTION_SEND,
  PANEL_ACTION_STEER,
  PANEL_ACTION_STOP,
  PANEL_ACTION_VOICE,
  PANEL_EVENT_APPROVAL,
  PANEL_EVENT_DELTA,
  PANEL_EVENT_DONE,
  PANEL_EVENT_ERROR,
  PANEL_EVENT_HISTORY,
  PANEL_EVENT_MODELS,
  PANEL_EVENT_RESET,
  PANEL_ACTION_RECORD_SAVE,
  PANEL_EVENT_RECORDED,
  PANEL_EVENT_SKILLS,
  PANEL_EVENT_STATE,
  PANEL_EVENT_STEERED,
  PANEL_EVENT_TOOL,
  PANEL_EVENT_TRANSCRIPT,
} from "../protocol";
import { TOGGLE_LABELS, toggleAction, type BridgeStatus } from "../bridge/socket";
import { RecordingPanel } from "./recording";

interface Rendered {
  tone: "connected" | "waiting" | "off";
  word: string;
  note: string;
  toggle: string;
}

const ACCESS_WORDS: Record<string, string> = {
  off: "Off",
  read_only: "Read only",
  interactive: "Interactive",
};

/** The words for a state with no `access` reported yet. Absence, named as absence. */
export const ACCESS_UNKNOWN = "Unknown — set in Jarvis";

/**
 * State -> the words the user reads. One row per state, so none can go unwritten.
 *
 * The toggle label is NOT written per branch. It is derived from `toggleAction`, the
 * same function the worker uses to decide what a press does, so a word here can
 * never describe an effect the worker will not produce.
 */
export function describe(status: BridgeStatus): Rendered {
  const toggle = TOGGLE_LABELS[toggleAction(status.state)];
  switch (status.state) {
    case "connected":
      // P1-7: when Browser access is off in Iron Jarvis (`active: false`),
      // render a neutral off state rather than green "Connected".
      if (status.active === false) {
        return {
          tone: "off",
          word: "Browser access is off",
          note: "Turn on Browser access in Iron Jarvis to use this add-on.",
          toggle,
        };
      }
      return status.hostPermission
        ? { tone: "connected", word: "Connected", note: "", toggle }
        : {
            tone: "waiting",
            word: "Connected — no site access",
            // v1.274.0: the button is HERE now (below), not in another app.
            note: "Press Grant site access to let Iron Jarvis see the tabs you have open.",
            toggle,
          };
    case "pairing":
      return {
        tone: "waiting",
        word: "Waiting for Iron Jarvis",
        note: "Open Jarvis to connect your browser.",
        toggle,
      };
    case "replaced":
      return {
        tone: "waiting",
        word: "Another browser is connected",
        note: status.lastError || "Iron Jarvis is working with a different browser right now.",
        toggle,
      };
    case "suspended":
      return {
        tone: "off",
        word: "Disconnected",
        note: "This browser will stay disconnected until you press Connect.",
        toggle,
      };
    case "offline":
    default:
      return {
        tone: "off",
        word: "Not connected",
        note: status.lastError || "Open Jarvis to connect your browser.",
        toggle,
      };
  }
}

/**
 * What the access mode MEANS for this panel (v1.262.0), or "" when there is
 * nothing to say (off has the empty state; unknown is named in the header).
 *
 * Read only strips every acting tool from a panel turn — correctly, and silently.
 * The user's words for what that looks like: "acts as a chat bot next to the
 * window". So the mode is explained where they are looking, with the switch named.
 */
export function modeHint(access: string): string {
  switch (access) {
    case "read_only":
      return (
        "Read only: Jarvis can look at this page but not act on it. To let it click, " +
        "type and navigate for you, open Jarvis → Browser and choose Interactive."
      );
    case "interactive":
      return (
        "Interactive: Jarvis can work this page for you — navigate, click, type. " +
        "Each action that changes a page asks you first unless Auto-allow is on. " +
        "Payments, passwords and deletions always ask."
      );
    default:
      return "";
  }
}

/** The word for a reported access mode, or the mode itself if it is a newer one. */
export function accessWord(access: string): string {
  if (!access) {
    return ACCESS_UNKNOWN;
  }
  return ACCESS_WORDS[access] ?? access;
}

const el = {
  state: document.getElementById("state"),
  word: document.getElementById("state-word"),
  note: document.getElementById("note"),
  access: document.getElementById("access"),
  model: document.getElementById("model") as HTMLSelectElement | null,
  version: document.getElementById("version"),
  open: document.getElementById("open") as HTMLButtonElement | null,
  toggle: document.getElementById("toggle") as HTMLButtonElement | null,
  grant: document.getElementById("grant") as HTMLButtonElement | null,
  transcript: document.getElementById("transcript"),
  approval: document.getElementById("approval"),
  approvalText: document.getElementById("approval-text"),
  // Fourth review C-BS-1: why Auto-allow does not answer this card.
  approvalNote: document.getElementById("approval-note"),
  approve: document.getElementById("approve") as HTMLButtonElement | null,
  approveAlways: document.getElementById("approve-always") as HTMLButtonElement | null,
  tabAllowed: document.getElementById("tab-allowed"),
  auto: document.getElementById("auto") as HTMLButtonElement | null,
  reset: document.getElementById("reset") as HTMLButtonElement | null,
  deny: document.getElementById("deny") as HTMLButtonElement | null,
  ask: document.getElementById("ask") as HTMLTextAreaElement | null,
  send: document.getElementById("send") as HTMLButtonElement | null,
  stop: document.getElementById("stop") as HTMLButtonElement | null,
  steer: document.getElementById("steer") as HTMLButtonElement | null,
  // v1.400.9: "Point at it".
  point: document.getElementById("point") as HTMLButtonElement | null,
  pointed: document.getElementById("pointed"),
  pointedText: document.getElementById("pointed-text"),
  unpoint: document.getElementById("unpoint") as HTMLButtonElement | null,
  // v1.454.0: skills, from the "/" list.
  skill: document.getElementById("skill"),
  skillText: document.getElementById("skill-text"),
  unskill: document.getElementById("unskill") as HTMLButtonElement | null,
  skills: document.getElementById("skills") as HTMLUListElement | null,
};

/** The id of the ask the approval card is currently showing, or `""`. */
let pendingApprovalId = "";

/** Third review SB6: the last card put up, so a refused answer can put it back. */
let lastCard: { id: string; text: string; note: string } | null = null;

/**
 * Third review SB6: "Allow all page actions" was sent and the daemon has not yet
 * said the switch is on. Only the daemon's `state` frame saying so makes the
 * panel remember "on": a refused answer must not be re-sent by the next open.
 */
let allowAllPending = false;

/** The node holding the last streamed answer, so a `delta` appends to one turn. */
let streaming: HTMLElement | null = null;

/** Steer notes shown as PENDING, keyed by the id the panel minted for each. */
const pendingSteers = new Map<string, HTMLElement>();

/** Monotonic within one panel lifetime, which is all a steer note id has to be. */
let steerSeq = 0;

/** The running turn's folded work block (v1.270.0), or null until its first step. */
let work: HTMLDetailsElement | null = null;
/** Steps in the current block — the count the summary shows once the turn ends. */
let stepCount = 0;
/** v1.353.0 (G53): when THIS panel sent the running turn (0 = not known). */
let turnStartedAt = 0;

// --- painting ---------------------------------------------------------------

/**
 * Print the version of the add-on THIS PANEL IS RUNNING, once, at load.
 *
 * Chrome keeps serving the build it loaded until somebody presses Reload on
 * chrome://extensions, and an unpacked add-on's card there shows the version of
 * the LOADED copy — so after an Iron Jarvis update it still read 1.235.0 and a
 * user had no way to tell a stale add-on from a current one. The stale build is
 * the one that still declares `action.default_popup`, which means the toolbar
 * click opens the retired popup and this panel never runs at all; when it DOES
 * run, this line is the proof of which copy did.
 *
 * The comparison is not made here, and deliberately: `browser.ready` carries no
 * Iron Jarvis version, so the panel would have to guess at what "current" is.
 * The Browser page in Iron Jarvis knows both numbers and owns that sentence.
 */
function paintVersion(): void {
  if (!el.version) {
    return;
  }
  try {
    el.version.textContent = chrome.runtime.getManifest().version || "unknown";
  } catch {
    // No runtime (the panel opened outside an add-on context). An empty slot is
    // better than a number that is not this build's.
    el.version.textContent = "unknown";
  }
}

function turnState(): string {
  return document.body.dataset["turn"] ?? "idle";
}

function setTurn(running: boolean): void {
  // ONE attribute, read by the stylesheet, rather than five `hidden` writes that
  // can disagree: Stop and Steer exist exactly while a turn does, and a Stop button
  // visible over a finished turn is a button whose press does nothing.
  document.body.dataset["turn"] = running ? "running" : "idle";
}

/**
 * Does this `error` frame END the turn on screen? (Third review SB8.) The
 * daemon marks every error that is not the reply's end `ends: false` — a
 * line, while the reply keeps running until its own `done` or error. An
 * unmarked frame is the reply's end, a Send refused before it started, or a
 * frame from an older daemon, which marks nothing: those read as before —
 * every error ends the turn except a dictation's, a withdrawn answer's and a
 * refused "Allow all page actions" (the three it already kept running).
 */
const ERRORS_THAT_KEEP_THE_TURN: readonly string[] = ["withdrawn", "risk_card_all"];

export function errorEndsTurn(payload: Record<string, unknown>): boolean {
  if (typeof payload["ends"] === "boolean") return payload["ends"];
  const reason = typeof payload["reason"] === "string" ? payload["reason"] : "";
  return !reason.startsWith("voice") && !ERRORS_THAT_KEEP_THE_TURN.includes(reason);
}

function say(who: string, text: string, autoScroll = true, countTurn = true): HTMLElement {
  const node = document.createElement("p");
  node.className = "turn";
  node.dataset["who"] = who;
  node.textContent = text;
  el.transcript?.appendChild(node);
  if (countTurn && (who === "you" || who === "jarvis")) {
    lastPaintedTurns += 1;
  }
  if (autoScroll) el.transcript?.scrollTo({ top: el.transcript.scrollHeight });
  return node;
}

// FE-P1-9: coalesce streamed delta DOM writes + scroll updates to at most
// once per animation frame and only auto-scroll when the reader is already
// at/near the bottom, avoiding per-delta reflow and scroll-yank.
const BOTTOM_SLACK_PX = 32;
let pendingDelta = "";
let deltaFrame: number | null = null;
let deltaFollow = true;

function isTranscriptAtBottom(): boolean {
  const node = el.transcript;
  if (!node) return true;
  return node.scrollHeight - node.scrollTop - node.clientHeight <= BOTTOM_SLACK_PX;
}

function discardPendingDelta(): void {
  if (deltaFrame !== null) {
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(deltaFrame);
    deltaFrame = null;
  }
  pendingDelta = "";
}

function flushPendingDelta(): void {
  if (deltaFrame !== null) {
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(deltaFrame);
    deltaFrame = null;
  }
  if (!pendingDelta) return;
  const chunk = pendingDelta;
  pendingDelta = "";
  if (!streaming) return;
  const follow = deltaFollow && isTranscriptAtBottom();
  streaming.textContent = (streaming.textContent ?? "") + chunk;
  if (follow) el.transcript?.scrollTo({ top: el.transcript.scrollHeight });
}

function queueDelta(chunk: string): void {
  if (!chunk) return;
  if (!pendingDelta) deltaFollow = isTranscriptAtBottom();
  pendingDelta += chunk;
  if (deltaFrame !== null) return;
  if (typeof requestAnimationFrame === "function") {
    deltaFrame = requestAnimationFrame(() => {
      deltaFrame = null;
      flushPendingDelta();
    });
  } else {
    flushPendingDelta();
  }
}

// --- the work, folded (v1.270.0) ----------------------------------------------

/**
 * The block a turn's steps fold into: one collapsed <details> per turn, its
 * summary the latest step while the turn runs ("Working · Clicking 'Next'…")
 * and the count once it ends ("4 steps"). The user expands it if they choose.
 * "The specific detail of the process should go behind a thinking word."
 */
function ensureWork(): HTMLDetailsElement {
  if (work) return work;
  const block = document.createElement("details");
  block.className = "work";
  block.dataset["live"] = "true";
  // v1.353.0 (G53): when this turn was sent, so the folded line can say how
  // long it took. Absent for a turn this panel did not send (reopened while it
  // ran) — the line then says no time rather than a time it cannot know.
  if (turnStartedAt > 0) block.dataset["started"] = String(turnStartedAt);
  block.appendChild(document.createElement("summary"));
  el.transcript?.appendChild(block);
  work = block;
  stepCount = 0;
  return block;
}

/**
 * How long, in the app's own words (v1.353.0, G53) — the SAME rule as the
 * chat receipt's `secondsText` (dashboard/components/chat/TurnReceipt.tsx):
 * "4.2 s" under ten seconds, "12 s" under a minute, then "3 min 5 s". The
 * add-on cannot import the dashboard, so the rule is restated here and the
 * runtime test compares the two on the same numbers.
 */
export function durationWords(ms: number | null | undefined): string | null {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return null;
  const s = ms / 1000;
  if (s < 10) return `${s.toFixed(1)} s`;
  if (s < 60) return `${Math.round(s)} s`;
  const whole = Math.round(s);
  const min = Math.floor(whole / 60);
  const rest = whole % 60;
  return rest ? `${min} min ${rest} s` : `${min} min`;
}

/**
 * The label a finished block shows: how much work it holds, how much of it
 * FAILED and how long the turn took — "4 steps · 1 failed · 12 s"
 * (v1.353.0, G53; it used to be only "4 steps", so a click that failed was
 * amber inside the fold and invisible on it). A count of zero failures is not
 * said, and no time is said when the turn's start is not known.
 */
export function workSummary(steps: number, failed = 0, ms: number | null = null): string {
  const parts = [`${steps} ${steps === 1 ? "step" : "steps"}`];
  if (failed > 0) parts.push(`${failed} failed`);
  const took = durationWords(ms);
  if (took) parts.push(took);
  return parts.join(" · ");
}

/**
 * One step, in words. A `finished` frame for a step that is still `started`
 * rewrites that step's line instead of adding a second one, so a click reads
 * "Clicking 'Next' — done." on one row rather than two.
 */
function step(name: string, text: string, status: string, ok: boolean | null): void {
  const block = ensureWork();
  let row: HTMLElement | null = null;
  if (status === "finished") {
    const open = Array.from(block.querySelectorAll<HTMLElement>('.step[data-status="started"]')).filter(
      (n) => n.dataset["name"] === name,
    );
    row = open[open.length - 1] ?? null;
  }
  if (!row) {
    row = document.createElement("div");
    row.className = "step";
    row.dataset["name"] = name;
    block.appendChild(row);
    stepCount += 1;
  }
  row.dataset["status"] = status === "finished" ? "finished" : "started";
  if (ok !== null) {
    row.dataset["ok"] = ok ? "true" : "false";
  }
  row.textContent = text;
  const summary = block.querySelector("summary");
  if (summary) {
    summary.textContent = `Working · ${text}`;
  }
  el.transcript?.scrollTo({ top: el.transcript.scrollHeight });
}

/** The turn ended: the block stops being live and its summary becomes the count
 *  (v1.353.0, G53: with the failed steps and the time; `data-failed` turns the
 *  folded line amber in sidepanel.html, so a failure is seen without opening). */
function finishWork(): void {
  const block = work;
  turnStartedAt = 0;
  if (!block) return;
  block.dataset["live"] = "false";
  const failed = block.querySelectorAll('.step[data-ok="false"]').length;
  const started = Number(block.dataset["started"] ?? "");
  const ms = Number.isFinite(started) && started > 0 ? Math.max(0, Date.now() - started) : null;
  if (failed > 0) {
    block.dataset["failed"] = String(failed);
  }
  const summary = block.querySelector("summary");
  if (summary) {
    summary.textContent = workSummary(stepCount, failed, ms);
  }
  work = null;
  stepCount = 0;
}

/**
 * v1.433.0: the technical text behind a failure, folded under "Details" — the
 * same quiet fold the steps use. The error line above it says what happened in
 * plain words; this is for whoever wants the exact message.
 */
function technicalDetails(text: string): HTMLDetailsElement {
  const block = document.createElement("details");
  block.className = "work";
  block.dataset["kind"] = "technical";
  const summary = document.createElement("summary");
  summary.textContent = "Details";
  block.appendChild(summary);
  const body = document.createElement("div");
  body.className = "technical";
  body.textContent = text;
  block.appendChild(body);
  el.transcript?.appendChild(block);
  return block;
}

/** Empty the transcript (a new conversation); the off-state line stays. */
function clearTranscript(): void {
  discardPendingDelta();
  for (const node of Array.from(el.transcript?.querySelectorAll(".turn, .work") ?? [])) {
    node.remove();
  }
  streaming = null;
  streamingCounted = false;
  work = null;
  stepCount = 0;
  lastPaintedTurns = 0;
  lastPaintedLive = "";
  pendingSteers.clear();
}

/** P1-7: reconciliation state for `paintHistory` across socket reconnects. */
let needsHistorySync = false;
let lastPaintedTurns = 0;
let lastPaintedLive = "";
/** Whether the current `streaming` bubble incremented `lastPaintedTurns`. */
let streamingCounted = false;

/** Read-only snapshot for tests verifying history reconciliation & turn count accuracy. */
export function _historyDebugState(): {
  needsHistorySync: boolean;
  lastPaintedTurns: number;
  lastPaintedLive: string;
} {
  return { needsHistorySync, lastPaintedTurns, lastPaintedLive };
}

/**
 * Pure decision helper (P1-7): should `paintHistory` reconcile the transcript
 * from the daemon's authoritative `history` frame rather than skipping it?
 * True on empty transcript, after a reconnect (`needsSync`), when the daemon
 * holds more turns than painted (completed turns missed while disconnected),
 * or when the live turn snapshot changed (missed deltas or finished turn).
 */
export function shouldReconcileHistory(args: {
  hasExistingNodes: boolean;
  needsSync: boolean;
  incomingTurns: number;
  paintedTurns: number;
  incomingLiveSig: string;
  paintedLiveSig: string;
  currentlyRunning?: boolean;
}): boolean {
  if (!args.hasExistingNodes) return true;
  if (args.needsSync) return true;
  if (args.incomingTurns > args.paintedTurns) return true;
  if (args.incomingLiveSig && !args.currentlyRunning) return true;
  if (args.incomingLiveSig !== args.paintedLiveSig && args.paintedLiveSig !== "") return true;
  return false;
}

/**
 * The conversation the daemon holds. Paints into an empty transcript on reopen,
 * and reconciles missed deltas / completed turns after a reconnect (P1-7)
 * while remaining a no-op on ordinary tab switches when nothing changed.
 */
function paintHistory(payload: Record<string, unknown>): void {
  // Third review SB3: the conversation this panel shows could not be carried on
  // (its chat was deleted in Iron Jarvis, or could not be read after a
  // restart). Read before inspecting existing DOM nodes and painted AFTER any
  // reconciliation clear so `clearTranscript()` never wipes the notice.
  const notice = typeof payload["notice"] === "string" ? (payload["notice"] as string) : "";
  const rawTurns = Array.isArray(payload["turns"])
    ? (payload["turns"] as Array<Record<string, unknown>>)
    : [];
  const turns = rawTurns.filter((t) => typeof t["text"] === "string" && (t["text"] as string).length > 0);
  // v1.339.0: the turn still running when this panel was reopened — its
  // question and the answer so far. The deltas that follow extend that answer.
  const live = (payload["live"] ?? null) as { question?: unknown; answer?: unknown } | null;
  const question = live && typeof live.question === "string" ? live.question : "";
  const answer = live && typeof live.answer === "string" ? live.answer : "";
  const liveSig = question ? `${question}\0${answer}` : "";
  const hasExisting = Boolean(el.transcript?.querySelector(".turn, .work"));
  if (turns.length === 0 && !question) {
    needsHistorySync = false;
    if (notice) say("tool", notice);
    return;
  }
  const reconcile = shouldReconcileHistory({
    hasExistingNodes: hasExisting,
    needsSync: needsHistorySync,
    incomingTurns: turns.length,
    paintedTurns: lastPaintedTurns,
    incomingLiveSig: liveSig,
    paintedLiveSig: lastPaintedLive,
    currentlyRunning: turnState() === "running",
  });
  needsHistorySync = false;
  if (!reconcile) {
    if (notice) say("tool", notice);
    return;
  }
  if (hasExisting) {
    clearTranscript();
  }
  if (notice) say("tool", notice);
  for (const turn of turns) {
    const text = turn["text"] as string;
    say(turn["role"] === "user" ? "you" : "jarvis", text);
  }
  lastPaintedTurns = turns.length;
  lastPaintedLive = liveSig;
  if (question) {
    // Live bubbles are not yet part of completed `turns`, so do not inflate
    // `lastPaintedTurns` (keeps `incomingTurns > paintedTurns` accurate).
    say("you", question, true, false);
    streaming = answer ? say("jarvis", answer, true, false) : null;
    streamingCounted = false;
    setTurn(true);
  } else {
    streaming = null;
    streamingCounted = false;
    setTurn(false);
  }
}

/** The switch, painted from the daemon's `state` frame — a fact, not a wish. */
function paintAuto(on: boolean): void {
  el.auto?.setAttribute("aria-checked", on ? "true" : "false");
  document.body.dataset["auto"] = on ? "on" : "off";
}

/**
 * Third review SB12 (decision G20): the header's "Local only" pill. With "Start
 * new chats local only" on, this sidebar's replies and its dictation stay on
 * this PC or your own network; the pill says so (the setting is changed in
 * Iron Jarvis, so this is a fact, not a switch). Made here, beside the "Tab
 * allowed" pill, so the page needs nothing new.
 */
export const LOCAL_ONLY_PILL_ID = "local-only";
export const LOCAL_ONLY_PILL_TITLE =
  "Start new chats local only is on in Iron Jarvis, so replies and dictation here stay on this PC or your own network.";

function localOnlyPill(): HTMLElement | null {
  const found = document.getElementById(LOCAL_ONLY_PILL_ID);
  if (found) return found;
  const anchor = el.tabAllowed;
  if (!anchor?.parentElement) return null;
  const pill = document.createElement("span");
  pill.className = "pill";
  pill.id = LOCAL_ONLY_PILL_ID;
  pill.hidden = true;
  pill.textContent = "Local only";
  pill.title = LOCAL_ONLY_PILL_TITLE;
  anchor.insertAdjacentElement("afterend", pill);
  return pill;
}

function paintLocalOnly(on: boolean): void {
  const pill = localOnlyPill();
  if (pill) pill.hidden = !on;
}

/**
 * Third review SB1 + C2-26: the add-on's connection to Iron Jarvis as last
 * painted (`null` before the first), plus whether Browser access was active.
 * When it comes back after a drop OR when Browser access flips from off
 * (`active: false`) to active (`active: true`), the panel opens again so Iron
 * Jarvis sends authoritative history, models, skills, `local_only`, and
 * `auto_allow`.
 */
let lastBridgeState: string | null = null;
let lastBridgeActive: boolean | null = null;
/** Declared here so `paintStatus` can clear an in-flight save without a TDZ hazard. */
let recording: RecordingPanel | null = null;

export function paintStatus(status: BridgeStatus): void {
  const before = lastBridgeState;
  const beforeActive = lastBridgeActive;
  const isActive = status.active !== false;
  lastBridgeState = status.state;
  lastBridgeActive = isActive;
  if (status.state !== "connected" || !isActive) {
    // C5-C5: reset active dictation and any in-flight recording save when the
    // bridge leaves "connected" or Browser access turns off so neither control
    // wedges waiting for a final event from a dead socket.
    const inactive = status.state === "connected" && !isActive;
    if (voiceState !== "idle") {
      const wasTranscribing = voiceState === "transcribing";
      resetVoice();
      say(
        "error",
        inactive
          ? wasTranscribing
            ? "Browser access was turned off before dictation finished. Turn it back on and try again."
            : "Dictation stopped because Browser access was turned off."
          : wasTranscribing
            ? "Connection to Iron Jarvis was lost before dictation finished. Try again once reconnected."
            : "Dictation stopped because Iron Jarvis is not connected.",
      );
    }
    recording?.onConnectionLost(inactive);
  }
  if (
    status.state === "connected" &&
    isActive &&
    before !== null &&
    (before !== "connected" || beforeActive === false)
  ) {
    // P1-7 / C2-26: mark transcript dirty so the upcoming history frame
    // reconciles any missed deltas or completed turns from while the socket
    // was down OR while Browser access was switched off.
    needsHistorySync = true;
    // The same one sender as the mount's and a tab switch's open (SB4).
    sendOpen().catch(() => false);
  }
  const view = describe(status);
  if (el.state) {
    el.state.dataset["tone"] = view.tone;
  }
  if (el.word) {
    el.word.textContent = view.word;
  }
  if (el.note) {
    el.note.textContent = view.note;
  }
  if (el.access) {
    // The real mode when the daemon reported one, and an explicit "Unknown"
    // otherwise. An older daemon sends `browser.ready` with no `access` at all, and
    // a bare placeholder sitting where a mode belongs reads AS the mode.
    el.access.textContent = accessWord(status.access);
    // v1.267.0: what the mode MEANS lives in the pill's tooltip, not in a
    // paragraph under the header — "not too much in the way of instruction".
    el.access.title = modeHint(status.access);
  }
  // The empty state is driven by the SAME string the header prints from, so the
  // panel cannot offer a composer while its own header says access is off.
  document.body.dataset["access"] = status.access || "unknown";
  if (el.toggle) {
    // No label means no action, so the button is not drawn at all rather than
    // offering something that would do nothing. `hidden` and not display, so
    // re-showing it needs no style bookkeeping.
    el.toggle.textContent = view.toggle;
    el.toggle.hidden = view.toggle === "";
  }
  if (el.grant) {
    // v1.274.0 / C2-26: connected and active, but no site grant — hide while
    // Browser access is off (`status.active === false`).
    el.grant.hidden = !(status.state === "connected" && isActive && !status.hostPermission);
  }
}

/**
 * Put a card up. `floor` (third review SB6, decision G18): a RISK card (a
 * payment or password field, a destructive word, a flagged page) offers "Allow
 * once" and "Deny" only. "Allow all page actions" would allow that risky action
 * and turn the switch on for every tab in one press; the daemon refuses that
 * answer for such a card too.
 *
 * `note` (fourth review C-BS-1): one line under a card Auto-allow does not
 * answer (a Local only card: "Local only is on, so every page action asks
 * first. Auto-allow does not cover it."). Empty: no line.
 */
function showApproval(id: string, text: string, floor: boolean, note = ""): void {
  pendingApprovalId = id;
  lastCard = { id, text, note };
  if (el.approvalText) {
    el.approvalText.textContent = text;
  }
  if (el.approvalNote) {
    el.approvalNote.textContent = note;
    el.approvalNote.hidden = note === "";
  }
  if (el.approveAlways) {
    el.approveAlways.hidden = floor;
  }
  if (el.approval) {
    el.approval.hidden = false;
  }
}

function clearApproval(): void {
  pendingApprovalId = "";
  if (el.approval) {
    el.approval.hidden = true;
  }
}

// --- "Point at it" (v1.400.9) -------------------------------------------------

/** The element the user pointed at and the tab it is in, until the next Send. */
export interface Pointed {
  tab_id: number;
  element: Record<string, unknown>;
}

let pointed: Pointed | null = null;

/**
 * What the chip and the user's bubble say about a pointed element, from what
 * the picker read: "button 'Submit'", "textbox 'Email'", "a table". Page words,
 * bounded — the chip is `textContent`, never markup.
 */
export function pointedWords(element: Record<string, unknown>): string {
  const clip = (value: unknown, n: number): string => {
    const text = String(value ?? "").replace(/\s+/g, " ").trim();
    return text.length > n ? text.slice(0, n - 1) + "…" : text;
  };
  const role = clip(element["role"], 30);
  const name = clip(element["name"], 60) || clip(element["text"], 60);
  const tag = clip(element["tag"], 20);
  const kind = role || (tag ? `${tag} element` : "element");
  return name ? `${kind} '${name}'` : `a ${kind}`;
}

/** What a pick that could not start says, by the add-on's own refusal code. */
export function pickRefusal(code: string, reason = ""): string {
  if (reason === "popup") {
    return "A pop-up on the page is in the way. Close it, then point again.";
  }
  if (code === "PERMISSION_DENIED") {
    return "Pointing needs site access in this browser. Press Grant site access, then try again.";
  }
  if (code === "UNSUPPORTED_PAGE") {
    return "This page is closed to add-ons (a browser page or an add-on store), so there is nothing to point at here.";
  }
  if (code === "PAGE_FAILED_TO_LOAD") {
    return "This page did not load, so there is nothing to point at yet.";
  }
  return "Could not start pointing in this tab.";
}

function paintPointed(): void {
  const on = pointed !== null;
  if (el.pointed) {
    el.pointed.hidden = !on;
  }
  if (el.pointedText) {
    el.pointedText.textContent = on && pointed ? `Pointing at ${pointedWords(pointed.element)}` : "";
  }
}

function setPicking(on: boolean): void {
  document.body.dataset["picking"] = on ? "on" : "off";
}

async function startPicking(): Promise<void> {
  let windowId: number | undefined;
  try {
    windowId = (await chrome.windows?.getCurrent?.())?.id;
  } catch {
    windowId = undefined;
  }
  type PickReply = { started?: boolean; code?: string; reason?: string } | null;
  let reply: PickReply;
  try {
    reply = (await chrome.runtime.sendMessage({ kind: "pick_element", windowId })) as PickReply;
  } catch {
    reply = null;
  }
  if (reply?.started) {
    setPicking(true);
    return;
  }
  setPicking(false);
  say("error", pickRefusal(String(reply?.code ?? ""), String(reply?.reason ?? "")));
}

function cancelPicking(): void {
  if (document.body.dataset["picking"] === "on") {
    void chrome.runtime.sendMessage({ kind: "pick_cancel" }).catch(() => {});
  }
  setPicking(false);
}

// --- talking to the worker --------------------------------------------------

/**
 * Post one panel action and report whether it actually left the browser.
 *
 * The worker answers `{sent: false}` when the socket is down or unpaired, and the
 * caller SAYS SO. A panel that painted the user's question into the transcript and
 * then sent nothing is a panel that looks like it is thinking forever.
 */
/** What a press says when it did not reach Iron Jarvis (Send's own sentence). */
const NOT_CONNECTED = "That did not reach Iron Jarvis — this browser is not connected.";

/**
 * Third review SB13: this panel's own name for its window. Every sidebar window
 * talks over the add-on's ONE socket, so the daemon tells them apart only by
 * this: a window closing stops the reply only when no other window is open.
 * New for every page load; never stored.
 */
const PANEL_WINDOW = `w_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;

async function post(action: string, params: Record<string, unknown> = {}): Promise<boolean> {
  try {
    const reply = (await chrome.runtime.sendMessage({
      kind: "panel_action",
      action,
      params,
    })) as { sent?: boolean } | null;
    return Boolean(reply?.sent);
  } catch {
    return false;
  }
}

async function refresh(): Promise<void> {
  let status: BridgeStatus;
  try {
    status = (await chrome.runtime.sendMessage({ kind: "status" })) as BridgeStatus;
  } catch {
    // The worker was evicted and has not woken yet. The message above is itself what
    // wakes it, so the next refresh works; saying so beats a blank header.
    paintStatus({
      state: "offline",
      paired: false,
      hostPermission: false,
      active: true,
      access: "",
      lastError: "Waking up. Reopen this panel.",
      pendingCommands: 0,
    });
    return;
  }
  paintStatus(status);
}

// --- the frames the daemon sends -------------------------------------------

/**
 * Apply one `browser.panel_event`.
 *
 * Exported so the shape of the state machine is readable in one place: every event
 * name in `ALL_PANEL_EVENTS` has a branch, and an unknown one is a newer daemon,
 * which is reported rather than swallowed.
 */
export function applyPanelEvent(event: string, payload: Record<string, unknown>): void {
  const text = typeof payload["text"] === "string" ? (payload["text"] as string) : "";
  switch (event) {
    case PANEL_EVENT_STATE: {
      // The daemon is the only thing that knows whether a turn is running: the panel
      // may have been opened halfway through one, in a window that never sent it.
      setTurn(payload["running"] === true);
      if (payload["running"] !== true) {
        flushPendingDelta();
        streaming = null;
        streamingCounted = false;
      }
      // v1.266.0: whether the tab the user is looking at holds an approval grant.
      // Absent (an older daemon) reads as not allowed — the line stays hidden.
      if (el.tabAllowed) {
        el.tabAllowed.hidden = payload["tab_allowed"] !== true;
      }
      // v1.270.0: the one switch. Absent (an older daemon) reads as off.
      paintAuto(payload["auto_allow"] === true);
      // Third review SB12 (decision G20): "Start new chats local only" covers
      // this sidebar. Absent (an older daemon) reads as not said.
      paintLocalOnly(payload["local_only"] === true);
      // Third review SB6: the card's "Allow all page actions" is remembered
      // only once the daemon says the switch did turn on.
      if (allowAllPending && payload["auto_allow"] === true) {
        allowAllPending = false;
        void rememberAuto(true);
      }
      return;
    }
    case PANEL_EVENT_HISTORY: {
      paintHistory(payload);
      return;
    }
    case PANEL_EVENT_MODELS: {
      paintModels(payload);
      const voice = (payload["voice"] ?? {}) as { available?: unknown; hint?: unknown };
      voiceAvailable = voice.available === true;
      voiceHint = typeof voice.hint === "string" ? voice.hint : "";
      refreshComposer();
      return;
    }
    case PANEL_EVENT_TRANSCRIPT: {
      applyTranscript(payload);
      return;
    }
    case PANEL_EVENT_SKILLS: {
      // v1.454.0: the skills the "/" list offers (the chat composer's own rows).
      skillRows = skillsFrom(payload);
      refreshSkillMenu();
      return;
    }
    case PANEL_EVENT_RECORDED: {
      // v1.458.0: the answer to saving a recorded task.
      recording?.onRecorded(payload);
      return;
    }
    case PANEL_EVENT_DELTA: {
      setTurn(true);
      if (!streaming) {
        deltaFollow = isTranscriptAtBottom();
        streaming = say("jarvis", "", deltaFollow, true);
        streamingCounted = true;
      }
      queueDelta(text);
      return;
    }
    case PANEL_EVENT_RESET: {
      // v1.433.0: the daemon took back the words of the answer being written (a
      // reply rewritten into your language, a tool call the model wrote as
      // text, a final reply that does not continue what was shown). The bubble
      // goes; the deltas that follow start a new one in its place.
      discardPendingDelta();
      if (streaming && streamingCounted) {
        lastPaintedTurns = Math.max(0, lastPaintedTurns - 1);
      }
      streaming?.remove();
      streaming = null;
      streamingCounted = false;
      return;
    }
    case PANEL_EVENT_TOOL: {
      setTurn(true);
      const name = typeof payload["name"] === "string" ? (payload["name"] as string) : "a tool";
      flushPendingDelta();
      streaming = null;
      streamingCounted = false;
      if (name === "route") {
        // A failover or the mock answered: accountability stays a visible line
        // (v1.267.0), never folded away with the steps.
        say("tool", text || name);
        return;
      }
      // v1.270.0: a step goes behind the "Working" line, expandable.
      const status = typeof payload["status"] === "string" ? (payload["status"] as string) : "started";
      const ok = typeof payload["ok"] === "boolean" ? (payload["ok"] as boolean) : null;
      step(name, text || name, status, ok);
      return;
    }
    case PANEL_EVENT_APPROVAL: {
      const id = typeof payload["id"] === "string" ? (payload["id"] as string) : "";
      // Third review SB6: the daemon marks a risk card `floor`; absent (an
      // ordinary card, or an older daemon) reads as ordinary.
      // Fourth review C-BS-1: a card Auto-allow does not answer (Local only)
      // carries one line saying so; absent (an older daemon) draws none.
      const note = typeof payload["note"] === "string" ? (payload["note"] as string) : "";
      showApproval(id, text || "Jarvis wants to act on this page.", payload["floor"] === true, note);
      return;
    }
    case PANEL_EVENT_STEERED: {
      // The note LANDED. Until this frame arrives it is shown as pending, because
      // the turn takes a steer at its next step and only the daemon knows when that
      // happened — telling the user it landed early is the one lie this costs.
      const id = typeof payload["id"] === "string" ? (payload["id"] as string) : "";
      const node = pendingSteers.get(id) ?? null;
      if (node) {
        node.dataset["pending"] = "false";
        node.textContent = `Steer: ${payload["text"] ?? node.dataset["text"] ?? ""}`;
        pendingSteers.delete(id);
      }
      return;
    }
    case PANEL_EVENT_DONE: {
      setTurn(false);
      flushPendingDelta();
      streaming = null;
      streamingCounted = false;
      clearApproval();
      finishWork();
      // Third review SB13: a reply that was stopped says so — in every window,
      // including one that did not press Stop and would otherwise read it as
      // finished.
      if (payload["reason"] === "stopped") {
        say("tool", "Stopped.");
      }
      // A turn that ended without consuming a steer never will. Saying so is the
      // whole reason the note was marked pending in the first place.
      for (const [id, node] of pendingSteers) {
        node.textContent = `${node.dataset["text"] ?? ""} — not taken; the turn ended first`;
        node.dataset["pending"] = "false";
        pendingSteers.delete(id);
      }
      return;
    }
    case PANEL_EVENT_ERROR: {
      const reason = typeof payload["reason"] === "string" ? (payload["reason"] as string) : "";
      if (reason.startsWith("voice")) {
        // A dictation that could not happen: the box keeps what it had, the
        // microphone goes back to idle, and the sentence says what to do.
        resetVoice();
        say("error", text || "Iron Jarvis could not take dictation.");
        return;
      }
      if (reason === "withdrawn") {
        // Third review SB2: an answer pressed after Stop. The card goes, the
        // sentence says nothing was done; the reply's own `done` ends it.
        clearApproval();
        say("error", text);
        return;
      }
      if (reason === "risk_card_all") {
        // Third review SB6: "Allow all page actions" was refused for a risk
        // card. Nothing was done: the card stays up and the reply keeps
        // waiting on it; the sentence says what to press.
        allowAllPending = false;
        if (pendingApprovalId === "" && lastCard) {
          // The press hid it once it was sent; put the same card back.
          showApproval(lastCard.id, lastCard.text, true, lastCard.note);
        }
        say("error", text);
        return;
      }
      // Third review SB10: Iron Jarvis refused THIS window's Send. Its bubble
      // goes and its words go back into the box; the line below says why.
      if (
        payload["send_refused"] === true &&
        payload["window"] === PANEL_WINDOW &&
        lastSend !== null
      ) {
        takeBack(lastSend);
      }
      flushPendingDelta();
      streaming = null;
      streamingCounted = false;
      // Third review SB8: only an error that ENDS the reply ends the turn here;
      // any other (an answer that came too late, a refused second Send) is a
      // line, and the reply stays running until its own end frame.
      if (errorEndsTurn(payload)) {
        setTurn(false);
        clearApproval();
        finishWork();
      }
      say("error", text || "Iron Jarvis could not finish that.");
      // v1.433.0: the line says it in plain words; the exact message, when the
      // daemon sent one, is folded beneath it.
      const technical = typeof payload["technical"] === "string" ? (payload["technical"] as string) : "";
      if (technical) {
        technicalDetails(technical);
        el.transcript?.scrollTo({ top: el.transcript.scrollHeight });
      }
      return;
    }
    default:
      say("error", `Iron Jarvis sent something this add-on does not understand (${event}).`);
      return;
  }
}

chrome.runtime.onMessage.addListener((message: unknown, sender?: chrome.runtime.MessageSender) => {
  // C9-C9: reject messages from web-page content scripts (`sender.tab`) or
  // foreign/non-extension contexts before handling any panel event, status,
  // mic permission, pick, or recording update.
  if (sender?.tab) return;
  const ownId = chrome.runtime?.id;
  if (sender && "id" in sender && ownId && sender.id !== ownId) return;
  const ownPrefix =
    typeof chrome.runtime?.getURL === "function"
      ? chrome.runtime.getURL("")
      : ownId
        ? `chrome-extension://${ownId}/`
        : "";
  if (
    sender &&
    typeof sender.url === "string" &&
    sender.url !== "" &&
    ownPrefix &&
    !sender.url.startsWith(ownPrefix)
  ) {
    return;
  }
  const ownOrigin = ownId ? `chrome-extension://${ownId}` : "";
  if (
    sender &&
    typeof sender.origin === "string" &&
    sender.origin !== "" &&
    ownOrigin &&
    sender.origin !== ownOrigin
  ) {
    return;
  }
  // Read the discriminant as a plain string first: this arrives from another
  // context, so it is untrusted input rather than a value TypeScript has narrowed.
  const body = (message ?? {}) as { kind?: string; event?: string; payload?: unknown };
  if (body.kind === "panel_event") {
    const payload = (body.payload ?? {}) as Record<string, unknown>;
    applyPanelEvent(String(body.event ?? ""), payload);
    return;
  }
  if (body.kind === "panel_status") {
    void refresh();
    return;
  }
  if (body.kind === "pointed") {
    // v1.400.9: the user clicked the element they mean. It rides the next Send.
    const tab = (body as { tab_id?: unknown }).tab_id;
    const element = (body as { element?: unknown }).element;
    setPicking(false);
    if (typeof tab === "number" && element && typeof element === "object") {
      pointed = { tab_id: tab, element: element as Record<string, unknown> };
      paintPointed();
      el.ask?.focus();
    }
    return;
  }
  // v1.458.0: the recording's progress and end come from the WORKER only.
  if (body.kind && recording?.onWorkerMessage(String(body.kind), body as Record<string, unknown>)) {
    return;
  }
  if (body.kind === "pick_ended") {
    setPicking(false);
    return;
  }
  if (body.kind === "mic_permission") {
    // v1.272.0: the microphone page reported; the sidebar says so where the user
    // will look next.
    const granted = (body as { granted?: unknown }).granted === true;
    say(
      "tool",
      granted
        ? "Microphone allowed. Press the microphone to dictate."
        : "The microphone was not allowed. Press the microphone to try again.",
    );
  }
});

// --- the controls -----------------------------------------------------------

el.open?.addEventListener("click", () => {
  void chrome.runtime.sendMessage({ kind: "open_jarvis" });
});

el.grant?.addEventListener("click", () => {
  el.grant?.setAttribute("disabled", "true");
  void chrome.runtime
    .sendMessage({ kind: "request_host_permission" })
    .then(() => refresh())
    .finally(() => el.grant?.removeAttribute("disabled"));
});

el.toggle?.addEventListener("click", () => {
  el.toggle?.setAttribute("disabled", "true");
  void chrome.runtime
    .sendMessage({ kind: "toggle_connection" })
    .then(() => refresh())
    .finally(() => el.toggle?.removeAttribute("disabled"));
});

// v1.264.0: ENTER SENDS. The composer used to take Enter as a newline and only
// the button sent — "I need to physically click send". Enter now presses the
// button that fits the moment: Send when idle, Steer while a turn is running
// (Send is refused mid-turn anyway). Shift+Enter keeps the newline for people
// who want one. Exported so the contract is pinned without a real keyboard.
export function keyToPress(
  key: string,
  shift: boolean,
  running: boolean,
): "send" | "steer" | "stop" | null {
  // v1.277.0: ESC STOPS. While a turn runs, Escape presses Stop from the box
  // the user is already typing in — no reach for the button. Idle, it does
  // nothing (the box keeps its words; a key that emptied it would be a surprise).
  if (key === "Escape") return running ? "stop" : null;
  if (key !== "Enter" || shift) return null;
  return running ? "steer" : "send";
}

el.ask?.addEventListener("keydown", (event: KeyboardEvent) => {
  // v1.454.0: while the "/" list is open, the arrows move in it, Enter or Tab
  // picks, and Esc closes it — none of them reach the turn.
  if (skillMenuKey(event)) {
    event.preventDefault();
    return;
  }
  // The ONE place the running state is written is `setTurn` (the body attribute
  // the stylesheet reads), so it is the one place this reads it from.
  const press = keyToPress(event.key, event.shiftKey, document.body.dataset["turn"] === "running");
  if (!press) return;
  event.preventDefault();
  (press === "send" ? el.send : press === "steer" ? el.steer : el.stop)?.click();
});

/**
 * Third review SB10: the last Send this panel made, until another replaces it,
 * so a Send that did not go out, or that Iron Jarvis refused (still working, too
 * many messages, a model or skill it cannot use), takes back the bubble it drew
 * and puts the words back in the box. Nothing reads as sent that was not.
 */
interface LastSend {
  box: string;
  bubble: HTMLElement;
  point: Pointed | null;
  skill: string;
  startedAt: number;
}
let lastSend: LastSend | null = null;

/** SB10: undo a Send on screen: no bubble that reads as sent, the words back in the box. */
function takeBack(send: LastSend): void {
  if (lastSend === send) lastSend = null;
  if (turnStartedAt === send.startedAt) turnStartedAt = 0;
  send.bubble.remove();
  if (el.ask) {
    const now = el.ask.value;
    // Whatever was typed since stays, after the words that came back.
    el.ask.value = now.trim() ? `${send.box}\n${now}` : send.box;
  }
  // The message never left, so the element it pointed at is still meant.
  if (send.point && pointed === null) {
    pointed = send.point;
    paintPointed();
  }
  // And so is the skill.
  if (send.skill && !skillPick) {
    skillPick = send.skill;
    paintSkill();
  }
  refreshComposer();
}

function sendNow(): void {
  const box = el.ask?.value ?? "";
  let text = box.trim();
  // v1.454.0: the skill rides THIS Send — the one picked from the list, else a
  // message that starts with "/<a skill's exact name>" (the chat page's rule).
  let skill = skillPick;
  if (!skill) {
    const typed = typedSkill(text, skillRows);
    if (typed) {
      skill = typed.skill;
      text = typed.text;
    }
  }
  if (!text && !skill) {
    return;
  }
  closeSkillMenu();
  const you = say("you", text || `Use the skill “${skill}”`);
  if (skill) {
    const note = document.createElement("span");
    note.className = "pointed-note";
    note.textContent = `Skill: ${skill}`;
    you.appendChild(note);
    skillPick = "";
    paintSkill();
  }
  // v1.400.9: the pointed element rides THIS Send, then the chip clears.
  const point = pointed;
  // v1.400.9: a pick still running would keep the page's clicks; Send ends it.
  cancelPicking();
  if (point) {
    const note = document.createElement("span");
    note.className = "pointed-note";
    note.textContent = `Pointing at ${pointedWords(point.element)}`;
    you.appendChild(note);
    pointed = null;
    paintPointed();
  }
  if (el.ask) {
    el.ask.value = "";
  }
  setTurn(true);
  flushPendingDelta();
  streaming = null;
  finishWork();
  // v1.353.0 (G53): the turn starts now — the folded line's time reads from here.
  turnStartedAt = Date.now();
  const startedAt = turnStartedAt;
  // v1.267.0: the pick rides every Send; nothing is stored on the daemon for it.
  const pick = currentPick();
  const send: Record<string, unknown> = { text, window: PANEL_WINDOW, ...(pick ? pick : {}) };
  if (point) {
    send["pointed"] = { ...point.element, tab_id: point.tab_id };
  }
  if (skill) {
    send["skill"] = skill;
  }
  const mine: LastSend = { box, bubble: you, point, skill, startedAt };
  lastSend = mine;
  void post(PANEL_ACTION_SEND, send).then((sent) => {
    if (!sent) {
      // v1.353.0 (G53 review): no turn started, so no start time is kept —
      // another window's turn this panel later sees must not borrow it.
      // Third review SB10: the bubble goes and the words come back (`takeBack`).
      setTurn(false);
      takeBack(mine);
      say("error", "That did not reach Iron Jarvis — this browser is not connected.");
    }
  });
  refreshComposer();
}

// v1.269.0: ONE BUTTON, TWO JOBS. With nothing typed it is the microphone; the
// moment there are words it is the arrow. Decided from the box's CONTENT at the
// press, never from a cached mode — a value set by code (a test, a paste) must
// send too. While a dictation runs, the press stops it.
el.send?.addEventListener("click", () => {
  if (voiceState === "listening") {
    stopDictation();
    return;
  }
  const text = (el.ask?.value ?? "").trim();
  if (text || skillPick) {
    sendNow();
  } else {
    void startDictation();
  }
});

el.ask?.addEventListener("input", () => {
  refreshSkillMenu();
  refreshComposer();
});

el.stop?.addEventListener("click", () => {
  // The button is NOT flipped to idle here. Stop is a request the daemon answers
  // with `done`, and a panel that painted the turn as finished on the press would
  // be claiming an abort it cannot perform — a tool already running still finishes.
  // Third review SB5: said only once the press reached Iron Jarvis.
  void post(PANEL_ACTION_STOP).then((sent) => {
    if (!sent) {
      say("error", NOT_CONNECTED);
      return;
    }
    say("tool", "Stop requested. The step already running will finish.");
  });
});

el.steer?.addEventListener("click", () => {
  const text = (el.ask?.value ?? "").trim();
  if (!text || turnState() !== "running") {
    return;
  }
  steerSeq += 1;
  const id = `steer_${steerSeq}`;
  const node = say("steer", `Steer (pending): ${text}`);
  node.dataset["pending"] = "true";
  node.dataset["text"] = `Steer: ${text}`;
  pendingSteers.set(id, node);
  if (el.ask) {
    el.ask.value = "";
  }
  void post(PANEL_ACTION_STEER, { id, text }).then((sent) => {
    if (!sent) {
      node.dataset["pending"] = "false";
      node.textContent = `${node.dataset["text"] ?? ""} — not sent; this browser is not connected`;
      pendingSteers.delete(id);
    }
  });
});

/**
 * Third review SB5: answer the card on screen, and hide it only once the answer
 * reached Iron Jarvis. Not sent: the card stays (it was not answered and can be
 * answered once the browser is connected again) and the panel says why.
 */
function answerCard(action: string, extra: Record<string, unknown> = {}): Promise<boolean> {
  const id = pendingApprovalId;
  // Third review SB6: the answer names this window, so the daemon can tell a
  // newer add-on's press from an older one's.
  return post(action, { id, window: PANEL_WINDOW, ...extra }).then((sent) => {
    if (!sent) {
      say("error", NOT_CONNECTED);
      return false;
    }
    if (pendingApprovalId === id) clearApproval();
    return true;
  });
}

el.approve?.addEventListener("click", () => {
  void answerCard(PANEL_ACTION_APPROVE);
});

// v1.270.0: ALWAYS ALLOW, from the card: this action runs and the switch turns
// on; the daemon's next `state` frame paints the header. Third review SB6: ONE
// answer (`scope: "all"`) the daemon judges whole, never an Allow followed by
// the switch: on a risk card it is refused (the button is not drawn there
// either), so neither the action nor the switch happens. The switch is
// remembered only when the daemon says it turned on (`allowAllPending`).
el.approveAlways?.addEventListener("click", () => {
  allowAllPending = true;
  void answerCard(PANEL_ACTION_APPROVE, { scope: "all" }).then((sent) => {
    if (!sent) allowAllPending = false;
  });
});

// --- the one switch and the new conversation (v1.270.0) ------------------------

/** `chrome.storage.local` key for the switch as the user last set it in THIS browser. */
export const STORAGE_AUTO_KEY = "ij.panel.auto_allow";

/** The remembered setting, or null when the user has never touched the switch. */
let storedAuto: boolean | null = null;

async function loadAuto(): Promise<void> {
  try {
    const got = await chrome.storage?.local?.get(STORAGE_AUTO_KEY);
    const value = got?.[STORAGE_AUTO_KEY];
    storedAuto = typeof value === "boolean" ? value : null;
  } catch {
    storedAuto = null;
  }
}

/**
 * Third review SB4: send an `open` with the stored setting as it is NOW. The
 * setting is shared by every sidebar window of this browser, and a window that
 * read it once would re-send an old "on" with every tab switch after another
 * window turned it off. Read fresh before each open (and kept fresh by the
 * listener below); the daemon also never lets an open turn it back on.
 */
async function sendOpen(): Promise<boolean> {
  await loadAuto();
  return post(PANEL_ACTION_OPEN, openParams(storedAuto));
}

// Third review SB4: another window pressed the switch: this one holds the new
// value from now on. Guarded: the runtime test's stub has no `chrome.storage`.
chrome.storage?.onChanged?.addListener?.((changes, area) => {
  if (area !== "local" || !(STORAGE_AUTO_KEY in changes)) return;
  const value = changes[STORAGE_AUTO_KEY]?.newValue;
  storedAuto = typeof value === "boolean" ? value : null;
});

/**
 * What an `open` carries: the remembered switch setting, when there is one. The
 * daemon's flag dies with the browser session and with Forget; the user's
 * setting does not, so every open re-asserts it and the header paints the
 * daemon's answer.
 */
export function openParams(auto: boolean | null): Record<string, unknown> {
  const params: Record<string, unknown> = auto === null ? {} : { auto_allow: auto };
  // Third review SB13: which window this panel is, so a window closing stops
  // the reply only when no other one is open.
  params["window"] = PANEL_WINDOW;
  // Third review SB3: how many messages this panel shows, so a daemon that
  // restarted and cannot carry that conversation on says so instead of
  // answering the next question with no context.
  const shown = shownMessages();
  if (shown > 0) params["shown"] = shown;
  return params;
}

/** The questions and answers on screen (not steps, errors or notes). */
function shownMessages(): number {
  return el.transcript?.querySelectorAll('.turn[data-who="you"], .turn[data-who="jarvis"]').length ?? 0;
}

/** Remember the switch as the user set it, for every window of this browser. */
async function rememberAuto(on: boolean): Promise<void> {
  storedAuto = on;
  try {
    await chrome.storage?.local?.set({ [STORAGE_AUTO_KEY]: on });
  } catch {
    // No storage: the setting lasts for this panel's lifetime, which is still true.
  }
}

async function setAuto(on: boolean): Promise<void> {
  await rememberAuto(on);
  // Third review SB4: the press names its window (a newer add-on's own press).
  const sent = await post(PANEL_ACTION_AUTO_ALLOW, { on, window: PANEL_WINDOW });
  if (!sent) {
    say("error", "That did not reach Iron Jarvis — this browser is not connected.");
  }
}

el.auto?.addEventListener("click", () => {
  // The press asks for the OPPOSITE of what the header shows; the header then
  // changes only when the daemon's `state` frame says it did.
  void setAuto(el.auto?.getAttribute("aria-checked") !== "true");
});

el.reset?.addEventListener("click", () => {
  clearTranscript();
  void post(PANEL_ACTION_RESET).then((sent) => {
    if (!sent) {
      say("error", "That did not reach Iron Jarvis — this browser is not connected.");
    }
  });
});

el.deny?.addEventListener("click", () => {
  void answerCard(PANEL_ACTION_DENY);
});

// --- the composer button + dictation (v1.269.0) ---------------------------------

type VoiceState = "idle" | "starting" | "listening" | "transcribing";
let voiceState: VoiceState = "idle";
/** C5-C5: monotonic dictation session token so stale async post() callbacks
 *  cannot emit duplicate errors or reset a newer dictation session. */
let voiceGen = 0;
let voiceAvailable = false;
let voiceHint = "";
/** What the box held when dictation began; the transcript is appended to it. */
let dictationBase = "";
let voiceStream: MediaStream | null = null;
let voiceCtx: AudioContext | null = null;
let voiceProc: ScriptProcessorNode | null = null;

/** Which face the composer button shows, from the box's content and the voice state. */
export function composerMode(text: string, state: VoiceState, skill = false): "mic" | "send" | "stop" {
  if (state === "listening") return "stop";
  // v1.454.0: a picked skill is something to send even with the box empty.
  return text.trim() || skill ? "send" : "mic";
}

function refreshComposer(): void {
  const button = el.send;
  if (!button) return;
  const mode = composerMode(el.ask?.value ?? "", voiceState, skillPick !== "");
  button.dataset["mode"] = mode;
  document.body.dataset["voice"] = voiceState;
  // NEVER `disabled`: a click on a disabled button dispatches nothing (the
  // repository's own v1.251.0 lesson), and a microphone with no engine behind it
  // must still answer a press with the sentence that says what to connect. The
  // greyed look is a data attribute the stylesheet reads.
  button.disabled = false;
  button.dataset["voiceOff"] = mode === "mic" && !voiceAvailable ? "true" : "false";
  if (mode === "send") {
    button.title = "Send · Enter";
  } else if (mode === "stop") {
    button.title = "Stop listening";
  } else {
    button.title = voiceAvailable
      ? "Dictate — Iron Jarvis writes what you say into the box"
      : voiceHint || "Voice is not set up in Iron Jarvis yet.";
  }
}

function setVoiceState(state: VoiceState): void {
  voiceState = state;
  refreshComposer();
}

function currentVoiceState(): VoiceState {
  return voiceState;
}

function resetVoice(): void {
  voiceGen += 1;
  teardownAudio();
  resetDictationText();
  setVoiceState("idle");
}

function teardownAudio(): void {
  try {
    voiceProc?.disconnect();
  } catch {
    // already gone
  }
  voiceProc = null;
  voiceStream?.getTracks().forEach((t) => t.stop());
  voiceStream = null;
  void voiceCtx?.close().catch(() => {});
  voiceCtx = null;
}

/** The app's own downsampler: any input rate to 16 kHz mono PCM16 (little-endian). */
export function floatTo16kPCM(input: Float32Array, inRate: number): ArrayBuffer {
  let data = input;
  if (inRate !== 16000 && inRate > 0) {
    const ratio = inRate / 16000;
    const outLen = Math.floor(input.length / ratio);
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) out[i] = input[Math.floor(i * ratio)] || 0;
    data = out;
  }
  const pcm = new Int16Array(data.length);
  for (let i = 0; i < data.length; i++) {
    const s = Math.max(-1, Math.min(1, data[i] ?? 0));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return pcm.buffer;
}

function base64Of(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

async function startDictation(): Promise<void> {
  if (voiceState !== "idle") return;
  if (!voiceAvailable) {
    say("error", voiceHint || "Voice is not set up in Iron Jarvis yet.");
    return;
  }
  const media = navigator.mediaDevices;
  if (!media || typeof media.getUserMedia !== "function") {
    say("error", "No microphone is available to this panel.");
    return;
  }
  // C6-C4: claim the starting state and bump voiceGen BEFORE awaiting
  // getUserMedia so double-clicks cannot open duplicate streams and a
  // disconnect/reset during permission acquisition tears down the stream.
  const gen = ++voiceGen;
  setVoiceState("starting");
  let stream: MediaStream;
  try {
    stream = await media.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });
  } catch (err) {
    if (gen !== voiceGen || currentVoiceState() !== "starting") {
      return;
    }
    setVoiceState("idle");
    const name = err instanceof DOMException ? err.name : "";
    if (name === "NotAllowedError") {
      // v1.272.0: A SIDE PANEL CANNOT SHOW THE MICROPHONE PROMPT. Chromium
      // answers it with NotAllowedError and no prompt — "it doesn't say I have
      // permission without the ability to give it". The worker opens the
      // add-on's microphone page (a real tab, where the browser does ask); the
      // user allows there and presses the microphone here again.
      void chrome.runtime.sendMessage({ kind: "request_microphone" }).catch(() => {});
      say(
        "error",
        "Your browser has to ask you once before Iron Jarvis can use the microphone, and it " +
          "cannot ask inside this sidebar. A page just opened for that: allow the microphone " +
          "there, then press the microphone here again.",
      );
      return;
    }
    say("error", "The microphone could not be opened.");
    return;
  }
  if (gen !== voiceGen || currentVoiceState() !== "starting") {
    // Connection dropped, Browser access turned off, or dictation was reset
    // while getUserMedia was pending: release hardware tracks immediately.
    stream.getTracks().forEach((t) => t.stop());
    return;
  }
  type AC = typeof AudioContext;
  const Ctor: AC | undefined =
    (window as unknown as { AudioContext?: AC; webkitAudioContext?: AC }).AudioContext ??
    (window as unknown as { webkitAudioContext?: AC }).webkitAudioContext;
  if (!Ctor) {
    stream.getTracks().forEach((t) => t.stop());
    setVoiceState("idle");
    say("error", "This browser cannot capture audio here.");
    return;
  }
  let ctx: AudioContext;
  try {
    ctx = new Ctor({ sampleRate: 16000 });
  } catch {
    try {
      ctx = new Ctor();
    } catch {
      stream.getTracks().forEach((t) => t.stop());
      setVoiceState("idle");
      say("error", "This browser cannot capture audio here.");
      return;
    }
  }
  voiceStream = stream;
  voiceCtx = ctx;
  beginDictationText();
  setVoiceState("listening");
  const started = await post(PANEL_ACTION_VOICE, { op: "start" });
  if (gen !== voiceGen || currentVoiceState() !== "listening") {
    // C6-C4: connection dropped, dictation was reset, Stop was clicked (closing
    // ctx and entering "transcribing"), or a newer session started while `start`
    // was in flight: never touch a closed AudioContext or emit a stale error.
    return;
  }
  if (!started) {
    resetVoice();
    say("error", "That did not reach Iron Jarvis — this browser is not connected.");
    return;
  }
  const source = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  voiceProc = proc;
  proc.onaudioprocess = (e) => {
    if (gen !== voiceGen || voiceState !== "listening") return;
    const pcm = floatTo16kPCM(e.inputBuffer.getChannelData(0), ctx.sampleRate);
    if (pcm.byteLength) {
      void post(PANEL_ACTION_VOICE, { op: "chunk", pcm_b64: base64Of(pcm) }).then((sent) => {
        if (!sent && gen === voiceGen && voiceState === "listening") {
          resetVoice();
          say("error", "Dictation stopped because Iron Jarvis is not connected.");
        }
      });
    }
  };
  source.connect(proc);
  proc.connect(ctx.destination);
}

function stopDictation(): void {
  if (voiceState !== "listening") return;
  const gen = voiceGen;
  teardownAudio();
  setVoiceState("transcribing");
  void post(PANEL_ACTION_VOICE, { op: "stop" }).then((sent) => {
    if (!sent && gen === voiceGen && voiceState === "transcribing") {
      resetVoice();
      say("error", "That did not reach Iron Jarvis — this browser is not connected.");
    }
  });
}

/**
 * Third review SB14: what this dictation last wrote into the box, the words it
 * had heard then, words typed AFTER the dictated part while it ran, and the
 * heard words already counted into `dictationBase` (after an edit elsewhere in
 * the box). The box always reads base + heard + typed: a frame never replaces
 * what the person typed while the dictation ran.
 */
let dictationWritten = "";
let dictationHeard = "";
let dictationTyped = "";
let dictationConsumed = "";

/** SB14: no dictation writing the box. */
function resetDictationText(): void {
  dictationBase = "";
  dictationWritten = "";
  dictationHeard = "";
  dictationTyped = "";
  dictationConsumed = "";
}

/** SB14: a new dictation writes after what the box holds now. */
function beginDictationText(): void {
  dictationBase = el.ask?.value ?? "";
  dictationWritten = dictationBase;
  dictationHeard = "";
  dictationTyped = "";
  dictationConsumed = "";
}

/** SB14: `heard` without the words already counted into the box's own text. */
export function heardAfter(heard: string, consumed: string): string {
  if (!consumed) return heard;
  const said = heard.split(/\s+/).filter(Boolean);
  const kept = consumed.split(/\s+/).filter(Boolean);
  let n = 0;
  while (n < said.length && n < kept.length && said[n] === kept[n]) n++;
  return said.slice(n).join(" ");
}

/** The box's text: what came before, the dictated words, then what was typed after. */
export function dictatedBox(base: string, heard: string, typed: string): string {
  const head = base.replace(/\s+$/, "");
  const words = head && heard ? `${head} ${heard}` : head || heard;
  return words + typed;
}

/** SB14: the line for a dictation Iron Jarvis ended while the microphone was open. */
export const DICTATION_LIMIT_WORDS =
  "Dictation stopped: it reached the longest a dictation can be. What was heard is in the box.";
export const DICTATION_ENDED_WORDS = "Iron Jarvis ended the dictation. What was heard is in the box.";

/** Paint the dictation so far into the box; the final frame hands the box back. */
function applyTranscript(payload: Record<string, unknown>): void {
  if (payload["listening"] === true && voiceState === "idle") {
    // The daemon confirmed a start this panel did not initiate (a stale frame); ignore.
    return;
  }
  const text = typeof payload["text"] === "string" ? (payload["text"] as string) : "";
  const partial = typeof payload["partial"] === "string" ? (payload["partial"] as string) : "";
  const heard = [text, partial].filter((s) => s.trim()).join(" ").trim();
  if (el.ask && (heard || payload["final"] === true)) {
    // Third review SB14: never wipe what was typed while the dictation ran.
    const now = el.ask.value;
    if (now !== dictationWritten) {
      if (dictationWritten && now.startsWith(dictationWritten)) {
        // Typed after the dictated words: kept after them.
        dictationTyped += now.slice(dictationWritten.length);
      } else {
        // Edited elsewhere: the box as it is now is the base, and the words
        // already in it are not written a second time.
        dictationBase = now;
        dictationTyped = "";
        dictationConsumed = dictationHeard;
      }
    }
    el.ask.value = dictatedBox(dictationBase, heardAfter(heard, dictationConsumed), dictationTyped);
    dictationWritten = el.ask.value;
    dictationHeard = heard;
  }
  if (payload["final"] === true) {
    // Third review SB14: Iron Jarvis ended it (its size limit) while this
    // panel was still listening: the microphone is released and the line
    // says why. A dictation the person stopped already released it.
    const endedHere = voiceState === "listening";
    resetVoice();
    if (endedHere) say("tool", payload["limit"] === true ? DICTATION_LIMIT_WORDS : DICTATION_ENDED_WORDS);
    el.ask?.focus();
  } else {
    refreshComposer();
  }
}

// --- skills (v1.454.0) ------------------------------------------------------
//
// "I want to be able to use skills in the browser extension." The rows are the
// chat composer's "/" menu rows (the daemon's `skills` frame, from the same
// registry `GET /skills` reads). A skill picked here rides the next Send as
// `skill`, and the daemon applies it exactly as the chat page does. Typing
// "/<an exact skill name> words" and pressing Enter runs it too.

export interface SkillRow {
  name: string;
  description: string;
  argument_hint: string;
}

/** At most this many rows show in the "/" list at once. */
export const SKILL_MENU_MAX = 8;

/** The skills the daemon offered; empty until its `skills` frame arrives. */
let skillRows: SkillRow[] = [];
/** The skill picked for the next Send, or `""`. */
let skillPick = "";
/** The rows the list shows now, and which one Enter picks. */
let skillMatches: SkillRow[] = [];
let skillIndex = 0;

/** The `skills` frame's rows, read as untrusted input (the frame came over a socket). */
export function skillsFrom(payload: Record<string, unknown>): SkillRow[] {
  const raw = Array.isArray(payload["skills"]) ? (payload["skills"] as unknown[]) : [];
  const out: SkillRow[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const name = typeof row["name"] === "string" ? row["name"].trim() : "";
    if (!name) continue;
    out.push({
      name,
      description: typeof row["description"] === "string" ? row["description"] : "",
      argument_hint: typeof row["argument_hint"] === "string" ? row["argument_hint"] : "",
    });
  }
  return out;
}

/** The "/word" being typed when it is ALL the box holds, without the slash; else null. */
export function skillQuery(text: string): string | null {
  const m = /^\/([^\s/]*)$/.exec(text);
  return m ? (m[1] ?? "") : null;
}

/** The rows a query shows: names that start with it first, then names and descriptions holding it. */
export function matchSkills(rows: SkillRow[], query: string): SkillRow[] {
  const q = query.trim().toLowerCase();
  if (!q) return rows.slice(0, SKILL_MENU_MAX);
  const starts = rows.filter((r) => r.name.toLowerCase().startsWith(q));
  const inName = rows.filter((r) => !starts.includes(r) && r.name.toLowerCase().includes(q));
  const inDesc = rows.filter(
    (r) => !starts.includes(r) && !inName.includes(r) && r.description.toLowerCase().includes(q),
  );
  return [...starts, ...inName, ...inDesc].slice(0, SKILL_MENU_MAX);
}

/**
 * A message that starts with "/<a skill's exact name>" names that skill, and the
 * words after it are the message. Anything else (an unknown "/word", a path
 * such as "/etc/hosts") is just text — the chat page's own rule.
 */
export function typedSkill(text: string, rows: SkillRow[]): { skill: string; text: string } | null {
  const m = /^\/(\S+)(?:\s+([\s\S]*))?$/.exec(text.trim());
  if (!m) return null;
  const wanted = (m[1] ?? "").toLowerCase();
  const row = rows.find((r) => r.name.toLowerCase() === wanted);
  return row ? { skill: row.name, text: (m[2] ?? "").trim() } : null;
}

function skillMenuOpen(): boolean {
  return Boolean(el.skills && !el.skills.hidden);
}

function closeSkillMenu(): void {
  skillMatches = [];
  skillIndex = 0;
  if (el.skills) {
    el.skills.hidden = true;
    el.skills.textContent = "";
  }
  el.ask?.removeAttribute("aria-activedescendant");
}

function refreshSkillMenu(): void {
  const list = el.skills;
  if (!list) return;
  const query = skillQuery(el.ask?.value ?? "");
  const matches = query === null ? [] : matchSkills(skillRows, query);
  if (!matches.length) {
    closeSkillMenu();
    return;
  }
  skillMatches = matches;
  skillIndex = Math.min(skillIndex, matches.length - 1);
  list.textContent = "";
  matches.forEach((row, i) => {
    const item = document.createElement("li");
    item.id = `skill-option-${i}`;
    item.setAttribute("role", "option");
    item.setAttribute("aria-selected", i === skillIndex ? "true" : "false");
    item.dataset["skill"] = row.name;
    const name = document.createElement("span");
    name.textContent = `/${row.name}${row.argument_hint ? ` ${row.argument_hint}` : ""}`;
    item.appendChild(name);
    if (row.description) {
      const desc = document.createElement("span");
      desc.className = "skill-desc";
      desc.textContent = row.description;
      item.appendChild(desc);
    }
    // mousedown, not click: the box keeps its focus, so the caret stays put.
    item.addEventListener("mousedown", (event) => {
      event.preventDefault();
      pickSkill(row.name);
    });
    list.appendChild(item);
  });
  list.hidden = false;
  el.ask?.setAttribute("aria-activedescendant", `skill-option-${skillIndex}`);
}

function pickSkill(name: string): void {
  skillPick = name;
  if (el.ask) {
    el.ask.value = "";
  }
  closeSkillMenu();
  paintSkill();
  refreshComposer();
  el.ask?.focus();
}

function paintSkill(): void {
  if (el.skill) {
    el.skill.hidden = skillPick === "";
  }
  if (el.skillText) {
    el.skillText.textContent = skillPick ? `Skill: ${skillPick}` : "";
  }
}

/** The "/" list's own keys. True when the key was the list's (the caller stops it). */
function skillMenuKey(event: KeyboardEvent): boolean {
  if (!skillMenuOpen() || !skillMatches.length) return false;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    const step = event.key === "ArrowDown" ? 1 : -1;
    skillIndex = (skillIndex + step + skillMatches.length) % skillMatches.length;
    refreshSkillMenu();
    return true;
  }
  if ((event.key === "Enter" && !event.shiftKey) || event.key === "Tab") {
    const row = skillMatches[skillIndex] ?? skillMatches[0];
    if (row) pickSkill(row.name);
    return true;
  }
  if (event.key === "Escape") {
    closeSkillMenu();
    return true;
  }
  return false;
}

el.unskill?.addEventListener("click", () => {
  skillPick = "";
  paintSkill();
  refreshComposer();
  el.ask?.focus();
});

// --- the model (v1.267.0) ---------------------------------------------------

/** `chrome.storage.local` key for the model picked in THIS browser's sidebar. */
export const STORAGE_MODEL_KEY = "ij.panel.model";

interface ModelPick {
  provider: string;
  model: string;
}

interface ModelRow {
  provider: string;
  model: string;
  name?: string;
  available?: boolean;
}

/** The option label: the catalog's name when it has one, else the model id, then the provider. */
export function modelLabel(row: ModelRow): string {
  const head = row.name && row.name !== row.model ? row.name : row.model;
  return `${head} · ${row.provider}`;
}

/** The option value is the pick itself, so a later Send needs no lookup. */
export function pickValue(pick: ModelPick): string {
  return JSON.stringify({ provider: pick.provider, model: pick.model });
}

export function pickFromValue(value: string): ModelPick | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as Partial<ModelPick>;
    if (typeof parsed.provider === "string" && typeof parsed.model === "string" && parsed.model) {
      return { provider: parsed.provider, model: parsed.model };
    }
  } catch {
    // Not a pick this build wrote.
  }
  return null;
}

/** The pick the user last made here, or null for the app's default. */
let storedPick: ModelPick | null = null;

function currentPick(): ModelPick | null {
  return pickFromValue(el.model?.value ?? "") ?? storedPick;
}

async function loadPick(): Promise<void> {
  try {
    const got = await chrome.storage?.local?.get(STORAGE_MODEL_KEY);
    storedPick = pickFromValue(String(got?.[STORAGE_MODEL_KEY] ?? ""));
  } catch {
    // No storage here (the panel outside an add-on context): default it is.
    storedPick = null;
  }
}

function paintModels(payload: Record<string, unknown>): void {
  const select = el.model;
  if (!select) return;
  const rows = Array.isArray(payload["models"]) ? (payload["models"] as ModelRow[]) : [];
  const dflt = (payload["default"] ?? {}) as Partial<ModelPick>;
  const defaultRow = rows.find((r) => r.provider === dflt.provider && r.model === dflt.model);
  select.textContent = "";
  const first = document.createElement("option");
  first.value = "";
  // The Default option NAMES the model Jarvis would use, so "Default" is never a
  // word the user has to go and look up.
  first.textContent = defaultRow
    ? `Default · ${modelLabel(defaultRow)}`
    : dflt.model
      ? `Default · ${dflt.model}`
      : "Default";
  select.appendChild(first);
  for (const row of rows) {
    if (!row || typeof row.provider !== "string" || typeof row.model !== "string") continue;
    const option = document.createElement("option");
    option.value = pickValue(row);
    option.textContent = modelLabel(row);
    if (row.available === false) {
      // Offered, greyed, and explained on hover: a model that vanished from the
      // list would leave the user wondering where it went; one that is greyed
      // says what to do about it.
      option.disabled = true;
      option.title = "Not connected in Jarvis";
    }
    select.appendChild(option);
  }
  // Restore the remembered pick only if the daemon still lists it — a pick the
  // list no longer carries is Default, which is what the daemon would refuse it
  // back to anyway.
  const wanted = storedPick ? pickValue(storedPick) : "";
  const present = Array.from(select.options).some((o) => o.value === wanted && !o.disabled);
  select.value = present ? wanted : "";
  paintModelTitle();
}

/** v1.269.0: the select sits invisibly over a small icon, so its tooltip is the only place the pick shows. */
function paintModelTitle(): void {
  const select = el.model;
  if (!select) return;
  const label = select.selectedOptions[0]?.textContent ?? "Default";
  select.title = `Model: ${label}`;
}

el.model?.addEventListener("change", () => {
  const pick = pickFromValue(el.model?.value ?? "");
  storedPick = pick;
  paintModelTitle();
  try {
    if (pick) {
      void chrome.storage?.local?.set({ [STORAGE_MODEL_KEY]: pickValue(pick) });
    } else {
      void chrome.storage?.local?.remove(STORAGE_MODEL_KEY);
    }
  } catch {
    // No storage: the pick lasts for this panel's lifetime, which is still true.
  }
});

void loadPick();

// Tell the daemon the panel is gone, so a turn it is narrating to nobody can stop
// narrating. `pagehide` rather than `unload`: Chrome does not reliably fire `unload`
// for an extension page, and a close nobody reported leaves the daemon streaming.
// Third review SB13: the close names this window, so it stops the reply only
// when no other sidebar window is still open on it.
window.addEventListener("pagehide", () => {
  void post(PANEL_ACTION_CLOSE, { window: PANEL_WINDOW });
  // v1.400.9: a pick left running would swallow the user's next real click.
  cancelPicking();
});

// v1.400.9: "Point at it". The button starts a pick in the tab the user is
// looking at, or stops one that is running; the × on the chip forgets a point.
el.point?.addEventListener("click", () => {
  if (document.body.dataset["picking"] === "on") {
    cancelPicking();
    return;
  }
  void startPicking();
});

el.unpoint?.addEventListener("click", () => {
  pointed = null;
  paintPointed();
  el.ask?.focus();
});

// v1.458.0: "Record a task" (sidepanel/recording.ts). A recording running in
// this browser shows its strip again when the panel reopens.
recording = new RecordingPanel({
  save: (params) => post(PANEL_ACTION_RECORD_SAVE, params),
  say: (who, text) => {
    say(who, text);
  },
});
void recording.resume();

paintVersion();
void refresh();
// v1.270.0: the remembered switch setting rides the first open.
void sendOpen();
refreshComposer();

// v1.266.0: the header's "allowed in this tab" line is about the tab the user is
// looking at, so a tab switch asks the daemon for a fresh state frame. Guarded:
// the panel also runs where `chrome.tabs` is absent (the runtime test's stub).
// Third review SB4: with the stored setting read fresh, never a stale copy.
chrome.tabs?.onActivated?.addListener?.(() => {
  void sendOpen();
});
