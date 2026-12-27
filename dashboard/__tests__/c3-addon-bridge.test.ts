// @vitest-environment node
/**
 * Cycle 3 Track 3C (`doer-c3-devices`) — Chrome add-on BridgeSocket runtime pins (C3-C5 & C3-C6).
 *
 * Covers:
 *   1. C3-C5: Waiting-socket promotion (`browser.ready` `active: false -> true`)
 *      automatically calls `announce()` to refresh `hostPermission` and re-send
 *      `browser.hello` (whose initial send was discarded while the daemon held
 *      the socket waiting). Steady-state `active: true -> true` updates do NOT
 *      spam redundant `browser.hello` frames.
 *   2. C3-C6: Stale socket `onClose`, `onMessage`, and `error` events guard with
 *      `if (ws !== this.ws) return;` so an older socket closing asynchronously
 *      after `suspend()` -> `resume()` or reconnect NEVER orphans the live socket,
 *      NEVER clobbers `lastError`/state, and NEVER wipes a newly paired token in
 *      memory or `chrome.storage.local` on a stale `1008` close.
 */

import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const ADDON_DIR = resolve(process.cwd(), "..", "extensions", "chrome");
const ESBUILD_JS = join(ADDON_DIR, "node_modules", "esbuild", "lib", "main.js");
const BUILT_BG = join(ADDON_DIR, "dist", "background.js");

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

describe("Cycle 3 Chrome add-on BridgeSocket runtime (C3-C5 & C3-C6)", () => {
  async function loadBridgeSocket() {
    expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);

    const req = createRequire(import.meta.url);
    const esbuild = req(ESBUILD_JS) as {
      build: (opts: Record<string, unknown>) => Promise<{ outputFiles: Array<{ text: string }> }>;
    };

    const res = await esbuild.build({
      entryPoints: [join(ADDON_DIR, "src/bridge/socket.ts")],
      bundle: true,
      write: false,
      format: "cjs",
      platform: "node",
      define: {
        __IJ_DAEMON_WS__: JSON.stringify("ws://127.0.0.1:8787/browser/ws"),
        __IJ_JARVIS_URL__: JSON.stringify("http://127.0.0.1:8788/computeruse"),
      },
    });
    const mod: { exports: Record<string, unknown> } = { exports: {} };
    new Function("require", "module", "exports", res.outputFiles[0].text)(req, mod, mod.exports);
    return mod.exports as {
      STORAGE_TOKEN_KEY: string;
      BridgeSocket: new (opts: Record<string, unknown>) => {
        start: () => Promise<void>;
        connect: () => void;
        suspend: () => Promise<void>;
        resume: () => Promise<void>;
        isOpen: () => boolean;
        status: () => {
          state: string;
          paired: boolean;
          hostPermission: boolean;
          active: boolean;
          access: string;
          lastError: string;
        };
      };
    };
  }

  it("C3-C5: onReady re-announces browser.hello and refreshes hostPermission on active false -> true", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedGlobals = { chrome: g.chrome, WebSocket: g.WebSocket };

    try {
      const storageLocal: Record<string, unknown> = {
        "ij.browser.pairing_token": "tok_c3_c5",
      };
      const storageSession: Record<string, unknown> = {
        "ij.browser.session": "sess_c3_c5",
      };

      g.chrome = {
        runtime: {
          id: "ext_c3",
          getManifest: () => ({ version: "1.808.0" }),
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

      const { BridgeSocket } = await loadBridgeSocket();
      let permState = false;
      const bridge = new BridgeSocket({
        dispatcher: { pending: 0, dispatch: async () => ({}) },
        hostPermission: async () => permState,
        onDirective: async () => ({}),
        extensionId: "ext_c3",
        extensionVersion: "1.808.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      expect(sockets).toHaveLength(1);
      const ws = sockets[0];

      // 1. Socket opens while daemon has Browser access OFF -> sends hello #1 (discarded by daemon)
      ws._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));
      const hellosAfterOpen = ws.sent.filter((f) => f.type === "browser.hello");
      expect(hellosAfterOpen).toHaveLength(1);
      expect(hellosAfterOpen[0].host_permission).toBe(false);

      // 2. Daemon replies browser.ready {active: false, access: "off"}
      ws._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: false, access: "off" }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.status().active).toBe(false);
      expect(ws.sent.filter((f) => f.type === "browser.hello")).toHaveLength(1);

      // 3. Site access is now granted, and user enables Browser access in Iron Jarvis ->
      //    daemon promotes socket and sends browser.ready {active: true, access: "interactive"}
      permState = true;
      ws._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: true, access: "interactive" }),
      });
      await new Promise((r) => setTimeout(r, 15));

      const hellosAfterPromote = ws.sent.filter((f) => f.type === "browser.hello");
      expect(hellosAfterPromote).toHaveLength(2);
      expect(hellosAfterPromote[1].host_permission).toBe(true);
      expect(hellosAfterPromote[1].extension_version).toBe("1.808.0");
      expect(hellosAfterPromote[1].browser_session).toBe("sess_c3_c5");
      expect(bridge.status().active).toBe(true);
      expect(bridge.status().hostPermission).toBe(true);

      // 4. Subsequent active: true -> active: true update does NOT spam redundant hello
      ws._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: true, access: "read_only" }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(ws.sent.filter((f) => f.type === "browser.hello")).toHaveLength(2);

      await bridge.suspend();
    } finally {
      g.chrome = savedGlobals.chrome;
      g.WebSocket = savedGlobals.WebSocket;
    }
  });

  it("C3-C6: stale socket close/message/error never clobbers live socket or wipes freshly paired token on stale 1008", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedGlobals = { chrome: g.chrome, WebSocket: g.WebSocket };

    try {
      const storageLocal: Record<string, unknown> = {
        "ij.browser.pairing_token": "tok_old_c3",
      };
      const storageSession: Record<string, unknown> = {
        "ij.browser.session": "sess_c3_c6",
      };

      g.chrome = {
        runtime: {
          id: "ext_c3",
          getManifest: () => ({ version: "1.808.0" }),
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
          // Deliberately do NOT emit "close" synchronously — mirrors real WebSocket async close!
          this.readyState = 3;
        }
      }
      g.WebSocket = MockWS;

      const { BridgeSocket, STORAGE_TOKEN_KEY } = await loadBridgeSocket();
      const bridge = new BridgeSocket({
        dispatcher: { pending: 0, dispatch: async () => ({}) },
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c3",
        extensionVersion: "1.808.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      expect(sockets).toHaveLength(1);
      const ws1 = sockets[0];
      ws1._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.status().state).toBe("connected");

      // Suspend -> resume rapidly creates ws2 BEFORE ws1's async "close" fires!
      await bridge.suspend();
      await bridge.resume();
      expect(sockets).toHaveLength(2);
      const ws2 = sockets[1];
      ws2._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));
      ws2._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: true, access: "interactive" }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.isOpen()).toBe(true);
      expect(bridge.status().state).toBe("connected");

      // 1. Stale ws1 emits error, stale message (active: false), and normal close (1000)
      ws1._emit("error", {});
      ws1._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: false, access: "off" }),
      });
      ws1._emit("close", { code: 1000, reason: "closed by the user" });
      await new Promise((r) => setTimeout(r, 10));

      // Live ws2 MUST stay completely unaffected!
      expect(bridge.isOpen()).toBe(true);
      expect(bridge.status().state).toBe("connected");
      expect(bridge.status().active).toBe(true);
      expect(bridge.status().access).toBe("interactive");
      expect(bridge.status().lastError).toBe("");
      expect(sockets).toHaveLength(2);

      // 2. Live ws2 receives a newly paired token, THEN stale ws1 closes with 1008
      ws2._emit("message", {
        data: JSON.stringify({ type: "browser.paired", token: "tok_new_c3" }),
      });
      await new Promise((r) => setTimeout(r, 10));
      expect(storageLocal[STORAGE_TOKEN_KEY]).toBe("tok_new_c3");

      ws1._emit("close", { code: 1008, reason: "revoked" });
      await new Promise((r) => setTimeout(r, 15));

      // Stale 1008 MUST NOT wipe the freshly paired token in storage OR memory, nor close ws2!
      expect(storageLocal[STORAGE_TOKEN_KEY]).toBe("tok_new_c3");
      expect(bridge.status().paired).toBe(true);
      expect(bridge.isOpen()).toBe(true);
      expect(bridge.status().state).toBe("connected");
      expect(bridge.status().lastError).toBe("");

      await bridge.suspend();
    } finally {
      g.chrome = savedGlobals.chrome;
      g.WebSocket = savedGlobals.WebSocket;
    }
  });
});
