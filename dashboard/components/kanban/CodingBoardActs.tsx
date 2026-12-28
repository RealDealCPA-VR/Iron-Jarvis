"use client";

/**
 * ACT FROM THE BOARD (24-b, R4.12; lib/codingBoardActs and the daemon's
 * routes/board_act.py): the two cards a drop opens on the Board's Coding view.
 *
 *  - "Do this tonight?" (a drop on Queued): what tonight would do, read before
 *    anything is queued — carry the session on in that session, or a new night
 *    task in its folder with a summary of it — and when it runs. Queue it puts
 *    it on Tonight's list; Not now does nothing.
 *  - The merge card (a drop from Ready to review on Merged): 25-a's preview of
 *    ONE branch — its commits, its files with lines added and removed, the
 *    branch it goes into, the tests run after it, a clash said before any
 *    press. Merge it merges exactly that (the preview's id); the result and
 *    its Undo are 25-a's own record, read again only while it runs and the
 *    window is visible.
 *
 * At 390 px every line wraps; nothing sits side by side.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, X } from "lucide-react";
import { ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { Button } from "@/components/ui";
import { PreviewCard, ResultLine } from "@/components/harness/LastNightMerge";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { MERGE_POLL_MS, decodeLanding, mergeRunning, readMerge, runningWords, type MergeRecord } from "@/lib/nightLand";
import type { CodingCardView } from "@/lib/codingBoard";
import {
  NOT_NOW,
  TONIGHT_DONE,
  TONIGHT_HEAD,
  TONIGHT_PRESS,
  queueTonight,
  readMergeLook,
  readTonight,
  startBoardMerge,
  type MergeLookView,
  type TonightLook,
} from "@/lib/codingBoardActs";

function errorWords(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function Shell({
  testId,
  head,
  onClose,
  children,
}: {
  testId: string;
  head: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  return (
    <section
      role="region"
      aria-label={head}
      data-testid={testId}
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
      {children}
    </section>
  );
}

const POLL_MAX_FAILS = 3;

/** The "Do this tonight?" card. */
export function TonightCard({
  card,
  onClose,
  onDone,
}: {
  card: CodingCardView;
  onClose: () => void;
  onDone: (words: string) => void;
}) {
  const [look, setLook] = useState<TonightLook | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [retryNonce, setRetryNonce] = useState(0);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const pressSeqRef = useRef(0);
  const prevCardIdRef = useRef(card.id);
  const cardIdRef = useRef(card.id);
  cardIdRef.current = card.id;
  const hasLookRef = useRef(false);
  hasLookRef.current = look !== null;
  const problemRef = useRef<string | null>(null);
  problemRef.current = problem;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      pressSeqRef.current += 1;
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
    if (prevCardIdRef.current !== card.id) {
      prevCardIdRef.current = card.id;
      pressSeqRef.current += 1;
      busyRef.current = false;
      setBusy(false);
    }
    const seq = ++seqRef.current;
    setLook(null);
    setProblem(null);
    readTonight(card.id).then(
      (l) => {
        if (mountedRef.current && seq === seqRef.current) setLook(l);
      },
      (e) => {
        if (mountedRef.current && seq === seqRef.current) setProblem(errorWords(e));
      },
    );
    return () => {
      seqRef.current += 1;
    };
  }, [card.id, retryNonce]);

  async function press() {
    if (busyRef.current || busy || !look?.from) return;
    busyRef.current = true;
    const startedCard = cardIdRef.current;
    const myPress = ++pressSeqRef.current;
    setBusy(true);
    setProblem(null);
    try {
      await queueTonight(look.from);
      if (!mountedRef.current || cardIdRef.current !== startedCard || pressSeqRef.current !== myPress) return;
      onDone(TONIGHT_DONE);
    } catch (e) {
      if (mountedRef.current && cardIdRef.current === startedCard && pressSeqRef.current === myPress) {
        setProblem(errorWords(e));
      }
    } finally {
      if (cardIdRef.current === startedCard && pressSeqRef.current === myPress) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <Shell testId="coding-tonight-card" head={TONIGHT_HEAD} onClose={onClose}>
      <p className="break-words text-[13px] text-zinc-200">{card.title}</p>
      {!look && !problem ? <Loader2 size={14} className="animate-spin text-zinc-500" aria-label="Reading" /> : null}
      {look && look.refused ? (
        <p role="alert" data-testid="coding-tonight-refused" className="break-words text-[12.5px] text-zinc-300">
          {look.refused}
        </p>
      ) : null}
      {look && !look.refused ? (
        <>
          <p data-testid="coding-tonight-sentence" className="break-words text-[12.5px] text-zinc-300">
            {look.sentence}
          </p>
          <p className="break-words text-[12px] text-zinc-400">{look.when}</p>
          <p className="break-words text-[12px] text-zinc-500">
            Its words: <span className="text-zinc-300">{look.words}</span>
          </p>
        </>
      ) : null}
      {problem ? (
        <p role="alert" className="break-words text-[12.5px] text-tone-danger">
          {problem}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {look && !look.refused && look.from ? (
          <Button variant="primary" size="sm" data-testid="coding-tonight-confirm" disabled={busy} onClick={press}>
            {busy ? <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden /> : null}
            {TONIGHT_PRESS}
          </Button>
        ) : null}
        {!look && problem ? (
          <Button
            variant="secondary"
            size="sm"
            data-testid="coding-tonight-retry"
            onClick={() => setRetryNonce((n) => n + 1)}
          >
            Try again
          </Button>
        ) : null}
        <Button variant="secondary" size="sm" onClick={onClose}>
          {look && !look.refused ? NOT_NOW : "Close"}
        </Button>
      </div>
    </Shell>
  );
}

/** The merge card: what would be merged, then Merge it. */
export function MergeCard({
  card,
  onClose,
  onChanged,
}: {
  card: CodingCardView;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [look, setLook] = useState<MergeLookView | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [merge, setMerge] = useState<MergeRecord | null>(null);
  const [pollStopped, setPollStopped] = useState(false);
  const [retryNonce, setRetryNonce] = useState(0);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const seqRef = useRef(0);
  const pressSeqRef = useRef(0);
  const pollSeqRef = useRef(0);
  const prevCardIdRef = useRef(card.id);
  const cardIdRef = useRef(card.id);
  cardIdRef.current = card.id;
  const pollInFlightRef = useRef(false);
  const pollFailsRef = useRef(0);
  const finishedIdRef = useRef<string | null>(null);
  const hasLookRef = useRef(false);
  hasLookRef.current = look !== null || merge !== null;
  const problemRef = useRef<string | null>(null);
  problemRef.current = problem;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      pressSeqRef.current += 1;
      pollSeqRef.current += 1;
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
    if (prevCardIdRef.current !== card.id) {
      prevCardIdRef.current = card.id;
      pressSeqRef.current += 1;
      pollSeqRef.current += 1;
      busyRef.current = false;
      pollInFlightRef.current = false;
      setBusy(false);
    }
    const seq = ++seqRef.current;
    setLook(null);
    setProblem(null);
    setMerge(null);
    setPollStopped(false);
    pollFailsRef.current = 0;
    finishedIdRef.current = null;
    readMergeLook(card.id).then(
      (l) => {
        if (mountedRef.current && seq === seqRef.current) setLook(l);
      },
      (e) => {
        if (mountedRef.current && seq === seqRef.current) setProblem(errorWords(e));
      },
    );
    return () => {
      seqRef.current += 1;
    };
  }, [card.id, retryNonce]);

  const running = mergeRunning(merge) && !pollStopped;
  const poll = useCallback(async () => {
    if (!merge || pollInFlightRef.current) return;
    pollInFlightRef.current = true;
    const startedCard = cardIdRef.current;
    const pollSeq = ++pollSeqRef.current;
    const mergeId = merge.id;
    try {
      const now = await readMerge(mergeId);
      if (!mountedRef.current || cardIdRef.current !== startedCard || pollSeq !== pollSeqRef.current) return;
      pollFailsRef.current = 0;
      if (now) {
        setMerge(now);
        if (!mergeRunning(now) && finishedIdRef.current !== now.id) {
          finishedIdRef.current = now.id;
          onChanged();
        }
      }
    } catch (e) {
      if (!mountedRef.current || cardIdRef.current !== startedCard || pollSeq !== pollSeqRef.current) return;
      pollFailsRef.current += 1;
      if (pollFailsRef.current >= POLL_MAX_FAILS) {
        setPollStopped(true);
        setProblem(errorWords(e) || "Could not check merge status. Try again.");
      }
    } finally {
      if (pollSeq === pollSeqRef.current) pollInFlightRef.current = false;
    }
  }, [merge, onChanged]);
  useVisibleInterval(() => void poll(), MERGE_POLL_MS, running);

  async function press() {
    if (busyRef.current || busy) return;
    const id = look?.landing?.id;
    if (!id) return;
    busyRef.current = true;
    const startedCard = cardIdRef.current;
    const myPress = ++pressSeqRef.current;
    setBusy(true);
    setProblem(null);
    try {
      const started = await startBoardMerge(startedCard, id);
      if (!mountedRef.current || cardIdRef.current !== startedCard || pressSeqRef.current !== myPress) return;
      if (started) {
        pollFailsRef.current = 0;
        setPollStopped(false);
        setMerge(started);
        if (!mergeRunning(started) && finishedIdRef.current !== started.id) {
          finishedIdRef.current = started.id;
          onChanged();
        }
      }
    } catch (e) {
      if (!mountedRef.current || cardIdRef.current !== startedCard || pressSeqRef.current !== myPress) return;
      setProblem(errorWords(e));
      // "Changed since you looked": the card shows what is true now.
      const body = e instanceof ApiError && e.body && typeof e.body === "object" ? (e.body as Record<string, unknown>) : null;
      const fresh = body?.preview && typeof body.preview === "object" ? (body.preview as Record<string, unknown>) : null;
      if (fresh && look) setLook({ ...look, landing: decodeLanding(fresh.landing) });
    } finally {
      if (cardIdRef.current === startedCard && pressSeqRef.current === myPress) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  const head = `Merge ${look?.title || card.title}?`;
  const landing = look?.landing ?? null;
  return (
    <Shell testId="coding-merge-card" head={head} onClose={onClose}>
      {!look && !problem ? <Loader2 size={14} className="animate-spin text-zinc-500" aria-label="Reading" /> : null}
      {look?.emergencyStop ? (
        <p role="alert" className="break-words text-[12.5px] text-tone-danger">
          Emergency stop is on, so nothing is merged. Turn it off first.
        </p>
      ) : null}
      {merge ? (
        running ? (
          <p role="status" data-testid="coding-merge-running" className="break-words text-[12.5px] text-zinc-300">
            <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden />
            {runningWords(merge)}
          </p>
        ) : pollStopped ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              data-testid="coding-merge-poll-retry"
              onClick={() => {
                pollFailsRef.current = 0;
                setProblem(null);
                setPollStopped(false);
              }}
            >
              Try again
            </Button>
          </div>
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
          {look?.merges[0] ? <ResultLine merge={look.merges[0]} onChanged={onChanged} /> : null}
        </>
      ) : null}
      {problem ? (
        <p role="alert" data-testid="coding-merge-problem" className="break-words text-[12.5px] text-tone-danger">
          {problem}
        </p>
      ) : null}
      {!look && !merge && problem ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            data-testid="coding-merge-retry"
            onClick={() => setRetryNonce((n) => n + 1)}
          >
            Try again
          </Button>
        </div>
      ) : null}
    </Shell>
  );
}
