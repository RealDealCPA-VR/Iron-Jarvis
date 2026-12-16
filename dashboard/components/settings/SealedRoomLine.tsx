"use client";

/**
 * Settings › Agents & automation › Night shift: the SEALED ROOM's line
 * (next leaps 29-a, master plan R3.9; the row's calm note: its settings sit
 * in the existing Night shift section). One read when the section opens
 * (never a refresh loop): "Sealed room: ready (Docker)" or "not available on
 * this PC: night tasks run as before" with the reason, and the folders whose
 * room was set up or declined, each with a quiet "Ask again" (the folder's
 * card comes back on Tonight; its package volumes are removed). The on/off
 * switch is the schema row beside it (night_sealed), with Undo. 29-c: where
 * bubblewrap makes the room there is no card, so a "no" folder's press is
 * "Use the sealed room" and a yes folder has none (`folderPressWords`).
 */

import { useCallback, useEffect, useState } from "react";
import { answerRoom, fetchRoom, folderAnswerWords, folderPressWords, roomStatusLine, type RoomView } from "@/lib/sealedRoom";

function folderLabel(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function SealedRoomLine() {
  const [view, setView] = useState<RoomView | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setView(await fetchRoom());
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (error) {
    return (
      <p data-testid="sealed-room-line" className="px-3 pt-1 text-[12px] text-zinc-500">
        The sealed room could not be read: {error}
      </p>
    );
  }
  if (!view) return null;
  const bwrap = view.kind === "bwrap";
  return (
    <div data-testid="sealed-room-line" className="space-y-1 px-3 pt-1 text-[12px]">
      <p data-testid="sealed-room-status" className={view.ready ? "text-zinc-300" : "text-zinc-500"}>
        {roomStatusLine(view)}
      </p>
      {!view.ready && view.reason ? <p className="break-words text-zinc-500">{view.reason}</p> : null}
      {view.ready && view.note ? (
        // 29-c: a room bubblewrap makes says what it is, and that it is weaker.
        <p data-testid="sealed-room-note" className="break-words text-zinc-500">
          {view.note}
        </p>
      ) : null}
      {view.folders.length ? (
        <ul className="space-y-0.5">
          {view.folders.map((f) => (
            <li key={f.folder} data-testid="sealed-room-folder" className="flex flex-wrap items-center gap-x-2 text-zinc-500">
              <span className="min-w-0 break-words" title={f.folder}>
                {folderLabel(f.folder)}: {folderAnswerWords(f, bwrap)}
              </span>
              {folderPressWords(f, bwrap) ? (
                <button
                  type="button"
                  data-testid="sealed-room-forget"
                  onClick={async () => {
                    try {
                      setView(await answerRoom(f.folder, "forget"));
                    } catch (e) {
                      setError(e instanceof Error ? e.message : String(e));
                    }
                  }}
                  className="rounded-lg px-1.5 py-0.5 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60"
                >
                  {folderPressWords(f, bwrap)}
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
