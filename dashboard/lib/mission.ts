// THE MISSION VIEW (v1.307.0) — shapes, decoders and pure helpers for the
// Agents page's mission layout: one objective, Jarvis runs the team, the
// deliverable first and the workforce underneath it.
//
// Lives OUTSIDE lib/api.ts on purpose: ~71 test files mock that module
// wholesale, and a decoder imported from it would read as "failed" under every
// one of those mocks (the lib/etag.ts / lib/preferences.ts rule).
//
// Every decoder is a WHITELIST: a field the daemon did not send reads as its
// honest empty value, never as a guess. Progress in particular keeps the
// daemon's `pct: null` — "no count behind this bar" — instead of inventing one.

import { doneNotCheckedWords, outcomeWords, statusWords, uncheckedWords, type StatusWords } from "@/lib/statusWords";
import { secondsText } from "@/lib/durationWords";
import { landAt } from "@/lib/olderMessages";

export type MemberStatus =
  | "queued"
  | "working"
  | "waiting_you"
  | "waiting_remote"
  | "done"
  | "failed"
  | "cancelled";

export interface MissionProgress {
  /** 0–100, or null when nothing COUNTS this member's progress. */
  pct: number | null;
  label: string;
  /** done | queued | plan | steps | waiting | failed | cancelled */
  basis: string;
}

export interface WaitingOn {
  approval_id: string;
  tool: string;
  /** v1.352.0 (G25): can the action be undone (the daemon's verdict)?
   *  Absent when there is nothing to say (read-only, the plan ask). */
  reversible?: boolean;
  /** v1.356.0 (G79): a priced ask's cost sentence (SpendCheck.words), from
   *  pending_for; absent for an unpriced ask. */
  cost_note?: string;
  /** v1.455.0 (Wave F, item 13): why it asks and who, when the daemon says
   *  (read through lib/askWhy). */
  why?: string;
  asker?: string;
}

export interface MissionMember {
  session_id: string | null;
  agent: string;
  name: string;
  kind: "builtin" | "custom" | "remote";
  task: string;
  status: MemberStatus;
  progress: MissionProgress;
  activity: string;
  waiting_on: WaitingOn | null;
  steps: number;
  result: string;
  files: string[];
  started_at: string | null;
  finished_at: string | null;
  /** v1.309.0: the provider / model this teammate's run asked for ("" when
   *  the daemon did not say — an older daemon, or the default route). */
  provider: string;
  model: string;
  /** v1.395.0 review: why the team router gave this teammate its piece
   *  ("local: good record for reading"); "" when the planner named it, or an
   *  older daemon. */
  reason?: string;
}

export type ActivityTone = "ok" | "warn" | "info" | "ask";

export interface MissionActivity {
  at: string | null;
  who: string;
  session_id: string | null;
  text: string;
  tone: ActivityTone;
}

export interface WorklistSummary {
  total: number;
  done: number;
  failed: number;
  pending: number;
  doing: number;
}

export interface MissionView {
  session: {
    id: string;
    /** The MODEL-FACING task (a continuation's carries the recap). */
    task: string;
    /** v1.309.0: the user's OWN words — a continuation's follow-up, not the
     *  recap wrapped around it. Falls back to `task` on an older daemon. */
    objective: string;
    status: string;
    outcome: string | null;
    /** The intelligence plan, release 4: plan steps that were done but could
     *  not be checked (null or absent for none). */
    unchecked_steps?: number | null;
    project_id: string | null;
    created_at: string | null;
    finished_at: string | null;
    /** v1.309.0: the app stopped (an update, a crash) while this ran. */
    interrupted: boolean;
    /** v1.309.0: the newest session continuing this one, or null. */
    continued_as: string | null;
    provider: string;
    model: string;
    /** v1.309.0: one plain sentence when a failover / downgrade touched this
     *  mission, else "". The daemon words it; the page only shows it. */
    route_note: string;
    /** Leap 08-d: the goal whose try this objective is (a goal given to the
     *  team), else "" (absent on an older daemon). Its screen then offers
     *  the goal's doors, never Continue / Run it again / Retry. */
    goal_id?: string;
  };
  coordinator: { name: string; status: MemberStatus; waiting_on: WaitingOn | null; steps: number };
  members: MissionMember[];
  progress: { done: number; total: number };
  activity: MissionActivity[];
  deliverable: { text: string; documents: string[]; worklist: WorklistSummary | null };
}

export interface MissionRow {
  id: string;
  objective: string;
  status: string;
  /** v1.309.0: the mission or one of its teammates is parked on an ask. */
  waiting: boolean;
  outcome: string | null;
  /** Release 4 of the intelligence plan; absent on an older row. */
  unchecked_steps?: number | null;
  project_id: string | null;
  /** Leap 08-d: the goal whose try this objective is, else "". */
  goal_id?: string;
  created_at: string | null;
  finished_at: string | null;
}

/** A positive whole count of unchecked plan steps, else null. */
export function uncheckedCount(v: unknown): number | null {
  return typeof v === "number" && Number.isInteger(v) && v > 0 ? v : null;
}

export const MISSION_TERMINAL = new Set(["completed", "failed", "cancelled"]);
// v1.420.0: waiting_remote = another computer took the job and reports back
// later (it is waiting on that computer, never on the user).
const STATUSES: MemberStatus[] = ["queued", "working", "waiting_you", "waiting_remote", "done", "failed", "cancelled"];
const TONES: ActivityTone[] = ["ok", "warn", "info", "ask"];

type Obj = Record<string, unknown>;

function obj(v: unknown): Obj {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
}
function str(v: unknown): string {
  return typeof v === "string" ? v : "";
}
function strOrNull(v: unknown): string | null {
  return typeof v === "string" && v ? v : null;
}
function num(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) ? v : 0;
}
function strList(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x !== "") : [];
}
function status(v: unknown): MemberStatus {
  return STATUSES.includes(v as MemberStatus) ? (v as MemberStatus) : "queued";
}
function waiting(v: unknown): WaitingOn | null {
  const o = obj(v);
  const id = str(o.approval_id);
  return id ? { approval_id: id, tool: str(o.tool) } : null;
}

export function decodeProgress(v: unknown): MissionProgress {
  const o = obj(v);
  const raw = o.pct;
  const pct =
    typeof raw === "number" && Number.isFinite(raw) ? Math.max(0, Math.min(100, Math.round(raw))) : null;
  return { pct, label: str(o.label), basis: str(o.basis) };
}

function decodeMember(v: unknown): MissionMember | null {
  const o = obj(v);
  const agent = str(o.agent);
  if (!agent) return null;
  const kind = o.kind === "custom" || o.kind === "remote" ? o.kind : "builtin";
  return {
    session_id: strOrNull(o.session_id),
    agent,
    name: str(o.name) || agent,
    kind,
    task: str(o.task),
    status: status(o.status),
    progress: decodeProgress(o.progress),
    activity: str(o.activity),
    waiting_on: waiting(o.waiting_on),
    steps: num(o.steps),
    result: str(o.result),
    files: strList(o.files),
    started_at: strOrNull(o.started_at),
    finished_at: strOrNull(o.finished_at),
    provider: str(o.provider),
    model: str(o.model),
    reason: str(o.reason).slice(0, 300),
  };
}

function decodeActivity(v: unknown): MissionActivity | null {
  const o = obj(v);
  const text = str(o.text);
  if (!text) return null;
  return {
    at: strOrNull(o.at),
    who: str(o.who),
    session_id: strOrNull(o.session_id),
    text,
    tone: TONES.includes(o.tone as ActivityTone) ? (o.tone as ActivityTone) : "info",
  };
}

/** `GET /sessions/{id}/mission` → a view, or null when not found / not a shape. */
export function decodeMission(raw: unknown): MissionView | null {
  const o = obj(raw);
  if (o.found !== true) return null;
  const s = obj(o.session);
  if (!str(s.id)) return null;
  const c = obj(o.coordinator);
  const p = obj(o.progress);
  const d = obj(o.deliverable);
  const w = d.worklist == null ? null : obj(d.worklist);
  return {
    session: {
      id: str(s.id),
      task: str(s.task),
      objective: str(s.objective) || str(s.task),
      status: str(s.status),
      outcome: strOrNull(s.outcome),
      unchecked_steps: uncheckedCount(s.unchecked_steps),
      project_id: strOrNull(s.project_id),
      created_at: strOrNull(s.created_at),
      finished_at: strOrNull(s.finished_at),
      interrupted: s.interrupted === true,
      continued_as: strOrNull(s.continued_as),
      provider: str(s.provider),
      model: str(s.model),
      route_note: str(s.route_note),
      goal_id: str(s.goal_id),
    },
    coordinator: {
      name: str(c.name) || "Jarvis",
      status: status(c.status),
      waiting_on: waiting(c.waiting_on),
      steps: num(c.steps),
    },
    members: (Array.isArray(o.members) ? o.members : [])
      .map(decodeMember)
      .filter((m): m is MissionMember => m !== null),
    progress: { done: num(p.done), total: num(p.total) },
    activity: (Array.isArray(o.activity) ? o.activity : [])
      .map(decodeActivity)
      .filter((a): a is MissionActivity => a !== null),
    deliverable: {
      text: str(d.text),
      documents: strList(d.documents),
      worklist: w
        ? { total: num(w.total), done: num(w.done), failed: num(w.failed), pending: num(w.pending), doing: num(w.doing) }
        : null,
    },
  };
}

/** `GET /missions` → rows, newest first as the daemon sent them. */
export function decodeMissions(raw: unknown): MissionRow[] {
  const list = obj(raw).missions;
  if (!Array.isArray(list)) return [];
  const out: MissionRow[] = [];
  for (const v of list) {
    const o = obj(v);
    const id = str(o.id);
    if (!id) continue;
    out.push({
      id,
      objective: str(o.objective),
      status: str(o.status),
      waiting: o.waiting === true,
      outcome: strOrNull(o.outcome),
      unchecked_steps: uncheckedCount(o.unchecked_steps),
      project_id: strOrNull(o.project_id),
      goal_id: str(o.goal_id),
      created_at: strOrNull(o.created_at),
      finished_at: strOrNull(o.finished_at),
    });
  }
  return out;
}

/* ------------------------------------------------------------- the URL --- */

/**
 * The Agents page's screens (v1.308.0 — the round table is gone):
 *
 *   mission  `/agents` (New task), `?mission=<id>`, and a PROJECT's mission
 *            screen `?project=<pid>[&mission=<id>]` — objectives scoped to the
 *            project and worked by its team.
 *   team     `?view=team` — "Your team": every agent, create / edit / faces /
 *            inbox / files / coach. `?world=general` (the old General rooms)
 *            lands here too. v1.309.0: `&agent=<roster name>` opens it with
 *            that agent selected — where an agent's notifications land.
 *   room     `?thread=<id>` — a conversation from the old round table (or a
 *            chat @-mention panel), READ-ONLY. Every link that ever pointed
 *            at a room (the palette, chat's "open in Agents") still resolves.
 *   guide    `?talk=…&ask=…` — the old "Ask the Guide" link; it now hands the
 *            question to CHAT as an @guide mention.
 */
export type AgentsRoute =
  | { kind: "mission"; id: string; project: string }
  | { kind: "team"; agent?: string }
  | { kind: "room"; thread: string; at?: number }
  | { kind: "guide"; ask: string };

export function parseAgentsRoute(search: string): AgentsRoute {
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(search);
  } catch {
    return { kind: "mission", id: "", project: "" };
  }
  const v = (k: string) => (params.get(k) || "").trim();
  if (v("thread")) {
    // 48-c: a history hit names the message too (`at`, its place in the
    // room); the key is ABSENT without one, as the bare room route was.
    const at = landAt(v("at"));
    return at === null ? { kind: "room", thread: v("thread") } : { kind: "room", thread: v("thread"), at };
  }
  if (v("talk") || v("ask")) return { kind: "guide", ask: v("ask") };
  if (v("view") === "team" || v("world") === "general") {
    // The key is ABSENT for a bare team link (never `agent: ""`): the bare
    // route is pinned as exactly `{kind: "team"}` since v1.307.0.
    return v("agent") ? { kind: "team", agent: v("agent") } : { kind: "team" };
  }
  return { kind: "mission", id: v("mission"), project: v("project") };
}

export function agentsPath(route: AgentsRoute): string {
  switch (route.kind) {
    case "team":
      return route.agent ? `/agents?view=team&agent=${encodeURIComponent(route.agent)}` : "/agents?view=team";
    case "room":
      return `/agents?thread=${encodeURIComponent(route.thread)}${
        typeof route.at === "number" ? `&at=${route.at}` : ""
      }`;
    case "guide":
      return route.ask ? `/agents?talk=guide&ask=${encodeURIComponent(route.ask)}` : "/agents?talk=guide";
    case "mission": {
      const q: string[] = [];
      if (route.project) q.push(`project=${encodeURIComponent(route.project)}`);
      if (route.id) q.push(`mission=${encodeURIComponent(route.id)}`);
      return q.length ? `/agents?${q.join("&")}` : "/agents";
    }
  }
}

/** A mission's path — inside its project when it has one. */
export function missionPath(id?: string, project?: string): string {
  return agentsPath({ kind: "mission", id: id ?? "", project: project ?? "" });
}

/** "Ask the Guide" (v1.308.0): the question goes to CHAT as an @guide
 *  mention — prefilled, never auto-sent (the consent rule). */
export function guideChatPath(ask: string): string {
  return `/chat?ask=${encodeURIComponent(`@guide ${ask.trim()}`.trim())}`;
}

/* ----------------------------------------------------------- the words --- */

/** A teammate's (or the coordinator's) state in words. v1.352.0 (G17): read
 *  from the ONE status table (lib/statusWords), so a queued teammate reads
 *  "Queued" here as it does in the mission list beside it (it read "Waiting"
 *  on the card and "Queued" in the list), and "Stopped", "Done", "Failed"
 *  are the words the Sessions page and the board say too. */
export function statusWord(s: MemberStatus): string {
  return statusWords(s).word;
}

/** v1.351.0 (G09): the bell's own words for a finish that fell short
 *  (components/NotificationBell: "Your objective finished, but part of it
 *  failed"), so the screen and the bell say the same thing. */
export const PART_FAILED_HEADLINE = "Finished, but part of it failed";
export const NEEDS_YOU_HEADLINE = "Finished, but something needs you";

/** v1.351.0 (G09): how a FINISHED mission ended, in the bell's terms:
 *  "needs_you" (an ask went unanswered), "part_failed" (the ledger's
 *  completed_with_failures, or its worklist kept failed items), "done", or
 *  null while it is not finished. needs_you wins, as it does in the bell. */
export function missionFinish(v: MissionView): "done" | "needs_you" | "part_failed" | null {
  if (v.session.status !== "completed") return null;
  const outcome = v.session.outcome;
  if (outcome === "needs_you") return "needs_you";
  if (outcome === "completed_with_failures") return "part_failed";
  // A worklist that kept failed items is part of the objective that did not
  // get done, whatever the ledger's verdict on the coordinator's own calls.
  const failedItems = v.deliverable?.worklist?.failed ?? 0;
  if (typeof failedItems === "number" && failedItems > 0) return "part_failed";
  return "done";
}

/**
 * v1.358.0 (lane 8A): a recent objective's word and tone on the objectives
 * rail (MissionComposer) — the SAME verdict the mission screen's headline and
 * the bell give, from the ONE status table. A run parked on an ask (the
 * mission's or a teammate's) reads "Needs you"; a FINISHED objective reads its
 * outcome — "Needs you" / "Part failed" (amber) — never a plain "Done" over a
 * mission whose screen says "Finished, but part of it failed". (The rail's row
 * carries the ledger verdict only; a mission's worklist failures are folded
 * into that verdict when it finishes — orchestrator `_settle_finished_run`.)
 */
export function missionRowWords(
  r: Pick<MissionRow, "status" | "outcome" | "waiting" | "unchecked_steps">,
): StatusWords {
  if (r.waiting && (r.status === "active" || r.status === "queued")) return statusWords("waiting_you");
  const words = statusWords(r.status, r.outcome);
  // The intelligence plan, release 4: "Done, 1 step not checked", never a
  // plain "Done" over a plan step nobody could check.
  if (r.status === "completed" && !outcomeWords(r.outcome)) {
    return doneNotCheckedWords(uncheckedCount(r.unchecked_steps)) ?? words;
  }
  return words;
}

/** v1.351.0 (G09): the headline's tone. A finish that fell short or needs
 *  the user reads in the warn token, matching the bell's warning mark. */
export function missionHeadlineWarn(v: MissionView): boolean {
  const f = missionFinish(v);
  if (f === "needs_you" || f === "part_failed") return true;
  // The intelligence plan, release 4: done, but a step could not be checked.
  return f === "done" && uncheckedCount(v.session.unchecked_steps) !== null;
}

/** v1.449.0 (plan 0h.5 item 17): how long the mission took, in the app's
 *  duration words (lib/durationWords: "4 min 12 s") — the coordinator's
 *  start to its end, read off the session row's own stamps. "" while it is
 *  still at work (no end yet), or when either stamp is unreadable. */
export function missionTook(v: Pick<MissionView, "session">): string {
  const { created_at: a, finished_at: b } = v.session;
  if (!a || !b) return "";
  const x = Date.parse(a);
  const y = Date.parse(b);
  if (!Number.isFinite(x) || !Number.isFinite(y) || y < x) return "";
  return secondsText(y - x) ?? "";
}

/** v1.449.0: the actions the mission took — the coordinator's steps plus
 *  every teammate's (each `steps` is the daemon's count of that run's tool
 *  calls). 0 when nothing was counted. */
export function missionActions(v: Pick<MissionView, "coordinator" | "members">): number {
  const n = (x: unknown) => (typeof x === "number" && Number.isFinite(x) && x > 0 ? Math.floor(x) : 0);
  return n(v.coordinator.steps) + v.members.reduce((sum, m) => sum + n(m.steps), 0);
}

/** The one-line headline for the whole mission. v1.449.0 (plan 0h.5 item
 *  18): a session's verdict is the ONE status table's word (lib/statusWords
 *  — "Done", "Failed", "Stopped", "Queued", "Waiting for you"), never a
 *  second spelling here; the two bell headlines (needs you, part failed)
 *  stay the bell's own words. */
export function missionHeadline(v: MissionView): string {
  const st = v.session.status;
  if (st === "completed") {
    const f = missionFinish(v);
    if (f === "needs_you") return NEEDS_YOU_HEADLINE;
    if (f === "part_failed") return PART_FAILED_HEADLINE;
    // The intelligence plan, release 4: the bell's own sentence for the
    // same run ("Your objective is done. 1 step could not be checked").
    const done = statusWords("completed").word;
    const unchecked = uncheckedWords(v.session.unchecked_steps);
    return unchecked ? `${done}. ${unchecked}` : done;
  }
  if (st === "failed") return statusWords("failed").word;
  if (st === "cancelled") return statusWords("cancelled").word;
  if (st === "queued") return `${statusWords("queued").word}, waiting for a free slot`;
  const { done, total } = v.progress;
  if (v.coordinator.waiting_on || v.members.some((m) => m.status === "waiting_you"))
    return statusWords("waiting").word;
  if (total === 0) return "Jarvis is planning the work";
  return `${done} of ${total} teammate${total === 1 ? "" : "s"} done`;
}

/** "14:02" for an ISO stamp (local time); "" when unreadable. */
export function clock(iso: string | null): string {
  if (!iso) return "";
  // The daemon stores naive UTC; read a stamp without a zone as UTC.
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** A member's or file's basename for a chip. */
export function baseName(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}
