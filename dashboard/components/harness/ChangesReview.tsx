"use client";

/**
 * v1.405.0 — ONE SCROLLING REVIEW of a coding session's changes (the Changes
 * pane, both views: "This session" and "Branch").
 *
 * The user's problem (docs/IJ-HARNESS-WALKTHROUGH.md): seeing a change took a
 * press per file plus a dialog to close; Claude Code takes one press. Here
 * every changed file's diff is drawn INLINE in one scroll — no press to see a
 * file, no dialog:
 *
 *  - a top line: "3 files changed +42 −7 · 1 of 3 reviewed", then Collapse
 *    reviewed, Expand all and Wide view (the same review in a large dialog,
 *    side by side on a wide window);
 *  - each file is a section whose HEADER stays in sight while that file
 *    scrolls by: what happened, the path, its counts, the honesty words
 *    (changed since, undone, binary — never behind a press), Open in VS Code /
 *    Cursor, Undo ("This session" only, through the caller's own `undoFor` /
 *    `onUndo`, the receipt's undo — never a second undo path) and a Reviewed
 *    box;
 *  - each hunk says where it is and offers "Open at line N" (N = the line
 *    of its first CHANGE in the new file — v1.405.0 review: the hunk header's
 *    start is up to three lines of context ABOVE the change; a deleted file
 *    opens nothing).
 *
 * There is no Keep: a change is already on disk ("Changes are already saved;
 * Undo takes one back.").
 *
 * REVIEWED marks are remembered per session (lib/changesReview), keyed by the
 * path AND a hash of that file's change (status, counts, the cut flag, a
 * binary file's size and the diff), so a file that changes again is
 * unreviewed by itself. A reviewed file folds (its header stays).
 *
 * MEMOISED (v1.405.0 review): each file is a `memo` component whose props are
 * plain values and callbacks made once (`useCallback`, the caller's handlers
 * read through refs), so marking one file reviewed redraws that file only.
 *
 * BOUNDED: at most REVIEW_ROWS_PER_FILE rows a file ("Show all N lines" for
 * the rest, up to DiffView's own cap), and from LAZY_FROM_FILES files on a
 * file's rows are drawn only once it comes near the screen (an
 * IntersectionObserver on the scroll box; where there is none — jsdom, an old
 * browser — everything is drawn).
 *
 * The rows are DiffView's own (`parseUnified`, `UnifiedRows`, `SplitRows`):
 * one parser, one way of drawing a line.
 *
 * COMMENT (v1.544.0, lib/codeComments): with `comments` on, each hunk offers
 * "Comment" beside "Open at line N". The press opens ONE dialog owned HERE
 * (the wide view draws every file two or three times, so a form inside a row
 * would exist several times): the file, the lines, the quoted block and a box
 * for the user's words. Save puts the comment in the session's store; the
 * message box shows it as a chip and sends it with the next message. The rows
 * get one plain value (`comments`) and one callback made once: a streamed
 * word still redraws no file. Enter and Escape in the dialog never leave it.
 *
 * A LINE, OR A RANGE (v1.544.0, phase 3b): with `comments` on, each line's
 * number is a button ("Comment on line 14"): a press opens the same one
 * dialog for that line; Shift+press on another number of the file makes it
 * the lines between the two, in either order, on ONE side (a removed line is
 * commented on by its old number, and never mixed into a range of new lines).
 * The line pressed first is state of the ONE file's rows (`FileRows`), so a
 * press redraws that file's rows and nothing else.
 */

import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from "react";
import { ChevronDown, ChevronRight, Columns2, Loader2, Maximize2, Rows2, Undo2, WrapText, X } from "lucide-react";
import { Modal, hasOpenModal } from "@/components/Modal";
import {
  Counts,
  MAX_DIFF_ROWS,
  SplitRows,
  UnifiedRows,
  hunkStart,
  pairRows,
  parseUnified,
  statusWord,
  type DiffRow,
  type LineNote,
  type LinePress,
} from "@/components/chat/DiffView";
import type { ChangeUndoState, FileChange } from "@/components/chat/ChangedFiles";
import type { HunkUndoPayload } from "@/lib/buildGit";
import { OpenInEditorButton } from "@/components/harness/OpenInEditor";
import {
  PR_COMMENTS_FROM_GITHUB,
  PR_COMMENTS_NOT_PINNED,
  pinLine,
  pinsForFile,
  stateWords,
  type PrComment,
} from "@/lib/prComments";
import {
  LAZY_FROM_FILES,
  REVIEW_HINT,
  REVIEW_ROWS_PER_FILE,
  markOf,
  readMarks,
  reviewSummary,
  withMark,
  writeMarks,
} from "@/lib/changesReview";
import {
  COMMENT,
  COMMENTS_FULL,
  COMMENT_DIALOG_TITLE,
  COMMENT_FOOT,
  COMMENT_LINE_TITLE,
  COMMENT_NEEDS_WORDS,
  COMMENT_SAVE,
  COMMENT_TITLE,
  COMMENT_WORDS_LABEL,
  MAX_COMMENTS,
  WORDS_CHARS,
  addComment,
  commentLineLabel,
  commentLines,
  getComments,
  hunkComment,
  lineOfRow,
  linesComment,
  noteFileMarks,
  pressLines,
  type CommentBody,
  type CommentSide,
  type LineRef,
} from "@/lib/codeComments";

/** 26-a: no review comments from GitHub (one constant, so a memoised file
 *  sees the same value). */
const NO_PINS: readonly PrComment[] = [];

/** "2 comments from GitHub", in a file's header. */
export function githubCountWords(n: number): string {
  return `${n} ${n === 1 ? "comment" : "comments"} ${PR_COMMENTS_FROM_GITHUB}`;
}

/** 26-a: which of a file's review comments sit under a DRAWN row — the first
 *  row with the comment's line number ON ITS OWN SIDE (a removed row has
 *  only an old number and an added row only a new one, so a new-side comment
 *  never sits on a removed line; a hunk row has neither) — and which are
 *  left for the list after the rows (outdated, or on a line not drawn here).
 *  Pure. */
export function placePins(
  pins: readonly PrComment[],
  rows: readonly DiffRow[],
): { onRow: Map<DiffRow, PrComment[]>; rest: PrComment[] } {
  const onRow = new Map<DiffRow, PrComment[]>();
  const rest: PrComment[] = [];
  for (const c of pins) {
    const line = pinLine(c);
    const row = line ? rows.find((r) => (c.side === "old" ? r.oldNo : r.newNo) === line) : undefined;
    if (!row) {
      rest.push(c);
      continue;
    }
    const list = onRow.get(row);
    if (list) list.push(c);
    else onRow.set(row, [c]);
  }
  return { onRow, rest };
}

/** 26-a: review comments from GitHub under a line (or, with `rest`, after a
 *  file's rows). Plain text: a person wrote these on GitHub. */
function GithubPins({ comments, rest = false }: { comments: readonly PrComment[]; rest?: boolean }) {
  return (
    <div
      data-testid={rest ? "review-github-rest" : "review-github-pins"}
      className="my-0.5 space-y-1 border-l-2 border-accent/40 bg-white/[0.02] px-3 py-1.5 font-sans text-[12px]"
    >
      {rest ? <p className="text-zinc-500">{PR_COMMENTS_NOT_PINNED}</p> : null}
      {comments.map((c) => {
        const state = stateWords(c);
        return (
          <div key={c.id} data-testid="review-github-pin" data-id={c.id} className="min-w-0 break-words">
            <p className="flex flex-wrap gap-x-2 text-zinc-500">
              <span className="text-zinc-300">{c.author}</span>
              <span>{PR_COMMENTS_FROM_GITHUB}</span>
              {rest && c.place ? <span className="break-all font-mono">{c.place}</span> : null}
              {state ? <span>{state}</span> : null}
            </p>
            <p className="line-clamp-6 whitespace-pre-wrap text-zinc-300">{c.body}</p>
          </div>
        );
      })}
    </div>
  );
}

const ACTION =
  "inline-flex h-7 items-center gap-1 rounded-md px-1.5 text-[12px] text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:cursor-not-allowed disabled:opacity-40 motion-reduce:transition-none";

/** Each hunk's FIRST CHANGED line in the new file, keyed by its header text:
 *  an added row's own new number, or — for a removal — the new line it sits
 *  before (the next new number). A hunk with no change keeps its header's
 *  start. Read from `parseUnified`'s rows (one parser). */
export function hunkChangeLines(rows: readonly DiffRow[]): Map<string, number> {
  const out = new Map<string, number>();
  let header: string | null = null;
  let next = 1;
  for (const r of rows) {
    if (r.kind === "hunk") {
      header = r.text;
      const h = hunkStart(r.text);
      next = h && h.newStart >= 1 ? h.newStart : 1;
      continue;
    }
    if (header === null) continue;
    if (!out.has(header) && (r.kind === "added" || r.kind === "removed")) {
      out.set(header, r.kind === "added" && typeof r.newNo === "number" ? Math.max(1, r.newNo) : Math.max(1, next));
    }
    if (typeof r.newNo === "number") next = r.newNo + 1;
  }
  for (const r of rows) {
    if (r.kind !== "hunk" || out.has(r.text)) continue;
    const h = hunkStart(r.text);
    if (h) out.set(r.text, Math.max(1, h.newStart));
  }
  return out;
}

/** The first CHANGED line of the NEW file (the first hunk's first + or −
 *  row); null for a deleted file or no hunk. */
export function firstNewLine(change: Pick<FileChange, "status" | "diff">): number | null {
  if (change.status === "deleted") return null;
  const rows = parseUnified(change.diff ?? "");
  const lines = hunkChangeLines(rows);
  const first = rows.find((r) => r.kind === "hunk");
  return first ? (lines.get(first.text) ?? null) : null;
}

/** Phase 3 (v1.791.0): build the exact `UndoHunkBody` payload for hunk
 *  `hunkIndex` of a file's parsed unified diff rows. */
export function hunkUndoPayload(
  rows: readonly DiffRow[],
  hunkIndex: number,
  path: string,
): HunkUndoPayload | null {
  let idx = -1;
  let oldStart = 1;
  let newStart = 1;
  let inTarget = false;
  const oldLines: string[] = [];
  const newLines: string[] = [];
  for (const r of rows) {
    if (r.kind === "hunk") {
      idx += 1;
      if (idx === hunkIndex) {
        const h = hunkStart(r.text);
        if (!h) return null;
        oldStart = h.oldStart;
        newStart = h.newStart;
        inTarget = true;
      } else if (inTarget) {
        break;
      }
      continue;
    }
    if (!inTarget) continue;
    if (r.kind === "same") {
      oldLines.push(r.text);
      newLines.push(r.text);
    } else if (r.kind === "removed") {
      oldLines.push(r.text);
    } else if (r.kind === "added") {
      newLines.push(r.text);
    }
  }
  if (!inTarget || (oldLines.length === 0 && newLines.length === 0)) return null;
  return {
    path,
    old_start: oldStart,
    new_start: newStart,
    old_lines: oldLines,
    new_lines: newLines,
  };
}

/** The nearest box around `el` that scrolls up and down (the pane, the
 *  dialog), for the IntersectionObserver's root; null = the window. */
function scrollBoxOf(el: HTMLElement): HTMLElement | null {
  let cur = el.parentElement;
  while (cur) {
    const oy = window.getComputedStyle(cur).overflowY;
    if (oy === "auto" || oy === "scroll") return cur;
    cur = cur.parentElement;
  }
  return null;
}

/** True once `ref` has come near the screen (and stays true). With no
 *  IntersectionObserver, true at once. */
function useNearScreen(ref: RefObject<HTMLElement | null>, enabled: boolean): boolean {
  const [seen, setSeen] = useState(() => !enabled || typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (seen) return;
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setSeen(true);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setSeen(true);
          io.disconnect();
        }
      },
      { root: scrollBoxOf(el), rootMargin: "600px 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [ref, seen]);
  return seen;
}

/** A hunk's Comment press: the file's path and the hunk's POSITION among the
 *  file's hunks (two blocks can have the same header text). */
type OnComment = (path: string, hunk: number) => void;
/** A press on a line's number: the file's path, the side, and the rows it
 *  spans (positions among the file's rows). */
type OnLines = (path: string, side: CommentSide, from: number, to: number) => void;

/** A hunk's Undo press: the file's path and the hunk's position. */
type OnUndoHunkClick = (payload: HunkUndoPayload) => void;

/** One file's rows, capped, with "Open at line N" (and, with `comments`,
 *  "Comment") on each hunk. */
function FileRows({
  change,
  wide,
  mode,
  wrap,
  index,
  comments,
  canUndoHunk,
  undoLocked,
  onComment,
  onLines,
  onUndoHunk,
  pins = NO_PINS,
}: {
  change: FileChange;
  wide: boolean;
  mode?: "unified" | "split";
  wrap: boolean;
  index: number;
  comments: boolean;
  canUndoHunk: boolean;
  undoLocked: boolean;
  onComment: OnComment;
  onLines: OnLines;
  onUndoHunk?: OnUndoHunkClick;
  /** 26-a: this file's review comments from GitHub. */
  pins?: readonly PrComment[];
}) {
  const [all, setAll] = useState(false);
  const rows = useMemo(() => parseUnified(change.diff), [change.diff]);
  // v1.544.0 (3b): the line pressed last — what a Shift+press extends from.
  // Kept HERE (this file's rows), so a press redraws no other file.
  const [anchor, setAnchor] = useState<LineRef | null>(null);
  // The file changed again: its numbers moved, so a range starts afresh.
  useEffect(() => setAnchor(null), [change.diff]);
  const path = change.path;
  const linePress = useMemo<LinePress | undefined>(
    () =>
      comments
        ? {
            title: COMMENT_LINE_TITLE,
            label: (row) => commentLineLabel(lineOfRow(row)),
            // (By the row itself: another block can carry the same number.)
            pressed: (row) => !!anchor && rows[anchor.at] === row,
            onPress: (row, shift) => {
              const at = lineOfRow(row, rows.indexOf(row));
              if (!at || at.at < 0) return;
              const picked = pressLines(anchor, at, shift);
              setAnchor(picked.anchor);
              onLines(path, picked.side, picked.from, picked.to);
            },
          }
        : undefined,
    [comments, anchor, path, onLines, rows],
  );
  const changeLines = useMemo(() => hunkChangeLines(rows), [rows]);
  const limit = all ? MAX_DIFF_ROWS : REVIEW_ROWS_PER_FILE;
  const shown = useMemo(() => rows.slice(0, limit), [rows, limit]);
  const wantsSplit = mode === "split" || (mode === undefined && wide);
  const wantsUnified = mode === "unified" || mode === undefined;
  const split = useMemo(() => (wantsSplit ? pairRows(shown) : []), [wantsSplit, shown]);
  // 26-a: each review comment from GitHub sits under its line when that line
  // is drawn here; the rest (outdated, or on a line not shown) are listed
  // after the rows. Never on a line of the other side.
  const placed = useMemo(() => placePins(pins, shown), [pins, shown]);
  const lineNote = useMemo<LineNote | undefined>(
    () =>
      placed.onRow.size
        ? (row) => {
            const list = placed.onRow.get(row);
            return list ? <GithubPins comments={list} /> : null;
          }
        : undefined,
    [placed],
  );
  const hidden = rows.length - shown.length;
  const deleted = change.status === "deleted";
  const allowHunkUndo =
    canUndoHunk &&
    !!onUndoHunk &&
    !deleted &&
    change.status !== "created" &&
    !change.truncated &&
    !change.undone &&
    !change.binary;
  const hunkAction = (text: string, hunk: number) => {
    const line = deleted ? undefined : changeLines.get(text);
    const payload = allowHunkUndo ? hunkUndoPayload(rows, hunk, change.rel || change.path) : null;
    if (!line && !comments && !payload) return null;
    return (
      <>
        {payload ? (
          <button
            type="button"
            data-testid={`review-hunk-undo-${index}`}
            aria-label={line ? `Undo block at line ${line}` : "Undo this block"}
            title="Undo just this block of changes"
            disabled={undoLocked}
            onClick={() => onUndoHunk?.(payload)}
            className={`${ACTION} shrink-0 font-sans`}
          >
            <Undo2 size={12} aria-hidden />
            Undo
          </button>
        ) : null}
        {comments ? (
          // v1.544.0: a deleted file's block can be commented on too.
          <button
            type="button"
            data-testid={`review-hunk-comment-${index}`}
            // Which block (a file has several): the name starts with the
            // word on the press.
            aria-label={line ? `${COMMENT} on the block at line ${line}` : `${COMMENT} on this block`}
            title={COMMENT_TITLE}
            onClick={() => onComment(change.path, hunk)}
            className={`${ACTION} shrink-0 font-sans`}
          >
            {COMMENT}
          </button>
        ) : null}
        {line ? (
          <OpenInEditorButton
            path={change.path}
            line={line}
            words={`Open at line ${line}`}
            icon={false}
            testId={`review-hunk-open-${index}`}
            className="font-sans"
          />
        ) : null}
      </>
    );
  };

  if (change.binary) {
    return (
      <>
        <p data-testid={`review-binary-${index}`} className="py-2 pl-[18px] text-[12px] text-zinc-500">
          This is a binary file, so there are no lines to compare.
        </p>
        {pins.length ? <GithubPins comments={pins} rest /> : null}
      </>
    );
  }
  if (rows.length === 0) {
    return (
      <>
        <p data-testid={`review-empty-${index}`} className="py-2 pl-[18px] text-[12px] text-zinc-500">
          {change.note || (change.undone ? "This change was undone." : "No line changes to show.")}
        </p>
        {pins.length ? <GithubPins comments={pins} rest /> : null}
      </>
    );
  }
  const filePath = change.rel || change.name || change.path;
  return (
    <div data-testid={`review-rows-${index}`} className="min-w-0 font-mono text-[12px] leading-relaxed">
      {wantsUnified ? (
        <UnifiedRows
          rows={shown}
          always={mode === "unified" || !wide}
          wrap={wrap}
          filePath={filePath}
          hunkAction={hunkAction}
          linePress={linePress}
          lineNote={lineNote}
        />
      ) : null}
      {wantsSplit ? (
        <SplitRows
          rows={split}
          always={mode === "split"}
          wrap={wrap}
          filePath={filePath}
          hunkAction={hunkAction}
          linePress={linePress}
          lineNote={lineNote}
        />
      ) : null}
      {placed.rest.length ? <GithubPins comments={placed.rest} rest /> : null}
      {hidden > 0 ? (
        all ? (
          <p className="border-t border-white/[0.06] px-3 py-2 font-sans text-[12px] text-zinc-500">
            {`${hidden.toLocaleString()} more lines are not shown here.`}
          </p>
        ) : (
          <button
            type="button"
            data-testid={`review-show-all-${index}`}
            onClick={() => setAll(true)}
            className={`${ACTION} my-1 font-sans`}
          >
            Show all {rows.length.toLocaleString()} lines
          </button>
        )
      ) : change.truncated ? (
        <p className="border-t border-white/[0.06] px-3 py-2 font-sans text-[12px] text-zinc-500">
          This diff was cut short. The counts above cover all of it.
        </p>
      ) : null}
    </div>
  );
}

/** The rows, drawn once the file comes near the screen (`lazy`). */
function LazyRows({
  change,
  wide,
  mode,
  wrap,
  index,
  lazy,
  comments,
  canUndoHunk,
  undoLocked,
  onComment,
  onLines,
  onUndoHunk,
  pins,
}: {
  change: FileChange;
  wide: boolean;
  mode?: "unified" | "split";
  wrap: boolean;
  index: number;
  lazy: boolean;
  comments: boolean;
  canUndoHunk: boolean;
  undoLocked: boolean;
  onComment: OnComment;
  onLines: OnLines;
  onUndoHunk?: OnUndoHunkClick;
  pins?: readonly PrComment[];
}) {
  const ref = useRef<HTMLDivElement>(null);
  const near = useNearScreen(ref, lazy);
  if (near) {
    return (
      <FileRows
        change={change}
        wide={wide}
        mode={mode}
        wrap={wrap}
        index={index}
        comments={comments}
        canUndoHunk={canUndoHunk}
        undoLocked={undoLocked}
        onComment={onComment}
        onLines={onLines}
        onUndoHunk={onUndoHunk}
        pins={pins}
      />
    );
  }
  const lines = Math.min((change.diff ?? "").split("\n").length, REVIEW_ROWS_PER_FILE);
  return (
    <div
      ref={ref}
      data-testid={`review-pending-${index}`}
      aria-hidden
      style={{ height: `${Math.max(1, lines) * 20 + 8}px` }}
    />
  );
}

interface FileProps {
  change: FileChange;
  /** The file's Reviewed mark (path + hash): what the callbacks are told. */
  mark: string;
  index: number;
  wide: boolean;
  mode?: "unified" | "split";
  wrap: boolean;
  lazy: boolean;
  reviewed: boolean;
  folded: boolean;
  headBg: string;
  /** The undo journal's match, as plain values (memo compares them). */
  undoActionId: string | null;
  undoable: boolean;
  undoReason: string | null;
  /** This file's undo is running / another file's is. */
  undoBusy: boolean;
  undoLocked: boolean;
  /** v1.544.0: each hunk offers "Comment" (a plain value; the press is a
   *  callback made once). */
  comments: boolean;
  canUndoHunk: boolean;
  onComment: OnComment;
  /** v1.544.0 (3b): a line's number was pressed (made once, like the rest). */
  onLines: OnLines;
  onUndoHunk?: OnUndoHunkClick;
  /** 26-a: this file's review comments from GitHub (one array per file,
   *  made again only when the comments or the files change). */
  pins?: readonly PrComment[];
  onFold: (mark: string, folded: boolean) => void;
  onReviewed: (mark: string, on: boolean) => void;
  onUndo: (actionId: string, path: string) => void;
}

const ReviewFile = memo(function ReviewFile({
  change,
  mark,
  index,
  wide,
  mode,
  wrap,
  lazy,
  reviewed,
  folded,
  headBg,
  undoActionId,
  undoable,
  undoReason,
  undoBusy,
  undoLocked,
  comments,
  canUndoHunk,
  onComment,
  onLines,
  onUndoHunk,
  pins = NO_PINS,
  onFold,
  onReviewed,
  onUndo,
}: FileProps) {
  const bodyId = useId();
  const label = change.rel || change.name || change.path;
  const base = change.name || label.split(/[\\/]/).pop() || label;
  const first = useMemo(() => firstNewLine(change), [change]);
  return (
    <section
      data-testid={`review-file-${index}`}
      data-path={change.path}
      data-reviewed={reviewed ? "true" : "false"}
      aria-label={`${statusWord(change.status)}: ${label}`}
      className="min-w-0"
    >
      <div
        data-testid={`review-head-${index}`}
        className={`sticky top-0 z-[1] flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-white/[0.06] py-1 text-[12px] text-zinc-500 ${headBg}`}
      >
        <button
          type="button"
          data-testid={`review-fold-${index}`}
          aria-expanded={!folded}
          aria-controls={folded ? undefined : bodyId}
          onClick={() => onFold(mark, folded)}
          title={change.path}
          className="flex min-w-0 grow basis-[14rem] items-center gap-1.5 rounded-sm text-left transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 motion-reduce:transition-none"
        >
          {folded ? (
            <ChevronRight size={12} aria-hidden className="shrink-0" />
          ) : (
            <ChevronDown size={12} aria-hidden className="shrink-0" />
          )}
          <span className="shrink-0 text-zinc-600">{statusWord(change.status)}</span>
          <span data-testid={`review-path-${index}`} className="min-w-0 truncate font-mono text-zinc-300">
            {label}
          </span>
        </button>
        <Counts added={change.added} removed={change.removed} />
        {change.binary ? <span className="shrink-0 text-zinc-600">binary</span> : null}
        {change.changed_since ? (
          <span data-testid={`review-changed-since-${index}`} className="shrink-0 text-tone-warn">
            changed since
          </span>
        ) : null}
        {change.undone ? (
          <span data-testid={`review-undone-${index}`} className="shrink-0 text-zinc-600">
            undone
          </span>
        ) : null}
        {pins.length ? (
          <span data-testid={`review-github-count-${index}`} className="shrink-0 text-zinc-500">
            {githubCountWords(pins.length)}
          </span>
        ) : null}
        <span className="ml-auto flex shrink-0 flex-wrap items-center gap-1">
          {change.status !== "deleted" ? (
            <OpenInEditorButton path={change.path} line={first} testId={`review-open-${index}`} />
          ) : null}
          {undoActionId && !change.undone ? (
            <button
              type="button"
              data-testid={`review-undo-${index}`}
              onClick={() => onUndo(undoActionId, change.path)}
              disabled={!undoable || undoLocked}
              aria-label={`Undo the change to ${base}`}
              title={undoable ? `Undo this change to ${base}` : `Can't undo: ${undoReason ?? "not undoable"}`}
              className={ACTION}
            >
              {undoBusy ? (
                <Loader2 size={12} aria-hidden className="animate-spin motion-reduce:animate-none" />
              ) : (
                <Undo2 size={12} aria-hidden />
              )}
              Undo
            </button>
          ) : null}
          <label className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-md px-1.5 text-zinc-500 transition-colors hover:text-zinc-200 motion-reduce:transition-none">
            <input
              type="checkbox"
              data-testid={`review-mark-${index}`}
              checked={reviewed}
              onChange={(e) => onReviewed(mark, e.target.checked)}
              aria-label={`Reviewed: ${label}`}
              className="h-3.5 w-3.5 accent-accent"
            />
            Reviewed
          </label>
        </span>
      </div>
      {folded ? null : (
        <div id={bodyId} className="min-w-0 pb-2">
          <LazyRows
            change={change}
            wide={wide}
            mode={mode}
            wrap={wrap}
            index={index}
            lazy={lazy}
            comments={comments}
            canUndoHunk={canUndoHunk}
            undoLocked={undoLocked}
            onComment={onComment}
            onLines={onLines}
            onUndoHunk={onUndoHunk}
            pins={pins}
          />
        </div>
      )}
    </section>
  );
});

/** What the Comment dialog is about: one changed block of one file. */
interface CommentDraft extends Pick<CommentBody, "path" | "side" | "start" | "end" | "quote"> {
  label: string;
  mark: string;
  /** Said under the quote when it does not hold every line ("" = it does). */
  cut: string;
}

const DIALOG_QUIET =
  "inline-flex h-8 items-center rounded-lg px-3 text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";
const DIALOG_MAIN =
  "inline-flex h-8 items-center rounded-lg border border-accent/30 bg-accent/[0.08] px-3 text-[13px] font-medium text-accent-soft transition-colors hover:bg-accent/[0.14] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:cursor-not-allowed disabled:opacity-50";

/** v1.544.0: the ONE Comment dialog of a review (never one per row). Its own
 *  keys stay inside it: Enter is a new line in the words (Ctrl+Enter saves),
 *  Escape closes THIS dialog only (never the wide view under it), and neither
 *  reaches the message box or a question card. */
function CommentDialog({
  draft,
  full,
  onSave,
  onClose,
}: {
  draft: CommentDraft;
  /** The message already carries as many comments as it can. */
  full: boolean;
  /** Answers why it was not saved (null = saved). */
  onSave: (words: string) => string | null;
  onClose: () => void;
}) {
  const [words, setWords] = useState("");
  const [problem, setProblem] = useState<string | null>(full ? COMMENTS_FULL : null);
  const lines = commentLines(draft);
  const ready = words.trim() !== "" && !full;
  function save() {
    if (full) return;
    if (!words.trim()) {
      setProblem(COMMENT_NEEDS_WORDS);
      return;
    }
    const why = onSave(words);
    if (why) setProblem(why);
  }
  function onKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      // Stopped HERE (React's and the browser's): the wide view's own dialog
      // listens for Escape on the document, and must stay open.
      e.stopPropagation();
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key === "Enter") {
      e.stopPropagation();
      if ((e.ctrlKey || e.metaKey) && (e.target as HTMLElement).tagName === "TEXTAREA") {
        e.preventDefault();
        save();
      }
    }
  }
  return (
    <Modal label={COMMENT_DIALOG_TITLE} onClose={onClose} className="w-full max-w-xl" testId="review-comment-dialog">
      <div className="flex min-h-0 flex-col gap-3 px-5 pb-4 pt-5" onKeyDown={onKeyDown}>
        <h2 className="text-[15px] font-medium text-zinc-100">{COMMENT_DIALOG_TITLE}</h2>
        <p data-testid="review-comment-where" className="min-w-0 break-all text-[12px] text-zinc-400">
          <span className="font-mono text-zinc-300">{draft.label}</span>
          {lines ? <span>{`, ${lines.includes("–") ? "lines" : "line"} ${lines}`}</span> : null}
          {draft.side === "old" ? <span> (as it was before the change)</span> : null}
        </p>
        <pre
          data-testid="review-comment-quote"
          tabIndex={0}
          aria-label="The lines you are commenting on"
          className="max-h-[32vh] min-h-0 overflow-auto whitespace-pre rounded-lg bg-white/[0.04] px-3 py-2 font-mono text-[12px] leading-relaxed text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
        >
          {draft.quote}
        </pre>
        {draft.cut ? (
          // The quote is cut at a whole line: said, never silent.
          <p data-testid="review-comment-cut" className="text-[12px] text-zinc-500">
            {draft.cut}
          </p>
        ) : null}
        <label className="flex flex-col gap-1 text-[12px] text-zinc-400">
          {COMMENT_WORDS_LABEL}
          <textarea
            data-testid="review-comment-words"
            // The dialog opens on the words (Modal keeps a control that takes
            // focus itself).
            autoFocus
            rows={3}
            maxLength={WORDS_CHARS}
            value={words}
            onChange={(e) => {
              setWords(e.target.value);
              if (!full) setProblem(null);
            }}
            className="min-h-[4.5rem] resize-y rounded-lg bg-white/[0.04] px-3 py-2 text-[13px] text-zinc-100 placeholder:text-zinc-600 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
          />
        </label>
        {problem ? (
          <p role="alert" data-testid="review-comment-problem" className="text-[12px] text-tone-danger">
            {problem}
          </p>
        ) : (
          <p className="text-[12px] text-zinc-500">{COMMENT_FOOT}</p>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <button type="button" className={DIALOG_QUIET} onClick={onClose} data-testid="review-comment-cancel">
            Cancel
          </button>
          <button
            type="button"
            className={DIALOG_MAIN}
            onClick={save}
            disabled={!ready}
            title="Save this comment (Ctrl+Enter)"
            data-testid="review-comment-save"
          >
            {COMMENT_SAVE}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function ChangesReview({
  changes,
  sessionId,
  more = false,
  hint = false,
  undoFor,
  onUndo,
  onUndoHunk,
  onUndone,
  comments = false,
  commentView = "",
  github,
  focusPath = null,
  focusKey = 0,
}: {
  changes: FileChange[];
  /** Whose review marks (the session's thread id). */
  sessionId: string;
  /** The daemon listed only the first files (`truncated_files`). */
  more?: boolean;
  /** Say that changes are already saved and Undo takes one back ("This
   *  session" — the view with Undo). */
  hint?: boolean;
  /** The caller's undo journal match for a file (the receipt's `undoFor`).
   *  Undo renders only for a matched file, and only with `onUndo` too. */
  undoFor?: (path: string) => ChangeUndoState | null | undefined;
  /** Performs the undo (the caller owns the confirm + POST). */
  onUndo?: (actionId: string, path: string) => void | Promise<void>;
  /** Phase 3 (v1.791.0): per-hunk undo (passed only by Chat › Code; absent in
   *  Build › Code so Build › Code never draws Undo buttons). */
  onUndoHunk?: (payload: HunkUndoPayload) => void | Promise<void>;
  /** Called after `onUndo` / `onUndoHunk` settled without an error (read the changes again). */
  onUndone?: () => void;
  /** v1.544.0: offer "Comment" on each hunk (only when Iron Jarvis says it
   *  takes comments with a message; an older one would drop them). The
   *  comments wait in lib/codeComments under `sessionId`. */
  comments?: boolean;
  /** Which view of the changes this is ("session", "branch", "turn"): the
   *  same file has another diff in another view, so "changed since" is
   *  judged within one view. */
  commentView?: string;
  /** 26-a (R2.16): the review comments Iron Jarvis read from the session's
   *  pull request (lib/prComments) — each pinned on its line, "from GitHub". */
  github?: readonly PrComment[];
  /** Phase 3 (v1.791.0): optional file path to unfold and scroll into view
   *  (used by the transcript step's "View diff" jump). */
  focusPath?: string | null;
  /** Incremented each time `focusPath` is explicitly requested again. */
  focusKey?: number;
}) {
  const [marks, setMarks] = useState<string[]>(() => readMarks(sessionId));
  // 26-a: each file's review comments from GitHub, made again only when the
  // comments or the files change (so a memoised file is not redrawn).
  const pinsOf = useMemo(() => {
    const out = new Map<string, readonly PrComment[]>();
    if (!github || github.length === 0) return out;
    for (const ch of changes) {
      const mine = pinsForFile(github, ch.path);
      if (mine.length) out.set(ch.path, mine);
    }
    return out;
  }, [github, changes]);
  useEffect(() => setMarks(readMarks(sessionId)), [sessionId]);
  const markSet = useMemo(() => new Set(marks), [marks]);
  // Fold state by the file's CURRENT mark (path + diff hash): a file that
  // changed again opens again by itself. Absent = folded when reviewed.
  const [fold, setFold] = useState<Record<string, boolean>>({});
  const [undoing, setUndoing] = useState<string | null>(null);
  const [undoErr, setUndoErr] = useState<string | null>(null);
  const [wide, setWide] = useState(false);
  const [mode, setMode] = useState<"unified" | "split" | undefined>(undefined);
  const [wrap, setWrap] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const wideBodyRef = useRef<HTMLDivElement>(null);
  const hunkIdxRef = useRef(-1);

  const keyed = useMemo(() => changes.map((c) => ({ c, mark: markOf(c) })), [changes]);
  const reviewedCount = keyed.filter((k) => markSet.has(k.mark)).length;
  const isFolded = (mark: string) => fold[mark] ?? markSet.has(mark);

  // The callbacks every file gets, made ONCE per session (memo(ReviewFile)
  // keeps a file that did not change from drawing again).
  const setReviewed = useCallback(
    (mark: string, on: boolean) => {
      setMarks((prev) => {
        const next = withMark(prev, mark, on);
        writeMarks(sessionId, next);
        return next;
      });
      // A file marked reviewed folds; one unmarked opens again.
      setFold((prev) => ({ ...prev, [mark]: on }));
    },
    [sessionId],
  );
  const toggleFold = useCallback((mark: string, folded: boolean) => {
    setFold((prev) => ({ ...prev, [mark]: !folded }));
  }, []);
  function collapseReviewed() {
    setFold((prev) => {
      const next = { ...prev };
      for (const k of keyed) if (markSet.has(k.mark)) next[k.mark] = true;
      return next;
    });
  }
  function expandAll() {
    setFold(Object.fromEntries(keyed.map((k) => [k.mark, false])));
  }
  // The caller's handlers through refs: a new function from the caller each
  // render must not redraw every file.
  const onUndoRef = useRef(onUndo);
  const onUndoHunkRef = useRef(onUndoHunk);
  const onUndoneRef = useRef(onUndone);
  onUndoRef.current = onUndo;
  onUndoHunkRef.current = onUndoHunk;
  onUndoneRef.current = onUndone;
  const undoingRef = useRef<string | null>(null);
  const mountedRef = useRef(true);
  const undoGenRef = useRef(0);
  const prevSessionIdRef = useRef(sessionId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      undoGenRef.current += 1;
      undoingRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (prevSessionIdRef.current === sessionId) return;
    prevSessionIdRef.current = sessionId;
    undoGenRef.current += 1;
    undoingRef.current = null;
    setUndoing(null);
    setUndoErr(null);
  }, [sessionId]);

  const runUndo = useCallback((actionId: string, path: string) => {
    const handler = onUndoRef.current;
    if (!handler || undoingRef.current) return;
    undoingRef.current = path;
    const gen = undoGenRef.current;
    setUndoing(path);
    setUndoErr(null);
    void (async () => {
      try {
        await handler(actionId, path);
        if (!mountedRef.current || undoGenRef.current !== gen) return;
        onUndoneRef.current?.();
      } catch (e) {
        if (!mountedRef.current || undoGenRef.current !== gen) return;
        setUndoErr(e instanceof Error ? e.message : String(e));
      } finally {
        if (undoGenRef.current === gen) {
          undoingRef.current = null;
          if (mountedRef.current) setUndoing(null);
        }
      }
    })();
  }, []);
  const runUndoHunk = useCallback((payload: HunkUndoPayload) => {
    const handler = onUndoHunkRef.current;
    if (!handler || undoingRef.current) return;
    undoingRef.current = payload.path;
    const gen = undoGenRef.current;
    setUndoing(payload.path);
    setUndoErr(null);
    void (async () => {
      try {
        await handler(payload);
        if (!mountedRef.current || undoGenRef.current !== gen) return;
        onUndoneRef.current?.();
      } catch (e) {
        if (!mountedRef.current || undoGenRef.current !== gen) return;
        setUndoErr(e instanceof Error ? e.message : String(e));
      } finally {
        if (undoGenRef.current === gen) {
          undoingRef.current = null;
          if (mountedRef.current) setUndoing(null);
        }
      }
    })();
  }, []);
  const undoOf = (path: string): ChangeUndoState | null =>
    undoFor && onUndo ? (undoFor(path) ?? null) : null;

  // v1.544.0: the ONE Comment dialog. The press is made once (the files it
  // reads come through a ref), so no file redraws for it.
  const [draft, setDraft] = useState<CommentDraft | null>(null);
  const keyedRef = useRef(keyed);
  keyedRef.current = keyed;
  const openComment = useCallback((path: string, hunk: number) => {
    const hit = keyedRef.current.find((k) => k.c.path === path);
    if (!hit) return;
    const body = hunkComment(parseUnified(hit.c.diff ?? ""), hunk, hit.c.status === "deleted");
    if (!body) return;
    setDraft({ ...body, path, label: hit.c.rel || hit.c.name || hit.c.path, mark: hit.mark });
  }, []);
  // v1.544.0 (3b): the same dialog for one line, or a range of lines.
  const openLines = useCallback((path: string, side: CommentSide, from: number, to: number) => {
    const hit = keyedRef.current.find((k) => k.c.path === path);
    if (!hit) return;
    const body = linesComment(parseUnified(hit.c.diff ?? ""), side, from, to);
    if (!body) return;
    setDraft({ ...body, path, label: hit.c.rel || hit.c.name || hit.c.path, mark: hit.mark });
  }, []);
  const saveComment = (words: string): string | null => {
    if (!draft) return null;
    const res = addComment(sessionId, {
      path: draft.path,
      side: draft.side,
      start: draft.start,
      end: draft.end,
      quote: draft.quote,
      words,
      mark: draft.mark,
      view: commentView,
    });
    if (!res.ok) return res.why;
    setDraft(null);
    return null;
  };
  // A file that changed again after a comment was written on it: its chip
  // says "changed since" (the store writes only when something changed).
  useEffect(() => {
    if (!comments) return;
    noteFileMarks(sessionId, commentView, new Map(keyed.map((k) => [k.c.path, k.mark])));
  }, [comments, sessionId, commentView, keyed]);
  // No comments any more (another session's review, an older Iron Jarvis):
  // an open dialog goes with them. H-4: done as the review is drawn (a layout
  // effect), never in a later task: run after a Comment pressed in between,
  // it closed the dialog that press had just opened.
  useLayoutEffect(() => setDraft(null), [sessionId, comments]);

  // Phase 3 (v1.791.0): unfold & scroll to a specific file when requested
  // (e.g. "View diff" from a transcript step).
  useEffect(() => {
    if (!focusPath) return;
    const norm = (s: string) => s.replace(/\\/g, "/").toLowerCase();
    const target = norm(focusPath);
    const hit = keyedRef.current.find((k) => {
      const p = norm(k.c.path);
      const r = norm(k.c.rel || "");
      return p === target || r === target || p.endsWith(`/${target}`) || (Boolean(r) && target.endsWith(`/${r}`));
    });
    if (!hit) return;
    setFold((prev) => (prev[hit.mark] === false ? prev : { ...prev, [hit.mark]: false }));
    const box = wide ? wideBodyRef.current : rootRef.current;
    if (!box) return;
    const sec = Array.from(box.querySelectorAll<HTMLElement>("section[data-path]")).find(
      (el) => el.getAttribute("data-path") === hit.c.path,
    );
    sec?.scrollIntoView?.({ block: "start" });
  }, [focusPath, focusKey, wide, changes]);

  // Phase 3 (v1.791.0): `j` / `k` keyboard hunk navigation (strictly guarded
  // outside inputs/textareas/selects/contentEditable and paused while a
  // comment dialog is open).
  const activeMode = mode ?? (wide ? "split" : "unified");
  useEffect(() => {
    if (!changes.length || draft) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.isComposing || e.keyCode === 229) return;
      if (!wide && hasOpenModal()) return;
      if (e.key !== "j" && e.key !== "k") return;
      const t = e.target as HTMLElement | null;
      if (
        t &&
        (t.tagName === "INPUT" ||
          t.tagName === "TEXTAREA" ||
          t.tagName === "SELECT" ||
          t.isContentEditable ||
          Boolean(t.closest?.('[contenteditable="true"]')))
      ) {
        return;
      }
      const scope = wide ? wideBodyRef.current : rootRef.current;
      if (!scope) return;
      const selector =
        activeMode === "split"
          ? '[data-testid="diff-split"] [data-kind="hunk"]'
          : '[data-testid="diff-unified"] [data-kind="hunk"]';
      const scoped = Array.from(scope.querySelectorAll<HTMLElement>(selector));
      const raw = scoped.length ? scoped : Array.from(scope.querySelectorAll<HTMLElement>('[data-kind="hunk"]'));
      const visible = raw.filter((el) => (el.getClientRects?.().length ?? 0) > 0);
      const hunks = visible.length ? visible : raw;
      if (!hunks.length) return;
      e.preventDefault();
      for (const el of hunks) el.removeAttribute("data-active-hunk");
      const next =
        e.key === "j"
          ? hunkIdxRef.current + 1 < hunks.length
            ? hunkIdxRef.current + 1
            : 0
          : hunkIdxRef.current > 0
            ? hunkIdxRef.current - 1
            : hunks.length - 1;
      hunkIdxRef.current = next;
      const targetEl = hunks[next];
      targetEl.setAttribute("data-active-hunk", "true");
      targetEl.scrollIntoView?.({ block: "nearest" });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [changes.length, draft, wide, activeMode]);

  if (!changes.length) return null;
  const lazy = changes.length >= LAZY_FROM_FILES;
  const sum = changes.some((c) => c.added != null || c.removed != null);
  const totals = changes.reduce(
    (t, c) => ({ added: t.added + (c.added ?? 0), removed: t.removed + (c.removed ?? 0) }),
    { added: 0, removed: 0 },
  );

  const summary = (pre: string) => (
    <p
      data-testid={`${pre}-summary`}
      title={reviewSummary(changes, reviewedCount)}
      className="min-w-0 text-[12px] text-zinc-500"
    >
      <span>{`${changes.length} ${changes.length === 1 ? "file" : "files"} changed`}</span>
      {sum ? (
        <>
          {" "}
          <Counts added={totals.added} removed={totals.removed} />
        </>
      ) : null}
      <span data-testid={`${pre}-count`}>{` · ${reviewedCount} of ${changes.length} reviewed`}</span>
    </p>
  );

  const canUndoHunk = Boolean(onUndoHunk);

  const files = (inWide: boolean) => (
    <div data-testid={inWide ? "review-wide-files" : "review-files"} className="grid min-w-0 gap-1">
      {keyed.map(({ c, mark }, i) => {
        const undo = undoOf(c.path);
        return (
          <ReviewFile
            key={c.path}
            change={c}
            mark={mark}
            index={i}
            wide={inWide}
            mode={mode}
            wrap={wrap}
            lazy={lazy}
            reviewed={markSet.has(mark)}
            folded={isFolded(mark)}
            headBg={inWide ? "bg-ink-850" : "bg-ink-950"}
            undoActionId={undo?.actionId ?? null}
            undoable={undo?.undoable === true}
            undoReason={undo?.reason ?? null}
            undoBusy={undoing === c.path}
            undoLocked={undoing !== null}
            comments={comments}
            canUndoHunk={canUndoHunk}
            onComment={openComment}
            onLines={openLines}
            onUndoHunk={canUndoHunk ? runUndoHunk : undefined}
            pins={pinsOf.get(c.path) ?? NO_PINS}
            onFold={toggleFold}
            onReviewed={setReviewed}
            onUndo={runUndo}
          />
        );
      })}
      {more ? <p className="text-[12px] text-zinc-600">Only the first {changes.length} files are listed.</p> : null}
    </div>
  );

  const actions = (pre: string) => {
    const inWide = pre === "review-wide";
    const effectiveMode = mode ?? (inWide ? "split" : "unified");
    const isSplit = effectiveMode === "split";
    return (
      <div className="flex flex-wrap items-center gap-1">
        <button
          type="button"
          data-testid={`${pre}-collapse-reviewed`}
          onClick={collapseReviewed}
          disabled={reviewedCount === 0}
          className={ACTION}
        >
          Collapse reviewed
        </button>
        <button type="button" data-testid={`${pre}-expand-all`} onClick={expandAll} className={ACTION}>
          Expand all
        </button>
        <button
          type="button"
          data-testid={`${pre}-mode-toggle`}
          aria-pressed={isSplit}
          onClick={() => setMode(isSplit ? "unified" : "split")}
          title={isSplit ? "Switch to unified diff" : "Switch to split diff"}
          className={ACTION}
        >
          {isSplit ? <Rows2 size={12} aria-hidden /> : <Columns2 size={12} aria-hidden />}
          {isSplit ? "Unified" : "Split"}
        </button>
        <button
          type="button"
          data-testid={`${pre}-wrap-toggle`}
          aria-pressed={wrap}
          onClick={() => setWrap((w) => !w)}
          title={wrap ? "Turn off line wrap" : "Wrap long lines"}
          className={`${ACTION} ${wrap ? "bg-white/[0.08] text-zinc-200" : ""}`}
        >
          <WrapText size={12} aria-hidden />
          Wrap
        </button>
      </div>
    );
  };

  return (
    <div ref={rootRef} data-testid="changes-review" className="min-w-0 space-y-1.5">
      {hint ? (
        <p data-testid="review-hint" className="text-[12px] text-zinc-500">
          {REVIEW_HINT}
        </p>
      ) : null}
      {summary("review")}
      <div className="flex min-w-0 flex-wrap items-center gap-1">
        {actions("review")}
        <button
          type="button"
          data-testid="review-wide-open"
          onClick={() => setWide(true)}
          title="The same review in a large window, side by side"
          className={ACTION}
        >
          <Maximize2 size={12} aria-hidden />
          Wide view
        </button>
      </div>
      {undoErr ? (
        <p role="alert" data-testid="review-undo-error" className="text-[12px] text-tone-danger">
          {undoErr}
        </p>
      ) : null}
      {files(false)}
      {wide ? (
        <Modal label="Review the changes" onClose={() => setWide(false)} className="w-full max-w-6xl" testId="review-wide">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-white/[0.06] px-4 py-3">
            <h2 className="text-[14px] text-zinc-100">Review the changes</h2>
            <div className="min-w-0 grow basis-[16rem]">{summary("review-wide")}</div>
            {actions("review-wide")}
            <button
              type="button"
              onClick={() => setWide(false)}
              aria-label="Close"
              className="shrink-0 rounded-lg p-1.5 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
            >
              <X size={16} />
            </button>
          </div>
          {undoErr ? (
            <p role="alert" data-testid="review-wide-undo-error" className="px-4 pt-2 text-[12px] text-tone-danger">
              {undoErr}
            </p>
          ) : null}
          <div ref={wideBodyRef} data-testid="review-wide-body" className="min-h-0 flex-1 overflow-auto px-4 py-2">
            {files(true)}
          </div>
        </Modal>
      ) : null}
      {/* After the wide view, so it opens over it. */}
      {comments && draft ? (
        <CommentDialog
          key={`${draft.path}:${draft.side}:${draft.start}:${draft.end}`}
          draft={draft}
          full={getComments(sessionId).length >= MAX_COMMENTS}
          onSave={saveComment}
          onClose={() => setDraft(null)}
        />
      ) : null}
    </div>
  );
}

export default ChangesReview;
