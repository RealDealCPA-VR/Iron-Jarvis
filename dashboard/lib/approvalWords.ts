/**
 * ONE SET OF APPROVAL WORDS (v1.352.0, product-readiness G24/G25).
 *
 * Every place that answers an ask (the chat card, the session page, a
 * project's paused task, the mission screen, the bell) offers the same three
 * answers in the same words: "Allow once", "Allow for this chat" or "Allow
 * for this run" (the answer the daemon calls `conversation`: the rest of THIS
 * chat, or the rest of THIS agent run), and "Deny". Before this file the bell
 * said "Approve once", the mission screen "Allow for this task" and
 * "Decline", and the session page offered "Allow for this conversation" on an
 * agent run that has no conversation.
 *
 * DEPENDENCY-FREE on purpose (like lib/toolWords): the bell is on every page
 * and must not pull the chat card (ApprovalPreview, the diff renderer) into
 * every page's bundle. `components/chat/ApprovalCard` re-exports these, so
 * "the card's labels" and "these labels" are one thing.
 *
 * The answer VALUES posted to `POST /chat/approvals/{id}` are unchanged
 * (once | conversation | deny | tab | always): rename a word freely, never a
 * value.
 */

import { EXIT_PLAN_TOOL, PLAN_TOOL, toolWords } from "@/lib/toolWords";
import { REMOTE_KIND, remoteTaskSubject } from "@/lib/remoteTask";
import { APP_KIND, APP_LABELS, appTaskSubject } from "@/lib/appTasks";

/** The narrow answer: this one call. */
export const ALLOW_ONCE = "Allow once";

/** v1.402.0: a Build session's plan door — Allow approves the plan AND
 *  starts the work (the daemon carries it out by itself once the plan turn
 *  ends). The value posted is still `once`. */
export const ALLOW_AND_RUN = "Allow and run";

/** v1.402.0: the plan door's one sentence (what Allow and Deny do). */
export const PLAN_RUN_SENTENCE =
  "Nothing changes until you answer. “Allow and run” approves this plan and Iron Jarvis starts carrying it out at once, with no message from you; Deny keeps it planning.";

/** The refusal. The assistant (or the run) is told the user declined. */
export const DENY = "Deny";

/** Next leaps 35-a (review round 1): "Let Jarvis read windows of <program>?"
 *  is answered for THAT PROGRAM and the answer is kept (Allow: it may read
 *  the program from now on; No: switched off), so its buttons and its
 *  sentence never say "once". Changed under Settings › Permissions & ledger ›
 *  Programs. The values posted are unchanged (`once` / `deny`). */
export const ALLOW_PROGRAM = "Allow";
export const DENY_PROGRAM = "No";
export const PROGRAM_SENTENCE =
  "The turn is paused until you answer. “Allow” lets Jarvis read this program’s windows from now on, without asking again; “No” switches it off. Either answer is kept for this program.";
/** Next leaps 35-b: "Let Jarvis act in windows of <program>?" is the same
 *  kept answer, asked separately from reading (D-35.2): Allow lets Jarvis
 *  act from now on; No keeps it to reading. Same buttons, same values. */
export const PROGRAM_ACT_SENTENCE =
  "The turn is paused until you answer. “Allow” lets Jarvis press, type and choose in this program’s windows from now on, without asking again; “No” keeps it to reading. Either answer is kept for this program.";

/** A browser page action, for its tab (the chat card only). */
export const ALLOW_TAB = "Allow for this tab";

/** A standing grant on the EXACT arguments (offered only by the daemon). */
export const ALWAYS_EXACT = "Always allow exactly this";

/** v1.505.0 (north-star 5.2, D10): "Always" on a schedule's or a workflow's
 *  run keeps the grant ON that schedule / workflow (the daemon's
 *  `always_scope`), and the button says where. Its row on the Schedules /
 *  Workflows page lists it with a Remove press. */
export const ALWAYS_SCHEDULE = "Always for this schedule";
export const ALWAYS_WORKFLOW = "Always for this workflow";
/** Leap 05-a: a rule's run keeps its "Always" on the RULE. */
export const ALWAYS_RULE = "Always for this rule";

/** Where the daemon keeps an "Always" it names (core/grants
 *  PLACED_ALWAYS_SCOPES): only these say so. */
export type AlwaysScope = "schedule" | "workflow" | "rule";

/** The daemon's `always_scope`, or null for anything else (absent, unknown). */
export function alwaysScopeOf(raw: unknown): AlwaysScope | null {
  return raw === "schedule" || raw === "workflow" || raw === "rule" ? raw : null;
}

/** The "Always" button's words: the place when the daemon named one, else
 *  the v1.299.0 words. */
export function alwaysLabel(raw: unknown): string {
  const scope = alwaysScopeOf(raw);
  if (scope === "schedule") return ALWAYS_SCHEDULE;
  if (scope === "workflow") return ALWAYS_WORKFLOW;
  if (scope === "rule") return ALWAYS_RULE;
  return ALWAYS_EXACT;
}

/** The page whose row lists a placed "Always" (its Remove press). A rule's
 *  "Always" is listed with every other on the Autonomy page (its own row on
 *  Rules comes with 05-c), and goes with the rule when it is removed. */
export function alwaysPage(scope: AlwaysScope): string {
  if (scope === "rule") return "Autonomy";
  return scope === "schedule" ? "Schedules" : "Workflows";
}

/** v1.433.0 (A16): the one line on a card for a tool that is new (or
 *  changed) in its app since the user added the app — the daemon's
 *  `quarantined: true` (mcp/manifest.py holds both). Such a card never
 *  offers "Always". It names the APP as what the person added: they never
 *  added the tool. */
export const QUARANTINED_LINE =
  "This tool is new or changed in its app since you added the app. Check it before you allow it.";

/** Where the wider answer applies: the open chat, or the agent run that
 *  asked (the session page, a project's task, the mission screen, the bell). */
export type ApprovalScope = "chat" | "run" | "session";

/** "Allow for this chat" / "Allow for this run": the daemon's `conversation`
 *  answer, named for where it applies. */
export function scopeLabel(scope: ApprovalScope): string {
  // v1.369.0: a Build session's card (the daemon's `conversation` answer
  // keeps the grant on the session).
  if (scope === "session") return "Allow for this session";
  return scope === "run" ? "Allow for this run" : "Allow for this chat";
}

/** The scope's own noun, for the card's explanation ("this chat" / "this run"). */
export function scopeNoun(scope: ApprovalScope): string {
  if (scope === "session") return "this session";
  return scope === "run" ? "this run" : "this chat";
}

/**
 * v1.417.0 (C1.7): does the daemon read EVERY answer to this ask as "once"?
 * Then the card offers "Allow once" and "Deny" only — a wider button
 * ("Allow for this chat|run|session", "Allow for this tab", "Always") would
 * promise a grant the daemon never writes. True for:
 *  - a once-only card (`onceOnly`: a local-only chat's reaching-out tool, a
 *    safety card with a `once_reason`);
 *  - the two plan doors, known by their names (a listing row carries no
 *    flags): `approve_plan` and a Build session's `exit_plan_mode`;
 *  - a PRICED card (`costNote`, a spend check's quote): the daemon reads a
 *    wider answer to a spend as once (src/iron_jarvis/daemon/routes/chat.py,
 *    the spend-check branch), so "Allow for this session" was a lie there.
 *    (An agent run's ask — src/iron_jarvis/agents/runtime.py — does keep a
 *    "conversation" grant, but its spend check is read before any grant, so
 *    that grant never skips the next priced ask either: the button would
 *    still promise "stops asking" falsely.)
 */
export function answersOnlyOnce(a: {
  tool?: string;
  onceOnly?: boolean;
  costNote?: string;
}): boolean {
  if (a.onceOnly === true) return true;
  if (a.tool === PLAN_TOOL || a.tool === EXIT_PLAN_TOOL) return true;
  return typeof a.costNote === "string" && a.costNote.trim() !== "";
}

/** v1.417.0 (C1.7): who is asking, as the card's sentence subject. Iron
 *  Jarvis's own checks (the finish check re-running the tests, a project's
 *  checker) say so; everything else is "The assistant", as before. */
export function askerSubject(asker: unknown): string {
  return asker === "iron_jarvis" ? "Iron Jarvis" : "The assistant";
}

/** The card's labels, in one object, for any surface that lists them. */
export const APPROVAL_LABELS = {
  once: ALLOW_ONCE,
  chat: scopeLabel("chat"),
  run: scopeLabel("run"),
  tab: ALLOW_TAB,
  always: ALWAYS_EXACT,
  deny: DENY,
} as const;

/**
 * What the action does, completing "… wants to …": the tool's plain words
 * ("save a file") when lib/toolWords knows the tool, else "run <id>" (the
 * chat card's own fallback). Never invented words for a tool nobody
 * described. The raw id stays in a `title` wherever this is shown.
 */
export function askPhrase(tool: string): string {
  const id = (tool || "").trim();
  return toolWords(id) ?? `run ${id || "a tool"}`;
}

/**
 * CAN IT BE UNDONE (G25). The daemon puts `reversible` on the ask: `true`
 * for a tool that keeps an inverse (a file save in the undo journal, a
 * settings change), `false` for one that does not (a sent message, a
 * command, a browser click, a paid generation, any app tool, any tool that
 * never said). It is ABSENT for a read-only tool and for a name the registry
 * does not hold (the plan approval): there is nothing to undo, so the card
 * says nothing about undo. "May" because an undeclared tool defaults to not
 * undoable, which is the safe side, not a proven fact.
 */
export function undoLine(reversible: unknown): string | null {
  if (reversible === true) return "You can undo this.";
  if (reversible === false) return "This may not be undoable.";
  return null;
}

/** The kinds of run whose origin suffix is a NAME the user gave it
 *  ("schedule:nightly-brief"). The rest carry an internal id, never shown. */
const NAMED_RUN_KINDS: ReadonlySet<string> = new Set(["schedule", "reflex", "sentinel"]);

/**
 * WHO IS ASKING, as the subject of the bell's sentence: "Your nightly-brief
 * run" for a schedule, "Your objective" for a mission's coordinator, "A
 * teammate on your objective", "A task from desk" for a task another Jarvis
 * sent (v1.357.0, the canon's words: VOCABULARY.md), else "An agent run".
 * Read from `Session.origin` (the same values OriginChip reads); an origin
 * with no name worth saying is the plain "An agent run", never a guessed one.
 */
export function runSubject(origin: string | null | undefined): string {
  const value = (origin || "").trim();
  if (value === "job:mission") return "Your objective";
  if (value === "job:mission-member") return "A teammate on your objective";
  // v1.372.0: a helper agent a Build session started (harness/helpers).
  if (value === "job:build-helper") return "A helper in your coding session";
  const i = value.indexOf(":");
  if (i > 0) {
    const kind = value.slice(0, i).trim();
    const name = value.slice(i + 1).trim();
    if (kind === REMOTE_KIND) return remoteTaskSubject(name);
    // Next leaps 44-a: "A task from Claude desktop" (`app:<app>`).
    if (kind === APP_KIND && name in APP_LABELS) return appTaskSubject(name);
    if (NAMED_RUN_KINDS.has(kind) && name) return `Your ${name} run`;
  }
  return "An agent run";
}

/** The bell's whole ask sentence: "Your nightly-brief run wants to save a
 *  file". A plan ask has its own words. */
export function askSentence(origin: string | null | undefined, tool: string): string {
  return `${runSubject(origin)} wants to ${askPhrase(tool)}`;
}

/** What the bell says after an answer landed, for a few seconds, before the
 *  row leaves (the run goes on either way: a denied call is refused, and the
 *  agent is told). Plain sentences, no dash asides (the calm copy rule). */
export function answeredLine(decision: "approved" | "denied"): string {
  return decision === "denied" ? "Denied. That action will not run." : "Approved. The run continues";
}

/** How long the bell keeps the "Approved" / "Denied" line before the row
 *  leaves. */
export const ANSWERED_LINGER_MS = 4000;

/** A "no" that tells the model what to do instead (v1.417.0 C4.1 in Build ›
 *  Code; v1.448.0 Wave A on the chat's own card). The words are ONE
 *  definition: Build › Code's CodeAskCard re-exports them from here. */
export const REDIRECT_WORDS = "No, tell it what to do instead";

/** v1.448.0 (Wave A, A3): the redirect field's name and placeholder on the
 *  chat's approval card. The words go out as the user's next words to the
 *  reply the moment the Deny has landed. */
export const REDIRECT_FIELD_LABEL = "What it should do instead";
export const REDIRECT_PLACEHOLDER = "Tell it what to do instead…";
