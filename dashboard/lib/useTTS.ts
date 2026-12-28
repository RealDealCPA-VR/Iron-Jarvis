"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { plainText } from "@/lib/plainText";
import {
  DEVICE_READ_ALOUD_KEY,
  READ_ALOUD_STORAGE_KEY,
  onDeviceSetting,
  writeDeviceSetting,
} from "@/lib/deviceSettings";
import { withoutPlaceLinks } from "@/lib/sourceLink";
import { API_BASE, get, ijToken } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { hasOpenModal } from "@/components/Modal";
import {
  NaturalVoicePlayer,
  SpeakError,
  type AudioCtxLike,
  type Handed,
} from "@/lib/naturalVoice";

/* -------------------------------------------------------------------------- */
/*  Voice output (Web Speech Synthesis) — hear Iron Jarvis reply               */
/* -------------------------------------------------------------------------- */

/** localStorage key that remembers the user's voice-output preference.
 *  v1.433.0: also this device's "Read replies aloud" row
 *  (`device.read_aloud`, lib/deviceSettings): a change made there — from
 *  chat or the Settings row — turns voice on or off here, live, and a press
 *  on the toggle saves the row. */
const PREF_KEY = READ_ALOUD_STORAGE_KEY;

/**
 * Iron Jarvis's spoken persona — a warm, plain-spoken teammate (mirrors the
 * `_VOICE` system persona). A slightly-under-1 rate reads naturally; we prefer a
 * natural en-US/en-GB voice when the platform exposes one.
 */
const VOICE_PERSONA = {
  rate: 0.98,
  pitch: 1.0,
  volume: 1.0,
  langPrefix: "en",
  /** Substrings we prefer in a voice name, best first. */
  preferred: ["natural", "google", "samantha", "aria", "jenny", "daniel"],
} as const;

/* -------------------------------------------------------------------------- */
/*  Pure helpers (no DOM) — safe to unit-test in isolation                     */
/* -------------------------------------------------------------------------- */

/**
 * Split prose into speakable sentences. Breaks on sentence-ending punctuation
 * (`. ! ? …` and newlines), keeps the punctuation, trims whitespace, and drops
 * empties. A buffer with no terminator yields a single trimmed chunk. Pure and
 * deterministic — this is the unit-testable core of the streaming speech queue.
 */
export function splitSentences(text: string): string[] {
  if (!text) return [];
  const matches = text.match(/[^.!?…\n]+(?:[.!?…]+|\n+|$)/g);
  if (!matches) return [];
  return matches.map((s) => s.trim()).filter((s) => s.length > 0);
}

/**
 * Given a streaming `buffer` and how many chars were already spoken, return the
 * newly *complete* sentences plus the count of chars consumed. A trailing,
 * not-yet-terminated fragment is left unconsumed until `flush` is true (e.g. on
 * stream end), so partial words are never spoken mid-stream. Pure.
 */
export function takeCompleteSentences(
  buffer: string,
  alreadyConsumed: number,
  flush = false,
): { sentences: string[]; consumed: number } {
  const remainder = buffer.slice(alreadyConsumed);
  if (!remainder.trim()) return { sentences: [], consumed: alreadyConsumed };

  // The terminated prefix is everything up to the last sentence terminator.
  const lastTerm = Math.max(
    remainder.lastIndexOf("."),
    remainder.lastIndexOf("!"),
    remainder.lastIndexOf("?"),
    remainder.lastIndexOf("…"),
    remainder.lastIndexOf("\n"),
  );
  const ready = flush || lastTerm < 0 ? remainder : remainder.slice(0, lastTerm + 1);
  if (!ready.trim()) return { sentences: [], consumed: alreadyConsumed };

  return {
    sentences: splitSentences(ready),
    consumed: alreadyConsumed + ready.length,
  };
}

/**
 * A reply as words to READ ALOUD (v1.323.0): markdown stripped LINE BY LINE
 * (`plainText` collapses all whitespace, which would run a list's items and
 * a heading into one breathless sentence), blank lines dropped, one line per
 * spoken line — `splitSentences` breaks on the newlines. Pure.
 */
export function speakableText(md: string): string {
  return (md || "")
    .split(/\r?\n/)
    .map((line) => plainText(line))
    .filter((line) => line.length > 0)
    .join("\n");
}

/* -------------------------------------------------------------------------- */
/*  The natural voice (next leaps 37-a)                                        */
/* -------------------------------------------------------------------------- */

/** `GET /voice/speak/status`, as much as the page reads of it. */
export interface NaturalVoiceStatus {
  available?: boolean;
  engine?: "this_pc" | "system" | "openai";
  why?: string;
  words?: string;
  /** 37-d: what reads when OpenAI's voice does not (a Local only chat, a
   *  failure): the natural voice once downloaded, else this computer's own. */
  fallback?: "this_pc" | "system";
  /** 37-d: the line a Local only chat's reading shows with OpenAI's voice
   *  chosen (the daemon's `voice_speak.KEPT_HERE`). */
  kept_here?: string;
}

/** Which voice reads: the natural voice on this PC, this computer's own, or
 *  (37-d, only when chosen with a key on Connections) OpenAI's. */
export type ReadingEngine = "this_pc" | "system" | "openai";

/** 37-d: what the page that reads aloud tells the daemon about its chat or
 *  run, so OpenAI's voice is never used for Local only work. */
export interface TTSContext {
  /** The saved chat's id (the daemon reads its switch too, fail closed). */
  threadId?: string | null;
  /** The chat's Local only switch, as the page holds it. */
  localOnly?: boolean;
  /** A run's id (a run's page): a Local only run is read on this PC. */
  sessionId?: string | null;
}

/** Settings' presses (the download, Remove, the two rows) send this so every
 *  open page asks the daemon which voice reads again. */
export const NATURAL_VOICE_CHANGED = "ij:natural-voice-changed";
/** A status older than this is asked again when a reply starts reading. */
export const STATUS_STALE_MS = 15_000;

/** The words the daemon puts on a sentence its voice could not read (the
 *  start of `voice_speak.FELL_BACK`): only these are shown as the one line. */
export const COULD_NOT_START = "The natural voice could not start";
/** 37-d: the start of the daemon's words when OpenAI's voice could not read a
 *  sentence (`voice_speak.CLOUD_COULD_NOT`): shown as the one line too. */
export const CLOUD_COULD_NOT = "OpenAI's voice could not read it";
/** 37-d: the line when an older daemon gave no `kept_here`. */
export const KEPT_HERE_PLAIN =
  "This chat is local only, so nothing was sent to OpenAI to be read aloud; this computer's own voice read it.";

/** One sentence from `POST /voice/speak`, asking for `engine` by name and
 *  carrying the chat's or run's Local only facts (37-d). */
function wavFetcher(engine: "this_pc" | "openai", context: () => TTSContext) {
  return async (text: string, signal: AbortSignal, reply: string): Promise<ArrayBuffer> => {
    const tok = ijToken();
    const ctx = context();
    const res = await fetch(`${API_BASE}/voice/speak`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
      body: JSON.stringify({
        text,
        reply,
        engine,
        thread_id: ctx.threadId || "",
        local_only: ctx.localOnly === true,
        session_id: ctx.sessionId || "",
      }),
      signal,
    });
    if (!res.ok) {
      let words = "";
      let code = "";
      try {
        const body = (await res.json()) as { detail?: unknown; code?: unknown };
        words = typeof body?.detail === "string" ? body.detail : "";
        code = typeof body?.code === "string" ? body.code : "";
      } catch {
        /* no words */
      }
      throw new SpeakError(res.status, words, code);
    }
    return res.arrayBuffer();
  };
}

function postStop(reply: string): void {
  const tok = ijToken();
  void fetch(`${API_BASE}/voice/speak/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
    body: JSON.stringify({ reply }),
  }).catch(() => undefined);
}

let sharedCtx: AudioCtxLike | null = null;
function audioContext(): AudioCtxLike | null {
  if (sharedCtx) return sharedCtx;
  if (typeof window === "undefined") return null;
  const Ctor =
    (window as unknown as { AudioContext?: new () => AudioCtxLike }).AudioContext ??
    (window as unknown as { webkitAudioContext?: new () => AudioCtxLike }).webkitAudioContext;
  if (!Ctor) return null;
  try {
    sharedCtx = new Ctor();
  } catch {
    return null;
  }
  return sharedCtx;
}

/* -------------------------------------------------------------------------- */
/*  Hook                                                                        */
/* -------------------------------------------------------------------------- */

function synth(): SpeechSynthesis | null {
  if (typeof window === "undefined") return null;
  return window.speechSynthesis ?? null;
}

function pickVoice(voices: SpeechSynthesisVoice[]): SpeechSynthesisVoice | null {
  const en = voices.filter((v) => v.lang?.toLowerCase().startsWith(VOICE_PERSONA.langPrefix));
  const pool = en.length ? en : voices;
  for (const want of VOICE_PERSONA.preferred) {
    const hit = pool.find((v) => v.name.toLowerCase().includes(want));
    if (hit) return hit;
  }
  return pool.find((v) => v.default) ?? pool[0] ?? null;
}

export interface UseTTS {
  /** Whether replies can be read aloud here at all (the browser's speech or
   *  the natural voice on this PC). */
  supported: boolean;
  /** 37-a: which voice reads now: the natural voice on this PC, or this
   *  computer's own (the browser's speech). 37-d: or OpenAI's, when it is
   *  chosen; for a Local only chat or run, the voice that reads it instead. */
  engine: ReadingEngine;
  /** 37-a: one line when the natural voice could not read a reply and this
   *  computer's own voice read it instead (D-37.4); null otherwise. */
  note: string | null;
  /** Hide that line. */
  clearNote: () => void;
  /** Whether voice output is currently turned on (persisted preference). */
  enabled: boolean;
  /** Whether something is being spoken right now. */
  speaking: boolean;
  /** Turn voice on (call from a user gesture so browsers allow audio). */
  enable: () => void;
  /** Turn voice off and stop any in-flight speech. */
  disable: () => void;
  /** Toggle voice on/off (gesture-safe). */
  toggle: () => void;
  /**
   * Speak `text` (split into sentences). When `enabled` is false this is a
   * no-op. Passing the same text twice in a row is ignored, so it is safe to
   * call on every render with the latest assistant output.
   * 37-b: `force` reads it even while voice is off: the reply to a turn the
   * talk key sent is read aloud, that turn only (the press is the consent).
   */
  speak: (text: string, force?: boolean) => void;
  /**
   * Zero the per-turn "already consumed" counter used by {@link speakMore}.
   * Call once at the start of a streaming turn before feeding deltas.
   */
  resetStream: () => void;
  /**
   * Incremental sibling of {@link speak} for token streaming: given the FULL
   * text so far, enqueue only the newly-complete sentences (via
   * `takeCompleteSentences`) WITHOUT cancelling in-flight speech and WITHOUT the
   * whole-reply dedupe. Pass `flush = true` on stream end to speak a trailing
   * fragment. No-op while voice is off, unless `force` (37-b: the talk key's
   * turn, that turn only).
   */
  speakMore: (fullText: string, flush?: boolean, force?: boolean) => void;
  /** Stop and clear the queue immediately (and end any read-aloud). */
  cancel: () => void;
  /**
   * v1.323.0: read ONE reply aloud on an explicit press — REGARDLESS of
   * `enabled` (the press is the consent). Markdown is stripped to plain
   * words; anything already speaking is cancelled first. Pressing it again
   * with the same `key` while that reply is being read stops it (a toggle).
   */
  readAloud: (text: string, key: string) => void;
  /** v1.323.0: the key of the reply being read aloud, or null. */
  readingKey: string | null;
}

/**
 * SSR-safe wrapper around `window.speechSynthesis` that speaks assistant output
 * sentence-by-sentence in the Iron Jarvis voice persona, behind a user toggle
 * whose preference is remembered. Everything degrades to a no-op when the API is
 * missing or voice is off, so callers just call `speak()` with the latest text.
 */
export function useTTS(context?: TTSContext): UseTTS {
  const [browserSpeech, setBrowserSpeech] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [speaking, setSystemSpeaking] = useState(false);
  // 37-a: the natural voice. `engineRef` is the truth for a call (a speak
  // must not wait for a render); the state draws the page.
  const [engine, setEngine] = useState<ReadingEngine>("system");
  const engineRef = useRef<ReadingEngine>("system");
  const statusAtRef = useRef(0);
  const [naturalSpeaking, setNaturalSpeaking] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const playerRef = useRef<NaturalVoicePlayer | null>(null);
  // 37-d: OpenAI's voice, only when the daemon says it reads replies (chosen,
  // with a key on Connections). Its own player asks for it by name; what it
  // does not read (a Local only chat or run, a failure) goes to this PC's
  // voice: the natural voice once downloaded (`fallbackRef`), else this
  // computer's own.
  const cloudRef = useRef<NaturalVoicePlayer | null>(null);
  const [cloudSpeaking, setCloudSpeaking] = useState(false);
  const [fallback, setFallback] = useState<"this_pc" | "system">("system");
  const fallbackRef = useRef<"this_pc" | "system">("system");
  const keptHereRef = useRef(KEPT_HERE_PLAIN);
  // The chat or run this page reads for, as of the last render (a call made
  // from a stale closure still reads the newest).
  const contextRef = useRef<TTSContext>({});
  contextRef.current = context ?? {};
  // A reading that left OpenAI's voice (Local only, a failure, or another
  // voice was still reading) stays off it until the next reading starts.
  const cloudOffRef = useRef(false);
  // What the page is told reads now: a reading that left OpenAI's voice is
  // read by this PC's voice (`fallback`), and a reading any part of which was
  // handed to this computer's own voice is read by that voice ("system"),
  // whatever was chosen, until the next reading starts. Voice Chat's
  // talk-over follows `engine`: this computer's own voice plays outside the
  // page, where echo cancelling cannot hear it, so the mic must be held
  // (37-a's natural-voice fall back and 37-d's OpenAI fall back alike).
  const [cloudLeft, setCloudLeft] = useState(false);
  const [systemHolds, setSystemHolds] = useState(false);
  const leaveCloud = useCallback(() => {
    cloudOffRef.current = true;
    setCloudLeft(true);
  }, []);
  const backToCloud = useCallback(() => {
    cloudOffRef.current = false;
    setCloudLeft(false);
  }, []);
  // The Local only line is shown once per chat or run, not on every reply.
  const keptShownRef = useRef<string | null>(null);
  // Which chat or run the page shows. A new chat has no id yet, so every new
  // chat has the same key: one that starts shows the line again, and a chat
  // that has just been saved (its id came) keeps the line it showed.
  const whereNow = `${context?.threadId || ""}|${context?.sessionId || ""}`;
  const whereRef = useRef(whereNow);
  if (whereRef.current !== whereNow) {
    const justSaved = whereRef.current === "|" && keptShownRef.current === "|";
    keptShownRef.current = justSaved ? whereNow : null;
    whereRef.current = whereNow;
  }
  // v1.323.0: the reply being read aloud. The ref is the truth for the
  // toggle (a press must not wait for a render); the token retires the
  // callbacks of a read that was cancelled or replaced, so its late
  // onend/onerror can never clear a NEWER read's key.
  const [readingKey, setReadingKey] = useState<string | null>(null);
  const readingKeyRef = useRef<string | null>(null);
  const readTokenRef = useRef(0);

  const voiceRef = useRef<SpeechSynthesisVoice | null>(null);
  const lastSpokenRef = useRef<string>(""); // dedupe identical re-speak calls
  const enabledRef = useRef(false);
  // Chars of the current streaming turn already enqueued by speakMore(). Zeroed
  // by resetStream() at the start of each turn so incremental speech never
  // repeats a sentence.
  const streamConsumedRef = useRef(0);
  // 37-a: a reply stopped while it is still streaming (Esc, talking over it)
  // stays stopped: its later sentences are counted, never read, until the
  // next turn's resetStream(). Before, the counter went back to 0 and the
  // next delta read the reply again from its start.
  const hushedRef = useRef(false);
  // 37-a: a reading the natural voice handed back (it could not read a
  // sentence) stays with this computer's own voice until the next reading
  // starts (speak, resetStream, readAloud). Before, the next streamed
  // sentence went back to the natural voice and played OVER this computer's
  // voice, still reading the sentences handed back: two voices at once.
  // enqueueUtterance also sets it when the natural voice is chosen while
  // this computer's own voice is still reading (see there).
  const fellBackRef = useRef(false);

  const statusSeqRef = useRef(0);
  const mountedRef = useRef(true);

  // 37-a: ask the daemon which voice reads (on mount, when Settings says it
  // changed, when the window comes back, and before a reply when the answer
  // is old). Never throws: no answer = this computer's own voice.
  const refreshStatus = useCallback(async () => {
    const seq = ++statusSeqRef.current;
    statusAtRef.current = Date.now();
    let next: ReadingEngine = "system";
    let back: "this_pc" | "system" = "system";
    try {
      const st = await get<NaturalVoiceStatus>("/voice/speak/status");
      if (seq !== statusSeqRef.current || !mountedRef.current) return;
      if (st && st.available === true && (st.engine === "this_pc" || st.engine === "openai")) next = st.engine;
      if (st?.fallback === "this_pc") back = "this_pc";
      if (st && typeof st.kept_here === "string" && st.kept_here) keptHereRef.current = st.kept_here;
    } catch {
      if (seq !== statusSeqRef.current || !mountedRef.current) return;
      /* an older daemon, or none: this computer's own voice */
    }
    if (seq !== statusSeqRef.current || !mountedRef.current) return;
    // A voice no longer chosen stops now (the natural voice also reads for
    // OpenAI's what it does not read, while it is downloaded).
    if (next !== "openai") cloudRef.current?.cancel();
    if (next === "system" || (next === "openai" && back !== "this_pc")) playerRef.current?.cancel();
    engineRef.current = next;
    fallbackRef.current = back;
    setEngine(next);
    setFallback(back);
  }, []);

  const player = useCallback((): NaturalVoicePlayer => {
    if (!playerRef.current) {
      playerRef.current = new NaturalVoicePlayer(
        { fetchWav: wavFetcher("this_pc", () => contextRef.current), stop: postStop, audio: audioContext },
        {
          onSpeaking: (on) => setNaturalSpeaking(on),
          onFailed: (items, words) => fallBackRef.current(items, words),
        },
      );
    }
    return playerRef.current;
  }, []);
  // Set below, once the system voice's queue exists.
  const fallBackRef = useRef<(items: Handed[], words: string) => void>(() => undefined);

  const cloud = useCallback((): NaturalVoicePlayer => {
    if (!cloudRef.current) {
      cloudRef.current = new NaturalVoicePlayer(
        { fetchWav: wavFetcher("openai", () => contextRef.current), stop: postStop, audio: audioContext },
        {
          onSpeaking: (on) => setCloudSpeaking(on),
          onFailed: (items, words, status) => cloudBackRef.current(items, words, status),
        },
      );
    }
    return cloudRef.current;
  }, []);
  // Set below, once the other voices' queue exists.
  const cloudBackRef = useRef<(items: Handed[], words: string, status: number) => void>(() => undefined);

  const daemonEpoch = useDaemonEpoch();
  const seenEpochRef = useRef(daemonEpoch);
  useEffect(() => {
    if (daemonEpoch === seenEpochRef.current) return;
    seenEpochRef.current = daemonEpoch;
    void refreshStatus();
  }, [daemonEpoch, refreshStatus]);

  useEffect(() => {
    mountedRef.current = true;
    void refreshStatus();
    const again = () => void refreshStatus();
    const onFocus = () => {
      if (Date.now() - statusAtRef.current > STATUS_STALE_MS) void refreshStatus();
    };
    window.addEventListener(NATURAL_VOICE_CHANGED, again);
    window.addEventListener("focus", onFocus);
    return () => {
      mountedRef.current = false;
      statusSeqRef.current += 1;
      window.removeEventListener(NATURAL_VOICE_CHANGED, again);
      window.removeEventListener("focus", onFocus);
      playerRef.current?.cancel();
      cloudRef.current?.cancel();
    };
  }, [refreshStatus]);

  // Detect support + restore the saved preference (guarded for SSR).
  useEffect(() => {
    const s = synth();
    if (!s) {
      setBrowserSpeech(false);
      // The preference is still read: the natural voice may read replies.
      try {
        if (window.localStorage.getItem(PREF_KEY) === "1") {
          setEnabled(true);
          enabledRef.current = true;
        }
      } catch {
        /* default off */
      }
      return;
    }
    setBrowserSpeech(true);

    const loadVoices = () => {
      voiceRef.current = pickVoice(s.getVoices());
    };
    loadVoices();
    s.addEventListener?.("voiceschanged", loadVoices);

    try {
      if (window.localStorage.getItem(PREF_KEY) === "1") {
        setEnabled(true);
        enabledRef.current = true;
      }
    } catch {
      /* private mode / blocked storage — default off */
    }

    return () => {
      s.removeEventListener?.("voiceschanged", loadVoices);
      try {
        s.cancel();
      } catch {
        /* ignore */
      }
    };
  }, []);

  const cancel = useCallback(() => {
    // 37-a: the natural voice stops at once too (the sound, the fetches still
    // out, and what the daemon holds). 37-d: and OpenAI's.
    playerRef.current?.cancel();
    cloudRef.current?.cancel();
    const s = synth();
    if (s) {
      try {
        s.cancel();
      } catch {
        /* ignore */
      }
    }
    setSystemSpeaking(false);
    setSystemHolds(false);
    lastSpokenRef.current = "";
    hushedRef.current = true;
    readTokenRef.current += 1;
    readingKeyRef.current = null;
    setReadingKey(null);
  }, []);

  // 37-a: Esc stops a reply being read aloud on EVERY page that reads one
  // (the chat page, a run's page, any other that calls this hook): the hook
  // that reads owns the key, so no page can read aloud without it. Only
  // while something is being read; a menu that keeps its own Escape
  // (`stopPropagation`) closes first.
  const speakingNow = speaking || naturalSpeaking || cloudSpeaking;
  useEffect(() => {
    if (!speakingNow) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.isComposing && !e.defaultPrevented && !hasOpenModal()) cancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [speakingNow, cancel]);

  const persist = useCallback((on: boolean) => {
    try {
      window.localStorage.setItem(PREF_KEY, on ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, []);

  const enable = useCallback(() => {
    if (!synth() && engineRef.current === "system") return;
    enabledRef.current = true;
    setEnabled(true);
    persist(true);
    // v1.433.0: the press is this device's "Read replies aloud" too.
    void writeDeviceSetting(DEVICE_READ_ALOUD_KEY, true);
  }, [persist]);

  const disable = useCallback(() => {
    enabledRef.current = false;
    setEnabled(false);
    persist(false);
    cancel();
    void writeDeviceSetting(DEVICE_READ_ALOUD_KEY, false);
  }, [persist, cancel]);

  // v1.433.0: "Read replies aloud" changed for this device (from chat, the
  // Settings row or another window): follow it. lib/deviceSettings has
  // already saved it in PREF_KEY; this only updates the hook. Turning it off
  // stops anything speaking, as the toggle does.
  useEffect(
    () =>
      onDeviceSetting(DEVICE_READ_ALOUD_KEY, (on) => {
        if (on && !synth() && engineRef.current === "system") return;
        enabledRef.current = on;
        setEnabled(on);
        if (!on) cancel();
      }),
    [cancel],
  );

  const toggle = useCallback(() => {
    if (enabledRef.current) disable();
    else enable();
  }, [enable, disable]);

  // The per-utterance body shared by speak() (whole reply) and speakMore()
  // (streaming). `speaking` tracks the queue: true on any utterance start, false
  // once the queue drains (`pending` is false when this is the last one).
  const enqueueSystem = useCallback((sentence: string, onDone?: () => void) => {
    const s = synth();
    if (!s) {
      onDone?.();
      return;
    }
    // This reading is now (partly) this computer's own voice's: the page is
    // told so before it starts, so Voice Chat holds the mic.
    setSystemHolds(true);
    const u = new SpeechSynthesisUtterance(sentence);
    if (voiceRef.current) u.voice = voiceRef.current;
    u.rate = VOICE_PERSONA.rate;
    u.pitch = VOICE_PERSONA.pitch;
    u.volume = VOICE_PERSONA.volume;
    u.onstart = () => setSystemSpeaking(true);
    u.onend = () => {
      setSystemSpeaking(s.pending);
      onDone?.();
    };
    u.onerror = () => {
      setSystemSpeaking(s.pending);
      onDone?.();
    };
    try {
      s.speak(u);
    } catch {
      /* a single utterance failing must not break the queue */
    }
  }, []);

  // 37-a: the natural voice could not read: this computer's own voice reads
  // the rest of the reply, and the one line says why (D-37.4). A refusal that
  // is not about the voice starting (the setting changed meanwhile) reads on
  // the same way with no line, and the page asks again which voice reads.
  fallBackRef.current = (items: Handed[], words: string) => {
    fellBackRef.current = true;
    if (words.startsWith(COULD_NOT_START)) setNote(words);
    void refreshStatus();
    items.forEach((it) => enqueueSystem(it.text, it.onDone));
  };

  // 37-d: OpenAI's voice did not read: this PC's voice reads the rest of the
  // reading (the natural voice once downloaded, else this computer's own),
  // and the one line says why when it is a failure or a Local only refusal.
  // It is never sent anywhere else.
  cloudBackRef.current = (items: Handed[], words: string, status: number) => {
    leaveCloud();
    if (words.startsWith(CLOUD_COULD_NOT)) setNote(words);
    else if (status === 409 && words) showKept(words);
    void refreshStatus();
    items.forEach((it) => enqueueUtterance(it.text, it.onDone));
  };

  // H-37 (37-d): the chat turned Local only while OpenAI's voice reads it.
  // The sentences already asked for wait in the daemon's queue, and the
  // page's save of the switch may reach the daemon after them: Stop that
  // reading now (the daemon drops what it holds of it), and this PC's voice
  // reads what was not finished, with the line that says why.
  const localNow = context?.localOnly === true;
  const localBeforeRef = useRef(localNow);
  useEffect(() => {
    const was = localBeforeRef.current;
    localBeforeRef.current = localNow;
    if (!localNow || was) return;
    if (cloudRef.current?.busy) cloudRef.current.handOver(keptHereRef.current, 409);
  }, [localNow]);

  /** The Local only line, once per chat or run. */
  function showKept(words: string) {
    const ctx = contextRef.current;
    const where = `${ctx.threadId || ""}|${ctx.sessionId || ""}`;
    if (keptShownRef.current === where) return;
    keptShownRef.current = where;
    setNote(words);
  }

  // One sentence, by whichever voice reads now. Never two voices at once,
  // whatever made the page choose the natural voice meanwhile (a fall back,
  // or the voice found ready after this computer's own voice began a reply:
  // "read replies in the natural voice" said in chat, a status that failed
  // once, a download finished in another window): while this computer's own
  // voice is still reading, the reading stays with it, as a fall back does.
  // `replaced` is a reading that has just cancelled that voice (speak,
  // readAloud): it starts with the natural voice.
  const enqueueUtterance = useCallback(
    (sentence: string, onDone?: () => void, replaced = false) => {
      // 37-d: OpenAI's voice, while this reading has not left it. A Local
      // only chat or run is never sent to it: this PC's voice reads it and
      // the line says why (the daemon refuses it too, should the page not
      // know). A reading another voice has begun stays with that voice.
      if (engineRef.current === "openai" && !cloudOffRef.current && !fellBackRef.current) {
        if (contextRef.current.localOnly === true) {
          leaveCloud();
          showKept(keptHereRef.current);
        } else {
          const s = synth();
          if (replaced || !(s?.speaking || s?.pending || playerRef.current?.busy)) {
            cloud().enqueue(sentence, onDone);
            return;
          }
          leaveCloud();
        }
      }
      const natural =
        engineRef.current === "this_pc" || (engineRef.current === "openai" && fallbackRef.current === "this_pc");
      if (natural && !fellBackRef.current) {
        const s = synth();
        if (replaced || !(s?.speaking || s?.pending)) {
          player().enqueue(sentence, onDone);
          return;
        }
        fellBackRef.current = true;
      }
      enqueueSystem(sentence, onDone);
    },
    // showKept reads only refs and a state setter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [enqueueSystem, player, cloud, leaveCloud],
  );

  /** A new reply starts reading: an old answer about the voice is asked again. */
  const freshen = useCallback(() => {
    if (Date.now() - statusAtRef.current > STATUS_STALE_MS) void refreshStatus();
  }, [refreshStatus]);

  const speak = useCallback(
    (text: string, force = false) => {
      const s = synth();
      if ((!s && engineRef.current === "system") || (!enabledRef.current && !force)) return;
      // Idea 30-a: a figure's link is never read out (its words are).
      const clean = withoutPlaceLinks(text || "").trim();
      if (!clean || clean === lastSpokenRef.current) return;
      lastSpokenRef.current = clean;

      try {
        s?.cancel(); // replace any in-flight speech with the newest output
      } catch {
        /* ignore */
      }
      playerRef.current?.cancel();
      cloudRef.current?.cancel();
      fellBackRef.current = false;
      backToCloud();
      setSystemHolds(false);
      freshen();
      // v1.323.0: that cancel ended any read-aloud too — its key goes with it.
      if (readingKeyRef.current !== null) {
        readTokenRef.current += 1;
        readingKeyRef.current = null;
        setReadingKey(null);
      }

      const sentences = splitSentences(clean);
      if (!sentences.length) return;
      sentences.forEach((sentence) => enqueueUtterance(sentence, undefined, true));
    },
    [enqueueUtterance, freshen, backToCloud],
  );

  const resetStream = useCallback(() => {
    streamConsumedRef.current = 0;
    hushedRef.current = false;
    // A new turn goes back to the natural voice only once this computer's
    // voice has finished what it was handed (resetStream cancels nothing):
    // never two voices at once.
    const s = synth();
    if (!(s?.speaking || s?.pending)) {
      fellBackRef.current = false;
      setSystemHolds(false);
    }
    // 37-d: back to OpenAI's voice only once no other voice still reads.
    if (!(s?.speaking || s?.pending || playerRef.current?.busy)) backToCloud();
    freshen();
  }, [freshen, backToCloud]);

  const speakMore = useCallback(
    (fullText: string, flush = false, force = false) => {
      const s = synth();
      if ((!s && engineRef.current === "system") || (!enabledRef.current && !force)) return;
      // Idea 30-a: the stream carries the model's plain words and the end of
      // the turn its words with the figures linked. The counter counts the
      // words, so both are fed without the links: the last flush starts where
      // the stream stopped and reads no link out.
      const { sentences, consumed } = takeCompleteSentences(
        withoutPlaceLinks(fullText || ""),
        streamConsumedRef.current,
        flush,
      );
      streamConsumedRef.current = consumed;
      if (!sentences.length || hushedRef.current) return;
      // No s.cancel() (never interrupt in-flight speech) and no whole-reply
      // dedupe — the consumed counter alone guards against re-speaking.
      sentences.forEach((sentence) => enqueueUtterance(sentence));
    },
    [enqueueUtterance],
  );

  const readAloud = useCallback(
    (text: string, key: string) => {
      const s = synth();
      if (!s && engineRef.current === "system") return;
      // The same reply pressed again while it is being read: stop (toggle).
      if (readingKeyRef.current !== null && readingKeyRef.current === key) {
        cancel();
        return;
      }
      const sentences = splitSentences(speakableText(text));
      if (!sentences.length) return;
      try {
        s?.cancel(); // an explicit press replaces whatever is speaking
      } catch {
        /* ignore */
      }
      playerRef.current?.cancel();
      cloudRef.current?.cancel();
      fellBackRef.current = false;
      backToCloud();
      setSystemHolds(false);
      freshen();
      // A later auto-speak of the same reply is not a duplicate of this.
      lastSpokenRef.current = "";
      const token = ++readTokenRef.current;
      readingKeyRef.current = key;
      setReadingKey(key);
      const last = sentences.length - 1;
      sentences.forEach((sentence, i) =>
        enqueueUtterance(
          sentence,
          i === last
            ? () => {
                if (readTokenRef.current !== token) return; // retired read
                readingKeyRef.current = null;
                setReadingKey(null);
              }
            : undefined,
          true,
        ),
      );
    },
    [cancel, enqueueUtterance, freshen, backToCloud],
  );

  const clearNote = useCallback(() => setNote(null), []);

  // 37-d: the voice that really reads this reading (Voice Chat's talk-over
  // follows it): this computer's own once any of it was handed to that voice;
  // this PC's (`fallback`) for a Local only chat or run, or once the reading
  // left OpenAI's voice; else the chosen one.
  const shownEngine: ReadingEngine = systemHolds
    ? "system"
    : engine === "openai" && (context?.localOnly === true || cloudLeft)
      ? fallback
      : engine;
  return {
    supported: browserSpeech || engine !== "system",
    engine: shownEngine,
    note,
    clearNote,
    enabled,
    speaking: speakingNow,
    enable,
    disable,
    toggle,
    speak,
    resetStream,
    speakMore,
    cancel,
    readAloud,
    readingKey,
  };
}
