/**
 * Next leaps 42-b: queued work goes to whichever computer is free.
 *
 * A queued task has "Where it may run": this PC (the default), this PC or a
 * named paired computer, or any of my computers. This PC goes first; while
 * it is busy, a paired computer that this PC put in the pool (the card's
 * switch "Send it my queued tasks when it is free", off at first) and that
 * has a free slot takes it. The row then says where it ran, and its answer
 * and files come home to it.
 *
 * The daemon side is `assignments/pool.py` (the words) and `POST
 * /assignments` `{where}` ("here", "any" or a computer's name). Pure helpers
 * only, no fetches (many test files mock lib/api.ts wholesale).
 */

/** The card's switch, word for word as the daemon says it
 *  (`assignments/pool.SEND_QUEUED_LABEL`; VOCABULARY.md). */
export const SEND_QUEUED_LABEL = "Send it my queued tasks when it is free";

/** Under the switch on the card. */
export function sendQueuedHint(name: string): string {
  return (
    `Off at first. While this PC is busy, a queued task that may run on ${name} goes there when ` +
    `${name} says it has a free slot (it needs “Send me tasks” on there). Iron Jarvis asks ${name} how ` +
    "busy it is only while such a task waits, at most every few minutes."
  );
}

/** The composer's chip. */
export const WHERE_LABEL = "Where it may run";
export const WHERE_HERE = "here";
export const WHERE_ANY = "any";

export interface WhereOption {
  value: string;
  label: string;
}

/** The choices: this PC, this PC or each paired computer, any of my
 *  computers. Only offered when a computer is paired. */
export function whereOptions(names: readonly string[]): WhereOption[] {
  const clean = names.map((n) => String(n || "").trim()).filter(Boolean);
  if (!clean.length) return [];
  return [
    { value: WHERE_HERE, label: "This PC" },
    ...clean.map((n) => ({ value: n, label: `This PC or ${n}` })),
    { value: WHERE_ANY, label: "Any of my computers" },
  ];
}

/** What the row says about where a queued task may run ("" for this PC). */
export function whereWords(
  where: string | undefined,
  whereName: string | undefined,
): string {
  const w = String(where || WHERE_HERE);
  if (w === WHERE_ANY) return "May run on any of your computers.";
  if (w.startsWith("peer:"))
    return `May run on this PC or ${whereName || "a paired computer"}.`;
  return "";
}

/** A row that went to another computer, after Cancel was pressed here:
 *  nothing stops it there (word for word as the daemon says it,
 *  `assignments/store.cancelled_here_words`; VOCABULARY.md). */
export function cancelledHereWords(name: string): string {
  const who = String(name || "").split(/\s+/).filter(Boolean).join(" ") || "The other computer";
  return `Cancelled here. ${who} may still finish it; its answer will not change this row.`;
}

/** The line on a row that went to another computer. A cancelled one says
 *  the other computer may still finish it, unless it was stopped THERE (its
 *  answer said so: "Stopped on desk."). */
export function ranOnWords(status: string, ranOn: string, lastError?: string | null): string {
  if (!ranOn) return "";
  if (status === "running") return `Running on ${ranOn}, as a task from this PC.`;
  if (status === "cancelled" && String(lastError || "") !== `Stopped on ${ranOn}.`)
    return cancelledHereWords(ranOn);
  return `Ran on ${ranOn}, as a task from this PC.`;
}

/** The lead of every held sentence of a task that may run elsewhere and
 *  waits for a free computer (`assignments/pool.BUSY_HERE`). */
export const BUSY_HERE = "this PC is busy";

/** "waiting" for a task that may run elsewhere and waits for a free computer
 *  (its sentence starts "this PC is busy"), "held" for every other hold
 *  (Emergency stop, an allowance: those never travel). */
export function heldLead(where: string | undefined, reason?: string | null): string {
  const w = String(where || WHERE_HERE);
  if (w === WHERE_HERE) return "held";
  return reason == null || String(reason).startsWith(BUSY_HERE) ? "waiting" : "held";
}
