"use client";

/**
 * MODEL SERVERS › MODELS — the LARGE SPEECH MODEL for recordings (idea 33,
 * phase 33-c, D-33.2: offered once the first time a long recording is handed
 * in, through the model library). It needs no model server: it is one
 * download from its publisher, checked against the size and contents its
 * publisher lists before it is used.
 *
 * Before the press, the card says what it costs (G10): the download's size,
 * the disk it takes once unpacked, and the memory its publisher says it can
 * use, beside this PC's. One main press per state: **Get it**, **Cancel**
 * while it downloads, **Try again**, or **Remove** once it is here. While it
 * downloads the card is read again every 2 s, only while it is on screen.
 */

import { useCallback, useEffect, useState } from "react";
import { Mic } from "lucide-react";
import { Card, ErrorNote } from "@/components/ui";
import { ApiError, del, get, post } from "@/lib/api";

export interface SpeechModelView {
  name: string;
  title: string;
  state: "none" | "downloading" | "unpacking" | "ready" | "failed" | "cancelled";
  percent: number;
  size: string;
  cost: string;
  words: string;
  offered: boolean;
}

export const SPEECH_MODEL_PATH = "/fleet/library/speech";
/** While it downloads, the card is read again this often (on screen only). */
export const SPEECH_POLL_MS = 2000;

/** The card's sentence for each state. Pure. */
export function speechModelLine(v: SpeechModelView): string {
  if (v.state === "downloading") return `Downloading the large speech model: ${v.percent}%`;
  if (v.state === "unpacking") return "Checking and unpacking the large speech model…";
  if (v.state === "ready") {
    return "The large speech model is on this PC. Recordings turned into text here are heard with it.";
  }
  if (v.state === "failed" || v.state === "cancelled") return v.words;
  return (
    "A larger speech model hears recordings better than the small one that comes with the app. It runs on " +
    "this PC; nothing you record is sent anywhere."
  );
}

export function SpeechModelCard() {
  const [v, setV] = useState<SpeechModelView | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setV(await get<SpeechModelView>(SPEECH_MODEL_PATH));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const running = v?.state === "downloading" || v?.state === "unpacking";
  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => void load(), SPEECH_POLL_MS);
    return () => window.clearInterval(id);
  }, [running, load]);

  const press = useCallback(
    async (fn: () => Promise<SpeechModelView>) => {
      setError("");
      try {
        setV(await fn());
      } catch (e) {
        setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
        await load();
      }
    },
    [load],
  );

  if (!v) return null;
  const idle = v.state === "none" || v.state === "failed" || v.state === "cancelled";
  return (
    <Card title="Speech model for recordings" icon={<Mic size={15} />}>
      <div data-testid="speech-model" className="space-y-2">
        <p data-testid="speech-model-line" className="break-words text-xs leading-relaxed text-zinc-300">
          {speechModelLine(v)}
        </p>
        {idle && (
          <p data-testid="speech-model-cost" className="break-words text-[11px] leading-relaxed text-zinc-500">
            {v.cost}.
          </p>
        )}
        {error && <ErrorNote>{error}</ErrorNote>}
        <div className="flex flex-wrap items-center gap-3">
          {idle && (
            <button
              type="button"
              data-testid="speech-model-get"
              onClick={() => void press(() => post<SpeechModelView>(`${SPEECH_MODEL_PATH}/download`, {}))}
              className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-black"
            >
              {v.state === "none" ? `Get it (${v.size})` : "Try again"}
            </button>
          )}
          {v.state === "downloading" && (
            <button
              type="button"
              data-testid="speech-model-cancel"
              onClick={() => void press(() => post<SpeechModelView>(`${SPEECH_MODEL_PATH}/cancel`, {}))}
              className="rounded-md border border-white/10 px-3 py-1.5 text-xs text-zinc-200"
            >
              Cancel
            </button>
          )}
          {v.state === "ready" && (
            <button
              type="button"
              data-testid="speech-model-remove"
              onClick={() => void press(() => del<SpeechModelView>(SPEECH_MODEL_PATH))}
              className="text-xs text-zinc-400 underline decoration-white/20 underline-offset-2 hover:text-zinc-200"
            >
              Remove
            </button>
          )}
        </div>
      </div>
    </Card>
  );
}

export default SpeechModelCard;
