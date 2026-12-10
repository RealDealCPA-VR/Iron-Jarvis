/**
 * By month and by year (next leaps 04-d; build-out plan R5.3, idea 04 "Pick up
 * where you left off").
 *
 * A client's page shows a line per month and per year (`GET /clients/{id}`'s
 * `rollups`; the daemon's `workmap/rollups.py` is the contract): how many
 * pieces of work, files, decisions, and open items opened and closed, counted
 * from the record with no model call. Each line with decisions opens to list
 * them.
 *
 * - The owner's screen only: nothing here is told to a model.
 * - Read with the client's page, never polled.
 * - A failed count is said in the daemon's words, never "nothing here".
 *
 * Decoders keep only what is shown, typed. No imports from lib/api.
 */

export interface RollupDecision {
  text: string;
  entryId: string;
}

export interface RollupLine {
  /** "2025-03" for a month, "2025" for a year. */
  key: string;
  pieces: number;
  files: number;
  decisions: number;
  opened: number;
  closed: number;
  decided: RollupDecision[];
}

export interface Rollups {
  months: RollupLine[];
  years: RollupLine[];
  unreadable: boolean;
  words: string;
}

/** The section's heading and its one sentence. */
export const BY_PERIOD = "By month and by year";
export const BY_PERIOD_ABOUT =
  "Counted from the work on record in these folders: pieces of work, files, decisions, and open items opened and closed.";
export const BY_MONTH = "By month";
export const BY_YEAR = "By year";

const MONTH_KEY = /^(\d{4})-(0[1-9]|1[0-2])$/;
const YEAR_KEY = /^\d{4}$/;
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

function n(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
}

function text(v: unknown, max = 400): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function line(v: unknown, key: RegExp): RollupLine | null {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  const o = v as Record<string, unknown>;
  const k = text(o.key, 10);
  if (!key.test(k)) return null;
  const decided = (Array.isArray(o.decided) ? o.decided : [])
    .map((d): RollupDecision | null => {
      if (!d || typeof d !== "object" || Array.isArray(d)) return null;
      const dd = d as Record<string, unknown>;
      const t = text(dd.text).trim();
      return t ? { text: t, entryId: text(dd.entry_id, 200) } : null;
    })
    .filter((d): d is RollupDecision => d !== null)
    .slice(0, 8);
  return {
    key: k,
    pieces: n(o.pieces),
    files: n(o.files),
    decisions: n(o.decisions),
    opened: n(o.opened),
    closed: n(o.closed),
    decided,
  };
}

function lines(v: unknown, key: RegExp, max: number): RollupLine[] {
  return (Array.isArray(v) ? v : [])
    .map((x) => line(x, key))
    .filter((x): x is RollupLine => x !== null)
    .slice(0, max);
}

/** The section, or null (not a client now, or not this daemon's answer). */
export function decodeRollups(raw: unknown): Rollups | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const o = raw as Record<string, unknown>;
  return {
    months: lines(o.months, MONTH_KEY, 12),
    years: lines(o.years, YEAR_KEY, 10),
    unreadable: o.unreadable === true,
    words: text(o.words),
  };
}

/** "March 2025" for "2025-03", "2025" for "2025". */
export function periodName(key: string): string {
  const m = MONTH_KEY.exec(key);
  if (m) return `${MONTH_NAMES[Number(m[2]) - 1]} ${m[1]}`;
  return YEAR_KEY.test(key) ? key : "";
}

function many(count: number, one: string, more: string): string {
  return `${count} ${count === 1 ? one : more}`;
}

/** "2 pieces of work · 4 files · 2 decisions · 1 open item opened, 1 closed"
 *  (a count of none is left out, but the pieces of work). */
export function periodWords(l: RollupLine): string {
  const bits = [many(l.pieces, "piece of work", "pieces of work")];
  if (l.files) bits.push(many(l.files, "file", "files"));
  if (l.decisions) bits.push(many(l.decisions, "decision", "decisions"));
  if (l.opened && l.closed) bits.push(`${many(l.opened, "open item", "open items")} opened, ${l.closed} closed`);
  else if (l.opened) bits.push(`${many(l.opened, "open item", "open items")} opened`);
  else if (l.closed) bits.push(`${many(l.closed, "open item", "open items")} closed`);
  return bits.join(" · ");
}
