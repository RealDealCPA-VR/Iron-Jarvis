"use client";

/**
 * Tonight's ONE card for a folder whose sealed room has not been set up yet
 * (next leaps 29-a, master plan R3.9). It shows only when a room works on
 * this PC and a task in that folder is queued; it names the image, where it
 * is downloaded from (D-29.3) and the install step, the one step with the
 * internet (D-29.2). One main press (Set it up) and one quiet one (Not for
 * this folder); either answer is kept for the folder, and Settings › Night
 * shift can ask again. Calm: no new style, it stacks at 390 px.
 */

import { useState } from "react";
import { Lock } from "lucide-react";
import {
  ASK_RISK,
  NOT_HERE_WORDS,
  SET_UP_WORDS,
  answerRoom,
  askWords,
  type RoomAsk,
} from "@/lib/sealedRoom";

function folderLabel(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function SealedRoomCard({ ask, onAnswered }: { ask: RoomAsk; onAnswered: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function answer(which: "yes" | "no") {
    setBusy(true);
    setError("");
    try {
      await answerRoom(ask.folder, which, ask);
      onAnswered();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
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
      <p className="break-words text-[12px] text-zinc-400">{askWords(ask, folderLabel(ask.folder))}</p>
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
          {NOT_HERE_WORDS}
        </button>
      </div>
    </div>
  );
}
