"use client";

import { Children, isValidElement, useEffect, useRef, useState, type ReactNode } from "react";
import { get, post } from "@/lib/api";
import { EXCEL_SHOW_FAILED } from "@/lib/excelCellLink";
import {
  atOf,
  excelTargetOf,
  FILE_CHANGED,
  FILE_GONE,
  HOW_WORKED_OUT,
  isCalc,
  marksForFigure,
  markWhere,
  NO_RECORD_WORDS,
  openPlace,
  openWorking,
  PLACE_FAILED,
  placeWords,
  readFromWords,
  SHOW_PLACE_TITLE,
  workingWords,
  type SourceHref,
  type SourceMark,
} from "@/lib/sourceLink";

/** v1.710.0 (30-b): show a cell of a workbook open in Excel. "" when it was
 *  shown, else the words why not. */
export async function showCellInExcel(mark: SourceMark): Promise<string> {
  const target = excelTargetOf(mark);
  if (!target) return EXCEL_SHOW_FAILED;
  try {
    await post("/excel/live/goto", target);
    return "";
  } catch (e) {
    return e instanceof Error && e.message ? e.message : EXCEL_SHOW_FAILED;
  }
}

/** The words a link shows (its children as text). */
function textOf(node: ReactNode): string {
  let out = "";
  Children.forEach(node, (child) => {
    if (typeof child === "string" || typeof child === "number") out += String(child);
    else if (isValidElement<{ children?: ReactNode }>(child)) out += textOf(child.props.children);
  });
  return out;
}

/**
 * A figure in a reply, drawn as a press that shows where it was read
 * (v1.549.0, idea 30-a, lib/sourceLink.ts). It looks like a link because it
 * reads as one; it is a button because it opens no page.
 *
 * - A figure with a record: GET /sources/<ids>, then the file opens beside
 *   the chat at that page, line or cell (over the chat on a phone). Several
 *   places: a short chooser, one quiet button per place. Where nothing opens
 *   the file (a page without the preview), the place is said in words.
 * - A figure with no record (D-30.1): a faint dotted line; its press says
 *   so. Nothing is fetched.
 * - Only a record whose value IS the figure's opens (a link whose words say
 *   another number opens nothing and says there is no record).
 *
 * The status line is always mounted so a screen reader hears the words.
 *
 * `tone` "page" (idea 30-c): drawn on a white page (a document Iron Jarvis
 * wrote, in the preview or on the canvas), in a darker blue that reads there.
 */
export function SourceLink({
  target,
  children,
  tone,
}: {
  target: SourceHref;
  children?: ReactNode;
  tone?: "page";
}) {
  const [busy, setBusy] = useState(false);
  const [words, setWords] = useState("");
  const [choices, setChoices] = useState<SourceMark[]>([]);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  async function show(mark: SourceMark, alreadyLocked = false) {
    if (isCalc(mark)) {
      // v1.710.0 (30-b): a figure Jarvis worked out opens "How this was
      // worked out" beside the chat; elsewhere it is said in words.
      setChoices([]);
      setWords(openWorking(mark) ? "" : workingWords(mark));
      return;
    }
    if (excelTargetOf(mark)) {
      // A cell of a workbook open in Excel: shown there, nothing opens here.
      if (!alreadyLocked) {
        if (busyRef.current) return;
        busyRef.current = true;
        setBusy(true);
      }
      setChoices([]);
      setWords("");
      try {
        const msg = await showCellInExcel(mark);
        if (mountedRef.current) setWords(msg);
      } finally {
        if (!alreadyLocked) {
          busyRef.current = false;
          if (mountedRef.current) setBusy(false);
        }
      }
      return;
    }
    const at = atOf(mark);
    const note = !mark.present ? FILE_GONE : mark.changed ? FILE_CHANGED : "";
    const opened = mark.present && openPlace(mark.path, at);
    setChoices([]);
    if (opened) {
      setWords(note);
      return;
    }
    const where = readFromWords(at, mark.name);
    setWords([where, mark.context ? `“${mark.context}”` : "", note].filter(Boolean).join(" "));
  }

  async function press() {
    if (target.none) {
      setWords((w) => (w ? "" : NO_RECORD_WORDS));
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setWords("");
    try {
      const res = await get<{ marks: SourceMark[] }>(
        `/sources/${target.ids.map(encodeURIComponent).join(",")}`,
      );
      if (!mountedRef.current) return;
      // Only a record of the figure's own value opens: a link whose words
      // say another number opens nothing (the daemon never makes one).
      const marks = marksForFigure(textOf(children), res.marks ?? []);
      if (marks.length === 1) await show(marks[0], true);
      else if (marks.length > 1) setChoices(marks);
      else setWords(NO_RECORD_WORDS);
    } catch (e) {
      if (mountedRef.current) setWords(e instanceof Error && e.message ? e.message : PLACE_FAILED);
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }

  if (target.none) {
    return (
      <>
        <button
          type="button"
          onClick={press}
          data-testid="source-link-none"
          aria-expanded={words ? true : false}
          className="inline text-inherit underline decoration-zinc-500/60 decoration-dotted underline-offset-2 hover:decoration-zinc-300"
        >
          {children}
        </button>
        <span role="status" data-testid="source-link-note" className={words ? "ml-1 text-xs text-zinc-400" : "sr-only"}>
          {words}
        </span>
      </>
    );
  }

  return (
    <>
      <button
        type="button"
        onClick={() => void press()}
        title={SHOW_PLACE_TITLE}
        data-testid="source-link"
        aria-busy={busy}
        className={
          tone === "page"
            ? "inline text-sky-700 underline decoration-sky-700/40 underline-offset-2 transition-colors hover:decoration-sky-700"
            : "inline text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:decoration-accent"
        }
      >
        {children}
      </button>
      {choices.length > 1 && (
        <span data-testid="source-link-choices" className="ml-1 inline-flex flex-wrap gap-x-2 text-xs text-zinc-400">
          <span>In {choices.length} places:</span>
          {choices.map((m) => (
            <button
              key={m.id}
              type="button"
              disabled={busy}
              onClick={() => void show(m)}
              className="text-accent-soft underline decoration-accent/30 underline-offset-2 hover:decoration-accent disabled:opacity-50"
            >
              {isCalc(m) ? HOW_WORKED_OUT : excelTargetOf(m) ? markWhere(m) : `${m.name}, ${placeWords(atOf(m))}`}
            </button>
          ))}
        </span>
      )}
      <span
        role="status"
        data-testid="source-link-note"
        className={words ? `ml-1 text-xs ${tone === "page" ? "text-zinc-600" : "text-zinc-400"}` : "sr-only"}
      >
        {words}
      </span>
    </>
  );
}
