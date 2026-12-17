"use client";

/**
 * v1.760.0: the easy-archive pieces Build › Code's list and the two chat
 * lists share (Chat › Code's list, v1.759.0, drew its own first; the words
 * live in lib/harnessArchive).
 *
 *  - ArchiveGlowButton: the row's Archive button. It glows on hover
 *    (`archive-glow`, a CSS transition that stops when it arrives).
 *  - useArchiveDrag + ArchiveDropZone: while a row (or a folder) of the
 *    list is dragged, one target at the foot of the list, "Drop here to
 *    archive", glowing while something is over it. A drag from anywhere
 *    else (a file) is never taken: the target exists only for the list's
 *    own drag.
 *  - useArchivedNote + ArchivedNote: after an archive, a short note says
 *    what moved and where it is, with Show and Bring back; gone after
 *    ARCHIVED_NOTE_MS.
 *  - LandedRing: the Archived link glows once when something lands there
 *    (`archive-ring`, a finite animation; nothing runs once it has played).
 *
 * Under reduced motion or forced colours nothing moves (app/globals.css).
 */

import { useCallback, useEffect, useState, type DragEvent, type ReactNode } from "react";
import { Archive, ArchiveRestore, Check, X } from "lucide-react";

import { ARCHIVED_NOTE_MS } from "@/lib/harnessArchive";

export const ARCHIVE_GLOW_BUTTON =
  "archive-glow grid shrink-0 place-items-center rounded-md text-zinc-500 focus-visible:outline-none disabled:opacity-40";

const NOTE_BUTTON =
  "inline-flex h-6 items-center gap-1 rounded-md px-1.5 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";

export function ArchiveGlowButton({
  testId,
  label,
  title,
  onPress,
  disabled = false,
  small = false,
  className = "",
}: {
  testId: string;
  label: string;
  title: string;
  onPress: () => void;
  disabled?: boolean;
  /** 20 px (a folder heading's buttons) instead of 24 px. */
  small?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      data-testid={testId}
      aria-label={label}
      title={title}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation();
        onPress();
      }}
      className={`${ARCHIVE_GLOW_BUTTON} ${small ? "h-5 w-5" : "h-6 w-6"} ${className}`}
    >
      <Archive size={small ? 12 : 13} aria-hidden />
    </button>
  );
}

/** The handlers a drop target takes (spread onto the element). */
export interface ArchiveDropProps {
  onDragEnter: (e: DragEvent) => void;
  onDragOver: (e: DragEvent) => void;
  onDragLeave: (e: DragEvent) => void;
  onDrop: (e: DragEvent) => void;
}

/**
 * What the list is dragging, and the drop handlers. `drop` is called with
 * what was dropped; the drag ends on any dragend or drop in the document
 * (a drop elsewhere, Escape), so the target never stays behind.
 */
export function useArchiveDrag<D>(onDropped: (d: D) => void) {
  const [drag, setDrag] = useState<D | null>(null);
  const [over, setOver] = useState(false);
  useEffect(() => {
    if (drag === null) return;
    const end = () => {
      setDrag(null);
      setOver(false);
    };
    document.addEventListener("dragend", end);
    document.addEventListener("drop", end);
    return () => {
      document.removeEventListener("dragend", end);
      document.removeEventListener("drop", end);
    };
  }, [drag]);
  const begin = useCallback((d: D) => setDrag(d), []);
  const end = useCallback(() => {
    setDrag(null);
    setOver(false);
  }, []);
  const dropProps: ArchiveDropProps | null =
    drag === null
      ? null
      : {
          onDragEnter: (e) => {
            e.preventDefault();
            setOver(true);
          },
          onDragOver: (e) => {
            e.preventDefault();
            try {
              e.dataTransfer.dropEffect = "move";
            } catch {
              /* nothing to say */
            }
            if (!over) setOver(true);
          },
          onDragLeave: () => setOver(false),
          onDrop: (e) => {
            e.preventDefault();
            const d = drag;
            setDrag(null);
            setOver(false);
            onDropped(d);
          },
        };
  return { drag, over, begin, end, dropProps };
}

/** Start a drag of a list row: its own drag type, moved (not copied). */
export function startRowDrag(e: DragEvent, type: string, value: string) {
  try {
    e.dataTransfer.setData(type, value);
    e.dataTransfer.setData("text/plain", "");
    e.dataTransfer.effectAllowed = "move";
  } catch {
    /* a test's event may carry no data transfer */
  }
}

export function ArchiveDropZone({
  testId,
  words,
  over,
  dropProps,
}: {
  testId: string;
  words: string;
  over: boolean;
  dropProps: ArchiveDropProps;
}) {
  return (
    <div
      data-testid={testId}
      data-over={over ? "true" : "false"}
      {...dropProps}
      className="archive-drop archive-in flex shrink-0 items-center gap-2 rounded-[10px] border border-dashed border-white/15 px-3 py-2.5 text-[12px] text-zinc-300 [&>*]:pointer-events-none"
    >
      <Archive size={14} aria-hidden className="shrink-0 text-accent-soft" />
      <span className="min-w-0 flex-1">{words}</span>
    </div>
  );
}

/** The note after an archive: what moved (`rows`), gone after a while. */
export function useArchivedNote<R>() {
  const [note, setNote] = useState<{ rows: R[]; at: number } | null>(null);
  useEffect(() => {
    if (!note) return;
    const t = setTimeout(() => setNote(null), ARCHIVED_NOTE_MS);
    return () => clearTimeout(t);
  }, [note]);
  const show = useCallback((rows: R[]) => {
    if (rows.length) setNote({ rows, at: Date.now() });
  }, []);
  const clear = useCallback(() => setNote(null), []);
  return { note, show, clear };
}

/** Give it `key={note.at}` so each new archive plays its entrance again. */
export function ArchivedNote({
  testId,
  said,
  where,
  onShow,
  onBringBack,
  onClose,
}: {
  /** The note's test id; its buttons are `<testId>-show`, `-bring-back`
   *  and `-close`. */
  testId: string;
  said: string;
  where: string;
  onShow?: () => void;
  onBringBack?: () => void;
  onClose: () => void;
}) {
  return (
    <div
      role="status"
      data-testid={testId}
      className="archive-in shrink-0 space-y-1 rounded-[10px] border hairline px-2.5 py-2 text-[12px]"
    >
      <p className="flex min-w-0 items-center gap-1.5 text-zinc-200">
        <Check size={12} aria-hidden className="shrink-0 text-tone-success" />
        <span className="min-w-0 flex-1 truncate">{said}</span>
        <button
          type="button"
          data-testid={`${testId}-close`}
          aria-label="Close this note"
          title="Close"
          onClick={onClose}
          className="grid h-5 w-5 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <X size={11} aria-hidden />
        </button>
      </p>
      <p className="text-zinc-500">{where}</p>
      {onShow || onBringBack ? (
        <div className="flex items-center gap-1">
          {onShow ? (
            <button type="button" data-testid={`${testId}-show`} onClick={onShow} className={`${NOTE_BUTTON} text-zinc-200`}>
              <Archive size={11} aria-hidden />
              Show
            </button>
          ) : null}
          {onBringBack ? (
            <button
              type="button"
              data-testid={`${testId}-bring-back`}
              onClick={onBringBack}
              className={`${NOTE_BUTTON} text-zinc-400 hover:text-zinc-100`}
            >
              <ArchiveRestore size={11} aria-hidden />
              Bring back
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/**
 * The one-time glow on an Archived link. `landed` counts the glows: 0 draws
 * nothing; each rise draws a fresh ring (its key) that plays once. The parent
 * must be `relative`.
 */
export function LandedRing({ landed, testId }: { landed: number; testId: string }): ReactNode {
  return landed ? <span key={`r${landed}`} data-testid={testId} aria-hidden className="archive-ring" /> : null;
}

/** The Archived link's icon: it drops in once with each landing. */
export function LandedIcon({ landed, size = 12 }: { landed: number; size?: number }) {
  return (
    <span key={`i${landed}`} className={`inline-flex shrink-0 ${landed ? "archive-bounce" : ""}`}>
      <Archive size={size} aria-hidden />
    </span>
  );
}
