"use client";

/**
 * Next leaps 03-d (build-out plan R5.2, idea 03): "Stop suggesting this
 * kind?", shown ONCE after the third No in a row to one kind of suggestion
 * noticed in your work (the reject route's `ask_stop`, decoded by
 * `lib/improvements.askStopOf`, which checks its Stop is that kind's OWN stop
 * route).
 *
 *   That is your third No in a row to work that did not finish.
 *   Stop suggesting this kind?   Stop suggesting this kind · Keep suggesting
 *
 * Stop presses `/notices/kinds/{kind}/stop` (that kind's switch off through
 * the one settings writer, with Undo); Keep suggesting presses nothing. Both
 * take the question away. Used where a No to such a suggestion is pressed on
 * a page: Improvements and the Autonomy page (the line under a chat reply has
 * its own, in its own type size: components/chat/WorkNotice).
 *
 * It is asked ONCE per run of Nos, so it must be seen: the page shows it
 * where the No was pressed, and it takes the focus when it appears (the
 * card that was answered is gone, so the focus had nowhere to be), which
 * also brings it into view and has a screen reader read it.
 */

import { useEffect, useRef, useState } from "react";
import { post } from "@/lib/api";
import { answerNote, TAKEN_OFF, type AskStop } from "@/lib/improvements";

const QUIET =
  "rounded-md px-2 py-1 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50 disabled:opacity-40";
const DID_NOT_WORK = "That did not work. Try again.";

export function AskStopLine({
  ask,
  onDone,
  onKeep,
}: {
  ask: AskStop;
  /** Stop went through: the route's own words. */
  onDone: (words: string) => void;
  /** The question goes (after Stop, too). */
  onKeep: () => void;
}) {
  const busyRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.focus();
  }, []);
  async function stop() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const answer = await post<unknown>(ask.stop.path, ask.stop.body);
      onKeep();
      onDone(answerNote(answer) || ask.stop.note || TAKEN_OFF);
    } catch (e) {
      setError(e instanceof Error && e.message ? e.message : DID_NOT_WORK);
      busyRef.current = false;
      setBusy(false);
    }
  }
  return (
    <div
      ref={box}
      tabIndex={-1}
      role="group"
      aria-label={ask.question}
      data-testid="improvements-ask-stop"
      className="min-w-0 space-y-1 rounded-lg border border-white/[0.06] px-3 py-2 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/50"
    >
      <p className="break-words text-[13px] text-zinc-200">
        {ask.why ? <span className="text-zinc-400">{ask.why + " "}</span> : null}
        {ask.question}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="improvements-ask-stop-yes"
          disabled={busy}
          title={ask.stop.note || undefined}
          onClick={() => void stop()}
          className={QUIET}
        >
          {ask.stop.label}
        </button>
        <button
          type="button"
          data-testid="improvements-ask-stop-keep"
          disabled={busy}
          onClick={onKeep}
          className={QUIET}
        >
          {ask.keepLabel}
        </button>
      </div>
      {error ? (
        <p role="alert" data-testid="improvements-ask-stop-refused" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}
