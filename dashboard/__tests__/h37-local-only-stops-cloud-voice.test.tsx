/**
 * H-37 part F (37-d): the switch turned to Local only WHILE OpenAI's voice
 * reads a reply of that chat. The sentences already asked for wait in the
 * daemon's queue, and the page's save of the switch may come after they
 * reach the front: the page posts Stop for that reading at once (the daemon
 * drops what it holds of it), stops the sound, and this PC's voice reads
 * what was not finished, the one being said from its start. Nothing more
 * asks for OpenAI's voice; the line says why.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";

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
import { type AudioCtxLike } from "@/lib/naturalVoice";
import { useTTS, type TTSContext } from "@/lib/useTTS";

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
const OPENAI_NATURAL_BACK = { available: true, engine: "openai", why: "", words: "", fallback: "this_pc", kept_here: KEPT_NATURAL };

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

describe("Local only turned on while OpenAI's voice reads", () => {
  it("posts Stop for the reading, stops the sound and this PC's voice reads the rest", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result, rerender } = renderHook((ctx: TTSContext) => useTTS(ctx), {
      initialProps: { threadId: "t1", localOnly: false },
    });
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("First one. Second one. Third one."));
    await waitFor(() => expect(played()).toEqual(["openai:First one."]));
    const asked = speakAsked().filter((c) => c.body.engine === "openai");
    expect(asked.length).toBeGreaterThan(1); // the next ones are already in the daemon's hands
    const reply = asked[0].body.reply;
    const before = speakAsked().length;

    rerender({ threadId: "t1", localOnly: true });

    const stops = fetchCalls.filter((c) => c.url === "http://d/voice/speak/stop");
    expect(stops.map((c) => c.body.reply)).toContain(reply);
    expect(sources[0].stopped).toBe(true);
    await waitFor(() => expect(played()).toContain("this_pc:First one."));
    const after = speakAsked().slice(before);
    expect(after.length).toBeGreaterThan(0);
    expect(after.every((c) => c.body.engine === "this_pc" && c.body.local_only === true)).toBe(true);
    expect(after.map((c) => c.body.text)).toEqual(expect.arrayContaining(["First one.", "Second one."]));
    expect(result.current.note).toBe(KEPT_NATURAL);
    expect(result.current.engine).toBe("this_pc");
    // The next reply of the chat stays here.
    act(() => result.current.speak("A new reply."));
    await settle();
    expect(speakAsked().slice(before).some((c) => c.body.engine === "openai")).toBe(false);
  });

  it("the control: the switch left off, OpenAI's voice reads on and nothing is stopped", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result, rerender } = renderHook((ctx: TTSContext) => useTTS(ctx), {
      initialProps: { threadId: "t1", localOnly: false },
    });
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    act(() => result.current.speak("First one. Second one."));
    await waitFor(() => expect(played()).toEqual(["openai:First one."]));
    rerender({ threadId: "t1", localOnly: false });
    await settle();
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop")).toBe(false);
    expect(sources[0].stopped).toBe(false);
    expect(speakAsked().every((c) => c.body.engine === "openai")).toBe(true);
  });

  it("nothing reading: turning the switch on posts no Stop", async () => {
    H.status = OPENAI_NATURAL_BACK;
    const { result, rerender } = renderHook((ctx: TTSContext) => useTTS(ctx), {
      initialProps: { threadId: "t1", localOnly: false },
    });
    await waitFor(() => expect(result.current.engine).toBe("openai"));
    rerender({ threadId: "t1", localOnly: true });
    await settle();
    expect(fetchCalls.some((c) => c.url === "http://d/voice/speak/stop")).toBe(false);
    expect(result.current.note).toBeNull();
  });
});
