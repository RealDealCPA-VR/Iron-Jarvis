/**
 * Leap 08-c — a goal wakes when something relevant happens, and stays quiet
 * otherwise. The words the daemon composes for a goal's card (`goal.wake`,
 * `goals/wake.state_words`) and the one press that changes when it tells
 * you: "Tell me less" (only when it finishes or needs you) and back, "Tell me
 * when something changes" (`POST /goals/{id}/tell`, recorded with its Undo,
 * `POST /undo/{action_id}`).
 */

import { post } from "@/lib/api";

/** The goal's wake, as `GET /goals` serves it (every line already in words). */
export interface GoalWake {
  /** "Wakes when an email arrives that mentions “invoice”." ("" = nothing). */
  words?: string;
  on?: { kind: string; match?: string; url?: string }[];
  /** "Woke 40 times, ran 6." ("" until it first woke). */
  counts_words?: string;
  /** Why its last try did not tell you, in words: it found nothing new, it
   *  already told you 3 times today, or (H-12) you asked it to tell you
   *  less ("" when it told you, or reports to no chat). */
  quiet_words?: string;
  quiet_at?: string;
  /** Its gap between tries grew after tries that found nothing new. */
  widened_words?: string;
  /** "on_change" or "less". */
  tell?: string;
  tell_words?: string;
  /** A watched page that could not be read last time, in words. */
  page_problem?: string;
}

export const TELL_ME_LESS = "Tell me less";
export const TELL_ME_CHANGES = "Tell me when something changes";
export const TOLD_LESS = "It will tell you less.";
export const TOLD_CHANGES = "It will tell you when something changes.";
export const WAKES_WHEN = "Wakes when";

export type Tell = "on_change" | "less";

/** The other setting: the one press offers it. */
export function otherTell(tell: string | null | undefined): Tell {
  return tell === "less" ? "on_change" : "less";
}

/** The press's label for a goal whose setting is `tell` now. */
export function tellPressLabel(tell: string | null | undefined): string {
  return otherTell(tell) === "less" ? TELL_ME_LESS : TELL_ME_CHANGES;
}

/** Change when a goal tells you. Returns the setting it had and the Undo id. */
export async function setGoalTell(
  goalId: string,
  tell: Tell,
): Promise<{ previous: string; actionId: string | null }> {
  const res = await post<{ previous?: string; action_id?: string }>(
    `/goals/${encodeURIComponent(goalId)}/tell`,
    { tell },
  );
  return {
    previous: typeof res?.previous === "string" ? res.previous : "on_change",
    actionId: typeof res?.action_id === "string" && res.action_id ? res.action_id : null,
  };
}

/** Undo a change of when it tells you (the record of changes' own Undo). */
export async function undoGoalTell(actionId: string): Promise<void> {
  await post<unknown>(`/undo/${encodeURIComponent(actionId)}`, {});
}
