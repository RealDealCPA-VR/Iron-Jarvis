/**
 * Next leaps 37-a (build-out plan R4.8, idea 37): the natural voice on this
 * PC, the page's side.
 *
 *  - `NaturalVoicePlayer` reads sentences in order through one AudioContext,
 *    fetching at most PREFETCH ahead of the one playing; `cancel()` stops the
 *    sound, aborts every fetch still out and tells the daemon to drop THAT
 *    reading only (its id); a sentence the voice could not read hands it and
 *    every later one back with the daemon's words; a 409 (stopped elsewhere)
 *    is a stop, never a fallback;
 *  - `useTTS` reads with the natural voice when the daemon says it is ready,
 *    with this computer's own voice otherwise, falls back with the one line
 *    only for "could not start", and a reply stopped mid-stream stays stopped;
 *  - `useTTS` owns Esc: it stops a reply being read aloud on any page that
 *    reads one (a run's page too, with no `useTalkOver`), only while one is;
 *  - `useTalkOver`: in Voice Chat the mic stays open over the natural voice
 *    and two heard words stop it; over this computer's own voice the mic is
 *    held; what the mic heard over the voice is dropped;
 *  - Settings › Voice: the line's presses, one read a second only while a
 *    download runs, and the line is drawn in the Voice section.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return {
    ApiError,
    status: null as unknown,
    calls: [] as [string, string, unknown][],
    sources: [] as unknown[],
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    H.calls.push(["GET", p, undefined]);
    if (p === "/voice/speak/status" && H.status) return Promise.resolve(H.status);
    return Promise.reject(new H.ApiError(`unmocked ${p}`, 404));
  },
  post: (p: string, b?: unknown) => {
    H.calls.push(["POST", p, b]);
    return Promise.resolve(H.status ?? {});
  },
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: (p: string) => {
    H.calls.push(["DELETE", p, undefined]);
    return Promise.resolve({ state: "none" });
  },
}));

import { READ_ALOUD_STORAGE_KEY } from "@/lib/deviceSettings";
import {
  BARGE_IN_WORDS,
  MAX_SENTENCE,
  NaturalVoicePlayer,
  PIECE_CHARS,
  PREFETCH,
  SpeakError,
  capSentence,
  hasWords,
  isBargeIn,
  otherScript,
  type AudioCtxLike,
  type Handed,
} from "@/lib/naturalVoice";
import { COULD_NOT_START, NATURAL_VOICE_CHANGED, useTTS } from "@/lib/useTTS";
import { useTalkOver } from "@/lib/useTalkOver";
import {
  DOWNLOAD_POLL_MS,
  NaturalVoiceLine,
  downloadWords,
  type SpeakStatus,
} from "@/components/settings/NaturalVoiceLine";
import { SECTION_LINES } from "@/components/settings/SettingsHome";
import { VoiceSectionLines } from "@/components/settings/WakeWordLine";

const COULD_NOT = `${COULD_NOT_START} (a file is missing), so this computer's own voice read it.`;
const tick = () => new Promise<void>((r) => setTimeout(r, 0));
async function settle(n = 6) {
  for (let i = 0; i < n; i++) await tick();
}

class FakeSource {
  buffer: unknown = null;
  onended: (() => void) | null = null;
  started = false;
  stopped = false;
  connect() {}
  start() {
    this.started = true;
  }
  stop() {
    this.stopped = true;
  }
}

function fakeCtx(): AudioCtxLike & { sources: FakeSource[] } {
  const sources: FakeSource[] = [];
  return {
    sources,
    destination: {},
    decodeAudioData: async (data: ArrayBuffer) => ({ said: new TextDecoder().decode(data) }),
    createBufferSource: () => {
      const s = new FakeSource();
      sources.push(s);
      return s;
    },
  };
}

type Out = { text: string; reply: string; signal: AbortSignal; ok: () => void; fail: (e: unknown) => void };

function rig() {
  const out: Out[] = [];
  const stops: string[] = [];
  const speaking: boolean[] = [];
  const failed: { items: Handed[]; words: string; status: number }[] = [];
  const ctx = fakeCtx();
  const player = new NaturalVoicePlayer(
    {
      fetchWav: (text, signal, reply) =>
        new Promise<ArrayBuffer>((resolve, reject) => {
          const bytes = new TextEncoder().encode(text);
          out.push({
            text,
            reply,
            signal,
            ok: () => resolve(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)),
            fail: reject,
          });
          signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
        }),
      stop: (reply) => void stops.push(reply),
      audio: () => ctx,
    },
    {
      onSpeaking: (on) => void speaking.push(on),
      onFailed: (items, words, status) => void failed.push({ items, words, status }),
    },
  );
  const said = () => ctx.sources.filter((s) => s.started).map((s) => (s.buffer as { said: string }).said);
  return { out, stops, speaking, failed, ctx, player, said };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("NaturalVoicePlayer", () => {
  it("reads sentences in order, at most PREFETCH ahead of the one playing", async () => {
    const r = rig();
    for (const t of ["One.", "Two.", "Three.", "Four."]) r.player.enqueue(t);
    // Nothing plays yet: the first and the PREFETCH after it are asked for.
    expect(r.out.map((o) => o.text)).toEqual(["One.", "Two.", "Three."].slice(0, PREFETCH + 1));
    r.out[0].ok();
    await settle();
    expect(r.said()).toEqual(["One."]);
    expect(r.speaking).toEqual([true]);
    // While "One." plays, the queue holds Two, Three, Four: still PREFETCH out.
    expect(r.out).toHaveLength(PREFETCH + 1);
    r.out[1].ok();
    r.out[2].ok();
    r.ctx.sources[0].onended?.();
    await settle();
    expect(r.out.map((o) => o.text)).toEqual(["One.", "Two.", "Three.", "Four."]);
    expect(r.said()).toEqual(["One.", "Two."]);
    r.ctx.sources[1].onended?.();
    await settle();
    r.out[3].ok();
    await settle();
    r.ctx.sources[2].onended?.();
    await settle();
    r.ctx.sources[3].onended?.();
    await settle();
    expect(r.said()).toEqual(["One.", "Two.", "Three.", "Four."]);
    expect(r.speaking).toEqual([true, false]);
    expect(r.player.busy).toBe(false);
  });

  it("cancel stops the sound, aborts every fetch still out and stops THAT reading only", async () => {
    const r = rig();
    for (const t of ["One.", "Two.", "Three."]) r.player.enqueue(t);
    r.out[0].ok();
    await settle();
    expect(r.said()).toEqual(["One."]);
    const reading = r.out[0].reply;
    expect(r.out.every((o) => o.reply === reading)).toBe(true);
    r.player.cancel();
    expect(r.ctx.sources[0].stopped).toBe(true);
    expect(r.out.slice(1).every((o) => o.signal.aborted)).toBe(true);
    expect(r.stops).toEqual([reading]);
    expect(r.speaking.at(-1)).toBe(false);
    // A late end of the stopped sound starts nothing.
    r.ctx.sources[0].onended?.();
    await settle();
    expect(r.said()).toEqual(["One."]);
    // The next reading has its own id: the Stop above can never drop it.
    r.player.enqueue("Next.");
    expect(r.out.at(-1)!.reply).not.toBe(reading);
    // Nothing playing or waiting: a press of Stop tells the daemon nothing.
    const idle = rig();
    idle.player.cancel();
    expect(idle.stops).toEqual([]);
  });

  it("a sentence the voice could not read is handed back with every later one", async () => {
    const r = rig();
    const done = vi.fn();
    r.player.enqueue("One.");
    r.player.enqueue("Two.");
    r.player.enqueue("Three.", done);
    r.out[0].fail(new SpeakError(503, COULD_NOT));
    await settle();
    expect(r.failed).toHaveLength(1);
    expect(r.failed[0].items.map((i) => i.text)).toEqual(["One.", "Two.", "Three."]);
    expect(r.failed[0].items[2].onDone).toBe(done);
    expect(r.failed[0].words).toBe(COULD_NOT);
    expect(r.failed[0].status).toBe(503);
    expect(r.out.slice(1).every((o) => o.signal.aborted)).toBe(true);
    expect(r.said()).toEqual([]);
    expect(r.speaking.at(-1)).toBe(false);
  });

  it("a piece with nothing to say is never sent, and is passed over in its turn", async () => {
    // A markdown table's rule, a code fence, "---" or a lone emoji: the
    // worker would answer a WAV of no frames, which the page cannot decode.
    for (const nothing of ["|---|---|", "```", "---", "\u{1F600}"]) expect(hasWords(nothing)).toBe(false);
    for (const some of ["One.", "42", "Café.", "こんにちは。"]) expect(hasWords(some)).toBe(true);
    const r = rig();
    const ruleDone = vi.fn();
    r.player.enqueue("One.");
    r.player.enqueue("|---|---|", ruleDone);
    r.player.enqueue("Two.");
    expect(r.out.map((o) => o.text)).toEqual(["One.", "Two."]);
    r.out[0].ok();
    await settle();
    expect(r.said()).toEqual(["One."]);
    expect(ruleDone).not.toHaveBeenCalled(); // its turn has not come
    r.out[1].ok();
    r.ctx.sources[0].onended?.();
    await settle();
    expect(ruleDone).toHaveBeenCalledTimes(1);
    expect(r.said()).toEqual(["One.", "Two."]);
    expect(r.failed).toEqual([]);
  });

  it("a piece in another script goes, with the rest, to this computer's own voice in its turn, with no line", async () => {
    const hello = "こんにちは。";
    expect(otherScript(hello)).toBe(true);
    expect(otherScript("Καλημέρα.")).toBe(true);
    expect(otherScript("Café au lait.")).toBe(false);
    expect(otherScript("The word こ is short.")).toBe(false);
    const r = rig();
    r.player.enqueue("One.");
    r.player.enqueue(hello);
    r.player.enqueue("Three.");
    // Never sent to the natural voice.
    expect(r.out.map((o) => o.text)).toEqual(["One.", "Three."]);
    r.out[0].ok();
    await settle();
    expect(r.failed).toEqual([]); // "One." is heard first
    r.ctx.sources[0].onended?.();
    await settle();
    expect(r.failed).toHaveLength(1);
    expect(r.failed[0].items.map((i) => i.text)).toEqual([hello, "Three."]);
    expect(r.failed[0].words).toBe("");
    expect(r.said()).toEqual(["One."]);
  });

  it("a 409 (stopped from another window) is a stop, never a fallback", async () => {
    const r = rig();
    r.player.enqueue("One.");
    r.player.enqueue("Two.");
    r.out[0].fail(new SpeakError(409, "Stopped."));
    await settle();
    expect(r.failed).toEqual([]);
    expect(r.player.busy).toBe(false);
    expect(r.speaking.at(-1)).toBe(false);
  });

  it("the page asks for pieces of at most PIECE_CHARS, cut at a pause when there is one", () => {
    const sentence =
      "When the report is ready, I will put it in the shared folder, then send you the link with a short note for Friday.";
    const pieces = capSentence(sentence, PIECE_CHARS);
    expect(pieces.every((p) => p.length <= PIECE_CHARS)).toBe(true);
    expect(pieces[0].endsWith(",")).toBe(true); // a comma in the second half, not a mid-phrase space
    expect(pieces.join(" ")).toBe(sentence);
    const r = rig();
    r.player.enqueue(sentence);
    expect(r.out.length).toBeGreaterThan(0);
    expect(r.out.every((o) => o.text.length <= PIECE_CHARS)).toBe(true);
    expect(capSentence("Short and sweet.", PIECE_CHARS)).toEqual(["Short and sweet."]);
  });

  it("a sentence longer than the daemon reads is cut, never dropped", () => {
    const long = `${"word ".repeat(150).trim()}, ${"more ".repeat(60).trim()}.`;
    const pieces = capSentence(long);
    expect(pieces.length).toBeGreaterThan(1);
    expect(pieces.every((p) => p.length <= MAX_SENTENCE)).toBe(true);
    expect(pieces.join(" ").replace(/\s+/g, " ")).toBe(long);
    expect(capSentence("Short.")).toEqual(["Short."]);
    const r = rig();
    r.player.enqueue(long);
    expect(r.out.every((o) => o.text.length <= MAX_SENTENCE)).toBe(true);
  });

  it("talking over it takes two heard words", () => {
    expect(BARGE_IN_WORDS).toBe(2);
    expect(isBargeIn("")).toBe(false);
    expect(isBargeIn("  wait  ")).toBe(false);
    expect(isBargeIn("wait stop")).toBe(true);
    expect(isBargeIn(" hang on a second ")).toBe(true);
  });
});

/* ------------------------------------------------------------------------ */

let spoken: string[] = [];
let fetchCalls: { url: string; body: Record<string, unknown> }[] = [];
let speakAnswer: (body: Record<string, unknown>) => { ok: boolean; status: number; detail?: string } = () => ({
  ok: true,
  status: 200,
});
const sharedCtx = fakeCtx();

function stubPage() {
  spoken = [];
  fetchCalls = [];
  sharedCtx.sources.length = 0;
  const synth = {
    getVoices: () => [],
    addEventListener: () => {},
    removeEventListener: () => {},
    cancel: vi.fn(),
    speak: vi.fn((u: { text: string }) => void spoken.push(u.text)),
    pending: false,
  };
  Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
  (globalThis as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance = class {
    constructor(public text: string) {}
  };
  vi.stubGlobal(
    "AudioContext",
    class {
      constructor() {
        return sharedCtx;
      }
    },
  );
  vi.stubGlobal("fetch", async (url: string, init?: { body?: string }) => {
    const body = JSON.parse(init?.body || "{}") as Record<string, unknown>;
    fetchCalls.push({ url, body });
    if (url.endsWith("/voice/speak")) {
      const a = speakAnswer(body);
      const bytes = new TextEncoder().encode(String(body.text));
      return {
        ok: a.ok,
        status: a.status,
        json: async () => ({ detail: a.detail }),
        arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
}

const READY = { available: true, engine: "this_pc", why: "", words: "" };
const NOT_YET = { available: false, engine: "system", why: "not_downloaded", words: "" };

describe("useTTS with the natural voice", () => {
  beforeEach(() => {
    H.calls = [];
    window.localStorage.clear();
    window.localStorage.setItem(READ_ALOUD_STORAGE_KEY, "1");
    speakAnswer = () => ({ ok: true, status: 200 });
    stubPage();
  });

  it("reads with the natural voice once the daemon says it is ready, and Stop ends it", async () => {
    H.status = READY;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("The first sentence is here. The second one follows it."));
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
    const asked = fetchCalls.filter((c) => c.url === "http://d/voice/speak");
    expect(asked.map((c) => c.body.text)).toEqual(["The first sentence is here.", "The second one follows it."]);
    expect(spoken).toEqual([]); // this computer's own voice read nothing
    await waitFor(() => expect(result.current.speaking).toBe(true));
    act(() => result.current.cancel());
    expect(sharedCtx.sources[0].stopped).toBe(true);
    const stop = fetchCalls.find((c) => c.url === "http://d/voice/speak/stop");
    expect(stop?.body.reply).toBe(asked[0].body.reply);
    expect(result.current.speaking).toBe(false);
  });

  it("until it is downloaded, this computer's own voice reads and nothing is asked of the daemon", async () => {
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(H.calls.some((c) => c[1] === "/voice/speak/status")).toBe(true));
    await settle();
    expect(result.current.engine).toBe("system");
    act(() => result.current.speak("Read by the computer. Twice over."));
    expect(spoken).toEqual(["Read by the computer.", "Twice over."]);
    expect(fetchCalls.filter((c) => c.url === "http://d/voice/speak")).toEqual([]);
  });

  it("when the voice could not start, this computer's own voice reads the rest and the one line says why", async () => {
    H.status = READY;
    speakAnswer = () => ({ ok: false, status: 503, detail: COULD_NOT });
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("The first sentence is here. The second one follows it."));
    await waitFor(() => expect(spoken).toEqual(["The first sentence is here.", "The second one follows it."]));
    expect(result.current.note).toBe(COULD_NOT);
    // Only this PC's own Iron Jarvis was asked: a cloud voice is never used.
    expect(fetchCalls.length).toBeGreaterThan(0);
    expect(fetchCalls.every((c) => c.url.startsWith("http://d/voice/speak"))).toBe(true);
    act(() => result.current.clearNote());
    expect(result.current.note).toBeNull();
  });

  it("a refusal that is not about starting reads on with no line", async () => {
    H.status = READY;
    speakAnswer = () => ({ ok: false, status: 503, detail: "Replies are read by this computer's own voice." });
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("Only one sentence here."));
    await waitFor(() => expect(spoken).toEqual(["Only one sentence here."]));
    expect(result.current.note).toBeNull();
  });

  it("once a streamed reply falls back, its later sentences stay with this computer's own voice: never two voices at once", async () => {
    H.status = READY;
    speakAnswer = (b) =>
      b.text === "The second sentence is here."
        ? { ok: false, status: 503, detail: "The natural voice could not read it in time." }
        : { ok: true, status: 200 };
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => {
      result.current.resetStream();
      result.current.speakMore("The first sentence is here. The second sentence is here. The thi", false);
    });
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
    // The first is heard; the second fails and is handed back.
    act(() => sharedCtx.sources[0].onended?.());
    await waitFor(() => expect(spoken).toEqual(["The second sentence is here."]));
    const asked = () => fetchCalls.filter((c) => c.url === "http://d/voice/speak").length;
    const before = asked();
    act(() =>
      result.current.speakMore(
        "The first sentence is here. The second sentence is here. The third one. And a fourth.",
        true,
      ),
    );
    await settle();
    expect(spoken).toEqual(["The second sentence is here.", "The third one.", "And a fourth."]);
    expect(asked()).toBe(before);
    expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1);
    // The next turn, once this computer's voice is quiet, is the natural voice's again.
    act(() => {
      result.current.resetStream();
      result.current.speakMore("A new turn starts here.", true);
    });
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(2));
    expect(spoken).toHaveLength(3);
  });

  it("a new turn while this computer's voice still reads what it was handed stays with it", async () => {
    H.status = READY;
    speakAnswer = () => ({ ok: false, status: 503, detail: "The natural voice could not read it in time." });
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => {
      result.current.resetStream();
      result.current.speakMore("Only this one.", true);
    });
    await waitFor(() => expect(spoken).toEqual(["Only this one."]));
    (window.speechSynthesis as unknown as { pending: boolean }).pending = true; // still reading
    speakAnswer = () => ({ ok: true, status: 200 });
    act(() => {
      result.current.resetStream();
      result.current.speakMore("A new turn starts here.", true);
    });
    await settle();
    expect(spoken).toEqual(["Only this one.", "A new turn starts here."]);
    expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(0);
  });

  it("the voice found ready while this computer's own voice still reads (an old answer asked again): the new turn stays with that voice", async () => {
    // "Read replies in the natural voice" said in chat, a status that failed
    // once, a download finished in another window: the page chose this
    // computer's own voice, and learns at the next turn the voice is ready.
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(H.calls.some((c) => c[1] === "/voice/speak/status")).toBe(true));
    await settle();
    expect(result.current.engine).toBe("system");
    act(() => {
      result.current.resetStream();
      result.current.speakMore("Turn one is a long reply. It goes on and on.", true);
    });
    expect(spoken).toEqual(["Turn one is a long reply.", "It goes on and on."]);
    const page = window.speechSynthesis as unknown as { pending: boolean; speaking?: boolean };
    page.pending = true; // still reading turn one
    H.status = READY;
    const real = Date.now.bind(Date);
    const later = vi.spyOn(Date, "now").mockImplementation(() => real() + 20_000);
    try {
      const before = (H.calls.filter((c) => c[1] === "/voice/speak/status").length);
      act(() => result.current.resetStream()); // the answer is old: asked again
      await waitFor(() => expect(H.calls.filter((c) => c[1] === "/voice/speak/status").length).toBe(before + 1));
      await settle();
      // 37-d review: this computer's own voice still reads, so the page is
      // told it reads (Voice Chat holds the mic), not the voice just found.
      expect(result.current.engine).toBe("system");
      act(() => result.current.speakMore("Turn two starts here.", true));
      await settle();
      expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(0);
      expect(fetchCalls.filter((c) => c.url === "http://d/voice/speak")).toEqual([]);
      expect(spoken.at(-1)).toBe("Turn two starts here.");
      // Once this computer's voice is quiet, the next turn is the natural voice's.
      page.pending = false;
      act(() => {
        result.current.resetStream();
        result.current.speakMore("Turn three starts here.", true);
      });
      await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
      expect(spoken.at(-1)).toBe("Turn two starts here.");
      expect(result.current.engine).toBe("this_pc");
    } finally {
      later.mockRestore();
    }
  });

  it("Settings' press while this computer's own voice is speaking: the rest of that reply stays with it", async () => {
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(H.calls.some((c) => c[1] === "/voice/speak/status")).toBe(true));
    await settle();
    act(() => {
      result.current.resetStream();
      result.current.speakMore("The first sentence is here. The thi", false);
    });
    expect(spoken).toEqual(["The first sentence is here."]);
    const page = window.speechSynthesis as unknown as { pending: boolean; speaking?: boolean };
    page.speaking = true; // reading it now
    H.status = READY;
    const before = (H.calls.filter((c) => c[1] === "/voice/speak/status").length);
    act(() => void window.dispatchEvent(new Event(NATURAL_VOICE_CHANGED)));
    await waitFor(() => expect(H.calls.filter((c) => c[1] === "/voice/speak/status").length).toBe(before + 1));
    await settle();
    expect(result.current.engine).toBe("system"); // this computer's own voice still reads
    act(() => result.current.speakMore("The first sentence is here. The third one. And a fourth.", true));
    await settle();
    expect(spoken).toEqual(["The first sentence is here.", "The third one.", "And a fourth."]);
    expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(0);
    page.speaking = false;
  });

  it("a reply kept with this computer's own voice stays with it when that voice goes quiet partway through", async () => {
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(H.calls.some((c) => c[1] === "/voice/speak/status")).toBe(true));
    await settle();
    act(() => {
      result.current.resetStream();
      result.current.speakMore("The first sentence is here. The thi", false);
    });
    const page = window.speechSynthesis as unknown as { pending: boolean; speaking?: boolean };
    page.speaking = true; // reading it now
    H.status = READY;
    const before = (H.calls.filter((c) => c[1] === "/voice/speak/status").length);
    act(() => void window.dispatchEvent(new Event(NATURAL_VOICE_CHANGED)));
    await waitFor(() => expect(H.calls.filter((c) => c[1] === "/voice/speak/status").length).toBe(before + 1));
    await settle();
    expect(result.current.engine).toBe("system"); // this computer's own voice still reads
    act(() => result.current.speakMore("The first sentence is here. The third one. And a fo", false));
    await settle();
    expect(spoken).toEqual(["The first sentence is here.", "The third one."]);
    // It has read what it was handed and is quiet; the reply goes on.
    page.speaking = false;
    act(() => result.current.speakMore("The first sentence is here. The third one. And a fourth.", true));
    await settle();
    expect(spoken).toEqual(["The first sentence is here.", "The third one.", "And a fourth."]);
    expect(fetchCalls.filter((c) => c.url === "http://d/voice/speak")).toEqual([]);
    expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(0);
  });

  it("after a fall back, the next speak() is the natural voice's again", async () => {
    H.status = READY;
    speakAnswer = () => ({ ok: false, status: 503, detail: "The natural voice could not read it in time." });
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("This one could not be read."));
    await waitFor(() => expect(spoken).toEqual(["This one could not be read."]));
    speakAnswer = () => ({ ok: true, status: 200 });
    act(() => result.current.speak("A new reply is here."));
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
    const texts = fetchCalls.filter((c) => c.url === "http://d/voice/speak").map((c) => c.body.text);
    expect(texts.at(-1)).toBe("A new reply is here.");
    expect(spoken).toEqual(["This one could not be read."]);
  });

  it("after a fall back, Read aloud is the natural voice's again, even while the browser still says it is speaking", async () => {
    H.status = READY;
    speakAnswer = () => ({ ok: false, status: 503, detail: "The natural voice could not read it in time." });
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("This one could not be read."));
    await waitFor(() => expect(spoken).toEqual(["This one could not be read."]));
    speakAnswer = () => ({ ok: true, status: 200 });
    // The press cancels this computer's voice; some browsers say "speaking"
    // a moment longer. The press still starts the natural voice.
    const page = window.speechSynthesis as unknown as { pending: boolean; speaking?: boolean };
    page.speaking = true;
    try {
      act(() => result.current.readAloud("An earlier reply, read on a press.", "r1"));
      await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
      const texts = fetchCalls.filter((c) => c.url === "http://d/voice/speak").map((c) => c.body.text);
      expect(texts.at(-1)).toBe("An earlier reply, read on a press.");
      expect(spoken).toEqual(["This one could not be read."]);
      expect(result.current.readingKey).toBe("r1");
    } finally {
      page.speaking = false;
    }
  });

  it("a streamed markdown table's rule is passed over: the natural voice reads on, nothing falls back", async () => {
    H.status = READY;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => {
      result.current.resetStream();
      result.current.speakMore("Here is the table.\n| Name | Count |\n|---|---|\n| Pens | 4 |\n", true);
    });
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(1));
    act(() => sharedCtx.sources[0].onended?.());
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(2));
    act(() => sharedCtx.sources[1].onended?.());
    await waitFor(() => expect(sharedCtx.sources.filter((s) => s.started)).toHaveLength(3));
    const texts = fetchCalls.filter((c) => c.url === "http://d/voice/speak").map((c) => c.body.text);
    expect(texts).toEqual(["Here is the table.", "| Name | Count |", "| Pens | 4 |"]);
    expect(spoken).toEqual([]);
    expect(result.current.note).toBeNull();
  });

  it("a reply stopped while it streams stays stopped until the next turn", async () => {
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await settle();
    act(() => {
      result.current.resetStream();
      result.current.speakMore("The first sentence is here. The second sentence is here. The thi", false);
    });
    expect(spoken).toEqual(["The first sentence is here.", "The second sentence is here."]);
    act(() => result.current.cancel());
    act(() => result.current.speakMore("The first sentence is here. The second sentence is here. The third one.", false));
    act(() =>
      result.current.speakMore(
        "The first sentence is here. The second sentence is here. The third one. And a fourth.",
        true,
      ),
    );
    expect(spoken).toHaveLength(2);
    act(() => {
      result.current.resetStream();
      result.current.speakMore("A new turn starts here.", true);
    });
    expect(spoken.at(-1)).toBe("A new turn starts here.");
  });

  it("Esc stops a reply being read aloud on any page that reads one, not only the chat page", async () => {
    // A run's page (app/sessions/[id]) calls useTTS alone: no useTalkOver.
    H.status = READY;
    const { result } = renderHook(() => useTTS());
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    // Nothing is being read: Esc is left to the page.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop")).toBe(false);
    act(() => result.current.speak("The run is done. Every step passed."));
    await waitFor(() => expect(result.current.speaking).toBe(true));
    // A key that is not Esc changes nothing.
    fireEvent.keyDown(window, { key: "a" });
    expect(result.current.speaking).toBe(true);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(result.current.speaking).toBe(false));
    expect(sharedCtx.sources[0].stopped).toBe(true);
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop")).toBe(true);
  });

  it("Settings' press makes an open page ask again which voice reads", async () => {
    H.status = NOT_YET;
    const { result } = renderHook(() => useTTS());
    await settle();
    expect(result.current.engine).toBe("system");
    H.status = READY;
    act(() => void window.dispatchEvent(new Event(NATURAL_VOICE_CHANGED)));
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
  });
});

/* ------------------------------------------------------------------------ */

function mic(over: Partial<{ listening: boolean; interim: string }> = {}) {
  return {
    listening: false,
    interim: "",
    start: vi.fn(),
    stop: vi.fn(),
    reset: vi.fn(),
    ...over,
  };
}

type TalkProps = {
  voiceMode: boolean;
  busy: boolean;
  speaking: boolean;
  engine: "this_pc" | "system";
  dictation: ReturnType<typeof mic>;
};

function talk(initial: TalkProps) {
  const cancel = vi.fn();
  const heardReset = vi.fn();
  const hook = renderHook(
    (p: TalkProps) =>
      useTalkOver({
        voiceMode: p.voiceMode,
        busy: p.busy,
        tts: { speaking: p.speaking, engine: p.engine, cancel },
        dictation: p.dictation,
        onHeardReset: heardReset,
      }),
    { initialProps: initial },
  );
  return { ...hook, cancel, heardReset };
}

describe("useTalkOver", () => {
  it("over the natural voice the mic stays open and two heard words stop it", () => {
    const d = mic();
    const t = talk({ voiceMode: true, busy: false, speaking: true, engine: "this_pc", dictation: d });
    expect(t.result.current.bargeInOn).toBe(true);
    expect(d.start).toHaveBeenCalled();
    expect(d.stop).not.toHaveBeenCalled();
    const open = { ...d, listening: true };
    t.rerender({ voiceMode: true, busy: false, speaking: true, engine: "this_pc", dictation: { ...open, interim: "wait" } });
    expect(t.cancel).not.toHaveBeenCalled();
    expect(t.result.current.dropHeard()).toBe(true); // the voice's own words
    t.rerender({ voiceMode: true, busy: false, speaking: true, engine: "this_pc", dictation: { ...open, interim: "wait stop" } });
    expect(t.cancel).toHaveBeenCalledTimes(1);
    expect(t.result.current.dropHeard()).toBe(false); // what they say now is kept
    // The voice stopped because they talked: what they said is not dropped.
    const resets = d.reset.mock.calls.length;
    t.rerender({ voiceMode: true, busy: false, speaking: false, engine: "this_pc", dictation: { ...open, interim: "wait stop" } });
    expect(d.reset.mock.calls.length).toBe(resets);
  });

  it("what the mic heard while the voice read by itself is dropped when it ends", () => {
    const d = mic();
    const t = talk({ voiceMode: true, busy: false, speaking: true, engine: "this_pc", dictation: d });
    const open = { ...d, listening: true };
    const resets = d.reset.mock.calls.length;
    t.rerender({ voiceMode: true, busy: false, speaking: false, engine: "this_pc", dictation: open });
    expect(d.reset.mock.calls.length).toBe(resets + 1);
    expect(t.heardReset).toHaveBeenCalled();
    expect(t.cancel).not.toHaveBeenCalled();
  });

  it("over this computer's own voice the mic is held and talking does not stop it", () => {
    const d = mic({ listening: true });
    const t = talk({ voiceMode: true, busy: false, speaking: true, engine: "system", dictation: d });
    expect(t.result.current.bargeInOn).toBe(false);
    expect(d.stop).toHaveBeenCalled();
    t.rerender({ voiceMode: true, busy: false, speaking: true, engine: "system", dictation: { ...d, interim: "wait stop now" } });
    expect(t.cancel).not.toHaveBeenCalled();
    expect(t.result.current.dropHeard()).toBe(false);
  });

  it("talking over a reply still being written keeps the mic open", () => {
    const d = mic();
    const t = talk({ voiceMode: true, busy: true, speaking: true, engine: "this_pc", dictation: d });
    const open = { ...d, listening: true };
    t.rerender({ voiceMode: true, busy: true, speaking: true, engine: "this_pc", dictation: { ...open, interim: "no wait" } });
    expect(t.cancel).toHaveBeenCalledTimes(1);
    d.stop.mockClear();
    t.rerender({ voiceMode: true, busy: true, speaking: false, engine: "this_pc", dictation: { ...open, interim: "no wait" } });
    expect(d.stop).not.toHaveBeenCalled();
  });

  it("outside Voice Chat the mic is never touched (Esc is useTTS's, not this hook's)", () => {
    const d = mic();
    const t = talk({ voiceMode: false, busy: false, speaking: true, engine: "system", dictation: d });
    fireEvent.keyDown(window, { key: "Escape" });
    // One Esc, one stop: this hook adds no second listener of its own.
    expect(t.cancel).not.toHaveBeenCalled();
    expect(d.start).not.toHaveBeenCalled();
    expect(d.stop).not.toHaveBeenCalled();
  });
});

/* ------------------------------------------------------------------------ */

function st(download: Partial<SpeakStatus["download"]>, over: Partial<SpeakStatus> = {}): SpeakStatus {
  return {
    available: false,
    engine: "system",
    backend: "this_pc",
    why: "not_downloaded",
    words: "",
    download: { state: "none", percent: 0, size: "about 108 MB", words: "", ...download },
    ...over,
  };
}

describe("Settings › Voice: the natural voice's line", () => {
  beforeEach(() => {
    H.calls = [];
  });

  it("is drawn in the Voice section, beside its everyday rows", () => {
    // 37-c (moved on purpose): the Voice section draws its lines together,
    // the natural voice first, then "Hey Jarvis"
    // (__tests__/leap-37c-hold-and-wake.test.tsx).
    expect(SECTION_LINES.Voice).toBe(VoiceSectionLines);
    const lines = readFileSync(join(__dirname, "..", "components", "settings", "WakeWordLine.tsx"), "utf-8");
    expect(lines).toMatch(/<NaturalVoiceLine \/>\s*<WakeWordLine \/>/);
    const src = readFileSync(join(__dirname, "..", "components", "settings", "SettingsHome.tsx"), "utf-8");
    expect(src).toMatch(/const Line = !q && sec \? SECTION_LINES\[sec\] : undefined;/);
    expect(src).toMatch(/const Line = sec && !sections\.includes\(sec\) \? SECTION_LINES\[sec\] : undefined;/);
  });

  it("offers the download with its size, and the press tells open pages", async () => {
    H.status = st({});
    const heard = vi.fn();
    window.addEventListener(NATURAL_VOICE_CHANGED, heard);
    render(<NaturalVoiceLine />);
    const press = await screen.findByRole("button", { name: downloadWords("about 108 MB") });
    expect(press.textContent).toBe("Download the natural voice (about 108 MB)");
    expect(screen.getByTestId("natural-voice-status").textContent).toContain("nothing you say or read is sent anywhere");
    fireEvent.click(press);
    await waitFor(() => expect(heard).toHaveBeenCalled());
    expect(H.calls.some((c) => c[0] === "POST" && c[1] === "/voice/speak/download")).toBe(true);
    window.removeEventListener(NATURAL_VOICE_CHANGED, heard);
  });

  it("while it downloads: the percent, Cancel, and one read a second only until it ends", async () => {
    vi.useFakeTimers();
    H.status = st({ state: "downloading", percent: 40 });
    const heard = vi.fn();
    window.addEventListener(NATURAL_VOICE_CHANGED, heard);
    const view = render(<NaturalVoiceLine />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId("natural-voice-status").textContent).toBe("Downloading the natural voice: 40%");
    const reads = () => H.calls.filter((c) => c[1] === "/voice/speak/status").length;
    expect(reads()).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DOWNLOAD_POLL_MS);
    });
    expect(reads()).toBe(2);
    H.status = st({ state: "ready", percent: 100 }, { available: true, engine: "this_pc", why: "" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DOWNLOAD_POLL_MS);
    });
    expect(reads()).toBe(3);
    expect(heard).toHaveBeenCalled(); // it finished on screen: open pages ask again
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DOWNLOAD_POLL_MS * 5);
    });
    expect(reads()).toBe(3); // no reads once it is done
    expect(screen.getByTestId("natural-voice-sample").textContent).toBe("Hear a sample");
    view.unmount();
    window.removeEventListener(NATURAL_VOICE_CHANGED, heard);
  });

  it("Cancel stops the download; Remove deletes the files; a failure says why and offers Try again", async () => {
    H.status = st({ state: "downloading", percent: 10 });
    const a = render(<NaturalVoiceLine />);
    fireEvent.click(await screen.findByTestId("natural-voice-cancel"));
    await waitFor(() => expect(H.calls.some((c) => c[1] === "/voice/speak/download/cancel")).toBe(true));
    a.unmount();

    H.status = st({ state: "ready", percent: 100 }, { available: true, engine: "this_pc", why: "" });
    const b = render(<NaturalVoiceLine />);
    fireEvent.click(await screen.findByTestId("natural-voice-remove"));
    await waitFor(() => expect(H.calls.some((c) => c[0] === "DELETE" && c[1] === "/voice/speak/download")).toBe(true));
    b.unmount();

    H.status = st({ state: "failed", words: "The download stopped: the connection was lost." });
    render(<NaturalVoiceLine />);
    expect((await screen.findByTestId("natural-voice-status")).textContent).toBe(
      "The download stopped: the connection was lost.",
    );
    expect(screen.getByTestId("natural-voice-download").textContent).toBe("Try again");
  });

  it("with this computer's own voice chosen, the ready line says so and Hear a sample still plays", async () => {
    H.status = st({ state: "ready", percent: 100 }, { backend: "system", why: "system_chosen" });
    const asked: Record<string, unknown>[] = [];
    vi.stubGlobal("fetch", async (url: string, init?: { body?: string }) => {
      const body = JSON.parse(init?.body || "{}") as Record<string, unknown>;
      asked.push({ url, ...body });
      // The daemon reads a sample once the files are here, whichever voice
      // reads replies; a reply's sentence (no `sample`) would be refused.
      return body.sample === true
        ? { ok: true, status: 200, json: async () => ({}), blob: async () => new Blob(["RIFF"]) }
        : { ok: false, status: 503, json: async () => ({ detail: "Replies are read by this computer's own voice." }) };
    });
    const played: string[] = [];
    vi.stubGlobal(
      "Audio",
      class {
        onended: (() => void) | null = null;
        constructor(public src: string) {}
        play() {
          played.push(this.src);
          return Promise.resolve();
        }
        pause() {}
      },
    );
    URL.createObjectURL = vi.fn(() => "blob:sample");
    URL.revokeObjectURL = vi.fn();
    render(<NaturalVoiceLine />);
    expect((await screen.findByTestId("natural-voice-status")).textContent).toContain(
      "This computer's own voice reads replies",
    );
    fireEvent.click(screen.getByTestId("natural-voice-sample"));
    await waitFor(() => expect(played).toEqual(["blob:sample"]));
    expect(asked).toHaveLength(1);
    expect(asked[0].url).toBe("http://d/voice/speak");
    expect(asked[0].sample).toBe(true);
    expect(screen.queryByRole("alert")).toBeNull();
    vi.unstubAllGlobals();
  });
});

describe("the chat page", () => {
  it("shows the one line when the natural voice could not start, with a way to close it", () => {
    const src = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8").replace(/\r\n/g, "\n");
    expect(src).toContain("useTalkOver(");
    expect(src).toMatch(/tts\.note/);
    expect(src).toMatch(/tts\.clearNote/);
  });
});
