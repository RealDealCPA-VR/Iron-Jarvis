/**
 * The Improvements page's data (v1.495.0, vision plan leap 5, Phase 1).
 *
 * `GET /improvements` lists every suggestion Iron Jarvis is waiting on the
 * user to answer, from every store that keeps one. Each item names ITS OWN
 * Accept and Decline (the route the suggestion's own screen presses), so this
 * page decides nothing by itself: it presses the address it was handed.
 *
 * Everything from the wire is decoded through a whitelist here: an item
 * whose shape is wrong is dropped, and a decision whose address is not one of
 * the suggestion routes this app has is dropped too (the item is then
 * link-only), so a page can never be made to press some other address.
 */

import { offerDismissed } from "./goalOffers";
import { safeInternalHref } from "./safeExternalUrl";

export interface ImprovementAction {
  label: string;
  path: string;
  body: Record<string, unknown>;
  /** What pressing it does, in one sentence ("" = nothing more to say). */
  note: string;
  /** Two presses: accepting does something at once (starts a run, makes a
   *  tool, rewrites notes). */
  confirm: boolean;
  /** Why it cannot be accepted here ("" = it can). */
  blocked: string;
}

export interface ImprovementDetail {
  mode: "diff" | "text";
  before: string;
  after: string;
  label: string;
  /** The text was cut for the list; the whole of it is where it lives. */
  cut: boolean;
}

export interface ImprovementItem {
  id: string;
  kind: string;
  ref: string;
  title: string;
  about: string;
  why: string;
  evidence: string[];
  createdAt: string;
  detail: ImprovementDetail | null;
  accept: ImprovementAction | null;
  decline: ImprovementAction | null;
  /** Next leaps 03-a: the third answer of a suggestion Iron Jarvis noticed in
   *  your work, "Stop suggesting this kind" (its reject route, `stop_kind`). */
  stop?: ImprovementAction | null;
  home: { href: string; label: string } | null;
  extra: Record<string, unknown>;
}

export interface ImprovementGroup {
  kind: string;
  label: string;
  /** How many are waiting. */
  count: number;
  /** How many of them are in `items`. */
  shown: number;
  /** Intent-first release 6: listed, but waits for nothing (the ways you
   *  ask for things): never counted as waiting. */
  quiet?: boolean;
}

/**
 * 18-a: the result of ONE change the owner accepted (improve/results). Its
 * words are the daemon's, built from the numbers ("Since you accepted this
 * on 12 March, research finished 9 of 10 tasks without help. Before, it was
 * 6 of 10." / "Not enough work yet: 3 of 5 tasks since …"). Shown, never
 * acted on by itself.
 *
 * 18-b: a result that may be making things worse reads "This change may be
 * making things worse: 4 of 10 without help since, 7 of 10 before." and
 * carries its two answers, each the result's OWN route (checked against
 * DECISION_PATHS like any decision): `undo` ("Undo this change"; a working
 * habit's asks twice) and `keep` ("Keep it"). A kind with no way back here
 * carries `cannot` instead of `undo`: "This one can't be undone here." and
 * its own page. Only the owner's press undoes anything.
 */
export interface ChangeResult {
  id: string;
  kind: string;
  title: string;
  words: string;
  /** waiting | not_enough | ready | not_measured */
  state: string;
  /** better | same | worse | "" */
  verdict: string;
  acceptedAt: string;
  home: { href: string; label: string } | null;
  /** 18-b: the result says the change may be making things worse. */
  warning: boolean;
  /** 18-b: Undo this change (null: not offered). */
  undo: ImprovementAction | null;
  /** 18-b: Keep it (null: not offered). */
  keep: ImprovementAction | null;
  /** 18-b: no way back here: the daemon's sentence and the thing's own page. */
  cannot: { words: string; home: { href: string; label: string } | null } | null;
  /** 18-b: the owner undid it (its words say what the undo did). */
  undone: boolean;
}

export interface ImprovementsInbox {
  items: ImprovementItem[];
  groups: ImprovementGroup[];
  total: number;
  /** Kinds whose store could not be read: never shown as "nothing waiting". */
  unreadable: { kind: string; label: string }[];
  /** Problem reports, Phase 1: suggestions left out on purpose (a "fix Iron
   *  Jarvis's own code" task where Self-development cannot run), each with
   *  the daemon's one line. Never counted in `total`. */
  hidden: { kind: string; count: number; words: string }[];
  /** Problem reports Phase 3: problems you sent that this version fixes, each
   *  with the daemon's one line. Shown once: the page then posts
   *  FIXED_SEEN_PATH with their fingerprints. */
  fixed: { fingerprint: string; words: string }[];
  /** 18-a: the results of changes already accepted (they wait for nothing). */
  results: ChangeResult[];
  /** Next leaps 03-d: the kinds of suggestion you stopped, each with Suggest
   *  again (they wait for nothing, so no count holds them). */
  stoppedKinds: StoppedKind[];
}

/** Next leaps 03-d: one kind of suggestion you stopped ("Work that did not
 *  finish") and its Suggest again (its OWN route, `/notices/kinds/{kind}/on`). */
export interface StoppedKind {
  kind: string;
  about: string;
  again: ImprovementAction;
}

/** Next leaps 03-d: "Stop suggesting this kind?", carried by the third No in
 *  a row to one kind (the reject route's `ask_stop`). Its Stop is its OWN
 *  route (`/notices/kinds/{kind}/stop`); Keep suggesting presses nothing. */
export interface AskStop {
  kind: string;
  question: string;
  why: string;
  stop: ImprovementAction;
  keepLabel: string;
}

export const STOPPED_KINDS_TITLE = "Kinds you stopped";
export const KEEP_SUGGESTING = "Keep suggesting";

export const IMPROVEMENTS_PATH = "/improvements";

/** Problem reports Phase 3: the "fixed" lines this page showed. */
export const FIXED_SEEN_PATH = "/problem-reports/fixed/seen";

/** The page's own words. */
export const IMPROVEMENTS_TITLE = "Improvements";
export const IMPROVEMENTS_SUBTITLE =
  "Every suggestion Iron Jarvis is waiting on you to accept or decline, in one place. Nothing here changes anything until you say so.";
export const NOTHING_WAITING_TITLE = "Nothing is waiting for you";
export const NOTHING_WAITING =
  "When Iron Jarvis notices a preference, drafts a skill, or wants to change how an agent works, it is listed here for you to accept or decline.";
export const OFFER_ONLY_NOTE = "This one is answered where it lives.";
export const CUT_NOTE = "Shortened here. Open where it lives to read all of it.";
export const TAKEN_OFF = "Taken off the list.";

/** What to say after an Accept, by kind. */
const ACCEPTED_WORDS: Record<string, string> = {
  preference: "Kept. Iron Jarvis follows it from now on.",
  skill: "Saved as a skill.",
  coach: "The agent's instructions were changed.",
  habit: "Added to that team member's habits.",
  lesson: "Kept. Later coding sessions in that folder read it.",
  session_edit: "The file was changed.",
  memory: "Done. The notes were changed.",
  tool: "The tool was created.",
  wants: "Started. It is running now.",
  // v1.499.0 (leap 3, Phase 3): a name Iron Jarvis noticed in your folders.
  client: "It is a client now. Its page is on Clients, and chats are told about it only in its own folders.",
  // Next leaps 16-a (the route's own note, the status line, wins when it has one).
  meaning_search: "Search by meaning is on.",
  // Next leaps 14-b (the route's own note wins when it has one).
  run_recaps: "Agent runs that finish from now on get a recap.",
  // Next leaps 20-a: something you asked for that Iron Jarvis can't do yet.
  missing: "Kept on this PC as a note for the next version. Nothing was sent anywhere.",
  // Next leaps 20-c: Build it tonight on a kept note (the route's own note wins).
  missing_note: "Queued for tonight. It waits under Fixes to Iron Jarvis itself.",
  // Next leaps 19-b (the route's own note, which names the schedule, wins).
  schedule_offer: "The schedule was made.",
  // The skill tryouts plan, release C (the route's own note, which names the model, wins).
  own_model: "The skill uses your own model now.",
  // Next leaps 03-a: a watcher's files (a run); a Yes that opens a chat
  // says so in the route's own note, which wins.
  noticed: "Started. It is running now.",
  // Next leaps 03-c (the route's own note wins when it has one).
  notice_offer: "It is on. Iron Jarvis looks every few hours.",
};

export function acceptedWords(kind: string): string {
  return ACCEPTED_WORDS[kind] ?? "Accepted.";
}

/**
 * What the suggestion's own route said when it accepted, when it said
 * something ("Team notes are turned off, so no model is shown the habit
 * until you turn them on."). Its words are truer than this page's.
 */
export function answerNote(answer: unknown): string {
  const r = answer && typeof answer === "object" && !Array.isArray(answer) ? (answer as Record<string, unknown>) : null;
  const note = r && typeof r.note === "string" ? r.note.trim() : "";
  return note.slice(0, 400);
}

/** Events after which the list is read again. */
export const IMPROVEMENT_EVENT_TYPES = [
  "coach.proposal",
  "library.proposal",
  "preference.suggested",
  "preference.kept",
  "preference.declined",
  "autonomy.proposed",
  "skill.proposal_created",
  // v1.499.0: a name noticed in your folders, and its answer from anywhere.
  "client.suggested",
  "client.confirmed",
  "client.declined",
  // 17-a: last night's review made suggestions.
  "improvement.night_review",
];

/**
 * The only addresses a decision may be posted to: the suggestion routes this
 * app has, each with ONE id and its own verb. Anything else on the wire is
 * not a decision.
 *
 * The id is letters, digits, `_` and `-` only (every id Iron Jarvis makes
 * is). Not "anything but a slash": a browser reads a backslash as a slash
 * and resolves dot segments, so an id holding backslashes and dots would be
 * posted to another route altogether.
 */
const ID = "[A-Za-z0-9_-]+";
/** v1.499.0: a client's id is narrower still (`client_` and 12 hex, the
 *  daemon's `CLIENT_ID_RE`): a name never fits, so no client's name can
 *  become part of an address this page posts to. */
const CLIENT_ID = "client_[0-9a-f]{12}";
const DECISION_PATHS: RegExp[] = [
  new RegExp(`^/clients/${CLIENT_ID}/(confirm|decline)$`),
  new RegExp(`^/coach/proposals/${ID}/(accept|decline)$`),
  new RegExp(`^/build/library/${ID}/(accept|decline)$`),
  new RegExp(`^/skills/proposals/${ID}/(approve|reject)$`),
  new RegExp(`^/capability/proposals/${ID}/(approve|reject)$`),
  new RegExp(`^/memory/review/${ID}/(approve|dismiss)$`),
  new RegExp(`^/memory/preferences/${ID}/(keep|decline)$`),
  new RegExp(`^/proposals/${ID}/(approve|reject)$`),
  // Next leaps 16-a: search by meaning's own routes (no id: there is one).
  /^\/memory\/meaning\/(choose|decline)$/,
  // Next leaps 14-b: recaps of agent runs, offered once (no id: there is one).
  /^\/work-record\/run-recaps\/(on|decline)$/,
  // Next leaps 03-c: the mail's and the calendar's switch, each offered once.
  /^\/notices\/(mail|calendar)\/(on|decline)$/,
  // Next leaps 03-d: Stop suggesting this kind (the question after the third
  // No in a row) and Suggest again (a kind you stopped).
  /^\/notices\/kinds\/(open_item|stalled_work|new_files|no_reply|coming_up)\/(stop|on)$/,
  // Next leaps 20-a: a thing you asked for that Iron Jarvis can't do yet;
  // 20-c: Build it tonight on one kept as a note for the next version.
  new RegExp(`^/capability/misses/${ID}/(note|decline|build)$`),
  // Next leaps 19-b: an offer to run a repeated task by itself.
  new RegExp(`^/schedules/offers/${ID}/(accept|decline)$`),
  // The skill tryouts plan, release C: use your own model for a skill.
  new RegExp(`^/skills/proposals/${ID}/own-model/(accept|decline)$`),
  // Problem reports 2c: send a problem to the Iron Jarvis team, or Not now.
  /^\/problem-reports\/[0-9a-f]{12}\/(send|dismiss)$/,
  // Next leaps 18-b: Undo this change or Keep it on a result that may be
  // making things worse (the result's id is `<kind>:<ref>`).
  new RegExp(`^/changes/results/(coach|skill|skill_refine|habit|lesson|preference):${ID}/(undo|keep)$`),
  // Next leaps 21-a: Fix it tonight (blocked, in one sentence shown before
  // the press, until its gates are met) and Not now on a fix to Iron Jarvis
  // itself; 21-b: Keep the branch and Throw it away once its night task
  // ended.
  new RegExp(`^/self-fixes/${ID}/(queue|decline|keep|throw-away)$`),
  // Intent-first release 6: a request that went wrong (Keep as a note, Not
  // needed), and Forget on a way you asked (one, or all at once).
  new RegExp(`^/capability/went-wrong/${ID}/(note|decline)$`),
  new RegExp(`^/capability/examples/${ID}/forget$`),
  /^\/capability\/examples\/forget-all$/,
];

/** 21-a: the one address "Copy the report" may read (a GET: it changes
 *  nothing). */
const SELF_FIX_REPORT = new RegExp(`^/self-fixes/${ID}/report$`);

/** 21-a: "Copy the report" on a fix to Iron Jarvis itself, when its address
 *  is the item's own report (null otherwise). */
export function selfFixReport(item: ImprovementItem): { path: string; label: string } | null {
  if (item.kind !== "self_fix") return null;
  const path = text(item.extra.report_path, 300);
  if (!SELF_FIX_REPORT.test(path) || path !== `/self-fixes/${item.ref}/report`) return null;
  return { path, label: text(item.extra.copy_label, 60).trim() || SELF_FIX_COPY };
}

/** 21-a: the press's words when the daemon did not send its own. */
export const SELF_FIX_COPY = "Copy the report";

/** 20-c: the one address "Copy for the makers" may read (a GET: it changes
 *  nothing). */
const NOTE_TEXT = new RegExp(`^/capability/misses/${ID}/note-text$`);

/** 20-c: "Copy for the makers" on a kept note for the next version, when its
 *  address is the note's own (null otherwise). */
export function makersNote(item: ImprovementItem): { path: string; label: string } | null {
  if (item.kind !== "missing_note") return null;
  const path = text(item.extra.note_path, 300);
  if (!NOTE_TEXT.test(path) || path !== `/capability/misses/${item.ref}/note-text`) return null;
  return { path, label: text(item.extra.copy_label, 60).trim() || MAKERS_COPY };
}

/** 20-c: the press's words when the daemon did not send its own. */
export const MAKERS_COPY = "Copy for the makers";

/** H-28: the note for the makers is shown before it can be copied: the
 *  press that shows it (and hides it again), and its words when the daemon
 *  refused (its own sentence is said beside it). */
export const MAKERS_SHOW = "Show the note";
export const MAKERS_HIDE = "Hide the note";
export const MAKERS_NOT_SHOWN = "Could not show the note";

/** 20-c: a kept note for the next version waits for nothing: Copy for the
 *  makers is its use, and Build it tonight (with a source folder named) its
 *  one press. Never "answered where it lives". */
export function isKeptNote(item: ImprovementItem): boolean {
  return item.kind === "missing_note";
}

/** 21-b: a listed item that waits for nothing (a fix to Iron Jarvis itself
 *  queued for tonight, or running): shown with its words and its link, never
 *  counted as waiting and never "answered where it lives". */
export function waitsForNothing(item: ImprovementItem): boolean {
  return item.extra.waits_for_nothing === true;
}

/** 21-b: the one address "Review the change" may open: the fix's own coding
 *  session in Chat › Code. */
const SELF_FIX_REVIEW = new RegExp(`^/chat\\?view=code&session=${ID}$`);

/** 21-b: "Review the change" on a fix whose night task ended: its session,
 *  opened on its Changes pane (null for anything else). */
export function selfFixReview(item: ImprovementItem): { href: string; label: string } | null {
  if (item.kind !== "self_fix" || item.extra.review !== true || !item.home) return null;
  return SELF_FIX_REVIEW.test(item.home.href) ? item.home : null;
}

/** 21-a: the report's text from its route's answer ("" when it is not one). */
export function selfFixReportText(answer: unknown): string {
  const r = record(answer);
  return r && typeof r.text === "string" ? r.text.slice(0, 16_000) : "";
}

/** 19-b: the one address Rehearse may post to (not a decision: it changes
 *  nothing and makes no schedule). */
const REHEARSE_PATH = new RegExp(`^/schedules/offers/${ID}/rehearse$`);

export interface OfferRehearse {
  label: string;
  path: string;
  note: string;
}

/** 19-b: an offer's Rehearse, when its address is the offer's own. */
export function offerRehearse(item: ImprovementItem): OfferRehearse | null {
  if (item.kind !== "schedule_offer") return null;
  const r = record(item.extra.rehearse);
  if (!r) return null;
  const path = text(r.path, 300);
  const label = text(r.label, 60).trim();
  if (!label || !REHEARSE_PATH.test(path)) return null;
  return { label, path, note: text(r.note, 400) };
}

/** 19-b: the offer's newest rehearsal, "" when it was never rehearsed. */
export function offerRehearsalId(item: ImprovementItem): string {
  const id = text(item.extra.rehearsal_id, 80);
  return /^[A-Za-z0-9_-]+$/.test(id) ? id : "";
}

/**
 * Next leaps 03-a: a Yes to "pick it up" starts nothing; its route answers
 * the door to open, a NEW chat in that folder (`/chat?new=1&folder=…`, the
 * folder URL-quoted). Only that one shape is ever opened ("" otherwise).
 */
const NOTICE_DOOR = /^\/chat\?new=1&folder=[A-Za-z0-9%._~-]{1,1200}$/;
/**
 * Next leaps 03-c: a Yes to mail waiting for a reply opens a NEW chat with
 * the request waiting in the box (`/chat?new=1&ask=…`, the words URL-quoted;
 * the chat page fills the box and never sends). Never with a folder too.
 */
const NOTICE_ASK_DOOR = /^\/chat\?new=1&ask=[A-Za-z0-9%._~-]{1,3600}$/;

/**
 * Problem reports 2c: a card's report, word for word (everything that would
 * be sent), and the same text with the link for someone with no GitHub
 * account. "" for any other kind.
 */
export function reportPreview(item: ImprovementItem): string {
  return item.kind === "report" ? text(item.extra.preview, 4000) : "";
}

export function reportCopy(item: ImprovementItem): string {
  return item.kind === "report" ? text(item.extra.copy, 8000) : "";
}

/** Next leaps 20-b: the Directory extensions that can do a missing request
 *  (`inbox/collect.missing_item`: "Here are two extensions that can:"), each
 *  opening its own Connect step. Only an address of this app (a path) is ever
 *  a link; adding one is the Directory's own flow, never a press here. */
export function missingExtensions(item: ImprovementItem): { lead: string; items: { id: string; name: string; href: string }[] } | null {
  if (item.kind !== "missing" || !Array.isArray(item.extra.extensions)) return null;
  const items: { id: string; name: string; href: string }[] = [];
  for (const raw of item.extra.extensions as unknown[]) {
    const r = record(raw);
    if (!r) continue;
    const id = text(r.id, 64);
    const name = text(r.name, 80).trim() || id;
    const href = safeInternalHref(r.href).slice(0, 300);
    if (!id || !href) continue;
    items.push({ id, name, href });
    if (items.length >= 2) break;
  }
  if (items.length === 0) return null;
  const lead = text(item.extra.extensions_lead, 120).trim() || "Here are extensions that can:";
  return { lead, items };
}

/** The only pages Send may open: this repository's issues, on GitHub. */
export const REPORT_PAGE = /^https:\/\/github\.com\/RealDealCPA-VR\/Iron-Jarvis\/issues(?:\/\d+|\/new\?[^\s]*)$/;

/** The page Send's answer says to open, or "" (any other address is never
 *  opened). */
export function reportOpenUrl(answer: unknown): string {
  const r = record(answer);
  const url = r && typeof r.open_url === "string" ? r.open_url : "";
  return REPORT_PAGE.test(url) ? url : "";
}

export function noticeDoor(answer: unknown): string {
  const r = record(answer);
  const door = r && typeof r.door === "string" ? r.door : "";
  return NOTICE_DOOR.test(door) || NOTICE_ASK_DOOR.test(door) ? door : "";
}

/**
 * Next leaps 03-a review: where a waiting suggestion on the Autonomy page
 * came from, in plain words. The engine's own name for it ("notice",
 * "sentinel", "deliberation") is never shown; an unknown one shows nothing.
 */
const SOURCE_WORDS: Record<string, string> = {
  notice: "Noticed in your work",
  sentinel: "Watcher",
  deliberation: "From your goals",
  event: "From something that happened",
};

export function proposalSourceWords(source: unknown): string {
  return typeof source === "string" ? SOURCE_WORDS[source] ?? "" : "";
}

/** How the page goes to a door (a seam a test replaces). */
export const doorNav = {
  go(href: string): void {
    window.location.assign(href);
  },
};

/** The intelligence plan, release 11: an offer whose Accept waits for its
 *  rehearsal (fixed steps run by themselves, so you see them first). */
export function acceptAfterRehearsal(item: ImprovementItem): boolean {
  return item.kind === "schedule_offer" && item.extra.after_rehearsal === true;
}

/** Release 11: a rehearsal report that lets such an Accept be pressed:
 *  finished, nothing refused, nothing that would ask, no question it stopped
 *  at. The daemon checks the same again when Accept is pressed. */
export function rehearsalLetsAccept(
  view: {
    status?: string;
    refused?: unknown[];
    would?: { would?: string }[];
    stopped_words?: string;
    stopped_where?: string;
  } | null,
): boolean {
  if (!view || view.status !== "ready") return false;
  if ((view.refused ?? []).length > 0) return false;
  // Release 11 review: a stop where a step reads what an earlier one writes
  // (06-b's) lets it through; a stop at a question, or one that does not say
  // where, does not.
  if ((view.stopped_words ?? "").trim()) {
    const where = (view.stopped_where ?? "").trim();
    if (!where || where === "would ask you") return false;
  }
  return (view.would ?? []).every((w) => (w.would ?? "run") === "run");
}

export function isDecisionPath(path: string): boolean {
  return DECISION_PATHS.some((rx) => rx.test(path));
}

function text(v: unknown, max = 8000): string {
  return typeof v === "string" ? v.slice(0, max) : "";
}

function record(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function decodeAction(raw: unknown): ImprovementAction | null {
  const r = record(raw);
  if (!r) return null;
  const label = text(r.label, 60).trim();
  const path = text(r.path, 300);
  if (!label || r.method !== "POST" || !isDecisionPath(path)) return null;
  return {
    label,
    path,
    body: record(r.body) ?? {},
    note: text(r.note, 400),
    confirm: r.confirm === true,
    blocked: text(r.blocked, 400),
  };
}

function decodeDetail(raw: unknown): ImprovementDetail | null {
  const r = record(raw);
  if (!r) return null;
  const mode = r.mode === "diff" ? "diff" : r.mode === "text" ? "text" : null;
  const after = text(r.after);
  const before = text(r.before);
  if (!mode || (!after && !before)) return null;
  return { mode, before, after, label: text(r.label, 200), cut: r.cut === true };
}

/** True for a tab, a newline or any other control character. */
function hasControl(s: string): boolean {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c < 32 || c === 127) return true;
  }
  return false;
}

/** An in-app address only: one leading slash, never a scheme or `//host`,
 *  and no backslash or control character anywhere (a browser reads a
 *  backslash as a slash and drops a tab or a newline, so such an address
 *  could leave the app). */
function decodeHome(raw: unknown): { href: string; label: string } | null {
  const r = record(raw);
  if (!r) return null;
  const href = text(r.href, 400);
  if (!href.startsWith("/") || href.startsWith("//") || href.includes("\\") || hasControl(href)) return null;
  return { href, label: text(r.label, HOME_LABEL_CHARS) || "Open where it lives" };
}

/** The longest label an item's own link keeps. Next leaps 20-b: the daemon's
 *  longest is "Open " + a Directory extension's name (at most 80) + " in the
 *  Directory" (`inbox/collect.MISSING_OPEN_EXTENSION`); at 60 the Directory's
 *  "Microsoft 365 (Outlook, Calendar, OneDrive)" read "… in the Dire". */
export const HOME_LABEL_CHARS = 120;

function decodeItem(raw: unknown): ImprovementItem | null {
  const r = record(raw);
  if (!r) return null;
  const id = text(r.id, 200);
  const kind = text(r.kind, 40);
  const title = text(r.title, 400).trim();
  if (!id || !kind || !title) return null;
  return {
    id,
    kind,
    ref: text(r.ref, 200),
    title,
    about: text(r.about, 200),
    why: text(r.why, 1200),
    evidence: Array.isArray(r.evidence)
      ? r.evidence.filter((e): e is string => typeof e === "string" && !!e.trim()).slice(0, 8).map((e) => e.slice(0, 400))
      : [],
    createdAt: text(r.created_at, 40),
    detail: decodeDetail(r.detail),
    accept: decodeAction(r.accept),
    decline: decodeAction(r.decline),
    stop: decodeAction(r.stop),
    home: decodeHome(r.home),
    extra: record(r.extra) ?? {},
  };
}

function count(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v >= 0 ? Math.floor(v) : 0;
}

export function decodeInbox(raw: unknown): ImprovementsInbox {
  const r = record(raw) ?? {};
  const items = (Array.isArray(r.items) ? r.items : [])
    .map(decodeItem)
    .filter((i): i is ImprovementItem => i !== null);
  const groups = (Array.isArray(r.groups) ? r.groups : [])
    .map((g): ImprovementGroup | null => {
      const o = record(g);
      const kind = o ? text(o.kind, 40) : "";
      if (!o || !kind) return null;
      const group: ImprovementGroup = { kind, label: text(o.label, 80) || kind, count: count(o.count), shown: count(o.shown) };
      if (o.quiet === true) group.quiet = true;
      return group;
    })
    .filter((g): g is ImprovementGroup => g !== null);
  const unreadable = (Array.isArray(r.unreadable) ? r.unreadable : [])
    .map((u) => {
      const o = record(u);
      const kind = o ? text(o.kind, 40) : "";
      return o && kind ? { kind, label: text(o.label, 80) || kind } : null;
    })
    .filter((u): u is { kind: string; label: string } => u !== null);
  const hidden = (Array.isArray(r.hidden) ? r.hidden : [])
    .map((h) => {
      const o = record(h);
      const kind = o ? text(o.kind, 40) : "";
      const words = o ? text(o.words, 240) : "";
      return o && kind && words ? { kind, count: count(o.count), words } : null;
    })
    .filter((h): h is { kind: string; count: number; words: string } => h !== null && h.count > 0);
  const fixed = (Array.isArray(r.fixed) ? r.fixed : [])
    .map((f) => {
      const o = record(f);
      const fingerprint = o ? text(o.fingerprint, 12) : "";
      const words = o ? text(o.words, 300) : "";
      return o && /^[0-9a-f]{12}$/.test(fingerprint) && words ? { fingerprint, words } : null;
    })
    .filter((f): f is { fingerprint: string; words: string } => f !== null);
  const stoppedKinds = (Array.isArray(r.stopped_kinds) ? r.stopped_kinds : [])
    .map((k): StoppedKind | null => {
      const o = record(k);
      const kind = o ? text(o.kind, 40) : "";
      const again = o ? decodeAction(o.again) : null;
      if (!o || !kind || !again || again.path !== `/notices/kinds/${kind}/on`) return null;
      return { kind, about: text(o.about, 120).trim() || kind, again };
    })
    .filter((k): k is StoppedKind => k !== null);
  return {
    items, groups, total: count(r.total), unreadable, hidden, fixed, results: decodeResults(r.results), stoppedKinds,
  };
}

/** Next leaps 03-d: the question a No's answer carries ("Stop suggesting
 *  this kind?"), or null (its Stop must be that kind's own stop route). */
export function askStopOf(answer: unknown): AskStop | null {
  const r = record(answer);
  const a = r ? record(r.ask_stop) : null;
  if (!a) return null;
  const kind = text(a.kind, 40);
  const stop = decodeAction(a.stop);
  const question = text(a.question, 120).trim();
  if (!kind || !question || !stop || stop.path !== `/notices/kinds/${kind}/stop`) return null;
  const keep = record(a.keep);
  return {
    kind,
    question,
    why: text(a.why, 240).trim(),
    stop,
    keepLabel: (keep ? text(keep.label, 60).trim() : "") || KEEP_SUGGESTING,
  };
}

// --------------------------------------------------------------------------- //
// 18-a: THE RESULTS OF CHANGES YOU ACCEPTED (improve/results). A second part
// of the page, under the waiting suggestions: each change the owner accepted
// (an agent's instructions, a new or improved skill, a working habit) with
// its before and after in the daemon's own words. Read with the list (no
// read of its own, no clock). 18-b: a result that may be making things worse
// has two answers, Undo this change and Keep it, each the result's own route;
// nothing else here changes anything.
// --------------------------------------------------------------------------- //

export const RESULTS_TITLE = "Results of changes you accepted";
export const RESULTS_NOTE = "Counted from Iron Jarvis's own records: the work before and after each change.";
/** Results drawn at most (the daemon sends 30 at most). */
export const RESULTS_MAX = 30;

/** 18-b: the result's `cannot` ("This one can't be undone here." and its
 *  own page), or null. */
function decodeCannot(raw: unknown): ChangeResult["cannot"] {
  const r = record(raw);
  const words = r ? text(r.words, 200).trim() : "";
  return r && words ? { words, home: decodeHome(r.home) } : null;
}

function decodeResult(raw: unknown): ChangeResult | null {
  const r = record(raw);
  if (!r) return null;
  const id = text(r.id, 200);
  const title = text(r.title, 400).trim();
  const words = text(r.words, 600).trim();
  if (!id || !title || !words) return null;
  // 18-b: an answer only while the warning shows, and only to the result's
  // own address (decodeAction drops any other).
  const warning = r.warning === true;
  return {
    id,
    kind: text(r.kind, 40),
    title,
    words,
    state: text(r.state, 20),
    verdict: text(r.verdict, 20),
    acceptedAt: text(r.accepted_at, 40),
    home: decodeHome(r.home),
    warning,
    undo: warning ? ownAnswer(decodeAction(r.undo), id, "undo") : null,
    keep: warning ? ownAnswer(decodeAction(r.keep), id, "keep") : null,
    cannot: warning ? decodeCannot(r.cannot) : null,
    undone: r.undone === true,
  };
}

/** 18-b: a result's answer only when it is THIS result's own route (never
 *  another result's address carried on this one). */
function ownAnswer(action: ImprovementAction | null, id: string, verb: "undo" | "keep"): ImprovementAction | null {
  return action && action.path === `/changes/results/${id}/${verb}` ? action : null;
}

/** 18-b: what the page says when a result's answer took and the route said
 *  nothing of its own. */
export const RESULT_ANSWERED = "Done.";

/** 18-b: what Undo this change or Keep it did, in the route's own words
 *  ("Put back the instructions Research had before you accepted this on 12
 *  March. …"). */
export function resultAnswerWords(answer: unknown): string {
  const r = record(answer);
  const words = r && typeof r.words === "string" ? r.words.trim() : "";
  return words.slice(0, 600) || RESULT_ANSWERED;
}

/** The results on the wire, defensively: a row without its words is dropped
 *  (never a number made up here), at most {@link RESULTS_MAX}. */
export function decodeResults(raw: unknown): ChangeResult[] {
  return (Array.isArray(raw) ? raw : [])
    .map(decodeResult)
    .filter((x): x is ChangeResult => x !== null)
    .slice(0, RESULTS_MAX);
}

/**
 * An offer to stop asking that this browser answered "Not now" on the
 * Autonomy page is not waiting any more (that answer lives in this browser,
 * so the daemon cannot know it).
 */
export function stillWaiting(item: ImprovementItem): boolean {
  if (item.kind !== "unasked") return true;
  const goal = typeof item.extra.goal_id === "string" ? item.extra.goal_id : "";
  const tool = typeof item.extra.tool === "string" ? item.extra.tool : "";
  const hash = typeof item.extra.args_hash === "string" ? item.extra.args_hash : "";
  if (!goal || !tool) return true;
  return !offerDismissed(goal, tool, hash);
}

/**
 * The page's groups: the daemon's order, each with its items; a kind this
 * browser has nothing left to show for is left out, and its count is the
 * daemon's count minus what this browser set aside.
 */
export function groupsToShow(
  inbox: ImprovementsInbox,
  gone: ReadonlySet<string>,
): {
  kind: string;
  label: string;
  items: ImprovementItem[];
  more: number;
  quiet: boolean;
  count: number;
  /** 21-b: how many of this group wait for an answer (drawn or not). */
  waiting: number;
}[] {
  return inbox.groups
    .map((g) => {
      const mine = inbox.items.filter((i) => i.kind === g.kind);
      const items = mine.filter((i) => !gone.has(i.id) && stillWaiting(i));
      // Everything that waits and is not drawn here: past the list's bound,
      // or an item this page could not read.
      // Release 6: a quiet group's "Forget all" line is not one of the
      // things it counts. 21-b: nor is an item that waits for nothing (the
      // daemon's count leaves it out too).
      const quiet = g.quiet === true;
      const counted = mine.filter((i) => !(quiet && i.extra.all === true) && !waitsForNothing(i)).length;
      const more = Math.max(0, g.count - counted);
      const waiting = items.filter((i) => !waitsForNothing(i)).length + more;
      return { kind: g.kind, label: g.label, items, more, quiet, count: g.count, waiting };
    })
    .filter((g) => g.items.length > 0 || g.more > 0);
}

/** "3 suggestions are waiting" (never "1 suggestions"). */
export function waitingWords(n: number): string {
  if (n <= 0) return "";
  return n === 1 ? "1 suggestion is waiting for you." : `${n} suggestions are waiting for you.`;
}

// --------------------------------------------------------------------------- //
// 17-a: THE NIGHT REVIEW (improve/night_review). `GET /improvements/night`
// says two things, each only when it is true: the ONE-TIME OFFER (D-17.1:
// nothing runs until the owner says yes; the answer is the setting itself,
// saved through PUT /settings, so it has Undo), and LAST NIGHT'S LINE
// ("From last night's review: 3" while 3 of its suggestions still wait, or
// "Skipped: ..." when only the owner can change why it made nothing). A
// suggestion the review made carries its reason on `extra.night`.
// --------------------------------------------------------------------------- //

export const NIGHT_REVIEW_PATH = "/improvements/night";
/** The setting the offer answers (Settings › Memory & you › Night review). */
export const NIGHT_REVIEW_SETTING = "night_review";
export const NIGHT_OFFER_TITLE = "Let Iron Jarvis review each day at night?";
export const NIGHT_OFFER_YES = "Turn on the night review";
export const NIGHT_OFFER_NO = "No thanks";
export const NIGHT_OFFER_ON = "The night review is on. Its suggestions will wait here in the morning.";
export const NIGHT_OFFER_OFF = "The night review stays off. You can turn it on in Settings › Memory & you.";
/** The reason line on a suggestion the review made. */
export const NIGHT_WHY_PREFIX = "From the night review: ";

export interface NightOffer {
  requests: number;
  /** "up to 6 requests a night on your plan" (the daemon's words). */
  words: string;
}

export interface NightLine {
  night: string;
  state: string;
  made: number;
  waiting: number;
  skippedWhy: string;
  needsYou: boolean;
  /** The one line the page shows ("" = show none). */
  line: string;
}

export interface NightReview {
  offer: NightOffer | null;
  night: NightLine | null;
}

/** The offer's words, with the daemon's own cost words in them. */
export function nightOfferWords(offer: NightOffer): string {
  return (
    "While your PC has nothing else to do at night, Iron Jarvis looks at what went wrong during the day " +
    `and leaves suggestions here for you to accept or decline. It uses ${offer.words}, only on a plan, ` +
    "this PC or your network, never a model that bills per use, and only while each account is under " +
    "70% of its limits. Nothing changes until you accept a suggestion."
  );
}

export function decodeNightReview(raw: unknown): NightReview {
  const r = record(raw) ?? {};
  const o = record(r.offer);
  const offerWords = o ? text(o.words, 120).trim() : "";
  const offer = o && offerWords ? { requests: count(o.requests), words: offerWords } : null;
  const n = record(r.night);
  const line = n ? text(n.line, 400).trim() : "";
  const night =
    n && line
      ? {
          night: text(n.night, 20),
          state: text(n.state, 20),
          made: count(n.made),
          waiting: count(n.waiting),
          skippedWhy: text(n.skipped_why, 400),
          needsYou: n.needs_you === true,
          line,
        }
      : null;
  return { offer, night };
}

/** Why the night review made this suggestion ("" = it did not). */
export function nightWhy(item: ImprovementItem): string {
  const n = record(item.extra.night);
  const why = n ? text(n.why, 600).trim() : "";
  return why ? `${NIGHT_WHY_PREFIX}${why}` : "";
}
