"use client";

/**
 * The Branch view's MERGE CARD (25-c, R5.17; lib/mergeAny and the daemon's
 * routes/merge_any.py): "Merge into main…" on a Chat › Code or Build › Code
 * session's own branch opens, in place, the SAME preview Last night's "Merge
 * all that passed" shows — its commits, its files with lines added and
 * removed, the branch it goes into, the tests run after the merge, a clash
 * said before any press. "Merge it" merges exactly that (the preview's id) in
 * a copy of the folder with the tests after it; the branch moves once. The
 * result line is the merge's record with its Undo (D-25.1). Nothing is pushed
 * (D-25.3). A head that moved since the preview is refused in words, and the
 * card shows what is true now. At 390 px every line wraps.
 */

import { useCallback, useEffect, useState } from "react";
import { Loader2, X } from "lucide-react";
import { ApiError } from "@/lib/api";
import { PreviewCard, ResultLine } from "@/components/harness/LastNightMerge";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { decodeMergeLook, readMergeLook, startMergeAny, type MergeLook } from "@/lib/mergeAny";
import { MERGE_POLL_MS, mergeRunning, readMerge, runningWords, type MergeRecord } from "@/lib/nightLand";

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function BranchMerge({
  card,
  base,
  onClose,
  onMerged,
  onChanged,
}: {
  /** The session's board card (`code:<id>` / `tool:<id>`, lib/mergeAny.sessionCard). */
  card: string;
  /** The branch it goes into (the head line). */
  base: string;
  onClose: () => void;
  /** The merge ended with the branch merged (its record says so). */
  onMerged: (merge: MergeRecord) => void;
  /** Something changed (a merge ended, an Undo). */
  onChanged: () => void;
}) {
  const [look, setLook] = useState<MergeLook | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [merge, setMerge] = useState<MergeRecord | null>(null);

  useEffect(() => {
    let gone = false;
    setLook(null);
    setProblem(null);
    setMerge(null);
    readMergeLook([card]).then(
      (l) => {
        if (!gone) setLook(l);
      },
      (e) => {
        if (!gone) setProblem(errorWords(e));
      },
    );
    return () => {
      gone = true;
    };
  }, [card]);

  const running = mergeRunning(merge);
  const poll = useCallback(async () => {
    if (!merge) return;
    try {
      const now = await readMerge(merge.id);
      if (now) {
        setMerge(now);
        if (!mergeRunning(now)) {
          onChanged();
          if (now.state === "merged") onMerged(now);
        }
      }
    } catch {
      // read again on the next beat
    }
  }, [merge, onChanged, onMerged]);
  useVisibleInterval(() => void poll(), MERGE_POLL_MS, running);

  async function press() {
    const landing = look?.landings[0];
    if (!landing?.id) return;
    setBusy(true);
    setProblem(null);
    try {
      const started = await startMergeAny([card], landing.id);
      if (started) {
        setMerge(started);
        // A merge that already ended (it answers its record) is said now.
        if (!mergeRunning(started)) {
          onChanged();
          if (started.state === "merged") onMerged(started);
        }
      }
    } catch (e) {
      setProblem(errorWords(e));
      // "Changed since you looked": the card shows what is true now.
      const body = e instanceof ApiError && e.body && typeof e.body === "object" ? (e.body as Record<string, unknown>) : null;
      if (body?.preview && typeof body.preview === "object") setLook(decodeMergeLook(body.preview));
    } finally {
      setBusy(false);
    }
  }

  const landing = look?.landings[0] ?? null;
  const head = `Merge into ${base}?`;
  return (
    <section
      role="region"
      aria-label={head}
      data-testid="branch-merge-card"
      className="min-w-0 space-y-2 rounded-2xl border border-white/[0.08] bg-ink-850/95 p-3"
    >
      <div className="flex min-w-0 items-start justify-between gap-2">
        <h3 className="min-w-0 break-words text-[13.5px] font-semibold text-zinc-100">{head}</h3>
        <button
          type="button"
          aria-label="Close"
          onClick={onClose}
          className="shrink-0 rounded-md p-1 text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <X size={14} aria-hidden />
        </button>
      </div>
      {!look && !problem ? <Loader2 size={14} className="animate-spin text-zinc-500" aria-label="Reading" /> : null}
      {look?.emergencyStop ? (
        <p role="alert" className="break-words text-[12.5px] text-tone-danger">
          Emergency stop is on, so nothing is merged. Turn it off first.
        </p>
      ) : null}
      {look?.refused.map((r) => (
        <p key={r.card} role="alert" data-testid="branch-merge-refused" className="break-words text-[12.5px] text-zinc-300">
          {r.why}
        </p>
      ))}
      {merge ? (
        running ? (
          <p role="status" data-testid="branch-merge-running" className="break-words text-[12.5px] text-zinc-300">
            <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden />
            {runningWords(merge)}
          </p>
        ) : (
          <ResultLine merge={merge} onChanged={onChanged} />
        )
      ) : landing ? (
        <>
          {landing.merged.length ? (
            <p className="break-words text-[12.5px] text-zinc-300">
              Already merged into {landing.merged[0].into || landing.base}.
            </p>
          ) : null}
          <PreviewCard landing={landing} busy={busy} onMerge={() => void press()} />
          <p className="break-words text-[12px] text-zinc-500">Nothing is pushed. Undo puts it back.</p>
          {look?.merges[0] ? <ResultLine merge={look.merges[0]} onChanged={onChanged} /> : null}
        </>
      ) : null}
      {problem ? (
        <p role="alert" data-testid="branch-merge-problem" className="break-words text-[12.5px] text-tone-danger">
          {problem}
        </p>
      ) : null}
    </section>
  );
}
