/**
 * v1.397.0: TRY ONE TASK ON SEVERAL MODELS — the screen's reading of the
 * daemon's harness/attempts.py (the long-jobs plan's Phase 5 Part B, the IJ
 * harness part 3 Phase 8).
 *
 * "Try this with Claude, Codex and the local model" (or the box's "Try on…"
 * control) starts up to three ATTEMPTS, each on its own branch and its own
 * model. While they run, the turn's `attempt` frames draw one row each (like
 * a helper's row: its state, its steps, an approval card of its own). When
 * they end, the reply line's `attempts` card shows them side by side: the
 * model (and account), why it stopped, the finish check's tests, the files it
 * changed, its time and its usage or cost — and Keep on one.
 *
 * Every decoder WHITELISTS (a field the daemon did not promise dies here).
 * Kept OUTSIDE lib/api.ts (~71 test files mock it wholesale); the press uses
 * `post` from it like every other Build action.
 */

import { ApiError, post } from "@/lib/api";
import { onceReasonOf, type OnceReason } from "@/lib/onceReason";
import { statusWords } from "@/lib/statusWords";

/** At most this many attempts start for one message (the daemon refuses more). */
export const MAX_ATTEMPTS = 3;

export type AttemptState = "starting" | "running" | "waiting" | "done" | "failed" | "stopped" | "limit";
export type AttemptWhy = "finished" | "failed" | "stopped" | "limit" | "cut_off";
export type AttemptCost = "free" | "plan" | "pay" | "";
export type AttemptTests = "passed" | "failed" | "none" | "not_run" | "";

const STATES: ReadonlySet<string> = new Set(["starting", "running", "waiting", "done", "failed", "stopped", "limit"]);
const FINAL: ReadonlySet<string> = new Set(["done", "failed", "stopped", "limit"]);
const WHYS: ReadonlySet<string> = new Set(["finished", "failed", "stopped", "limit", "cut_off"]);

/** An attempt's own approval card (the stream lane's, redacted arguments). */
export interface AttemptAsk {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  costNote?: string;
  onceOnly?: boolean;
  onceReason?: OnceReason;
}

export interface AttemptUsage {
  inputTokens: number;
  outputTokens: number;
  /** Known only when priced (a metered call, or a plan's list price). */
  costUsd?: number;
  /** A subscription served it: the dollars are a list-price equivalent. */
  listPrice?: boolean;
}

/** One attempt, live or as the card keeps it. */
export interface AttemptView {
  id: string;
  label: string;
  provider: string;
  model: string;
  member: string;
  account: string;
  accountName: string;
  cost: AttemptCost;
  branch: string;
  state: AttemptState;
  why: AttemptWhy | "";
  words: string;
  steps: number;
  since: number | null;
  ended: number | null;
  ms: number | null;
  tests: AttemptTests;
  files: string[];
  usage: AttemptUsage;
  reply: string;
  error: string;
  /** A live card waiting for the user (never on a saved card). */
  ask: AttemptAsk | null;
  /** After Keep: this one was kept / its folder went to the trash. */
  kept: boolean;
  trashed: boolean;
  /** It has a branch Keep can act on (its git facts are on the card), or
   *  (next leaps 23-d) a plain copy of a folder that is not a repository. */
  keepable: boolean;
  /** Next leaps 23-a (the council): one of the user's coding tools (its id,
   *  "" = Jarvis on a model) and its Build › Code session ("Open"). */
  tool: string;
  session: string;
  /** The council's ONE check of this attempt's copy, run by Iron Jarvis. */
  proof: AttemptProof | null;
  /** Next leaps 23-b: the lines it changed (a council's attempts only). */
  lines: number | null;
}

/** Next leaps 23-a: the same check, run by Iron Jarvis in every copy. */
export interface AttemptProof {
  tests: "passed" | "failed" | "none" | "off" | "not_run" | "ask";
  ran: number | null;
  passed: number | null;
  command: string;
}

/** The card the reply line keeps. */
export interface AttemptsCard {
  task: string;
  base: string;
  /** A session that worked in its folder directly: Keep MOVES it onto the
   *  kept attempt's branch (nothing is merged into the folder's branch). */
  adopt: boolean;
  items: AttemptView[];
  kept: string;
  mergedInto: string;
  keepNote: string;
  /** Review (v1.397.0): the attempts started from the session's work NOT
   *  COMMITTED yet — Keep lands the kept result in the session's folder as
   *  changes not committed (``landed`` once it did). */
  carried: boolean;
  landed: boolean;
  /** Next leaps 23-c: a council asked from a Build › Code session that works
   *  in its folder directly — Keep lands the kept result in that folder as
   *  changes not committed (it never moves the session). */
  inFolder?: boolean;
  /** Review: a card a session got when it was BRANCHED from another one —
   *  that session's attempts (keep or discard them there). "" = this one's. */
  fromSession: string;
  /** Review: Discard all was pressed (when). */
  discardedAt: string;
  /** Next leaps 23-a: a council's card, and the ONE check it ran. */
  council: boolean;
  check: string;
  /** Next leaps 23-b: Iron Jarvis's suggestion (from the card's own record;
   *  it never presses Keep) and the reviewer's view. */
  suggestion: CouncilSuggestion | null;
  review: CouncilReview | null;
  /** Next leaps 23-d: the attempts worked on plain copies of a folder that is
   *  not a repository — Keep copies files into it (`plainKept` once it did,
   *  so Undo Keep can put them back), `undoneAt` once Undo Keep did. */
  plain?: boolean;
  plainKept?: boolean;
  undoneAt?: string;
}

/** Next leaps 23-b: "Suggested: Codex. It passed the same 14 tests and
 *  changed the fewest lines (12 against 48). The reviewer agrees." — or "No
 *  suggestion: no attempt passed its tests." (`pick` ""). */
export interface CouncilSuggestion {
  pick: string;
  words: string;
}

export type ReviewVerdict = "approve" | "changes";

/** Next leaps 23-b: the reviewer's view of the attempts that passed. Its
 *  verdicts come ONLY from its report's last lines; its own words are kept
 *  as the reviewer's (`report`), never as Iron Jarvis's. */
export interface CouncilReview {
  state: "done" | "not_counted" | "failed" | "not_run" | "stopped";
  reviewer: string;
  why: string;
  report: string;
  verdicts: Record<string, { verdict: ReviewVerdict; note: string }>;
}

const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const str = (v: unknown, max = 2000): string => (typeof v === "string" ? v.slice(0, max) : "");
const int = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.round(v) : null;

function decodeUsage(raw: unknown): AttemptUsage {
  const r = rec(raw);
  const out: AttemptUsage = { inputTokens: int(r?.input_tokens) ?? 0, outputTokens: int(r?.output_tokens) ?? 0 };
  const cost = r?.cost_usd;
  if (typeof cost === "number" && Number.isFinite(cost) && cost >= 0) out.costUsd = cost;
  if (r?.list_price_equivalent === true) out.listPrice = true;
  return out;
}

function decodeAsk(raw: unknown): AttemptAsk | null {
  const r = rec(raw);
  const id = str(r?.id, 120);
  const tool = str(r?.tool, 200);
  if (!r || !id || !tool) return null;
  const ask: AttemptAsk = { id, tool, args: rec(r.args) ?? {} };
  const cost = str(r.cost_note, 300);
  if (cost) ask.costNote = cost;
  if (r.once_only === true) {
    ask.onceOnly = true;
    const reason = onceReasonOf(r.once_reason);
    if (reason) ask.onceReason = reason;
  }
  return ask;
}

function blank(id: string): AttemptView {
  return {
    id,
    label: "",
    provider: "",
    model: "",
    member: "",
    account: "",
    accountName: "",
    cost: "",
    branch: "",
    state: "starting",
    why: "",
    words: "",
    steps: 0,
    since: null,
    ended: null,
    ms: null,
    tests: "",
    files: [],
    usage: { inputTokens: 0, outputTokens: 0 },
    reply: "",
    error: "",
    ask: null,
    kept: false,
    trashed: false,
    keepable: false,
    tool: "",
    session: "",
    proof: null,
    lines: null,
  };
}

const PROOF_TESTS: ReadonlySet<string> = new Set(["passed", "failed", "none", "off", "not_run", "ask"]);

function decodeProof(raw: unknown): AttemptProof | null {
  const r = rec(raw);
  if (!r || typeof r.tests !== "string" || !PROOF_TESTS.has(r.tests)) return null;
  return { tests: r.tests as AttemptProof["tests"], ran: int(r.ran), passed: int(r.passed), command: str(r.command, 500) };
}

/** Fold one row's data (a live frame, or a saved item) into ``base``. */
function fold(base: AttemptView, r: Record<string, unknown>): AttemptView {
  const a: AttemptView = { ...base };
  const take = (key: keyof AttemptView, raw: unknown, max: number) => {
    const v = str(raw, max);
    if (v) (a[key] as string) = v;
  };
  take("label", r.label, 80);
  take("provider", r.provider, 120);
  take("model", r.model, 200);
  take("member", r.member, 80);
  take("account", r.account, 120);
  take("accountName", r.account_name, 80);
  take("branch", r.branch, 200);
  take("words", r.words, 600);
  take("reply", r.reply, 1200);
  take("error", r.error, 400);
  if (r.cost === "free" || r.cost === "plan" || r.cost === "pay") a.cost = r.cost;
  if (typeof r.state === "string" && STATES.has(r.state)) a.state = r.state as AttemptState;
  if (typeof r.why === "string" && WHYS.has(r.why)) a.why = r.why as AttemptWhy;
  const steps = int(r.steps);
  if (steps !== null) a.steps = Math.max(a.steps, steps);
  const since = int(r.since);
  if (since !== null && a.since === null) a.since = since;
  const ended = int(r.ended);
  if (ended !== null) a.ended = ended;
  const ms = int(r.ms);
  if (ms !== null) a.ms = ms;
  const tests = typeof r.tests === "string" ? r.tests : rec(r.finish)?.tests;
  if (tests === "passed" || tests === "failed" || tests === "none" || tests === "not_run") a.tests = tests;
  if (Array.isArray(r.files)) a.files = r.files.filter((f): f is string => typeof f === "string" && !!f).slice(0, 50);
  if ("usage" in r) a.usage = decodeUsage(r.usage);
  if ("ask" in r) a.ask = decodeAsk(r.ask);
  if (r.kept === true) a.kept = true;
  if (r.trashed === true) a.trashed = true;
  const git = rec(r.git);
  if (git && typeof git.worktree === "string" && typeof git.branch === "string") a.keepable = true;
  // Next leaps 23-d: an attempt on a plain copy (Keep copies files from it).
  const copy = rec(r.copy);
  if (copy && typeof copy.copy === "string" && typeof copy.folder === "string") a.keepable = true;
  if (r.kind === "tool") take("tool", r.tool, 40);
  take("session", r.session, 80);
  if ("proof" in r) a.proof = decodeProof(r.proof);
  const lines = int(r.lines);
  if (lines !== null) a.lines = lines;
  return a;
}

const REVIEW_STATES: ReadonlySet<string> = new Set(["done", "not_counted", "failed", "not_run", "stopped"]);

function decodeSuggestion(raw: unknown): CouncilSuggestion | null {
  const r = rec(raw);
  const words = str(r?.words, 800);
  if (!r || !words) return null;
  return { pick: str(r.pick, 20), words };
}

function decodeReview(raw: unknown): CouncilReview | null {
  const r = rec(raw);
  if (!r || typeof r.state !== "string" || !REVIEW_STATES.has(r.state)) return null;
  const verdicts: CouncilReview["verdicts"] = {};
  const v = rec(r.verdicts);
  for (const [id, one] of Object.entries(v ?? {}).slice(0, 3)) {
    const o = rec(one);
    if (o && (o.verdict === "approve" || o.verdict === "changes")) {
      verdicts[id.slice(0, 20)] = { verdict: o.verdict, note: str(o.note, 300) };
    }
  }
  return {
    state: r.state as CouncilReview["state"],
    reviewer: str(r.reviewer, 120),
    why: str(r.why, 400),
    report: str(r.report, 4200),
    verdicts,
  };
}

/** Fold one live `attempt` frame into the turn's rows (their order kept). */
export function applyAttemptFrame(prev: readonly AttemptView[], data: Record<string, unknown>): AttemptView[] {
  const id = str(data.id, 20);
  if (!id) return prev as AttemptView[];
  const at = prev.findIndex((a) => a.id === id);
  if (at === -1 && prev.length >= MAX_ATTEMPTS) return prev as AttemptView[];
  const next = fold(at === -1 ? blank(id) : prev[at], data);
  if (at === -1) return [...prev, next];
  const out = prev.slice();
  out[at] = next;
  return out;
}

/** The reply line's `attempts`, or null for junk / none. A saved card never
 *  waits on anyone (its `ask` dies here) and an attempt it holds is never
 *  "running" (the daemon settles each one before the line is written). */
export function decodeAttemptsCard(raw: unknown): AttemptsCard | null {
  const r = rec(raw);
  if (!r || !Array.isArray(r.items)) return null;
  const items: AttemptView[] = [];
  for (const item of r.items.slice(0, MAX_ATTEMPTS)) {
    const ir = rec(item);
    const id = str(ir?.id, 20);
    if (!ir || !id) continue;
    const a = fold(blank(id), ir);
    a.ask = null;
    if (!FINAL.has(a.state)) a.state = "stopped";
    items.push(a);
  }
  if (!items.length) return null;
  return {
    task: str(r.task, 600),
    base: str(r.base, 200),
    adopt: r.adopt === true,
    items,
    kept: str(r.kept, 20),
    mergedInto: str(r.merged_into, 200),
    keepNote: str(r.keep_note, 600),
    carried: r.carried === true,
    landed: r.landed === true,
    inFolder: r.in_folder === true,
    fromSession: str(r.from_session, 80),
    discardedAt: str(r.discarded_at, 40),
    council: r.council === true,
    check: str(r.check, 500),
    suggestion: r.council === true ? decodeSuggestion(r.suggestion) : null,
    review: r.council === true ? decodeReview(r.review) : null,
    plain: r.plain === true,
    plainKept: r.plain === true && !!rec(r.plain_keep),
    undoneAt: r.plain === true ? str(r.undone_at, 40) : "",
  };
}

// ----------------------------------------------------------------- words

/** The model's name on a row: the daemon's label, and the account it ran on. */
export function attemptName(a: AttemptView): string {
  const who = a.label || a.model || a.provider || "A model";
  return a.accountName ? `${who} · ${a.accountName}` : who;
}

/** How a running row reads ("Working · 3 steps", "Waiting for you").
 *  v1.449.0 review: the status words are the ONE table's (lib/statusWords),
 *  as on every other surface — this file spelled "Waiting for your OK" and
 *  "Finished" of its own. */
export function liveWords(a: AttemptView): string {
  if (a.state === "waiting") return statusWords("waiting").word;
  if (a.state === "starting") return "Starting";
  if (FINAL.has(a.state)) return endWords(a);
  const working = statusWords("working").word;
  return a.steps > 0 ? `${working} · ${a.steps} step${a.steps === 1 ? "" : "s"}` : working;
}

/** Why it stopped, in words (the daemon's own, else by its kind). */
export function endWords(a: AttemptView): string {
  if (a.words) return a.words;
  switch (a.why) {
    case "finished":
      return statusWords("completed").word;
    case "limit":
      return "Stopped at an account limit";
    case "cut_off":
      return "Cut off when Iron Jarvis stopped";
    case "failed":
      return a.error ? `${statusWords("failed").word}: ${a.error}` : statusWords("failed").word;
    default:
      return statusWords("cancelled").word;
  }
}

/** Next leaps 23-a: the council's same check, in words ("Same check passed
 *  (14 of 14)"); null when the attempt has none (not a council's). */
export function proofWords(p: AttemptProof | null): string | null {
  if (!p) return null;
  const count = p.ran !== null && p.passed !== null && p.ran > 0 ? ` (${p.passed} of ${p.ran})` : "";
  switch (p.tests) {
    case "passed":
      return `Same check passed${count}`;
    case "failed":
      return `Same check failed${count}`;
    case "none":
      return "Same check found no tests";
    default:
      return "Not checked";
  }
}

/** Next leaps 23-b: one quiet line about a review that did not count or did
 *  not run ("" when it counted, or there was none) — the daemon's
 *  council.review_words. */
export function reviewNote(r: CouncilReview | null): string {
  if (!r || r.state === "done") return "";
  if (r.state === "not_run") return r.why || "No reviewer read the attempts.";
  if (r.state === "stopped") return "The reviewer did not read the attempts: the council was stopped.";
  return `${r.reviewer || "The reviewer"}'s view was not counted: ${r.why || "its answer did not end with one line for each attempt"}.`;
}

/** Next leaps 23-b: the reviewer's one-line verdict on an attempt, in words. */
export function verdictWords(v: { verdict: ReviewVerdict; note: string } | undefined): string {
  if (!v) return "";
  if (v.verdict === "approve") return "Approves it";
  return v.note ? `Asks for changes: ${v.note}` : "Asks for changes";
}

/** The finish check's tests, in words. */
export function testsWords(t: AttemptTests): string {
  switch (t) {
    case "passed":
      return "Tests passed";
    case "failed":
      return "Tests failed";
    case "not_run":
      return "Tests not run";
    case "none":
      return "No tests found";
    default:
      return "Not checked";
  }
}

export function filesWords(files: readonly string[]): string {
  if (!files.length) return "No files changed";
  return files.length === 1 ? "1 file changed" : `${files.length} files changed`;
}

/** "42 s", "3 min 5 s", "1 h 2 min". */
export function timeWords(ms: number | null): string {
  if (ms === null) return "—";
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

function tokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)}k` : `${n}`;
}

function dollars(v: number): string {
  if (v > 0 && v < 0.01) return "<$0.01";
  return `$${v.toFixed(2)}`;
}

/** Usage or cost, in the app's money words: a plan's dollars are a LIST-
 *  PRICE equivalent (never spend), pay per use is metered, a local model is
 *  free. Tokens beside it. */
export function usageWords(a: AttemptView): string {
  const t = `${tokens(a.usage.inputTokens)} in · ${tokens(a.usage.outputTokens)} out`;
  if (a.cost === "free") return `Free (on your own hardware) · ${t}`;
  const cost = a.usage.costUsd;
  if (a.cost === "plan") {
    return cost !== undefined ? `≈${dollars(cost)} at list price (your plan) · ${t}` : `Your plan · ${t}`;
  }
  if (cost !== undefined) return `${dollars(cost)} · ${t}`;
  return t;
}

/** Review: the attempts' folders are still beside the repository (not kept,
 *  not discarded, not a branched copy's) — Discard all has something to do. */
export function hasLiveFolders(card: AttemptsCard): boolean {
  // (A kept card's folders went to the trash with Keep — but one in use
  // stayed, and Discard all moves it later. The attempt a session ADOPTED is
  // the session's own folder now.)
  return (
    !card.fromSession &&
    card.items.some((a) => a.keepable && !a.trashed && !(card.adopt && a.id === card.kept))
  );
}

/** Is Keep offered on this attempt of a settled card (when nothing runs and
 *  the session is not archived)? A finished attempt, or one that changed
 *  files before it ended — a cut or failed one too: its work is there to
 *  keep, and the card says how it ended. The ONE rule for the session's card
 *  and the Last night row (fourth review C-CS-2). */
export function keepOffered(card: AttemptsCard, a: AttemptView): boolean {
  return !card.kept && !card.fromSession && a.keepable && !a.trashed && (a.why === "finished" || a.files.length > 0);
}

/** The one line under the card before Keep is pressed. */
export function cardLead(card: AttemptsCard): string {
  if (card.fromSession) {
    return "These attempts belong to the session this one was branched from: keep or discard them there.";
  }
  if (card.kept) return "";
  if (card.discardedAt && !hasLiveFolders(card)) {
    return card.plain
      ? "Discarded: the attempts' copies are in the trash."
      : "Discarded: the attempts' folders are in the trash, and their branches stay.";
  }
  const keepable = card.items.some((a) => a.keepable && !a.trashed && (a.why === "finished" || a.files.length > 0));
  if (!keepable) return "No attempt finished or changed a file, so there is nothing to keep.";
  if (card.plain) return PLAIN_LEAD;
  if (card.adopt) {
    return "Keep one: this session then works on its branch. The other attempts' folders go to the trash; their branches stay.";
  }
  if (card.carried || card.inFolder) {
    return "Keep one: its result goes into this session's folder, not committed yet. The other attempts' folders go to the trash; their branches stay.";
  }
  return "Keep one: only its work joins this session's branch. The other attempts' folders go to the trash; their branches stay.";
}

/** Next leaps 23-d: the line under a council's card on plain copies. */
export const PLAIN_LEAD =
  "Keep one: its changed files are copied into your folder, and your replaced files go to the trash first. Every attempt's copy then goes to the trash.";
/** Next leaps 23-d: the Keep button's tooltip on plain copies. */
export const PLAIN_KEEP_TITLE =
  "Keep this attempt: its changed files are copied into your folder, and your replaced files go to the trash first";
/** Next leaps 23-d: the press that undoes Keep of plain copies. */
export const UNDO_KEEP = "Undo Keep";
export const UNDO_KEEP_TITLE =
  "Put every file Keep wrote or removed back as it was (only while each is still as Keep left it)";

/** Is Undo Keep offered (next leaps 23-d: a council on plain copies whose
 *  Keep copied files into the folder, not undone yet, this session's own)? */
export function undoKeepOffered(card: AttemptsCard): boolean {
  return !!card.plain && !!card.plainKept && !!card.kept && !card.undoneAt && !card.fromSession;
}

/** What a row says after Keep. */
export function afterKeepWords(card: AttemptsCard, a: AttemptView): string {
  if (!card.kept) return "";
  if (card.plain) {
    // Next leaps 23-d: plain copies have no branches.
    if (a.id === card.kept) {
      return card.undoneAt ? "Kept, then undone: your files are back as they were" : "Kept: its changed files are in your folder";
    }
    return a.trashed ? "Copy in the trash" : "Not kept";
  }
  if (a.id === card.kept) {
    if (card.adopt) return "Kept: this session works on its branch now";
    if (card.landed) return "Kept: its result is in this session's folder, not committed yet";
    return card.mergedInto ? `Kept: merged into ${card.mergedInto}` : "Kept";
  }
  return a.trashed ? "Folder in the trash · branch kept" : "Not kept · branch kept";
}

// ----------------------------------------------------------------- Keep

export interface KeepAnswer {
  ok: boolean;
  /** The daemon's sentence: what was kept, or why not. */
  words: string;
  note: string;
}

/** POST /build/sessions/{id}/attempts/keep — a person's press. */
export async function keepAttempt(threadId: string, turnId: string, attempt: string): Promise<KeepAnswer> {
  try {
    const out = rec(
      await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/attempts/keep`, {
        turn_id: turnId,
        attempt,
      }),
    );
    return { ok: true, words: str(out?.words, 600), note: str(out?.note, 600) };
  } catch (e) {
    const words =
      e instanceof ApiError && e.status === 404
        ? "Those attempts are not there any more. Reload the session."
        : e instanceof Error && e.message
          ? e.message
          : "The attempt could not be kept.";
    return { ok: false, words, note: "" };
  }
}

/** POST /build/sessions/{id}/attempts/discard — Discard all (a person's
 *  press): the attempts' folders to the trash, their branches kept. */
export async function discardAttempts(threadId: string, turnId: string): Promise<KeepAnswer> {
  try {
    const out = rec(
      await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/attempts/discard`, { turn_id: turnId }),
    );
    return { ok: true, words: str(out?.words, 600), note: str(out?.note, 600) };
  } catch (e) {
    const words =
      e instanceof ApiError && e.status === 404
        ? "Those attempts are not there any more. Reload the session."
        : e instanceof Error && e.message
          ? e.message
          : "The attempts could not be discarded.";
    return { ok: false, words, note: "" };
  }
}

/** POST /build/sessions/{id}/attempts/undo-keep — next leaps 23-d: Undo
 *  Keep of a council on plain copies (a person's press). */
export async function undoKeepAttempts(threadId: string, turnId: string): Promise<KeepAnswer> {
  try {
    const out = rec(
      await post<unknown>(`/build/sessions/${encodeURIComponent(threadId)}/attempts/undo-keep`, { turn_id: turnId }),
    );
    return { ok: true, words: str(out?.words, 600), note: str(out?.note, 600) };
  } catch (e) {
    const words =
      e instanceof ApiError && e.status === 404
        ? "Those attempts are not there any more. Reload the session."
        : e instanceof Error && e.message
          ? e.message
          : "Keep could not be undone.";
    return { ok: false, words, note: "" };
  }
}

// ----------------------------------------------------------------- Try on…

/** A model the "Council…" control picked (a model-menu row) — or, next
 *  leaps 23-a, one of the user's coding tools (`tool`: its id; provider and
 *  model are then ""). */
export interface TryOnPick {
  provider: string;
  model: string;
  label: string;
  tool?: string;
}

/** A model-menu row as the control reads it. */
export interface TryOnRow {
  provider: string;
  model: string;
  label?: string;
  name?: string | null;
  available?: boolean;
  on_this_network?: boolean;
}

/** The rows the control offers: connected ones (never the demo model); under
 *  Local only, only those that stay on this network. */
export function tryOnChoices(rows: readonly TryOnRow[], localOnly: boolean): TryOnRow[] {
  return rows.filter(
    (r) => r.provider !== "mock" && r.available !== false && (!localOnly || r.on_this_network === true),
  );
}

export function sameRow(
  a: { provider: string; model: string; tool?: string },
  b: { provider: string; model: string; tool?: string },
): boolean {
  return (a.tool ?? "") === (b.tool ?? "") && a.provider === b.provider && a.model === b.model;
}

/** Tick or untick one row; at most MAX_ATTEMPTS stay ticked. */
export function togglePick(picks: readonly TryOnPick[], row: TryOnPick): TryOnPick[] {
  if (picks.some((p) => sameRow(p, row))) return picks.filter((p) => !sameRow(p, row));
  if (picks.length >= MAX_ATTEMPTS) return picks.slice();
  return [...picks, row];
}

/** The body field the turn route reads (models only: a council with a
 *  coding tool starts from its start card, lib/council). */
export function tryOnBody(picks: readonly TryOnPick[]): { provider: string; model: string }[] {
  return picks.filter((p) => !p.tool).map((p) => ({ provider: p.provider, model: p.model }));
}

/** The control's list, FIXED to the window above its chip (a portal: the
 *  session's columns clip what overflows them) and always inside the window —
 *  16 px from either side, as wide as fits up to 320 px, its height capped to
 *  the room above the chip. Pure. */
export function tryOnMenuPosition(
  anchor: { left: number; top: number },
  viewport: { width: number; height: number },
): { left: number; bottom: number; width: number; maxHeight: number } {
  const EDGE = 16;
  const width = Math.max(0, Math.min(320, viewport.width - 2 * EDGE));
  const left = Math.max(EDGE, Math.min(anchor.left, viewport.width - width - EDGE));
  const bottom = Math.max(EDGE, viewport.height - anchor.top + 8);
  const maxHeight = Math.max(120, anchor.top - 8 - EDGE);
  return { left: Math.round(left), bottom: Math.round(bottom), width: Math.round(width), maxHeight: Math.round(maxHeight) };
}

/** The chip's words once models are picked. Next leaps 23-a (D-23.1): the
 *  feature is the council ("Council…"; "Try on" still finds it in search). */
export function tryOnChipWords(picks: readonly TryOnPick[]): string {
  if (!picks.length) return "Council…";
  return picks.length === 1 ? `Council: ${picks[0].label}` : `Council of ${picks.length}`;
}
