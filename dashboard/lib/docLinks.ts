/**
 * Figures in a document Iron Jarvis wrote keep their links (idea 30, phase
 * 30-c, D-30.2). The links live in a file beside the document, never in it;
 * GET /documents/preview and GET /documents/blocks hand them over as `links`
 * (each checked against Iron Jarvis's record, for the file's bytes now), and
 * the preview and the canvas draw each one as the same press a figure in a
 * reply is (components/SourceLink).
 *
 * - A figure is drawn as a press only where the daemon placed it (its
 *   paragraph, table cell, sheet cell or line) and only as its whole number:
 *   "120" is never a press inside "1,120" or "120.5".
 * - In a markdown file the daemon writes the links into the text it hands
 *   over (`linked_content`, a block's `linked`), never in code; a figure link
 *   the FILE itself holds is drawn as plain words (a link opens only when the
 *   daemon gave its ids for this file).
 */
import { figureKey, parseSourceHref, type SourceHref } from "@/lib/sourceLink";

/** Where a figure sits in the document Iron Jarvis wrote. */
export interface DocLinkWhere {
  page?: number;
  line?: number;
  col?: number;
  paragraph?: number;
  table?: number;
  row?: number;
  sheet?: string;
  cell?: string;
}

/** One linked figure of a written document. */
export interface DocLink {
  shown: string;
  key: string;
  where: DocLinkWhere;
  ids: string[];
  /** The canvas block it sits in (GET /documents/blocks only). */
  block?: string;
}

/** A piece of text: words, or a figure to draw as a press. */
export type DocPiece = string | { text: string; ids: string[] };

function escapeRx(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** `text` cut into words and the figures of `links` (each found by its own
 *  words, whole, and only when those words are the figure's value). */
export function linkPieces(text: string, links: DocLink[]): DocPiece[] {
  if (!text || !links.length) return [text];
  const spans: { start: number; end: number; ids: string[] }[] = [];
  const seen = new Set<string>();
  for (const l of links) {
    if (!l.shown || !l.ids?.length || seen.has(l.shown) || figureKey(l.shown) !== l.key) continue;
    seen.add(l.shown);
    const rx = new RegExp(`(?<![\\d.,\\w])${escapeRx(l.shown)}(?![\\d\\w]|[.,]\\d)`, "g");
    for (let m = rx.exec(text); m; m = rx.exec(text)) {
      const start = m.index;
      const end = start + m[0].length;
      if (!spans.some((s) => start < s.end && end > s.start)) spans.push({ start, end, ids: l.ids });
    }
  }
  if (!spans.length) return [text];
  spans.sort((a, b) => a.start - b.start);
  const out: DocPiece[] = [];
  let last = 0;
  for (const s of spans) {
    if (s.start > last) out.push(text.slice(last, s.start));
    out.push({ text: text.slice(s.start, s.end), ids: s.ids });
    last = s.end;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** The links placed in one canvas block. */
export function linksInBlock(links: DocLink[] | undefined, block: string): DocLink[] {
  return (links ?? []).filter((l) => l.block === block);
}

/** The links of one table cell (1-based row and column). */
export function linksInCell(links: DocLink[], row: number, col: number): DocLink[] {
  return links.filter((l) => l.where.row === row && l.where.col === col);
}

/** "C7" for column 3, row 7. */
export function cellName(col: number, row: number): string {
  let s = "";
  let n = col;
  while (n > 0) {
    const r = (n - 1) % 26;
    s = String.fromCharCode(65 + r) + s;
    n = Math.floor((n - 1) / 26);
  }
  return `${s}${row}`;
}

/** The links of one cell of a sheet in the preview: a workbook's by sheet and
 *  cell, a CSV's by row and column. */
export function linksAtSheetCell(
  links: DocLink[] | undefined,
  sheet: string | undefined,
  row: number,
  col: number,
  csv: boolean,
): DocLink[] {
  const all = links ?? [];
  if (csv) return all.filter((l) => !l.where.sheet && l.where.row === row && l.where.col === col);
  const name = cellName(col, row);
  return all.filter((l) => l.where.cell === name && (!l.where.sheet || l.where.sheet === sheet));
}

/** The links of one line of a text file. */
export function linksAtLine(links: DocLink[] | undefined, line: number): DocLink[] {
  return (links ?? []).filter((l) => l.where.line === line && !l.where.page);
}

/** The ids the daemon gave for this document, each link's as one string. */
export function allowedIds(links: DocLink[] | undefined): Set<string> {
  return new Set((links ?? []).map((l) => l.ids.join(",")));
}

/** A markdown link in text the daemon linked: the figure link, when its ids
 *  are ones the daemon gave for this document; else null (drawn as words). */
export function allowedHref(href: string | undefined, allowed: Set<string>): SourceHref | null {
  const place = parseSourceHref(href);
  if (!place || place.none) return null;
  return allowed.has(place.ids.join(",")) ? place : null;
}

/** The figures of a page the preview draws as a picture or a frame (a Word
 *  page, a PDF), once each, in order: the line of presses under it. */
export function figuresOnce(links: DocLink[] | undefined): DocLink[] {
  const seen = new Set<string>();
  const out: DocLink[] = [];
  for (const l of links ?? []) {
    if (!l.shown || seen.has(l.shown)) continue;
    seen.add(l.shown);
    out.push(l);
  }
  return out;
}

/** The words of the line of presses under a Word page or a PDF. */
export const FIGURES_WITH_SOURCE = "Where its figures came from:";
