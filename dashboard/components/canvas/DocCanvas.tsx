"use client";

/**
 * THE CANVAS (next leaps 34-a): a Word document or a markdown file beside the
 * chat, as a page the user can select in. Highlight a table (or press it) and
 * say "split this by quarter": only that part changes, and the "Version 3 of
 * 3" line can go back.
 *
 * - Drawn from GET /documents/blocks as React elements: JSON in, never HTML,
 *   so nothing in a document ever runs and selection works on the page itself
 *   (the read-only preview's frame cannot be selected by the page).
 * - What the user selects goes to lib/canvasSelection, which the chat page
 *   reads when a message is sent. A locked part (tracked changes, a picture, a
 *   link…) is drawn dimmed with why, and is never part of a selection.
 * - Versions: GET /documents/versions. The arrows show an earlier version
 *   (read only); its one main button is "Restore this version", which writes
 *   it back as a new version (so a restore can be restored from too).
 * - Light on the PC: nothing runs on a timer. It reads the file when it opens,
 *   when Iron Jarvis says this file has a new version, and after an Undo made
 *   anywhere ("undo that" in the chat, the Timeline): an Undo names no file,
 *   so the canvas reads its own file and redraws only if it changed.
 * - A picture in a markdown file waits for a press before it loads from the
 *   web (components/Markdown's gate), like a picture in a reply.
 * - At 390 px the chat's file panel is the whole width over the chat, and so
 *   is the canvas in it; a wide table scrolls inside its own box.
 * - Idea 30-c: in a document Iron Jarvis wrote, the figures it wrote that it
 *   read are presses (the links come with the blocks, kept beside the file,
 *   never in it); a press shows where the figure came from and selects
 *   nothing.
 */

import { useCallback, useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, FileText, Loader2, Lock, X } from "lucide-react";
import { MarkdownMedia, mediaUrlTransform } from "@/components/Markdown";
import { DocLinkedMarkdown, DocLinkedText } from "@/components/DocLinkedText";
import { allowedIds, linksInBlock, linksInCell, type DocLink } from "@/lib/docLinks";
import { get, post } from "@/lib/api";
import { useEvents } from "@/lib/useEvents";
import {
  blocksBetween,
  clearCanvasSelection,
  samePath,
  selectionWords,
  setCanvasSelection,
  type CanvasBlock,
} from "@/lib/canvasSelection";
import { ErrorNote, LoaderInline } from "@/components/ui";
import { DocPreview } from "@/components/chat/DocPreview";

export type CanvasTree = {
  kind: "docx" | "md";
  path: string;
  name: string;
  sha256: string;
  blocks: CanvasBlock[];
  truncated: boolean;
  version?: number;
  /** Idea 30-c: the figures Iron Jarvis wrote that it read, each with its block. */
  links?: DocLink[];
};

export type CanvasVersion = {
  id: string;
  n: number;
  made_by: "jarvis" | "you";
  words: string;
  created_at: string;
};

export type CanvasListing = {
  versions: CanvasVersion[];
  current_sha256: string;
  current_n: number;
};

export const CANVAS_HINT = "Ask in the chat to change only this part.";
export const RESTORE_LABEL = "Restore this version";

function errorWords(e: unknown): string {
  return e instanceof Error && e.message ? e.message : "That file could not be read.";
}

/** "Version 3 of 3" for the position `i` (from 0) of `total`. */
export function versionLine(i: number, total: number): string {
  return `Version ${i + 1} of ${total}`;
}

/** The line when the file changed after its newest version. */
export function changedAfterWords(n: number): string {
  return `Changed after version ${n}`;
}

/** Who made a version, in words. */
export function madeByWords(v: CanvasVersion): string {
  return v.made_by === "jarvis" ? "made by Jarvis" : "yours";
}

function Runs({ block, links }: { block: CanvasBlock; links: DocLink[] }) {
  const runs = block.runs ?? [{ t: block.text ?? "" }];
  return (
    <>
      {runs.map((r, i) => (
        <span
          key={i}
          className={[r.b ? "font-semibold" : "", r.i ? "italic" : "", r.u ? "underline" : ""].join(" ").trim() || undefined}
        >
          <DocLinkedText text={r.t} links={links} />
        </span>
      ))}
    </>
  );
}

const MD_CANVAS = { img: MarkdownMedia };

function BlockBody({
  block,
  md,
  links,
  allowed,
}: {
  block: CanvasBlock;
  md: boolean;
  links: DocLink[];
  allowed: Set<string>;
}) {
  if (md) {
    return (
      <div className="ij-canvas-md text-[13px] leading-relaxed">
        {/* No raw HTML: react-markdown draws markdown as elements and leaves
            any HTML in the file as text. A picture from the web waits for a
            press (MarkdownMedia), so opening a file sends nothing off the PC.
            30-c: a figure link is a press only when Iron Jarvis gave its ids
            for this file (`linked`); one the file holds is drawn as words. */}
        <DocLinkedMarkdown
          text={block.linked ?? block.text ?? ""}
          allowed={allowed}
          components={MD_CANVAS}
          urlTransform={mediaUrlTransform}
        />
      </div>
    );
  }
  if (block.type === "table") {
    const rows = block.rows ?? [];
    return (
      <div className="max-w-full overflow-x-auto">
        <table className="border-collapse text-[12px]">
          <tbody>
            {rows.map((row, r) => (
              <tr key={r}>
                {row.map((cell, c) => (
                  <td
                    key={c}
                    className={`border border-zinc-300 px-2 py-1 align-top whitespace-pre-wrap ${r === 0 ? "font-semibold" : ""}`}
                  >
                    <DocLinkedText text={cell} links={linksInCell(links, r + 1, c + 1)} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {block.cut && <p className="mt-1 text-[11px] text-zinc-500">Only the first rows and columns are shown.</p>}
      </div>
    );
  }
  if (block.type === "paragraph") {
    const level = block.level ?? 0;
    const size = level === 1 ? "text-[19px] font-semibold" : level === 2 ? "text-[16px] font-semibold" : level ? "text-[14px] font-semibold" : "text-[13px]";
    return (
      <p className={`${size} whitespace-pre-wrap leading-relaxed ${block.list ? "pl-4" : ""}`}>
        {block.list && <span aria-hidden="true" className="-ml-3 mr-1.5">•</span>}
        <Runs block={block} links={links} />
        {!block.text && <span aria-hidden="true">&nbsp;</span>}
      </p>
    );
  }
  return <p className="text-[13px] text-zinc-500 whitespace-pre-wrap">{block.text || " "}</p>;
}

/** The block id of the element holding `node`, inside `root`. */
function blockOf(node: Node | null, root: HTMLElement): HTMLElement | null {
  let el: Node | null = node;
  while (el && el !== root) {
    if (el instanceof HTMLElement && el.dataset.block) return el;
    el = el.parentNode;
  }
  return null;
}

export function DocCanvas({ path, onClose }: { path: string; onClose: () => void }) {
  const [tree, setTree] = useState<CanvasTree | null>(null);
  const [listing, setListing] = useState<CanvasListing | null>(null);
  const [error, setError] = useState("");
  const [viewing, setViewing] = useState<CanvasVersion | null>(null);
  const [viewTree, setViewTree] = useState<CanvasTree | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [highlighted, setHighlighted] = useState("");
  const [lockedNote, setLockedNote] = useState("");
  const [restoring, setRestoring] = useState(false);
  const [opening, setOpening] = useState(false);
  const [pageView, setPageView] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const name = path.split(/[\\/]/).filter(Boolean).pop() ?? path;

  const load = useCallback(async () => {
    setError("");
    try {
      const q = encodeURIComponent(path);
      const [t, l] = await Promise.all([
        get<CanvasTree>(`/documents/blocks?path=${q}`),
        get<CanvasListing>(`/documents/versions?path=${q}`).catch(() => null),
      ]);
      setTree(t);
      setListing(l);
      setViewing(null);
      setViewTree(null);
      setSelected([]);
      setHighlighted("");
      setLockedNote("");
    } catch (e) {
      setError(errorWords(e));
    }
  }, [path]);

  useEffect(() => {
    void load();
  }, [load]);

  // An Undo names no file: read this file and redraw only if it is not what
  // the canvas shows (so an Undo elsewhere keeps the selection here).
  const shaRef = useRef("");
  shaRef.current = tree?.sha256 ?? "";
  const reloadIfChanged = useCallback(async () => {
    try {
      const t = await get<CanvasTree>(`/documents/blocks?path=${encodeURIComponent(path)}`);
      if (t.sha256 !== shaRef.current) await load();
    } catch {
      /* the next open reads it again */
    }
  }, [path, load]);

  // A change Iron Jarvis made to THIS file (or a restore) says so with one
  // event; the canvas reads the file again. An Undo made anywhere says
  // action.reverted. Nothing else wakes it.
  const { events } = useEvents(5, { types: ["document.version", "action.reverted"] });
  const newest = events[0];
  const seenRef = useRef<string | null>(null);
  useEffect(() => {
    if (!newest || newest.id === seenRef.current) return;
    seenRef.current = newest.id;
    if (newest.type === "action.reverted") void reloadIfChanged();
    else if (samePath(String(newest.payload?.path ?? ""), path)) void load();
  }, [newest, path, load, reloadIfChanged]);

  // What the chat sends: only while the current file is shown.
  useEffect(() => {
    setCanvasSelection(
      tree && !viewing && selected.length
        ? { path, block_ids: selected, text: highlighted, sha256: tree.sha256 }
        : null,
    );
  }, [tree, viewing, selected, highlighted, path]);
  useEffect(() => () => clearCanvasSelection(path), [path]);

  const shown = viewing ? viewTree : tree;
  const blocks = shown?.blocks ?? [];
  const md = shown?.kind === "md";
  const allowed = allowedIds(shown?.links);

  function choose(ids: string[], text: string) {
    const byId = new Map(blocks.map((b) => [b.id, b]));
    const locked = ids.map((i) => byId.get(i)).filter((b): b is CanvasBlock => !!b?.locked);
    setLockedNote(locked.length ? `This part can't be changed here: ${locked[0].locked}` : "");
    setSelected(ids.filter((i) => !byId.get(i)?.locked));
    setHighlighted(text);
  }

  /** A highlighted range selects every block it touches. */
  function readSelection() {
    const root = bodyRef.current;
    const sel = typeof window !== "undefined" ? window.getSelection() : null;
    if (!root || !sel || sel.isCollapsed || !sel.rangeCount) return false;
    const a = blockOf(sel.anchorNode, root);
    const b = blockOf(sel.focusNode, root);
    if (!a || !b) return false;
    const order = blocks.map((x) => x.id);
    choose(blocksBetween(order, a.dataset.block!, b.dataset.block!), sel.toString());
    return true;
  }

  /** A press on a block selects it; Ctrl or Shift adds it to the selection. */
  function pressBlock(e: ReactMouseEvent<HTMLElement>, id: string) {
    if (viewing) return;
    if (readSelection()) return;
    const add = e.ctrlKey || e.metaKey || e.shiftKey;
    const next = add ? (selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id]) : [id];
    const order = blocks.map((x) => x.id);
    choose(order.filter((x) => next.includes(x)), "");
  }

  async function showVersion(i: number) {
    const versions = listing?.versions ?? [];
    const v = versions[i];
    setSelected([]);
    setLockedNote("");
    if (!v || (listing && v.n === listing.current_n)) {
      // Past the newest (the file changed since it), or the one the file
      // holds now: the file itself.
      setViewing(null);
      setViewTree(null);
      return;
    }
    try {
      setViewTree(await get<CanvasTree>(`/documents/versions/${encodeURIComponent(v.id)}/blocks`));
      setViewing(v);
    } catch (e) {
      setError(errorWords(e));
    }
  }

  async function restore() {
    if (!viewing) return;
    setRestoring(true);
    try {
      await post(`/documents/versions/${encodeURIComponent(viewing.id)}/restore`, {});
      await load();
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setRestoring(false);
    }
  }

  async function openNative() {
    setOpening(true);
    try {
      await post("/documents/open", { path });
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setOpening(false);
    }
  }

  if (pageView) {
    return (
      <div className="flex h-full min-h-0 flex-col gap-2" data-testid="canvas-page-view">
        <button
          type="button"
          onClick={() => setPageView(false)}
          className="self-start rounded-md px-2 py-1 text-[12px] text-accent-soft hover:bg-white/[0.06]"
        >
          Back to the canvas
        </button>
        <div className="min-h-0 flex-1">
          <DocPreview path={path} onClose={onClose} />
        </div>
      </div>
    );
  }

  const versions = listing?.versions ?? [];
  const currentIdx = listing ? versions.findIndex((v) => v.n === listing.current_n) : -1;
  // The file changed after its newest version (in Word, by an Undo): it
  // stands one past the list, and the arrow back reaches every version.
  const changedSince = versions.length > 0 && currentIdx < 0;
  const pos = viewing ? versions.findIndex((v) => v.id === viewing.id) : changedSince ? versions.length : currentIdx;
  const lastPos = changedSince ? versions.length : versions.length - 1;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2" data-testid="doc-canvas">
      <div className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-ink-850/60 px-3 py-2">
        <FileText size={13} className="shrink-0 text-accent-soft/80" aria-hidden="true" />
        <span className="min-w-[9rem] flex-1 truncate text-[12px] text-zinc-200" title={path}>
          {name}
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          {/\.docx$/i.test(path) && (
            <button
              type="button"
              onClick={() => void openNative()}
              disabled={opening}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
            >
              {opening ? <Loader2 size={12} className="animate-spin" /> : <ExternalLink size={12} />}
              Open in Word
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              // Page view shows no selection, so none goes with the next message.
              choose([], "");
              setPageView(true);
            }}
            className="rounded-md px-2 py-1 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            Page view
          </button>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            title="Close"
            className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      {versions.length > 0 && pos >= 0 && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 px-1 text-[12px] text-zinc-400" data-testid="canvas-versions">
          <button
            type="button"
            aria-label="Earlier version"
            title="Earlier version"
            disabled={pos <= 0}
            onClick={() => void showVersion(pos - 1)}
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
            onClick={() => void showVersion(pos + 1)}
            className="grid h-6 w-6 place-items-center rounded-md hover:bg-white/[0.06] disabled:opacity-30"
          >
            <ChevronRight size={14} />
          </button>
          {viewing && (
            <button
              type="button"
              onClick={() => void restore()}
              disabled={restoring}
              className="ml-auto inline-flex items-center gap-1 rounded-md bg-accent px-2.5 py-1 text-[12px] font-medium text-ink-950 disabled:opacity-50"
            >
              {restoring && <Loader2 size={12} className="animate-spin" />}
              {RESTORE_LABEL}
            </button>
          )}
        </div>
      )}

      {error && <ErrorNote>{error}</ErrorNote>}

      <div className="min-h-0 flex-1 overflow-y-auto rounded-xl bg-white text-[#141414]">
        {!shown && !error ? (
          <div className="p-4 text-zinc-500">
            <LoaderInline />
          </div>
        ) : (
          <div
            ref={bodyRef}
            className="mx-auto max-w-[816px] space-y-1 px-4 py-5 sm:px-10"
            onMouseUp={() => {
              if (!viewing) readSelection();
            }}
            onKeyUp={() => {
              if (!viewing) readSelection();
            }}
          >
            {blocks.map((b) => {
              const on = selected.includes(b.id);
              return (
                <div
                  key={b.id}
                  data-block={b.id}
                  data-locked={b.locked ? "1" : undefined}
                  data-selected={on ? "1" : undefined}
                  onClick={(e) => pressBlock(e, b.id)}
                  title={b.locked ? `This part can't be changed here: ${b.locked}` : undefined}
                  className={[
                    "relative rounded-md px-1.5 py-0.5 transition-colors",
                    viewing ? "" : "cursor-text",
                    on ? "bg-sky-100 ring-2 ring-sky-400" : b.locked ? "opacity-60" : viewing ? "" : "hover:bg-zinc-100",
                  ].join(" ")}
                >
                  {b.locked && (
                    <span className="absolute -left-4 top-1 text-zinc-400" aria-hidden="true">
                      <Lock size={11} />
                    </span>
                  )}
                  <BlockBody block={b} md={md} links={linksInBlock(shown?.links, b.id)} allowed={allowed} />
                  {b.locked && <span className="sr-only">This part can&apos;t be changed here: {b.locked}</span>}
                </div>
              );
            })}
            {shown?.truncated && (
              <p className="pt-3 text-[12px] text-zinc-500">Only the first part of this document is shown.</p>
            )}
          </div>
        )}
      </div>

      {(selected.length > 0 || lockedNote) && !viewing && (
        <div
          className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border border-sky-400/30 bg-sky-400/[0.07] px-3 py-2 text-[12px] text-zinc-200"
          data-testid="canvas-selection"
          role="status"
        >
          {selected.length > 0 && (
            <span>
              Selected: {selectionWords(selected, blocks)}. {CANVAS_HINT}
            </span>
          )}
          {lockedNote && <span className="text-tone-warn">{lockedNote}</span>}
          <button
            type="button"
            onClick={() => choose([], "")}
            className="ml-auto rounded-md px-2 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            Clear
          </button>
        </div>
      )}
    </div>
  );
}
