"use client";

/**
 * A Chat › Code session's own "Sealed room" switch, in the session's menu
 * beside Local only (next leaps 29-b, master plan R4.33). The daemon's
 * `POST /build/sessions/{id}/sealed` (harness/sealed_session.py).
 *
 * * ON: the session's commands and background programs (a dev server) run in
 *   a box that holds only its own copy of the folder, with no network. A
 *   folder whose room is not set up yet shows the folder's card first (the
 *   image, where it comes from, the install step); its yes turns the switch
 *   on. While the room is set up the line says "Getting ready" (read again
 *   every few seconds, at most READY_POLLS times); a setup that failed says
 *   why, with Try again.
 * * OFF ASKS first, in words; a session the night shift holds sealed never
 *   turns it off and says why.
 * * A session that works in its folder itself (no copy of its own) cannot be
 *   sealed: the switch says so instead of offering it.
 *
 * Calm: the menu's own row style; every line wraps at 390 px.
 */

import { useEffect, useRef, useState } from "react";
import { Check, Lock } from "lucide-react";
import { get } from "@/lib/api";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import { SealedRoomCard } from "@/components/harness/SealedRoomCard";
import {
  ROOM_NAME,
  SEALED_OFF_ASK,
  SEALED_OFF_YES,
  SEALED_TRY_AGAIN,
  decodeSessionSealed,
  sealedRefusal,
  sealedStateLine,
  switchSealed,
  type RoomAsk,
  type SessionSealed,
} from "@/lib/sealedRoom";

/** How often, and how many times, "Getting ready" is read again (the daemon
 *  waits at most 20 minutes for a setup). */
export const READY_POLL_MS = 3000;
export const READY_POLLS = 400;

/** The words for a session with no copy of its own (the daemon's NEEDS_COPY). */
export const SEALED_NEEDS_COPY =
  "This session works in the folder itself. Start a new session with the sealed room on: it gets its own copy.";
export const SEALED_HELD =
  "The night shift runs this session's task in the sealed room, so the sealed room stays on for it.";
export const SEALED_KEEP_ON = "Keep it on";

export function SealedRoomSwitch({
  threadId,
  sealed,
  hasCopy,
  onChange,
}: {
  threadId: string;
  sealed: SessionSealed | null;
  /** The session works on its own copy of the folder (its own branch). */
  hasCopy: boolean;
  onChange: (sealed: SessionSealed | null) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(false);
  const [ask, setAsk] = useState<RoomAsk | null>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  const held = !!sealed?.held;
  const getting = sealed?.state === "getting_ready";
  const [pollActive, setPollActive] = useState(getting);
  const busyRef = useRef(false);
  const genRef = useRef(0);
  const mountedRef = useRef(true);
  const inFlightRef = useRef(false);
  const prevThreadIdRef = useRef(threadId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      genRef.current += 1;
      busyRef.current = false;
      inFlightRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (prevThreadIdRef.current === threadId) return;
    prevThreadIdRef.current = threadId;
    genRef.current += 1;
    busyRef.current = false;
    inFlightRef.current = false;
    setBusy(false);
    setError("");
    setAsking(false);
    setAsk(null);
  }, [threadId]);

  // "Getting ready": the session's view is read again, paced, bounded, and
  // paused while the tab is hidden.
  const readyLeftRef = useRef(READY_POLLS);
  const readyAliveRef = useRef(false);
  const pollSeqRef = useRef(0);
  useEffect(() => {
    pollSeqRef.current += 1;
    readyLeftRef.current = READY_POLLS;
    readyAliveRef.current = getting;
    inFlightRef.current = false;
    setPollActive(getting);
    return () => {
      pollSeqRef.current += 1;
      readyAliveRef.current = false;
      inFlightRef.current = false;
    };
  }, [getting, threadId]);
  useVisibleInterval(() => {
    if (!readyAliveRef.current || inFlightRef.current) return;
    readyLeftRef.current -= 1;
    if (readyLeftRef.current <= 0) {
      setPollActive(false);
      return;
    }
    inFlightRef.current = true;
    const gen = genRef.current;
    const pollSeq = pollSeqRef.current;
    void get<Record<string, unknown>>(`/build/sessions/${encodeURIComponent(threadId)}`)
      .then((raw) => {
        if (
          !readyAliveRef.current ||
          !mountedRef.current ||
          genRef.current !== gen ||
          pollSeqRef.current !== pollSeq
        ) {
          return;
        }
        const now = decodeSessionSealed(raw?.sealed);
        if (now?.state !== "getting_ready") onChangeRef.current(now);
      })
      .catch(() => undefined)
      .finally(() => {
        if (genRef.current === gen && pollSeqRef.current === pollSeq) {
          inFlightRef.current = false;
        }
      });
  }, READY_POLL_MS, getting && pollActive);

  async function turn(on: boolean, confirm = false) {
    if (busyRef.current) return;
    busyRef.current = true;
    const gen = genRef.current;
    setBusy(true);
    setError("");
    try {
      const now = await switchSealed(threadId, on, confirm);
      if (!mountedRef.current || genRef.current !== gen) return;
      setAsk(null);
      setAsking(false);
      onChangeRef.current(now);
    } catch (e) {
      if (!mountedRef.current || genRef.current !== gen) return;
      const r = sealedRefusal(e);
      if (r?.code === "room_setup" && r.ask) {
        setAsk(r.ask);
      } else if (r?.code === "confirm") {
        setAsking(true);
      } else {
        setError(r?.words ?? (e instanceof Error ? e.message : String(e)));
      }
    } finally {
      if (genRef.current === gen) {
        busyRef.current = false;
        if (mountedRef.current) setBusy(false);
      }
    }
  }

  function press() {
    if (busyRef.current || busy || held) return;
    if (!sealed) {
      if (!hasCopy) {
        setError(SEALED_NEEDS_COPY);
        return;
      }
      void turn(true);
      return;
    }
    setAsking(true); // off asks first
  }

  return (
    <div data-testid="harness-sealed-room-block">
      <button
        type="button"
        data-testid="harness-sealed-room"
        aria-pressed={!!sealed}
        aria-disabled={held || busy || undefined}
        title={held ? SEALED_HELD : sealedStateLine(sealed)}
        onClick={press}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] text-zinc-300 hover:bg-white/[0.06] aria-disabled:cursor-default aria-disabled:hover:bg-transparent"
      >
        <Lock size={14} aria-hidden className={`shrink-0 ${sealed ? "text-tone-success" : "text-zinc-400"}`} />
        <span className="min-w-0 flex-1">{ROOM_NAME}</span>
        {sealed ? <Check size={13} aria-hidden className="shrink-0 text-tone-success" /> : null}
      </button>
      {sealed ? (
        <p data-testid="harness-sealed-room-state" className="break-words px-2.5 pb-1.5 text-[11px] text-zinc-500">
          {held ? SEALED_HELD : sealedStateLine(sealed)}
        </p>
      ) : null}
      {sealed?.state === "not_ready" && !held ? (
        <button
          type="button"
          data-testid="harness-sealed-room-again"
          disabled={busy}
          onClick={() => void turn(true)}
          className="mx-2.5 mb-1.5 rounded-md px-1 text-[11px] text-zinc-300 hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
        >
          {SEALED_TRY_AGAIN}
        </button>
      ) : null}
      {asking ? (
        <div data-testid="harness-sealed-room-ask" className="space-y-1.5 px-2.5 pb-1.5">
          <p className="break-words text-[11px] text-zinc-400">{SEALED_OFF_ASK}</p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              data-testid="harness-sealed-room-off-yes"
              disabled={busy}
              onClick={() => void turn(false, true)}
              className="rounded-md px-1.5 py-0.5 text-[11px] font-medium text-tone-warn hover:bg-white/[0.06] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
            >
              {SEALED_OFF_YES}
            </button>
            <button
              type="button"
              data-testid="harness-sealed-room-keep"
              disabled={busy}
              onClick={() => setAsking(false)}
              className="rounded-md px-1.5 py-0.5 text-[11px] text-zinc-400 hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60 disabled:opacity-50"
            >
              {SEALED_KEEP_ON}
            </button>
          </div>
        </div>
      ) : null}
      {ask ? (
        <div className="px-1 pb-1.5">
          <SealedRoomCard
            ask={ask}
            forSession
            onAnswered={(which) => {
              setAsk(null);
              if (which === "yes") void turn(true);
            }}
          />
        </div>
      ) : null}
      {error ? (
        <p role="alert" data-testid="harness-sealed-room-error" className="break-words px-2.5 pb-1.5 text-[11px] text-tone-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export default SealedRoomSwitch;
