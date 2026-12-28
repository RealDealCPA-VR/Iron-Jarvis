"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  TouchSensor,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import { usePolledApi } from "@/lib/useApi";
import { useEvents } from "@/lib/useEvents";
import { useDocumentVisible } from "@/lib/useDocumentVisible";
import { LoadFailedLine } from "@/components/LoadFailedLine";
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
import { codingDropAction } from "@/lib/kanban";
import { stopCard } from "@/lib/codingBoardActs";
import { layoutTeams } from "@/lib/teamLayout";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";
import { CodingCard, type CardAct } from "./CodingCard";
import { MergeCard, TonightCard } from "./CodingBoardActs";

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

/** One lane: a drop target (24-b). */
function LaneDrop({
  lane,
  className,
  label,
  children,
}: {
  lane: CodingLaneId;
  className: string;
  label: string;
  children: React.ReactNode;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: lane });
  return (
    <section
      ref={setNodeRef}
      data-lane={lane}
      data-over={isOver ? "true" : undefined}
      data-testid={`coding-lane-${lane}`}
      aria-label={label}
      className={className}
    >
      <div
        id={`coding-lane-panel-${lane}`}
        role="tabpanel"
        aria-labelledby={`coding-lane-tab-${lane}`}
        className="flex min-w-0 flex-1 flex-col"
      >
        {children}
      </div>
    </section>
  );
}

/** What the board has open after a drop or a press (24-b). */
type Opened = { kind: "tonight" | "merge"; card: CodingCardView } | null;

/**
 * The Board's Coding view (24-a, R3.6): five lanes of coding work, read from
 * the daemon's one reading (`GET /board/coding`). Read only while on screen:
 * the poll stops while the window is hidden, and a coding session's event
 * reads it again at once. At phone width ONE lane at a time, with a lane
 * picker; from `md` up, every lane side by side.
 *
 * 24-b (R4.12): a card dragged onto Queued opens "Do this tonight?"; a card
 * dragged from Ready to review onto Merged opens its merge card; nothing else
 * does anything (lib/kanban.codingDropAction). The pointer, touch and
 * keyboard drags and each card's Move to… menu go through ONE `act`.
 *
 * `projectId` (a project's page): only the coding cards of the project's
 * folders; `embedded` says nothing at all while there are none.
 */
export function CodingBoard({ projectId = "", embedded = false }: { projectId?: string; embedded?: boolean } = {}) {
  const path = projectId ? `${CODING_BOARD_PATH}?project_id=${encodeURIComponent(projectId)}` : CODING_BOARD_PATH;
  const { data, error, loading, reload } = usePolledApi<CodingBoardData>(path, CODING_BOARD_POLL_MS);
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

  const [opened, setOpened] = useState<Opened>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const stoppingIdsRef = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  /** THE one act: a drop, a keyboard drop, a card's main button and its
   *  Move to… menu all come here. */
  const act = useCallback(
    (what: CardAct, card: CodingCardView) => {
      setNote(null);
      if (what === "queue_tonight") setOpened({ kind: "tonight", card });
      else if (what === "land") setOpened({ kind: "merge", card });
      else if (what === "stop") {
        if (stoppingIdsRef.current.has(card.id)) return;
        stoppingIdsRef.current.add(card.id);
        stopCard(card)
          .then(
            () => {
              if (!mountedRef.current) return;
              setNote({ ok: true, text: `Stopping “${card.title}”.` });
              reload();
            },
            (e) => {
              if (!mountedRef.current) return;
              setNote({ ok: false, text: e instanceof Error ? e.message : String(e) });
            },
          )
          .finally(() => {
            stoppingIdsRef.current.delete(card.id);
          });
      }
    },
    [reload],
  );

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 250, tolerance: 8 } }),
    useSensor(KeyboardSensor),
  );

  function onDragEnd(e: DragEndEvent) {
    if (!e.over) return;
    const from = String(e.active.data.current?.lane ?? "");
    const card = (e.active.data.current?.card as CodingCardView | undefined) ?? null;
    const to = String(e.over.id);
    if (!card) return;
    const what = codingDropAction(from, to, card);
    // Any other drop is only a picture: the card settles back into its lane.
    if (what) act(what, card);
  }

  function toggle(id: string) {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  if (embedded && !data) return null;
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
  // A project's page shows its coding cards only when it has some.
  if (embedded && total === 0 && !opened) return null;
  const hideLanesOnError = !offline && !!error && !data;

  return (
    <div className="min-w-0 space-y-3" data-testid="coding-board">
      {embedded ? <h2 className="px-1 text-sm font-semibold text-zinc-200">Coding</h2> : null}
      {note ? (
        <p
          role={note.ok ? "status" : "alert"}
          data-testid="coding-board-note"
          className={`break-words text-[12.5px] ${note.ok ? "text-emerald-300" : "text-rose-300"}`}
        >
          {note.text}
        </p>
      ) : null}
      {opened?.kind === "tonight" ? (
        <TonightCard
          card={opened.card}
          onClose={() => setOpened(null)}
          onDone={(words) => {
            setOpened(null);
            setNote({ ok: true, text: words });
            reload();
          }}
        />
      ) : null}
      {opened?.kind === "merge" ? (
        <MergeCard card={opened.card} onClose={() => setOpened(null)} onChanged={reload} />
      ) : null}
      {offline ? <OfflineHint /> : null}
      {!offline && error ? (
        <LoadFailedLine
          thing="The board"
          error={error}
          onRetry={reload}
          testId="coding-board-load-failed"
        />
      ) : null}
      {!error && total === 0 && !embedded ? (
        <p className="text-[13px] text-zinc-400" data-testid="coding-board-empty">
          No coding work is on the board. Each coding session that changes files, each night task and each pull
          request becomes a card here, in the lane for where it stands.
        </p>
      ) : null}
      {data?.truncated ? (
        <p className="text-[12px] text-zinc-500">Only the newest 200 of each kind are shown.</p>
      ) : null}

      {!hideLanesOnError && (
        <>
          {/* The phone's lane picker: one lane at a time below md. */}
          <div role="tablist" aria-label="Lane" className="flex flex-wrap gap-1 md:hidden" data-testid="coding-lane-picker">
            {CODING_LANE_ORDER.map((lane) => {
              const w = codingLaneWords(lane);
              const active = shown === lane;
              return (
                <button
                  key={lane}
                  type="button"
                  role="tab"
                  id={`coding-lane-tab-${lane}`}
                  aria-selected={active}
                  aria-controls={`coding-lane-panel-${lane}`}
                  tabIndex={active ? 0 : -1}
                  data-testid={`coding-lane-pick-${lane}`}
                  onClick={() => setPicked(lane)}
                  onKeyDown={(e) => onTabListKeyDown(e, CODING_LANE_ORDER, shown, setPicked)}
                  className={`rounded-lg px-2.5 py-1.5 text-[12.5px] ${
                    active ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
                  }`}
                >
                  {w.title} <span className="tabular-nums text-zinc-500">{counts[lane] ?? 0}</span>
                </button>
              );
            })}
          </div>

          <DndContext sensors={sensors} onDragEnd={onDragEnd}>
            <div className="grid min-w-0 grid-cols-1 gap-4 md:grid-cols-3 xl:grid-cols-5">
              {CODING_LANE_ORDER.map((lane) => {
                const w = codingLaneWords(lane);
                const rows = layout.rows[lane];
                return (
                  <LaneDrop
                    key={lane}
                    lane={lane}
                    label={w.title}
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
                                onAct={act}
                              />
                            </div>
                          );
                        })
                      )}
                    </div>
                  </LaneDrop>
                );
              })}
            </div>
          </DndContext>
        </>
      )}
    </div>
  );
}
