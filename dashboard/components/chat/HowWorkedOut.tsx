"use client";

import { useState } from "react";
import { ArrowLeft, X } from "lucide-react";
import { get } from "@/lib/api";
import { showCellInExcel } from "@/components/SourceLink";
import {
  atOf,
  calcOf,
  CLOSE_WORKING,
  excelTargetOf,
  FILE_CHANGED,
  FILE_GONE,
  HOW_WORKED_OUT,
  INPUT_NO_RECORD,
  isCalc,
  MADE_FROM,
  markWhere,
  openPlace,
  PLACE_FAILED,
  placeWords,
  SHOW_CELL,
  WORKED_OUT_TOO,
  WORKING_BACK,
  type SourceMark,
} from "@/lib/sourceLink";

/**
 * HOW A WORKED-OUT FIGURE WAS BUILT (v1.710.0, idea 30-b), in the chat's
 * side panel (over the chat on a phone).
 *
 * A figure Jarvis worked out (`calculate`, a workbook's own formula traced,
 * a sheet's sum) is recorded as a calculation with the marks of its inputs,
 * all written by code when the work was done (documents/sources.py). This
 * shows the calculation and, for each input, where it came from:
 *
 * - an input read from a file opens the file at its page, line or cell;
 * - a cell of a workbook open in Excel shows that cell in Excel;
 * - an input worked out itself opens its own calculation (Back returns);
 * - an input found in nothing read says there is no record of it.
 *
 * The figure's own cell, when it is one, can be shown too. Nothing is read
 * or changed. The status line is always mounted so a screen reader hears it.
 */
export function HowWorkedOut({ mark, onClose }: { mark: SourceMark; onClose: () => void }) {
  const [trail, setTrail] = useState<SourceMark[]>([mark]);
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const current = trail[trail.length - 1];
  const { label, expression, more } = calcOf(current);
  const ownCell = excelTargetOf(current) || (atOf(current).cell ? atOf(current) : null);

  async function openInput(m: SourceMark) {
    setWords("");
    if (isCalc(m)) {
      if (busy) return;
      setBusy(true);
      try {
        // An input worked out itself: its own inputs are asked for now.
        const res = await get<{ marks: SourceMark[] }>(`/sources/${m.id}`);
        const next = (res.marks ?? []).find((x) => x.id === m.id && isCalc(x));
        if (next) setTrail((t) => [...t, next]);
        else setWords(PLACE_FAILED);
      } catch (e) {
        setWords(e instanceof Error && e.message ? e.message : PLACE_FAILED);
      } finally {
        setBusy(false);
      }
      return;
    }
    if (excelTargetOf(m)) {
      setWords(await showCellInExcel(m));
      return;
    }
    if (!m.present) {
      setWords(FILE_GONE);
      return;
    }
    if (!openPlace(m.path, atOf(m))) setWords(`${markWhere(m)}.`);
  }

  async function showOwnCell() {
    setWords("");
    if (excelTargetOf(current)) {
      setWords(await showCellInExcel(current));
      return;
    }
    if (!current.present) {
      setWords(FILE_GONE);
      return;
    }
    if (!openPlace(current.path, atOf(current))) setWords(`${markWhere(current)}.`);
  }

  return (
    <section
      data-testid="how-worked-out"
      aria-label={HOW_WORKED_OUT}
      className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto rounded-xl border border-white/[0.06] bg-ink-850/60 px-3 py-3"
    >
      <div className="flex shrink-0 items-center gap-2">
        {trail.length > 1 && (
          <button
            type="button"
            onClick={() => {
              setWords("");
              setTrail((t) => t.slice(0, -1));
            }}
            data-testid="how-worked-out-back"
            className="inline-flex items-center gap-1 text-[11px] text-zinc-400 hover:text-zinc-200"
          >
            <ArrowLeft size={12} />
            {WORKING_BACK}
          </button>
        )}
        <p className="min-w-0 flex-1 truncate text-[11px] font-medium text-zinc-400">{HOW_WORKED_OUT}</p>
        <button
          type="button"
          onClick={onClose}
          title={CLOSE_WORKING}
          aria-label={CLOSE_WORKING}
          className="grid h-6 w-6 place-items-center rounded-md text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
        >
          <X size={14} />
        </button>
      </div>
      {label && <p className="break-words text-[13px] text-zinc-200">{label}</p>}
      {ownCell && (
        <button
          type="button"
          onClick={() => void showOwnCell()}
          data-testid="how-worked-out-cell"
          className="self-start text-left text-[12px] text-accent-soft underline decoration-accent/30 underline-offset-2 hover:decoration-accent"
        >
          {SHOW_CELL}: {markWhere(current)}
        </button>
      )}
      {current.changed && <p className="text-[12px] text-tone-warn">{FILE_CHANGED}</p>}
      <p data-testid="how-worked-out-sum" className="break-words font-mono text-[12px] leading-relaxed text-zinc-300">
        {expression && <>{expression} = </>}
        <mark className="rounded bg-accent/25 px-0.5 text-zinc-100">{current.shown}</mark>
      </p>
      <div className="min-w-0">
        <p className="mb-1 text-[11px] font-medium text-zinc-400">{MADE_FROM}</p>
        <ul data-testid="how-worked-out-inputs" className="flex flex-col gap-1.5">
          {(current.inputs ?? []).map((input, i) => (
            <li key={`${i}:${input.name}:${input.shown}`} className="min-w-0 text-[12px]">
              <span className="break-words font-mono text-zinc-200">
                {input.name ? `${input.name} = ${input.shown}` : input.shown}
              </span>
              {input.marks.length === 0 ? (
                <span className="ml-2 text-zinc-500">{INPUT_NO_RECORD}</span>
              ) : (
                input.marks.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => void openInput(m)}
                    data-testid="how-worked-out-input"
                    className="ml-2 break-words text-left text-accent-soft underline decoration-accent/30 underline-offset-2 hover:decoration-accent"
                  >
                    {isCalc(m) ? WORKED_OUT_TOO : m.name ? markWhere(m) : placeWords(atOf(m))}
                  </button>
                ))
              )}
            </li>
          ))}
        </ul>
        {more > 0 && <p className="mt-1 text-[11px] text-zinc-500">and {more} more</p>}
      </div>
      <p role="status" data-testid="how-worked-out-note" className={words ? "text-xs text-zinc-400" : "sr-only"}>
        {words}
      </p>
    </section>
  );
}
