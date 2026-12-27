/**
 * Cycle 5 Track 5C (`doer-c5-devices`) — Chrome add-on runtime pins (C5-C2 & C5-C5).
 *
 * Covers:
 *   1. C5-C2 (P1): `Dispatcher.inFlight` is scoped per connection generation
 *      passed from `BridgeSocket.answerCommand`, and `Dispatcher.onResult` is
 *      guarded by `isCurrent`:
 *      - A slow in-flight `req_1` on a dead socket `ws1` NEVER rejects the new
 *        daemon's `req_1` on `ws2`.
 *      - Duplicate request IDs on the SAME live socket `ws2` are still refused
 *        with `EXTENSION_ERROR: request id ... is already in flight`.
 *      - Late completions from dead socket `ws1` NEVER fire `onResult` (glow)
 *        and NEVER send stale responses onto `ws2`, while still cleaning up
 *        `dispatcher.pending` back to `0`.
 *   2. C5-C5 (P2): Real built `dist/sidepanel.html` + `dist/sidepanel.js`
 *      executed in jsdom:
 *      - `paintStatus()` resets active dictation (`listening` and `transcribing`)
 *        on `status.state !== "connected"` or `status.active === false`, stopping
 *        mic tracks, closing `AudioContext`, printing a plain notice, and
 *        allowing subsequent dictation cleanly after reconnect.
 *      - `proc.onaudioprocess` tears down the mic cleanly (once, no spam) when
 *        `post(...)` returns `false`.
 *      - `paintStatus()` clears `RecordingPanel.saving` with a retryable error
 *        note on disconnect or `active === false`, allowing Save to succeed on
 *        retry after reconnect, while leaving `#review-note` untouched when no
 *        save is in flight.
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

interface FakeSocket {
  url: string;
  readyState: number;
  sent: Array<Record<string, unknown>>;
  _emit: (ev: string, payload: unknown) => void;
  close: (code?: number, reason?: string) => void;
}

/* -------------------------------------------------------------------------- */
/*  C5-C2: Dispatcher.inFlight connection scope + stale onResult suppression   */
/* -------------------------------------------------------------------------- */

describe("Cycle 5 Chrome add-on Dispatcher + BridgeSocket runtime (C5-C2)", () => {
  async function loadBridgeModules() {
    expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);

    const req = createRequire(import.meta.url);

    // Run esbuild in a plain Node process so jsdom's cross-realm Uint8Array
    // never trips esbuild's TextEncoder invariant while C5-C5 runs in jsdom.
    function bundle(rel: string) {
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

    const dispatchMod = bundle("src/bridge/dispatch.ts") as {
      Dispatcher: new () => {
        pending: number;
        onResult?: (method: string, result: Record<string, unknown>) => void;
        register: (
          method: string,
          handler: (params: Record<string, unknown>) => Promise<Record<string, unknown>>,
        ) => void;
        dispatch: (
          frame: Record<string, unknown>,
          opts?: { scope?: string | number; isCurrent?: () => boolean },
        ) => Promise<Record<string, unknown>>;
      };
    };
    const socketMod = bundle("src/bridge/socket.ts") as {
      BridgeSocket: new (opts: Record<string, unknown>) => {
        start: () => Promise<void>;
        suspend: () => Promise<void>;
        resume: () => Promise<void>;
        isOpen: () => boolean;
      };
    };
    return { Dispatcher: dispatchMod.Dispatcher, BridgeSocket: socketMod.BridgeSocket };
  }

  function installSocketGlobals() {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    const storageLocal: Record<string, unknown> = {
      "ij.browser.pairing_token": "tok_c5_c2",
    };
    const storageSession: Record<string, unknown> = {
      "ij.browser.session": "sess_c5_c2",
    };

    g.chrome = {
      runtime: {
        id: "ext_c5",
        getManifest: () => ({ version: "1.810.1" }),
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

  it("C5-C2: slow req_1 on dead ws1 never rejects ws2 req_1 and suppresses stale onResult glow", async () => {
    const env = installSocketGlobals();
    try {
      const { Dispatcher, BridgeSocket } = await loadBridgeModules();
      const dispatcher = new Dispatcher();
      const glowEvents: Array<{ method: string; result: Record<string, unknown> }> = [];
      dispatcher.onResult = (method, result) => {
        glowEvents.push({ method, result });
      };

      let resolveWs1Nav!: (res: Record<string, unknown>) => void;
      let resolveWs2Click!: (res: Record<string, unknown>) => void;

      dispatcher.register("navigate", () => {
        return new Promise((resolve) => {
          resolveWs1Nav = resolve;
        });
      });
      dispatcher.register("read_page", async () => ({ tab_id: 22, title: "Live Page" }));
      dispatcher.register("click", () => {
        return new Promise((resolve) => {
          resolveWs2Click = resolve;
        });
      });

      const bridge = new BridgeSocket({
        dispatcher,
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c5",
        extensionVersion: "1.810.1",
        stalenessMs: 60_000,
      });

      await bridge.start();
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));

      // 1. Daemon #1 sends slow req_1 (`navigate`) on ws1 — stays in flight!
      ws1._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.command", method: "navigate", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(dispatcher.pending).toBe(1);

      // 2. Daemon #1 restarts -> bridge reconnects onto ws2 WHILE ws1's req_1 is still settling
      await bridge.suspend();
      await bridge.resume();
      const ws2 = env.sockets[1];
      ws2._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.isOpen()).toBe(true);

      // 3. Daemon #2 (fresh `_seq = count(1)`) sends its OWN req_1 (`read_page`) on ws2!
      ws2._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.command", method: "read_page", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 15));

      const ws2Responses1 = ws2.sent.filter((f) => f.type === "browser.response");
      expect(ws2Responses1).toHaveLength(1);
      expect(ws2Responses1[0]).toMatchObject({
        id: "req_1",
        type: "browser.response",
        success: true,
        result: { tab_id: 22, title: "Live Page" },
      });
      expect(glowEvents).toEqual([{ method: "read_page", result: { tab_id: 22, title: "Live Page" } }]);

      // 4. Same-socket duplicate ID on live ws2 MUST still be rejected!
      ws2._emit("message", {
        data: JSON.stringify({ id: "req_2", type: "browser.command", method: "click", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 5));
      ws2._emit("message", {
        data: JSON.stringify({ id: "req_2", type: "browser.command", method: "read_page", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 15));

      const dupRejection = ws2.sent.find(
        (f) => f.type === "browser.response" && f.id === "req_2" && f.success === false,
      );
      expect(dupRejection).toBeDefined();
      expect(String((dupRejection?.error as { message?: string } | undefined)?.message ?? "")).toContain(
        "request id req_2 is already in flight for click",
      );

      // 5. Stale ws1's slow `navigate` finally resolves -> MUST NOT send onto ws2 AND MUST NOT fire onResult!
      resolveWs1Nav({ tab_id: 99, url: "https://stale.example/" });
      await new Promise((r) => setTimeout(r, 15));

      expect(ws1.sent.filter((f) => f.type === "browser.response")).toEqual([]);
      expect(ws2.sent.filter((f) => f.type === "browser.response" && f.id === "req_1")).toHaveLength(1);
      expect(glowEvents).toEqual([{ method: "read_page", result: { tab_id: 22, title: "Live Page" } }]);

      // 6. Finish ws2's live `click` -> responds and fires onResult, pending returns to 0
      resolveWs2Click({ tab_id: 22, clicked: true });
      await new Promise((r) => setTimeout(r, 15));

      expect(glowEvents).toEqual([
        { method: "read_page", result: { tab_id: 22, title: "Live Page" } },
        { method: "click", result: { tab_id: 22, clicked: true } },
      ]);
      expect(dispatcher.pending).toBe(0);

      await bridge.suspend();
    } finally {
      env.restore();
    }
  });

  it("C5-C2: late completion after socket closes offline (no reconnect yet) suppresses onResult", async () => {
    const env = installSocketGlobals();
    try {
      const { Dispatcher, BridgeSocket } = await loadBridgeModules();
      const dispatcher = new Dispatcher();
      const glowEvents: string[] = [];
      dispatcher.onResult = (method) => {
        glowEvents.push(method);
      };
      let resolveSlow!: (res: Record<string, unknown>) => void;
      dispatcher.register("click", () => new Promise((r) => { resolveSlow = r; }));

      const bridge = new BridgeSocket({
        dispatcher,
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c5",
        extensionVersion: "1.810.1",
        stalenessMs: 60_000,
      });

      await bridge.start();
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));

      ws1._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.command", method: "click", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(dispatcher.pending).toBe(1);

      // Socket closes (daemon stopped, no ws2 yet -> this.ws === null)
      ws1._emit("close", { code: 1006, reason: "daemon stopped" });
      await new Promise((r) => setTimeout(r, 5));

      resolveSlow({ tab_id: 7 });
      await new Promise((r) => setTimeout(r, 15));

      expect(glowEvents).toEqual([]);
      expect(dispatcher.pending).toBe(0);
      await bridge.suspend();
    } finally {
      env.restore();
    }
  });
});

/* -------------------------------------------------------------------------- */
/*  C5-C5: Built sidepanel dictation & recording save reset on drop/inactive   */
/* -------------------------------------------------------------------------- */

type Message = Record<string, unknown>;

interface PanelHarness {
  sent: Message[];
  status: Record<string, unknown>;
  delivered: boolean;
  emit: (event: string, payload?: Record<string, unknown>) => void;
  restatus: () => Promise<void>;
  answer?: (message: Message) => unknown;
  /** Optional custom async handler for `panel_action` messages (e.g. deferred Promises for race tests). */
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

function transcriptText(): string {
  return el("transcript").textContent ?? "";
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
        const ans = harness.answer?.(message);
        return ans === undefined ? {} : ans;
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

interface FakeAudioRig {
  stoppedTracks: number;
  closedContexts: number;
  disconnectedProcs: number;
  lastProc: {
    onaudioprocess: ((e: { inputBuffer: { getChannelData: (ch: number) => Float32Array } }) => void) | null;
  } | null;
  fireAudioChunk: () => void;
  restore: () => void;
}

function installAudioRig(): FakeAudioRig {
  const g = globalThis as unknown as { AudioContext?: unknown };
  const hadAudioCtx = g.AudioContext;
  const origMedia = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");

  const rig: FakeAudioRig = {
    stoppedTracks: 0,
    closedContexts: 0,
    disconnectedProcs: 0,
    lastProc: null,
    fireAudioChunk() {
      rig.lastProc?.onaudioprocess?.({
        inputBuffer: {
          getChannelData: () => new Float32Array([0.1, -0.1, 0.2, -0.2]),
        },
      });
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
      getUserMedia: () =>
        Promise.resolve({
          getTracks: () => [
            {
              stop: () => {
                rig.stoppedTracks += 1;
              },
            },
          ],
        }),
    },
  });

  g.AudioContext = class {
    sampleRate = 16000;
    destination = {};
    createMediaStreamSource() {
      return { connect: () => {} };
    }
    createScriptProcessor() {
      const proc = {
        connect: () => {},
        disconnect: () => {
          rig.disconnectedProcs += 1;
        },
        onaudioprocess: null as FakeAudioRig["lastProc"] extends infer P
          ? P extends { onaudioprocess: infer H }
            ? H
            : never
          : never,
      };
      rig.lastProc = proc;
      return proc;
    }
    close() {
      rig.closedContexts += 1;
      return Promise.resolve();
    }
  };

  return rig;
}

describe("Cycle 5 built Chrome sidepanel disconnect/inactive recovery (C5-C5)", () => {
  afterEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    for (const name of Array.from(document.body.attributes).map((a) => a.name)) {
      document.body.removeAttribute(name);
    }
    delete (globalThis as unknown as { chrome?: unknown }).chrome;
  });

  async function readyConnectedPanel(): Promise<PanelHarness> {
    const h = mountBuiltPanel();
    await waitFor(() => expect(el("state-word").textContent).toBe("Connected"));
    h.emit("models", {
      models: [],
      default: { provider: "", model: "" },
      voice: { available: true, backend: "local", hint: "" },
    });
    return h;
  }

  it("C5-C5: resets transcribing and listening dictation on disconnect or active:false so mic never wedges", async () => {
    const audio = installAudioRig();
    try {
      const h = await readyConnectedPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "";
      ask.dispatchEvent(new Event("input"));

      // 1. Start dictation -> listening -> stop -> transcribing
      sendBtn.click();
      await waitFor(() => expect(document.body.dataset.voice).toBe("listening"));
      await waitFor(() => expect(audio.lastProc).not.toBeNull());

      // Click again to stop -> enters "transcribing" waiting for final transcript
      sendBtn.click();
      await waitFor(() => expect(document.body.dataset.voice).toBe("transcribing"));
      expect(audio.stoppedTracks).toBe(1);

      // 2. Socket drops while transcribing (daemon restarts before final transcript arrives)
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();

      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(errorTurns().some((t) => t.includes("Connection to Iron Jarvis was lost before dictation finished"))).toBe(
        true,
      );

      // 3. Reconnect -> clicking mic starts dictation cleanly again (NOT permanently wedged!)
      h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
      await h.restatus();
      sendBtn.click();
      await waitFor(() => expect(document.body.dataset.voice).toBe("listening"));

      // 4. Browser access flips off (state: "connected", active: false) while listening -> tears down mic!
      h.status = { ...CONNECTED_STATUS, state: "connected", active: false, access: "off" };
      await h.restatus();

      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(audio.stoppedTracks).toBe(2);
      expect(audio.closedContexts).toBe(2);
      expect(errorTurns().some((t) => t.includes("Browser access was turned off"))).toBe(true);
    } finally {
      audio.restore();
    }
  });

  it("C5-C5: proc.onaudioprocess tears down mic cleanly when post() returns false", async () => {
    const audio = installAudioRig();
    try {
      const h = await readyConnectedPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      (el("ask") as HTMLTextAreaElement).value = "";

      sendBtn.click();
      await waitFor(() => expect(document.body.dataset.voice).toBe("listening"));
      await waitFor(() => expect(audio.lastProc?.onaudioprocess).toBeTypeOf("function"));

      // Socket dies silently before panel_status arrives -> post("voice", chunk) resolves false!
      h.delivered = false;
      audio.fireAudioChunk();
      // Second chunk immediately after must NOT duplicate the error notice
      audio.fireAudioChunk();

      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      expect(audio.stoppedTracks).toBe(1);
      expect(audio.disconnectedProcs).toBe(1);
      expect(audio.closedContexts).toBe(1);

      const notices = errorTurns().filter((t) => t.includes("Dictation stopped because Iron Jarvis is not connected"));
      expect(notices).toHaveLength(1);

      // Subsequent offline panel_status must NOT emit a duplicate notice now that voiceState is idle
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      expect(
        errorTurns().filter((t) => t.includes("Dictation stopped because Iron Jarvis is not connected")),
      ).toHaveLength(1);
    } finally {
      audio.restore();
    }
  });

  it("C5-C5: clears RecordingPanel.saving on disconnect/active:false so Save can be retried", async () => {
    const h = await readyConnectedPanel();
    const steps = [
      { kind: "navigate", url: "https://books.example.com/invoices" },
      {
        kind: "click",
        target: { role: "button", name: "New invoice", tag: "button", text: "", input_type: "", css: "", unique_name: true },
      },
    ];
    h.answer = (msg) => {
      if (msg["kind"] === "record_start") return { started: true, count: 0 };
      if (msg["kind"] === "record_stop") return { found: true, steps, dropped: 0 };
      return {};
    };

    // Start & stop recording to open the review panel
    (el("record") as HTMLButtonElement).click();
    await waitFor(() => expect(document.body.dataset.recording).toBe("on"));
    (el("record-stop") as HTMLButtonElement).click();
    await waitFor(() => expect(document.body.dataset.reviewing).toBe("on"));

    // Disconnect while NOT saving -> review note must remain untouched (empty)
    h.status = { ...CONNECTED_STATUS, state: "offline" };
    await h.restatus();
    expect(el("review-note").textContent).toBe("");

    // Reconnect and click Save -> enters saving = true ("Saving…")
    h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
    await h.restatus();
    (el("review-name") as HTMLInputElement).value = "Create invoice";
    (el("review-save") as HTMLButtonElement).click();

    await waitFor(() => expect(el("review-note").textContent).toBe("Saving…"));
    const saveCalls1 = h.sent.filter((m) => m["kind"] === "panel_action" && m["action"] === "record_save");
    expect(saveCalls1).toHaveLength(1);

    // 1. Socket drops while save is in flight (PANEL_EVENT_RECORDED never arrives)
    h.status = { ...CONNECTED_STATUS, state: "offline" };
    await h.restatus();

    await waitFor(() => expect(el("review-note").dataset.tone).toBe("error"));
    expect(el("review-note").textContent).toContain("Connection to Iron Jarvis was lost before the save finished");
    expect(el("review-note").textContent).toContain("Your steps are still here");
    expect(el("review-note").textContent).not.toContain(" — ");

    // 2. Reconnect and press Save again -> MUST NOT wedge; sends a fresh record_save!
    h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
    await h.restatus();
    (el("review-save") as HTMLButtonElement).click();

    await waitFor(() =>
      expect(h.sent.filter((m) => m["kind"] === "panel_action" && m["action"] === "record_save")).toHaveLength(2),
    );
    expect(el("review-note").textContent).toBe("Saving…");

    // 3. Browser access turns off while save #2 is in flight -> clears saving with inactive note
    h.status = { ...CONNECTED_STATUS, state: "connected", active: false, access: "off" };
    await h.restatus();

    await waitFor(() => expect(el("review-note").dataset.tone).toBe("error"));
    expect(el("review-note").textContent).toContain("Browser access was turned off before the save finished");

    // 4. Turn Browser access back on and press Save #3 -> succeeds cleanly on PANEL_EVENT_RECORDED!
    h.status = { ...CONNECTED_STATUS, state: "connected", active: true, access: "interactive" };
    await h.restatus();
    (el("review-save") as HTMLButtonElement).click();
    await waitFor(() =>
      expect(h.sent.filter((m) => m["kind"] === "panel_action" && m["action"] === "record_save")).toHaveLength(3),
    );

    h.emit("recorded", { ok: true, text: 'Saved the skill "Create invoice" (2 steps).' });
    await waitFor(() => expect(document.body.dataset.reviewing).toBe("off"));
    expect(transcriptText()).toContain("Create invoice");
  });

  it("C5-C5: stale async start/chunk/stop/save callbacks never clobber a newer live session", async () => {
    const audio = installAudioRig();
    try {
      const h = await readyConnectedPanel();
      const sendBtn = el("send") as HTMLButtonElement;
      const ask = el("ask") as HTMLTextAreaElement;
      ask.value = "";
      ask.dispatchEvent(new Event("input"));

      // Deferred resolvers for each voice/save op under test
      let resolveStart1!: (ok: boolean) => void;
      let resolveChunk1!: (ok: boolean) => void;
      let resolveStop2!: (ok: boolean) => void;
      let resolveSave1!: (ok: boolean) => void;
      let startCalls = 0;
      let chunkCalls = 0;
      let stopCalls = 0;
      let saveCalls = 0;

      h.onPanelAction = (action, params) => {
        if (action === "voice") {
          const op = String(params["op"] ?? "");
          if (op === "start") {
            startCalls += 1;
            if (startCalls === 1) return new Promise<boolean>((r) => { resolveStart1 = r; });
            return true;
          }
          if (op === "chunk") {
            chunkCalls += 1;
            if (chunkCalls === 1) return new Promise<boolean>((r) => { resolveChunk1 = r; });
            return true;
          }
          if (op === "stop") {
            stopCalls += 1;
            if (stopCalls === 1) return new Promise<boolean>((r) => { resolveStop2 = r; });
            return true;
          }
        }
        if (action === "record_save") {
          saveCalls += 1;
          if (saveCalls === 1) return new Promise<boolean>((r) => { resolveSave1 = r; });
          return true;
        }
        return true;
      };

      // 1. Stale `start` #1 resolves false AFTER disconnect -> reconnect -> dictation #2 is listening
      sendBtn.click();
      await waitFor(() => expect(startCalls).toBe(1));
      expect(document.body.dataset.voice).toBe("listening");

      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));

      h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
      await h.restatus();
      sendBtn.click();
      await waitFor(() => expect(startCalls).toBe(2));
      await waitFor(() => expect(audio.lastProc?.onaudioprocess).toBeTypeOf("function"));
      expect(document.body.dataset.voice).toBe("listening");
      const errorsBeforeStaleStart = errorTurns().length;
      const tracksBeforeStaleStart = audio.stoppedTracks;

      // Late start #1 resolves false -> MUST NOT emit duplicate error or kill dictation #2!
      resolveStart1(false);
      await new Promise((r) => setTimeout(r, 20));
      expect(document.body.dataset.voice).toBe("listening");
      expect(audio.stoppedTracks).toBe(tracksBeforeStaleStart);
      expect(errorTurns()).toHaveLength(errorsBeforeStaleStart);

      // 2. Stale `chunk` #1 AND stale `stop` #1 resolve false AFTER dictation #3 is listening
      audio.fireAudioChunk(); // chunkCalls === 1 (pending!)
      await waitFor(() => expect(chunkCalls).toBe(1));

      // Click stop -> enters transcribing with stopCalls === 1 (pending!)
      sendBtn.click();
      await waitFor(() => expect(stopCalls).toBe(1));
      expect(document.body.dataset.voice).toBe("transcribing");

      // Disconnect -> reconnect -> start dictation #3
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      await waitFor(() => expect(document.body.dataset.voice).toBe("idle"));
      h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
      await h.restatus();
      sendBtn.click();
      await waitFor(() => expect(startCalls).toBe(3));
      expect(document.body.dataset.voice).toBe("listening");

      const errorsBeforeStaleStop = errorTurns().length;
      const tracksBeforeStaleStop = audio.stoppedTracks;
      resolveChunk1(false);
      resolveStop2(false);
      await new Promise((r) => setTimeout(r, 20));
      // Dictation #3 MUST still be live and listening with zero spurious errors!
      expect(document.body.dataset.voice).toBe("listening");
      expect(audio.stoppedTracks).toBe(tracksBeforeStaleStop);
      expect(errorTurns()).toHaveLength(errorsBeforeStaleStop);

      // 3. Stale `RecordingPanel.save()` #1 resolves false AFTER disconnect -> reconnect -> retry Save #2
      const steps = [
        { kind: "navigate", url: "https://books.example.com/invoices" },
        {
          kind: "click",
          target: { role: "button", name: "New invoice", tag: "button", text: "", input_type: "", css: "", unique_name: true },
        },
      ];
      h.answer = (msg) => {
        if (msg["kind"] === "record_start") return { started: true, count: 0 };
        if (msg["kind"] === "record_stop") return { found: true, steps, dropped: 0 };
        return {};
      };
      (el("record") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset.recording).toBe("on"));
      (el("record-stop") as HTMLButtonElement).click();
      await waitFor(() => expect(document.body.dataset.reviewing).toBe("on"));
      (el("review-name") as HTMLInputElement).value = "Retryable invoice";

      // Click Save #1 -> pending
      (el("review-save") as HTMLButtonElement).click();
      await waitFor(() => expect(saveCalls).toBe(1));
      expect(el("review-note").textContent).toBe("Saving…");

      // Disconnect clears saving, reconnect, click Save #2 -> resolves true ("Saving…")
      h.status = { ...CONNECTED_STATUS, state: "offline" };
      await h.restatus();
      await waitFor(() => expect(el("review-note").dataset.tone).toBe("error"));

      h.status = { ...CONNECTED_STATUS, state: "connected", active: true };
      await h.restatus();
      (el("review-save") as HTMLButtonElement).click();
      await waitFor(() => expect(saveCalls).toBe(2));
      expect(el("review-note").textContent).toBe("Saving…");

      // Stale Save #1 finally resolves false -> MUST NOT clobber Save #2's "Saving…" state!
      resolveSave1(false);
      await new Promise((r) => setTimeout(r, 20));
      expect(el("review-note").textContent).toBe("Saving…");
      // Save #2 is still in flight (`saving === true`), so another click does NOT fire save #3
      (el("review-save") as HTMLButtonElement).click();
      await new Promise((r) => setTimeout(r, 15));
      expect(saveCalls).toBe(2);

      // Final `recorded` event completes Save #2 cleanly
      h.emit("recorded", { ok: true, text: 'Saved the skill "Retryable invoice".' });
      await waitFor(() => expect(document.body.dataset.reviewing).toBe("off"));
    } finally {
      audio.restore();
    }
  });
});
