// @vitest-environment node
/**
 * Cycle 4 Track 4C (`doer-c4-devices`) — Chrome add-on BridgeSocket runtime pins (C4-4C-4).
 *
 * Covers:
 *   C4-4C-4 (P1): `answerCommand(ws, frame)`, `answerDirective(ws, frame)`, and
 *   `sendResponse(ws, ...)` guard against cross-restart `req_1` request-ID collisions
 *   by checking `ws !== this.ws` before transmitting any response. A slow in-flight
 *   command or directive (success OR failure) started on `ws1` that resolves AFTER
 *   `BridgeSocket` reconnects `ws2` MUST NOT write its stale `id: "req_1"` response
 *   onto `ws2`, while `ws2`'s own live commands and directives continue responding normally.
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

describe("Cycle 4 Chrome add-on BridgeSocket runtime (C4-4C-4)", () => {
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
      BridgeSocket: new (opts: Record<string, unknown>) => {
        start: () => Promise<void>;
        suspend: () => Promise<void>;
        resume: () => Promise<void>;
        isOpen: () => boolean;
      };
    };
  }

  function installGlobals() {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    const storageLocal: Record<string, unknown> = {
      "ij.browser.pairing_token": "tok_c4_4c_4",
    };
    const storageSession: Record<string, unknown> = {
      "ij.browser.session": "sess_c4_4c_4",
    };

    g.chrome = {
      runtime: {
        id: "ext_c4",
        getManifest: () => ({ version: "1.809.0" }),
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

  it("C4-4C-4: slow command on ws1 resolving after reconnect to ws2 never writes req_1 onto ws2", async () => {
    const env = installGlobals();
    try {
      const { BridgeSocket } = await loadBridgeSocket();
      let resolveSlowCmd!: (value: Record<string, unknown>) => void;
      let dispatchCount = 0;

      const bridge = new BridgeSocket({
        dispatcher: {
          pending: 0,
          dispatch: (frame: { id: string; method?: string }) => {
            dispatchCount += 1;
            if (dispatchCount === 1) {
              // Daemon #1 slow command (e.g. click waiting on download)
              return new Promise((resolve) => {
                resolveSlowCmd = resolve;
              });
            }
            // Daemon #2 fast command reusing id: "req_1" after daemon restart
            return Promise.resolve({
              id: frame.id,
              type: "browser.response",
              success: true,
              result: { from: "daemon-2-live", method: frame.method },
            });
          },
        },
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c4",
        extensionVersion: "1.809.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      expect(env.sockets).toHaveLength(1);
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));

      // 1. Daemon #1 sends req_1 on ws1 (still in-flight)
      ws1._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.command", method: "click", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 5));
      expect(dispatchCount).toBe(1);

      // 2. Daemon #1 restarts -> bridge reconnects as ws2
      await bridge.suspend();
      await bridge.resume();
      expect(env.sockets).toHaveLength(2);
      const ws2 = env.sockets[1];
      ws2._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));
      expect(bridge.isOpen()).toBe(true);

      // 3. Stale ws1 command finally finishes AFTER ws2 is active -> MUST NOT land on ws2!
      resolveSlowCmd({
        id: "req_1",
        type: "browser.response",
        success: true,
        result: { from: "daemon-1-STALE" },
      });
      await new Promise((r) => setTimeout(r, 15));

      const staleOnWs2 = ws2.sent.filter((f) => f.type === "browser.response");
      expect(staleOnWs2).toEqual([]);
      expect(ws1.sent.filter((f) => f.type === "browser.response")).toEqual([]);

      // 4. Daemon #2 sends its own req_1 on ws2 -> MUST receive its own live response cleanly!
      ws2._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.command", method: "read_page", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 15));

      const liveOnWs2 = ws2.sent.filter((f) => f.type === "browser.response");
      expect(liveOnWs2).toHaveLength(1);
      expect(liveOnWs2[0]).toMatchObject({
        id: "req_1",
        type: "browser.response",
        success: true,
        result: { from: "daemon-2-live", method: "read_page" },
      });

      await bridge.suspend();
    } finally {
      env.restore();
    }
  });

  it("C4-4C-4: slow directives (both resolve and reject) on ws1 never write responses onto ws2", async () => {
    const env = installGlobals();
    try {
      const { BridgeSocket } = await loadBridgeSocket();
      let resolveDirOk!: (value: Record<string, unknown>) => void;
      let rejectDirErr!: (err: Error) => void;

      const bridge = new BridgeSocket({
        dispatcher: { pending: 0, dispatch: async () => ({}) },
        hostPermission: async () => true,
        onDirective: (action: string) => {
          if (action === "slow_ok") {
            return new Promise((resolve) => {
              resolveDirOk = resolve;
            });
          }
          if (action === "slow_fail") {
            return new Promise((_resolve, reject) => {
              rejectDirErr = reject;
            });
          }
          return Promise.resolve({ ok: action });
        },
        extensionId: "ext_c4",
        extensionVersion: "1.809.0",
        stalenessMs: 60_000,
      });

      await bridge.start();
      const ws1 = env.sockets[0];
      ws1._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));

      // Kick off two slow directives on ws1 (one will resolve, one will throw)
      ws1._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.directive", action: "slow_ok", params: {} }),
      });
      ws1._emit("message", {
        data: JSON.stringify({ id: "req_2", type: "browser.directive", action: "slow_fail", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 5));

      // Reconnect onto ws2 before either directive settles
      await bridge.suspend();
      await bridge.resume();
      const ws2 = env.sockets[1];
      ws2._emit("open", {});
      await new Promise((r) => setTimeout(r, 10));

      // Settle both stale directives from ws1
      resolveDirOk({ stale: true });
      rejectDirErr(new Error("stale directive failure"));
      await new Promise((r) => setTimeout(r, 15));

      // Neither stale response (success OR error) may touch ws2!
      expect(ws2.sent.filter((f) => f.type === "browser.response")).toEqual([]);

      // Live directive on ws2 responds normally
      ws2._emit("message", {
        data: JSON.stringify({ id: "req_1", type: "browser.directive", action: "live_ping", params: {} }),
      });
      await new Promise((r) => setTimeout(r, 15));

      const liveResponses = ws2.sent.filter((f) => f.type === "browser.response");
      expect(liveResponses).toHaveLength(1);
      expect(liveResponses[0]).toMatchObject({
        id: "req_1",
        type: "browser.response",
        success: true,
        result: { ok: "live_ping" },
      });

      await bridge.suspend();
    } finally {
      env.restore();
    }
  });
});
