/**
 * "Sort this stack" for a FOLDER (idea 31, phase 31-b): the plan card's wire
 * shape, its WHITELIST decoder and the pure edits the card makes (a new
 * folder or name, leave a file where it is, keep a copy). The daemon's twin
 * is documents/folder_sort.py (`card_of`, the safety step) and
 * documents/files_move.py (the moves and their one Undo): it checks every
 * edit again before anything moves, so nothing here is trusted to keep a
 * file safe.
 *
 * The card rides the reply's `config_cards` (kind "folder_sort"), decoded by
 * lib/configCards, drawn by components/chat/FolderSortCard.
 */

import { decodeStackCard, type StackCard } from "./stackPlan";

export interface FolderRow {
  /** Where the file is now, inside the sorted folder ("old/a.pdf"). */
  from: string;
  /** Where it goes ("Bills/2026-03 Electricity bill.pdf"); `from` = it stays. */
  to: string;
  /** A copy of another file, set aside in Iron Jarvis's trash folder. */
  trash: boolean;
  /** The file it is the same as (a copy only). */
  same_as: string;
  /** The plan's few words of why (secret-masked by the daemon). */
  reason: string;
  /** Its words were read on this PC (false: placed by its name and type). */
  read: boolean;
}

export interface FolderOffer {
  /** Absolute, as the daemon gave it (sent back as is on the press). */
  path: string;
  rel: string;
  pages: number;
}

export interface FolderSortCard {
  kind: "folder_sort";
  plan_id: string;
  /** The sorted folder (absolute). */
  root: string;
  root_name: string;
  rows: FolderRow[];
  total: number;
  moves: number;
  duplicates: number;
  stays: number;
  /** Files that could not be read on this PC (they keep their names). */
  not_read: number;
  /** Files and folders left as they are (hidden, downloading, too deep, too many). */
  skipped: number;
  skipped_some: { rel: string; reason: string }[];
  /** Multi-page PDFs that may hold several documents (31-a on the press). */
  offers: FolderOffer[];
  applied: boolean;
  trash_dir: string;
  /** Set on the message by the card: the plans made for offered PDFs. */
  piles?: Record<string, StackCard>;
  undone?: boolean;
  /** What the Undo said. */
  undo_note?: string;
}

const PLAN_ID_RX = /^stk_[0-9a-f]{16}$/;
const MAX_ROWS = 400;

const str = (v: unknown, cap = 400): string => (typeof v === "string" ? v.slice(0, cap) : "");
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? Math.max(0, Math.floor(v)) : 0);

/** Keep a well-formed folder plan card; anything else is dropped (null). */
export function decodeFolderSortCard(raw: unknown): FolderSortCard | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (r.kind !== "folder_sort" || !PLAN_ID_RX.test(str(r.plan_id))) return null;
  const rows: FolderRow[] = [];
  for (const x of Array.isArray(r.rows) ? r.rows.slice(0, MAX_ROWS) : []) {
    if (!x || typeof x !== "object") continue;
    const o = x as Record<string, unknown>;
    const from = str(o.from, 1000);
    if (!from) continue;
    const trash = o.trash === true;
    rows.push({
      from,
      to: trash ? "" : str(o.to, 1000) || from,
      trash,
      same_as: str(o.same_as, 1000),
      reason: str(o.reason, 200),
      read: o.read !== false,
    });
  }
  if (!rows.length) return null;
  const offers: FolderOffer[] = [];
  for (const x of Array.isArray(r.offers) ? r.offers.slice(0, 5) : []) {
    if (!x || typeof x !== "object") continue;
    const o = x as Record<string, unknown>;
    if (str(o.path, 1000) && num(o.pages) >= 2) offers.push({ path: str(o.path, 1000), rel: str(o.rel, 1000), pages: num(o.pages) });
  }
  const piles: Record<string, StackCard> = {};
  if (r.piles && typeof r.piles === "object") {
    for (const [k, v] of Object.entries(r.piles as Record<string, unknown>).slice(0, 5)) {
      const card = decodeStackCard(v);
      if (card && offers.some((o) => o.path === k)) piles[k] = card;
    }
  }
  const skippedSome = (Array.isArray(r.skipped_some) ? r.skipped_some.slice(0, 5) : []).flatMap((x) => {
    if (!x || typeof x !== "object") return [];
    const o = x as Record<string, unknown>;
    return str(o.rel) ? [{ rel: str(o.rel, 300), reason: str(o.reason, 200) }] : [];
  });
  const t = totals(rows);
  return {
    kind: "folder_sort",
    plan_id: str(r.plan_id),
    root: str(r.root, 1000),
    root_name: str(r.root_name, 200) || "this folder",
    rows,
    ...t,
    not_read: num(r.not_read),
    skipped: num(r.skipped),
    skipped_some: skippedSome,
    offers,
    applied: r.applied === true,
    trash_dir: str(r.trash_dir, 1000),
    ...(Object.keys(piles).length ? { piles } : {}),
    ...(r.undone === true ? { undone: true } : {}),
    ...(str(r.undo_note) ? { undo_note: str(r.undo_note, 600) } : {}),
  };
}

/** The counts a list of rows gives (the daemon's `folder_sort.totals`). */
export function totals(rows: FolderRow[]): { total: number; moves: number; duplicates: number; stays: number } {
  const duplicates = rows.filter((r) => r.trash).length;
  const moves = rows.filter((r) => !r.trash && r.to !== r.from).length;
  return { total: rows.length, moves, duplicates, stays: rows.length - moves - duplicates };
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** "40 files · 36 to move · 2 copies set aside · 2 stay". */
export function folderSummary(rows: FolderRow[]): string {
  const t = totals(rows);
  const bits = [plural(t.total, "file", "files")];
  if (t.moves) bits.push(`${t.moves} to move`);
  if (t.duplicates) bits.push(`${plural(t.duplicates, "copy", "copies")} set aside`);
  if (t.stays) bits.push(`${t.stays} ${t.stays === 1 ? "stays" : "stay"}`);
  return bits.join(" · ");
}

/** "a/b/c.pdf" → ["a/b", "c.pdf"]; a file in the sorted folder itself → ["", name]. */
export function splitPlace(rel: string): [string, string] {
  const at = rel.lastIndexOf("/");
  return at < 0 ? ["", rel] : [rel.slice(0, at), rel.slice(at + 1)];
}

/** A folder and name the user typed, as one place ("" folder = the sorted folder). */
export function joinPlace(folder: string, name: string): string {
  const f = folder.trim().replace(/[\\/]+/g, "/").replace(/^\/+|\/+$/g, "");
  const n = name.trim();
  return f ? `${f}/${n}` : n;
}

/** Leave a file where it is (a copy: keep it). */
export function leaveHere(rows: FolderRow[], from: string): FolderRow[] {
  return rows.map((r) => (r.from === from ? { ...r, to: r.from, trash: false } : r));
}

/** A new place for one file. An empty name keeps its old one. */
export function placeAt(rows: FolderRow[], from: string, folder: string, name: string): FolderRow[] {
  return rows.map((r) => {
    if (r.from !== from) return r;
    const keep = splitPlace(r.from)[1];
    return { ...r, to: joinPlace(folder, name.trim() || keep), trash: false };
  });
}

/** What Confirm sends: only the rows the user changed (by `from`). */
export function moveBody(rows: FolderRow[], plan: FolderRow[]): { rows?: { from: string; to: string; trash: boolean }[] } {
  const was = new Map(plan.map((r) => [r.from, r]));
  const changed = rows
    .filter((r) => {
      const p = was.get(r.from);
      return !p || p.to !== r.to || p.trash !== r.trash;
    })
    .map((r) => ({ from: r.from, to: r.trash ? "" : r.to, trash: r.trash }));
  return changed.length ? { rows: changed } : {};
}

/** The line under a moved card's heading. */
export function movedWords(card: Pick<FolderSortCard, "rows" | "root_name">): string {
  const t = totals(card.rows);
  const head = t.moves ? `Moved ${plural(t.moves, "file", "files")}` : "Moved no files";
  const aside = t.duplicates ? ` and set aside ${plural(t.duplicates, "copy", "copies")}` : "";
  return `${head}${aside} in ${card.root_name}`;
}

/** The Undo's own sentence (the daemon says it in the card's words). */
export function folderUndoNote(output: unknown): string {
  if (typeof output !== "string") return "";
  const text = output.trim();
  return /^Put back /.test(text) ? text.slice(0, 600) : "";
}
