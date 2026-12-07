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
 */

import { Loader2 } from "lucide-react";
import type { CouncilPlan } from "@/lib/council";

export function CouncilStartCard({
  plan,
  busy = false,
  onStart,
  onCancel,
}: {
  plan: CouncilPlan;
  /** Start was pressed and is on its way. */
  busy?: boolean;
  /** Absent: no Start or Cancel (the approval card around it asks). */
  onStart?: (planId: string) => void;
  onCancel?: () => void;
}) {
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
