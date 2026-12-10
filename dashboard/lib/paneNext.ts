/**
 * Which pane an Iron Jarvis coding session opens on NEXT (v1.399.0, night
 * shift N2, moved here by next leaps 21-b so a page that only links to a
 * session can choose it without pulling the whole pane box in).
 *
 * The session's right panes (components/harness/HarnessPanes) read this key
 * when they mount; Last night's "Changes" and Improvements' "Review the
 * change" write it just before they open the session, so it opens on its
 * Changes pane (a live branch's Branch view: the branch's whole diff).
 */

export const PANE_NEXT_KEY = "ij.build.pane";

export function choosePaneNext(tab: string): void {
  try {
    window.localStorage.setItem(PANE_NEXT_KEY, tab);
  } catch {
    /* the session opens on its usual tab */
  }
}
