/**
 * Idea 09, phase 09-c: "Wait until" (master plan R4.21, D-09.2).
 *
 * A Wait until step parks its run (status `waiting_until`, never `waiting`:
 * nothing is asked of anyone) until a time, a new file in a folder, a start
 * of some kind, or a check that passes; the daemon carries it on by itself
 * (workflows/waits.py). The words here are the daemon's own (`what_words`,
 * the run's `waiting_json.line`), so the canvas, the draft card and Run
 * history say the same thing.
 *
 * Pure: no React, no fetch.
 */

import { describeCondition } from "./blocks";

/** The step kind (workflows/engine.WAIT_KIND). */
export const WAIT_KIND = "wait_until";
/** A run parked on a wait (workflows/models.WAITING_UNTIL). */
export const WAITING_UNTIL = "waiting_until";
/** D-09.2: a wait lasts at most 30 days, and that is also the default. */
export const WAIT_MAX_MINUTES = 30 * 24 * 60;
export const WAIT_MAX_DAYS = 30;
/** A file or a check is looked at no more often than this. */
export const WAIT_CHECK_EVERY_MIN = 15;
/** The row's calm note (D-09.2), said wherever a wait is set up. */
export const WAIT_CALM_NOTE =
  "Checks at most every 15 minutes, each counted against the run's limits, and stop near account limits.";
/** A run that waits for days is read once a minute, never every 2 seconds
 *  (its end arrives as an event too). */
export const WAIT_POLL_MS = 60_000;

/** What a wait can wait for, in the order the panel offers them. */
export const UNTIL_KINDS = ["time", "file", "start", "check"] as const;
export type UntilKind = (typeof UNTIL_KINDS)[number];

export const UNTIL_LABEL: Record<UntilKind, string> = {
  time: "A time",
  file: "A new file in a folder",
  start: "Something arrives",
  check: "A check passes",
};

/** The starts a wait can wait for (workflows/waits.WAIT_START_KINDS), in the
 *  daemon's words. */
export const START_WORDS: Record<string, string> = {
  webhook: "a webhook call",
  email: "an email",
  calendar: "a calendar event",
  phone: "a phone message",
  slack: "a Slack message",
  file: "a file in a watched folder",
  download: "a download",
  run_ended: "another task that ends short",
};

type Obj = Record<string, unknown>;

function obj(v: unknown): Obj {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
}

/** Which one thing `until` waits for, or null (none, or more than one). */
export function untilKind(until: unknown): UntilKind | null {
  const u = obj(until);
  const found = UNTIL_KINDS.filter((k) => u[k] && typeof u[k] === "object" && !Array.isArray(u[k]));
  return found.length === 1 ? found[0] : null;
}

/** "30 days", "2 hours", "1 day and 6 hours" (waits.minutes_words). */
export function minutesWords(n: number): string {
  const total = Math.max(0, Math.floor(Number.isFinite(n) ? n : 0));
  const days = Math.floor(total / 1440);
  const hours = Math.floor((total % 1440) / 60);
  const mins = total % 60;
  const parts: string[] = [];
  for (const [value, word] of [
    [days, "day"],
    [hours, "hour"],
    [mins, "minute"],
  ] as const) {
    if (value) parts.push(`${value} ${word}${value === 1 ? "" : "s"}`);
  }
  if (!parts.length) return "0 minutes";
  return parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** What a wait waits for, as written (waits.what_words): "30 minutes have
 *  passed", "1 hour has passed", "a new file named *.pdf is in Inbox", "an email arrives that
 *  says “invoice”", "the check with “x” passes (…)". */
export function waitWhatWords(until: unknown): string {
  const kind = untilKind(until);
  if (!kind) return "something";
  const part = obj(obj(until)[kind]);
  if (kind === "time") {
    const at = String(part.at ?? "").trim();
    if (part.after_minutes != null && !at) {
      const n = Math.trunc(Number(part.after_minutes));
      if (!Number.isFinite(n)) return "a time";
      // "1 hour has passed", "30 minutes have passed" (waits.what_words).
      return `${minutesWords(n)} ${n === 1 || n === 60 || n === 1440 ? "has" : "have"} passed`;
    }
    return at || "a time";
  }
  if (kind === "file") {
    const folder = String(part.folder ?? "").trim() || "a folder";
    const glob = String(part.glob ?? "").trim();
    const named = glob && glob !== "*" ? ` named ${glob}` : "";
    return `a new file${named} is in ${folder}`;
  }
  if (kind === "start") {
    const start = String(part.kind ?? "").trim().toLowerCase();
    const words = START_WORDS[start] ?? "a start";
    const match = String(part.match ?? "").split(/\s+/).filter(Boolean).join(" ").slice(0, 80);
    return `${words} arrives${match ? ` that says “${match}”` : ""}`;
  }
  const tool = String(part.tool ?? "").trim() || "a tool";
  const cond = describeCondition(part.condition);
  return `the check with “${tool}” passes${cond ? ` (${cond})` : ""}`;
}

/** The card's one line: "Wait until 30 minutes have passed". */
export function waitStepWords(until: unknown): string {
  return `Wait until ${waitWhatWords(until)}`;
}

/** The units "Stop waiting after" offers, in minutes each. */
export const WAIT_LIMIT_UNITS = { days: 1440, hours: 60, minutes: 1 } as const;
export type WaitLimitUnit = keyof typeof WAIT_LIMIT_UNITS;

/** The shortest limit a wait may have, in minutes (workflows/waits.least_limit):
 *  a file is looked for at most every 15 minutes and a check at most every
 *  `every_minutes`, so a shorter limit would stop it before it looked. A time
 *  or a start: 1. */
export function waitLeastLimit(until: unknown): number {
  const u = obj(until);
  const kind = untilKind(u);
  if (kind === "file") return WAIT_CHECK_EVERY_MIN;
  if (kind === "check") {
    const every = Math.trunc(Number(obj(u.check).every_minutes));
    return Number.isFinite(every) && every > WAIT_CHECK_EVERY_MIN ? Math.min(every, 1440) : WAIT_CHECK_EVERY_MIN;
  }
  return 1;
}

/** The largest unit a limit is a whole number of: 2880 -> days, 120 ->
 *  hours, 2000 -> minutes. The panel shows the limit the step really has,
 *  never a rounded number of days. */
export function waitLimitUnit(minutes: number): WaitLimitUnit {
  const n = Math.trunc(minutes);
  if (n > 0 && n % 1440 === 0) return "days";
  if (n > 0 && n % 60 === 0) return "hours";
  return "minutes";
}

/** The limit in words: "Stops waiting after 30 days." */
export function waitLimitWords(minutes: unknown, onTimeout: unknown): string {
  const n = Number(minutes);
  const limit = minutesWords(Number.isFinite(n) && n > 0 ? n : WAIT_MAX_MINUTES);
  return onTimeout === "continue"
    ? `Stops waiting after ${limit}, then carries on.`
    : `Stops waiting after ${limit}; the run then fails.`;
}

/** A parked wait's own line from the run (`waiting_json.line`, "Waiting until
 *  …"), or null when the run is not waiting until something. */
export function waitingUntilLine(run: { status?: unknown; waiting_json?: unknown }): string | null {
  if (String(run.status ?? "") !== WAITING_UNTIL) return null;
  try {
    const w = obj(JSON.parse(String(run.waiting_json ?? "") || "{}"));
    const line = typeof w.line === "string" ? w.line.trim() : "";
    return line || "Waiting until something happens.";
  } catch {
    return "Waiting until something happens.";
  }
}

/** A fresh `until` of one kind, for the panel's picker. */
export function blankUntil(kind: UntilKind): Obj {
  if (kind === "time") return { time: { after_minutes: 60 } };
  if (kind === "file") return { file: { folder: "", glob: "*" } };
  if (kind === "start") return { start: { kind: "email", match: "" } };
  return {
    check: {
      tool: "",
      args: {},
      condition: { left: "{{result}}", op: "contains", right: "" },
      every_minutes: WAIT_CHECK_EVERY_MIN,
    },
  };
}
