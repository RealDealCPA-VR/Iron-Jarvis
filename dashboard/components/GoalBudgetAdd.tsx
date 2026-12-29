"use client";

/**
 * Leap 08-a — the line a goal shows when it PAUSED ITSELF at its budget
 * ("Budget reached: $5.00 of $5.00. Add more?") and its one press, Add
 * budget: `PATCH /goals/{id}` with the new dollar bound (the goal's other
 * bounds are kept). The daemon checks it is more than the goal has used and
 * resumes the goal (`GoalEngine.add_budget`); the change has an Undo on the
 * record of changes, like chat's `goal_update` `budget`. Leaving it paused is
 * the other answer: nothing more is said until budget is added.
 *
 * One main action (G4); the box and the button stack at 390 px (G11).
 */

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";

import { ApiError, patch } from "@/lib/api";
import { budgetPause, type GoalRecord } from "@/components/GoalsStrip";

/** The dollars a goal may use in all, offered first: twice what it had, so
 *  one press gives it as much again (never below a dollar more). */
export function suggestedBudget(g: Pick<GoalRecord, "budget" | "spent">): number {
  const had = typeof g.budget?.max_dollars === "number" ? g.budget.max_dollars : 0;
  const used = typeof g.spent?.dollars === "number" ? g.spent.dollars : 0;
  const next = Math.max(had * 2, used + 1);
  return Math.round(next * 100) / 100;
}

export function GoalBudgetAdd({
  goal,
  onChanged,
}: {
  goal: GoalRecord;
  onChanged?: () => void;
}) {
  const said = budgetPause(goal);
  const [value, setValue] = useState(() => String(suggestedBudget(goal)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevGoalIdRef = useRef(goal.id);
  const maxDollars = goal.budget?.max_dollars;
  const spentDollars = goal.spent?.dollars;
  const budgetKey = `${goal.id}\0${maxDollars ?? ""}\0${spentDollars ?? ""}`;
  const prevBudgetKeyRef = useRef(budgetKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevBudgetKeyRef.current === budgetKey) return;
    prevBudgetKeyRef.current = budgetKey;
    setValue(
      String(
        suggestedBudget({
          budget: maxDollars !== undefined ? { max_dollars: maxDollars } : undefined,
          spent: spentDollars !== undefined ? { dollars: spentDollars } : undefined,
        }),
      ),
    );
    setError(null);
  }, [budgetKey, maxDollars, spentDollars]);

  useEffect(() => {
    if (prevGoalIdRef.current === goal.id) return;
    prevGoalIdRef.current = goal.id;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
  }, [goal.id]);

  if (!said) return null;
  const n = Number(value);
  const ok = Number.isFinite(n) && n > 0;

  async function add() {
    if (!ok || busyRef.current || busy) return;
    const startedGoalId = goal.id;
    const mine = genRef.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const budget: Record<string, unknown> = { ...(goal.budget ?? {}) };
      delete budget.unlimited;
      budget.max_dollars = n;
      await patch(`/goals/${encodeURIComponent(startedGoalId)}`, { budget });
      if (!mountedRef.current || genRef.current !== mine) return;
      onChanged?.();
    } catch (e) {
      if (!mountedRef.current || genRef.current !== mine) return;
      // The daemon's own sentence ("…not more than this goal has already used…").
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      if (genRef.current === mine) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <div
      data-testid={`goal-budget-paused-${goal.id}`}
      className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/[0.07] px-3 py-2 text-xs text-amber-100"
    >
      <p className="break-words">{said}</p>
      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
        <label className="flex min-w-0 items-center gap-1.5">
          <span className="shrink-0 text-amber-100/70">Budget in all ($)</span>
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            inputMode="decimal"
            aria-label="Budget in all, in dollars"
            className="field w-24 min-w-0 py-1 text-[12px]"
          />
        </label>
        <button
          type="button"
          onClick={() => void add()}
          disabled={!ok || busy}
          className="btn-accent inline-flex items-center justify-center gap-1.5 px-3 py-1.5 text-[12px] disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : null}
          Add budget
        </button>
      </div>
      {error ? <p role="alert" className="mt-1.5 text-tone-danger">{error}</p> : null}
    </div>
  );
}
