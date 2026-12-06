/**
 * Next leaps 19-c (build-out plan R5.10, idea 19): "This is the third time
 * you've done this. I can draft a skill for this in tonight's review." —
 * ONE quiet line under the reply that finished, on another day, a kind of
 * task last night's review saw done one time short of a repeat.
 *
 * The daemon decides it and claims it once per kind of task
 * (`learning/repeat_line.claim_for_turn`): both chat lanes carry
 * `repeat_line` ({id, times} or null), never beside another line. This file
 * only DECODES it (a whitelist: the line's id, how many times, and once
 * answered here its state and the route's note), so a saved chat that holds
 * anything else under the key draws no line, and keeps the answers given in
 * this window for every later save (the client question's save hazard).
 *
 * It says "I can draft", never "will be waiting": tonight's review drafts
 * only within its budget and its checks.
 *
 * IMPORT-FREE (no lib/api): many test files mock lib/api wholesale
 * (lib/reviewLine's rule).
 */

/** The answer given on this line (stored on the message). */
export type RepeatLineState = "no" | "stop" | "gone";

export interface ChatRepeatLine {
  id: string;
  /** How many times this kind of task has now been done (3 or more). */
  times: number;
  state?: RepeatLineState;
  /** What the answer's route said (or the line's own words for it). */
  note?: string;
}

export const REPEAT_LINE_NOT_FOR_THIS = "Not for this";
export const REPEAT_LINE_STOP = "Stop noticing repeats";
/** After "Not for this" (when the route gave no note). */
export const REPEAT_LINE_AFTER_NO = "OK. Iron Jarvis won't draft a skill for this.";
/** After "Stop noticing repeats" (when the route gave no note). */
export const REPEAT_LINE_AFTER_STOP =
  "Iron Jarvis won't point out repeats under replies any more. Turn it back on in Settings, under Night review.";
/** An answer to a line answered elsewhere (404 or 409): the line's own words. */
export const REPEAT_LINE_GONE = "That was already answered, so nothing changed.";
export const REPEAT_LINE_DRAFT = "I can draft a skill for this in tonight's review.";

const ID_RE = /^rpt_[0-9a-f]{12}$/;
const STATES: readonly RepeatLineState[] = ["no", "stop", "gone"];
const TIMES_MIN = 3;
const TIMES_MAX = 200;
const NOTE_MAX = 300;

/** The line's sentence: "This is the third time you've done this. I can
 *  draft a skill for this in tonight's review." (or "You've done this 4
 *  times now. …"). */
export function repeatLineWords(times: number): string {
  const head = times === 3 ? "This is the third time you've done this." : `You've done this ${times} times now.`;
  return `${head} ${REPEAT_LINE_DRAFT}`;
}

/** The reply's `repeat_line` (or a saved message's `repeatLine`), or null for
 *  anything else. */
export function decodeRepeatLine(raw: unknown): ChatRepeatLine | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.id !== "string" || !ID_RE.test(r.id)) return null;
  if (typeof r.times !== "number" || !Number.isInteger(r.times)) return null;
  if (r.times < TIMES_MIN || r.times > TIMES_MAX) return null;
  const out: ChatRepeatLine = { id: r.id, times: r.times };
  if (STATES.includes(r.state as RepeatLineState)) {
    out.state = r.state as RepeatLineState;
    if (typeof r.note === "string" && r.note.trim()) out.note = r.note.slice(0, NOTE_MAX);
  }
  return out;
}

/** "Not for this": final for that kind of task (the daemon's route). */
export function repeatLineNotForThisPath(id: string): string {
  return `/repeats/${encodeURIComponent(id)}/not-for-this`;
}

/** "Stop noticing repeats": the setting off, with Undo (the daemon's route). */
export const REPEAT_LINE_STOP_PATH = "/repeats/stop";

/** The answers given in this window, by line id (a line rides ONE reply). */
export type SettledRepeatLines = Map<string, ChatRepeatLine>;

/** Every save runs through this with the answers given in this window: a
 *  turn that began before the owner answered ends with a history still
 *  holding the open line. */
export function applySettledRepeatLines<M extends { repeatLine?: unknown }>(
  msgs: M[],
  settled: ReadonlyMap<string, ChatRepeatLine>,
): M[] {
  if (settled.size === 0) return msgs;
  let changed = false;
  const out = msgs.map((m) => {
    const line = decodeRepeatLine(m.repeatLine);
    if (!line) return m;
    const done = settled.get(line.id);
    if (!done || done.state === line.state) return m;
    changed = true;
    return { ...m, repeatLine: done };
  });
  return changed ? out : msgs;
}
