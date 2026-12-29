"use client";

/**
 * THE VERSION LINE, THE LIST AND COMPARE for the sheet canvas and the chart
 * canvas (next leaps 34-c): the same words and the same daemon reads as the
 * document canvas (components/canvas/DocCanvas, 34-a/34-b).
 *
 * - "Version 3 of 3, yours" with the arrows Earlier version / Later version;
 *   "Changed after version 3" when the file changed since its newest one.
 * - The quiet "Versions" opens the list (CanvasVersions.VersionList); an
 *   earlier version's one main button is "Restore this version".
 * - Compare reads both sides whole from the daemon (GET /documents/lines and
 *   /documents/versions/{id}/lines): every cell of a workbook, or a chart's
 *   words and numbers.
 * - Light on the PC: nothing here runs on a timer; it reads when pressed.
 */

import { useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react";
import { get } from "@/lib/api";
import { diffLines, type DiffLine } from "@/lib/diff";
import { VERSIONS_LABEL, VersionList, compareTitle } from "./CanvasVersions";
import {
  RESTORE_LABEL,
  changedAfterWords,
  errorWords,
  madeByWords,
  versionLine,
  type CanvasLines,
  type CanvasListing,
  type CanvasVersion,
} from "./DocCanvas";

export type CompareState = { title: string; lines: DiffLine[]; cut: number; other: boolean };

/** Where the canvas stands among the versions: the one shown (an earlier one,
 *  the one the file holds, or one past the newest when the file changed since). */
export function versionPlace(listing: CanvasListing | null, viewing: CanvasVersion | null) {
  const versions = Array.isArray(listing?.versions) ? listing.versions : [];
  const currentIdx = listing ? versions.findIndex((v) => v.n === listing.current_n) : -1;
  const changedSince = versions.length > 0 && currentIdx < 0;
  const pos = viewing ? versions.findIndex((v) => v.id === viewing.id) : changedSince ? versions.length : currentIdx;
  const lastPos = changedSince ? versions.length : versions.length - 1;
  return { versions, changedSince, pos, lastPos };
}

/** Compare a version with the one before it, or the file now with the newest. */
export function useVersionCompare(path: string, listing: CanvasListing | null, onError: (words: string) => void) {
  const [compare, setCompare] = useState<CompareState | null>(null);
  const [comparing, setComparing] = useState(false);
  const mountedRef = useRef(true);
  const comparingRef = useRef(false);
  const seqRef = useRef(0);
  const prevPathRef = useRef(path);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      comparingRef.current = false;
    };
  }, []);
  useEffect(() => {
    if (prevPathRef.current === path) return;
    prevPathRef.current = path;
    seqRef.current += 1;
    comparingRef.current = false;
    setComparing(false);
    setCompare(null);
  }, [path]);
  async function compareAt(i: number | "now") {
    if (comparingRef.current) return;
    const vs = Array.isArray(listing?.versions) ? listing.versions : [];
    const read = (v: CanvasVersion) => get<CanvasLines>(`/documents/versions/${encodeURIComponent(v.id)}/lines`);
    const show = (title: string, a: CanvasLines, b: CanvasLines) => {
      const cutAt = [a, b].filter((x) => x.cut).map((x) => x.lines.length);
      const other = !(a.unread && b.unread && a.unread === b.unread);
      setCompare({ title, lines: diffLines(a.lines, b.lines), cut: cutAt.length ? Math.min(...cutAt) : 0, other });
    };
    const seq = ++seqRef.current;
    comparingRef.current = true;
    setComparing(true);
    try {
      if (i === "now") {
        const last = vs[vs.length - 1];
        if (!last) return;
        const [before, now] = await Promise.all([
          read(last),
          get<CanvasLines>(`/documents/lines?path=${encodeURIComponent(path)}`),
        ]);
        if (!mountedRef.current || seq !== seqRef.current) return;
        show(compareTitle("now", last.n), before, now);
      } else {
        const v = vs[i];
        const prev = vs[i - 1];
        if (!v || !prev) return;
        const [a, b] = await Promise.all([read(prev), read(v)]);
        if (!mountedRef.current || seq !== seqRef.current) return;
        show(compareTitle(v.n, prev.n), a, b);
      }
    } catch (e) {
      if (mountedRef.current && seq === seqRef.current) onError(errorWords(e));
    } finally {
      if (seq === seqRef.current) {
        comparingRef.current = false;
        if (mountedRef.current) setComparing(false);
      }
    }
  }
  return { compare, setCompare, comparing, compareAt };
}

export function VersionBar({
  listing,
  viewing,
  busy,
  restoring,
  onShow,
  onCompare,
  onRestore,
}: {
  listing: CanvasListing | null;
  viewing: CanvasVersion | null;
  busy: boolean;
  restoring: boolean;
  onShow: (index: number) => void;
  onCompare: (index: number | "now") => void;
  onRestore: (v: CanvasVersion | null) => void;
}) {
  const [listOpen, setListOpen] = useState(false);
  const { versions, changedSince, pos, lastPos } = versionPlace(listing, viewing);
  if (!versions.length || pos < 0) return null;
  return (
    <>
      <div className="flex shrink-0 flex-wrap items-center gap-2 px-1 text-[12px] text-zinc-400" data-testid="canvas-versions">
        <button
          type="button"
          aria-label="Earlier version"
          title="Earlier version"
          disabled={pos <= 0}
          onClick={() => onShow(pos - 1)}
          className="grid h-6 w-6 place-items-center rounded-md hover:bg-white/[0.06] disabled:opacity-30"
        >
          <ChevronLeft size={14} />
        </button>
        {pos < versions.length ? (
          <span title={versions[pos]?.words || undefined}>
            {versionLine(pos, versions.length)}
            <span className="text-zinc-500">, {madeByWords(versions[pos])}</span>
          </span>
        ) : (
          <span>{changedAfterWords(versions.length)}</span>
        )}
        <button
          type="button"
          aria-label="Later version"
          title="Later version"
          disabled={pos >= lastPos}
          onClick={() => onShow(pos + 1)}
          className="grid h-6 w-6 place-items-center rounded-md hover:bg-white/[0.06] disabled:opacity-30"
        >
          <ChevronRight size={14} />
        </button>
        <button
          type="button"
          aria-expanded={listOpen}
          onClick={() => setListOpen((o) => !o)}
          className="rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
        >
          {VERSIONS_LABEL}
        </button>
        {viewing && (
          <button
            type="button"
            onClick={() => onRestore(viewing)}
            disabled={restoring}
            className="ml-auto inline-flex items-center gap-1 rounded-md bg-accent px-2.5 py-1 text-[12px] font-medium text-ink-950 disabled:opacity-50"
          >
            {restoring && <Loader2 size={12} className="animate-spin" />}
            {RESTORE_LABEL}
          </button>
        )}
      </div>
      {listOpen && (
        <VersionList
          versions={versions}
          currentN={listing?.current_n ?? 0}
          changedSince={changedSince}
          viewingId={viewing?.id ?? null}
          busy={busy}
          onShow={onShow}
          onCompare={onCompare}
          onRestore={(v) => onRestore(v)}
        />
      )}
    </>
  );
}
