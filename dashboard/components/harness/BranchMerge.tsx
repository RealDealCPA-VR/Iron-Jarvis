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

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, X } from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { PreviewCard, ResultLine } from "@/components/harness/LastNightMerge";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { decodeMergeLook, readMergeLook, readMergeRecords, startMergeAny, type MergeLook } from "@/lib/mergeAny";
import { MERGE_POLL_MS, mergeRunning, readMerge, runningWords, type MergeRecord } from "@/lib/nightLand";

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/**
 * Review 6 of 25-c: the session's NEWEST merge record, in its Branch view,
 * with its result, its Undo (D-25.1) and why an Undo is refused — in every
 * state chat's words send the person here in ("its result and its Undo are
 * in the session's Changes pane, under Branch"): running (read again only
 * while it runs and the window is visible), merged (when "Merge into main…"
 * is gone), stopped, undone, and once its copy of the folder was removed.
 * Read when the view opens and again on `readKey` (a turn ended, a press
 * here), never the preview's git reads (GET /build/merge?…&records=1).
 * `hidden`: the merge card is open and shows the record itself; this one
 * still reads, so an Undo made elsewhere (chat) is told to the view.
 */
export function BranchMergeRecord({
  card,
  readKey,
  hidden = false,
  onChanged,
  onRecord,
}: {
  card: string;
  readKey: string;
  hidden?: boolean;
  onChanged: () => void;
  /** Each record read or answered (an undone one: the view stops saying
   *  the work is in the base). */
  onRecord?: (merge: MergeRecord) => void;
}) {
  const [merge, setMerge] = useState<MergeRecord | null>(null);
  const epoch = useDaemonEpoch();
  const seq = useRef(0);
  const mountedRef = useRef(true);
  const pollInFlightRef = useRef(false);
  const finishedIdRef = useRef<string | null>(null);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  // A new callback from the parent never reads again.
  const told = useRef(onRecord);
  told.current = onRecord;
  useEffect(() => {
    const n = ++seq.current;
    readMergeRecords([card]).then(
      (all) => {
        if (!mountedRef.current || n !== seq.current) return;
        const newest = all[0] ?? null;
        setMerge(newest);
        if (newest) told.current?.(newest);
      },
      () => {
        // keep what was shown
      },
    );
  }, [card, readKey, epoch]);

  const running = mergeRunning(merge);
  const poll = useCallback(async () => {
    if (!merge || pollInFlightRef.current) return;
    pollInFlightRef.current = true;
    try {
      const now = await readMerge(merge.id);
      if (!mountedRef.current || !now) return;
      setMerge(now);
      if (!mergeRunning(now) && finishedIdRef.current !== now.id) {
        finishedIdRef.current = now.id;
        told.current?.(now);
        onChanged();
      }
    } catch {
      // read again on the next beat
    } finally {
      pollInFlightRef.current = false;
    }
  }, [merge, onChanged]);
  useVisibleInterval(() => void poll(), MERGE_POLL_MS, running);

  if (!merge || hidden) return null;
  return (
    <div data-testid="branch-merge-record" className="min-w-0 space-y-1 rounded-xl bg-white/[0.03] p-2">
      {running ? (
        <p role="status" className="break-words text-[13px] text-zinc-300">
          <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden />
          {runningWords(merge)}
        </p>
      ) : (
        // Its state in the key: a record read again as undone (an Undo from
        // chat) is drawn from the record, never from a plan read before it.
        <ResultLine
          key={`${merge.id}:${merge.state}:${merge.undone}`}
          merge={merge}
          onChanged={onChanged}
          onUndone={(m) => told.current?.(m)}
        />
      )}
    </div>
  );
}

export function BranchMerge({
  card,
  base,
  onClose,
  onMerged,
  onChanged,
  onUndone,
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
  /** Review 6: an Undo here answered that the merge is undone. */
  onUndone?: (merge: MergeRecord) => void;
}) {
  const [look, setLook] = useState<MergeLook | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [merge, setMerge] = useState<MergeRecord | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const mountedRef = useRef(true);
  const busyRef = useRef(false);
  const pollInFlightRef = useRef(false);
  const finishedIdRef = useRef<string | null>(null);
  const hasLookRef = useRef(false);
  hasLookRef.current = look !== null || merge !== null;
  const problemRef = useRef<string | null>(null);
  problemRef.current = problem;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!hasLookRef.current && problemRef.current) setRetryNonce((n) => n + 1);
  }, [epoch]);

  useEffect(() => {
    let gone = false;
    setLook(null);
    setProblem(null);
    setMerge(null);
    finishedIdRef.current = null;
    readMergeLook([card]).then(
      (l) => {
        if (!gone && mountedRef.current) setLook(l);
      },
      (e) => {
        if (!gone && mountedRef.current) setProblem(errorWords(e));
      },
    );
    return () => {
      gone = true;
    };
  }, [card, retryNonce]);

  const running = mergeRunning(merge);
  const poll = useCallback(async () => {
    if (!merge || pollInFlightRef.current) return;
    pollInFlightRef.current = true;
    try {
      const now = await readMerge(merge.id);
      if (!mountedRef.current || !now) return;
      setMerge(now);
      if (!mergeRunning(now) && finishedIdRef.current !== now.id) {
        finishedIdRef.current = now.id;
        onChanged();
        if (now.state === "merged") onMerged(now);
      }
    } catch {
      // read again on the next beat
    } finally {
      pollInFlightRef.current = false;
    }
  }, [merge, onChanged, onMerged]);
  useVisibleInterval(() => void poll(), MERGE_POLL_MS, running);

  async function press() {
    if (busyRef.current || busy) return;
    const landing = look?.landings[0];
    if (!landing?.id) return;
    busyRef.current = true;
    setBusy(true);
    setProblem(null);
    try {
      const started = await startMergeAny([card], landing.id);
      if (!mountedRef.current) return;
      if (started) {
        setMerge(started);
        // A merge that already ended (it answers its record) is said now.
        if (!mergeRunning(started) && finishedIdRef.current !== started.id) {
          finishedIdRef.current = started.id;
          onChanged();
          if (started.state === "merged") onMerged(started);
        }
      }
    } catch (e) {
      if (!mountedRef.current) return;
      setProblem(errorWords(e));
      // "Changed since you looked": the card shows what is true now.
      const body = e instanceof ApiError && e.body && typeof e.body === "object" ? (e.body as Record<string, unknown>) : null;
      if (body?.preview && typeof body.preview === "object") setLook(decodeMergeLook(body.preview));
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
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
        <h3 className="min-w-0 break-words text-[14px] font-semibold text-zinc-100">{head}</h3>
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
        <p role="alert" className="break-words text-[13px] text-tone-danger">
          Emergency stop is on, so nothing is merged. Turn it off first.
        </p>
      ) : null}
      {look?.refused.map((r) => (
        <p key={r.card} role="alert" data-testid="branch-merge-refused" className="break-words text-[13px] text-zinc-300">
          {r.why}
        </p>
      ))}
      {merge ? (
        running ? (
          <p role="status" data-testid="branch-merge-running" className="break-words text-[13px] text-zinc-300">
            <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden />
            {runningWords(merge)}
          </p>
        ) : (
          <ResultLine merge={merge} onChanged={onChanged} onUndone={onUndone} />
        )
      ) : landing ? (
        <>
          {landing.merged.length ? (
            <p className="break-words text-[13px] text-zinc-300">
              Already merged into {landing.merged[0].into || landing.base}.
            </p>
          ) : null}
          <PreviewCard landing={landing} busy={busy} onMerge={() => void press()} />
          <p className="break-words text-[12px] text-zinc-500">Nothing is pushed. Undo puts it back.</p>
          {look?.merges[0] ? <ResultLine merge={look.merges[0]} onChanged={onChanged} onUndone={onUndone} /> : null}
        </>
      ) : null}
      {problem ? (
        <p role="alert" data-testid="branch-merge-problem" className="break-words text-[13px] text-tone-danger">
          {problem}
          {!look && !merge ? (
            <>
              {" "}
              <button
                type="button"
                onClick={() => setRetryNonce((n) => n + 1)}
                className="underline underline-offset-2 hover:text-zinc-100"
              >
                Try again
              </button>
            </>
          ) : null}
        </p>
      ) : null}
    </section>
  );
}
