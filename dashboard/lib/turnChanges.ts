/**
 * What a chat reply changed on disk, asked for ONCE per reply (v1.328.0,
 * calm chat W3-2).
 *
 * A reply whose turn wrote or edited files carries `documents` (the absolute
 * paths the turn reported) and its timing (the stream lane's `timing`, else
 * the user's question time and the reply's settle time). `turnWindow` turns
 * that into the `POST /chat/changes` window, or null for a reply that wrote
 * nothing or has no start to ask from, so such a reply never fetches.
 *
 * The answer is kept in a bounded map keyed by the window (start, end, files),
 * which is the same for a reply live and for the same reply reopened from the
 * saved chat. In-flight asks are joined, so two mounts of one reply make one
 * request. A failed ask is dropped from the map so a later mount (reopening
 * the chat) may ask again; it never retries on its own.
 *
 * Its own module (not the chat page) because tests that mock
 * `@/lib/useChatStream` have fixed export lists, and so it can be tested
 * alone.
 */

import { fetchTurnChangeSet, type TurnChangeSet, type TurnChangesArgs } from "@/components/chat/ChangedFiles";
import { get } from "@/lib/api";
import { decodeCannot, decodeChange, type DayCannot, type DayChange } from "@/lib/dayChanges";

/** The reply fields this reads (a structural subset of the page's message). */
export interface TurnChangeSource {
  documents?: string[];
  timing?: { startedAt: number; endedAt: number } | null;
  /** The reply's settle time (ISO). */
  at?: string;
}

/** Entries kept. A long session reads far fewer replies than this. */
export const TURN_CHANGES_CACHE_MAX = 200;

function stamp(iso: string | undefined): string | undefined {
  if (!iso) return undefined;
  return Number.isNaN(new Date(iso).getTime()) ? undefined : iso;
}

/** The window to ask about, or null when the reply wrote nothing or there is
 *  no start time to ask from (then nothing is fetched). `prevUserAt` is the
 *  question's send time, used when the reply has no `timing` (the POST lane
 *  and older replies). */
export function turnWindow(m: TurnChangeSource, prevUserAt?: string): TurnChangesArgs | null {
  const paths = Array.from(
    new Set((m.documents ?? []).filter((p): p is string => typeof p === "string" && p.trim() !== "")),
  );
  if (paths.length === 0) return null;
  const t = m.timing;
  if (t && Number.isFinite(t.startedAt) && t.startedAt > 0) {
    return {
      since: t.startedAt,
      ...(Number.isFinite(t.endedAt) && t.endedAt >= t.startedAt ? { until: t.endedAt } : {}),
      paths,
    };
  }
  const since = stamp(prevUserAt);
  if (!since) return null;
  const until = stamp(m.at);
  return { since, ...(until ? { until } : {}), paths };
}

/** The cache key: the same for a reply live and reopened. */
export function turnChangesKey(w: TurnChangesArgs): string {
  const key = [String(w.since), w.until === undefined ? "" : String(w.until), ...[...(w.paths ?? [])].sort()].join("\n");
  // 40-b: a window that names its reply's turns leaves the other replies'
  // rows out, so its answer is kept apart (a window naming none is unchanged).
  const own = w.turnIds && w.turnIds.length ? `${[...w.turnIds].sort().join(" ")}\n${key}` : key;
  // v1.369.0: a Build session's window is read from its own journal, so its
  // answer is kept apart from a chat's (a chat's key is unchanged).
  return w.sessionId ? `${w.sessionId}\n${own}` : own;
}

/* ---- next leaps 40-b: what the reply changed, by its own turn ------------ */

/** The most turns one reply names: a reply continued again and again keeps
 *  each of its turns (the daemon's `records_day.TURN_IDS_MAX`). */
export const REPLY_TURNS_MAX = 20;
/** The longest turn or chat id the daemon reads (`records_day.TURN_ID_CHARS`). */
const ID_CHARS = 200;

/** The reply fields the turn ask reads (a structural subset of the page's
 *  message). */
export interface ReplyTurnSource {
  turnId?: string;
  /** A continued reply's earlier turns (lib/continueReply). */
  earlierTurnIds?: string[];
  toolsUsed?: string[];
  documents?: string[];
  steps?: unknown[];
  /** "daemon": the daemon wrote this reply into the chat (it carries no
   *  record of its steps, so whether it changed something is not known). */
  savedBy?: string;
  /** A run's reply delivered into the chat: the run's session (the page's
   *  key, and the daemon's when it wrote the line, lib/chatReread). */
  fromSession?: string;
  sessionId?: string;
}

/** One reply's turn ask: its turns (the earliest first) and its chat. A
 *  run delivered into the chat has no turn: it is asked by its session
 *  (`sessionId`, with its helpers), and `turnIds` is empty. */
export interface ReplyTurnAsk {
  turnIds: string[];
  threadId?: string;
  sessionId?: string;
}

/** What one reply changed (`GET /changes?turn_id=`), newest first. */
export interface ReplyChangeSet {
  /** False: no call carries the reply's turn, so it was made before replies
   *  were stamped; the page keeps its time window for it. */
  stamped: boolean;
  changes: DayChange[];
  /** What the reply did that has no Undo (a message sent, a command run). */
  cannot: DayCannot[];
  /** More changes than the daemon lists: "Undo all" would not be all. */
  more: boolean;
}

/** The reply's turns, the earliest first, at most REPLY_TURNS_MAX (its own
 *  newest turn always among them). */
export function replyTurnIds(m: ReplyTurnSource): string[] {
  const earlier = Array.isArray(m.earlierTurnIds) ? m.earlierTurnIds : [];
  const ids = [...earlier, m.turnId].filter(
    (x): x is string => typeof x === "string" && x.trim() !== "" && x.length <= ID_CHARS,
  );
  return Array.from(new Set(ids)).slice(-REPLY_TURNS_MAX);
}

/** The ask for a reply, or null: the reply is still being written (`live`:
 *  it is not done changing things, and an answer read now would be kept),
 *  no turn (an older reply keeps its window), or a reply whose record says
 *  no tool ran (it changed nothing, so nothing is asked). A reply the
 *  daemon wrote home carries no such record and is asked about. A run
 *  delivered into the chat (no turn, its session) is asked about by its
 *  session: what it did is not on the reply, so it is asked. */
export function replyTurnAsk(
  m: ReplyTurnSource,
  threadId?: string | null,
  live = false,
): ReplyTurnAsk | null {
  if (live) return null;
  const turnIds = replyTurnIds(m);
  if (!turnIds.length) {
    const run = [m.fromSession, m.sessionId].find(
      (x): x is string => typeof x === "string" && x.trim() !== "" && x.length <= ID_CHARS,
    );
    return run ? { turnIds: [], sessionId: run } : null;
  }
  const worked =
    (m.toolsUsed?.length ?? 0) > 0 ||
    (m.documents?.length ?? 0) > 0 ||
    (Array.isArray(m.steps) && m.steps.length > 0) ||
    m.savedBy === "daemon" ||
    turnIds.length > 1;
  if (!worked) return null;
  const thread = typeof threadId === "string" && threadId.length <= ID_CHARS ? threadId : "";
  return thread ? { turnIds, threadId: thread } : { turnIds };
}

/** The cache key: the reply's turns. Not its chat: a new chat gets its id
 *  at its first save, after the reply, and that must not ask again (the
 *  chat still rides the request, for the daemon's own filter). */
export function replyChangesKey(a: ReplyTurnAsk): string {
  if (!a.turnIds.length && a.sessionId) return ["run", a.sessionId].join("\n");
  return ["reply", ...a.turnIds].join("\n");
}

/** What the reply's cards have done so far (a key saved on its secure card,
 *  a card's Undo pressed): when it moves, the line under the reply is read
 *  again, so a key saved after the reply is on its line. */
export function cardsRevision(cards: readonly object[]): string {
  return cards
    .map((c) => {
      const r = c as Record<string, unknown>;
      return `${typeof r.saved === "string" ? r.saved : ""}:${r.undone === true ? "u" : ""}`;
    })
    .join(",");
}

const obj = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

/** `GET /changes?turn_id=` decoded (it crosses a JSON boundary): the rows of
 *  every group, newest first. */
export function decodeReplyChanges(raw: unknown): ReplyChangeSet {
  const r = obj(raw);
  const changes: DayChange[] = [];
  for (const g of arr(r.groups)) {
    for (const row of arr(obj(g).rows)) {
      const c = decodeChange(row);
      if (c) changes.push(c);
    }
  }
  changes.sort((a, b) => (b.at ?? "").localeCompare(a.at ?? ""));
  return {
    stamped: r.stamped === true,
    changes,
    cannot: arr(r.cannot).map(decodeCannot).filter((x): x is DayCannot => x !== null),
    more: r.more === true,
  };
}

export async function fetchReplyChanges(a: ReplyTurnAsk): Promise<ReplyChangeSet> {
  const q = new URLSearchParams();
  if (!a.turnIds.length && a.sessionId) {
    q.set("session_id", a.sessionId);
  } else {
    for (const t of a.turnIds) q.append("turn_id", t);
    if (a.threadId) q.set("thread_id", a.threadId);
  }
  return decodeReplyChanges(await get<unknown>(`/changes?${q.toString()}`));
}

const replyDone = new Map<string, ReplyChangeSet>();
const replyPending = new Map<string, Promise<ReplyChangeSet>>();

/** The answer already held for this reply, if any (no request). */
export function peekReplyChanges(a: ReplyTurnAsk): ReplyChangeSet | undefined {
  return replyDone.get(replyChangesKey(a));
}

/** The reply's changes: from the map, or ONE request shared by every caller. */
export function loadReplyChanges(a: ReplyTurnAsk): Promise<ReplyChangeSet> {
  const key = replyChangesKey(a);
  const held = replyDone.get(key);
  if (held) return Promise.resolve(held);
  const inFlight = replyPending.get(key);
  if (inFlight) return inFlight;
  const p = fetchReplyChanges(a)
    .then((set) => {
      replyDone.delete(key);
      replyDone.set(key, set);
      while (replyDone.size > TURN_CHANGES_CACHE_MAX) {
        const oldest = replyDone.keys().next().value;
        if (oldest === undefined) break;
        replyDone.delete(oldest);
      }
      return set;
    })
    .finally(() => {
      replyPending.delete(key);
    });
  replyPending.set(key, p);
  return p;
}

/** Drop what is held for this reply (after an Undo, so it is read again). */
export function forgetReplyChanges(a: ReplyTurnAsk): void {
  replyDone.delete(replyChangesKey(a));
}

const NOUNS: Record<string, [string, string]> = {
  file: ["file", "files"],
  setting: ["setting", "settings"],
  record: ["record", "records"],
  memory: ["memory note", "memory notes"],
};
const KIND_ORDER = ["file", "setting", "record", "memory"];

/** The line under the reply: "Changed 3 things: 2 files, 1 setting",
 *  "Changed 2 files", "Changed 1 thing"; "" for none. `more`: the daemon
 *  listed only the newest of them. */
export function changedWords(changes: { kind: string }[], more = false): string {
  const n = changes.length;
  if (!n) return "";
  if (more) return `Changed more than ${n} things`;
  const counts = new Map<string, number>();
  for (const c of changes) {
    const k = NOUNS[c.kind] ? c.kind : "other";
    counts.set(k, (counts.get(k) ?? 0) + 1);
  }
  const parts = KIND_ORDER.filter((k) => counts.has(k)).map((k) => {
    const c = counts.get(k) ?? 0;
    return `${c} ${NOUNS[k][c === 1 ? 0 : 1]}`;
  });
  const other = counts.get("other") ?? 0;
  if (other) parts.push(`${other} other ${other === 1 ? "change" : "changes"}`);
  if (parts.length === 1 && !other) return `Changed ${parts[0]}`;
  if (parts.length === 1) return `Changed ${n} ${n === 1 ? "thing" : "things"}`;
  return `Changed ${n} things: ${parts.join(", ")}`;
}

const done = new Map<string, TurnChangeSet>();
const pending = new Map<string, Promise<TurnChangeSet>>();

function remember(key: string, value: TurnChangeSet) {
  done.delete(key);
  done.set(key, value);
  while (done.size > TURN_CHANGES_CACHE_MAX) {
    const oldest = done.keys().next().value;
    if (oldest === undefined) break;
    done.delete(oldest);
  }
}

/** The answer already held for this window, if any (no request). */
export function peekTurnChanges(w: TurnChangesArgs): TurnChangeSet | undefined {
  return done.get(turnChangesKey(w));
}

/** The turn's changes: from the map, or ONE request shared by every caller. */
export function loadTurnChanges(w: TurnChangesArgs): Promise<TurnChangeSet> {
  const key = turnChangesKey(w);
  const held = done.get(key);
  if (held) return Promise.resolve(held);
  const inFlight = pending.get(key);
  if (inFlight) return inFlight;
  const p = fetchTurnChangeSet(w)
    .then((set) => {
      remember(key, set);
      return set;
    })
    .finally(() => {
      pending.delete(key);
    });
  pending.set(key, p);
  return p;
}

/** Drop what is held for this window (after an Undo, so it is read again). */
export function forgetTurnChanges(w: TurnChangesArgs): void {
  done.delete(turnChangesKey(w));
}

/** Tests only: start from an empty map. */
export function resetTurnChanges(): void {
  done.clear();
  pending.clear();
  replyDone.clear();
  replyPending.clear();
}
