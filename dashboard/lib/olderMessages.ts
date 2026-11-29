/**
 * Scroll back in a chat (48-a, idea 48 "Scroll back forever").
 *
 * A long chat keeps its newest 200 messages LIVE (what the page loads, shows
 * and sends back on every save) and moves the rest to its older messages,
 * never deleting them (v1.499.3, `daemon/chat_append.py`). This is the page's
 * side of reading them back: when the reader reaches the top of a long chat,
 * the 50 before load in place, a page at a time, back to the first message.
 *
 * The rows held here are NEVER part of the page's `messages`. The save sends
 * `messages` whole and the daemon works out what leaves the live window from
 * it; an older row in there would be saved again as a live message. So the
 * held rows are a separate state, drawn above the live rows, read-only.
 *
 * Positions: 0 is the chat's very first message. `total` is where the page's
 * live messages start (the daemon's `older` when the page last took its live
 * list from the daemon). The rows held cover `[loadedFrom, heldTo)`, oldest
 * first; `heldTo` is `total` except for the moment after the page adopted a
 * newer copy whose count grew, until the rows in between are fetched (so no
 * gap opens between the held rows and the live ones), or, when that read
 * failed, until Try again on the line that marks the gap fetches them.
 *
 * 48-c (search lands on the old message): a search result far back in a
 * chat opens it AT that message. The page reads only the rows around it
 * (`landingSpan`), so the held rows end before the live ones on purpose
 * (`later`): a "Later messages" line sits between them and loads the next
 * page down as the reader reaches it, until the two meet. Nothing else is
 * read: not the rows in between, and nothing older until the reader
 * scrolls up.
 *
 * Pure, so the rules are tested on their own.
 */

/** How many earlier messages one press (or one reach of the top) loads. */
export const OLDER_PAGE_SIZE = 50;

/** The most rows one read answers (the daemon's own cap). */
export const OLDER_READ_MAX = 1000;

/** The words on screen (VOCABULARY.md, "Earlier messages"). `notKept` is
 *  the top of a chat whose first messages may have been deleted before the
 *  version that started keeping them (the daemon's `start_kept`; the
 *  settled words of D-48.1). */
export const OLDER_WORDS = {
  more: "Earlier messages",
  failed: "Could not load earlier messages.",
  retry: "Try again",
  start: "Start of this chat",
  /** 48-b: the same top in a coding session (Chat › Code) ... */
  sessionStart: "Start of this session",
  /** ... and on an old round-table's page, which names itself a conversation. */
  roomStart: "Start of this conversation",
  notKept: "Earlier messages were not kept before this version",
  /** 48-c: the line under rows a search landed on, above the live ones. */
  later: "Later messages",
  /** 48-c: a search result whose message (or chat) is not there any more. */
  gone: "That message is no longer here.",
} as const;

/** 48-c: how many messages a search landing shows before and after the one
 *  it lands on. */
export const LAND_AROUND = 25;

export interface OlderRow<M> {
  /** The message's position in the chat (0 = its first message). */
  seq: number;
  message: M;
}

export interface OlderState<M> {
  /** The chat these rows belong to ("" = none). */
  threadId: string;
  /** Where the page's live messages start: how many older messages sit
   *  before them. */
  total: number;
  /** The position of the first row held (`total` when none is held). */
  loadedFrom: number;
  /** The position just after the last row held. */
  heldTo: number;
  /** The rows held, oldest first. */
  rows: OlderRow<M>[];
  /** An earlier page is on its way. */
  loading: boolean;
  /** The last earlier page could not be read (the line offers Try again). */
  failed: boolean;
  /** The rows between the held ones and the live ones could not be read:
   *  the held rows stay, and a line between them offers Try again. */
  gapFailed: boolean;
  /** Position 0 is the chat's VERY first message (the daemon's
   *  `start_kept`, from the last page read). False until a page says so. */
  startKept: boolean;
  /** 48-c: the held rows end before the live ones ON PURPOSE (a search
   *  landed far back): the rows between load a page at a time as the reader
   *  reaches the "Later messages" line, never by themselves. */
  later: boolean;
  /** 48-c: a page of later rows is on its way. */
  laterLoading: boolean;
  /** 48-c: the last page of later rows could not be read (Try again). */
  laterFailed: boolean;
}

/** A count from the daemon, or null when it is not one (an older daemon
 *  answers no `older`). */
export function olderCount(raw: unknown): number | null {
  return typeof raw === "number" && Number.isFinite(raw) && raw >= 0 ? Math.floor(raw) : null;
}

/** The state for a chat whose live messages start at `total`, nothing held. */
export function olderStart<M>(threadId: string, total: unknown): OlderState<M> {
  const n = olderCount(total) ?? 0;
  return {
    threadId: threadId || "",
    total: n,
    loadedFrom: n,
    heldTo: n,
    rows: [],
    loading: false,
    failed: false,
    gapFailed: false,
    startKept: false,
    later: false,
    laterLoading: false,
    laterFailed: false,
  };
}

/** There are earlier messages still to load above the rows held. */
export function hasEarlier<M>(s: OlderState<M>): boolean {
  return Boolean(s.threadId) && s.total > 0 && s.loadedFrom > 0;
}

/** Every earlier message is held: the top of the chat is its first kept
 *  message. */
export function atStartOfChat<M>(s: OlderState<M>): boolean {
  return Boolean(s.threadId) && s.total > 0 && s.loadedFrom <= 0;
}

/** What the top of a chat says once every earlier message is held: "Start
 *  of this chat" only when the daemon says the first kept message is the
 *  chat's very first; otherwise that earlier ones were not kept (a chat
 *  that passed 200 messages before v1.499.4 lost its first ones then). */
export function startWords<M>(s: OlderState<M>, start: string = OLDER_WORDS.start): string {
  return s.startKept ? start : OLDER_WORDS.notKept;
}

/** The read for the `limit` messages just before position `before`. */
export function olderPagePath(threadId: string, before: number, limit: number = OLDER_PAGE_SIZE): string {
  const n = Math.max(1, Math.min(Math.floor(limit), OLDER_READ_MAX));
  return `/chat/threads/${encodeURIComponent(threadId)}/older?before=${Math.max(0, Math.floor(before))}&limit=${n}`;
}

/** 48-b: the same read for a round-table (`GET /agents/threads/{id}/older`,
 *  the same answer as a chat's). */
export function roomOlderPagePath(roomId: string, before: number, limit: number = OLDER_PAGE_SIZE): string {
  const n = Math.max(1, Math.min(Math.floor(limit), OLDER_READ_MAX));
  return `/agents/threads/${encodeURIComponent(roomId)}/older?before=${Math.max(0, Math.floor(before))}&limit=${n}`;
}

export interface OlderPage<M> {
  /** Where the answer starts. */
  firstSeq: number;
  /** How many older messages the chat holds now. */
  total: number;
  messages: M[];
  /** Position 0 is the chat's very first message (`start_kept`; anything
   *  but `true` is "not known"). */
  startKept: boolean;
}

/** The daemon's answer to `GET /chat/threads/{id}/older?before=`, or null
 *  when it is not one (no `first_seq`: a daemon that does not know `before`
 *  answered from the first message, which is not the page asked for). Only
 *  objects with a role are kept as messages, or (48-b) what `isMessage`
 *  says is one (a round-table's own messages name `who`, not a role). */
export function decodeOlderPage<M>(
  raw: unknown,
  isMessage: (m: object) => boolean = hasRole,
): OlderPage<M> | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as { first_seq?: unknown; total?: unknown; messages?: unknown; start_kept?: unknown };
  const firstSeq = olderCount(r.first_seq);
  if (firstSeq === null || !Array.isArray(r.messages)) return null;
  const messages = r.messages.filter((m): m is M => !!m && typeof m === "object" && isMessage(m));
  return { firstSeq, total: olderCount(r.total) ?? 0, messages, startKept: r.start_kept === true };
}

function hasRole(m: object): boolean {
  return typeof (m as { role?: unknown }).role === "string";
}

function rowsOf<M>(page: OlderPage<M>): OlderRow<M>[] {
  return page.messages.map((message, i) => ({ seq: page.firstSeq + i, message }));
}

/** Mark an earlier page as on its way (or asked again after a failure). */
export function olderLoading<M>(s: OlderState<M>): OlderState<M> {
  return { ...s, loading: true, failed: false };
}

/** An earlier page could not be read: the line says so and offers Try again. */
export function olderFailed<M>(s: OlderState<M>): OlderState<M> {
  return { ...s, loading: false, failed: true };
}

/**
 * Put an earlier page, asked for `before` a position, above the rows held.
 * A page for a position the state no longer starts at (the chat changed
 * meanwhile) is dropped; so is one that does not start before it (nothing
 * would be gained, and asking again would ask the same).
 */
export function withEarlierPage<M>(s: OlderState<M>, before: number, page: OlderPage<M>): OlderState<M> {
  if (s.loadedFrom !== before) return { ...s, loading: false };
  if (page.firstSeq >= before) return olderFailed(s);
  return {
    ...s,
    rows: [...rowsOf(page), ...s.rows],
    loadedFrom: page.firstSeq,
    loading: false,
    failed: false,
    startKept: page.startKept,
  };
}

/**
 * The page took a newer live list from the daemon whose count is `total`.
 * Same count: nothing changes. A smaller count (the chat was replaced, or
 * the state was another chat's): start over at it. A larger one: the live
 * list now starts later, and the messages in between (which the page was
 * showing as live ones a moment ago) still have to be fetched; `heldTo`
 * stays where the held rows end until they are (see `withRowsBetween`).
 * A grown count is a new reason to read the rows in between, so a fill
 * that failed before is tried again then.
 */
export function withTotal<M>(s: OlderState<M>, threadId: string, total: unknown): OlderState<M> {
  const n = olderCount(total);
  if (n === null || !threadId) return s;
  if (s.threadId !== threadId || n < s.total) return olderStart(threadId, n);
  if (n === s.total) return s;
  return { ...s, total: n, gapFailed: false };
}

/**
 * 48-b: the page took a view whose live list starts EARLIER, at `total`,
 * where the count can only grow (a coding session's: its older lines are
 * only added, or deleted with it). That view was read before the one the
 * state follows and answered late, and the rows from `total` on are its own
 * live ones again. So the rows held before `total` stay (what the reader
 * scrolled back to is not dropped) and the ones from `total` on go (nothing
 * shows twice); the next view whose count grew fetches them back as the
 * rows in between (`gapToFill`). A count that is not lower changes nothing.
 */
export function keepBefore<M>(s: OlderState<M>, total: unknown): OlderState<M> {
  const n = olderCount(total);
  if (n === null || n >= s.total) return s;
  const rows = s.rows.filter((r) => r.seq < n);
  return {
    ...s,
    total: n,
    rows,
    loadedFrom: rows.length ? Math.min(s.loadedFrom, n) : n,
    heldTo: rows.length ? Math.min(s.heldTo, n) : n,
    loading: false,
    failed: false,
    gapFailed: false,
    later: s.later && rows.length > 0 && Math.min(s.heldTo, n) < n,
    laterLoading: false,
    laterFailed: false,
  };
}

/** The rows still to fetch between the held rows and the live ones, or
 *  null when there is no gap. */
export function gapToFill<M>(s: OlderState<M>): { from: number; to: number } | null {
  // 48-c: rows a search landed on end before the live ones on purpose; the
  // rows between are read only as the reader reaches them (`laterSpan`).
  if (!s.threadId || s.later || s.heldTo >= s.total) return null;
  return { from: s.heldTo, to: s.total };
}

/** Try again was pressed on the line between the held rows and the live
 *  ones: the fill may run again. */
export function gapRetry<M>(s: OlderState<M>): OlderState<M> {
  return s.gapFailed ? { ...s, gapFailed: false } : s;
}

/**
 * The rows in between arrived, asked for `[from, to)`. When they join the
 * held rows exactly, they go on the end; otherwise (the read was capped, or
 * the held rows changed meanwhile) what was read becomes the whole held
 * block, so the held rows are always one run that ends at the live ones.
 * A failed read (null) never drops what the reader holds: with rows held,
 * they stay and `gapFailed` puts a "Could not load earlier messages." line
 * with Try again between them and the live ones (where the missing rows
 * go), and the fill waits for that press (or a newer count). With nothing
 * held there is nothing to keep: the "Earlier messages" line covers
 * everything above the live messages again.
 */
export function withRowsBetween<M>(
  s: OlderState<M>,
  from: number,
  to: number,
  page: OlderPage<M> | null,
): OlderState<M> {
  if (to > s.total) return s; // asked of a state that is gone (the chat started over)
  if (!page) {
    if (s.rows.length === 0) return { ...s, loadedFrom: s.total, heldTo: s.total, gapFailed: false };
    return { ...s, gapFailed: true };
  }
  const fresh = rowsOf(page);
  if (page.firstSeq === from && s.heldTo === from) {
    return { ...s, rows: [...s.rows, ...fresh], heldTo: to, gapFailed: false, startKept: page.startKept };
  }
  return {
    ...s,
    rows: fresh,
    loadedFrom: page.firstSeq,
    heldTo: to,
    gapFailed: false,
    startKept: page.startKept,
  };
}

/** Which local day a message was written on, to tell where the day changes
 *  (the date line says it with `lib/atMenuRows.chatDay`, the chat list's
 *  words); "" without a usable time. */
export function dayKey(at: unknown): string {
  if (typeof at !== "string" || !at) return "";
  const t = Date.parse(at);
  if (!Number.isFinite(t)) return "";
  const d = new Date(t);
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

// --------------------------------------------------------------------------
// 48-c: a search result lands on its message
// --------------------------------------------------------------------------

/** A link's `at` (a message's position in its chat, 0 = the first) as a
 *  number, or null when it is not one. */
export function landAt(raw: unknown): number | null {
  const n = typeof raw === "string" && /^\d{1,9}$/.test(raw.trim()) ? Number(raw.trim()) : raw;
  return typeof n === "number" && Number.isInteger(n) && n >= 0 ? n : null;
}

/** Where position `at` is, for a chat whose live messages start at `total`
 *  and number `liveLength`: among the earlier messages, the live row at
 *  `index`, or nowhere (past the chat's last message: it was taken back by
 *  an edit or a Retry since the search found it). */
export type Landing =
  | { kind: "older"; at: number }
  | { kind: "live"; index: number }
  | { kind: "gone" };

export function landingFor(at: number, total: number, liveLength: number): Landing {
  if (!Number.isInteger(at) || at < 0) return { kind: "gone" };
  if (at < total) return { kind: "older", at };
  const index = at - total;
  return index < liveLength ? { kind: "live", index } : { kind: "gone" };
}

/** The rows a page holds include position `at`. */
export function holdsAt<M>(s: OlderState<M>, at: number): boolean {
  return s.rows.some((r) => r.seq === at);
}

/** The one read a landing makes: the messages around `at` (up to
 *  `LAND_AROUND` on each side), never past where the live ones start. */
export function landingSpan(at: number, total: number): { from: number; to: number } {
  const to = Math.max(0, Math.min(total, at + LAND_AROUND + 1));
  return { from: Math.max(0, Math.min(at, to) - LAND_AROUND), to };
}

/**
 * The rows around `at` arrived (asked for `span`): they become the whole
 * held block, `later` when it ends before the live ones. Null when the page
 * does not hold `at` (the daemon answered from elsewhere, or with fewer
 * rows): the page then says the message is not there, never shows a
 * different one. The rows held before are let go (they were somewhere else
 * in the chat; scrolling back reads them again).
 */
export function withLanding<M>(
  s: OlderState<M>,
  threadId: string,
  span: { from: number; to: number },
  page: OlderPage<M> | null,
  at: number,
): OlderState<M> | null {
  if (!page || !threadId || s.threadId !== threadId) return null;
  const rows = rowsOf(page);
  if (page.firstSeq !== span.from || !rows.some((r) => r.seq === at)) return null;
  const heldTo = page.firstSeq + rows.length;
  if (heldTo > s.total) return null;
  return {
    ...s,
    rows,
    loadedFrom: page.firstSeq,
    heldTo,
    loading: false,
    failed: false,
    gapFailed: false,
    startKept: page.startKept,
    later: heldTo < s.total,
    laterLoading: false,
    laterFailed: false,
  };
}

/** The next page of later rows to read (the 50 just under the rows held,
 *  never past the live ones), or null when there is none to read. */
export function laterSpan<M>(s: OlderState<M>): { from: number; to: number } | null {
  if (!s.threadId || !s.later || s.heldTo >= s.total) return null;
  return { from: s.heldTo, to: Math.min(s.total, s.heldTo + OLDER_PAGE_SIZE) };
}

/** A page of later rows is on its way (or asked again after a failure). */
export function laterLoading<M>(s: OlderState<M>): OlderState<M> {
  return { ...s, laterLoading: true, laterFailed: false };
}

/**
 * A page of later rows arrived, asked `from` a position (null: it could not
 * be read, and the line offers Try again). It goes under the rows held when
 * it starts where they end; a page for a state that moved on is dropped.
 * Once the held rows reach the live ones, the block is one run again.
 */
export function withLaterPage<M>(s: OlderState<M>, from: number, page: OlderPage<M> | null): OlderState<M> {
  if (!s.later || s.heldTo !== from) return { ...s, laterLoading: false };
  if (!page) return { ...s, laterLoading: false, laterFailed: true };
  const fresh = rowsOf(page).filter((r) => r.seq < s.total);
  if (page.firstSeq !== from || fresh.length === 0) return { ...s, laterLoading: false, laterFailed: true };
  const heldTo = from + fresh.length;
  return {
    ...s,
    rows: [...s.rows, ...fresh],
    heldTo,
    later: heldTo < s.total,
    laterLoading: false,
    laterFailed: false,
  };
}
