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
 * 29-d: on Windows with no Docker or Podman, "Set up the sealed room" shows
 * its card (what is downloaded and from where) and starts the setup only on
 * its yes; while it runs, the step is read again on a paced timer (every 5 s,
 * at most 30 minutes, only while it runs). Windows' Linux layer off: the line
 * says so and opens Microsoft's page; nothing of Windows is changed.
 * 29-f (R5.23): on Windows, the fence's line (ready on this PC or why not)
 * and each folder whose own check was tried fenced, from the same one read.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  answerRoom,
  fetchRoom,
  folderAnswerWords,
  folderPressWords,
  imageless,
  LAYER_OFF_PAGE,
  LAYER_OFF_WORDS,
  roomStatusLine,
  SETUP_NOT_NOW,
  SETUP_PRESS,
  SETUP_YES,
  setupStepWords,
  startRoomSetup,
  type RoomView,
} from "@/lib/sealedRoom";

/** 29-d: the setup's step is read again this often while it runs, never longer than SETUP_READS reads. */
export const SETUP_READ_MS = 5000;
export const SETUP_READS = 360;

const PRESS =
  "rounded-lg px-1.5 py-0.5 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";

function folderLabel(path: string): string {
  const parts = path.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function SealedRoomLine() {
  const [view, setView] = useState<RoomView | null>(null);
  const [error, setError] = useState("");
  const [card, setCard] = useState(false);
  const reads = useRef(0);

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

  // 29-d: a paced read of the setup's step, only while it runs.
  const running = view?.setup?.state === "running";
  useEffect(() => {
    if (!running) {
      reads.current = 0;
      return;
    }
    if (reads.current >= SETUP_READS) return;
    const t = setTimeout(() => {
      reads.current += 1;
      void load();
    }, SETUP_READ_MS);
    return () => clearTimeout(t);
  }, [running, view, load]);

  if (error) {
    return (
      <p data-testid="sealed-room-line" className="px-3 pt-1 text-[12px] text-zinc-500">
        The sealed room could not be read: {error}
      </p>
    );
  }
  if (!view) return null;
  const bwrap = imageless(view.kind);
  const setup = view.setup ?? null;
  return (
    <div data-testid="sealed-room-line" className="space-y-1 px-3 pt-1 text-[12px]">
      <p data-testid="sealed-room-status" className={view.ready ? "text-zinc-300" : "text-zinc-500"}>
        {roomStatusLine(view)}
      </p>
      {/* 29-d: with Windows' Linux layer off, its own line below says why (never twice). */}
      {!view.ready && view.reason && !setup?.layerOff ? (
        <p data-testid="sealed-room-reason" className="break-words text-zinc-500">{view.reason}</p>
      ) : null}
      {view.ready && view.note ? (
        // 29-c: a room bubblewrap makes says what it is, and that it is weaker.
        <p data-testid="sealed-room-note" className="break-words text-zinc-500">
          {view.note}
        </p>
      ) : null}
      {setup && setup.layerOff ? (
        <p data-testid="sealed-room-layer-off" className="break-words text-zinc-500">
          {LAYER_OFF_WORDS}{" "}
          {setup.page ? (
            <a href={setup.page} target="_blank" rel="noopener noreferrer" data-testid="sealed-room-page" className="text-zinc-300 underline underline-offset-2 hover:text-zinc-100">
              {LAYER_OFF_PAGE}
            </a>
          ) : null}
        </p>
      ) : null}
      {setup && setup.state === "running" ? (
        <p data-testid="sealed-room-setup-step" className="break-words text-zinc-400" aria-live="polite">
          {setupStepWords(setup)}
        </p>
      ) : null}
      {setup && setup.state === "failed" && setup.words ? (
        <p data-testid="sealed-room-setup-failed" className="break-words text-zinc-500">
          {setup.words}
        </p>
      ) : null}
      {setup && setup.offer && setup.state !== "running" ? (
        card ? (
          <div data-testid="sealed-room-setup-card" className="space-y-1 rounded-lg border border-white/[0.08] p-2">
            <p className="break-words text-zinc-300">{setup.card}</p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                data-testid="sealed-room-setup-yes"
                onClick={async () => {
                  setCard(false);
                  try {
                    setView(await startRoomSetup());
                  } catch (e) {
                    setError(e instanceof Error ? e.message : String(e));
                  }
                }}
                className={PRESS}
              >
                {SETUP_YES}
              </button>
              <button type="button" data-testid="sealed-room-setup-not-now" onClick={() => setCard(false)} className={PRESS}>
                {SETUP_NOT_NOW}
              </button>
            </div>
          </div>
        ) : (
          <button type="button" data-testid="sealed-room-setup" onClick={() => setCard(true)} className={PRESS}>
            {SETUP_PRESS}
          </button>
        )
      ) : null}
      {/* 29-f: on Windows, the fence for night tasks the room cannot hold:
          its line, and each folder whose own check was tried fenced. */}
      {view.fence && view.on ? (
        <div data-testid="fence-line" className="space-y-0.5">
          <p data-testid="fence-status" className={view.fence.ready ? "break-words text-zinc-300" : "break-words text-zinc-500"}>
            {view.fence.line}
          </p>
          {view.fence.folders.length ? (
            <ul className="space-y-0.5">
              {view.fence.folders.map((f) => (
                <li key={f.folder} data-testid="fence-folder" className="break-words text-zinc-500" title={f.folder}>
                  {folderLabel(f.folder)}: {f.line}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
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
