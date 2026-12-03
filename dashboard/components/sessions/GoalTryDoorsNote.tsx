"use client";

// H-3 (fix 2): the one sentence a goal's try shows where Continue, Rerun,
// Retry and Add context would be. A goal's list is worked only by the goal's
// own tries (each checks the goal's budget first, reads the list as it is now
// and counts what it spends), so those doors are not offered on a goal's try;
// "Autonomy" opens the page where goals are. (Its failed items are still
// opened again from the list's panel, which starts nothing: H-3 review 3.)
// Its text is exactly GOAL_TRY_DOORS_WORDS (VOCABULARY.md).

import Link from "next/link";
import { GOAL_TRY_DOORS_HREF, GOAL_TRY_DOORS_WORDS } from "@/lib/goalTryWords";

const PAGE = "Autonomy";

export function GoalTryDoorsNote({ className = "" }: { className?: string }) {
  const at = GOAL_TRY_DOORS_WORDS.lastIndexOf(PAGE);
  return (
    <p data-testid="goal-try-doors" className={`text-[12px] leading-snug text-zinc-400 ${className}`}>
      {GOAL_TRY_DOORS_WORDS.slice(0, at)}
      <Link href={GOAL_TRY_DOORS_HREF} className="text-accent-soft transition-colors hover:text-accent">
        {PAGE}
      </Link>
      {GOAL_TRY_DOORS_WORDS.slice(at + PAGE.length)}
    </p>
  );
}

export default GoalTryDoorsNote;
