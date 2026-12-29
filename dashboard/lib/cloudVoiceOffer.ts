"use client";

/**
 * Next leaps 37-d (build-out plan R5.31, idea 37): Settings › Voice offers
 * "OpenAI voice" in "Voice: how replies are read" ONLY when an OpenAI key is
 * on Connections (the daemon's `GET /voice/speak/status` says `openai_key`),
 * and it is used only after you pick it. Once picked it stays in the list,
 * so the row never shows a value it cannot name.
 */

import { useEffect, useRef, useState } from "react";
import { get } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";

/** The row and its one cloud choice. */
export const VOICE_BACKEND_KEY = "voice_speak_backend";
export const CLOUD_VOICE_OPTION = "openai";

/** The row's choices to draw: OpenAI's voice only with a key saved, or when
 *  it is already the value. `keySaved` null = not known yet (not offered).
 *  Pure. */
export function voiceBackendChoices<T extends { value: string }>(
  options: T[],
  keySaved: boolean | null,
  current: unknown,
): T[] {
  if (keySaved === true || current === CLOUD_VOICE_OPTION) return options;
  return options.filter((o) => o.value !== CLOUD_VOICE_OPTION);
}

/** Whether an OpenAI key is on Connections, asked only when `active` (the
 *  one row that needs it), again when the window comes back (a key added on
 *  Connections meanwhile). null until known; false when it cannot be read. */
export function useOpenAIKeySaved(active: boolean): boolean | null {
  const daemonEpoch = useDaemonEpoch();
  const [saved, setSaved] = useState<boolean | null>(null);
  const seqRef = useRef(0);
  useEffect(() => {
    if (!active) return;
    let live = true;
    const read = () => {
      const seq = ++seqRef.current;
      let asked: Promise<{ openai_key?: boolean }>;
      try {
        asked = get<{ openai_key?: boolean }>("/voice/speak/status");
      } catch {
        asked = Promise.reject(new Error("no status"));
      }
      Promise.resolve(asked)
        .then((st) => {
          if (live && seq === seqRef.current) setSaved(st?.openai_key === true);
        })
        .catch(() => {
          if (live && seq === seqRef.current) setSaved(false);
        });
    };
    read();
    window.addEventListener("focus", read);
    return () => {
      live = false;
      seqRef.current += 1;
      window.removeEventListener("focus", read);
    };
  }, [active, daemonEpoch]);
  return saved;
}
