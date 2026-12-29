"use client";

/**
 * Leap 08-a (review) — Mark done, for a goal ONLY YOU can finish ("Only you
 * can mark this done": no model was chosen to check it). One press:
 * `POST /goals/{id}/done` (the door chat's `goal_update` `status: done` runs
 * too). The goal ends as done, its schedule stops, and a try in progress is
 * stopped. The change is recorded with its Undo, offered right here after
 * the press (`POST /undo/{action_id}`: the goal back as it was, running or
 * paused) and on the record of changes.
 *
 * A goal Jarvis checks never shows it (it ends when its check passes).
 */

import { useEffect, useRef, useState } from "react";
import { Check, Loader2, Undo2 } from "lucide-react";

import { ApiError, post } from "@/lib/api";
import type { GoalRecord } from "@/components/GoalsStrip";
import { Button } from "@/components/ui";

export const MARK_DONE_LABEL = "Mark done";
export const MARKED_DONE_SAID = "Marked done.";

/** Does this goal offer Mark done? Only when the daemon says so. */
export function offersMarkDone(g: Pick<GoalRecord, "can_mark_done">): boolean {
  return g.can_mark_done === true;
}

export function GoalMarkDone({
  goal,
  onChanged,
}: {
  goal: GoalRecord;
  onChanged?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [actionId, setActionId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevGoalIdRef = useRef(goal.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevGoalIdRef.current === goal.id) return;
    prevGoalIdRef.current = goal.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setActionId(null);
    setError(null);
  }, [goal.id]);

  async function markDone() {
    if (busyRef.current || busy) return;
    const startedGoalId = goal.id;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const res = await post<{ action_id?: string }>(`/goals/${encodeURIComponent(startedGoalId)}/done`);
      if (!mountedRef.current || genRef.current !== mine) return;
      setActionId(typeof res?.action_id === "string" && res.action_id ? res.action_id : null);
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      // The daemon's own sentence ("…ends it when its check passes…").
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  async function undo() {
    if (busyRef.current || busy || !actionId) return;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await post<unknown>(`/undo/${encodeURIComponent(actionId)}`, {});
      if (!mountedRef.current || genRef.current !== mine) return;
      setActionId(null);
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  if (actionId) {
    return (
      <span data-testid={`goal-marked-done-${goal.id}`} className="inline-flex flex-wrap items-center gap-1.5 text-[12px]">
        <span className="inline-flex items-center gap-1 text-tone-success">
          <Check size={12} /> {MARKED_DONE_SAID}
        </span>
        <button
          type="button"
          onClick={() => void undo()}
          disabled={busy}
          className="btn-ghost inline-flex items-center gap-1 px-2 py-1 text-[12px] disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Undo2 size={12} />}
          Undo
        </button>
        {error ? <span role="alert" className="basis-full text-tone-danger">{error}</span> : null}
      </span>
    );
  }
  if (!offersMarkDone(goal)) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      {/* A card action like Run now (soft): a view keeps at most one primary
          press, and a goal paused at its budget already has Add budget. */}
      <Button
        variant="soft"
        size="sm"
        data-testid={`goal-mark-done-${goal.id}`}
        onClick={() => void markDone()}
        disabled={busy}
        title={`Mark "${goal.name}" done: only you can finish it`}
      >
        {busy ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />} {MARK_DONE_LABEL}
      </Button>
      {error ? <span role="alert" className="basis-full text-[12px] text-tone-danger">{error}</span> : null}
    </span>
  );
}
