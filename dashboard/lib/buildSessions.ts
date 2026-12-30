/**
 * Build's IJ harness SESSIONS (v1.369.0, plan Phase 6) — the screen's reading
 * of the Phase 4 backend (`/build/sessions…`, daemon routes/build.py).
 *
 * An IJ harness session IS a chat thread with `surface = "build"`; the DAEMON
 * writes its transcript (the question when a turn starts, the reply when it
 * ends), so the screen never saves a session's messages — it re-reads the
 * session when a turn ends and adopts the lines the daemon wrote
 * (`PUT /chat/threads/{id}` answers 409 for a session).
 *
 * Every decoder WHITELISTS: a field the daemon did not promise, or one of the
 * wrong type, dies here. Kept OUTSIDE lib/api.ts (~71 test files mock it
 * wholesale) and lib/useChatStream.ts (~50 mock it with a fixed export list).
 */

import { ApiError, get, patch, post, del } from "@/lib/api";
import { BUILD_SESSION_PREFIX } from "@/lib/buildLinks";
import type { PlanStepState, PlanView } from "@/lib/planChecklist";
import type { PaneMessage } from "@/components/terminal/paneWork";
import { decodeQueuedItem, type QueuedItem } from "@/lib/buildComposer";
import { clearComments } from "@/lib/codeComments";
import { decodeSessionGit, type SessionGit } from "@/lib/buildGit";
import { decodeBranchedFrom, type BranchedFrom } from "@/lib/buildNext";
import type { FinishRecord, FinishReview } from "@/lib/stepWords";
import { decodeSessionTeam, decodeTeamNames, type SessionTeam, type TeamNames } from "@/lib/sessionTeam";
import { localOnlyHeldTitle } from "@/lib/localOnly";
import { olderCount } from "@/lib/olderMessages";
import { decodeSessionSealed, type SessionSealed } from "@/lib/sealedRoom";
import { buildCodeHref } from "@/lib/buildAppLinks";
import { apiBase } from "@/lib/phoneDoor";
import { safeExternalUrl } from "@/lib/safeExternalUrl";

// Where a Build session opens lives in the import-free lib/buildLinks (the
// bell and the Activity rows read it); re-exported here for the screen.
export {
  BUILD_SESSION_PREFIX,
  buildSessionHref,
  buildThreadOf,
  isBuildSessionId,
  sessionLinkFor,
} from "@/lib/buildLinks";

// ----------------------------------------------------------------- the list

export interface BuildSessionRow {
  id: string;
  title: string;
  updatedAt: string | null;
  running: boolean;
  waiting: boolean;
  archived: boolean;
  /** v1.375.0: the session's own git branch ("" = it works in its folder). */
  branch: string;
  /** 29-b: the "Sealed" mark (its sealed room is on). */
  sealed?: boolean;
}

export interface BuildFolder {
  path: string;
  name: string;
  isProject: boolean;
  projectId: string | null;
  sessions: BuildSessionRow[];
  /** v1.379.0: the one group of sessions started with NO folder (its path is
   *  ""; each works in its own folder under the chat files folder). */
  noFolder?: boolean;
}

/** v1.379.0: the words New session and a session with no folder say about
 *  where such a session keeps its files. */
export const NO_FOLDER_NAME = "No folder";
export function noFolderLine(workRoot: string): string {
  return workRoot
    ? `No folder: the session keeps its files in a new folder in ${workRoot}, made with your first message.`
    : "No folder: the session keeps its files in a new folder of its own, made with your first message.";
}

/** The empty conversation of a session with no folder. */
export function noFolderEmptyWords(workRoot: string): string {
  return workRoot
    ? `Ask for anything. Its files go in a new folder in ${workRoot}, made with your first message.`
    : "Ask for anything. Its files go in a new folder of its own, made with your first message.";
}

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, max = 2000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function decodeRow(raw: unknown): BuildSessionRow | null {
  const r = rec(raw);
  const id = str(r?.id, 120).trim();
  if (!r || !id) return null;
  return {
    id,
    title: str(r.title, 400).trim() || "New session",
    updatedAt: typeof r.updated_at === "string" ? r.updated_at : null,
    running: r.running === true,
    waiting: r.waiting === true,
    archived: r.archived === true,
    branch: str(r.branch, 300),
    ...(r.sealed === true ? { sealed: true } : {}),
  };
}

/** GET /build/sessions → the folders, in the daemon's order (newest first). */
export function decodeFolders(raw: unknown): BuildFolder[] {
  const list = rec(raw)?.folders;
  if (!Array.isArray(list)) return [];
  const out: BuildFolder[] = [];
  for (const f of list) {
    const r = rec(f);
    const path = str(r?.path, 1000);
    const noFolder = r?.no_folder === true;
    if (!r || (!path && !noFolder)) continue;
    const sessions = (Array.isArray(r.sessions) ? r.sessions : [])
      .map(decodeRow)
      .filter((x): x is BuildSessionRow => x !== null);
    out.push({
      path: noFolder ? "" : path,
      name: noFolder ? NO_FOLDER_NAME : str(r.name, 200).trim() || path,
      isProject: !noFolder && r.is_project === true,
      projectId: !noFolder && typeof r.project_id === "string" && r.project_id ? r.project_id : null,
      sessions,
      ...(noFolder ? { noFolder: true } : {}),
    });
  }
  return out;
}

/** GET /build/sessions → where a session with no folder keeps its files
 *  (v1.379.0; "" from an older Iron Jarvis). */
export function decodeWorkRoot(raw: unknown): string {
  return str(rec(raw)?.work_root, 1000);
}

// ------------------------------------------------------------- one session

export type BuildMode = "act" | "plan";

export interface BuildPlanStep {
  step: string;
  status: "pending" | "in_progress" | "completed";
}

export interface BuildPlan {
  text: string;
  steps: BuildPlanStep[];
  approvedAt: string | null;
}

export interface BuildSetup {
  provider: string;
  model: string;
  reasoning: string;
  approvalMode: string;
  localOnly: boolean;
  /** v1.449.0: the apps holding the session Local only (the daemon's
   *  `local_only_holds`, egress.HOLDS_KEY): a held session's refusal offers
   *  no "Send once" (the chat page's rule). Empty when nothing holds it. */
  localOnlyHolds: string[];
  grantedTools: string[];
  /** Phase 5: the account the session runs on ("" = none), and its name. */
  account: string;
  accountName: string;
  /** v1.392.0 (decision 8): the session's optional cap on a reply (raw;
   *  lib/buildLongJobs decodeSessionCap) — null = none, the default. */
  cap: unknown;
  /** v1.403.0: the session's team by its members' names (the setup key
   *  `team`; lib/sessionTeam) — null = it works alone. */
  team?: TeamNames | null;
}

/** A waiting message (Ctrl+Enter): its words and, since v1.373.0, its own
 *  skill and files (lib/buildComposer decodes them). */
export type { QueuedItem } from "@/lib/buildComposer";

export interface BuildSessionView extends BuildSessionRow {
  folder: string;
  folderName: string;
  isProject: boolean;
  projectId: string | null;
  mode: BuildMode;
  plan: BuildPlan | null;
  setup: BuildSetup;
  messages: BuildMessage[];
  sessionId: string;
  queued: QueuedItem[];
  /** The running turn's id ("" = none) — rejoin with GET /chat/turns/{id}/stream. */
  turnId: string;
  /** Phase 5 (lib/buildAccounts decodes these): the session's account (a
   *  row, or {id, name, status}), its vendor ("" = a local model or an API
   *  key — no account), the limit card it is parked on (kept across a
   *  reload) and the armed "Resume when ready" wait. Raw. */
  account: unknown;
  accountVendor: string;
  accountLimit: unknown;
  accountWait: unknown;
  /** The daemon keeps accounts on the view (Phase 5): its limit card and
   *  wait are then the truth (null = none), not "an older Iron Jarvis". */
  knowsAccounts: boolean;
  /** v1.374.0: the summary standing in for the older turns (Compact) — raw,
   *  lib/buildContext decodeCompaction; null = none. */
  compaction: unknown;
  /** v1.375.0: the session's own git branch (lib/buildGit); null = it works
   *  in its folder directly. */
  git: SessionGit | null;
  /** v1.377.0 (Phase 6): Compact is writing this session's summary right now
   *  (a return mid-Compact says "Summarizing earlier turns…"). */
  compacting: boolean;
  /** v1.402.0: an approved plan's act turn is due or starting (the daemon
   *  starts it by itself when the plan turn ends) — keep reading until it
   *  runs, then follow it. */
  planRun: boolean;
  /** v1.377.0: the session and message this one was branched from. */
  branchedFrom: BranchedFrom | null;
  /** v1.379.0: started with NO folder — it works in its own folder
   *  (`workFolder`, "" until its first message makes it) under `workRoot`. */
  noFolder: boolean;
  workFolder: string;
  workRoot: string;
  /** v1.403.0: the session's TEAM (lib/sessionTeam) — the lead, the workers
   *  and the reviewer with each member's state; null = it works alone. */
  team: SessionTeam | null;
  /** v1.805.0 (Native Swarm): true when this session has a live or recorded
   *  Swarm turn. Optional for backward compatibility with older views/fixtures. */
  hasSwarm?: boolean;
  /** v1.544.0: this Iron Jarvis takes comments on changed code with a
   *  message (`takes_comments`). An older one says nothing: the screen then
   *  offers no Comment and no chips (a comment is never silently dropped). */
  takesComments: boolean;
  /** 48-b: how many lines the session keeps beyond its live `messages`
   *  (where `messages[0]` sits), read with them; the Code view scrolls back
   *  to them (lib/olderMessages). null = not said (an older Iron Jarvis, or
   *  the session went while it was read): the count the view holds stays. */
  older: number | null;
  /** 29-b: the session's sealed room (lib/sealedRoom); null = not sealed. */
  sealedRoom: SessionSealed | null;
  /** Next leaps 23-c (review 1): this is the HIDDEN session a Build › Code
   *  session's council runs on — that Build › Code session's id ("" for
   *  every ordinary session). The page opens that session instead
   *  (`councilHostHref`). */
  councilOf: string;
}

/** Next leaps 23-c (review 1): where a council HOST opens — the Build › Code
 *  session whose council it holds (its card is in that conversation) — or
 *  null for every ordinary session. A link that reaches a host anyway (an
 *  old notice, a typed address) never shows its own message box. */
export const COUNCIL_HOST_MOVED =
  "This session holds the council of a Build › Code session. Opening that session, where its card is.";

export function councilHostHref(v: Pick<BuildSessionView, "councilOf"> | null | undefined): string | null {
  const of = (v?.councilOf ?? "").trim();
  return of ? buildCodeHref(of) : null;
}

/** A transcript line: the chat page's own message shape (the daemon keeps
 *  only the keys of `harness/sessions.LINE_KEYS`), plus `turnId` / `steer` /
 *  `error`, which a session's lines carry. */
export type BuildMessage = PaneMessage & {
  turnId?: string;
  steer?: boolean;
  error?: string;
  truncated?: boolean;
  folderRules?: string[];
  /** Next leaps 15-c: what the reply was given from memory (the chat lane's
   *  `used`, raw; decoded by lib/memoryUsed) and how many more it names. */
  used?: unknown;
  usedMore?: unknown;
  /** Phase 5: the daemon's own "carry on" question (Resume when ready,
   *  Choose account) — not shown, like the chat's hidden Continue turn. */
  continuation?: boolean;
  /** Phase 5: the account-limit card the reply ended on (raw). */
  accountLimit?: unknown;
  /** v1.372.0: the helper agents the reply's turn started (raw; read by
   *  lib/buildHelpers decodeSavedHelpers). */
  helpers?: unknown;
  /** v1.373.0: on a question, the files picked with "@" in the session's
   *  folder, and the skill picked with "/" (what rode it beside the words). */
  filePaths?: string[];
  skill?: string;
  /** v1.544.0: on a question, the comments on changed code that rode it
   *  (raw; lib/codeComments decodeComments). */
  comments?: unknown;
  /** 26-a (R2.16): Iron Jarvis's line about review comments that arrived on
   *  the session's pull request (raw; lib/prComments decodePrCommentsLine). */
  prComments?: unknown;
  /** 25-b (R4.11): Iron Jarvis's line while it settled a clash of this
   *  session's branch (raw; its words are the content). */
  settle?: unknown;
  /** v1.379.0: the question was one of Claude Code's own commands. */
  command?: string;
  /** v1.374.0: on a reply, how full the conversation was for the model that
   *  turn (raw; lib/buildContext decodeTurnContext), and the turn's own task
   *  list as it last stood (raw, the checklist's saved form; replyPlan). */
  context?: unknown;
  plan?: unknown;
  /** v1.378.0: on a failed reply, what the error WAS — "refusal" when the
   *  provider's safety check declined the conversation (the screen offers
   *  Rewind, never Retry). Harness gaps (fix 2): "sign_in" / "key" — the
   *  press that fixes it (the chat's `fix_kind`). */
  errorKind?: string;
  /** Harness gaps (fix 2): the failure's headline alone ("Claude Code isn't
   *  signed in") — the line reads just it beside a press. */
  errorTitle?: string;
  /** Harness gaps (fix 2): the server's own words (masked by the daemon),
   *  folded under Details. */
  errorDetail?: string;
  /** Harness gaps (fix 2): the provider a Sign in / key press is about
   *  ("claude-cli"). */
  errorProvider?: string;
  /** v1.384.0: the reply met its STEP LIMIT (raw; `decodeStepLimit`) — the
   *  screen says so and offers "Keep going". */
  stepLimit?: unknown;
  /** R2.15 (27-a): a reply that changed a screen file — its before and after
   *  pictures, or only the mark for Show me (raw; lib/replyPictures
   *  decodePictures). */
  evidence?: unknown;
  /** Part 3, Phase 2: what the reply's FINISH CHECK did (raw;
   *  `decodeFinish`) — the work line's "Checked: …". Absent on a reply that
   *  changed no file, and on every line an older daemon wrote. */
  finish?: unknown;
  /** v1.390.0 (the Timeline): each billed model call of the reply — start,
   *  length, provider, model, usage (raw; lib/buildTimeline). Absent on
   *  every line written before the Timeline. */
  calls?: unknown;
  /** v1.391.0: the turn id of the reply a restart cut off, on the hidden
   *  question that carried it on and on the reply that did (lib/buildResume). */
  resumedFrom?: string;
  /** v1.422.0 (Wave 2 "Never lose work", B1): a reply that ENDED ON AN ERROR
   *  kept its rounds — the screen offers "Continue from where it stopped"
   *  first (lib/buildRetry `continueOffered`), Retry second. */
  canContinue?: boolean;
  /** v1.422.0 (B1): on the hidden question of that continue and on the reply
   *  that carried it on — the failed reply's turn id (lib/buildResume). */
  continuedFrom?: string;
  /** v1.392.0: the summary the reply wrote of its own older rounds to fit
   *  the model (raw; lib/buildLongJobs decodeSummarized). */
  summarized?: unknown;
  /** v1.392.0: the session's cap the reply met (raw; decodeCapMet) — the
   *  screen says so and offers "Keep going". */
  capMet?: unknown;
  /** v1.393.0: the reply carried on with ANOTHER account of the same group
   *  (raw; lib/buildAccounts decodeAccountMove) — on the hidden question and
   *  on the reply. */
  accountMove?: unknown;
  /** Next leaps 46-b: on the question of a turn the look ahead spoke about —
   *  which account it starts on, and why (raw; lib/buildAccounts
   *  decodeForecastLine). */
  forecast?: unknown;
  /** v1.397.0: the ATTEMPTS card of a "try this on several models" reply
   *  (raw; lib/buildAttempts decodeAttemptsCard). */
  attempts?: unknown;
  /** v1.403.0: a team turn's record — who led, worked and reviewed, the
   *  pieces handed out, and every time the lead did a piece itself (raw;
   *  lib/sessionTeam decodeReplyTeam). */
  team?: unknown;
  /** v1.414.0: a repeated correction, offered as a standing preference
   *  (raw; lib/preferences decodeSuggestion) — with its CURRENT answer, read
   *  from the row by the daemon (a coding session's lines are the daemon's). */
  suggestion?: unknown;
  /** v1.499.0: "Is Hartleys a client?" under a reply (raw; lib/clients
   *  decodeClientQuestion) — with its CURRENT answer, read from the record
   *  by the daemon (a coding session's lines are the daemon's). */
  clientQuestion?: unknown;
  /** v1.510.0 (S2): PAGE-ONLY, never read off the daemon. The daemon's own
   *  sentence of what could not be saved on the session (the turn's last
   *  frame's `not_saved`), shown on the reply as a warning line. */
  notSaved?: string;
  /** v1.510.0 (S2): PAGE-ONLY. The reply as the page drew it live, kept
   *  because the session could not save it (`withUnsavedReplies`). */
  keptLive?: boolean;
};

/** Part 3, Phase 2: a reply line's `finish`, whitelisted — the known keys
 *  with the right types, else null (the work line then reads exactly as
 *  before). The daemon's twin is harness/finish.saved_record. */
export function decodeFinish(raw: unknown): FinishRecord | null {
  const r = rec(raw);
  if (!r) return null;
  if (r.off === "folder") {
    // v1.513.0 (second review S3): the folder turned the check off and the
    // reply changed files — "not checked", and nothing else is claimed.
    return { tests: "none", command: "", removed: 0, kept: 0, points: 0, unmet: 0, after: "", off: "folder" };
  }
  const tests = r.tests;
  if (tests !== "passed" && tests !== "failed" && tests !== "none" && tests !== "not_run") return null;
  const count = (v: unknown): number =>
    typeof v === "number" && Number.isInteger(v) && v >= 0 ? Math.min(v, 1_000_000) : 0;
  const after = r.after === "passed" || r.after === "failed" ? r.after : "";
  const out: FinishRecord = {
    tests,
    command: str(r.command, 500),
    removed: count(r.removed),
    kept: count(r.kept),
    points: count(r.points),
    unmet: count(r.unmet),
    after,
  };
  const why = str(r.why, 200).trim();
  if (tests === "not_run" && why) out.why = why;
  // v1.493.0: the check-again loop, whitelisted (a known ending, small whole
  // numbers); anything else is dropped and the line reads as before.
  const a = rec(r.again);
  if (a) {
    const ended = a.ended;
    const rounds = a.rounds;
    if (
      typeof rounds === "number" && Number.isInteger(rounds) && rounds >= 0 && rounds <= 5
      && (ended === "" || ended === "done" || ended === "blocked" || ended === "unchecked"
        || ended === "limit" || ended === "stuck" || ended === "steps" || ended === "outside")
    ) {
      out.again = { rounds, ended, open: Math.min(count(a.open), 1000) };
    }
  }
  const review = decodeFinishReview(r.review);
  if (review) {
    // v1.403.0: a team's reviewer checks at most TWICE a reply (once more
    // after the workers fixed what it found). The count rides the review
    // (`review.rounds`); a record that keeps it beside (`rounds`) reads too.
    if (review.rounds === undefined) {
      const rounds = reviewRounds(r.rounds);
      if (rounds) review.rounds = rounds;
    }
    out.review = review;
  }
  return out;
}

/** v1.403.0: how many times the reviewer checked: 1 or 2, else nothing. */
function reviewRounds(v: unknown): 1 | 2 | null {
  return v === 1 || v === 2 ? v : null;
}

/** v1.401.0: a finish record's `review`, whitelisted — a known state, the
 *  member's and the model's words capped, a known verdict (else ""), `why`
 *  only for a review that did not finish; else null (dropped). The daemon's
 *  twin is harness/finish.saved_review. */
export function decodeFinishReview(raw: unknown): FinishReview | null {
  const r = rec(raw);
  if (!r) return null;
  const state = r.state;
  if (
    state !== "done" && state !== "failed" && state !== "not_run" && state !== "stopped"
    && state !== "not_counted" // v1.513.0 (second review D7)
  ) return null;
  const verdict = r.verdict === "approved" || r.verdict === "changes_needed" ? r.verdict : "";
  const out: FinishReview = {
    state,
    member: str(r.member, 80).trim(),
    model: str(r.model, 120).trim(),
    verdict,
  };
  const why = str(r.why, 200).trim();
  if (state !== "done" && why) out.why = why;
  const rounds = reviewRounds(r.rounds);
  if (rounds) out.rounds = rounds;
  return out;
}

/** v1.384.0: a reply's step limit, as the daemon kept it: how many steps,
 *  and whether that was the SAFETY stop of a reply with no limit. */
export interface StepLimit {
  limit: number;
  safety: boolean;
}

export function decodeStepLimit(raw: unknown): StepLimit | null {
  const r = rec(raw);
  if (!r) return null;
  const limit = r.limit;
  if (typeof limit !== "number" || !Number.isInteger(limit) || limit < 1) return null;
  return { limit, safety: r.safety === true };
}

/** What the screen says under a reply that met its step limit. */
export function stepLimitWords(s: StepLimit): string {
  const n = s.limit.toLocaleString("en-US");
  return s.safety
    ? `This reply stopped at the safety limit of ${n} steps.`
    : `This reply stopped at its step limit (${n} steps).`;
}

/** "Keep going": the message it sends — the same as typing it. */
export const KEEP_GOING_TEXT = "continue";

/** The keys a line may carry (the daemon's LINE_KEYS). Anything else dies. */
const LINE_KEYS = [
  "role",
  "content",
  "at",
  "turnId",
  "attachmentNames",
  "attachmentPaths",
  "steer",
  "route",
  "toolsUsed",
  "documents",
  "deniedTools",
  "usage",
  "steps",
  "thinking",
  "truncated",
  "interrupted",
  "error",
  // v1.378.0: what the error WAS ("refusal": a provider's safety check).
  "errorKind",
  // Harness gaps (fix 2): the headline, the masked technical text (Details)
  // and the provider a Sign in / key press is about.
  "errorTitle",
  "errorDetail",
  "errorProvider",
  // Harness gaps (fix 3): the receipt facts the chat keeps on a reply.
  "adapted",
  "remembered",
  "threadRefs",
  "folderRules",
  // Next leaps 15-c: what the reply was given from memory.
  "used",
  "usedMore",
  "approved",
  "refit",
  "doors",
  "trust",
  "trustReason",
  "trustNote",
  "timing",
  // Phase 5 (v1.368.0): a continuation question, and a reply's limit card.
  "continuation",
  "accountLimit",
  // v1.372.0 (part 2, Phase 1): the helper agents a reply's turn started.
  "helpers",
  // v1.373.0 (part 2, Phase 2): what rode a question — "@" files, a "/" skill.
  "filePaths",
  "skill",
  // v1.544.0: the comments on changed code that rode a question.
  "comments",
  // v1.377.0 review: where that skill came from ("folder" | "yours").
  "skillSource",
  // v1.374.0 (part 2, Phase 3): a reply's reading of how full the
  // conversation is, and its task list.
  "context",
  "plan",
  // v1.379.0: a question typed as one of Claude Code's own commands — its
  // name (the expanded text it sent stays with the daemon).
  "command",
  // v1.384.0: a reply that met its step limit ({limit, safety}).
  "stepLimit",
  // Part 3, Phase 2: what the reply's finish check did (raw; decodeFinish).
  "finish",
  // R2.15 (27-a): before and after pictures, or the Show me mark (raw;
  // lib/replyPictures decodePictures).
  "evidence",
  // v1.390.0 (the Timeline): each billed model call of the reply (raw;
  // lib/buildTimeline replyTimeline).
  "calls",
  // v1.391.0 (long jobs, Phase 2): on the hidden "carry on" question a
  // restart's resume writes, and on the reply that carried on — the turn id
  // of the reply the restart cut off (lib/buildResume).
  "resumedFrom",
  // v1.422.0 (Wave 2 "Never lose work", B1): a failed reply that kept its
  // rounds ("Continue from where it stopped"), and the continue's turn link.
  "canContinue",
  "continuedFrom",
  // v1.392.0 (long jobs, Phase 3): the summary a reply wrote of its own older
  // rounds ({steps, times}), and the session's cap it met ({kind, limit}) —
  // lib/buildLongJobs.
  "summarized",
  "capMet",
  // v1.393.0 (long jobs, Phase 4): the reply carried on with another account
  // of the same group ({from, fromName, to, toName, group}).
  "accountMove",
  // Next leaps 46-b: which account a turn starts on, and why (on its
  // question; lib/buildAccounts decodeForecastLine).
  "forecast",
  // v1.397.0: the attempts card of a "try this on several models" reply
  // (lib/buildAttempts).
  "attempts",
  // v1.403.0: a team turn's record (lib/sessionTeam decodeReplyTeam).
  "team",
  // v1.414.0: a repeated correction offered as a standing preference (raw;
  // lib/preferences decodeSuggestion) — its answer folded in by the daemon.
  "suggestion",
  // v1.499.0: the client question under a reply (with its current answer).
  "clientQuestion",
  // 26-a (R2.16): review comments arrived on the session's pull request
  // ({ids, n, authors, stopped}; raw, lib/prComments decodePrCommentsLine).
  "prComments",
  // 25-b (R4.11): a line Iron Jarvis wrote while it settled a clash of the
  // session's branch ({kind}; its words are the content).
  "settle",
  // v1.406.0 part 3: a line Iron Jarvis wrote about the session's pull
  // request's checks ({kind, round}; its words are the content).
  "ci",
] as const;

export function decodeMessage(raw: unknown): BuildMessage | null {
  const r = rec(raw);
  if (!r) return null;
  const role = r.role;
  if (role !== "user" && role !== "assistant") return null;
  const out: Record<string, unknown> = {};
  for (const k of LINE_KEYS) if (k in r && r[k] !== null && r[k] !== undefined) out[k] = r[k];
  out.role = role;
  out.content = typeof r.content === "string" ? r.content : "";
  return out as unknown as BuildMessage;
}

function decodePlan(raw: unknown): BuildPlan | null {
  const r = rec(raw);
  if (!r) return null;
  const steps: BuildPlanStep[] = [];
  for (const s of Array.isArray(r.steps) ? r.steps : []) {
    const st = rec(s);
    const text = str(st?.step, 500).trim();
    const status = st?.status;
    if (!text) continue;
    steps.push({
      step: text,
      status: status === "in_progress" || status === "completed" ? status : "pending",
    });
  }
  const text = str(r.text, 20_000);
  if (!text.trim() && !steps.length) return null;
  return { text, steps, approvedAt: typeof r.approved_at === "string" ? r.approved_at : null };
}

function decodeSetup(raw: unknown): BuildSetup {
  const r = rec(raw) ?? {};
  return {
    provider: str(r.provider, 120),
    model: str(r.model, 300),
    reasoning: str(r.reasoning, 20),
    approvalMode: str(r.approval_mode, 40),
    localOnly: r.local_only === true,
    localOnlyHolds: Array.isArray(r.local_only_holds)
      ? r.local_only_holds.filter((t): t is string => typeof t === "string" && !!t.trim()).slice(0, 20)
      : [],
    grantedTools: Array.isArray(r.granted_tools)
      ? r.granted_tools.filter((t): t is string => typeof t === "string" && !!t)
      : [],
    account: str(r.account, 120),
    accountName: str(r.account_name, 80),
    cap: r.cap ?? null,
    team: decodeTeamNames(r.team),
  };
}

/** GET /build/sessions/{id} (and POST/PATCH's answer) → the view, or null. */
export function decodeSessionView(raw: unknown): BuildSessionView | null {
  const r = rec(raw);
  const row = decodeRow(raw);
  if (!r || !row) return null;
  const folder = str(r.folder, 1000);
  return {
    ...row,
    folder,
    folderName: str(r.folder_name, 200).trim() || folder,
    isProject: r.is_project === true,
    projectId: typeof r.project_id === "string" && r.project_id ? r.project_id : null,
    mode: r.mode === "plan" ? "plan" : "act",
    plan: decodePlan(r.plan),
    setup: decodeSetup(r.setup),
    messages: (Array.isArray(r.messages) ? r.messages : [])
      .map(decodeMessage)
      .filter((m): m is BuildMessage => m !== null),
    sessionId: str(r.session_id, 140) || `${BUILD_SESSION_PREFIX}${row.id}`,
    // v1.373.0: a waiting message keeps its own skill and files.
    queued: (Array.isArray(r.queued) ? r.queued : [])
      .map(decodeQueuedItem)
      .filter((q): q is QueuedItem => q !== null),
    turnId: str(r.turn_id, 80),
    account: r.account ?? null,
    // v1.424.0 (D6): a Grok session has an account too.
    accountVendor:
      r.account_vendor === "claude" || r.account_vendor === "codex" || r.account_vendor === "grok"
        ? r.account_vendor
        : "",
    accountLimit: r.account_limit ?? null,
    accountWait: r.account_wait ?? null,
    knowsAccounts: "account_limit" in r || "account_wait" in r || "account" in r,
    compaction: r.compaction ?? null,
    git: decodeSessionGit(r.git),
    compacting: r.compacting === true,
    planRun: r.plan_run === true,
    branchedFrom: decodeBranchedFrom(r.branched_from),
    noFolder: r.no_folder === true,
    workFolder: r.no_folder === true ? str(r.work_folder, 1000) : "",
    workRoot: r.no_folder === true ? str(r.work_root, 1000) : "",
    team: decodeSessionTeam(r.team),
    hasSwarm: r.has_swarm === true,
    takesComments: r.takes_comments === true,
    older: olderCount(r.older),
    sealedRoom: decodeSessionSealed(r.sealed),
    councilOf: str(r.council_of, 80),
  };
}

/** The lines a session SHOWS: its transcript without the daemon's own
 *  continuation questions. */
export function shownMessages(messages: readonly BuildMessage[]): BuildMessage[] {
  return messages.filter((m) => m.continuation !== true);
}

// ------------------------------------------------------------- the fetchers

export async function listSessions(archived = false): Promise<BuildFolder[]> {
  return decodeFolders(await get<unknown>(archived ? "/build/sessions?archived=1" : "/build/sessions"));
}

/** v1.379.0: the list and where a session with no folder keeps its files. */
export async function listSessionsWithRoot(): Promise<{ folders: BuildFolder[]; workRoot: string }> {
  const raw = await get<unknown>("/build/sessions");
  return { folders: decodeFolders(raw), workRoot: decodeWorkRoot(raw) };
}

export async function getSession(id: string): Promise<BuildSessionView | null> {
  return decodeSessionView(await get<unknown>(`/build/sessions/${encodeURIComponent(id)}`));
}

/** A new session in `folder`; v1.379.0: "" = a session with NO folder (it
 *  makes its own with its first message). */
export async function createSession(folder: string, extra: Record<string, unknown> = {}): Promise<BuildSessionView | null> {
  return decodeSessionView(await post<unknown>("/build/sessions", { folder, ...extra }));
}

/** PARTIAL: an omitted field keeps its value. */
export async function patchSession(id: string, body: Record<string, unknown>): Promise<BuildSessionView | null> {
  return decodeSessionView(await patch<unknown>(`/build/sessions/${encodeURIComponent(id)}`, body));
}

/** Third plan G20 (RB3, decision G14): when a level or Plan changed WHILE a
 *  reply runs reaches it — the daemon's `applies` on the PATCH's answer. A
 *  stricter one holds from the reply's next step, a looser one from the next
 *  message. None while no reply runs (the daemon then says nothing). */
export type LevelApplies = "now" | "next_reply";

/** The line beside the level picker while a reply runs. */
export const LEVEL_APPLIES_WORDS: Record<LevelApplies, string> = {
  now: "Applies from this reply's next step.",
  next_reply: "Applies from your next message.",
};

export function levelAppliesOf(raw: unknown): LevelApplies | null {
  const v = raw && typeof raw === "object" ? (raw as { applies?: unknown }).applies : undefined;
  return v === "now" || v === "next_reply" ? v : null;
}

/** Third plan G20 (the follow-up to RB3): Local only is read once when a reply
 *  starts, so a change while one runs reaches the next message only. The
 *  line beside it while the reply runs. */
export const LOCAL_ONLY_APPLIES_ON = "Local only starts with your next message. This reply keeps the model it started with.";
export const LOCAL_ONLY_APPLIES_OFF = LEVEL_APPLIES_WORDS.next_reply;

/** The line for a Local only change, from the daemon's answer
 *  (`applies_local_only`, sent only while a reply runs); "" for none. `on` is
 *  what the change asked for. */
export function localOnlyAppliesLine(raw: unknown, on: boolean): string {
  const v = raw && typeof raw === "object" ? (raw as { applies_local_only?: unknown }).applies_local_only : undefined;
  if (v !== "next_reply") return "";
  return on ? LOCAL_ONLY_APPLIES_ON : LOCAL_ONLY_APPLIES_OFF;
}

/** Owner decision 2: the open session's Local only switch (its ⋯ menu),
 *  off. On, it reads the Session tab's own line (sessionRail LOCAL_ONLY_LINE). */
export const SESSION_LOCAL_ONLY_OFF_TITLE =
  "Keep this session on this PC or your own network: nothing goes to a cloud model without your OK.";

/** Owner decision 2 (after the third fix plan): why an open session's Local
 *  only switch stays on — an app it used holds it (`local_only_holds`,
 *  egress.HOLDS_KEY; the daemon keeps such a session on whatever a PATCH
 *  sends). The chat page's own sentence (`localOnlyHeldTitle`), said of a
 *  session. */
export function sessionLocalOnlyHeldWords(holds: readonly string[]): string {
  return localOnlyHeldTitle([...holds]).replace("this chat used", "this session used");
}

/** `patchSession` for the level picker and Local only: the view, and when
 *  each change applies. */
export async function patchSessionLevel(
  id: string,
  body: Record<string, unknown>,
): Promise<{ view: BuildSessionView | null; applies: LevelApplies | null; localOnlyLine: string }> {
  const raw = await patch<unknown>(`/build/sessions/${encodeURIComponent(id)}`, body);
  return {
    view: decodeSessionView(raw),
    applies: levelAppliesOf(raw),
    localOnlyLine: "local_only" in body ? localOnlyAppliesLine(raw, body.local_only === true) : "",
  };
}

export function renameFolder(path: string, name: string): Promise<unknown> {
  return post("/build/folders/rename", { path, name });
}

/** v1.412.0 review: `onlyIfEmpty` deletes ONLY a session nobody used yet —
 *  the daemon refuses (409, `code: "not_empty"`) one with a message, a
 *  waiting message or a reply running. The move of an empty session to a
 *  folder and the clean-up of an abandoned New session use it, and READ the
 *  answer (a refused delete is an ApiError). */
export function deleteSession(id: string, opts: { onlyIfEmpty?: boolean } = {}): Promise<unknown> {
  return del(`/build/sessions/${encodeURIComponent(id)}${opts.onlyIfEmpty ? "?only_if_empty=1" : ""}`).then(
    (answer) => {
      // v1.544.0 review: a deleted session's waiting comments on changed code
      // go with it (lib/codeComments keeps them under the session's id). Only
      // once the daemon HAS deleted it; an archive keeps them.
      clearComments(id);
      return answer;
    },
  );
}

/** v1.412.0 review: the daemon refused an `onlyIfEmpty` delete because the
 *  session holds something (a 409 with `code: "not_empty"`). */
export function refusedNotEmpty(e: unknown): boolean {
  if (!e || typeof e !== "object") return false;
  const status = (e as { status?: unknown }).status;
  const body = (e as { body?: unknown }).body as { code?: unknown } | undefined;
  return status === 409 && !!body && body.code === "not_empty";
}

/** Archive: the chat archive's rules — a 409 lists what is still running
 *  (thrown as an ApiError); `stop` stops it first. */
export function archiveSession(id: string, stop = false): Promise<unknown> {
  return post(`/build/sessions/${encodeURIComponent(id)}/archive`, stop ? { stop: true } : {});
}

export function unarchiveSession(id: string): Promise<unknown> {
  return post(`/build/sessions/${encodeURIComponent(id)}/unarchive`, {});
}

/** v1.418.0 (fix plan C2.8): the ARCHIVED sessions only, grouped by folder as
 *  the list groups them (GET /build/sessions?archived=1 answers every session,
 *  each row saying whether it is archived; a folder with none archived is
 *  left out). Read when the list is read again after an archive or a bring
 *  back, never on the 4 s poll. */
export async function listArchivedSessions(): Promise<BuildFolder[]> {
  const all = await listSessions(true);
  const out: BuildFolder[] = [];
  for (const f of all) {
    const sessions = f.sessions.filter((s) => s.archived);
    if (sessions.length) out.push({ ...f, sessions });
  }
  return out;
}

/** v1.418.0 (C2.8): how many archived sessions a grouped list holds. */
export function archivedCount(folders: readonly BuildFolder[] | null): number {
  return folders ? folders.reduce((n, f) => n + f.sessions.length, 0) : 0;
}

/** v1.418.0 (C2.8): the words of the archived-session banner and its press. */
export const ARCHIVED_BANNER_WORDS = "This session is archived.";
export const BRING_BACK_WORDS = "Bring back";

/** The user's answer to a question the session's turn asked (`ask_user`). */
export function answerQuestion(
  sessionThreadId: string,
  askId: string,
  answer: string | string[] | Record<string, string | string[]> | null,
): Promise<unknown> {
  return post(
    `/build/sessions/${encodeURIComponent(sessionThreadId)}/answer`,
    answer === null ? { ask_id: askId, skip: true } : { ask_id: askId, answer },
  );
}

/** A 404 from a route an older Iron Jarvis does not have. */
export function isMissing(e: unknown): boolean {
  return e instanceof ApiError && e.status === 404;
}

// --------------------------------------------------------- the model's question

export interface AskUserOption {
  label: string;
  description: string;
}

export interface AskUserQuestion {
  id: string;
  question: string;
  header: string;
  options: AskUserOption[];
  multi: boolean;
}

export type AskUserOutcome = "answered" | "skipped" | "stopped";

/** A question the session's model asked (the `ask_user` frame). */
export interface AskUserAsk {
  id: string;
  callId: string;
  questions: AskUserQuestion[];
  outcome?: AskUserOutcome;
}

const MAX_QUESTIONS = 4;
const MAX_OPTIONS = 8;

/** The `ask_user` frame, or null when it is not one. */
export function decodeAskUser(raw: unknown): AskUserAsk | null {
  const r = rec(raw);
  const id = str(r?.id, 80).trim();
  if (!r || !id || !Array.isArray(r.questions)) return null;
  const questions: AskUserQuestion[] = [];
  for (const [n, q] of r.questions.slice(0, MAX_QUESTIONS).entries()) {
    const qr = rec(q);
    const text = str(qr?.question, 1000).trim();
    if (!qr || !text) continue;
    const options: AskUserOption[] = [];
    for (const o of (Array.isArray(qr.options) ? qr.options : []).slice(0, MAX_OPTIONS)) {
      const or = rec(o);
      const label = str(or?.label, 200).trim();
      if (label) options.push({ label, description: str(or?.description, 500).trim() });
    }
    questions.push({
      id: str(qr.id, 40).trim() || `q${n + 1}`,
      question: text,
      header: str(qr.header, 60).trim(),
      options,
      multi: qr.multi === true,
    });
  }
  if (!questions.length) return null;
  return { id, callId: str(r.call_id, 120), questions };
}

/** `mcp_resolved {id, kind: "ask_user", outcome}` → {id, outcome}, else null. */
export function decodeAskResolved(raw: unknown): { id: string; outcome: AskUserOutcome } | null {
  const r = rec(raw);
  if (!r || r.kind !== "ask_user") return null;
  const id = str(r.id, 80).trim();
  if (!id) return null;
  const o = r.outcome;
  return { id, outcome: o === "answered" || o === "skipped" ? o : "stopped" };
}

// ------------------------------------------------------------------ the plan

const STATUS_STATE: Record<string, PlanStepState> = {
  pending: "waiting",
  in_progress: "running",
  completed: "done",
};

function planView(steps: { step: string; status: string }[]): PlanView | null {
  if (!steps.length) return null;
  return {
    steps: steps.map((s, index) => ({ index, goal: s.step, state: STATUS_STATE[s.status] ?? "waiting" })),
    total: steps.length,
  };
}

/** The steps of a `plan_update` call's arguments (`plan`, or Claude Code's
 *  `todos`; `step` or `content`), or null when they are not a plan. */
export function planFromArgs(args: unknown): PlanView | null {
  const a = rec(args);
  const list = a ? (a.plan ?? a.todos) : null;
  if (!Array.isArray(list)) return null;
  const steps: { step: string; status: string }[] = [];
  for (const item of list.slice(0, 50)) {
    const r = rec(item);
    const text = str(r?.step ?? r?.content, 500).trim();
    const status = str(r?.status, 20).trim().toLowerCase();
    if (text) steps.push({ step: text, status });
  }
  return planView(steps);
}

/** The newest `plan_update` of the running turn (its live tool cards), or null. */
export function planFromCards(cards: readonly { name: string; args?: Record<string, unknown> }[]): PlanView | null {
  for (let i = cards.length - 1; i >= 0; i -= 1) {
    if (cards[i].name !== "plan_update") continue;
    const p = planFromArgs(cards[i].args);
    if (p) return p;
  }
  return null;
}

/** v1.420.0 (fix plan C2.10): did the NEWEST reply change files? (its
 *  `documents`, the files the daemon says the turn wrote or edited). The
 *  panes open on Changes when it did, else on Session. A steer note, the
 *  daemon's hidden carry-on and a question never count. */
export function replyChangedFiles(messages: readonly BuildMessage[]): boolean {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== "assistant") continue;
    return Array.isArray(m.documents) && m.documents.some((d) => typeof d === "string" && d.trim() !== "");
  }
  return false;
}

/** The newest `plan_update` a saved reply kept (its step's masked input,
 *  when it is whole JSON), or null — never a guess from a cut input. */
export function planFromMessages(messages: readonly BuildMessage[]): PlanView | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const steps = messages[i].steps;
    if (!Array.isArray(steps)) continue;
    for (let j = steps.length - 1; j >= 0; j -= 1) {
      const st = steps[j] as { name?: unknown; ok?: unknown; detail?: { input?: unknown } };
      if (st?.name !== "plan_update" || st.ok === false) continue;
      const input = st.detail?.input;
      if (typeof input !== "string") continue;
      try {
        const p = planFromArgs(JSON.parse(input));
        if (p) return p;
      } catch {
        /* a cut input is not a plan */
      }
    }
  }
  return null;
}

/** The plan the session KEEPS (an approved plan's steps), or null. */
export function planFromSession(plan: BuildPlan | null): PlanView | null {
  return plan ? planView(plan.steps) : null;
}

// ------------------------------------------------------------- the preview

const PRIVATE_V4 = [
  /^127\./,
  /^10\./,
  /^192\.168\./,
  /^172\.(1[6-9]|2\d|3[01])\./,
  /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./,
];

const LOOPBACK_PREVIEW_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "0.0.0.0"]);
const BLOCKED_LOOPBACK_PORTS = new Set(["8787", "8788"]);

function isLoopbackPreviewHost(host: string): boolean {
  return LOOPBACK_PREVIEW_HOSTS.has(host) || /^127\./.test(host) || host.endsWith(".localhost");
}

function previewEffectivePort(u: URL): string {
  if (u.port) return u.port;
  return u.protocol === "https:" ? "443" : "80";
}

function matchesBlockedOrigin(u: URL, host: string, originRaw: string | undefined): boolean {
  if (!originRaw) return false;
  const safe = safeExternalUrl(originRaw);
  if (!safe) return false;
  try {
    const blocked = new URL(safe);
    if (u.origin === blocked.origin) return true;
    const blockedHost = blocked.hostname.toLowerCase().replace(/^\[|\]$/g, "");
    if (
      isLoopbackPreviewHost(host) &&
      isLoopbackPreviewHost(blockedHost) &&
      previewEffectivePort(u) === previewEffectivePort(blocked)
    ) {
      return true;
    }
  } catch {
    return false;
  }
  return false;
}

export interface PreviewAddressOptions {
  ownOrigin?: string;
  daemonOrigin?: string;
}

/** May this address be previewed here? Only a page on this PC or the user's
 *  own network (the plan's decision): http(s) with safe external URL rules,
 *  loopback/private/local host, excluding link-local IMDS (169.254.x.x,
 *  fe80:), the daemon origin, and the dashboard's own origin. */
export function isPreviewAddress(raw: string, opts?: PreviewAddressOptions): boolean {
  const safe = safeExternalUrl(raw);
  if (!safe) return false;
  let u: URL;
  try {
    u = new URL(safe);
  } catch {
    return false;
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return false;
  const host = u.hostname.toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return false;

  // Reject cloud/link-local metadata addresses (IPv4 169.254.0.0/16 and IPv6 fe80::/10).
  if (/^169\.254\./.test(host) || /^fe[89ab][0-9a-f]:/.test(host)) return false;

  // Reject daemon and dashboard loopback ports as well as explicit/live own & daemon origins.
  const isLoopback = isLoopbackPreviewHost(host);
  if (isLoopback && BLOCKED_LOOPBACK_PORTS.has(previewEffectivePort(u))) return false;

  const daemonOrigin = opts?.daemonOrigin !== undefined ? opts.daemonOrigin : apiBase();
  if (matchesBlockedOrigin(u, host, daemonOrigin)) return false;

  const isJsdomDefault =
    typeof navigator !== "undefined" &&
    /jsdom/i.test(navigator.userAgent || "") &&
    typeof window !== "undefined" &&
    window.location.origin === "http://localhost:3000";
  const ownOrigin =
    opts?.ownOrigin !== undefined
      ? opts.ownOrigin
      : typeof window !== "undefined" && !isJsdomDefault
        ? window.location.origin
        : "";
  if (matchesBlockedOrigin(u, host, ownOrigin)) return false;

  if (host === "localhost" || host === "::1" || host === "0.0.0.0") return true;
  if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) return PRIVATE_V4.some((rx) => rx.test(host));
  if (/^(fc|fd)[0-9a-f]{2}:/.test(host)) return true;
  return (
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".lan") ||
    host.endsWith(".home.arpa") ||
    host.endsWith(".internal") ||
    host.endsWith(".ts.net") ||
    (!host.includes(".") && !host.includes(":") && host.length > 0)
  );
}

const ADDRESS_RX = /\bhttps?:\/\/(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::\d{2,5})?(?:\/[^\s"'<>)\]`]*)?/gi;

/** The local addresses a session's own output named (a dev server printing
 *  "Local: http://localhost:5173/"), newest first, at most `max` — read off
 *  the transcript's replies and step outputs, never guessed. 0.0.0.0 is
 *  opened as localhost. */
export function addressesIn(messages: readonly BuildMessage[], max = 3): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const take = (text: unknown) => {
    if (typeof text !== "string" || !text) return;
    const found = text.match(ADDRESS_RX) ?? [];
    for (let i = found.length - 1; i >= 0; i -= 1) {
      const url = found[i].replace("0.0.0.0", "localhost").replace(/[.,;:]+$/, "");
      if (!isPreviewAddress(url)) continue;
      if (seen.has(url)) continue;
      seen.add(url);
      out.push(url);
    }
  };
  for (let i = messages.length - 1; i >= 0 && out.length < max; i -= 1) {
    const m = messages[i];
    const steps = Array.isArray(m.steps) ? m.steps : [];
    for (let j = steps.length - 1; j >= 0; j -= 1) {
      take((steps[j] as { detail?: { output?: unknown } })?.detail?.output);
    }
    if (m.role === "assistant") take(m.content);
  }
  return out.slice(0, max);
}

// ------------------------------------------------------- steer notes kept

const STEERS_PREFIX = "ij.build.steers.";

export interface SentSteer {
  turnId: string;
  text: string;
}

/** The steer notes this window sent to a session's turns (so a note the
 *  turn never read goes back in the composer, even when the turn ended
 *  while nobody was watching it). */
export function readSentSteers(threadId: string): SentSteer[] {
  try {
    const raw = window.localStorage.getItem(STEERS_PREFIX + threadId);
    const list = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(list)
      ? list
          .map((x) => rec(x))
          .filter((x): x is Record<string, unknown> => !!x)
          .map((x) => ({ turnId: str(x.turnId, 80), text: str(x.text, 20_000) }))
          .filter((x) => x.turnId && x.text.trim())
      : [];
  } catch {
    return [];
  }
}

export function writeSentSteers(threadId: string, list: SentSteer[]): void {
  try {
    if (list.length) window.localStorage.setItem(STEERS_PREFIX + threadId, JSON.stringify(list.slice(-20)));
    else window.localStorage.removeItem(STEERS_PREFIX + threadId);
  } catch {
    /* private mode — the notes are still restored for a watched turn */
  }
}

/** Which of the notes sent to `turnId` the turn never read: the transcript's
 *  steer lines of that turn are the ones it read (the daemon writes a note as
 *  the user's line the moment a round boundary takes it); `unread` (the done
 *  frame's own list, when the turn was watched) counts too. Order kept. */
export function unreadSteersFor(
  sent: readonly SentSteer[],
  turnId: string,
  messages: readonly BuildMessage[],
  unread: readonly string[] = [],
): string[] {
  const read = new Set(
    messages.filter((m) => m.steer === true && m.turnId === turnId).map((m) => m.content.trim()),
  );
  const out: string[] = [];
  for (const s of sent) {
    if (s.turnId !== turnId) continue;
    if (read.has(s.text.trim())) continue;
    out.push(s.text);
  }
  for (const u of unread) if (!out.some((o) => o.trim() === u.trim())) out.push(u);
  return out;
}

/** Put notes back in the box: kept under what the user has typed. */
export function withSteersRestored(box: string, notes: readonly string[]): string {
  const add = notes.map((n) => n.trim()).filter(Boolean);
  if (!add.length) return box;
  const cur = box.trim();
  return [cur, ...add.filter((n) => n !== cur)].filter(Boolean).join("\n\n");
}

// --------------------------------------------------- the session's terminal

const TERM_PREFIX = "ij.build.session.terminal.";

/** The Build terminal this window opened for a session (its terminal tab). */
export function readSessionTerminal(threadId: string): string | null {
  try {
    return window.localStorage.getItem(TERM_PREFIX + threadId);
  } catch {
    return null;
  }
}

export function writeSessionTerminal(threadId: string, terminalId: string | null): void {
  try {
    if (terminalId) window.localStorage.setItem(TERM_PREFIX + threadId, terminalId);
    else window.localStorage.removeItem(TERM_PREFIX + threadId);
  } catch {
    /* private mode — the tab offers to open one again */
  }
}

/** The session this window last had open (Build remembers it). */
export const LAST_SESSION_KEY = "ij.build.session";

// ------------------------------------------------------------ Build's view

/** Build's two views: the Terminals rail, or the IJ harness. */
export type BuildView = "rail" | "harness";

/** The view a saved `ij.build.shape` opens: the IJ harness for "harness" and
 *  for the retired free-form "canvas" (v1.369.0 — the IJ harness took its
 *  place in the switch); the Terminals rail for anything else. */
export function viewFromSaved(saved: string | null | undefined): BuildView {
  return saved === "harness" || saved === "canvas" ? "harness" : "rail";
}

// ------------------------------------------- a reply the session could not keep

/** v1.510.0 (S2): what the turn's LAST frame (`done` or `error`) says could
 *  not be saved on the session — the daemon's own plain sentence
 *  (routes/build `_with_save_notes`), shown as it is. "" when it says nothing
 *  or for any other frame. */
export function notSavedOf(event: string, data: Record<string, unknown> | null | undefined): string {
  if (event !== "done" && event !== "error") return "";
  const words = data?.not_saved;
  return typeof words === "string" ? words.trim().slice(0, 600) : "";
}

/** v1.510.0 (S2): one turn whose end the session could not keep.
 *  `reply` is the reply as the page drew it live, when the session's own
 *  transcript did not hold it at the end of the turn; null when the reply
 *  WAS saved and only something else was not (an approved plan): the
 *  sentence then sits on the saved reply. */
export interface UnsavedReply {
  turnId: string;
  words: string;
  reply: BuildMessage | null;
}

/** v1.510.0 (S2): the transcript to draw. A kept reply goes back after its
 *  question (else at the end) with its warning line, until the session's own
 *  transcript holds that turn's reply (put back at the next start): from
 *  then on only the saved one is drawn — never twice. */
export function withUnsavedReplies(
  messages: readonly BuildMessage[],
  kept: readonly UnsavedReply[],
): BuildMessage[] {
  if (!kept.length) return messages as BuildMessage[];
  let out = [...messages];
  for (const k of kept) {
    const saved = out.findIndex((m) => m.role === "assistant" && m.turnId === k.turnId);
    if (saved >= 0) {
      if (!k.reply) out[saved] = { ...out[saved], notSaved: k.words };
      continue;
    }
    if (!k.reply) continue;
    const row: BuildMessage = { ...k.reply, turnId: k.turnId, notSaved: k.words, keptLive: true };
    let q = -1;
    for (let i = out.length - 1; i >= 0; i -= 1) {
      if (out[i].turnId === k.turnId) {
        q = i;
        break;
      }
    }
    out = q >= 0 ? [...out.slice(0, q + 1), row, ...out.slice(q + 1)] : [...out, row];
  }
  return out;
}

/** The kept turns per session, for this window's life (a return to the
 *  session draws them again; a reload has the daemon's own record). */
const UNSAVED_KEPT = 20;
const unsavedBySession = new Map<string, UnsavedReply[]>();
/** One empty list, so "nothing kept" never changes a caller's state. */
const NONE_KEPT: UnsavedReply[] = [];

export function keepUnsavedReply(threadId: string, entry: UnsavedReply): UnsavedReply[] {
  const list = (unsavedBySession.get(threadId) ?? []).filter((k) => k.turnId !== entry.turnId);
  const next = [...list, entry].slice(-UNSAVED_KEPT);
  unsavedBySession.set(threadId, next);
  return next;
}

export function unsavedRepliesFor(threadId: string): UnsavedReply[] {
  return unsavedBySession.get(threadId) ?? NONE_KEPT;
}

/** Forget each kept reply the session's transcript now holds; returns the
 *  rest (the same array when nothing went, so a caller's state is unchanged). */
export function pruneUnsavedReplies(threadId: string, messages: readonly BuildMessage[]): UnsavedReply[] {
  const list = unsavedBySession.get(threadId);
  if (!list?.length) return NONE_KEPT;
  const rest = list.filter(
    (k) => !k.reply || !messages.some((m) => m.role === "assistant" && m.turnId === k.turnId),
  );
  if (rest.length === list.length) return list;
  if (rest.length) unsavedBySession.set(threadId, rest);
  else unsavedBySession.delete(threadId);
  return rest.length ? rest : NONE_KEPT;
}
