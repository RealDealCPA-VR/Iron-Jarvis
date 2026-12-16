/**
 * The owner (2026-12-16): Chat › Code's folders "should be collapsible", and
 * old sessions easy to manage. Each folder heading folds its sessions away
 * with one press; the choice is kept in this browser per folder (a folder
 * starts OPEN: its sessions are what the list is for). Folded, the heading
 * says what it holds, so a fold hides nothing silently. An open folder shows
 * its newest sessions and a "Show N more" press; a session that is working,
 * needs you or is open is always shown.
 */
import { useCallback, useEffect, useState } from "react";

export const HARNESS_FOLDER_FOLDS_KEY = "ij_harness_folder_folds";

/** How many sessions an open folder shows before "Show N more". */
export const FOLDER_SHOWS = 5;

/** The fold key of the "No folder" group (a path is never empty). */
export const NO_FOLDER_KEY = "\u0000no-folder";

export function readFoldedFolders(): string[] {
  try {
    const v: unknown = JSON.parse(window.localStorage.getItem(HARNESS_FOLDER_FOLDS_KEY) || "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeFoldedFolders(keys: string[]): void {
  try {
    window.localStorage.setItem(HARNESS_FOLDER_FOLDS_KEY, JSON.stringify(keys));
  } catch {
    // Storage is a convenience: without it every folder starts open.
  }
}

/** `[folded keys, toggle(key)]`: starts with none folded (the server render
 *  and the first paint agree), then takes the owner's kept choices. */
export function useFolderFolds(): [ReadonlySet<string>, (key: string) => void] {
  const [folded, setFolded] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(() => {
    setFolded(new Set(readFoldedFolders()));
  }, []);
  const toggle = useCallback((key: string) => {
    setFolded((was) => {
      const next = new Set(was);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      writeFoldedFolders([...next]);
      return next;
    });
  }, []);
  return [folded, toggle];
}

interface FoldSession {
  id: string;
  running: boolean;
  waiting: boolean;
}

/** What a folded folder's heading says: how many need you, else how many are
 *  working, else how many sessions it holds. */
export function foldedFolderNote(sessions: readonly Pick<FoldSession, "running" | "waiting">[]): string {
  const needs = sessions.filter((s) => s.waiting).length;
  if (needs > 0) return `${needs} needs you`;
  const working = sessions.filter((s) => s.running).length;
  if (working > 0) return `${working} working`;
  return String(sessions.length);
}

/** The sessions an open folder shows (newest first, as given): the first
 *  `limit`, plus any later one that is working, needs you or is `keep` (the
 *  one open). `hidden` is how many are left for "Show N more". */
export function sessionsShown<T extends FoldSession>(
  sessions: readonly T[],
  limit: number,
  keep: (id: string) => boolean,
): { shown: T[]; hidden: number } {
  const shown = sessions.filter((s, i) => i < limit || s.running || s.waiting || keep(s.id));
  return { shown, hidden: sessions.length - shown.length };
}
