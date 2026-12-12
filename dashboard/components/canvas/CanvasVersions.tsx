"use client";

/**
 * THE VERSIONS LIST AND COMPARE (next leaps 34-b), inside the canvas beside
 * the chat (components/canvas/DocCanvas).
 *
 * - The list opens from the version line's quiet "Versions" button, newest
 *   first: each version's number, who made it ("yours" or "made by Jarvis"),
 *   when, and what changed, with "Compare" (what that version changed, against
 *   the one before it) and "Restore this version". The one the file holds now
 *   says so; a file changed after its newest version gets a row of its own.
 * - Compare draws the line diff of lib/diff.diffLines over the two versions'
 *   text, read whole by the daemon (GET /documents/versions/{id}/lines and
 *   /documents/lines, the reader the chat's compare uses too), changed lines
 *   with a few lines around them; a long stretch with no change is one line
 *   that says how long. A comparison with no changed words SAYS so; one over
 *   a document too long to read whole says only its first lines were
 *   compared, and never that no words changed; one whose words are the same
 *   while something Compare does not read changed (a picture, a link: the
 *   daemon's `unread` marks differ, or one is missing) says that instead.
 * - Calm: quiet text buttons only (the one main button, "Restore this version"
 *   while an earlier version is shown, stays on the version line); colour only
 *   on the +/- counts and the changed lines, each also marked + or −.
 * - At 390 px the rows wrap and the diff wraps its lines: nothing pans.
 */

import type { DiffLine } from "@/lib/diff";
import type { CanvasVersion } from "./DocCanvas";

export const VERSIONS_LABEL = "Versions";
export const COMPARE_LABEL = "Compare";
export const FILE_NOW = "The file now";

/** "Version 3 compared with version 2" / "The file now compared with version 3". */
export function compareTitle(n: number | "now", before: number): string {
  return `${n === "now" ? FILE_NOW : `Version ${n}`} compared with version ${before}`;
}

/** When a version was kept, in the user's own clock ("12 Dec, 14:05"); "" when unknown. */
export function whenWords(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export type CompareRow = DiffLine | { kind: "gap"; count: number };

/** The changed lines with `context` unchanged lines around each; any longer
 *  unchanged stretch becomes one gap row that counts its lines. */
export function compactDiff(lines: DiffLine[], context = 2): CompareRow[] {
  const keep = new Array<boolean>(lines.length).fill(false);
  lines.forEach((l, i) => {
    if (l.kind === "same") return;
    for (let k = Math.max(0, i - context); k <= Math.min(lines.length - 1, i + context); k += 1) keep[k] = true;
  });
  const out: CompareRow[] = [];
  let gap = 0;
  lines.forEach((l, i) => {
    if (keep[i]) {
      if (gap) out.push({ kind: "gap", count: gap });
      gap = 0;
      out.push(l);
    } else {
      gap += 1;
    }
  });
  if (gap) out.push({ kind: "gap", count: gap });
  return out;
}

export function VersionList({
  versions,
  currentN,
  changedSince,
  viewingId,
  busy,
  onShow,
  onCompare,
  onRestore,
}: {
  /** Oldest first, as GET /documents/versions answers. */
  versions: CanvasVersion[];
  currentN: number;
  changedSince: boolean;
  viewingId: string | null;
  busy: boolean;
  onShow: (index: number) => void;
  /** The version's index, or "now" for the file changed after the newest. */
  onCompare: (index: number | "now") => void;
  onRestore: (v: CanvasVersion) => void;
}) {
  const quiet =
    "rounded-md px-1.5 py-0.5 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-40";
  const rows = versions.map((v, i) => ({ v, i })).reverse();
  return (
    <div
      className="max-h-60 shrink-0 overflow-y-auto rounded-xl border border-white/[0.06] bg-ink-850/60 px-2 py-1.5"
      data-testid="canvas-version-list"
      role="list"
      aria-label={VERSIONS_LABEL}
    >
      {changedSince && versions.length > 0 && (
        <div role="listitem" className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-white/[0.04] px-1 py-1.5 text-[12px]">
          <span className="text-zinc-200">{FILE_NOW}</span>
          <span className="text-zinc-500">changed after version {versions[versions.length - 1].n}</span>
          <span className="ml-auto flex items-center gap-1">
            <button type="button" className={quiet} onClick={() => onCompare("now")} disabled={busy}>
              {COMPARE_LABEL}
            </button>
          </span>
        </div>
      )}
      {rows.map(({ v, i }) => {
        const isNow = v.n === currentN;
        const when = whenWords(v.created_at);
        return (
          <div
            key={v.id}
            role="listitem"
            data-version={v.n}
            className={`flex flex-wrap items-center gap-x-2 gap-y-1 px-1 py-1.5 text-[12px] ${
              viewingId === v.id ? "rounded-md bg-white/[0.04]" : ""
            }`}
          >
            <button
              type="button"
              className="text-left text-zinc-200 hover:underline"
              onClick={() => onShow(i)}
              title={isNow ? undefined : "Show this version"}
            >
              Version {v.n}
            </button>
            <span className="text-zinc-500">{v.made_by === "jarvis" ? "made by Jarvis" : "yours"}</span>
            {when && <span className="text-zinc-500">{when}</span>}
            {isNow && <span className="text-zinc-400">(the file now)</span>}
            {v.words && <span className="basis-full break-words pl-0.5 text-[11px] text-zinc-500">{v.words}</span>}
            <span className="ml-auto flex items-center gap-1">
              {i > 0 && (
                <button type="button" className={quiet} onClick={() => onCompare(i)} disabled={busy}>
                  {COMPARE_LABEL}
                </button>
              )}
              {!isNow && (
                <button type="button" className={quiet} onClick={() => onRestore(v)} disabled={busy}>
                  Restore this version
                </button>
              )}
            </span>
          </div>
        );
      })}
    </div>
  );
}

/** 34-b review: a version too long to read whole is compared in its first
 *  `n` lines, and Compare says so (never "No words changed" over the rest). */
export function cutWords(n: number): string {
  return `This document is long, so only its first ${n.toLocaleString("en-US")} lines were compared; the rest was not read.`;
}
export const SAME_IN_PART = "In those lines the words are the same: what changed may be in the rest.";
export const NO_WORDS_CHANGED = "No words changed. Only the look or the settings may differ.";
/** 34-b review (round 4): the same words, but something Compare does not read
 *  (beyond the look and the settings) differs: never "No words changed". */
export const OTHER_CHANGED =
  "The words Compare reads are the same, but something else in the file changed that Compare does not read, such as a picture, a link or embedded content.";

export function VersionCompare({
  title,
  lines,
  cut = 0,
  otherChanged = true,
  onBack,
}: {
  title: string;
  lines: DiffLine[];
  /** How many lines were read of a version too long to read whole; 0: all. */
  cut?: number;
  /** Something Compare does not read differs (the daemon's `unread` marks);
   *  "No words changed" is said only when this is false. */
  otherChanged?: boolean;
  onBack: () => void;
}) {
  const added = lines.filter((l) => l.kind === "added").length;
  const removed = lines.filter((l) => l.kind === "removed").length;
  const rows = compactDiff(lines);
  return (
    <div
      className="flex min-h-0 flex-1 flex-col gap-2 rounded-xl border border-white/[0.06] bg-ink-850/60 p-3"
      data-testid="canvas-compare"
    >
      <div className="flex shrink-0 flex-wrap items-center gap-2 text-[12px]">
        <span className="text-zinc-200">{title}</span>
        <span className="text-tone-success">+{added}</span>
        <span className="text-tone-danger">−{removed}</span>
        <button
          type="button"
          onClick={onBack}
          className="ml-auto rounded-md px-2 py-1 text-[12px] text-accent-soft hover:bg-white/[0.06]"
        >
          Back to the canvas
        </button>
      </div>
      {cut > 0 && (
        <p className="shrink-0 text-[12px] text-zinc-400" data-testid="canvas-compare-cut">
          {cutWords(cut)}
        </p>
      )}
      {added + removed === 0 ? (
        <p className="text-[12px] text-zinc-400" data-testid="canvas-compare-same">
          {cut > 0 ? SAME_IN_PART : otherChanged ? OTHER_CHANGED : NO_WORDS_CHANGED}
        </p>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto font-mono text-[12px] leading-relaxed">
          {rows.map((r, k) =>
            r.kind === "gap" ? (
              <div key={k} className="px-2 py-0.5 text-zinc-500">
                {r.count} {r.count === 1 ? "line" : "lines"} the same
              </div>
            ) : (
              <div
                key={k}
                data-kind={r.kind}
                className={`flex gap-2 whitespace-pre-wrap break-words px-2 ${
                  r.kind === "added" ? "bg-tone-success/10" : r.kind === "removed" ? "bg-tone-danger/10" : ""
                }`}
              >
                <span aria-hidden="true" className={`w-3 shrink-0 ${r.kind === "added" ? "text-tone-success" : r.kind === "removed" ? "text-tone-danger" : "text-zinc-600"}`}>
                  {r.kind === "added" ? "+" : r.kind === "removed" ? "−" : " "}
                </span>
                <span className="sr-only">{r.kind === "added" ? "Added: " : r.kind === "removed" ? "Taken out: " : ""}</span>
                <span className="min-w-0 text-zinc-200">{r.text || " "}</span>
              </div>
            ),
          )}
        </div>
      )}
    </div>
  );
}
