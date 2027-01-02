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
 *
 * 34-b, type into it yourself:
 * - A double-click on a paragraph, a table cell or (in a markdown file) a
 *   block puts the caret there; type, and leaving it (or Enter; Shift+Enter
 *   is a new line, Escape puts it back) saves it through POST
 *   /documents/blocks/edit with the sha256 the canvas showed when the typing
 *   began, so a file changed meanwhile is refused and what was typed can be
 *   copied. The daemon keeps the look and keeps the change as a version
 *   "yours".
 * - The element being typed into has NO React children: its words are put in
 *   when it mounts, and it is a different element from the drawn block, so
 *   React never redraws over what the browser changed while typing.
 * - A Word document Word has open says "Open in Word: change it there" and
 *   takes no typing; an earlier version and a locked part take none either.
 *   Word may close it later: a double-click on a part asks the daemon again
 *   and types once Word has let it go, and coming back to the window asks
 *   again too, so the line goes when it is no longer true.
 * - Compare reads both sides whole from the daemon (GET /documents/lines and
 *   /documents/versions/{id}/lines), never from the block tree, which stops
 *   at 3000 parts and a table's first 400 rows.
 * - The version line's quiet "Versions" opens the list (CanvasVersions):
 *   who made each version, Compare and Restore this version.
 * - Idea 30-c: in a document Iron Jarvis wrote, the figures it wrote that it
 *   read are presses (the links come with the blocks, kept beside the file,
 *   never in it); a press shows where the figure came from and selects
 *   nothing.
 */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { ChevronLeft, ChevronRight, ExternalLink, FileText, Loader2, Lock, X } from "lucide-react";
import { MarkdownMedia, mediaUrlTransform } from "@/components/Markdown";
import { DocLinkedMarkdown, DocLinkedText } from "@/components/DocLinkedText";
import { allowedIds, linksInBlock, linksInCell, type DocLink } from "@/lib/docLinks";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { diffLines, type DiffLine } from "@/lib/diff";
import { useEvents } from "@/lib/useEvents";
import {
  blocksBetween,
  canType,
  clearCanvasSelection,
  isChartFile,
  isSheetFile,
  samePath,
  selectionWords,
  setCanvasSelection,
  type CanvasBlock,
} from "@/lib/canvasSelection";
import { ErrorNote, LoaderInline } from "@/components/ui";
import { DocPreview } from "@/components/chat/DocPreview";
import { VERSIONS_LABEL, VersionCompare, VersionList, compareTitle } from "./CanvasVersions";
import { ChartCanvas } from "./ChartCanvas";
import { ScreenCanvas, isMicroappPath } from "./ScreenCanvas";
import { SheetCanvas } from "./SheetCanvas";

export type CanvasTree = {
  kind: "docx" | "md";
  path: string;
  name: string;
  sha256: string;
  blocks: CanvasBlock[];
  truncated: boolean;
  version?: number;
  /** 34-b: Word has this document open (a .docx only). */
  open_in_word?: boolean;
  /** Idea 30-c: the figures Iron Jarvis wrote that it read, each with its block. */
  links?: DocLink[];
};

/** 34-b review: a file or a kept version line by line, read WHOLE by the
 *  daemon (GET /documents/lines, /documents/versions/{id}/lines: the reader
 *  the chat's compare uses too), never the capped block tree. `cut`: even
 *  that read stopped early (a very long document). `unread` (round 4): a mark
 *  of what the lines leave out besides the look, the settings and the
 *  properties; "No words changed" is said only over two equal marks. */
export type CanvasLines = { lines: string[]; cut: boolean; unread?: string };

/** 34-b: what is being typed into: a block, or one cell of a table (from 1),
 *  and where it was double-clicked (to put the caret there). */
export type Typing = { id: string; row?: number; column?: number; x?: number; y?: number };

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
/** 34-b: the words that say a part can be typed into. */
export const TYPE_HINT = "Double-click to type into it.";
export const TYPE_CELL_HINT = "Double-click a cell to type into it.";
export const OPEN_IN_WORD_LINE = "Open in Word: change it there.";
export const SAVING_WORDS = "Saving…";
export const COPY_TYPED = "Copy what you typed";
/** 34-b review: two taps on a phone, at most this far apart in time and place. */
export const DOUBLE_TAP_MS = 400;
export const DOUBLE_TAP_PX = 24;

/** 34-b: the text typed into `el`, read the way the daemon compares it: one
 *  kind of line end, and no line end the browser added after the last line
 *  when the part did not end with one (`before`). */
export function typedText(el: HTMLElement, before: string): string {
  const inner = (el as HTMLElement & { innerText?: unknown }).innerText;
  let t = (typeof inner === "string" ? inner : el.textContent ?? "").replace(/\r\n?/g, "\n");
  if (!before.endsWith("\n") && t.endsWith("\n")) t = t.slice(0, -1);
  return t;
}

/** 34-b: the words a part shows when typing into it starts. */
export function typingStartText(block: CanvasBlock, typing: Typing): string {
  if (typing.row && typing.column) return block.rows?.[typing.row - 1]?.[typing.column - 1] ?? "";
  return block.text ?? "";
}

const RUN_CLASS = (r: { b?: boolean; i?: boolean; u?: boolean }) =>
  [r.b ? "font-semibold" : "", r.i ? "italic" : "", r.u ? "underline" : ""].join(" ").trim();

/** Put the part's words into the element being typed into (it has no React
 *  children), a paragraph's runs with their look, and the caret where the
 *  double-click was (at the end when the browser cannot say). */
function fillForTyping(el: HTMLElement, block: CanvasBlock, typing: Typing, md: boolean) {
  if (!md && !typing.row && block.runs?.length) {
    el.replaceChildren(
      ...block.runs.map((r) => {
        const s = document.createElement("span");
        s.textContent = r.t;
        const cls = RUN_CLASS(r);
        if (cls) s.className = cls;
        return s;
      }),
    );
  } else {
    el.textContent = typingStartText(block, typing);
  }
  el.focus();
  const sel = typeof window !== "undefined" ? window.getSelection() : null;
  if (!sel) return;
  let range: Range | null = null;
  const doc = document as Document & { caretRangeFromPoint?: (x: number, y: number) => Range | null };
  if (typing.x !== undefined && typing.y !== undefined && typeof doc.caretRangeFromPoint === "function") {
    const at = doc.caretRangeFromPoint(typing.x, typing.y);
    if (at && el.contains(at.startContainer)) range = at;
  }
  if (!range) {
    range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
  }
  sel.removeAllRanges();
  sel.addRange(range);
}

/** How the element being typed into behaves (one set for every kind of part). */
type TypingProps = {
  typing: Typing;
  saving: boolean;
  mount: (el: HTMLElement | null) => void;
  onBlur: () => void;
  onKeyDown: (e: ReactKeyboardEvent<HTMLElement>) => void;
};

function typingAttrs(t: TypingProps) {
  return {
    ref: t.mount,
    contentEditable: (t.saving ? "false" : "plaintext-only") as "false" | "plaintext-only",
    suppressContentEditableWarning: true,
    "data-typing": "1",
    "aria-label": "Type here",
    onBlur: t.onBlur,
    onKeyDown: t.onKeyDown,
  };
}

export function errorWords(e: unknown): string {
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
  typing,
}: {
  block: CanvasBlock;
  md: boolean;
  links: DocLink[];
  allowed: Set<string>;
  typing?: TypingProps;
}) {
  const typingKey = typing ? `typing-${typing.typing.id}-${typing.typing.row ?? 0}-${typing.typing.column ?? 0}` : undefined;
  if (md && typing) {
    return (
      <div
        key={typingKey}
        {...typingAttrs(typing)}
        className="min-h-[1.5em] whitespace-pre-wrap rounded font-mono text-[13px] leading-relaxed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
      />
    );
  }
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
                {row.map((cell, c) => {
                  const cls = `border border-zinc-300 px-2 py-1 align-top whitespace-pre-wrap ${r === 0 ? "font-semibold" : ""}`;
                  if (typing && typing.typing.row === r + 1 && typing.typing.column === c + 1) {
                    return <td key={typingKey} {...typingAttrs(typing)} className={`${cls} min-w-[3rem] outline-none ring-2 ring-inset ring-sky-400`} />;
                  }
                  return (
                    <td key={c} data-row={r + 1} data-column={c + 1} className={cls}>
                      <DocLinkedText text={cell} links={linksInCell(links, r + 1, c + 1)} />
                    </td>
                  );
                })}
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
    if (typing) {
      return (
        <p
          key={typingKey}
          {...typingAttrs(typing)}
          className={`${size} min-h-[1.5em] whitespace-pre-wrap rounded leading-relaxed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 ${block.list ? "pl-4" : ""}`}
        />
      );
    }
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

/** The canvas beside the chat: a Word document or a markdown file as blocks
 *  (below), a workbook as cells (SheetCanvas, 34-c) or a saved chart
 *  (ChartCanvas, 34-c). The chat page opens this one for all of them. */
export function DocCanvas({
  path,
  onClose,
  onSendToChat,
  wide,
  onToggleWide,
}: {
  path: string;
  onClose: () => void;
  onSendToChat?: (text: string) => void;
  wide?: boolean;
  onToggleWide?: () => void;
}) {
  if (isMicroappPath(path)) {
    return (
      <ScreenCanvas
        path={path}
        onClose={onClose}
        onSendToChat={onSendToChat}
        wide={wide}
        onToggleWide={onToggleWide}
      />
    );
  }
  if (isSheetFile(path)) return <SheetCanvas path={path} onClose={onClose} />;
  if (isChartFile(path)) return <ChartCanvas path={path} onClose={onClose} />;
  return <BlockCanvas path={path} onClose={onClose} />;
}

function BlockCanvas({ path, onClose }: { path: string; onClose: () => void }) {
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
  // 34-b: typing into a part, the versions list and Compare.
  const [typing, setTyping] = useState<Typing | null>(null);
  const [saving, setSaving] = useState(false);
  const [typeError, setTypeError] = useState<{ words: string; text: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  // `cut`: how many lines were read of a version too long to read whole (0: all).
  // `other`: something Compare does not read differs (the two `unread` marks).
  const [compare, setCompare] = useState<{ title: string; lines: DiffLine[]; cut: number; other: boolean } | null>(
    null,
  );
  const [comparing, setComparing] = useState(false);
  const typingElRef = useRef<HTMLElement | null>(null);
  const typingRef = useRef<Typing | null>(null);
  typingRef.current = typing;
  // What the part held and which file the canvas showed when typing began.
  const startRef = useRef<{ before: string; sha: string } | null>(null);
  const savingRef = useRef(false);
  // A double-click on a document open in Word is asking the daemon again.
  const recheckingRef = useRef(false);
  const cancelRef = useRef(false);
  // A change to this file that arrived while typing: read once typing ends.
  const pendingReloadRef = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const mountedRef = useRef(true);
  const pathRef = useRef(path);
  pathRef.current = path;
  const pathGenRef = useRef(0);
  const prevPathRef = useRef(path);
  const loadSeqRef = useRef(0);
  const versionSeqRef = useRef(0);
  const compareSeqRef = useRef(0);
  const recheckSeqRef = useRef(0);
  const comparingRef = useRef(false);
  const restoringRef = useRef(false);
  const openingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      pathGenRef.current += 1;
      loadSeqRef.current += 1;
      versionSeqRef.current += 1;
      compareSeqRef.current += 1;
      recheckSeqRef.current += 1;
      recheckingRef.current = false;
    };
  }, []);
  useEffect(() => {
    if (prevPathRef.current === path) return;
    prevPathRef.current = path;
    pathGenRef.current += 1;
    recheckSeqRef.current += 1;
    recheckingRef.current = false;
    savingRef.current = false;
    restoringRef.current = false;
    pendingReloadRef.current = false;
    setTyping(null);
    setSaving(false);
    setRestoring(false);
    setTypeError(null);
    setCopied(false);
  }, [path]);
  const name = path.split(/[\\/]/).filter(Boolean).pop() ?? path;

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    versionSeqRef.current += 1;
    setError("");
    try {
      const q = encodeURIComponent(path);
      const [t, l] = await Promise.all([
        get<CanvasTree>(`/documents/blocks?path=${q}`),
        get<CanvasListing>(`/documents/versions?path=${q}`).catch(() => null),
      ]);
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setTree(t);
      setListing(l);
      setViewing(null);
      setViewTree(null);
      setSelected([]);
      setHighlighted("");
      setLockedNote("");
    } catch (e) {
      if (!mountedRef.current || seq !== loadSeqRef.current) return;
      setError(errorWords(e));
    }
  }, [path]);

  useEffect(() => {
    void load();
  }, [load]);

  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const hasTreeRef = useRef(false);
  hasTreeRef.current = tree !== null;
  const errorRef = useRef("");
  errorRef.current = error;
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!hasTreeRef.current && errorRef.current) void load();
  }, [epoch, load]);

  // An Undo names no file: read this file and redraw only if it is not what
  // the canvas shows (so an Undo elsewhere keeps the selection here).
  const shaRef = useRef("");
  shaRef.current = tree?.sha256 ?? "";
  const reloadIfChanged = useCallback(async () => {
    const mine = pathGenRef.current;
    try {
      const t = await get<CanvasTree>(`/documents/blocks?path=${encodeURIComponent(path)}`);
      if (!mountedRef.current || pathGenRef.current !== mine) return;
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
    const mine = newest.type === "document.version" && samePath(String(newest.payload?.path ?? ""), path);
    if (typingRef.current && (mine || newest.type === "action.reverted")) {
      // Never redraw under the caret: what is being typed stays, and the save
      // is checked against the file the typing began on.
      pendingReloadRef.current = true;
      return;
    }
    if (newest.type === "action.reverted") void reloadIfChanged();
    else if (mine) void load();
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
  const shownRef = useRef<CanvasTree | null>(null);
  shownRef.current = shown;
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
    if (viewing || typing) return;
    if (readSelection()) return;
    const add = e.ctrlKey || e.metaKey || e.shiftKey;
    const next = add ? (selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id]) : [id];
    const order = blocks.map((x) => x.id);
    choose(order.filter((x) => next.includes(x)), "");
  }

  async function showVersion(i: number) {
    const seq = ++versionSeqRef.current;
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
      const nextTree = await get<CanvasTree>(`/documents/versions/${encodeURIComponent(v.id)}/blocks`);
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      setViewTree(nextTree);
      setViewing(v);
    } catch (e) {
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      setError(errorWords(e));
    }
  }

  async function restore(v: CanvasVersion | null = viewing) {
    if (!v || restoringRef.current) return;
    const mine = pathGenRef.current;
    restoringRef.current = true;
    setRestoring(true);
    try {
      await post(`/documents/versions/${encodeURIComponent(v.id)}/restore`, {});
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      await load();
    } catch (e) {
      if (mountedRef.current && pathGenRef.current === mine) setError(errorWords(e));
    } finally {
      if (pathGenRef.current === mine) {
        restoringRef.current = false;
        if (mountedRef.current) setRestoring(false);
      }
    }
  }

  /** Whether a double-click on this block starts typing (34-b). */
  const typable = (b: CanvasBlock) =>
    !!tree && !viewing && !tree.open_in_word && !saving && canType(b, tree.kind);

  /** 34-b review: two taps on a phone type too, whether or not its browser
   *  sends a double-click for them (not every phone's browser does). The
   *  second tap must land on the same part, near the first, within
   *  DOUBLE_TAP_MS; a browser that also sends the double-click finds the
   *  typing already started and does nothing more. */
  const lastTapRef = useRef<{ id: string; at: number; x: number; y: number } | null>(null);
  function tapBlock(e: ReactPointerEvent<HTMLElement>, b: CanvasBlock) {
    if (e.pointerType !== "touch") return;
    const last = lastTapRef.current;
    const now = e.timeStamp;
    if (
      last && last.id === b.id && now - last.at <= DOUBLE_TAP_MS &&
      Math.abs(e.clientX - last.x) <= DOUBLE_TAP_PX && Math.abs(e.clientY - last.y) <= DOUBLE_TAP_PX
    ) {
      lastTapRef.current = null;
      startTyping(e, b);
      return;
    }
    lastTapRef.current = { id: b.id, at: now, x: e.clientX, y: e.clientY };
  }

  /** 34-b review: "Open in Word" was read when the canvas read the file, and
   *  Word may have closed the document since. Read the file again: the tree
   *  to type into when Word no longer has it, else null (a file changed
   *  meanwhile is read and drawn again, and the next double-click types). */
  const recheckWord = useCallback(async (): Promise<CanvasTree | null> => {
    const reqPath = path;
    const mineGen = pathGenRef.current;
    const mineSeq = ++recheckSeqRef.current;
    try {
      const t = await get<CanvasTree>(`/documents/blocks?path=${encodeURIComponent(reqPath)}`);
      if (
        !mountedRef.current ||
        pathGenRef.current !== mineGen ||
        pathRef.current !== reqPath ||
        recheckSeqRef.current !== mineSeq
      ) {
        return null;
      }
      if (t.sha256 !== shaRef.current) {
        await load();
        return null;
      }
      setTree(t);
      return t.open_in_word ? null : t;
    } catch {
      return null;
    }
  }, [path, load]);

  // Coming back to the window after closing the document in Word: the line
  // goes as soon as it is no longer true. Only while the line shows; no timer.
  const inWord = !!tree?.open_in_word;
  useEffect(() => {
    if (!inWord) return;
    const again = () => void recheckWord();
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [inWord, recheckWord]);

  /** Where a double-click lands: the part, and in a Word table the cell. */
  function typingAt(e: ReactMouseEvent<HTMLElement>, b: CanvasBlock, kind: "docx" | "md"): Typing | null {
    const at: Typing = { id: b.id, x: e.clientX, y: e.clientY };
    if (b.type !== "table" || kind !== "docx") return at;
    const td = (e.target as HTMLElement).closest?.("td[data-row]") as HTMLElement | null;
    return td ? { ...at, row: Number(td.dataset.row), column: Number(td.dataset.column) } : null;
  }

  /** A double-click puts the caret in the part (a table: in the cell). */
  function startTyping(e: ReactMouseEvent<HTMLElement>, b: CanvasBlock) {
    if (!tree || typing) return;
    if (tree.open_in_word && !viewing && !saving && canType(b, tree.kind)) {
      // Word had it when the canvas read it: ask again, and type if Word has
      // let it go (the daemon checks once more when it saves).
      const at = typingAt(e, b, tree.kind);
      if (!at || recheckingRef.current) return;
      e.preventDefault();
      const mineGen = pathGenRef.current;
      recheckingRef.current = true;
      void recheckWord()
        .then((t) => {
          if (
            t &&
            mountedRef.current &&
            pathGenRef.current === mineGen &&
            !typingRef.current &&
            !savingRef.current
          ) {
            beginTyping(t, b, at);
          }
        })
        .finally(() => {
          if (pathGenRef.current === mineGen) recheckingRef.current = false;
        });
      return;
    }
    if (!typable(b)) return;
    const at = typingAt(e, b, tree.kind);
    if (!at) return;
    e.preventDefault();
    beginTyping(tree, b, at);
  }

  function beginTyping(t: CanvasTree, b: CanvasBlock, at: Typing) {
    const part = t.blocks.find((x) => x.id === b.id) ?? b;
    startRef.current = { before: typingStartText(part, at), sha: t.sha256 };
    cancelRef.current = false;
    setTypeError(null);
    setCopied(false);
    choose([b.id], "");
    setTyping(at);
  }

  // The element being typed into has no React children: fill it once, when it
  // appears (a new `typing` each time), and never again while it is open.
  useEffect(() => {
    const el = typingElRef.current;
    if (!typing || !el || !shownRef.current) return;
    const b = shownRef.current.blocks.find((x) => x.id === typing.id);
    if (b) fillForTyping(el, b, typing, shownRef.current.kind === "md");
  }, [typing]);

  const mountTyping = useCallback((el: HTMLElement | null) => {
    typingElRef.current = el;
  }, []);

  function stopTyping() {
    setTyping(null);
    if (pendingReloadRef.current) {
      pendingReloadRef.current = false;
      void load();
    }
  }

  async function saveTyping() {
    const t = typingRef.current;
    const el = typingElRef.current;
    const start = startRef.current;
    if (!t || !el || !start || savingRef.current) return;
    if (cancelRef.current) {
      cancelRef.current = false;
      stopTyping();
      return;
    }
    const text = typedText(el, start.before);
    if (text === start.before) {
      stopTyping();
      return;
    }
    const mine = pathGenRef.current;
    const savePath = path;
    savingRef.current = true;
    setSaving(true);
    try {
      await post("/documents/blocks/edit", {
        path: savePath,
        block: t.id,
        text,
        base_sha256: start.sha,
        ...(t.row ? { row: t.row, column: t.column } : {}),
      });
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      pendingReloadRef.current = false;
      setTyping(null);
      await load();
    } catch (e) {
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      // Nothing was saved: say why, keep what was typed to copy, and show the
      // file as it is now when it changed under the typing.
      setTypeError({ words: errorWords(e), text });
      setTyping(null);
      if ((e instanceof ApiError && e.status === 409) || pendingReloadRef.current) {
        pendingReloadRef.current = false;
        await load();
      }
    } finally {
      if (pathGenRef.current === mine) {
        savingRef.current = false;
        if (mountedRef.current) setSaving(false);
      }
    }
  }

  function typingKeys(e: ReactKeyboardEvent<HTMLElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      // Put it back: nothing is saved.
      e.preventDefault();
      cancelRef.current = true;
      e.currentTarget.blur();
      if (cancelRef.current) {
        cancelRef.current = false;
        stopTyping();
      }
    } else if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      e.currentTarget.blur();
      void saveTyping();
    }
  }

  async function copyTyped() {
    if (!typeError) return;
    try {
      await navigator.clipboard.writeText(typeError.text);
      setCopied(true);
    } catch {
      /* the words stay on screen in the error note's place until dismissed */
    }
  }

  /** Compare a version with the one before it, or the file now with the newest.
   *  34-b review: both sides are read whole by the daemon, never from the
   *  block tree, which stops at 3000 parts and a table's first 400 rows. */
  async function compareAt(i: number | "now") {
    if (comparingRef.current) return;
    const vs = listing?.versions ?? [];
    const read = (v: CanvasVersion) => get<CanvasLines>(`/documents/versions/${encodeURIComponent(v.id)}/lines`);
    const showDiff = (title: string, a: CanvasLines, b: CanvasLines) => {
      const cutAt = [a, b].filter((x) => x.cut).map((x) => x.lines.length);
      // 34-b review (round 4): a mark that is missing is never taken as equal.
      const other = !(a.unread && b.unread && a.unread === b.unread);
      setCompare({ title, lines: diffLines(a.lines, b.lines), cut: cutAt.length ? Math.min(...cutAt) : 0, other });
    };
    const seq = ++compareSeqRef.current;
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
        if (!mountedRef.current || seq !== compareSeqRef.current) return;
        showDiff(compareTitle("now", last.n), before, now);
      } else {
        const v = vs[i];
        const prev = vs[i - 1];
        if (!v || !prev) return;
        const [a, b] = await Promise.all([read(prev), read(v)]);
        if (!mountedRef.current || seq !== compareSeqRef.current) return;
        showDiff(compareTitle(v.n, prev.n), a, b);
      }
    } catch (e) {
      if (mountedRef.current && seq === compareSeqRef.current) setError(errorWords(e));
    } finally {
      if (seq === compareSeqRef.current) {
        comparingRef.current = false;
        if (mountedRef.current) setComparing(false);
      }
    }
  }

  async function openNative() {
    if (openingRef.current) return;
    openingRef.current = true;
    setOpening(true);
    try {
      await post("/documents/open", { path });
    } catch (e) {
      if (mountedRef.current) setError(errorWords(e));
    } finally {
      openingRef.current = false;
      if (mountedRef.current) setOpening(false);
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
  // The file changed after its newest version, outside the canvas (in Word,
  // by an Undo, by a change from the chat to the whole file): it stands one
  // past the list, and the arrow back reaches every version.
  const changedSince = versions.length > 0 && currentIdx < 0;
  const pos = viewing ? versions.findIndex((v) => v.id === viewing.id) : changedSince ? versions.length : currentIdx;
  const lastPos = changedSince ? versions.length : versions.length - 1;
  // One part selected that can take typing: say how, once, in the hint.
  const onlyOne = selected.length === 1 && !typing ? blocks.find((b) => b.id === selected[0]) : undefined;
  const typeHint =
    onlyOne && typable(onlyOne) ? (onlyOne.type === "table" && !md ? TYPE_CELL_HINT : TYPE_HINT) : "";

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

      {listOpen && versions.length > 0 && (
        <VersionList
          versions={versions}
          currentN={listing?.current_n ?? 0}
          changedSince={changedSince}
          viewingId={viewing?.id ?? null}
          busy={restoring || comparing || saving}
          onShow={(i) => void showVersion(i)}
          onCompare={(i) => void compareAt(i)}
          onRestore={(v) => void restore(v)}
        />
      )}

      {tree?.open_in_word && !viewing && (
        <p className="shrink-0 px-1 text-[12px] text-zinc-400" data-testid="canvas-open-in-word">
          {OPEN_IN_WORD_LINE}
        </p>
      )}

      {error && (
        <ErrorNote>
          {!tree ? (
            <span className="flex flex-wrap items-center gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void load()}
                className="underline underline-offset-2 hover:text-zinc-100"
              >
                Try again
              </button>
            </span>
          ) : (
            error
          )}
        </ErrorNote>
      )}

      {typeError && (
        <div className="flex shrink-0 flex-col gap-1" data-testid="canvas-type-error">
          <ErrorNote>{typeError.words}</ErrorNote>
          <div className="flex flex-wrap items-center gap-1 px-1">
            <button
              type="button"
              onClick={() => void copyTyped()}
              className="rounded-md px-2 py-0.5 text-[12px] text-accent-soft hover:bg-white/[0.06]"
            >
              {copied ? "Copied" : COPY_TYPED}
            </button>
            <button
              type="button"
              onClick={() => setTypeError(null)}
              className="rounded-md px-2 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
            >
              Clear
            </button>
          </div>
        </div>
      )}

      {saving && (
        <p className="shrink-0 px-1 text-[12px] text-zinc-400" role="status">
          {SAVING_WORDS}
        </p>
      )}

      {compare ? (
        <VersionCompare
          title={compare.title}
          lines={compare.lines}
          cut={compare.cut}
          otherChanged={compare.other}
          onBack={() => setCompare(null)}
        />
      ) : (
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
              if (!viewing && !typing) readSelection();
            }}
            onKeyUp={() => {
              if (!viewing && !typing) readSelection();
            }}
          >
            {blocks.map((b) => {
              const on = selected.includes(b.id);
              const here = typing?.id === b.id;
              return (
                <div
                  key={b.id}
                  data-block={b.id}
                  data-locked={b.locked ? "1" : undefined}
                  data-selected={on ? "1" : undefined}
                  onClick={(e) => pressBlock(e, b.id)}
                  onDoubleClick={(e) => startTyping(e, b)}
                  onPointerUp={(e) => tapBlock(e, b)}
                  title={b.locked ? `This part can't be changed here: ${b.locked}` : undefined}
                  className={[
                    // touch-manipulation: on a phone two taps type (tapBlock) instead of zooming.
                    "relative touch-manipulation rounded-md px-1.5 py-0.5 transition-colors",
                    viewing ? "" : "cursor-text",
                    on ? "bg-sky-100 ring-2 ring-sky-400" : b.locked ? "opacity-60" : viewing ? "" : "hover:bg-zinc-100",
                  ].join(" ")}
                >
                  {b.locked && (
                    <span className="absolute -left-4 top-1 text-zinc-400" aria-hidden="true">
                      <Lock size={11} />
                    </span>
                  )}
                  <BlockBody
                    block={b}
                    md={md}
                    links={linksInBlock(shown?.links, b.id)}
                    allowed={allowed}
                    typing={
                      here && typing
                        ? { typing, saving, mount: mountTyping, onBlur: () => void saveTyping(), onKeyDown: typingKeys }
                        : undefined
                    }
                  />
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
      )}

      {(selected.length > 0 || lockedNote) && !viewing && !compare && (
        <div
          className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border border-sky-400/30 bg-sky-400/[0.07] px-3 py-2 text-[12px] text-zinc-200"
          data-testid="canvas-selection"
          role="status"
        >
          {selected.length > 0 && (
            <span>
              Selected: {selectionWords(selected, blocks)}. {CANVAS_HINT}
              {typeHint ? ` ${typeHint}` : ""}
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
