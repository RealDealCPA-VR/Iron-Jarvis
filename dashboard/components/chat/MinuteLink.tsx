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

import { useEffect, useRef, useState, type ReactNode } from "react";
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
  const entityKey = `${recording}\0${seconds}`;
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; isError: boolean } | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  const genRef = useRef(0);
  const prevEntityRef = useRef(entityKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevEntityRef.current === entityKey) return;
    prevEntityRef.current = entityKey;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setNotice(null);
  }, [entityKey]);

  async function press() {
    if (busyRef.current || busy) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setNotice(null);
    try {
      const card = decodeRecordingCard(await get<unknown>(`/documents/recording/${encodeURIComponent(recording)}`));
      if (!mountedRef.current || genRef.current !== gen) return;
      if (!card || !card.source) {
        setNotice({ text: MINUTE_FAILED, isError: true });
        return;
      }
      const shown = openPlace(card.source, { time: seconds, recording });
      if (!shown) setNotice({ text: playElsewhereWords(card.source_name), isError: false });
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setNotice({ text: e instanceof Error && e.message ? e.message : MINUTE_FAILED, isError: true });
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => void press()}
        disabled={busy}
        data-testid="minute-link"
        title={playFromWords("the recording", clockOf(seconds))}
        className="inline text-accent-soft underline decoration-accent/40 underline-offset-2 transition-colors hover:decoration-accent disabled:opacity-50"
      >
        {children}
      </button>
      {/* No gap while it says nothing: "[23:05], and" keeps its comma close. */}
      {notice?.isError ? (
        <span role="alert" className="ml-1 text-[12px] text-tone-danger">
          {notice.text}
        </span>
      ) : (
        <span role="status" className={notice?.text ? "ml-1 text-[12px] text-zinc-400" : "text-[12px] text-zinc-400"}>
          {notice?.text ?? ""}
        </span>
      )}
    </>
  );
}
