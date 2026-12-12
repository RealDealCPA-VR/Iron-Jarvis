"use client";

/**
 * Settings › Models › Voice: the "HEY JARVIS" line (next leaps 37-c, R5.30,
 * D-37.3), under the section's heading beside its row ('Voice: listen for
 * "Hey Jarvis"', off until turned on, with Undo like every row).
 *
 * The row says what was picked; this line says what really happens
 * (lib/voiceSwitches): listening, with the share of this PC's processor the
 * speech model and the hidden listening window take as measured (Iron Jarvis
 * measures the first, the desktop app the second), or paused and why (Emergency stop, the PC
 * locked, on battery below 20%, no microphone). Nothing while it is off. Read
 * when the section opens, again when a change names its row or Emergency
 * stop, and every 15 seconds while it is on and this line is on screen.
 */

import { useEffect, useState } from "react";
import { Mic } from "lucide-react";
import { isDesktopShell } from "@/lib/desktopShell";
import { useEvents } from "@/lib/useEvents";
import {
  EMERGENCY_STOP_SETTING,
  WAKE_BROWSER_WORDS,
  WAKE_WORD_SETTING,
  readVoiceSwitches,
  readWakeStatus,
  refreshVoiceSwitches,
  wakeWords,
} from "@/lib/voiceSwitches";
import { NaturalVoiceLine } from "@/components/settings/NaturalVoiceLine";

/** While it is on and this line is on screen, read again this often. */
export const WAKE_LINE_POLL_MS = 15_000;

const CONFIG_EVENTS = { types: ["config.changed"] };

/** Does this `config.changed` payload name "Hey Jarvis" or Emergency stop? Pure. */
export function namesWakeWord(payload: unknown): boolean {
  if (!payload || typeof payload !== "object") return false;
  const keys = (payload as { keys?: unknown }).keys;
  return Array.isArray(keys) && (keys.includes(WAKE_WORD_SETTING) || keys.includes(EMERGENCY_STOP_SETTING));
}

export function WakeWordLine() {
  const [words, setWords] = useState<string | null>(null);
  const [on, setOn] = useState(false);
  const [beat, setBeat] = useState(0);
  const { events } = useEvents(5, CONFIG_EVENTS);
  const newest = events.length ? events[0] : null; // the window is newest first
  const changeId = newest && namesWakeWord(newest.payload) ? newest.id : "";

  useEffect(() => {
    let live = true;
    const shell = isDesktopShell();
    void (async () => {
      const status = await readWakeStatus();
      if (!shell) {
        if (live) {
          setOn(false);
          setWords(status?.on ? WAKE_BROWSER_WORDS : null);
        }
        return;
      }
      const sw = changeId ? await refreshVoiceSwitches() : await readVoiceSwitches();
      if (!live) return;
      const w = sw?.wakeWord ?? null;
      setOn(w ? w.on : status?.on === true);
      setWords(wakeWords(w, status));
    })();
    return () => {
      live = false;
    };
  }, [changeId, beat]);

  // Paced: only while it is on, only while this line is on screen and the
  // page is visible.
  useEffect(() => {
    if (!on) return;
    const t = setInterval(() => {
      if (typeof document === "undefined" || document.visibilityState === "visible") setBeat((n) => n + 1);
    }, WAKE_LINE_POLL_MS);
    return () => clearInterval(t);
  }, [on]);

  if (!words) return null;
  return (
    <p data-testid="wake-word-line" className="flex items-start gap-2 px-3 pt-1 text-[12px] leading-relaxed text-zinc-500">
      <Mic size={12} className="mt-0.5 shrink-0" aria-hidden />
      <span className="min-w-0">{words}</span>
    </p>
  );
}

/** The Voice section's lines: the natural voice (37-a), then "Hey Jarvis". */
export function VoiceSectionLines() {
  return (
    <>
      <NaturalVoiceLine />
      <WakeWordLine />
    </>
  );
}
