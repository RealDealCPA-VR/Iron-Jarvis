"use client";

import Link from "next/link";
import { ChevronDown, ChevronRight, FolderOpen, GitBranch, GitPullRequest } from "lucide-react";
import { timeAgo } from "@/lib/format";
import { cardHref, cardToolWords, prWords, type CodingCardView } from "@/lib/codingBoard";

/**
 * One card of the Board's Coding view (24-a). It names its tool ("Coding
 * session (Codex)"), its folder, its branch, its pull request and checks,
 * the newest check in the record's own words and why it is where it is; a
 * press opens it where it lives. Read only: acting from the board is 24-b.
 */
export function CodingCard({
  card,
  depth = 0,
  childWords = "",
  collapsed = false,
  onToggle,
}: {
  card: CodingCardView;
  /** >0: nested under its session's card (an attempt, a helper). */
  depth?: number;
  /** "2 attempts" under a session's card: the toggle that folds them. */
  childWords?: string;
  collapsed?: boolean;
  onToggle?: () => void;
}) {
  const pr = prWords(card.pr ?? null);
  return (
    <div
      data-testid={`coding-card-${card.id}`}
      data-lane={card.lane}
      style={depth > 0 ? { marginLeft: `${Math.min(depth, 3) * 14}px` } : undefined}
      className="group/card relative min-w-0 rounded-xl border border-white/[0.07] bg-ink-850/90 p-3 transition-colors hover:border-white/[0.14] hover:bg-ink-800/90"
    >
      <Link href={cardHref(card)} className="block min-w-0 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60">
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
          className="mt-2 inline-flex max-w-full items-center gap-1 truncate rounded-md bg-white/[0.04] px-1.5 py-0.5 text-[11.5px] text-zinc-400 hover:text-zinc-200"
        >
          <GitPullRequest size={12} aria-hidden className="shrink-0" />
          <span className="truncate">{pr}</span>
        </a>
      ) : null}
      {childWords && onToggle ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          className="mt-2 inline-flex items-center gap-1 rounded-md px-1 text-[11.5px] text-zinc-500 hover:text-zinc-200"
        >
          {collapsed ? <ChevronRight size={12} aria-hidden /> : <ChevronDown size={12} aria-hidden />}
          {childWords}
        </button>
      ) : null}
    </div>
  );
}
