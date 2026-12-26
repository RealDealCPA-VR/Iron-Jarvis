// @vitest-environment node
/**
 * Cycle 1 Stage 1 (1C) — Chrome add-on bridge runtime pins (P1-7).
 *
 * Lives in the dashboard Vitest suite (where CI installs `extensions/chrome`
 * deps and builds `extensions/chrome/dist/` via `node scripts/build.mjs`,
 * mirroring `sidepanel-runtime-v1242.test.ts`). Never skips when `esbuild` or
 * the built bundle is absent: fails with the exact build command.
 *
 * Covers:
 *   1. `BridgeSocket` `active: false` (`browser.ready`) -> neutral
 *      "Browser access is off" (`tone: "off"`) via `sidepanel.describe()`.
 *   2. 2.5x keepalive staleness deadline (`STALENESS_DEADLINE_MS === 50_000`)
 *      closing a silent socket with `[4000, "keepalive timeout"]`.
 *   3. `shouldReconcileHistory()` & `applyPanelEvent("history" | "done" |
 *      "delta" | "reset")` preserving `notice` across clearTranscript and
 *      never letting live bubbles or reset inflate `lastPaintedTurns`.
 *   4. `openJarvisDesktopProtocol()` preferring `ironjarvis://computeruse` on
 *      production `:8788`, falling back on custom dev ports or protocol error.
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

describe("Cycle 1 Chrome add-on bridge runtime (P1-7)", () => {
  it("verifies active:false neutral state, keepalive staleness close, history reconcile, and protocol open", async () => {
    expect(existsSync(ESBUILD_JS), `extensions/chrome esbuild missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_BG), `extensions/chrome/dist/background.js missing. ${BUILD_HINT}`).toBe(true);
    expect(existsSync(BUILT_PANEL), `extensions/chrome/dist/sidepanel.js missing. ${BUILD_HINT}`).toBe(true);

    const req = createRequire(import.meta.url);
    const esbuild = req(ESBUILD_JS) as {
      build: (opts: Record<string, unknown>) => Promise<{ outputFiles: Array<{ text: string }> }>;
    };

    async function loadModule(entry: string, defines: Record<string, string> = {}) {
      const res = await esbuild.build({
        entryPoints: [join(ADDON_DIR, entry)],
        bundle: true,
        write: false,
        format: "cjs",
        platform: "node",
        define: {
          __IJ_DAEMON_WS__: JSON.stringify("ws://127.0.0.1:8787/browser/ws"),
          __IJ_JARVIS_URL__: JSON.stringify("http://127.0.0.1:8788/computeruse"),
          ...defines,
        },
      });
      const mod: { exports: Record<string, unknown> } = { exports: {} };
      const fn = new Function("require", "module", "exports", res.outputFiles[0].text);
      fn(req, mod, mod.exports);
      return mod.exports;
    }

    const g = globalThis as Record<string, unknown>;
    const savedGlobals = {
      chrome: g.chrome,
      document: g.document,
      window: g.window,
      WebSocket: g.WebSocket,
    };

    try {
      const createdTabs: Array<{ url?: string }> = [];
      let failProtocol = false;
      g.chrome = {
        runtime: {
          id: "ext_test",
          getManifest: () => ({ version: "1.806.1" }),
          onMessage: { addListener() {} },
          onStartup: { addListener() {} },
          onInstalled: { addListener() {} },
          sendMessage: () => Promise.resolve({}),
          getURL: (p: string) => "chrome-extension://ext_test/" + p,
        },
        storage: {
          local: {
            get: async () => ({ "ij.browser.pairing_token": "tok_1" }),
            set: async () => {},
            remove: async () => {},
          },
          session: {
            get: async () => ({ "ij.browser.session": "sess_1" }),
            set: async () => {},
          },
        },
        tabs: {
          async create(opts: { url?: string }) {
            createdTabs.push(opts);
            if (failProtocol && String(opts.url).startsWith("ironjarvis://")) {
              throw new Error("scheme blocked");
            }
            return { id: 42 };
          },
          async query() {
            return [];
          },
          onActivated: { addListener() {} },
          onRemoved: { addListener() {} },
          onUpdated: { addListener() {} },
        },
        downloads: {
          onChanged: { addListener() {} },
          onCreated: { addListener() {} },
        },
        permissions: {
          contains: async () => true,
          onAdded: { addListener() {} },
          onRemoved: { addListener() {} },
        },
        sidePanel: { setPanelBehavior: async () => {} },
        commands: { onCommand: { addListener() {} } },
      };

      type FakeNode = {
        tagName: string;
        className: string;
        dataset: Record<string, string>;
        textContent: string;
        remove: () => void;
      };
      const transcriptChildren: FakeNode[] = [];
      const fakeTranscript = {
        appendChild(node: FakeNode) {
          transcriptChildren.push(node);
          return node;
        },
        querySelector() {
          return transcriptChildren.find((n) => n.className === "turn" || n.className === "work") || null;
        },
        querySelectorAll() {
          return transcriptChildren.filter((n) => n.className === "turn" || n.className === "work");
        },
        scrollTo() {},
        scrollHeight: 0,
        scrollTop: 0,
        clientHeight: 0,
      };
      g.document = {
        body: { dataset: {} },
        getElementById: (id: string) => (id === "transcript" ? fakeTranscript : null),
        createElement(tag: string): FakeNode {
          const node: FakeNode = {
            tagName: tag.toUpperCase(),
            className: "",
            dataset: {},
            textContent: "",
            remove() {
              const idx = transcriptChildren.indexOf(node);
              if (idx >= 0) transcriptChildren.splice(idx, 1);
            },
          };
          return node;
        },
        addEventListener() {},
      };
      g.window = { addEventListener() {} };

      let lastWs: FakeWS | null = null;
      class FakeWS {
        static OPEN = 1;
        static CONNECTING = 0;
        url: string;
        readyState = 1;
        sent: string[] = [];
        closedWith: [number, string] | null = null;
        private _listeners: Record<string, Array<(p: unknown) => void>> = {};
        constructor(url: string) {
          this.url = url;
          lastWs = this;
          setTimeout(() => this._emit("open", {}), 5);
        }
        addEventListener(ev: string, cb: (p: unknown) => void) {
          (this._listeners[ev] ||= []).push(cb);
        }
        _emit(ev: string, payload: unknown) {
          for (const cb of this._listeners[ev] || []) cb(payload);
        }
        send(d: string) {
          this.sent.push(d);
        }
        close(code: number, reason: string) {
          this.readyState = 3;
          this.closedWith = [code, reason];
          this._emit("close", { code, reason });
        }
      }
      g.WebSocket = FakeWS;

      const sockMod = (await loadModule("src/bridge/socket.ts")) as {
        STALENESS_DEADLINE_MS: number;
        BridgeSocket: new (opts: Record<string, unknown>) => {
          start: () => Promise<void>;
          status: () => { active: boolean };
          suspend: () => Promise<void>;
        };
      };
      const panelMod = (await loadModule("src/sidepanel/sidepanel.ts")) as {
        describe: (status: unknown) => { word: string; tone: string };
        shouldReconcileHistory: (args: Record<string, unknown>) => boolean;
        applyPanelEvent: (ev: string, payload: Record<string, unknown>) => void;
        _historyDebugState: () => { lastPaintedTurns: number };
      };
      const bgMod = (await loadModule("src/background/index.ts")) as {
        openJarvisDesktopProtocol: (url?: string) => Promise<unknown>;
      };

      // 1. active:false -> BridgeStatus.active === false & neutral "Browser access is off"
      const bridge = new sockMod.BridgeSocket({
        dispatcher: { pending: 0, dispatch: async () => ({}) },
        hostPermission: async () => true,
        onDirective: async () => ({}),
        extensionId: "ext_test",
        extensionVersion: "1.806.1",
        stalenessMs: 40,
      });
      await bridge.start();
      await new Promise((r) => setTimeout(r, 15));
      expect(lastWs).not.toBeNull();
      lastWs!._emit("message", {
        data: JSON.stringify({ type: "browser.ready", active: false, access: "off" }),
      });
      const inactiveStatus = bridge.status();
      const inactiveDescribed = panelMod.describe(inactiveStatus);

      // 2. Keepalive staleness deadline closes silent socket with 4000
      await new Promise((r) => setTimeout(r, 65));
      const timedOutClose = lastWs!.closedWith;
      await bridge.suspend();

      // 3. paintHistory reconciliation + live DOM check: notice survives reconcile
      //    and live bubbles / PANEL_EVENT_RESET do NOT inflate lastPaintedTurns.
      const recSameTab = panelMod.shouldReconcileHistory({
        hasExistingNodes: true,
        needsSync: false,
        incomingTurns: 2,
        paintedTurns: 2,
        incomingLiveSig: "",
        paintedLiveSig: "",
        currentlyRunning: false,
      });
      const recReconnect = panelMod.shouldReconcileHistory({
        hasExistingNodes: true,
        needsSync: true,
        incomingTurns: 2,
        paintedTurns: 2,
        incomingLiveSig: "",
        paintedLiveSig: "",
        currentlyRunning: false,
      });
      const recMissedTurn = panelMod.shouldReconcileHistory({
        hasExistingNodes: true,
        needsSync: false,
        incomingTurns: 4,
        paintedTurns: 2,
        incomingLiveSig: "",
        paintedLiveSig: "",
        currentlyRunning: false,
      });

      panelMod.applyPanelEvent("history", {
        turns: [{ role: "user", text: "Old" }],
      });
      panelMod.applyPanelEvent("history", {
        notice: "Previous conversation was reset.",
        turns: [
          { role: "user", text: "Hi" },
          { role: "assistant", text: "Hello" },
        ],
        live: { question: "In progress?", answer: "Working..." },
      });
      const noticeKept = transcriptChildren.some(
        (n) => n.dataset.who === "tool" && n.textContent === "Previous conversation was reset.",
      );
      const turnsCountWithLive = panelMod._historyDebugState().lastPaintedTurns;

      panelMod.applyPanelEvent("done", {});
      panelMod.applyPanelEvent("delta", { text: "draft" });
      panelMod.applyPanelEvent("reset", {});
      const turnsCountAfterReset = panelMod._historyDebugState().lastPaintedTurns;

      // 4. Open Jarvis prefers ironjarvis://computeruse, falls back on error or dev port
      const protoOk = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8788/computeruse");
      const protoDev = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8798/computeruse");
      failProtocol = true;
      const protoFallback = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8788/computeruse");

      expect(sockMod.STALENESS_DEADLINE_MS).toBe(50_000);
      expect(inactiveStatus.active).toBe(false);
      expect(inactiveDescribed.word).toBe("Browser access is off");
      expect(inactiveDescribed.tone).toBe("off");
      expect(timedOutClose).toEqual([4000, "keepalive timeout"]);
      expect(recSameTab).toBe(false);
      expect(recReconnect).toBe(true);
      expect(recMissedTurn).toBe(true);
      expect(noticeKept).toBe(true);
      expect(turnsCountWithLive).toBe(2);
      expect(turnsCountAfterReset).toBe(2);
      expect(protoOk).toEqual({ tab_id: 42, reused: false });
      expect(protoDev).toBeNull();
      expect(protoFallback).toBeNull();
      expect(createdTabs.map((c) => c.url)).toEqual([
        "ironjarvis://computeruse",
        "ironjarvis://computeruse",
      ]);
    } finally {
      g.chrome = savedGlobals.chrome;
      g.document = savedGlobals.document;
      g.window = savedGlobals.window;
      g.WebSocket = savedGlobals.WebSocket;
    }
  });
});
