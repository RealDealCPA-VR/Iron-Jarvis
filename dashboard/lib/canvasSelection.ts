/**
 * THE CANVAS SELECTION (next leaps 34-a): the part of a document the user
 * selected on the canvas beside the chat (components/canvas/DocCanvas).
 *
 * - The canvas writes it here as the user selects; the chat page never
 *   subscribes to this store (the composer-store rule, as lib/excelNow): it
 *   reads `canvasForSend()` at the moment a message goes out and sends it as
 *   `canvas`. The daemon reads the selected blocks from the FILE, says them to
 *   the model as data, and arms the change that touches only that part.
 * - A selection is block ids (`p:3`, `t:1`, `l:4-9`), the words highlighted
 *   and the file's sha256 the canvas showed, so a change to a file that moved
 *   on since is refused instead of landing on the wrong part.
 */

export type CanvasSelection = {
  path: string;
  block_ids: string[];
  text: string;
  sha256: string;
  /** 34-c: cells selected on the sheet canvas: the sheet and the range ("B2:D5"). */
  sheet?: string;
  range?: string;
  /** 34-c: the chart on the canvas was selected. */
  chart?: boolean;
};

/** The daemon's bounds (daemon/schemas.CanvasSelection): cut, never refused. */
export const CANVAS_MAX_IDS = 50;
export const CANVAS_MAX_TEXT = 4_000;

/** A block id the daemon accepts (documents/blocks.BLOCK_ID_RX). */
export const BLOCK_ID = /^(?:[ptx]:[1-9]\d{0,5}|l:[1-9]\d{0,6}-[1-9]\d{0,6})$/;
/** 34-c: a range the daemon accepts (chat_turn._SHEET_RANGE_RX), and its bounds. */
export const RANGE = /^[A-Z]{1,3}[1-9]\d{0,6}(?::[A-Z]{1,3}[1-9]\d{0,6})?$/;
export const CANVAS_MAX_SHEET = 100;

let current: CanvasSelection | null = null;

export function setCanvasSelection(sel: CanvasSelection | null): void {
  if (sel && sel.path && sel.range && RANGE.test(sel.range)) {
    // 34-c: cells of a workbook.
    current = {
      path: sel.path,
      block_ids: [],
      text: sel.text.slice(0, CANVAS_MAX_TEXT),
      sha256: sel.sha256,
      sheet: (sel.sheet ?? "").slice(0, CANVAS_MAX_SHEET),
      range: sel.range,
    };
    return;
  }
  if (sel && sel.path && sel.chart === true) {
    // 34-c: the chart on the canvas.
    current = { path: sel.path, block_ids: [], text: "", sha256: sel.sha256, chart: true };
    return;
  }
  if (!sel || !sel.path || !sel.block_ids.length) {
    current = null;
    return;
  }
  current = {
    path: sel.path,
    block_ids: sel.block_ids.filter((b) => BLOCK_ID.test(b)).slice(0, CANVAS_MAX_IDS),
    text: sel.text.slice(0, CANVAS_MAX_TEXT),
    sha256: sel.sha256,
  };
  if (!current.block_ids.length) current = null;
}

/** Clear it, but only when it is still this file's (a canvas closing must not
 *  clear the selection a newer canvas just made). */
export function clearCanvasSelection(path?: string): void {
  if (!path || current?.path === path) current = null;
}

/** What a message carries: the selection, or null. */
export function canvasForSend(): CanvasSelection | null {
  return current ? { ...current, block_ids: [...current.block_ids] } : null;
}

/** Tests only: back to a fresh window. */
export function resetCanvasSelectionForTests(): void {
  current = null;
}

/** A block as the canvas draws it (GET /documents/blocks). */
export type CanvasBlock = {
  id: string;
  type: string;
  text?: string;
  style?: string;
  level?: number;
  list?: boolean;
  runs?: { t: string; b?: boolean; i?: boolean; u?: boolean }[];
  rows?: string[][];
  cut?: boolean;
  locked?: string;
  /** Idea 30-c: a markdown block's text with the figures Iron Jarvis wrote
   *  linked (GET /documents/blocks; never in code). */
  linked?: string;
};

/** The block ids a highlighted range touches, in document order: every block
 *  from the one holding its start to the one holding its end. `order` is the
 *  canvas's block ids in order; `from`/`to` the ids at the two ends. */
export function blocksBetween(order: string[], from: string, to: string): string[] {
  const a = order.indexOf(from);
  const b = order.indexOf(to);
  if (a < 0 || b < 0) return [];
  const [lo, hi] = a <= b ? [a, b] : [b, a];
  return order.slice(lo, hi + 1);
}

/** "1 table", "2 paragraphs", "1 table and 3 paragraphs", "4 lines" (markdown). */
export function selectionWords(ids: string[], blocks: CanvasBlock[]): string {
  const byId = new Map(blocks.map((b) => [b.id, b]));
  let tables = 0;
  let paras = 0;
  let other = 0;
  for (const id of ids) {
    const t = byId.get(id)?.type;
    if (t === "table") tables += 1;
    else if (t === "paragraph" || t === "heading" || t === "list" || t === "quote" || t === "code") paras += 1;
    else other += 1;
  }
  const part = (n: number, one: string, many: string) => (n ? `${n} ${n === 1 ? one : many}` : "");
  const bits = [part(tables, "table", "tables"), part(paras, "paragraph", "paragraphs"), part(other, "part", "parts")].filter(Boolean);
  if (!bits.length) return "nothing";
  return bits.length === 1 ? bits[0] : `${bits.slice(0, -1).join(", ")} and ${bits[bits.length - 1]}`;
}

/** 34-b: whether the user can type into this block of a file the canvas shows
 *  (a table: into its cells). A locked part, an earlier version and a Word
 *  document open in Word never are. */
export function canType(block: CanvasBlock, kind: "docx" | "md"): boolean {
  if (block.locked) return false;
  if (kind === "md") return true;
  return block.type === "paragraph" || block.type === "table";
}

/** Two paths name the same file (Windows: any case, either slash). */
export function samePath(a: string, b: string): boolean {
  const n = (s: string) => s.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  return !!a && !!b && n(a) === n(b);
}

/** 34-c: a workbook the sheet canvas opens. */
export function isSheetFile(path: string): boolean {
  return /\.(xlsx|xlsm)$/i.test(path);
}

/** 34-c: a chart saved as a file (`<name>.chart.json`). */
export function isChartFile(path: string): boolean {
  return /\.chart\.json$/i.test(path);
}

/** The canvas opens Word documents and markdown files (34-a), workbooks and
 *  saved charts (34-c). */
export function isCanvasFile(path: string): boolean {
  return /\.(docx|md|markdown)$/i.test(path) || isSheetFile(path) || isChartFile(path);
}

/** 34-c: a column's letters from its number (1 → A, 27 → AA). */
export function columnLetters(n: number): string {
  let out = "";
  let k = Math.max(1, Math.floor(n));
  while (k > 0) {
    const r = (k - 1) % 26;
    out = String.fromCharCode(65 + r) + out;
    k = Math.floor((k - 1) / 26);
  }
  return out;
}

/** 34-c: a cell's name from its row and column (both from 1): "B3". */
export function cellName(row: number, col: number): string {
  return `${columnLetters(col)}${row}`;
}

export type CellAt = { row: number; col: number };

/** 34-c: the range two cells span, corners in order ("B2:D5"; one cell, "B2"). */
export function rangeOf(a: CellAt, b: CellAt): string {
  const r1 = Math.min(a.row, b.row);
  const r2 = Math.max(a.row, b.row);
  const c1 = Math.min(a.col, b.col);
  const c2 = Math.max(a.col, b.col);
  const first = cellName(r1, c1);
  const last = cellName(r2, c2);
  return first === last ? first : `${first}:${last}`;
}

/** 34-c: whether a cell is inside the range two cells span. */
export function inRange(cell: CellAt, a: CellAt, b: CellAt): boolean {
  return (
    cell.row >= Math.min(a.row, b.row) &&
    cell.row <= Math.max(a.row, b.row) &&
    cell.col >= Math.min(a.col, b.col) &&
    cell.col <= Math.max(a.col, b.col)
  );
}

/** 34-c: "1 cell (B3)", "6 cells (B2:C4)". */
export function cellsWords(a: CellAt, b: CellAt): string {
  const n = (Math.abs(a.row - b.row) + 1) * (Math.abs(a.col - b.col) + 1);
  return `${n.toLocaleString("en-US")} ${n === 1 ? "cell" : "cells"} (${rangeOf(a, b)})`;
}
