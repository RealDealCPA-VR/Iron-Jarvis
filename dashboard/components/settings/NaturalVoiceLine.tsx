"use client";

/**
 * Settings › Models › Voice: the NATURAL VOICE's line (next leaps 37-a,
 * build-out plan R4.8, idea 37; D-37.1 downloaded the first time it is turned
 * on). Drawn under the Voice section's heading, beside its rows ("Voice: how
 * replies are read" and "Voice: the natural voice to use", each with Undo).
 *
 * One read when the section opens; while a download runs, one read a second,
 * only while this line is on screen. One main press per state: Download the
 * natural voice, Cancel, Try again, or Hear a sample (Remove is a quiet text
 * press beside it). Every press tells open chat pages to ask again which
 * voice reads (`NATURAL_VOICE_CHANGED`).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, ApiError, del, get, ijToken, post } from "@/lib/api";
import { NATURAL_VOICE_CHANGED } from "@/lib/useTTS";
import { useVisibleInterval } from "@/lib/useVisibleInterval";

export interface DownloadView {
  state: "none" | "downloading" | "ready" | "failed" | "cancelled";
  percent: number;
  size: string;
  words: string;
}

export interface SpeakStatus {
  available: boolean;
  engine: "this_pc" | "system" | "openai";
  backend: "this_pc" | "system" | "openai";
  /** 37-d: an OpenAI key is on Connections (OpenAI's voice is offered). */
  openai_key?: boolean;
  why: string;
  words: string;
  last_problem?: string;
  download: DownloadView;
}

/** The sample "Hear a sample" reads. */
export const SAMPLE_WORDS = "Hello. This is the natural voice that reads my replies, right here on this PC.";
/** While a download runs, the line is read again this often (on screen only). */
export const DOWNLOAD_POLL_MS = 1000;

/** The press that downloads it, with its size (D-37.1). */
export function downloadWords(size: string): string {
  return `Download the natural voice (${size})`;
}

/** The line's sentence for each state. Pure. */
export function naturalVoiceLine(st: SpeakStatus): string {
  const dl = st.download;
  if (dl.state === "downloading") return `Downloading the natural voice: ${dl.percent}%`;
  // 37-d: OpenAI's voice chosen. With no key the daemon's words say why
  // replies stay on this PC; with one, the line says what OpenAI reads and
  // what stays here.
  if (st.backend === "openai" && (dl.state === "ready" || dl.state === "none")) {
    if (st.engine !== "openai") return st.words;
    return dl.state === "ready"
      ? "OpenAI's voice reads replies, billed per use by OpenAI. The natural voice on this PC reads a Local only " +
          "chat's replies, and any OpenAI cannot read."
      : "OpenAI's voice reads replies, billed per use by OpenAI. This computer's own voice reads a Local only " +
          "chat's replies, and any OpenAI cannot read; the natural voice can, once it is downloaded.";
  }
  if (dl.state === "ready") {
    return st.backend === "system"
      ? "The natural voice is on this PC. This computer's own voice reads replies (Voice: how replies are read)."
      : "The natural voice is on this PC and reads replies.";
  }
  if (dl.state === "failed" || dl.state === "cancelled") return dl.words;
  return (
    "The natural voice runs on this PC and reads replies in a natural voice. It is downloaded once from its " +
    "publisher; nothing you say or read is sent anywhere. Until then this computer's own voice reads them."
  );
}

function changed() {
  try {
    window.dispatchEvent(new Event(NATURAL_VOICE_CHANGED));
  } catch {
    /* no window */
  }
}

export function NaturalVoiceLine() {
  const [st, setSt] = useState<SpeakStatus | null>(null);
  const [error, setError] = useState("");
  const [sampling, setSampling] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const load = useCallback(async () => {
    try {
      setSt(await get<SpeakStatus>("/voice/speak/status"));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const downloading = st?.download.state === "downloading";
  const wasDownloading = useRef(false);
  useEffect(() => {
    if (!downloading) {
      if (wasDownloading.current) changed(); // it finished (or stopped) while on screen
      wasDownloading.current = false;
      return;
    }
    wasDownloading.current = true;
  }, [downloading]);
  useVisibleInterval(() => void load(), DOWNLOAD_POLL_MS, downloading);

  useEffect(
    () => () => {
      audioRef.current?.pause();
    },
    [],
  );

  const press = useCallback(
    async (fn: () => Promise<unknown>) => {
      setError("");
      try {
        await fn();
      } catch (e) {
        setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
      }
      await load();
      changed();
    },
    [load],
  );

  const hear = useCallback(async () => {
    setError("");
    setSampling(true);
    try {
      const tok = ijToken();
      const res = await fetch(`${API_BASE}/voice/speak`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
        // `sample`: read once the files are here, even while this
        // computer's own voice reads replies (hear it before choosing it).
        body: JSON.stringify({ text: SAMPLE_WORDS, sample: true }),
      });
      if (!res.ok) {
        let words = "The sample could not be read.";
        try {
          const body = (await res.json()) as { detail?: unknown };
          if (typeof body?.detail === "string") words = body.detail;
        } catch {
          /* keep the plain words */
        }
        throw new Error(words);
      }
      const url = URL.createObjectURL(await res.blob());
      audioRef.current?.pause();
      const audio = new Audio(url);
      audioRef.current = audio;
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSampling(false);
    }
  }, []);

  if (!st) {
    return error ? (
      <p data-testid="natural-voice-line" className="px-3 pt-1 text-[12px] text-zinc-500">
        The natural voice could not be read: {error}
      </p>
    ) : null;
  }
  const dl = st.download;
  const quiet =
    "rounded-lg px-1.5 py-0.5 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-zinc-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
  const main =
    "rounded-lg bg-accent/90 px-2.5 py-1 text-[12px] font-medium text-white transition-colors hover:bg-accent disabled:opacity-50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent/60";
  return (
    <div data-testid="natural-voice-line" className="space-y-1.5 px-3 pt-1 text-[12px]">
      <p data-testid="natural-voice-status" className="break-words text-zinc-300">
        {naturalVoiceLine(st)}
      </p>
      {dl.state === "ready" && st.last_problem ? (
        <p className="break-words text-zinc-500">The last time it could not start: {st.last_problem}</p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {dl.state === "downloading" ? (
          <button type="button" data-testid="natural-voice-cancel" className={main}
            onClick={() => void press(() => post("/voice/speak/download/cancel"))}>
            Cancel
          </button>
        ) : dl.state === "ready" ? (
          <>
            <button type="button" data-testid="natural-voice-sample" className={main} disabled={sampling}
              onClick={() => void hear()}>
              Hear a sample
            </button>
            <button type="button" data-testid="natural-voice-remove" className={quiet}
              onClick={() => void press(() => del("/voice/speak/download"))}>
              Remove
            </button>
          </>
        ) : (
          <button type="button" data-testid="natural-voice-download" className={main}
            onClick={() => void press(() => post("/voice/speak/download"))}>
            {dl.state === "none" ? downloadWords(dl.size) : "Try again"}
          </button>
        )}
      </div>
      {error ? (
        <p role="alert" className="break-words text-tone-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}
