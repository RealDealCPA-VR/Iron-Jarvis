"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { SquareKanban, Info, ArrowLeft } from "lucide-react";
import { usePolledApi } from "@/lib/useApi";
import { useReviews } from "@/lib/useReviews";
import type { SessionView } from "@/lib/types";
import { OfflineHint, Empty, Skeleton } from "@/components/ui";
import { LoadFailedLine } from "@/components/LoadFailedLine";
import Link from "next/link";
import { PageHeader } from "@/components/PageHeader";
import { PageShell, Reveal } from "@/components/motion";
import { KanbanBoard } from "@/components/kanban/KanbanBoard";
import { CodingBoard } from "@/components/kanban/CodingBoard";
import { LANES } from "@/lib/kanban";
import { workOfSearch } from "@/lib/codingBoard";
import { onTabListKeyDown } from "@/lib/tabListKeyDown";

/** The Board's two views (24-a, D-24.1): Coding and Agent runs. */
export type BoardWork = "coding" | "runs";
const BOARD_WORK_KEYS: readonly BoardWork[] = ["coding", "runs"];

const RUNS_SUBTITLE =
  "Live session lifecycle — drag a card from Waiting for you onto Done to approve, or onto Failed to reject.";
const CODING_SUBTITLE =
  "Every coding session from every tool, night task and pull request, in the lane for where it stands. Press a card to open it.";

/**
 * The Board (24-a, D-24.2: "Board", since it no longer holds only sessions;
 * "Session board" still finds it). Two views: Agent runs (as before, and the
 * one it opens on) and Coding (`?work=coding`, the Code views' menu link).
 * Only the view on screen reads its records.
 */
export default function BoardPage() {
  // null until the address is read: neither view reads its records before it
  // is the one on screen (the server's render knows no address).
  const [work, setWork] = useState<BoardWork | null>(null);
  const pendingFocusRef = useRef<BoardWork | null>(null);
  useEffect(() => {
    let next: BoardWork = "runs";
    try {
      if (workOfSearch(window.location.search) === "coding") next = "coding";
    } catch {
      /* no location (tests) */
    }
    setWork(next);
  }, []);
  useEffect(() => {
    if (!work || pendingFocusRef.current !== work) return;
    pendingFocusRef.current = null;
    document.getElementById(`board-work-tab-${work}`)?.focus();
  }, [work]);
  function choose(next: BoardWork, viaKeyboard = false) {
    if (viaKeyboard) pendingFocusRef.current = next;
    setWork(next);
    try {
      const url = new URL(window.location.href);
      if (next === "coding") url.searchParams.set("work", "coding");
      else url.searchParams.delete("work");
      window.history.replaceState(window.history.state, "", url.toString());
    } catch {
      /* no history (tests) */
    }
  }
  if (work === null) {
    return (
      <PageShell>
        <PageHeader title="Board" />
      </PageShell>
    );
  }
  return work === "coding" ? (
    <PageShell>
      <Reveal>
        <PageHeader title="Board" subtitle={CODING_SUBTITLE} actions={<AllRunsLink />} />
      </Reveal>
      <WorkSwitch work={work} onChoose={choose} />
      <div
        id="board-work-panel-coding"
        role="tabpanel"
        aria-labelledby="board-work-tab-coding"
        className="contents"
      >
        <Reveal>
          <CodingBoard />
        </Reveal>
      </div>
    </PageShell>
  ) : (
    <RunsBoard switcher={<WorkSwitch work={work} onChoose={choose} />} />
  );
}

/** Coding | Agent runs: which view of the Board is in front. */
function WorkSwitch({
  work,
  onChoose,
}: {
  work: BoardWork;
  onChoose: (w: BoardWork, viaKeyboard?: boolean) => void;
}) {
  return (
    <div role="tablist" aria-label="Board view" className="mb-3 flex gap-1" data-testid="board-work">
      {(
        [
          ["coding", "Coding"],
          ["runs", "Agent runs"],
        ] as const
      ).map(([key, label]) => {
        const active = work === key;
        return (
          <button
            key={key}
            type="button"
            role="tab"
            id={`board-work-tab-${key}`}
            aria-selected={active}
            aria-controls={`board-work-panel-${key}`}
            tabIndex={active ? 0 : -1}
            data-testid={`board-work-${key}`}
            onClick={() => onChoose(key)}
            onKeyDown={(e) => onTabListKeyDown(e, BOARD_WORK_KEYS, work, (next) => onChoose(next, true))}
            className={`rounded-lg px-3 py-1.5 text-[13px] ${
              active ? "bg-accent/[0.08] text-accent-soft" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"
            }`}
          >
            {label}
          </button>
        );
      })}
    </div>
  );
}

/* This board has no SIDEBAR row — it is reached from the notification bell,
   Self-development and (v1.315.0) the search box, so without a door out a
   collapsed sidebar strands the user here. Sessions is the natural parent
   (this is a view of the same records) and is always reachable, unlike
   guessing which entry point was used. */
function AllRunsLink() {
  return (
    <Link
      href="/sessions"
      className="inline-flex items-center gap-1.5 rounded-md border border-white/10 px-3 py-1.5 text-[13px] text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-200"
      title="Back to all sessions"
    >
      <ArrowLeft size={14} /> All agent runs
    </Link>
  );
}

/** The Agent runs view: every run as a card in its lane (polls /sessions only
 *  while it is the view on screen). */
function RunsBoard({ switcher }: { switcher: ReactNode }) {
  const { data, error, loading, reload } = usePolledApi<{ sessions: SessionView[] }>(
    "/sessions",
    4000,
  );
  const sessions = data?.sessions;
  const reviewsState = useReviews(sessions);

  const offline = error && error.status === 0;
  const list = sessions ?? [];

  function refreshAll() {
    reload();
    reviewsState.reload();
  }

  return (
    <PageShell>
      <Reveal>
        {/* v1.315.0 (UX wave 3): not the developer word "Kanban"; 24-a
            (D-24.2): "Board", the same name the title-bar crumb and the
            search box use (lib/nav NON_RAIL_ENTRIES; still not a sidebar
            row). */}
        <PageHeader
          title="Board"
          subtitle={RUNS_SUBTITLE}
          actions={
            <span className="flex items-center gap-2">
              <span className="hidden items-center gap-2 rounded-lg border border-white/10 bg-white/[0.03] px-3 py-1.5 text-xs text-zinc-400 sm:flex">
                <Info size={13} className="text-accent-soft/70" />
                {list.length} session{list.length === 1 ? "" : "s"}
              </span>
              <AllRunsLink />
            </span>
          }
        />
      </Reveal>
      {switcher}
      <div
        id="board-work-panel-runs"
        role="tabpanel"
        aria-labelledby="board-work-tab-runs"
        className="contents"
      >
        {offline && (
          <Reveal>
            <OfflineHint />
          </Reveal>
        )}

        {loading && !data ? (
          <Reveal>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
              {LANES.map((lane) => (
                <div key={lane.id} className="space-y-3">
                  <Skeleton className="h-6 w-32" />
                  <div className="space-y-2.5 rounded-2xl border border-white/[0.04] bg-ink-900/40 p-2.5">
                    <Skeleton className="h-24 w-full" />
                    <Skeleton className="h-24 w-full" />
                  </div>
                </div>
              ))}
            </div>
          </Reveal>
        ) : !offline && error && !data ? (
          <Reveal>
            <div className="card-surface p-4">
              <LoadFailedLine thing="The board" error={error} onRetry={refreshAll} />
            </div>
          </Reveal>
        ) : !offline && !error && list.length === 0 ? (
          // v1.314.0 (UX wave 2): a fresh board used to be one sentence pointing
          // at another page, with the four lanes hidden — so the user never
          // learned what the board IS. Now the empty state says it and offers
          // the door (Sessions' own task box, focused on arrival via ?new=1),
          // and the four lanes still render with their own empty labels.
          <Reveal>
            <div className="space-y-4">
              <div className="card-surface">
                <Empty
                  icon={<SquareKanban size={26} />}
                  title="No sessions yet"
                  action={{ label: "Start a session", href: "/sessions?new=1" }}
                >
                  Each task you give an agent becomes a card here, in the lane for where it stands: running, waiting for your review, done, failed, or stopped.
                </Empty>
              </div>
              <KanbanBoard sessions={[]} reviews={reviewsState.reviews} reload={refreshAll} />
            </div>
          </Reveal>
        ) : (
          <Reveal>
            <KanbanBoard
              sessions={list}
              reviews={reviewsState.reviews}
              reload={refreshAll}
            />
          </Reveal>
        )}
      </div>
    </PageShell>
  );
}
