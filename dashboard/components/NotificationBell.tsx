"use client";

import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { REPORT_KIND_WORDS } from "@/lib/reports";
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  SquareTerminal,
  GitBranch,
  GraduationCap,
  KeyRound,
  Layers,
  Lightbulb,
  MonitorCog,
  Inbox,
  ArrowRight,
  MessageSquare,
  CalendarClock,
  Eye,
  OctagonAlert,
  PauseCircle,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Wallet,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { ApiError, get, post, put } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import { usePolledApi } from "@/lib/useApi";
import { useDesktopNotifications } from "@/lib/useDesktopNotifications";
import { quietWindow } from "@/lib/desktopShell";
import type { ComputerUseStatus, IJEvent, WorkflowRun } from "@/lib/types";
import { clockTime, formatTokens } from "@/lib/format";
import { InterruptedJobRow, useInterruptedJobs } from "@/components/InterruptedJobs";
import { hasOpenModal } from "@/components/Modal";
import { agentsPath, missionPath } from "@/lib/mission";
import { MISSION_ORIGIN, sessionHref } from "@/lib/missionLinks";
import {
  announceBuildSessionLink,
  announceBuildTerminalLink,
  BUILD_STALLED_HEADLINE,
  buildFinishedBody,
  buildFinishedHeadline,
  buildStalledBody,
  buildLimitHeadline,
  buildLimitWaitingBody,
  buildMovedHeadline,
  buildSessionHref,
  CODE_VIEW_LINK,
  buildThreadOf,
  lastNightHref,
  sessionLinkFor,
} from "@/lib/buildLinks";
import { CODING_SESSION, COUNCIL_WHO } from "@/lib/buildWords";
import { announceChatViewLink } from "@/lib/chatSurface";
import { announceChatThreadLink } from "@/lib/chatThreadLink";
import { lookingAt, noteWatched, wasWatched } from "@/lib/buildWatching";
import { NIGHT_SEEN_EVENT, nightSeen } from "@/lib/reviewLine";
import { NOTICE_SEEN_EVENT, noticeSeen } from "@/lib/workNotice";
import { CHAT_ASKS_CHANGED_EVENT, chatHereVersion, shownHere, subscribeChatHere, threadShownHere } from "@/lib/chatAway";
// v1.351.0 (G04): what happened while the window was closed (dependency-free).
import { auditEntriesToEvents, awayPath, awaySince, writeBellLastSeen } from "@/lib/bellAway";
// v1.350.0: the plan approval's name (dependency-free; the bell is on every page).
import { PLAN_TOOL } from "@/lib/toolWords";
// v1.358.0 (lane 8A): a run's model-written summary flattened to plain words —
// the SAME helper the Schedules row uses (dependency-free, never the chat's
// Markdown renderer), and a browser task's ending in words and tone.
import { summaryLine } from "@/lib/plainText";
import { browserRunWords, type BrowserRunTone } from "@/lib/browserRunWords";
// v1.357.0 (G76): a task another Jarvis sent, in the one set of words.
import { REMOTE_KIND, remoteTaskSubject } from "@/lib/remoteTask";
import { appLabel, appOfOrigin, appTasksPath, stopRequestsWords } from "@/lib/appTasks";
// v1.352.0 (G24/G25): the chat card's own answer words, dependency-free.
import {
  ALLOW_ONCE,
  alwaysLabel,
  alwaysPage,
  alwaysScopeOf,
  type AlwaysScope,
  ANSWERED_LINGER_MS,
  DENY,
  answeredLine,
  askPhrase,
  askSentence,
  runSubject,
  scopeLabel,
  undoLine,
} from "@/lib/approvalWords";
// v1.353.0 (G52): a Build pane waiting on its CLI's question (dependency-free).
import {
  blockedPanes,
  onBuildPage,
  paneWaitingHref,
  paneWaitingTitle,
  type BlockedPane,
} from "@/lib/paneAsks";
// v1.355.0 (G32): a failing background task in the user's words, with the
// page its fix lives on (dependency-free).
import { STATUS_HREF, loopWords } from "@/lib/loopWords";
import { uncheckedWords } from "@/lib/statusWords";
import { EVERYTHING_TAB_EVENT } from "@/lib/surfaces";
import { pictureHref } from "@/lib/replayPicture";
// v1.409.0: Build's Code view (a waiting Claude Code / Codex approval).
import { announceBuildCodeLink, buildCodeHref, toolLabel } from "@/lib/buildApp";
import { CARD_GONE, cardFromSearch, withoutCard } from "@/lib/phoneLinks";

/** v1.355.0 (G32): what a failed pack does NOT take down, said on its row. */
export const PACK_STILL_WORKS = "Chat and your other tools keep working.";
/** Next leaps 03-a: the bell's quiet row for a suggestion from your own
 *  record (its body is the suggestion's own title). */
export const NOTICED_ROW_TITLE = "Iron Jarvis noticed something in your work · Review";

/** The pack row's body: its own fix (when the daemon gave one) and then what
 *  keeps working. A fix with no closing mark gets a full stop first. */
export function packFailedBody(fix: unknown): string {
  const f = typeof fix === "string" ? fix.trim() : "";
  if (!f) return PACK_STILL_WORKS;
  return `${/[.!?]$/.test(f) ? f : `${f}.`} ${PACK_STILL_WORKS}`;
}

/** One /diagnostics → background_loops entry (daemon/app.py `_tick`). */
/** v1.355.0: `since` = when the failing run STARTED (`at` = the latest
 *  failure); an older daemon sends `at` only. */
type LoopHealth = { ok?: boolean; last_error?: string; error?: string; at?: string; since?: string };

/** v1.229.0 (audit OBS2): a background loop still failing after this long
 *  becomes a bell item. Shorter and a single blip (a fleet node rebooting)
 *  would ping the desktop; a loop dead for five minutes is not a blip. */
const LOOP_FAILING_AFTER_MS = 5 * 60 * 1000;

interface FailingLoop {
  name: string;
  minutes: number;
  error: string;
}

/** The loops reporting ok:false whose failure is older than the threshold —
 *  one entry per loop (the map is keyed by name, so a loop can never appear
 *  twice). An entry with no parseable `at` is skipped: its age is unknown. */
function staleFailingLoops(
  loops: Record<string, LoopHealth> | undefined,
  now: number,
): FailingLoop[] {
  const out: FailingLoop[] = [];
  for (const [name, v] of Object.entries(loops ?? {})) {
    // v1.355.0 integrate: age from the START of the failing run (`since`);
    // `at` moves with every retry, so a loop retrying every few minutes
    // never looked 5 minutes old.
    const started = v?.since ?? v?.at;
    if (!v || v.ok !== false || !started) continue;
    const at = new Date(started).getTime();
    if (Number.isNaN(at)) continue;
    const age = now - at;
    if (age < LOOP_FAILING_AFTER_MS) continue;
    out.push({
      name,
      minutes: Math.floor(age / 60000),
      error: v.last_error ?? v.error ?? "failed",
    });
  }
  return out;
}

/** Best-effort session id for a review event (top-level wins, then payload). */
function reviewKey(e: IJEvent): string {
  return String(e.session_id ?? (e.payload?.session_id as string | undefined) ?? e.id);
}

/** An informational, stream-driven notification (nothing waits on the user):
 *  an inbound comm message that spawned a session, a schedule that fired, or a
 *  computer-use run that finished, or (v1.290.0) a high/critical safety
 *  finding from the post-session scan. comm.rejected / webhook.received are
 *  deliberately NOT notified — they'd be pure noise; the event stream has them. */
export interface ActivityItem {
  id: string;
  ts: string;
  href: string;
  icon: LucideIcon;
  title: string;
  body: string;
  /** v1.305.0: a row for the dropdown only — never pinged to the desktop. */
  quiet?: boolean;
  /** 07-b: where a recorded task finished (the daemon's own
   *  `/creative/file/...` path); the row shows a Picture link beside it. */
  picture?: string;
  /** v1.374.0: the Build session a `build.turn_finished` row is about (its
   *  thread id). Its ping is skipped, and its badge count dropped, while the
   *  user is LOOKING at that session (lib/buildWatching) — they saw it end. */
  build?: string;
  /** Wave F review: the chat a `remote.message` line came home to. Its ping
   *  is skipped, and its badge count dropped, while that chat is in front of
   *  the user in THIS window (lib/chatAway.threadShownHere): they saw it land. */
  chat?: string;
  /** v1.351.0 (G03): unattended work that FAILED or FELL SHORT. Counted on
   *  the bell's badge (and the tab title) until the dropdown is opened —
   *  nobody was watching when it happened, so the badge is how they learn.
   *  Never set together with `quiet`. */
  attention?: boolean;
  /** v1.360.0 (lane 10A): the run a workflow STEP's row is about (its
   *  session id). Set only on those rows, so the workflow's own failed row
   *  can stand in for them (`oneRowPerWorkflow`). */
  session?: string;
  /** v1.360.0 (lane 10A): on a FAILED workflow's row, the step sessions its
   *  run held (`workflow.completed` `sessions`): their rows fold into it. */
  covers?: readonly string[];
  /** v1.360.0 (lane 10A): the step rows this workflow row folds in (set by
   *  `oneRowPerWorkflow`): they leave the list, one row per failed workflow. */
  absorbs?: readonly string[];
  /** v1.361.0 (lane 11A): on a FAILED workflow's row, the run of the step
   *  that ENDED it (`workflow.completed` `failed_session`; "" = a step with
   *  no run of its own — a tool, notify or ask step, or an expectation).
   *  Absent on an event an older Iron Jarvis wrote. */
  endedBy?: string;
  /** v1.361.0 (lane 11A): the folded rows that say THIS outcome — only the
   *  row of the step that ended the run (set by `oneRowPerWorkflow`). Only
   *  they keep the workflow's row from being pinged or counted again: an
   *  earlier attempt that failed and was retried, or a step the run went on
   *  past, is another outcome, and the workflow's own failure is still said
   *  (v1.360.0 skipped it when ANY folded row had been pinged or seen). */
  standsInFor?: readonly string[];
  /** 17-b: the night a night-review row (`improvement.night_review`) is
   *  about. "Reading either clears both": the row counts as read once that
   *  night's line was shown under a chat reply (lib/reviewLine), and opening
   *  the bell with it tells the daemon, so no chat line follows. */
  night?: string;
  /** 03-b: the suggestion a quiet "noticed in your work" row is about
   *  (`autonomy.proposed` `proposal_id`). The row reads as READ once that
   *  suggestion's line was shown under a chat reply (lib/workNotice). */
  proposal?: string;
}

/** v1.309.0 (contract 8): where an agent's row opens — THAT agent on Your
 *  team. Bare `/agents` has been the New-task composer since v1.308.0, so the
 *  old link landed the user on a blank objective box that says nothing about
 *  the agent that paused, ran low or was blocked. The payload's bare slug is
 *  the roster name; no name (or a placeholder) opens Your team itself. */
function agentHref(name: unknown): string {
  return typeof name === "string" && name.trim()
    ? agentsPath({ kind: "team", agent: name.trim() })
    : agentsPath({ kind: "team" });
}

/** v1.477.1 (a USER BUG): where a chat's safety row opens. A chat turn has
 *  no session row, and the row used to link bare `/chat` — pressed from
 *  Chat, nothing moved and nothing said which chat. From v1.477.1 the daemon
 *  names the chat (`thread_id`) when it knows it; an older event, or a chat
 *  not saved yet, opens the activity log, where the event is listed. */
export function chatEventHref(p: Record<string, unknown>): string {
  const thread = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
  return thread ? `/chat?thread=${encodeURIComponent(thread)}` : "/activity";
}

/** Plain words for the four kinds of passage the guard keeps out
 *  (`computeruse/safety.py` `_PATTERNS`); an unknown kind reads as itself. */
const BLOCKED_KIND_WORDS: Record<string, string> = {
  instruction_override: "text telling the AI to ignore its instructions",
  credential_harvest: "a request for passwords, keys or card numbers",
  phishing_urgency_payment: "an urgent request for a payment or bank details",
  embedded_imperative: "hidden orders aimed at the AI",
};

export function blockedCategoryWords(cats: readonly string[]): string {
  const words = cats.map((c) => BLOCKED_KIND_WORDS[c] ?? c.replace(/_/g, " "));
  if (words.length === 0) return "";
  const said = words.join("; ");
  return `It looked like ${said}. It was kept out of what the AI read.`;
}

/** Exactly the types `toActivity` maps (v1.351.0, G04). Also the ONE list
 *  the bell's replay read names in `GET /audit?type=…`, so a type added to
 *  toActivity is remembered across a closed window in the same change. Part
 *  of BELL_EVENT_TYPES below. */
export const BELL_ACTIVITY_TYPES: readonly string[] = [
  "session.completed",
  // v1.351.0 (G03): a workflow run that ended (failed rings, done is quiet)
  "workflow.completed",
  "preference.suggested",
  "detection.finding",
  "trust.lowered",
  "context.blocked",
  "comm.received",
  "schedule.fired",
  "agent.paused",
  "agent.allowance_warning",
  "assignment.blocked",
  "assignment.finished",
  "assignment.requeued",
  "grant.revoked",
  "coach.proposal",
  "computeruse.run_finished",
  // v1.342.0: a pack that failed to load or whose calls fail (once per episode)
  "mcp.pack_failed",
  // v1.346.0: a media generation that finished in the background, or failed
  "media.completed",
  "media.failed",
  // v1.369.0 (IJ harness Phase 6, on Phase 5's events): a Build session's
  // account could not serve (it stopped), and a "Resume when ready" wait
  // that carried on by itself.
  "build.account_limit",
  "build.resumed",
  // v1.370.0 (IJ harness Phase 7): the experience library suggested a lesson
  // (or an edit to the folder's harness files) for a Build session's folder.
  "library.proposal",
  // v1.374.0 (IJ harness part 2, Phase 3): a Build turn that ran longer than
  // a minute ended — said unless the user watched it end.
  "build.turn_finished",
  // v1.392.0 (long jobs, Phase 3): a Build reply made no progress for ten
  // minutes — once per episode, said unless the user is looking at it.
  "build.turn_stalled",
  // v1.399.0 (night shift N2): ONE night's Last night summary — one row per
  // night, counted, opening Coding sessions › Last night.
  "build.night_summary",
  // 17-a: last night's review made suggestions — ONE row a night, counted,
  // opening Improvements (a night that made nothing never publishes).
  "improvement.night_review",
  // v1.406.0 part 3: a coding session's pull request — each step of fixing
  // its failing checks (quiet), and its news (stopped fixing / passing now).
  "build.ci_step",
  "build.ci_done",
  // 26-a (R2.16): review comments arrived on a coding session's pull
  // request — a quiet row, at most one per pull request a day.
  "build.pr_comments",
  // v1.446.0 (ease-of-use review item 20): a rule that could not start its
  // action rings (once per failure episode; a successful fire stays quiet).
  "reflex.failed",
  // Leap 05-a (D-05.3): a rule started 12 times in an hour and paused itself.
  // Said at most once a day per rule; the row opens the rule, whose card has
  // Resume and Keep it paused (the stop answer: the rule is switched off).
  "reflex.paused",
  // Leap 08-a (D-08.3): a goal reached its budget and paused itself — ONE row
  // per pause (the daemon publishes it only for the write that paused it).
  // The row opens Autonomy, where Add budget waits; leaving it paused is the
  // stop answer (nothing more comes until budget is added).
  "goal.budget_reached",
  // v1.446.0 (review item 21): a folder watcher made a NEW suggestion — a
  // quiet row (a suggestion is not a failure). Deliberation's own proposals
  // (no watcher) stay off the bell, as before.
  "autonomy.proposed",
  // Readiness 0j.5 item 10: a remote agent's report-back (or its question)
  // rings; its progress lines are quiet rows.
  "remote.message",
  // Idea 39 (39-a): a report arrived in a chat the user archived (the chat
  // stays archived, D-39.2; the row opens it), and the chat a record reported
  // to is gone. Quiet rows: capped by the reports themselves (one line a day
  // per record, a watcher once an hour); Stop reporting is the off answer.
  "report.arrived",
  "report.chat_gone",
  // Next leaps 16-b (D-16.1): search by meaning was turned on with no
  // question, because the search model that comes with Iron Jarvis costs a
  // negligible amount here. ONE quiet row, once ever; it opens the setting,
  // whose row has Turn off (the stop answer).
  "memory.meaning_on",
  // Next leaps 07-b: a schedule's recorded task ran in the Jarvis browser
  // with nobody there. Done is a quiet row; Needs you, could not prove it and
  // failed are counted (nobody watched). Each carries its picture.
  "browser.replay_finished",
  // Leap 06-c: a rule or schedule Jarvis made in chat was rehearsed on a real
  // one. ONE quiet row a day per rule or schedule (the daemon counts); Keep it
  // on its report is the stop answer. It opens the chat its report went to.
  "rehearsal.ready",
];

/** Every /events type the bell reads (v1.311.0, wave 3,
 *  events-unfiltered-page-subscribers): what `toActivity` maps, the review
 *  badge, the approval and workflow refetch triggers. The bell is in the
 *  layout on every page, and every other frame (add-on tab switches,
 *  provider.routed per LLM call) cost it a render for nothing. ADD A TYPE
 *  HERE in the same change that makes the bell read it — a missing one is a
 *  silent "the bell never showed it" (pinned against this file's own
 *  comparisons in hooks-wave3-typesets-v1311). */
export const BELL_EVENT_TYPES: readonly string[] = [
  // the review badge (review.requested, and its resolutions)
  "review.*",
  // the agent-asks refetch + the workflow-question refetch
  "approval.requested",
  "approval.resolved",
  "workflow.waiting",
  // toActivity
  ...BELL_ACTIVITY_TYPES,
  // the busy-runs ask (v1.333.0)
  "runs.busy",
];

/** v1.446.0 (ease-of-use review item 22): the status a workflow run ends in
 *  when a step set to "skip if it fails" failed (workflows/engine.py
 *  PART_FAILED_STATUS), and its row's body (comm/notifier, desktop/main.js:
 *  one fixture). */
const WORKFLOW_PART_FAILED = "completed_with_failures";
const WORKFLOW_PART_FAILED_BODY = "The Workflows page shows which step failed.";

/** Which steps a part-failed run went on past (`failed_steps`, names), in
 *  plain words — the twin of comm/notifier.workflow_part_failed_body and
 *  desktop/main.js (one fixture). */
function partFailedBody(raw: unknown): string {
  const names = Array.isArray(raw)
    ? raw.filter((n): n is string => typeof n === "string" && n.trim() !== "").map((n) => n.trim())
    : [];
  if (!names.length) return WORKFLOW_PART_FAILED_BODY;
  const quoted = names.slice(0, 5).map((n) => `“${n}”`).join(", ");
  return `${names.length === 1 ? "Its step" : "Its steps"} ${quoted} failed. The Workflows page shows why.`;
}

/** v1.346.0: the media kinds `generate_media` makes; anything else reads as
 *  plain "media" so a newer daemon's kind never puts a wrong word in a row. */
const MEDIA_KINDS: ReadonlySet<string> = new Set(["image", "video", "audio", "music"]);

/** Where a media row opens: the chat it was asked in; a FINISHED result
 *  with no chat (v1.347.0: nobody could say which chat yet) opens the
 *  Creative library, where the file is; anything else the chat page. */
function mediaHref(threadId: unknown, path?: unknown): string {
  if (typeof threadId === "string" && threadId.trim()) {
    return `/chat?thread=${encodeURIComponent(threadId.trim())}`;
  }
  return typeof path === "string" && path.trim() ? "/creative" : "/chat";
}

/** How a finished run ended, read off a `session.completed` payload (the
 *  orchestrator's `_completion_payload`: status + ok + outcome). Shared by the
 *  mission rows and the unattended rows (v1.351.0) so the two can never
 *  disagree about what "done" means. `status` says the RUN ended cleanly;
 *  `outcome` (Session.outcome, the ledger's verdict on the JOB) says whether
 *  the work was done — "done" needs POSITIVE proof: outcome "completed". */
/** Leap 06-a: a rehearsal's run (its outcome "rehearsed", or the
 *  `rehearsal` mark a failed or stopped one carries). */
export function isRehearsalRun(p: Record<string, unknown>): boolean {
  return p.outcome === "rehearsed" || p.rehearsal === true;
}

/** Leap 08-c (review 3): a try a goal's own wake started, or a helper run it
 *  handed work to (the `woken` mark). The goal's report says it, a few a
 *  day; the twin of the daemon's comm/notifier.is_woken_goal_run. */
export function isWokenGoalRun(p: Record<string, unknown>): boolean {
  return p.woken === true;
}

/** "finished" → "finished. 1 step could not be checked" when the run's
 *  plan had a step nobody could check (the intelligence plan, release 4). */
function uncheckedTail(words: string, count: unknown): string {
  const extra = uncheckedWords(count).replace(/\.$/, "");
  return extra ? `${words}. ${extra}` : words;
}

function runVerdict(p: Record<string, unknown>): {
  cancelled: boolean;
  ran: boolean;
  done: boolean;
  outcome: string;
} {
  const status = typeof p.status === "string" ? p.status : "";
  const ran = status === "completed" && p.ok !== false;
  const outcome = typeof p.outcome === "string" ? p.outcome : "";
  return { cancelled: status === "cancelled", ran, done: ran && outcome === "completed", outcome };
}

/** v1.351.0 (G03): the doors that start work with NOBODY watching — a
 *  schedule, a goal, a workflow step, a reflex rule, a message from the
 *  phone, autonomy, a task another Jarvis sent (v1.357.0) — and how a row
 *  names each run (`Session.origin` is
 *  `<door>:<name>`; autonomy stamps a bare "autonomy"). A goal's suffix is
 *  its internal id, never shown (the OriginChip rule). A workflow's STEP
 *  says so: whether the WORKFLOW finished is its own row
 *  (`workflow.completed`). */
const UNATTENDED_SUBJECT: Record<string, (name: string) => string> = {
  schedule: (n) => (n ? `Your schedule ${n}` : "A schedule"),
  goal: () => "Your goal's run",
  workflow: (n) => (n ? `A step of your workflow ${n}` : "A workflow step"),
  reflex: (n) => (n ? `Your rule ${n}` : "A rule"),
  comm: (n) => (n ? `Your request from ${n}` : "A request from your phone"),
  autonomy: () => "An autonomy run",
  // v1.357.0 (G76, with G61): a task another computer running Iron Jarvis
  // sent (`remote:<caller>`). Nobody at this PC watches it, so a failure
  // rings like the other doors; keyed on the prefix (lib/remoteTask).
  [REMOTE_KIND]: (n) => remoteTaskSubject(n),
};

/** The unattended door a run came through, or null (chat, a mission, a job
 *  the user started, an untagged run — those keep their own rules). */
export function unattendedDoor(origin: unknown): { kind: string; name: string } | null {
  if (typeof origin !== "string") return null;
  const value = origin.trim();
  const i = value.indexOf(":");
  const kind = (i >= 0 ? value.slice(0, i) : value).trim();
  if (!Object.prototype.hasOwnProperty.call(UNATTENDED_SUBJECT, kind)) return null;
  return { kind, name: i >= 0 ? value.slice(i + 1).trim() : "" };
}

/** A run's summary as a one-line row: flattened to plain words first
 *  (v1.358.0, lane 8A — lib/plainText.summaryLine, the Schedules row's own
 *  helper), so "# Final Report ## What happened …" never reaches a row,
 *  then cut. */
function clip(text: unknown): string {
  const s = summaryLine(text).trim();
  return s.length > 140 ? `${s.slice(0, 139)}…` : s;
}

/** Idea 39 (39-a): the chat a run or a workflow run reports to
 *  (`chat_thread_id` on `session.completed` and `workflow.completed`), "" for
 *  none. */
function chatOf(p: Record<string, unknown>): string {
  return typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
}

/** Idea 39 (39-a): a failed workflow run from a chat: its report there says
 *  which step stopped (desktop/main.js says the same words). */
export const WORKFLOW_REPORT_BODY = "Its report in the chat says which step stopped.";

/** v1.351.0 (G03): an unattended run's `session.completed` as a bell row.
 *  It FAILED or FELL SHORT → a row that RINGS: the mission rows' words
 *  ("could not finish" / "finished, but part of it failed" / "needs you"),
 *  the warning icon, counted on the badge until the bell is opened, a
 *  desktop ping while a window is open. It finished cleanly → a QUIET row
 *  (no badge, no ping). A workflow STEP that finished cleanly says nothing:
 *  its workflow's own row does. A run the user STOPPED says nothing either.
 *  The row opens the run (`missionLinks.sessionHref`). */
function unattendedCompletion(
  e: IJEvent,
  p: Record<string, unknown>,
  door: { kind: string; name: string },
): ActivityItem | null {
  const sid = typeof e.session_id === "string" ? e.session_id : "";
  if (!sid) return null;
  const v = runVerdict(p);
  if (v.cancelled) return null;
  if (v.done && door.kind === "workflow") return null;
  // v1.358.0 (lane 8A): a run that ENDED FAILED reads "could not finish"
  // even when an ask expired on the way — the schedule's row reads "Failed"
  // for that same run (scheduling/run_outcome: a failed run is `error`), and
  // the run's own badge says Failed. "needs you" is a run that finished
  // while the user is the next step. One verdict, pinned by
  // __tests__/fixtures/wave1-seams-v13510.json.
  const words = !v.ran
    ? "could not finish"
    : v.outcome === "needs_you"
      ? "needs you"
      : v.done
        ? // The intelligence plan, release 4: a step that was done but could
          // not be checked is on the line (comm/notifier._run_words says the
          // same on the phone). Still a quiet row.
          uncheckedTail("finished", p.unchecked_steps)
        : v.outcome === "completed_with_failures"
          ? "finished, but part of it failed"
          : "finished. Check what it did";
  // Idea 39 (39-a): a run set up from a chat (a schedule's, a goal's try)
  // reports in that chat, so its row opens THAT chat (as the tray does).
  const chat = chatOf(p);
  return {
    id: e.id,
    ts: e.ts,
    href: chat
      ? `/chat?thread=${encodeURIComponent(chat)}`
      : sessionHref({
          id: sid,
          origin: typeof p.origin === "string" ? p.origin : null,
          project_id: typeof p.project_id === "string" ? p.project_id : null,
        }),
    icon: v.done ? CheckCircle2 : AlertTriangle,
    title: `${UNATTENDED_SUBJECT[door.kind](door.name)} ${words}`,
    body: clip(p.summary),
    ...(v.done ? { quiet: true } : { attention: true }),
    // v1.360.0 (lane 10A): a workflow step's row names its run, so the
    // workflow's own failed row can say it once (`oneRowPerWorkflow`).
    ...(door.kind === "workflow" ? { session: sid } : {}),
  };
}

/** v1.361.0 (lane 11A): does this bell leave the desktop pings to another
 *  window? A popped-out module's bell is quiet while the main window is open
 *  (the main window speaks for the app); with the main window closed to the
 *  tray the desktop app names ONE pop-out that speaks, so its notices are
 *  not lost (v1.360.1 silenced every pop-out, and with the main window in
 *  the tray most notices reached no desktop toast at all). Never throws (a
 *  test's partial `lib/desktopShell` mock reads as the main window). */
function quietHere(): boolean {
  try {
    return quietWindow();
  } catch {
    return false;
  }
}

/**
 * v1.360.0 (lane 10A, the re-audit's G03 regression): ONE row per failed
 * workflow. A step that failed rang "A step of your workflow X could not
 * finish" and, a moment later, its run rang "Your workflow X could not
 * finish" — two rows (and two desktop pings) for one outcome. The FAILED
 * workflow's row (`covers` = its run's step sessions) stands in for the
 * step rows of that run: they leave the list and are recorded on it
 * (`absorbs`). v1.361.0 (lane 11A): only the folded row of the step that
 * ENDED the run (`endedBy`) says the same outcome (`standsInFor`), so only
 * a step row already pinged or seen for THAT step keeps the workflow row
 * from being pinged or counted again — an earlier attempt that failed and
 * was retried is another outcome (an event an older Iron Jarvis wrote names
 * no step: every folded row stands in, as in v1.360.0). A step row whose
 * workflow finished (a step its author let fail, a retry) stays: nothing
 * else says it. Rows from `alsoCovered` (the live list, for the replayed
 * one) fold the same way. Order is kept; nothing else changes.
 */
export function oneRowPerWorkflow(
  rows: readonly ActivityItem[],
  alsoCovered: readonly ActivityItem[] = [],
): ActivityItem[] {
  const coverOf = new Map<string, number>();
  rows.forEach((r, i) => {
    for (const s of r.covers ?? []) if (!coverOf.has(s)) coverOf.set(s, i);
  });
  const coveredElsewhere = new Set<string>();
  for (const r of alsoCovered) for (const s of r.covers ?? []) coveredElsewhere.add(s);
  if (!coverOf.size && !coveredElsewhere.size) return [...rows];
  const absorbed = new Map<number, string[]>();
  const standsIn = new Map<number, string[]>();
  const out: (ActivityItem | null)[] = rows.map((r) => r);
  rows.forEach((r, i) => {
    if (!r.session) return;
    const at = coverOf.get(r.session);
    if (at !== undefined && at !== i) {
      out[i] = null;
      absorbed.set(at, [...(absorbed.get(at) ?? []), r.id]);
      const ended = rows[at].endedBy;
      if (ended === undefined || ended === r.session) {
        standsIn.set(at, [...(standsIn.get(at) ?? []), r.id]);
      }
    } else if (coveredElsewhere.has(r.session)) {
      out[i] = null;
    }
  });
  return out
    .map((r, i) =>
      r && absorbed.has(i)
        ? { ...r, absorbs: absorbed.get(i), standsInFor: standsIn.get(i) ?? [] }
        : r,
    )
    .filter((r): r is ActivityItem => r !== null);
}

/** v1.358.0 (lane 8A): a browser task's tone, drawn by the row's icon — an
 *  ask wears the bell's ask mark, never the warning a failure wears. */
const BROWSER_RUN_ICON: Record<BrowserRunTone, LucideIcon> = {
  done: MonitorCog,
  ask: ShieldAlert,
  warn: AlertTriangle,
  danger: AlertTriangle,
};

/** Map one live event to an activity notification (null = not a notified type). */
export function toActivity(e: IJEvent): ActivityItem | null {
  const p = e.payload ?? {};
  if (e.type === "session.completed") {
    // Leap 06-a: a REHEARSAL's run rings nothing — the person who pressed
    // Rehearse reads its report where they pressed it. The twin of the
    // daemon's comm/notifier.is_rehearsal_run.
    if (isRehearsalRun(p)) return null;
    // Leap 08-c (review 3): nor a goal's woken try: the goal says it.
    if (isWokenGoalRun(p)) return null;
    // v1.351.0 (G03): a run nobody was watching (a schedule, a goal, a
    // workflow step, a reflex, the phone, autonomy) tells the user how it
    // ended — before this only missions rang, so a 7 am schedule that failed
    // said nothing at all.
    const door = unattendedDoor(p.origin);
    if (door) return unattendedCompletion(e, p, door);
    // v1.309.0: a finished MISSION tells the user (contract 2: the payload
    // carries `origin` + `project_id`). Before this the bell had no
    // session.completed branch at all, so an objective the user walked away
    // from finished in silence. Only the ROOT origin rings: a teammate
    // ("job:mission-member") finishing is the team's business — a
    // five-member mission must not buzz six times — and chat / untagged runs
    // stay quiet as before. A mission the USER stopped rings nothing either:
    // they pressed Stop, a "could not finish" ping would be noise.
    if (p.origin !== MISSION_ORIGIN) return null;
    const sid = typeof e.session_id === "string" ? e.session_id : "";
    if (!sid) return null;
    const { cancelled, ran, done, outcome } = runVerdict(p);
    if (cancelled) return null;
    // `status` says the RUN ended cleanly; `outcome` (Session.outcome, the
    // ledger's verdict on the JOB) says whether the work was done. A run whose
    // ask timed out ends COMPLETED with outcome "needs_you" — the exact false
    // "Task complete" headline Session.outcome exists to stop. So "is done"
    // needs POSITIVE proof: outcome "completed" and nothing less. A payload
    // with no outcome (fix round, v1.309.0 review: the orchestrator's
    // completion payload once carried none, and the dashboard and daemon
    // ship in one installer, so "an older daemon" is no excuse for the
    // optimistic default) reads a neutral "finished" with the warning icon —
    // the mission screen then says what actually happened. The words match
    // the mission screen's own headline (lib/mission.missionHeadline).
    // (v1.351.0: the reading lives in `runVerdict`, shared with the
    // unattended rows.)
    const title = !ran
      ? "Your objective could not be finished"
      : done
        ? uncheckedTail("Your objective is done", p.unchecked_steps)
        : outcome === "needs_you"
          ? "Your objective finished, but something needs you"
          : outcome === "completed_with_failures"
            ? "Your objective finished, but part of it failed"
            : outcome === ""
              ? "Your objective finished"
              : "Your objective finished. Check what it did";
    const project = typeof p.project_id === "string" ? p.project_id : "";
    return {
      id: e.id,
      ts: e.ts,
      href: missionPath(sid, project),
      icon: done ? CheckCircle2 : AlertTriangle,
      // The exact words the Handbook promises. Nothing short of done borrows them.
      title,
      // v1.358.0 (lane 8A): the coordinator's report in plain words, never
      // its raw markdown.
      body: clip(p.summary),
    };
  }
  if (e.type === "workflow.completed") {
    // v1.351.0 (G03): a workflow run ended (workflows/engine.py publishes
    // {workflow, status, run_id, sessions} at its end). A FAILED run rings —
    // a schedule may have started it at 3 am — and opens the Workflows page,
    // where the run says which step stopped; a finished run is a quiet row
    // (its clean steps say nothing on their own); a cancelled one says
    // nothing (the user pressed Stop).
    const status = typeof p.status === "string" ? p.status : "";
    const name = typeof p.workflow === "string" ? p.workflow.trim() : "";
    const subject = name ? `Your workflow ${name}` : "A workflow";
    // Idea 39 (39-a): a run from a chat reported its end there, so the row
    // opens that chat (its report says which step stopped).
    const chat = chatOf(p);
    const where = chat ? `/chat?thread=${encodeURIComponent(chat)}` : "/workflows";
    if (status === "failed") {
      // v1.360.0 (lane 10A): the run's step sessions, so this row stands in
      // for its failed step's row (`oneRowPerWorkflow`) — one row, one ping.
      const covers = Array.isArray(p.sessions)
        ? p.sessions.filter((s): s is string => typeof s === "string" && s !== "")
        : [];
      return {
        id: e.id,
        ts: e.ts,
        href: where,
        icon: AlertTriangle,
        title: `${subject} could not finish`,
        body: chat ? WORKFLOW_REPORT_BODY : "The Workflows page shows which step stopped.",
        attention: true,
        ...(covers.length ? { covers } : {}),
        // v1.361.0 (lane 11A): which step's run ended it, so only THAT
        // step's row stands in for this one.
        ...(typeof p.failed_session === "string" ? { endedBy: p.failed_session } : {}),
      };
    }
    if (status === WORKFLOW_PART_FAILED) {
      // v1.446.0 (ease-of-use review item 22): a step set to "skip if it
      // fails" failed and the run went on. It finished "completed" before, so
      // the bell said nothing; it rings like a failure now, and stands in for
      // the row of the FIRST step it went on past (`failed_session`), exactly
      // as a failed run's row stands in for the step that ended it.
      const covers = Array.isArray(p.sessions)
        ? p.sessions.filter((s): s is string => typeof s === "string" && s !== "")
        : [];
      return {
        id: e.id,
        ts: e.ts,
        href: where,
        icon: AlertTriangle,
        title: `${subject} finished, but part of it failed`,
        body: partFailedBody(p.failed_steps),
        attention: true,
        ...(covers.length ? { covers } : {}),
        ...(typeof p.failed_session === "string" ? { endedBy: p.failed_session } : {}),
      };
    }
    if (status === "completed") {
      return {
        id: e.id,
        ts: e.ts,
        href: where,
        icon: CheckCircle2,
        title: `${subject} finished`,
        body: "",
        quiet: true,
      };
    }
    return null;
  }
  if (e.type === "reflex.failed") {
    // v1.446.0 (ease-of-use review item 20): a rule matched a signal but
    // could not start its action (its workflow deleted, its remote agent
    // gone, Emergency stop on). Before, only the rule's own row said so.
    // Payload: {rule, rule_id, source, action, target, reason} — `reason` is
    // the daemon's plain words. The daemon's twin is
    // comm/notifier.reflex_failed_title (one fixture: one-notice-v13600).
    const name = typeof p.rule === "string" ? p.rule.trim() : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/reflex",
      icon: AlertTriangle,
      title: name ? `Your rule ${name} couldn't start` : "A rule couldn't start",
      body: clip(p.reason),
      attention: true,
    };
  }
  if (e.type === "reflex.paused") {
    // Leap 05-a (D-05.3): a rule reached its starts for the hour and paused
    // itself — once a day per rule (the daemon's cap). The row opens that
    // rule on Rules, where Resume and Keep it paused wait. Payload: {rule,
    // rule_id, source, reason, limit}; `reason` is the row's own words.
    const name = typeof p.rule === "string" ? p.rule.trim() : "";
    const id = typeof p.rule_id === "string" ? p.rule_id.trim() : "";
    return {
      id: e.id,
      ts: e.ts,
      href: id ? `/reflex?rule=${encodeURIComponent(id)}` : "/reflex",
      icon: AlertTriangle,
      title: name ? `Your rule ${name} paused itself` : "A rule paused itself",
      body: `${clip(p.reason) || "It started too often in an hour."} Resume it, or keep it paused.`,
      attention: true,
    };
  }
  if (e.type === "goal.budget_reached") {
    // Leap 08-a: a goal reached its budget and paused itself, once. Payload:
    // {goal_id, name, words, budget, spent}; `words` is the daemon's one
    // sentence ("Budget reached: $5.00 of $5.00. Add more?"). A goal Local
    // only work made comes with no name (H-1). The twin of the Autonomy
    // card's paused line (goals/models.budget_reached_words).
    const name = typeof p.name === "string" ? p.name.trim() : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/autonomy",
      icon: AlertTriangle,
      title: name ? `Your goal ${name} paused at its budget` : "A goal paused at its budget",
      body: `${clip(p.words) || "Budget reached. Add more?"} Add budget on Autonomy, or keep it paused.`,
      attention: true,
    };
  }
  if (e.type === "remote.message") {
    // Readiness 0j.5 item 10: a remote agent (another machine) sent a line
    // back — most often the REPORT of a job it accepted from an agent run,
    // which now comes home to the chat the job was asked from. Payload:
    // {agent, thread_id (its room), kind, documents, chat_thread_id?}. A
    // progress line is QUIET (news, not a result); a report, a message or a
    // question rings and counts. The words are comm/notifier's
    // remote_message_title (one fixture: one-notice-v13600).
    const name = typeof p.agent === "string" && p.agent.trim() ? p.agent.trim() : "A remote agent";
    const kind = typeof p.kind === "string" ? p.kind : "";
    const chat = typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
    const room = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
    const files = Array.isArray(p.documents) ? p.documents.length : 0;
    const title =
      kind === "done"
        ? `${name} reported back`
        : kind === "question"
          ? `${name} has a question`
          : kind === "progress"
            ? `${name} sent an update`
            : `${name} sent a message`;
    return {
      id: e.id,
      ts: e.ts,
      href: chat
        ? `/chat?thread=${encodeURIComponent(chat)}`
        : room
          ? `/agents?thread=${encodeURIComponent(room)}`
          : "/agents",
      icon: kind === "done" ? CheckCircle2 : MessageSquare,
      title,
      body: files ? `It sent ${files} file${files === 1 ? "" : "s"}.` : "",
      ...(chat ? { chat } : {}),
      ...(kind === "progress" ? { quiet: true } : { attention: true }),
    };
  }
  if (e.type === "report.arrived") {
    // Idea 39 (39-a, D-39.2): titles only, never the report's words.
    const thread = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "an archived chat";
    const name = typeof p.name === "string" ? p.name.trim() : "";
    const kind = typeof p.kind === "string" ? p.kind : "";
    return {
      id: e.id,
      ts: e.ts,
      href: thread ? `/chat?thread=${encodeURIComponent(thread)}` : "/chat",
      icon: MessageSquare,
      title: `A report arrived in ${title}`,
      body: name ? `From your ${REPORT_KIND_WORDS[kind] ?? "task"} “${name}”. The chat stays archived.` : "The chat stays archived.",
      quiet: true,
    };
  }
  if (e.type === "rehearsal.ready") {
    // Leap 06-c: {rehearsal_id, kind, subject_id, name (null when Local
    // only), status, thread_id}. Its report is in the chat that made it.
    const thread = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
    const name = typeof p.name === "string" ? p.name.trim() : "";
    const kind = p.kind === "schedule" ? "schedule" : "rule";
    const failed = p.status === "failed";
    return {
      id: e.id,
      ts: e.ts,
      href: thread ? `/chat?thread=${encodeURIComponent(thread)}` : kind === "schedule" ? "/schedules" : "/reflex",
      icon: MessageSquare,
      title: failed
        ? `Your ${kind}${name ? ` “${name}”` : ""} could not be rehearsed`
        : `Your ${kind}${name ? ` “${name}”` : ""} was rehearsed on a real one`,
      // A failed rehearsal cannot be kept (the daemon refuses Keep it on a
      // report that is not ready), so its row offers only what exists.
      body: failed
        ? "Nothing was changed. Its report says why: rehearse it again, or keep it without rehearsing."
        : "Nothing was changed. Keep it on its report to let it run for real.",
      quiet: true,
    };
  }
  if (e.type === "browser.replay_finished") {
    // 07-b: {schedule, status, words, picture_url, run_id}. The words are the
    // daemon's own (Done only with every check passed). The row opens the
    // picture when there is one (the daemon's file route), else Schedules.
    const name = typeof p.schedule === "string" && p.schedule.trim() ? p.schedule.trim() : "a schedule";
    const done = p.status === "done";
    // Stopped by Emergency stop: the person's own stop, a quiet row (07-b review).
    const stopped = p.status === "cancelled";
    const pic = typeof p.picture_url === "string" && p.picture_url.startsWith("/creative/file/") ? p.picture_url : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/schedules",
      ...(pic ? { picture: pic } : {}),
      icon: CalendarClock,
      title: done
        ? `Recorded task done: ${name}`
        : stopped
          ? `Recorded task stopped: ${name}`
          : `Recorded task needs a look: ${name}`,
      body: clip(typeof p.words === "string" ? p.words : ""),
      ...(done || stopped ? { quiet: true } : { attention: true }),
    };
  }
  if (e.type === "memory.meaning_on") {
    // 16-b: {title, body, href} in the daemon's own words ("Search by meaning
    // is on. About 58 MB while it works." / "Turn off"). Quiet: news, never a
    // failure; never the phone. The row opens the setting, where Turn off is.
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Search by meaning is on";
    const body = typeof p.body === "string" && p.body.trim() ? p.body.trim() : "Turn off";
    return {
      id: e.id,
      ts: e.ts,
      href:
        typeof p.href === "string" && p.href.startsWith("/") && !p.href.startsWith("//")
          ? p.href
          : "/settings?focus=meaning_search",
      icon: Lightbulb,
      title: clip(title),
      body: clip(body),
      quiet: true,
    };
  }
  if (e.type === "report.chat_gone") {
    const kind = typeof p.kind === "string" ? p.kind : "";
    const name = typeof p.name === "string" ? p.name.trim() : "";
    const words = typeof p.words === "string" && p.words.trim() ? p.words.trim() : "The chat it reported to is gone.";
    return {
      id: e.id,
      ts: e.ts,
      href: typeof p.href === "string" && p.href.startsWith("/") ? p.href : "/activity",
      icon: MessageSquare,
      title: name ? `Your ${REPORT_KIND_WORDS[kind] ?? "task"} “${name}” reports nowhere now` : "A report had nowhere to go",
      body: words,
      quiet: true,
    };
  }
  if (e.type === "autonomy.proposed") {
    // v1.446.0 (ease-of-use review item 21): a folder watcher noticed
    // changes and left a NEW suggestion in Autonomy › Proposals (a change it
    // folded into a suggestion already waiting publishes nothing). QUIET: a
    // suggestion is not a failure — no badge, no desktop ping, no phone.
    // Only a watcher's: the pulse's own proposals keep their old behaviour.
    // Next leaps 03-a: a suggestion from your own record (source "notice":
    // an open item that waited, work that did not finish, a watcher's new
    // files) is the same QUIET row, opening Improvements, where its Yes, No
    // and "Stop suggesting this kind" are. At most notice_max_per_day (3) a
    // day: the daemon makes no more than that.
    if (p.source === "notice") {
      const name = typeof p.sentinel === "string" ? p.sentinel.trim() : "";
      const title = typeof p.title === "string" ? p.title.trim() : "";
      const proposal = typeof p.proposal_id === "string" ? p.proposal_id.trim() : "";
      return {
        id: e.id,
        ts: e.ts,
        href: "/improvements",
        icon: name ? Eye : Lightbulb,
        title: name ? `Your watcher ${name} noticed changes · Review` : NOTICED_ROW_TITLE,
        body: title.length > 140 ? `${title.slice(0, 139)}…` : title,
        quiet: true,
        // 03-b: shown under a chat reply = this row read (lib/workNotice).
        ...(proposal ? { proposal } : {}),
      };
    }
    if (p.source !== "sentinel") return null;
    const name = typeof p.sentinel === "string" ? p.sentinel.trim() : "";
    const why = typeof p.rationale === "string" ? p.rationale.trim() : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/autonomy",
      icon: Eye,
      title: `${name ? `Your watcher ${name}` : "A folder watcher"} noticed changes · Review`,
      body: why.length > 140 ? `${why.slice(0, 139)}…` : why,
      quiet: true,
    };
  }
  if (e.type === "preference.suggested") {
    // v1.305.0: a preference the user's OWN press minted ("Look through my
    // Claude Code and Codex sessions") waits on the Memory page. Payload:
    // {id, text, count, via}. ONLY via "scan": the in-chat suggestion is
    // already the line under the reply the user is reading — a bell row for
    // it would say the same thing twice. Quiet: a dropdown row, no desktop
    // ping — the user is on the page that asked.
    if (p.via !== "scan") return null;
    const text = typeof p.text === "string" ? p.text.trim() : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/memory#prefs-suggested",
      icon: Lightbulb,
      title: "A suggested preference is waiting on the Memory page",
      body: text.length > 140 ? `${text.slice(0, 139)}…` : text,
      quiet: true,
    };
  }
  if (e.type === "detection.finding") {
    // v1.290.0: a post-session safety scan found something high/critical.
    // Payload: Finding.to_dict(text=False) — {rule_id, title, severity,
    // reason, session_id, source, count, events} (routes/detections.py).
    const title = typeof p.title === "string" && p.title ? p.title : "a finding";
    return {
      id: e.id,
      ts: e.ts,
      href: "/activity#safety",
      icon: ShieldAlert,
      title: `Safety check: ${title}`,
      body: typeof p.reason === "string" ? p.reason : "",
    };
  }
  if (e.type === "trust.lowered") {
    // v1.298.0: a run dropped to low trust mid-way — it read content flagged
    // as injection. Payload: {session_id, tool, category, reason}. Links to
    // the run, where the banner says what it can no longer change.
    const sid =
      typeof p.session_id === "string" && p.session_id
        ? p.session_id
        : typeof e.session_id === "string"
          ? e.session_id
          : "";
    return {
      id: e.id,
      ts: e.ts,
      // A chat turn has no session row: its taint says session_id "chat".
      // v1.369.0: a Build session's ("build:<id>") opens in Build.
      href: sid === "chat" ? chatEventHref(p) : sid ? sessionLinkFor(sid) : "/activity",
      icon: ShieldAlert,
      title: sid === "chat" ? "A chat turn dropped to low trust" : "A run dropped to low trust",
      body: typeof p.reason === "string" ? p.reason : "",
    };
  }
  if (e.type === "context.blocked") {
    // v1.298.0: the daemon kept suspicious passages OUT of a run's context.
    // Payload: {session_id, source, count, categories}. The system did its
    // job (ShieldCheck, not Alert); the body names what it caught.
    const sid =
      typeof p.session_id === "string" && p.session_id
        ? p.session_id
        : typeof e.session_id === "string"
          ? e.session_id
          : "";
    const n = typeof p.count === "number" && Number.isFinite(p.count) ? p.count : 0;
    const source = typeof p.source === "string" && p.source ? p.source : "the context";
    const cats = Array.isArray(p.categories)
      ? (p.categories as unknown[]).filter((c): c is string => typeof c === "string" && !!c)
      : [];
    return {
      id: e.id,
      ts: e.ts,
      href: sid === "chat" ? chatEventHref(p) : sid ? sessionLinkFor(sid) : "/activity",
      icon: ShieldCheck,
      title: `Blocked ${n} suspicious passage${n === 1 ? "" : "s"} from ${source}`,
      body: blockedCategoryWords(cats),
    };
  }
  if (e.type === "comm.received") {
    // Payload: {channel, sender, task} + session_id on the event (comm/inbound.py).
    const channel = typeof p.channel === "string" && p.channel ? p.channel : "a channel";
    const sender = typeof p.sender === "string" && p.sender ? ` (${p.sender})` : "";
    return {
      id: e.id,
      ts: e.ts,
      href: "/sessions",
      icon: MessageSquare,
      title: `Inbound message from ${channel}${sender} started a session`,
      body: typeof p.task === "string" ? p.task : "",
    };
  }
  if (e.type === "schedule.fired") {
    // Payload is the schedule's own payload dict — name/workflow when present.
    const name =
      (typeof p.name === "string" && p.name) ||
      (typeof p.workflow === "string" && p.workflow) ||
      (typeof p.type === "string" && p.type) ||
      "event";
    return {
      id: e.id,
      ts: e.ts,
      href: "/schedules",
      icon: CalendarClock,
      title: `Scheduled task ran: ${name}`,
      body: "",
    };
  }
  if (e.type === "agent.paused") {
    // v1.295.0: a custom agent was put on a day off — by hand, or by the
    // daemon when its monthly allowance ran out. Payload: {name, reason,
    // spent_tokens, spent_usd, allowance_tokens, allowance_usd, month}.
    const name = typeof p.name === "string" && p.name ? p.name : "an agent";
    return {
      id: e.id,
      ts: e.ts,
      href: agentHref(p.name),
      icon: PauseCircle,
      title: `Agent paused: ${name}`,
      body: typeof p.reason === "string" ? p.reason : "",
    };
  }
  if (e.type === "agent.allowance_warning") {
    // v1.295.0: a custom agent crossed the warning line of its monthly
    // allowance. Payload: {name, pct, spent_tokens, spent_usd,
    // allowance_tokens, allowance_usd, month}. The body names the bound
    // that is actually set — a zero bound is "no bound", never "0 tokens".
    const name = typeof p.name === "string" && p.name ? p.name : "An agent";
    const pct = typeof p.pct === "number" && Number.isFinite(p.pct) ? Math.round(p.pct) : 0;
    const tokBound = typeof p.allowance_tokens === "number" ? p.allowance_tokens : 0;
    const usdBound = typeof p.allowance_usd === "number" ? p.allowance_usd : 0;
    const spentTok = typeof p.spent_tokens === "number" ? p.spent_tokens : 0;
    const spentUsd = typeof p.spent_usd === "number" ? p.spent_usd : 0;
    const body =
      tokBound > 0
        ? `${formatTokens(spentTok)} of ${formatTokens(tokBound)} tokens`
        : usdBound > 0
          ? `$${spentUsd.toFixed(2)} of $${usdBound}`
          : "";
    return {
      id: e.id,
      ts: e.ts,
      href: agentHref(p.name),
      icon: Wallet,
      title: `${name} has used ${pct}% of its monthly allowance`,
      body,
    };
  }
  if (e.type === "assignment.blocked") {
    // v1.296.0: a queued job hit something only the user can settle.
    // Payload: {id, assignee, title, blocked_reason}.
    const title = typeof p.title === "string" && p.title ? p.title : "a task";
    const assignee = typeof p.assignee === "string" && p.assignee ? p.assignee : "an agent";
    const why = typeof p.blocked_reason === "string" ? p.blocked_reason : "";
    return {
      id: e.id,
      ts: e.ts,
      // The agent's inbox lives in its detail on Your team.
      href: agentHref(p.assignee),
      icon: OctagonAlert,
      title: `Blocked: ${title}`,
      body: why ? `${assignee}: ${why}` : assignee,
    };
  }
  if (e.type === "assignment.finished") {
    // v1.296.0: a queued job ended. Success is QUIET (the inbox and the
    // session list already say so); only a failure rings the bell.
    // Payload: {id, assignee, title, ok, session_id, error, status}.
    // v1.351.0 (G03): a job that ended "completed" but whose run's outcome
    // fell short (`outcome` needs_you / completed_with_failures) rings too;
    // a payload without `outcome` keeps the old behaviour exactly. Every
    // ringing row counts on the badge — unless the user cancelled the job
    // (status "cancelled": the old "Failed:" row stays, with no badge).
    const outcome = typeof p.outcome === "string" ? p.outcome : "";
    const shortfall =
      p.ok !== false && (outcome === "needs_you" || outcome === "completed_with_failures");
    if (p.ok !== false && !shortfall) return null;
    const title = typeof p.title === "string" && p.title ? p.title : "a task";
    const assignee = typeof p.assignee === "string" && p.assignee ? p.assignee : "an agent";
    const sid =
      typeof p.session_id === "string" && p.session_id
        ? p.session_id
        : typeof e.session_id === "string"
          ? e.session_id
          : "";
    const cancelledByUser = p.status === "cancelled";
    return {
      id: e.id,
      ts: e.ts,
      href: sid ? `/sessions/${encodeURIComponent(sid)}` : agentHref(p.assignee),
      icon: AlertTriangle,
      title: shortfall
        ? outcome === "needs_you"
          ? `Needs you: ${title}`
          : `Part of it failed: ${title}`
        : `Failed: ${title}`,
      body: shortfall
        ? assignee
        : `${assignee}: ${typeof p.error === "string" ? p.error : ""}`,
      ...(cancelledByUser ? {} : { attention: true }),
    };
  }
  if (e.type === "grant.revoked") {
    // v1.299.0: a standing grant ("always allow exactly this") was revoked.
    // Payload: {id, scope_kind, scope_id, tool, label, expires_at}. Creation
    // is NOT notified — the user just pressed the button that made it.
    const label =
      typeof p.label === "string" && p.label
        ? p.label
        : typeof p.tool === "string" && p.tool
          ? p.tool
          : "a grant";
    return {
      id: e.id,
      ts: e.ts,
      href: "/autonomy",
      icon: KeyRound,
      title: `Standing grant revoked: ${label}`,
      body: typeof p.tool === "string" && p.tool && p.tool !== label ? p.tool : "",
    };
  }
  if (e.type === "coach.proposal") {
    // v1.297.0: the reflection coach wrote a proposal for an agent's
    // instructions. Payload: {id, agent, categories, rationale}. The body is
    // the rationale, cut at 140 characters — the card in the agents room
    // has the whole of it, with the diff.
    const agent = typeof p.agent === "string" && p.agent ? p.agent : "an agent";
    const rationale = typeof p.rationale === "string" ? p.rationale.trim() : "";
    if (p.kind === "team_note") {
      // v1.423.0 (Team notes, Phase 2): a WORKING HABIT suggested for a
      // model team member from its reviewers' confirmed findings — a QUIET
      // row (never a desktop ping): nothing is used until the owner accepts
      // it on the agent's coach card. Its name, never "custom:".
      const who = agent.startsWith("custom:") ? agent.slice("custom:".length) : agent;
      return {
        id: e.id,
        ts: e.ts,
        href: agentHref(p.agent),
        icon: GraduationCap,
        title: `A working habit is suggested for ${who}`,
        body: rationale.length > 140 ? `${rationale.slice(0, 139)}…` : rationale,
        quiet: true,
      };
    }
    return {
      id: e.id,
      ts: e.ts,
      href: agentHref(p.agent),
      icon: GraduationCap,
      title: `The coach has a suggestion for ${agent}`,
      body: rationale.length > 140 ? `${rationale.slice(0, 139)}…` : rationale,
    };
  }
  if (e.type === "assignment.requeued") {
    // v1.296.0: the daemon restarted with jobs mid-flight and put them back
    // in line. Payload: {count, ids}.
    // (Named `picked`, not `count`: interrupted-jobs-v1249 pins the first
    // count-declaration in this file as the interrupted-jobs badge count.)
    const picked =
      typeof p.count === "number" ? p.count : Array.isArray(p.ids) ? p.ids.length : 0;
    return {
      id: e.id,
      ts: e.ts,
      // Names no agent (several jobs, several assignees): Your team itself.
      href: agentHref(null),
      icon: RotateCcw,
      title: `${picked} queued task${picked === 1 ? "" : "s"} picked back up after a restart`,
      body: "",
    };
  }
  if (e.type === "mcp.pack_failed") {
    // v1.342.0: a tool pack failed to load, or its calls started failing.
    // Payload: {name, error, reason, fix}, published ONCE per pack per
    // episode. The TITLE is the plain reason (the error can carry a masked
    // tail); the fix is the body; the row opens the Tools page.
    // v1.355.0 (G32): the body also says what keeps working (packFailedBody).
    const name = typeof p.name === "string" && p.name ? p.name : "an extension";
    const reason =
      typeof p.reason === "string" && p.reason.trim()
        ? p.reason.trim()
        : typeof p.error === "string" && p.error.trim()
          ? p.error.trim()
          : "it did not start";
    return {
      id: e.id,
      ts: e.ts,
      href: "/tools",
      icon: AlertTriangle,
      title: `Extension ${name} is failing: ${reason}`,
      body: packFailedBody(p.fix),
    };
  }
  if (e.type === "media.completed" || e.type === "media.failed") {
    // v1.346.0: a media generation (image/video/audio/music) finished in the
    // background. The daemon appended the result to the chat it was asked
    // in; the row says so in the Handbook's words and opens THAT chat.
    // Payload: completed {job_id, kind, provider, thread_id, path, cost_note};
    // failed {job_id, kind, provider, thread_id, error} (plain words, masked
    // by the daemon). An agent-run job carries no thread_id: the row still
    // rings and opens the chat page.
    const kind =
      typeof p.kind === "string" && MEDIA_KINDS.has(p.kind) ? p.kind : "media";
    const ok = e.type === "media.completed";
    const body = ok
      ? typeof p.cost_note === "string"
        ? p.cost_note.trim()
        : ""
      : typeof p.error === "string"
        ? p.error.trim()
        : "";
    return {
      id: e.id,
      ts: e.ts,
      href: mediaHref(p.thread_id, ok ? p.path : undefined),
      icon: ok ? CheckCircle2 : AlertTriangle,
      title: ok ? `Your ${kind} is ready` : `Your ${kind} could not be made`,
      body: body.length > 140 ? `${body.slice(0, 139)}…` : body,
    };
  }
  if (e.type === "build.account_limit" || e.type === "build.resumed") {
    // v1.369.0: a Build session (Phase 5). Payload: {thread_id, title,
    // account_name, …}; session_id "build:<id>". The row opens Build on THAT
    // session. A limit stopped work nobody may be watching: it counts on the
    // badge. A resume is good news, said once.
    // v1.422.0 (Wave 2, B3 + B5): a Build › Code session too (`surface:
    // "build_app"`, session id "build_app:<id>") — the same words, opened on
    // that session in Build › Code.
    const sidRaw = typeof e.session_id === "string" ? e.session_id : "";
    const app = p.surface === "build_app" || sidRaw.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (sidRaw.startsWith("build_app:") ? sidRaw.slice("build_app:".length) : "") ||
      buildThreadOf(sidRaw) ||
      "";
    const title = typeof p.title === "string" ? p.title.trim() : "";
    const name = typeof p.account_name === "string" ? p.account_name.trim() : "";
    const limitRow = e.type === "build.account_limit";
    // v1.391.0 (long jobs, Phase 2): a reply a restart cut off while it
    // worked, carried on by itself at the next start (`reason: "restart"`).
    const restartRow = !limitRow && p.reason === "restart";
    // v1.393.0 (long jobs, Phase 4): the reply WAITS for the reset and
    // carries on by itself (a wait armed with no press) — news, not a
    // question: nothing to press, so it is not counted on the badge.
    const waitingRow = limitRow && p.waiting === true;
    // v1.393.0: …or it carried on with ANOTHER account of the same group.
    const from = typeof p.moved_from_name === "string" ? p.moved_from_name.trim() : "";
    const clipped = title.length > 140 ? `${title.slice(0, 139)}…` : title;
    return {
      id: e.id,
      ts: e.ts,
      href: thread ? (app ? buildCodeHref(thread) : buildSessionHref(thread)) : app ? buildCodeHref() : CODE_VIEW_LINK,
      icon: limitRow ? AlertTriangle : CheckCircle2,
      title: limitRow
        ? buildLimitHeadline(p.kind, name)
        : restartRow
          ? `A ${CODING_SESSION} carried on after Iron Jarvis restarted`
          : from
            ? buildMovedHeadline(from, name)
            : `A coding session resumed${name ? ` on the ${name} account` : ""}`,
      body: waitingRow ? buildLimitWaitingBody(title, p.resets_at) : clipped,
      ...(limitRow && !waitingRow ? { attention: true } : {}),
      // v1.393.0 review: the two NEWS rows (it waits by itself; it carried
      // on with another account of its group) follow the v1.374.0 rule — the
      // user LOOKING at that session already sees it there (the waiting
      // card, the move line), so the bell says nothing then.
      ...((waitingRow || from) && thread ? { build: thread } : {}),
    };
  }
  if (e.type === "build.turn_finished") {
    // v1.374.0 (IJ harness part 2, Phase 3): a Build turn that ran longer
    // than a minute ENDED. Payload: {thread_id, turn_id, title, seconds,
    // outcome: "done" | "failed"}; session_id "build:<id>". It rings and
    // counts on the badge (the session waits for the user's next step) —
    // unless the user is looking at that session (the ping effect below);
    // the desktop app says it from the tray in these same words
    // (desktop/main.js runOutcomeNotice, one fixture).
    // v1.414.0: a Build › Code reply too (`surface: "build_app"`, session id
    // "build_app:<id>") — the same words, opened on that session in
    // Build › Code; the Code view says "looking" by that id.
    const sidRaw = typeof e.session_id === "string" ? e.session_id : "";
    const app = p.surface === "build_app" || sidRaw.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (sidRaw.startsWith("build_app:") ? sidRaw.slice("build_app:".length) : "") ||
      buildThreadOf(sidRaw) ||
      "";
    if (!thread) return null;
    return {
      id: e.id,
      ts: e.ts,
      href: app ? buildCodeHref(thread) : buildSessionHref(thread),
      // Owner decision 5 (third plan RB10): the check mark is for a reply that
      // FINISHED, nothing less. Stopped at its limit (waits for Keep going) is
      // the pause sign; could not finish (a Build › Code reply cut at the
      // model's length limit is one) and "something needs you" are the warning.
      // Fourth review C-CS-3: "choose" (attempts ready to pick from) too.
      icon:
        p.outcome === "limit"
          ? PauseCircle
          : p.outcome === "failed" || p.outcome === "needs_you" || p.outcome === "choose"
            ? AlertTriangle
            : CheckCircle2,
      title: buildFinishedHeadline(p.outcome),
      body: buildFinishedBody(p.title, p.seconds),
      attention: true,
      build: thread,
    };
  }
  if (e.type === "build.turn_stalled") {
    // v1.392.0 (long jobs, Phase 3): a Build reply made NO PROGRESS for ten
    // minutes (no frame, no tool output) while not waiting on the user —
    // ONE per stall episode. Payload: {thread_id, turn_id, title, words,
    // minutes, step?}; session_id "build:<id>". It rings and counts like a
    // finished long turn — unless the user is looking at that session (its
    // live line says it there, with Stop the step); the desktop app says it
    // from the tray in these same words (main.js runOutcomeNotice).
    // Next leaps 23-c (review 1): a council a Build › Code session asked
    // (`surface: "build_app"`, session id "build_app:<id>") opens THAT
    // session in Build › Code, where the council's card is.
    const stallSid = typeof e.session_id === "string" ? e.session_id : "";
    const stallApp = p.surface === "build_app" || stallSid.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (stallSid.startsWith("build_app:") ? stallSid.slice("build_app:".length) : "") ||
      buildThreadOf(stallSid) ||
      "";
    if (!thread) return null;
    return {
      id: e.id,
      ts: e.ts,
      href: stallApp ? buildCodeHref(thread) : buildSessionHref(thread),
      icon: AlertTriangle,
      title: BUILD_STALLED_HEADLINE,
      body: buildStalledBody(p.title, p.words),
      attention: true,
      build: thread,
    };
  }
  if (e.type === "build.ci_step" || e.type === "build.ci_done") {
    // v1.406.0 part 3: the watch on a coding session's pull request. The
    // daemon wrote the words (routes/ci_watch: the session's line, this row
    // and the tray's notice say exactly these). Payload: {thread_id, kind,
    // title, body, round, session_title}; session_id "build:<id>". A STEP
    // (checks failed, a fix started, the review's verdict, pushed, kept on a
    // side branch, waiting for you, stopped) is a quiet row; the NEWS
    // (`build.ci_done`: stopped fixing, or the checks pass now) rings and
    // counts on the badge.
    // 22-c (R4.10): a Build › Code session's pull request too (`surface:
    // "build_app"`, session id "build_app:<id>"), opened on that session in
    // Build › Code.
    const ciSid = typeof e.session_id === "string" ? e.session_id : "";
    const ciApp = p.surface === "build_app" || ciSid.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (ciSid.startsWith("build_app:") ? ciSid.slice("build_app:".length) : "") ||
      buildThreadOf(ciSid) ||
      "";
    if (!thread) return null;
    const news = e.type === "build.ci_done";
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Your pull request's checks";
    const item: ActivityItem = {
      id: e.id,
      ts: e.ts,
      href: ciApp ? buildCodeHref(thread) : buildSessionHref(thread),
      icon: news ? (p.kind === "passing" ? CheckCircle2 : AlertTriangle) : GitBranch,
      title,
      body: clip(p.body),
      ...(ciApp ? {} : { build: thread }),
    };
    if (news) item.attention = true;
    else item.quiet = true;
    return item;
  }
  if (e.type === "build.pr_comments") {
    // 26-a (R2.16): review comments arrived on a coding session's pull
    // request. Payload: {thread_id, count, title, body, session_title}; the
    // daemon wrote the words (a count and GitHub names, never a comment's own
    // words; a Local only session's carry none) and sends at most one per
    // pull request a day, none after "Stop telling me about comments here"
    // (the session's card says it). A QUIET row: no ping, no badge.
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      buildThreadOf(typeof e.session_id === "string" ? e.session_id : "") ||
      "";
    if (!thread) return null;
    return {
      id: e.id,
      ts: e.ts,
      href: buildSessionHref(thread),
      icon: GitBranch,
      title: typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Review comments arrived",
      body: clip(p.body),
      build: thread,
      quiet: true,
    };
  }
  if (e.type === "build.night_summary") {
    // v1.399.0 (night shift N2): a night's Last night summary is ready (its
    // last task ended, or the night window closed) — ONE row per night, not
    // one per task. Payload: {night, label, title, body, counts, total,
    // lines}; the daemon wrote the words (harness/night_morning.notice_words
    // — the desktop app's tray and the phone say exactly these). It counts
    // on the badge: nobody was watching the night's work. No session id.
    const night = typeof p.night === "string" ? p.night.trim() : "";
    if (!night) return null;
    const counts = (p.counts && typeof p.counts === "object" ? p.counts : {}) as Record<string, unknown>;
    const shortfall = Number(counts.failed ?? 0) > 0 || Number(counts.needs_you ?? 0) > 0;
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Last night's tasks ended";
    return {
      id: e.id,
      ts: e.ts,
      href: lastNightHref(night),
      icon: shortfall ? AlertTriangle : CheckCircle2,
      title,
      body: clip(p.body),
      attention: true,
    };
  }
  if (e.type === "improvement.night_review") {
    // 17-a: last night's review made suggestions. Payload {night, made,
    // by_kind, title, body}: counts and the daemon's own words
    // (improve/night_review.notice_title: the tray says exactly these),
    // never a suggestion's words. ONE row a night, counted on the badge
    // (nobody was watching the night's work); it opens Improvements.
    // 18-b: `worse` counts changes you accepted that may be making things
    // worse (the count only); a night with only those has a row too.
    const night = typeof p.night === "string" ? p.night.trim() : "";
    const made = typeof p.made === "number" && Number.isFinite(p.made) ? Math.floor(p.made) : 0;
    const worse = typeof p.worse === "number" && Number.isFinite(p.worse) ? Math.floor(p.worse) : 0;
    if (!night || (made <= 0 && worse <= 0)) return null;
    const fallback =
      made > 0
        ? `${made} suggestion${made === 1 ? "" : "s"} from yesterday's review`
        : `${worse} change${worse === 1 ? "" : "s"} you accepted may be making things worse`;
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : fallback;
    return {
      id: e.id,
      ts: e.ts,
      href: "/improvements",
      icon: Lightbulb,
      title,
      body: clip(p.body),
      attention: true,
      night,
    };
  }
  if (e.type === "library.proposal") {
    // v1.370.0 (IJ harness Phase 7): a suggestion waits for the user's
    // Accept on a Build session's screen. Payload: {id, kind, folder_name,
    // thread_id, summary} — the folder's NAME, never its path. Quiet: it is
    // a suggestion, not news that stopped anything.
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      buildThreadOf(typeof e.session_id === "string" ? e.session_id : "") ||
      "";
    const folder = typeof p.folder_name === "string" && p.folder_name.trim() ? p.folder_name.trim() : "";
    const summary = typeof p.summary === "string" ? p.summary.trim() : "";
    const lesson = p.kind !== "layer_edit";
    return {
      id: e.id,
      ts: e.ts,
      href: thread ? buildSessionHref(thread) : CODE_VIEW_LINK,
      icon: Lightbulb,
      title: lesson
        ? `A lesson is suggested${folder ? ` for ${folder}` : ""}`
        : // Harness gaps (fix 4): the folder's `.ironjarvis/harness/` files
          // are its coding-session instructions — "harness" is the engine
          // room's word (lib/buildWords).
          `A change to the ${CODING_SESSION} instructions is suggested${folder ? ` for ${folder}` : ""}`,
      body: summary.length > 140 ? `${summary.slice(0, 139)}…` : summary,
    };
  }
  if (e.type === "computeruse.run_finished") {
    // Payload: {run_id, status, steps}. v1.358.0 (lane 8A): a run that
    // stopped to ASK is not a failure (its own words, the ask icon), a
    // failure says what happened in plain words, and the raw status and the
    // run id never reach the visible text (lib/browserRunWords). The row
    // opens the Browser page, where the run is.
    const words = browserRunWords(p.status, p.steps);
    return {
      id: e.id,
      ts: e.ts,
      href: "/computeruse",
      icon: BROWSER_RUN_ICON[words.tone],
      title: words.title,
      body: words.body,
    };
  }
  return null;
}

/** A workflow run parked on an `ask` step (v1.121.0) — it WAITS on the user,
 *  so it counts toward the badge and is answerable right in the dropdown. */
interface WaitingAsk {
  runId: string;
  /** Stable identity of THIS ask: run id + parked step index, so a run that
   *  later parks on a DIFFERENT ask is a new item even after we suppressed
   *  the answered one locally. */
  key: string;
  workflow: string;
  question: string;
  /** The engine writes {index, step, question} today (workflows/engine.py) —
   *  options are rendered only if a future park carries them. */
  options: string[];
  startedAt: string;
}

/** Parse one /workflows/runs row into a WaitingAsk (null = not waiting). */
function parseWaitingRun(r: WorkflowRun): WaitingAsk | null {
  if (r.status !== "waiting" || !r.id) return null;
  let w: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(String(r.waiting_json ?? "") || "{}");
    if (parsed && typeof parsed === "object") w = parsed as Record<string, unknown>;
  } catch {
    /* corrupt blob — still show the row with the fallback question */
  }
  const question =
    typeof w.question === "string" && w.question ? w.question : "This run needs your answer.";
  const options = Array.isArray(w.options)
    ? w.options.filter((o): o is string => typeof o === "string" && o.length > 0)
    : [];
  return {
    runId: String(r.id),
    key: `${r.id}#${typeof w.index === "number" ? w.index : question}`,
    workflow: String(r.workflow_name || "workflow"),
    question,
    options,
    startedAt: String(r.started_at ?? ""),
  };
}

/** One parked run in the dropdown: the actual question + an inline answer box
 *  (same idiom as the chat WorkflowDraftCard's waiting banner). Success hands
 *  the ask back up so the row leaves the list; a 409 means someone answered it
 *  elsewhere first (the atomic waiting→resuming claim lost) — surfaced
 *  honestly, never retried. */
function WaitingRunRow({
  ask,
  onAnswered,
  onConflict,
}: {
  ask: WaitingAsk;
  onAnswered: (ask: WaitingAsk) => void;
  onConflict: (ask: WaitingAsk, message: string) => void;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function submit(answer: string) {
    const trimmed = answer.trim();
    if (!trimmed || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      // Encode the id (same idiom as the Workflows page / canvas callers): the
      // id arrives from a polled response, and one containing "/" or "?" would
      // otherwise silently hit the wrong path.
      await post(`/workflows/runs/${encodeURIComponent(ask.runId)}/answer`, {
        answer: trimmed,
      });
    } catch (e) {
      busyRef.current = false;
      if (!mountedRef.current) return;
      const msg = e instanceof ApiError ? e.message : String(e);
      if (e instanceof ApiError && e.status === 409) {
        onConflict(ask, msg); // answered elsewhere — the row leaves, the note stays
      } else {
        setError(msg);
        setBusy(false); // daemon blip / validation — keep the row answerable
      }
      return;
    }
    busyRef.current = false;
    if (!mountedRef.current) return;
    onAnswered(ask); // unmounts this row — no state updates past this point
  }

  return (
    <li data-testid="bell-waiting-run" className="px-4 py-3">
      <div className="flex items-start gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
          <Workflow size={15} />
        </span>
        <div className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-zinc-100">
            Workflow &ldquo;{ask.workflow}&rdquo; needs an answer
          </span>
          <p className="mt-0.5 text-[12px] leading-snug text-tone-warn">{ask.question}</p>
          {ask.options.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {ask.options.map((o) => (
                <button
                  key={o}
                  type="button"
                  onClick={() => void submit(o)}
                  disabled={busy}
                  className="rounded-full border border-tone-warn/30 bg-tone-warn/[0.08] px-2.5 py-1 text-[11px] text-tone-warn transition-colors hover:bg-tone-warn/[0.16] disabled:opacity-50"
                >
                  {o}
                </button>
              ))}
            </div>
          )}
          <div className="mt-1.5 flex items-center gap-1.5">
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              disabled={busy}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter") void submit(text);
              }}
              placeholder="Type your answer. The run continues."
              aria-label={`Answer workflow ${ask.workflow}`}
              className="field flex-1 py-1.5 text-[12px]"
            />
            <button
              type="button"
              onClick={() => void submit(text)}
              disabled={busy || !text.trim()}
              className="btn-accent px-3 py-1.5 text-[12px] disabled:opacity-50"
            >
              {busy ? "Sending…" : "Answer"}
            </button>
          </div>
          {error && <p role="alert" className="mt-1 text-[11px] text-tone-danger">{error}</p>}
          {/* v1.359.0 (lane 9B): the run is named by its workflow above;
              its id is the hover, never the visible words. */}
          <span
            data-testid="bell-waiting-run-when"
            title={runLinkTitle(ask.workflow, ask.runId)}
            className="mt-1 block font-mono text-[10px] text-zinc-600"
          >
            {clockTime(ask.startedAt)}
          </span>
        </div>
      </div>
    </li>
  );
}

/** v1.333.0: the daemon saw an unusual number of BACKGROUND runs (schedules,
 *  goals, workflows, assignments, the phone) going at once with no cap set,
 *  and asks whether to start a queue. The user's decision: no cap by
 *  default, ask instead. Payload {running, threshold, cap}; cap is what
 *  "Queue extras" sets. */
export interface BusyRunsAsk {
  id: string;
  ts: string;
  running: number;
  cap: number;
}

/** The newest runs.busy event as an ask (null = none, or a malformed one). */
export function parseBusyRuns(events: readonly IJEvent[]): BusyRunsAsk | null {
  const e = events.find((ev) => ev.type === "runs.busy");
  if (!e) return null;
  const p = e.payload ?? {};
  const running = typeof p.running === "number" && Number.isFinite(p.running) ? p.running : 0;
  const cap =
    typeof p.cap === "number" && Number.isInteger(p.cap) && p.cap > 0 ? p.cap : 3;
  if (running < 2) return null;
  return { id: e.id, ts: e.ts, running, cap };
}

/** The busy-runs ask as a bell row: the interrupted-job row's exact look
 *  (same tile, title, amber line and the same two buttons). "Queue extras"
 *  saves `max_concurrent_sessions` through the one settings writer (a ledger
 *  row with Undo, like any setting); "Not now" keeps the daemon quiet about
 *  it for a day. */
export function BusyRunsRow({
  ask,
  onGone,
}: {
  ask: BusyRunsAsk;
  onGone: (id: string) => void;
}) {
  const [busy, setBusy] = useState<"queue" | "later" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevAskIdRef = useRef(ask.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevAskIdRef.current === ask.id) return;
    prevAskIdRef.current = ask.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setError(null);
  }, [ask.id]);

  async function act(kind: "queue" | "later") {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    const askId = ask.id;
    setBusy(kind);
    setError(null);
    try {
      if (kind === "queue") {
        await put("/settings/values", { values: { max_concurrent_sessions: ask.cap } });
      } else {
        await post("/runs/busy/not-now", {});
      }
    } catch (e) {
      if (genRef.current === gen) busyRef.current = false;
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof ApiError ? e.message : String(e));
      setBusy(null); // a daemon blip keeps the buttons live
      return;
    }
    if (genRef.current === gen) busyRef.current = false;
    if (!mountedRef.current || genRef.current !== gen) return;
    onGone(askId); // unmounts this row: no state updates past this point
  }

  return (
    <li data-testid="bell-busy-runs" className="px-4 py-3">
      <div className="flex items-start gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
          <Layers size={15} />
        </span>
        <div className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-zinc-100">
            {ask.running} background runs are going at once
          </span>
          <p className="mt-0.5 text-[12px] leading-snug text-tone-warn">
            Queue the extras so only {ask.cap} run at a time?
          </p>
          <div className="mt-1.5 flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void act("queue")}
              disabled={busy !== null}
              className="btn-accent px-3 py-1.5 text-[12px] disabled:opacity-50"
            >
              {busy === "queue" ? "Queuing…" : "Queue extras"}
            </button>
            <button
              type="button"
              onClick={() => void act("later")}
              disabled={busy !== null}
              title="Don't ask about this again today"
              className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-1.5 text-[12px] text-zinc-300 transition-colors hover:border-white/20 hover:text-zinc-100 disabled:opacity-50"
            >
              Not now
            </button>
          </div>
          {error && <p role="alert" className="mt-1 text-[11px] text-tone-danger">{error}</p>}
          <span className="mt-1 block font-mono text-[10px] text-zinc-600">
            {clockTime(ask.ts)}
          </span>
        </div>
      </div>
    </li>
  );
}

/** A mid-turn tool approval an AGENT RUN is paused on (v1.200.0). Job-origin
 *  runs (the Agents page) genuinely pause on ask-tier tools, but only the chat
 *  stream rendered a card — the job-poster never saw the ask and it timed out
 *  into a silent degrade. GET /chat/approvals/pending lists them (id + tool +
 *  session, NEVER args — the registry's own no-secrets posture) and the answer
 *  goes through the same POST /chat/approvals/{id} the chat card uses. */
export interface PendingAgentApproval {
  id: string;
  tool: string;
  sessionId: string;
  requestedAt: string;
  /** Calls one answer covers — a batched ask (v1.247.0). 1 = a single call. */
  count: number;
  /** Seconds the run waits; 0/absent = until answered (v1.247.0). */
  timeoutS?: number;
  /** v1.299.0: the daemon offers "always" — this call AND exactly these
   *  arguments in the run's scope for 30 days. Absent = not offered. */
  canAlways?: boolean;
  /** v1.505.0: "schedule" | "workflow" when "Always" is kept on one. */
  alwaysScope?: AlwaysScope;
  /** v1.310.0 (W2-5): the mission ROOT this ask belongs to (a coordinator's
   *  own ask or a teammate's), and the project its screen lives in — so the
   *  row can open the mission and the user answers IN CONTEXT. Absent for a
   *  plain job and on an older daemon (no key). */
  missionId?: string;
  projectId?: string;
  /** v1.350.0: approved once or declined, nothing wider (the plan approval
   *  says `once_only`): the row offers no "Allow for this run". */
  onceOnly?: boolean;
  /** v1.352.0 (G24): the first line of the asking run's task ("for: …") and
   *  its origin ("schedule:nightly-brief" → "Your nightly-brief run"). Absent
   *  on an older daemon: the row says "An agent run" and no "for:" line. */
  task?: string;
  origin?: string;
  /** v1.352.0 (G25): the daemon's undo verdict for the tool — true = it can
   *  be undone, false = it may not be; absent = nothing to undo (a read). */
  reversible?: boolean;
  /** v1.372.0: the Build session (its thread id) a HELPER agent belongs to
   *  — the row opens Build on it, where the helper's row and card are.
   *  Absent for every other run and on an older daemon. */
  buildSession?: string;
  /** MC2 (third fix plan): the ask is a CODING TOOL's, through Iron Jarvis's
   *  tools door — not an agent run's. Absent for every other ask. */
  door?: DoorAsk;
}

/** MC2 (third fix plan, decision G17): a coding tool in a Build terminal or
 *  a Build › Code session asking, through Iron Jarvis's tools door, to act
 *  (click, type, press a key in your browser). The daemon files it under
 *  `mcp:<terminal id>` (`mcp:code:<session id>` for Build › Code) and says
 *  WHO asks, WHAT and WHERE in one sentence (the row's `why`); the card
 *  offers "Allow once" and "Deny" only. */
export interface DoorAsk {
  /** The daemon's sentence: "The Build terminal “api” wants to click
   *  'Save' in your browser, in the tab showing example.com (“Settings”)."
   *  "" on a daemon that did not send one. */
  sentence: string;
  /** The Build terminal's id ("" for a Build › Code session). */
  terminal: string;
  /** The Build › Code session's id ("" for a terminal). */
  codeSession: string;
  /** Next leaps 44-b: the connected app that asks (`mcp:app:<app>`, e.g.
   *  "claude-desktop": Claude desktop asks to run a saved workflow).
   *  Absent for a terminal or a Build › Code session. */
  app?: string;
}

const DOOR_PREFIX = "mcp:";
const DOOR_CODE_PREFIX = "code:";

/** The door ask a pending row's session id names, or null for any other ask. */
export function doorAskOf(sessionId: string, why: unknown): DoorAsk | null {
  if (!sessionId.startsWith(DOOR_PREFIX)) return null;
  const grant = sessionId.slice(DOOR_PREFIX.length);
  const sentence = typeof why === "string" ? why.trim() : "";
  // 44-b: an app's grant is `app:<app>`, the same shape as its tasks' origin.
  const app = appOfOrigin(grant);
  if (app) return { sentence, terminal: "", codeSession: "", app };
  return grant.startsWith(DOOR_CODE_PREFIX)
    ? { sentence, terminal: "", codeSession: grant.slice(DOOR_CODE_PREFIX.length) }
    : { sentence, terminal: grant, codeSession: "" };
}

/** The door card's title. */
export const DOOR_TITLE = "A coding tool is asking permission";

/** The title of a door card: the app by name when an app asks (44-b). */
export function doorTitle(door: DoorAsk): string {
  return door.app ? `${appLabel(door.app)} is asking permission` : DOOR_TITLE;
}

/** Who waits on a door card, as a sentence starts. */
function doorAsker(door?: DoorAsk): string {
  return door?.app ? appLabel(door.app) : "The coding tool";
}

/** What the door card says the tool wants, with no sentence from the daemon
 *  (an older one): the tool in plain words, never "An agent run". */
export function doorAskWords(ask: { tool: string; door?: DoorAsk }): string {
  const said = ask.door?.sentence ?? "";
  if (said) return said;
  return ask.door?.app
    ? `${appLabel(ask.door.app)} wants to ${askPhrase(ask.tool)}.`
    : `A coding tool wants to ${askPhrase(ask.tool)}.`;
}

/** How long the coding tool (or the app) waits for the answer: the daemon's
 *  own number (it cannot wait longer than the tool waits for its reply). */
export function doorWaitLine(timeoutS?: number, door?: DoorAsk): string {
  const who = doorAsker(door);
  return timeoutS && timeoutS > 0
    ? `${who} waits ${Math.round(timeoutS)} seconds for your answer, then nothing is done.`
    : `${who} is waiting for you.`;
}

/** 44-b: the tool an app asks to run a saved workflow with
 *  (`mcpserver/app_work.TOOL_WORKFLOW`). */
export const APP_WORKFLOW_TOOL = "jarvis_workflow_start";

/** Where a door ask opens: the Build › Code session, else the terminal; an
 *  app's ask to run a saved workflow opens Workflows, any other app ask the
 *  place its row is (Other tools, at the foot of the chat list). */
export function doorAskHref(door: DoorAsk, tool = ""): string {
  if (door.app) return tool === APP_WORKFLOW_TOOL ? "/workflows" : "/chat";
  return door.codeSession ? buildCodeHref(door.codeSession) : paneWaitingHref({ id: door.terminal });
}

/** The words of that link. */
export function doorOpenWords(door: DoorAsk, tool = ""): string {
  if (door.app) return tool === APP_WORKFLOW_TOOL ? "Open Workflows" : "Open Other tools";
  return door.codeSession ? "Open the coding session" : "Open the terminal";
}

/** v1.351.0 (G03, with G05): a CHAT turn parked on its own approval card
 *  while nobody watches it. GET /chat/approvals/pending lists one
 *  metadata-only row per such chat — {id: "chat:<thread_id>", kind: "chat",
 *  thread_id, tool}, never arguments — and the card can only be answered IN
 *  the chat (it shows what the call would do), so the bell row is a link,
 *  never Approve/Deny buttons. */
export interface ChatWaitingAsk {
  id: string;
  threadId: string;
  /** v1.369.0: the row is a Build session's (`surface: "build"`), not a
   *  chat's: it reads as the session and opens it in Build. */
  build?: boolean;
  /** v1.409.0: the row is a session of Build's Code view (`surface:
   *  "build_app"`): the real Claude Code or Codex is waiting on an approval
   *  nobody is looking at. `threadId` is that session's id; `tool` the
   *  coding tool's name. It opens Build's Code view on that session. */
  app?: { tool: string };
}

/** Parse one pending row of kind "chat" (null = not a chat row). */
export function parseChatAsk(raw: unknown): ChatWaitingAsk | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  // v1.409.0: a Build Code view session's waiting approval (any kind).
  if (r.surface === "build_app") {
    const id = typeof r.id === "string" ? r.id : "";
    if (!id) return null;
    const pick = (v: unknown) => (typeof v === "string" ? v.trim() : "");
    const session = pick(r.app_session) || pick(r.session_id) || pick(r.thread_id);
    // Next leaps 23-c (review 1): the council a Build › Code session asked,
    // waiting on its Jarvis seat's card: "The council is waiting for your
    // OK", opened on that session (the card is on the council's card there).
    const tool = r.council === true ? COUNCIL_WHO : toolLabel(pick(r.harness) || pick(r.tool));
    return { id, threadId: session, app: { tool } };
  }
  if (r.kind !== "chat") return null;
  const id = typeof r.id === "string" ? r.id : "";
  if (!id) return null;
  const threadId = typeof r.thread_id === "string" ? r.thread_id.trim() : "";
  return r.surface === "build" ? { id, threadId, build: true } : { id, threadId };
}

/** Where a waiting chat opens: that chat, else the chat page. A Build
 *  session (v1.369.0) opens in Build, on that session. */
export function chatAskHref(ask: ChatWaitingAsk): string {
  if (ask.app) return buildCodeHref(ask.threadId || null);
  if (ask.build) return ask.threadId ? buildSessionHref(ask.threadId) : CODE_VIEW_LINK;
  return ask.threadId ? `/chat?thread=${encodeURIComponent(ask.threadId)}` : "/chat";
}

/** The waiting row's words: a chat's, or (v1.369.0) a Build session's. */
export function chatAskRowWords(ask: ChatWaitingAsk): { title: string; open: string } {
  if (ask.app) return { title: `${ask.app.tool} is waiting for your OK`, open: "Open it in Build" };
  return ask.build
    ? { title: "A coding session is waiting for your OK", open: "Open the session" }
    : { title: "A chat is waiting for your OK", open: "Open the chat" };
}

/** The waiting chat as a bell row: the computer-use row's exact look (the
 *  amber tile, a title, one quiet line, the arrow). */
function ChatWaitingRow({ ask, onOpen }: { ask: ChatWaitingAsk; onOpen: () => void }) {
  const words = chatAskRowWords(ask);
  return (
    <li data-testid="bell-chat-waiting" data-surface={ask.app ? "build_app" : ask.build ? "build" : "chat"}>
      <Link
        href={chatAskHref(ask)}
        onClick={onOpen}
        className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]"
      >
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
          <MessageSquare size={15} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-zinc-100">{words.title}</span>
          <span className="block text-[11px] text-zinc-500">{words.open}</span>
        </span>
        <ArrowRight size={13} className="shrink-0 text-zinc-600" />
      </Link>
    </li>
  );
}

/** v1.353.0 (G52): a Build pane whose coding CLI is waiting on the user
 *  ("Allow this edit?"), as a bell row — the waiting chat's exact look (the
 *  amber tile, a title, one quiet line, the arrow). The answer is given IN
 *  the pane (the question is on its screen), so the row is a link to it. */
function PaneWaitingRow({ pane, onOpen }: { pane: BlockedPane; onOpen: () => void }) {
  return (
    <li data-testid="bell-pane-waiting" data-pane={pane.id}>
      <Link
        href={paneWaitingHref(pane)}
        onClick={onOpen}
        className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]"
      >
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
          <SquareTerminal size={15} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-zinc-100">
            {paneWaitingTitle(pane)}
          </span>
          <span className="block truncate text-[11px] text-zinc-500">
            {pane.name ? `Open ${pane.name}` : "Open the terminal"}
          </span>
        </span>
        <ArrowRight size={13} className="shrink-0 text-zinc-600" />
      </Link>
    </li>
  );
}

/** Parse one /chat/approvals/pending row (null = not a usable row). A chat
 *  row (v1.351.0) is not an agent ask: `parseChatAsk` reads it. */
function parseAgentApproval(raw: unknown): PendingAgentApproval | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (r.kind === "chat") return null;
  // v1.409.0: a Build Code view session's row is read by parseChatAsk.
  if (r.surface === "build_app") return null;
  const id = typeof r.id === "string" ? r.id : "";
  if (!id) return null;
  const sessionId = typeof r.session_id === "string" ? r.session_id : "";
  const door = doorAskOf(sessionId, r.why);
  return {
    id,
    tool: typeof r.tool === "string" && r.tool ? r.tool : "unknown",
    sessionId,
    // MC2: a coding tool's ask through the tools door (its own card).
    ...(door ? { door } : {}),
    requestedAt: typeof r.requested_at === "string" ? r.requested_at : "",
    count: typeof r.count === "number" && r.count > 1 ? r.count : 1,
    ...(typeof r.timeout_s === "number" ? { timeoutS: r.timeout_s } : {}),
    ...(r.can_always === true ? { canAlways: true } : {}),
    // v1.505.0: where "Always" keeps the grant (a schedule, a workflow).
    ...(alwaysScopeOf(r.always_scope) ? { alwaysScope: alwaysScopeOf(r.always_scope)! } : {}),
    ...(typeof r.mission_id === "string" && r.mission_id ? { missionId: r.mission_id } : {}),
    ...(typeof r.project_id === "string" && r.project_id ? { projectId: r.project_id } : {}),
    ...(r.once_only === true ? { onceOnly: true } : {}),
    // v1.352.0: words about the run (a string, never arguments) and the undo
    // verdict (a real boolean only).
    ...(typeof r.task === "string" && r.task.trim() ? { task: r.task.trim() } : {}),
    ...(typeof r.origin === "string" && r.origin.trim() ? { origin: r.origin.trim() } : {}),
    ...(typeof r.reversible === "boolean" ? { reversible: r.reversible } : {}),
    // v1.372.0: a Build session's helper names its session.
    ...(typeof r.build_session === "string" && r.build_session.trim()
      ? { buildSession: r.build_session.trim() }
      : {}),
  };
}

/** One paused agent ask in the dropdown: WHO asks and WHAT it wants, in the
 *  chat card's words (v1.352.0, G24): "Your nightly-brief run wants to save
 *  a file" (the raw tool id in the title), "for: <the run's task>", whether
 *  it can be undone (G25), and the card's three answers — Allow once / Allow
 *  for this run / Deny (lib/approvalWords) — POSTing the same route the chat
 *  card posts. "Allow for this run" (v1.232.0, audit A9) is the card's
 *  "conversation" answer: the daemon widens the run's grant, releases every
 *  sibling ask of the same tool at once (a 28-file batch is one click, not
 *  28 at 15 s poll lag each) and keeps the grant for the run's continues. A
 *  404 means it was answered elsewhere or timed out (the pause window is
 *  bounded) — the row leaves without a retry; any other failure keeps the
 *  row answerable. A landed answer hands the row to the bell, which says
 *  what happened for a few seconds (`AgentAnsweredRow`) before it leaves. */
type AgentAnswer = "once" | "conversation" | "deny" | "always";

/** v1.359.0 (lane 9B): the hover on a link to a run: the task it is named
 *  by (cut on the row) and the run's id, the record. The id is never the
 *  link's visible words. */
export function runLinkTitle(task: string, runId: string): string {
  const what = task.trim();
  return what ? `${what} · run ${runId}` : `Run ${runId}`;
}

/* ---- v1.361.0 (lane 11A): the ONE new ask, named in the desktop ping ----
 * While a window is open the bell's "N pending" ping is the only desktop
 * notice for an ask ("This PC" stays quiet for asks since v1.360.0), and a
 * bare count lost what This PC's toast used to say: WHICH workflow asks
 * what, which run wants to do what. When exactly one ask arrived since the
 * last look, its count is followed by the bell row's own words. */

/** A parked workflow question, in its row's words: “Nightly” asks “Send it?”. */
export function waitingAskWords(ask: { workflow: string; question: string }): string {
  const name = ask.workflow.trim() || "workflow";
  const question = clip(ask.question);
  return question ? `“${name}” asks “${question}”` : `“${name}” needs an answer`;
}

/** An agent ask, in its row's words: "Your nightly-brief run wants to save a
 *  file for “Draft the Q3 letter”" (the task the row's "for:" line shows). */
export function agentAskWords(ask: {
  tool: string;
  origin?: string;
  task?: string;
  count?: number;
  door?: DoorAsk;
}): string {
  // MC2: a coding tool's ask says who, what and where (the daemon's words).
  if (ask.door) return doorAskWords({ tool: ask.tool, door: ask.door });
  const head =
    ask.tool === PLAN_TOOL
      ? `${runSubject(ask.origin)} wants you to approve its plan`
      : !ask.tool || ask.tool === "unknown"
        ? `${runSubject(ask.origin)} is waiting for your OK`
        : askSentence(ask.origin, ask.tool);
  const times = ask.count && ask.count > 1 ? ` × ${ask.count}` : "";
  const task = clip(ask.task ?? "");
  return `${head}${times}${task ? ` for “${task}”` : ""}`;
}

/** A chat parked on its card: what the call would do, when the listing
 *  names the tool (names only, never arguments). "" when it names none. */
export function chatAskWords(tool: string | undefined): string {
  const id = (tool ?? "").trim();
  return id && id !== "unknown" ? `it wants to ${askPhrase(id)}` : "";
}

/** The pending listing's chat rows: id → the tool it names. */
function chatToolsById(raw: unknown): ReadonlyMap<string, string> {
  const out = new Map<string, string>();
  for (const r of Array.isArray(raw) ? raw : []) {
    if (!r || typeof r !== "object") continue;
    const row = r as Record<string, unknown>;
    if (row.kind === "chat" && typeof row.id === "string" && typeof row.tool === "string") {
      out.set(row.id, row.tool);
    }
  }
  return out;
}

/** Every waiting ask's identity, by kind, at one look. */
function askIdsOf(
  waiting: readonly { key: string }[],
  agentAsks: readonly { id: string }[],
  chatAsks: readonly { id: string }[],
): ReadonlySet<string> {
  return new Set([
    ...waiting.map((w) => `w:${w.key}`),
    ...agentAsks.map((a) => `a:${a.id}`),
    ...chatAsks.map((c) => `c:${c.id}`),
  ]);
}

/** The words to put after ONE new ask's count, by kind — only when the ping
 *  adds exactly one (`added`) and exactly one ask is new since the last look
 *  (`seen`); several at once keep their counts alone. */
export function newAskWords(
  added: number,
  asks: {
    waiting: readonly WaitingAsk[];
    agentAsks: readonly PendingAgentApproval[];
    chatAsks: readonly ChatWaitingAsk[];
  },
  seen: ReadonlySet<string>,
  chatTools: ReadonlyMap<string, string> = new Map(),
): { waiting: string; agent: string; chat: string } {
  const none = { waiting: "", agent: "", chat: "" };
  if (added !== 1) return none;
  const w = asks.waiting.filter((x) => !seen.has(`w:${x.key}`));
  const a = asks.agentAsks.filter((x) => !seen.has(`a:${x.id}`));
  const c = asks.chatAsks.filter((x) => !seen.has(`c:${x.id}`));
  if (w.length + a.length + c.length !== 1) return none;
  return {
    waiting: w.length ? waitingAskWords(w[0]) : "",
    agent: a.length ? agentAskWords(a[0]) : "",
    chat: c.length ? chatAskWords(chatTools.get(c[0].id)) : "",
  };
}

/** Where a run's ask opens: its mission screen, a Build session's helper its
 *  Build session (v1.372.0), else its session page. */
function agentAskHref(ask: PendingAgentApproval): string | null {
  // MC2: a coding tool's ask opens its terminal or coding session, never a
  // run page (it is no run: /sessions/mcp:… is a page that does not exist).
  if (ask.door) return doorAskHref(ask.door, ask.tool);
  if (ask.missionId) return missionPath(ask.missionId, ask.projectId ?? "");
  if (ask.buildSession) return buildSessionHref(ask.buildSession);
  return ask.sessionId ? `/sessions/${encodeURIComponent(ask.sessionId)}` : null;
}

export function AgentApprovalRow({
  ask,
  onGone,
  onAnswered,
  linked = false,
}: {
  ask: PendingAgentApproval;
  onGone: (id: string) => void;
  /** The answer landed: the bell shows the outcome, then drops the row. */
  onAnswered: (ask: PendingAgentApproval, outcome: "approved" | "denied") => void;
  /** Next leaps 11-c: the card an alert's link opened (`?card=<id>`). */
  linked?: boolean;
}) {
  const [busy, setBusy] = useState<AgentAnswer | "stop" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevAskIdRef = useRef(ask.id);
  const rowRef = useRef<HTMLLIElement>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevAskIdRef.current === ask.id) return;
    prevAskIdRef.current = ask.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(null);
    setError(null);
  }, [ask.id]);

  useEffect(() => {
    if (!linked) return;
    try {
      rowRef.current?.scrollIntoView?.({ block: "nearest" });
    } catch {
      /* an old browser: the row is still marked */
    }
  }, [linked]);
  // Next leaps 44-a: a task another AI app handed in (`app:<app>`) carries
  // "Stop requests from <app>" on its card: it turns that app's switch off,
  // and the daemon declines this card (and the app's other waiting ones).
  // 44-b: and an app's own ask through the tools door (its ask to run a
  // saved workflow): the same press, the same switch.
  const fromApp = appOfOrigin(ask.origin) || ask.door?.app || "";

  async function stopRequests() {
    if (busyRef.current || busy || !fromApp) return;
    busyRef.current = true;
    const gen = genRef.current;
    const startedAsk = ask;
    setBusy("stop");
    setError(null);
    try {
      await post(appTasksPath(fromApp), { on: false });
    } catch (e) {
      if (genRef.current === gen) busyRef.current = false;
      if (!mountedRef.current || genRef.current !== gen) return;
      // The daemon's own sentence (an ApiError's message), never "Error: …".
      setError(e instanceof Error ? e.message : String(e));
      setBusy(null);
      return;
    }
    if (genRef.current === gen) busyRef.current = false;
    if (!mountedRef.current || genRef.current !== gen) return;
    onAnswered(startedAsk, "denied");
  }

  async function answer(decision: AgentAnswer) {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    const startedAsk = ask;
    setBusy(decision);
    setError(null);
    try {
      // Encode the id (same idiom as the workflow-answer POST): it arrives
      // from a polled response and must not silently reroute the path.
      await post(`/chat/approvals/${encodeURIComponent(startedAsk.id)}`, { decision });
    } catch (e) {
      if (genRef.current === gen) busyRef.current = false;
      if (!mountedRef.current || genRef.current !== gen) return;
      if (e instanceof ApiError && e.status === 404) {
        onGone(startedAsk.id); // answered elsewhere or expired — already resolved
        return;
      }
      setError(e instanceof ApiError ? e.message : String(e));
      setBusy(null); // daemon blip — keep the row answerable
      return;
    }
    if (genRef.current === gen) busyRef.current = false;
    if (!mountedRef.current || genRef.current !== gen) return;
    // Unmounts this row (the bell draws the outcome in its place) — no state
    // updates past this point.
    onAnswered(startedAsk, decision === "deny" ? "denied" : "approved");
  }

  const planAsk = ask.tool === PLAN_TOOL;
  const undo = planAsk ? null : undoLine(ask.reversible);
  // MC2 (third fix plan, decision G17): a coding tool's ask through the tools
  // door is its own card — who asks, what and where, "Allow once" and "Deny"
  // only (the daemon honours nothing wider for it).
  const door = ask.door;
  const onlyOnce = ask.onceOnly || !!door;
  return (
    <li
      ref={rowRef}
      data-testid="bell-agent-approval"
      data-kind={door ? "door" : undefined}
      data-ask-id={ask.id}
      data-linked={linked ? "true" : undefined}
      className={`px-4 py-3 ${linked ? "bg-accent/[0.06] ring-1 ring-inset ring-accent/30" : ""}`}
    >
      <div className="flex items-start gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
          <ShieldAlert size={15} />
        </span>
        <div className="min-w-0 flex-1">
          <span className="block text-sm font-medium text-zinc-100">
            {door ? doorTitle(door) : "An agent is asking permission"}
          </span>
          <p data-testid="bell-approval-line" className="mt-0.5 text-[12px] leading-snug text-tone-warn">
            {door ? (
              <>
                <span data-testid="bell-door-line" title={`The exact tool: ${ask.tool}`}>
                  {doorAskWords(ask)}
                </span>{" "}
                {doorWaitLine(ask.timeoutS, door)}
              </>
            ) : planAsk ? (
              // v1.350.0: the plan approval is not a tool to run.
              <>{runSubject(ask.origin)} wants you to approve its plan</>
            ) : (
              // v1.352.0: the tool in plain words; the exact id it will run
              // stays in the title (the record a grant is keyed on).
              <span title={`The exact tool: ${ask.tool}`}>{askSentence(ask.origin, ask.tool)}</span>
            )}
            {door ? null : (
              <>
                {ask.count > 1 ? (
                  <span data-testid="bell-approval-count"> × {ask.count} (one answer covers all)</span>
                ) : null}
                .{" "}
                {ask.timeoutS && ask.timeoutS > 0
                  ? `The run waits up to ${Math.max(1, Math.round(ask.timeoutS / 60))} min for you.`
                  : "The run is waiting for you."}
              </>
            )}
          </p>
          {ask.task ? (
            <p
              data-testid="bell-approval-task"
              title={ask.task}
              className="mt-0.5 truncate text-[11px] text-zinc-500"
            >
              for:{" "}
              {ask.sessionId ? (
                // v1.359.0 (lane 9B): the run is named by its task and this
                // is its link; the run's id lives only in the title (it was
                // the link's visible text, "session_job42…").
                <Link
                  data-testid="bell-approval-run"
                  href={`/sessions/${encodeURIComponent(ask.sessionId)}`}
                  title={runLinkTitle(ask.task, ask.sessionId)}
                  className="text-accent-soft transition-colors hover:text-accent"
                >
                  {ask.task}
                </Link>
              ) : (
                ask.task
              )}
            </p>
          ) : null}
          {undo ? (
            <p
              data-testid="bell-approval-undo"
              data-reversible={ask.reversible ? "true" : "false"}
              className="mt-0.5 text-[11px] text-zinc-500"
            >
              {undo}
            </p>
          ) : null}
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => void answer("once")}
              disabled={busy !== null}
              className="btn-accent px-3 py-1.5 text-[12px] disabled:opacity-50"
            >
              {busy === "once" ? "Approving…" : ALLOW_ONCE}
            </button>
            {!onlyOnce && !planAsk && (
              <button
                type="button"
                onClick={() => void answer("conversation")}
                disabled={busy !== null}
                // v1.358.0 (lane 8A): the tool in words (lib/toolWords via
                // askPhrase), never its raw id.
                // v1.404.1: a coding session's helper asks for the SESSION
                // (harness/session_grants) — the answer covers every helper
                // of it and is kept for its later replies.
                title={
                  ask.buildSession
                    ? `Let this coding session ${askPhrase(ask.tool)} from now on, in every helper. Every waiting ask like this one in the session clears at once.`
                    : `Let this run ${askPhrase(ask.tool)} for the rest of the run. Every waiting ask like this one clears at once.`
                }
                className="rounded-lg border border-accent/25 bg-accent/[0.06] px-3 py-1.5 text-[12px] text-accent-soft transition-colors hover:border-accent/40 disabled:opacity-50"
              >
                {busy === "conversation" ? "Allowing…" : scopeLabel(ask.buildSession ? "session" : "run")}
              </button>
            )}
            {ask.canAlways && !door && (
              // v1.299.0: a standing grant on the EXACT arguments — offered
              // only when the daemon said it can key one (never for a batch).
              <button
                type="button"
                data-testid="bell-approval-always"
                onClick={() => void answer("always")}
                disabled={busy !== null}
                title={
                  ask.alwaysScope
                    ? `Always let it ${askPhrase(ask.tool)} with exactly these details on this ${ask.alwaysScope}, for 30 days. You can take it back on the ${alwaysPage(ask.alwaysScope)} page.`
                    : `Always let it ${askPhrase(ask.tool)} with exactly these details, in this run's scope, for 30 days. You can take it back on the Autonomy page.`
                }
                className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-1.5 text-[12px] text-zinc-300 transition-colors hover:border-accent/40 hover:text-accent-soft disabled:opacity-50"
              >
                {busy === "always" ? "Allowing…" : alwaysLabel(ask.alwaysScope)}
              </button>
            )}
            <button
              type="button"
              onClick={() => void answer("deny")}
              disabled={busy !== null}
              className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-1.5 text-[12px] text-zinc-300 transition-colors hover:border-tone-danger/30 hover:text-tone-danger disabled:opacity-50"
            >
              {busy === "deny" ? "Denying…" : DENY}
            </button>
            {fromApp ? (
              <button
                type="button"
                data-testid="bell-approval-stop-app"
                onClick={() => void stopRequests()}
                disabled={busy !== null}
                title={`${appLabel(fromApp)} can hand Jarvis no more tasks until you turn it on again under Other tools. This card is declined.`}
                className="px-1 py-1.5 text-[12px] text-zinc-500 transition-colors hover:text-zinc-300 disabled:opacity-50"
              >
                {busy === "stop" ? "Stopping…" : stopRequestsWords(appLabel(fromApp))}
              </button>
            ) : null}
          </div>
          {error && <p role="alert" className="mt-1 text-[11px] text-tone-danger">{error}</p>}
          {ask.missionId ? (
            // v1.310.0: a mission's ask opens its mission screen — the
            // objective, the team and this same question inline — so the
            // user can see WHY it asks before answering. The buttons above
            // still answer from here.
            <Link
              data-testid="bell-approval-mission"
              href={missionPath(ask.missionId, ask.projectId ?? "")}
              className="mt-1 inline-block text-[12px] text-accent-soft transition-colors hover:text-accent"
            >
              Open the objective →
            </Link>
          ) : ask.buildSession ? (
            // v1.372.0: a Build session's helper opens that session in Build
            // — the helper's row is there, with this same question on it.
            <Link
              data-testid="bell-approval-build"
              href={buildSessionHref(ask.buildSession)}
              className="mt-1 inline-block text-[12px] text-accent-soft transition-colors hover:text-accent"
            >
              Open the coding session →
            </Link>
          ) : door ? (
            // MC2: the terminal or coding session that asks.
            <Link
              data-testid="bell-door-open"
              href={doorAskHref(door, ask.tool)}
              className="mt-1 inline-block text-[12px] text-accent-soft transition-colors hover:text-accent"
            >
              {doorOpenWords(door, ask.tool)} →
            </Link>
          ) : null}
          <span className="mt-1 flex items-center gap-1.5 font-mono text-[10px] text-zinc-600 empty:hidden">
            {door ? null : ask.sessionId && !ask.task ? (
              // No task to name it by: the link says what it opens, in the
              // words the answered row uses; the id stays in the title.
              <Link
                data-testid="bell-approval-run"
                href={`/sessions/${encodeURIComponent(ask.sessionId)}`}
                title={runLinkTitle("", ask.sessionId)}
                className="font-sans text-accent-soft transition-colors hover:text-accent"
              >
                Open run
              </Link>
            ) : ask.sessionId ? null : (
              "—"
            )}
            {ask.requestedAt ? (
              <>
                {door || (ask.sessionId && ask.task) ? null : "· "}
                {clockTime(ask.requestedAt)}
              </>
            ) : null}
          </span>
        </div>
      </div>
    </li>
  );
}

/** An agent ask answered from this dropdown (v1.352.0, G24): the row stays
 *  for `ANSWERED_LINGER_MS` saying what happened — "Approved. The run
 *  continues · Open run" or "Denied. That action will not run." — so an
 *  answer never just vanishes. It never counts on the badge (nothing waits
 *  on the user any more). A screen reader hears it from the dropdown's own
 *  live region (`bell-answered-live`, v1.352.0 re-review): this row mounts
 *  with its words already in it, which many screen readers never announce. */
function AgentAnsweredRow({
  ask,
  outcome,
}: {
  ask: PendingAgentApproval;
  outcome: "approved" | "denied";
}) {
  const href = agentAskHref(ask);
  return (
    <li data-testid="bell-agent-answered" data-outcome={outcome} className="px-4 py-3">
      <div className="flex items-start gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-white/10 bg-white/[0.03] text-zinc-400">
          {outcome === "denied" ? <ShieldAlert size={15} /> : <ShieldCheck size={15} />}
        </span>
        <p
          data-testid="bell-agent-answered-line"
          className="min-w-0 flex-1 pt-1.5 text-[12px] leading-snug text-zinc-300"
        >
          {/* MC2: a coding tool's ask is no run: its own words and link. */}
          {ask.door && outcome === "approved"
            ? `Allowed once. ${ask.door.app ? appLabel(ask.door.app) : "The coding tool"} carries on`
            : answeredLine(outcome)}
          {outcome === "approved" && !href ? "." : null}
          {outcome === "approved" && href ? (
            <>
              {" · "}
              <Link
                data-testid="bell-agent-answered-open"
                href={href}
                className="text-accent-soft transition-colors hover:text-accent"
              >
                {ask.door ? doorOpenWords(ask.door, ask.tool) : "Open run"}
              </Link>
            </>
          ) : null}
        </p>
      </div>
    </li>
  );
}

/** How many rows each activity list shows ("Recent activity" and, since
 *  v1.351.0, "While you were away"). */
const ACTIVITY_SHOWN = 6;

/** The rows a list shows (v1.351.0): at most `max`, in the order given
 *  (newest first), keeping the rows that need the user (`attention`) ahead
 *  of the rest — a run of quiet "finished" rows must never push a failure
 *  out of sight (and off the badge). With no attention row this is exactly
 *  the first `max`, as before. */
export function pickShown(
  items: readonly ActivityItem[],
  max: number = ACTIVITY_SHOWN,
): ActivityItem[] {
  const keep = new Set<string>();
  for (const it of items) if (it.attention && keep.size < max) keep.add(it.id);
  for (const it of items) if (keep.size < max) keep.add(it.id);
  return items.filter((it) => keep.has(it.id));
}

/** One informational row — the same markup for the live list and the
 *  replayed one (v1.351.0: lifted out of the list so both share it).
 *  Exported for its test (07-b: the Picture link beside the row). */
export function ActivityRow({
  item,
  onOpen,
  testId,
  read,
}: {
  item: ActivityItem;
  onOpen: () => void;
  testId?: string;
  /** 03-b: already read elsewhere (its suggestion's line was shown in chat). */
  read?: boolean;
}) {
  const Icon = item.icon;
  const picHref = pictureHref(item.picture);
  return (
    <li
      data-testid={testId}
      data-attention={item.attention ? "true" : undefined}
      data-read={read ? "true" : undefined}
    >
      <Link
        href={item.href}
        onClick={onOpen}
        className={`flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]${read ? " opacity-60" : ""}`}
      >
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-white/10 bg-white/[0.03] text-zinc-300">
          <Icon size={15} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium text-zinc-100">
            {item.title}
          </span>
          {item.body && (
            <span className="block truncate text-[11px] text-zinc-500">{item.body}</span>
          )}
          <span className="mt-0.5 block font-mono text-[10px] text-zinc-600">
            {clockTime(item.ts)}
          </span>
        </span>
        <ArrowRight size={13} className="shrink-0 text-zinc-600" />
      </Link>
      {picHref ? (
        <a
          href={picHref}
          target="_blank"
          rel="noopener noreferrer"
          className="block px-4 pb-2 pl-15 text-[11px] text-zinc-400 underline"
          data-testid={testId ? `${testId}-picture` : undefined}
        >
          Picture
        </a>
      ) : null}
    </li>
  );
}

/** S1: calm idle poll cadence when the /events WebSocket is connected (60s),
 *  falling back to 15s when the socket is disconnected. */
const BELL_CONNECTED_POLL_MS = 60000;
const BELL_FALLBACK_POLL_MS = 15000;

/**
 * Notification center: a bell + unread badge counting work that needs a human —
 * unresolved review requests (from the live event stream) plus any pending
 * computer-use approvals (polled). Clicking opens a dropdown of deep links.
 * Self-contained; renders a calm "all clear" state when nothing is pending.
 */
export function NotificationBell() {
  const { events, connected } = useEvents(100, { types: BELL_EVENT_TYPES });
  const pathname = usePathname();
  const pollMs = connected ? BELL_CONNECTED_POLL_MS : BELL_FALLBACK_POLL_MS;
  // Computer-use approvals don't ride the event stream, so poll their count.
  const cu = usePolledApi<ComputerUseStatus>("/computeruse", pollMs);
  const pendingApprovals = cu.data?.pending_approvals ?? 0;
  // The live event buffer is empty right after a page reload, so seed the pending
  // review count from /diagnostics (the authoritative current count) — otherwise
  // a reload silently hides reviews that are still waiting on the user.
  const diag = usePolledApi<{
    pending_reviews?: number;
    background_loops?: Record<string, LoopHealth>;
  }>("/diagnostics", pollMs);
  const polledReviews = diag.data?.pending_reviews ?? 0;
  // v1.229.0 / FE-P0-2: a background loop that has been failing for 5+ minutes
  // is something only the user can fix (a dead fleet box, a revoked Slack
  // token). Because usePolledApi preserves diag.data identity on equal JSON,
  // schedule a single one-shot setTimeout for the earliest un-matured failing
  // loop so it surfaces right at LOOP_FAILING_AFTER_MS (0 timers when healthy).
  const [loopTick, setLoopTick] = useState(0);
  useEffect(() => {
    const loops = diag.data?.background_loops;
    if (!loops) return;
    const now = Date.now();
    let earliestWait = Infinity;
    for (const v of Object.values(loops)) {
      const started = v?.since ?? v?.at;
      if (!v || v.ok !== false || !started) continue;
      const at = new Date(started).getTime();
      if (Number.isNaN(at)) continue;
      const age = now - at;
      if (age < LOOP_FAILING_AFTER_MS) {
        const wait = Math.max(1, LOOP_FAILING_AFTER_MS - age);
        if (wait < earliestWait) earliestWait = wait;
      }
    }
    if (!Number.isFinite(earliestWait)) return;
    const id = setTimeout(() => setLoopTick((n) => n + 1), earliestWait);
    return () => clearTimeout(id);
  }, [diag.data, loopTick]);
  const failingLoops = useMemo(
    () => staleFailingLoops(diag.data?.background_loops, Date.now()),
    [diag.data, loopTick],
  );
  // v1.355.0 (G32): the desktop ping's words for them — one failing task is
  // named in the row's words, more are counted (the rows name each one).
  const failingLoopsPing =
    failingLoops.length === 1
      ? loopWords(failingLoops[0].name).problem
      : failingLoops.length > 1
        ? `${failingLoops.length} background tasks failing`
        : "";
  // Workflow runs parked on an `ask` step wait on the user too — same polled
  // cadence as the other bell sources (they don't ride a replayable stream).
  // Server-side `status=waiting` (v1.168.0) so an old parked question can
  // never fall out of a newest-first page and vanish from the very badge that
  // promises to count it; `slim=true` drops steps/outputs blobs — this poll
  // runs on EVERY page, and it only needs waiting_json (the question).
  const runsApi = usePolledApi<{ runs?: WorkflowRun[] }>(
    "/workflows/runs?status=waiting&slim=true&limit=200",
    pollMs,
  );
  // Agent runs paused on an ask-tier tool (v1.200.0) — event-driven on
  // approval.* with calm 60s fallback while /events WS is connected.
  const agentAsksApi = usePolledApi<{ approvals?: unknown[] }>(
    "/chat/approvals/pending",
    pollMs,
  );
  // v1.249.0 (R-02): work a restart cut off. It waits on the user exactly like
  // the rows above — an update used to end these silently and offer nothing.
  const interrupted = useInterruptedJobs(pollMs);
  // v1.353.0 (G52): Build panes whose coding CLI stopped on a question. The
  // same tiny listing the Build page polls (names + state only); a pane that
  // waits is told where the user is, not only on Build. On Build itself the
  // pane already wears "needs you", so the bell stays quiet (and skips polling).
  const panesApi = usePolledApi<unknown>(
    onBuildPage(pathname) ? null : "/terminals/activity",
    pollMs,
  );

  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  // Next leaps 11-c: an alert's link to a card (`?card=<id>`, opened on a
  // paired phone or here) opens the bell on that card; the address drops
  // the value once read, so a reload does not open it again.
  const [cardAsk, setCardAsk] = useState("");
  useEffect(() => {
    if (typeof window === "undefined") return;
    const id = cardFromSearch(window.location.search);
    if (!id) return;
    setCardAsk(id);
    setOpen(true);
    try {
      const { pathname: path, search, hash } = window.location;
      window.history.replaceState(window.history.state, "", withoutCard(path, search, hash));
    } catch {
      /* the address keeps it: harmless */
    }
  }, [pathname]);
  // Closing the bell ends the link's mark (a later open is an ordinary one).
  // Opening the bell after >15s idle refreshes all bell sources immediately so
  // the calm 60s connected cadence never feels stale when clicked.
  const wasOpen = useRef(false);
  const lastOpenRefreshRef = useRef(Date.now());
  const reloadCu = cu.reload;
  const reloadInterrupted = interrupted.reload;
  const reloadPanes = panesApi.reload;
  useEffect(() => {
    if (!wasOpen.current && open) {
      const now = Date.now();
      if (now - lastOpenRefreshRef.current >= BELL_FALLBACK_POLL_MS) {
        lastOpenRefreshRef.current = now;
        reloadCu();
        diag.reload();
        runsApi.reload();
        agentAsksApi.reload();
        reloadInterrupted();
        if (!onBuildPage(pathname)) reloadPanes();
      }
    }
    if (wasOpen.current && !open) setCardAsk("");
    wasOpen.current = open;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Asks answered (or conflicted) from THIS dropdown: suppressed locally so the
  // row leaves immediately instead of lingering until the next poll lands.
  const [resolvedAsks, setResolvedAsks] = useState<ReadonlySet<string>>(new Set());
  // 409s — someone answered the same ask elsewhere (chat card / Workflows
  // page). Shown as an informational note, cleared when the dropdown closes.
  const [conflicts, setConflicts] = useState<
    { key: string; workflow: string; message: string }[]
  >([]);

  const waiting = useMemo(() => {
    const out: WaitingAsk[] = [];
    for (const r of runsApi.data?.runs ?? []) {
      const ask = parseWaitingRun(r);
      if (ask && !resolvedAsks.has(ask.key)) out.push(ask);
    }
    return out;
  }, [runsApi.data, resolvedAsks]);

  // Agent asks answered from THIS dropdown: suppressed locally so the row
  // leaves immediately instead of lingering until the next poll lands.
  const [answeredAgentAsks, setAnsweredAgentAsks] = useState<ReadonlySet<string>>(
    new Set(),
  );
  const agentAsks = useMemo(() => {
    const out: PendingAgentApproval[] = [];
    for (const raw of agentAsksApi.data?.approvals ?? []) {
      const ask = parseAgentApproval(raw);
      if (ask && !answeredAgentAsks.has(ask.id)) out.push(ask);
    }
    return out;
  }, [agentAsksApi.data, answeredAgentAsks]);
  // v1.351.0 (G03): chat turns parked on their own card while nobody looks
  // (the same pending list, kind "chat"). They wait on the user like the
  // asks above, so they count; the row only opens the chat.
  // Readiness 12B review: a chat whose card a chat page in THIS window shows
  // (or is mounting again to show — a reload, `/` ⇄ `/chat`) is not listed or
  // pinged here: the card is its one notice (lib/chatAway.shownHere).
  const chatHere = useSyncExternalStore(subscribeChatHere, chatHereVersion, () => 0);
  const chatAsks = useMemo(() => {
    const out: ChatWaitingAsk[] = [];
    for (const raw of agentAsksApi.data?.approvals ?? []) {
      const ask = parseChatAsk(raw);
      if (ask && !(!ask.build && !ask.app && shownHere(ask))) out.push(ask);
    }
    return out;
    // `chatHere` is the registry's version: a page that opens or leaves a
    // chat here re-reads the rule.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentAsksApi.data, chatHere]);
  // v1.353.0 (G52): one row per pane in state `blocked` — never on Build.
  const paneAsks = useMemo(
    () => (onBuildPage(pathname) ? [] : blockedPanes(panesApi.data)),
    [panesApi.data, pathname],
  );

  // A live approval.requested/resolved event means the polled list is stale —
  // refetch right away (same idiom as the workflow.waiting refresh below).
  const reloadAgentAsks = agentAsksApi.reload;
  const prevApprovalEventId = useRef<string | null>(null);
  useEffect(() => {
    const latest = events.find(
      (e) => e.type === "approval.requested" || e.type === "approval.resolved",
    );
    if (!latest || prevApprovalEventId.current === latest.id) return;
    prevApprovalEventId.current = latest.id;
    reloadAgentAsks();
  }, [events, reloadAgentAsks]);

  // Readiness 12B (G05): a chat page in THIS window that left the screen with
  // a turn parked on the user's OK told the daemon so (lib/chatAway); read
  // the list now, so the row is here on the page the user went to — not on
  // the next 15-second poll.
  useEffect(() => {
    const onChanged = () => reloadAgentAsks();
    window.addEventListener(CHAT_ASKS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(CHAT_ASKS_CHANGED_EVENT, onChanged);
  }, [reloadAgentAsks]);

  const handleAgentAskGone = (id: string) => {
    setAnsweredAgentAsks((prev) => new Set(prev).add(id));
    reloadAgentAsks();
  };
  // v1.352.0 (G24): an ask answered HERE says what happened for a few
  // seconds before it leaves. Held by the bell, not the row: the answer's own
  // `approval.resolved` re-polls the list at once, and a row that lived on
  // the poll would vanish with it.
  const [answeredRows, setAnsweredRows] = useState<
    { ask: PendingAgentApproval; outcome: "approved" | "denied" }[]
  >([]);
  const answeredTimers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  useEffect(() => {
    const timers = answeredTimers.current;
    return () => {
      for (const t of timers.values()) clearTimeout(t);
      timers.clear();
    };
  }, []);
  const handleAgentAskAnswered = (ask: PendingAgentApproval, outcome: "approved" | "denied") => {
    setAnsweredRows((prev) => [...prev.filter((r) => r.ask.id !== ask.id), { ask, outcome }]);
    handleAgentAskGone(ask.id);
    const timers = answeredTimers.current;
    const old = timers.get(ask.id);
    if (old) clearTimeout(old);
    timers.set(
      ask.id,
      setTimeout(() => {
        timers.delete(ask.id);
        setAnsweredRows((prev) => prev.filter((r) => r.ask.id !== ask.id));
      }, ANSWERED_LINGER_MS),
    );
  };

  // Next leaps 11-c: the card a link named is not (or no longer) among the
  // waiting ones the list has read, and was not answered here: said once,
  // in words, above the list.
  const cardGone =
    !!cardAsk &&
    agentAsksApi.data != null &&
    !agentAsks.some((a) => a.id === cardAsk) &&
    !answeredAgentAsks.has(cardAsk) &&
    !answeredRows.some((r) => r.ask.id === cardAsk);

  // v1.333.0: the busy-runs ask (the newest runs.busy), until it is answered
  // here. The daemon sends one per episode, so nothing re-polls it.
  const [answeredBusy, setAnsweredBusy] = useState<ReadonlySet<string>>(new Set());
  const busyAsk = useMemo(() => {
    const ask = parseBusyRuns(events);
    return ask && !answeredBusy.has(ask.id) ? ask : null;
  }, [events, answeredBusy]);
  const handleBusyGone = (id: string) => {
    setAnsweredBusy((prev) => new Set(prev).add(id));
  };

  // A live `workflow.waiting` or `workflow.completed` event means the polled
  // list is stale — refetch right away without waiting for the fallback poll.
  const reloadRuns = runsApi.reload;
  const prevWaitingEventId = useRef<string | null>(null);
  useEffect(() => {
    const latest = events.find(
      (e) => e.type === "workflow.waiting" || e.type === "workflow.completed",
    );
    if (!latest || prevWaitingEventId.current === latest.id) return;
    prevWaitingEventId.current = latest.id;
    reloadRuns();
  }, [events, reloadRuns]);

  // A live computer-use run finishing means /computeruse may have changed.
  const prevCuEventId = useRef<string | null>(null);
  useEffect(() => {
    const latest = events.find((e) => e.type === "computeruse.run_finished");
    if (!latest || prevCuEventId.current === latest.id) return;
    prevCuEventId.current = latest.id;
    reloadCu();
  }, [events, reloadCu]);

  const handleAnswered = (ask: WaitingAsk) => {
    setResolvedAsks((prev) => new Set(prev).add(ask.key));
    reloadRuns();
  };
  const handleConflict = (ask: WaitingAsk, message: string) => {
    setResolvedAsks((prev) => new Set(prev).add(ask.key));
    setConflicts((prev) => [...prev, { key: ask.key, workflow: ask.workflow, message }]);
    reloadRuns();
  };

  useEffect(() => {
    if (!open) setConflicts((c) => (c.length ? [] : c));
  }, [open]);

  // v1.433.0 (A10): a review event (requested / approved / rejected) means the
  // polled /diagnostics count is stale — refetch right away.
  const reloadDiag = diag.reload;
  const prevReviewAnswerId = useRef<string | null>(null);
  useEffect(() => {
    const latest = events.find(
      (e) =>
        e.type === "review.requested" ||
        e.type === "review.approved" ||
        e.type === "review.rejected",
    );
    if (!latest || prevReviewAnswerId.current === latest.id) return;
    prevReviewAnswerId.current = latest.id;
    reloadDiag();
  }, [events, reloadDiag]);

  // Unresolved review.requested events: dedupe by session and drop any whose
  // review later resolved (review.approved / review.rejected since v1.433.0;
  // any other review.* the same way).
  const reviews = useMemo(() => {
    const resolved = new Set<string>();
    for (const e of events) {
      if (e.type.startsWith("review.") && e.type !== "review.requested") {
        resolved.add(reviewKey(e));
      }
    }
    const seen = new Set<string>();
    const out: IJEvent[] = [];
    for (const e of events) {
      if (e.type !== "review.requested") continue;
      const key = reviewKey(e);
      if (resolved.has(key) || seen.has(key)) continue;
      seen.add(key);
      out.push(e);
    }
    return out;
  }, [events]);

  // Informational activity (inbound comm / schedule fires / finished
  // computer-use runs): shown in the dropdown + pinged to the desktop, but NOT
  // counted as pending — nothing here waits on the user, so it must not
  // inflate `count`. (v1.351.0: an `attention` row — unattended work that
  // failed or fell short — is added to the BADGE and the tab title as
  // `unseen` until the bell is opened; `count` and its "N pending" ping are
  // unchanged.) Dedupe by event id (the events buffer is already
  // newest-first).
  // v1.351.0: every mapped live row (newest first) — the desktop ping reads
  // the newest of THESE — and the 6 the list shows, failures kept in sight.
  const allActivity = useMemo(() => {
    const out: ActivityItem[] = [];
    const seen = new Set<string>();
    for (const e of events) {
      const item = toActivity(e);
      if (!item || seen.has(item.id)) continue;
      seen.add(item.id);
      out.push(item);
    }
    // v1.360.0 (lane 10A): a failed workflow is ONE row (its step's row
    // folds into it).
    return oneRowPerWorkflow(out);
  }, [events]);
  const activity = useMemo(() => pickShown(allActivity), [allActivity]);

  // v1.351.0 (G04): WHAT HAPPENED WHILE THE WINDOW WAS CLOSED. Closing to the
  // tray destroys this renderer and the live socket replays nothing, so on
  // first mount the bell reads the persisted events it maps, newer than the
  // last time it was opened (lib/bellAway), through the same toActivity.
  // Shown under "While you were away", never pinged (they are not new to the
  // desktop's clock — a reload must not re-fire a backlog). Nothing is set
  // when nothing came back, so an empty read costs no render. `get` is
  // reached through a resolved promise: a test's bare lib/api mock (or an
  // older daemon's 4xx) degrades to no rows, never a crash.
  const daemonEpoch = useDaemonEpoch();
  const awayLoadedRef = useRef(false);
  const awaySeqRef = useRef(0);
  const awayPathRef = useRef<string | null>(null);
  const [away, setAway] = useState<ActivityItem[]>([]);
  useEffect(() => {
    if (awayLoadedRef.current) return;
    let alive = true;
    const seq = ++awaySeqRef.current;
    if (awayPathRef.current === null) {
      awayPathRef.current = awayPath(BELL_ACTIVITY_TYPES, awaySince());
    }
    const path = awayPathRef.current;
    void Promise.resolve()
      .then(() => get<{ entries?: unknown }>(path))
      .then((res) => {
        if (!alive || seq !== awaySeqRef.current) return;
        if (res && typeof res === "object") {
          awayLoadedRef.current = true;
        }
        const rows: ActivityItem[] = [];
        for (const ev of auditEntriesToEvents(res?.entries, BELL_ACTIVITY_TYPES)) {
          const item = toActivity(ev);
          // v1.374.0 review: a Build turn the user WATCHED end is not news
          // after a reload (lib/buildWatching noteWatched) — never "away".
          if (item && !(item.build && wasWatched(item.id))) rows.push(item);
        }
        if (rows.length) setAway(rows);
      })
      .catch(() => {
        /* the bell's memory is a bonus: the live rows still work */
      });
    return () => {
      alive = false;
    };
  }, [daemonEpoch]);
  const awayShown = useMemo(() => {
    const live = new Set(allActivity.map((a) => a.id));
    return pickShown(
      oneRowPerWorkflow(
        away.filter((a) => !live.has(a.id)),
        allActivity,
      ),
    );
  }, [away, allActivity]);

  // v1.351.0 (G03/G04): failures and shortfalls of unattended work count on
  // the badge until the user OPENS the bell. Opening records the moment
  // (`ij.bell.lastSeen`), so the next window's replay starts after it and
  // what was seen is not shown again.
  const [seenAttention, setSeenAttention] = useState<ReadonlySet<string>>(new Set());
  const attentionKey = useMemo(
    () =>
      [...activity, ...awayShown]
        .filter((a) => a.attention)
        .map((a) => a.id)
        .join("\n"),
    [activity, awayShown],
  );
  // v1.360.0 (lane 10A): a failed workflow's row that stands in for a step
  // row the user already saw is seen too — one outcome, counted once.
  // v1.361.0 (lane 11A): only the row of the step that ENDED the run stands
  // in (`standsInFor`) — a retried attempt the user saw is another outcome.
  const absorbedBy = useMemo(() => {
    const m = new Map<string, readonly string[]>();
    for (const a of [...activity, ...awayShown]) if (a.standsInFor?.length) m.set(a.id, a.standsInFor);
    return m;
  }, [activity, awayShown]);
  // 17-b: the night-review rows by id -> their night, and a tick that moves
  // when a chat line under a reply marked a night read (lib/reviewLine).
  const nightOf = useMemo(() => {
    const m = new Map<string, string>();
    for (const a of [...activity, ...awayShown]) if (a.night) m.set(a.id, a.night);
    return m;
  }, [activity, awayShown]);
  const [nightsTick, setNightsTick] = useState(0);
  useEffect(() => {
    const bump = () => setNightsTick((n) => n + 1);
    window.addEventListener(NIGHT_SEEN_EVENT, bump);
    // 03-b: a suggestion's line shown under a chat reply reads its row too.
    window.addEventListener(NOTICE_SEEN_EVENT, bump);
    window.addEventListener("storage", bump);
    return () => {
      window.removeEventListener(NIGHT_SEEN_EVENT, bump);
      window.removeEventListener(NOTICE_SEEN_EVENT, bump);
      window.removeEventListener("storage", bump);
    };
  }, []);
  const unseen = attentionKey
    ? attentionKey
        .split("\n")
        .filter(
          (id) =>
            !seenAttention.has(id) &&
            !(absorbedBy.get(id) ?? []).some((s) => seenAttention.has(s)) &&
            // 17-b: its night's chat line was read ("reading either clears both").
            !(nightsTick >= 0 && nightSeen(nightOf.get(id))),
        ).length
    : 0;
  // 17-b: opening the bell with a night-review row in it reads that row, so
  // the daemon gives no chat line for that night (told once per night here).
  const toldNights = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!open) return;
    for (const night of new Set(nightOf.values())) {
      if (toldNights.current.has(night)) continue;
      toldNights.current.add(night);
      void Promise.resolve()
        .then(() => post("/improvements/night/seen", { night }))
        .catch(() => {
          // An older daemon or a dropped request: told again next time.
          toldNights.current.delete(night);
        });
    }
  }, [open, nightOf]);
  useEffect(() => {
    if (!open) return;
    writeBellLastSeen();
    if (!attentionKey) return;
    setSeenAttention((prev) => {
      let changed = false;
      const next = new Set(prev);
      for (const id of attentionKey.split("\n")) {
        if (!next.has(id)) {
          next.add(id);
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [open, attentionKey]);

  // Use the larger of live-streamed vs polled reviews so neither a fresh reload
  // (no events yet) nor a just-arrived live event under-reports the badge/title.
  const reviewish = Math.max(reviews.length, polledReviews) + pendingApprovals;
  // Parked workflow questions and paused agent asks wait on the user exactly
  // like reviews/approvals.
  const count =
    reviewish +
    waiting.length +
    agentAsks.length +
    chatAsks.length +
    paneAsks.length +
    failingLoops.length +
    interrupted.jobs.length +
    (busyAsk ? 1 : 0);
  // v1.351.0: what the badge and the tab title show — the work waiting on
  // the user PLUS the unattended failures they have not looked at yet. The
  // "N pending" desktop ping below still keys on `count` alone: a failure
  // row pings once, as itself (the activity ping), never twice.
  const badge = count + unseen;
  // v1.226.0: a polled source that FAILED (non-0 status, e.g. a 500) makes the
  // badge under-count — "You're all caught up" would then be a false empty
  // state. Offline (status 0) is the banner's story, not the bell's.
  const pollError =
    [cu.error, diag.error, runsApi.error, agentAsksApi.error, interrupted.error].find(
      (e) => e && e.status !== 0,
    ) ?? null;

  // Desktop notifications + browser tab title are owned here, app-wide.
  const { permission, requestPermission, notify } = useDesktopNotifications();
  const prevCount = useRef(count);
  const askedPermission = useRef(false);
  // v1.361.0 (lane 11A): the asks there were at the last look, so a ping
  // that adds exactly ONE can say which (see `newAskWords`).
  const prevAskIds = useRef<ReadonlySet<string>>(new Set());
  const chatAskTools = useMemo(() => chatToolsById(agentAsksApi.data?.approvals), [agentAsksApi.data]);

  // Reflect pending work in the tab title (so a backgrounded user notices) and
  // ping a desktop notification on each UPWARD transition of the count.
  useEffect(() => {
    const prev = prevCount.current;
    prevCount.current = count;
    const seenAsks = prevAskIds.current;
    prevAskIds.current = askIdsOf(waiting, agentAsks, chatAsks);

    // v1.283.0: a popped-out module titles its window by name (TitleBar
    // leaves the base title on <html data-ij-title>); the count rides in front.
    const base = document.documentElement.dataset.ijTitle || "Iron Jarvis";
    if (badge === 0) {
      document.title = base;
    } else {
      document.title = `(${badge}) ${base}`;
    }

    // v1.360.0 integrate (lane 10A note g): the "N pending" ping is THE desktop
    // notice for an ask on this PC ("This PC" stays quiet for asks), so it is
    // said once per app, by the window that speaks for it — the main window,
    // else (closed to the tray) the one pop-out the desktop app names
    // (v1.361.0, lane 11A); any other pop-out keeps its title count only.
    if (count > prev && !quietHere()) {
      // v1.361.0 (lane 11A): ONE new ask is named after its count, in the
      // bell row's own words — the only desktop notice for it while a window
      // is open, so it says WHAT waits (This PC's toast did, until v1.360.0
      // quieted it). Several at once keep the counts alone.
      const named = newAskWords(
        count - prev,
        { waiting, agentAsks, chatAsks },
        seenAsks,
        chatAskTools,
      );
      const parts: string[] = [];
      if (reviews.length)
        parts.push(`${reviews.length} review${reviews.length === 1 ? "" : "s"} awaiting approval`);
      if (pendingApprovals)
        // v1.353.0 (G54): what it is, in the user's words.
        parts.push(
          pendingApprovals === 1
            ? "A website action is waiting for your OK"
            : `${pendingApprovals} website actions are waiting for your OK`,
        );
      if (waiting.length)
        parts.push(
          `${waiting.length} workflow question${waiting.length === 1 ? "" : "s"} waiting` +
            (named.waiting ? `: ${named.waiting}` : ""),
        );
      if (agentAsks.length)
        parts.push(
          `${agentAsks.length} agent${agentAsks.length === 1 ? "" : "s"} asking permission` +
            (named.agent ? `: ${named.agent}` : ""),
        );
      // v1.369.0 review: a Build session parked on the user lists as a chat
      // row (`surface: "build"`) but is said as the SESSION it is — its row
      // already does; the ping read "1 chat waiting for your OK" for it.
      const plainChats = chatAsks.filter((c) => !c.build && !c.app);
      const buildAsks = chatAsks.filter((c) => c.build);
      // v1.409.0: Build's Code view (the real Claude Code / Codex), by name.
      const appAsks = chatAsks.filter((c) => c.app);
      const newIsBuild = !!named.chat && buildAsks.some((c) => !seenAsks.has(`c:${c.id}`));
      if (plainChats.length)
        parts.push(
          `${plainChats.length} chat${plainChats.length === 1 ? "" : "s"} waiting for your OK` +
            (named.chat && !newIsBuild ? `: ${named.chat}` : ""),
        );
      if (buildAsks.length)
        parts.push(
          `${buildAsks.length} coding session${buildAsks.length === 1 ? "" : "s"} waiting for your OK` +
            (named.chat && newIsBuild ? `: ${named.chat}` : ""),
        );
      for (const a of appAsks) parts.push(chatAskRowWords(a).title);
      // v1.353.0 (G52): each waiting pane by its CLI's name.
      for (const pane of paneAsks) parts.push(paneWaitingTitle(pane));
      // v1.355.0 (G32): the failing tasks in the rows' words (failingLoopsPing).
      if (failingLoopsPing) parts.push(failingLoopsPing);
      if (interrupted.jobs.length)
        parts.push(
          // v1.354.0: the words the bell's own rows and the run page say.
          `${interrupted.jobs.length} task${interrupted.jobs.length === 1 ? "" : "s"} stopped when Iron Jarvis restarted`,
        );
      if (busyAsk) parts.push(`${busyAsk.running} background runs going at once`);
      const body = parts.join(" · ") || "Something needs your attention.";
      notify(`Iron Jarvis: ${count} pending`, body, () => setOpen(true));
    }
  }, [
    count,
    badge,
    reviews.length,
    pendingApprovals,
    waiting,
    agentAsks,
    chatAsks,
    chatAskTools,
    paneAsks,
    failingLoopsPing,
    interrupted.jobs.length,
    busyAsk,
    notify,
  ]);

  // Ping a desktop notification when a NEW activity event arrives. The event
  // buffer starts empty on load and /events only streams (never replays
  // history), so a page reload can't re-fire a backlog of old notifications.
  // (v1.351.0: the replayed "While you were away" rows are a separate list
  // and never ping; the newest LIVE row is read before the 6-row cut.)
  //
  // v1.360.0 (lane 10A, G03): this ping is the ONE desktop notice for a run's
  // outcome while a window is open — the daemon keeps "This PC" quiet for
  // exactly these rows (comm/notifier.bell_pings), and the desktop app says
  // the same rows itself while it sits in the tray. A failed workflow's row
  // that stands in for the row of the step that ENDED it, already pinged, is
  // not pinged again (v1.361.0: only THAT step's row — `standsInFor`).
  // A popped-out module's window holds its own bell (and its own events
  // socket): ONE window speaks for the app, so one outcome is never pinged
  // once per window — the main window while it is open, else (v1.361.0,
  // lane 11A) the one pop-out the desktop app names, whose tray watcher is
  // then quiet. A quiet window still RECORDS the row as pinged (the speaking
  // window pinged it), so if it becomes the one that speaks it never says a
  // workflow whose step was already said.
  const prevActivityId = useRef<string | null>(null);
  const pingedRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    const latest = allActivity[0];
    if (!latest || prevActivityId.current === latest.id) return;
    prevActivityId.current = latest.id;
    if (latest.quiet) return; // v1.305.0: a dropdown row, never a desktop ping
    if (latest.standsInFor?.some((id) => pingedRef.current.has(id))) return;
    pingedRef.current.add(latest.id);
    if (pingedRef.current.size > 200) pingedRef.current = new Set([...pingedRef.current].slice(-100));
    // v1.374.0 (IJ harness part 2, Phase 3): a Build turn that ended while
    // the user was LOOKING at that session (shown, in front, focused — in this
    // window or another of the app's, lib/buildWatching) says nothing: they
    // saw it end. Its row is kept, but seen (never counted on the badge).
    if (latest.build && lookingAt(latest.build)) {
      setSeenAttention((prev) => (prev.has(latest.id) ? prev : new Set(prev).add(latest.id)));
      noteWatched(latest.id); // ...and stays seen after a reload (review)
      return;
    }
    // Wave F review: a remote's line that came home to the chat in front of
    // the user here (shown, the window visible and focused) is seen as it
    // lands — never a desktop ping over the line they are reading.
    if (
      latest.chat &&
      threadShownHere(latest.chat) &&
      typeof document !== "undefined" &&
      document.visibilityState === "visible" &&
      document.hasFocus()
    ) {
      setSeenAttention((prev) => (prev.has(latest.id) ? prev : new Set(prev).add(latest.id)));
      noteWatched(latest.id);
      return;
    }
    if (quietHere()) return;
    notify(latest.title, latest.body || "Open the dashboard for details.", () =>
      setOpen(true),
    );
  }, [allActivity, notify]);

  // Lazily request notification permission the first time the user opens the
  // bell — a real user gesture, so the browser actually shows the prompt.
  const toggleOpen = () => {
    setOpen((o) => !o);
    if (!askedPermission.current && permission === "default") {
      askedPermission.current = true;
      void requestPermission();
    }
  };

  // Close the dropdown on an outside click or Escape (returning focus to the trigger).
  useEffect(() => {
    if (!open) return;
    function onClick(ev: MouseEvent) {
      if (ref.current && !ref.current.contains(ev.target as Node)) setOpen(false);
    }
    function onKey(ev: KeyboardEvent) {
      if (ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === "Escape") {
        if (hasOpenModal()) return;
        setOpen(false);
        triggerRef.current?.focus({ preventScroll: true });
      }
    }
    document.addEventListener("mousedown", onClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        ref={triggerRef}
        type="button"
        onClick={toggleOpen}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={open ? "bell-panel-dialog" : undefined}
        aria-label={badge ? `${badge} notifications` : "Notifications"}
        // v1.313.0: the bar's one control height (TitleBar's BAR_CONTROL_H) —
        // 36px tap target on a phone, 32px with a pointer, same radius.
        className={`relative grid h-9 w-9 shrink-0 place-items-center rounded-lg border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 sm:h-8 sm:w-8 ${
          open
            ? "border-accent/40 bg-accent/[0.1] text-accent-soft"
            : "border-white/10 bg-white/[0.02] text-zinc-400 hover:border-white/20 hover:text-zinc-100"
        }`}
      >
        <Bell size={17} strokeWidth={2} />
        {badge > 0 && (
          <span className="absolute -right-1 -top-1 grid h-4 min-w-[1rem] place-items-center rounded-full bg-accent px-1 text-[10px] font-bold text-ink-950 shadow-glow-sm">
            {badge > 99 ? "99+" : badge}
          </span>
        )}
      </button>

      {open && (
        <div
          id="bell-panel-dialog"
          role="dialog"
          aria-label="Notifications"
          data-testid="bell-dropdown"
          className="absolute right-0 z-50 mt-2 w-[min(20rem,calc(100vw-1rem))] max-w-[calc(100vw-1rem)] origin-top-right sm:w-80"
          // v1.369.0 review: a row that opens a Build session, pressed while
          // Build is already open, tells Build which session (the same-page
          // navigation alone changes only the address — lib/buildLinks).
          onClickCapture={(e) => {
            const a = (e.target as HTMLElement | null)?.closest?.("a");
            if (!a) return;
            const href = a.getAttribute("href");
            // v1.406.0 review: any other link to the chat page's views (a
            // waiting chat's `/chat?thread=`, the Code view with no session
            // named) pressed while that page is open switches its view —
            // behind Code, a chat row changed only the address.
            if (announceBuildCodeLink(href)) return;
            // A terminal's row (`/terminals?focus=<id>`) pressed while Build
            // shows its Code view: Build switches to Terminal on it.
            if (announceBuildTerminalLink(href)) return;
            if (!announceBuildSessionLink(href)) announceChatViewLink(href);
            // v1.477.1: a row naming a saved chat, pressed from inside Chat,
            // opens that chat (the page read `?thread=` only at mount).
            announceChatThreadLink(href);
          }}
        >
          {/* Next leaps 11-c (seen in a real browser at 390 px and 1280 px):
              the title bar's own backdrop blur is the backdrop root of
              everything inside it, so this panel's glass could not blur the
              page under it and the chat page showed through, sharp, at half
              strength. The panel is the card surface's own colour, solid
              (each theme's --ink-850). e2e/phone-door.spec.ts pins it. */}
          <div
            data-testid="bell-panel"
            className="card-surface overflow-hidden"
            style={{ backgroundColor: "rgb(var(--ink-850))" }}
          >
            <header className="flex items-center justify-between border-b hairline px-4 py-2.5">
              <span className="flex items-center gap-2 text-[13px] font-semibold text-zinc-200">
                <Bell size={14} className="text-accent-soft/80" />
                Notifications
              </span>
              {count > 0 && (
                <span className="rounded-full border border-accent/30 bg-accent/[0.1] px-2 py-0.5 text-[10px] font-medium text-accent-soft">
                  {count} pending
                </span>
              )}
            </header>

            {/* v1.352.0 re-review (G24, screen readers): what an answer given
                here did, ANNOUNCED. A live region has to be in the page BEFORE
                its words change; the answered row mounts with its words already
                in it, which many screen readers never read. This one is mounted
                with the dropdown and filled when an answer lands. */}
            {cardGone && (
              <p data-testid="bell-card-gone" className="border-b hairline px-4 py-2.5 text-[12px] text-zinc-400">
                {CARD_GONE}
              </p>
            )}
            <p role="status" data-testid="bell-answered-live" className="sr-only">
              {answeredRows.length > 0
                ? answeredRows[answeredRows.length - 1].outcome === "denied"
                  ? answeredLine("denied")
                  : `${answeredLine("approved")}.`
                : ""}
            </p>

            <div className="max-h-[22rem] overflow-y-auto">
              {count === 0 &&
              activity.length === 0 &&
              awayShown.length === 0 &&
              conflicts.length === 0 &&
              answeredRows.length === 0 ? (
                <div className="flex flex-col items-center gap-2 px-4 py-8 text-center">
                  <Inbox size={22} className="text-zinc-600" />
                  {pollError ? (
                    <div role="alert" className="text-sm text-tone-danger">
                      Could not load pending work: {pollError.message}
                    </div>
                  ) : (
                    <div className="text-sm text-zinc-500">You&apos;re all caught up.</div>
                  )}
                  <div className="max-w-[15rem] text-[11px] text-zinc-600">
                    Reviews, approvals, and workflow questions that need you will
                    show up here.
                  </div>
                </div>
              ) : (
                <ul className="divide-y divide-white/[0.04]">
                  {/* Paused agent asks first — the pause window is bounded, so
                      these degrade into a silent deny if left waiting. Section
                      absent entirely when none pend (honest empty behavior). */}
                  {/* v1.352.0 (G24): what an answer given here did, for a
                      few seconds, where its row was. */}
                  {answeredRows.map(({ ask, outcome }) => (
                    <AgentAnsweredRow key={`answered:${ask.id}`} ask={ask} outcome={outcome} />
                  ))}
                  {agentAsks.map((ask) => (
                    <AgentApprovalRow
                      key={ask.id}
                      ask={ask}
                      onGone={handleAgentAskGone}
                      onAnswered={handleAgentAskAnswered}
                      linked={!!cardAsk && ask.id === cardAsk}
                    />
                  ))}

                  {/* v1.351.0 (G03): a chat parked on its own card while
                      nobody looks — answered in the chat, so a link. */}
                  {chatAsks.map((ask) => (
                    <ChatWaitingRow key={ask.id} ask={ask} onOpen={() => setOpen(false)} />
                  ))}

                  {/* v1.353.0 (G52): a Build pane whose CLI waits on the
                      user — answered in the pane, so a link to it. */}
                  {paneAsks.map((pane) => (
                    <PaneWaitingRow key={`pane-${pane.id}`} pane={pane} onOpen={() => setOpen(false)} />
                  ))}

                  {/* v1.249.0 (R-02): jobs a restart cut off, with the Continue
                      the user had to go hunting for before. */}
                  {interrupted.jobs.map((job) => (
                    <InterruptedJobRow key={job.id} job={job} onGone={interrupted.forget} />
                  ))}

                  {/* v1.333.0: many background runs at once, no cap set:
                      the ask whether to start a queue. */}
                  {busyAsk && <BusyRunsRow ask={busyAsk} onGone={handleBusyGone} />}

                  {pendingApprovals > 0 && (
                    <li>
                      <Link
                        href="/computeruse"
                        onClick={() => setOpen(false)}
                        className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]"
                      >
                        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
                          <MonitorCog size={15} />
                        </span>
                        {/* v1.353.0 (G54): a queued website action, in
                            words. Approving it does not resume the step:
                            the agent's next identical call runs once. */}
                        <span className="min-w-0 flex-1">
                          <span
                            data-testid="bell-website-action"
                            className="block text-sm font-medium text-zinc-100"
                          >
                            {pendingApprovals === 1
                              ? "A website action is waiting for your OK"
                              : `${pendingApprovals} website actions are waiting for your OK`}
                          </span>
                          <span className="block text-[11px] text-zinc-500">
                            Approve it, then ask the agent to do that step again.
                          </span>
                        </span>
                        <ArrowRight size={13} className="shrink-0 text-zinc-600" />
                      </Link>
                    </li>
                  )}

                  {waiting.map((ask) => (
                    <WaitingRunRow
                      key={ask.key}
                      ask={ask}
                      onAnswered={handleAnswered}
                      onConflict={handleConflict}
                    />
                  ))}

                  {/* 409 notes: the ask was answered from another surface while
                      this dropdown held it — say so instead of vanishing. */}
                  {conflicts.map((c) => (
                    <li
                      key={`conflict-${c.key}`}
                      data-testid="bell-waiting-conflict"
                      className="px-4 py-2.5"
                    >
                      <p className="text-[11px] leading-snug text-tone-warn/90">
                        Couldn&apos;t answer &ldquo;{c.workflow}&rdquo;: {c.message}
                      </p>
                    </li>
                  ))}

                  {/* v1.229.0: background loops failing for 5+ min, one row
                      per loop. v1.355.0 (G32): named in the user's words
                      ("Slack messages aren't arriving"), how long, what keeps
                      working, and the row opens the page its fix lives on
                      (lib/loopWords; it used to open the chat home). The
                      engine name and the last error stay on the hover. */}
                  {failingLoops.map((l) => {
                    const w = loopWords(l.name);
                    return (
                      <li key={`loop-${l.name}`} data-testid="bell-loop-failing" data-loop={l.name}>
                        <Link
                          href={w.href}
                          title={`${l.name}: ${l.error}`}
                          onClick={() => {
                            setOpen(false);
                            if (w.href === STATUS_HREF)
                              window.dispatchEvent(new CustomEvent(EVERYTHING_TAB_EVENT, { detail: "status" }));
                          }}
                          className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]"
                        >
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-tone-warn/25 bg-tone-warn/[0.08] text-tone-warn">
                            <ShieldAlert size={15} />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block text-sm font-medium text-zinc-100">{w.problem}</span>
                            <span className="block truncate text-[11px] text-zinc-500">
                              For {l.minutes} min{w.still ? ` · ${w.still}` : ""}
                            </span>
                          </span>
                          <ArrowRight size={13} className="shrink-0 text-zinc-600" />
                        </Link>
                      </li>
                    );
                  })}

                  {reviews.map((e) => {
                    const summary =
                      (e.payload?.summary as string | undefined) ||
                      (e.payload?.risk ? `risk: ${String(e.payload.risk)}` : "") ||
                      "Changes are ready for your review.";
                    return (
                      <li key={e.id}>
                        <Link
                          href="/kanban"
                          onClick={() => setOpen(false)}
                          className="flex items-center gap-3 px-4 py-3 transition-colors hover:bg-white/[0.04]"
                        >
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-accent/25 bg-accent/[0.08] text-accent-soft">
                            <GitBranch size={15} />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block text-sm font-medium text-zinc-100">
                              Review requested
                            </span>
                            <span className="block truncate text-[11px] text-zinc-500">
                              {summary}
                            </span>
                            {/* v1.359.0 (lane 9B): the run's id is the
                                hover, never the visible words. */}
                            <span
                              data-testid="bell-review-when"
                              title={e.session_id ? runLinkTitle("", e.session_id) : undefined}
                              className="mt-0.5 block font-mono text-[10px] text-zinc-600"
                            >
                              {clockTime(e.ts)}
                            </span>
                          </span>
                          <ArrowRight size={13} className="shrink-0 text-zinc-600" />
                        </Link>
                      </li>
                    );
                  })}

                  {/* Informational activity — same row pattern, neutral chrome,
                      never counted as pending (an unattended failure counts
                      on the badge only until the bell is opened, v1.351.0). */}
                  {activity.length > 0 && (
                    <li className="bg-white/[0.02] px-4 py-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-600">
                      Recent activity
                    </li>
                  )}
                  {activity.map((n) => (
                    <ActivityRow
                      key={n.id}
                      item={n}
                      onOpen={() => setOpen(false)}
                      read={nightsTick >= 0 && noticeSeen(n.proposal)}
                    />
                  ))}

                  {/* v1.351.0 (G04): what finished, failed or fell short
                      while no window was open — read once from the event
                      log, same rows, under its own quiet heading. */}
                  {awayShown.length > 0 && (
                    <li
                      data-testid="bell-away-heading"
                      className="bg-white/[0.02] px-4 py-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-600"
                    >
                      While you were away
                    </li>
                  )}
                  {awayShown.map((n) => (
                    <ActivityRow
                      key={`away-${n.id}`}
                      item={n}
                      testId="bell-away-row"
                      onOpen={() => setOpen(false)}
                      read={nightsTick >= 0 && noticeSeen(n.proposal)}
                    />
                  ))}
                </ul>
              )}
            </div>

            {count > 0 && (
              <footer className="border-t hairline px-4 py-2">
                {/* Point at the surface that actually holds the pending work:
                    only-parked-workflows pending → the Workflows page; only
                    paused agent asks → the Agents page (they came from a job). */}
                {/* v1.351.0: only waiting CHATS pending → the (first) chat,
                    never the Agents page that cannot answer them. */}
                <Link
                  href={
                    reviewish > 0
                      ? "/kanban"
                      : waiting.length > 0
                        ? "/workflows"
                        : agentAsks.length === 0 && chatAsks.length > 0
                          ? chatAskHref(chatAsks[0])
                          : agentAsks.length === 0 && paneAsks.length > 0
                            ? paneWaitingHref(paneAsks[0])
                            : "/agents"
                  }
                  onClick={() => setOpen(false)}
                  className="flex items-center justify-center gap-1.5 text-[11px] font-medium text-accent-soft transition-colors hover:text-accent"
                >
                  {reviewish > 0
                    ? "Open the review board"
                    : waiting.length > 0
                      ? "Open the Workflows page"
                      : agentAsks.length === 0 && chatAsks.length > 0
                        ? chatAsks[0].app
                          ? chatAskRowWords(chatAsks[0]).open
                          : chatAsks[0].build
                            ? "Open the session"
                            : "Open the chat"
                        : agentAsks.length === 0 && paneAsks.length > 0
                          ? "Open Build"
                          : "Open the Agents page"}{" "}
                  <ArrowRight size={12} />
                </Link>
              </footer>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
