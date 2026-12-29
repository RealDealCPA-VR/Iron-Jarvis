"use client";

/**
 * Leap 08-c — what wakes a goal, and when it tells you, on its Autonomy card.
 *
 * In place, when relevant (G3): "Wakes when …" shows only for a goal that
 * wakes on something (a watcher on a web page, an email, a file…), with how
 * often it woke and ran ("Woke 40 times, ran 6."), a line when its last try
 * found nothing new and so said nothing, and a line when its gap between
 * tries grew. A goal that reports to a chat says when it tells you, with one
 * quiet press: "Tell me less" (only when it finishes or needs you) or back,
 * "Tell me when something changes". The change has its Undo right after the
 * press (and on the record of changes). Every line is the daemon's own words;
 * each wraps at 390 px (G11). Nothing here polls: the goal.* events reload
 * the card.
 */

import { useEffect, useRef, useState } from "react";
import { Loader2, Undo2 } from "lucide-react";

import { ApiError } from "@/lib/api";
import {
  type GoalWake,
  TOLD_CHANGES,
  TOLD_LESS,
  otherTell,
  setGoalTell,
  tellPressLabel,
  undoGoalTell,
} from "@/lib/goalWake";

export function GoalWakeLine({
  goalId,
  wake,
  reports,
  onChanged,
}: {
  goalId: string;
  wake?: GoalWake | null;
  /** Does the goal report to a chat? Only then is there anything to tell. */
  reports: boolean;
  onChanged?: () => void;
}) {
  const [forGoal, setForGoal] = useState(goalId);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<{ said: string; actionId: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevGoalIdRef = useRef(goalId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevGoalIdRef.current === goalId) return;
    prevGoalIdRef.current = goalId;
    genRef.current += 1;
    busyRef.current = false;
    setForGoal(goalId);
    setBusy(false);
    setDone(null);
    setError(null);
  }, [goalId]);

  const sameGoal = forGoal === goalId;
  const shownBusy = sameGoal ? busy : false;
  const shownDone = sameGoal ? done : null;
  const shownError = sameGoal ? error : null;

  const w = wake ?? {};
  const words = (w.words ?? "").trim();
  // How often it woke shows only while something wakes it; the quiet line
  // only for a goal that reports to a chat (nothing was held back otherwise).
  const lines = [words ? w.counts_words : "", w.widened_words, w.page_problem, reports ? w.quiet_words : ""]
    .map((s) => (s ?? "").trim())
    .filter(Boolean);

  async function press() {
    if (busyRef.current || shownBusy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForGoal(goalId);
    setBusy(true);
    setError(null);
    const next = otherTell(w.tell);
    try {
      const out = await setGoalTell(goalId, next);
      if (!mountedRef.current || genRef.current !== gen) return;
      setDone({ said: next === "less" ? TOLD_LESS : TOLD_CHANGES, actionId: out.actionId });
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function undo() {
    const actionId = shownDone?.actionId;
    if (busyRef.current || shownBusy || !actionId) return;
    busyRef.current = true;
    const gen = genRef.current;
    setForGoal(goalId);
    setBusy(true);
    setError(null);
    try {
      await undoGoalTell(actionId);
      if (!mountedRef.current || genRef.current !== gen) return;
      setDone(null);
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <>
      {words ? (
        <div data-testid={`goal-wake-${goalId}`} className="break-words">
          {words}
        </div>
      ) : null}
      {lines.map((line) => (
        <div key={line} data-testid={`goal-wake-line-${goalId}`} className="break-words">
          {line}
        </div>
      ))}
      {reports ? (
        <div data-testid={`goal-tell-${goalId}`} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          {shownDone ? (
            <>
              <span>{shownDone.said}</span>
              {shownDone.actionId ? (
                <button
                  type="button"
                  data-testid={`goal-tell-undo-${goalId}`}
                  onClick={() => void undo()}
                  disabled={shownBusy}
                  className="inline-flex items-center gap-1 text-accent-soft transition-colors hover:text-accent disabled:opacity-50"
                >
                  {shownBusy ? <Loader2 size={11} className="animate-spin" /> : <Undo2 size={11} />}
                  Undo
                </button>
              ) : null}
            </>
          ) : (
            <>
              {w.tell_words ? <span>{w.tell_words}</span> : null}
              <button
                type="button"
                data-testid={`goal-tell-press-${goalId}`}
                onClick={() => void press()}
                disabled={shownBusy}
                className="text-zinc-500 underline-offset-2 transition-colors hover:text-zinc-200 hover:underline disabled:opacity-50"
              >
                {shownBusy ? <Loader2 size={11} className="inline animate-spin" /> : null} {tellPressLabel(w.tell)}
              </button>
            </>
          )}
          {shownError ? (
            <span role="alert" className="basis-full text-tone-danger">
              {shownError}
            </span>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

export default GoalWakeLine;
