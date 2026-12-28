"use client";

/**
 * The IJ harness view's LEFT PANE (v1.369.0, plan Phase 6).
 *
 *  - New session (v1.418.0, fix plan C2.6): opens the START COMPOSER
 *    (components/harness/HarnessStartComposer) with the caret in its box —
 *    the folder, branch, model, posture and Local only are chips under it,
 *    and NOTHING is made on the daemon until Send (one create, then the
 *    words). A folder heading's "+" opens it with that folder chosen.
 *    (v1.412.0 made an empty session at once and moved it when a folder was
 *    chosen: a second create and a delete before the first reply.)
 *    A session with no folder keeps its files in a folder of its own under
 *    the chat files folder, made with its first message (v1.379.0). All of
 *    them share one plain "No folder" group.
 *  - Sessions grouped by folder (GET /build/sessions, newest first). A group
 *    is named by its DISPLAY name; renaming it changes the display name only
 *    (a folder that is a Jarvis project's root shows and renames the
 *    PROJECT's name — the daemon's one store). Each group's "+" starts a new
 *    session in that folder.
 *  - Other tools (v1.530.0): Claude Code and Codex sessions on this PC,
 *    the ones working now marked, each with its newest step and a watch view
 *    (components/chat/OtherToolChats, mode "code").
 *  - Terminals: the live Build terminals with the state dots Build draws
 *    (GET /terminals/activity, polled by CodeView). Pressing one opens it
 *    in Build (v1.406.0: Build is the terminals; this list is in Chat › Code).
 *    2026-12-17 (the owner: "icons only at the bottom"): Other tools and
 *    Terminals are icons in the sidebar dock (components/SidebarDock), each
 *    saying what needs you, is working or is new; picked, the list fills the
 *    dock's panel. With no dock (a pop-out window) they are drawn here.
 *  - Keys (v1.420.0, fix plan C2.9): the list is the harness's for its keys
 *    (lib/harnessKeys HARNESS_LIST_ATTR), and ↑/↓ move between session rows.
 */

import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent, type ReactNode } from "react";
import {
  Archive,
  ArchiveRestore,
  Check,
  ChevronDown,
  ChevronRight,
  Columns2,
  ListChecks,
  FolderOpen,
  FolderX,
  Loader2,
  Lock,
  Moon,
  MoreHorizontal,
  Pencil,
  Plus,
  Search,
  Square,
  SquareCheck,
  SquareTerminal,
  Sunrise,
  Trash2,
  X,
} from "lucide-react";
import { ConfirmButton } from "@/components/ui";
import { filterFolders } from "@/lib/buildNext";
import { CODING_SESSIONS_LIST } from "@/lib/buildWords";
import { PaneDot, stateWord } from "@/components/terminal/PaneState";
import type { RailPane } from "@/components/terminal/PaneRail";
import { formatAge } from "@/lib/threadStatus";
import { SEALED_MARK, SEALED_MARK_TITLE } from "@/lib/sealedRoom";
import { archivedCount, BRING_BACK_WORDS, type BuildFolder } from "@/lib/buildSessions";
import { SESSION_DRAG_TYPE } from "@/lib/codeSplit";
import { HARNESS_LIST_ATTR, HARNESS_ROW_ATTR, moveRowFocus } from "@/lib/harnessKeys";
// v1.426.0 (Wave 6 lane B, E5): a folder's defaults for new sessions.
import { FolderDefaultsButton, FolderDefaultsPanel } from "@/components/folders/FolderDefaultsPanel";
import type { CodeDefaults } from "@/lib/folderDefaults";
// v1.530.0: Claude Code and Codex sessions running beside the IJ harness.
import OtherToolChats from "@/components/chat/OtherToolChats";
import { DockPart } from "@/components/SidebarDock";
import { closeDock, type DockTone } from "@/lib/sidebarDock";
// 2026-12-16 (the owner): folders fold away, old sessions are easy to manage.
import { FOLDER_SHOWS, NO_FOLDER_KEY, foldedFolderNote, sessionsShown, useFolderFolds } from "@/lib/harnessFolderFolds";
// 2026-12-17 (the owner): archiving is one glowing press, or a drag to the
// foot of the list, and the list then says where the session went.
import {
  ARCHIVED_NOTE_MS,
  FOLDER_DRAG_TYPE,
  archivePlan,
  archivedNoteWords,
  dropWords,
  folderArchiveWords,
  rowArchiveTitle,
  type ArchiveDrag,
  type ArchiveRow,
} from "@/lib/harnessArchive";

/** v1.420.0 (fix plan C2.9): the attribute that marks a session row (↑/↓
 *  move between them) and the one that marks the list as the harness's. */
const ROW_MARK = { [HARNESS_ROW_ATTR]: "" } as Record<string, string>;
const LIST_MARK = { [HARNESS_LIST_ATTR]: "" } as Record<string, string>;

/** v1.420.0 (C2.9): ↑/↓ on a row move to the row above or below (Enter opens
 *  it — the row is a button). Never with a modifier held. True: the key was
 *  an arrow (handled here). */
function onRowArrow(e: KeyboardEvent<HTMLButtonElement>): boolean {
  if ((e.key !== "ArrowDown" && e.key !== "ArrowUp") || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return false;
  if (moveRowFocus(e.currentTarget, e.key === "ArrowDown" ? 1 : -1)) e.preventDefault();
  return true;
}

/** v1.406.0 part 7: the "Open beside" button's words. */
export const OPEN_BESIDE_TITLE = "Open beside the session in front (Shift+Enter on a row; or drag the row to the right edge)";

/** v1.375.0: what New session sends beside the folder. */
export interface StartExtra {
  /** Work on a new branch in its own worktree (true) or in the folder
   *  directly (false). Absent: the daemon decides (a branch when it can). */
  branch?: boolean;
}

const ROW =
  "flex w-full min-w-0 items-center gap-2 rounded-[10px] px-2.5 py-1.5 text-left text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
const GHOST =
  "grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40";
/** 2026-12-17: the Archive button: it glows on hover (globals.css
 *  `archive-glow`, a transition that stops when it arrives). */
const ARCHIVE_BUTTON =
  "archive-glow grid h-6 w-6 shrink-0 place-items-center rounded-md text-zinc-500 focus-visible:outline-none disabled:opacity-40";
/** The drop-target handlers the list gives its two targets (the one at the
 *  foot that shows while dragging, and the Archived heading). */
interface DropTarget {
  onDragEnter: (e: DragEvent<HTMLElement>) => void;
  onDragOver: (e: DragEvent<HTMLElement>) => void;
  onDragLeave: (e: DragEvent<HTMLElement>) => void;
  onDrop: (e: DragEvent<HTMLElement>) => void;
}
/** A row's right padding for 0-3 hover buttons. */
const ROW_PAD = ["", "pr-8", "pr-14", "pr-20"];
const asRow = (s: { id: string; title: string; running: boolean }): ArchiveRow => ({ id: s.id, title: s.title, running: s.running });

/** A session row's dot: working (accent), waiting on you (warn), quiet. */
function SessionDot({ running, waiting }: { running: boolean; waiting: boolean }) {
  const cls = waiting ? "bg-tone-warn animate-pulse" : running ? "bg-accent animate-pulse" : "bg-zinc-600";
  return <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${cls}`} />;
}

function FolderGroup({
  folder,
  selectedId,
  besideId = null,
  onSelect,
  onOpenBeside,
  onNew,
  onRename,
  onArchiveRows,
  onDragBegin,
  onDragFinish,
  onDelete,
  settingsOf,
  describeDefaults,
  folded = false,
  onToggleFold,
  showAll = false,
  selected = null,
  onToggleSelect,
  onRenameSession,
}: {
  folder: BuildFolder;
  /** 2026-12-16: the folder's sessions are folded away (its heading says
   *  what it holds); `onToggleFold` absent: the heading does not fold. */
  folded?: boolean;
  onToggleFold?: () => void;
  /** Every session shown (a search is typed): no "Show N more". */
  showAll?: boolean;
  /** Choosing sessions to archive together: the chosen ids (null: not
   *  choosing). A row press then chooses it instead of opening it. */
  selected?: ReadonlySet<string> | null;
  onToggleSelect?: (ids: string[]) => void;
  /** Rename a session (its row's ⋯ menu); resolves to the refusal, or null. */
  onRenameSession?: (id: string, title: string) => Promise<string | null>;
  selectedId: string | null;
  besideId?: string | null;
  onSelect: (id: string) => void;
  onOpenBeside?: (id: string) => void;
  onNew: (folder: string) => void;
  onRename: (path: string, name: string) => Promise<string | null>;
  /** v1.500.1: the row's ⋯ menu: archive and delete. 2026-12-17: archive
   *  goes through the list (`onArchiveRows`, which then says where the
   *  sessions went): a row's Archive stops a working one first; a folder's
   *  leaves its working ones where they are. Delete resolves to the refusal
   *  in words, or null. */
  onArchiveRows?: (rows: ArchiveRow[], stopWorking: boolean, bulk: boolean) => void;
  /** 2026-12-17: a row or the heading is being dragged (the list shows its
   *  drop target), and the drag ended. */
  onDragBegin?: (drag: ArchiveDrag) => void;
  onDragFinish?: () => void;
  onDelete?: (id: string) => Promise<string | null>;
  /** v1.426.0 (E5): a session's settings as a folder's defaults (null: not
   *  known). Absent: no defaults button on the heading. */
  settingsOf?: (sessionId: string) => CodeDefaults | null;
  describeDefaults?: (d: CodeDefaults) => string;
}) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [defaultsOpen, setDefaultsOpen] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // v1.500.1: the row whose ⋯ menu is open (one at a time). A press
  // anywhere outside that row closes it.
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const menuRowRef = useRef<HTMLLIElement | null>(null);
  useEffect(() => {
    if (!menuFor) return;
    const away = (e: PointerEvent) => {
      const row = menuRowRef.current;
      if (row && e.target instanceof Node && row.contains(e.target)) return;
      setMenuFor(null);
    };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [menuFor]);
  const choosing = selected !== null;
  const hasMenu = !choosing && !!(onArchiveRows || onDelete || onRenameSession);
  const rowMountedRef = useRef(true);
  const rowActionRef = useRef(false);
  useEffect(() => {
    rowMountedRef.current = true;
    return () => {
      rowMountedRef.current = false;
    };
  }, []);
  async function rowAction(run: () => Promise<string | null>) {
    if (rowActionRef.current) return;
    rowActionRef.current = true;
    setMenuFor(null);
    setProblem(null);
    try {
      const err = await run();
      if (rowMountedRef.current && err) setProblem(err);
    } finally {
      rowActionRef.current = false;
    }
  }
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (renaming !== null) inputRef.current?.focus();
  }, [renaming !== null]); // eslint-disable-line react-hooks/exhaustive-deps
  // A session renamed in place from its ⋯ menu (one at a time).
  const [rowRename, setRowRename] = useState<{ id: string; value: string } | null>(null);
  const rowInputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (rowRename) rowInputRef.current?.focus();
  }, [rowRename?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  async function saveRow(id: string, was: string) {
    if (rowActionRef.current) return;
    const title = (rowRename?.id === id ? rowRename.value : "").trim();
    setRowRename(null);
    if (!title || title === was || !onRenameSession) return;
    rowActionRef.current = true;
    setProblem(null);
    try {
      const err = await onRenameSession(id, title);
      if (rowMountedRef.current && err) setProblem(err);
    } finally {
      rowActionRef.current = false;
    }
  }
  const [moreOpen, setMoreOpen] = useState(false);
  const { shown, hidden } =
    showAll || moreOpen
      ? { shown: folder.sessions, hidden: 0 }
      : sessionsShown(folder.sessions, FOLDER_SHOWS, (id) => id === selectedId || id === besideId);
  const allChosen = choosing && folder.sessions.length > 0 && folder.sessions.every((s) => selected.has(s.id));
  const foldButton = (icon: ReactNode, title: string) =>
    onToggleFold ? (
      <button
        type="button"
        data-testid="harness-folder-fold"
        aria-expanded={!folded}
        title={folded ? `Show the sessions in ${folder.name}` : `Fold ${folder.name} away`}
        onClick={onToggleFold}
        className="flex min-w-0 flex-1 items-center gap-1 rounded-md text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
      >
        {folded ? (
          <ChevronRight size={11} aria-hidden className="shrink-0 text-zinc-500" />
        ) : (
          <ChevronDown size={11} aria-hidden className="shrink-0 text-zinc-500" />
        )}
        {icon}
        <span data-testid="harness-folder-name" title={title} className="min-w-0 flex-1 truncate text-[12px] font-medium text-zinc-400">
          {folder.name}
        </span>
        {folded && folder.sessions.length > 0 ? (
          <span
            data-testid="harness-folder-note"
            className={`shrink-0 text-[11px] font-normal ${folder.sessions.some((s) => s.waiting || s.running) ? "text-accent-soft/90" : "text-zinc-600"}`}
          >
            {foldedFolderNote(folder.sessions)}
          </span>
        ) : null}
      </button>
    ) : (
      <>
        {icon}
        <span data-testid="harness-folder-name" title={title} className="min-w-0 flex-1 truncate text-[12px] font-medium text-zinc-400">
          {folder.name}
        </span>
      </>
    );
  const chooseAll =
    choosing && onToggleSelect && !folded && folder.sessions.length > 0 ? (
      <button
        type="button"
        data-testid="harness-folder-choose-all"
        aria-pressed={allChosen}
        aria-label={allChosen ? `Unchoose every session in ${folder.name}` : `Choose every session in ${folder.name}`}
        title={allChosen ? "Unchoose them all" : "Choose them all"}
        onClick={() => onToggleSelect(folder.sessions.filter((s) => selected.has(s.id) === allChosen).map((s) => s.id))}
        className={GHOST}
      >
        {allChosen ? <SquareCheck size={13} aria-hidden /> : <Square size={13} aria-hidden />}
      </button>
    ) : null;

  // 2026-12-17: the folder's own Archive (its quiet sessions; the working
  // ones stay), and the heading can be dragged to the foot of the list.
  const folderRows = folder.sessions.map(asRow);
  const folderWords = folderArchiveWords(folder.name, folderRows);
  const folderPlan = archivePlan({ kind: "folder", name: folder.name, rows: folderRows });
  const folderArchive =
    onArchiveRows && !choosing && folder.sessions.length > 0 ? (
      <button
        type="button"
        data-testid="harness-folder-archive"
        aria-label={folderWords.label}
        title={folderWords.title}
        disabled={folderPlan.rows.length === 0}
        onClick={() => onArchiveRows(folderPlan.rows, false, true)}
        className={`${ARCHIVE_BUTTON} [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/head:opacity-100 focus-visible:opacity-100`}
      >
        <Archive size={12} aria-hidden />
      </button>
    ) : null;
  const headDrag =
    onDragBegin && !choosing && renaming === null && folder.sessions.length > 0
      ? {
          draggable: true,
          onDragStart: (e: DragEvent<HTMLDivElement>) => {
            try {
              e.dataTransfer.setData(FOLDER_DRAG_TYPE, folder.path);
              e.dataTransfer.effectAllowed = "move";
            } catch {
              /* a browser that will not carry it: the drop still knows from the list */
            }
            onDragBegin({ kind: "folder", name: folder.name, rows: folderRows });
          },
          onDragEnd: () => onDragFinish?.(),
        }
      : {};

  async function save() {
    const name = (renaming ?? "").trim();
    setRenaming(null);
    if (!name || name === folder.name) return;
    const err = await onRename(folder.path, name);
    setProblem(err);
  }

  return (
    <section
      data-testid="harness-folder-group"
      data-path={folder.path}
      data-no-folder={folder.noFolder ? "true" : undefined}
      className="space-y-0.5"
    >
      <div data-testid="harness-folder-head" {...headDrag} className="group/head flex min-w-0 items-center gap-1 px-1">
        {folder.noFolder ? (
          // v1.379.0: the sessions started with no folder — one plain group,
          // nothing to rename, and its "+" starts another one.
          <>
            {foldButton(
              <FolderX size={12} aria-hidden className="shrink-0 text-zinc-500" />,
              "Sessions with no folder: each keeps its files in a folder of its own",
            )}
            {chooseAll}
            {folderArchive}
            <button
              type="button"
              data-testid="harness-folder-new"
              aria-label="New session with no folder"
              title="New session with no folder"
              onClick={() => onNew("")}
              className={GHOST}
            >
              <Plus size={13} />
            </button>
          </>
        ) : renaming !== null ? (
          <>
            <input
              ref={inputRef}
              aria-label={folder.isProject ? "Project name" : "Folder name in your coding sessions"}
              data-testid="harness-folder-rename-input"
              value={renaming}
              onChange={(e) => setRenaming(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === "Enter") void save();
                else if (e.key === "Escape") setRenaming(null);
              }}
              onBlur={() => void save()}
              className="min-w-0 flex-1 rounded-md border hairline bg-transparent px-1.5 py-0.5 text-[12px] text-zinc-200 outline-none focus:border-accent/50"
            />
            <button type="button" aria-label="Save the name" onMouseDown={(e) => e.preventDefault()} onClick={() => void save()} className={GHOST}>
              <Check size={12} />
            </button>
          </>
        ) : (
          <>
            {foldButton(
              <FolderOpen size={12} aria-hidden className="shrink-0 text-zinc-500" />,
              folder.isProject ? `${folder.path} (a project)` : folder.path,
            )}
            {chooseAll}
            <button
              type="button"
              data-testid="harness-folder-rename"
              aria-label={folder.isProject ? `Rename the project ${folder.name}` : `Rename ${folder.name} in your coding sessions`}
              title={
                folder.isProject
                  ? "Rename the project (the folder on disk keeps its name)"
                  : "Rename how this folder shows in your coding sessions (the folder on disk keeps its name)"
              }
              onClick={() => setRenaming(folder.name)}
              className={`${GHOST} [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/head:opacity-100 focus-visible:opacity-100`}
            >
              <Pencil size={11} />
            </button>
            {settingsOf && describeDefaults ? (
              <FolderDefaultsButton
                name={folder.name}
                open={defaultsOpen}
                onToggle={() => setDefaultsOpen((v) => !v)}
                testId="harness-folder-defaults"
                className={defaultsOpen ? "" : "[@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover/head:opacity-100 focus-visible:opacity-100"}
              />
            ) : null}
            {folderArchive}
            <button
              type="button"
              data-testid="harness-folder-new"
              aria-label={`New session in ${folder.name}`}
              title={`New session in ${folder.name}`}
              onClick={() => onNew(folder.path)}
              className={GHOST}
            >
              <Plus size={13} />
            </button>
          </>
        )}
      </div>
      {problem ? (
        <p role="alert" className="px-2 text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
      {defaultsOpen && !folded && settingsOf && describeDefaults && !folder.noFolder ? (
        <FolderDefaultsPanel
          folder={folder.path}
          view="code"
          describe={describeDefaults}
          current={selectedId && folder.sessions.some((s) => s.id === selectedId) ? settingsOf(selectedId) : null}
          testId="harness-folder-defaults-panel"
        />
      ) : null}
      {folded ? null : (
      <ul className="space-y-0.5">
        {shown.map((s) => {
          const current = s.id === selectedId;
          // v1.406.0 part 7: the session open in the OTHER column of a split.
          const beside = !current && !!besideId && s.id === besideId;
          const chosen = choosing && selected.has(s.id);
          // The row's hover buttons, from the right: ⋯, Archive, Open beside.
          const rowArchive = !!onArchiveRows && !choosing;
          const rowBeside = !!onOpenBeside && !choosing && !current && !beside;
          const slot = (n: number) => ["right-1", "right-7", "right-[52px]"][n];
          if (rowRename?.id === s.id) {
            return (
              <li key={s.id} className="px-1">
                <input
                  ref={rowInputRef}
                  aria-label={`New name for ${s.title}`}
                  data-testid={`harness-row-rename-input-${s.id}`}
                  value={rowRename.value}
                  maxLength={400}
                  onChange={(e) => setRowRename({ id: s.id, value: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === "Enter") void saveRow(s.id, s.title);
                    else if (e.key === "Escape") {
                      e.stopPropagation();
                      setRowRename(null);
                    }
                  }}
                  onBlur={() => void saveRow(s.id, s.title)}
                  className="w-full rounded-md border hairline bg-transparent px-2 py-1 text-[13px] text-zinc-200 outline-none focus:border-accent/50"
                />
              </li>
            );
          }
          return (
            <li key={s.id} ref={menuFor === s.id ? menuRowRef : undefined} className="group/row relative">
              <button
                type="button"
                data-testid={`harness-session-row-${s.id}`}
                aria-current={current ? "true" : undefined}
                aria-pressed={choosing ? chosen : undefined}
                data-beside={beside ? "true" : undefined}
                title={s.branch ? `On its own branch, ${s.branch}` : undefined}
                onClick={() => (choosing && onToggleSelect ? onToggleSelect([s.id]) : onSelect(s.id))}
                // v1.406.0 part 7: Shift+Enter on a row opens it beside; the
                // row can be dragged to the view's right edge to do the same.
                {...ROW_MARK}
                onKeyDown={(e) => {
                  if (onRowArrow(e)) return;
                  if (!onOpenBeside || e.key !== "Enter" || !e.shiftKey) return;
                  e.preventDefault();
                  onOpenBeside(s.id);
                }}
                // 2026-12-17: a row dragged to the foot of the list archives it.
                draggable={onOpenBeside || (onDragBegin && !choosing) ? true : undefined}
                onDragStart={
                  onOpenBeside || (onDragBegin && !choosing)
                    ? (e) => {
                        try {
                          e.dataTransfer.setData(SESSION_DRAG_TYPE, s.id);
                          e.dataTransfer.effectAllowed = "move";
                        } catch {
                          /* a browser that will not carry it: the buttons still open beside and archive */
                        }
                        if (!choosing) onDragBegin?.({ kind: "session", row: asRow(s) });
                      }
                    : undefined
                }
                onDragEnd={onDragBegin ? () => onDragFinish?.() : undefined}
                className={`${ROW} ${ROW_PAD[[hasMenu, rowArchive, rowBeside].filter(Boolean).length]} ${
                  current
                    ? "bg-white/[0.07] text-zinc-100"
                    : beside
                      ? "bg-white/[0.04] text-zinc-100"
                      : "text-zinc-300 hover:bg-white/[0.04] hover:text-zinc-100"
                }`}
              >
                {choosing ? (
                  chosen ? (
                    <SquareCheck size={13} aria-hidden className="shrink-0 text-accent" />
                  ) : (
                    <Square size={13} aria-hidden className="shrink-0 text-zinc-500" />
                  )
                ) : (
                  <SessionDot running={s.running} waiting={s.waiting} />
                )}
                <span className="min-w-0 flex-1 truncate">{s.title}</span>
                {/* 29-b (R4.33): the "Sealed" mark (an icon; its name for
                    a screen reader and on hover). */}
                {s.sealed ? (
                  <span data-testid={`harness-row-sealed-${s.id}`} title={SEALED_MARK_TITLE} className="shrink-0 text-tone-success">
                    <Lock size={11} aria-hidden />
                    <span className="sr-only">{SEALED_MARK}</span>
                  </span>
                ) : null}
                <span className="shrink-0 text-[11px] text-zinc-600">
                  {s.waiting ? "needs you" : s.running ? "working" : formatAge(s.updatedAt)}
                </span>
              </button>
              {rowBeside && onOpenBeside ? (
                <button
                  type="button"
                  data-testid={`harness-open-beside-${s.id}`}
                  aria-label={`Open ${s.title} beside`}
                  title={OPEN_BESIDE_TITLE}
                  onClick={() => onOpenBeside(s.id)}
                  className={`${GHOST} absolute ${slot(Number(hasMenu) + Number(rowArchive))} top-1/2 -translate-y-1/2 opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100`}
                >
                  <Columns2 size={13} aria-hidden />
                </button>
              ) : null}
              {/* 2026-12-17 (the owner: "a simple archive button that glows
                  when you hover over it"). */}
              {rowArchive && onArchiveRows ? (
                <button
                  type="button"
                  data-testid={`harness-row-archive-button-${s.id}`}
                  aria-label={s.running ? `Stop and archive ${s.title}` : `Archive ${s.title}`}
                  title={rowArchiveTitle(s.running)}
                  onClick={() => onArchiveRows([asRow(s)], true, false)}
                  className={`${ARCHIVE_BUTTON} absolute ${slot(Number(hasMenu))} top-1/2 -translate-y-1/2 opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100`}
                >
                  <Archive size={13} aria-hidden />
                </button>
              ) : null}
              {hasMenu ? (
                <button
                  type="button"
                  data-testid={`harness-row-menu-${s.id}`}
                  aria-label={`More for ${s.title}`}
                  title="Rename, archive or delete"
                  aria-haspopup="menu"
                  aria-expanded={menuFor === s.id}
                  onClick={() => setMenuFor((cur) => (cur === s.id ? null : s.id))}
                  className={`${GHOST} absolute right-1 top-1/2 -translate-y-1/2 ${
                    menuFor === s.id
                      ? "opacity-100"
                      : "opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
                  }`}
                >
                  <MoreHorizontal size={13} aria-hidden />
                </button>
              ) : null}
              {menuFor === s.id ? (
                <div
                  role="menu"
                  aria-label={s.title}
                  data-testid={`harness-row-menu-list-${s.id}`}
                  onKeyDown={(e) => {
                    if (e.key !== "Escape") return;
                    e.stopPropagation();
                    setMenuFor(null);
                  }}
                  className="absolute right-1 top-full z-30 mt-0.5 w-44 space-y-0.5 rounded-xl border border-white/10 bg-ink-900 p-1 shadow-lg shadow-black/40"
                >
                  {onRenameSession ? (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid={`harness-row-rename-${s.id}`}
                      onClick={() => {
                        setMenuFor(null);
                        setRowRename({ id: s.id, value: s.title });
                      }}
                      className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
                    >
                      Rename
                    </button>
                  ) : null}
                  {onArchiveRows ? (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid={`harness-row-archive-${s.id}`}
                      title={
                        s.running
                          ? "Stop what it is doing, then move it to Archived at the foot of the list"
                          : "Move it to Archived at the foot of the list (Bring back puts it back)"
                      }
                      onClick={() => {
                        setMenuFor(null);
                        setProblem(null);
                        onArchiveRows([asRow(s)], true, false);
                      }}
                      className="flex w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06]"
                    >
                      {s.running ? "Stop and archive" : "Archive"}
                    </button>
                  ) : null}
                  {onDelete ? (
                    <div role="menuitem">
                      <ConfirmButton
                        testId={`harness-row-delete-${s.id}`}
                        label="Delete"
                        confirmLabel="Delete for good"
                        title="Delete this session and its conversation (press twice)"
                        className="w-full justify-start"
                        onConfirm={() => rowAction(() => onDelete(s.id))}
                      />
                    </div>
                  ) : null}
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      )}
      {!folded && hidden > 0 ? (
        <button
          type="button"
          data-testid="harness-folder-more"
          onClick={() => setMoreOpen(true)}
          className="w-full rounded-md px-2.5 py-0.5 text-left text-[12px] text-zinc-500 transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          Show {hidden} more
        </button>
      ) : !folded && moreOpen && !showAll && folder.sessions.length > FOLDER_SHOWS ? (
        <button
          type="button"
          data-testid="harness-folder-fewer"
          onClick={() => setMoreOpen(false)}
          className="w-full rounded-md px-2.5 py-0.5 text-left text-[12px] text-zinc-500 transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
        >
          Show fewer
        </button>
      ) : null}
    </section>
  );
}

/**
 * v1.418.0 (fix plan C2.8): the ARCHIVED sessions, folded at the bottom of
 * the list ("Archived (N)", as Build › Code keeps them). A row opens the
 * session (its banner offers Bring back too); its own "Bring back" press puts
 * it back in the list. v1.500.1: its trash can deletes it for good (two
 * presses), as a live row's ⋯ menu does.
 *
 * 2026-12-18 (the owner: "pin Archived above the line where the icons are"):
 * the fold is PINNED under the scrolling list, never inside it, so its
 * heading stays at the foot of the list's room however few or many sessions
 * there are (it floated right under the last folder). Open, its rows take at
 * most `ARCHIVED_ROOM` of the list's room and scroll inside the fold.
 */
export const ARCHIVED_ROOM = "max-h-[45%]";

function ArchivedFold({
  folders,
  selectedId,
  onSelect,
  onBringBack,
  onDelete,
  forceOpen = false,
  openRequest = 0,
  drop,
  dropOver = false,
  total,
}: {
  /** A search is typed: the fold holds only the matches, and opens. */
  forceOpen?: boolean;
  /** 2026-12-17: each change opens the fold, brings it into view and makes
   *  its heading glow once (the note's Show). */
  openRequest?: number;
  /** 2026-12-17: the heading takes a dragged row or folder too. */
  drop?: DropTarget | null;
  dropOver?: boolean;
  /** Every archived session (a search shows fewer); the glow follows this. */
  total?: number;
  folders: BuildFolder[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onBringBack: (id: string) => Promise<string | null>;
  /** v1.500.1: delete an archived session for good (two presses). */
  onDelete?: (id: string) => Promise<string | null>;
}) {
  const [openPicked, setOpen] = useState(false);
  const open = openPicked || forceOpen;
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const n = archivedCount(folders);
  // v1.760.0: the glow follows every archived session, not the ones a
  // search shows (clearing a search used to play it again).
  const all = total ?? n;
  // 2026-12-17: the heading glows once when a session lands here (from the
  // list or from the session's own menu) and when Show is pressed. A
  // finite CSS animation of a ring element (key = the count of glows), so
  // nothing runs once it has played.
  const [landed, setLanded] = useState(0);
  const lastN = useRef(all);
  useEffect(() => {
    if (all > lastN.current) setLanded((k) => k + 1);
    lastN.current = all;
  }, [all]);
  const headRef = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (openRequest <= 0) return;
    setOpen(true);
    setLanded((k) => k + 1);
    headRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    headRef.current?.focus({ preventScroll: true });
  }, [openRequest]);
  if (!n) return null;
  async function bringBack(id: string) {
    setBusy(id);
    setProblem(null);
    const err = await onBringBack(id);
    setBusy(null);
    if (err) setProblem(err);
  }
  async function remove(id: string) {
    if (!onDelete) return;
    setProblem(null);
    const err = await onDelete(id);
    if (err) setProblem(err);
  }
  return (
    <section
      data-testid="harness-archived"
      className={`flex ${ARCHIVED_ROOM} min-h-0 shrink-0 flex-col gap-0.5`}
    >
      <button
        ref={headRef}
        type="button"
        data-testid="harness-archived-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        title={open ? "Fold the archived sessions away" : "Show the archived sessions (Bring back puts one back)"}
        {...(drop ?? {})}
        data-over={drop && dropOver ? "true" : undefined}
        className={`relative flex w-full min-w-0 shrink-0 items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-[12px] font-medium transition-colors hover:text-zinc-300 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${
          drop ? "archive-drop border border-dashed border-white/15 py-1.5 text-zinc-300" : "text-zinc-500"
        }`}
      >
        <ChevronRight
          size={12}
          aria-hidden
          className={`shrink-0 transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        />
        <span key={`i${landed}`} className={`shrink-0 ${landed ? "archive-bounce" : "inline-flex"}`}>
          <Archive size={12} aria-hidden />
        </span>
        <span className="min-w-0 flex-1 truncate">Archived ({n})</span>
        {landed ? <span key={`r${landed}`} data-testid="harness-archived-glow" aria-hidden className="archive-ring" /> : null}
      </button>
      {open ? (
        <ul data-testid="harness-archived-list" className="min-h-0 space-y-0.5 overflow-y-auto overflow-x-hidden">
          {folders.flatMap((f) =>
            f.sessions.map((s) => (
              <li key={s.id} className="group/row relative">
                <button
                  type="button"
                  data-testid={`harness-archived-row-${s.id}`}
                  {...ROW_MARK}
                  onKeyDown={(e) => void onRowArrow(e)}
                  aria-current={s.id === selectedId ? "true" : undefined}
                  onClick={() => onSelect(s.id)}
                  title={f.noFolder ? `${s.title} (no folder)` : `${s.title} · ${f.name}`}
                  className={`${ROW} ${onDelete ? "pr-32" : "pr-24"} ${s.id === selectedId ? "bg-white/[0.07] text-zinc-200" : "text-zinc-500 hover:bg-white/[0.04] hover:text-zinc-200"}`}
                >
                  <span className="min-w-0 flex-1 truncate">{s.title}</span>
                </button>
                <button
                  type="button"
                  data-testid={`harness-bring-back-${s.id}`}
                  disabled={busy !== null}
                  onClick={() => void bringBack(s.id)}
                  title="Put this session back in the list"
                  className={`absolute ${onDelete ? "right-8" : "right-1"} top-1/2 inline-flex h-6 -translate-y-1/2 items-center gap-1 rounded-md px-1.5 text-[11px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50`}
                >
                  {busy === s.id ? (
                    <Loader2 size={11} aria-hidden className="animate-spin" />
                  ) : (
                    <ArchiveRestore size={11} aria-hidden />
                  )}
                  {BRING_BACK_WORDS}
                </button>
                {onDelete ? (
                  <span className="absolute right-1 top-1/2 -translate-y-1/2">
                    <ConfirmButton
                      testId={`harness-archived-delete-${s.id}`}
                      variant="calm"
                      icon={<Trash2 size={12} aria-hidden />}
                      label={`Delete ${s.title}`}
                      confirmLabel="Delete for good"
                      title="Delete this session and its conversation (press twice)"
                      onConfirm={() => remove(s.id)}
                    />
                  </span>
                ) : null}
              </li>
            )),
          )}
        </ul>
      ) : null}
      {problem ? (
        <p role="alert" className="shrink-0 px-2 text-[12px] text-tone-danger">
          {problem}
        </p>
      ) : null}
    </section>
  );
}

/** What the folded "Terminals" heading says, so a fold hides nothing
 *  silently: how many need you, else how many are working, else how many
 *  are open; nothing when none are. */
export function terminalsNote(terminals: Pick<RailPane, "state">[]): string {
  const needs = terminals.filter((t) => t.state === "blocked").length;
  if (needs > 0) return `${needs} needs you`;
  const working = terminals.filter((t) => t.state === "working").length;
  if (working > 0) return `${working} working`;
  return terminals.length > 0 ? `${terminals.length} open` : "";
}

/** What the Terminals icon in the sidebar dock carries: the words above, and
 *  the count it shows (only for what needs the owner or is working). */
export function terminalsDock(terminals: Pick<RailPane, "state">[]): { note: string; count: number; tone: DockTone } {
  const needs = terminals.filter((t) => t.state === "blocked").length;
  const working = terminals.filter((t) => t.state === "working").length;
  const note = terminalsNote(terminals);
  if (needs > 0) return { note, count: needs, tone: "needs" };
  if (working > 0) return { note, count: working, tone: "news" };
  return { note, count: terminals.length, tone: "quiet" };
}

export function HarnessSidebar({
  folders,
  listError,
  selectedId,
  besideId = null,
  onSelect,
  onOpenBeside,
  onStart,
  onRename,
  terminals,
  onOpenTerminal,
  settingsOf,
  describeDefaults,
  newRequest = 0,
  searchRequest = 0,
  tonightOpen = false,
  onTonight,
  lastNightOpen = false,
  onLastNight,
  archived = null,
  onBringBack,
  onArchive,
  onDelete,
  onRenameSession,
  newOpen = false,
}: {
  /** 2026-12-16: rename a session from its row (absent: no Rename). */
  onRenameSession?: (id: string, title: string) => Promise<string | null>;
  /** v1.500.1 (the owner: "no way to archive, or delete a session"): each
   *  row's ⋯ menu (both absent: no menu). Archive stops a working session
   *  first when `stopFirst`; each resolves to the refusal in words, or null.
   *  Delete also reaches the Archived rows. */
  onArchive?: (id: string, stopFirst: boolean) => Promise<string | null>;
  onDelete?: (id: string) => Promise<string | null>;
  /** v1.418.0 (C2.6): the start composer is the view in front. */
  newOpen?: boolean;
  /** v1.418.0 (C2.8): the archived sessions (null: not read / not offered). */
  archived?: BuildFolder[] | null;
  /** v1.418.0 (C2.8): put an archived session back; resolves to the refusal
   *  in words, or null. Absent: no archived fold. */
  onBringBack?: (id: string) => Promise<string | null>;
  /** v1.398.0 (night shift N1): Tonight is the view in front. */
  tonightOpen?: boolean;
  /** v1.398.0: open the Tonight list (absent: no Tonight row). */
  onTonight?: () => void;
  /** v1.399.0 (night shift N2): Last night is the view in front. */
  lastNightOpen?: boolean;
  /** v1.399.0: open Last night (absent: no Last night row). */
  onLastNight?: () => void;
  /** v1.377.0: Ctrl+N — each change starts a new session (v1.412.0: at once,
   *  with no folder). */
  newRequest?: number;
  /** v1.379.0: "/resume" — each change puts the caret in the session search. */
  searchRequest?: number;
  /** null while the first read is out. */
  folders: BuildFolder[] | null;
  listError: string | null;
  selectedId: string | null;
  /** v1.406.0 part 7: the session open in the other column of a split. */
  besideId?: string | null;
  onSelect: (id: string) => void;
  /** v1.406.0 part 7: open a session BESIDE the one in front (absent: no
   *  "Open beside" on the rows). */
  onOpenBeside?: (id: string) => void;
  /** Start a session in `folder`; resolves to the daemon's refusal, or null.
   *  v1.375.0: `extra.branch` — New session's branch switch, when shown. */
  onStart: (folder: string, extra?: StartExtra) => Promise<string | null>;
  onRename: (path: string, name: string) => Promise<string | null>;
  terminals: RailPane[];
  onOpenTerminal: (id: string) => void;
  /** v1.426.0 (E5): a session's settings as a folder's defaults, and the
   *  defaults in words — both given: each folder heading offers them. */
  settingsOf?: (sessionId: string) => CodeDefaults | null;
  describeDefaults?: (d: CodeDefaults) => string;
}) {
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const busyFolderRef = useRef(false);
  const [busyFolder, setBusyFolder] = useState<string | null>(null);
  const [groupProblem, setGroupProblem] = useState<string | null>(null);
  // v1.412.0: New session starts one at once, with no folder (its composer
  // chooses one); a second press while it starts does nothing.
  const startingRef = useRef(false);
  const [startingBlank, setStartingBlank] = useState(false);
  async function startBlank() {
    if (startingRef.current) return;
    startingRef.current = true;
    setStartingBlank(true);
    setGroupProblem(null);
    try {
      const err = await onStart("");
      if (mountedRef.current && err) setGroupProblem(err);
    } finally {
      startingRef.current = false;
      if (mountedRef.current) setStartingBlank(false);
    }
  }
  // v1.377.0 (Phase 6): Ctrl+N starts a new session (lib/harnessKeys).
  useEffect(() => {
    if (newRequest > 0) void startBlank();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newRequest]);
  // v1.377.0: search the sessions by title and folder name (the chat list's
  // search as the model: a quiet box, Escape clears it first).
  const [query, setQuery] = useState("");
  // v1.379.0: "/resume" (Claude Code's own name) — the caret in that box.
  const searchRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (searchRequest > 0) searchRef.current?.focus();
  }, [searchRequest]);
  const shown = folders ? filterFolders(folders, query) : null;
  const searching = query.trim() !== "";
  const [foldedFolders, toggleFolder] = useFolderFolds();
  // 2026-12-16 (the owner: "easy to manage previous sessions"): choose
  // sessions, then archive them together. Archive MOVES them (Bring back puts
  // each back), so a bulk delete is never offered here.
  const [chosen, setChosen] = useState<ReadonlySet<string> | null>(null);
  const archivingRef = useRef(false);
  const bringBackRef = useRef(false);
  const [archiving, setArchiving] = useState(false);
  function toggleChosen(ids: string[]) {
    setChosen((was) => {
      const next = new Set(was ?? []);
      for (const id of ids) {
        if (next.has(id)) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  }
  const chosenRows = chosen && folders ? folders.flatMap((f) => f.sessions).filter((s) => chosen.has(s.id)) : [];
  const anyRunning = chosenRows.some((s) => s.running);
  async function archiveChosen() {
    if (!onArchive || chosenRows.length === 0 || archivingRef.current) return;
    archivingRef.current = true;
    setArchiving(true);
    try {
      await archiveRows(chosenRows.map(asRow), true, true);
    } finally {
      archivingRef.current = false;
      if (mountedRef.current) {
        setArchiving(false);
        setChosen(null);
      }
    }
  }

  // 2026-12-17 (the owner: archiving "dead simple and understood"): every
  // archive from the list (a row's button or ⋯ menu, a folder's button, a
  // drop, Choose) comes through here, and then a short note says what moved
  // and where it is, with Show and Bring back. A refusal is said in words.
  const [note, setNote] = useState<{ rows: ArchiveRow[]; at: number } | null>(null);
  const [showArchived, setShowArchived] = useState(0);
  useEffect(() => {
    if (!note) return;
    const t = setTimeout(() => setNote(null), ARCHIVED_NOTE_MS);
    return () => clearTimeout(t);
  }, [note]);
  async function archiveRows(rows: ArchiveRow[], stopWorking: boolean, bulk: boolean) {
    if (!onArchive || rows.length === 0) return;
    setGroupProblem(null);
    const done: ArchiveRow[] = [];
    const refused: string[] = [];
    for (const r of rows) {
      const err = await onArchive(r.id, stopWorking && r.running);
      if (!mountedRef.current) return;
      if (err) refused.push(bulk ? `${r.title}: ${err}` : err);
      else done.push(r);
    }
    if (!mountedRef.current) return;
    if (done.length) setNote({ rows: done, at: Date.now() });
    if (refused.length) {
      setGroupProblem(bulk ? `Archived ${done.length} of ${rows.length}. Not archived: ${refused.join(" ")}` : refused[0]);
    }
  }
  async function bringBackNoted() {
    if (!note || !onBringBack || bringBackRef.current) return;
    bringBackRef.current = true;
    const rows = note.rows;
    setNote(null);
    const refused: string[] = [];
    try {
      for (const r of rows) {
        const err = await onBringBack(r.id);
        if (!mountedRef.current) return;
        if (err) refused.push(rows.length > 1 ? `${r.title}: ${err}` : err);
      }
      if (mountedRef.current && refused.length) setGroupProblem(refused.join(" "));
    } finally {
      bringBackRef.current = false;
    }
  }

  // 2026-12-17: drag a row or a folder heading to the foot of the list (or
  // onto the Archived heading) to archive it. The target shows only while
  // something of the list's is dragged; a drag from anywhere else (a file)
  // is not taken.
  const [drag, setDrag] = useState<ArchiveDrag | null>(null);
  const [dropOver, setDropOver] = useState(false);
  useEffect(() => {
    if (!drag) return;
    const end = () => {
      setDrag(null);
      setDropOver(false);
    };
    document.addEventListener("dragend", end);
    document.addEventListener("drop", end);
    return () => {
      document.removeEventListener("dragend", end);
      document.removeEventListener("drop", end);
    };
  }, [drag]);
  const dropTarget: DropTarget | null =
    onArchive && drag
      ? {
          onDragEnter: (e) => {
            e.preventDefault();
            setDropOver(true);
          },
          onDragOver: (e) => {
            e.preventDefault();
            try {
              e.dataTransfer.dropEffect = "move";
            } catch {
              /* nothing to say */
            }
            if (!dropOver) setDropOver(true);
          },
          onDragLeave: () => setDropOver(false),
          onDrop: (e) => {
            e.preventDefault();
            const plan = archivePlan(drag);
            const bulk = drag.kind === "folder";
            setDrag(null);
            setDropOver(false);
            void archiveRows(plan.rows, plan.stopWorking, bulk);
          },
        }
      : null;
  const noteWords = note ? archivedNoteWords(note.rows.map((r) => r.title)) : null;
  const total = folders ? folders.reduce((n, f) => n + f.sessions.length, 0) : 0;

  async function startIn(folder: string) {
    if (busyFolderRef.current) return;
    busyFolderRef.current = true;
    setBusyFolder(folder);
    setGroupProblem(null);
    try {
      const err = await onStart(folder);
      if (mountedRef.current && err) setGroupProblem(err);
    } finally {
      busyFolderRef.current = false;
      if (mountedRef.current) setBusyFolder(null);
    }
  }

  return (
    // Harness gaps (fix 4): the view's everyday name (lib/buildWords).
    // v1.420.0 (C2.9): the list's key presses are the harness's (Esc,
    // Ctrl+N, Ctrl+L, Ctrl+K) even portaled into the app's sidebar.
    <nav
      aria-label={CODING_SESSIONS_LIST}
      data-testid="harness-sidebar"
      {...LIST_MARK}
      className="flex h-full min-h-0 flex-col gap-2"
    >
      <div className="flex shrink-0 items-center gap-1">
      <button
        type="button"
        data-testid="harness-new-session"
        aria-current={newOpen ? "page" : undefined}
        onClick={() => void startBlank()}
        disabled={startingBlank}
        title="A new session, ready to type: choose its folder under the box, or keep none"
        className="flex h-8 min-w-0 flex-1 items-center gap-2 rounded-[10px] px-2.5 text-left text-[13px] text-zinc-300 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-60"
      >
        {startingBlank ? <Loader2 size={14} className="shrink-0 animate-spin" /> : <Plus size={14} className="shrink-0" />}
        New session
      </button>
      {/* 2026-12-16 (the owner): Tonight (v1.398.0, night shift N1) and Last
          night (v1.399.0, N2) are two icons side by side on New session's
          row; each one's name is its label and its hover text. */}
      {onTonight ? (
        <button
          type="button"
          data-testid="harness-tonight"
          aria-label="Tonight"
          title="Tonight: the work queued for the night"
          aria-current={tonightOpen ? "page" : undefined}
          onClick={onTonight}
          className={`grid h-8 w-8 shrink-0 place-items-center rounded-[10px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${tonightOpen ? "bg-white/[0.07] text-zinc-100" : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"}`}
        >
          <Moon size={14} aria-hidden />
        </button>
      ) : null}
      {onLastNight ? (
        <button
          type="button"
          data-testid="harness-last-night"
          aria-label="Last night"
          title="Last night: what the night's work did"
          aria-current={lastNightOpen ? "page" : undefined}
          onClick={onLastNight}
          className={`grid h-8 w-8 shrink-0 place-items-center rounded-[10px] transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 ${lastNightOpen ? "bg-white/[0.07] text-zinc-100" : "text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100"}`}
        >
          <Sunrise size={14} aria-hidden />
        </button>
      ) : null}
      </div>

      {total > 0 ? (
        // `isolate` + `z-[1]` (the v1.313.0 rule): the icon paints OVER the
        // field, not under its fill.
        <div className="flex shrink-0 items-center gap-1">
        <div className="relative isolate min-w-0 flex-1">
          <Search
            size={12}
            aria-hidden="true"
            className="pointer-events-none absolute left-2.5 top-1/2 z-[1] -translate-y-1/2 text-zinc-500"
          />
          <input
            ref={searchRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              // Escape clears the box first (and is not the reply's Stop).
              if (e.key === "Escape" && query) {
                e.preventDefault();
                e.stopPropagation();
                setQuery("");
              }
            }}
            placeholder="Search sessions…"
            aria-label="Search sessions"
            data-testid="harness-session-search"
            className="field w-full py-1.5 pl-8 text-[12px]"
          />
        </div>
        {onArchive ? (
          <button
            type="button"
            data-testid="harness-choose"
            aria-pressed={chosen !== null}
            aria-label={chosen ? "Stop choosing sessions" : "Choose sessions to archive"}
            title={chosen ? "Stop choosing" : "Choose sessions, then archive them together"}
            onClick={() => setChosen((was) => (was ? null : new Set()))}
            className={`${GHOST} h-8 w-8 ${chosen ? "bg-white/[0.07] text-zinc-100" : ""}`}
          >
            <ListChecks size={14} aria-hidden />
          </button>
        ) : null}
        </div>
      ) : null}
      {chosen ? (
        <div
          data-testid="harness-choose-bar"
          className="flex shrink-0 items-center gap-1.5 rounded-[10px] border hairline px-2 py-1 text-[12px] text-zinc-400"
        >
          <span className="min-w-0 flex-1 truncate">
            {chosen.size === 0 ? "Choose sessions" : `${chosen.size} chosen`}
          </span>
          <button
            type="button"
            data-testid="harness-choose-archive"
            disabled={chosen.size === 0 || archiving}
            title="Move them to Archived at the foot of the list (Bring back puts each back)"
            onClick={() => void archiveChosen()}
            className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-40"
          >
            {archiving ? <Loader2 size={11} aria-hidden className="animate-spin" /> : <Archive size={11} aria-hidden />}
            {anyRunning ? "Stop and archive" : "Archive"}
          </button>
          <button
            type="button"
            data-testid="harness-choose-cancel"
            aria-label="Stop choosing sessions"
            title="Stop choosing"
            onClick={() => setChosen(null)}
            className={GHOST}
          >
            <X size={12} aria-hidden />
          </button>
        </div>
      ) : null}
      <div data-testid="harness-session-groups" className="min-h-0 flex-1 space-y-3 overflow-y-auto overflow-x-hidden">
        {listError ? (
          <p role="alert" className="px-2 text-[12px] text-tone-danger">
            {listError}
          </p>
        ) : folders === null || shown === null ? (
          <p className="flex items-center gap-1.5 px-2 text-[12px] text-zinc-500">
            <Loader2 size={12} className="animate-spin" /> Reading your sessions…
          </p>
        ) : folders.length === 0 ? (
          <p data-testid="harness-no-sessions" className="px-2 text-[13px] text-zinc-500">
            No sessions yet. Start one in a folder to build there, or with no folder.
          </p>
        ) : shown.length === 0 ? (
          <p data-testid="harness-no-session-match" className="px-2 text-[12px] leading-relaxed text-zinc-500">
            No sessions match “{query.trim()}”.
          </p>
        ) : (
          shown.map((f) => (
            <FolderGroup
              key={f.noFolder ? NO_FOLDER_KEY : f.path}
              folder={f}
              folded={!searching && foldedFolders.has(f.noFolder ? NO_FOLDER_KEY : f.path)}
              onToggleFold={searching ? undefined : () => toggleFolder(f.noFolder ? NO_FOLDER_KEY : f.path)}
              showAll={searching}
              selected={chosen}
              onToggleSelect={toggleChosen}
              onRenameSession={onRenameSession}
              selectedId={selectedId}
              besideId={besideId}
              onSelect={onSelect}
              onOpenBeside={onOpenBeside}
              onNew={(path) => void startIn(path)}
              onRename={onRename}
              onArchiveRows={onArchive ? (rows, stopWorking, bulk) => void archiveRows(rows, stopWorking, bulk) : undefined}
              onDragBegin={onArchive ? setDrag : undefined}
              onDragFinish={() => {
                setDrag(null);
                setDropOver(false);
              }}
              onDelete={onDelete}
              settingsOf={settingsOf}
              describeDefaults={describeDefaults}
            />
          ))
        )}
        {busyFolder ? (
          <p className="flex items-center gap-1.5 px-2 text-[12px] text-zinc-500">
            <Loader2 size={12} className="animate-spin" /> Starting a session…
          </p>
        ) : null}
        {groupProblem ? (
          <p role="alert" className="px-2 text-[12px] text-tone-danger">
            {groupProblem}
          </p>
        ) : null}
      </div>

      {/* 2026-12-17: while a row or folder is dragged, the one place to drop
          it to archive it; after an archive, the note that says where it
          went. Both sit under the list, so neither is ever scrolled away. */}
      {drag && dropTarget ? (
        <div
          data-testid="harness-archive-drop"
          data-over={dropOver ? "true" : "false"}
          {...dropTarget}
          className="archive-drop archive-in flex shrink-0 items-center gap-2 rounded-[10px] border border-dashed border-white/15 px-3 py-2.5 text-[12px] text-zinc-300 [&>*]:pointer-events-none"
        >
          <Archive size={14} aria-hidden className="shrink-0 text-accent-soft" />
          <span className="min-w-0 flex-1">{dropWords(drag)}</span>
        </div>
      ) : note && noteWords ? (
        <div
          role="status"
          key={note.at}
          data-testid="harness-archived-note"
          className="archive-in shrink-0 space-y-1 rounded-[10px] border hairline px-2.5 py-2 text-[12px]"
        >
          <p className="flex min-w-0 items-center gap-1.5 text-zinc-200">
            <Check size={12} aria-hidden className="shrink-0 text-tone-success" />
            <span className="min-w-0 flex-1 truncate">{noteWords.said}</span>
            <button
              type="button"
              data-testid="harness-archived-note-close"
              aria-label="Close this note"
              title="Close"
              onClick={() => setNote(null)}
              className={GHOST}
            >
              <X size={11} aria-hidden />
            </button>
          </p>
          <p className="text-zinc-500">{noteWords.where}</p>
          <div className="flex items-center gap-1">
            {archived && onBringBack ? (
              <button
                type="button"
                data-testid="harness-archived-note-show"
                onClick={() => {
                  setNote(null);
                  setShowArchived((k) => k + 1);
                }}
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-zinc-200 transition-colors hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                <Archive size={11} aria-hidden />
                Show
              </button>
            ) : null}
            {onBringBack ? (
              <button
                type="button"
                data-testid="harness-archived-note-bring-back"
                onClick={() => void bringBackNoted()}
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
              >
                <ArchiveRestore size={11} aria-hidden />
                {BRING_BACK_WORDS}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* 2026-12-18: Archived, pinned at the foot of the list's room (in the
          app's sidebar: just above the line over the icons). Last, so the
          drop box and the note above point down at it. */}
      {archived && onBringBack ? (
        <ArchivedFold
          folders={searching ? filterFolders(archived, query) : archived}
          total={archivedCount(archived)}
          forceOpen={searching}
          selectedId={selectedId}
          onSelect={onSelect}
          onBringBack={onBringBack}
          onDelete={onDelete}
          openRequest={showArchived}
          drop={dropTarget}
          dropOver={dropOver}
        />
      ) : null}

      {/* v1.530.0: the coding tools running elsewhere (Claude Code, Codex),
          to watch beside the IJ harness; absent when there are none. */}
      <OtherToolChats
        mode="code"
        className="max-h-[45%] min-w-0 shrink-0 overflow-y-auto border-t hairline pt-1"
      />
      <DockPart
        info={{ key: "terminals", label: "Terminals", icon: SquareTerminal, ...terminalsDock(terminals) }}
        empty={terminals.length === 0}
        inline={(list) => (
          <div className="max-h-[40%] shrink-0 overflow-y-auto border-t hairline pt-2">
            <h3 className="flex min-w-0 items-center gap-1.5 px-2 text-[12px] font-medium text-zinc-400">
              <SquareTerminal size={12} aria-hidden className="shrink-0" />
              <span className="min-w-0 flex-1 truncate">Terminals</span>
            </h3>
            {list}
          </div>
        )}
      >
      <section data-testid="harness-terminals" aria-label="Terminals" className="space-y-0.5">
        {terminals.length === 0 ? (
          <p className="px-2 text-[12px] text-zinc-600">No terminals open.</p>
        ) : (
          terminals.map((t) => {
            const word = stateWord(t.state);
            return (
              <button
                key={t.id}
                type="button"
                data-testid={`harness-terminal-row-${t.id}`}
                onClick={() => {
                  closeDock();
                  onOpenTerminal(t.id);
                }}
                title={t.cwd ? `${t.label} · ${t.cwd} · open in Build` : `${t.label} · open in Build`}
                className={`${ROW} text-zinc-300 hover:bg-white/[0.04] hover:text-zinc-100`}
              >
                <PaneDot state={t.state} />
                <span className="min-w-0 flex-1 truncate">{t.label}</span>
                {word ? <span className="shrink-0 text-[11px] text-zinc-600">{word}</span> : null}
              </button>
            );
          })
        )}
      </section>
      </DockPart>
    </nav>
  );
}
