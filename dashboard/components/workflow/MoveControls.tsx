"use client";

// The keyboard's way to make the moves a drag makes (idea 09, phase 09-b):
// in a step's panel, and in an If's or a For each's, Move earlier / Move
// later inside its box, Take it out of the box, and Put it inside another
// box's list. Every press goes through the canvas's ONE move
// (moves.moveNode); what may move where is `moves.moveChoices`.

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
        <select
          aria-label="Put it inside"
          value=""
          onChange={(e) => {
            const pick = into.find((c) => c.key === e.target.value);
            if (pick) onMove(pick.place);
          }}
          className="field"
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
      )}
      <p className="text-[11px] text-zinc-500">Or drag it on the canvas, into a box or out of one.</p>
    </div>
  );
}
