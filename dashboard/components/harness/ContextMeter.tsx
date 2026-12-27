"use client";

/**
 * HOW FULL THE CONVERSATION IS, and Compact (v1.374.0, IJ harness part 2
 * Phase 3).
 *
 * A small quiet ring in the session's box row with the percent beside it —
 * the DAEMON's reading of the newest reply (lib/buildContext: the planner's
 * own numbers for that turn, never a guess here). Past the offer threshold
 * (the daemon's `level`, 70 % by default) the ring takes the warning tone and
 * a **Compact** press appears beside it: the session's own model writes a
 * checked summary of the older turns, which later turns read in their place
 * (the conversation shown here is never cut). Once a summary stands, the
 * meter says the earlier turns are summarized and opens the summary itself
 * (the chat's CompactionCard), until the next reply's reading replaces it.
 *
 * Colours only through the theme's tokens; whole-pixel sizes.
 */

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Layers, Loader2, X } from "lucide-react";
import { meterTitle, type TurnContext } from "@/lib/buildContext";
import { hasOpenModal } from "@/components/Modal";
import { COMPACTION_OFFER_BUTTON } from "@/lib/chatControlWords";
import { ContextBreakdown } from "@/components/harness/ContextBreakdown";
import type { ContextReading } from "@/lib/contextBreakdown";
import { formatTokens } from "@/lib/format";

const RING = 14;
const STROKE = 2;

function Ring({ percent, warn }: { percent: number; warn: boolean }) {
  const r = (RING - STROKE) / 2;
  const c = 2 * Math.PI * r;
  const filled = Math.max(0, Math.min(1, percent / 100));
  return (
    <svg width={RING} height={RING} viewBox={`0 0 ${RING} ${RING}`} aria-hidden className="shrink-0 -rotate-90">
      <circle cx={RING / 2} cy={RING / 2} r={r} fill="none" strokeWidth={STROKE} className="stroke-white/[0.12]" />
      <circle
        cx={RING / 2}
        cy={RING / 2}
        r={r}
        fill="none"
        strokeWidth={STROKE}
        strokeDasharray={`${c * filled} ${c}`}
        strokeLinecap="round"
        className={warn ? "stroke-tone-warn" : "stroke-zinc-500"}
      />
    </svg>
  );
}

function focusable(el: HTMLElement | null | undefined): el is HTMLElement {
  return !!el && el !== document.body && el.isConnected;
}

function MeterPopover({
  reading,
  configuredWindow,
  cachedPct,
  breakdown,
  offer,
  onCompact,
  onClose,
}: {
  reading: TurnContext | null;
  configuredWindow: number | null;
  cachedPct: number | null;
  breakdown: ContextReading | null;
  offer: boolean;
  onCompact: () => void;
  onClose: () => void;
}) {
  const panelRef = useRef<HTMLDivElement>(null);
  const openerRef = useRef<HTMLElement | null>(
    typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null,
  );

  // Capture-phase Escape so closing this popover never also cancels a running turn.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing) return;
      if (hasOpenModal()) return;
      e.preventDefault();
      e.stopPropagation();
      onClose();
    };
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target || panelRef.current?.contains(target)) return;
      if (openerRef.current?.contains(target)) return;
      onClose();
    };
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("mousedown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("mousedown", onPointerDown, true);
    };
  }, [onClose]);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    panel?.focus();
    return () => {
      const now = document.activeElement;
      const lost = !now || now === document.body || (panel?.contains(now) ?? false);
      if (!lost) return;
      const opener = openerRef.current;
      if (focusable(opener) && !(panel?.contains(opener) ?? false)) {
        opener.focus();
      }
    };
  }, []);

  const totalWindow = reading?.window ?? configuredWindow ?? null;
  const remaining =
    reading && reading.used !== null && reading.window > 0
      ? Math.max(0, reading.window - reading.used)
      : totalWindow;
  const fallbackReading: ContextReading | null =
    breakdown ??
    (reading
      ? {
          source: "app",
          used: reading.used ?? Math.round((reading.percent / 100) * reading.window),
          window: reading.window,
          percent: reading.percent,
          parts: [],
          extra: [],
          lists: [],
          autoCompact: null,
          at: null,
        }
      : null);

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-label="Conversation room"
      tabIndex={-1}
      data-testid="harness-context-popover"
      className="fixed bottom-24 right-4 z-50 max-h-[min(70vh,520px)] w-[min(24rem,calc(100vw-2rem))] overflow-y-auto rounded-xl border border-white/[0.08] bg-ink-900/95 p-3 text-left shadow-xl outline-none backdrop-blur"
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-[13px] font-medium text-zinc-200">Conversation room</span>
        <button
          type="button"
          data-testid="harness-context-popover-close"
          aria-label="Close"
          title="Close"
          onClick={onClose}
          className="-mr-1 rounded-md p-1 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          <X size={14} aria-hidden />
        </button>
      </div>
      {remaining !== null ? (
        <p data-testid="harness-context-remaining" className="mb-1.5 text-[12px] text-zinc-400">
          {reading
            ? `About ${formatTokens(remaining)} of room left.`
            : `About ${formatTokens(remaining)} of room available before the first message.`}
        </p>
      ) : null}
      {cachedPct !== null && cachedPct > 0 ? (
        <p data-testid="harness-context-cached" className="mb-2 text-[12px] text-tone-success">
          Reused {cachedPct}% of the last prompt from memory.
        </p>
      ) : null}
      <ContextBreakdown
        prefix="harness-meter"
        reading={fallbackReading}
        warn={offer}
        emptyWords={
          totalWindow
            ? `Up to ~${formatTokens(totalWindow)} fits in a single turn. Send a message to see what fills it.`
            : "Send a message to see how full this conversation is."
        }
        compact={
          offer
            ? {
                onPress: () => {
                  onClose();
                  onCompact();
                },
                blocked: "",
                label: COMPACTION_OFFER_BUTTON,
              }
            : null
        }
      />
    </div>
  );
}

export function ContextMeter({
  reading,
  offer,
  summarized,
  busy,
  onCompact,
  onViewSummary,
  configuredWindow = null,
  cachedPct = null,
  breakdown = null,
}: {
  /** The newest reply's reading (null: nothing to show yet). */
  reading: TurnContext | null;
  /** The daemon says the conversation is past the offer threshold. */
  offer: boolean;
  /** A summary stands in for the earlier turns (made after the reading). */
  summarized: boolean;
  /** A Compact is under way. */
  busy: boolean;
  onCompact: () => void;
  onViewSummary: () => void;
  /** Configured room of the chosen model before the first reply lands. */
  configuredWindow?: number | null;
  /** Share of the last prompt reused from cache (0..100), when reported. */
  cachedPct?: number | null;
  /** Structured breakdown from the newest reply, when available. */
  breakdown?: ContextReading | null;
}) {
  const [open, setOpen] = useState(false);

  if (busy) {
    return (
      <span
        data-testid="harness-context-meter"
        data-state="compacting"
        role="status"
        className="flex shrink-0 items-center gap-1.5 px-1 text-[12px] text-zinc-500"
      >
        <Loader2 size={12} className="animate-spin" aria-hidden />
        Summarizing earlier turns…
      </span>
    );
  }
  if (summarized) {
    return (
      <button
        type="button"
        data-testid="harness-context-meter"
        data-state="summarized"
        onClick={onViewSummary}
        title="The model reads a summary in place of the earlier turns; the full conversation is kept. Press to read the summary."
        className="flex shrink-0 items-center gap-1.5 rounded-md px-1 text-[12px] text-zinc-500 transition-colors hover:text-zinc-200"
      >
        <Layers size={12} aria-hidden />
        Earlier turns summarized
      </button>
    );
  }
  const hasConfigured = typeof configuredWindow === "number" && Number.isFinite(configuredWindow) && configuredWindow > 0;
  if (!reading && !hasConfigured) return null;

  const warn = offer;
  const preTurnLabel = !reading && hasConfigured ? `~${formatTokens(configuredWindow)} room` : null;
  const triggerTitle = reading
    ? meterTitle(reading)
    : `This model can read up to about ${formatTokens(configuredWindow!)} at once. Click to inspect room.`;

  return (
    <span className="relative flex shrink-0 items-center gap-1">
      <button
        type="button"
        data-testid="harness-context-meter"
        data-state={reading ? (warn ? "full" : "ok") : "ready"}
        aria-label={reading ? "How full the conversation is for this model" : "Available room for this model"}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={triggerTitle}
        onClick={() => setOpen((v) => !v)}
        className={`flex items-center gap-1 rounded-md px-1 py-0.5 text-[12px] tabular-nums transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
          warn ? "text-tone-warn" : "text-zinc-500 hover:text-zinc-300"
        }`}
      >
        <Ring percent={reading ? reading.percent : 0} warn={warn} />
        {reading ? (
          <span data-testid="harness-context-percent">{reading.percent}%</span>
        ) : (
          <span data-testid="harness-context-room">{preTurnLabel}</span>
        )}
      </button>
      {offer ? (
        <button
          type="button"
          data-testid="harness-compact"
          onClick={onCompact}
          title="Summarize the earlier turns so the conversation stays light. The model reads the summary in their place; the full conversation is kept."
          className="rounded-md px-1.5 py-0.5 text-[12px] font-medium text-tone-warn transition-colors hover:bg-tone-warn/10"
        >
          {/* Harness gaps (fix 4): the chat's word for the same press
              (v1.356.0 G75 retired "Compact now"); the "/compact" command
              keeps its name — it is Claude Code's. */}
          {COMPACTION_OFFER_BUTTON}
        </button>
      ) : null}
      {open ? (
        <MeterPopover
          reading={reading}
          configuredWindow={hasConfigured ? configuredWindow : null}
          cachedPct={cachedPct}
          breakdown={breakdown}
          offer={offer}
          onCompact={onCompact}
          onClose={() => setOpen(false)}
        />
      ) : null}
    </span>
  );
}
