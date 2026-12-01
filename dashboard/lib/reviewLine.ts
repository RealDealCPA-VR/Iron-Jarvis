/**
 * THE MORNING LINE (17-b, build-out plan R3.22, idea 17): "3 suggestions
 * from last night. Open Improvements" under the first chat reply after last
 * night's review rang its bell row.
 *
 * The daemon decides it and claims it once (`improve/night_review.
 * claim_line`): both chat lanes carry `review_line` ({night, made, href} or
 * null) and this file only DECODES it (a whitelist: a night key, a count
 * above 0, the Improvements link, nothing else), so a saved chat that holds
 * anything else under the key draws no line.
 *
 * "Reading either clears both": the bell row and the chat line are one
 * notice. A line shown under a reply notes its night here (`noteNightSeen`),
 * so the bell counts that night's row as read (in every window of the app,
 * through localStorage, and in this one through a window event); the bell
 * read on the dashboard tells the daemon (`POST /improvements/night/seen`),
 * so no chat line follows it.
 *
 * IMPORT-FREE (no lib/api): the bell is on every page and many test files
 * mock lib/api wholesale (lib/buildLinks's rule).
 */

export interface ReviewLine {
  /** The night key: the local date the night window opened. */
  night: string;
  /** How many of that night's suggestions still wait. */
  made: number;
  /** Always the Improvements page. */
  href: string;
}

export const REVIEW_LINE_HREF = "/improvements";
/** The line's link words (the doors' own label for that page). */
export const REVIEW_LINE_LINK = "Open Improvements";
/** The nights whose line was shown, in storage (the newest `NIGHTS_SEEN_MAX`). */
export const NIGHTS_SEEN_KEY = "ij.nightReview.seen";
export const NIGHTS_SEEN_MAX = 14;
/** Said on `window` when a line was shown here (detail: the night key). */
export const NIGHT_SEEN_EVENT = "ij:night-review-seen";

const NIGHT_RE = /^\d{4}-\d{2}-\d{2}$/;
const MADE_MAX = 200;

/** "3 suggestions from last night" (the link follows it). */
export function reviewLineWords(made: number): string {
  const n = Math.floor(made);
  return `${n} suggestion${n === 1 ? "" : "s"} from last night`;
}

/** The reply's `review_line`, or null for anything else. */
export function decodeReviewLine(raw: unknown): ReviewLine | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const night = typeof r.night === "string" ? r.night : "";
  if (!NIGHT_RE.test(night)) return null;
  const made = r.made;
  if (typeof made !== "number" || !Number.isInteger(made) || made <= 0 || made > MADE_MAX) return null;
  if (r.href !== REVIEW_LINE_HREF) return null;
  return { night, made, href: REVIEW_LINE_HREF };
}

function readSeen(): string[] {
  try {
    const raw = window.localStorage.getItem(NIGHTS_SEEN_KEY);
    const got = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(got) ? got.filter((n): n is string => typeof n === "string" && NIGHT_RE.test(n)) : [];
  } catch {
    return [];
  }
}

/** Nights whose line was shown in this window (when storage is unavailable). */
const here = new Set<string>();

/** The line of `night` was shown under a reply: its bell row is read. */
export function noteNightSeen(night: string): void {
  if (!NIGHT_RE.test(night)) return;
  here.add(night);
  try {
    const next = [night, ...readSeen().filter((n) => n !== night)].slice(0, NIGHTS_SEEN_MAX);
    window.localStorage.setItem(NIGHTS_SEEN_KEY, JSON.stringify(next));
  } catch {
    /* no storage: this window still knows */
  }
  try {
    window.dispatchEvent(new CustomEvent(NIGHT_SEEN_EVENT, { detail: night }));
  } catch {
    /* no window (a test's bare environment) */
  }
}

/** Was the line of `night` shown (in this window or another of the app's)? */
export function nightSeen(night: string | null | undefined): boolean {
  if (!night) return false;
  return here.has(night) || readSeen().includes(night);
}

/** Tests: forget this window's notes. */
export function resetNightsSeen(): void {
  here.clear();
}
