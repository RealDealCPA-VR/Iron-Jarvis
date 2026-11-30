/**
 * WORD, RIGHT NOW (idea 32, phase 32-a): the "In front" line above the chat's
 * message box names the document open in Word too, beside Excel's workbook
 * (lib/excelNow.ts).
 *
 * - /health says whether Word is running at all (`word_open`), so nothing is
 *   asked while it is not.
 * - GET /office/live/now answers Excel, Word and PowerPoint from ONE short-lived
 *   helper on this PC: NAMES ONLY (the document's name and how many words are
 *   selected), never the words themselves. Read at Excel's pace: when the
 *   window gains focus and on a press, never on a timer.
 * - The ONE switch "Use it in this chat" (lib/excelNow) covers both: nothing
 *   reaches a model until the user turns it on. The window opened by "Open
 *   beside Excel" starts on for Excel only; Word's name waits for a press. Then each message carries the
 *   document's name as `office_now`, and the daemon lets that turn look at the
 *   open document (and ask before changing it).
 *
 * The page never subscribes to this store: it reads `officeNowForSend()` at
 * the moment a message goes out (the composer-store rule).
 */

import { excelUseByUser } from "@/lib/excelNow";

export type WordNow = {
  open: boolean;
  document: string;
  words: number;
  unsaved: boolean;
  others: number;
  busy: string;
};

export const WORD_OFF_LINE = "Word is open";
export const WORD_ON_LEAD = "Working with Word";
export const IN_FRONT_USE_TITLE =
  "Jarvis may look at what is open in Excel and Word to answer in this chat, and asks before any change. What it reads goes to the model that answers.";

const NOT_OPEN: WordNow = { open: false, document: "", words: 0, unsaved: false, others: 0, busy: "" };

function text(v: unknown, cap: number): string {
  return typeof v === "string" ? v.slice(0, cap) : "";
}

function count(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.min(Math.floor(v), 999_999) : 0;
}

/** The daemon's Word answer, whitelisted. Anything unexpected reads as not open. */
export function decodeWordNow(raw: unknown): WordNow {
  if (!raw || typeof raw !== "object") return NOT_OPEN;
  const r = raw as Record<string, unknown>;
  if (r.open !== true) return { ...NOT_OPEN, busy: text(r.busy, 300) };
  const document = text(r.document, 260);
  if (!document) return NOT_OPEN;
  return { open: true, document, words: count(r.words), unsaved: r.unsaved === true, others: count(r.others), busy: "" };
}

/** "6 words selected" (the only selection a message ever carries), or "". */
export function wordSelectionWords(now: WordNow): string {
  return now.words > 0 ? `${now.words} word${now.words === 1 ? "" : "s"} selected` : "";
}

/** "6 words selected in Letter.docx", or the name alone. */
export function wordNowWords(now: WordNow): string {
  const sel = wordSelectionWords(now);
  return sel ? `${sel} in ${now.document}` : now.document;
}

// ------------------------------------------------------------------ store --
let current: WordNow = NOT_OPEN;

export function noteWordNow(now: WordNow): void {
  current = now;
}

/** What a message carries: the document's name (and the words-selected
 *  count), only while the user switched "Use it in this chat" on BY THEIR OWN
 *  PRESS (the window beside Excel turns it on by itself for Excel alone) AND
 *  Word showed a document at the last read. */
export function officeNowForSend(): { word: { document: string; selection: string } } | null {
  if (!excelUseByUser() || !current.open) return null;
  return { word: { document: current.document, selection: wordSelectionWords(current) } };
}

/** Tests only: back to a fresh window. */
export function resetOfficeNowForTests(): void {
  current = NOT_OPEN;
}
