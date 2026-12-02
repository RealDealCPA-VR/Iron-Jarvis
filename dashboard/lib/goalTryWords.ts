/**
 * Leap 08-b: what a goal's try was asked, in the goal's own words.
 *
 * A goal's try is asked its goal's words ("Done when", and the progress so
 * far) followed by two parts the daemon adds BY CODE for the model: the
 * goal's list block (its counts, the next items fenced as data, and how to
 * work them with the list tools) and the standing instruction
 * (goals/goal_list.list_block, LIST_TITLE, LIST_INSTRUCTION). Those parts are
 * the model's, not the owner's: they name the list tools by their ids and
 * hold the data-fence words. The list itself is shown on the try's run page
 * by its own panel, as **The goal's list** (VOCABULARY.md).
 *
 * So wherever a try's task is shown as words (the run page's title and
 * Summary, the runs list, the board), it is shown without those parts: the
 * same rule the daemon's own `goal_list.own_words` applies. The two strings
 * are pinned equal to the Python ones (leap-08b-goal-try-words test). No
 * imports, so any surface may use it.
 */

/** The list block's heading in a try's task (goals/goal_list.LIST_TITLE). */
export const GOAL_LIST_TITLE = "## The goal's list (kept from one try to the next)";

/** The standing instruction a try's task ends with (goal_list.LIST_INSTRUCTION). */
export const GOAL_LIST_INSTRUCTION =
  "Take the next items from the list. Add what you find. Report what remains.";

/**
 * A task without the parts a goal's try carries for the model: everything
 * from the list block's heading (at the start of a line) on, which holds the
 * standing instruction too; else the standing instruction when the task ends
 * with it (a try composed with no list). Any other task is returned as it
 * is. Pure.
 */
export function withoutGoalList(task: string | null | undefined): string {
  const text = (task ?? "").replace(/\r\n/g, "\n");
  let at = text.indexOf(GOAL_LIST_TITLE);
  while (at > 0 && text.charAt(at - 1) !== "\n") at = text.indexOf(GOAL_LIST_TITLE, at + 1);
  if (at >= 0) return text.slice(0, at).trimEnd();
  const trimmed = text.trimEnd();
  if (trimmed.endsWith(GOAL_LIST_INSTRUCTION)) {
    return trimmed.slice(0, trimmed.length - GOAL_LIST_INSTRUCTION.length).trimEnd();
  }
  return text;
}
