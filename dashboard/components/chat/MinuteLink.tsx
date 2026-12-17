"use client";

/**
 * A meeting's minute in a later chat's reply (idea 33, phase 33-c;
 * lib/meetingMinutes). Pressing "[01:10]" asks the recording's own record
 * (GET /documents/recording/{id}) where the recording is, then opens it
 * beside the chat playing from that second, as the recording's card does
 * (33-b). Where no panel answers (Quick Ask's window) it says where it
 * plays; a recording that is gone says so. It looks like a link because it
 * reads as one; it is a button because it opens no page.
 */

import { useState, type ReactNode } from "react";
import { get } from "@/lib/api";
import { clockOf, decodeRecordingCard, playElsewhereWords, playFromWords } from "@/lib/recording";
import { openPlace } from "@/lib/sourceLink";

export const MINUTE_FAILED = "Could not open the recording.";

export function MinuteLink({
  recording,
  seconds,
  children,
}: {
  recording: string;
  seconds: number;
  children?: ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [words, setWords] = useState("");

  async function press() {
    if (busy) return;
    setBusy(true);
    setWords("");
    try {
      const card = decodeRecordingCard(await get<unknown>(`/documents/recording/${encodeURIComponent(recording)}`));
      if (!card || !card.source) {
        setWords(MINUTE_FAILED);
        return;
      }
      const shown = openPlace(card.source, { time: seconds, recording });
      if (!shown) setWords(playElsewhereWords(card.source_name));
    } catch (e) {
      setWords(e instanceof Error && e.message ? e.message : MINUTE_FAILED);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={press}
        data-testid="minute-link"
        title={playFromWords("the recording", clockOf(seconds))}
        className="inline text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:decoration-accent"
      >
        {children}
      </button>
      {/* No gap while it says nothing: "[23:05], and" keeps its comma close. */}
      <span role="status" className={words ? "ml-1 text-[12px] text-zinc-400" : "text-[12px] text-zinc-400"}>
        {words}
      </span>
    </>
  );
}
