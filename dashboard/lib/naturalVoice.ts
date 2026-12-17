/**
 * The natural voice on this PC (next leaps 37-a, build-out plan R4.8, idea
 * 37): the page's side.
 *
 * `NaturalVoicePlayer` reads finished sentences in order through ONE
 * AudioContext. Each sentence is fetched from `POST /voice/speak` (the
 * daemon's voice worker answers a WAV file), at most `PREFETCH` ahead of the
 * one playing, so the daemon never holds more than its four. `cancel()` stops
 * the sound now, aborts every fetch still out and tells the daemon to drop
 * what it holds (`POST /voice/speak/stop`): Esc, the stop button and talking
 * over it in Voice Chat all end here.
 *
 * When a sentence cannot be read (the voice could not start), the player
 * hands that sentence and every one after it back (`onFailed`), with the
 * daemon's words: the hook reads them with this computer's own voice and
 * shows the one line (D-37.4). A cloud voice is never used for that.
 *
 * 37-d: the same player reads OpenAI's voice when it is chosen (the hook
 * makes a second one whose fetch asks for it by name). A 409 with the code
 * `local_only` (a Local only chat: nothing was sent) is handed back like a
 * failure, never taken for a stop; the hook then reads with this PC's voice.
 *
 * Pure of React and of the page: the fetch, the stop and the AudioContext are
 * passed in, so the tests drive it with stand-ins.
 */

/** How many sentences are fetched ahead of the one playing. */
export const PREFETCH = 2;
/** The longest sentence the daemon reads (`voice_speak.MAX_CHARS`). */
export const MAX_SENTENCE = 400;
/** The longest piece the page asks for at once. The daemon gives each
 *  request 10 seconds (`voice_speak.SENTENCE_S`); the release probe measured
 *  the real model at about 9 characters a second on a CI runner's 2 threads
 *  (76 characters in 8.3 s), so a 400-character sentence would miss it and
 *  fall back. A longer sentence is read in pieces of at most this many. */
export const PIECE_CHARS = 80;
/** Talking over the voice in Voice Chat: this many heard words stop it. */
export const BARGE_IN_WORDS = 2;

/** A live dictation guess of two or more words while the voice reads. */
export function isBargeIn(partial: string): boolean {
  return (partial || "").trim().split(/\s+/).filter(Boolean).length >= BARGE_IN_WORDS;
}

/** A sentence longer than `max`, cut so every piece is at most `max`
 *  characters (never dropped): at a ";", "," or ":" in the second half of
 *  the piece when there is one (a natural pause), else at the last space.
 *  Pure. */
export function capSentence(sentence: string, max = MAX_SENTENCE): string[] {
  const out: string[] = [];
  let rest = (sentence || "").trim();
  while (rest.length > max) {
    let cut = -1;
    for (const ch of [";", ",", ":"]) {
      cut = Math.max(cut, rest.lastIndexOf(ch, max - 1));
    }
    if (cut < Math.floor(max / 2)) cut = rest.lastIndexOf(" ", max - 1);
    if (cut <= 0) cut = max - 1;
    out.push(rest.slice(0, cut + 1).trim());
    rest = rest.slice(cut + 1).trim();
  }
  if (rest) out.push(rest);
  return out.filter(Boolean);
}

/** Whether a piece has anything to say: a letter or a digit. A markdown
 *  table's rule (`|---|---|`), a code fence, `---` or a lone emoji has not,
 *  and is never sent to the voice (it is passed over in its turn). Pure. */
export function hasWords(text: string): boolean {
  return /[\p{L}\p{N}]/u.test(text || "");
}

/** Whether most of a piece's letters are in another script than the Latin
 *  one the natural voice reads (Japanese, Greek, Arabic...): that piece and
 *  the rest of the reading go to this computer's own voice, in their turn,
 *  instead of coming back silent. Pure. */
export function otherScript(text: string): boolean {
  const letters = (text || "").match(/\p{L}/gu) ?? [];
  if (!letters.length) return false;
  const latin = letters.filter((c) => /\p{Script=Latin}/u.test(c)).length;
  return latin * 2 < letters.length;
}

/** A refusal from `POST /voice/speak`, with the daemon's words. `code` is
 *  the daemon's own (37-d: `"local_only"` when OpenAI's voice was refused for
 *  a Local only chat: a 409 that is NOT a stop). */
export class SpeakError extends Error {
  status: number;
  code: string;
  constructor(status: number, words: string, code = "") {
    super(words);
    this.status = status;
    this.code = code;
  }
}

export interface SourceLike {
  buffer: unknown;
  onended: (() => void) | null;
  connect: (dest: unknown) => void;
  start: () => void;
  stop: () => void;
}

export interface AudioCtxLike {
  state?: string;
  resume?: () => Promise<void>;
  destination: unknown;
  decodeAudioData: (data: ArrayBuffer) => Promise<unknown>;
  createBufferSource: () => SourceLike;
}

export interface NaturalVoiceDeps {
  /** POST one sentence of reading `reply`; resolves the WAV bytes or throws
   *  `SpeakError`. */
  fetchWav: (text: string, signal: AbortSignal, reply: string) => Promise<ArrayBuffer>;
  /** POST /voice/speak/stop for `reply` (fire and forget): the daemon drops
   *  that reading's sentences only, so a NEW reading sent at the same moment
   *  is never stopped by it. */
  stop: (reply: string) => void;
  /** The one AudioContext (made on first use). */
  audio: () => AudioCtxLike | null;
}

export interface Handed {
  text: string;
  onDone?: () => void;
}

export interface NaturalVoiceEvents {
  onSpeaking: (on: boolean) => void;
  /** The voice could not read `items[0]`; read these another way. */
  onFailed: (items: Handed[], words: string, status: number) => void;
}

interface Item extends Handed {
  /** Nothing to say: passed over in its turn, never fetched. */
  silent: boolean;
  /** Another script: it and the rest go to this computer's own voice. */
  elsewhere: boolean;
  ctrl: AbortController;
  wav: Promise<ArrayBuffer> | null;
  reply: string;
}

let readings = 0;
function readingId(): string {
  readings += 1;
  return `r${Date.now().toString(36)}-${readings}-${Math.random().toString(36).slice(2, 8)}`;
}

export class NaturalVoicePlayer {
  private queue: Item[] = [];
  private playing: SourceLike | null = null;
  /** The sentence `playing` says (handed over from its start, `handOver`). */
  private playingItem: Item | null = null;
  private gen = 0;
  private pumping = false;
  private speaking = false;
  /** This reading's id: every sentence carries it; Stop names it. */
  private reply = readingId();

  constructor(
    private deps: NaturalVoiceDeps,
    private events: NaturalVoiceEvents,
  ) {}

  /** Anything playing or waiting. */
  get busy(): boolean {
    return this.playing !== null || this.queue.length > 0;
  }

  /** Read `text` after everything already queued (cut in pieces of at
   *  most `PIECE_CHARS`, so each is made within the daemon's 10 seconds;
   *  `onDone` runs after its last piece). */
  enqueue(text: string, onDone?: () => void): void {
    const pieces = capSentence(text, PIECE_CHARS);
    if (!pieces.length) pieces.push("");
    pieces.forEach((piece, i) =>
      this.queue.push({
        text: piece,
        onDone: i === pieces.length - 1 ? onDone : undefined,
        silent: !hasWords(piece),
        elsewhere: hasWords(piece) && otherScript(piece),
        ctrl: new AbortController(),
        wav: null,
        reply: this.reply,
      }),
    );
    this.prefetch();
    void this.pump();
  }

  /** H-37 (37-d): stop this voice NOW and hand what it has not finished
   *  (the sentence it is saying, from its start, and every one after it) to
   *  the other voice through `onFailed`, with `words` and `status`; the
   *  daemon is told to drop what it holds of this reading (Stop). Used when
   *  the chat turns Local only while OpenAI's voice reads it. Nothing in
   *  hand: nothing happens. */
  handOver(words = "", status = 0): void {
    if (!this.busy) return;
    const src = this.playing;
    const head = this.playingItem;
    this.playing = null;
    this.playingItem = null;
    if (src) {
      src.onended = null;
      try {
        src.stop();
      } catch {
        /* already ended */
      }
    }
    if (head) this.queue.unshift(head);
    this.handBack(words, status);
  }

  /** Stop now: the sound, every fetch still out, and what the daemon holds. */
  cancel(): void {
    const hadWork = this.busy;
    const stopped = this.reply;
    this.reply = readingId();
    this.gen += 1;
    for (const item of this.queue) item.ctrl.abort();
    this.queue = [];
    const src = this.playing;
    this.playing = null;
    this.playingItem = null;
    if (src) {
      src.onended = null;
      try {
        src.stop();
      } catch {
        /* already ended */
      }
    }
    this.pumping = false;
    if (hadWork) {
      try {
        this.deps.stop(stopped);
      } catch {
        /* the daemon drops them anyway when they come back stopped */
      }
    }
    this.setSpeaking(false);
  }

  private setSpeaking(on: boolean): void {
    if (this.speaking === on) return;
    this.speaking = on;
    this.events.onSpeaking(on);
  }

  private prefetch(): void {
    // The one playing has left the queue: fetch the next PREFETCH + 1.
    const ahead = this.playing ? PREFETCH : PREFETCH + 1;
    for (const item of this.queue.slice(0, ahead)) {
      if (!item.wav && !item.silent && !item.elsewhere) {
        item.wav = this.deps.fetchWav(item.text, item.ctrl.signal, item.reply);
        item.wav.catch(() => undefined); // handled where it is awaited
      }
    }
  }

  private async pump(): Promise<void> {
    if (this.pumping || this.playing) return;
    // A piece with nothing to say is passed over in its turn (its onDone
    // still runs then, after everything before it was heard).
    const gen0 = this.gen;
    while (this.queue[0]?.silent) {
      this.queue.shift()!.onDone?.();
      if (gen0 !== this.gen) return; // that onDone stopped the reading
    }
    const head = this.queue[0];
    if (!head) {
      this.setSpeaking(false);
      return;
    }
    if (head.elsewhere) {
      // Words in a script this voice cannot read: this computer's own voice
      // reads them and the rest, with no line (nothing went wrong).
      this.handBack("", 0);
      return;
    }
    this.pumping = true;
    const gen = this.gen;
    this.setSpeaking(true);
    this.prefetch();
    let decoded: unknown;
    try {
      const bytes = await head.wav!;
      if (gen !== this.gen) return;
      const ctx = this.deps.audio();
      if (!ctx) throw new SpeakError(0, "this browser cannot play sound");
      if (ctx.state === "suspended" && ctx.resume) {
        try {
          await ctx.resume();
        } catch {
          /* it plays when the page is allowed to */
        }
      }
      decoded = await ctx.decodeAudioData(bytes.slice(0));
      if (gen !== this.gen) return;
      const src = ctx.createBufferSource();
      src.buffer = decoded;
      src.connect(ctx.destination);
      this.queue.shift();
      this.playing = src;
      this.playingItem = head;
      this.pumping = false;
      src.onended = () => {
        if (gen !== this.gen || this.playing !== src) return;
        this.playing = null;
        this.playingItem = null;
        head.onDone?.();
        this.prefetch();
        void this.pump();
      };
      src.start();
      this.prefetch();
    } catch (err) {
      if (gen !== this.gen) return;
      this.pumping = false;
      const status = err instanceof SpeakError ? err.status : 0;
      const kept = err instanceof SpeakError && err.code === "local_only";
      if ((status === 409 && !kept) || (err as { name?: string })?.name === "AbortError") {
        // Stopped by the daemon (another window's Stop): nothing is read.
        this.cancel();
        return;
      }
      const words = err instanceof Error && err.message ? err.message : "the voice did not answer";
      this.handBack(words, status);
    }
  }

  /** Hand the head and every piece after it to the other voice. */
  private handBack(words: string, status: number): void {
    this.pumping = false;
    const handed: Handed[] = this.queue.map(({ text, onDone }) => ({ text, onDone }));
    // 37-d: sentences already asked for are dropped by the daemon too, so
    // the voice that reads the rest never waits behind them (an OpenAI
    // sentence still out holds its turn for up to 20 seconds).
    const asked = this.queue.some((item) => item.wav !== null);
    const left = this.reply;
    for (const item of this.queue) item.ctrl.abort();
    this.queue = [];
    this.gen += 1;
    this.reply = readingId();
    if (asked) {
      try {
        this.deps.stop(left);
      } catch {
        /* the daemon drops them when they come back stopped */
      }
    }
    this.setSpeaking(false);
    this.events.onFailed(handed, words, status);
  }
}
