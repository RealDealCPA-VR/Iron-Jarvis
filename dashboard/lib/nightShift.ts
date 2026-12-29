/**
 * NIGHT SHIFT — Coding sessions › Tonight (v1.398.0, phase N1 of
 * docs/NIGHT-SHIFT-PLAN.md; the daemon's routes/night.py and harness/night.py).
 *
 * The user queues coding tasks; inside the night window each starts by
 * itself as a NEW coding session on its own branch. This is the screen's
 * reading of `/build/night` (decoders that WHITELIST, the calls, the words).
 * Kept OUTSIDE lib/api.ts (~71 test files mock it wholesale).
 */

import { del, get, patch, post } from "@/lib/api";
import { localTime } from "@/lib/ironProxy";
import { decodeIssuesPart, issueLink, type IssuesPart } from "@/lib/nightIssues";
import { decodeNightLand, type NightLand } from "@/lib/nightLand";
import { pressedLines } from "@/lib/phonePresses";
import type { ReplyPicture } from "@/lib/replyPictures";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import { decodeRoomPart, type RoomPart } from "@/lib/sealedRoom";
import { outcomeWords, statusWords, type StatusWords } from "@/lib/statusWords";

export type NightState = "queued" | "running" | "done" | "failed" | "needs_you" | "stopped";

export const NIGHT_STATES: readonly NightState[] = ["queued", "running", "done", "failed", "needs_you", "stopped"];

export interface NightPick {
  provider: string;
  model: string;
  /** Next leaps 23-e: one of the user's coding tools in the council (its id;
   *  provider and model are then ""). */
  tool?: string;
}

export interface NightNote {
  kind: string;
  text: string;
  at: string | null;
}

export interface NightTask {
  id: string;
  folder: string;
  words: string;
  provider: string;
  model: string;
  team: boolean;
  tryOn: NightPick[];
  /** v1.424.0 (D6): the account its session runs on ("" = its vendor's
   *  Default; an older Iron Jarvis sends none). */
  account: string;
  state: NightState;
  threadId: string;
  branch: string;
  notes: NightNote[];
  /** v1.398.0 review: the user's MAIN folder changed while the task ran
   *  (its commands are not confined to its branch) — shown un-folded. */
  mainChanged: boolean;
  /** Next leaps 12-a: started from the phone with Start (its row says
   *  "From your phone"); an older Iron Jarvis sends none (false). */
  fromPhone: boolean;
  /** Next leaps 12-c: started by a paired computer (its name; "" = none):
   *  the row says "From laptop"; its ending goes home to that computer. */
  fromComputer: string;
  /** 12-a: it starts now, not in the night window. */
  startNow: boolean;
  /** 26-c: made from a GitHub issue ("From issue #12"): its number (0 =
   *  none), its title (plain text) and its page. */
  issue: number;
  issueTitle: string;
  issueUrl: string;
  startedAt: string | null;
  endedAt: string | null;
  /** Next leaps 46-b: the look ahead kept on the task (null = nothing to
   *  say; an older Iron Jarvis sends none). */
  forecast: NightForecast | null;
  /** Next leaps 46-c (D-46.2): marked "Any model": tonight's plan may start
   *  it on another account of its group or on one of the user's own local
   *  models (false on an older Iron Jarvis). */
  anyModel: boolean;
}

/** Next leaps 46-c: tonight's plan for one queued task the plan moves, puts
 *  on a local model or holds for its account's reset (the daemon's own
 *  sentence: every number measured or estimated). */
export interface NightPlanTask {
  place: "account" | "local" | "wait";
  where: string;
  words: string;
}

/** Next leaps 46-c (R5.39): tonight's plan — the one line ("3 tasks on
 *  Account A, 2 on Account B, …") and the tasks it places elsewhere. */
export interface NightPlan {
  words: string;
  tasks: Record<string, NightPlanTask>;
}

/** 46-c: the name of the runs-on choice that lets the plan place a task. */
export const ANY_MODEL_WORDS = "Any model";
/** 46-c: said once under the plan's line. */
export const PLAN_FROM_WORDS =
  "Planned from each account's last reads (measured) and the size of earlier tasks in each folder (estimated).";

export function decodePlan(raw: unknown): NightPlan | null {
  const r = rec(raw);
  const words = str(r?.words, 600).trim();
  if (!r || !words) return null;
  const tasks: Record<string, NightPlanTask> = {};
  const given = rec(r.tasks);
  for (const [id, value] of Object.entries(given ?? {})) {
    const t = rec(value);
    const place = t?.place;
    const sentence = str(t?.words, 600).trim();
    if (!t || !sentence || (place !== "account" && place !== "local" && place !== "wait")) continue;
    tasks[id.slice(0, 120)] = { place, where: str(t.where, 200).trim(), words: sentence };
  }
  return { words, tasks };
}

/** Next leaps 46-b: what the look ahead said about a task's account
 *  (harness/night.forecast_of): it would run its account out, so it started
 *  on another account of its group (`moved`) or waits for the user's press
 *  (`held`) — Start anyway or Wait for the reset (`choice`). */
export interface NightForecast {
  /** The daemon's own sentence ("<A> has 25% of its 5-hour window left
   *  (measured 3 minutes ago); …"). */
  words: string;
  held: boolean;
  moved: boolean;
  choice: "anyway" | "wait" | "";
  accountName: string;
  toName: string;
  resetsAt: string | null;
}

/** 46-b: the two presses on a held task (the owner's, never automatic). */
export const START_ANYWAY = "Start anyway";
export const WAIT_FOR_RESET = "Wait for the reset";

export function decodeForecast(raw: unknown): NightForecast | null {
  const r = rec(raw);
  const words = str(r?.words, 400).trim();
  if (!r || !words) return null;
  const choice = r.choice === "anyway" || r.choice === "wait" ? r.choice : "";
  return {
    words,
    held: r.held === true,
    moved: r.moved === true,
    choice,
    accountName: str(r.account_name, 120).trim(),
    toName: str(r.to_name, 120).trim(),
    resetsAt: typeof r.resets_at === "string" && r.resets_at ? r.resets_at : null,
  };
}

/** 46-b: the row's words about its account — the daemon's sentence, plus,
 *  on a held task, what happens next: what the night pass really does, with
 *  or without an answer ("" = nothing to say). The daemon's twin is
 *  `providers/forecast.held_words` (the agents' inbox and chat read it). */
export function forecastWords(f: NightForecast | null, now: Date = new Date()): string {
  if (!f) return "";
  if (!f.held) return f.words;
  const name = f.accountName || "its account";
  const at = f.resetsAt ? localTime(f.resetsAt, now) : "";
  if (f.choice === "wait" && at) {
    return `${f.words} You chose Wait for the reset: it starts by itself after ${name}'s reset at ${at}, or sooner when a read shows room.`;
  }
  if (f.choice === "anyway") return `${f.words} Starts on its account at the next chance (you chose Start anyway).`;
  if (!at) return `${f.words} Waits for your Start anyway, or for a new read that shows room.`;
  return `${f.words} It starts by itself when a read shows room, or after ${name}'s reset at ${at} unless a read then still finds it short.`;
}

/** 46-b: the presses show on a held task nobody has answered yet. */
export function asksForecast(t: Pick<NightTask, "state" | "forecast">): boolean {
  return t.state === "queued" && !!t.forecast?.held && !t.forecast.choice;
}

/** 46-b review: Wait for the reset is offered only when the reset time is
 *  known (with none there is nothing to wait for; Start anyway stays). */
export function asksWait(t: Pick<NightTask, "state" | "forecast">): boolean {
  return asksForecast(t) && !!t.forecast?.resetsAt;
}

/** 12-a: the words a row started from the phone carries. */
export const FROM_PHONE_WORDS = "From your phone";
/** 12-c: the words a row a paired computer started carries ("From laptop"). */
export function fromComputerWords(name: string): string {
  return `From ${name}`;
}

/** The note the row shows OPEN when the main folder changed (the daemon's
 *  "outside" note), else "" — never folded under "What happened". */
export function mainChangedWords(t: Pick<NightTask, "mainChanged" | "notes">): string {
  if (!t.mainChanged) return "";
  return t.notes.find((n) => n.kind === "outside")?.text ?? "Your main folder changed while this task ran.";
}

export interface NightWindow {
  start: string;
  end: string;
  open: boolean;
  /** The window in one plain sentence ("Starts at 11:00 PM tonight."). */
  words: string;
}

export interface NightList {
  tasks: NightTask[];
  window: NightWindow;
  atOnce: number;
  taskMinutes: number;
  cardWaitMinutes: number;
  emergencyStop: boolean;
  /** 29-a: the sealed room — how it stands, and ONE card per folder of a
   *  queued task that has not answered yet (lib/sealedRoom). */
  room: RoomPart;
  /** 26-c: each folder's "Queue issues labelled jarvis" switch and the
   *  issues labelled by someone else (lib/nightIssues). */
  issues: IssuesPart;
  /** 46-c: tonight's plan (null: nothing about it is known yet, Emergency
   *  stop is on, or an older Iron Jarvis). */
  plan: NightPlan | null;
}

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 20_000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function num(v: unknown, fallback: number): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

function decodePick(raw: unknown): NightPick | null {
  const r = rec(raw);
  const tool = str(r?.tool, 40).trim();
  if (tool) return { provider: "", model: "", tool };
  const provider = str(r?.provider, 120).trim();
  return provider ? { provider, model: str(r?.model, 300).trim() } : null;
}

/** One council pick as the daemon takes it: a coding tool, or a model. */
export function pickBody(p: NightPick): Record<string, string> {
  return p.tool ? { tool: p.tool } : { provider: p.provider, model: p.model };
}

function decodeNote(raw: unknown): NightNote | null {
  const r = rec(raw);
  const text = str(r?.text, 400).trim();
  if (!text) return null;
  return { kind: str(r?.kind, 40), text, at: typeof r?.at === "string" ? r.at : null };
}

export function decodeTask(raw: unknown): NightTask | null {
  const r = rec(raw);
  const id = str(r?.id, 120);
  if (!r || !id) return null;
  const state = (NIGHT_STATES as readonly string[]).includes(str(r.state, 20)) ? (r.state as NightState) : "queued";
  return {
    id,
    folder: str(r.folder, 1000),
    words: str(r.words),
    provider: str(r.provider, 120),
    model: str(r.model, 300),
    team: r.team === true,
    tryOn: (Array.isArray(r.try_on) ? (r.try_on as unknown[]) : []).map(decodePick).filter((p): p is NightPick => p !== null),
    account: str(r.account, 120),
    state,
    threadId: str(r.thread_id, 120),
    branch: str(r.branch, 300),
    notes: (Array.isArray(r.notes) ? (r.notes as unknown[]) : []).map(decodeNote).filter((n): n is NightNote => n !== null),
    mainChanged: r.main_changed === true,
    fromPhone: r.from_phone === true,
    fromComputer: r.from_peer === true ? str(r.from_computer, 80) : "",
    startNow: r.start_now === true,
    issue:
      r.source === "github_issue" && typeof r.issue === "number" && Number.isInteger(r.issue) && r.issue > 0
        ? r.issue
        : 0,
    issueTitle: r.source === "github_issue" ? str(r.source_title, 200) : "",
    issueUrl: r.source === "github_issue" ? issueLink(r.source_url) : "",
    startedAt: typeof r.started_at === "string" ? r.started_at : null,
    endedAt: typeof r.ended_at === "string" ? r.ended_at : null,
    forecast: decodeForecast(r.forecast),
    anyModel: r.any_model === true,
  };
}

export function decodeList(raw: unknown): NightList {
  const r = rec(raw);
  const w = rec(r?.window);
  const limits = rec(r?.limits);
  const rows: unknown[] = Array.isArray(r?.tasks) ? (r?.tasks as unknown[]) : [];
  return {
    tasks: rows.map(decodeTask).filter((t): t is NightTask => t !== null),
    window: {
      start: str(w?.start, 5),
      end: str(w?.end, 5),
      open: w?.open === true,
      words: str(w?.words, 300),
    },
    atOnce: num(limits?.at_once, 2),
    taskMinutes: num(limits?.task_minutes, 90),
    cardWaitMinutes: num(limits?.card_wait_minutes, 15),
    emergencyStop: r?.emergency_stop === true,
    room: decodeRoomPart(r?.room),
    issues: decodeIssuesPart(r?.issues),
    plan: decodePlan(r?.plan),
  };
}

// ------------------------------------------------------------------ calls

export async function listNight(): Promise<NightList> {
  return decodeList(await get<unknown>("/build/night"));
}

/** Next leaps 23-e review: one coding tool as Tonight's council lists it —
 *  `night` false when the night's rules do not let it work at night, and
 *  `why` says why (harness/council_night.night_tools). */
export interface NightCouncilTool {
  id: string;
  label: string;
  night: boolean;
  why: string;
}

export function decodeNightCouncilTools(raw: unknown): NightCouncilTool[] {
  const list = rec(raw)?.tools;
  if (!Array.isArray(list)) return [];
  const out: NightCouncilTool[] = [];
  for (const item of list) {
    const r = rec(item);
    const id = str(r?.id, 40).trim();
    if (!id) continue;
    const night = r?.night === true;
    out.push({ id, label: str(r?.label, 80).trim() || id, night, why: night ? "" : str(r?.why, 400).trim() });
  }
  return out;
}

/** GET /build/night/council-tools (cached reads only). Never throws: an
 *  unread list is no tools (the daemon's queue still says what is wrong). */
export async function nightCouncilTools(): Promise<NightCouncilTool[]> {
  try {
    return decodeNightCouncilTools(await get<unknown>("/build/night/council-tools"));
  } catch {
    return [];
  }
}

export interface NightDraft {
  folder: string;
  words: string;
  provider?: string;
  model?: string;
  team?: boolean;
  tryOn?: NightPick[];
  /** v1.424.0 (D6): the Iron-Proxy account its session runs on ("" / absent
   *  = its vendor's Default). */
  account?: string;
  /** 46-c (D-46.2): "Any model" (only with no model, account, team or
   *  council: the daemon refuses it beside one). */
  anyModel?: boolean;
}

function draftBody(d: NightDraft, edit = false): Record<string, unknown> {
  return {
    folder: d.folder,
    words: d.words,
    provider: d.provider ?? "",
    model: d.model ?? "",
    team: !!d.team,
    try_on: (d.tryOn ?? []).map(pickBody),
    // v1.424.0 (D6): an account rides when one is chosen; an edit also sends
    // "" (a cleared choice), a new task none at all (the body an older Iron
    // Jarvis already took).
    ...(d.account || (edit && d.account !== undefined) ? { account: d.account } : {}),
    // 46-c: sent when chosen; an edit also sends false (a cleared choice), a
    // new task none at all (the body an older Iron Jarvis already took).
    ...(d.anyModel || (edit && d.anyModel !== undefined) ? { any_model: !!d.anyModel } : {}),
  };
}

export async function addNight(d: NightDraft): Promise<NightTask | null> {
  return decodeTask(await post<unknown>("/build/night", draftBody(d)));
}

export async function editNight(id: string, d: NightDraft): Promise<NightTask | null> {
  return decodeTask(await patch<unknown>(`/build/night/${encodeURIComponent(id)}`, draftBody(d, true)));
}

export function removeNight(id: string): Promise<unknown> {
  return del(`/build/night/${encodeURIComponent(id)}`);
}

export function moveNight(id: string, direction: "up" | "down"): Promise<unknown> {
  return post(`/build/night/${encodeURIComponent(id)}/move`, { direction });
}

export function cancelNight(id: string): Promise<unknown> {
  return post(`/build/night/${encodeURIComponent(id)}/cancel`, {});
}

/** 46-b: the user's answer on a held task ("anyway" = Start anyway, "wait" =
 *  Wait for the reset). */
export async function chooseForecast(id: string, choice: "anyway" | "wait"): Promise<NightTask | null> {
  return decodeTask(await post<unknown>(`/build/night/${encodeURIComponent(id)}/forecast`, { choice }));
}

// ------------------------------------------------------------------ words

/** The row's state in the ONE status table's words (lib/statusWords). */
export function nightStateWords(state: NightState): StatusWords {
  if (state === "needs_you") return outcomeWords("needs_you") ?? statusWords("blocked");
  return statusWords(state);
}

/** The view's one line under "Tonight": the window, then the limits. */
export function nightLimitsLine(list: NightList): string {
  const each = list.taskMinutes === 1 ? "1 minute" : `${list.taskMinutes} minutes`;
  const atOnce = list.atOnce === 1 ? "One at a time" : `Up to ${list.atOnce} at a time`;
  return `${atOnce}, never two in one folder, ${each} each. Each runs on its own branch.`;
}

/** v1.398.0 review: what a night task may do without asking, said where the
 *  task is queued (harness/night.RUNS_UNASKED): its files and its commands
 *  in its own branch folder; anything else waits for the user's OK — on the
 *  phone too, when one is set up — and is skipped after the wait. Its
 *  commands are not confined to that folder, which the record checks. */
export function nightRulesLine(list: Pick<NightList, "cardWaitMinutes">): string {
  const wait = list.cardWaitMinutes === 1 ? "1 minute" : `${list.cardWaitMinutes} minutes`;
  return (
    "It edits files and runs commands in its branch folder without asking. Anything else, like the web or a " +
    `commit, waits ${wait} for your OK (on your phone too, if set up), then is skipped and listed for you.`
  );
}

/** What Emergency stop means for the list, said once above it. */
export const EMERGENCY_LINE =
  "Emergency stop is on, so nothing here starts. Turn it off on the Autonomy page to let tonight's tasks run.";

/** How a task runs, in words ("Your default model" / a model / the team /
 *  "Try on 2 models"). `nameOf` names a model pick the way the model menu does. */
export function howItRunsWords(t: Pick<NightTask, "provider" | "model" | "team" | "tryOn"> & { anyModel?: boolean },
                               nameOf: (p: NightPick) => string): string {
  // Next leaps 23-e (D-23.1): trying it on several is the council.
  if (t.tryOn.length) return `Ask the council: ${t.tryOn.map(nameOf).join(", ")}`;
  if (t.team) return "Your model team";
  if (t.provider) return nameOf({ provider: t.provider, model: t.model });
  if (t.anyModel) return ANY_MODEL_WORDS;
  return "Your default model";
}

/** The last part of a folder path (the row's place). */
export function folderName(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

/** The first line of the words (the row's title). */
export function taskTitle(words: string): string {
  const first = words.split(/\r?\n/).map((l) => l.trim()).find(Boolean) ?? "";
  return first.length > 120 ? `${first.slice(0, 119)}…` : first;
}

/** How often the list is read while the window is visible. */
export const NIGHT_POLL_MS = 10_000;

// ===================================================================== N2
// LAST NIGHT (v1.399.0, night shift N2 — the daemon's harness/night_morning.py
// and GET /build/night/summaries): ONE summary per night, built from the
// records (never a model's words). Each task's row: its branch, how it ended,
// its tests, the files it changed, its time, its usage per account, what
// needs the user; failed and needs-you first (the daemon sorts them).

export interface NightUsage {
  /** The Iron-Proxy account's name ("" = this PC's own sign-in or key). */
  account: string;
  provider: string;
  model: string;
  inputTokens: number;
  outputTokens: number;
  costUsd: number | null;
  /** How it is paid: "plan" (a subscription: its money is a list-price
   *  equivalent), "pay" (billed per use), "free" (this PC or your network). */
  kind: "plan" | "pay" | "free" | "";
  /** The daemon's own words for it ("12,345 tokens · ≈$0.42 at list price
   *  (your plan)"). */
  words: string;
}

/** The session's branch as it is NOW (no git call: its stored facts). */
export interface NightRowSession {
  exists: boolean;
  archived: boolean;
  hasBranch: boolean;
  removed: boolean;
  pushed: boolean;
  prUrl: string;
  merged: boolean;
  /** 25-a: the branch it was merged into ("" = not merged). */
  mergedInto: string;
  /** 25-a: a Merge all's Undo reversed that merge since (its commits stay
   *  in the branch's history). */
  mergeReversed: boolean;
  /** Next leaps 11-b: the presses made on a paired phone, as the session's
   *  record says them ("Pushed, pressed on Pocket."); absent when none. */
  pressed?: string[];
}

export interface NightRow {
  id: string;
  threadId: string;
  title: string;
  folder: string;
  folderName: string;
  branch: string;
  state: NightState;
  tests: "passed" | "failed" | "";
  testsTrusted: boolean;
  files: number;
  added: number;
  removed: number;
  seconds: number;
  usage: NightUsage[];
  commit: { sha: string; subject: string } | null;
  /** Why there is no commit, in words ("Nothing changed, …"). */
  commitNote: string;
  /** A failed / needs-you / stopped task's commit: "Its work so far is
   *  committed on ij/…, so nothing is lost." */
  committedWords: string;
  /** What needs the user ("Needs your OK: …", low trust, an account limit). */
  needs: string[];
  mainChanged: boolean;
  mainChangedWords: string;
  notes: NightNote[];
  failure: string;
  tryOn: number;
  session: NightRowSession;
  /** 27-c (R5.18): the after picture Iron Jarvis took of the folder's page
   *  when the task ended (kept with its coding session: `threadId` and
   *  `turn` name the reply it is on); null when none. */
  picture: NightPicture | null;
  /** Why there is no picture ("" when there is one, or the task changed no
   *  screen file). */
  pictureNote: string;
}

/** 27-c: a night task's picture, as its morning row carries it. */
export interface NightPicture {
  threadId: string;
  turn: string;
  item: ReplyPicture;
}

export interface NightSummary {
  night: string;
  /** "Monday, October 26". */
  label: string;
  rows: NightRow[];
  counts: Record<NightState, number>;
  /** The notice's own words ("Last night: 1 failed, 1 needs you, 1 done"). */
  title: string;
  body: string;
  /** 25-a: Merge all that passed — the head line's numbers and the night's
   *  merges (lib/nightLand). null from a daemon without it. */
  land: NightLand | null;
  /** 26-d (R4.34): the review comments answered overnight, one entry per
   *  coding session ([] from a daemon without it). */
  answers: NightAnswer[];
}

/** 26-d: one coding session's review comments answered overnight, read off
 *  Iron Jarvis's own record (the daemon wrote `words`). */
export interface NightAnswer {
  id: string;
  threadId: string;
  title: string;
  branch: string;
  state: "running" | "done" | "stopped" | "skipped";
  n: number;
  done: number;
  commits: number;
  /** "4 review comments answered on ij/fix (4 commits), not pushed." */
  words: string;
  /** 26-d review: the replies of the comments this run answered that are
   *  not posted yet, read from the comments' own record (the Push and reply
   *  card waits for them); 0 from a daemon without it. */
  waiting: number;
  /** 26-d review: the branch was pushed after the run ended. */
  pushedSince: boolean;
  session: NightRowSession;
}

const ANSWER_STATES = ["running", "done", "stopped", "skipped"] as const;

export function decodeAnswer(raw: unknown): NightAnswer | null {
  const r = rec(raw);
  const id = str(r?.id, 120);
  if (!r || !id) return null;
  const state = (ANSWER_STATES as readonly string[]).includes(str(r.state, 20))
    ? (r.state as NightAnswer["state"])
    : "stopped";
  return {
    id,
    threadId: str(r.thread_id, 120),
    title: str(r.title, 300) || "Coding session",
    branch: str(r.branch, 300),
    state,
    n: int(r.n),
    done: int(r.done),
    commits: int(r.commits),
    words: str(r.words, 800),
    waiting: int(r.waiting),
    pushedSince: r.pushed_since === true,
    session: decodeRowSession(r.session),
  };
}

function int(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) ? Math.trunc(v) : 0;
}

function decodeUsage(raw: unknown, words: unknown): NightUsage | null {
  const r = rec(raw);
  if (!r) return null;
  const kind = str(r.kind, 10);
  return {
    account: str(r.account, 200),
    provider: str(r.provider, 120),
    model: str(r.model, 300),
    inputTokens: int(r.input_tokens),
    outputTokens: int(r.output_tokens),
    costUsd: typeof r.cost_usd === "number" && Number.isFinite(r.cost_usd) ? r.cost_usd : null,
    kind: kind === "plan" || kind === "pay" || kind === "free" ? kind : "",
    words: str(words, 300),
  };
}

function safeHttpsUrl(raw: unknown, max = 500): string {
  if (typeof raw !== "string") return "";
  const safe = safeExternalUrl(raw);
  if (!safe || safe.length > max) return "";
  return safe.startsWith("https://") ? safe : "";
}

function decodeRowSession(raw: unknown): NightRowSession {
  const r = rec(raw);
  return {
    exists: r?.exists === true,
    archived: r?.archived === true,
    hasBranch: r?.has_branch === true,
    removed: r?.removed === true,
    pushed: r?.pushed === true,
    prUrl: safeHttpsUrl(r?.pr_url, 500),
    merged: r?.merged === true,
    mergedInto: str(r?.merged_into, 300),
    mergeReversed: r?.merge_reversed === true,
    ...(pressedLines(r?.pressed).length ? { pressed: pressedLines(r?.pressed) } : {}),
  };
}

export function decodeRow(raw: unknown): NightRow | null {
  const r = rec(raw);
  const id = str(r?.id, 120);
  if (!r || !id) return null;
  const state = (NIGHT_STATES as readonly string[]).includes(str(r.state, 20)) ? (r.state as NightState) : "stopped";
  const tests = str(r.tests, 10);
  const words: unknown[] = Array.isArray(r.usage_words) ? (r.usage_words as unknown[]) : [];
  const usage = (Array.isArray(r.usage) ? (r.usage as unknown[]) : [])
    .map((u, i) => decodeUsage(u, words[i]))
    .filter((u): u is NightUsage => u !== null);
  const c = rec(r.commit);
  return {
    id,
    threadId: str(r.thread_id, 120),
    title: str(r.title, 300) || "Night task",
    folder: str(r.folder, 1000),
    folderName: str(r.folder_name, 300),
    branch: str(r.branch, 300),
    state,
    tests: tests === "passed" || tests === "failed" ? tests : "",
    testsTrusted: r.tests_trusted !== false,
    files: int(r.files),
    added: int(r.added),
    removed: int(r.removed),
    seconds: typeof r.seconds === "number" && Number.isFinite(r.seconds) ? r.seconds : 0,
    usage,
    commit: c && str(c.sha, 64) ? { sha: str(c.sha, 64), subject: str(c.subject, 300) } : null,
    commitNote: str(r.commit_note, 600),
    committedWords: str(r.committed_words, 400),
    needs: (Array.isArray(r.needs) ? (r.needs as unknown[]) : []).map((x) => str(x, 400)).filter(Boolean),
    mainChanged: r.main_changed === true,
    mainChangedWords: str(r.main_changed_words, 600),
    notes: (Array.isArray(r.notes) ? (r.notes as unknown[]) : []).map(decodeNote).filter((n): n is NightNote => n !== null),
    failure: str(r.failure, 400),
    tryOn: int(r.try_on),
    session: decodeRowSession(r.session),
    picture: decodeNightPicture(r.picture),
    pictureNote: str(r.picture_note, 400),
  };
}

/** 27-c: the row's picture, whitelisted (the daemon's twin is
 *  `evidence_tools.morning_picture`): only an after picture of a named reply. */
export function decodeNightPicture(raw: unknown): NightPicture | null {
  const r = rec(raw);
  if (!r || r.id !== "after") return null;
  const threadId = str(r.thread_id, 120);
  const turn = str(r.turn, 80);
  if (!threadId || !/^[A-Za-z0-9_-](?:[A-Za-z0-9_.-]*[A-Za-z0-9_-])?$/.test(turn)) return null;
  return {
    threadId,
    turn,
    item: {
      id: "after",
      label: "After",
      where: str(r.where, 200),
      at: str(r.at, 40),
      sha: str(r.sha, 16).replace(/[^0-9a-f]/gi, ""),
    },
  };
}

export function decodeSummary(raw: unknown): NightSummary | null {
  const r = rec(raw);
  const night = str(r?.night, 20);
  if (!r || !night) return null;
  const counts = rec(r.counts);
  const w = rec(r.words);
  return {
    night,
    label: str(r.label, 80) || night,
    rows: (Array.isArray(r.rows) ? (r.rows as unknown[]) : []).map(decodeRow).filter((x): x is NightRow => x !== null),
    counts: Object.fromEntries(NIGHT_STATES.map((s) => [s, int(counts?.[s])])) as Record<NightState, number>,
    title: str(w?.title, 300),
    body: str(w?.body, 300),
    land: decodeNightLand(r.land),
    answers: (Array.isArray(r.answers) ? (r.answers as unknown[]) : [])
      .map(decodeAnswer)
      .filter((x): x is NightAnswer => x !== null),
  };
}

export async function listSummaries(): Promise<NightSummary[]> {
  const raw = rec(await get<unknown>("/build/night/summaries"));
  const nights: unknown[] = Array.isArray(raw?.nights) ? (raw?.nights as unknown[]) : [];
  return nights.map(decodeSummary).filter((s): s is NightSummary => s !== null);
}

/** Push the task's branch (the session's own Push: never a force). */
export function pushNightBranch(threadId: string): Promise<unknown> {
  return post(`/build/sessions/${encodeURIComponent(threadId)}/git/push`, {});
}

/** Open a pull request of the task's branch with the branch's own prefill
 *  (the session's Branch view reads the same `pr_draft`). Answers the
 *  request's link. */
export async function openNightPullRequest(threadId: string): Promise<string> {
  const base = `/build/sessions/${encodeURIComponent(threadId)}/git`;
  const status = rec(await get<unknown>(base));
  const draft = rec(status?.pr_draft);
  const made = rec(
    await post<unknown>(`${base}/pr`, { title: str(draft?.title, 300), body: str(draft?.body, 20_000) }),
  );
  return safeHttpsUrl(made?.url, 500);
}

/** Throw the task's branch folder away (the session's own Discard, after
 *  the row's two presses): the folder to Iron Jarvis's trash, the branch
 *  KEPT. Answers the daemon's own sentence. */
export async function throwAwayNightFolder(threadId: string): Promise<string> {
  const done = rec(
    await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/git/discard`, { confirm: true }),
  );
  return str(done?.note, 600);
}

/** How long a task ran, in words ("45 s", "12 min", "1 h 5 min"). */
export function ranWords(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const min = Math.round(s / 60);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  const rest = min % 60;
  return rest ? `${h} h ${rest} min` : `${h} h`;
}

/** The row's tests in words. */
export function testsWords(row: Pick<NightRow, "tests" | "testsTrusted">): string {
  if (row.tests === "passed") return row.testsTrusted ? "Tests passed" : "Tests passed, but not trusted";
  if (row.tests === "failed") return "Tests failed";
  return "No tests ran";
}

/** The row's files in words ("2 files changed (+10 −3)"). */
export function filesWords(row: Pick<NightRow, "files" | "added" | "removed">): string {
  if (!row.files) return "No files changed";
  const lines = row.added || row.removed ? ` (+${row.added} −${row.removed})` : "";
  return `${row.files} file${row.files === 1 ? "" : "s"} changed${lines}`;
}

/** One usage row: whose account (or the provider), then its words. */
export function usageLine(u: NightUsage, providerName: (p: string) => string): string {
  const who = u.account || providerName(u.provider) || "Your model";
  return u.words ? `${who}: ${u.words}` : who;
}

/** The view's heading of a night: the newest is "Last night". */
export function nightHeading(s: Pick<NightSummary, "label">, newest: boolean): string {
  return newest ? `Last night · ${s.label}` : s.label;
}

/** A night's counts in words ("1 failed, 1 needs you, 1 done"). */
export function countsWords(counts: Record<NightState, number>): string {
  const order: [NightState, string][] = [
    ["failed", "failed"],
    ["needs_you", "needs you"],
    ["running", "still running"],
    ["done", "done"],
    ["stopped", "stopped"],
  ];
  const parts = order.filter(([s]) => counts[s] > 0).map(([s, w]) => `${counts[s]} ${w}`);
  return parts.join(", ") || "no tasks";
}

/** 26-d: "4 review comments answered" across a night's entries ("" = none ran). */
export function answersWords(answers: readonly Pick<NightAnswer, "done">[]): string {
  if (!answers.length) return "";
  const done = answers.reduce((sum, a) => sum + a.done, 0);
  return done ? `${done} review comment${done === 1 ? "" : "s"} answered` : "no review comment answered";
}

/** A night's head line: "2 tasks: 1 done, 1 failed." and, 26-d, the review
 *  comments answered overnight ("2 review comments answered, not pushed.";
 *  26-d review: "not pushed" only while an answering run's branch was not
 *  pushed since). */
export function nightLine(s: Pick<NightSummary, "rows" | "counts" | "answers">): string {
  const tasks = `${s.rows.length} task${s.rows.length === 1 ? "" : "s"}: ${countsWords(s.counts)}.`;
  const said = answersWords(s.answers);
  if (!said) return tasks;
  const unpushed = s.answers.some((a) => a.done > 0 && !a.pushedSince);
  const answered = `${said[0].toUpperCase()}${said.slice(1)}${unpushed ? ", not pushed" : ""}.`;
  return s.rows.length ? `${tasks} ${answered}` : answered;
}
