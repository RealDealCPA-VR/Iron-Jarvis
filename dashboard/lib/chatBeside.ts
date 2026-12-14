/**
 * CHAT BESIDE (next leaps 38-a, R3.16 of the build-out plan): a small chat
 * on the right of any page, that knows the page.
 *
 * The pure half: whether it is open (closed until the user opens it; then it
 * remembers on THIS device, D-38.1), where it may show (never on the chat
 * itself, a pop-out or Quick Ask's window), the one conversation it keeps,
 * and the body of each turn. The panel is components/RideAlong.tsx.
 *
 * Every message carries the page as it is AT THE SEND (lib/pageContext: the
 * page's readable text, never what is typed in a box), so "what does this
 * mean?" is about what is on screen now. The daemon reads it as data, never
 * instructions, and on a page with records of its own (Schedules, Watchers,
 * Rules, Workflows, Settings, Memory) offers that page's tools, each change
 * on its card with an Undo (settings/page_tools.py).
 */

import { useSyncExternalStore } from "react";
import { isChatSurface, type PageContext, type PointedThing } from "@/lib/pageContext";

/** The chat's Auto tools switch on this device: `lib/deviceSettings`'s
 *  AUTO_TOOLS_STORAGE_KEY (pinned equal by the 38-a test). Not imported from
 *  there: the title bar reads this module, and the device-settings module is
 *  the bridge's to load. */
export const BESIDE_AUTO_TOOLS_KEY = "ij_chat_auto_tools";

/** Its one name on screen (VOCABULARY.md), as Excel already says it. */
export const CHAT_BESIDE_WORDS = "Chat beside";
/** The press that carries the conversation to the chat page. */
export const OPEN_IN_CHAT_WORDS = "Open in Chat";
/** The empty panel's one line. */
export const CHAT_BESIDE_EMPTY_WORDS = "Ask about this page, or ask for a change to it.";

/** 38-c: the press that lets the user click one row or card on the page
 *  (VOCABULARY.md), and what it does when the pointer rests on it. */
export const POINT_WORDS = "Point";
export const POINT_TITLE_WORDS = "Point at a row or card on the page";
/** The line while the pick waits for the click (and its way out). */
export const POINTING_WORDS = "Click a row or card on the page.";
export const POINT_CANCEL_WORDS = "Cancel";
/** The chip's press that drops what was pointed at. */
export const POINT_REMOVE_WORDS = "Remove";
/** The longest name a chip or a sent message's line shows. */
export const POINT_LABEL_MAX = 60;

/** The words a chip or a sent message's line names the thing by: its name,
 *  else its first words, else what it is; one line, cut. */
export function pointedLabel(t: Pick<PointedThing, "name" | "text" | "role" | "tag">): string {
  const raw = [t.name, t.text, t.role, t.tag].map((s) => (s || "").replace(/\s+/g, " ").trim()).find(Boolean) || "";
  return raw.length > POINT_LABEL_MAX ? `${raw.slice(0, POINT_LABEL_MAX - 1)}…` : raw;
}

/** The chip above the box: what the next message is about. */
export function pointingAtWords(label: string): string {
  return `Pointing at “${label}”`;
}

/** Over a sent message: what it was about. */
export function pointedAtWords(label: string): string {
  return `Pointed at “${label}”`;
}

/** Open or closed, on this device (localStorage). */
export const CHAT_BESIDE_OPEN_KEY = "ij.beside.open";
/** The conversation it keeps, on this device. */
export const CHAT_BESIDE_THREAD_KEY = "ij.beside.thread";
/** Its width from `xl`, where it can be dragged (components/PaneEdge). */
export const CHAT_BESIDE_WIDTH_KEY = "ij.beside.width";
/** Its standard width in px (md and up). */
export const CHAT_BESIDE_WIDTH = 380;
/** A new conversation's title is its first words, at most this long. */
export const CHAT_BESIDE_TITLE_MAX = 60;

let open: boolean | null = null;
const subs = new Set<() => void>();

function readOpen(): boolean {
  try {
    return window.localStorage.getItem(CHAT_BESIDE_OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

function current(): boolean {
  if (open === null) open = readOpen();
  return open;
}

/** Open (true) or close it, and remember on this device. */
export function setChatBesideOpen(next: boolean): void {
  open = next;
  try {
    window.localStorage.setItem(CHAT_BESIDE_OPEN_KEY, next ? "1" : "0");
  } catch {
    /* storage blocked: it lasts this visit */
  }
  for (const f of subs) f();
}

export function toggleChatBeside(): void {
  setChatBesideOpen(!current());
}

function subscribe(f: () => void): () => void {
  subs.add(f);
  return () => {
    subs.delete(f);
  };
}

/** True while it is open. The server render (and the first frame) say
 *  closed, the default (D-38.1). */
export function useChatBesideOpen(): boolean {
  return useSyncExternalStore(subscribe, current, () => false);
}

/** Tests: forget the cached choice (storage was cleared between them). */
export function __resetChatBeside(): void {
  open = null;
  for (const f of subs) f();
}

/** Where it may show: any page but the chat itself, and never in a pop-out
 *  or Quick Ask's window (each is one module in its own window). */
export function besideShownOn(
  pathname: string,
  shell: { popout?: boolean; answer?: boolean } = {},
): boolean {
  return !isChatSurface(pathname) && !shell.popout && !shell.answer;
}

/** The kept conversation's id ("" when none). */
export function readBesideThread(): string {
  try {
    return window.localStorage.getItem(CHAT_BESIDE_THREAD_KEY) || "";
  } catch {
    return "";
  }
}

export function writeBesideThread(id: string): void {
  try {
    if (id) window.localStorage.setItem(CHAT_BESIDE_THREAD_KEY, id);
    else window.localStorage.removeItem(CHAT_BESIDE_THREAD_KEY);
  } catch {
    /* it lasts this visit */
  }
}

/** A new conversation is titled from its first message (one line, cut). */
export function besideTitle(first: string): string {
  const line = (first || "").replace(/\s+/g, " ").trim();
  if (!line) return CHAT_BESIDE_WORDS;
  return line.length > CHAT_BESIDE_TITLE_MAX ? `${line.slice(0, CHAT_BESIDE_TITLE_MAX - 1)}…` : line;
}

/** The device's Auto tools (the chat's own switch): on unless turned off. */
export function besideAutoTools(): boolean {
  try {
    return window.localStorage.getItem(BESIDE_AUTO_TOOLS_KEY) !== "0";
  } catch {
    return true;
  }
}

export interface BesideMessage {
  role: "user" | "assistant";
  content: string;
  turnId?: string;
  interrupted?: boolean;
  [extra: string]: unknown;
}

/** The body of one turn: the whole conversation (the daemon is stateless
 *  here), the page as it is now, its saved chat and its turn's name. Fields
 *  the daemon treats as present are omitted when empty, never sent as "". */
export function besideTurnBody(a: {
  history: readonly BesideMessage[];
  page: PageContext | null;
  /** 38-c: the one thing pointed at for THIS message (`ChatBody.pointed`,
   *  the add-on's shape with `dashboard: true`); never in the history. */
  pointed?: PointedThing | null;
  threadId?: string | null;
  turnId?: string;
  autoTools?: boolean;
  deviceId?: string;
  /** Local only (lib/localOnlyChat): the daemon keeps the reply on this PC. */
  localOnly?: boolean;
}): Record<string, unknown> {
  const p = a.pointed;
  return {
    messages: a.history.map(({ role, content }) => ({ role, content })),
    ...(a.page ? { page_context: { title: a.page.title, path: a.page.path, text: a.page.text } } : {}),
    ...(p
      ? {
          pointed: {
            title: p.title,
            url: p.url,
            role: p.role,
            name: p.name,
            tag: p.tag,
            input_type: p.input_type,
            text: p.text,
            dashboard: true,
          },
        }
      : {}),
    ...(a.autoTools ? { auto_tools: true } : {}),
    ...(a.localOnly ? { local_only: true } : {}),
    ...(a.turnId ? { turn_id: a.turnId } : {}),
    ...(a.threadId ? { thread_id: a.threadId } : {}),
    ...(a.deviceId ? { device_id: a.deviceId } : {}),
  };
}
