// @vitest-environment node
/**
 * Cycle 2 Track 2C (`doer-c2-devices`) — Chrome add-on bridge runtime pins (C2-25 & C2-26).
 *
 * Covers:
 *   1. C2-25: `open_jarvis` / `openJarvis()` focuses an existing Iron Jarvis tab or opens
 *      `JARVIS_URL` cleanly once via `focusOrOpen` — NEVER calls `chrome.tabs.create` with
 *      `ironjarvis://` (eliminating blank-tab leaks and unreachable HTTP fallback).
 *   2. C2-26: Side panel tracks `lastBridgeActive` alongside `lastBridgeState`:
 *      - When Browser access starts `off` (`active: false`) and flips to `active: true`
 *        while `state` remains `"connected"`, `paintStatus()` marks `needsHistorySync = true`
 *        and invokes `sendOpen()` to sync history/models/skills/local_only/auto_allow.
 *      - `el.grant.hidden` stays `true` while `status.active === false` (even when
 *        `!status.hostPermission`), and reveals only when `state === "connected" && active !== false && !hostPermission`.
 *      - Repeated `active: true` status updates do NOT spam redundant `sendOpen()` calls.
 */

import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const ADDON_DIR = resolve(process.cwd(), "..", "extensions", "chrome");
const ESBUILD_JS = join(ADDON_DIR, "node_modules", "esbuild", "lib", "main.js");
const BUILT_BG = join(ADDON_DIR, "dist", "background.js");
const BUILT_PANEL = join(ADDON_DIR, "dist", "sidepanel.js");

const BUILD_HINT =
  "Run `pnpm install --frozen-lockfile && node scripts/build.mjs` in extensions/chrome " +
  "(CI runs this before the dashboard suite).";

describe("Cycle 2 Chrome add-on bridge runtime (C2-25 & C2-26)", () => {
  it("C2-25: open_jarvis reuses existing dashboard tab and never spawns blank ironjarvis:// tabs", async () => {
    expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);

    const req = createRequire(import.meta.url);
    const esbuild = req(ESBUILD_JS) as {
      build: (opts: Record<string, unknown>) => Promise<{ outputFiles: Array<{ text: string }> }>;
    };

    const g = globalThis as Record<string, unknown>;
    const savedGlobals = { chrome: g.chrome, WebSocket: g.WebSocket };

    try {
      const createdTabs: Array<{ url?: string; active?: boolean }> = [];
      const updatedTabs: Array<{ id: number; active?: boolean }> = [];
      const focusedWindows: number[] = [];
      const messageListeners: Array<(msg: unknown, sender: unknown, respond: (r: unknown) => void) => void> = [];
      let openTabs: Array<{ id: number; windowId: number; url: string }> = [];

      g.chrome = {
        runtime: {
          id: "ext_c2",
          getManifest: () => ({ version: "1.807.2" }),
          onMessage: {
            addListener(fn: (msg: unknown, sender: unknown, respond: (r: unknown) => void) => void) {
              messageListeners.push(fn);
            },
          },
          onStartup: { addListener() {} },
          onInstalled: { addListener() {} },
          sendMessage: () => Promise.resolve({}),
          getURL: (p: string) => "chrome-extension://ext_c2/" + p,
        },
        storage: {
          local: { get: async () => ({}), set: async () => {}, remove: async () => {} },
          session: { get: async () => ({}), set: async () => {} },
        },
        tabs: {
          async query() {
            return openTabs;
          },
          async update(id: number, opts: { active?: boolean }) {
            updatedTabs.push({ id, ...opts });
            return { id };
          },
          async create(opts: { url?: string; active?: boolean }) {
            createdTabs.push(opts);
            const tab = { id: 100 + createdTabs.length, windowId: 7, url: String(opts.url ?? "") };
            openTabs.push(tab);
            return tab;
          },
          onActivated: { addListener() {} },
          onRemoved: { addListener() {} },
          onUpdated: { addListener() {} },
        },
        windows: {
          async update(winId: number) {
            focusedWindows.push(winId);
            return { id: winId };
          },
        },
        downloads: { onChanged: { addListener() {} }, onCreated: { addListener() {} } },
        permissions: {
          contains: async () => true,
          onAdded: { addListener() {} },
          onRemoved: { addListener() {} },
        },
        sidePanel: { setPanelBehavior: async () => {} },
        commands: { onCommand: { addListener() {} } },
      };

      g.WebSocket = class {
        static OPEN = 1;
        static CONNECTING = 0;
        readyState = 3;
        addEventListener() {}
        close() {}
      };

      const res = await esbuild.build({
        entryPoints: [join(ADDON_DIR, "src/background/index.ts")],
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

      const listener = messageListeners[0];
      expect(listener).toBeTypeOf("function");

      const sendOpenJarvis = () =>
        new Promise<Record<string, unknown>>((resolveMsg) => {
          listener(
            { kind: "open_jarvis" },
            { id: "ext_c2", url: "chrome-extension://ext_c2/dist/sidepanel.html" },
            (resp) => resolveMsg(resp as Record<string, unknown>),
          );
        });

      // First click opens ONE HTTP tab (never ironjarvis://)
      const first = await sendOpenJarvis();
      expect(first).toEqual({ opened: true, reused: false });
      expect(createdTabs).toEqual([{ url: "http://127.0.0.1:8788/computeruse", active: true }]);

      // Second click focuses the existing tab instead of leaking a duplicate or blank tab
      const second = await sendOpenJarvis();
      expect(second).toEqual({ opened: true, reused: true });
      expect(createdTabs).toHaveLength(1);
      expect(updatedTabs).toEqual([{ id: 101, active: true }]);
      expect(focusedWindows).toEqual([7]);
      expect(createdTabs.some((t) => String(t.url).startsWith("ironjarvis://"))).toBe(false);
    } finally {
      g.chrome = savedGlobals.chrome;
      g.WebSocket = savedGlobals.WebSocket;
    }
  });

  it("C2-26: side panel resyncs sendOpen on active false->true and hides Grant while inactive", async () => {
    expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_PANEL), `extensions/chrome/dist/sidepanel.js missing. ${BUILD_HINT}`).toBe(true);

    const req = createRequire(import.meta.url);
    const esbuild = req(ESBUILD_JS) as {
      build: (opts: Record<string, unknown>) => Promise<{ outputFiles: Array<{ text: string }> }>;
    };

    const g = globalThis as Record<string, unknown>;
    const savedGlobals = {
      chrome: g.chrome,
      document: g.document,
      window: g.window,
      WebSocket: g.WebSocket,
    };

    try {
      const sentMessages: Array<Record<string, unknown>> = [];
      const grantEl = { hidden: false, addEventListener() {} };
      const stateEl = { dataset: {} as Record<string, string> };
      const wordEl = { textContent: "" };
      const noteEl = { textContent: "" };
      const accessEl = { textContent: "", title: "" };
      const toggleEl = { textContent: "", hidden: false, addEventListener() {} };

      const byId: Record<string, unknown> = {
        grant: grantEl,
        state: stateEl,
        "state-word": wordEl,
        note: noteEl,
        access: accessEl,
        toggle: toggleEl,
      };

      g.chrome = {
        runtime: {
          id: "ext_c2",
          getManifest: () => ({ version: "1.807.2" }),
          onMessage: { addListener() {} },
          sendMessage: async (msg: Record<string, unknown>) => {
            sentMessages.push(msg);
            return { sent: true };
          },
          getURL: (p: string) => "chrome-extension://ext_c2/" + p,
        },
        storage: {
          local: {
            get: async () => ({ "ij.browser.pairing_token": "tok_c2" }),
            set: async () => {},
            remove: async () => {},
          },
          session: {
            get: async () => ({ "ij.browser.session": "sess_c2" }),
            set: async () => {},
          },
        },
        tabs: {
          async query() {
            return [{ id: 5, windowId: 1, active: true, url: "https://example.com" }];
          },
          onActivated: { addListener() {} },
          onUpdated: { addListener() {} },
        },
      };

      g.document = {
        body: { dataset: {} as Record<string, string> },
        getElementById: (id: string) => byId[id] ?? null,
        createElement: () => ({ className: "", dataset: {}, textContent: "", remove() {} }),
        addEventListener() {},
      };
      g.window = { addEventListener() {} };

      let lastWs: FakeWS | null = null;
      class FakeWS {
        static OPEN = 1;
        static CONNECTING = 0;
        readyState = 1;
        private _listeners: Record<string, Array<(p: unknown) => void>> = {};
        constructor() {
          lastWs = this;
          setTimeout(() => this._emit("open", {}), 5);
        }
        addEventListener(ev: string, cb: (p: unknown) => void) {
          (this._listeners[ev] ||= []).push(cb);
        }
        _emit(ev: string, payload: unknown) {
          for (const cb of this._listeners[ev] || []) cb(payload);
        }
        send() {}
        close() {
          this.readyState = 3;
        }
      }
      g.WebSocket = FakeWS;

      async function loadMod(entry: string) {
        const res = await esbuild.build({
          entryPoints: [join(ADDON_DIR, entry)],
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
        return mod.exports;
      }

      const sockMod = (await loadMod("src/bridge/socket.ts")) as {
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          status: () => Record<string, unknown>;
          suspend: () => Promise<void>;
        };
      };
      const panelMod = (await loadMod("src/sidepanel/sidepanel.ts")) as {
        paintStatus: (status: Record<string, unknown>) => void;
        _historyDebugState: () => { needsHistorySync: boolean };
      };

      const statusStream: Array<Record<string, unknown>> = [];
      const bridge = new sockMod.BridgeSocket({
        dispatcher: { pending: 0, dispatch: async () => ({}) },
        hostPermission: async () => false,
        onDirective: async () => ({}),
        extensionId: "ext_c2",
        extensionVersion: "1.807.2",
        stalenessMs: 60_000,
        onStatusChange: (s: Record<string, unknown>) => statusStream.push(s),
      });
      await bridge.start();
      await new Promise((r) => setTimeout(r, 15));
      expect(lastWs).not.toBeNull();

      // 1. Daemon reports Browser access OFF (active: false, hostPermission: false)
      lastWs!._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: false, access: "off" }),
      });
      const offStatus = bridge.status();
      expect(offStatus.state).toBe("connected");
      expect(offStatus.active).toBe(false);

      sentMessages.length = 0;
      panelMod.paintStatus(offStatus);
      // Grant button MUST be hidden while Browser access is off!
      expect(grantEl.hidden).toBe(true);
      expect(wordEl.textContent).toBe("Browser access is off");
      expect(sentMessages.filter((m) => m.kind === "panel_action" && m.action === "open")).toHaveLength(0);

      // 2. User enables Browser access -> daemon sends browser.ready {active: true, access: "interactive"}
      //    state is STILL "connected", but active flipped false -> true!
      lastWs!._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: true, access: "interactive" }),
      });
      const onStatus = bridge.status();
      expect(onStatus.state).toBe("connected");
      expect(onStatus.active).toBe(true);
      expect(onStatus.access).toBe("interactive");

      panelMod.paintStatus(onStatus);
      await new Promise((r) => setTimeout(r, 15));

      // Grant button now appears (connected + active + !hostPermission)
      expect(grantEl.hidden).toBe(false);
      // needsHistorySync marked dirty AND sendOpen() fired!
      expect(panelMod._historyDebugState().needsHistorySync).toBe(true);
      const openCalls = sentMessages.filter((m) => m.kind === "panel_action" && m.action === "open");
      expect(openCalls).toHaveLength(1);

      // 3. Another active:true status update (e.g. hostPermission granted) does NOT spam redundant sendOpen()
      panelMod.paintStatus({ ...onStatus, hostPermission: true });
      await new Promise((r) => setTimeout(r, 15));
      expect(grantEl.hidden).toBe(true);
      expect(sentMessages.filter((m) => m.kind === "panel_action" && m.action === "open")).toHaveLength(1);

      await bridge.suspend();
    } finally {
      g.chrome = savedGlobals.chrome;
      g.document = savedGlobals.document;
      g.window = savedGlobals.window;
      g.WebSocket = savedGlobals.WebSocket;
    }
  });
});
