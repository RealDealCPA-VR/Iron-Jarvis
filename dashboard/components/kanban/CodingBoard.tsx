"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { usePolledApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { OfflineHint, Skeleton } from "@/components/ui";
import type { Tone } from "@/components/ui";
import {
  CODING_BOARD_EVENTS,
  CODING_BOARD_PATH,
  CODING_BOARD_POLL_MS,
  CODING_LANE_EMPTY,
  CODING_LANE_HINT,
  CODING_LANE_ORDER,
  codingLanes,
  codingLaneWords,
  defaultLane,
  type CodingBoardData,
  type CodingCardView,
  type CodingLaneId,
} from "@/lib/codingBoard";
import { layoutTeams } from "./KanbanBoard";
import { CodingCard } from "./CodingCard";

const DOT: Record<Tone, string> = {
  cyan: "bg-accent",
  amber: "bg-amber-400",
  green: "bg-emerald-400",
  red: "bg-rose-400",
  slate: "bg-zinc-500",
  violet: "bg-violet-400",
};
const TEXT: Record<Tone, string> = {
  cyan: "text-accent-soft",
  amber: "text-amber-300",
  green: "text-emerald-300",
  red: "text-rose-300",
  slate: "text-zinc-300",
  violet: "text-violet-300",
};

/** "2 attempts", "1 helper", "2 attempts, 1 helper". */
function childWords(kids: CodingCardView[]): string {
  const attempts = kids.filter((k) => k.kind === "attempt").length;
  const helpers = kids.length - attempts;
  const parts: string[] = [];
  if (attempts) parts.push(`${attempts} attempt${attempts === 1 ? "" : "s"}`);
  if (helpers) parts.push(`${helpers} helper${helpers === 1 ? "" : "s"}`);
  return parts.join(", ");
}

/**
 * The Board's Coding view (24-a, R3.6): five lanes of coding work, read from
 * the daemon's one reading (`GET /board/coding`). Read only while on screen:
 * the poll stops while the window is hidden, and a coding session's event
 * reads it again at once. At phone width ONE lane at a time, with a lane
 * picker; from `md` up, every lane side by side.
 */
export function CodingBoard() {
  const { data, error, loading, reload } = usePolledApi<CodingBoardData>(CODING_BOARD_PATH, CODING_BOARD_POLL_MS);
  const visible = useDocumentVisible();
  const { events } = useEvents(5, { types: [...CODING_BOARD_EVENTS] });
  const newest = events[0];
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    // A coding session's event (a reply ended, a night task, a check): read
    // the board again, once for a burst, and never while the window is
    // hidden (the visible edge reads it anyway).
    if (!newest || !visible) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      timer.current = null;
      reload();
    }, 1500);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newest]);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const lanes = useMemo(() => codingLanes(data), [data]);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const parents = useMemo(() => data?.parents ?? {}, [data]);
  const layout = useMemo(
    () => layoutTeams(lanes, parents, collapsed, CODING_LANE_ORDER),
    [lanes, parents, collapsed],
  );
  const kidsOf = useMemo(() => {
    const m = new Map<string, CodingCardView[]>();
    for (const lane of CODING_LANE_ORDER) {
      for (const c of lanes[lane]) {
        const p = parents[c.id];
        if (!p) continue;
        const arr = m.get(p);
        if (arr) arr.push(c);
        else m.set(p, [c]);
      }
    }
    return m;
  }, [lanes, parents]);
  const counts = data?.counts ?? {};
  const [picked, setPicked] = useState<CodingLaneId | null>(null);
  const shown = picked ?? defaultLane(counts);
  const offline = !!error && error.status === 0;

  function toggle(id: string) {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  if (loading && !data) {
    return (
      <div className="grid grid-cols-1 gap-4 md:grid-cols-3 xl:grid-cols-5" data-testid="coding-board-loading">
        {CODING_LANE_ORDER.map((lane) => (
          <div key={lane} className="space-y-3">
            <Skeleton className="h-6 w-32" />
            <Skeleton className="h-24 w-full" />
          </div>
        ))}
      </div>
    );
  }

  const total = CODING_LANE_ORDER.reduce((n, lane) => n + (counts[lane] ?? 0), 0);

  return (
    <div className="min-w-0 space-y-3" data-testid="coding-board">
      {offline ? <OfflineHint /> : null}
      {!offline && error ? (
        <p className="text-[13px] text-rose-300">The board could not be read: {error.message}</p>
      ) : null}
      {!error && total === 0 ? (
        <p className="text-[13px] text-zinc-400" data-testid="coding-board-empty">
          No coding work is on the board. Each coding session that changes files, each night task and each pull
          request becomes a card here, in the lane for where it stands.
        </p>
      ) : null}
      {data?.truncated ? (
        <p className="text-[12px] text-zinc-500">Only the newest 200 of each kind are shown.</p>
      ) : null}

      {/* The phone's lane picker: one lane at a time below md. */}
      <div role="tablist" aria-label="Lane" className="flex flex-wrap gap-1 md:hidden" data-testid="coding-lane-picker">
        {CODING_LANE_ORDER.map((lane) => {
          const w = codingLaneWords(lane);
          return (
            <button
              key={lane}
              type="button"
              role="tab"
              aria-selected={shown === lane}
              data-testid={`coding-lane-pick-${lane}`}
              onClick={() => setPicked(lane)}
              className={`rounded-lg px-2.5 py-1.5 text-[12.5px] ${
                shown === lane ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
              }`}
            >
              {w.title} <span className="tabular-nums text-zinc-500">{counts[lane] ?? 0}</span>
            </button>
          );
        })}
      </div>

      <div className="grid min-w-0 grid-cols-1 gap-4 md:grid-cols-3 xl:grid-cols-5">
        {CODING_LANE_ORDER.map((lane) => {
          const w = codingLaneWords(lane);
          const rows = layout.rows[lane];
          return (
            <section
              key={lane}
              data-lane={lane}
              data-testid={`coding-lane-${lane}`}
              aria-label={w.title}
              className={`${shown === lane ? "flex" : "hidden"} min-w-0 flex-col md:flex`}
            >
              <div className="mb-2 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 px-1">
                <div className="flex items-center gap-2">
                  <span className={`h-2.5 w-2.5 rounded-full ${DOT[w.tone]}`} />
                  <h2 className={`text-sm font-semibold ${TEXT[w.tone]}`}>{w.title}</h2>
                  <span className="rounded-full bg-white/[0.06] px-2 py-0.5 text-[11px] font-medium tabular-nums text-zinc-400">
                    {counts[lane] ?? 0}
                  </span>
                </div>
                <span className="text-[11px] text-zinc-600">{CODING_LANE_HINT[lane]}</span>
              </div>
              <div className="flex min-w-0 flex-1 flex-col gap-2 rounded-2xl border border-white/[0.04] bg-ink-900/40 p-2">
                {rows.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-white/[0.07] py-6 text-center text-xs text-zinc-600">
                    {CODING_LANE_EMPTY[lane]}
                  </div>
                ) : (
                  rows.map(({ session: card, depth }) => {
                    const kids = kidsOf.get(card.id) ?? [];
                    return (
                      <div key={card.id} className="min-w-0">
                        <CodingCard
                          card={card}
                          depth={depth}
                          childWords={kids.length ? childWords(kids) : ""}
                          collapsed={collapsed.has(card.id)}
                          onToggle={kids.length ? () => toggle(card.id) : undefined}
                        />
                      </div>
                    );
                  })
                )}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
