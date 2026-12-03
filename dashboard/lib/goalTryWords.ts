/**
 * Leap 08-b: what a goal's try was asked, in the goal's own words.
 *
 * A goal's try is asked its goal's words (the contract and "Done when")
 * followed by the parts the daemon adds BY CODE for the model: on a later try
 * the checkpoint block (the previous try's session id and iteration, the
 * ledger's files, the previous try's report: goal_list.PROGRESS_TITLE), then
 * the goal's list block (its counts, the next items fenced as data, and how
 * to work them with the list tools) and the standing instruction
 * (goals/goal_list.list_block, LIST_TITLE, LIST_INSTRUCTION). Those parts are
 * the model's, not the owner's: they name a session by its id, the list
 * tools by their ids and hold the data-fence words. The list itself is shown
 * on the try's run page by its own panel, as **The goal's list**
 * (VOCABULARY.md).
 *
 * So wherever a try's task is shown as words (the run page's title and
 * Summary, the runs list, the board), it is shown without those parts: the
 * same rule the daemon's own `goal_list.shown_task` applies (the daemon
 * already sends a goal's try in those words; this is the page's own guard).
 * The strings are pinned equal to the Python ones (leap-08b-goal-try-words
 * test). No imports, so any surface may use it.
 */

/** The list block's heading in a try's task (goals/goal_list.LIST_TITLE). */
export const GOAL_LIST_TITLE = "## The goal's list (kept from one try to the next)";

/** The checkpoint block's heading on a later try (goal_list.PROGRESS_TITLE). */
export const GOAL_PROGRESS_TITLE = "## Progress so far (deterministic checkpoint)";

/** The standing instruction a try's task ends with (goal_list.LIST_INSTRUCTION). */
export const GOAL_LIST_INSTRUCTION =
  "Take the next items from the list. Add what you find. Report what remains.";

/**
 * H-3 (fix 2): what a goal's try says where Continue, Run again and "Re-run
 * the N failed items" would be (goal_list.GOAL_TRY_DOORS_WORDS, pinned equal).
 * A goal's list is worked only by the goal's own tries: each checks the
 * goal's budget before it starts, reads the list as it is now and counts what
 * it spends on the goal. So those doors are not offered on a goal's try (the
 * daemon refuses them in these words too). The words hold whatever the
 * goal's state (active, paused at its budget, finished, deleted): they promise
 * no button, only where goals are (H-3 review).
 */
export const GOAL_TRY_DOORS_WORDS =
  "This run is one try of a goal: only the goal's own tries go on with its list. Goals are on Autonomy.";

/** Where the goal's Run now lives (the goal's own report links there too). */
export const GOAL_TRY_DOORS_HREF = "/autonomy";

/** H-3: is this run one try of a goal (its origin `goal:<id>`: a try, a
 *  rehearsal of one, an older follow-up of one)? goal_list.goal_of_origin's
 *  twin. Pure. */
export function isGoalTry(origin: string | null | undefined): boolean {
  const text = (origin ?? "").trim();
  return text.startsWith("goal:") && text.length > "goal:".length;
}

/** Where `heading` starts a line of `text` (0 for its very start), or -1. */
function lineStart(text: string, heading: string): number {
  let at = text.indexOf(heading);
  while (at > 0 && text.charAt(at - 1) !== "\n") at = text.indexOf(heading, at + 1);
  return at;
}

/**
 * A task without the parts a goal's try carries for the model: everything
 * from the checkpoint block's heading (after the goal's words) or the list
 * block's heading, whichever comes first at the start of a line, on (that
 * holds the standing instruction too); else the standing instruction when
 * the task ends with it (a try composed with no list). Any other task is
 * returned as it is. Pure.
 */
export function withoutGoalList(task: string | null | undefined): string {
  const text = (task ?? "").replace(/\r\n/g, "\n");
  const progress = lineStart(text, GOAL_PROGRESS_TITLE);
  const list = lineStart(text, GOAL_LIST_TITLE);
  const cuts = [progress > 0 ? progress : -1, list].filter((n) => n >= 0);
  if (cuts.length) return text.slice(0, Math.min(...cuts)).trimEnd();
  const trimmed = text.trimEnd();
  if (trimmed.endsWith(GOAL_LIST_INSTRUCTION)) {
    return trimmed.slice(0, trimmed.length - GOAL_LIST_INSTRUCTION.length).trimEnd();
  }
  return text;
}
