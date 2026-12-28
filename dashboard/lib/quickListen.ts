/**
 * QUICK ASK LISTENING: the talk key's page half (next leaps 37-b, R4.9).
 *
 * A press of the talk key in any program opens Quick Ask's answer window on
 * `/chat?new=1&compact=1&popout=1&listen=1` (desktop/main.js `pressTalkKey`),
 * or, when the window is already on screen, tells its page to listen
 * (`quick-ask:listen`). The page then:
 *  - starts the ordinary dictation engine at once (lib/useDictation: the
 *    offline `/voice/stream` engine in the desktop app; nothing new is heard
 *    or sent anywhere) and shows it as the Voice Chat strip does: a red dot,
 *    the word listening and the words as they are heard;
 *  - sends on a pause, by the Voice Chat rule (the page's `VoiceAutoSend`,
 *    armed by `active`), or at once when the key is pressed again
 *    (`quick-ask:stop-listening` → `finish`: the words still being heard go
 *    into the box first, the microphone stops, and the box is sent once the
 *    last words are in);
 *  - reads THAT reply aloud, that turn only (`isSpokenTurn`), even with
 *    "Read replies aloud" off: the press is the consent.
 *
 * THE MICROPHONE IS OPEN ONLY BETWEEN THE PRESS AND THE SEND. It stops on
 * the send (a pause or the second press), on Esc (nothing is sent; Esc does
 * that one thing, the window stays), when the window is hidden
 * (`quick-ask:mic-off`, or the page told it is hidden; the talk key's reply
 * is then no longer read aloud: `onHidden`) and when nothing is heard for
 * `QUICK_LISTEN_IDLE_MS` (one line says so). One press listens at most
 * `QUICK_LISTEN_MAX_MS`, then sends what it heard. The page tells the
 * desktop app whether it listens and whether its microphone is open
 * (`quickAsk.listening({active, mic})`: on a change and on every press,
 * even one whose microphone could not open; nothing before the first), and
 * the desktop app shows the microphone on the tray (and the main window's
 * taskbar button) exactly while `mic`.
 *
 * Only Quick Ask's answer window listens from its address
 * (`wantsListen`): a `?listen=1` in the main window, in a link or in a
 * browser never opens the microphone.
 *
 * HOLD TO TALK (next leaps 37-c): when the press is the talk key held DOWN
 * (the `talk_hold` setting; desktop/main.js `onTalkHookEvent`), the page is
 * told so (`quickAsk.held()` when it starts, `quickAsk.onHold(false)` when a
 * tap let go): while `held`, a pause never sends and nothing-heard never
 * closes the microphone; letting go of the key sends what was heard (the
 * desktop's `quick-ask:stop-listening`, as the second press). The longest
 * listen still applies.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { hasOpenModal } from "@/components/Modal";

/** The address flag the talk key opens the answer window with. */
export const QUICK_LISTEN_PARAM = "listen";
/** Nothing heard for this long with the microphone open: it closes. */
export const QUICK_LISTEN_IDLE_MS = 20_000;
/** The longest one press listens; then what was heard is sent. */
export const QUICK_LISTEN_MAX_MS = 120_000;
/** After the second press, how long the last words have to arrive (a clip
 *  being transcribed says so within this time) before the box is sent. */
export const QUICK_LISTEN_SETTLE_MS = 400;
/** How long a turn the talk key sent waits to be the turn that starts. */
export const SPOKEN_TURN_TTL_MS = 2 * 60_000;

export const NOTHING_HEARD_WORDS = "Nothing was heard, so the microphone closed.";

/** The words for a microphone that could not open, with the reason. */
export function micUnavailableWords(reason: string): string {
  return `The microphone could not open: ${reason}`;
}

type ListenBridge = {
  listening?: unknown;
  onListen?: unknown;
  onStopListening?: unknown;
  onMicOff?: unknown;
  held?: unknown;
  onHold?: unknown;
};

function bridge(): ListenBridge | null {
  if (typeof window === "undefined") return null;
  try {
    const b = (window as unknown as { ironjarvis?: { quickAsk?: ListenBridge } }).ironjarvis?.quickAsk;
    return b && typeof b === "object" ? b : null;
  } catch {
    return null;
  }
}

/** Does this landing ask to listen? Only in Quick Ask's answer window (the
 *  desktop's own word, `answerWindow`): anywhere else a `?listen=1` never
 *  opens the microphone. Pure. */
export function wantsListen(search: string, answerWindow: boolean): boolean {
  if (!answerWindow) return false;
  try {
    return new URLSearchParams(search).get(QUICK_LISTEN_PARAM) === "1";
  } catch {
    return false;
  }
}

/** The turn the talk key sent: its words and when. */
export interface SpokenTurn {
  text: string;
  at: number;
}

/** Is the turn starting now the one the talk key sent (its words, lately)?
 *  Then its reply is read aloud, that turn only. Pure. */
export function isSpokenTurn(held: SpokenTurn | null, asked: unknown, now: number): boolean {
  if (!held || !held.text) return false;
  const age = now - held.at;
  if (!(age >= 0 && age <= SPOKEN_TURN_TTL_MS)) return false;
  const m = asked as { role?: unknown; content?: unknown } | null | undefined;
  return !!m && m.role === "user" && typeof m.content === "string" && m.content.trim() === held.text;
}

/** What the hook needs of the page's ONE dictation engine. */
export interface ListenDictation {
  supported: boolean;
  reason: string | null;
  listening: boolean;
  processing: boolean;
  interim: string;
  transcript: string;
  error: string | null;
  start: () => void;
  stop: () => void;
  reset: () => void;
}

export interface QuickListenOptions {
  /** This page is Quick Ask's answer window (the only one that hears a press). */
  compact: boolean;
  dictation: ListenDictation;
  /** Stop anything being read aloud (the microphone must not hear it). */
  hush: () => void;
  /** A new listen begins: the page forgets what it already put in the box. */
  onStart: () => void;
  /** The words still being heard, put in the box before the microphone stops
   *  (the offline engine drops them when it stops). */
  keepWords: (words: string) => void;
  /** Send what is in the box (the page marks that turn as spoken). */
  sendHeard: () => void;
  /** The window was hidden (its close button, Esc, `quick-ask:mic-off`):
   *  the page stops reading the talk key's reply aloud, and a send already
   *  asked for goes on unread. */
  onHidden?: () => void;
}

export interface QuickListen {
  /** A press is being answered: listening, or the microphone opening. */
  active: boolean;
  /** 37-c: the talk key is held down (Hold to talk): letting go sends, a
   *  pause does not. */
  held: boolean;
  /** The second press came: the last words are arriving, then the send. */
  finishing: boolean;
  /** One line when the microphone closed by itself or could not open. */
  note: string | null;
  start: () => void;
  /** Stop and send what was heard (the second press). */
  finish: () => void;
  /** Stop without sending (Esc, the window hidden). */
  cancel: () => void;
  /** The page's own send on a pause went out: the microphone stops. */
  sent: () => void;
  clearNote: () => void;
}

export function useQuickListen(o: QuickListenOptions): QuickListen {
  const [active, setActive] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [held, setHeld] = useState(false);
  // Every press is reported, even one whose microphone could not open at
  // all (it never draws as listening, so the desktop would still wait for it).
  const [presses, setPresses] = useState(0);
  const optsRef = useRef(o);
  optsRef.current = o;
  const activeRef = useRef(false);
  const finishingRef = useRef(false);

  const end = useCallback(() => {
    activeRef.current = false;
    setActive(false);
    setWaiting(false);
    setHeld(false);
  }, []);

  // Open the microphone, once the engine knows it can (it asks Iron Jarvis
  // first: `supported` is false until then, with no reason yet).
  const begin = useCallback(() => {
    const { dictation } = optsRef.current;
    if (!dictation.supported) {
      if (dictation.reason) {
        setNote(micUnavailableWords(dictation.reason));
        end();
      } else {
        setWaiting(true);
      }
      return;
    }
    setWaiting(false);
    optsRef.current.hush();
    dictation.reset();
    optsRef.current.onStart();
    dictation.start();
  }, [end]);

  const start = useCallback(() => {
    if (activeRef.current) return;
    setNote(null);
    finishingRef.current = false;
    setFinishing(false);
    activeRef.current = true;
    setActive(true);
    setPresses((n) => n + 1);
    // 37-c: is this press the talk key held down? Asked once; a tap that
    // let go meanwhile answers no (and says so again through onHold).
    setHeld(false);
    const ask = bridge()?.held;
    if (typeof ask === "function") {
      try {
        Promise.resolve((ask as () => unknown)())
          .then((down) => {
            if (activeRef.current && down === true) setHeld(true);
          })
          .catch(() => {});
      } catch {
        /* an older desktop app: never held */
      }
    }
    begin();
  }, [begin]);

  const cancel = useCallback(() => {
    const was = activeRef.current || finishingRef.current;
    finishingRef.current = false;
    setFinishing(false);
    if (!activeRef.current && !was) return;
    end();
    optsRef.current.dictation.stop();
  }, [end]);

  const finish = useCallback(() => {
    if (!activeRef.current) return;
    end();
    const d = optsRef.current.dictation;
    const tail = (d.interim || "").trim();
    if (tail) optsRef.current.keepWords(tail);
    d.stop();
    finishingRef.current = true;
    setFinishing(true);
  }, [end]);

  const sent = useCallback(() => {
    if (!activeRef.current) return;
    end();
    optsRef.current.dictation.stop();
  }, [end]);

  const clearNote = useCallback(() => setNote(null), []);

  const d = o.dictation;

  // Waiting for the engine to say whether it can listen.
  useEffect(() => {
    if (!waiting || !activeRef.current) return;
    if (d.supported || d.reason) begin();
  }, [waiting, d.supported, d.reason, begin]);

  // The engine stopped by itself (an error, the stream closed): the press is
  // over; cancel any pending delayed send too so an errored clip is never sent.
  useEffect(() => {
    if ((activeRef.current || finishingRef.current) && d.error) {
      end();
      finishingRef.current = false;
      setFinishing(false);
    }
  }, [d.error, end]);

  // The second press: once the microphone is closed and the last words are
  // in (nothing transcribing for QUICK_LISTEN_SETTLE_MS), send the box.
  useEffect(() => {
    if (!finishing || d.listening || d.processing || d.error) return;
    const t = setTimeout(() => {
      if (!finishingRef.current) return;
      finishingRef.current = false;
      setFinishing(false);
      optsRef.current.sendHeard();
    }, QUICK_LISTEN_SETTLE_MS);
    return () => clearTimeout(t);
  }, [finishing, d.listening, d.processing, d.error]);

  // Nothing heard for QUICK_LISTEN_IDLE_MS: the microphone closes (said in
  // one line); words heard and then quiet that long: they are sent. Not
  // while the talk key is held (37-c): letting go is the send.
  useEffect(() => {
    if (!active || !d.listening || held) return;
    const heard = !!(d.transcript.trim() || d.interim.trim());
    const t = setTimeout(() => {
      if (!activeRef.current) return;
      if (heard) {
        finish();
      } else {
        cancel();
        setNote(NOTHING_HEARD_WORDS);
      }
    }, QUICK_LISTEN_IDLE_MS);
    return () => clearTimeout(t);
  }, [active, d.listening, held, d.transcript, d.interim, finish, cancel]);

  // One press listens at most QUICK_LISTEN_MAX_MS.
  useEffect(() => {
    if (!active) return;
    const t = setTimeout(() => {
      if (activeRef.current) finish();
    }, QUICK_LISTEN_MAX_MS);
    return () => clearTimeout(t);
  }, [active, finish]);

  // Esc while listening (or while the last words arrive) stops the
  // microphone and sends nothing. It does that one thing: the window stays
  // (the answer window hides on an Esc nobody took).
  useEffect(() => {
    if (!active && !finishing) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing || hasOpenModal()) return;
      e.preventDefault();
      e.stopPropagation();
      cancel();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [active, finishing, cancel]);

  // The window hidden (the desktop's `quick-ask:mic-off`, or the page told
  // it is hidden): a listen stops, a send already asked for goes on, and the
  // page stops reading the talk key's reply aloud (`onHidden`).
  const hidden = useCallback(() => {
    if (activeRef.current) cancel();
    optsRef.current.onHidden?.();
  }, [cancel]);

  useEffect(() => {
    if (!o.compact) return;
    const onHide = () => {
      if (document.visibilityState === "hidden") hidden();
    };
    document.addEventListener("visibilitychange", onHide);
    return () => document.removeEventListener("visibilitychange", onHide);
  }, [o.compact, hidden]);

  // The desktop's presses reach the answer window's page only.
  useEffect(() => {
    if (!o.compact) return;
    const b = bridge();
    const offs: Array<() => void> = [];
    const hear = (fn: unknown, cb: () => void) => {
      if (typeof fn !== "function") return;
      try {
        const off = (fn as (cb: () => void) => unknown)(cb);
        if (typeof off === "function") offs.push(off as () => void);
      } catch {
        /* an older desktop app */
      }
    };
    hear(b?.onListen, () => start());
    hear(b?.onStopListening, () => finish());
    hear(b?.onMicOff, () => hidden());
    // 37-c: a tap let go of the key: a pause sends again.
    if (typeof b?.onHold === "function") {
      try {
        const off = (b.onHold as (cb: (down: boolean) => void) => unknown)((down) => {
          if (activeRef.current) setHeld(down === true);
        });
        if (typeof off === "function") offs.push(off as () => void);
      } catch {
        /* an older desktop app */
      }
    }
    return () => offs.forEach((off) => off());
  }, [o.compact, start, finish, hidden]);

  // The desktop shows the microphone outside the window exactly while it is
  // open here (and knows when a press has been answered). Said on a change
  // and on every press; nothing before the first press.
  const busy = active || waiting || finishing;
  const mic = (active || finishing) && d.listening;
  const reportedRef = useRef({ busy: false, mic: false, presses: 0 });
  useEffect(() => {
    if (!o.compact) return;
    const last = reportedRef.current;
    if (last.busy === busy && last.mic === mic && last.presses === presses) return;
    reportedRef.current = { busy, mic, presses };
    const fn = bridge()?.listening;
    if (typeof fn !== "function") return;
    try {
      const r = (fn as (s: { active: boolean; mic: boolean }) => unknown)({ active: busy, mic });
      if (r && typeof (r as Promise<unknown>).catch === "function") (r as Promise<unknown>).catch(() => {});
    } catch {
      /* an older desktop app */
    }
  }, [o.compact, busy, mic, presses]);

  return { active, held, finishing, note, start, finish, cancel, sent, clearNote };
}
