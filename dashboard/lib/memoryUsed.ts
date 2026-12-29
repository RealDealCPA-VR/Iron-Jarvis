/**
 * FROM MEMORY (next leaps 15-a, master plan R2.7, decision D-15.1).
 *
 * A chat reply carries `used`: what Iron Jarvis was GIVEN from memory for it
 * (the daemon's `memory/used.py`, recorded where each grounding hop built its
 * text, so it never lists more than the turn was told). This module decodes
 * it, says it in plain words and holds the pop-up's rules:
 *
 * - the pop-up appears BY ITSELF only for the newest reply, only while that
 *   chat is on screen, only when memory shaped the reply (an item with
 *   `shaped`: the reply carries words from it that the owner did not type),
 *   never twice for the same items in one chat (an item already shown in
 *   this chat, by itself or by a press, does not bring it back), and never
 *   when Settings says "Only when I press" (`memory_used_popup`);
 * - it fades after {@link SHOW_MS}, and stays while the pointer or the
 *   keyboard focus is on it, or a correction is being typed;
 * - "From memory: N" under the reply opens it again.
 *
 * The heading is "From memory", never "I used": the list is what Jarvis was
 * given, not a claim about what the model relied on.
 *
 * THAT'S WRONG FOR EVERY KIND (next leaps 15-b, R3.20). Each item says which
 * fixes it takes (`fix`): a preference, a client's preference and a memory
 * entry are corrected or forgotten; a recap is corrected or WITHDRAWN (never
 * rewritten for the owner); what is kept elsewhere (a note, an earlier chat,
 * an agent run, a file, earlier work, project knowledge) is corrected in the
 * owner's words or simply not brought up again (`exclude`). A note is never
 * edited (D-15.2): the box opens it where it lives (`where`). A preference
 * and a client's preference keep their own routes (15-a); every other kind
 * goes through the daemon's one door, `POST /memory/used/fix`, which checks
 * the item really was in that reply's list.
 */

import { clientPrefPath, isClientPrefId } from "@/lib/clients";
import { decodeMinutes } from "@/lib/meetingMinutes";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

const CTRL_RE = /[\u0000-\u001f\u007f]/;

function safeRelativeHref(raw: string): string {
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\") || CTRL_RE.test(raw)) return "";
  return raw;
}

function safeHttpsUrl(raw: unknown, max = 300): string {
  if (typeof raw !== "string") return "";
  const safe = safeExternalUrl(raw);
  if (!safe || safe.length > max) return "";
  return safe.startsWith("https://") ? safe : "";
}

/** How long the pop-up stays when nothing holds it (about eight seconds). */
export const SHOW_MS = 8000;
/** How many items a reply's pop-up lists; the rest are in the reply's
 *  details. (15-c: a run's box lists every item, see {@link popupItems}.) */
export const SHOWN_MAX = 5;
/** The most items one reply carries (the daemon's cap; what it was given
 *  past it is COUNTED as `used_more`, never dropped without a word). */
export const USED_MAX = 24;
/** 15-b: the most lines of a recap an item carries, and the longest one
 *  (the daemon's `RECAP_LINES` and `LINE_CHARS`). */
export const RECAP_LINES = 12;
export const LINE_CHARS = 400;

export type MemoryKind =
  | "preference"
  | "client_preference"
  | "work"
  | "recap"
  | "memory"
  | "note"
  | "chat"
  | "run"
  | "file"
  | "project";

export type MemoryFix = "correct" | "forget" | "exclude";

export interface MemoryUsedItem {
  kind: MemoryKind;
  id: string;
  label: string;
  /** ISO time, or "". */
  when: string;
  /** A page in the app, or "". */
  href: string;
  fix: MemoryFix[];
  /** The reply carries words that came from this item (not from the owner's message). */
  shaped: boolean;
  /** A client's preference: the client it is kept for. */
  client?: string;
  /** A note: the https address it lives at (15-b, D-15.2: opened there). */
  where?: string;
  /** A recap: its lines as the reply was told them (15-b: That's wrong
   *  withdraws the ONE line the owner picks, never the whole recap). */
  lines?: string[];
  /** Idea 33-c: a recap's times told under a meeting's title, each with the
   *  one recording it was said in (lib/meetingMinutes). */
  minutes?: { recording: string; seconds: number }[];
}

const KINDS: readonly MemoryKind[] = [
  "preference",
  "client_preference",
  "work",
  "recap",
  "memory",
  "note",
  "chat",
  "run",
  "file",
  "project",
];

/** What each kind is called in the list. */
export const KIND_WORDS: Record<MemoryKind, string> = {
  preference: "Your preference",
  client_preference: "Kept for this client",
  work: "Earlier work",
  recap: "Recap of earlier work",
  memory: "Memory",
  note: "Note",
  chat: "Earlier chat",
  run: "Agent run",
  file: "File",
  project: "Project knowledge",
};

export const HEADING = "From memory";
export const HEADING_NOTE = "What Iron Jarvis was given for this reply.";
/** 15-c: the same line on an agent run's page and card. */
export const HEADING_NOTE_RUN = "What Iron Jarvis was given for this run.";
export const CLOSE_WORDS = "Close";
export const WRONG = "That's wrong";
export const RIGHT_PLACEHOLDER = "The right preference";
export const SAVE = "Save";
export const FORGET = "Forget it";
export const CANCEL = "Cancel";
export const FIXED = "Fixed.";
export const FORGOTTEN = "Forgotten.";
/** 15-b: the field's words for every kind but a preference. */
export const RIGHT_WORDS_PLACEHOLDER = "What is right";
/** 15-b: the second press, per kind (a preference's is FORGET). */
export const WITHDRAW = "Withdraw it";
export const EXCLUDE = "Don't bring this up again";
/** 15-b: what is said once it is done. */
export const WITHDRAWN = "Withdrawn.";
/** 15-b: a recap is fixed one line at a time. */
export const WHICH_LINE = "Which line is wrong?";
export const LINE_STAYS_OUT = "That line won't come back in a later recap.";
export const EXCLUDED = "Won't be brought up again.";
export const KEPT_AS_PREFERENCE = "Your words are kept as a preference.";
export const NOT_EDITED = "It is not changed where it is kept.";
export const OPEN_WHERE = "Open where it is kept";
export const UNDO = "Undo";
export const PUT_BACK = "Put back as it was.";
export const NO_UNDO = "This one can't be undone here.";
export const OPEN = "Open";

/** "From memory: 3". */
export function lineWords(n: number): string {
  return `${HEADING}: ${n}`;
}

/** "and 2 more in the reply's details" (the pop-up lists five); with
 *  `notListed`, ", 4 more not listed" (past the cap of {@link USED_MAX}). */
export function moreWords(n: number, notListed = 0): string {
  const head = `and ${n} more in the reply's details`;
  return notListed > 0 ? `${head}, ${notListed} more not listed` : head;
}

/** "and 4 more not listed here": what the reply was given past the cap of
 *  {@link USED_MAX} (the daemon's `used_more`), in the reply's details. */
export function notListedWords(n: number): string {
  return `and ${n} more not listed here`;
}

/** The reply's `used_more` (how many more it was given than `used` names):
 *  a whole number above 0, else 0. Never throws. */
export function decodeUsedMore(raw: unknown): number {
  return typeof raw === "number" && Number.isInteger(raw) && raw > 0 ? Math.min(raw, 100000) : 0;
}

function str(v: unknown, max: number): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

/** The reply's `used` list, whitelisted (a reopened chat hands back whatever
 *  the disk held). Never throws; [] for anything else. */
export function decodeMemoryUsed(raw: unknown): MemoryUsedItem[] {
  if (!Array.isArray(raw)) return [];
  const out: MemoryUsedItem[] = [];
  const seen = new Set<string>();
  for (const r of raw) {
    if (!r || typeof r !== "object") continue;
    const o = r as Record<string, unknown>;
    const kind = o.kind as MemoryKind;
    if (!KINDS.includes(kind)) continue;
    const id = str(o.id, 200).trim();
    const label = str(o.label, 80).trim();
    if (!id || !label) continue;
    const key = `${kind}:${id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const href = str(o.href, 300);
    const fix = Array.isArray(o.fix)
      ? (o.fix.filter((f) => f === "correct" || f === "forget" || f === "exclude") as MemoryFix[])
      : [];
    const item: MemoryUsedItem = {
      kind,
      id,
      label,
      when: str(o.when, 40),
      href: safeRelativeHref(href),
      fix: Array.from(new Set(fix)),
      shaped: o.shaped === true,
    };
    // 15-b: only a note carries where it lives, and only an https address.
    const where = safeHttpsUrl(o.where, 300);
    if (kind === "note" && where) item.where = where;
    // 15-b: only a recap carries its lines (at most RECAP_LINES).
    if (kind === "recap" && Array.isArray(o.lines)) {
      const lines = o.lines
        .map((l) => str(l, LINE_CHARS).trim())
        .filter(Boolean)
        .slice(0, RECAP_LINES);
      if (lines.length) item.lines = lines;
    }
    if (kind === "recap") {
      const minutes = decodeMinutes(o.minutes);
      if (minutes.length) item.minutes = minutes;
    }
    if (kind === "client_preference") {
      const client = str(o.client, 40);
      if (/^client_[0-9a-f]{12}$/.test(client) && isClientPrefId(id)) item.client = client;
      else item.fix = [];
    }
    out.push(item);
    if (out.length >= USED_MAX) break;
  }
  return out;
}

/** One item's key: the same item in two replies is the same key. */
export function itemKey(it: Pick<MemoryUsedItem, "kind" | "id">): string {
  return `${it.kind}:${it.id}`;
}

/** "Mar 12" for an ISO time, "" for none. */
export function whenWords(iso: string): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "";
  try {
    return new Date(t).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  } catch {
    return "";
  }
}

/** The whole line for one item: "Your preference: Prices in euros". */
export function itemWords(it: MemoryUsedItem): string {
  return `${KIND_WORDS[it.kind]}: ${it.label}`;
}

export type PopupMode = "auto" | "press";

/** The setting's value (`memory_used_popup`): only "press" turns the
 *  pop-up off by itself; anything else is the default. */
export function decodePopupMode(v: unknown): PopupMode {
  return v === "press" ? "press" : "auto";
}

/** What a chat message carries for this (a subset of the page's ChatMessage). */
export interface UsedCarrier {
  role?: string;
  used?: unknown;
  usedShown?: boolean;
  usedMore?: unknown;
}

/** Every item this chat has already shown in a pop-up (by itself or by a
 *  press): the items of each message marked `usedShown`. */
export function shownKeys(messages: readonly UsedCarrier[]): Set<string> {
  const out = new Set<string>();
  for (const m of messages) {
    if (!m || m.role !== "assistant" || m.usedShown !== true) continue;
    for (const it of decodeMemoryUsed(m.used)) out.add(itemKey(it));
  }
  return out;
}

/**
 * Does the NEWEST reply of `messages` open its pop-up by itself? Only when
 * the setting allows it, the reply is the last message, it carries an item
 * memory shaped it with, and at least one such item was not shown in this
 * chat before. (Whether the chat is on screen is the page's to say.)
 */
export function opensByItself(
  messages: readonly UsedCarrier[],
  mode: PopupMode,
  /** Items this chat showed this visit that a message may not carry yet. */
  alsoShown?: ReadonlySet<string>,
): boolean {
  if (mode !== "auto" || messages.length === 0) return false;
  const last = messages[messages.length - 1];
  if (!last || last.role !== "assistant" || last.usedShown === true) return false;
  const used = decodeMemoryUsed(last.used);
  if (!used.length) return false;
  const shown = shownKeys(messages.slice(0, -1));
  return used.some((it) => it.shaped && !shown.has(itemKey(it)) && !alsoShown?.has(itemKey(it)));
}

/** The items the pop-up lists: those memory shaped the reply with first,
 *  then the rest, at most {@link SHOWN_MAX}. With `all` (15-c: an agent
 *  run's page and card, which have no reply's details to hold the rest),
 *  every item the run carries: the box scrolls. */
export function popupItems(used: readonly MemoryUsedItem[], all = false): MemoryUsedItem[] {
  const ordered = [...used.filter((u) => u.shaped), ...used.filter((u) => !u.shaped)];
  return all ? ordered : ordered.slice(0, SHOWN_MAX);
}

/** Does this item go through its store's OWN routes (15-a: a kept
 *  preference, and a client's preference)? */
export function ownRoute(it: MemoryUsedItem): boolean {
  return it.kind === "preference" || (it.kind === "client_preference" && !!it.client);
}

/** Can this item be fixed from the pop-up? It offers a fix, and either its
 *  store has its own routes (15-a) or the reply names its turn (15-b), or
 *  15-c the agent run names its session, so the daemon can check the item
 *  was really given to it. */
export function canFix(it: MemoryUsedItem, turnId = "", sessionId = ""): boolean {
  if (!it.fix.length) return false;
  if (it.kind === "client_preference" && !it.client) return false;
  return ownRoute(it) || !!turnId || !!sessionId;
}

/** The route a fix calls: the EXISTING routes of the store it is kept in. */
export function fixPath(it: MemoryUsedItem): string {
  if (it.kind === "preference") return `/memory/preferences/${encodeURIComponent(it.id)}`;
  if (it.kind === "client_preference" && it.client) return clientPrefPath(it.client, it.id);
  throw new Error("This item cannot be changed here.");
}

/** 15-b: the one door for every other kind. */
export const FIX_ROUTE = "/memory/used/fix";

/** 15-b: the body of a fix through {@link FIX_ROUTE}. */
export function fixBody(
  it: MemoryUsedItem,
  action: MemoryFix,
  turnId: string,
  threadId = "",
  text = "",
  line = "",
  sessionId = "",
): Record<string, string> {
  const body: Record<string, string> = { turn_id: turnId, kind: it.kind, item_id: it.id, action };
  if (threadId) body.thread_id = threadId;
  // 15-c: an agent run's item is checked against THAT run's own list.
  if (sessionId) body.session_id = sessionId;
  if (action === "correct") body.text = text;
  if (it.kind === "recap" && line) body.line = line;
  return body;
}

/** 15-b: the line a recap fix starts with: its only line, else none (the
 *  owner picks one). "" for every other kind. */
export function firstLine(it: MemoryUsedItem): string {
  return it.kind === "recap" && it.lines?.length === 1 ? it.lines[0] : "";
}

/** 15-b: must the owner pick a line before a recap fix can go? */
export function needsLine(it: MemoryUsedItem, line: string): boolean {
  return it.kind === "recap" && (it.lines?.length ?? 0) > 0 && !line;
}

/** 15-b: the second press of an item (the first is Save with the right
 *  words), or null when it has none: Forget it, Withdraw it (a recap) or
 *  Don't bring this up again (what is kept elsewhere). */
export function otherFix(it: MemoryUsedItem): { action: MemoryFix; words: string } | null {
  if (it.fix.includes("exclude")) return { action: "exclude", words: EXCLUDE };
  if (it.fix.includes("forget")) return { action: "forget", words: it.kind === "recap" ? WITHDRAW : FORGET };
  return null;
}

/** 15-b: the field's placeholder: a preference's own words, else "What is right". */
export function rightPlaceholder(it: MemoryUsedItem): string {
  return it.kind === "preference" || it.kind === "client_preference" ? RIGHT_PLACEHOLDER : RIGHT_WORDS_PLACEHOLDER;
}

export type FixState = "fixed" | "forgotten" | "withdrawn" | "excluded";

/** 15-b: what is said once a fix is done. */
export function doneWords(state: FixState): string {
  if (state === "forgotten") return FORGOTTEN;
  if (state === "withdrawn") return WITHDRAWN;
  if (state === "excluded") return EXCLUDED;
  return FIXED;
}

/** 15-b: the state a daemon answer names, else the one the press asked for. */
export function stateOf(res: unknown, fallback: FixState): FixState {
  const s = res && typeof res === "object" ? (res as { state?: unknown }).state : undefined;
  return s === "fixed" || s === "forgotten" || s === "withdrawn" || s === "excluded" ? s : fallback;
}

/** The Undo id a fix's answer carries ("" when it could not be recorded). */
export function actionIdOf(res: unknown): string {
  if (!res || typeof res !== "object") return "";
  const id = (res as { action_id?: unknown }).action_id;
  return typeof id === "string" ? id : "";
}
