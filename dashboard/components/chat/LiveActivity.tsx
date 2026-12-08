"use client";

/**
 * A running reply's work, behind ONE quiet line (v1.700.0).
 *
 * While a turn ran, the chat listed all of it as it happened: the model's
 * thinking, a "Working for 24 s · read 2 files" line, a row per step and the
 * step it was waiting on. Five lines of process for a reply that had not said
 * a word yet. Now there is one line, and it says what Jarvis is doing RIGHT
 * NOW, in the words the rows already use:
 *
 *   Thinking…                          (the model is working it out)
 *   Recalling what's relevant…         (the daemon's own named stage)
 *   Reading harbor.xlsx…               (the step that is running)
 *   files: scan… · 40% · reading       (and how far along it says it is)
 *   Working for 24 s · read 2 files    (the answer is being written)
 *
 * The words change as the work changes, so the line turns over by itself and
 * every word on it is true: they come from the turn's own frames, never from
 * a list of filler. A step that takes a tenth of a second would flash by, so
 * each phrase stays up for LIVE_HOLD_MS before the next one replaces it.
 *
 * Pressing the line opens everything it stands for, exactly the rows that
 * were always there (the thinking, each step with its detail); pressing it
 * again folds them. A turn with nothing to open yet (no step, no thinking)
 * shows the same line as plain text: no chevron, not a button.
 *
 * When the answer lands, the reply's own "Worked for …" line (WorkLine) takes
 * this one's place, folded the same way.
 */

import { useEffect, useId, useRef, useState } from "react";
import { ChevronRight, Loader2, Timer } from "lucide-react";
import type { ToolCard } from "@/lib/useChatStream";
import { ThinkingDisclosure } from "@/components/chat/ThinkingDisclosure";
import { TurnClock, useNow } from "@/components/chat/TurnClock";
import { LiveToolRows, liveSteps, liveWorkSummary, progressWords } from "@/components/chat/WorkLine";
import { kindWords, rowSubject } from "@/lib/stepWords";
import { stepTarget, toolKind } from "@/lib/workTarget";

/** How long a phrase stays on the line before the next may replace it. */
export const LIVE_HOLD_MS = 900;

/** The step that is running right now: the newest one when several run at
 *  once. Null when no step is running. */
export function liveNowCard(cards: readonly ToolCard[]): ToolCard | null {
  for (let i = cards.length - 1; i >= 0; i -= 1) {
    const c = cards[i];
    if (!c || c.status === "done" || typeof c.name !== "string" || !c.name.trim()) continue;
    return c;
  }
  return null;
}

/** A running step in the live rows' own words with "…" after them ("Reading
 *  harbor.xlsx…", "Searching the web for pier 9 hours…", "Running
 *  acme_lookup…"). The subject is the step's SAFE target (lib/workTarget),
 *  never a raw argument. */
function cardWords(c: ToolCard): string {
  const kind = toolKind(c.name);
  const subject = rowSubject(kind, c.name, stepTarget(c.name, c.args));
  const words = kindWords(kind, c.name, { subject: !!subject, running: true });
  return `${subject ? `${words} ${subject.text}` : words}…`;
}

/** The words for the step that is running right now (liveNowCard), or null
 *  when none is. */
export function liveNowWords(cards: readonly ToolCard[]): string | null {
  const c = liveNowCard(cards);
  return c ? cardWords(c) : null;
}

/**
 * `words`, but each value stays for at least `holdMs` once shown: a change
 * that arrives sooner waits out the rest, and only the NEWEST waiting value
 * is shown when the hold ends (the ones in between were over before anyone
 * could read them). The first value shows at once.
 */
export function useHeldWords(words: string, holdMs: number = LIVE_HOLD_MS): string {
  const [shown, setShown] = useState(words);
  const shownAt = useRef(Date.now());
  useEffect(() => {
    if (words === shown) return;
    const swap = () => {
      shownAt.current = Date.now();
      setShown(words);
    };
    const wait = holdMs - (Date.now() - shownAt.current);
    if (wait <= 0) {
      swap();
      return;
    }
    const t = window.setTimeout(swap, wait);
    return () => window.clearTimeout(t);
  }, [words, shown, holdMs]);
  return shown;
}

/** "Working for 24 s · read 2 files": the line while the answer is being
 *  written. A leaf that ticks itself, like the live rows' own summary. */
function LiveCount({ cards, since }: { cards: readonly ToolCard[]; since: number | null }) {
  const now = useNow(since != null);
  const ms = since != null ? Math.max(0, now - since) : null;
  return <>{liveWorkSummary(liveSteps(cards), ms)}</>;
}

export interface LiveActivityProps {
  /** The turn's tool calls so far (the stream's own cards). */
  cards: readonly ToolCard[];
  /** When the turn started (client clock); null when not known. */
  since: number | null;
  /** The model's reasoning so far; empty when it sent none. */
  thinking?: string;
  /** What the turn is waiting on BEFORE its answer starts ("Thinking…",
   *  "Reading your files…"); null once the answer's words are flowing. */
  waiting: string | null;
}

const LINE = "flex min-w-0 max-w-full items-center gap-2 text-[13px] leading-5 text-zinc-500";

export function LiveActivity({ cards, since, thinking = "", waiting }: LiveActivityProps) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  // What it is doing now: the running step first, else what it waits on.
  const running = liveNowCard(cards);
  const runningWords = running ? cardWords(running) : null;
  const now = useHeldWords(runningWords ?? waiting ?? "");
  // How far along the running step says it is (an app's progress report):
  // it used to show on the step's row, so the line says it. Only beside that
  // step's own words, never beside a phrase still held from an earlier one.
  const progress = running?.progress && now === runningWords ? progressWords(running.progress) : null;
  const hasThinking = thinking.trim().length > 0;
  const hasDetail = cards.length > 0 || hasThinking;
  // The answer is flowing and the turn did no work worth a line: nothing.
  if (!now && !hasDetail) return null;
  const start = typeof since === "number" && Number.isFinite(since) ? since : null;
  const words = now ? (
    <>
      <Loader2 size={14} aria-hidden="true" className="shrink-0 animate-spin" />
      <span data-testid="live-activity-words" className="ij-shimmer min-w-0 truncate text-zinc-300">
        {now}
      </span>
      {progress ? (
        <span data-testid="live-activity-progress" className="min-w-0 truncate">
          · {progress}
        </span>
      ) : null}
      {/* The clock ticks every second: never read out each time it does. */}
      <span aria-live="off" className="shrink-0">
        <TurnClock since={start} />
      </span>
    </>
  ) : (
    <>
      <Timer size={14} aria-hidden="true" className="shrink-0" />
      <span data-testid="live-activity-words" aria-live="off" className="min-w-0 truncate tabular-nums">
        <LiveCount cards={cards} since={start} />
      </span>
    </>
  );
  if (!hasDetail) {
    // Nothing to open yet: the same line, as plain text.
    return (
      <div data-testid="live-activity" data-state={now ? "now" : "count"} className={LINE}>
        {words}
      </div>
    );
  }
  return (
    <div data-testid="live-activity" data-state={now ? "now" : "count"} className="grid min-w-0 gap-1">
      <button
        type="button"
        data-testid="live-activity-toggle"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        title={open ? "Hide the steps" : "Show the steps"}
        onClick={() => setOpen((v) => !v)}
        className={`${LINE} w-fit text-left transition-colors hover:text-zinc-300 focus-visible:text-zinc-300 focus-visible:underline focus-visible:underline-offset-[3px] focus-visible:outline-none motion-reduce:transition-none`}
      >
        {words}
        <ChevronRight
          size={14}
          aria-hidden="true"
          className={`shrink-0 transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        />
      </button>
      {open && (
        <div
          id={panelId}
          data-testid="live-activity-rows"
          className="ml-[7px] grid min-w-0 gap-1 border-l border-white/[0.08] pl-3"
        >
          {hasThinking ? <ThinkingDisclosure text={thinking} live={waiting !== null} /> : null}
          {/* The line above carries the one clock and the count. */}
          <LiveToolRows cards={cards} since={start} summary={false} />
        </div>
      )}
    </div>
  );
}
