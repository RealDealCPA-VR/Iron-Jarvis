/**
 * Talk to it from any program (next leaps 37-b, R4.9, D-37.2): the page half.
 *
 * The talk key opens Quick Ask's answer window on
 * `/chat?new=1&compact=1&popout=1&listen=1` (desktop/main.js
 * `pressTalkKey`; tests/test_leap37b_talk_key.py pins the desktop half).
 * Driven on the REAL chat page (transport, dictation and the voice mocked,
 * as the 36-a test does):
 *  - `?listen=1` in the answer window opens the microphone at once, with the
 *    strip's red dot, a microphone icon and the word listening (never colour
 *    alone); anywhere else it never does;
 *  - a pause sends what was heard (the Voice Chat rule) and the microphone
 *    STOPS on that send; the second press (`quick-ask:stop-listening`) keeps
 *    the words still being heard, stops the microphone and sends once;
 *  - Esc stops the microphone, sends nothing and leaves the window open;
 *    the window hidden (`quick-ask:mic-off`) stops it too;
 *  - the page tells the desktop app `{active, mic}` (the tray's sign);
 *  - the reply to THAT turn is read aloud with voice off, that turn only,
 *    on both lanes, and so is the reply of an agent run that turn handed
 *    off (unless the window was closed meanwhile);
 *  - the hook's own caps (nothing heard, the longest listen, a microphone
 *    that cannot open) and the real `useTTS` reading a forced turn;
 *  - the talk key is offered ONCE (nothing held until "Turn on the talk
 *    key"), Settings says what the desktop app really holds, Help lists it.
 */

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
import {
  NOTHING_HEARD_WORDS,
  QUICK_LISTEN_IDLE_MS,
  QUICK_LISTEN_MAX_MS,
  QUICK_LISTEN_SETTLE_MS,
  SPOKEN_TURN_TTL_MS,
  isSpokenTurn,
  micUnavailableWords,
  useQuickListen,
  wantsListen,
  type ListenDictation,
} from "@/lib/quickListen";
import {
  TALK_KEY_OFFERED,
  TALK_SHORTCUT_SETTING,
  TALK_KEY_SUGGESTED,
  talkKeyOf,
  talkKeyWords,
} from "@/lib/talkKey";
import { TALK_KEY_OFFER_LINE, TalkKeyOffer } from "@/components/chat/TalkKeyOffer";
import { TALK_KEY_BROWSER_WORDS, TalkKeyLine, namesTalkKey } from "@/components/settings/TalkKeyLine";
import { SECTION_LINES } from "@/components/settings/SettingsHome";
import { hotkeyLines } from "@/components/help/GlobalHotkeys";
import { hotkeysOf } from "@/lib/desktopShell";
import { READ_ALOUD_STORAGE_KEY } from "@/lib/deviceSettings";

type Cb = () => void;
type QuickBridge = Record<string, unknown>;
type Bridge = {
  isDesktop: boolean;
  quickAsk?: QuickBridge;
  popout?: Record<string, unknown>;
  shell?: Record<string, unknown>;
  talkKey?: Record<string, unknown>;
};
const W = window as unknown as { ironjarvis?: Bridge };

let hide: ReturnType<typeof vi.fn>;
let listening: ReturnType<typeof vi.fn>;
let heard: { listen: Cb[]; stop: Cb[]; micOff: Cb[] };

const LISTEN_URL = "/chat?new=1&compact=1&popout=1&listen=1";
const COMPACT_URL = "/chat?new=1&compact=1&popout=1";

function setDict(patch: Partial<typeof H.dict>) {
  act(() => {
    Object.assign(H.dict, patch);
    H.bump();
  });
}
const press = (which: keyof typeof heard) =>
  act(() => {
    for (const cb of heard[which]) cb();
  });
const lastReport = () => listening.mock.calls.at(-1)?.[0];
const sentWords = (i = 0) => (H.stream.bodies[i].messages as { role: string; content: string }[]).at(-1);
/** Let `ms` pass on the page's own (fake) clock: every timer due by then
 *  fires, so a "nothing more happened" check really waited that long. Needs
 *  `vi.useFakeTimers({ shouldAdvanceTime: true })` (waitFor still runs). */
const elapse = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
/** Let the promises already started settle (no clock involved). */
const settle = () =>
  act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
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
  hide = vi.fn(async () => true);
  listening = vi.fn(async () => true);
  heard = { listen: [], stop: [], micOff: [] };
  const hear = (k: keyof typeof heard) => (cb: Cb) => {
    heard[k].push(cb);
    return () => {
      heard[k] = heard[k].filter((f) => f !== cb);
    };
  };
  W.ironjarvis = {
    isDesktop: true,
    quickAsk: {
      take: async () => "",
      isAnswerWindow: true,
      toMain: async () => ({ ok: true }),
      hide,
      onFocus: () => () => {},
      listening,
      onListen: hear("listen"),
      onStopListening: hear("stop"),
      onMicOff: hear("micOff"),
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

const box = () => screen.getByTestId("chat-composer").querySelector("textarea") as HTMLTextAreaElement;

async function listeningNow() {
  await waitFor(() => expect(H.dict.starts).toBe(1));
  await waitFor(() => expect(lastReport()).toEqual({ active: true, mic: true }));
}

describe("the talk key opens Quick Ask listening (37-b)", () => {
  // The page's own clock is faked (it still moves with real time, so waitFor
  // runs): "nothing more happened" is checked by moving it, never a sleep.
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  it("?listen=1 in the answer window opens the microphone at once, with a sign in words, and a reload never listens", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    // The reply being read aloud stops first: the microphone must not hear it.
    expect(H.tts.cancel).toHaveBeenCalled();
    const strip = await screen.findByTestId("quick-listen-strip");
    expect(strip.textContent).toContain("listening… pause or press again to send");
    // An icon too, never the dot's colour alone.
    expect(strip.querySelector("svg")).not.toBeNull();
    expect(window.location.search).not.toContain("listen=");
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("a pause sends what was heard, once, and the microphone STOPS on that send", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ interim: "what is on my" });
    await elapse(450);
    expect(H.stream.bodies).toHaveLength(0); // still talking: no send
    setDict({ interim: "", transcript: "what is on my list today" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(sentWords()).toEqual({ role: "user", content: "what is on my list today" });
    expect(H.dict.stops).toBe(1);
    expect(H.dict.listening).toBe(false);
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    await waitFor(() => expect(screen.queryByTestId("quick-listen-strip")).toBeNull());
    await elapse(450);
    expect(H.stream.bodies).toHaveLength(1);
  });

  it("the reply to that turn is read aloud with voice off; the next typed turn is not, same words or not", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ transcript: "say something short" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await act(async () => {
      H.stream.release!({ reply: "Here is something short." });
    });
    await screen.findByText("Here is something short.");
    await waitFor(() => expect(H.tts.speakMore).toHaveBeenCalledWith("Here is something short.", true, true));
    const readBefore = H.tts.speakMore.mock.calls.length;
    // A turn typed afterwards follows "Read replies aloud" (off): silent,
    // even with the very same words.
    fireEvent.change(box(), { target: { value: "say something short" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(2));
    await act(async () => {
      H.stream.release!({ reply: "One more answer." });
    });
    await screen.findByText("One more answer.");
    await elapse(20);
    expect(H.tts.speakMore.mock.calls.length).toBe(readBefore);
    expect(H.tts.speak.mock.calls.every((c) => c[1] !== true)).toBe(true);
  });

  it("the second press keeps the words still being heard, stops the microphone and sends them once", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ interim: "remind me to water the plants" });
    press("stop");
    expect(H.dict.stops).toBe(1);
    expect(H.dict.listening).toBe(false);
    await screen.findByText("sending what you said…");
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(sentWords()).toEqual({ role: "user", content: "remind me to water the plants" });
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    await elapse(QUICK_LISTEN_SETTLE_MS + 400);
    expect(H.stream.bodies).toHaveLength(1);
    // Its reply is read aloud too.
    await act(async () => {
      H.stream.release!({ reply: "I will remind you." });
    });
    await waitFor(() => expect(H.tts.speakMore).toHaveBeenCalledWith("I will remind you.", true, true));
  });

  it("Esc stops the microphone, sends nothing, and the window stays", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ interim: "never mind" });
    // Esc in the box: taken (marked, so nothing else acts on it) and it goes
    // no further than the microphone.
    const later = vi.fn();
    window.addEventListener("keydown", later);
    const esc = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    act(() => void box().dispatchEvent(esc));
    window.removeEventListener("keydown", later);
    expect(esc.defaultPrevented).toBe(true);
    expect(later).not.toHaveBeenCalled();
    expect(H.dict.stops).toBe(1);
    expect(hide).not.toHaveBeenCalled();
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    await waitFor(() => expect(screen.queryByTestId("quick-listen-strip")).toBeNull());
    await elapse(QUICK_LISTEN_SETTLE_MS + 400);
    expect(H.stream.bodies).toHaveLength(0);
    expect(box().value).toBe("");
    // The next Esc, with nothing listening, hides the window as before.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(hide).toHaveBeenCalledTimes(1);
  });

  it("the window hidden while listening stops the microphone and sends nothing", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ interim: "half a thought" });
    press("micOff");
    expect(H.dict.stops).toBe(1);
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    await elapse(QUICK_LISTEN_SETTLE_MS + 400);
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("closing the window stops the talk key's reading of its reply (voice off)", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ transcript: "read me the whole list" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await act(async () => {
      H.stream.release!({ reply: "Here is the whole list, read slowly." });
    });
    await waitFor(() => expect(H.tts.speakMore).toHaveBeenCalledWith("Here is the whole list, read slowly.", true, true));
    const cancels = H.tts.cancel.mock.calls.length;
    // Its close button hides the window: the reading stops with it.
    press("micOff");
    expect(H.tts.cancel).toHaveBeenCalledTimes(cancels + 1);
  });

  it("hidden after the second press: what was heard is still sent, and its reply is not read aloud", async () => {
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await listeningNow();
    setDict({ interim: "remind me at noon" });
    press("stop");
    press("micOff");
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    expect(sentWords()).toEqual({ role: "user", content: "remind me at noon" });
    await act(async () => {
      H.stream.release!({ reply: "Noon it is." });
    });
    // The text is drawn after the reply's last words went to the voice.
    await screen.findByText("Noon it is.");
    expect(H.tts.speakMore).not.toHaveBeenCalled();
    expect(H.tts.speak.mock.calls.every((c) => c[1] !== true)).toBe(true);
  });

  // A turn the chat hands to an agent run (the stream's `escalate`): the
  // run "s1" is still running until `finish()` ends it with `summary`, its
  // reply either written into the chat by the daemon (`daemonLine`) or
  // composed here (the chat read fails, as from an older daemon).
  function agentRun(summary: string, daemonLine: boolean) {
    H.api.postResponses["/sessions"] = { id: "s1", status: "running" };
    H.api.getResponses["/sessions/s1?transcript=0"] = { session: { id: "s1", status: "running" } };
    return () => {
      H.api.getResponses["/sessions/s1?transcript=0"] = { session: { id: "s1", status: "completed", summary } };
      if (daemonLine) {
        const asked = H.stream.bodies[H.stream.bodies.length - 1].messages as { role: string; content: string }[];
        H.api.getResponses["/chat/threads/t1"] = {
          id: "t1",
          title: "t",
          messages: [...asked, { role: "assistant", content: summary, sessionId: "s1" }],
        };
      }
    };
  }
  const handOff = async () => {
    await act(async () => {
      H.stream.release!({ reply: "", escalate: true, escalateReason: "this one needs the full agent" });
    });
    await waitFor(() => expect(H.api.posts.some((p) => p.path === "/sessions")).toBe(true));
  };

  it.each([
    ["written into the chat by the daemon", true],
    ["composed on the page", false],
  ])("handed to an agent run, the run's reply is read aloud too, with voice off (%s)", async (_how, daemonLine) => {
    window.history.replaceState({}, "", LISTEN_URL);
    const finish = agentRun("Your downloads folder is tidy.", daemonLine);
    render(<ChatPage />);
    await listeningNow();
    setDict({ transcript: "tidy up my downloads folder" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await handOff();
    finish();
    await elapse(1600);
    await waitFor(() => expect(H.tts.speak).toHaveBeenCalledWith("Your downloads folder is tidy.", true));
  });

  it("an agent run is not read aloud once the window was closed during it, nor when a typed turn handed it off", async () => {
    // Closed while the run works: its reply lands, shown and not read.
    window.history.replaceState({}, "", LISTEN_URL);
    const finish = agentRun("The report is ready.", false);
    render(<ChatPage />);
    await listeningNow();
    setDict({ transcript: "write the weekly report" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await handOff();
    press("micOff");
    finish();
    await elapse(1600);
    await waitFor(() => expect(H.tts.speak).toHaveBeenCalledWith("The report is ready.", false));
    expect(H.tts.speak.mock.calls.every((c) => c[1] !== true)).toBe(true);
    cleanup();
    vi.clearAllMocks();
    // Typed, not said: "Read replies aloud" decides (off).
    H.api.posts.length = 0;
    H.stream.bodies.length = 0;
    H.dict.starts = 0;
    window.history.replaceState({}, "", COMPACT_URL);
    const typedFinish = agentRun("Sorted by date.", false);
    render(<ChatPage />);
    fireEvent.change(box(), { target: { value: "sort my downloads by date" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await handOff();
    typedFinish();
    await elapse(1600);
    await waitFor(() => expect(H.tts.speak).toHaveBeenCalledWith("Sorted by date.", false));
    expect(H.tts.speak.mock.calls.every((c) => c[1] !== true)).toBe(true);
  });

  it.each([
    ["its reply", false],
    ["a hand-off's run", true],
  ])("with no stream (an older daemon's POST lane), the key's turn is read aloud the same: %s", async (_what, handsOff) => {
    window.history.replaceState({}, "", LISTEN_URL);
    const finish = agentRun("The run's own answer.", false);
    H.api.postResponses["/chat"] = handsOff
      ? { reply: "", escalate: true, escalate_reason: "this one needs the full agent" }
      : { reply: "The answer from the POST lane." };
    render(<ChatPage />);
    await listeningNow();
    setDict({ transcript: "what is left on my list" });
    await waitFor(() => expect(H.stream.bodies).toHaveLength(1));
    await act(async () => {
      H.stream.fail!(new H.FakeStreamError("no stream here", 404));
    });
    await waitFor(() => expect(H.api.posts.some((p) => p.path === "/chat")).toBe(true));
    if (!handsOff) {
      await waitFor(() => expect(H.tts.speak).toHaveBeenCalledWith("The answer from the POST lane.", true));
      return;
    }
    await waitFor(() => expect(H.api.posts.some((p) => p.path === "/sessions")).toBe(true));
    finish();
    await elapse(1600);
    await waitFor(() => expect(H.tts.speak).toHaveBeenCalledWith("The run's own answer.", true));
  });

  it("a press while the window is already open listens again; stop listening closes it", async () => {
    window.history.replaceState({}, "", COMPACT_URL);
    render(<ChatPage />);
    await waitFor(() => expect(heard.listen.length).toBeGreaterThan(0));
    expect(H.dict.starts).toBe(0);
    press("listen");
    await listeningNow();
    fireEvent.click(screen.getByText("stop listening"));
    expect(H.dict.stops).toBe(1);
    await waitFor(() => expect(lastReport()).toEqual({ active: false, mic: false }));
    expect(H.stream.bodies).toHaveLength(0);
  });

  it("?listen=1 anywhere but the answer window never opens the microphone", async () => {
    W.ironjarvis!.quickAsk!.isAnswerWindow = false;
    window.history.replaceState({}, "", "/chat?listen=1");
    render(<ChatPage />);
    await waitFor(() => expect(window.location.search).not.toContain("listen="));
    await elapse(50);
    expect(H.dict.starts).toBe(0);
    expect(screen.queryByTestId("quick-listen-strip")).toBeNull();
    // The main window never hears the desktop's presses either.
    expect(heard.listen).toHaveLength(0);
    cleanup();
    delete W.ironjarvis; // a browser tab
    window.history.replaceState({}, "", LISTEN_URL);
    render(<ChatPage />);
    await waitFor(() => expect(window.location.search).not.toContain("listen="));
    await elapse(50);
    expect(H.dict.starts).toBe(0);
  });
});

function dictation(patch: Partial<ListenDictation> = {}): ListenDictation {
  return {
    supported: true, reason: null, listening: false, processing: false, interim: "", transcript: "",
    error: null, start: vi.fn(), stop: vi.fn(), reset: vi.fn(), ...patch,
  };
}

describe("useQuickListen: the microphone's limits", () => {
  function rig(d0: ListenDictation) {
    const o = { hush: vi.fn(), onStart: vi.fn(), keepWords: vi.fn(), sendHeard: vi.fn(), onHidden: vi.fn() };
    const r = renderHook(({ d }) => useQuickListen({ compact: true, dictation: d, ...o }), {
      initialProps: { d: d0 },
    });
    return { ...r, ...o };
  }

  it("nothing heard for the idle time: the microphone closes and one line says so", () => {
    vi.useFakeTimers();
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    expect(d.start).toHaveBeenCalledTimes(1);
    r.rerender({ d: { ...d, listening: true } });
    act(() => void vi.advanceTimersByTime(QUICK_LISTEN_IDLE_MS - 10));
    expect(d.stop).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(20));
    expect(d.stop).toHaveBeenCalledTimes(1);
    expect(r.result.current.active).toBe(false);
    expect(r.result.current.note).toBe(NOTHING_HEARD_WORDS);
    expect(r.sendHeard).not.toHaveBeenCalled();
  });

  it("words heard and then quiet that long are sent", () => {
    vi.useFakeTimers();
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    r.rerender({ d: { ...d, listening: true, transcript: "book a table" } });
    act(() => void vi.advanceTimersByTime(QUICK_LISTEN_IDLE_MS + 10));
    expect(d.stop).toHaveBeenCalledTimes(1);
    expect(r.result.current.finishing).toBe(true);
    r.rerender({ d: { ...d, listening: false, transcript: "book a table" } });
    act(() => void vi.advanceTimersByTime(QUICK_LISTEN_SETTLE_MS + 10));
    expect(r.sendHeard).toHaveBeenCalledTimes(1);
  });

  it("one press listens at most the longest listen, then sends what it heard", () => {
    vi.useFakeTimers();
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    let t = 0;
    let i = 0;
    while (t < QUICK_LISTEN_MAX_MS - 15_000) {
      i += 1;
      r.rerender({ d: { ...d, listening: true, interim: `still talking ${i}` } });
      act(() => void vi.advanceTimersByTime(15_000));
      t += 15_000;
    }
    expect(d.stop).not.toHaveBeenCalled();
    i += 1;
    r.rerender({ d: { ...d, listening: true, interim: `still talking ${i}` } });
    act(() => void vi.advanceTimersByTime(15_010));
    expect(d.stop).toHaveBeenCalledTimes(1);
    expect(r.keepWords).toHaveBeenCalledWith(`still talking ${i}`);
  });

  it("waits for the engine to say it can listen; a microphone that cannot open says why", () => {
    const d = dictation({ supported: false });
    const r = rig(d);
    act(() => r.result.current.start());
    expect(d.start).not.toHaveBeenCalled();
    expect(r.result.current.active).toBe(true);
    r.rerender({ d: { ...d, supported: true } });
    expect(d.start).toHaveBeenCalledTimes(1);

    const d2 = dictation({ supported: false });
    const r2 = rig(d2);
    act(() => r2.result.current.start());
    r2.rerender({ d: { ...d2, reason: "no microphone was found" } });
    expect(d2.start).not.toHaveBeenCalled();
    expect(r2.result.current.active).toBe(false);
    expect(r2.result.current.note).toBe(micUnavailableWords("no microphone was found"));
  });

  it("an engine that stops with an error ends the press", () => {
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    r.rerender({ d: { ...d, listening: true } });
    r.rerender({ d: { ...d, listening: false, error: "the microphone stopped" } });
    expect(r.result.current.active).toBe(false);
  });

  it("only the answer window hears the desktop's presses", () => {
    const d = dictation();
    renderHook(() =>
      useQuickListen({ compact: false, dictation: d, hush: vi.fn(), onStart: vi.fn(), keepWords: vi.fn(), sendHeard: vi.fn() }),
    );
    expect(heard.listen).toHaveLength(0);
    expect(listening).not.toHaveBeenCalled();
  });

  it("nothing is said before the first press, and a press whose microphone cannot open is still said", () => {
    const d = dictation({ supported: false, reason: "no microphone was found" });
    const r = rig(d);
    expect(listening).not.toHaveBeenCalled();
    // It never draws as listening (it ends in the same go), yet the desktop
    // hears that this press is over, so its next press listens again.
    act(() => r.result.current.start());
    expect(r.result.current.active).toBe(false);
    expect(r.result.current.note).toBe(micUnavailableWords("no microphone was found"));
    expect(listening).toHaveBeenCalledTimes(1);
    expect(listening).toHaveBeenLastCalledWith({ active: false, mic: false });
    act(() => r.result.current.start());
    expect(listening).toHaveBeenCalledTimes(2);
  });

  it("after the second press the microphone is said open until the engine has really closed it", () => {
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    r.rerender({ d: { ...d, listening: true } });
    expect(listening).toHaveBeenLastCalledWith({ active: true, mic: true });
    act(() => r.result.current.finish());
    // The browser's own engine closes a moment after stop(): still open.
    r.rerender({ d: { ...d, listening: true } });
    expect(r.result.current.finishing).toBe(true);
    expect(listening).toHaveBeenLastCalledWith({ active: true, mic: true });
    r.rerender({ d: { ...d, listening: false } });
    expect(listening).toHaveBeenLastCalledWith({ active: true, mic: false });
  });

  it("the page told it is hidden: the microphone closes and the page stops the reading", () => {
    const d = dictation();
    const r = rig(d);
    act(() => r.result.current.start());
    r.rerender({ d: { ...d, listening: true } });
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    try {
      act(() => void document.dispatchEvent(new Event("visibilitychange")));
    } finally {
      delete (document as unknown as { visibilityState?: unknown }).visibilityState;
    }
    expect(document.visibilityState).toBe("visible");
    expect(d.stop).toHaveBeenCalledTimes(1);
    expect(r.result.current.active).toBe(false);
    expect(r.onHidden).toHaveBeenCalledTimes(1);
    expect(r.sendHeard).not.toHaveBeenCalled();
    // The desktop's word that the window was hidden does the same, listening
    // or not (a reply may still be being read).
    press("micOff");
    expect(r.onHidden).toHaveBeenCalledTimes(2);
  });
});

describe("the pure parts", () => {
  it("wantsListen needs the answer window and listen=1", () => {
    expect(wantsListen("?listen=1", true)).toBe(true);
    expect(wantsListen("?new=1&listen=1", false)).toBe(false);
    expect(wantsListen("?listen=0", true)).toBe(false);
    expect(wantsListen("", true)).toBe(false);
  });

  it("isSpokenTurn: the words the talk key sent, lately, and nothing else", () => {
    const held = { text: "what time is it", at: 1_000 };
    expect(isSpokenTurn(held, { role: "user", content: "what time is it " }, 2_000)).toBe(true);
    expect(isSpokenTurn(held, { role: "user", content: "something typed" }, 2_000)).toBe(false);
    expect(isSpokenTurn(held, { role: "assistant", content: "what time is it" }, 2_000)).toBe(false);
    expect(isSpokenTurn(held, { role: "user", content: "what time is it" }, 1_000 + SPOKEN_TURN_TTL_MS + 1)).toBe(false);
    expect(isSpokenTurn(null, { role: "user", content: "what time is it" }, 2_000)).toBe(false);
  });
});

describe("useTTS reads a talk key turn with voice off, that call only", () => {
  it("speak and speakMore read only when forced while voice is off", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const spoken: string[] = [];
    Object.defineProperty(window, "speechSynthesis", {
      value: {
        getVoices: () => [],
        addEventListener: () => {},
        removeEventListener: () => {},
        cancel: vi.fn(),
        speak: vi.fn((u: { text: string }) => void spoken.push(u.text)),
        pending: false,
        speaking: false,
      },
      configurable: true,
    });
    (globalThis as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance = class {
      constructor(public text: string) {}
    };
    window.localStorage.setItem(READ_ALOUD_STORAGE_KEY, "0");
    const real = await vi.importActual<typeof import("@/lib/useTTS")>("@/lib/useTTS");
    const { result } = renderHook(() => real.useTTS());
    expect(result.current.enabled).toBe(false);
    act(() => result.current.speak("Never read at all."));
    act(() => {
      result.current.resetStream();
      result.current.speakMore("Quiet one. Quiet two.", true);
    });
    await elapse(10);
    expect(spoken).toEqual([]);
    act(() => {
      result.current.resetStream();
      result.current.speakMore("Read one. Read two.", true, true);
    });
    await waitFor(() => expect(spoken).toEqual(["Read one.", "Read two."]));
    act(() => result.current.speak("Read this too.", true));
    await waitFor(() => expect(spoken).toContain("Read this too."));
  });
});

const SHELL_OFF = {
  hotkeys: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: null },
  preferred: { window: "Ctrl+Shift+J", spotlight: "Ctrl+Shift+Space", talk: null },
  talkKey: { choice: null, taken: false },
};
const HELD = { choice: "ctrl+alt+space", key: "Ctrl+Alt+Space", wanted: "Ctrl+Alt+Space", taken: false };

function withShell(state: unknown, refreshed: unknown = HELD) {
  const getState = vi.fn(async () => state);
  const refresh = vi.fn(async () => refreshed);
  W.ironjarvis = { ...W.ironjarvis!, shell: { getState }, talkKey: { refresh } };
  return { getState, refresh };
}

describe("the talk key is offered once, never held unasked (D-37.2)", () => {
  it("the offer names the cost, and nothing is saved until the yes", async () => {
    const { refresh } = withShell(SHELL_OFF);
    render(<TalkKeyOffer trigger />);
    const offer = await screen.findByTestId("talk-key-offer");
    expect(offer.textContent).toContain(TALK_KEY_OFFER_LINE);
    expect(TALK_KEY_OFFER_LINE).toContain("Ctrl+Alt+Space");
    expect(TALK_KEY_OFFER_LINE).toContain("other programs no longer get that key");
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBe("1");
    expect(H.api.puts).toHaveLength(0);
    expect(screen.getByText("Another key…").getAttribute("href")).toBe("/settings?focus=talk_shortcut");
    fireEvent.click(screen.getByTestId("talk-key-offer-yes"));
    await waitFor(() => expect(H.api.puts).toHaveLength(1));
    expect(H.api.puts[0]).toEqual({ path: "/settings/values", body: { values: { [TALK_SHORTCUT_SETTING]: TALK_KEY_SUGGESTED } } });
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    await screen.findByText(talkKeyWords(HELD));
  });

  it("No thanks holds nothing, and it is never offered again", async () => {
    const { getState } = withShell(SHELL_OFF);
    render(<TalkKeyOffer trigger />);
    await screen.findByTestId("talk-key-offer");
    fireEvent.click(screen.getByTestId("talk-key-offer-no"));
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(H.api.puts).toHaveLength(0);
    cleanup();
    render(<TalkKeyOffer trigger />);
    // Asked again, and the answer read: still never offered again.
    await waitFor(() => expect(getState).toHaveBeenCalledTimes(2));
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
  });

  it("not offered when it was answered, untriggered, or outside the desktop app", async () => {
    const answered = withShell({ ...SHELL_OFF, talkKey: { choice: "off", taken: false } });
    render(<TalkKeyOffer trigger />);
    await waitFor(() => expect(answered.getState).toHaveBeenCalledTimes(1));
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    cleanup();
    const untriggered = withShell(SHELL_OFF);
    render(<TalkKeyOffer trigger={false} />);
    await settle();
    expect(untriggered.getState).not.toHaveBeenCalled();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBeNull();
    cleanup();
    delete W.ironjarvis;
    render(<TalkKeyOffer trigger />);
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBeNull();
  });

  it("it waits, unshown and not remembered, while the strip is up, then shows", async () => {
    const { getState } = withShell(SHELL_OFF);
    const { rerender } = render(<TalkKeyOffer trigger hold />);
    await waitFor(() => expect(getState).toHaveBeenCalledTimes(1));
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBeNull();
    rerender(<TalkKeyOffer trigger hold={false} />);
    await screen.findByTestId("talk-key-offer");
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBe("1");
  });

  it("one offer at a time: it waits until Iron Jarvis answered, and while the demo model is the default", async () => {
    // Not answered yet: whether the demo is up is not known, so it waits.
    H.daemon = { health: null };
    const { getState } = withShell(SHELL_OFF);
    const { rerender } = render(<TalkKeyOffer trigger />);
    await waitFor(() => expect(getState).toHaveBeenCalledTimes(1));
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    // The demo model is the default: the demo's own offer is the one there.
    H.daemon = { health: { default_provider: "mock", default_model: "", providers: [] } };
    rerender(<TalkKeyOffer trigger />);
    await settle();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBeNull();
    // A model is chosen: the demo's offer is gone, so this one shows.
    H.daemon = { health: { default_provider: "ollama", default_model: "a-model", providers: [] } };
    rerender(<TalkKeyOffer trigger />);
    await screen.findByTestId("talk-key-offer");
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBe("1");
  });

  it("the answer window offers it the first time Quick Ask opens", async () => {
    withShell(SHELL_OFF);
    window.history.replaceState({}, "", COMPACT_URL);
    render(<ChatPage />);
    await screen.findByTestId("talk-key-offer");
    expect(H.api.puts.some((p) => p.path === "/settings/values")).toBe(false);
    // A press: one row above the box at a time, so the offer waits while
    // the strip is up, and comes back when the microphone closes.
    press("listen");
    await listeningNow();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    fireEvent.click(screen.getByText("stop listening"));
    await screen.findByTestId("talk-key-offer");
    expect(screen.queryByTestId("quick-listen-strip")).toBeNull();
  });

  it("the main window's chat offers it the first time its microphone listens, and not before", async () => {
    W.ironjarvis!.quickAsk!.isAnswerWindow = false;
    const { getState } = withShell(SHELL_OFF);
    window.history.replaceState({}, "", "/chat");
    render(<ChatPage />);
    await screen.findByTestId("chat-composer");
    await settle();
    // Not before the chat's microphone listens: nothing asked or remembered.
    expect(getState).not.toHaveBeenCalled();
    expect(screen.queryByTestId("talk-key-offer")).toBeNull();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBeNull();
    // The chat's microphone listens (no Quick Ask anywhere): offered.
    // H-36 (passed only on a retry, Release 49940561704): this waited for the
    // offer on findBy's own clock (1 second) while the whole chat page drew
    // twice on a busy runner. No clock now: the listen's act runs the
    // offer's effect (the desktop app asked once, at once), and settle()
    // lets that answer land inside act, which draws the offer.
    setDict({ listening: true });
    expect(getState).toHaveBeenCalledTimes(1);
    await settle();
    expect(screen.getByTestId("talk-key-offer")).toBeTruthy();
    expect(window.localStorage.getItem(TALK_KEY_OFFERED)).toBe("1");
    expect(H.api.puts.some((p) => p.path === "/settings/values")).toBe(false);
  });
});

describe("Settings and Help say what the desktop app really holds", () => {
  it("talkKeyOf reads both shapes and refuses junk", () => {
    expect(talkKeyOf({ ...SHELL_OFF, hotkeys: { ...SHELL_OFF.hotkeys, talk: "Ctrl+Alt+Space" }, preferred: { ...SHELL_OFF.preferred, talk: "Ctrl+Alt+Space" }, talkKey: { choice: "ctrl+alt+space", taken: false } })).toEqual(HELD);
    expect(talkKeyOf({ choice: "ctrl+alt+space", key: null, wanted: "Ctrl+Alt+Space", taken: true })).toEqual({
      choice: "ctrl+alt+space", key: null, wanted: "Ctrl+Alt+Space", taken: true,
    });
    expect(talkKeyOf({ hotkeys: {}, preferred: {} })).toBeNull();
    expect(talkKeyOf(null)).toBeNull();
    expect(talkKeyOf({ talkKey: { choice: "DROP TABLE", taken: "yes" } })).toEqual({ choice: null, key: null, wanted: null, taken: false });
  });

  it("the words never print a key another program holds as held", () => {
    expect(talkKeyWords(HELD)).toContain("press Ctrl+Alt+Space in any program");
    const taken = talkKeyWords({ choice: "ctrl+alt+space", key: null, wanted: "Ctrl+Alt+Space", taken: true });
    expect(taken).toContain("is taken by another program, so no talk key is on");
    expect(talkKeyWords({ choice: "off", key: null, wanted: null, taken: false })).toContain("No key is held");
    expect(talkKeyWords({ choice: null, key: null, wanted: null, taken: false })).toContain("Not set, so no key is held");
  });

  it("the Desktop app section draws the line; a change to the row asks the desktop app again", async () => {
    expect(SECTION_LINES["Desktop app"]).toBe(TalkKeyLine);
    const { refresh } = withShell({ ...SHELL_OFF, talkKey: { choice: "off", taken: false } });
    const { rerender } = render(<TalkKeyLine />);
    const line = await screen.findByTestId("talk-key-line");
    expect(line.textContent).toContain("Off. No key is held.");
    expect(refresh).not.toHaveBeenCalled();
    expect(namesTalkKey({ keys: ["voice_reply"] })).toBe(false);
    expect(namesTalkKey({ keys: [TALK_SHORTCUT_SETTING] })).toBe(true);
    H.events.unshift({ id: "e2", type: "config.changed", payload: { keys: [TALK_SHORTCUT_SETTING] } });
    rerender(<TalkKeyLine />);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByTestId("talk-key-line").textContent).toContain("press Ctrl+Alt+Space"));
  });

  it("in a browser the line says the talk key belongs to the desktop app", async () => {
    delete W.ironjarvis;
    render(<TalkKeyLine />);
    expect((await screen.findByTestId("talk-key-line")).textContent).toContain(TALK_KEY_BROWSER_WORDS);
  });

  it("Help lists the talk key: held, taken or off, and nothing from an older desktop app", () => {
    const off = hotkeysOf(SHELL_OFF)!;
    expect(hotkeyLines(off).map((l) => l.id)).toEqual(["window", "spotlight", "talk"]);
    expect(hotkeyLines(off)[2]).toMatchObject({ key: null });
    expect(hotkeyLines(off)[2].note).toContain("Off until you pick a talk key in Settings › System › Desktop app");
    const taken = hotkeysOf({
      ...SHELL_OFF,
      preferred: { ...SHELL_OFF.preferred, talk: "Ctrl+Alt+Space" },
      talkKey: { choice: "ctrl+alt+space", taken: true },
    })!;
    expect(hotkeyLines(taken)[2].key).toBeNull();
    expect(hotkeyLines(taken)[2].note).toContain("another app holds Ctrl+Alt+Space");
    const held = hotkeysOf({
      ...SHELL_OFF,
      hotkeys: { ...SHELL_OFF.hotkeys, talk: "Ctrl+Alt+Space" },
      talkKey: { choice: "ctrl+alt+space", taken: false },
    })!;
    expect(hotkeyLines(held)[2]).toMatchObject({ id: "talk", key: "Ctrl+Alt+Space", note: "" });
    const older = hotkeysOf({ hotkeys: SHELL_OFF.hotkeys, preferred: SHELL_OFF.preferred })!;
    expect(hotkeyLines(older).map((l) => l.id)).toEqual(["window", "spotlight"]);
  });
});
