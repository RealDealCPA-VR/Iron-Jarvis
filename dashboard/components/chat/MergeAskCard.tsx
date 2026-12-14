"use client";

/**
 * Chat's MERGE CARD (25-c, R5.17; the daemon's settings/records_merge.py):
 * "merge last night's work" asks on this card, and it IS the merge preview —
 * the same one Last night's "Merge all that passed" and a session's Branch
 * view show: each branch in the order it would merge, its commits, its files
 * with lines added and removed, the branch it goes into, the tests run after
 * each, a clash said before anything merges, what is left out and why. Its
 * "Allow once" merges exactly this list (the daemon checks the list again and
 * refuses anything that changed); Deny merges nothing. No button of its own.
 * It says which night first ("From the night of Saturday, November 21."):
 * "last night" is the newest night with a summary, however old.
 */

import { PreviewCard } from "@/components/harness/LastNightMerge";
import type { MergeAsk } from "@/lib/mergeAny";

export function MergeAskCard({ ask }: { ask: MergeAsk }) {
  return (
    <div data-testid="approval-merge-card" className="min-w-0 space-y-2">
      {ask.nightLabel ? (
        <p data-testid="approval-merge-night" className="break-words text-[12px] text-zinc-400">
          From the night of {ask.nightLabel}.
        </p>
      ) : null}
      {ask.landings.map((l) => (
        <PreviewCard key={l.id || l.folderKey || l.folder} landing={l} busy={false} />
      ))}
      {ask.refused.map((r) => (
        <p key={r.card} data-testid="approval-merge-refused" className="break-words text-[12px] text-zinc-400">
          Not merged: {r.why}
        </p>
      ))}
      {ask.pushLine ? (
        <p data-testid="approval-merge-push" className="break-words text-[12px] text-zinc-500">
          {ask.pushLine}
        </p>
      ) : null}
    </div>
  );
}
