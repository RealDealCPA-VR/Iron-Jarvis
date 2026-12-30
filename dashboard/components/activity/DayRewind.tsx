"use client";

/**
 * YOUR DAY (next leaps 40-a, master plan R2.18, idea 40 "Rewind the day"):
 * the Activity page's second tab. One day of everything Iron Jarvis changed
 * (files, settings, keys, records, memory notes), each with its before and
 * after and Undo.
 *
 *  - A date picker (Previous day / the date / Next day); today by default.
 *  - "Can't be undone" first: what has no Undo (a message sent, commands
 *    run, what Iron Jarvis keeps no way back for), each with its own why.
 *  - Then one section per place the changes came from (a chat, an agent run,
 *    a schedule, a coding session, a settings page), split by hour, newest
 *    first. Each row: what changed, when, Before and after, Undo (two
 *    presses, like the Timeline's).
 *  - Tick several and the ONE main button is **Undo these (3)**: one
 *    confirmation that lists every change by name (D-40.1), then they go
 *    back newest first; the result says how many were put back and names
 *    each that was not, with why.
 *  - A day older than the history keeps ("Keep activity history", or a
 *    cleanup run by hand) says so (`cleared`), never "changed nothing".
 *  - Calm (G7): read when the day is opened; while TODAY is on screen a new
 *    change or Undo refreshes it, at most every few seconds. Nothing moves
 *    while idle. At 390 px every row stacks and wraps (G11).
 *  - Next leaps 40-c (R5.33): **As it happened** shows the same day in time
 *    order (`?order=time`): what you asked, what ran and how it ended, what
 *    each schedule and workflow did, the reports that came in, and the
 *    changes in between, each linked to its chat or run. A change keeps its
 *    own row (tick, Before and after, Undo), so "Undo these" works the same
 *    in either view, and names its chat or run beside its time, linked.
 *    **By place** is 40-a's view, and the first one.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { CalendarDays, ChevronLeft, ChevronRight, Undo2 } from "lucide-react";
import { Button, Empty, ErrorNote, LoaderInline, SkeletonRows, SuccessNote, WarnNote } from "@/components/ui";
import { IconButton } from "@/components/IconButton";
import { Modal } from "@/components/Modal";
import { BeforeAfter } from "@/components/activity/BeforeAfter";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import {
  byHour,
  changeName,
  DAY_EVENT_TYPES,
  ORDER_PLACE,
  ORDER_TIME,
  STORY_EVENT_TYPES,
  storyByHour,
  type DayOrder,
  type StoryEntry,
  DAY_REFRESH_MS,
  FIRST_DAY,
  hourWords,
  isDay,
  readDay,
  shiftDay,
  todayLocal,
  undoMany,
  UNDO_MANY_MAX,
  type DayChange,
  type DayChanges,
  type DaySource,
  type UndoManyResult,
} from "@/lib/dayChanges";

/** Each kind of place, in one word (VOCABULARY.md). */
const SOURCE_WORDS: Record<DaySource["kind"], string> = {
  chat: "Chat",
  run: "Agent run",
  schedule: "Schedule",
  coding: "Coding session",
  settings: "Settings",
  other: "",
};

export const NOTHING_LINE = "Iron Jarvis changed nothing on this day.";
/** 40-c: an empty day, as it happened. */
export const NOTHING_HAPPENED_LINE = "Nothing is recorded for this day.";
export const STORY_MORE_LINE = "This day holds more than is shown; the newest are here.";
/** 40-c review: the event log could not be read; never "nothing" or "more". */
export const STORY_UNREAD_LINE = "The runs and reports of this day could not be read.";
/** 40-c: the two ways to show the day (VOCABULARY.md). */
const ORDERS: { value: DayOrder; label: string }[] = [
  { value: ORDER_PLACE, label: "By place" },
  { value: ORDER_TIME, label: "As it happened" },
];
// 40-a review: true of every row under it; each row says its own reason
// (a terminal's line stayed on this PC; a message sent left it).
export const CANNOT_LINE = "There is no way back for these. Each says why.";

function SourceHead({ source, count }: { source: DaySource; count: number }) {
  const kind = SOURCE_WORDS[source.kind];
  const name = source.name;
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
      {source.href ? (
        <Link href={source.href} className="min-w-0 text-sm font-medium text-zinc-100 hover:underline [overflow-wrap:anywhere]">
          {name}
        </Link>
      ) : (
        <span className="min-w-0 text-sm font-medium text-zinc-100 [overflow-wrap:anywhere]">{name}</span>
      )}
      {kind && source.kind !== "chat" && source.kind !== "settings" && (
        <span className="text-[12px] text-zinc-500">{kind}</span>
      )}
      <span className="text-[12px] text-zinc-500">
        {count} change{count === 1 ? "" : "s"}
      </span>
    </div>
  );
}

function ChangeRow({
  change,
  ticked,
  onTick,
  open,
  onOpen,
  armed,
  busy,
  disabled = false,
  onUndo,
  place,
}: {
  change: DayChange;
  ticked: boolean;
  onTick: (on: boolean) => void;
  open: boolean;
  onOpen: () => void;
  armed: boolean;
  busy: boolean;
  disabled?: boolean;
  onUndo: () => void;
  /** 40-c review: as it happened, the change's chat or run by name, linked
   *  (By place already names it in the section's head). */
  place?: { name: string; href: string };
}) {
  const name = changeName(change);
  return (
    <li data-testid="day-change" data-state={change.state} className="flex min-w-0 flex-col gap-1.5 py-2">
      <div className="flex min-w-0 flex-col gap-1 sm:flex-row sm:items-center sm:gap-3">
        <label className="flex min-w-0 flex-1 items-start gap-2">
          {change.state === "can" ? (
            <input
              type="checkbox"
              data-testid="day-change-tick"
              aria-label={`Pick ${name}`}
              checked={ticked}
              onChange={(e) => onTick(e.target.checked)}
              className="mt-0.5 shrink-0 accent-accent"
            />
          ) : (
            <span aria-hidden className="mt-0.5 inline-block w-[13px] shrink-0" />
          )}
          <span className="min-w-0 text-[13px] text-zinc-200 [overflow-wrap:anywhere]">{change.what}</span>
        </label>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 pl-[21px] sm:pl-0">
          {change.clock && <span className="text-[12px] text-zinc-500">{change.clock}</span>}
          {place?.name &&
            (place.href ? (
              <Link
                href={place.href}
                data-testid="day-change-place"
                className="min-w-0 text-[12px] text-zinc-400 hover:text-zinc-100 hover:underline [overflow-wrap:anywhere]"
              >
                {place.name}
              </Link>
            ) : (
              <span data-testid="day-change-place" className="min-w-0 text-[12px] text-zinc-500 [overflow-wrap:anywhere]">
                {place.name}
              </span>
            ))}
          {change.state === "undone" && <span className="text-[12px] text-zinc-500">Undone</span>}
          {change.state === "cannot" && (
            <span data-testid="day-change-cannot" className="text-[12px] text-tone-warn [overflow-wrap:anywhere]">
              Can&apos;t be undone: {change.why}
            </span>
          )}
          {change.hasBeforeAfter && (
            <button
              type="button"
              data-testid="day-change-open"
              aria-expanded={open}
              onClick={onOpen}
              className="text-[12px] text-zinc-400 hover:text-zinc-100"
            >
              Before and after
            </button>
          )}
          {change.state === "can" && (
            <button
              type="button"
              data-testid="day-change-undo"
              disabled={busy || disabled}
              onClick={onUndo}
              className={`inline-flex items-center gap-1 text-[12px] disabled:opacity-50 ${
                armed ? "font-medium text-tone-warn" : "text-zinc-400 hover:text-zinc-100"
              }`}
            >
              {busy ? <LoaderInline label="Undoing…" /> : <><Undo2 size={12} aria-hidden /> {armed ? "Confirm undo?" : "Undo"}</>}
            </button>
          )}
        </div>
      </div>
      {open && (
        <div className="min-w-0 pl-0 sm:pl-[21px]">
          <BeforeAfter id={change.id} />
        </div>
      )}
    </li>
  );
}

/** 40-c: one entry of the day that is not a change of its own: what you
 *  asked, a run, a workflow, a schedule, a report, what cannot be undone. */
function StoryRow({ entry }: { entry: StoryEntry }) {
  // A fold (a chat's replies in a row, calls that cannot be undone in a row)
  // spans its first to its last.
  const when =
    (entry.kind === "asked" || entry.kind === "cannot") &&
    entry.count > 1 &&
    entry.lastClock &&
    entry.lastClock !== entry.clock
      ? `${entry.clock} to ${entry.lastClock}`
      : entry.clock;
  return (
    <li
      data-testid="day-story-entry"
      data-kind={entry.kind}
      className="flex min-w-0 flex-col gap-0.5 py-2 sm:flex-row sm:items-baseline sm:gap-3"
    >
      <span className="min-w-0 text-[13px] text-zinc-200 [overflow-wrap:anywhere]">
        {entry.href ? (
          <Link href={entry.href} className="hover:underline">
            {entry.words}
          </Link>
        ) : (
          entry.words
        )}
      </span>
      <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-[12px] text-zinc-500">
        {when && <span>{when}</span>}
        {/* 40-c review: what cannot be undone names its own chat or run (the
            words above link there). */}
        {entry.kind === "cannot" && entry.place && (
          <span data-testid="day-story-place" className="min-w-0 [overflow-wrap:anywhere]">
            {entry.place}
          </span>
        )}
        {entry.ending && <span data-testid="day-story-ending">{entry.ending}</span>}
        {entry.kind === "cannot" && (
          <span className="text-tone-warn [overflow-wrap:anywhere]">Can&apos;t be undone: {entry.why}</span>
        )}
      </span>
    </li>
  );
}

export function DayRewind({
  date,
  onDate,
  order = ORDER_PLACE,
  onOrder,
}: {
  date: string;
  onDate: (next: string) => void;
  /** 40-c: by place (40-a's) or as it happened (`?order=time`). */
  order?: DayOrder;
  onOrder?: (next: DayOrder) => void;
}) {
  const inOrder = order === ORDER_TIME;
  const today = todayLocal();
  const epoch = useDaemonEpoch();
  const [day, setDay] = useState<DayChanges | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(() => new Set());
  const [opened, setOpened] = useState<Set<string>>(() => new Set());
  const [armed, setArmed] = useState<string | null>(null);
  const [undoing, setUndoing] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<UndoManyResult | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const seq = useRef(0);
  const mountedRef = useRef(true);
  const undoingRef = useRef(false);
  const undoGenRef = useRef(0);
  const viewKey = `${date}|${order}`;
  const viewKeyRef = useRef(viewKey);
  viewKeyRef.current = viewKey;
  const prevViewKeyRef = useRef(viewKey);
  const errorRef = useRef<string | null>(error);
  errorRef.current = error;
  const dayRef = useRef<DayChanges | null>(day);
  dayRef.current = day;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seq.current += 1;
      undoGenRef.current += 1;
      undoingRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const next = await readDay(date, order);
      if (!mountedRef.current || mine !== seq.current) return;
      setDay(next);
      setError(null);
      // A ticked change that cannot be undone any more is no longer ticked.
      const can = new Set(next.groups.flatMap((g) => g.changes.filter((c) => c.state === "can").map((c) => c.id)));
      setTicked((prev) => new Set([...prev].filter((id) => can.has(id))));
    } catch (e: unknown) {
      if (!mountedRef.current || mine !== seq.current) return;
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [date, order]);

  const loadRef = useRef(load);
  loadRef.current = load;

  const lastSeen = useRef<string | null>(null);
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (prevViewKeyRef.current !== viewKey) {
      prevViewKeyRef.current = viewKey;
      undoGenRef.current += 1;
      undoingRef.current = false;
      setUndoing(null);
    }
    setDay(null);
    setError(null);
    setTicked(new Set());
    setOpened(new Set());
    setArmed(null);
    setConfirming(false);
    setResult(null);
    setFailed(null);
    // 40-c review: a new day or view is read here; only what arrives after
    // it moves the list (a view's own older events never do).
    lastSeen.current = null;
    void load();
  }, [load, viewKey]);

  // C7-D9: auto-recover when the daemon comes back or token updates.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (errorRef.current || !dayRef.current) {
      setError(null);
      void load();
    }
  }, [epoch, load]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onTokenChanged = () => {
      if (errorRef.current || !dayRef.current) {
        setError(null);
        void load();
      }
    };
    window.addEventListener("ij-token-changed", onTokenChanged);
    return () => window.removeEventListener("ij-token-changed", onTokenChanged);
  }, [load]);

  // G7: while TODAY is on screen, a new change or an Undo made elsewhere
  // refreshes the list, at most once every DAY_REFRESH_MS. An older day
  // never refreshes by itself.
  // 40-c: in order, a run's start or end, a workflow's end, a schedule's
  // fire or a report moves the day too (the same pause). By place listens
  // to the changes alone, as 40-a did.
  const { events } = useEvents(20, { types: [...(inOrder ? STORY_EVENT_TYPES : DAY_EVENT_TYPES)] });
  useEffect(() => {
    const moves: readonly string[] = inOrder ? STORY_EVENT_TYPES : DAY_EVENT_TYPES;
    const newest = events.find((e) => moves.includes(e.type))?.id ?? null;
    if (lastSeen.current === null) {
      lastSeen.current = newest ?? "";
      return;
    }
    if (!newest || newest === lastSeen.current || date !== today) return;
    lastSeen.current = newest;
    // 40-c review: the pending refresh lives in a ref, so an event that does
    // not move the list (or a new window of the same events) never drops it.
    if (pending.current !== null) clearTimeout(pending.current);
    pending.current = setTimeout(() => {
      pending.current = null;
      void load();
    }, DAY_REFRESH_MS);
  }, [events, date, today, load, inOrder]);
  // A pending refresh belongs to the day and the view it was set for: a new
  // day, a new view or leaving the page drops it.
  useEffect(
    () => () => {
      if (pending.current !== null) clearTimeout(pending.current);
      pending.current = null;
    },
    [load],
  );

  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(null), 3500);
    return () => clearTimeout(t);
  }, [armed]);

  const all = useMemo(() => (day ? day.groups.flatMap((g) => g.changes) : []), [day]);
  const byId = useMemo(() => new Map(all.map((c) => [c.id, c])), [all]);
  const story = inOrder ? day?.story ?? null : null;
  const picked = useMemo(() => all.filter((c) => ticked.has(c.id)), [all, ticked]);

  const tick = (id: string, on: boolean) =>
    setTicked((prev) => {
      const next = new Set(prev);
      if (on && next.size < UNDO_MANY_MAX) next.add(id);
      else next.delete(id);
      return next;
    });
  const toggleOpen = (id: string) =>
    setOpened((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  async function putBack(ids: string[], mine: number) {
    const startKey = viewKeyRef.current;
    setFailed(null);
    setResult(null);
    try {
      const out = await undoMany(ids);
      if (!mountedRef.current || undoGenRef.current !== mine || viewKeyRef.current !== startKey) return;
      setResult(out);
      setTicked(new Set());
    } catch (e: unknown) {
      if (!mountedRef.current || undoGenRef.current !== mine || viewKeyRef.current !== startKey) return;
      setFailed(e instanceof Error ? e.message : String(e));
    } finally {
      if (mountedRef.current && undoGenRef.current === mine && viewKeyRef.current === startKey) {
        await loadRef.current();
      }
    }
  }

  async function undoOne(id: string) {
    if (undoingRef.current) return;
    if (armed !== id) {
      setArmed(id);
      return;
    }
    undoingRef.current = true;
    const mine = undoGenRef.current;
    setArmed(null);
    setUndoing(id);
    try {
      await putBack([id], mine);
    } finally {
      if (undoGenRef.current === mine) {
        undoingRef.current = false;
        if (mountedRef.current) setUndoing(null);
      }
    }
  }

  async function undoPicked() {
    if (undoingRef.current) return;
    undoingRef.current = true;
    const mine = undoGenRef.current;
    setUndoing("many");
    try {
      await putBack(picked.map((c) => c.id), mine);
    } finally {
      if (undoGenRef.current === mine) {
        undoingRef.current = false;
        if (mountedRef.current) {
          setUndoing(null);
          setConfirming(false);
        }
      }
    }
  }

  return (
    <div data-testid="day-rewind" className="flex min-w-0 flex-col gap-4">
      <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <IconButton
            label="Previous day"
            testId="day-previous"
            icon={<ChevronLeft size={15} aria-hidden />}
            disabled={date <= FIRST_DAY}
            onClick={() => onDate(shiftDay(date, -1))}
          />
          <label className="inline-flex items-center gap-1.5 text-[13px] text-zinc-300">
            <CalendarDays size={14} aria-hidden className="text-zinc-500" />
            <span className="sr-only">Day</span>
            <input
              type="date"
              data-testid="day-date"
              value={date}
              min={FIRST_DAY}
              max={today}
              onChange={(e) => {
                // 40-a review: only a day the daemon can read (FIRST_DAY to today).
                if (isDay(e.target.value, today)) onDate(e.target.value);
              }}
              className="rounded-md border border-white/10 bg-transparent px-2 py-1 text-[13px] text-zinc-200"
            />
          </label>
          <IconButton
            label="Next day"
            testId="day-next"
            icon={<ChevronRight size={15} aria-hidden />}
            disabled={date >= today}
            onClick={() => onDate(shiftDay(date, 1))}
          />
          {day?.words && <span className="text-[13px] text-zinc-400">{day.today ? `Today, ${day.words}` : day.words}</span>}
        </div>
        {onOrder && (
          <div role="group" aria-label="Show the day" data-testid="day-order" className="flex items-center gap-1 rounded-lg bg-white/[0.04] p-0.5">
            {ORDERS.map((o) => (
              <button
                key={o.value}
                type="button"
                data-testid={`day-order-${o.value}`}
                aria-pressed={order === o.value}
                onClick={() => onOrder(o.value)}
                className={`inline-flex h-7 items-center rounded-md px-2.5 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
                  order === o.value ? "bg-white/[0.08] font-medium text-zinc-100" : "text-zinc-500 hover:text-zinc-200"
                }`}
              >
                {o.label}
              </button>
            ))}
          </div>
        )}
        {picked.length > 0 && (
          <Button
            variant="primary"
            size="sm"
            data-testid="day-undo-these"
            disabled={undoing !== null}
            onClick={() => setConfirming(true)}
          >
            Undo these ({picked.length})
          </Button>
        )}
      </div>
      {picked.length >= UNDO_MANY_MAX && (
        <p data-testid="day-tick-cap" className="text-[12px] text-zinc-500">
          Up to {UNDO_MANY_MAX} changes go back at once; undo these first, then pick more.
        </p>
      )}

      {result && (
        result.skipped.length ? (
          <WarnNote>
            <span data-testid="day-result" className="[overflow-wrap:anywhere]">{result.words}</span>
          </WarnNote>
        ) : (
          <SuccessNote>
            <span data-testid="day-result" className="[overflow-wrap:anywhere]">{result.words}</span>
          </SuccessNote>
        )
      )}
      {failed && <ErrorNote>Nothing was undone: {failed}</ErrorNote>}
      {error && (
        <ErrorNote>
          <span className="flex flex-wrap items-center justify-between gap-2">
            <span>This day could not be read: {error}</span>
            <button
              type="button"
              onClick={() => {
                setError(null);
                void load();
              }}
              className="rounded-md border border-current/25 px-2.5 py-0.5 text-[12px] font-medium hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
            >
              Try again
            </button>
          </span>
        </ErrorNote>
      )}
      {!day && !error && <SkeletonRows rows={4} />}

      {/* 40-c: as it happened — what cannot be undone sits in its place. */}
      {story && story.length > 0 && (
        <ol data-testid="day-story" className="flex min-w-0 flex-col gap-2">
          {storyByHour(story).map((h, i) => (
            <li key={`${h.hour}-${i}`} className="min-w-0">
              <div className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">{hourWords(h.hour)}</div>
              <ul className="flex min-w-0 flex-col divide-y divide-white/[0.04]">
                {h.entries.map((e, j) => {
                  const c = e.kind === "change" ? byId.get(e.ref) : undefined;
                  return c ? (
                    <ChangeRow
                      key={`change-${c.id}`}
                      change={c}
                      ticked={ticked.has(c.id)}
                      onTick={(on) => tick(c.id, on)}
                      open={opened.has(c.id)}
                      onOpen={() => toggleOpen(c.id)}
                      armed={armed === c.id}
                      busy={undoing === c.id}
                      disabled={undoing !== null}
                      onUndo={() => void undoOne(c.id)}
                      place={{ name: e.place, href: e.href }}
                    />
                  ) : (
                    <StoryRow key={`${e.kind}-${e.ref}-${j}`} entry={e} />
                  );
                })}
              </ul>
            </li>
          ))}
        </ol>
      )}
      {story && story.length === 0 && !day?.cleared && !day?.storyUnread && (
        <Empty icon={<CalendarDays size={22} aria-hidden />}>{NOTHING_HAPPENED_LINE}</Empty>
      )}
      {story && day?.storyMore && <p className="text-[12px] text-zinc-500">{STORY_MORE_LINE}</p>}
      {story && day?.storyUnread && (
        <p data-testid="day-story-unread" className="text-[12px] text-zinc-500">
          {STORY_UNREAD_LINE}
        </p>
      )}

      {!inOrder && day && day.cannot.length > 0 && (
        <section data-testid="day-cannot" className="min-w-0 rounded-xl border border-white/[0.06] p-3">
          <h3 className="text-sm font-medium text-zinc-100">Can&apos;t be undone</h3>
          <p className="mt-0.5 text-[12px] text-zinc-500">{CANNOT_LINE}</p>
          <ul className="mt-2 flex min-w-0 flex-col divide-y divide-white/[0.04]">
            {day.cannot.map((c) => (
              <li key={c.id} data-testid="day-cannot-row" className="flex min-w-0 flex-col gap-0.5 py-1.5 sm:flex-row sm:items-baseline sm:gap-3">
                <span className="min-w-0 text-[13px] text-zinc-200 [overflow-wrap:anywhere]">{c.what}</span>
                <span className="min-w-0 text-[12px] text-zinc-500 [overflow-wrap:anywhere]">
                  {[
                    c.count > 1 && c.firstClock && c.firstClock !== c.clock ? `${c.firstClock} to ${c.clock}` : c.clock,
                    c.source?.name,
                    c.why,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* 40-a review: a day older than the history keeps lost its changes to
          the cleanup; it never reads as a day when nothing changed. */}
      {!inOrder && day && day.groups.length === 0 && day.cannot.length === 0 && (
        <Empty icon={<CalendarDays size={22} aria-hidden />}>
          {day.cleared ? <span data-testid="day-cleared">{day.cleared.words}</span> : NOTHING_LINE}
        </Empty>
      )}
      {inOrder && day?.cleared && (
        <p data-testid="day-cleared" className="text-[12px] text-zinc-500 [overflow-wrap:anywhere]">
          {day.cleared.words}
        </p>
      )}
      {!inOrder && day?.cleared && (day.groups.length > 0 || day.cannot.length > 0) && (
        <p data-testid="day-cleared" className="text-[12px] text-zinc-500 [overflow-wrap:anywhere]">
          {day.cleared.words}
        </p>
      )}

      {!inOrder && day?.groups.map((g) => (
        <section key={g.source.id || g.source.name} data-testid="day-group" className="min-w-0">
          <SourceHead source={g.source} count={g.changes.length} />
          {byHour(g.changes).map((h) => (
            <div key={`${g.source.id}-${h.hour}`} className="mt-1 min-w-0">
              <div className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">{hourWords(h.hour)}</div>
              <ul className="flex min-w-0 flex-col divide-y divide-white/[0.04]">
                {h.changes.map((c) => (
                  <ChangeRow
                    key={c.id}
                    change={c}
                    ticked={ticked.has(c.id)}
                    onTick={(on) => tick(c.id, on)}
                    open={opened.has(c.id)}
                    onOpen={() => toggleOpen(c.id)}
                    armed={armed === c.id}
                    busy={undoing === c.id}
                    disabled={undoing !== null}
                    onUndo={() => void undoOne(c.id)}
                  />
                ))}
              </ul>
            </div>
          ))}
        </section>
      ))}

      {!inOrder && day?.more && (
        <p className="text-[12px] text-zinc-500">This day holds more changes than are shown; the newest are here.</p>
      )}

      {confirming && (
        <Modal label="Undo these changes" onClose={() => setConfirming(false)} busy={undoing === "many"} testId="day-confirm" className="w-full max-w-lg">
          <div className="flex min-w-0 flex-col gap-3 p-5">
            <h2 className="text-base font-medium text-zinc-100">
              Undo {picked.length === 1 ? "this change" : `these ${picked.length} changes`}?
            </h2>
            <ul data-testid="day-confirm-list" className="flex max-h-72 min-w-0 list-disc flex-col gap-1 overflow-y-auto pl-5 text-[13px] text-zinc-300">
              {picked.map((c) => (
                <li key={c.id} className="[overflow-wrap:anywhere]">
                  {changeName(c)}
                  {c.clock ? <span className="text-zinc-500"> · {c.clock}</span> : null}
                </li>
              ))}
            </ul>
            <p className="text-[12px] text-zinc-500">
              They go back newest first. A change that was edited again since is left as it is, and named.
            </p>
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="secondary" size="sm" data-testid="day-confirm-cancel" disabled={undoing === "many"} onClick={() => setConfirming(false)}>
                Cancel
              </Button>
              <Button variant="primary" size="sm" data-testid="day-confirm-go" disabled={undoing === "many"} onClick={() => void undoPicked()}>
                {undoing === "many" ? <LoaderInline label="Undoing…" /> : "Undo these"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

export default DayRewind;
