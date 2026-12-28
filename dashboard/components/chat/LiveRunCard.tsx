"use client";

/**
 * THE LIVE CARD of a big task started inside the chat (idea 39, phase 39-b).
 *
 * "Start it here" under a reply made a team objective or a coding session;
 * the daemon wrote this card's line into the chat (`liveRun`, lib/liveRun).
 * The card says what the work is doing, step by step, takes a note while it
 * works, and has Stop; the link to the full page stays on it. When the work
 * ends, its result comes home as its own line below (the daemon writes it),
 * and the card settles to how it ended.
 *
 * * An objective reads `GET /sessions/{id}/mission`: the headline is the run's
 *   status and the ledger's verdict (lib/mission `missionHeadline`), never the
 *   model's closing words; each teammate is one row (its status word and what
 *   it is doing), then the newest few steps. Note: `POST /sessions/{id}/note`
 *   (read at the run's next step). Stop: `POST /sessions/{id}/cancel`.
 * * A coding session reads `GET /build/sessions/{id}`: working while its turn
 *   (or the pass that carries it on) runs, then how its saved reply ended.
 *   Note: that turn's steer (`POST /chat/turns/{turn}/steer`). Stop:
 *   `POST /chat/turns/{turn}/stop`. A later reply of the session is not the
 *   card's work (lib/liveRun `decodeCodingView`).
 *
 * LIGHT ON THE PC (G7): it reads once when it mounts, then again every
 * LIVE_RUN_REFRESH_MS ONLY while the card is on screen, the window is in
 * front and the work is still going; an ended card never reads again.
 *
 * Calm: one main action in the chat stays the composer; Stop and Send note
 * are quiet. The card wraps at 390 px (no sideways scroll).
 */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Code2, Square, Users } from "lucide-react";

import { ApiError, get, post } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { buildSessionHref } from "@/lib/buildLinks";
import {
  LIVE_RUN_REFRESH_MS,
  LIVE_RUN_WORDS as W,
  codingEndedWords,
  decodeCodingView,
  type CodingCardView,
  type LiveRun,
} from "@/lib/liveRun";
import {
  MISSION_TERMINAL,
  decodeMission,
  missionHeadline,
  missionHeadlineWarn,
  missionPath,
  statusWord,
  type MissionView,
} from "@/lib/mission";
import { useVisibleInterval } from "@/lib/useVisibleInterval";

/** How many of the newest steps the card lists. */
export const LIVE_RUN_STEPS_SHOWN = 4;
/** How many teammates the card lists (the full page has them all). */
export const LIVE_RUN_MEMBERS_SHOWN = 5;

/** Is the element on screen? True where the browser cannot say (no
 *  IntersectionObserver: the card then refreshes as if it were). */
export function useOnScreen(ref: React.RefObject<Element | null>): boolean {
  const [onScreen, setOnScreen] = useState(true);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      const e = entries[entries.length - 1];
      if (e) setOnScreen(e.isIntersecting);
    });
    io.observe(el);
    return () => io.disconnect();
  }, [ref]);
  return onScreen;
}

/** Read `load` once on mount (and whenever `runKey` or daemon epoch changes),
 *  then every LIVE_RUN_REFRESH_MS while `going`, the card is on screen and
 *  the window is visible. */
function useLiveRefresh(
  ref: React.RefObject<Element | null>,
  load: () => void,
  going: boolean,
  runKey: string,
): void {
  const onScreen = useOnScreen(ref);
  const epoch = useDaemonEpoch();
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    loadRef.current();
  }, [runKey, epoch]);
  useVisibleInterval(() => loadRef.current(), LIVE_RUN_REFRESH_MS, going && onScreen);
}

function words(e: unknown, fallback: string): string {
  return e instanceof ApiError && e.message ? e.message : fallback;
}

/** The note box: one line, Send note; the daemon's words on a refusal. */
function NoteBox({ send, disabled }: { send: (text: string) => Promise<void>; disabled?: boolean }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const note = text.trim();
    if (!note || busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setSaid(null);
    try {
      await send(note);
      if (!mountedRef.current) return;
      setText("");
      setSaid({ ok: true, text: W.noteSent });
    } catch (err) {
      if (mountedRef.current) setSaid({ ok: false, text: words(err, "The note could not be sent.") });
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }
  return (
    <form onSubmit={submit} className="mt-2 flex min-w-0 flex-col gap-1">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <input
          data-testid="live-run-note"
          aria-label={W.noteLabel}
          value={text}
          maxLength={2000}
          disabled={disabled || busy}
          onChange={(e) => setText(e.target.value)}
          placeholder={W.notePlaceholder}
          className="h-8 min-w-0 flex-1 basis-48 rounded-lg border border-white/[0.08] bg-white/[0.02] px-2.5 text-[12px] text-zinc-200 placeholder:text-zinc-600 focus:border-accent/40 focus:outline-none"
        />
        <button
          type="submit"
          data-testid="live-run-note-send"
          disabled={disabled || busy || !text.trim()}
          className="h-8 rounded-lg px-2.5 text-[12px] text-accent-soft transition-colors hover:bg-accent/[0.08] disabled:opacity-40"
        >
          {W.noteSend}
        </button>
      </div>
      {said ? (
        <p
          data-testid="live-run-note-said"
          role={said.ok ? "status" : "alert"}
          className={`text-[12px] ${said.ok ? "text-zinc-500" : "text-tone-danger"}`}
        >
          {said.text}
        </p>
      ) : null}
    </form>
  );
}

function StopButton({ stop }: { stop: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  return (
    <span className="inline-flex items-center gap-1.5">
      <button
        type="button"
        data-testid="live-run-stop"
        disabled={busy}
        onClick={async () => {
          if (busyRef.current || busy) return;
          busyRef.current = true;
          setBusy(true);
          setError("");
          try {
            await stop();
          } catch (e) {
            if (mountedRef.current) setError(words(e, "It could not be stopped."));
          } finally {
            busyRef.current = false;
            if (mountedRef.current) setBusy(false);
          }
        }}
        className="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-[12px] text-zinc-400 transition-colors hover:bg-white/[0.04] hover:text-zinc-200 disabled:opacity-40"
      >
        <Square size={11} aria-hidden="true" />
        {busy ? W.stopping : W.stop}
      </button>
      {error ? (
        <span role="alert" className="text-[12px] text-tone-danger">
          {error}
        </span>
      ) : null}
    </span>
  );
}

const CARD =
  "mt-1 w-full min-w-0 max-w-[640px] rounded-xl border border-accent/20 bg-accent/[0.04] px-3.5 py-2.5 text-[13px]";

function ObjectiveCard({ run, readOnly }: { run: LiveRun; readOnly: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<MissionView | null>(null);
  const [gone, setGone] = useState(false);
  const [error, setError] = useState("");
  const [unreadWords, setUnreadWords] = useState("");
  const seqRef = useRef(0);
  const mountedRef = useRef(true);
  const prevIdRef = useRef(run.id);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevIdRef.current === run.id) return;
    prevIdRef.current = run.id;
    seqRef.current += 1;
    setView(null);
    setGone(false);
    setError("");
    setUnreadWords("");
  }, [run.id]);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    try {
      const raw = await get<unknown>(`/sessions/${encodeURIComponent(run.id)}/mission`);
      if (!mountedRef.current || seq !== seqRef.current) return;
      if (raw && typeof raw === "object" && (raw as { found?: unknown }).found === false) {
        setGone(true);
        return;
      }
      const v = decodeMission(raw);
      if (v) setView(v);
      setError("");
    } catch {
      if (mountedRef.current && seq === seqRef.current) setError(W.cantRead);
    }
  }, [run.id]);
  const ended = !!view && MISSION_TERMINAL.has(view.session.status);
  useLiveRefresh(ref, () => void load(), !ended && !gone, run.id);
  // 39-b review: a note is read only at the top of a step, so one sent
  // during the last step never is. Once the run has ended, its notes are
  // read ONCE and the daemon's words say so (never "Note sent" as the end).
  useEffect(() => {
    if (!ended) return;
    let live = true;
    get<{ left_unread_words?: unknown }>(`/sessions/${encodeURIComponent(run.id)}/notes`)
      .then((r) => {
        const w = r && typeof r.left_unread_words === "string" ? r.left_unread_words.trim() : "";
        if (live) setUnreadWords(w);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [ended, run.id]);
  const members = view?.members.slice(0, LIVE_RUN_MEMBERS_SHOWN) ?? [];
  const steps = view?.activity.slice(-LIVE_RUN_STEPS_SHOWN) ?? [];
  const headline = gone ? W.gone : view ? missionHeadline(view) : W.working;
  return (
    <div ref={ref} data-testid="live-run-card" data-live-kind="objective" className={CARD}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
        <Users size={13} className="shrink-0 text-accent-soft" aria-hidden="true" />
        <span className="font-medium text-zinc-300">{W.objectiveTitle}</span>
        <span
          data-testid="live-run-headline"
          className={`min-w-0 ${view && missionHeadlineWarn(view) ? "text-tone-warn" : "text-zinc-400"}`}
        >
          · {headline}
        </span>
      </div>
      {members.length > 0 ? (
        <ul data-testid="live-run-members" className="mt-1.5 space-y-0.5">
          {members.map((m, k) => (
            <li key={`${m.session_id ?? m.agent}-${k}`} className="min-w-0 break-words text-[12px] text-zinc-400">
              <span className="text-zinc-300">{m.name}</span>: {statusWord(m.status)}
              {m.activity ? <span className="text-zinc-500"> · {m.activity}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
      {steps.length > 0 ? (
        <ol data-testid="live-run-steps" className="mt-1.5 space-y-0.5 border-l border-white/[0.06] pl-2.5">
          {steps.map((a, k) => (
            <li key={`${a.at ?? ""}-${k}`} className="min-w-0 break-words text-[12px] text-zinc-500">
              {a.text}
            </li>
          ))}
        </ol>
      ) : null}
      {error ? (
        <p role="status" className="mt-1.5 text-[12px] text-zinc-500">
          {error}
        </p>
      ) : null}
      {unreadWords ? (
        <p data-testid="live-run-note-unread" role="status" className="mt-1.5 text-[12px] text-tone-warn">
          {unreadWords}
        </p>
      ) : null}
      {!readOnly && !ended && !gone ? (
        <NoteBox
          key={run.id}
          send={async (text) => {
            await post(`/sessions/${encodeURIComponent(run.id)}/note`, { text });
          }}
        />
      ) : null}
      <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        {!readOnly && !ended && !gone ? (
          <StopButton
            key={run.id}
            stop={async () => {
              await post(`/sessions/${encodeURIComponent(run.id)}/cancel`);
              await load();
            }}
          />
        ) : null}
        <Link
          href={missionPath(run.id)}
          data-testid="live-run-open"
          className="text-[12px] text-accent-soft transition-colors hover:text-accent"
        >
          {W.openObjective}
        </Link>
      </div>
    </div>
  );
}

function codingHeadline(view: CodingCardView | null, gone: boolean, resultBelow: boolean): string {
  if (gone) return W.gone;
  if (!view || view.state === "working") return W.codingWorking;
  // 39-b review: "below" only when the report is in the chat.
  return codingEndedWords(view.state, resultBelow);
}

function CodingCard({ run, readOnly, resultBelow }: { run: LiveRun; readOnly: boolean; resultBelow: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<CodingCardView | null>(null);
  const [gone, setGone] = useState(false);
  const [error, setError] = useState("");
  const seqRef = useRef(0);
  const mountedRef = useRef(true);
  const runKey = `${run.id}:${run.turn ?? ""}`;
  const prevKeyRef = useRef(runKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (prevKeyRef.current === runKey) return;
    prevKeyRef.current = runKey;
    seqRef.current += 1;
    setView(null);
    setGone(false);
    setError("");
  }, [runKey]);

  const load = useCallback(async () => {
    const seq = ++seqRef.current;
    try {
      const raw = await get<unknown>(`/build/sessions/${encodeURIComponent(run.id)}`);
      if (!mountedRef.current || seq !== seqRef.current) return;
      const v = decodeCodingView(raw, run.turn);
      if (v) setView(v);
      setError("");
    } catch (e) {
      if (!mountedRef.current || seq !== seqRef.current) return;
      if (e instanceof ApiError && e.status === 404) setGone(true);
      else setError(W.cantRead);
    }
  }, [run.id, run.turn]);
  const ended = !!view && view.state !== "working";
  useLiveRefresh(ref, () => void load(), !ended && !gone, runKey);
  // Stop and the note go to the turn that is running the card's work (a
  // restart's pass carries it on under a new turn), else the card's turn.
  const turn = view?.liveTurn || run.turn || "";
  const where = view ? view.folderName || view.title : "";
  return (
    <div ref={ref} data-testid="live-run-card" data-live-kind="coding" className={CARD}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5">
        <Code2 size={13} className="shrink-0 text-accent-soft" aria-hidden="true" />
        <span className="font-medium text-zinc-300">{W.codingTitle}</span>
        {where ? (
          <span className="min-w-0 max-w-full truncate text-zinc-400" title={where}>
            {where}
          </span>
        ) : null}
        <span data-testid="live-run-headline" className="min-w-0 text-zinc-400">
          · {codingHeadline(view, gone, resultBelow)}
        </span>
      </div>
      {error ? (
        <p role="status" className="mt-1.5 text-[12px] text-zinc-500">
          {error}
        </p>
      ) : null}
      {!readOnly && !ended && !gone && turn ? (
        <NoteBox
          key={runKey}
          send={async (text) => {
            try {
              await post(`/chat/turns/${encodeURIComponent(turn)}/steer`, { text });
            } catch (e) {
              // A reply that ended takes no note (the steer answers 404).
              if (e instanceof ApiError && e.status === 404) {
                await load();
                throw new ApiError("This reply has ended, so the note was not sent.", 404);
              }
              throw e;
            }
          }}
        />
      ) : null}
      <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        {!readOnly && !ended && !gone && turn ? (
          <StopButton
            key={runKey}
            stop={async () => {
              await post(`/chat/turns/${encodeURIComponent(turn)}/stop`);
              await load();
            }}
          />
        ) : null}
        <Link
          href={buildSessionHref(run.id)}
          data-testid="live-run-open"
          className="text-[12px] text-accent-soft transition-colors hover:text-accent"
        >
          {W.openCoding}
        </Link>
      </div>
    </div>
  );
}

/** The card for one `liveRun` line. `readOnly`: an earlier message (no
 *  note, no Stop; the link stays). `resultBelow`: the run's report is in
 *  the chat (lib/liveRun `liveResultBelow`); unknown is false, and the card
 *  then never says the reply is below. */
export function LiveRunCard({
  run,
  readOnly = false,
  resultBelow = false,
}: {
  run: LiveRun;
  readOnly?: boolean;
  resultBelow?: boolean;
}) {
  return run.kind === "coding" ? (
    <CodingCard run={run} readOnly={readOnly} resultBelow={resultBelow} />
  ) : (
    <ObjectiveCard run={run} readOnly={readOnly} />
  );
}

export default LiveRunCard;
