/**
 * CTRL K DOES A SIMPLE REQUEST IN THE BOX (next leaps 38-b, R4.41 of the
 * build-out plan; idea 38, Jarvis rides along on every page).
 *
 * The pure half. Type "turn on dark mode" or "pause the backup schedule" in
 * Ctrl K: under "Ask Iron Jarvis" the box offers "Do it here" when the daemon
 * says the words read as a change (`GET /chat/reads-as-change`, the stream
 * lane's own matcher). The press runs ONE ordinary stream turn inside the box
 * (components/PaletteDoIt.tsx): its card and its Undo appear there, and the
 * page behind stays where it is. A question never gets the row (it still
 * opens chat); a reply with no card shows its first lines and "Continue in
 * Chat".
 *
 * Every press goes to ONE saved chat a day on this device, titled "From
 * search" (the row's calm note in the plan): this module keeps which one and
 * decides, before each press, whether it may be used again.
 */

/** The row's words (VOCABULARY.md). */
export const DO_IT_HERE_WORDS = "Do it here";
export const DO_IT_HERE_BLURB = "Make this change here, on its card, with Undo.";
/** The saved chat every press of the day goes to. */
export const FROM_SEARCH_TITLE = "From search";
/** A reply with no card: its one way onward. */
export const CONTINUE_IN_CHAT_WORDS = "Continue in Chat";

/** Words shorter than this are a search, not a request: never asked about. */
export const DO_MIN_CHARS = 3;
/** Words longer than this are not a simple request (the daemon's
 *  `chat_turn.READS_AS_CHANGE_CHARS`, pinned equal by the 38-b test). */
export const DO_MAX_CHARS = 300;
/** How many lines of a reply the box shows. */
export const DO_REPLY_LINES = 4;
/** And at most this many characters of them. */
export const DO_REPLY_CHARS = 400;

/** The day's chat on this device: `{id, day}` (localStorage). */
export const FROM_SEARCH_KEY = "ij.palette.fromSearch";

export interface FromSearchKept {
  id: string;
  day: string;
}

/** The local calendar day of `now` ("2026-12-11"): a new day starts a new
 *  "From search" chat. */
export function dayKey(now: Date): string {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function readFromSearch(): FromSearchKept | null {
  try {
    const raw = window.localStorage.getItem(FROM_SEARCH_KEY);
    if (!raw) return null;
    const v = JSON.parse(raw) as Partial<FromSearchKept> | null;
    if (!v || typeof v.id !== "string" || !v.id || typeof v.day !== "string" || !v.day) return null;
    return { id: v.id, day: v.day };
  } catch {
    return null;
  }
}

export function writeFromSearch(kept: FromSearchKept | null): void {
  try {
    if (kept) window.localStorage.setItem(FROM_SEARCH_KEY, JSON.stringify(kept));
    else window.localStorage.removeItem(FROM_SEARCH_KEY);
  } catch {
    /* storage blocked: this press makes its own chat */
  }
}

/** What `GET /chat/threads/{id}` says of the kept chat (only what the
 *  decision reads). */
export interface KeptThread {
  archived?: unknown;
  surface?: unknown;
  owner?: unknown;
  setup?: { local_only?: unknown } | null;
}

/**
 * May this press use the day's kept chat again, and is the press Local only?
 *
 * - Only TODAY's chat, only one that still opens as an ordinary chat of the
 *   user's (not archived, not a coding session's, not a messaging thread's).
 * - Local only, STRICTER WINS: a kept chat saved Local only keeps every press
 *   on this PC; when a NEW chat would start Local only now (`newChatLocal`:
 *   "Start new chats local only", else the user's last choice) and the kept
 *   one is not, the press starts a new "From search" chat instead, so a press
 *   never leaves the PC when a new chat would not.
 * - Otherwise a new chat, Local only as a new chat starts.
 */
export function pickFromSearch(
  kept: FromSearchKept | null,
  today: string,
  thread: KeptThread | null,
  newChatLocal: boolean,
): { reuse: boolean; local: boolean } {
  const fresh = { reuse: false, local: newChatLocal === true };
  if (!kept || kept.day !== today || !thread) return fresh;
  if (thread.archived === true) return fresh;
  if (thread.surface !== undefined && thread.surface !== null && thread.surface !== "chat") return fresh;
  if (thread.owner !== undefined && thread.owner !== null && thread.owner !== "user") return fresh;
  const keptLocal = thread.setup?.local_only === true;
  if (newChatLocal === true && !keptLocal) return fresh;
  return { reuse: true, local: keptLocal };
}

/** The first lines of a reply, for the box (the whole reply is in the chat). */
export function firstLines(text: string): string {
  const lines = String(text || "").replace(/\r\n/g, "\n").trim().split("\n");
  let out = lines.slice(0, DO_REPLY_LINES).join("\n");
  let cut = lines.length > DO_REPLY_LINES;
  if (out.length > DO_REPLY_CHARS) {
    out = out.slice(0, DO_REPLY_CHARS - 1).trimEnd();
    cut = true;
  }
  return cut ? `${out}…` : out;
}

export interface DoMessage {
  role: "user" | "assistant";
  content: string;
  turnId?: string;
  [extra: string]: unknown;
}

/** The chat as it is on the daemon, with THIS press's messages put in: any
 *  of the turn's messages already there (the daemon writes a reply home by
 *  its turn) are taken out, and the press's own are added at the end. Every
 *  other message is kept as the daemon has it. */
export function mergeTurn(server: readonly DoMessage[], mine: readonly DoMessage[], turnId: string): DoMessage[] {
  return [...server.filter((m) => !turnId || m.turnId !== turnId), ...mine];
}
