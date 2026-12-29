"use client";

/**
 * THE SHEET CANVAS (next leaps 34-c): a workbook beside the chat, as cells.
 *
 * - Drawn from GET /documents/sheet as React elements (JSON in: the cells
 *   come through excel_read's reader, a formula's value worked out; nothing in
 *   a workbook runs). One sheet at a time; a workbook with several has a
 *   Sheet list.
 * - Select cells by pressing one and dragging (or Shift and press); the line
 *   under the sheet says what is selected ("Selected: 6 cells (B2:C4)") and
 *   the selection goes to lib/canvasSelection as `{path, sheet, range}`, read
 *   by the chat page when a message is sent: Jarvis then changes ONLY those
 *   cells (excel_edit with scope_range, proven by the daemon).
 * - Type into a cell: double-click it (on a phone, tap it twice); Enter or
 *   leaving it saves through POST /documents/sheet/edit with the sha256 the
 *   canvas showed when the typing began, so a workbook changed meanwhile is
 *   refused and what was typed can be copied. Escape puts it back. A formula
 *   is typed with "=", as in Excel.
 * - A workbook open in Excel says "Open in Excel: change it there." and takes
 *   no typing; a workbook holding what this canvas cannot keep (a chart, a
 *   picture, a pivot table…) says so and takes none either.
 * - Versions: the same line, list, Compare and "Restore this version" as the
 *   document canvas (CanvasVersionBar).
 * - Light on the PC: nothing runs on a timer. It reads the workbook when it
 *   opens and when Iron Jarvis says it has a new version; after an Undo it
 *   reads only the version list (the file's sha256) and the sheet again only
 *   when the file changed. A workbook too big to change here is shown as it
 *   is, with one line saying so (`locked`), and takes no typing.
 * - At 390 px the grid scrolls inside its own box; nothing else pans.
 */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { ExternalLink, Loader2, Sheet, X } from "lucide-react";
import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import {
  cellName,
  cellsWords,
  clearCanvasSelection,
  inRange,
  rangeOf,
  samePath,
  setCanvasSelection,
  type CellAt,
} from "@/lib/canvasSelection";
import { ErrorNote, LoaderInline } from "@/components/ui";
import { VersionCompare } from "./CanvasVersions";
import { VersionBar, useVersionCompare } from "./CanvasVersionBar";
import {
  COPY_TYPED,
  DOUBLE_TAP_MS,
  DOUBLE_TAP_PX,
  SAVING_WORDS,
  TYPE_CELL_HINT,
  errorWords,
  type CanvasListing,
  type CanvasVersion,
} from "./DocCanvas";

export type SheetView = {
  kind: "sheet";
  path: string;
  name: string;
  sha256: string;
  sheets: string[];
  sheet: string;
  rows: (string | number | boolean | null)[][];
  first_row: number;
  first_col: number;
  columns: string[];
  formulas: Record<string, string>;
  max_row: number;
  max_col: number;
  truncated: boolean;
  locked: string;
  too_big?: boolean;
  open_in_excel?: boolean;
  version?: number;
};

export const CELLS_HINT = "Ask in the chat to change only these cells.";
export const OPEN_IN_EXCEL_LINE = "Open in Excel: change it there.";
export const SHEET_LABEL = "Sheet";
export const UNREADABLE = "That file could not be read.";

/** What the daemon sent, if it is a sheet the grid can draw (else null: the
 *  canvas says the file could not be read, never a broken page). */
export function asSheetView(x: unknown): SheetView | null {
  const v = x as Partial<SheetView> | null;
  if (!v || typeof v !== "object") return null;
  if (!Array.isArray(v.rows) || !v.rows.every(Array.isArray) || !Array.isArray(v.columns)) return null;
  if (!Array.isArray(v.sheets) || typeof v.sheet !== "string" || typeof v.sha256 !== "string") return null;
  if (typeof v.first_row !== "number" || typeof v.first_col !== "number") return null;
  return { ...(v as SheetView), formulas: v.formulas && typeof v.formulas === "object" ? v.formulas : {} };
}

/** "Showing the first 200 rows and 40 columns of 1,200 rows and 52 columns." */
export function shownWords(v: SheetView): string {
  const rows = v.rows.length;
  const cols = v.columns.length;
  return `Showing the first ${rows.toLocaleString("en-US")} rows and ${cols} columns of ${v.max_row.toLocaleString(
    "en-US",
  )} rows and ${v.max_col} columns. Ask in the chat about the rest.`;
}

const NUM = new Intl.NumberFormat("en-US", { maximumFractionDigits: 10 });

/** A cell's value as the grid shows it. */
export function shownValue(v: string | number | boolean | null | undefined): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  if (typeof v === "number") return NUM.format(v);
  return v;
}

/** What a cell holds as it is typed: its formula, else its value as written. */
export function cellText(view: SheetView, at: CellAt): string {
  const name = cellName(at.row, at.col);
  if (view.formulas[name]) return view.formulas[name];
  const v = view.rows[at.row - view.first_row]?.[at.col - view.first_col];
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  return String(v);
}

export function SheetCanvas({ path, onClose }: { path: string; onClose: () => void }) {
  const [view, setView] = useState<SheetView | null>(null);
  const [listing, setListing] = useState<CanvasListing | null>(null);
  const [viewing, setViewing] = useState<CanvasVersion | null>(null);
  const [viewView, setViewView] = useState<SheetView | null>(null);
  const [error, setError] = useState("");
  const [anchor, setAnchor] = useState<CellAt | null>(null);
  const [focus, setFocus] = useState<CellAt | null>(null);
  const [typing, setTyping] = useState<CellAt | null>(null);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [opening, setOpening] = useState(false);
  const [sheets, setSheets] = useState<string[]>([]);
  const [selectedSheet, setSelectedSheet] = useState("");
  const [typeError, setTypeError] = useState<{ words: string; text: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const dragRef = useRef(false);
  const startRef = useRef<{ before: string; sha: string; sheet: string } | null>(null);
  const savingRef = useRef(false);
  const restoringRef = useRef(false);
  const openingRef = useRef(false);
  const mountedRef = useRef(true);
  const pathGenRef = useRef(0);
  const prevPathRef = useRef(path);
  const loadSeqRef = useRef(0);
  const versionSeqRef = useRef(0);
  const requestedSheetRef = useRef("");
  const cancelRef = useRef(false);
  const typingRef = useRef<CellAt | null>(null);
  typingRef.current = typing;
  const pendingReloadRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      pathGenRef.current += 1;
      loadSeqRef.current += 1;
      versionSeqRef.current += 1;
    };
  }, []);
  useEffect(() => {
    if (prevPathRef.current === path) return;
    prevPathRef.current = path;
    pathGenRef.current += 1;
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
  const { compare, setCompare, comparing, compareAt } = useVersionCompare(path, listing, setError);

  const load = useCallback(
    async (sheet?: string) => {
      const seq = ++loadSeqRef.current;
      versionSeqRef.current += 1;
      const targetSheet = sheet ?? "";
      requestedSheetRef.current = targetSheet;
      if (targetSheet) setSelectedSheet(targetSheet);
      if (targetSheet && targetSheet !== sheetRef.current) {
        setView(null);
        setViewing(null);
        setViewView(null);
        setAnchor(null);
        setFocus(null);
      }
      setError("");
      try {
        const q = encodeURIComponent(path);
        const s = targetSheet ? `&sheet=${encodeURIComponent(targetSheet)}` : "";
        const [got, l] = await Promise.all([
          get<unknown>(`/documents/sheet?path=${q}${s}`),
          get<CanvasListing>(`/documents/versions?path=${q}`).catch(() => null),
        ]);
        if (!mountedRef.current || seq !== loadSeqRef.current) return;
        const v = asSheetView(got);
        if (!v) throw new Error(UNREADABLE);
        setView(v);
        setSheets(v.sheets);
        setSelectedSheet(v.sheet);
        requestedSheetRef.current = v.sheet;
        setListing(l);
        setViewing(null);
        setViewView(null);
        setAnchor(null);
        setFocus(null);
      } catch (e) {
        if (!mountedRef.current || seq !== loadSeqRef.current) return;
        if (targetSheet && targetSheet !== sheetRef.current) setView(null);
        setError(errorWords(e));
      }
    },
    [path],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const sheetRef = useRef("");
  sheetRef.current = view?.sheet ?? "";
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const hasViewRef = useRef(false);
  hasViewRef.current = view !== null;
  const errorRef = useRef("");
  errorRef.current = error;
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (!hasViewRef.current && errorRef.current) {
      void load(requestedSheetRef.current || undefined);
    }
  }, [epoch, load]);
  const shaRef = useRef("");
  shaRef.current = view?.sha256 ?? "";
  // The version list carries the file's sha256: the sheet itself is read
  // again only when the file changed (34-c review, light on the PC).
  const reloadIfChanged = useCallback(async () => {
    const mine = pathGenRef.current;
    try {
      const l = await get<CanvasListing>(`/documents/versions?path=${encodeURIComponent(path)}`);
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      if (typeof l?.current_sha256 === "string" && l.current_sha256 === shaRef.current) setListing(l);
      else await load(sheetRef.current);
    } catch {
      /* the next open reads it again */
    }
  }, [path, load]);

  // A new version of THIS workbook, or an Undo anywhere: read it again (never
  // under the caret: a change that arrives while typing waits for the save).
  const { events } = useEvents(5, { types: ["document.version", "action.reverted"] });
  const newest = events[0];
  const seenRef = useRef<string | null>(null);
  useEffect(() => {
    if (!newest || newest.id === seenRef.current) return;
    seenRef.current = newest.id;
    const mine = newest.type === "document.version" && samePath(String(newest.payload?.path ?? ""), path);
    if (typingRef.current && (mine || newest.type === "action.reverted")) {
      pendingReloadRef.current = true;
      return;
    }
    if (newest.type === "action.reverted") void reloadIfChanged();
    else if (mine) void load(sheetRef.current);
  }, [newest, path, load, reloadIfChanged]);

  // What the chat sends: the selected cells, only while the workbook itself
  // (not an earlier version) is shown.
  useEffect(() => {
    setCanvasSelection(
      view && !viewing && anchor && focus
        ? { path, block_ids: [], text: "", sha256: view.sha256, sheet: view.sheet, range: rangeOf(anchor, focus) }
        : null,
    );
  }, [view, viewing, anchor, focus, path]);
  useEffect(() => () => clearCanvasSelection(path), [path]);

  useEffect(() => {
    const up = () => {
      dragRef.current = false;
    };
    window.addEventListener("pointerup", up);
    return () => window.removeEventListener("pointerup", up);
  }, []);

  const shown = viewing ? viewView : view;
  const canType = !!view && !viewing && !view.open_in_excel && !view.locked && !saving;

  function pressCell(e: ReactPointerEvent<HTMLElement>, at: CellAt) {
    if (typing) return;
    if (e.shiftKey && anchor) {
      setFocus(at);
      return;
    }
    if (e.pointerType !== "touch") dragRef.current = true;
    setAnchor(at);
    setFocus(at);
    setTypeError(null);
  }

  function overCell(at: CellAt) {
    if (dragRef.current) setFocus(at);
  }

  function beginTyping(at: CellAt) {
    if (!canType || !view) return;
    startRef.current = { before: cellText(view, at), sha: view.sha256, sheet: view.sheet };
    cancelRef.current = false;
    setTypeError(null);
    setCopied(false);
    setAnchor(at);
    setFocus(at);
    setDraft(startRef.current.before);
    setTyping(at);
  }

  // Two taps on the same cell on a phone type too (a phone's browser may send
  // no double-click for them).
  const lastTapRef = useRef<{ key: string; at: number; x: number; y: number } | null>(null);
  function tapCell(e: ReactPointerEvent<HTMLElement>, at: CellAt) {
    if (e.pointerType !== "touch") return;
    const key = cellName(at.row, at.col);
    const last = lastTapRef.current;
    if (
      last && last.key === key && e.timeStamp - last.at <= DOUBLE_TAP_MS &&
      Math.abs(e.clientX - last.x) <= DOUBLE_TAP_PX && Math.abs(e.clientY - last.y) <= DOUBLE_TAP_PX
    ) {
      lastTapRef.current = null;
      if (!typingRef.current) beginTyping(at);
      return;
    }
    lastTapRef.current = { key, at: e.timeStamp, x: e.clientX, y: e.clientY };
  }

  function stopTyping() {
    setTyping(null);
    if (pendingReloadRef.current) {
      pendingReloadRef.current = false;
      void load(sheetRef.current);
    }
  }

  async function saveTyping() {
    const at = typingRef.current;
    const start = startRef.current;
    if (!at || !start || savingRef.current) return;
    if (cancelRef.current) {
      cancelRef.current = false;
      stopTyping();
      return;
    }
    if (draft === start.before) {
      stopTyping();
      return;
    }
    const mine = pathGenRef.current;
    const savePath = path;
    savingRef.current = true;
    setSaving(true);
    try {
      await post("/documents/sheet/edit", {
        path: savePath,
        sheet: start.sheet,
        cell: cellName(at.row, at.col),
        text: draft,
        base_sha256: start.sha,
      });
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      pendingReloadRef.current = false;
      setTyping(null);
      await load(start.sheet);
    } catch (e) {
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      setTypeError({ words: errorWords(e), text: draft });
      setTyping(null);
      if ((e instanceof ApiError && e.status === 409) || pendingReloadRef.current) {
        pendingReloadRef.current = false;
        await load(start.sheet);
      }
    } finally {
      if (pathGenRef.current === mine) {
        savingRef.current = false;
        if (mountedRef.current) setSaving(false);
      }
    }
  }

  function typingKeys(e: ReactKeyboardEvent<HTMLInputElement>) {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      e.preventDefault();
      cancelRef.current = true;
      e.currentTarget.blur();
      if (cancelRef.current) {
        cancelRef.current = false;
        stopTyping();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      e.currentTarget.blur();
    }
  }

  async function copyTyped() {
    if (!typeError) return;
    try {
      await navigator.clipboard.writeText(typeError.text);
      setCopied(true);
    } catch {
      /* the words stay on screen until dismissed */
    }
  }

  async function showVersion(i: number) {
    const seq = ++versionSeqRef.current;
    const versions = Array.isArray(listing?.versions) ? listing.versions : [];
    const v = versions[i];
    setAnchor(null);
    setFocus(null);
    if (!v || (listing && v.n === listing.current_n)) {
      setViewing(null);
      setViewView(null);
      return;
    }
    try {
      const s = view?.sheet ? `?sheet=${encodeURIComponent(view.sheet)}` : "";
      const got = asSheetView(await get<unknown>(`/documents/versions/${encodeURIComponent(v.id)}/sheet${s}`));
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      if (!got) throw new Error(UNREADABLE);
      setViewView(got);
      setViewing(v);
    } catch (e) {
      if (!mountedRef.current || seq !== versionSeqRef.current) return;
      setError(errorWords(e));
    }
  }

  async function restore(v: CanvasVersion | null) {
    if (!v || restoringRef.current) return;
    const mine = pathGenRef.current;
    restoringRef.current = true;
    setRestoring(true);
    try {
      await post(`/documents/versions/${encodeURIComponent(v.id)}/restore`, {});
      if (!mountedRef.current || pathGenRef.current !== mine) return;
      await load(sheetRef.current);
    } catch (e) {
      if (mountedRef.current && pathGenRef.current === mine) setError(errorWords(e));
    } finally {
      if (pathGenRef.current === mine) {
        restoringRef.current = false;
        if (mountedRef.current) setRestoring(false);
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

  const oneCell = anchor && focus && anchor.row === focus.row && anchor.col === focus.col;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2" data-testid="sheet-canvas">
      <div className="flex shrink-0 flex-wrap items-center gap-2 rounded-xl border border-white/[0.06] bg-ink-850/60 px-3 py-2">
        <Sheet size={13} className="shrink-0 text-accent-soft/80" aria-hidden="true" />
        <span className="min-w-[9rem] flex-1 truncate text-[12px] text-zinc-200" title={path}>
          {name}
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => void openNative()}
            disabled={opening}
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200 disabled:opacity-50"
          >
            {opening ? <Loader2 size={12} className="animate-spin" /> : <ExternalLink size={12} />}
            Open in Excel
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

      <VersionBar
        listing={listing}
        viewing={viewing}
        busy={restoring || comparing || saving}
        restoring={restoring}
        onShow={(i) => void showVersion(i)}
        onCompare={(i) => void compareAt(i)}
        onRestore={(v) => void restore(v)}
      />

      {sheets.length > 1 && !viewing && (
        <label className="flex shrink-0 items-center gap-2 px-1 text-[12px] text-zinc-400">
          {SHEET_LABEL}
          <select
            value={selectedSheet || view?.sheet || sheets[0]}
            onChange={(e) => void load(e.target.value)}
            disabled={!!typing || saving}
            className="min-w-0 max-w-full rounded-md border border-white/[0.08] bg-ink-850 px-2 py-1 text-[12px] text-zinc-200"
          >
            {sheets.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
      )}

      {view?.open_in_excel && !viewing && (
        <p className="shrink-0 px-1 text-[12px] text-zinc-400" data-testid="sheet-open-in-excel">
          {OPEN_IN_EXCEL_LINE}
        </p>
      )}
      {view?.locked && !viewing && (
        <p className="shrink-0 px-1 text-[12px] text-zinc-400" data-testid="sheet-locked">
          {view.locked}
        </p>
      )}
      {error && (
        <ErrorNote>
          {!view ? (
            <span className="flex flex-wrap items-center gap-2">
              <span>{error}</span>
              <button
                type="button"
                onClick={() => void load(selectedSheet || undefined)}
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
        <div className="shrink-0 rounded-xl border border-tone-danger/30 bg-tone-danger/10 px-3 py-2 text-[12px] text-zinc-200" data-testid="sheet-type-error">
          <p>{typeError.words}</p>
          <button
            type="button"
            onClick={() => void copyTyped()}
            className="mt-1 rounded-md px-1.5 py-0.5 text-[12px] text-accent-soft hover:bg-white/[0.06]"
          >
            {copied ? "Copied" : COPY_TYPED}
          </button>
        </div>
      )}

      {compare ? (
        <VersionCompare
          title={compare.title}
          lines={compare.lines}
          cut={compare.cut}
          otherChanged={compare.other}
          onBack={() => setCompare(null)}
        />
      ) : !shown ? (
        !error && <LoaderInline label="Reading the workbook…" />
      ) : (
        <div className="min-h-0 flex-1 overflow-auto rounded-xl border border-white/[0.06]" data-testid="sheet-grid">
          <table className="border-collapse select-none text-[12px]" role="grid" aria-label={shown.sheet}>
            <thead>
              <tr>
                <th className="sticky left-0 top-0 z-20 min-w-[2.5rem] border-b border-r border-white/[0.08] bg-ink-850 px-2 py-1" />
                {shown.columns.map((c) => (
                  <th
                    key={c}
                    scope="col"
                    className="sticky top-0 z-10 min-w-[5.5rem] border-b border-r border-white/[0.08] bg-ink-850 px-2 py-1 text-center font-medium text-zinc-500"
                  >
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.rows.map((row, ri) => {
                const r = shown.first_row + ri;
                return (
                  <tr key={r}>
                    <th
                      scope="row"
                      className="sticky left-0 z-10 border-b border-r border-white/[0.08] bg-ink-850 px-2 py-1 text-right font-medium text-zinc-500"
                    >
                      {r}
                    </th>
                    {shown.columns.map((_c, ci) => {
                      const at = { row: r, col: shown.first_col + ci };
                      const key = cellName(at.row, at.col);
                      const v = row[ci];
                      const picked = !viewing && anchor && focus && inRange(at, anchor, focus);
                      const isTyping = typing && typing.row === at.row && typing.col === at.col;
                      return (
                        <td
                          key={key}
                          role="gridcell"
                          aria-selected={picked ? true : undefined}
                          data-cell={key}
                          title={shown.formulas[key] || undefined}
                          onPointerDown={(e) => {
                            pressCell(e, at);
                            tapCell(e, at);
                          }}
                          onPointerEnter={() => overCell(at)}
                          onDoubleClick={() => beginTyping(at)}
                          className={`h-7 max-w-[16rem] touch-manipulation truncate border-b border-r border-white/[0.06] px-2 py-1 ${
                            typeof v === "number" ? "text-right tabular-nums" : "text-left"
                          } ${picked ? "bg-accent/15 text-zinc-100" : "text-zinc-300"}`}
                        >
                          {isTyping ? (
                            <input
                              autoFocus
                              aria-label="Type here"
                              value={draft}
                              disabled={saving}
                              onChange={(e) => setDraft(e.target.value)}
                              onBlur={() => void saveTyping()}
                              onKeyDown={typingKeys}
                              className="w-full min-w-[5rem] rounded-sm bg-ink-900 px-1 text-[12px] text-zinc-100 outline outline-1 outline-accent"
                            />
                          ) : (
                            shownValue(v)
                          )}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {shown?.truncated && !compare && (
        <p className="shrink-0 px-1 text-[11px] text-zinc-500" data-testid="sheet-truncated">
          {shownWords(shown)}
        </p>
      )}
      {saving && <p className="shrink-0 px-1 text-[12px] text-zinc-400">{SAVING_WORDS}</p>}
      {anchor && focus && !viewing && !compare && (
        <div className="flex shrink-0 flex-wrap items-center gap-2 px-1 text-[12px] text-zinc-400" data-testid="sheet-selection">
          <span>
            Selected: {cellsWords(anchor, focus)}. {CELLS_HINT}
            {oneCell && canType && !typing ? ` ${TYPE_CELL_HINT}` : ""}
          </span>
          <button
            type="button"
            onClick={() => {
              setAnchor(null);
              setFocus(null);
            }}
            className="rounded-md px-1.5 py-0.5 text-[12px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-200"
          >
            Clear
          </button>
        </div>
      )}
    </div>
  );
}
