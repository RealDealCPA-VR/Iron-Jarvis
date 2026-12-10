/**
 * Pick up where you left off (next leaps 04-a; build-out plan R2.1, idea 04):
 * the card a NEW chat, a new Chat › Code session or a new Build › Code session
 * shows when its folder is picked. One read of `GET /work-record/pick-up` per
 * folder pick (the daemon's `workmap/pickup.py` is the contract), never
 * polled.
 *
 * - The full card ("Last time (12 Mar): …", Done, Decided, Still open,
 *   Continue) only when something is still open or the last work was in the
 *   past 30 days (D-04.4, the daemon's `full`); otherwise one quiet line,
 *   "Last here: 12 Mar", that opens it.
 * - Continue sends ONE fixed sentence written here (`CONTINUE_SENTENCE`):
 *   the card's lines reach the model the way they already do (the work
 *   block), as a record, never as the owner's words.
 * - A cross hides the card for that folder until new work is on record
 *   (kept in this browser only: `ij_pick_up_hidden`, keyed by a one-way
 *   digest of the folder, so no folder's path can be read back from it; the
 *   Memory page's "Forget this folder" clears that folder's note).
 * - Build › Code: the user's own coding tool is told ONLY the sentence, not
 *   what the card lists, and the card says so in those words under Continue
 *   (`PICK_UP_TOOL_NOTE`).
 *
 * - Next leaps 04-b: "Still open" is every open item of the folder (they stay
 *   until the owner closes them or their own conversation settles them),
 *   each with its id, `maybeDone` (the card asks "This may be done. Mark it
 *   done?", D-04.3) and its own Continue (`PICK_ITEM_SENTENCE`, the id in the
 *   chat body's `pick_up_item`); `closedLately` the last 14 days, with
 *   Reopen. `afterAnswer` moves an item only by the daemon's own answer.
 *
 * Decoders keep only what the card shows, typed. No imports from lib/api
 * (many tests mock that module whole).
 */

import { normalizeIso } from "./format";
import { insideLink } from "./workRecord";

export const PICK_UP_PATH = "/work-record/pick-up";

/** `local`: the new chat or session is Local only. `chatCode`: it is a new
 *  Chat › Code session, whose turns are grounded in the project that holds
 *  its folder (the daemon then answers no card for a project's folder). */
export function pickUpPath(folder: string, local = false, chatCode = false): string {
  return `${PICK_UP_PATH}?folder=${encodeURIComponent(folder)}${local ? "&local=true" : ""}${chatCode ? "&chat_code=true" : ""}`;
}

/** What Continue sends, word for word (written in code, never by a model).
 *  The daemon takes it out of the turn's words before it matches earlier
 *  work (`workmap/block.without_continue`, a test reads it here): it points
 *  at this folder and nothing else. */
export const CONTINUE_SENTENCE = "Continue where we left off in this folder.";

/** What an open item's own Continue sends, word for word (next leaps 04-b).
 *  WHICH item rides the chat body's `pick_up_item`; the daemon's work block
 *  tells that item, marked as the one picked (`workmap/block.
 *  PICK_ITEM_SENTENCE`, a test reads it here). It points at this folder and
 *  nothing else, like CONTINUE_SENTENCE. */
export const PICK_ITEM_SENTENCE = "Continue with the open item I picked in this folder.";

/** What the card's Compare sends, word for word (next leaps 04-d). WHICH
 *  earlier piece of work rides the chat body's `compare_with`; the daemon's
 *  work block tells that piece and its recap (`workmap/compare.
 *  COMPARE_SENTENCE`, a test reads it here). It points at the record and
 *  nothing else, like CONTINUE_SENTENCE. */
export const COMPARE_SENTENCE = "Compare this with the last time we did it.";

/** What the name of a chat or session Continue starts ends with. */
export const CONTINUED_MARK = " (continued)";
/** The longest name of the work continued that is kept (a chat's own name
 *  from its first message is cut at the same length). */
const CONTINUED_BASE_CHARS = 48;

/** The name of the chat or session Continue starts: the work it continues,
 *  then "(continued)" — never the fixed sentence, which every such chat
 *  would share (the next card would be headed by it, and the record would
 *  list one name for many pieces of work). A chain of Continues keeps one
 *  mark. A last piece named by the sentence itself (a chat the owner typed
 *  it into) gives the folder's name instead. */
export function continuedTitle(p: PickUp): string {
  return continuedFrom(p.last.title, p.name);
}

/** 04-b: the name of the chat an open item's own Continue starts: the piece
 *  of work THAT ITEM came from (often older than the card's last piece),
 *  by the same rules as `continuedTitle`. */
export function continuedItemTitle(p: PickUp, item: Pick<PickUpItem, "title">): string {
  return continuedFrom(item.title, p.name);
}

function continuedFrom(title: string, folderName: string): string {
  let base = title.replace(/\s+/g, " ").trim();
  while (base.toLowerCase().endsWith(CONTINUED_MARK.toLowerCase()))
    base = base.slice(0, base.length - CONTINUED_MARK.length).trim();
  const low = base.toLowerCase();
  if (
    !base ||
    low === CONTINUE_SENTENCE.toLowerCase() ||
    low === PICK_ITEM_SENTENCE.toLowerCase() ||
    low === COMPARE_SENTENCE.toLowerCase()
  )
    base = folderName.trim() || "Earlier work";
  if (base.length > CONTINUED_BASE_CHARS) base = `${base.slice(0, CONTINUED_BASE_CHARS - 1).trimEnd()}…`;
  return `${base}${CONTINUED_MARK}`;
}

/** One Decided or Still open line, with the piece of work it came from. */
export interface PickUpLine {
  text: string;
  entryId: string;
  title: string;
  /** An address inside the app, or "". */
  link: string;
  at: string | null;
}

export interface PickUpLast {
  id: string;
  kind: string;
  title: string;
  tool: string;
  at: string | null;
  link: string;
  outcome: string;
}

/** Next leaps 04-b: one open item of the folder (it stays until the owner
 *  closes it or its own conversation settles it). `maybeDone`: a later piece
 *  of work here seems to have done it, so the card asks (D-04.3). */
export interface PickUpItem extends PickUpLine {
  id: string;
  maybeDone: { entryId: string; title: string; link: string } | null;
}

/** How a closed item was closed. */
export type ClosedStatus = "done" | "dropped" | "settled";

/** One item closed in the last 14 days ("Closed lately", with Reopen). */
export interface PickUpClosed extends PickUpLine {
  id: string;
  status: ClosedStatus;
  /** "you" | "chat" | "conversation" | "copy" (closed with the same words
   *  the owner closed in another conversation). Not shown: closedWords reads
   *  the status. */
  how: string;
  closedAt: string | null;
}

/** Next leaps 04-d: an earlier time the same work was done (the daemon's
 *  `workmap/compare.describe`): in this folder, or another folder of the same
 *  client (`folderName`). `files` and `decisions` are counted from its
 *  record. */
export interface PickUpEarlier {
  id: string;
  kind: string;
  title: string;
  at: string | null;
  link: string;
  folderName: string;
  sameFolder: boolean;
  files: number;
  decisions: number;
}

export interface PickUp {
  folder: string;
  name: string;
  last: PickUpLast;
  done: string[];
  decided: PickUpLine[];
  /** 04-b: every open item of the folder, oldest first. */
  open: PickUpItem[];
  /** 04-b: closed in the last 14 days, newest first. */
  closedLately: PickUpClosed[];
  pieces: number;
  /** A recap here was written before the latest messages (not shown). */
  recapPending: boolean;
  /** D-04.4: the full card (else the quiet line). */
  full: boolean;
  /** 04-d: the last time the same work was done, at least 25 days earlier. */
  lastTime: PickUpEarlier | null;
  /** 04-d: the time nearest a year earlier (null when it is `lastTime`). */
  aYearAgo: PickUpEarlier | null;
  words: string;
}

function text(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function line(v: unknown): PickUpLine | null {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  const o = v as Record<string, unknown>;
  const t = text(o.text).trim();
  if (!t) return null;
  return {
    text: t.slice(0, 400),
    entryId: text(o.entry_id),
    title: text(o.title).slice(0, 200),
    link: insideLink(o.link),
    at: text(o.at) || null,
  };
}

function lines(v: unknown): PickUpLine[] {
  return (Array.isArray(v) ? v : []).map(line).filter((l): l is PickUpLine => l !== null);
}

/** An open item's id: `open_` and 12 hex (anything else is not one). */
export const OPEN_ITEM_ID = /^open_[0-9a-f]{12}$/;

function itemId(v: unknown): string {
  const s = text(v);
  return OPEN_ITEM_ID.test(s) ? s : "";
}

function openItem(v: unknown): PickUpItem | null {
  const l = line(v);
  if (!l) return null;
  const o = v as Record<string, unknown>;
  const id = itemId(o.id);
  if (!id) return null;
  const m = o.maybe_done;
  let maybeDone: PickUpItem["maybeDone"] = null;
  if (m && typeof m === "object" && !Array.isArray(m)) {
    const mm = m as Record<string, unknown>;
    if (text(mm.entry_id)) {
      maybeDone = { entryId: text(mm.entry_id), title: text(mm.title).slice(0, 200), link: insideLink(mm.link) };
    }
  }
  return { ...l, id, maybeDone };
}

function closedItem(v: unknown): PickUpClosed | null {
  const l = line(v);
  if (!l) return null;
  const o = v as Record<string, unknown>;
  const id = itemId(o.id);
  const status = text(o.status);
  if (!id || (status !== "done" && status !== "dropped" && status !== "settled")) return null;
  return { ...l, id, status, how: text(o.how), closedAt: text(o.closed_at) || null };
}

function count(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
}

/** 04-d: an earlier time, or null (no id or no title: not one). */
function earlier(v: unknown): PickUpEarlier | null {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  const o = v as Record<string, unknown>;
  const id = text(o.id).slice(0, 300);
  const title = text(o.title).trim().slice(0, 200);
  if (!id || !title) return null;
  return {
    id,
    kind: text(o.kind),
    title,
    at: text(o.at) || null,
    link: insideLink(o.link),
    folderName: text(o.folder_name).slice(0, 200),
    sameFolder: o.same_folder !== false,
    files: count(o.files),
    decisions: count(o.decisions),
  };
}

function many<T>(v: unknown, one: (x: unknown) => T | null): T[] {
  return (Array.isArray(v) ? v : []).map(one).filter((x): x is T => x !== null);
}

/** The card, or null when the folder has no earlier work on record (or the
 *  answer is not one). */
export function decodePickUp(raw: unknown): PickUp | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  const l = o.last;
  if (!l || typeof l !== "object" || Array.isArray(l)) return null;
  const last = l as Record<string, unknown>;
  const id = text(last.id);
  const title = text(last.title).trim();
  if (!id || !title) return null;
  const done = (Array.isArray(o.done) ? o.done : [])
    .filter((d): d is string => typeof d === "string" && d.trim().length > 0)
    .map((d) => d.trim().slice(0, 400));
  const pieces = typeof o.pieces === "number" && Number.isFinite(o.pieces) && o.pieces > 0 ? Math.floor(o.pieces) : 1;
  return {
    folder: text(o.folder),
    name: text(o.name),
    last: {
      id,
      kind: text(last.kind),
      title: title.slice(0, 200),
      tool: text(last.tool),
      at: text(last.at) || null,
      link: insideLink(last.link),
      outcome: text(last.outcome),
    },
    done,
    decided: lines(o.decided),
    open: many(o.open, openItem),
    closedLately: many(o.closed_lately, closedItem),
    pieces,
    recapPending: o.recap_pending === true,
    full: o.full === true,
    lastTime: earlier(o.last_time),
    aYearAgo: earlier(o.a_year_ago),
    words: text(o.words),
  };
}

// ---------------------------------------------------------------- the words

export const PICK_UP_CONTINUE = "Continue";
export const PICK_UP_DONE = "Done";
export const PICK_UP_DECIDED = "Decided";
export const PICK_UP_STILL_OPEN = "Still open";
export const PICK_UP_HIDE = "Hide this until there is new work here";
export const PICK_UP_PENDING =
  "A recap here was written before the latest messages, so it is left out until it is written again.";
/** Lines of one kind the card shows before "and N more". */
export const PICK_UP_LINES_SHOWN = 3;

/** Build › Code: said ON the card, under Continue (a hover is never seen on
 *  a phone, and most never hover). The user's own coding tool is told only
 *  the sentence: the card's Done, Decided and Still open lines are never
 *  sent to it (the record reaching that tool, with its own rules for what
 *  may leave this PC, is next leaps 14-c), and nothing is promised about
 *  what it does with the sentence. A test pins that the session starts with
 *  the sentence alone, beside these words. */
export const PICK_UP_TOOL_NOTE = `Your coding tool is not told what this card lists. Continue sends it only "${CONTINUE_SENTENCE}" and nothing else.`;

/** Continue's hover words: what is sent, and who is told the card. In
 *  Build › Code the coding tool is not shown Iron Jarvis's record. */
export function continueTitle(tool: boolean): string {
  return tool ? PICK_UP_TOOL_NOTE : `Sends "${CONTINUE_SENTENCE}" The reply is told what this card shows.`;
}

/** What failed to load, in the app's one sentence shape. */
export const PICK_UP_FAILED_THING = "Earlier work in this folder";

// ------------------------------------- compare with last time (next leaps 04-d)

/** The quiet text press under "Last time you did this". */
export const PICK_UP_COMPARE = "Compare with last time";
/** Its hover words: what is sent, and what the reply is told. */
export const PICK_UP_COMPARE_TITLE = `Sends "${COMPARE_SENTENCE}" The reply is told that earlier work and its recap.`;

const MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

/** "March 2025", on this PC's own calendar; "" for none. */
export function monthWords(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(normalizeIso(iso));
  if (Number.isNaN(d.getTime())) return "";
  return `${MONTH_NAMES[d.getMonth()]} ${d.getFullYear()}`;
}

function counted(e: PickUpEarlier): string {
  const bits: string[] = [];
  if (e.files) bits.push(`${e.files} ${e.files === 1 ? "file" : "files"}`);
  if (e.decisions) bits.push(`${e.decisions} ${e.decisions === 1 ? "decision" : "decisions"}`);
  return bits.length ? `: ${bits.join(", ")}.` : ".";
}

function when(e: PickUpEarlier): string {
  const month = monthWords(e.at);
  const where = e.sameFolder || !e.folderName ? "" : `in ${e.folderName}`;
  const inside = [month, where].filter(Boolean).join(", ");
  return inside ? ` (${inside})` : "";
}

/** "Last time you did this (March 2025): 4 files, 2 decisions." (another
 *  folder of the same client: "(March 2025, in Hartleys 2025)"). */
export function lastTimeYouDidThis(e: PickUpEarlier): string {
  return `Last time you did this${when(e)}${counted(e)}`;
}

/** "A year ago (March 2025): 3 files, 1 decision." */
export function aYearAgoWords(e: PickUpEarlier): string {
  return `A year ago${when(e)}${counted(e)}`;
}

// ------------------------------------------- open items (next leaps 04-b)

/** An open item's one main press (G4): Continue with this one. */
export const PICK_UP_ITEM_CONTINUE = "Continue";
/** Its hover words: what is sent, and that the reply is told which item. */
export const PICK_UP_ITEM_CONTINUE_TITLE = `Continue with this one: sends "${PICK_ITEM_SENTENCE}" The reply is told which item you picked.`;
/** The ⋯ menu of an open item, and of a closed one. */
export const PICK_UP_ITEM_MENU = "More for this item";
export const PICK_UP_ITEM_DONE = "Done";
export const PICK_UP_ITEM_DROP = "No longer needed";
export const PICK_UP_ITEM_REOPEN = "Reopen";
/** D-04.3: later work seems to have done it. It only asks. */
export const PICK_UP_MAYBE_DONE = "This may be done. Mark it done?";
export const PICK_UP_MAYBE_YES = "Mark it done";
export const PICK_UP_MAYBE_NO = "Not yet";
/** The folded list of items closed in the last 14 days. */
export const PICK_UP_CLOSED_LATELY = "Closed lately";
/** What a press that did not land says (then the reason). */
export const PICK_UP_CHANGE_FAILED = "That item couldn't be changed";

/** "Show 4 more" — the rest of the open items, on the card itself. */
export function showMoreWords(n: number): string {
  return n > 0 ? `Show ${n} more` : "";
}

/** How a closed item was closed, in words. */
export function closedWords(c: Pick<PickUpClosed, "status">): string {
  if (c.status === "done") return "Done";
  if (c.status === "dropped") return "No longer needed";
  return "Settled in the work it came from";
}

export function openItemClosePath(id: string): string {
  return `/work-record/open-items/${encodeURIComponent(id)}/close`;
}

export function openItemReopenPath(id: string): string {
  return `/work-record/open-items/${encodeURIComponent(id)}/reopen`;
}

/** The card after one of the owner's answers landed (the daemon's own item
 *  back): Done / No longer needed move the item to "Closed lately"; Reopen
 *  moves a closed one back to the open list (oldest first again); Not yet
 *  (a Reopen on an item still open) only takes its question away. Pure. */
export function afterAnswer(
  p: PickUp,
  id: string,
  next: { status: string; how?: string; closed_at?: string | null },
): PickUp {
  const open = p.open.find((i) => i.id === id);
  const closed = p.closedLately.find((i) => i.id === id);
  if (next.status === "open") {
    if (open) return { ...p, open: p.open.map((i) => (i.id === id ? { ...i, maybeDone: null } : i)) };
    if (!closed) return p;
    const back: PickUpItem = {
      text: closed.text,
      entryId: closed.entryId,
      title: closed.title,
      link: closed.link,
      at: closed.at,
      id,
      maybeDone: null,
    };
    const items = [...p.open, back].sort((a, b) => (a.at ?? "").localeCompare(b.at ?? ""));
    return { ...p, open: items, closedLately: p.closedLately.filter((i) => i.id !== id) };
  }
  const status = next.status;
  if (status !== "done" && status !== "dropped" && status !== "settled") return p;
  const from = open ?? closed;
  if (!from) return p;
  const shut: PickUpClosed = {
    text: from.text,
    entryId: from.entryId,
    title: from.title,
    link: from.link,
    at: from.at,
    id,
    status,
    how: next.how ?? "you",
    closedAt: next.closed_at ?? null,
  };
  return {
    ...p,
    open: p.open.filter((i) => i.id !== id),
    closedLately: [shut, ...p.closedLately.filter((i) => i.id !== id)],
  };
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "12 Mar" (this year) / "12 Mar 2025", on this PC's own day; "" for none. */
export function dayWords(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "";
  const d = new Date(normalizeIso(iso));
  if (Number.isNaN(d.getTime())) return "";
  const head = `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === new Date(now).getFullYear() ? head : `${head} ${d.getFullYear()}`;
}

/** "Last time (12 Mar)" — the card's heading. */
export function lastTimeWords(p: PickUp, now: number = Date.now()): string {
  const day = dayWords(p.last.at, now);
  return day ? `Last time (${day})` : "Last time";
}

/** "Last here: 12 Mar" — the quiet line (D-04.4's words). */
export function lastHereWords(p: PickUp, now: number = Date.now()): string {
  const day = dayWords(p.last.at, now);
  return day ? `Last here: ${day}` : "Last here: earlier";
}

/** How the last piece of work ended, when that is worth saying. */
export function outcomeWords(outcome: string): string {
  if (outcome === "failed") return "failed";
  if (outcome === "cancelled") return "stopped";
  if (outcome === "needs_you") return "needs you";
  if (outcome === "completed_with_failures") return "part failed";
  return "";
}

export function moreWords(n: number): string {
  return n > 0 ? `and ${n} more` : "";
}

// ------------------------------------------------- the cross (this browser)

const HIDDEN_KEY = "ij_pick_up_hidden";
/** Folders remembered, at most (the oldest go first). */
const HIDDEN_MAX = 200;

/** 64 bits of two FNV-1a passes, as base 36: one way, so the note never
 *  holds a readable folder path. */
function digest(s: string): string {
  let a = 0x811c9dc5;
  let b = 0x01000193;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    a = Math.imul(a ^ c, 0x01000193) >>> 0;
    b = Math.imul(b ^ c, 0x0100019d) >>> 0;
  }
  return `${a.toString(36).padStart(7, "0")}${b.toString(36).padStart(7, "0")}`;
}

/** The note's key for a folder: a one-way digest of the folder as the
 *  daemon compares it (forward slashes, no trailing slash, any case). This
 *  browser's storage never holds a folder's path or name, so a folder
 *  forgotten anywhere leaves nothing readable here. */
export function folderNoteKey(folder: string): string {
  return `f${digest(folder.trim().replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase())}`;
}

/** What "new work" means: the last piece of work, and when it last moved. */
export function hiddenStamp(p: PickUp): string {
  return `${p.last.id}|${p.last.at ?? ""}`;
}

function readHidden(): Record<string, string> {
  try {
    const raw = window.localStorage.getItem(HIDDEN_KEY);
    const data = raw ? (JSON.parse(raw) as unknown) : null;
    if (!data || typeof data !== "object" || Array.isArray(data)) return {};
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(data as Record<string, unknown>)) if (typeof v === "string") out[k] = v;
    return out;
  } catch {
    return {};
  }
}

/** Was this card hidden for this folder, with no new work since? */
export function isHidden(folder: string, p: PickUp): boolean {
  return readHidden()[folderNoteKey(folder)] === hiddenStamp(p);
}

/** Hide this card for this folder until new work is on record. */
export function hideFor(folder: string, p: PickUp): void {
  try {
    const all = readHidden();
    const key = folderNoteKey(folder);
    delete all[key];
    all[key] = hiddenStamp(p);
    const keys = Object.keys(all);
    for (const k of keys.slice(0, Math.max(0, keys.length - HIDDEN_MAX))) delete all[k];
    window.localStorage.setItem(HIDDEN_KEY, JSON.stringify(all));
  } catch {
    /* a browser that keeps nothing: the card is hidden for this visit only */
  }
}

/** "Forget this folder" (the Memory page): this browser's note for that
 *  folder goes too. */
export function forgetPickUpNote(folder: string): void {
  try {
    const all = readHidden();
    const key = folderNoteKey(folder);
    if (!(key in all)) return;
    delete all[key];
    window.localStorage.setItem(HIDDEN_KEY, JSON.stringify(all));
  } catch {
    /* a browser that keeps nothing has nothing to forget */
  }
}

// ------------------------------- Continue from a client's page (next leaps 04-c)

/** A plain press of a link: the main button, no modifier key. A press that
 *  opens a new tab or window (Ctrl, Shift, Cmd, Alt, the middle button)
 *  leaves no ask behind in THIS window. */
export function plainPress(e: {
  button?: number;
  ctrlKey?: boolean;
  metaKey?: boolean;
  shiftKey?: boolean;
  altKey?: boolean;
}): boolean {
  return (e.button ?? 0) === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
}

/** How long a Continue pressed on a client's page waits for the new chat it
 *  opens to read its card. */
export const CONTINUE_ASK_MS = 30_000;

/** What the client's page SHOWED for the folder when its Continue was
 *  pressed: the last piece of work's id and the ids of the open items it
 *  listed. The new chat's card sends only when it shows that same work. */
export interface ContinueAsk {
  last: string;
  open: string[];
}

let continueAsk: { key: string; at: number; shown: ContinueAsk } | null = null;

/**
 * Next leaps 04-c: Continue on a client's page ("Where things stand") opens
 * 03-a's new-chat door for that folder (`/chat?new=1&folder=`), and the new
 * chat's card then presses its own Continue once it is read (D-04.1: the
 * work starts at once, with CONTINUE_SENTENCE and nothing else). The ask is
 * kept in this window's memory only, never in the address or the browser's
 * storage: the door alone never sends (a suggestion's Yes, a link opened
 * anywhere else), and only the folder's one-way digest is held, with the ids
 * of what the page showed (`shown`: an ask that names no last piece of work
 * is not kept). One ask at a time; it is taken once, and only within
 * CONTINUE_ASK_MS.
 */
export function askContinueIn(folder: string, shown: ContinueAsk, now: number = Date.now()): void {
  const place = folder.trim();
  const last = (shown?.last ?? "").trim();
  const open = (Array.isArray(shown?.open) ? shown.open : []).filter((id) => typeof id === "string" && id);
  continueAsk = place && last ? { key: folderNoteKey(place), at: now, shown: { last, open } } : null;
}

/** The new chat's side (the door's arrival): was Continue pressed for THIS
 *  folder moments ago in this window? What the page showed, once; an ask for
 *  another folder, or an old one, is never taken (and goes). */
export function takeContinueAsk(folder: string, now: number = Date.now()): ContinueAsk | null {
  const ask = continueAsk;
  continueAsk = null;
  const place = folder.trim();
  if (!ask || !place || ask.key !== folderNoteKey(place)) return null;
  return now >= ask.at && now - ask.at <= CONTINUE_ASK_MS ? ask.shown : null;
}

/** Does this chat's card show the work the client's page showed? The same
 *  last piece of work, and every open item the page listed (a Local only
 *  piece of work the page showed is not told to a chat that is not Local
 *  only, so its card differs). Only then does the card press Continue. */
export function askMatches(ask: ContinueAsk, card: PickUp): boolean {
  if (!ask.last || card.last.id !== ask.last) return false;
  const here = new Set(card.open.map((i) => i.id));
  return ask.open.every((id) => here.has(id));
}

/** Said on the new chat's card when Continue was pressed on a client's page
 *  but this chat has no earlier work here to continue (a Local only chat
 *  and the page may see different work): nothing was sent. */
export const PICK_UP_NOTHING_TO_CONTINUE = "Nothing was sent: no earlier work in this folder is on record for this chat.";

/** Said above the new chat's card when Continue was pressed on a client's
 *  page but this chat's card shows other work than the page did (most often
 *  the page showed work kept Local only, which a chat that is not Local only
 *  is never told): nothing was sent, and the card shows what THIS chat would
 *  carry on with. */
export const PICK_UP_DIFFERENT_WORK =
  "Nothing was sent: this chat sees different earlier work in this folder than the client's page showed. Work kept Local only is told only to a Local only chat.";

/** Said in the chat when Continue was pressed on a client's page for a
 *  folder inside the project this chat has open: a new chat in a project is
 *  told the project's own work, not the folder's card, so nothing was sent. */
export const PICK_UP_IN_PROJECT =
  "Nothing was sent: this folder is inside the project this chat has open, and a new chat in a project is told the project's own work instead.";
