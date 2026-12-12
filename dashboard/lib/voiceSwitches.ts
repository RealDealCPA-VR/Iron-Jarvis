/**
 * HOLD TO TALK and "HEY JARVIS" (next leaps 37-c, R5.30, D-37.3): the page's
 * half.
 *
 * Both are settings that start OFF (`talk_hold` in Settings › System ›
 * Desktop app, `wake_word` in Settings › Models › Voice), and both are done by
 * the desktop app (desktop/main.js): Hold to talk watches the talk key's own
 * key only while it is on (never in a Linux Wayland session, where it could
 * not hear the key); "Hey Jarvis" keeps one hidden listening window while it
 * is on, paused under Emergency stop, while the PC is locked and on battery
 * below 20%, and never listens on a system whose lock the desktop app cannot
 * hear (Linux).
 *
 * What the desktop app really does is read from it, never assumed: the
 * shell's state (`shell.getState()`: `talkHold {on, live, why}`, `wakeWord
 * {on, listening, why}`) or a fresh read (`voiceSwitches.refresh()`). What
 * listening costs the processor comes from Iron Jarvis (`/voice/wake/status`,
 * which measures it).
 */

import { get } from "@/lib/api";
import { shellBridge } from "@/lib/desktopShell";

/** The settings (settings/schema.py). */
export const TALK_HOLD_SETTING = "talk_hold";
export const WAKE_WORD_SETTING = "wake_word";
/** Emergency stop's own setting: "Hey Jarvis" pauses while it is on. */
export const EMERGENCY_STOP_SETTING = "autonomy_kill_switch";

export type HoldWhy = "no-key" | "failed" | "unsupported" | null;
export interface HoldState {
  on: boolean;
  live: boolean;
  why: HoldWhy;
}

export type WakeWhy =
  | "emergency"
  | "locked"
  | "battery"
  | "no-mic"
  | "no-model"
  | "lost"
  | "unsupported"
  | "failed"
  | "off"
  | null;
export interface WakeState {
  on: boolean;
  listening: boolean;
  why: WakeWhy;
}

export interface VoiceSwitches {
  talkHold: HoldState | null;
  wakeWord: WakeState | null;
}

const HOLD_WHY: readonly string[] = ["no-key", "failed", "unsupported"];
const WAKE_WHY: readonly string[] = [
  "emergency",
  "locked",
  "battery",
  "no-mic",
  "no-model",
  "lost",
  "unsupported",
  "failed",
  "off",
];

/** Hold to talk and "Hey Jarvis" out of `shell.getState()` or a
 *  `voiceSwitches.refresh()` answer; each null when the desktop app does not
 *  say (an older one, a refused read). Pure. */
export function voiceSwitchesOf(state: unknown): VoiceSwitches {
  const s = state && typeof state === "object" ? (state as Record<string, unknown>) : {};
  const h = s.talkHold && typeof s.talkHold === "object" ? (s.talkHold as Record<string, unknown>) : null;
  const w = s.wakeWord && typeof s.wakeWord === "object" ? (s.wakeWord as Record<string, unknown>) : null;
  return {
    talkHold: h
      ? {
          on: h.on === true,
          live: h.live === true,
          why: typeof h.why === "string" && HOLD_WHY.includes(h.why) ? (h.why as HoldWhy) : null,
        }
      : null,
    wakeWord: w
      ? {
          on: w.on === true,
          listening: w.listening === true,
          why: typeof w.why === "string" && WAKE_WHY.includes(w.why) ? (w.why as WakeWhy) : null,
        }
      : null,
  };
}

/** Both, as the desktop app holds them now; null outside it. Never throws. */
export async function readVoiceSwitches(): Promise<VoiceSwitches | null> {
  const fn = shellBridge()?.getState;
  if (typeof fn !== "function") return null;
  try {
    return voiceSwitchesOf(await fn());
  } catch {
    return null;
  }
}

/** Ask the desktop app to read both settings again NOW (just after one was
 *  saved), and say what it holds. Null outside it. Never throws. */
export async function refreshVoiceSwitches(): Promise<VoiceSwitches | null> {
  try {
    const b = (window as unknown as { ironjarvis?: { voiceSwitches?: { refresh?: unknown } } }).ironjarvis
      ?.voiceSwitches;
    const fn = b?.refresh;
    if (typeof fn !== "function") return readVoiceSwitches();
    const got = await (fn as () => Promise<unknown>)();
    return got ? voiceSwitchesOf(got) : null;
  } catch {
    return null;
  }
}

/** The sentence under the talk key's line for Hold to talk, or null while it
 *  is off (the row says so). Pure. */
export function holdWords(h: HoldState | null): string | null {
  if (!h || !h.on) return null;
  if (h.live) return "Hold to talk is on: hold the talk key, talk, and let go to send.";
  if (h.why === "no-key") return "Hold to talk needs a talk key: pick one above.";
  if (h.why === "failed") {
    return "Hold to talk could not start on this PC, so the talk key works by pressing it twice: once to talk, again to send.";
  }
  if (h.why === "unsupported") {
    return "Hold to talk does not work on this desktop yet: it cannot hear a held key here. The talk key works by pressing it twice: once to talk, again to send.";
  }
  return "Turning on Hold to talk: the desktop app picks it up within about 15 seconds.";
}

/** `/voice/wake/status`: on, why Iron Jarvis pauses it, whether a
 *  microphone streams to it, and the processor share it takes. */
export interface WakeStatus {
  on: boolean;
  paused: string;
  listening: boolean;
  cpu_percent: number | null;
  measured_seconds: number;
}

export async function readWakeStatus(): Promise<WakeStatus | null> {
  try {
    return await get<WakeStatus>("/voice/wake/status");
  } catch {
    return null;
  }
}

/** The processor share in words: "less than 0.1%" or "about 0.4%". Pure. */
export function cpuWords(percent: number | null | undefined): string | null {
  if (typeof percent !== "number" || !Number.isFinite(percent) || percent < 0) return null;
  if (percent < 0.1) return "less than 0.1%";
  return `about ${percent < 10 ? percent.toFixed(1) : Math.round(percent)}%`;
}

export const WAKE_BROWSER_WORDS =
  'Listening for "Hey Jarvis" belongs to the Iron Jarvis desktop app. In a browser tab it never listens.';

/** Why it does not listen, in words. Pure. */
const WAKE_PAUSE_WORDS: Record<Exclude<WakeWhy, null | "off">, string> = {
  emergency: "Paused while Emergency stop is on.",
  locked: "Paused while this PC is locked.",
  battery: "Paused: this PC is on battery below 20%.",
  "no-mic": "Paused: the microphone could not open. It tries again in a minute.",
  "no-model": "Paused: the offline speech model is not on this PC.",
  lost: "Paused: Iron Jarvis could not be reached. It tries again shortly.",
  unsupported:
    "Not available on this system yet: the desktop app cannot tell here when the PC is locked, so it never listens.",
  failed: "Stopped: listening stopped working three times in a row. Turn this off and on again to try once more.",
};

/** The line under the Voice section for "Hey Jarvis", or null while it is
 *  off (the row says so). `shell` is what the desktop app holds; `status` is
 *  Iron Jarvis's own word (with the processor share). When the desktop app
 *  answered, ITS word says whether a microphone is open (a socket Iron Jarvis
 *  still counts is not a microphone); Iron Jarvis's status gives only the
 *  share then. Pure. */
export function wakeWords(shell: WakeState | null, status: WakeStatus | null): string | null {
  const on = shell ? shell.on : status?.on === true;
  if (!on) return null;
  if (status?.paused === "emergency_stop") return WAKE_PAUSE_WORDS.emergency;
  const why = shell?.why ?? null;
  if (why && why !== "off") return WAKE_PAUSE_WORDS[why];
  const listening = shell ? shell.listening : status?.listening === true;
  if (listening) {
    const share = cpuWords(status?.cpu_percent);
    return share
      ? `Listening for "Hey Jarvis". It takes ${share} of this PC's processor.`
      : `Listening for "Hey Jarvis". Its share of this PC's processor shows here after a few seconds.`;
  }
  return 'Turning on "Hey Jarvis": the desktop app picks it up within about 15 seconds.';
}
