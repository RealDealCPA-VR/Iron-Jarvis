/**
 * 03-b (build-out plan R3.35, idea 03): a suggestion Iron Jarvis noticed in
 * your work, as ONE quiet line under ONE reply in the chat for its folder.
 *
 * The daemon decides it and claims it once (`motivation/notices.
 * line_for_turn`): both chat lanes carry `work_notice` ({id, title, facts,
 * kind, how} or null), only in a chat whose folder is exactly the
 * suggestion's, and never beside the preference suggestion, the client
 * question or the morning line. This file only DECODES it (a whitelist: a
 * suggestion id, its sentence, at most four facts with an in-app link or
 * none, a kind and what a Yes does; once answered here, its state and the
 * route's note), so a saved chat that holds anything else under the key
 * draws no line.
 *
 * "A suggestion shown in chat marks its bell row read": a line on screen
 * notes its suggestion here (`noteNoticeSeen`), so the bell shows that
 * suggestion's quiet row as read, in every window of the app (localStorage)
 * and in this one (a window event).
 *
 * IMPORT-FREE (no lib/api): the bell is on every page and many test files
 * mock lib/api wholesale (lib/reviewLine's rule).
 */

export type WorkNoticeKind = "open_item" | "stalled_work" | "new_files";
/** What a Yes does: "chat" opens a new chat in that folder (nothing starts),
 *  "run" starts the work there. */
export type WorkNoticeHow = "chat" | "run";
/** The answer given on this line (stored on the message). */
export type WorkNoticeState = "yes" | "no" | "stop" | "gone";

export interface WorkNoticeFact {
  text: string;
  /** An in-app link ("/sessions/…"), or "" for none. */
  link: string;
}

export interface ChatWorkNotice {
  id: string;
  /** The suggestion's own sentence ("“Tidy the intake folder” failed on 29
   *  November and was not picked up again. Look at it?"). */
  title: string;
  facts: WorkNoticeFact[];
  kind: WorkNoticeKind;
  how: WorkNoticeHow;
  state?: WorkNoticeState;
  /** What the answer's route said (or the line's own words for it). */
  note?: string;
}

export const WORK_NOTICE_YES = "Yes";
export const WORK_NOTICE_NO = "No";
export const WORK_NOTICE_STOP = "Stop suggesting this kind";
/** After No (the route says nothing more). */
export const WORK_NOTICE_AFTER_NO = "OK. Iron Jarvis won't suggest this again.";
/** After a Yes that started the work in its folder. */
export const WORK_NOTICE_AFTER_RUN = "Started in that folder. Its result will come back to this chat.";
/** After a Yes that opens a chat (when the route gave no note). */
export const WORK_NOTICE_AFTER_CHAT = "A new chat opens in that folder. Nothing starts until you send.";
/** An answer to a suggestion that was answered elsewhere or withdrawn (a 404
 *  or 409): the line's own words, never the route's engine text (the phone
 *  says the same, `notice_phone.NOT_WAITING`). */
export const WORK_NOTICE_GONE = "That suggestion was already answered or is no longer true, so nothing changed.";

const ID_RE = /^prop_[0-9a-f]{6,32}$/;
const KINDS: readonly WorkNoticeKind[] = ["open_item", "stalled_work", "new_files"];
const STATES: readonly WorkNoticeState[] = ["yes", "no", "stop", "gone"];
const TITLE_MAX = 240;
const FACT_MAX = 200;
const NOTE_MAX = 300;
const FACTS_MAX = 4;

function inApp(link: unknown): string {
  return typeof link === "string" && link.startsWith("/") && !link.startsWith("//") ? link : "";
}

/** The reply's `work_notice` (or a saved message's `workNotice`), or null
 *  for anything else. */
export function decodeWorkNotice(raw: unknown): ChatWorkNotice | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.id !== "string" || !ID_RE.test(r.id)) return null;
  if (typeof r.title !== "string" || !r.title.trim()) return null;
  if (!KINDS.includes(r.kind as WorkNoticeKind)) return null;
  if (r.how !== "chat" && r.how !== "run") return null;
  const facts: WorkNoticeFact[] = [];
  if (Array.isArray(r.facts)) {
    for (const f of r.facts) {
      if (!f || typeof f !== "object" || Array.isArray(f)) continue;
      const t = (f as Record<string, unknown>).text;
      if (typeof t !== "string" || !t.trim()) continue;
      facts.push({ text: t.slice(0, FACT_MAX), link: inApp((f as Record<string, unknown>).link) });
      if (facts.length >= FACTS_MAX) break;
    }
  }
  const out: ChatWorkNotice = {
    id: r.id,
    title: r.title.slice(0, TITLE_MAX),
    facts,
    kind: r.kind as WorkNoticeKind,
    how: r.how,
  };
  if (STATES.includes(r.state as WorkNoticeState)) {
    out.state = r.state as WorkNoticeState;
    if (typeof r.note === "string" && r.note.trim()) out.note = r.note.slice(0, NOTE_MAX);
  }
  return out;
}

/** The page's own routes for the three answers (03-a's, unchanged). */
export function workNoticeApprovePath(id: string): string {
  return `/proposals/${encodeURIComponent(id)}/approve`;
}

export function workNoticeRejectPath(id: string): string {
  return `/proposals/${encodeURIComponent(id)}/reject`;
}

/* ------------------------------------------------- the bell row read */

/** The suggestions whose line was shown, in storage (the newest `SEEN_MAX`). */
export const NOTICES_SEEN_KEY = "ij.workNotice.seen";
export const NOTICES_SEEN_MAX = 60;
/** Said on `window` when a line was shown here (detail: the suggestion id). */
export const NOTICE_SEEN_EVENT = "ij:work-notice-seen";

function readSeen(): string[] {
  try {
    const raw = window.localStorage.getItem(NOTICES_SEEN_KEY);
    const got = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(got) ? got.filter((n): n is string => typeof n === "string" && ID_RE.test(n)) : [];
  } catch {
    return [];
  }
}

/** Suggestions whose line was shown in this window (when storage is unavailable). */
const here = new Set<string>();

/** The line of suggestion `id` was shown under a reply: its bell row is read. */
export function noteNoticeSeen(id: string): void {
  if (!ID_RE.test(id)) return;
  here.add(id);
  try {
    const next = [id, ...readSeen().filter((n) => n !== id)].slice(0, NOTICES_SEEN_MAX);
    window.localStorage.setItem(NOTICES_SEEN_KEY, JSON.stringify(next));
  } catch {
    /* no storage: this window still knows */
  }
  try {
    window.dispatchEvent(new CustomEvent(NOTICE_SEEN_EVENT, { detail: id }));
  } catch {
    /* no window (a test's bare environment) */
  }
}

/** Was the line of suggestion `id` shown (in this window or another of the app's)? */
export function noticeSeen(id: string | null | undefined): boolean {
  if (!id) return false;
  return here.has(id) || readSeen().includes(id);
}

/** Tests: forget this window's notes. */
export function resetNoticesSeen(): void {
  here.clear();
}

/* ------------------------------------------- answers kept for every save */

/** The answers given in this window, by suggestion id (a suggestion rides
 *  ONE reply, ever, so its id names one line). */
export type SettledWorkNotices = Map<string, ChatWorkNotice>;

/** The save hazard the client question has too: a turn that began before the
 *  owner answered ends with a history still holding the open line. Every
 *  save runs through this with the answers given in this window. */
export function applySettledNotices<M extends { workNotice?: unknown }>(
  msgs: M[],
  settled: ReadonlyMap<string, ChatWorkNotice>,
): M[] {
  if (settled.size === 0) return msgs;
  let changed = false;
  const out = msgs.map((m) => {
    const line = decodeWorkNotice(m.workNotice);
    if (!line) return m;
    const done = settled.get(line.id);
    if (!done || done.state === line.state) return m;
    changed = true;
    return { ...m, workNotice: done };
  });
  return changed ? out : msgs;
}
