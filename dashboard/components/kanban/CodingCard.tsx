"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useDraggable } from "@dnd-kit/core";
import { ChevronDown, ChevronRight, FolderOpen, GitBranch, GitPullRequest } from "lucide-react";
import { timeAgo } from "@/lib/format";
import { cardHref, cardToolWords, prWords, type CodingCardView } from "@/lib/codingBoard";
import { MOVE_TO_LABEL, mainButton, moveChoices, openHref, type MoveChoice } from "@/lib/codingBoardActs";

const QUIET =
  "inline-flex min-h-7 items-center rounded-lg px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";
const MAIN =
  "inline-flex min-h-7 items-center rounded-lg bg-accent/[0.12] px-2.5 py-1 text-[12px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.2] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";

/** What a press on a card asks the board to do (the drop's act, Stop). */
export type CardAct = "queue_tonight" | "land" | "stop";

/** Keep a press on a button from starting a drag of the card. */
const noDrag = {
  onPointerDown: (e: React.PointerEvent) => e.stopPropagation(),
  onKeyDown: (e: React.KeyboardEvent) => e.stopPropagation(),
};

function MoveMenu({
  card,
  choices,
  onAct,
}: {
  card: CodingCardView;
  choices: MoveChoice[];
  onAct: (act: CardAct, card: CodingCardView) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const first = box.current?.querySelector<HTMLElement>('[role="menuitem"]');
    first?.focus();
    function away(e: MouseEvent) {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  function onMenuKey(e: React.KeyboardEvent) {
    e.stopPropagation();
    const items = Array.from(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    const at = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(at + 1) % items.length]?.focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(at - 1 + items.length) % items.length]?.focus();
    }
  }

  return (
    <div ref={box} className="relative" {...noDrag}>
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        data-testid={`coding-move-${card.id}`}
        onClick={() => setOpen((v) => !v)}
        className={QUIET}
      >
        {MOVE_TO_LABEL}
      </button>
      {open ? (
        <div
          role="menu"
          aria-label={MOVE_TO_LABEL}
          onKeyDown={onMenuKey}
          className="absolute right-0 z-20 mt-1 min-w-[11rem] max-w-[16rem] rounded-xl border border-white/[0.1] bg-ink-850 p-1 shadow-lg"
        >
          {choices.map((c) =>
            c.act === "open" ? (
              <Link
                key={c.id}
                role="menuitem"
                href={openHref(card)}
                title={c.title}
                data-testid={`coding-move-${c.id}`}
                className="block rounded-lg px-2.5 py-1.5 text-[12.5px] text-zinc-300 hover:bg-white/[0.06] hover:text-zinc-100 focus:bg-white/[0.06] focus:outline-none"
              >
                {c.label}
              </Link>
            ) : (
              <button
                key={c.id}
                type="button"
                role="menuitem"
                title={c.title}
                data-testid={`coding-move-${c.id}`}
                onClick={() => {
                  setOpen(false);
                  onAct(c.act as CardAct, card);
                }}
                className="block w-full rounded-lg px-2.5 py-1.5 text-left text-[12.5px] text-zinc-300 hover:bg-white/[0.06] hover:text-zinc-100 focus:bg-white/[0.06] focus:outline-none"
              >
                {c.label}
              </button>
            ),
          )}
        </div>
      ) : null}
    </div>
  );
}

/**
 * One card of the Board's Coding view (24-a). It names its tool ("Coding
 * session (Codex)"), its folder, its branch, its pull request and checks,
 * the newest check in the record's own words and why it is where it is; a
 * press opens it where it lives.
 *
 * 24-b: it can be dragged (by pointer, touch or keyboard: focus it, Space,
 * the arrow keys, Space) onto Queued or, from Ready to review, onto Merged.
 * ONE main button per lane (Needs you: Answer; Ready to review: Merge); the
 * rest are in Move to…, the keyboard and touch way to every drop.
 */
export function CodingCard({
  card,
  depth = 0,
  childWords = "",
  collapsed = false,
  onToggle,
  onAct,
}: {
  card: CodingCardView;
  /** >0: nested under its session's card (an attempt, a helper). */
  depth?: number;
  /** "2 attempts" under a session's card: the toggle that folds them. */
  childWords?: string;
  collapsed?: boolean;
  onToggle?: () => void;
  /** 24-b: a press asks the board to act (absent: a card that only shows). */
  onAct?: (act: CardAct, card: CodingCardView) => void;
}) {
  const pr = prWords(card.pr ?? null);
  const { setNodeRef, listeners, attributes, isDragging } = useDraggable({
    id: card.id,
    data: { lane: card.lane, card },
    disabled: !onAct,
  });
  const main = onAct ? mainButton(card) : null;
  const choices = onAct ? moveChoices(card) : [];
  return (
    <div
      ref={setNodeRef}
      {...(onAct ? listeners : {})}
      {...(onAct ? attributes : {})}
      aria-roledescription={onAct ? "Card you can move" : undefined}
      aria-label={onAct ? `${card.title}. ${card.why}` : undefined}
      data-testid={`coding-card-${card.id}`}
      data-lane={card.lane}
      style={depth > 0 ? { marginLeft: `${Math.min(depth, 3) * 14}px` } : undefined}
      className={`group/card relative min-w-0 rounded-xl border border-white/[0.07] bg-ink-850/90 p-3 transition-colors hover:border-white/[0.14] hover:bg-ink-800/90 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
        isDragging ? "opacity-40" : ""
      }`}
    >
      <Link
        href={cardHref(card)}
        className="block min-w-0 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        onKeyDown={noDrag.onKeyDown}
      >
        <p className="line-clamp-2 break-words text-[13px] font-medium leading-snug text-zinc-100">{card.title}</p>
        <p className="mt-1 truncate text-[11.5px] text-zinc-500">{cardToolWords(card)}</p>
        <p className="mt-2 text-[12px] leading-snug text-zinc-300">{card.why}</p>
        {/* The check line only when it says more than why ("Its tests
            failed." twice said nothing new). */}
        {card.check && card.check !== card.why ? (
          <p data-testid="coding-card-check" className="mt-1 text-[12px] text-zinc-400">
            {card.check}
          </p>
        ) : null}
        <div className="mt-2 flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1 text-[11.5px] text-zinc-500">
          {card.folder_name ? (
            <span className="inline-flex min-w-0 items-center gap-1" title={card.folder}>
              <FolderOpen size={12} aria-hidden className="shrink-0" />
              <span className="truncate">{card.folder_name}</span>
            </span>
          ) : null}
          {card.branch ? (
            <span className="inline-flex min-w-0 items-center gap-1" title={card.branch}>
              <GitBranch size={12} aria-hidden className="shrink-0" />
              <span className="truncate">{card.branch}</span>
            </span>
          ) : null}
          {card.at ? <span className="shrink-0">{timeAgo(card.at)}</span> : null}
        </div>
      </Link>
      {pr && card.pr?.url ? (
        <a
          href={card.pr.url}
          target="_blank"
          rel="noreferrer"
          data-testid="coding-card-pr"
          onPointerDown={noDrag.onPointerDown}
          onKeyDown={noDrag.onKeyDown}
          className="mt-2 inline-flex max-w-full items-center gap-1 truncate rounded-md bg-white/[0.04] px-1.5 py-0.5 text-[11.5px] text-zinc-400 hover:text-zinc-200"
        >
          <GitPullRequest size={12} aria-hidden className="shrink-0" />
          <span className="truncate">{pr}</span>
        </a>
      ) : null}
      {main || choices.length ? (
        <div className="mt-2 flex flex-wrap items-center justify-between gap-1">
          {main ? (
            main.act === "open" ? (
              <Link
                href={openHref(card)}
                data-testid={`coding-main-${card.id}`}
                className={MAIN}
                onPointerDown={noDrag.onPointerDown}
                onKeyDown={noDrag.onKeyDown}
              >
                {main.label}
              </Link>
            ) : (
              <button
                type="button"
                data-testid={`coding-main-${card.id}`}
                className={MAIN}
                {...noDrag}
                onClick={() => onAct?.("land", card)}
              >
                {main.label}
              </button>
            )
          ) : (
            <span />
          )}
          {choices.length && onAct ? <MoveMenu card={card} choices={choices} onAct={onAct} /> : null}
        </div>
      ) : null}
      {childWords && onToggle ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          {...noDrag}
          className="mt-2 inline-flex items-center gap-1 rounded-md px-1 text-[11.5px] text-zinc-500 hover:text-zinc-200"
        >
          {collapsed ? <ChevronRight size={12} aria-hidden /> : <ChevronDown size={12} aria-hidden />}
          {childWords}
        </button>
      ) : null}
    </div>
  );
}
