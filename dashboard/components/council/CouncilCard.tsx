"use client";

/**
 * v1.397.0: TRY ONE TASK ON SEVERAL MODELS — a coding session's attempts
 * (lib/buildAttempts, the daemon's harness/attempts.py).
 *
 *   while they run   one row per attempt, like a helper's row: its model (and
 *                    account), "Working · 3 steps", its branch — and an
 *                    approval card of its own, answered right on the row.
 *   when they end    ONE card, side by side: model, why it stopped, the
 *                    finish check's tests, files changed, time, usage or cost
 *                    (list price for a plan, metered for pay per use, free for
 *                    a local model) — and Keep on one. Keep commits that
 *                    attempt's work and merges it into the session's branch;
 *                    the others' folders go to the trash, their branches kept.
 *
 * Next leaps 23-a (THE COUNCIL): an attempt may be one of the user's coding
 * tools, working in a Build › Code session of its own — its row and column
 * carry "Open" (that session, where its own questions are answered), and a
 * council's card shows THE SAME CHECK Iron Jarvis ran in every copy
 * ("Same check passed (14 of 14)") in place of each model's own finish check.
 * At 390 px the attempts stack in one column (the grid's one track).
 *
 * Next leaps 23-b: under a council's card, Iron Jarvis's SUGGESTION in one
 * line ("Suggested: Codex. It passed the same 14 tests and changed the
 * fewest lines (12 against 48). The reviewer agrees."), worked out from the
 * card's own record — it never presses Keep; each column says the reviewer's
 * one-line verdict, and the reviewer's own words fold under "The reviewer's
 * view", marked as the reviewer's.
 *
 * Next leaps 23-c: THE SHARED COUNCIL CARD (moved here from
 * components/harness/HarnessAttempts, which re-exports it). Chat › Code draws
 * it under a reply; a Build › Code session draws the SAME card in its
 * conversation for a council asked from its ⋯ menu (CodeCouncilCard), where
 * Keep and Discard all go through that session's own routes (`keepPress`,
 * `discardPress`), and a session that works in its folder directly gets the
 * kept result there as changes not committed (the card's `inFolder`).
 *
 * The card reads the reply line's `attempts` (the daemon writes it before the
 * turn's last frame), so a reload, a return and a restart all show the same
 * card. Every button is `type="button"` (a component a form may contain).
 */

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, GitBranch, Loader2 } from "lucide-react";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { WorkRow } from "@/components/chat/WorkLine";
import { ConfirmButton } from "@/components/ui";
import { buildCodeHref } from "@/lib/buildAppLinks";
import {
  afterKeepWords,
  attemptName,
  cardLead,
  decodeAttemptsCard,
  discardAttempts,
  endWords,
  filesWords,
  hasLiveFolders,
  keepAttempt,
  keepOffered,
  liveWords,
  proofWords,
  reviewNote,
  testsWords,
  timeWords,
  undoKeepAttempts,
  undoKeepOffered,
  usageWords,
  verdictWords,
  PLAIN_KEEP_TITLE,
  UNDO_KEEP,
  UNDO_KEEP_TITLE,
  type AttemptView,
  type AttemptsCard,
  type KeepAnswer,
} from "@/lib/buildAttempts";

const FINAL = new Set(["done", "failed", "stopped", "limit"]);

/** Third plan G13: the files the night commit's own screen kept out of the
 *  attempts (the card's `left_out`: `[{path, why}]`, `why` in plain words) —
 *  still in the session's folder as they were, on no attempt's branch. */
export function leftOutLine(raw: unknown): string {
  const r = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;
  const list = Array.isArray(r?.left_out) ? (r!.left_out as unknown[]) : [];
  const names: string[] = [];
  for (const x of list.slice(0, 20)) {
    const e = x && typeof x === "object" ? (x as Record<string, unknown>) : null;
    const path = typeof e?.path === "string" ? e.path.slice(0, 500) : "";
    const why = typeof e?.why === "string" ? e.why.slice(0, 80) : "";
    if (path && why) names.push(`${path} (${why})`);
  }
  if (!names.length) return "";
  return names.length === 1
    ? `Not carried into the attempts: ${names[0]}. It stays where it was, unchanged; no attempt has it.`
    : `Not carried into the attempts: ${names.join(", ")}. They stay where they were, unchanged; no attempt has them.`;
}

/** The turn's attempts while it runs (their order kept). */
export function LiveAttemptRows({ attempts }: { attempts: readonly AttemptView[] }) {
  if (!attempts.length) return null;
  return (
    <div data-testid="harness-attempts-live" className="grid gap-2">
      {attempts.map((a) => (
        <LiveAttemptRow key={a.id} attempt={a} />
      ))}
    </div>
  );
}

function LiveAttemptRow({ attempt: a }: { attempt: AttemptView }) {
  const running = !FINAL.has(a.state) && a.state !== "waiting";
  const failed = a.state === "failed" || a.state === "limit";
  return (
    <div data-testid="attempt-row" data-state={a.state} data-attempt={a.id} className="min-w-0">
      <WorkRow
        icon={FINAL.has(a.state) && !failed ? Check : GitBranch}
        running={running}
        failed={failed}
        title={`${attemptName(a)} — ${a.tool && a.state === "waiting" ? WAITING_IN_ITS_SESSION : liveWords(a)}`}
        detail={a.branch ? `On ${a.branch}` : null}
      />
      {a.session ? <OpenSession id={a.session} /> : null}
      {a.state === "waiting" && a.ask ? (
        <div data-testid="attempt-ask" className="mt-1 pl-[22px]">
          <ApprovalCard
            key={a.ask.id}
            scope="run"
            approval={{
              id: a.ask.id,
              callId: "",
              tool: a.ask.tool,
              args: a.ask.args,
              timeoutS: 0,
              ...(a.ask.costNote ? { costNote: a.ask.costNote } : {}),
              ...(a.ask.onceOnly ? { onceOnly: true } : {}),
              ...(a.ask.onceReason ? { onceReason: a.ask.onceReason } : {}),
            }}
          />
        </div>
      ) : null}
    </div>
  );
}

/** Next leaps 23-a: a tool attempt that waits for the user — its question
 *  is in its own session (the bell lists it too); the council answers none. */
export const WAITING_IN_ITS_SESSION = "Waiting for you in its own session";

/** Next leaps 23-a: "Open" — the tool attempt's own Build › Code session. */
function OpenSession({ id }: { id: string }) {
  return (
    <a
      data-testid="attempt-open"
      href={buildCodeHref(id)}
      className="mt-0.5 inline-block pl-[22px] text-[12px] text-accent hover:underline"
    >
      Open its session
    </a>
  );
}

/** A reply's saved attempts card (the line's `attempts`), with Keep. */
export function AttemptsCardView({
  raw,
  threadId,
  turnId,
  canKeep,
  onKept,
  keepPress,
  discardPress,
  undoPress,
}: {
  raw: unknown;
  threadId: string;
  turnId: string;
  /** Nothing runs and the session is not archived: Keep may be pressed. */
  canKeep: boolean;
  /** After a Keep that went through (the session is read again). */
  onKept: () => void;
  /** Next leaps 23-c: Keep through another route (a Build › Code session's
   *  own); absent = Chat › Code's. */
  keepPress?: (attempt: string) => Promise<KeepAnswer>;
  /** Next leaps 23-c: Discard all through another route; absent = Chat › Code's. */
  discardPress?: () => Promise<KeepAnswer>;
  /** Next leaps 23-d: Undo Keep through another route; absent = Chat › Code's. */
  undoPress?: () => Promise<KeepAnswer>;
}) {
  const card = decodeAttemptsCard(raw);
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<{ ok: boolean; words: string } | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  if (!card) return null;
  async function keep(a: AttemptView) {
    if (busy) return;
    setBusy(a.id);
    setSaid(null);
    try {
      const out = keepPress ? await keepPress(a.id) : await keepAttempt(threadId, turnId, a.id);
      if (!mountedRef.current) return;
      setSaid({ ok: out.ok, words: [out.words, out.note].filter(Boolean).join(" ") });
      if (out.ok) onKept();
    } catch (e) {
      if (mountedRef.current) {
        setSaid({
          ok: false,
          words: e instanceof Error && e.message ? e.message : "The attempt could not be kept.",
        });
      }
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }
  // Review (v1.397.0): DISCARD ALL — the attempts' folders to the trash,
  // their branches kept (Keep's own trash), two presses like any discard.
  async function discardAll() {
    if (busy) return;
    setBusy("discard");
    setSaid(null);
    try {
      const out = discardPress ? await discardPress() : await discardAttempts(threadId, turnId);
      if (!mountedRef.current) return;
      setSaid({ ok: out.ok, words: [out.words, out.note].filter(Boolean).join(" ") });
      if (out.ok) onKept();
    } catch (e) {
      if (mountedRef.current) {
        setSaid({
          ok: false,
          words: e instanceof Error && e.message ? e.message : "The attempts could not be discarded.",
        });
      }
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }
  // Next leaps 23-d: UNDO KEEP of plain copies — every file Keep wrote or
  // removed put back (the daemon refuses, nothing changed, once one of them
  // changed since), two presses like any undo of a write.
  async function undoKeep() {
    if (busy) return;
    setBusy("undo");
    setSaid(null);
    try {
      const out = undoPress ? await undoPress() : await undoKeepAttempts(threadId, turnId);
      if (!mountedRef.current) return;
      setSaid({ ok: out.ok, words: [out.words, out.note].filter(Boolean).join(" ") });
      if (out.ok) onKept();
    } catch (e) {
      if (mountedRef.current) {
        setSaid({
          ok: false,
          words: e instanceof Error && e.message ? e.message : "Keep could not be undone.",
        });
      }
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }
  const canUndo = canKeep && undoKeepOffered(card) && (busy === null || busy === "undo");
  const lead = cardLead(card);
  const leftOut = leftOutLine(raw);
  // (Not while a Keep is on its way: a press then would be swallowed.)
  const canDiscard = canKeep && hasLiveFolders(card) && (busy === null || busy === "discard");
  return (
    <section
      data-testid="attempts-card"
      data-council={card.council ? "true" : undefined}
      className="mb-2 min-w-0"
      aria-label={card.council ? "The council's attempts" : "Attempts on several models"}
    >
      {card.council ? (
        <h3 data-testid="council-card-title" className="mb-1 text-[13px] font-medium text-zinc-200">
          The council
          {card.check ? (
            <span className="ml-2 break-all text-[12px] font-normal text-zinc-500">
              · each attempt checked with <code className="text-zinc-400">{card.check}</code>
            </span>
          ) : null}
        </h3>
      ) : null}
      <div className="grid min-w-0 gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {card.items.map((a) => (
          <AttemptColumn
            key={a.id}
            card={card}
            attempt={a}
            // A finished attempt, or one that changed files before it was
            // stopped (its work is there to keep, the card says how it ended).
            keepable={canKeep && keepOffered(card, a)}
            working={busy === a.id}
            disabled={!!busy}
            onKeep={() => void keep(a)}
          />
        ))}
      </div>
      {lead || canDiscard ? (
        <div className="mt-2 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          {lead ? (
            <p data-testid="attempts-lead" className="min-w-0 text-[12px] leading-5 text-zinc-500">
              {lead}
            </p>
          ) : null}
          {canDiscard ? (
            <span data-testid="attempts-discard" className="shrink-0">
              <ConfirmButton
                variant="calm"
                label="Discard all"
                confirmLabel={card.plain ? "Move their copies to the trash" : "Move their folders to the trash"}
                title={
                  card.plain
                    ? "Every attempt's copy goes to the trash; your folder is not changed"
                    : "Every attempt's folder goes to the trash; their branches stay"
                }
                onConfirm={discardAll}
              />
            </span>
          ) : null}
        </div>
      ) : null}
      {canUndo ? (
        <span data-testid="attempts-undo-keep" className="mt-2 inline-block">
          <ConfirmButton
            variant="calm"
            label={UNDO_KEEP}
            confirmLabel="Put my files back"
            title={UNDO_KEEP_TITLE}
            onConfirm={undoKeep}
          />
        </span>
      ) : null}
      {card.council && card.suggestion ? (
        <p
          data-testid="council-suggestion"
          data-pick={card.suggestion.pick || undefined}
          className="mt-2 break-words text-[12px] leading-5 text-zinc-300"
        >
          {card.suggestion.words}
        </p>
      ) : null}
      {card.council && reviewNote(card.review) ? (
        <p data-testid="council-review-note" className="mt-1 break-words text-[12px] leading-5 text-zinc-500">
          {reviewNote(card.review)}
        </p>
      ) : null}
      {card.council && card.review && card.review.report ? (
        <details data-testid="council-reviewer-view" className="mt-1 min-w-0 text-[12px] leading-5">
          <summary className="cursor-pointer text-zinc-400 hover:text-zinc-200">The reviewer&apos;s view</summary>
          <p className="mt-1 text-zinc-500">
            In {card.review.reviewer || "the reviewer"}&apos;s own words, not Iron Jarvis&apos;s:
          </p>
          <div
            data-testid="council-reviewer-words"
            className="mt-1 max-h-64 overflow-y-auto whitespace-pre-wrap break-words border-l-2 border-white/10 pl-2 text-zinc-400"
          >
            {card.review.report}
          </div>
        </details>
      ) : null}
      {leftOut ? (
        <p data-testid="attempts-left-out" className="mt-1 break-words text-[12px] leading-5 text-tone-warn">
          {leftOut}
        </p>
      ) : null}
      {card.keepNote ? (
        <p data-testid="attempts-keep-note" className="mt-1 text-[12px] leading-5 text-tone-warn">
          {card.keepNote}
        </p>
      ) : null}
      {said ? (
        <p
          data-testid="attempts-said"
          role={said.ok ? "status" : "alert"}
          className={`mt-1 text-[12px] leading-5 ${said.ok ? "text-zinc-400" : "text-tone-danger"}`}
        >
          {said.words}
        </p>
      ) : null}
    </section>
  );
}

function AttemptColumn({
  card,
  attempt: a,
  keepable,
  working,
  disabled,
  onKeep,
}: {
  card: AttemptsCard;
  attempt: AttemptView;
  keepable: boolean;
  working: boolean;
  disabled: boolean;
  onKeep: () => void;
}) {
  const kept = card.kept === a.id;
  const after = afterKeepWords(card, a);
  // Next leaps 23-b: the council's pick (a mark only: Keep stays the person's)
  // and the reviewer's one-line verdict.
  const suggested = card.council && !!card.suggestion?.pick && card.suggestion.pick === a.id;
  const verdict = card.council && card.review?.state === "done" ? verdictWords(card.review.verdicts[a.id]) : "";
  return (
    <article
      data-testid="attempt-column"
      data-attempt={a.id}
      data-why={a.why}
      data-kept={kept ? "true" : "false"}
      data-suggested={suggested ? "true" : undefined}
      className={`min-w-0 rounded-xl px-3 py-2 ${kept ? "bg-accent/[0.08] ring-1 ring-accent/30" : "bg-white/[0.04]"}`}
    >
      <h3 className="break-words text-[13px] font-medium text-zinc-200" title={[a.provider, a.model].filter(Boolean).join(" · ")}>
        {attemptName(a)}
        {suggested ? (
          <span data-testid="attempt-suggested" className="ml-2 text-[11px] font-normal text-accent">
            Suggested
          </span>
        ) : null}
      </h3>
      <dl className="mt-1 grid gap-0.5 text-[12px] leading-5">
        <Fact label="Ended" testid="attempt-why" tone={a.why === "finished" ? "" : "warn"}>
          {endWords(a)}
        </Fact>
        <Fact
          label="Check"
          testid="attempt-tests"
          tone={(a.proof ? a.proof.tests : a.tests) === "failed" ? "warn" : ""}
        >
          {proofWords(a.proof) ?? testsWords(a.tests)}
        </Fact>
        <Fact label="Files" testid="attempt-files" title={a.files.join("\n")}>
          {filesWords(a.files)}
        </Fact>
        <Fact label="Time" testid="attempt-time">
          {timeWords(a.ms)}
        </Fact>
        <Fact label="Use" testid="attempt-usage">
          {usageWords(a)}
        </Fact>
        {verdict ? (
          <Fact label="Review" testid="attempt-review" tone={verdict.startsWith("Asks") ? "warn" : ""}>
            {verdict}
          </Fact>
        ) : null}
      </dl>
      {a.branch ? (
        <p className="mt-1 break-all text-[11px] text-zinc-500" title="This attempt's own branch">
          {a.branch}
        </p>
      ) : null}
      {a.session ? (
        <a
          data-testid="attempt-open"
          href={buildCodeHref(a.session)}
          className="mt-1 inline-block text-[12px] text-accent hover:underline"
        >
          Open its session
        </a>
      ) : null}
      {after ? (
        <p data-testid="attempt-after" className="mt-1 text-[12px] text-zinc-400">
          {after}
        </p>
      ) : null}
      {keepable ? (
        <button
          type="button"
          data-testid="attempt-keep"
          disabled={disabled}
          onClick={onKeep}
          title={
            card.plain
              ? PLAIN_KEEP_TITLE
              : card.adopt
              ? "Keep this attempt: its work is committed and this session moves onto its branch"
              : card.inFolder
                ? "Keep this attempt: its result goes into this session's folder, not committed yet"
                : "Keep this attempt: its work is committed and merged into this session's branch"
          }
          className="mt-2 inline-flex items-center gap-1.5 rounded-full bg-accent/15 px-3 py-1 text-[12px] font-medium text-accent transition-colors hover:bg-accent/25 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {working ? <Loader2 size={12} className="animate-spin motion-reduce:animate-none" aria-hidden /> : null}
          Keep
        </button>
      ) : null}
    </article>
  );
}

function Fact({
  label,
  testid,
  tone = "",
  title,
  children,
}: {
  label: string;
  testid: string;
  tone?: "" | "warn";
  title?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 gap-2">
      <dt className="w-10 shrink-0 text-zinc-500">{label}</dt>
      <dd data-testid={testid} title={title} className={`min-w-0 break-words ${tone === "warn" ? "text-tone-warn" : "text-zinc-300"}`}>
        {children}
      </dd>
    </div>
  );
}
