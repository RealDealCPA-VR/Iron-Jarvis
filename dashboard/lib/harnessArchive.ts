/**
 * Easy archiving in Chat › Code's session list (the owner, 2026-12-17:
 * "it should be so straightforward that it is easily understood, but not so
 * cumbersome that it takes resources to display it").
 *
 *  - Every row and every folder heading has an Archive button that glows on
 *    hover (CSS `archive-glow` in app/globals.css: a transition, no loop).
 *  - Dragging a row or a folder heading shows one target at the foot of the
 *    list, "Drop here to archive"; it glows while something is over it.
 *  - After an archive from the list, a short note says where it went
 *    (Archived, at the foot of the list) with Show and Bring back, and the
 *    Archived heading glows once (`archive-landed`, a finite animation).
 *
 * The words and choices live here so they are tested without a page.
 * Archive MOVES a session (Bring back puts it back); a folder's working
 * sessions are never stopped by a drop or a folder press: they stay.
 */

/** The drag type a folder heading carries (a session row carries
 *  lib/codeSplit's SESSION_DRAG_TYPE, which the right edge's "open beside"
 *  also reads). */
export const FOLDER_DRAG_TYPE = "application/x-ironjarvis-folder";

/** How long the "Archived …" note stays (ms). */
export const ARCHIVED_NOTE_MS = 8000;

export interface ArchiveRow {
  id: string;
  title: string;
  running: boolean;
}

/** What is being dragged over the list: one session, or a whole folder. */
export type ArchiveDrag =
  | { kind: "session"; row: ArchiveRow }
  | { kind: "folder"; name: string; rows: ArchiveRow[] };

function sessions(n: number): string {
  return n === 1 ? "1 session" : `${n} sessions`;
}

/** The rows a drop or a press archives, and whether a working one is
 *  stopped first: a single session is (its words say so before the drop);
 *  a folder's working sessions stay where they are. */
export function archivePlan(drag: ArchiveDrag): { rows: ArchiveRow[]; stopWorking: boolean } {
  if (drag.kind === "session") return { rows: [drag.row], stopWorking: true };
  return { rows: drag.rows.filter((r) => !r.running), stopWorking: false };
}

/** What the drop target says while something is dragged. */
export function dropWords(drag: ArchiveDrag): string {
  if (drag.kind === "session") {
    return drag.row.running ? "Drop here to stop it and archive it" : "Drop here to archive";
  }
  const working = drag.rows.filter((r) => r.running).length;
  const quiet = drag.rows.length - working;
  if (quiet === 0) return working ? "Every session here is working, so none is archived" : "Nothing here to archive";
  const stay = working ? ` (${working} working ${working === 1 ? "stays" : "stay"})` : "";
  return `Drop here to archive ${sessions(quiet)}${stay}`;
}

/** A folder heading's Archive button: its name and its hover words. */
export function folderArchiveWords(name: string, rows: ArchiveRow[]): { label: string; title: string } {
  const working = rows.filter((r) => r.running).length;
  const quiet = rows.length - working;
  return {
    label: `Archive the sessions in ${name}`,
    title:
      quiet === 0
        ? "Every session here is working, so none is archived"
        : `Archive ${sessions(quiet)} in ${name}${working ? ` (${working} working ${working === 1 ? "stays" : "stay"})` : ""}. Bring back puts each back. You can also drag the folder to the foot of the list.`,
  };
}

/** A row's Archive button: hover words. */
export function rowArchiveTitle(running: boolean): string {
  return running
    ? "Stop what it is doing, then archive it. Bring back puts it back. You can also drag the row to the foot of the list."
    : "Archive: it moves to Archived at the foot of the list, and Bring back puts it back. You can also drag the row there.";
}

/** The note shown after an archive from the list: what moved, and where. */
export function archivedNoteWords(titles: string[]): { said: string; where: string } {
  const said = titles.length === 1 ? `Archived “${titles[0]}”.` : `Archived ${sessions(titles.length)}.`;
  const where = titles.length === 1 ? "It is in Archived, at the foot of this list." : "They are in Archived, at the foot of this list.";
  return { said, where };
}
