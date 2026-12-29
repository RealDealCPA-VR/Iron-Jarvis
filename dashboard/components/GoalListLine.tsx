"use client";

/**
 * Leap 08-b — a goal's list on its Autonomy card: what is done, being done
 * and still to do, kept from one try to the next. Each try takes the next
 * items, adds what it found and records what it finished, so the list is how
 * far the goal has got, counted from its rows (never from a try's words).
 *
 * In place, when relevant (G3): nothing shows until a try has put something
 * on the list. The line is the counts ("Its list: 3 done, 1 doing, 4 still
 * to do") with one quiet press, Show the list (G4). The items are read from
 * GET /goals/{id} only while the list is open on screen, and again when the
 * goal's counts change (the goal.* events reload the goals); nothing polls
 * (G7). Each group stacks, and long names wrap, at 390 px (G11).
 *
 * An item's words were written by the goal's tries, often from what they
 * read: they are shown as plain text, never as anything that acts.
 */

import { useEffect, useRef, useState } from "react";

import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { goalListWords, type GoalList, type GoalListItem, type GoalRecord } from "@/components/GoalsStrip";

/** How many items of a group the card shows before "and N more". */
export const GOAL_LIST_SHOWN = 6;

/** The groups, in the order the card lists them, with their headings. */
export const GOAL_LIST_GROUPS: readonly { key: "doing" | "pending" | "failed" | "done"; title: string }[] = [
  { key: "doing", title: "Doing" },
  { key: "pending", title: "Still to do" },
  { key: "failed", title: "Failed" },
  { key: "done", title: "Done" },
];

function count(v: number | null | undefined): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
}

/** What changes when the list does: the refetch key while it is open. */
function listKey(g: Pick<GoalRecord, "id" | "worklist" | "last_run_at">): string {
  const s = g.worklist?.summary ?? {};
  return [g.id, s.total, s.done, s.doing, s.pending, s.failed, g.last_run_at ?? ""].join(":");
}

export function GoalListLine({ goal }: { goal: GoalRecord }) {
  const epoch = useDaemonEpoch();
  const words = goalListWords(goal);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<GoalList["items"] | null>(null);
  const [failed, setFailed] = useState(false);
  const [retryNonce, setRetryNonce] = useState(0);
  const key = listKey(goal);
  const loadedFor = useRef<string | null>(null);
  const prevEpochRef = useRef(epoch);
  const prevGoalIdRef = useRef(goal.id);

  useEffect(() => {
    if (prevGoalIdRef.current === goal.id) return;
    prevGoalIdRef.current = goal.id;
    setOpen(false);
    setItems(null);
    setFailed(false);
    loadedFor.current = null;
  }, [goal.id]);

  useEffect(() => {
    if (epoch === prevEpochRef.current) return;
    prevEpochRef.current = epoch;
    if (open && failed) {
      loadedFor.current = null;
      setFailed(false);
      setRetryNonce((n) => n + 1);
    }
  }, [epoch, open, failed]);

  useEffect(() => {
    // Read only while the list is open on screen, once per change of its
    // counts (a goal.* event reloads them): never on a timer.
    if (!open || loadedFor.current === key) return;
    let live = true;
    let settled = false;
    loadedFor.current = key;
    get<{ goal?: GoalRecord }>(`/goals/${encodeURIComponent(goal.id)}`)
      .then((r) => {
        settled = true;
        if (!live) return;
        const nextItems = r?.goal?.worklist?.items;
        setItems(nextItems && typeof nextItems === "object" ? nextItems : {});
        setFailed(false);
      })
      .catch(() => {
        settled = true;
        if (!live) return;
        // Absent beats wrong: no stale rows under the counts.
        setItems(null);
        setFailed(true);
        loadedFor.current = null;
      });
    return () => {
      live = false;
      // A read cut short (closed, or the counts moved on) is read again.
      if (!settled) loadedFor.current = null;
    };
  }, [open, key, goal.id, retryNonce]);

  if (!words) return null;
  const summary = goal.worklist?.summary ?? {};
  const totals: Record<string, number> = {
    doing: count(summary.doing),
    pending: count(summary.pending),
    failed: count(summary.failed),
    done: count(summary.done),
  };

  return (
    <div data-testid={`goal-list-${goal.id}`}>
      <dt className="inline text-zinc-600">Its list: </dt>
      <dd className="inline">
        <span data-testid={`goal-list-words-${goal.id}`}>{words}</span>{" "}
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="font-medium text-accent-soft transition-colors hover:text-accent"
        >
          {open ? "Hide the list" : "Show the list"}
        </button>
        {open ? (
          // A block inside the line's <dd>: the groups stack under it.
          <div data-testid={`goal-list-items-${goal.id}`} className="mt-1.5 space-y-2">
            {failed ? (
              <p className="text-zinc-500">
                The list could not be read just now.{" "}
                <button
                  type="button"
                  onClick={() => {
                    loadedFor.current = null;
                    setFailed(false);
                    setRetryNonce((n) => n + 1);
                  }}
                  className="font-medium text-accent-soft underline-offset-2 hover:underline"
                >
                  Try again
                </button>
                .
              </p>
            ) : items == null ? (
              <p className="text-zinc-600">Reading the list…</p>
            ) : (
              GOAL_LIST_GROUPS.map(({ key: k, title }) => {
                const rawRows = items?.[k];
                const rows: GoalListItem[] = Array.isArray(rawRows)
                  ? rawRows.slice(0, GOAL_LIST_SHOWN)
                  : [];
                if (rows.length === 0) return null;
                const more = Math.max(0, totals[k] - rows.length);
                return (
                  <div key={k} data-testid={`goal-list-group-${k}`}>
                    <div className="text-[10px] font-medium uppercase tracking-[0.1em] text-zinc-500">
                      {title} · {totals[k]}
                    </div>
                    <ul className="mt-0.5 space-y-0.5">
                      {rows.map((row) => (
                        <li key={row.id} className="break-words text-zinc-400">
                          {row.key}
                          {row.label ? <span className="text-zinc-600"> ({row.label})</span> : null}
                          {row.note && (k === "failed" || k === "done") ? (
                            <span className="text-zinc-600"> — {row.note}</span>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                    {more > 0 ? <div className="text-zinc-600">and {more} more</div> : null}
                  </div>
                );
              })
            )}
          </div>
        ) : null}
      </dd>
    </div>
  );
}
