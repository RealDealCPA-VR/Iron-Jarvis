/**
 * Where things stand (next leaps 04-c; build-out plan R3.37, idea 04 "Pick up
 * where you left off").
 *
 * A client's page opens with "Where things stand" (`GET /clients/{id}`'s
 * `where_things_stand`; the daemon's `workmap/standing.py` is the contract):
 * each of the client's folders holding earlier work, as a new chat's card
 * there reads it (the last work and every open item), with Continue per
 * folder. A Project's Activity shows the open items of its folder the same
 * way (`GET /projects/{id}/open-items`), with no Continue.
 *
 * - The owner's screen only: nothing here is told to a model.
 * - Continue opens 03-a's new-chat door for that folder (`/chat?new=1&folder=`,
 *   built by the daemon from 03-a's own constant; any other address is never
 *   opened) and asks that chat to press its card's Continue
 *   (`lib/pickUp.askContinueIn`), which sends CONTINUE_SENTENCE, written in
 *   code, and nothing else (D-04.1).
 * - A failed read is said in words (the daemon's, or LoadFailedLine's), never
 *   "nothing here".
 * - Read once when the page opens, never polled.
 *
 * Decoders keep only what is shown, typed. No imports from lib/api (many
 * tests mock that module whole).
 */

import { CONTINUE_SENTENCE } from "./pickUp";
import { insideLink } from "./workRecord";

export interface StandingItem {
  id: string;
  text: string;
  entryId: string;
  title: string;
  /** An address inside the app, or "". */
  link: string;
  at: string | null;
  /** Later work here may have done it (the folder's card asks). */
  maybeDone: boolean;
}

export interface StandingLast {
  id: string;
  kind: string;
  title: string;
  at: string | null;
  link: string;
  outcome: string;
}

export interface StandingFolder {
  folder: string;
  name: string;
  /** "parent › name" (never a whole path). */
  label: string;
  /** 03-a's new-chat door for exactly this folder, or "". */
  door: string;
  last: StandingLast | null;
  open: StandingItem[];
  /** The folder's card could not be read: `words` says so. */
  unreadable: boolean;
  words: string;
}

export interface WhereThingsStand {
  folders: StandingFolder[];
  /** Folders with earlier work not read here. */
  more: number;
  openCount: number;
  /** The folders could not be listed: `words` says so. */
  unreadable: boolean;
  words: string;
}

// ---------------------------------------------------------------- the words

export const WHERE_THINGS_STAND = "Where things stand";
export const STAND_ABOUT =
  "The last work and what is still open in each of these folders, as a new chat there would pick it up.";
export const STAND_CONTINUE = "Continue";
/** Continue's hover words: where it goes and what it sends. */
export const STAND_CONTINUE_TITLE = `Opens a new chat in this folder and sends "${CONTINUE_SENTENCE}"`;
export const STAND_STILL_OPEN = "Still open";
export const STAND_NOTHING = "No earlier work on record in these folders yet.";
/** A Project's Activity: the open items of its folder. */
export const PROJECT_OPEN_HEADING = "Still open in this folder";
export const PROJECT_OPEN_FAILED_THING = "What is still open in this folder";
/** Items of one folder shown before "Show N more". */
export const STAND_ITEMS_SHOWN = 3;

/** "and 2 more folders with earlier work" ("" for none). */
export function moreFoldersWords(n: number): string {
  if (!(n > 0)) return "";
  return n === 1 ? "and 1 more folder with earlier work" : `and ${n} more folders with earlier work`;
}

export function projectOpenItemsPath(id: string): string {
  return `/projects/${encodeURIComponent(id)}/open-items`;
}

// ------------------------------------------------------------- the decoders

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 400): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function list(v: unknown): unknown[] {
  return Array.isArray(v) ? v : [];
}

const OPEN_ITEM_ID = /^open_[0-9a-f]{12}$/;

/** 03-a's new-chat door, the shape its dashboard opens
 *  (`lib/improvements` NOTICE_DOOR; a test holds the two the same). */
const CHAT_DOOR = /^\/chat\?new=1&folder=([A-Za-z0-9%._~-]{1,1200})$/;

/** The door for EXACTLY `folder`, or "" (another shape, or another folder's
 *  door, is never opened). */
export function folderDoor(door: unknown, folder: string): string {
  const m = CHAT_DOOR.exec(str(door, 2000));
  if (!m || !folder) return "";
  try {
    return decodeURIComponent(m[1]) === folder ? m[0] : "";
  } catch {
    return "";
  }
}

function item(v: unknown): StandingItem | null {
  const o = rec(v);
  if (!o) return null;
  const id = str(o.id, 40);
  const text = str(o.text).trim();
  const title = str(o.title, 300).trim();
  if (!OPEN_ITEM_ID.test(id) || !text || !title) return null;
  return {
    id,
    text,
    entryId: str(o.entry_id, 200),
    title,
    link: insideLink(o.link),
    at: str(o.at, 40) || null,
    maybeDone: o.maybe_done === true,
  };
}

function last(v: unknown): StandingLast | null {
  const o = rec(v);
  if (!o) return null;
  const id = str(o.id, 200);
  const title = str(o.title, 300).trim();
  if (!id || !title) return null;
  return {
    id,
    kind: str(o.kind, 40),
    title,
    at: str(o.at, 40) || null,
    link: insideLink(o.link),
    outcome: str(o.outcome, 40),
  };
}

function folderOf(v: unknown): StandingFolder | null {
  const o = rec(v);
  if (!o) return null;
  const folder = str(o.folder, 1000).trim();
  if (!folder) return null;
  const unreadable = o.unreadable === true;
  const open = list(o.open).map(item).filter((i): i is StandingItem => i !== null);
  const lastWork = unreadable ? null : last(o.last);
  // A folder that is neither read nor said to be unreadable shows nothing.
  if (!unreadable && !lastWork && open.length === 0) return null;
  return {
    folder,
    name: str(o.name, 200) || folder,
    label: str(o.label, 400) || str(o.name, 200) || folder,
    door: folderDoor(o.door, folder),
    last: lastWork,
    open: unreadable ? [] : open,
    unreadable,
    words: str(o.words, 400),
  };
}

/** `where_things_stand`, or null when there is none (a client that is not
 *  a client now, an older Iron Jarvis). */
export function decodeWhereThingsStand(raw: unknown): WhereThingsStand | null {
  const o = rec(raw);
  if (!o) return null;
  const folders = list(o.folders).map(folderOf).filter((f): f is StandingFolder => f !== null);
  const more = typeof o.more === "number" && Number.isFinite(o.more) && o.more > 0 ? Math.floor(o.more) : 0;
  return {
    folders,
    more,
    openCount: folders.reduce((n, f) => n + f.open.length, 0),
    unreadable: o.unreadable === true,
    words: str(o.words),
  };
}

/** `GET /projects/{id}/open-items`. */
export function decodeProjectOpenItems(raw: unknown): { folder: string; stand: WhereThingsStand | null } {
  const o = rec(raw);
  return { folder: str(o?.folder, 1000), stand: decodeWhereThingsStand(o?.where_things_stand) };
}
