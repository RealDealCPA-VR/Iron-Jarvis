"use client";

/**
 * A recording beside the chat (idea 33, phase 33-b): DocPreview's audio and
 * video view.
 *
 *   ▶ ───●──────────── 23:05 / 1:12:40        (a video shows its picture)
 *   Playing from 23:05
 *   Transcript
 *   [22:51] so the plan is to wait for the numbers
 *   [23:05] we decided to move the launch to May      ← lit, scrolled to
 *   [23:19] Maria will check the budget by Friday
 *
 * Pressing "[23:05]" beside a decision on the recording's card opens this
 * panel at that second: the player's address carries `#t=23:05` in seconds
 * (GET /documents/file serves the recording inline and by range, so the
 * browser fetches only from there), it starts playing, and the transcript's
 * line for that moment is lit and scrolled into view
 * (GET /documents/recording/{id}/lines). Each line's time plays from there.
 * Nothing loads or plays until the panel is opened; at 390 px the player is
 * the panel's width and every line wraps.
 *
 * Light on the PC (G7): while it plays, the player says where it is about
 * four times a second, and a 3-hour meeting has thousands of lines. The panel
 * keeps WHICH line is lit, not the time, so it draws again only when the lit
 * line changes, and then only the two rows whose light changed (each row is
 * memoised).
 */

import { memo, useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import {
  clockOf,
  decodeRecordingLines,
  lineAt,
  mediaSrc,
  playFromWords,
  type RecordingLine,
} from "@/lib/recording";
import { OPEN_PLACE_EVENT } from "@/lib/sourceLink";

export const PLAYING_FROM = "Playing from";
export const TRANSCRIPT_HEADING = "Transcript";
export const NO_LINES_WORDS = "The transcript is not ready yet.";

export function MediaPreview({
  media,
  path,
  fileUrl,
  name,
  time,
  recording,
  openWith,
}: {
  media: "audio" | "video";
  /** The recording's path: a time pressed again for it plays from there. */
  path: string;
  /** GET /documents/file for this recording (token included). */
  fileUrl: string;
  name: string;
  /** The second it plays from (a pressed time), if any. */
  time?: number;
  /** The recording's id: its transcript lines are shown beside it. */
  recording?: string;
  /** "Open in …" words, for a file this panel cannot play. */
  openWith: string;
}) {
  const epoch = useDaemonEpoch();
  const seenEpochRef = useRef(epoch);
  const mediaKey = `${recording ?? ""}\0${fileUrl}`;
  const [forKey, setForKey] = useState(mediaKey);
  const player = useRef<HTMLMediaElement | null>(null);
  const litRef = useRef<HTMLLIElement | null>(null);
  const [lines, setLines] = useState<RecordingLine[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [linesError, setLinesError] = useState("");
  const [loaded, setLoaded] = useState(false);
  // The lit line's index (-1: none). The time itself is kept in a ref: a
  // time inside the same line changes no state, so nothing is drawn again.
  const [lit, setLit] = useState(-1);
  const litIndex = useRef(-1);
  const nowRef = useRef<number | undefined>(time);
  const linesRef = useRef<RecordingLine[]>([]);
  const linesSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const [failed, setFailed] = useState(false);
  const scrollNext = useRef(true);
  // A pressed time, 0:00 included: it plays from there once it can.
  const pressed = typeof time === "number" && Number.isFinite(time) && time >= 0 ? time : undefined;
  const src = mediaSrc(fileUrl, pressed);
  // "Playing from": the last time pressed, on the card or on a line here.
  const [playingFrom, setPlayingFrom] = useState<number | undefined>(pressed);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      linesSeqRef.current += 1;
    };
  }, []);

  const prevMediaKeyRef = useRef(mediaKey);
  useEffect(() => {
    if (prevMediaKeyRef.current === mediaKey) return;
    prevMediaKeyRef.current = mediaKey;
    linesSeqRef.current += 1;
    linesRef.current = [];
    litIndex.current = -1;
    nowRef.current = pressed;
    scrollNext.current = true;
    setForKey(mediaKey);
    setFailed(false);
    setLines([]);
    setTruncated(false);
    setLinesError("");
    setLoaded(false);
    setLit(-1);
    setPlayingFrom(pressed);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mediaKey]);

  const sameMedia = forKey === mediaKey;
  const activeLines = sameMedia ? lines : [];
  const activeTruncated = sameMedia ? truncated : false;
  const activeLinesError = sameMedia ? linesError : "";
  const activeLoaded = sameMedia ? loaded : false;
  const activeLit = sameMedia ? lit : -1;
  const activeFailed = sameMedia ? failed : false;
  const activePlayingFrom = sameMedia ? playingFrom : pressed;
  const longOne = activeLines.some((l) => l.time.split(":").length === 3);

  /** The player is at `t`: the lit line follows, drawn only when it moves. */
  const follow = useCallback((t: number | undefined) => {
    nowRef.current = t;
    const i = lineAt(linesRef.current, t);
    if (i !== litIndex.current) {
      litIndex.current = i;
      setLit(i);
    }
  }, []);

  const loadLines = useCallback(() => {
    if (!recording) return;
    const seq = ++linesSeqRef.current;
    setForKey(mediaKey);
    setLinesError("");
    get<unknown>(`/documents/recording/${encodeURIComponent(recording)}/lines`)
      .then((raw) => {
        if (!mountedRef.current || seq !== linesSeqRef.current) return;
        const got = decodeRecordingLines(raw);
        linesRef.current = got.lines;
        setLines(got.lines);
        setTruncated(got.truncated);
        setLoaded(true);
        follow(nowRef.current);
      })
      .catch((err: unknown) => {
        if (!mountedRef.current || seq !== linesSeqRef.current) return;
        const msg = (err as { message?: string })?.message;
        setLinesError(typeof msg === "string" && msg.trim() ? msg : "The transcript could not be shown.");
        setLoaded(true);
      });
  }, [recording, mediaKey, follow]);

  // The transcript's lines, once per recording.
  useEffect(() => {
    if (!recording) return;
    loadLines();
    return () => {
      linesSeqRef.current += 1;
    };
  }, [recording, loadLines]);

  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (recording && activeLinesError) loadLines();
  }, [epoch, recording, activeLinesError, loadLines]);

  // The lit line into view: at the start, and after a line's time is
  // pressed (never while it plays: that would fight the user's own scroll).
  useEffect(() => {
    if (!scrollNext.current || activeLit < 0) return;
    scrollNext.current = false;
    litRef.current?.scrollIntoView?.({ block: "center" });
  }, [activeLit, activeLines]);

  const startAt = useCallback(
    (seconds: number | undefined) => {
      const el = player.current;
      if (!el) return;
      if (typeof seconds === "number" && Number.isFinite(seconds)) {
        try {
          el.currentTime = seconds;
        } catch {
          // Not seekable yet: the address's #t= starts it there.
        }
        follow(seconds);
        setPlayingFrom(seconds);
      }
      // A press is the user's own: the browser lets it play. A refusal leaves
      // the player paused at that second, its own Play button ready.
      void el.play?.()?.catch?.(() => undefined);
    },
    [follow],
  );

  // Another time pressed for the same recording: the words say it at once.
  useEffect(() => {
    if (pressed !== undefined) setPlayingFrom(pressed);
  }, [pressed]);

  // The same time pressed again on the card opens the same place (the panel
  // is not opened anew), so this player answers it: back to that second.
  useEffect(() => {
    function onPlace(ev: Event) {
      const detail = (ev as CustomEvent<{ path?: string; at?: { time?: unknown } }>).detail;
      const t = detail?.at?.time;
      if (detail?.path !== path || typeof t !== "number" || !Number.isFinite(t)) return;
      scrollNext.current = true;
      startAt(t);
    }
    window.addEventListener(OPEN_PLACE_EVENT, onPlace);
    return () => window.removeEventListener(OPEN_PLACE_EVENT, onPlace);
  }, [path, startAt]);

  // Stable, so a row's memo holds while the lit line moves.
  const playLine = useCallback(
    (line: RecordingLine) => {
      scrollNext.current = true;
      startAt(line.start);
    },
    [startAt],
  );

  const shared = {
    ref: (el: HTMLMediaElement | null) => {
      player.current = el;
    },
    src,
    controls: true,
    preload: "metadata" as const,
    "data-testid": "media-preview-player",
    onLoadedMetadata: () => {
      if (pressed !== undefined) startAt(pressed);
    },
    onTimeUpdate: () => {
      const t = player.current?.currentTime;
      if (typeof t === "number" && Number.isFinite(t)) follow(t);
    },
    onError: () => setFailed(true),
  };

  return (
    <div data-testid="media-preview" className="flex h-full min-h-0 flex-col gap-2 overflow-hidden">
      {activeFailed ? (
        <p role="alert" className="text-[12px] text-zinc-400 [overflow-wrap:anywhere]">
          {name} could not be played here. Try Download or Open in {openWith}.
        </p>
      ) : media === "video" ? (
        // (The transcript below is its words.)
        <video {...shared} className="max-h-[50vh] w-full shrink-0 rounded-lg bg-black" />
      ) : (
        <audio {...shared} className="w-full shrink-0" />
      )}
      {activePlayingFrom !== undefined && (
        <p data-testid="media-preview-from" className="shrink-0 text-[12px] text-zinc-300">
          {PLAYING_FROM} {clockOf(activePlayingFrom, longOne)}
        </p>
      )}
      {recording && (
        <section className="flex min-h-0 flex-1 flex-col">
          <h4 className="shrink-0 text-[11px] font-medium uppercase tracking-wide text-zinc-500">{TRANSCRIPT_HEADING}</h4>
          {activeLinesError ? (
            <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-zinc-400">
              <p role="alert" data-testid="media-preview-lines-error" className="min-w-0 [overflow-wrap:anywhere]">
                {activeLinesError}
              </p>
              <button
                type="button"
                data-testid="media-preview-lines-retry"
                onClick={loadLines}
                className="shrink-0 rounded-md px-1.5 py-0.5 text-accent-soft hover:bg-white/[0.06]"
              >
                Retry
              </button>
            </div>
          ) : activeLoaded && !activeLines.length ? (
            <p className="text-[12px] text-zinc-400">{NO_LINES_WORDS}</p>
          ) : (
            <ul data-testid="media-preview-lines" className="mt-1 min-h-0 flex-1 space-y-0.5 overflow-y-auto pr-1">
              {activeLines.map((line, i) => (
                <TranscriptRow
                  key={`${line.start}-${i}`}
                  line={line}
                  isLit={i === activeLit}
                  name={name}
                  litRef={litRef}
                  onPlay={playLine}
                />
              ))}
            </ul>
          )}
          {activeTruncated && (
            <p className="shrink-0 text-[11px] text-zinc-500">
              Only the first {activeLines.length.toLocaleString("en-US")} lines are shown here; the whole transcript is in
              its file.
            </p>
          )}
        </section>
      )}
    </div>
  );
}

/** One transcript line: its time plays from there. Drawn again only when
 *  its own light (or its words) change. */
const TranscriptRow = memo(function TranscriptRow({
  line,
  isLit,
  name,
  litRef,
  onPlay,
}: {
  line: RecordingLine;
  isLit: boolean;
  name: string;
  litRef: RefObject<HTMLLIElement | null>;
  onPlay: (line: RecordingLine) => void;
}) {
  const words = playFromWords(name, line.time);
  return (
    <li
      ref={isLit ? litRef : undefined}
      data-lit={isLit ? "true" : undefined}
      className={`flex min-w-0 gap-x-1.5 rounded px-1 text-[13px] ${
        isLit ? "bg-accent/15 text-zinc-100" : "text-zinc-300"
      }`}
    >
      <button
        type="button"
        onClick={() => onPlay(line)}
        aria-label={words}
        title={words}
        className="shrink-0 tabular-nums text-accent-soft hover:underline"
      >
        [{line.time}]
      </button>
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{line.text}</span>
    </li>
  );
});
