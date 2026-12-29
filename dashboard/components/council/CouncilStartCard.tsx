"use client";

/**
 * Next leaps 23-a: THE COUNCIL'S START CARD (lib/council, the daemon's
 * harness/council.py). Shown BEFORE anything starts when a message asks the
 * council with a coding tool in it:
 *
 *   The council will do this task 3 times: Claude Code on your plan (42% of
 *   this window used), Codex on your plan (10% of this window used) and
 *   Jarvis on your local model (free).
 *   About three times the usage of one reply.
 *
 * Then one row per seat (where it runs, what it costs), the one check every
 * attempt is judged by, what the tools are given, and Start or Cancel. Start
 * sends the card's own plan id, so nothing starts that this card did not
 * show. One column at every width (each seat a row), so it reads the same at
 * 390 px. Every button is `type="button"`.
 *
 * Next leaps 23-b (D-23.2): the REVIEWER is one more seat row (its place and
 * cost) with its one line, or one line saying why none reads ("No reviewer:
 * this session is Local only…").
 *
 * Next leaps 23-c: with no `onStart` the card has no buttons — the council
 * asked in chat shows it inside its approval card, whose "Allow once" is
 * the Start.
 *
 * Next leaps 23-d: in a folder that is NOT a repository the card first
 * offers "Make this folder a repository" (the existing press, POST
 * /build/git/init; the card is then read again, with copies on branches),
 * and says how plain copies work if the user starts anyway. With no
 * `onRepoMade` (inside chat's approval card) the offer is words only.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import type { CouncilPlan } from "@/lib/council";
import { initRepo, repoMadeWords } from "@/lib/buildGit";

export function CouncilStartCard({
  plan,
  busy = false,
  onStart,
  onCancel,
  onRepoMade,
}: {
  plan: CouncilPlan;
  /** Start was pressed and is on its way. */
  busy?: boolean;
  /** Absent: no Start or Cancel (the approval card around it asks). */
  onStart?: (planId: string) => void;
  onCancel?: () => void;
  /** Next leaps 23-d: the folder was made a repository from this card (read
   *  the card again). Absent: the offer is words only. */
  onRepoMade?: () => void;
}) {
  const [making, setMaking] = useState(false);
  const [made, setMade] = useState<{ ok: boolean; words: string } | null>(null);
  const makingRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevPlanIdRef = useRef(plan.planId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      makingRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevPlanIdRef.current === plan.planId) return;
    prevPlanIdRef.current = plan.planId;
    genRef.current += 1;
    makingRef.current = false;
    setMaking(false);
    setMade(null);
  }, [plan.planId]);

  async function makeRepo() {
    if (makingRef.current || making || !plan.plain || !onRepoMade) return;
    makingRef.current = true;
    const gen = genRef.current;
    setMaking(true);
    setMade(null);
    try {
      const out = await initRepo(plan.plain.folder);
      if (!mountedRef.current || genRef.current !== gen) return;
      setMade({ ok: true, words: repoMadeWords(out) });
      onRepoMade();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setMade({ ok: false, words: e instanceof Error && e.message ? e.message : "The folder could not be made a repository." });
    } finally {
      if (genRef.current === gen) {
        makingRef.current = false;
        if (mountedRef.current) setMaking(false);
      }
    }
  }
  return (
    <section
      data-testid="council-start-card"
      aria-label={plan.title}
      className="mb-2 min-w-0 rounded-xl bg-white/[0.04] px-3 py-2 ring-1 ring-white/10"
    >
      <h3 className="text-[13px] font-medium text-zinc-100">{plan.title}</h3>
      <p data-testid="council-start-lead" className="mt-1 break-words text-[12px] leading-5 text-zinc-300">
        {plan.lead}
      </p>
      <ul data-testid="council-seats" className="mt-1.5 grid min-w-0 gap-1">
        {plan.seats.map((s) => (
          <li
            key={s.key || s.label}
            data-testid="council-seat"
            data-kind={s.kind}
            data-cost={s.cost}
            className="flex min-w-0 flex-wrap items-baseline gap-x-2 rounded-lg bg-black/20 px-2 py-1 text-[12px] leading-5"
          >
            <span className="min-w-0 break-words font-medium text-zinc-200">{s.label}</span>
            <span className="text-zinc-400">{s.whereWords}</span>
            <span data-testid="council-seat-cost" className={s.cost === "pay" ? "text-tone-warn" : "text-zinc-400"}>
              {s.costWords}
              {s.percent !== null ? ` · ${s.percent}% of this window used` : ""}
            </span>
            {s.accountName ? (
              // Next leaps 23-c (review 2): the account the seat runs on,
              // seen before Start.
              <span data-testid="council-seat-account" className="min-w-0 break-words text-zinc-400">
                {`account “${s.accountName}”`}
              </span>
            ) : null}
          </li>
        ))}
        {plan.reviewer ? (
          // Next leaps 23-b (D-23.2): the reviewer is one more seat, its
          // place and cost shown before Start.
          <li
            data-testid="council-seat"
            data-kind="reviewer"
            data-cost={plan.reviewer.cost}
            className="flex min-w-0 flex-wrap items-baseline gap-x-2 rounded-lg bg-black/20 px-2 py-1 text-[12px] leading-5"
          >
            <span className="min-w-0 break-words font-medium text-zinc-200">{plan.reviewer.label}</span>
            <span className="text-zinc-400">the reviewer · {plan.reviewer.whereWords}</span>
            <span data-testid="council-seat-cost" className="text-zinc-400">
              {plan.reviewer.costWords}
              {plan.reviewer.percent !== null ? ` · ${plan.reviewer.percent}% of this window used` : ""}
            </span>
          </li>
        ) : null}
      </ul>
      {plan.reviewer ? (
        <p data-testid="council-reviewer" className="mt-1 break-words text-[12px] leading-5 text-zinc-400">
          {plan.reviewer.line}
        </p>
      ) : plan.reviewerNote ? (
        <p data-testid="council-reviewer-note" className="mt-1 break-words text-[12px] leading-5 text-zinc-400">
          {plan.reviewerNote}
        </p>
      ) : null}
      {plan.plain ? (
        <div data-testid="council-plain" className="mt-1.5 min-w-0 rounded-lg bg-black/20 px-2 py-1.5 text-[12px] leading-5">
          <p className="break-words text-zinc-300">
            {plan.plain.lead}
            {onRepoMade || !plan.plain.offer ? null : ` ${plan.plain.offer} first, or start anyway.`}
          </p>
          {onRepoMade && plan.plain.offer ? (
            <button
              type="button"
              data-testid="council-make-repo"
              disabled={busy || making}
              onClick={() => void makeRepo()}
              className="mt-1 inline-flex items-center gap-1.5 rounded-full bg-white/[0.06] px-3 py-1 text-[12px] text-zinc-200 hover:bg-white/[0.1] disabled:opacity-50"
            >
              {making ? <Loader2 size={12} className="animate-spin motion-reduce:animate-none" aria-hidden /> : null}
              {plan.plain.offer}
            </button>
          ) : null}
          <p data-testid="council-plain-words" className="mt-1 break-words text-zinc-400">
            {onRepoMade && plan.plain.offer
              ? `Or start anyway: ${plan.plain.words.charAt(0).toLowerCase()}${plan.plain.words.slice(1)}`
              : plan.plain.words}
          </p>
          {made ? (
            <p
              data-testid="council-make-repo-said"
              role={made.ok ? "status" : "alert"}
              className={`mt-1 break-words ${made.ok ? "text-zinc-400" : "text-tone-danger"}`}
            >
              {made.words}
            </p>
          ) : null}
        </div>
      ) : null}
      <p data-testid="council-usage" className="mt-1.5 text-[12px] leading-5 text-zinc-300">
        {plan.usageLine}
      </p>
      {plan.checkWords ? (
        <p data-testid="council-check" className="mt-0.5 break-words text-[12px] leading-5 text-zinc-400">
          {plan.checkWords}
        </p>
      ) : null}
      {plan.handoffWords ? (
        <p data-testid="council-handoff" className="mt-0.5 break-words text-[12px] leading-5 text-zinc-400">
          {plan.handoffWords}
        </p>
      ) : null}
      {onStart ? (
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="council-start"
          disabled={busy}
          onClick={() => onStart(plan.planId)}
          className="inline-flex items-center gap-1.5 rounded-full bg-accent/15 px-3 py-1 text-[12px] font-medium text-accent transition-colors hover:bg-accent/25 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin motion-reduce:animate-none" aria-hidden /> : null}
          Start
        </button>
        <button
          type="button"
          data-testid="council-cancel"
          disabled={busy}
          onClick={onCancel}
          className="rounded-full px-3 py-1 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
        >
          Cancel
        </button>
      </div>
      ) : null}
    </section>
  );
}
