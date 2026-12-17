/**
 * Next leaps 37-d (build-out plan R5.31, idea 37): OpenAI's voice reads
 * replies only if you pick it, the page's side.
 *
 *  - never used unless picked: with the natural voice reading, no sentence
 *    asks for OpenAI's voice;
 *  - picked: each sentence asks for it by name and carries the chat's facts
 *    (its id, its Local only switch, a run's id);
 *  - a Local only chat with it picked is read by this PC's voice (the natural
 *    voice once downloaded, else this computer's own) and the line says why,
 *    once per chat; nothing asks for OpenAI's voice;
 *  - the daemon's 409 `local_only` (the page did not know) is handed to this
 *    PC's voice with its words, never taken for a stop;
 *  - a failure names OpenAI, the rest is read by this PC's voice, and only
 *    Iron Jarvis on this PC was asked;
 *  - Voice Chat's talk-over works over it (it plays in the page);
 *  - Settings offers "OpenAI voice" only once an OpenAI key is on
 *    Connections, and the line says what it reads and what stays here;
 *  - the chat page and a run's page tell the hook their chat or run.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class ApiError extends Error {
    status: number;
    constructor(message: string, status = 0) {
      super(message);
      this.status = status;
    }
  }
  return { ApiError, status: null as unknown };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.ApiError,
  API_BASE: "http://d",
  ijToken: () => "",
  get: (p: string) => {
    if (p === "/voice/speak/status" && H.status) return Promise.resolve(H.status);
    return Promise.reject(new H.ApiError(`unmocked ${p}`, 404));
  },
  post: () => Promise.resolve({}),
  put: () => Promise.resolve({}),
  patch: () => Promise.resolve({}),
  del: () => Promise.resolve({}),
}));

import { READ_ALOUD_STORAGE_KEY } from "@/lib/deviceSettings";
import { SpeakError, type AudioCtxLike } from "@/lib/naturalVoice";
import { CLOUD_COULD_NOT, useTTS, type TTSContext } from "@/lib/useTTS";
import { useTalkOver } from "@/lib/useTalkOver";
import { CLOUD_VOICE_OPTION, voiceBackendChoices } from "@/lib/cloudVoiceOffer";
import { SettingRow, type SchemaSetting } from "@/components/settings/SettingRow";
import { naturalVoiceLine, type SpeakStatus } from "@/components/settings/NaturalVoiceLine";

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

const sources: FakeSource[] = [];
const sharedCtx: AudioCtxLike = {
  destination: {},
  decodeAudioData: async (data: ArrayBuffer) => ({ said: new TextDecoder().decode(data) }),
  createBufferSource: () => {
    const s = new FakeSource();
    sources.push(s);
    return s;
  },
};

let spoken: string[] = [];
let fetchCalls: { url: string; body: Record<string, unknown> }[] = [];
let speakAnswer: (body: Record<string, unknown>) => { ok: boolean; status: number; detail?: string; code?: string };

function stubPage() {
  spoken = [];
  fetchCalls = [];
  sources.length = 0;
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
      const bytes = new TextEncoder().encode(`${String(body.engine)}:${String(body.text)}`);
      return {
        ok: a.ok,
        status: a.status,
        json: async () => ({ detail: a.detail, code: a.code }),
        arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
}

const KEPT_NATURAL =
  "This chat is local only, so nothing was sent to OpenAI to be read aloud; the natural voice on this PC read it.";
const KEPT_SYSTEM =
  "This chat is local only, so nothing was sent to OpenAI to be read aloud; this computer's own voice read it.";
const OPENAI_NATURAL_BACK = { available: true, engine: "openai", why: "", words: "", fallback: "this_pc", kept_here: KEPT_NATURAL };
const OPENAI_SYSTEM_BACK = { available: true, engine: "openai", why: "", words: "", fallback: "system", kept_here: KEPT_SYSTEM };
const NATURAL = { available: true, engine: "this_pc", why: "", words: "", fallback: "this_pc", kept_here: KEPT_NATURAL };

const speakAsked = () => fetchCalls.filter((c) => c.url === "http://d/voice/speak");
const played = () => sources.filter((s) => s.started).map((s) => (s.buffer as { said: string }).said);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem(READ_ALOUD_STORAGE_KEY, "1");
  speakAnswer = () => ({ ok: true, status: 200 });
  stubPage();
});

describe("useTTS with OpenAI's voice", () => {
  it("is never asked for unless the daemon says it reads replies", async () => {
    H.status = NATURAL;
    const { result } = renderHook(() => useTTS({ threadId: "t1", localOnly: false }));
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("One sentence. Two sentences."));
    await waitFor(() => expect(speakAsked()).toHaveLength(2));
    expect(speakAsked().every((c) => c.body.engine === "this_pc")).toBe(true);
  });

  it("picked: each sentence asks for it by name with the chat's facts, and plays in the page", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result } = renderHook(() => useTTS({ threadId: "t1", localOnly: false }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("Read by OpenAI. And this one."));
    await waitFor(() => expect(played()).toEqual(["openai:Read by OpenAI."]));
    const asked = speakAsked();
    expect(asked.map((c) => c.body.engine)).toEqual(["openai", "openai"]);
    expect(asked[0].body).toMatchObject({ thread_id: "t1", local_only: false, session_id: "" });
    expect(spoken).toEqual([]);
    expect(result.current.speaking).toBe(true);
    act(() => result.current.cancel());
    expect(sources[0].stopped).toBe(true);
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop")).toBe(true);
  });

  it("Esc stops it at once, as it stops the natural voice", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result } = renderHook(() => useTTS({ threadId: "t1" }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("Stop me with Esc. Never this one."));
    await waitFor(() => expect(result.current.speaking).toBe(true));
    act(() => void window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
    expect(sources[0].stopped).toBe(true);
    expect(result.current.speaking).toBe(false);
    await settle();
    expect(played()).toEqual(["openai:Stop me with Esc."]);
  });

  it("a Local only chat is read by the natural voice on this PC and the line says why, once per chat", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result, rerender } = renderHook((ctx: TTSContext) => useTTS(ctx), {
      initialProps: { threadId: "t-local", localOnly: true },
    });
    await waitFor(() => expect(result.current.engine).toBe("this_pc")); // the voice this chat reads with
    act(() => result.current.speak("Kept here. On this PC."));
    await waitFor(() => expect(played()).toEqual(["this_pc:Kept here."]));
    expect(speakAsked().map((c) => c.body.engine)).toEqual(["this_pc", "this_pc"]);
    expect(speakAsked().every((c) => c.body.local_only === true)).toBe(true);
    expect(result.current.note).toBe(KEPT_NATURAL);
    act(() => result.current.clearNote());
    // The next reply of the same chat: read here again, the line not again.
    act(() => result.current.speak("A second reply."));
    await waitFor(() => expect(speakAsked()).toHaveLength(3));
    expect(speakAsked()[2].body.engine).toBe("this_pc");
    expect(result.current.note).toBeNull();
    // Another Local only chat says it once too.
    rerender({ threadId: "t-other", localOnly: true });
    act(() => result.current.speak("A third reply."));
    await waitFor(() => expect(result.current.note).toBe(KEPT_NATURAL));
    expect(speakAsked().some((c) => c.body.engine === "openai")).toBe(false);
  });

  it("a new Local only chat says the line once, keeps it when saved, and the next new chat says it again", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result, rerender } = renderHook((ctx: TTSContext) => useTTS(ctx), {
      initialProps: { threadId: null, localOnly: true } as TTSContext,
    });
    await waitFor(() => expect(result.current.engine).toBe("this_pc"));
    act(() => result.current.speak("A new chat."));
    await waitFor(() => expect(result.current.note).toBe(KEPT_NATURAL));
    act(() => result.current.clearNote());
    // The same chat, just saved (its id came): the line is not said again.
    rerender({ threadId: "t-just-saved", localOnly: true });
    act(() => result.current.speak("Its second reply."));
    await waitFor(() => expect(speakAsked()).toHaveLength(2));
    expect(result.current.note).toBeNull();
    // Another new chat (no id yet, the same key as the first had): said again.
    rerender({ threadId: null, localOnly: true });
    act(() => result.current.speak("Another new chat."));
    await waitFor(() => expect(result.current.note).toBe(KEPT_NATURAL));
    expect(speakAsked().some((c) => c.body.engine === "openai")).toBe(false);
  });

  it("a Local only chat with no natural voice is read by this computer's own voice, nothing asked", async () => {
    H.status = OPENAI_SYSTEM_BACK;
    const { result } = renderHook(() => useTTS({ threadId: "t-local", localOnly: true }));
    await waitFor(() => expect(result.current.engine).toBe("system"));
    act(() => result.current.speak("Read by the computer. Twice."));
    expect(spoken).toEqual(["Read by the computer.", "Twice."]);
    expect(speakAsked()).toEqual([]);
    expect(result.current.note).toBe(KEPT_SYSTEM);
  });

  it("the daemon's Local only refusal (the page did not know) goes to this PC's voice with its words, never a stop", async () => {
    H.status = OPENAI_NATURAL_BACK;
    speakAnswer = (b) =>
      b.engine === "openai"
        ? { ok: false, status: 409, code: "local_only", detail: KEPT_NATURAL }
        : { ok: true, status: 200 };
    const { result } = renderHook(() => useTTS({ threadId: "t-saved-local", localOnly: false }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("First here. Second here."));
    await waitFor(() => expect(played()).toEqual(["this_pc:First here."]));
    expect(result.current.note).toBe(KEPT_NATURAL);
    const engines = speakAsked().map((c) => c.body.engine);
    expect(engines.filter((e) => e === "this_pc")).toEqual(["this_pc", "this_pc"]);
  });

  it("a plain 409 is still a stop: nothing is read by another voice", async () => {
    H.status = OPENAI_NATURAL_BACK;
    speakAnswer = () => ({ ok: false, status: 409, detail: "Stopped." });
    const { result } = renderHook(() => useTTS({ threadId: "t1" }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("Stopped elsewhere."));
    await settle(10);
    expect(played()).toEqual([]);
    expect(spoken).toEqual([]);
    expect(speakAsked().every((c) => c.body.engine === "openai")).toBe(true);
    expect(result.current.note).toBeNull();
  });

  it("a failure names OpenAI; this PC's voice reads the rest and only this PC's Iron Jarvis was asked", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const words = `${CLOUD_COULD_NOT} (OpenAI could not be reached), so the natural voice on this PC read it.`;
    speakAnswer = (b) => (b.engine === "openai" ? { ok: false, status: 503, detail: words } : { ok: true, status: 200 });
    const { result } = renderHook(() => useTTS({ threadId: "t1" }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("One sentence. Two sentences."));
    await waitFor(() => expect(played()).toEqual(["this_pc:One sentence."]));
    expect(result.current.note).toBe(words);
    expect(fetchCalls.every((c) => c.url.startsWith("http://d/voice/speak"))).toBe(true);
    // The OpenAI sentences still out are dropped by the daemon, so this PC's
    // voice never waits behind them.
    const cloudReply = speakAsked().find((c) => c.body.engine === "openai")?.body.reply;
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop" && c.body.reply === cloudReply)).toBe(true);
    // A streamed reply after it in the same reading stays off OpenAI's voice.
    const before = speakAsked().filter((c) => c.body.engine === "openai").length;
    act(() => result.current.speakMore("Three. ", false));
    await settle();
    expect(speakAsked().filter((c) => c.body.engine === "openai").length).toBe(before);
  });

  it("with no natural voice, a failure is read by this computer's own voice", async () => {
    H.status = OPENAI_SYSTEM_BACK;
    const words = `${CLOUD_COULD_NOT} (OpenAI answered with an error (500)), so this computer's own voice read it.`;
    speakAnswer = () => ({ ok: false, status: 503, detail: words });
    const { result } = renderHook(() => useTTS({ threadId: "t1" }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("Only this."));
    await waitFor(() => expect(spoken).toEqual(["Only this."]));
    expect(result.current.note).toBe(words);
    expect(speakAsked().every((c) => c.body.engine === "openai")).toBe(true);
  });

  it("a run's page sends the run's id", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result } = renderHook(() => useTTS({ sessionId: "run-1" }));
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("A run's summary."));
    await waitFor(() => expect(speakAsked()).toHaveLength(1));
    expect(speakAsked()[0].body).toMatchObject({ engine: "openai", session_id: "run-1", local_only: false });
  });

  it("the error carries the daemon's code", () => {
    const e = new SpeakError(409, "words", "local_only");
    expect(e.code).toBe("local_only");
    expect(new SpeakError(409, "Stopped.").code).toBe("");
  });
});

describe("Voice Chat over OpenAI's voice", () => {
  it("keeps the mic open and two heard words stop it, as over the natural voice", () => {
    const cancel = vi.fn();
    const dictation = { listening: true, interim: "", start: vi.fn(), stop: vi.fn(), reset: vi.fn() };
    const { result, rerender } = renderHook(
      (p: { interim: string }) =>
        useTalkOver({
          voiceMode: true,
          busy: false,
          tts: { speaking: true, engine: "openai", cancel },
          dictation: { ...dictation, interim: p.interim },
          onHeardReset: () => {},
        }),
      { initialProps: { interim: "" } },
    );
    expect(result.current.bargeInOn).toBe(true);
    rerender({ interim: "wait stop" });
    expect(cancel).toHaveBeenCalled();
  });
});

describe("Voice Chat when the reading is handed to this computer's own voice", () => {
  // This computer's own voice plays outside the page, where echo cancelling
  // cannot hear it: once any of a reading is handed to it (OpenAI's voice or
  // the natural voice could not read a sentence), the page is told it reads,
  // the mic is held, and what the mic heard over the in-page voice is dropped.
  function liveSynth() {
    const synth = {
      getVoices: () => [],
      addEventListener: () => {},
      removeEventListener: () => {},
      cancel: vi.fn(),
      speak: vi.fn((u: { text: string; onstart?: () => void }) => {
        spoken.push(u.text);
        synth.speaking = true;
        u.onstart?.();
      }),
      speaking: false,
      pending: false,
    };
    Object.defineProperty(window, "speechSynthesis", { value: synth, configurable: true });
    return synth;
  }

  function mic() {
    const m = {
      listening: false,
      interim: "",
      start: vi.fn(() => void (m.listening = true)),
      stop: vi.fn(() => void (m.listening = false)),
      reset: vi.fn(),
    };
    return m;
  }

  async function handOff(status: unknown, engine: "openai" | "this_pc") {
    H.status = status;
    const synth = liveSynth();
    speakAnswer = (b) =>
      b.engine === engine && b.text === "Two here."
        ? { ok: false, status: 503, detail: "The voice could not read it, so this computer's own voice read it." }
        : { ok: true, status: 200 };
    const m = mic();
    const heardReset = vi.fn();
    const { result, rerender } = renderHook(
      (p: { interim: string }) => {
        const tts = useTTS({ threadId: "t1", localOnly: false });
        const talk = useTalkOver({
          voiceMode: true,
          busy: false,
          tts,
          dictation: { ...m, interim: p.interim },
          onHeardReset: heardReset,
        });
        return { tts, talk };
      },
      { initialProps: { interim: "" } },
    );
    await waitFor(() => expect(result.current.tts.engine).toBe(engine));
    act(() => result.current.tts.speak("One here. Two here."));
    // The first sentence plays in the page: talk-over is on, the mic is open.
    await waitFor(() => expect(played()).toEqual([`${engine}:One here.`]));
    await waitFor(() => expect(result.current.talk.bargeInOn).toBe(true));
    expect(m.listening).toBe(true);
    for (const f of [m.start, m.stop, m.reset, heardReset]) f.mockClear();
    // The second could not be read: this computer's own voice reads it.
    act(() => sources[0].onended?.());
    await waitFor(() => expect(spoken).toEqual(["Two here."]));
    await waitFor(() => expect(result.current.tts.engine).toBe("system"));
    expect(result.current.tts.speaking).toBe(true);
    expect(result.current.talk.bargeInOn).toBe(false);
    expect(m.listening).toBe(false);
    expect(m.stop).toHaveBeenCalled();
    expect(m.reset).toHaveBeenCalled();
    expect(heardReset).toHaveBeenCalled();
    // What the mic hears now is that voice: it never stops the reading and
    // never reaches the message box.
    expect(result.current.talk.dropHeard()).toBe(true);
    const cancels = synth.cancel.mock.calls.length;
    rerender({ interim: "two here" });
    await settle();
    expect(synth.cancel.mock.calls.length).toBe(cancels);
    expect(m.start).not.toHaveBeenCalled();
    expect(m.listening).toBe(false);
    // The next reading starts on the chosen voice again.
    synth.speaking = false;
    act(() => result.current.tts.speak("A new reply."));
    await waitFor(() => expect(result.current.tts.engine).toBe(engine));
  }

  it("OpenAI's voice fails part way (natural voice not downloaded): the mic is held and the page says this computer's own voice reads", async () => {
    await handOff(OPENAI_SYSTEM_BACK, "openai");
  });

  it("the natural voice fails part way (37-a): the same", async () => {
    await handOff(NATURAL, "this_pc");
  });
});

describe("Settings › Voice: OpenAI voice", () => {
  const opts = [
    { value: "this_pc", label: "Natural voice on this PC (default)" },
    { value: "system", label: "This computer's own voice" },
    { value: CLOUD_VOICE_OPTION, label: "OpenAI voice (billed per use)" },
  ];

  it("is offered only once an OpenAI key is on Connections, and kept while it is the value", () => {
    expect(voiceBackendChoices(opts, false, "this_pc").map((o) => o.value)).toEqual(["this_pc", "system"]);
    expect(voiceBackendChoices(opts, null, "this_pc").map((o) => o.value)).toEqual(["this_pc", "system"]);
    expect(voiceBackendChoices(opts, true, "this_pc").map((o) => o.value)).toEqual(["this_pc", "system", "openai"]);
    expect(voiceBackendChoices(opts, false, "openai").map((o) => o.value)).toEqual(["this_pc", "system", "openai"]);
  });

  const def = {
    key: "voice_speak_backend",
    label: "Voice: how replies are read",
    group: "models",
    section: "Voice",
    type: "enum",
    help: "",
    options: opts,
    tier: "allow",
    floor_when: ["openai"],
  } as unknown as SchemaSetting;

  it("the row draws it only when the daemon says a key is saved", async () => {
    H.status = { openai_key: false };
    const { unmount } = render(<SettingRow def={def} value="this_pc" changed={false} onChange={() => {}} />);
    await settle();
    expect(screen.queryByRole("option", { name: "OpenAI voice (billed per use)" })).toBeNull();
    unmount();
    H.status = { openai_key: true };
    render(<SettingRow def={def} value="this_pc" changed={false} onChange={() => {}} />);
    await waitFor(() => expect(screen.getByRole("option", { name: "OpenAI voice (billed per use)" })).toBeTruthy());
  });

  it("the line says what OpenAI's voice reads and what stays on this PC", () => {
    const base: SpeakStatus = {
      available: true,
      engine: "openai",
      backend: "openai",
      why: "",
      words: "",
      download: { state: "ready", percent: 100, size: "about 108 MB", words: "" },
    };
    expect(naturalVoiceLine(base)).toContain("OpenAI's voice reads replies, billed per use by OpenAI.");
    expect(naturalVoiceLine(base)).toContain("The natural voice on this PC reads a Local only chat's replies");
    const none = { ...base, download: { ...base.download, state: "none" as const } };
    expect(naturalVoiceLine(none)).toContain("This computer's own voice reads a Local only chat's replies");
    const noKey = { ...base, engine: "system" as const, words: "OpenAI's voice needs an OpenAI key on Connections." };
    expect(naturalVoiceLine(noKey)).toBe(noKey.words);
  });
});

describe("the pages that read aloud", () => {
  it("the chat page and a run's page tell the hook their chat or run", () => {
    const chat = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8").replace(/\r\n/g, "\n");
    expect(chat).toContain("useTTS({ threadId, localOnly: localOnly || localOnlyUnread })");
    const run = readFileSync(join(__dirname, "..", "app", "sessions", "[id]", "page.tsx"), "utf-8").replace(
      /\r\n/g,
      "\n",
    );
    expect(run).toContain("useTTS({ sessionId: id })");
    // Every page that reads aloud passes its chat or run: no bare useTTS().
    expect(chat).not.toMatch(/useTTS\(\)/);
    expect(run).not.toMatch(/useTTS\(\)/);
  });
});
