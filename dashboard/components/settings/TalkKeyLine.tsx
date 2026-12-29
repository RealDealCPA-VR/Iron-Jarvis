"use client";

/**
 * Settings › System › Desktop app: the TALK KEY's line (next leaps 37-b,
 * R4.9, D-37.2), drawn under the section's heading beside its row ("Talk key:
 * talk to Iron Jarvis from any program", with Undo like every row).
 *
 * The row says what was picked; this line says what the desktop app REALLY
 * holds (lib/talkKey): on with its key, taken by another program (so no key
 * is held), off, or not set. Read when the section opens and again, asking
 * the desktop app to read the setting at once, whenever a change names the
 * row. In a browser there is no desktop app to ask, and the line says so.
 *
 * 37-c: under it, while Hold to talk is on, one more sentence says whether it
 * really started (lib/voiceSwitches `holdWords`): on, needs a talk key, or
 * could not start on this PC (then the key works by pressing it twice).
 */

import { useEffect, useState } from "react";
import { Mic } from "lucide-react";
import { isDesktopShell } from "@/lib/desktopShell";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { useEvents } from "@/lib/useEvents";
import { readTalkKey, refreshTalkKey, TALK_SHORTCUT_SETTING, talkKeyWords, type TalkKeyState } from "@/lib/talkKey";
import { holdWords, readVoiceSwitches, refreshVoiceSwitches, TALK_HOLD_SETTING, type HoldState } from "@/lib/voiceSwitches";

export const TALK_KEY_BROWSER_WORDS =
  "The talk key belongs to the Iron Jarvis desktop app. In a browser tab there is none.";

const CONFIG_EVENTS = { types: ["config.changed"] };

/** Does this `config.changed` payload name the talk key's row? Pure. */
export function namesTalkKey(payload: unknown): boolean {
  if (!payload || typeof payload !== "object") return false;
  const keys = (payload as { keys?: unknown }).keys;
  return Array.isArray(keys) && keys.includes(TALK_SHORTCUT_SETTING);
}

/** 37-c: does this `config.changed` payload name Hold to talk's row? Pure. */
export function namesTalkHold(payload: unknown): boolean {
  if (!payload || typeof payload !== "object") return false;
  const keys = (payload as { keys?: unknown }).keys;
  return Array.isArray(keys) && keys.includes(TALK_HOLD_SETTING);
}

export function TalkKeyLine() {
  const [state, setState] = useState<TalkKeyState | null | "browser" | "reading">("reading");
  const [hold, setHold] = useState<HoldState | null>(null);
  const epoch = useDaemonEpoch();
  const { events } = useEvents(5, CONFIG_EVENTS);
  const newest = events.length ? events[0] : null; // the window is newest first
  const changeId = newest && namesTalkKey(newest.payload) ? newest.id : "";
  const holdChangeId = newest && namesTalkHold(newest.payload) ? newest.id : "";

  useEffect(() => {
    let live = true;
    if (!isDesktopShell()) {
      setState("browser");
      return;
    }
    void (changeId ? refreshTalkKey() : readTalkKey()).then((s) => {
      if (live) setState(s);
    });
    return () => {
      live = false;
    };
  }, [changeId, epoch]);

  // 37-c: Hold to talk, read with the key (a fresh read when either row changed).
  useEffect(() => {
    let live = true;
    if (!isDesktopShell()) return;
    void (changeId || holdChangeId ? refreshVoiceSwitches() : readVoiceSwitches()).then((v) => {
      if (live) setHold(v?.talkHold ?? null);
    });
    return () => {
      live = false;
    };
  }, [changeId, holdChangeId, epoch]);

  if (state === "reading" || state === null) return null;
  const words = state === "browser" ? TALK_KEY_BROWSER_WORDS : talkKeyWords(state);
  const held = state === "browser" ? null : holdWords(hold);
  return (
    <>
      <p data-testid="talk-key-line" className="flex items-start gap-2 px-3 pt-1 text-[12px] leading-relaxed text-zinc-500">
        <Mic size={12} className="mt-0.5 shrink-0" aria-hidden />
        <span className="min-w-0">{words}</span>
      </p>
      {held && (
        <p data-testid="talk-hold-line" className="px-3 pl-[2.1rem] pt-0.5 text-[12px] leading-relaxed text-zinc-500">
          {held}
        </p>
      )}
    </>
  );
}
