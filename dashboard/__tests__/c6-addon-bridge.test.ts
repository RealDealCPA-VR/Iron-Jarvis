/**
 * Cycle 6 Track 6C (`doer-c6-devices`) — Chrome add-on runtime pins (C6-C4 & C6-C9).
 *
 * Covers:
 *   1. C6-C4 (P1): Real built `dist/sidepanel.html` + `dist/sidepanel.js`
 *      executed in jsdom:
 *      - Double-click during pending `getUserMedia` is ignored via the
 *        `"starting"` voice state (`gumCalls === 1`, zero leaked streams or
 *        `AudioContext`s).
 *      - Disconnect (`state !== "connected"`) or `active === false` during
 *        pending `getUserMedia` resets voice to `"idle"`, stops the resolved
 *        stream's tracks immediately without constructing `AudioContext` or
 *        sending `op: "start"`, and suppresses stale `getUserMedia` errors.
 *      - Quick Stop clicked during in-flight `post(PANEL_ACTION_VOICE, { op: "start" })`
 *        closes `AudioContext` and enters `"transcribing"`, and when `post("start")`
 *        subsequently resolves `true`, `startDictation()` bails on
 *        `voiceState !== "listening"` without touching the closed `AudioContext`
 *        or leaking a `ScriptProcessorNode`.
 *   2. C6-C9 (P2): Bundled `src/bridge/socket.ts` + `src/background/tabs.ts`:
 *      - `BridgeSocket.onOpen()` bails after `await hostPermission()` when
 *        `browser.connection_replaced` arrived during the await (or when
 *        `ws.readyState !== WebSocket.OPEN`), sending zero stray `browser.hello`
 *        frames and preserving `state === "replaced"` across `onClose()`.
 *      - `tabs.ts:settle()` registers a `chrome.tabs.onRemoved` listener,
 *        resolves immediately with `{ status: "unknown" }` when the target tab
 *        closes mid-load (ignoring other tabs), resolves immediately if the tab
 *        is already closed, and cleans up BOTH `onUpdated` and `onRemoved`
 *        listeners on every exit path.
 */

import { waitFor } from "@testing-library/dom";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

const ADDON_DIR = resolve(process.cwd(), "..", "extensions", "chrome");
const ESBUILD_JS = join(ADDON_DIR, "node_modules", "esbuild", "lib", "main.js");
const BUILT_BG = join(ADDON_DIR, "dist", "background.js");
const PANEL_HTML = join(ADDON_DIR, "dist", "sidepanel.html");
const PANEL_JS = join(ADDON_DIR, "dist", "sidepanel.js");

const BUILD_HINT =
  "Run `pnpm install --frozen-lockfile && node scripts/build.mjs` in extensions/chrome " +
  "(CI runs this before the dashboard suite).";

function bundleAddonModule(rel: string): Record<string, unknown> {
  expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
  expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);

  const req = createRequire(import.meta.url);
  const code = execFileSync(
    process.execPath,
    [
      "-e",
      [
        "const esbuild = require(process.argv[1]);",
        "const res = esbuild.buildSync({",
        "  entryPoints: [process.argv[2]],",
        "  bundle: true,",
        "  write: false,",
        "  format: 'cjs',",
        "  platform: 'node',",
        "  define: {",
        "    __IJ_DAEMON_WS__: JSON.stringify('ws://127.0.0.1:8787/browser/ws'),",
        "    __IJ_JARVIS_URL__: JSON.stringify('http://127.0.0.1:8788/computeruse'),",
        "  },",
        "});",
        "process.stdout.write(res.outputFiles[0].text);",
      ].join("\n"),
      ESBUILD_JS,
      join(ADDON_DIR, rel),
    ],
    { encoding: "utf8" },
  );
  const mod: { exports: Record<string, unknown> } = { exports: {} };
  new Function("require", "module", "exports", code)(req, mod, mod.exports);
  return mod.exports;
}

/* -------------------------------------------------------------------------- */
/*  C6-C4: Built sidepanel dictation race guards                              */
/* -------------------------------------------------------------------------- */

type Message = Record<string, unknown>;

interface PanelHarness {
  sent: Message[];
  status: Record<string, unknown>;
  delivered: boolean;
  emit: (event: string, payload?: Record<string, unknown>) => void;
  restatus: () => Promise<void>;
  onPanelAction?: (action: string, params: Record<string, unknown>) => Promise<boolean> | boolean;
}

const CONNECTED_STATUS: Record<string, unknown> = {
  state: "connected",
  paired: true,
  hostPermission: true,
  active: true,
  access: "interactive",
  lastError: "",
  pendingCommands: 0,
};

function el(id: string): HTMLElement {
  const node = document.getElementById(id);
  if (!node) throw new Error(`built sidepanel is missing #${id}`);
  return node;
}

function errorTurns(): string[] {
  return Array.from(el("transcript").querySelectorAll<HTMLElement>('p.turn[data-who="error"]')).map(
    (n) => n.textContent ?? "",
  );
}

function mountBuiltPanel(over: Record<string, unknown> = {}): PanelHarness {
  expect(existsSync(PANEL_HTML), `dist/sidepanel.html missing. ${BUILD_HINT}`).toBe(true);
  expect(existsSync(PANEL_JS), `dist/sidepanel.js missing. ${BUILD_HINT}`).toBe(true);

  const html = readFileSync(PANEL_HTML, "utf8").replace(/\r\n/g, "\n");
  const head = /<head>([\s\S]*?)<\/head>/.exec(html);
  const bodyOpen = /<body([^>]*)>/.exec(html);
  if (!head || !bodyOpen) throw new Error("unexpected dist/sidepanel.html structure");
  const bodyInner = html.slice((bodyOpen.index ?? 0) + bodyOpen[0].length, html.lastIndexOf("</body>"));

  document.head.innerHTML = head[1];
  document.body.innerHTML = bodyInner;
  for (const [, name, value] of bodyOpen[1].matchAll(/([\w-]+)="([^"]*)"/g)) {
    document.body.setAttribute(name, value);
  }

  const harness: PanelHarness = {
    sent: [],
    status: { ...CONNECTED_STATUS, ...over },
    delivered: true,
    emit: () => {},
    restatus: async () => {},
  };
  let listener: ((message: unknown) => void) | null = null;
  const store: Record<string, unknown> = {};

  (globalThis as unknown as { chrome: unknown }).chrome = {
    runtime: {
      id: "lgihfomaieifpnemakmpadmggjnoojmm",
      getManifest: () => JSON.parse(readFileSync(join(ADDON_DIR, "manifest.json"), "utf8")),
      sendMessage: async (message: Message) => {
        harness.sent.push(message);
        if (message["kind"] === "status") return harness.status;
        if (message["kind"] === "panel_action") {
          if (harness.onPanelAction) {
            const ok = await harness.onPanelAction(
              String(message["action"] ?? ""),
              (message["params"] ?? {}) as Record<string, unknown>,
            );
            return { sent: ok };
          }
          return { sent: harness.delivered };
        }
        return {};
      },
      onMessage: {
        addListener: (fn: (message: unknown) => void) => {
          listener = fn;
        },
      },
    },
    storage: {
      local: {
        get: async (key: string) => ({ [key]: store[key] }),
        set: async (items: Record<string, unknown>) => Object.assign(store, items),
        remove: async (key: string) => {
          delete store[key];
        },
      },
    },
  };

  const proto = Element.prototype as unknown as { scrollTo?: () => void };
  if (typeof proto.scrollTo !== "function") {
    proto.scrollTo = () => {};
  }

  new Function(readFileSync(PANEL_JS, "utf8"))();
  if (!listener) throw new Error("built sidepanel registered no onMessage listener");

  harness.emit = (event, payload = {}) => {
    listener?.({ kind: "panel_event", event, payload });
  };
  harness.restatus = async () => {
    const beforeCount = harness.sent.filter((m) => m["kind"] === "status").length;
    listener?.({ kind: "panel_status" });
    await waitFor(() =>
      expect(harness.sent.filter((m) => m["kind"] === "status").length).toBeGreaterThan(beforeCount),
    );
    await new Promise((r) => setTimeout(r, 15));
  };
  return harness;
}

interface FakeStreamHandle {
  stopped: boolean;
  stream: { getTracks: () => Array<{ stop: () => void }> };
}

interface FakeCtxHandle {
  closed: boolean;
  usedAfterClose: boolean;
  procsCreated: number;
  procsDisconnected: number;
}

interface ControlledAudioRig {
  gumCalls: number;
  pendingGum: Array<{ resolve: (h: FakeStreamHandle) => void; reject: (err: unknown) => void }>;
  streams: FakeStreamHandle[];
  ctxs: FakeCtxHandle[];
  resolveNextGum: () => FakeStreamHandle;
  rejectNextGum: (err: unknown) => void;
  restore: () => void;
}

function installControlledAudioRig(): ControlledAudioRig {
  const g = globalThis as unknown as { AudioContext?: unknown };
  const hadAudioCtx = g.AudioContext;
  const origMedia = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");

  const rig: ControlledAudioRig = {
    gumCalls: 0,
    pendingGum: [],
    streams: [],
    ctxs: [],
    resolveNextGum() {
      const next = rig.pendingGum.shift();
      if (!next) throw new Error("no pending getUserMedia call");
      const handle: FakeStreamHandle = {
        stopped: false,
        stream: {
          getTracks: () => [
            {
              stop: () => {
                handle.stopped = true;
              },
            },
          ],
        },
      };
      rig.streams.push(handle);
      next.resolve(handle);
      return handle;
    },
    rejectNextGum(err: unknown) {
      const next = rig.pendingGum.shift();
      if (!next) throw new Error("no pending getUserMedia call");
      next.reject(err);
    },
    restore() {
      g.AudioContext = hadAudioCtx;
      if (origMedia) {
        Object.defineProperty(navigator, "mediaDevices", origMedia);
      } else {
        delete (navigator as unknown as { mediaDevices?: unknown }).mediaDevices;
      }
    },
  };

  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: () => {
        rig.gumCalls += 1;
        return new Promise((resolve, reject) => {
          rig.pendingGum.push({
            resolve: (h) => resolve(h.stream),
            reject,
          });
        });
      },
    },
  });

  g.AudioContext = class {
    sampleRate = 16000;
    destination = {};
    private _handle: FakeCtxHandle;
    constructor() {
      this._handle = { closed: false, usedAfterClose: false, procsCreated: 0, procsDisconnected: 0 };
      rig.ctxs.push(this._handle);
    }
    createMediaStreamSource() {
      if (this._handle.closed) {
        this._handle.usedAfterClose = true;
      }
      return { connect: () => {} };
    }
    createScriptProcessor() {
      if (this._handle.closed) {
        this._handle.usedAfterClose = true;
      }
      this._handle.procsCreated += 1;
      const h = this._handle;
      return {
        connect: () => {},
        disconnect: () => {
          h.procsDisconnected += 1;
        },
        onaudioprocess: null,
      };
    }
    close() {
      this._handle.closed = true;
      return Promise.resolve();
    }
  };

  return rig;
}

describe("Cycle 6 built Chrome sidepanel dictation races (C6-C4)", () => {
  afterEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    for (const name of Array.from(document.body.attributes).map((a) => a.name)) {
      document.body.removeAttribute(name);
    }
    delete (globalThis as unknown as { chrome?: unknown }).chrome;
  });

  async function readyPanel(): Promise<PanelHarness> {
    const h = mountBuiltPanel();
    await waitFor(() => expect(el("state-word").textContent).toBe("Connected"));
    h.emit("models", {
      models: [],
      default: { provider: "", model: "" },
      voice: { available: true, backend: "local", hint: "" },
    });
    return h;
  }

  it("C6-C4 (1): double-click during pending getUserMedia opens only one mic stream and leaks nothing", async () => {
    const audio = installControlledAudioRig();
    try {
      const h = await readyPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      (el("ask") as HTMLTextAreaElement).value = "";

      // Rapid double-click before getUserMedia resolves
      sendBtn.click();
      sendBtn.click();

      expect(document.body.dataset.voice).toBe("starting");
      expect(audio.gumCalls).toBe(1);

      const stream1 = audio.resolveNextGum();
      await waitFor(() => expect(document.body.dataset.voice).toBe("listening"));
      expect(audio.ctxs).toHaveLength(1);

      // Disconnect tears down the single stream & AudioContext completely
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(stream1.stopped).toBe(true);
      expect(audio.ctxs[0].closed).toBe(true);
    } finally {
      audio.restore();
    }
  });

  it("C6-C4 (2): disconnect or active:false during pending getUserMedia stops tracks immediately and never starts audio", async () => {
    const audio = installControlledAudioRig();
    try {
      const h = await readyPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      (el("ask") as HTMLTextAreaElement).value = "";

      // 1. Start dictation -> enters "starting" while getUserMedia is pending
      sendBtn.click();
      expect(document.body.dataset.voice).toBe("starting");
      expect(audio.gumCalls).toBe(1);

      // 2. Socket drops while getUserMedia is STILL pending
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(errorTurns().some((t) => t.includes("Dictation stopped because Iron Jarvis is not connected"))).toBe(true);

      // 3. Pending getUserMedia finally resolves -> tracks MUST stop immediately, zero AudioContext, zero op:start!
      const staleStream = audio.resolveNextGum();
      await new Promise((r) => setTimeout(r, 20));

      expect(staleStream.stopped).toBe(true);
      expect(audio.ctxs).toHaveLength(0);
      expect(document.body.dataset.voice).toBe("idle");
      const voiceStarts = h.sent.filter(
        (m) =>
          m["kind"] === "panel_action" &&
          m["action"] === "voice" &&
          (m["params"] as Record<string, unknown> | undefined)?.["op"] === "start",
      );
      expect(voiceStarts).toHaveLength(0);

      // 4. Reconnect, start again, then Browser access flips off while getUserMedia rejects -> stays idle, no stale mic tab
      h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
      await h.restatus();
      sendBtn.click();
      expect(document.body.dataset.voice).toBe("starting");

      h.status = { ...CONNECTED_STATUS, state: "connected", active: false, access: "off" };
      await h.restatus();
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));

      audio.rejectNextGum(new DOMException("denied", "NotAllowedError"));
      await new Promise((r) => setTimeout(r, 20));
      expect(h.sent.filter((m) => m["kind"] === "request_microphone")).toHaveLength(0);

      // 5. Normal NotAllowedError while connected resets "starting" -> "idle" so user can retry!
      h.status = { ...CONNECTED_STATUS, state: "connected", active: true, access: "interactive" };
      await h.restatus();
      sendBtn.click();
      expect(document.body.dataset.voice).toBe("starting");
      audio.rejectNextGum(new DOMException("denied", "NotAllowedError"));
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(h.sent.filter((m) => m["kind"] === "request_microphone")).toHaveLength(1);
    } finally {
      audio.restore();
    }
  });

  it("C6-C4 (3): quick Stop during in-flight post('start') never touches closed AudioContext or leaks voiceProc", async () => {
    const audio = installControlledAudioRig();
    try {
      const h = await readyPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      (el("ask") as HTMLTextAreaElement).value = "";

      let resolveStart!: (ok: boolean) => void;
      let startCalls = 0;
      let stopCalls = 0;
      h.onPanelAction = (action, params) => {
        if (action === "voice") {
          if (params["op"] === "start") {
            startCalls += 1;
            return new Promise<boolean>((r) => {
              resolveStart = r;
            });
          }
          if (params["op"] === "stop") {
            stopCalls += 1;
            return true;
          }
        }
        return true;
      };

      // 1. Click mic, resolve getUserMedia -> enters "listening" with post("start") still in flight!
      sendBtn.click();
      const stream = audio.resolveNextGum();
      await waitFor(() => expect(startCalls).toBe(1));
      expect(document.body.dataset.voice).toBe("listening");
      expect(audio.ctxs).toHaveLength(1);

      // 2. Click Stop BEFORE post("start") resolves!
      sendBtn.click();
      await waitFor(() => expect(document.body.dataset.voice).toBe("transcribing"));
      expect(stopCalls).toBe(1);
      expect(stream.stopped).toBe(true);
      expect(audio.ctxs[0].closed).toBe(true);

      // 3. Now post("start") resolves true -> MUST bail without touching closed AudioContext or creating proc!
      resolveStart(true);
      await new Promise((r) => setTimeout(r, 20));

      expect(audio.ctxs[0].usedAfterClose).toBe(false);
      expect(audio.ctxs[0].procsCreated).toBe(0);
      expect(document.body.dataset.voice).toBe("transcribing");
    } finally {
      audio.restore();
    }
  });
});

/* -------------------------------------------------------------------------- */
/*  C6-C9: BridgeSocket.onOpen() replaced guard + tabs.ts:settle() onRemoved  */
/* -------------------------------------------------------------------------- */

interface FakeSocket {
  url: string;
  readyState: number;
  sent: Array<Record<string, unknown>>;
  _emit: (ev: string, payload: unknown) => void;
  close: (code?: number, reason?: string) => void;
}

describe("Cycle 6 Chrome add-on BridgeSocket & tabs.ts settle runtime (C6-C9)", () => {
  function installSocketGlobals() {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    const storageLocal: Record<string, unknown> = {
      "ij.browser.pairing_token": "c6-pair-value",
    };
    const storageSession: Record<string, unknown> = {
      "ij.browser.session": "c6-sess-value",
    };

    g.chrome = {
      runtime: {
        id: "ext_c6",
        getManifest: () => ({ version: "1.811.0" }),
      },
      storage: {
        local: {
          get: async (keys: string | string[]) => {
            const list = Array.isArray(keys) ? keys : [keys];
            const out: Record<string, unknown> = {};
            for (const k of list) out[k] = storageLocal[k];
            return out;
          },
          set: async (obj: Record<string, unknown>) => Object.assign(storageLocal, obj),
          remove: async (key: string) => {
            delete storageLocal[key];
          },
        },
        session: {
          get: async (keys: string | string[]) => {
            const list = Array.isArray(keys) ? keys : [keys];
            const out: Record<string, unknown> = {};
            for (const k of list) out[k] = storageSession[k];
            return out;
          },
          set: async (obj: Record<string, unknown>) => Object.assign(storageSession, obj),
        },
      },
    };

    const sockets: FakeSocket[] = [];
    class MockWS implements FakeSocket {
      static OPEN = 1;
      static CONNECTING = 0;
      static CLOSING = 2;
      static CLOSED = 3;
      url: string;
      readyState = 1;
      sent: Array<Record<string, unknown>> = [];
      private _listeners: Record<string, Array<(p: unknown) => void>> = {};
      constructor(url: string) {
        this.url = url;
        sockets.push(this);
      }
      addEventListener(ev: string, cb: (p: unknown) => void) {
        (this._listeners[ev] ||= []).push(cb);
      }
      _emit(ev: string, payload: unknown) {
        for (const cb of this._listeners[ev] || []) cb(payload);
      }
      send(raw: string) {
        this.sent.push(JSON.parse(raw) as Record<string, unknown>);
      }
      close() {
        this.readyState = 3;
      }
    }
    g.WebSocket = MockWS;

    return {
      sockets,
      restore: () => {
        g.chrome = saved.chrome;
        g.WebSocket = saved.WebSocket;
      },
    };
  }

  it("C6-C9 (1): BridgeSocket.onOpen() preserves 'replaced' and skips hello when replaced during hostPermission()", async () => {
    const env = installSocketGlobals();
    try {
      const dispatchMod = bundleAddonModule("src/bridge/dispatch.ts") as {
        Dispatcher: new () => Record<string, unknown>;
      };
      const socketMod = bundleAddonModule("src/bridge/socket.ts") as {
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          suspend: () => Promise<void>;
          status: () => { state: string };
        };
      };

      let hostPermCalls = 0;
      let resolveHostPerm!: (granted: boolean) => void;
      const bridge = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: () => {
          hostPermCalls += 1;
          // 1st call happens in start() before connect(); 2nd call happens in onOpen().
          if (hostPermCalls === 1) return Promise.resolve(true);
          return new Promise<boolean>((r) => {
            resolveHostPerm = r;
          });
        },
        onDirective: async () => ({}),
        extensionId: "ext_c6",
        extensionVersion: "1.811.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await waitFor(() => expect(hostPermCalls).toBe(2));

      // `browser.connection_replaced` arrives BEFORE `hostPermission()` resolves!
      ws1._emit("message", {
        data: JSON.stringify({
          type: "browser.connection_replaced",
          error: { message: "Replaced by another browser." },
        }),
      });
      expect(bridge.status().state).toBe("replaced");

      // Now hostPermission resolves while ws1 is still this.ws
      resolveHostPerm(true);
      await new Promise((r) => setTimeout(r, 15));

      // MUST NOT send stray browser.hello or overwrite state to "connected"
      expect(ws1.sent.filter((f) => f.type === "browser.hello")).toEqual([]);
      expect(bridge.status().state).toBe("replaced");

      // Subsequent close MUST preserve "replaced" (NOT fall back to "offline")
      ws1.readyState = 3;
      ws1._emit("close", { code: 1000, reason: "replaced" });
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.status().state).toBe("replaced");

      await bridge.suspend();
    } finally {
      env.restore();
    }
  });

  it("C6-C9 (1b): BridgeSocket.onOpen() bails if ws.readyState is no longer OPEN after hostPermission()", async () => {
    const env = installSocketGlobals();
    try {
      const dispatchMod = bundleAddonModule("src/bridge/dispatch.ts") as {
        Dispatcher: new () => Record<string, unknown>;
      };
      const socketMod = bundleAddonModule("src/bridge/socket.ts") as {
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          suspend: () => Promise<void>;
          status: () => { state: string };
        };
      };

      let hostPermCalls = 0;
      let resolveHostPerm!: (granted: boolean) => void;
      const bridge = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: () => {
          hostPermCalls += 1;
          // 1st call happens in start() before connect(); 2nd call happens in onOpen().
          if (hostPermCalls === 1) return Promise.resolve(true);
          return new Promise<boolean>((r) => {
            resolveHostPerm = r;
          });
        },
        onDirective: async () => ({}),
        extensionId: "ext_c6",
        extensionVersion: "1.811.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await waitFor(() => expect(hostPermCalls).toBe(2));

      // Socket transitions to CLOSING/CLOSED before hostPermission() finishes
      ws1.readyState = 2;
      resolveHostPerm(true);
      await new Promise((r) => setTimeout(r, 15));

      expect(ws1.sent.filter((f) => f.type === "browser.hello")).toEqual([]);
      expect(bridge.status().state).not.toBe("connected");

      await bridge.suspend();
    } finally {
      env.restore();
    }
  });

  it("C6-C9 (2): tabs.ts settle() resolves immediately on mid-load tab close and cleans up listeners", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedChrome = g.chrome;
    try {
      const updatedListeners = new Set<(id: number, change: { status?: string }, tab: Record<string, unknown>) => void>();
      const removedListeners = new Set<(id: number) => void>();

      let tabState: Record<string, unknown> | null = {
        id: 42,
        url: "https://example.com/slow",
        title: "Loading",
        status: "loading",
      };

      g.chrome = {
        tabs: {
          get: async (id: number) => {
            if (!tabState || tabState.id !== id) throw new Error("No tab with id");
            return tabState;
          },
          update: async (_id: number, _opts: Record<string, unknown>) => tabState,
          onUpdated: {
            addListener: (fn: (id: number, change: { status?: string }, tab: Record<string, unknown>) => void) => {
              updatedListeners.add(fn);
            },
            removeListener: (fn: (id: number, change: { status?: string }, tab: Record<string, unknown>) => void) => {
              updatedListeners.delete(fn);
            },
          },
          onRemoved: {
            addListener: (fn: (id: number) => void) => {
              removedListeners.add(fn);
            },
            removeListener: (fn: (id: number) => void) => {
              removedListeners.delete(fn);
            },
          },
        },
      };

      const tabsMod = bundleAddonModule("src/background/tabs.ts") as {
        navigate: (params: Record<string, unknown>, hostPermission: boolean) => Promise<Record<string, unknown>>;
      };

      // 1. Mid-load tab close resolves immediately (NOT 20s timeout!) and cleans up BOTH listeners
      const t0 = Date.now();
      const navPromise = tabsMod.navigate({ tab_id: 42, url: "https://example.com/slow" }, true);
      await waitFor(() => expect(updatedListeners.size).toBe(1));
      expect(removedListeners.size).toBe(1);

      // Closing a DIFFERENT tab must NOT resolve tab 42!
      for (const fn of [...removedListeners]) fn(999);
      await new Promise((r) => setTimeout(r, 15));
      expect(updatedListeners.size).toBe(1);
      expect(removedListeners.size).toBe(1);

      // Closing tab 42 resolves immediately with status: "unknown" and removes BOTH listeners
      tabState = null;
      for (const fn of [...removedListeners]) fn(42);

      const res = await navPromise;
      const elapsedMs = Date.now() - t0;
      expect(elapsedMs).toBeLessThan(1000);
      expect(res).toMatchObject({ tab_id: 42, status: "unknown" });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);

      // 2. Normal completion via onUpdated also removes BOTH onUpdated and onRemoved listeners
      tabState = { id: 43, url: "https://example.com/ok", title: "", status: "loading" };
      const nav2 = tabsMod.navigate({ tab_id: 43, url: "https://example.com/ok" }, true);
      await waitFor(() => expect(updatedListeners.size).toBe(1));
      expect(removedListeners.size).toBe(1);

      for (const fn of [...updatedListeners]) {
        fn(43, { status: "complete" }, { id: 43, url: "https://example.com/ok", title: "Done", status: "complete" });
      }
      const res2 = await nav2;
      expect(res2).toMatchObject({ tab_id: 43, title: "Done", status: "complete" });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);

      // 3. Tab closed BEFORE settle()'s initial chrome.tabs.get resolves immediately without leaking listeners
      let getCalls = 0;
      (g.chrome as { tabs: { get: (id: number) => Promise<unknown> } }).tabs.get = async (id: number) => {
        getCalls += 1;
        // First get() is pageTab() before chrome.tabs.update; second get() is settle()'s current()
        if (getCalls === 1) return { id, url: "https://example.com/start", status: "complete" };
        throw new Error("No tab with id");
      };
      const t3 = Date.now();
      const res3 = await tabsMod.navigate({ tab_id: 44, url: "https://example.com/gone" }, true);
      expect(Date.now() - t3).toBeLessThan(1000);
      expect(res3).toMatchObject({ tab_id: 44, status: "unknown" });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);
    } finally {
      g.chrome = savedChrome;
    }
  });
});
