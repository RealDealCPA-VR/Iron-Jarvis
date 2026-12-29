"use client";

// Worklist panel (v1.174.0, P3) — "N of M done", derived from the record.
//
// THE FAILURE THIS ANSWERS. A 26-file bulk job reported "FAILED — reached max
// steps before completion" and nothing else. The user could not tell whether it
// had done 0 files or 24: the only account of the work was the run's prose, and
// the prose was gone. The daemon now keeps a durable per-item worklist
// (`GET /worklist/{sessionId}`, scoped to the department's ROOT session), so
// this panel can state progress as a COUNT OF ROWS — never a number an agent
// said out loud.
//
// Three deliberate choices:
//
//  * it renders NOTHING when the board is empty. Most sessions are not bulk
//    jobs, and an always-on empty "Worklist" card would advertise machinery
//    that is not in play (the BlackboardPanel rule).
//  * FAILED items come first and carry their notes. "3 failed" with no reason
//    is the same missing information the whole wave exists to fix — and on the
//    acceptance folder the reasons are the story ("image-only scan").
//  * the item list is CLIPPED by the server at MAX_VIEW_ITEMS and this says so.
//    A capped list that reads as complete is the silent-truncation lie; the
//    counts stay authoritative because they are computed from every row.
//
// Polls ~5s while the session is active so a long job's progress is watchable.
//
// Leap 08-b: on a goal's try the board is the GOAL's own list, so the panel
// says it in the goal's words ("The goal's list", doing, still to do), the
// same name the goal's card uses (`panelWords`). H-3 review 3: its failed
// items get the press the daemon names (`failed_door`): on a goal's own list
// "Open the N failed items again", which starts nothing.

import { useEffect, useRef, useState } from "react";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import Link from "next/link";
import { ListChecks, RotateCcw } from "lucide-react";
import { get, post, ApiError } from "@/lib/api";
import { Card, Badge, LoaderInline } from "@/components/ui";
import type { SessionView } from "@/lib/types";

export interface WorklistItemView {
  id: string;
  key: string;
  label: string;
  status: string; // pending | doing | done | failed
  note: string;
  claimed_by: string;
  result_key: string;
  updated_at: string;
}

export interface WorklistSummary {
  board_id: string;
  total: number;
  done: number;
  failed: number;
  pending: number;
  doing: number;
  remaining: number;
  complete: boolean;
}

export interface WorklistResponse {
  board_id: string;
  summary: WorklistSummary;
  items: WorklistItemView[];
  clipped: boolean;
  /** H-3 review 3: the press its failed items get, decided by the daemon
   *  (goals/goal_list.failed_items_door): "rerun" (open them again, then a
   *  Continue works them), "open_again" (a goal's own list: open them again
   *  only; the goal's next try takes them up, inside its budget) or "" (no
   *  press). Absent from an older daemon: a job's list re-runs, a goal's
   *  list has no press. */
  failed_door?: FailedDoor;
}

export type FailedDoor = "rerun" | "open_again" | "";

/** The press a board's failed items get (the daemon's word, or the safe
 *  fallback when it sent none). Pure. */
export function failedDoorOf(board: WorklistResponse | null | undefined): FailedDoor {
  const sent = board?.failed_door;
  if (sent === "rerun" || sent === "open_again" || sent === "") return sent;
  return isGoalList(board?.board_id) ? "" : "rerun";
}

/** H-3 review 3: on a goal's own list, the press and what it says after
 *  (VOCABULARY.md). Nothing starts: the goal's next try takes them up. */
export function openAgainLabel(n: number): string {
  return `Open the ${n} failed item${n === 1 ? "" : "s"} again`;
}

export function openedAgainWords(n: number): string {
  return n === 1
    ? "Opened 1 item again: the goal's next try takes it up."
    : `Opened ${n} items again: the goal's next try takes them up.`;
}

/** How many keys of one group to show before "+N more". */
const SHOWN = 6;

/**
 * Leap 08-b: a goal's try (and every helper under it) works the GOAL's own
 * list, the board `goal:<id>`, kept from one try to the next. On a try's run
 * page this panel then shows that list, so it says it in the goal's words
 * (VOCABULARY: "The goal's list", doing, still to do, the groups the goal's
 * card uses), never "worklist": one name for one list on every screen (G8).
 */
export function isGoalList(boardId: string | null | undefined): boolean {
  return typeof boardId === "string" && boardId.startsWith("goal:");
}

interface PanelWords {
  title: string;
  doing: (n: number) => string;
  pending: (n: number) => string;
  complete: string;
  progress: string;
  rowDoing: string;
  nothingToReopen: string;
}

const JOB_WORDS: PanelWords = {
  title: "Worklist",
  doing: (n) => `${n} in progress`,
  pending: (n) => `${n} pending`,
  complete: "complete",
  progress: "Worklist progress",
  rowDoing: "in progress",
  nothingToReopen: "This session has no worklist to re-open.",
};

/** The Continue a job's "Re-run the N failed items" sends after the reset
 *  (never on a goal's list: H-3, a goal's list is worked by its own tries). */
const continueWith = (n: number) => `Continue with the ${n} worklist items that were re-opened.`;

const GOAL_WORDS: PanelWords = {
  title: "The goal's list",
  doing: (n) => `${n} doing`,
  pending: (n) => `${n} still to do`,
  complete: "all items done",
  progress: "How far the goal's list is",
  rowDoing: "doing",
  nothingToReopen: "This run has no list to open again.",
};

export function panelWords(boardId: string | null | undefined): PanelWords {
  return isGoalList(boardId) ? GOAL_WORDS : JOB_WORDS;
}

export function WorklistPanel({
  sessionId,
  active,
}: {
  sessionId: string;
  active: boolean;
}) {
  const [board, setBoard] = useState<WorklistResponse | null>(null);
  const [shownFor, setShownFor] = useState(sessionId);
  // "Re-run the N failed items" (v1.227.0, U1). The measured job left 25 rows
  // failed and offered no control but "Try again" — which re-runs the WHOLE
  // task. This flips only the failed rows back to todo (the daemon clears
  // their claim) and continues the session with exactly those items.
  const [rerun, setRerun] = useState<"" | "reset" | "continue">("");
  const [rerunNote, setRerunNote] = useState<{ text: string; sessionId?: string } | null>(null);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const prevSessionIdRef = useRef(sessionId);
  const rerunRef = useRef(false);
  const rerunSeqRef = useRef(0);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      rerunSeqRef.current += 1;
      rerunRef.current = false;
    };
  }, []);
  useEffect(() => {
    if (prevSessionIdRef.current === sessionId) return;
    prevSessionIdRef.current = sessionId;
    rerunRef.current = false;
    rerunSeqRef.current += 1;
  }, [sessionId]);

  if (shownFor !== sessionId) {
    // Drop the previous session's board AS THE PROP CHANGES (React's
    // "adjusting state when a prop changes" — the reset must not wait for an
    // effect, or A's counts paint under B's heading for a frame). The App
    // Router reuses this component across /sessions/A -> /sessions/B, so
    // without this B renders A's "12 of 26 done" until B's fetch lands — and
    // if B's fetch fails, forever. "Absent beats wrong", and stale counts
    // under the wrong session are wrong, not absent. Keyed on sessionId ALONE:
    // clearing when `active` flips would blank a finished job's panel for no
    // reason.
    setShownFor(sessionId);
    setBoard(null);
    setRerun("");
    setRerunNote(null);
    setRerunError(null);
  }

  async function rerunFailed() {
    if (rerun || rerunRef.current) return;
    const targetId = sessionId;
    const myRun = ++rerunSeqRef.current;
    const stillHere = () =>
      mountedRef.current && sessionIdRef.current === targetId && rerunSeqRef.current === myRun;
    rerunRef.current = true;
    const said = panelWords(board?.board_id);
    // H-3 review 3: on a goal's own list the press only opens the items
    // again; nothing starts here (the goal's next try takes them up).
    const openOnly = failedDoorOf(board) === "open_again";
    setRerunError(null);
    setRerunNote(null);
    setRerun("reset");
    try {
      const r = await post<{ reset: number }>(
        `/sessions/${encodeURIComponent(targetId)}/worklist/reset-failed`,
        {},
      );
      if (!stillHere()) return;
      const n = Number(r?.reset ?? 0);
      if (openOnly) {
        // H-3 review 4: when nothing was opened (another window opened them
        // first) it says nothing; the list, read again, shows them among
        // still to do and the press goes. Never "re-run" on a goal's list.
        if (n > 0) setRerunNote({ text: openedAgainWords(n) });
        try {
          const res = await get<WorklistResponse>(`/worklist/${encodeURIComponent(targetId)}`);
          if (stillHere()) setBoard(res ?? null);
        } catch {
          /* the note already says what happened */
        }
        return;
      }
      if (n <= 0) {
        setRerunNote({ text: "Nothing to re-run — no failed items were re-opened." });
        return;
      }
      setRerun("continue");
      const s = await post<SessionView>(`/sessions/${encodeURIComponent(targetId)}/continue`, {
        message: continueWith(n),
        wait: false,
      });
      if (!stillHere()) return;
      setRerunNote({
        text: `Re-opened ${n} item${n === 1 ? "" : "s"} — a new run is continuing them.`,
        sessionId: s?.id,
      });
      // Refresh the board: the rows just flipped from failed to todo.
      try {
        const res = await get<WorklistResponse>(`/worklist/${encodeURIComponent(targetId)}`);
        if (stillHere()) setBoard(res ?? null);
      } catch {
        /* the note already says what happened */
      }
    } catch (e) {
      if (!stillHere()) return;
      setRerunError(
        e instanceof ApiError && e.status === 404
          ? said.nothingToReopen
          : e instanceof Error
            ? e.message
            : String(e),
      );
    } finally {
      if (rerunSeqRef.current === myRun) {
        rerunRef.current = false;
        if (mountedRef.current) setRerun("");
      }
    }
  }

  // The latest loader, so the visible-only repeat below can reach it.
  const loadRef = useRef<() => void>(() => {});
  const loadSeqRef = useRef(0);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      const seq = ++loadSeqRef.current;
      try {
        const res = await get<WorklistResponse>(`/worklist/${encodeURIComponent(sessionId)}`);
        if (alive && seq === loadSeqRef.current) setBoard(res ?? null);
      } catch {
        // Optional panel. A failed refetch CLEARS rather than freezing the last
        // good board: a panel that keeps showing counts the daemon can no
        // longer confirm is the silent-staleness lie in miniature.
        if (alive && seq === loadSeqRef.current) setBoard(null);
      }
    };
    void load();
    // v1.250.0 (S-09): the REPEAT runs through useVisibleInterval below, so a
    // hidden window polls nothing and gets one catch-up when it comes back.
    loadRef.current = () => void load();
    return () => {
      alive = false;
      loadSeqRef.current += 1;
      loadRef.current = () => {};
    };
  }, [sessionId, active]);
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    loadRef.current();
  }, [epoch]);
  useVisibleInterval(() => loadRef.current(), 5000, active);

  const summary = board?.summary;
  const total = summary?.total ?? 0;
  if (!summary || total === 0) return null;

  const items = Array.isArray(board?.items) ? board.items : [];
  const failed = items.filter((i) => i.status === "failed");
  const outstanding = items.filter(
    (i) => i.status === "pending" || i.status === "doing",
  );
  // Percent from the COUNTS, not from the (clipped) rows — the two disagree the
  // moment a board is larger than one read.
  const donePct = Math.round((summary.done / Math.max(1, total)) * 100);
  const words = panelWords(board?.board_id);
  const door = failedDoorOf(board);

  return (
    <Card
      title={`${words.title} · ${summary.done} of ${total} done`}
      icon={<ListChecks size={15} />}
      right={
        <span className="flex items-center gap-1.5" data-testid="worklist-badges">
          {summary.doing > 0 && (
            <Badge value={words.doing(summary.doing)} tone="cyan" />
          )}
          {summary.pending > 0 && (
            <Badge value={words.pending(summary.pending)} tone="slate" />
          )}
          {summary.failed > 0 && (
            <Badge value={`${summary.failed} failed`} tone="red" />
          )}
          {summary.complete && <Badge value={words.complete} tone="green" />}
        </span>
      }
    >
      <div
        className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]"
        role="progressbar"
        aria-valuenow={donePct}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label={words.progress}
      >
        <div
          className="h-full rounded-full bg-accent/70 transition-[width] duration-500"
          style={{ width: `${donePct}%` }}
        />
      </div>

      {failed.length > 0 && (
        <Group
          testId="worklist-failed"
          title={`Failed · ${summary.failed}`}
          tone="text-rose-300"
          rows={failed}
          total={summary.failed}
          withNote
        />
      )}
      {/* Offered only once the run is over: re-opening rows under a live run
          would race its own claims. Which press is the daemon's word
          (`failed_door`). H-3 review 3: on a GOAL's own list it only opens
          the items again, and nothing starts: the goal's next try takes them
          up, inside the goal's budget (no press on a rehearsal's copy, a
          deleted goal's list or a finished goal's). */}
      {summary.failed > 0 && !active && door !== "" && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void rerunFailed()}
            disabled={!!rerun}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/30 bg-amber-400/[0.08] px-2.5 py-1 text-[11.5px] font-medium text-amber-200 transition-colors hover:bg-amber-400/[0.16] disabled:opacity-50"
          >
            {rerun === "reset" ? (
              <LoaderInline label="Re-opening…" />
            ) : rerun === "continue" ? (
              <LoaderInline label="Continuing…" />
            ) : door === "open_again" ? (
              <>
                <RotateCcw size={12} />
                {openAgainLabel(summary.failed)}
              </>
            ) : (
              <>
                <RotateCcw size={12} />
                Re-run the {summary.failed} failed item{summary.failed === 1 ? "" : "s"}
              </>
            )}
          </button>
        </div>
      )}
      {rerunNote && (
        <div className="mt-2 text-[12px] text-emerald-300" data-testid="worklist-rerun-note">
          {rerunNote.text}{" "}
          {rerunNote.sessionId && (
            <Link
              href={`/sessions/${encodeURIComponent(rerunNote.sessionId)}`}
              className="text-accent-soft transition-colors hover:text-accent"
            >
              open the new run →
            </Link>
          )}
        </div>
      )}
      {rerunError && (
        <div role="alert" className="mt-2 text-[12px] text-rose-300" data-testid="worklist-rerun-error">
          {rerunError}
        </div>
      )}
      {outstanding.length > 0 && (
        <Group
          testId="worklist-pending"
          title={`Still to do · ${summary.remaining}`}
          tone="text-zinc-300"
          rows={outstanding}
          total={summary.remaining}
          doingWord={words.rowDoing}
        />
      )}
      {board?.clipped && (
        <div className="mt-2 text-[11px] text-zinc-500">
          Showing {items.length} of {total} items — the counts above cover all of
          them.
        </div>
      )}
    </Card>
  );
}

function Group({
  title,
  tone,
  rows,
  total,
  withNote = false,
  testId,
  doingWord = "in progress",
}: {
  title: string;
  tone: string;
  rows: WorklistItemView[];
  total: number;
  withNote?: boolean;
  testId: string;
  doingWord?: string;
}) {
  const shown = rows.slice(0, SHOWN);
  // "+N more" counts against the SUMMARY total, not the rows we happen to hold:
  // with a clipped response the row list is short and the honest remainder is
  // still the number of items in that state.
  const hidden = Math.max(0, total - shown.length);
  return (
    <div className="mt-3" data-testid={testId}>
      <div
        className={`text-[11px] font-medium uppercase tracking-[0.1em] ${tone}`}
      >
        {title}
      </div>
      <div className="mt-1.5 space-y-1">
        {shown.map((row) => (
          <div
            key={row.id}
            className="rounded-lg border border-white/[0.04] bg-white/[0.015] px-2.5 py-1.5"
          >
            <div className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate font-mono text-xs text-zinc-300">
                {row.key}
              </span>
              {row.status === "doing" && (
                <span className="shrink-0 text-[11px] text-accent-soft/80">
                  {doingWord}
                </span>
              )}
            </div>
            {withNote && row.note && (
              <div className="mt-0.5 text-[11px] text-zinc-400">{row.note}</div>
            )}
          </div>
        ))}
        {hidden > 0 && (
          <div className="px-2.5 text-[11px] text-zinc-500">
            … and {hidden} more
          </div>
        )}
      </div>
    </div>
  );
}

export default WorklistPanel;
