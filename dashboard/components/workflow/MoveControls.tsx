"use client";

// The keyboard's way to make the moves a drag makes (idea 09, phase 09-b):
// in a step's panel, and in an If's or a For each's, Move earlier / Move
// later inside its box, Take it out of the box, and Put it inside another
// box's list. Every press goes through the canvas's ONE move
// (moves.moveNode); what may move where is `moves.moveChoices`.
//
// The list only CHOOSES; the button beside it moves (09-b review). In
// Chromium on Windows (the desktop app) an arrow key on a closed, focused
// list changes its value at once, so a list that moved on change would move
// the step each time a keyboard user looked through it.

import { useState } from "react";
import { ArrowLeft, ArrowRight, LogOut } from "lucide-react";
import type { MoveChoices, Place } from "./moves";
import { WF_GHOST_SM, WF_LABEL } from "./calm";

export function MoveControls({
  choices,
  onMove,
}: {
  choices: MoveChoices;
  onMove: (place: Place) => void;
}) {
  const { earlier, later, out, into } = choices;
  const [picked, setPicked] = useState("");
  // A choice that is no longer offered (the step moved, a box went) is none.
  const pick = into.find((c) => c.key === picked);
  if (!earlier && !later && !out && into.length === 0) return null;
  return (
    <div data-testid="move-controls" className="space-y-1.5">
      <span className={WF_LABEL}>Where it sits</span>
      {(earlier || later || out) && (
        <div className="flex flex-wrap gap-1">
          {earlier && (
            <button type="button" onClick={() => onMove(earlier)} className={WF_GHOST_SM}>
              <ArrowLeft size={13} /> Move earlier
            </button>
          )}
          {later && (
            <button type="button" onClick={() => onMove(later)} className={WF_GHOST_SM}>
              Move later <ArrowRight size={13} />
            </button>
          )}
          {out && (
            <button
              type="button"
              onClick={() => onMove(out.place)}
              title={`Take it out of “${out.boxName}”`}
              className={`${WF_GHOST_SM} min-w-0 max-w-full`}
            >
              <LogOut size={13} className="shrink-0" />
              <span className="truncate">Take it out of “{out.boxName}”</span>
            </button>
          )}
        </div>
      )}
      {into.length > 0 && (
        <div className="flex min-w-0 gap-1">
          <select
            aria-label="Put it inside"
            value={pick ? pick.key : ""}
            onChange={(e) => setPicked(e.target.value)}
            className="field min-w-0 flex-1"
          >
            <option value="" disabled>
              Put it inside…
            </option>
            {into.map((c) => (
              <option key={c.key} value={c.key}>
                {c.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={!pick}
            onClick={() => {
              if (!pick) return;
              setPicked("");
              onMove(pick.place);
            }}
            className={`${WF_GHOST_SM} shrink-0 disabled:opacity-40`}
          >
            Move it there
          </button>
        </div>
      )}
      <p className="text-[11px] text-zinc-500">Or drag it on the canvas, into a box or out of one.</p>
    </div>
  );
}
