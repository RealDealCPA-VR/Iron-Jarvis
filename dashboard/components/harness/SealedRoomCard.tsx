"use client";

/**
 * Tonight's ONE card for a folder whose sealed room has not been set up yet
 * (next leaps 29-a, master plan R3.9). It shows only when a room works on
 * this PC and a task in that folder is queued; it names the image, where it
 * is downloaded from (D-29.3) and the install step, the one step with the
 * internet (D-29.2). One main press (Set it up) and one quiet one (Not for
 * this folder); either answer is kept for the folder, and Settings › Night
 * shift can ask again. Calm: no new style, it stacks at 390 px.
 *
 * 29-b (R4.33): the same card when a Chat › Code SESSION is to be sealed in a
 * folder not set up yet (`forSession`: its sentence speaks of the session and
 * its page door; the answer is the folder's, kept for its night tasks too).
 */

import { useEffect, useRef, useState } from "react";
import { Lock } from "lucide-react";
import {
  ASK_RISK,
  NOT_HERE_WORDS,
  NOT_NOW_WORDS,
  SET_UP_WORDS,
  answerRoom,
  askWords,
  sessionAskWords,
  type RoomAsk,
} from "@/lib/sealedRoom";

function folderLabel(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function SealedRoomCard({
  ask,
  onAnswered,
  forSession = false,
}: {
  ask: RoomAsk;
  /** `which`: the answer given (a session turns its switch on after a yes). */
  onAnswered: (which: "yes" | "no") => void;
  forSession?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const prevFolderRef = useRef(ask.folder);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevFolderRef.current === ask.folder) return;
    prevFolderRef.current = ask.folder;
    genRef.current += 1;
    busyRef.current = false;
    setBusy(false);
    setError("");
  }, [ask.folder]);

  async function answer(which: "yes" | "no") {
    if (busyRef.current) return;
    // 29-b: from a session, the quiet press only closes the card (the folder's
    // night tasks keep whatever they had: nothing is saved for them).
    if (forSession && which === "no") {
      onAnswered("no");
      return;
    }
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError("");
    try {
      await answerRoom(ask.folder, which, ask);
      if (!mountedRef.current || genRef.current !== gen) return;
      onAnswered(which);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  return (
    <div
      data-testid="sealed-room-ask"
      data-folder={ask.folder}
      className="space-y-2 rounded-[10px] border border-white/[0.08] bg-white/[0.02] px-3 py-2.5"
    >
      <p className="flex items-center gap-1.5 text-[13px] font-medium text-zinc-200">
        <Lock size={13} aria-hidden /> Sealed room for {folderLabel(ask.folder)}
      </p>
      <p className="break-words text-[12px] text-zinc-400">
        {forSession ? sessionAskWords(ask, folderLabel(ask.folder)) : askWords(ask, folderLabel(ask.folder))}
      </p>
      {ask.prepare ? <p className="break-words text-[12px] text-zinc-500">{ASK_RISK}</p> : null}
      {error ? (
        <p role="alert" className="text-[12px] text-tone-danger">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="sealed-room-yes"
          disabled={busy}
          onClick={() => void answer("yes")}
          className="inline-flex min-h-8 items-center rounded-full bg-accent/15 px-3 py-1 text-[12px] font-medium text-accent transition-colors hover:bg-accent/25 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {SET_UP_WORDS}
        </button>
        <button
          type="button"
          data-testid="sealed-room-no"
          disabled={busy}
          onClick={() => void answer("no")}
          className="inline-flex min-h-8 items-center rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {forSession ? NOT_NOW_WORDS : NOT_HERE_WORDS}
        </button>
      </div>
    </div>
  );
}
