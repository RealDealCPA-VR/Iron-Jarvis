/**
 * MERGE FROM ANYWHERE (25-c, R5.17 — the daemon's routes/merge_any.py and
 * settings/records_merge.py). The same preview and merge as Last night's
 * "Merge all that passed" (lib/nightLand), for ANY coding branch: a Chat ›
 * Code session's, a Build › Code session on its own branch, a session holding
 * a council's kept attempt — alone (the Branch view's "Merge into main…") or
 * with a night's passing tasks (chat's "merge last night's work").
 *
 * The first read is the PREVIEW (its commits, its files, a clash said before
 * any press); "Merge it" merges exactly that (the preview's id), in a copy of
 * the folder with the tests after each; the record and its Undo are Last
 * night's own (`readMerge`, `undoMerge`). Nothing is pushed (D-25.3).
 *
 * Words follow VOCABULARY.md: merge, Merged, clash; never land or green.
 */

import { get, post } from "@/lib/api";
import { BUILD_CODE_GIT, type GitRoot } from "@/lib/buildGit";
import { decodeLanding, decodeMerge, type Landing, type MergeRecord } from "@/lib/nightLand";

function rec(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

function str(v: unknown, cap = 500): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

function list(v: unknown): unknown[] {
  return Array.isArray(v) ? v : [];
}

/** A card the daemon would not merge, with why. */
export interface MergeRefused {
  card: string;
  why: string;
}

export interface MergeLook {
  night: string;
  landings: Landing[];
  refused: MergeRefused[];
  merges: MergeRecord[];
  emergencyStop: boolean;
}

function decodeRefused(raw: unknown): MergeRefused[] {
  return list(raw)
    .map(rec)
    .filter((x): x is Record<string, unknown> => x !== null)
    .map((x) => ({ card: str(x.card, 320), why: str(x.why, 600) }))
    .filter((x) => x.why);
}

export function decodeMergeLook(raw: unknown): MergeLook {
  const r = rec(raw);
  return {
    night: str(r?.night, 20),
    landings: list(r?.landings).map(decodeLanding).filter((l): l is Landing => l !== null),
    refused: decodeRefused(r?.refused),
    merges: list(r?.merges).map(decodeMerge).filter((m): m is MergeRecord => m !== null),
    emergencyStop: r?.emergency_stop === true,
  };
}

/** The board card of a coding session's own branch: Chat › Code's
 *  `code:<thread>`, Build › Code's `tool:<session>`. */
export function sessionCard(sessionId: string, root?: GitRoot): string {
  return `${root === BUILD_CODE_GIT ? "tool" : "code"}:${sessionId}`;
}

function query(cards: readonly string[], night = ""): string {
  const parts = cards.map((c) => `card=${encodeURIComponent(c)}`);
  if (night) parts.push(`night=${encodeURIComponent(night)}`);
  return parts.join("&");
}

/** The preview (git reads only; merges nothing). */
export async function readMergeLook(cards: readonly string[], night = ""): Promise<MergeLook> {
  return decodeMergeLook(await get<unknown>(`/build/merge?${query(cards, night)}`));
}

/** Review 6 of 25-c: a session's own merge records only (no git call),
 *  newest first: what its Branch view shows with its Undo in every state
 *  chat's words send the person there in (running, merged, stopped, undone,
 *  its copy of the folder removed). */
export async function readMergeRecords(cards: readonly string[]): Promise<MergeRecord[]> {
  const r = rec(await get<unknown>(`/build/merge?${query(cards)}&records=1`));
  return list(r?.merges).map(decodeMerge).filter((m): m is MergeRecord => m !== null);
}

/** "Merge it": exactly the preview's landing (its id). */
export async function startMergeAny(cards: readonly string[], previewId: string, night = ""): Promise<MergeRecord | null> {
  const r = rec(await post<unknown>("/build/merge", { cards: [...cards], night, preview_id: previewId }));
  return decodeMerge(r?.merge);
}

/** The approval card of chat's `night_land` (its card IS the preview): the
 *  landings a yes merges, what is not merged and why, and the line on
 *  pushing. null when the card is not a merge card. `nightLabel`: which night
 *  "last night" is ("Saturday, November 21": the newest night with a summary,
 *  however old), "" when no night is merged. */
export interface MergeAsk {
  nightLabel: string;
  landings: Landing[];
  refused: MergeRefused[];
  pushLine: string;
}

export function decodeMergeAsk(raw: unknown): MergeAsk | null {
  const r = rec(raw);
  if (!r || r.kind !== "merge") return null;
  const landings = list(r.landings).map(decodeLanding).filter((l): l is Landing => l !== null);
  if (!landings.length) return null;
  return {
    nightLabel: str(r.night_label, 80),
    landings,
    refused: decodeRefused(r.refused),
    pushLine: str(r.push_line, 200),
  };
}

/** Why the approval card of a merge asks (the card's one line). */
export const MERGE_CARD_WHY = "Allow once merges exactly this list, in a copy of the folder, with the tests after each.";
