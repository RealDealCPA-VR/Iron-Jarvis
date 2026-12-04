/**
 * 22-c (R4.10): a failed check on a Build › Code session's pull request,
 * fixed by the same tool (the daemon's rules: src/iron_jarvis/hosted/ci_fix_app.py).
 *
 * The watch writes its lines as `notice` events with a `ci` mark:
 * `{kind, round, offer?, ask?}`. `offer` is the words **Fix it** sends as the
 * user's own ordinary message; `ask` = the newest failed-checks line asks,
 * ONCE, whether Iron Jarvis may fix them by itself from now on (the setting
 * `ci_autofix_build_code`: Yes and No are kept, with their Undo, through
 * `PUT /settings/values`).
 *
 * Dependency-free (the conversation and the page import it).
 */

/** What a watch line says about itself. */
export interface CiMark {
  /** The step: checks_failed, fix_started, review, pushed, side_branch,
   *  asking, stopped, gave_up, passing. */
  kind: string;
  round: number;
  /** The words Fix it sends ("" = nothing to press). */
  offer: string;
  /** The line asks the yes once (shown only while it was never answered). */
  ask: boolean;
}

function obj(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
}

/** A notice's `ci`, or null (any other notice). */
export function decodeCiMark(raw: unknown): CiMark | null {
  const r = obj(raw);
  const kind = r && typeof r.kind === "string" ? r.kind.trim().slice(0, 40) : "";
  if (!r || !kind) return null;
  const round = typeof r.round === "number" && Number.isFinite(r.round) && r.round > 0 ? Math.floor(r.round) : 0;
  return {
    kind,
    round,
    offer: typeof r.offer === "string" ? r.offer.slice(0, 2_000).trim() : "",
    ask: r.ask === true,
  };
}

/** The press on a failed-checks line. */
export const CI_FIX_IT = "Fix it";
export const CI_FIX_IT_TITLE = "Send the failed checks to this session's coding tool as your message";
/** The ask-once card (the master plan's calm note: it asks once before
 *  fixing by itself covers Build › Code). */
export const CI_ASK = "Fix failed checks in Build › Code by itself from now on?";
export const CI_ASK_DETAIL =
  "Only for sessions on their own branch. The session's coding tool fixes them (it uses your plan), Claude Code or Codex reviews each fix, and only an approved fix is pushed. You can change this in Settings.";
export const CI_YES = "Yes, fix them";
export const CI_NO = "No, ask me with Fix it";

/** What the page lets a watch line do (absent = nothing to press). */
export interface CiActions {
  /** Send the offer as the user's own message. */
  onFixIt: (text: string) => void;
  /** The ask-once answer. A problem's words, or null. */
  onAnswer: (yes: boolean) => Promise<string | null>;
  /** The yes was never given (the session's `ci_unset`). */
  unset: boolean;
  /** A reply runs now (nothing is offered meanwhile). */
  running: boolean;
}

/** Is THIS line's offer still worth a press? Only the newest watch line with
 *  an offer, while no reply runs and no message was sent after it (the
 *  user's own, or Iron Jarvis's fix). */
export function ciOfferLive(
  items: readonly { kind: string; ci?: CiMark | null }[],
  index: number,
  running: boolean,
): boolean {
  if (running) return false;
  const it = items[index];
  if (!it || it.kind !== "notice" || !it.ci?.offer) return false;
  for (let i = index + 1; i < items.length; i += 1) {
    const later = items[i];
    if (later.kind === "user") return false;
    if (later.kind === "notice" && later.ci) return false;
  }
  return true;
}
