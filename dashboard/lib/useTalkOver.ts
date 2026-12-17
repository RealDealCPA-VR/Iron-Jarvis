"use client";

/**
 * Voice Chat's microphone while a reply is read aloud (next leaps 37-a,
 * build-out plan R4.8, idea 37): the chat page's one place for it.
 *
 * - The mic is held while a reply is being written, and while THIS
 *   COMPUTER'S OWN voice reads (that voice plays outside the page, so the
 *   microphone's echo cancelling cannot hear it and the mic would take the
 *   reply's own words): as before 37-a.
 * - While the NATURAL voice reads (or, 37-d, OpenAI's voice, which plays in
 *   the page the same way), the mic stays open (it plays in the page,
 *   where `echoCancellation: true` hears it), so the user can talk over it:
 *   a live guess of two or more words (`isBargeIn`) stops it at once
 *   (`tts.cancel()`), and what they go on to say is kept and sent on the
 *   pause, as always. What the mic heard while the voice read and nobody
 *   talked over it is dropped (`dropHeard`): it was the voice itself.
 * - A reading handed to this computer's own voice part way (the natural
 *   voice or OpenAI's could not read it) holds the mic from then on: `useTTS`
 *   reports `engine: "system"` for it, and what the mic heard over the
 *   in-page voice before that is dropped.
 * - Esc stops a reply being read aloud: `useTTS` owns that key, so it works
 *   on every page that reads aloud, not only here.
 */

import { useCallback, useEffect, useRef } from "react";
import { isBargeIn } from "@/lib/naturalVoice";

export interface TalkOverTTS {
  speaking: boolean;
  /** 37-d: "openai" plays in the page too, like the natural voice. */
  engine: "this_pc" | "system" | "openai";
  cancel: () => void;
}

export interface TalkOverMic {
  listening: boolean;
  interim: string;
  start: () => void;
  stop: () => void;
  reset: () => void;
}

export interface TalkOver {
  /** Talking over the voice is on (Voice Chat, the natural voice reading). */
  bargeInOn: boolean;
  /** True while what the mic hears must not reach the message box. */
  dropHeard: () => boolean;
}

export function useTalkOver(opts: {
  voiceMode: boolean;
  busy: boolean;
  tts: TalkOverTTS;
  dictation: TalkOverMic;
  /** The page's count of dictated characters already put in the box. */
  onHeardReset: () => void;
}): TalkOver {
  const { voiceMode, busy, tts, dictation, onHeardReset } = opts;
  // 37-d: OpenAI's voice plays through the page's audio as the natural
  // voice does, so echo cancelling hears it and talking over it works too.
  const bargeInOn = voiceMode && (tts.engine === "this_pc" || tts.engine === "openai");
  const bargedRef = useRef(false);
  // The mic was opened over an in-page voice during this reading. When the
  // reading is then handed to this computer's own voice (`engine` turns
  // "system": the in-page voice failed), the mic is held at once and what it
  // heard over the voice is dropped: it was the voice itself.
  const overRef = useRef(false);

  // A new reading, or a new turn (the words said over the last one were
  // sent), starts with no talk-over yet. Runs before the effects below.
  const wasSpeakingRef = useRef(false);
  const wasBusyRef = useRef(false);
  useEffect(() => {
    if (tts.speaking && !wasSpeakingRef.current) {
      bargedRef.current = false;
      overRef.current = false;
    }
    if (busy && !wasBusyRef.current) bargedRef.current = false;
    wasSpeakingRef.current = tts.speaking;
    wasBusyRef.current = busy;
  }, [tts.speaking, busy]);

  // The mic's schedule in Voice Chat (and its start on entering it).
  useEffect(() => {
    if (!voiceMode) return;
    if (tts.speaking && bargeInOn) {
      overRef.current = true;
      if (!dictation.listening) {
        dictation.reset();
        onHeardReset();
        dictation.start();
      }
      return;
    }
    if (busy && bargeInOn && bargedRef.current) {
      // The user talked over a reply that is still being written: keep
      // listening; what they say is sent on the pause once it is done.
      if (!dictation.listening) dictation.start();
      return;
    }
    if (busy || tts.speaking) {
      dictation.stop();
      if (tts.speaking && overRef.current && !bargedRef.current) {
        dictation.reset();
        onHeardReset();
      }
    } else if (dictation.listening) {
      // The voice finished by itself: what was heard over it is dropped.
      if (!bargedRef.current) {
        dictation.reset();
        onHeardReset();
      }
    } else {
      dictation.reset();
      onHeardReset();
      dictation.start();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [voiceMode, busy, tts.speaking, bargeInOn]);

  // Talking over the natural voice stops it.
  useEffect(() => {
    if (!bargeInOn || !tts.speaking) return;
    if (isBargeIn(dictation.interim)) {
      bargedRef.current = true;
      tts.cancel();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dictation.interim, bargeInOn, tts.speaking]);

  const dropHeard = useCallback(
    () => tts.speaking && !bargedRef.current && (bargeInOn || overRef.current),
    [bargeInOn, tts.speaking],
  );
  return { bargeInOn, dropHeard };
}
