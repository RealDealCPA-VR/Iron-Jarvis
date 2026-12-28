"use client";

/**
 * Leap 06-c: one line on a rule's, schedule's, goal's or workflow's row
 * saying what it waits for ("Ready to rehearse · I will rehearse on the next
 * real one and show you before it goes live.", with a "Keep it without
 * rehearsing" text button), or "Changed since rehearsal" when what it does
 * was edited after a kept rehearsal. The words are the daemon's
 * (`rehearse` on each row, tools/rehearse_first.row_view). Nothing shows for
 * a row that runs for real and was not changed.
 */

import { useRef, useState } from "react";
import { post } from "@/lib/api";
import { decodeRehearseView, READY_WORDS, CHANGED_WORDS, KEEP_WITHOUT_WORDS } from "@/lib/rehearseFirst";

export function RehearseFirstLine({
  kind,
  id,
  raw,
  onChanged,
}: {
  kind: "rule" | "schedule" | "goal" | "workflow";
  id: string;
  /** The row's `rehearse` field, as the daemon sent it. */
  raw: unknown;
  /** Read the list again after Keep it without rehearsing. */
  onChanged?: () => void;
}) {
  const view = decodeRehearseView(raw);
  const busyRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!view || !id) return null;
  const waits = view.mode !== "live" && kind !== "workflow";
  if (!waits && !view.changed) return null;

  async function keep() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      await post("/rehearsals/live", { kind, id });
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : "That did not change. Try again.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <div data-testid={`rehearse-first-${kind}-${id}`} className="mt-1 text-[11px] text-zinc-400">
      {waits ? (
        <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-zinc-200">{READY_WORDS}</span>
          {view.words ? <span className="text-zinc-500">{view.words}</span> : null}
          <button
            type="button"
            onClick={() => void keep()}
            disabled={busy}
            className="text-zinc-400 underline-offset-2 hover:text-zinc-200 hover:underline disabled:opacity-50"
          >
            {KEEP_WITHOUT_WORDS}
          </button>
        </span>
      ) : (
        <span className="text-amber-300/80">{CHANGED_WORDS}</span>
      )}
      {error && (
        <span role="alert" className="ml-2 text-tone-danger">
          {error}
        </span>
      )}
    </div>
  );
}
