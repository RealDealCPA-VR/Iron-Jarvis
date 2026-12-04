/**
 * Leap 06-c: what a rule, schedule or goal Jarvis made in chat waits for.
 * The daemon composes the words (tools/rehearse_first.py); this file only
 * whitelists the row's `rehearse` field and holds the three fixed words
 * (VOCABULARY.md).
 */

export const READY_WORDS = "Ready to rehearse";
export const KEEP_WITHOUT_WORDS = "Keep it without rehearsing";
export const CHANGED_WORDS = "Changed since rehearsal";

export interface RehearseView {
  /** "live" | "rehearse_first" | "rehearse_next". */
  mode: string;
  /** What it waits for ("" when it runs for real). */
  words: string;
  /** What it does was edited after a kept rehearsal. */
  changed: boolean;
}

export function decodeRehearseView(raw: unknown): RehearseView | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const mode = r.mode === "rehearse_first" || r.mode === "rehearse_next" ? r.mode : "live";
  return {
    mode,
    words: typeof r.words === "string" ? r.words.trim().slice(0, 400) : "",
    changed: r.changed === true,
  };
}
