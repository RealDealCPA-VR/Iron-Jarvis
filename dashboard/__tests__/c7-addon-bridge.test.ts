/**
 * Cycle 7 Track 7C (`doer-c7-devices`) — Chrome add-on runtime pins
 * (C7-C5, C7-C8, and C7-C9).
 *
 * Covers:
 *   1. C7-C5 (P1): `src/background/tabs.ts` (`navigate` / `createTab` / `settle`):
 *      - Stale-page race: `chrome.tabs.update()` resolves while `tabs.get()`
 *        still reports the OLD page as `status: "complete"` before transitioning
 *        `loading -> complete` on the new URL -> `navigate()` MUST NOT return
 *        the old URL/title; it waits for the new document and cleans up listeners.
 *      - Missed completion/removal during `tabs.get()` race: `onUpdated("complete")`
 *        or `onRemoved` firing while `chrome.tabs.get()` is in flight MUST
 *        resolve immediately (NOT after `SETTLE_TIMEOUT_MS` 20s) with zero leaked
 *        listeners.
 *      - Same-document hash change resolves immediately on URL update; identical
 *        URL resolves via `SAME_DOC_SETTLE_MS` instead of hanging 20s.
 *      - `tabs.update()` error cleans up listeners before rejecting.
 *   2. C7-C8 (P1): `src/bridge/socket.ts` & `src/background/index.ts`:
 *      - `BridgeSocket.start()` vs `suspend()` race while `storage.local.get`
 *        or `hostPermission()` is pending MUST preserve `suspended === true`,
 *        `state === "suspended"`, and open ZERO `WebSocket` connections.
 *      - Concurrent double `start()` calls deduplicate to a single connection.
 *      - `background/index.ts` `onMessage` awaits `ready` for `"status"`,
 *        `"toggle_connection"`, and `"panel_action"` so early MV3 wake messages
 *        return real persisted state instead of uninitialized offline defaults.
 *   3. C7-C9 (P2): `src/background/downloads.ts`:
 *      - Fast blob/data download (`onCreated` + immediate `onChanged(complete)`
 *        while `tabs.query` is pending) preserves `tab_id` in the emitted
 *        `download_completed` event and leaves ZERO stale key in `storage.session`.
 *      - Fast interrupted download leaves ZERO stale key in `storage.session`.
 *      - Two concurrent `onCreated` events serialize `ORIGIN_KEY` mutations so
 *        BOTH download IDs persist without clobbering one another.
 */

import { waitFor } from "@testing-library/dom";
import { execFileSync } from "node:child_process";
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
/*  C7-C5: tabs.ts navigate() / createTab() / settle() races                  */
/* -------------------------------------------------------------------------- */

describe("C7-C5: tabs.ts navigate() and settle() race guards", () => {
  it("ignores stale pre-navigation complete status and returns the new document", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedChrome = g.chrome;
    try {
      const updatedListeners = new Set<
        (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void
      >();
      const removedListeners = new Set<(id: number) => void>();

      let tabState: Record<string, unknown> = {
        id: 10,
        url: "https://old.example/page",
        title: "Old Page",
        status: "complete",
      };

      g.chrome = {
        tabs: {
          get: async () => ({ ...tabState }),
          // Chrome resolves tabs.update() BEFORE flipping status from "complete" -> "loading"
          update: async () => ({ ...tabState }),
          onUpdated: {
            addListener: (fn: (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void) => {
              updatedListeners.add(fn);
            },
            removeListener: (fn: (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void) => {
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

      let resolved = false;
      const navPromise = tabsMod
        .navigate({ tab_id: 10, url: "https://new.example/target" }, true)
        .then((res) => {
          resolved = true;
          return res;
        });

      await waitFor(() => expect(updatedListeners.size).toBe(1));
      // Even after ticks, navigate() MUST NOT resolve prematurely with Old Page!
      await new Promise((r) => setTimeout(r, 30));
      expect(resolved).toBe(false);

      // Trailing old-page complete event before loading must also be ignored
      for (const fn of [...updatedListeners]) {
        fn(10, { status: "complete" }, { ...tabState });
      }
      await new Promise((r) => setTimeout(r, 15));
      expect(resolved).toBe(false);

      // Now Chrome transitions loading -> complete on the new URL
      tabState = { id: 10, url: "https://new.example/target", title: "", status: "loading" };
      for (const fn of [...updatedListeners]) {
        fn(10, { status: "loading" }, { ...tabState });
      }
      tabState = { id: 10, url: "https://new.example/target", title: "New Page", status: "complete" };
      for (const fn of [...updatedListeners]) {
        fn(10, { status: "complete" }, { ...tabState });
      }

      const res = await navPromise;
      expect(res).toMatchObject({
        tab_id: 10,
        url: "https://new.example/target",
        title: "New Page",
        status: "complete",
      });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);
    } finally {
      g.chrome = savedChrome;
    }
  });

  it("catches completion or tab removal firing while chrome.tabs.get() is in flight", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedChrome = g.chrome;
    try {
      const updatedListeners = new Set<
        (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void
      >();
      const removedListeners = new Set<(id: number) => void>();

      let resolveGet!: (tab: Record<string, unknown>) => void;
      let getCallCount = 0;

      g.chrome = {
        tabs: {
          create: async () => ({ id: 77, pendingUrl: "https://fast.example/cached", status: "loading" }),
          get: () => {
            getCallCount += 1;
            return new Promise<Record<string, unknown>>((resolve) => {
              resolveGet = resolve;
            });
          },
          update: async () => {
            throw new Error("bad url");
          },
          onUpdated: {
            addListener: (fn: (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void) => {
              updatedListeners.add(fn);
            },
            removeListener: (fn: (id: number, change: { status?: string; url?: string }, tab: Record<string, unknown>) => void) => {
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
        createTab: (params: Record<string, unknown>, hostPermission: boolean) => Promise<Record<string, unknown>>;
        navigate: (params: Record<string, unknown>, hostPermission: boolean) => Promise<Record<string, unknown>>;
      };

      // Case A: onUpdated("complete") fires WHILE chrome.tabs.get() is still pending
      const t0 = Date.now();
      const createPromise = tabsMod.createTab({ url: "https://fast.example/cached" }, true);
      await waitFor(() => expect(getCallCount).toBe(1));
      // Listeners MUST already be attached before tabs.get() returns!
      expect(updatedListeners.size).toBe(1);
      expect(removedListeners.size).toBe(1);

      for (const fn of [...updatedListeners]) {
        fn(77, { status: "complete" }, { id: 77, url: "https://fast.example/cached", title: "Fast", status: "complete" });
      }
      // Late tabs.get() returns stale "loading" — must not stall!
      resolveGet({ id: 77, url: "https://fast.example/cached", title: "", status: "loading" });

      const res = await createPromise;
      expect(Date.now() - t0).toBeLessThan(1000);
      expect(res).toMatchObject({ tab_id: 77, url: "https://fast.example/cached", title: "Fast" });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);

      // Case B: onRemoved fires WHILE chrome.tabs.get() is still pending
      const t1 = Date.now();
      const createPromise2 = tabsMod.createTab({ url: "https://closing.example/" }, true);
      await waitFor(() => expect(getCallCount).toBe(2));
      expect(removedListeners.size).toBe(1);
      for (const fn of [...removedListeners]) fn(77);
      resolveGet({ id: 77, url: "https://closing.example/", title: "", status: "loading" });
      const res2 = await createPromise2;
      expect(Date.now() - t1).toBeLessThan(1000);
      expect(res2.tab_id).toBe(77);
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);

      // Case C: tabs.update() failure cleans up both listeners and throws NAVIGATION_FAILED
      (g.chrome as { tabs: { get: () => Promise<Record<string, unknown>> } }).tabs.get = async () => ({
        id: 88,
        url: "https://old.example/",
        title: "Old",
        status: "complete",
      });
      await expect(tabsMod.navigate({ tab_id: 88, url: "https://fail.example/" }, true)).rejects.toThrow();
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);

      // Case D: tabs.update() flips tab to "loading" without emitting onUpdated("loading"),
      // so current() sees status === "loading", then onUpdated("complete") fires on the SAME URL.
      let reloadGets = 0;
      (g.chrome as { tabs: { get: () => Promise<Record<string, unknown>>; update: () => Promise<Record<string, unknown>> } }).tabs.get =
        async () => {
          reloadGets += 1;
          if (reloadGets === 1) {
            return { id: 90, url: "https://same.example/p", title: "Before", status: "complete" };
          }
          return { id: 90, url: "https://same.example/p", title: "Before", status: "loading" };
        };
      (g.chrome as { tabs: { update: () => Promise<Record<string, unknown>> } }).tabs.update = async () => ({
        id: 90,
        url: "https://same.example/p",
        status: "loading",
      });
      const tReload = Date.now();
      const reloadP = tabsMod.navigate({ tab_id: 90, url: "https://same.example/p" }, true);
      await waitFor(() => expect(reloadGets).toBe(2));
      await new Promise((r) => setTimeout(r, 15));
      for (const fn of [...updatedListeners]) {
        fn(90, { status: "complete" }, { id: 90, url: "https://same.example/p", title: "Reloaded", status: "complete" });
      }
      const reloadRes = await reloadP;
      expect(Date.now() - tReload).toBeLessThan(1000);
      expect(reloadRes).toMatchObject({
        tab_id: 90,
        url: "https://same.example/p",
        title: "Reloaded",
        status: "complete",
      });
      expect(updatedListeners.size).toBe(0);
      expect(removedListeners.size).toBe(0);
    } finally {
      g.chrome = savedChrome;
    }
  });
});

/* -------------------------------------------------------------------------- */
/*  C7-C8: BridgeSocket.start() vs suspend() race + background ready gate     */
/* -------------------------------------------------------------------------- */

describe("C7-C8: BridgeSocket lifecycle race & background boot readiness", () => {
  it("keeps browser suspended and opens zero sockets if suspend() runs during start()", async () => {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    try {
      const socketMod = bundleAddonModule("src/bridge/socket.ts") as {
        STORAGE_TOKEN_KEY: string;
        STORAGE_SUSPENDED_KEY: string;
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          suspend: () => Promise<void>;
          status: () => { state: string; paired: boolean };
        };
      };
      const store: Record<string, unknown> = {
        [socketMod.STORAGE_TOKEN_KEY]: "c7-paired-tok",
        [socketMod.STORAGE_SUSPENDED_KEY]: false,
      };
      let resolveStorageGet!: (val: Record<string, unknown>) => void;
      const sockets: Array<{ url: string; closed: boolean }> = [];

      g.chrome = {
        storage: {
          local: {
            get: () =>
              new Promise<Record<string, unknown>>((resolve) => {
                resolveStorageGet = resolve;
              }),
            set: async (items: Record<string, unknown>) => {
              Object.assign(store, items);
            },
            remove: async (key: string) => {
              delete store[key];
            },
          },
          session: {
            get: async () => ({}),
            set: async () => {},
          },
        },
      };

      class MockWS {
        static OPEN = 1;
        static CONNECTING = 0;
        static CLOSING = 2;
        static CLOSED = 3;
        url: string;
        readyState = 1;
        closed = false;
        constructor(url: string) {
          this.url = url;
          sockets.push(this);
        }
        addEventListener() {}
        send() {}
        close() {
          this.closed = true;
          this.readyState = 3;
        }
      }
      g.WebSocket = MockWS;

      const dispatchMod = bundleAddonModule("src/bridge/dispatch.ts") as {
        Dispatcher: new () => Record<string, unknown>;
      };

      const bridge = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c7",
        extensionVersion: "1.812.0",
      });

      // Start booting (paused on chrome.storage.local.get)
      const startP = bridge.start();
      // User clicks Disconnect (suspend) BEFORE storage.local.get resolves!
      await bridge.suspend();
      expect(store[socketMod.STORAGE_SUSPENDED_KEY]).toBe(true);
      expect(bridge.status().state).toBe("suspended");

      // Now storage.local.get resolves with the STALE pre-suspend snapshot!
      resolveStorageGet({
        [socketMod.STORAGE_TOKEN_KEY]: "c7-paired-tok",
        [socketMod.STORAGE_SUSPENDED_KEY]: false,
      });
      await startP;

      expect(bridge.status().state).toBe("suspended");
      expect(sockets.length).toBe(0);
    } finally {
      g.chrome = saved.chrome;
      g.WebSocket = saved.WebSocket;
    }
  });

  it("handles post-boot start() during suspend(), preserves metadata/browser_session after early suspend(), and avoids ?pairing=1 on early resume()", async () => {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    try {
      const dispatchMod = bundleAddonModule("src/bridge/dispatch.ts") as {
        Dispatcher: new () => Record<string, unknown>;
      };
      const socketMod = bundleAddonModule("src/bridge/socket.ts") as {
        STORAGE_TOKEN_KEY: string;
        STORAGE_SUSPENDED_KEY: string;
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          suspend: () => Promise<void>;
          resume: () => Promise<void>;
          status: () => { state: string; paired: boolean; hostPermission: boolean };
        };
      };

      type FakeWS = {
        url: string;
        readyState: number;
        sent: Array<Record<string, unknown>>;
        _emit: (ev: string, payload?: unknown) => void;
      };
      const sockets: FakeWS[] = [];
      class MockWS {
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
        _emit(ev: string, payload?: unknown) {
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

      // --- 2a: post-boot start() while suspend() storage.local.set is in flight ---
      const store2a: Record<string, unknown> = {
        [socketMod.STORAGE_TOKEN_KEY]: "c7-tok-2a",
        [socketMod.STORAGE_SUSPENDED_KEY]: false,
      };
      let releaseSet2a!: () => void;
      let holdSet2a = false;
      g.chrome = {
        storage: {
          local: {
            get: async () => ({ ...store2a }),
            set: async (items: Record<string, unknown>) => {
              if (holdSet2a) {
                await new Promise<void>((r) => {
                  releaseSet2a = r;
                });
              }
              Object.assign(store2a, items);
            },
            remove: async () => {},
          },
          session: { get: async () => ({}), set: async () => {} },
        },
      };
      const b2a = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c7",
        extensionVersion: "1.812.0",
      });
      await b2a.start();
      expect(sockets.length).toBe(1);
      holdSet2a = true;
      const suspP = b2a.suspend();
      // Post-boot onStartup/onInstalled calls start() BEFORE storage.local.set commits!
      await b2a.start();
      releaseSet2a();
      await suspP;
      expect(store2a[socketMod.STORAGE_SUSPENDED_KEY]).toBe(true);
      expect(b2a.status().state).toBe("suspended");
      expect(sockets.length).toBe(1); // zero new socket opened!

      // --- 2b: suspend() during initial start() still populates paired, hostPermission, browser_session & emits status ---
      sockets.length = 0;
      const store2b: Record<string, unknown> = {
        [socketMod.STORAGE_TOKEN_KEY]: "c7-tok-2b",
        [socketMod.STORAGE_SUSPENDED_KEY]: false,
      };
      let resolveGet2b!: (v: Record<string, unknown>) => void;
      let lastEmitted2b: Record<string, unknown> | null = null;
      g.chrome = {
        storage: {
          local: {
            get: () =>
              new Promise<Record<string, unknown>>((r) => {
                resolveGet2b = r;
              }),
            set: async (items: Record<string, unknown>) => Object.assign(store2b, items),
            remove: async () => {},
          },
          session: { get: async () => ({}), set: async () => {} },
        },
      };
      const b2b = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c7",
        extensionVersion: "1.812.0",
        onStatusChange: (s: Record<string, unknown>) => {
          lastEmitted2b = s;
        },
      });
      const start2b = b2b.start();
      await b2b.suspend();
      resolveGet2b({
        [socketMod.STORAGE_TOKEN_KEY]: "c7-tok-2b",
        [socketMod.STORAGE_SUSPENDED_KEY]: false,
      });
      await start2b;
      expect(sockets.length).toBe(0);
      expect(b2b.status()).toMatchObject({ state: "suspended", paired: true, hostPermission: true });
      expect(lastEmitted2b).toMatchObject({ state: "suspended", paired: true, hostPermission: true });

      // Subsequent resume() connects paired and sends browser.hello WITH browser_session!
      await b2b.resume();
      expect(sockets.length).toBe(1);
      expect(sockets[0].url).toContain("token=c7-tok-2b");
      sockets[0]._emit("open", {});
      await waitFor(() =>
        expect(sockets[0].sent.some((f) => f["type"] === "browser.hello")).toBe(true),
      );
      const hello = sockets[0].sent.find((f) => f["type"] === "browser.hello")!;
      expect(typeof hello["browser_session"]).toBe("string");
      expect(String(hello["browser_session"]).length).toBeGreaterThan(0);
      await b2b.suspend();

      // --- 2c: resume() during initial start() waits for token and NEVER connects with ?pairing=1 ---
      sockets.length = 0;
      const store2c: Record<string, unknown> = {
        [socketMod.STORAGE_TOKEN_KEY]: "c7-tok-2c",
        [socketMod.STORAGE_SUSPENDED_KEY]: true,
      };
      let resolveGet2c!: (v: Record<string, unknown>) => void;
      g.chrome = {
        storage: {
          local: {
            get: () =>
              new Promise<Record<string, unknown>>((r) => {
                resolveGet2c = r;
              }),
            set: async (items: Record<string, unknown>) => Object.assign(store2c, items),
            remove: async () => {},
          },
          session: { get: async () => ({}), set: async () => {} },
        },
      };
      const b2c = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c7",
        extensionVersion: "1.812.0",
      });
      const start2c = b2c.start();
      const resume2c = b2c.resume();
      await new Promise((r) => setTimeout(r, 15));
      // Must NOT have opened a ?pairing=1 socket while token is still loading!
      expect(sockets.length).toBe(0);
      resolveGet2c({
        [socketMod.STORAGE_TOKEN_KEY]: "c7-tok-2c",
        [socketMod.STORAGE_SUSPENDED_KEY]: true,
      });
      await Promise.all([start2c, resume2c]);
      expect(sockets.length).toBe(1);
      expect(sockets[0].url).toContain("token=c7-tok-2c");
      expect(sockets[0].url).not.toContain("pairing=1");
      await b2c.suspend();
    } finally {
      g.chrome = saved.chrome;
      g.WebSocket = saved.WebSocket;
    }
  });

  it("deduplicates concurrent start() calls to a single WebSocket connection", async () => {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    try {
      let getCalls = 0;
      let resolveGet!: (val: Record<string, unknown>) => void;
      const sockets: unknown[] = [];

      g.chrome = {
        storage: {
          local: {
            get: () => {
              getCalls += 1;
              return new Promise<Record<string, unknown>>((resolve) => {
                resolveGet = resolve;
              });
            },
            set: async () => {},
            remove: async () => {},
          },
          session: {
            get: async () => ({}),
            set: async () => {},
          },
        },
      };

      class MockWS {
        static OPEN = 1;
        static CONNECTING = 0;
        static CLOSING = 2;
        static CLOSED = 3;
        readyState = 0;
        constructor() {
          sockets.push(this);
        }
        addEventListener() {}
        send() {}
        close() {
          this.readyState = 3;
        }
      }
      g.WebSocket = MockWS;

      const dispatchMod = bundleAddonModule("src/bridge/dispatch.ts") as {
        Dispatcher: new () => Record<string, unknown>;
      };
      const socketMod = bundleAddonModule("src/bridge/socket.ts") as {
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          suspend: () => Promise<void>;
        };
      };

      const bridge = new socketMod.BridgeSocket({
        dispatcher: new dispatchMod.Dispatcher(),
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_c7",
        extensionVersion: "1.812.0",
      });

      const p1 = bridge.start();
      const p2 = bridge.start();
      expect(p1).toBe(p2);
      expect(getCalls).toBe(1);
      resolveGet({ "ij.browser.pairing_token": "c7-tok", "ij.browser.suspended": false });
      await Promise.all([p1, p2]);
      expect(sockets.length).toBe(1);
      await bridge.suspend();
    } finally {
      g.chrome = saved.chrome;
      g.WebSocket = saved.WebSocket;
    }
  });

  it("background/index.ts awaits ready before answering 'status' on worker wake", async () => {
    const g = globalThis as Record<string, unknown>;
    const saved = { chrome: g.chrome, WebSocket: g.WebSocket };
    try {
      let resolveStorageGet!: (val: Record<string, unknown>) => void;
      const onMessageListeners: Array<
        (msg: unknown, sender: Record<string, unknown>, respond: (v: unknown) => void) => boolean
      > = [];
      const sockets: unknown[] = [];

      const mkEvent = () => ({ addListener: () => {}, removeListener: () => {} });
      g.chrome = {
        runtime: {
          id: "ext_c7_bg",
          getManifest: () => ({ version: "1.812.0" }),
          getURL: (p: string) => `chrome-extension://ext_c7_bg/${p}`,
          sendMessage: async () => ({}),
          onMessage: {
            addListener: (
              fn: (msg: unknown, sender: Record<string, unknown>, respond: (v: unknown) => void) => boolean,
            ) => {
              onMessageListeners.push(fn);
            },
          },
          onStartup: mkEvent(),
          onInstalled: mkEvent(),
        },
        storage: {
          local: {
            get: () =>
              new Promise<Record<string, unknown>>((resolve) => {
                resolveStorageGet = resolve;
              }),
            set: async () => {},
            remove: async () => {},
          },
          session: {
            get: async () => ({}),
            set: async () => {},
          },
        },
        permissions: {
          contains: async () => true,
          onAdded: mkEvent(),
          onRemoved: mkEvent(),
        },
        tabs: {
          query: async () => [],
          onActivated: mkEvent(),
          onRemoved: mkEvent(),
          onUpdated: mkEvent(),
        },
        downloads: {
          onCreated: mkEvent(),
          onChanged: mkEvent(),
          search: async () => [],
        },
        sidePanel: {
          setPanelBehavior: async () => {},
        },
      };

      class MockWS {
        static OPEN = 1;
        static CONNECTING = 0;
        static CLOSING = 2;
        static CLOSED = 3;
        readyState = 1;
        constructor() {
          sockets.push(this);
        }
        addEventListener() {}
        send() {}
        close() {}
      }
      g.WebSocket = MockWS;

      const bgMod = bundleAddonModule("src/background/index.ts") as { ready?: Promise<void> };
      expect(bgMod.ready).toBeInstanceOf(Promise);
      expect(onMessageListeners.length).toBeGreaterThanOrEqual(1);

      // Side panel sends "status" BEFORE storage.local.get has finished!
      let statusReply: Record<string, unknown> | null = null;
      const replyP = new Promise<Record<string, unknown>>((resolve) => {
        onMessageListeners[0](
          { kind: "status" },
          { id: "ext_c7_bg", url: "chrome-extension://ext_c7_bg/dist/sidepanel.html" },
          (resp) => {
            statusReply = resp as Record<string, unknown>;
            resolve(statusReply);
          },
        );
      });

      await new Promise((r) => setTimeout(r, 20));
      // Must still be waiting on boot(), NOT returning uninitialized {state: "offline", paired: false}!
      expect(statusReply).toBeNull();

      // Now storage resolves with persisted paired + suspended state
      resolveStorageGet({ "ij.browser.pairing_token": "c7-persisted-tok", "ij.browser.suspended": true });
      const finalStatus = await replyP;
      expect(finalStatus).toMatchObject({
        state: "suspended",
        paired: true,
        hostPermission: true,
      });
      expect(sockets.length).toBe(0);
    } finally {
      g.chrome = saved.chrome;
      g.WebSocket = saved.WebSocket;
    }
  });
});

/* -------------------------------------------------------------------------- */
/*  C7-C9: downloads.ts origin attribution race & concurrent write safety     */
/* -------------------------------------------------------------------------- */

describe("C7-C9: downloads.ts fast-blob attribution & concurrent origin writes", () => {
  it("preserves tab_id and leaks zero storage on fast blob download, and serializes concurrent onCreated", async () => {
    const g = globalThis as Record<string, unknown>;
    const savedChrome = g.chrome;
    try {
      const sessionStore: Record<string, unknown> = {};
      let createdListener!: (item: { id: number }) => void;
      let changedListener!: (delta: { id: number; state?: { current: string } }) => void;

      const queryResolvers: Array<(tabs: Array<{ id: number }>) => void> = [];
      const emitted: Array<{ event: string; payload: Record<string, unknown> }> = [];

      g.chrome = {
        tabs: {
          query: () =>
            new Promise<Array<{ id: number }>>((resolve) => {
              queryResolvers.push(resolve);
            }),
        },
        storage: {
          session: {
            get: async (key: string) => {
              // Yield a tick to widen the read-modify-write race window!
              await new Promise((r) => setTimeout(r, 5));
              return { [key]: sessionStore[key] ? { ...(sessionStore[key] as Record<string, unknown>) } : undefined };
            },
            set: async (items: Record<string, unknown>) => {
              await new Promise((r) => setTimeout(r, 5));
              Object.assign(sessionStore, items);
            },
          },
        },
        downloads: {
          onCreated: {
            addListener: (fn: (item: { id: number }) => void) => {
              createdListener = fn;
            },
          },
          onChanged: {
            addListener: (fn: (delta: { id: number; state?: { current: string } }) => void) => {
              changedListener = fn;
            },
          },
          search: async ({ id }: { id: number }) => [
            {
              id,
              state: "complete",
              filename: `/tmp/export-${id}.csv`,
              url: `blob:https://app.example/${id}`,
              finalUrl: `blob:https://app.example/${id}`,
              fileSize: 2048,
              bytesReceived: 2048,
              mime: "text/csv",
              endTime: "2026-12-27T12:00:00Z",
            },
          ],
        },
      };

      const dlMod = bundleAddonModule("src/background/downloads.ts") as {
        watchDownloads: (emit: (event: string, payload: Record<string, unknown>) => void) => void;
      };
      const ORIGIN_KEY = "ij_download_origins";
      dlMod.watchDownloads((event, payload) => {
        emitted.push({ event, payload });
      });

      // 1. Fast blob export: onCreated(101) + IMMEDIATE onChanged(101, complete) while tabs.query is still pending!
      createdListener({ id: 101 });
      changedListener({ id: 101, state: { current: "complete" } });
      await waitFor(() => expect(queryResolvers.length).toBe(1));
      // Now tabs.query resolves with tab 7
      queryResolvers[0]([{ id: 7 }]);

      await waitFor(() => expect(emitted.length).toBe(1));
      expect(emitted[0].payload["download_id"]).toBe(101);
      expect(emitted[0].payload["tab_id"]).toBe(7);

      // Give any queued storage writes time to flush — MUST NOT leak "101" into session storage!
      await new Promise((r) => setTimeout(r, 30));
      const storedAfterFast = (sessionStore[ORIGIN_KEY] as Record<string, number> | undefined) ?? {};
      expect(storedAfterFast["101"]).toBeUndefined();

      // 2. Fast interrupted download while tabs.query is pending leaks zero storage
      createdListener({ id: 105 });
      changedListener({ id: 105, state: { current: "interrupted" } });
      await waitFor(() => expect(queryResolvers.length).toBe(2));
      queryResolvers[1]([{ id: 9 }]);
      await new Promise((r) => setTimeout(r, 30));
      const storedAfterInt = (sessionStore[ORIGIN_KEY] as Record<string, number> | undefined) ?? {};
      expect(storedAfterInt["105"]).toBeUndefined();

      // 3. Two concurrent onCreated events (201 on tab 21, 202 on tab 22) must BOTH persist!
      createdListener({ id: 201 });
      createdListener({ id: 202 });
      await waitFor(() => expect(queryResolvers.length).toBe(4));
      queryResolvers[2]([{ id: 21 }]);
      queryResolvers[3]([{ id: 22 }]);

      await waitFor(() => {
        const cur = (sessionStore[ORIGIN_KEY] as Record<string, number> | undefined) ?? {};
        expect(cur["201"]).toBe(21);
        expect(cur["202"]).toBe(22);
      });
    } finally {
      g.chrome = savedChrome;
    }
  });
});
