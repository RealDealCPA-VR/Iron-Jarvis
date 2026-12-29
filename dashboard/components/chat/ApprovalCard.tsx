"use client";

// The mid-turn permission ask (v1.187.0) — the card a PAUSED chat turn renders
// while the daemon holds a tool call and waits for the user's decision.
//
// This is the piece that turns "silently denied with a footnote" into
// ask-then-proceed. The daemon emits an `approval` SSE frame and blocks the
// call; this card shows WHAT wants to run — for `shell` that means the exact
// command, verbatim, because approving a command you cannot read is not a
// decision — and POSTs exactly one decision back. `approval_resolved` (or the
// stream ending) clears it.
//
// THE THREE ANSWERS MEAN DIFFERENT THINGS and the card says so rather than
// leaving it to hover text:
//   Allow once             this call only; the next call asks again.
//   Allow for this chat    (the `conversation` answer; "Allow for this run"
//                          on an agent run's ask, v1.352.0)
//                          the rest of this turn is granted server-side, and
//                          `onConversation` hands the tool to the composer's
//                          armed set so LATER turns arm it via the existing
//                          "+"-menu machinery — one grant store, not two.
//   Deny                   refuses. The daemon still records the refusal in
//                          the ledger as the user's decision (deny_reason),
//                          so "the user said no" is a fact the app remembers,
//                          not a call that never happened.
//
// ONE CARD FOR A BATCH (v1.247.0): when one step asks for several calls that
// need the same permission ("rename_real_file × 8"), the daemon files ONE ask
// carrying `count` and up to three example argument sets. "Allow these N"
// runs exactly those calls; Deny refuses all of them.
//
// WAITING, NOT EXPIRING (v1.247.0): `timeoutS === 0` means the daemon waits
// until the user answers — so the card says so and shows no countdown. A
// positive value (an unattended door) is named once, never ticked.
//
// ALWAYS, EXACTLY THIS (v1.299.0): when the ask carries `can_always`, a fourth
// answer runs this call AND writes a standing grant keyed on the EXACT
// arguments (`args_hash`) in the run's scope — goal, agent, project or chat —
// for 30 days. "Always allow shell" would be a blank cheque; "always allow
// `git status` here" is a decision. The button exists ONLY when the daemon
// offered it: an older daemon never sent the field and sees today's card.
// The grant is visible and revocable on the Autonomy page (StandingGrants).
//
// ONCE ONLY (v1.332.0): in a "local only" chat a tool that reaches past this PC
// asks on every call, so its card (`onceOnly`) offers Allow once and Deny and
// nothing wider (no tab, no conversation, no Always), with one quiet line that
// says why. The daemon reads any wider answer as once anyway.
//
// A PLAN TO APPROVE (v1.350.0): the optional plan ask (tool `approve_plan`,
// args `{steps}`) is once-only too, known by its name on every surface, and
// says what each answer does to the plan instead of the local-only line.
//
// WHAT IT COSTS (v1.346.0): a call that spends money (media generation) asks
// with `costNote` — the daemon's own words for the quote ("Generate 1 image on
// Pixio for 12 credits (your price)"). The card shows it as ONE quiet line in
// the local-only line's style, right under what will run, and nothing else
// about the card changes: a card with no quote is byte-for-byte today's.
//
// SEE IT BEFORE YOU ALLOW IT (v1.348.0): what will run is drawn by
// components/chat/ApprovalPreview (ideas from 21st.dev agent-elements' Bash
// and Edit approval footers, MIT; no code taken) as a quiet block inside this
// card, never a second card: a file edit is a compact diff, a file write its
// first lines, a command one "$ <command>" line, verbatim and whole, and any
// other argument a tidy `key: value` line (nested values summarised, long
// text cut with "Show in full"; a path is never cut). It draws the REDACTED
// arguments the approval frame carries and nothing more. The buttons, their
// words, ids and the dock's keys are unchanged.
//
// ONE SET OF WORDS (v1.352.0, G24): the answers are named in lib/approvalWords
// and re-exported from here, so the bell and the mission screen say exactly
// what this card says. The wider answer is named for WHERE it applies: "Allow
// for this chat" on a chat's card (docked, or with a composer to arm), "Allow
// for this run" on an agent run's ask (the session page, a project's paused
// task) — an agent run has no conversation. The posted value is still
// `conversation`.
//
// CAN IT BE UNDONE (v1.352.0, G25): the daemon says whether the tool keeps an
// inverse (`reversible`), and the card says it in ONE quiet line under what
// will run: "You can undo this." or "This may not be undoable." A read-only
// tool, and the plan ask, get no line: there is nothing to undo.
//
// WHY, WHO, AND BUTTONS THAT DO WHAT THEY SAY (v1.417.0, fix plan C1.7):
//   - The daemon's `approval` frame carries `why` (one sentence: the
//     once-only reason, "not in this chat's grants", an automatic rule's
//     words under Accept edits / Auto) and `asker` ("model" | "iron_jarvis").
//     With `why` the card is the COMPACT one: who wants to do what (the raw
//     tool id only in a `title`; an unknown tool keeps "run <id>"), the
//     preview, the cost, ONE explanatory line (the why, with the undo verdict
//     and a real deadline after it; a plan door keeps its own sentence, which
//     says what Allow does), and the buttons (what the wider answers cover is
//     in their `title`). Without `why` (an older daemon, a listing row) the
//     card is the one above, byte for byte (pinned by
//     __tests__/approval-card-why-v1417).
//   - `asker === "iron_jarvis"` (Iron Jarvis's own finish-check re-run, a
//     project's checker): "Iron Jarvis wants to …", in either layout.
//   - lib/approvalWords.answersOnlyOnce: a card the daemon answers ONCE
//     whatever the button (once-only, a plan door, a PRICED call) offers
//     Allow once and Deny only. A priced card used to offer "Allow for this
//     session" while the daemon read it as once.

import { useEffect, useRef, useState } from "react";
import { ApprovalPreview } from "@/components/chat/ApprovalPreview";
import { CouncilStartCard } from "@/components/council/CouncilStartCard";
import { MergeAskCard } from "@/components/chat/MergeAskCard";
import { MERGE_CARD_WHY } from "@/lib/mergeAny";
import { AskCodeNames } from "@/components/chat/SendToComputer";
import { SEND_TO_COMPUTER_TOOL } from "@/lib/handOver";
import { Markdown } from "@/components/Markdown";
import { LoaderInline } from "@/components/ui";
import { post } from "@/lib/api";
import { exampleValue } from "@/lib/approvalPreview";
import {
  ALLOW_AND_RUN,
  ALLOW_ONCE,
  ALLOW_PROGRAM,
  ALLOW_TAB,
  ALWAYS_EXACT,
  alwaysLabel,
  alwaysPage,
  alwaysScopeOf,
  answersOnlyOnce,
  askerSubject,
  DENY,
  DENY_PROGRAM,
  PLAN_RUN_SENTENCE,
  PROGRAM_ACT_SENTENCE,
  PROGRAM_SENTENCE,
  QUARANTINED_LINE,
  REDIRECT_FIELD_LABEL,
  REDIRECT_PLACEHOLDER,
  REDIRECT_WORDS,
  scopeLabel,
  scopeNoun,
  undoLine,
  type ApprovalScope,
} from "@/lib/approvalWords";
import { EXIT_PLAN_TOOL, isBuiltinBrowserTool, isDesktopActingTool, PLAN_TOOL, toolWords } from "@/lib/toolWords";
import type { PendingApproval } from "@/lib/useChatStream";
import { ShieldQuestion } from "lucide-react";

// The card's labels ARE the app's approval words: one definition, read by
// every answering surface (the bell imports lib/approvalWords directly, so it
// never pulls this card into every page).
export {
  ALLOW_ONCE,
  ALLOW_TAB,
  ALWAYS_EXACT,
  APPROVAL_LABELS,
  DENY,
  scopeLabel,
  undoLine,
  type ApprovalScope,
} from "@/lib/approvalWords";

/** The ask as this card reads it: the stream's pending approval, plus the
 *  daemon's `reversible` flag (G25; absent on an older daemon and for a
 *  read-only tool). */
/** Next leaps 20-b: the extension a card asks to use in this chat. */
export type UseExtension = NonNullable<PendingApproval["useExtension"]>;

export type ApprovalAsk = PendingApproval & {
  reversible?: boolean;
  /** v1.505.0 (D10): where "Always" keeps the grant, when the daemon names
   *  the place (`always_scope`: "schedule" | "workflow"). Absent = the
   *  v1.299.0 words, byte for byte. */
  alwaysScope?: string;
};

/** One example call of a batch, on one compact line. Strings are verbatim (a
 *  path is the record); a nested value is summarised, never raw JSON. */
function ExampleLine({ args }: { args: Record<string, unknown> }) {
  const text = Object.entries(args)
    .map(([k, v]) => `${k}: ${exampleValue(v)}`)
    .join(" · ");
  // v1.329.0 (G2): a call with no arguments says so in a word, never a bare
  // dash the user has to decode.
  return (
    <p className="break-all font-mono text-[11px] text-zinc-400">
      {text || <span className="font-sans text-zinc-500">(empty)</span>}
    </p>
  );
}

/** v1.417.0: the plan ask's own sentence on the compact card (the same words
 *  the full card's explanation uses). */
const PLAN_ASK_SENTENCE =
  "No step runs until you answer. “Allow once” lets it follow this plan; Deny ends the run before any step runs.";

/** Next leaps 23-c: the one line under the council's start card when it is
 *  asked in chat (the card itself says every seat and what it costs). */
export const COUNCIL_CARD_WHY = "“Allow once” starts the council exactly as this card shows; Deny starts nothing.";

/** "Waiting for you" in the words the daemon's wait actually has. */
export function waitingLine(timeoutS: number | undefined): string {
  if (timeoutS === 0) return "Waiting for you. Nothing runs until you answer.";
  if (typeof timeoutS === "number" && timeoutS > 0) {
    const mins = Math.round(timeoutS / 60);
    const span = mins >= 1 ? `${mins} min` : `${timeoutS} s`;
    return `Waiting for you. If nobody answers within ${span}, it is not run.`;
  }
  return "Waiting for you.";
}

export function ApprovalCard({
  approval,
  onConversation,
  docked = false,
  scope,
  planText,
  onRedirect,
  who,
  onAnswered,
}: {
  approval: ApprovalAsk;
  /** Called on "Allow for this chat" so the page adds the tool to the
   *  composer's armed set — the persistence half of that button's promise.
   *  Next leaps 20-b: on a card that asks to use an extension in this chat,
   *  `extension` names it ({id, name}), and the page turns it on for the
   *  chat instead. Any other card calls it with the tool ALONE (one
   *  argument, as before). */
  onConversation?: (tool: string, extension?: UseExtension) => void;
  /** Calm chat W1-6 (v1.326.0): drawn in the composer's place. The dock's
   *  own card (components/chat/DockAsk) is the box, so the card drops its
   *  own border and tint and keeps only its padding. */
  docked?: boolean;
  /** v1.352.0 (G24): where the wider answer applies. Unset = a chat's card
   *  when it is docked or has a composer to arm (`onConversation`), else an
   *  agent run's ask (the session page, a project's paused task). */
  scope?: ApprovalScope;
  /** v1.369.0: a Build session's plan door (`exit_plan_mode`) whose call
   *  carries no plan: the reply the user read above the card IS the plan,
   *  shown here so the card says what Allow approves. */
  planText?: string;
  /** v1.448.0 (Wave A, A3): "No, tell it what to do instead" — the card
   *  DENIES the call and then hands these words to the page, which sends
   *  them as the user's next words to the reply (a steer note while it
   *  runs, a message once it ended). Offered only on the COMPACT card (one
   *  with `why`) and only when a page is there to send them. */
  onRedirect?: (words: string) => void | Promise<void>;
  /** v1.449.0 (plan 0h.5 item 17): WHO wants it, by name, when the surface
   *  knows — the mission screen names its coordinator ("Jarvis") or the
   *  teammate parked on the ask. Unset = the daemon's `asker` ("Iron Jarvis"
   *  for its own check, else "The assistant"). */
  who?: string;
  /** v1.449.0: called once an answer has LANDED (the daemon took it), with
   *  the decision — the mission screen re-reads its view at once instead of
   *  waiting for its poll. Also called on a 404 (the ask was already
   *  answered elsewhere and the daemon let it go): the surface re-reads and
   *  the card leaves. A REFUSED answer (anything else) calls nothing (the
   *  card says why and keeps its buttons). */
  onAnswered?: (decision: "once" | "conversation" | "deny" | "tab" | "always") => void;
}) {
  const where: ApprovalScope = scope ?? (docked || onConversation ? "chat" : "run");
  // Which button is in flight; the card disables itself after one click. The
  // resolved frame (or stream end) unmounts it — a second decision has no
  // write path.
  const [sent, setSent] = useState<"" | "once" | "conversation" | "deny" | "tab" | "always">("");
  const [error, setError] = useState<string | null>(null);
  // v1.266.0: a browser action can be allowed FOR ITS TAB — this call, and every
  // later page action in the same tab until it closes. Offered only where it
  // means something: a shell command has no tab. v1.315.0: keyed on the 14
  // BUILT-IN browser tools by exact name (lib/toolWords) — an agent-made custom
  // tool called `browser_backup` runs its author's command, has no tab, and the
  // daemon never grants it one, so offering "Allow for this tab" was a lie.
  // v1.332.0: a local-only card answers for this one call and no wider.
  // v1.350.0: the plan approval (`approve_plan`, a name the daemon keeps for
  // itself) is approved or declined, nothing wider, on EVERY surface: the
  // daemon always sends `once_only` for it, but a listing or a session row
  // carries no flags, so the card knows it by its name too.
  const planAsk = approval.tool === PLAN_TOOL;
  // v1.369.0: a Build session's plan door is once-only BY NAME too (a
  // listing row carries no flags), and is not a local-only card.
  const buildPlanAsk = approval.tool === EXIT_PLAN_TOOL;
  const onceOnly = approval.onceOnly === true || planAsk || buildPlanAsk;
  // v1.417.0 (C1.7): the BUTTONS follow what the daemon does with an answer
  // (a priced card is answered once too); `onceOnly` above still picks the
  // once-only words, which a priced card does not get.
  const onlyOnce = answersOnlyOnce(approval);
  const priced = onlyOnce && !onceOnly;
  // Next leaps 35-a (review round 1): the once-per-program card's answer is
  // KEPT for the program, so its buttons and sentence never say "once".
  const programAsk = onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "program";
  // Next leaps 35-b: the same card asking about ACTING in the program
  // (desktop/acting.py), asked separately from reading (D-35.2).
  const programActAsk = programAsk && isDesktopActingTool(approval.tool);
  // Next leaps 07-a (review): never for the Jarvis browser — the daemon keeps
  // no tab grant there (each change in it asks every time), so "Allow for this
  // tab" would promise what it never records.
  const inJarvisBrowser = String((approval.args ?? {})["browser"] ?? "")
    .trim()
    .toLowerCase()
    .startsWith("jarvis");
  const browserAction = isBuiltinBrowserTool(approval.tool) && !onlyOnce && !inJarvisBrowser;
  // v1.299.0: offered by the daemon, never inferred here — a batch has no
  // single argument set to key a grant on, and the daemon says so by omission.
  const canAlways = approval.canAlways === true && !onlyOnce;
  // v1.505.0 (D10): a schedule's / workflow's run keeps its "Always" there.
  const alwaysAt = alwaysScopeOf(approval.alwaysScope);
  // v1.417.0 (C1.7): the daemon said why it asks — the compact card.
  const why = typeof approval.why === "string" ? approval.why.trim() : "";
  const compact = why !== "";
  const subject = (who ?? "").trim() || askerSubject(approval.asker);
  // v1.448.0 (Wave A, A3): the redirect field — null = closed; a string =
  // open with its words. Only the compact card offers it, and only with a
  // page to send the words (`onRedirect`); the card WITHOUT `why` is the
  // v1.417.0 one byte for byte (its DOM fixture).
  const redirectable = compact && !!onRedirect;
  const [redirect, setRedirect] = useState<string | null>(null);
  const redirectRef = useRef<HTMLInputElement | null>(null);
  const sentRef = useRef<"" | "once" | "conversation" | "deny" | "tab" | "always">("");
  const reqIdRef = useRef(0);
  const mountedRef = useRef(true);
  const prevApprovalIdRef = useRef(approval.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      sentRef.current = "";
    };
  }, []);

  useEffect(() => {
    if (prevApprovalIdRef.current === approval.id) return;
    prevApprovalIdRef.current = approval.id;
    reqIdRef.current += 1;
    sentRef.current = "";
    setSent("");
    setError(null);
    setRedirect(null);
  }, [approval.id]);

  useEffect(() => {
    if (redirect !== null) redirectRef.current?.focus({ preventScroll: true });
    // The caret goes to the field the moment it opens — not on every letter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [redirect === null]);

  async function decide(decision: "once" | "conversation" | "deny" | "tab" | "always") {
    if (sentRef.current || sent) return;
    sentRef.current = decision;
    const reqId = ++reqIdRef.current;
    setSent(decision);
    setError(null);
    try {
      await post(`/chat/approvals/${encodeURIComponent(approval.id)}`, {
        decision,
      });
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      if (decision === "conversation") {
        // 20-b: the extension only on the card that asks to use one; every
        // other card hands the tool alone, exactly as before.
        if (approval.useExtension) onConversation?.(approval.tool, approval.useExtension);
        else onConversation?.(approval.tool);
      }
      onAnswered?.(decision);
    } catch (err) {
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      // A 404 means the wait already ended (timeout, or the turn moved on) —
      // the card is about to unmount; anything else re-enables the buttons so
      // the user is never stranded mid-pause with a dead card.
      sentRef.current = "";
      setSent("");
      setError(err instanceof Error ? err.message : String(err));
      // v1.449.0 review: a surface that re-reads on an answer (the mission
      // screen) must re-read on a 404 too — the ask was answered elsewhere
      // (the bell, another window, the phone) and the daemon has let it go,
      // so the card leaves at once instead of sitting on a dead ask until
      // the next poll, as the mission's old card did.
      // (Read off the error's shape, not `ApiError`: ~70 tests mock lib/api
      // with their own error class.)
      if (err && typeof err === "object" && (err as { status?: unknown }).status === 404) onAnswered?.(decision);
    }
  }

  /** v1.448.0 (Wave A, A3): Deny, then hand the words to the page. The words
   *  go out only once the Deny has LANDED (the daemon has told the model the
   *  user declined); a Deny that failed keeps the words in the field. */
  async function sendRedirect() {
    const text = (redirect ?? "").trim();
    if (!text || sentRef.current || sent || !onRedirect) return;
    sentRef.current = "deny";
    const reqId = ++reqIdRef.current;
    setSent("deny");
    setError(null);
    try {
      await post(`/chat/approvals/${encodeURIComponent(approval.id)}`, { decision: "deny" });
    } catch (err) {
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      sentRef.current = "";
      setSent("");
      setError(err instanceof Error ? err.message : String(err));
      if (err && typeof err === "object" && (err as { status?: unknown }).status === 404) onAnswered?.("deny");
      return;
    }
    if (reqId !== reqIdRef.current) return;
    if (mountedRef.current) onAnswered?.("deny");
    try {
      await onRedirect(text);
    } catch (err) {
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      sentRef.current = "";
      setSent("");
      setError(err instanceof Error && err.message ? err.message : "Could not send those instructions.");
    }
  }

  const count = approval.count && approval.count > 1 ? approval.count : 1;
  const batch = count > 1;
  const args = approval.args ?? {};
  const examples = (approval.examples ?? []).filter(
    (e): e is Record<string, unknown> => !!e && typeof e === "object",
  );
  // v1.314.0: lead with what the action DOES in plain words; the exact tool
  // id stays beside it as a <code> chip (the record of what will run). An id
  // the map does not know keeps today's "run <id>" — no invented words.
  const words = toolWords(approval.tool);
  const toolChip = (
    <code className="rounded bg-ink-900/80 px-1 font-mono text-[12px]" title="The exact tool that will run">
      {approval.tool}
    </code>
  );
  const undo = undoLine(approval.reversible);
  const noun = scopeNoun(where);
  // The plan a Build session asks to start: the call's own `plan`, else the
  // reply above the card (the caller hands it in), else nothing to show.
  const buildPlan = buildPlanAsk
    ? (typeof args.plan === "string" && args.plan.trim() ? args.plan : (planText ?? "")).trim()
    : "";
  // Next leaps 23-c: the council's start card, shown in full (one call only).
  const startCard = !batch ? approval.startCard : undefined;
  // 25-c: chat's merge card, shown in full (the merge preview; one call only).
  const mergeCard = !batch ? approval.mergeCard : undefined;
  return (
    <div
      role="alertdialog"
      aria-label={batch ? `Approve ${approval.tool} × ${count}?` : `Approve ${approval.tool}?`}
      className={
        docked
          ? "space-y-2.5 px-4 pb-4 pt-3"
          : "space-y-2.5 rounded-xl border border-tone-warn/30 bg-tone-warn/[0.06] p-3"
      }
      data-testid="chat-approval-card"
      data-count={count}
    >
      <div className="flex items-center gap-2">
        <ShieldQuestion size={15} className="shrink-0 text-tone-warn" aria-hidden="true" />
        {compact ? (
          // v1.417.0 (C1.7): who wants to do what, in words; the exact tool
          // id is the record, kept in the title (an unknown tool's id IS its
          // words, so it stays visible there).
          <p
            data-testid="approval-header"
            className="text-[13px] font-medium text-zinc-100"
            title={`The exact tool that will run: ${approval.tool}`}
          >
            {subject} wants to {words ?? <>run {toolChip}</>}
            {batch && (
              <>
                {" "}
                <span data-testid="approval-count">× {count}</span>
              </>
            )}
          </p>
        ) : (
        <p className="text-[13px] font-medium text-zinc-100">
          {words ? (
            <>
              {subject} wants to {words} <span className="text-zinc-400">({toolChip})</span>
            </>
          ) : (
            <>{subject} wants to run {toolChip}</>
          )}
          {batch ? (
            <>
              {" "}
              <span data-testid="approval-count">× {count}</span>. One answer
              covers all of them.
            </>
          ) : (
            <>. Your call.</>
          )}
        </p>
        )}
      </div>

      {batch
        ? examples.length > 0 && (
            <div className="space-y-1">
              {examples.map((e, i) => (
                <ExampleLine key={i} args={e} />
              ))}
              {count > examples.length && (
                <p className="text-[11px] text-zinc-500">
                  …and {count - examples.length} more like these
                </p>
              )}
            </div>
          )
        : buildPlanAsk
          ? buildPlan
            ? (
                <div
                  data-testid="approval-plan-text"
                  className="max-h-48 overflow-y-auto rounded-lg bg-white/[0.03] px-3 py-2 text-[13px] leading-relaxed text-zinc-200"
                >
                  <Markdown content={buildPlan} />
                </div>
              )
            : (
                <p data-testid="approval-plan-above" className="text-[12px] text-zinc-400">
                  The plan is the reply above.
                </p>
              )
          : Object.keys(args).length > 0 && <ApprovalPreview key={approval.id} tool={approval.tool} args={args} />}

      {startCard ? <CouncilStartCard plan={startCard} /> : null}
      {mergeCard ? <MergeAskCard ask={mergeCard} /> : null}

      {approval.costNote && !startCard && !mergeCard && (
        // v1.381.0 review: a long word (a quoted shell line, a path) wraps
        // instead of widening the card past a phone's 390 px. Next leaps
        // 23-c review 4: its lines stay lines (the council's start card in
        // words, read back after a reload, is one line per seat).
        <p
          data-testid="approval-cost"
          className="whitespace-pre-line text-[11px] leading-relaxed text-zinc-400 [overflow-wrap:anywhere]"
        >
          {approval.costNote}
        </p>
      )}

      {approval.tool === SEND_TO_COMPUTER_TOOL && approval.id && (
        // H-11: a coding session's Send names its uncommitted files on THIS
        // PC's screen only (read by the card's id; the phone's door refuses
        // the path, and the card's own words only count them).
        <AskCodeNames askId={approval.id} namesOnPc={approval.namesOnPc === true} />
      )}

      {approval.useExtension && (
        // Next leaps 20-b: Jarvis found this tool in an extension that is not
        // on for this chat: ONE card per extension per chat asks to use it
        // here ("Allow for this chat" turns it on, as the Tools menu ›
        // Connections does; the `why` line says so). A card without it is
        // unchanged.
        <p
          data-testid="approval-use-extension"
          className="text-[13px] font-medium leading-relaxed text-zinc-100 [overflow-wrap:anywhere]"
        >
          Use {approval.useExtension.name} for this chat?
        </p>
      )}

      {approval.quarantined === true && (
        // v1.433.0 (A16): the daemon's `quarantined` — a tool new (or
        // changed) in its app since the user added it. One plain line, in
        // both layouts; a card without it is unchanged byte for byte.
        <p
          data-testid="approval-quarantined"
          className="text-[12px] leading-relaxed text-tone-warn [overflow-wrap:anywhere]"
        >
          {QUARANTINED_LINE}
        </p>
      )}

      {compact ? (
        // v1.417.0 (C1.7): ONE explanatory line — why it asks (a plan door
        // keeps its own sentence: it says what Allow does to the plan), then
        // the undo verdict and a real deadline, in the same line.
        <p data-testid="approval-why" className="text-[12px] leading-relaxed text-zinc-300 [overflow-wrap:anywhere]">
          {buildPlanAsk
            ? PLAN_RUN_SENTENCE
            : planAsk
              ? PLAN_ASK_SENTENCE
              : startCard
                ? COUNCIL_CARD_WHY
                : mergeCard
                  ? MERGE_CARD_WHY
                  : why}
          {!planAsk && !buildPlanAsk && undo && (
            <>
              {" "}
              <span data-testid="approval-undo" data-reversible={approval.reversible ? "true" : "false"}>
                {undo}
              </span>
            </>
          )}
          {typeof approval.timeoutS === "number" && approval.timeoutS > 0 && (
            <>
              {" "}
              <span data-testid="approval-waiting">{waitingLine(approval.timeoutS)}</span>
            </>
          )}
        </p>
      ) : (
      <>
      {/* v1.352.0 (G25): can it be undone, in the cost line's quiet style.
          Never on a plan ask (a plan is not an action). */}
      {!planAsk && !buildPlanAsk && undo && (
        <p
          data-testid="approval-undo"
          data-reversible={approval.reversible ? "true" : "false"}
          className="text-[11px] leading-relaxed text-zinc-400"
        >
          {undo}
        </p>
      )}

      <p data-testid="approval-waiting" className="text-[11px] font-medium text-tone-warn">
        {waitingLine(approval.timeoutS)}
      </p>
      <p className="text-[11px] leading-relaxed text-zinc-400">
        {buildPlanAsk ? (
          // v1.402.0: Allow approves the plan AND starts the work.
          <>{PLAN_RUN_SENTENCE}</>
        ) : planAsk ? (
          <>
            No step runs until you answer. “Allow once” lets it follow this
            plan; Deny ends the run before any step runs.
          </>
        ) : programAsk ? (
          <span data-testid="approval-program-answer">{programActAsk ? PROGRAM_ACT_SENTENCE : PROGRAM_SENTENCE}</span>
        ) : onceOnly || priced ? (
          // v1.417.0 (C1.7): a priced card is answered once too, so it says
          // what its two buttons do (no wider button to name).
          <>
            The turn is paused until you answer. “Allow once” runs only this
            call; Deny refuses it and the assistant is told you declined.
          </>
        ) : batch ? (
          <>
            “Allow these {count}” runs exactly these calls; “{noun}” stops
            asking for {approval.tool} here; Deny refuses all {count} and the
            assistant is told you declined.
          </>
        ) : (
          <>
            The {where === "run" ? "run" : "turn"} is paused until you answer.
            “Once” runs only this call; “{noun}” stops asking for{" "}
            {approval.tool} here; Deny refuses it and the assistant is told you
            declined.
          </>
        )}
      </p>

      {/* Only a local-only chat's card says so: a plan ask is once-only for
          its own reason (the line above). v1.375.0: so is a commit or push
          on a Build session's own branch, which says ITS reason. v1.511.0
          (second review T2): and a push or git that throws work away in the
          user's own folder (src/iron_jarvis/harness/git_guard.py). */}
      {onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "git" ? (
        <p data-testid="approval-git-once" className="text-[11px] leading-relaxed text-zinc-400">
          A push, a change on GitHub, a git setting, work taken from the stash or git that throws
          work away or rewrites history asks you every time, and so does a commit on this
          session&apos;s own branch.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "page" && isDesktopActingTool(approval.tool) ? (
        // Next leaps 35-b: the risk door in its desktop form
        // (browser/risk.py DESKTOP_RISK; desktop/acting.py).
        <p data-testid="approval-desktop-once" className="text-[11px] leading-relaxed text-zinc-400">
          In another program&apos;s window, anything that reads as deleting, sending, paying or
          confirming asks you every time, and so does Enter in a box.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "page" ? (
        <p data-testid="approval-page-once" className="text-[11px] leading-relaxed text-zinc-400">
          In the agent&apos;s browser, a click on something that reads as deleting, sending or
          paying asks you every time.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "command" ? (
        // v1.381.0: a shell step a project's or a plugin's slash command
        // asked for (src/iron_jarvis/harness/command_shell.py). Your own
        // commands follow the session's approval setting.
        <p data-testid="approval-command-once" className="text-[11px] leading-relaxed text-zinc-400">
          Shell steps from a project&apos;s or a plugin&apos;s slash command ask you every time,
          whatever this session&apos;s approval setting. Your own commands follow the setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "memory" ? (
        // v1.406.0 (Brain Profiles): a structural change to a note in the
        // user's memory base (src/iron_jarvis/brain/tools.py BrainChangeTool).
        <p data-testid="approval-memory-once" className="text-[11px] leading-relaxed text-zinc-400">
          Archiving, deleting, renaming or moving a note in your memory base asks you every time,
          whatever your approval setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "guarded" ? (
        // v1.407.2: an edit of Git's own files or of Iron Jarvis's or Claude
        // Code's own rules (src/iron_jarvis/core/auto_approve.py guarded_edit).
        <p data-testid="approval-guarded-once" className="text-[11px] leading-relaxed text-zinc-400">
          Edits to Git&apos;s own files and to Iron Jarvis&apos;s or Claude Code&apos;s own rules ask
          you every time, unless approvals are set to Don&apos;t ask.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "privacy" ? (
        // v1.435.0 review: turning this chat's Local only off from chat
        // (src/iron_jarvis/settings/records_history.py LOCAL_ONLY_REASON).
        <p data-testid="approval-privacy-once" className="text-[11px] leading-relaxed text-zinc-400">
          Turning Local only off for a chat asks you every time, whatever your approval setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "undo" ? (
        // v1.435.0 review: an undo from chat (records_history UNDO_REASON).
        <p data-testid="approval-undo-once" className="text-[11px] leading-relaxed text-zinc-400">
          An undo from chat asks you every time and names the change. An undo cannot itself be undone.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "looked_up" ? (
        // v1.479.0: a tool Jarvis brought by looking it up
        // (src/iron_jarvis/capability_search/join.py).
        <p data-testid="approval-looked-up-once" className="text-[11px] leading-relaxed text-zinc-400">
          Jarvis found this tool by looking it up, so it asks every time, unless approvals are set to Auto.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "address" ? (
        // Fourth review PG1 / C-PG-2: a new place Iron Jarvis's things go
        // (src/iron_jarvis/webhooks/tools.py outbound_address_check). A
        // safety card: Enter never allows it (lib/onceReason).
        <p data-testid="approval-address-once" className="text-[11px] leading-relaxed text-zinc-400">
          Sending Iron Jarvis&apos;s things to a new address asks you every time, whatever your approval setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "extension" ? (
        // C-PG-2: adding an extension or an app (settings/records_tools.py,
        // records_apps.py). A safety card.
        <p data-testid="approval-extension-once" className="text-[11px] leading-relaxed text-zinc-400">
          Adding an extension or an app asks you every time, whatever your approval setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "program" ? (
        // Next leaps 35-a: "Let Jarvis read windows of <program>?"
        // (src/iron_jarvis/desktop/tools.py). The answer is KEPT for the
        // program: Allow lets Jarvis read it, Deny switches it off.
        <p data-testid="approval-program-once" className="text-[11px] leading-relaxed text-zinc-400">
          {programActAsk
            ? "Jarvis asks once for each program before it acts in its windows, and keeps your answer. Anything that reads as deleting, sending, paying or confirming still asks every time. You can change it under Settings › Permissions & ledger › Programs."
            : "Jarvis asks once for each program before it reads its windows, and keeps your answer. You can change it under Settings › Permissions & ledger › Programs."}
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason === "jarvis_site" ? (
        // Next leaps 07-c (review 5): a site's yes for the Jarvis browser
        // (src/iron_jarvis/browser/jarvis_tools.py). Allowed on the PC only.
        <p data-testid="approval-jarvis-site-once" className="text-[11px] leading-relaxed text-zinc-400">
          A site&apos;s yes for the Jarvis browser asks you every time, and is given on your PC only.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk && approval.onceReason !== undefined && approval.onceReason !== "local_only" ? (
        // Fourth review PG-A: a card that asks every time for a reason of
        // its own (a locked app, a batch of changes, its own check) never
        // says "local only" — the daemon names the reason on every card.
        <p data-testid="approval-every-time" className="text-[11px] leading-relaxed text-zinc-400">
          This asks you every time, whatever your approval setting.
        </p>
      ) : onceOnly && !planAsk && !buildPlanAsk ? (
        // Local only forced it ("local_only"), or no reason came (an older
        // daemon, a listing row): today's line, byte for byte.
        <p data-testid="approval-local-only" className="text-[11px] leading-relaxed text-zinc-400">
          This chat is local only, so this asks every time.
        </p>
      ) : null}

      {browserAction && (
        <p data-testid="approval-tab-note" className="text-[11px] leading-relaxed text-zinc-400">
          “Allow for this tab” covers every page action in that browser tab until you close
          it. Payments, passwords and deletions still ask.
        </p>
      )}

      {canAlways && alwaysAt && (
        <p data-testid="approval-always-note" className="text-[11px] leading-relaxed text-zinc-400">
          “{alwaysLabel(alwaysAt)}” runs it now and keeps allowing {approval.tool} with
          exactly these arguments on this {alwaysAt} for 30 days. Different arguments still
          ask. Remove it any time on the {alwaysPage(alwaysAt)} page.
        </p>
      )}
      {canAlways && !alwaysAt && (
        <p data-testid="approval-always-note" className="text-[11px] leading-relaxed text-zinc-400">
          “Always allow exactly this” runs it now and keeps allowing {approval.tool} with
          exactly these arguments here for 30 days. Different arguments still ask. Revoke
          it any time on the Autonomy page.
        </p>
      )}
      </>
      )}

      {error && <p role="alert" className="text-[11px] text-tone-danger">{error}</p>}

      <div className="flex flex-wrap items-center gap-2">
        {browserAction && (
          <button
            type="button"
            data-testid="approval-tab"
            title={
              compact
                ? "Covers every page action in this browser tab until you close it. Payments, passwords and deletions still ask."
                : undefined
            }
            onClick={() => void decide("tab")}
            disabled={!!sent}
            className="btn-accent text-xs"
          >
            {sent === "tab" ? <LoaderInline label="Allowing…" /> : ALLOW_TAB}
          </button>
        )}
        <button
          type="button"
          // The dock's Enter presses THIS button (lib/dockAsk): one path.
          data-dock-primary=""
          onClick={() => void decide("once")}
          disabled={!!sent}
          className="btn-accent text-xs"
        >
          {sent === "once" ? (
            <LoaderInline label="Running…" />
          ) : batch ? (
            `Allow these ${count}`
          ) : buildPlanAsk ? (
            ALLOW_AND_RUN
          ) : programAsk ? (
            ALLOW_PROGRAM
          ) : (
            ALLOW_ONCE
          )}
        </button>
        {!onlyOnce && (
          <button
            type="button"
            data-testid="approval-scope"
            data-scope={where}
            // v1.417.0 (C1.7): the compact card says what the wider answer
            // covers here instead of in a paragraph.
            // Review: the TOOL is what the grant covers (the full card's own
            // words); "stop asking for save a file" named an action instead.
            title={compact ? `Run it and stop asking for ${approval.tool} in ${noun}` : undefined}
            onClick={() => void decide("conversation")}
            disabled={!!sent}
            className="btn-ghost text-xs"
          >
            {sent === "conversation" ? <LoaderInline label="Allowing…" /> : scopeLabel(where)}
          </button>
        )}
        {canAlways && (
          <button
            type="button"
            data-testid="approval-always"
            onClick={() => void decide("always")}
            disabled={!!sent}
            title={
              alwaysAt
                ? `Runs it now and keeps allowing ${approval.tool} with exactly these arguments on this ${alwaysAt} for 30 days. Different arguments still ask; remove it on the ${alwaysPage(alwaysAt)} page.`
                : compact
                ? `Runs it now and keeps allowing ${approval.tool} with exactly these arguments here for 30 days. Different arguments still ask; revoke it on the Autonomy page.`
                : `Allow ${approval.tool} with exactly these arguments here for 30 days`
            }
            className="btn-ghost text-xs"
          >
            {sent === "always" ? <LoaderInline label="Allowing…" /> : alwaysLabel(alwaysAt)}
          </button>
        )}
        <button
          type="button"
          data-dock-decline=""
          onClick={() => void decide("deny")}
          disabled={!!sent}
          className="btn-ghost text-xs text-tone-danger"
        >
          {sent === "deny" ? <LoaderInline label="Declining…" /> : batch ? `Deny all ${count}` : programAsk ? DENY_PROGRAM : DENY}
        </button>
        {redirectable && redirect === null && (
          // v1.448.0 (Wave A, A3): a "no" that says what to do instead —
          // Build › Code's own answer (CodeAskCard), now on the chat's card.
          <button
            type="button"
            data-testid="approval-redirect"
            disabled={!!sent}
            onClick={() => setRedirect("")}
            className="rounded-md px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
          >
            {REDIRECT_WORDS}
          </button>
        )}
      </div>
      {redirectable && redirect !== null && (
        <div className="flex items-center gap-2">
          <input
            ref={redirectRef}
            type="text"
            data-testid="approval-redirect-input"
            aria-label={REDIRECT_FIELD_LABEL}
            placeholder={REDIRECT_PLACEHOLDER}
            value={redirect}
            maxLength={2000}
            disabled={!!sent}
            onChange={(e) => setRedirect(e.target.value)}
            onKeyDown={(e) => {
              // Enter here SENDS the redirect (Deny + the words); Esc closes
              // the field. Neither reaches the dock's own Enter / Esc.
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") {
                e.preventDefault();
                e.stopPropagation();
                void sendRedirect();
              } else if (e.key === "Escape") {
                e.preventDefault();
                e.stopPropagation();
                setRedirect(null);
              }
            }}
            className="field h-8 min-w-0 flex-1 text-[13px]"
          />
          <button
            type="button"
            data-testid="approval-redirect-send"
            disabled={!!sent || !(redirect ?? "").trim()}
            onClick={() => void sendRedirect()}
            className="btn-accent text-xs"
          >
            {sent === "deny" ? <LoaderInline label="Declining…" /> : "Send"}
          </button>
        </div>
      )}
    </div>
  );
}
