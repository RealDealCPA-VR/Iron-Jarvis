"use client";

/**
 * Coding sessions › LAST NIGHT (v1.399.0, night shift N2 — docs/NIGHT-SHIFT-PLAN.md,
 * the daemon's harness/night_morning.py and GET /build/night/summaries).
 *
 * ONE summary per night, built from the records — never a model's words.
 * Each task's row: its branch, how it ended, its tests, the files it changed,
 * its time, its usage per account and what needs the user; failed and
 * needs-you first (the daemon sorts them). A row whose main folder changed
 * says so un-folded. Iron Jarvis committed each task's work to its own branch
 * when it ended (never pushed); the buttons are the session's own git
 * machinery: Open, Changes (the Branch view), Push, Open a pull request, and
 * Throw away (two presses: the branch's folder goes to the trash, the branch
 * is KEPT). Older nights are listed below, newest first (the last 14).
 *
 * Fourth review C-CS-2: a task tried on several models lists each attempt's
 * ending — read from the session's own saved card (GET the session; the card
 * is the ONE reading, after CS2 a cut attempt there is "failed") — with Keep
 * on each one the session's card would offer it on (lib/buildAttempts
 * keepOffered). The press goes through the existing keep route; nothing is
 * kept without it, even when only one finished (picking one stays the
 * user's).
 *
 * 26-d (R4.34): review comments answered overnight are listed under the
 * night's tasks, one line per coding session ("4 review comments answered on
 * ij/fix (4 commits), not pushed."), each with Open: the session's Push and
 * reply card waits there for the user's one press. Nothing here pushes.
 *
 * 27-c (R5.18): a task whose work changed a screen file shows the picture of
 * its folder's page Iron Jarvis took when it ended (NightPicture), or why
 * there is none.
 *
 * No new card styles: Tonight's row look, the calm Badge and ConfirmButton.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ExternalLink, Loader2, Sunrise } from "lucide-react";
import { Badge, ConfirmButton } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { failureOf, type FailureLike } from "@/lib/loadFailed";
import { safeExternalUrl } from "@/lib/safeExternalUrl";
import {
  afterKeepWords,
  attemptName,
  decodeAttemptsCard,
  endWords,
  keepAttempt,
  keepOffered,
  type AttemptsCard,
} from "@/lib/buildAttempts";
import { getSession } from "@/lib/buildSessions";
import { LastNightMerge, SettleIt, useMergeLook, type MergeLook } from "@/components/harness/LastNightMerge";
import { clashByTask, settleByTask, type RowSettle } from "@/lib/nightLand";
import { providerDisplay } from "@/lib/onboarding";
import { fencedWords, runsItselfWords, sealedWords } from "@/lib/sealedRoom";
import { NightPicture } from "@/components/harness/NightPicture";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import {
  NIGHT_POLL_MS,
  filesWords,
  listSummaries,
  nightHeading,
  nightLine,
  nightStateWords,
  openNightPullRequest,
  pushNightBranch,
  ranWords,
  testsWords,
  throwAwayNightFolder,
  usageLine,
  type NightAnswer,
  type NightRow,
  type NightSummary,
} from "@/lib/nightShift";

const QUIET_BUTTON =
  "inline-flex min-h-7 items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** A try-on task's attempts, as its session's newest saved card has them. */
interface RowAttempts {
  card: AttemptsCard;
  turnId: string;
  /** Nothing runs in the session and it is not archived (the keep route's
   *  own checks; it still answers in words when it refuses). */
  canKeep: boolean;
}

async function readRowAttempts(threadId: string): Promise<RowAttempts | null> {
  const v = await getSession(threadId);
  if (!v) return null;
  for (let i = v.messages.length - 1; i >= 0; i--) {
    const m = v.messages[i];
    if (m.role !== "assistant" || !m.turnId || !m.attempts) continue;
    const card = decodeAttemptsCard(m.attempts);
    if (card) return { card, turnId: m.turnId, canKeep: !v.running && !v.archived };
  }
  return null;
}

function NightTaskRow({
  row,
  night,
  clash,
  settle,
  look,
  onChanged,
  onOpenSession,
}: {
  row: NightRow;
  night: string;
  /** 25-a: "Merging would clash in a.py." from the night's preview ("" = none). */
  clash: string;
  /** 25-b: Settle it for that clash, and this task's newest settle. */
  settle: RowSettle | undefined;
  look: MergeLook;
  onChanged: () => void;
  onOpenSession: (threadId: string, opts?: { changes?: boolean }) => void;
}) {
  const [busy, setBusy] = useState<"" | "push" | "pr" | "throw">("");
  const [problem, setProblem] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const actionRef = useRef(false);
  const words = nightStateWords(row.state);
  const s = row.session;
  const live = s.exists && s.hasBranch && !s.removed;
  // Fourth review C-CS-2: a try-on task's attempts, read from its session.
  const tried = row.tryOn > 0 && s.exists && !!row.threadId;
  const [attempts, setAttempts] = useState<RowAttempts | null>(null);
  const [keeping, setKeeping] = useState<string | null>(null);
  const readAttempts = useCallback(async () => {
    if (!tried) return;
    try {
      setAttempts(await readRowAttempts(row.threadId));
    } catch {
      setAttempts(null);
    }
  }, [tried, row.threadId]);
  useEffect(() => {
    void readAttempts();
  }, [readAttempts, row.state]);

  async function keep(turnId: string, attempt: string) {
    if (actionRef.current || keeping || busy) return;
    actionRef.current = true;
    setKeeping(attempt);
    setProblem(null);
    setSaid(null);
    try {
      const out = await keepAttempt(row.threadId, turnId, attempt);
      if (out.ok) setSaid([out.words, out.note].filter(Boolean).join(" ") || "Kept.");
      else setProblem(out.words);
      await readAttempts();
      onChanged();
    } catch (e) {
      setProblem(errorWords(e));
    } finally {
      actionRef.current = false;
      setKeeping(null);
    }
  }

  async function act(kind: "push" | "pr" | "throw", fn: () => Promise<string | null>) {
    if (actionRef.current || keeping || busy) return;
    actionRef.current = true;
    setBusy(kind);
    setProblem(null);
    setSaid(null);
    try {
      const note = await fn();
      if (note) setSaid(note);
    } catch (e) {
      setProblem(errorWords(e));
    } finally {
      actionRef.current = false;
      setBusy("");
    }
    onChanged();
  }

  return (
    <li data-testid={`last-night-task-${row.id}`} data-state={row.state} className="space-y-1 rounded-[10px] px-2 py-2">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <Badge value={words.word} tone={words.tone} keepCase data-testid={`last-night-state-${row.id}`} data-status={row.state} />
        <span className="min-w-0 flex-1 break-words text-[13px] text-zinc-200">{row.title}</span>
      </div>
      <p className="break-words text-[12px] text-zinc-500">
        {row.folderName || row.folder}
        {row.branch ? ` · ${row.branch}` : ""} · {ranWords(row.seconds)}
      </p>
      {row.mainChanged ? (
        // Never folded, never by hue alone (Tonight's rule): its commands are
        // not confined to its branch, and the user's main folder changed.
        <p
          data-testid={`last-night-main-changed-${row.id}`}
          className="flex items-start gap-1.5 break-words text-[12px] font-medium text-tone-warn"
        >
          <AlertTriangle size={13} aria-hidden="true" className="mt-[2px] shrink-0" />
          <span className="min-w-0">{row.mainChangedWords || "Your main folder changed while this task ran."}</span>
        </p>
      ) : null}
      {row.failure ? (
        <p data-testid={`last-night-failure-${row.id}`} className="break-words text-[12px] text-zinc-300">
          {row.failure}
        </p>
      ) : null}
      {row.needs.length ? (
        <ul data-testid={`last-night-needs-${row.id}`} className="space-y-0.5 text-[12px] text-zinc-300">
          {row.needs.map((n, i) => (
            <li key={`need-${i}`} className="break-words">
              {n}
            </li>
          ))}
        </ul>
      ) : null}
      {attempts ? (
        <ul data-testid={`last-night-attempts-${row.id}`} className="space-y-0.5 text-[12px] text-zinc-300">
          {attempts.card.items.map((a) => {
            const after = afterKeepWords(attempts.card, a);
            return (
              <li
                key={a.id}
                data-testid={`last-night-attempt-${row.id}-${a.id}`}
                className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1"
              >
                <span className="min-w-0 flex-1 break-words">
                  {attemptName(a)}: {endWords(a)}
                  {after ? ` · ${after}` : ""}
                </span>
                {attempts.canKeep && row.state !== "running" && keepOffered(attempts.card, a) ? (
                  <button
                    type="button"
                    data-testid={`last-night-keep-${row.id}-${a.id}`}
                    disabled={!!keeping || !!busy}
                    title="Keeps this attempt's work in the task's session. The other attempts' folders go to the trash; their branches stay."
                    onClick={() => void keep(attempts.turnId, a.id)}
                    className={QUIET_BUTTON}
                  >
                    {keeping === a.id ? <Loader2 size={12} className="animate-spin" aria-hidden /> : null}
                    Keep
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      <p data-testid={`last-night-facts-${row.id}`} className="break-words text-[12px] text-zinc-400">
        {testsWords(row)} · {filesWords(row)}
        {row.commit ? ` · Committed ${row.commit.sha.slice(0, 7)}` : ""}
      </p>
      {/* 27-c (R5.18): the picture of the folder's page the task left, or why there is none. */}
      <NightPicture rowId={row.id} picture={row.picture} note={row.pictureNote} />
      {clash ? (
        // 25-a: said on the row before anything is pressed; Merge all leaves it out.
        <p data-testid={`last-night-clash-${row.id}`} className="break-words text-[12px] font-medium text-tone-warn">
          {clash}
        </p>
      ) : null}
      {/* 25-b: "Settle it" under the clash; while it runs, what it is settling. */}
      <SettleIt night={night} taskId={row.id} row={settle} look={look} onChanged={onChanged} />
      {row.committedWords || row.commitNote ? (
        <p data-testid={`last-night-commit-${row.id}`} className="break-words text-[12px] text-zinc-500">
          {row.committedWords || row.commitNote}
        </p>
      ) : null}
      {row.usage.length ? (
        <ul data-testid={`last-night-usage-${row.id}`} className="space-y-0.5 text-[12px] text-zinc-500">
          {row.usage.map((u, i) => (
            <li key={`${u.provider}-${u.model}-${i}`} className="break-words" title={u.model ? `${u.provider} · ${u.model}` : u.provider}>
              {usageLine(u, providerDisplay)}
            </li>
          ))}
        </ul>
      ) : null}
      {/* 29-a: the sealed sentence and the files that run by themselves. */}
      {sealedWords(row.notes) ? (
        <p data-testid={`last-night-sealed-${row.id}`} className="break-words text-[12px] text-zinc-400">
          {sealedWords(row.notes)}
        </p>
      ) : null}
      {/* 29-f: the fenced sentence (Windows), never called sealed. */}
      {fencedWords(row.notes) ? (
        <p data-testid={`last-night-fenced-${row.id}`} className="break-words text-[12px] text-zinc-400">
          {fencedWords(row.notes)}
        </p>
      ) : null}
      {runsItselfWords(row.notes) ? (
        <p data-testid={`last-night-runs-itself-${row.id}`} className="flex items-start gap-1.5 break-words text-[12px] text-tone-warn">
          <AlertTriangle size={13} aria-hidden="true" className="mt-[2px] shrink-0" />
          <span className="min-w-0">{runsItselfWords(row.notes)}</span>
        </p>
      ) : null}
      {row.notes.length ? (
        <details className="text-[12px] text-zinc-400" data-testid={`last-night-notes-${row.id}`}>
          <summary className="cursor-pointer select-none text-zinc-500 hover:text-zinc-300">
            What happened ({row.notes.length})
          </summary>
          <ul className="mt-1 space-y-0.5 pl-3">
            {row.notes.map((n, i) => (
              <li key={`${n.kind}-${i}`} className="break-words">
                {n.text}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <div className="flex flex-wrap items-center gap-1">
        {s.exists && row.threadId ? (
          <button
            type="button"
            data-testid={`last-night-open-${row.id}`}
            onClick={() => onOpenSession(row.threadId)}
            className={QUIET_BUTTON}
          >
            Open
          </button>
        ) : null}
        {live ? (
          <button
            type="button"
            data-testid={`last-night-changes-${row.id}`}
            onClick={() => onOpenSession(row.threadId, { changes: true })}
            className={QUIET_BUTTON}
          >
            Changes
          </button>
        ) : null}
        {(() => {
          const rawPrHref = safeExternalUrl(s.prUrl);
          const safePrUrl = rawPrHref.startsWith("https://") ? rawPrHref : "";
          return (
            <>
              {live && row.commit && !s.pushed && !safePrUrl ? (
                <button
                  type="button"
                  data-testid={`last-night-push-${row.id}`}
                  disabled={!!busy || !!keeping}
                  onClick={() =>
                    void act("push", async () => {
                      await pushNightBranch(row.threadId);
                      return `Pushed ${row.branch}.`;
                    })
                  }
                  className={QUIET_BUTTON}
                >
                  {busy === "push" ? <Loader2 size={12} className="animate-spin" aria-hidden /> : null}
                  Push
                </button>
              ) : null}
              {live && row.commit && !safePrUrl ? (
                <button
                  type="button"
                  data-testid={`last-night-pr-${row.id}`}
                  disabled={!!busy || !!keeping}
                  onClick={() =>
                    void act("pr", async () => {
                      const url = await openNightPullRequest(row.threadId);
                      return url ? `Opened a pull request: ${url}` : "Opened a pull request.";
                    })
                  }
                  className={QUIET_BUTTON}
                >
                  {busy === "pr" ? <Loader2 size={12} className="animate-spin" aria-hidden /> : null}
                  Open a pull request
                </button>
              ) : null}
              {safePrUrl ? (
                <a
                  href={safePrUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid={`last-night-pr-link-${row.id}`}
                  className={QUIET_BUTTON}
                >
                  The pull request <ExternalLink size={11} aria-hidden />
                </a>
              ) : null}
            </>
          );
        })()}
        {live && row.state !== "running" ? (
          <span data-testid={`last-night-throw-${row.id}`}>
            <ConfirmButton
              variant="calm"
              label="Throw away"
              confirmLabel="Move its folder to the trash?"
              title="Its branch folder goes to Iron Jarvis's trash; the branch itself is kept."
              disabled={!!busy || !!keeping}
              onConfirm={() =>
                act("throw", async () => {
                  const note = await throwAwayNightFolder(row.threadId);
                  return note || `The folder is in Iron Jarvis's trash; the branch ${row.branch} is kept.`;
                })
              }
            />
          </span>
        ) : null}
        {s.removed ? (
          <span data-testid={`last-night-removed-${row.id}`} className="px-2 text-[12px] text-zinc-500">
            Folder in the trash; the branch is kept.
          </span>
        ) : null}
        {s.merged ? (
          // 25-a: VOCABULARY.md's "Merged" (never "landed").
          <span data-testid={`last-night-merged-${row.id}`} className="px-2 text-[12px] text-zinc-400">
            Merged{s.mergedInto ? ` into ${s.mergedInto}` : ""}
            {s.mergeReversed ? ", then reversed by Undo" : ""}
          </span>
        ) : null}
      </div>
      {s.pressed?.length ? (
        // Next leaps 11-b: a press made on a paired phone, from the record.
        <p data-testid={`last-night-pressed-${row.id}`} className="break-words text-[12px] text-zinc-500">
          {s.pressed.join(" ")}
        </p>
      ) : null}
      {said ? (
        <p role="status" data-testid={`last-night-said-${row.id}`} className="break-words text-[12px] text-zinc-400">
          {said}
        </p>
      ) : null}
      {problem ? (
        <p role="alert" data-testid={`last-night-problem-${row.id}`} className="break-words text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
    </li>
  );
}

/** 26-d: one coding session's review comments answered overnight. */
function NightAnswerRow({
  entry,
  onOpenSession,
}: {
  entry: NightAnswer;
  onOpenSession: (threadId: string, opts?: { changes?: boolean }) => void;
}) {
  return (
    <li data-testid={`last-night-answer-${entry.id}`} data-state={entry.state} className="space-y-1 rounded-[10px] px-2 py-2">
      <p className="break-words text-[13px] text-zinc-200">{entry.title}</p>
      <p className="break-words text-[12px] text-zinc-400">{entry.words}</p>
      {entry.session.exists && entry.threadId ? (
        <div className="flex flex-wrap items-center gap-1">
          <button
            type="button"
            data-testid={`last-night-answer-open-${entry.id}`}
            onClick={() => onOpenSession(entry.threadId)}
            className={QUIET_BUTTON}
          >
            Open
          </button>
          {/* 26-d review: from the comments' own record (replies drafted, not
              posted), never from "pushed": every session with a pull
              request was pushed once. */}
          {entry.waiting > 0 ? (
            <span data-testid={`last-night-answer-waits-${entry.id}`} className="text-[12px] text-zinc-500">
              Push and reply waits in the session.
            </span>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function NightBlock({
  summary,
  newest,
  active,
  onChanged,
  onOpenSession,
}: {
  summary: NightSummary;
  newest: boolean;
  /** On screen (the newest night, or an earlier one that is open). */
  active: boolean;
  onChanged: () => void;
  onOpenSession: (threadId: string, opts?: { changes?: boolean }) => void;
}) {
  // 25-a: the night's preview, read once while it is on screen (not on the
  // summary's beat), so a clash is on its row before anything is pressed.
  const look = useMergeLook(summary.night, summary.land, active);
  const clashes = clashByTask(look.look);
  const settles = settleByTask(look.look);
  return (
    <>
      {/* 25-a: "5 of 6 passed their tests. Merge all 5", at the top of the night. */}
      <LastNightMerge night={summary.night} land={summary.land} look={look} onChanged={onChanged} />
      <ol data-testid={`last-night-rows-${summary.night}`} className="divide-y divide-white/[0.05]">
        {summary.rows.map((r) => (
          <NightTaskRow
            key={r.id}
            row={r}
            night={summary.night}
            clash={clashes[r.id] ?? ""}
            settle={settles[r.id]}
            look={look}
            onChanged={onChanged}
            onOpenSession={onOpenSession}
          />
        ))}
        {!summary.rows.length && !summary.answers.length ? (
          <li className="px-2 py-2 text-[12px] text-zinc-500">{newest ? "No task ran that night." : "No tasks."}</li>
        ) : null}
      </ol>
      {summary.answers.length ? (
        <div className="space-y-1">
          <h3 className="px-2 text-[12px] font-medium text-zinc-400">Review comments answered overnight</h3>
          <ul data-testid={`last-night-answers-${summary.night}`} className="divide-y divide-white/[0.05]">
            {summary.answers.map((a) => (
              <NightAnswerRow key={a.id} entry={a} onOpenSession={onOpenSession} />
            ))}
          </ul>
        </div>
      ) : null}
    </>
  );
}

export function LastNightList({
  onOpenSession,
  focusNight = null,
}: {
  onOpenSession: (threadId: string, opts?: { changes?: boolean }) => void;
  /** A night a link named (`/terminals?night=<date>`): shown open. */
  focusNight?: string | null;
}) {
  const epoch = useDaemonEpoch();
  const [nights, setNights] = useState<NightSummary[] | null>(null);
  const [loadError, setLoadError] = useState<{ failure: FailureLike; notFound: boolean } | null>(null);
  // The earlier nights that are open (their merge preview is read only then).
  const [openOlder, setOpenOlder] = useState<ReadonlySet<string>>(() => new Set(focusNight ? [focusNight] : []));

  const refresh = useCallback(async () => {
    try {
      setNights(await listSummaries());
      setLoadError(null);
    } catch (e) {
      const f = failureOf(e);
      setLoadError({ failure: f, notFound: f.status === 404 });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh, epoch]);
  useVisibleInterval(() => void refresh(), NIGHT_POLL_MS);

  const newest = nights?.[0] ?? null;
  const older = nights?.slice(1) ?? [];

  return (
    <section data-testid="last-night" aria-labelledby="last-night-title" className="mx-auto w-full max-w-[768px] space-y-3 px-1">
      <header className="space-y-1">
        <h2 id="last-night-title" className="flex items-center gap-2 text-[15px] font-medium text-zinc-100">
          <Sunrise size={14} aria-hidden /> {newest ? nightHeading(newest, true) : "Last night"}
        </h2>
        {newest ? (
          <p data-testid="last-night-counts" className="text-[13px] text-zinc-300">
            {nightLine(newest)}
          </p>
        ) : null}
        <p data-testid="last-night-rule" className="text-[12px] text-zinc-500">
          When a night task ends, Iron Jarvis commits its work to the task&apos;s own branch. It merges only when
          you press Merge here, and it never pushes: that is yours to do.
        </p>
      </header>

      {nights === null && loadError ? (
        loadError.notFound ? (
          <p role="alert" className="px-2 text-[12px] text-tone-danger">
            This version of Iron Jarvis has no Last night summary yet.
          </p>
        ) : (
          <div role="alert" data-testid="last-night-load-error">
            <LoadFailedLine
              thing="Last night"
              error={loadError.failure}
              onRetry={() => void refresh()}
              className="px-2 text-[12px] text-zinc-500"
            />
          </div>
        )
      ) : nights === null ? (
        <p className="flex items-center gap-1.5 px-2 text-[12px] text-zinc-500">
          <Loader2 size={12} className="animate-spin" /> Reading last night…
        </p>
      ) : !newest ? (
        <>
          {loadError ? (
            <p role="status" data-testid="last-night-refresh-error" className="px-2 text-[12px] text-tone-warn">
              Couldn&apos;t refresh last night just now.{" "}
              <button
                type="button"
                onClick={() => void refresh()}
                className="rounded text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                Try again
              </button>
              .
            </p>
          ) : null}
          <p data-testid="last-night-empty" className="px-2 text-[13px] text-zinc-500">
            No night has ended yet. Queue tasks in Tonight; their summary is here in the morning.
          </p>
        </>
      ) : (
        <>
          {loadError ? (
            <p role="status" data-testid="last-night-refresh-error" className="px-2 text-[12px] text-tone-warn">
              Couldn&apos;t refresh last night. Showing the last known summary.{" "}
              <button
                type="button"
                onClick={() => void refresh()}
                className="rounded text-accent-soft underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
              >
                Try again
              </button>
              .
            </p>
          ) : null}
          <NightBlock summary={newest} newest active onChanged={() => void refresh()} onOpenSession={onOpenSession} />
          {older.length ? (
            <div data-testid="last-night-older" className="space-y-1 pt-2">
              <h3 className="px-2 text-[12px] font-medium text-zinc-400">Earlier nights</h3>
              {older.map((n) => (
                <details
                  key={n.night}
                  data-testid={`last-night-older-${n.night}`}
                  open={focusNight === n.night}
                  onToggle={(e) => {
                    const isOpen = (e.currentTarget as HTMLDetailsElement).open;
                    setOpenOlder((prev) => {
                      if (prev.has(n.night) === isOpen) return prev;
                      const next = new Set(prev);
                      if (isOpen) next.add(n.night);
                      else next.delete(n.night);
                      return next;
                    });
                  }}
                  className="rounded-[10px] px-2 py-1"
                >
                  <summary className="cursor-pointer select-none text-[13px] text-zinc-300 hover:text-zinc-100">
                    {nightHeading(n, false)} · {nightLine(n).replace(/\.$/, "")}
                  </summary>
                  <NightBlock
                    summary={n}
                    newest={false}
                    active={openOlder.has(n.night)}
                    onChanged={() => void refresh()}
                    onOpenSession={onOpenSession}
                  />
                </details>
              ))}
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
