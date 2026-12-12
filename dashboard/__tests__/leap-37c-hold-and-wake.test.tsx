/**
 * Hold to talk, and "Hey Jarvis" if you want it (next leaps 37-c, R5.30,
 * D-37.3): the page half. tests/test_leap37c_hold_key.py and
 * tests/test_leap37c_wake_word.py pin the desktop and Iron Jarvis halves.
 *
 * Driven on the REAL chat page (transport, dictation and the voice mocked,
 * as the 37-b test does; this harness is that file's, copied):
 *  - the talk key held DOWN (the desktop app's `quickAsk.held()` says yes):
 *    the strip says "let go to send", a pause NEVER sends and nothing-heard
 *    never closes the microphone; letting go (`quick-ask:stop-listening`)
 *    sends exactly what was said while it was down, once;
 *  - a tap (`quickAsk.onHold(false)`): the press-twice rule again, a pause sends;
 *  - Settings says what the desktop app really does: Hold to talk on, needing
 *    a talk key, or unable to start (then press twice); "Hey Jarvis"
 *    listening with its measured share of the processor, or paused and why;
 *    nothing while either is off.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";

const H = vi.hoisted(() => {
  class FakeApiError extends Error {
    status: number;
    constructor(message: string, status = 500) {
      super(message);
      this.status = status;
      this.name = "ApiError";
    }
  }
  class FakeStreamError extends FakeApiError {
    committed = false;
    offline = false;
    partial = "";
  }
  const listeners = new Set<() => void>();
  const stream = {
    bodies: [] as Record<string, unknown>[],
    release: null as null | ((r: Record<string, unknown>) => void),
    // Ends the stream with an error (a 404: an older daemon with no stream).
    fail: null as null | ((e: unknown) => void),
    aborts: 0,
  };
  // The page's ONE dictation engine, driven by the test.
  const dict = {
    supported: true,
    reason: null as string | null,
    engine: "server" as string | null,
    listening: false,
    processing: false,
    transcript: "",
    interim: "",
    error: null as string | null,
    starts: 0,
    stops: 0,
    resets: 0,
    version: 0,
  };
  const bump = () => {
    dict.version += 1;
    for (const l of [...listeners]) l();
  };
  return {
    FakeApiError,
    FakeStreamError,
    api: {
      posts: [] as { path: string; body: Record<string, unknown> }[],
      puts: [] as { path: string; body: Record<string, unknown> }[],
      getResponses: {} as Record<string, unknown>,
      // What a POST answers, by path ({} when not set).
      postResponses: {} as Record<string, unknown>,
    },
    stream,
    dict,
    listeners,
    bump,
    tts: {
      speak: vi.fn(),
      speakMore: vi.fn(),
      cancel: vi.fn(),
      resetStream: vi.fn(),
    },
    events: [] as { id: string; type: string; payload: Record<string, unknown> }[],
    // The app's daemon provider, when a test sets it (null: as outside it):
    // what /health said so far (null: not answered yet).
    daemon: null as null | { health: Record<string, unknown> | null },
  };
});

vi.mock("@/lib/api", () => ({
  ApiError: H.FakeApiError,
  API_BASE: "",
  ijToken: () => "",
  get: async (path: string) => {
    const r = H.api.getResponses[path];
    if (r === undefined) throw new H.FakeApiError(`unmocked GET ${path}`, 404);
    return r;
  },
  post: async (path: string, body: Record<string, unknown>) => {
    H.api.posts.push({ path, body });
    return H.api.postResponses[path] ?? {};
  },
  put: async (path: string, body: Record<string, unknown>) => {
    H.api.puts.push({ path, body });
    const m = /^\/chat\/threads\/(.+)$/.exec(path);
    return { id: m && m[1] !== "new" ? m[1] : "t1", title: "t" };
  },
  patch: async () => ({}),
  del: async () => ({}),
}));

vi.mock("@/lib/useChatStream", () => ({
  StreamError: H.FakeStreamError,
  useLiveText: (s: { text?: string }) => s?.text ?? "",
  useChatStream: () => ({
    streaming: false,
    text: "",
    tools: [],
    approval: null,
    mcpAsks: [],
    run: (body: Record<string, unknown>) => {
      H.stream.bodies.push(body);
      return new Promise<Record<string, unknown>>((res, rej) => {
        H.stream.release = res;
        H.stream.fail = rej;
      });
    },
    abort: () => {
      H.stream.aborts += 1;
    },
  }),
}));
vi.mock("@/lib/useEvents", () => ({ useEvents: () => ({ events: H.events, connected: false }) }));
vi.mock("@/lib/useRunStream", () => ({
  useRunStream: () => ({ text: "", tools: [], phase: null, active: false, start: () => {}, stop: () => {} }),
}));
vi.mock("@/lib/useDictation", async () => {
  const React = await import("react");
  const subscribe = (cb: () => void) => {
    H.listeners.add(cb);
    return () => {
      H.listeners.delete(cb);
    };
  };
  const start = () => {
    H.dict.starts += 1;
    H.dict.listening = true;
    H.bump();
  };
  // The offline engine drops the words still being heard when it stops.
  const stop = () => {
    H.dict.stops += 1;
    H.dict.listening = false;
    H.dict.interim = "";
    H.bump();
  };
  const reset = () => {
    H.dict.resets += 1;
    H.dict.transcript = "";
    H.dict.interim = "";
    H.bump();
  };
  return {
    useDictation: () => {
      React.useSyncExternalStore(subscribe, () => H.dict.version);
      const d = H.dict;
      return {
        supported: d.supported, reason: d.reason, engine: d.engine, listening: d.listening,
        processing: d.processing, transcript: d.transcript, interim: d.interim, error: d.error,
        start, stop, reset,
      };
    },
  };
});
vi.mock("@/lib/useTTS", () => ({
  // Voice replies are OFF: only a forced turn is read aloud.
  useTTS: () => ({
    supported: true, enabled: false, speaking: false, engine: "system", note: null,
    enable: () => {}, disable: () => {}, toggle: () => {}, clearNote: () => {},
    speak: H.tts.speak, resetStream: H.tts.resetStream, speakMore: H.tts.speakMore, cancel: H.tts.cancel,
  }),
}));
vi.mock("@/lib/daemon", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/daemon")>();
  return {
    ...actual,
    useDaemon: () => {
      const base = actual.useDaemon();
      return H.daemon ? { ...base, provided: true, health: H.daemon.health as unknown as typeof base.health } : base;
    },
  };
});
vi.mock("@/lib/useProviderHealth", () => ({
  useProviderHealth: () => ({ byProvider: {}, defaultProvider: "", loading: false, stale: false, refresh: () => {} }),
}));
vi.mock("react-markdown", () => ({ default: ({ children }: { children?: string }) => <div>{children}</div> }));
vi.mock("remark-gfm", () => ({ default: () => {} }));

import ChatPage from "@/app/chat/page";
import { resetViewMemory } from "@/lib/chatSurface";
import { QUICK_LISTEN_IDLE_MS, QUICK_LISTEN_SETTLE_MS, useQuickListen, type ListenDictation } from "@/lib/quickListen";
import {
  TALK_HOLD_SETTING,
  WAKE_BROWSER_WORDS,
  WAKE_WORD_SETTING,
  cpuWords,
  holdWords,
  voiceSwitchesOf,
  wakeWords,
} from "@/lib/voiceSwitches";
import { TalkKeyLine, namesTalkHold } from "@/components/settings/TalkKeyLine";
import { VoiceSectionLines, WAKE_LINE_POLL_MS, WakeWordLine, namesWakeWord } from "@/components/settings/WakeWordLine";
import { SECTION_LINES } from "@/components/settings/SettingsHome";

type Cb = () => void;
type HoldCb = (down: boolean) => void;
type Bridge = {
  isDesktop: boolean;
  quickAsk?: Record<string, unknown>;
  popout?: Record<string, unknown>;
  shell?: Record<string, unknown>;
  talkKey?: Record<string, unknown>;
  voiceSwitches?: Record<string, unknown>;
};
const W = window as unknown as { ironjarvis?: Bridge };

let listening: ReturnType<typeof vi.fn>;
let heldAnswer: unknown;
let heard: { listen: Cb[]; stop: Cb[]; micOff: Cb[]; hold: HoldCb[] };

const LISTEN_URL = "/chat?new=1&compact=1&popout=1&listen=1";

function setDict(patch: Partial<typeof H.dict>) {
  act(() => {
    Object.assign(H.dict, patch);
    H.bump();
  });
}
const press = (which: "listen" | "stop" | "micOff") =>
  act(() => {
    for (const cb of heard[which]) cb();
  });
const letGoAfterTap = () =>
  act(() => {
    for (const cb of heard.hold) cb(false);
  });
const lastReport = () => listening.mock.calls.at(-1)?.[0];
const sentWords = (i = 0) => (H.stream.bodies[i].messages as { role: string; content: string }[]).at(-1);
const elapse = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

beforeEach(() => {
  H.api.posts.length = 0;
  H.api.puts.length = 0;
  H.api.postResponses = {};
  H.stream.bodies.length = 0;
  H.stream.release = null;
  H.stream.fail = null;
  H.stream.aborts = 0;
  H.events.length = 0;
  H.daemon = null;
  Object.assign(H.dict, {
    supported: true, reason: null, engine: "server", listening: false, processing: false,
    transcript: "", interim: "", error: null, starts: 0, stops: 0, resets: 0,
  });
  H.api.getResponses = {
    "/models": { models: [] },
    "/chat/personas": { personas: [] },
    "/chat/threads": { threads: [] },
    "/settings": { settings: {} },
    "/projects": { projects: [] },
    "/agents/mentionable": { agents: [] },
    "/skills": { skills: [] },
    "/workflows": { workflows: [] },
    "/tools": { tools: [] },
    "/undo?session_id=chat": { actions: [] },
    "/chat/approvals/pending": { approvals: [] },
  };
  listening = vi.fn(async () => true);
  heldAnswer = true;
  heard = { listen: [], stop: [], micOff: [], hold: [] };
  const hear = <T,>(k: keyof typeof heard) => (cb: T) => {
    (heard[k] as T[]).push(cb);
    return () => {
      (heard[k] as T[]) = (heard[k] as T[]).filter((f) => f !== cb);
    };
  };
  W.ironjarvis = {
    isDesktop: true,
    quickAsk: {
      take: async () => "",
      isAnswerWindow: true,
      toMain: async () => ({ ok: true }),
      hide: async () => true,
      onFocus: () => () => {},
      listening,
      onListen: hear<Cb>("listen"),
      onStopListening: hear<Cb>("stop"),
      onMicOff: hear<Cb>("micOff"),
      // 37-c: the talk key held down, and a tap that let go.
      held: vi.fn(async () => heldAnswer),
      onHold: hear<HoldCb>("hold"),
    },
    popout: { isPopout: true, path: "/chat", open: async () => null, list: async () => [], focus: async () => null, close: async () => null },
  };
  window.localStorage.clear();
  window.sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete W.ironjarvis;
  resetViewMemory();
  window.history.replaceState({}, "", "/chat");
});

async function heldNow() {
  await waitFor(() => expect(H.dict.starts).toBe(1));
  await waitFor(() => expect(lastReport()).toEqual({ active: true, mic: true }));
  const strip = await screen.findByTestId("quick-listen-strip");
  await waitFor(() => expect(strip.textContent).toContain("listening… let go to send"));
}

describe("Hold to talk: talk while the key is down, let go to send (37-c)", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  it("held: a pause never sends, and letting go sends exactly what was said while it was down, once", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await heldNow();
    // Words, then a pause far longer than the pause that sends: nothing sent.
    setDict({ transcript: "book a table for four" });
    await elapse(5000);
    expect(H.stream.bodies).toHaveLength(0);
    // Quiet past the time that closes a silent microphone: still listening.
    await elapse(QUICK_LISTEN_IDLE_MS + 2000);
    expect(H.stream.bodies).toHaveLength(0);
    expect(H.dict.listening).toBe(true);
    expect(H.dict.stops).toBe(0);
    // More words, still being heard as the key goes up.
    setDict({ interim: "at eight tonight" });
    press("stop"); // the desktop app: the key went up
    expect(H.dict.stops).toBe(1);
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(sentWords()).toEqual({ role: "user", content: "book a table for four at eight tonight" });
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    await elapse(QUICK_LISTEN_SETTLE_MS + 2000);
    expect(H.stream.bodies).toHaveLength(1);
  });

  it("a tap that let go: a pause sends again, as the talk key always has", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await heldNow();
    letGoAfterTap();
    const strip = screen.getByTestId("quick-listen-strip");
    await waitFor(() => expect(strip.textContent).toContain("listening… pause or press again to send"));
    setDict({ transcript: "what is on my list today" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(sentWords()).toEqual({ role: "user", content: "what is on my list today" });
  });

  it("a press that is not held (or an older desktop app) sends on a pause as before", async () => {
    heldAnswer = false;
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await waitFor(() => expect(lastReport()).toEqual({ active: true, mic: true }));
    const strip = await screen.findByTestId("quick-listen-strip");
    expect(strip.textContent).toContain("listening… pause or press again to send");
    setDict({ transcript: "set a timer" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
  });
});

function dictation(patch: Partial<ListenDictation> = {}): ListenDictation {
  return {
    supported: true, reason: null, listening: false, processing: false, interim: "", transcript: "",
    error: null, start: vi.fn(), stop: vi.fn(), reset: vi.fn(), ...patch,
  };
}

describe("useQuickListen: held", () => {
  function rig(d0: ListenDictation) {
    const o = { hush: vi.fn(), onStart: vi.fn(), keepWords: vi.fn(), sendHeard: vi.fn(), onHidden: vi.fn() };
    const r = renderHook(({ d }) => useQuickListen({ compact: true, dictation: d, ...o }), {
      initialProps: { d: d0 },
    });
    return { ...r, ...o };
  }
  const flush = () =>
    act(async () => {
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
    });

  it("asked once at the press; a tap's let-go clears it; the press's end clears it", async () => {
    vi.useFakeTimers();
    const d = dictation();
    const r = rig(d);
    expect(r.result.current.held).toBe(false);
    act(() => r.result.current.start());
    await flush();
    expect(r.result.current.held).toBe(true);
    expect((W.ironjarvis!.quickAsk!.held as ReturnType<typeof vi.fn>).mock.calls.length).toBe(1);
    // Held: silence never closes the microphone.
    r.rerender({ d: { ...d, listening: true } });
    act(() => void vi.advanceTimersByTime(QUICK_LISTEN_IDLE_MS + 10));
    expect(d.stop).not.toHaveBeenCalled();
    expect(r.result.current.active).toBe(true);
    // The key let go after a tap: silence closes it again.
    act(() => {
      for (const cb of heard.hold) cb(false);
    });
    expect(r.result.current.held).toBe(false);
    act(() => void vi.advanceTimersByTime(QUICK_LISTEN_IDLE_MS + 10));
    expect(d.stop).toHaveBeenCalledTimes(1);
    expect(r.result.current.active).toBe(false);
  });

  it("an answer that arrives after the press ended never marks the next one held", async () => {
    vi.useFakeTimers();
    let answer: (v: unknown) => void = () => {};
    W.ironjarvis!.quickAsk!.held = vi.fn(() => new Promise((res) => (answer = res)));
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    act(() => r.result.current.cancel());
    await act(async () => {
      answer(true);
      await Promise.resolve();
    });
    expect(r.result.current.held).toBe(false);
  });
});

describe("the chat page's own wiring", () => {
  it("the pause-send is armed only while the key is not held", () => {
    const src = readFileSync(join(__dirname, "..", "app", "chat", "page.tsx"), "utf-8");
    expect(src).toMatch(/\(voiceMode \|\| quickListen\.active\) &&\s*!quickListen\.held &&/);
    expect(src).toContain('" let go to send"');
  });
});

// ---------------------------------------------------------------------------
// Settings says what the desktop app really does
// ---------------------------------------------------------------------------

const SHELL = {
  hotkeys: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: "Ctrl+Alt+Space" },
  preferred: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: "Ctrl+Alt+Space" },
  talkKey: { choice: "ctrl+alt+space", taken: false },
};

function withShell(state: Record<string, unknown>, refreshed: unknown = null) {
  const getState = vi.fn(async () => state);
  const refresh = vi.fn(async () => refreshed ?? state);
  W.ironjarvis = { ...W.ironjarvis!, shell: { getState }, voiceSwitches: { refresh } };
  return { getState, refresh };
}

describe("Settings › Desktop app: Hold to talk, as the desktop app holds it", () => {
  it("on and started, needing a talk key, or unable to start (then press twice); nothing while off", async () => {
    withShell({ ...SHELL, talkHold: { on: true, live: false, why: "failed" } });
    const view = render(<TalkKeyLine />);
    const line = await screen.findByTestId("talk-hold-line");
    expect(line.textContent).toBe(
      "Hold to talk could not start on this PC, so the talk key works by pressing it twice: once to talk, again to send.",
    );
    view.unmount();
    withShell({ ...SHELL, talkHold: { on: true, live: true, why: null } });
    const v2 = render(<TalkKeyLine />);
    expect((await screen.findByTestId("talk-hold-line")).textContent).toBe(
      "Hold to talk is on: hold the talk key, talk, and let go to send.",
    );
    v2.unmount();
    withShell({ ...SHELL, talkHold: { on: false, live: false, why: null } });
    render(<TalkKeyLine />);
    await screen.findByTestId("talk-key-line");
    expect(screen.queryByTestId("talk-hold-line")).toBeNull();
  });

  it("a desktop where a held key cannot be heard (Linux Wayland) says pressing twice is how the key works", async () => {
    withShell({ ...SHELL, talkHold: { on: true, live: false, why: "unsupported" } });
    render(<TalkKeyLine />);
    expect((await screen.findByTestId("talk-hold-line")).textContent).toBe(
      "Hold to talk does not work on this desktop yet: it cannot hear a held key here. The talk key works by pressing it twice: once to talk, again to send.",
    );
  });

  it("a change to its row asks the desktop app again", async () => {
    const { refresh } = withShell(
      { ...SHELL, talkHold: { on: false, live: false, why: null } },
      { talkHold: { on: true, live: false, why: "no-key" }, wakeWord: { on: false, listening: false, why: null } },
    );
    const { rerender } = render(<TalkKeyLine />);
    await screen.findByTestId("talk-key-line");
    expect(refresh).not.toHaveBeenCalled();
    expect(namesTalkHold({ keys: ["voice_reply"] })).toBe(false);
    H.events.unshift({ id: "h1", type: "config.changed", payload: { keys: [TALK_HOLD_SETTING] } });
    rerender(<TalkKeyLine />);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect((await screen.findByTestId("talk-hold-line")).textContent).toBe(
      "Hold to talk needs a talk key: pick one above.",
    );
  });
});

describe('Settings › Voice: "Hey Jarvis", as it really is', () => {
  it("is drawn in the Voice section, after the natural voice", () => {
    expect(SECTION_LINES.Voice).toBe(VoiceSectionLines);
  });

  it("listening, with the processor share measured: the speech model's and the listening window's, added", async () => {
    withShell({ ...SHELL, wakeWord: { on: true, listening: true, why: null, cpu: 0.2 } });
    H.api.getResponses["/voice/wake/status"] = {
      on: true, paused: "", listening: true, cpu_percent: 0.42, measured_seconds: 60,
    };
    const v1 = render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      'Listening for "Hey Jarvis". The speech model and the hidden window that holds the microphone take about 0.6% of this PC\'s processor.',
    );
    v1.unmount();
    // The listening window not measured yet: the speech model's share alone
    // is never shown as what listening takes.
    withShell({ ...SHELL, wakeWord: { on: true, listening: true, why: null } });
    render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      'Listening for "Hey Jarvis". Its share of this PC\'s processor shows here within half a minute.',
    );
  });

  it("paused and why: locked, battery, Emergency stop", async () => {
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 };
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: "locked" } });
    const v1 = render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe("Paused while this PC is locked.");
    v1.unmount();
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: "battery" } });
    const v2 = render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe("Paused: this PC is on battery below 20%.");
    v2.unmount();
    // Iron Jarvis's own word wins: Emergency stop.
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "emergency_stop", listening: false, cpu_percent: null, measured_seconds: 0 };
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: null } });
    render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe("Paused while Emergency stop is on.");
  });

  it("a system whose lock the desktop app cannot hear (Linux): never listening, and it says so", async () => {
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 };
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: "unsupported" } });
    render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      "Not available on this system yet: the desktop app cannot tell here when the PC is locked, so it never listens.",
    );
  });

  it("after the listening window's third crash: stopped, never 'Listening' from a socket Iron Jarvis still counts", async () => {
    // Iron Jarvis's status may still count a socket; the desktop app's word
    // (no microphone open) is what the line says.
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "", listening: true, cpu_percent: 0.3, measured_seconds: 60 };
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: "failed" } });
    const v1 = render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      "Stopped: listening stopped working three times in a row. Turn this off and on again to try once more.",
    );
    v1.unmount();
    withShell({ ...SHELL, wakeWord: { on: true, listening: false, why: null } });
    render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      'Turning on "Hey Jarvis": the desktop app picks it up within about 15 seconds.',
    );
  });

  it("nothing while it is off; a change to its row or to Emergency stop asks again", async () => {
    H.api.getResponses["/voice/wake/status"] = { on: false, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 };
    const { refresh, getState } = withShell(
      { ...SHELL, wakeWord: { on: false, listening: false, why: null } },
      { talkHold: null, wakeWord: { on: true, listening: false, why: null } },
    );
    const { rerender } = render(<WakeWordLine />);
    // The line has read the desktop app (its last read) and drawn nothing.
    await waitFor(() => expect(getState).toHaveBeenCalledTimes(1));
    await act(async () => {
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
    });
    expect(screen.queryByTestId("wake-word-line")).toBeNull();
    expect(namesWakeWord({ keys: ["voice_reply"] })).toBe(false);
    expect(namesWakeWord({ keys: ["autonomy_kill_switch"] })).toBe(true);
    H.events.unshift({ id: "w1", type: "config.changed", payload: { keys: [WAKE_WORD_SETTING] } });
    rerender(<WakeWordLine />);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(
      'Turning on "Hey Jarvis": the desktop app picks it up within about 15 seconds.',
    );
  });

  it("read again every 15 seconds only while it is on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "", listening: true, cpu_percent: 1.26, measured_seconds: 60 };
    const { getState } = withShell({ ...SHELL, wakeWord: { on: true, listening: true, why: null } });
    render(<WakeWordLine />);
    await screen.findByTestId("wake-word-line");
    const reads = getState.mock.calls.length;
    await elapse(WAKE_LINE_POLL_MS + 10);
    await waitFor(() => expect(getState.mock.calls.length).toBe(reads + 1));
    cleanup();
    const off = withShell({ ...SHELL, wakeWord: { on: false, listening: false, why: null } });
    H.api.getResponses["/voice/wake/status"] = { on: false, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 };
    render(<WakeWordLine />);
    await waitFor(() => expect(off.getState).toHaveBeenCalledTimes(1));
    await elapse(WAKE_LINE_POLL_MS * 3);
    expect(off.getState).toHaveBeenCalledTimes(1);
  });

  it("in a browser, an on setting says it belongs to the desktop app", async () => {
    delete W.ironjarvis;
    H.api.getResponses["/voice/wake/status"] = { on: true, paused: "", listening: false, cpu_percent: null, measured_seconds: 0 };
    render(<WakeWordLine />);
    expect((await screen.findByTestId("wake-word-line")).textContent).toBe(WAKE_BROWSER_WORDS);
  });
});

describe("the pure parts", () => {
  it("voiceSwitchesOf refuses junk and an older desktop app", () => {
    expect(voiceSwitchesOf(null)).toEqual({ talkHold: null, wakeWord: null });
    expect(voiceSwitchesOf({ talkKey: {} })).toEqual({ talkHold: null, wakeWord: null });
    expect(voiceSwitchesOf({ talkHold: { on: "yes", live: 1, why: "nonsense" }, wakeWord: { on: true, why: "<b>" } })).toEqual({
      talkHold: { on: false, live: false, why: null },
      wakeWord: { on: true, listening: false, why: null, cpu: null },
    });
    // The listening window's share: a number of zero or more, else none.
    expect(voiceSwitchesOf({ wakeWord: { on: true, listening: true, cpu: 0.25 } }).wakeWord?.cpu).toBe(0.25);
    for (const cpu of [-1, "1", Number.NaN, Infinity, null, undefined]) {
      expect(voiceSwitchesOf({ wakeWord: { on: true, listening: true, cpu } }).wakeWord?.cpu).toBeNull();
    }
  });

  it("holdWords: nothing while off, and never says on unless it started", () => {
    expect(holdWords(null)).toBeNull();
    expect(holdWords({ on: false, live: false, why: null })).toBeNull();
    expect(holdWords({ on: true, live: false, why: null })).toContain("within about 15 seconds");
    expect(holdWords({ on: true, live: false, why: "unsupported" })).toContain("pressing it twice");
    expect(voiceSwitchesOf({ talkHold: { on: true, live: false, why: "unsupported" } }).talkHold?.why).toBe("unsupported");
  });

  it("cpuWords and wakeWords", () => {
    expect(cpuWords(null)).toBeNull();
    expect(cpuWords(0.04)).toBe("less than 0.1%");
    expect(cpuWords(0.42)).toBe("about 0.4%");
    expect(cpuWords(12.6)).toBe("about 13%");
    expect(wakeWords(null, null)).toBeNull();
    expect(wakeWords({ on: true, listening: true, why: null, cpu: 0.2 }, null)).toContain("shows here within half a minute");
    expect(wakeWords({ on: true, listening: false, why: "no-mic", cpu: null }, null)).toContain("the microphone could not open");
    // The desktop app's word on the microphone wins over Iron Jarvis's count.
    const counted = { on: true, paused: "", listening: true, cpu_percent: 0.3, measured_seconds: 60 };
    expect(wakeWords({ on: true, listening: false, why: null, cpu: null }, counted)).toContain("Turning on");
    // What is shown is the two measured parts, added, and the words say what they are.
    expect(wakeWords({ on: true, listening: true, why: null, cpu: 0.1 }, counted)).toBe(
      'Listening for "Hey Jarvis". The speech model and the hidden window that holds the microphone take about 0.4% of this PC\'s processor.',
    );
    expect(wakeWords({ on: true, listening: true, why: null, cpu: 0 }, { ...counted, cpu_percent: 0.04 })).toContain("less than 0.1%");
    // Only one part measured: no share is shown as the whole.
    expect(wakeWords({ on: true, listening: true, why: null, cpu: null }, counted)).toContain("within half a minute");
    expect(wakeWords({ on: true, listening: true, why: null, cpu: 0.1 }, { ...counted, cpu_percent: null })).toContain(
      "within half a minute",
    );
    // An older desktop app that does not say: the speech model's share, said as that.
    expect(wakeWords(null, counted)).toBe('Listening for "Hey Jarvis". The speech model takes about 0.3% of this PC\'s processor.');
    for (const why of ["unsupported", "failed"] as const) {
      expect(voiceSwitchesOf({ wakeWord: { on: true, listening: false, why } }).wakeWord?.why).toBe(why);
      expect(wakeWords({ on: true, listening: false, why, cpu: null }, counted)).not.toContain("Listening");
    }
  });
});
