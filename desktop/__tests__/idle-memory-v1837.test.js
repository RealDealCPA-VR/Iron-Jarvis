"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");

function liftFunction(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 3);
}

function liftDecl(src, name) {
  const re = new RegExp(`^(?:const|let) ${name} = [\\s\\S]*?;`, "m");
  const m = re.exec(src);
  assert.ok(m, `Could not find declaration ${name}`);
  return m[0];
}

test("v1.837.0: safe Chromium GPU/raster memory switches are applied before app.whenReady()", () => {
  const applyIdx = MAIN_SRC.indexOf("applyMemoryTuningSwitches(app && app.commandLine);");
  const readyIdx = MAIN_SRC.indexOf("app.whenReady().then(startup);");
  assert.notEqual(applyIdx, -1, "applyMemoryTuningSwitches call missing");
  assert.notEqual(readyIdx, -1, "app.whenReady().then(startup) missing");
  assert.ok(applyIdx < readyIdx, "Chromium switches must be applied before app.whenReady().then(startup)");

  const code = [
    liftDecl(MAIN_SRC, "CHROMIUM_MEMORY_SWITCHES"),
    liftFunction(MAIN_SRC, "function applyMemoryTuningSwitches("),
  ].join("\n\n");

  const ctx = vm.createContext({});
  vm.runInContext(code, ctx);

  // Applies conservative switches without destructive flags.
  const appended = [];
  const fakeCmdLine = {
    hasSwitch: () => false,
    appendSwitch: (flag, val) => appended.push([flag, val]),
  };
  const res = JSON.parse(JSON.stringify(ctx.applyMemoryTuningSwitches(fakeCmdLine)));
  assert.deepEqual(res, [
    ["num-raster-threads", "2"],
    ["gpu-program-cache-size-kb", "8192"],
  ]);
  assert.deepEqual(appended, [
    ["num-raster-threads", "2"],
    ["gpu-program-cache-size-kb", "8192"],
  ]);

  // Never appends switches that disable GPU or nuke shader disk cache.
  const flagNames = appended.map(([f]) => f);
  assert.ok(!flagNames.includes("disable-gpu"));
  assert.ok(!flagNames.includes("disable-gpu-shader-disk-cache"));
  assert.ok(!flagNames.includes("single-process"));

  // Respects user/test pre-set switches (never overwrites).
  const appended2 = [];
  const presetCmdLine = {
    hasSwitch: (flag) => flag === "num-raster-threads",
    appendSwitch: (flag, val) => appended2.push([flag, val]),
  };
  ctx.applyMemoryTuningSwitches(presetCmdLine);
  assert.deepEqual(appended2, [["gpu-program-cache-size-kb", "8192"]]);

  // Null/unavailable commandLine is a safe no-op.
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.applyMemoryTuningSwitches(null))), []);
});

test("v1.837.0: minimized idle trim fires after 60s only while still minimized, cancels on restore/show/close, and preserves caches", () => {
  const timers = [];
  const code = [
    liftDecl(MAIN_SRC, "MINIMIZE_IDLE_TRIM_MS"),
    liftDecl(MAIN_SRC, "TRAY_IDLE_TRIM_MS"),
    liftDecl(MAIN_SRC, "_minimizeIdleTimer"),
    liftDecl(MAIN_SRC, "_trayIdleTimer"),
    liftFunction(MAIN_SRC, "function cancelMinimizeIdleTrim("),
    liftFunction(MAIN_SRC, "function cancelTrayIdleTrim("),
    liftFunction(MAIN_SRC, "function runMinimizedIdleTrim("),
    liftFunction(MAIN_SRC, "function scheduleMinimizeIdleTrim("),
    liftFunction(MAIN_SRC, "function runTrayIdleTrim("),
    liftFunction(MAIN_SRC, "function scheduleTrayIdleTrim("),
    liftFunction(MAIN_SRC, "function installMainWindowIdleReclaim("),
  ].join("\n\n");

  let gcCalls = 0;
  const ctx = vm.createContext({
    setTimeout: (fn, ms) => {
      const t = { fn, ms, live: true, unrefCalled: false, unref() { this.unrefCalled = true; } };
      timers.push(t);
      return t;
    },
    clearTimeout: (t) => {
      if (t) t.live = false;
    },
    global: { gc: () => { gcCalls += 1; } },
    BrowserWindow: { getAllWindows: () => [] },
    session: { defaultSession: null },
  });
  vm.runInContext(code, ctx);

  function makeWin() {
    const win = new EventEmitter();
    win._destroyed = false;
    win._minimized = false;
    win.throttling = [];
    win.sent = [];
    win.isDestroyed = () => win._destroyed;
    win.isMinimized = () => win._minimized;
    win.webContents = {
      isDestroyed: () => win._destroyed,
      setBackgroundThrottling: (v) => win.throttling.push(v),
      send: (ch, payload) => win.sent.push([ch, payload]),
    };
    return win;
  }

  const fireAll = () => {
    for (const t of timers.splice(0)) {
      if (t.live) t.fn();
    }
  };

  // 1) Minimize and stay minimized -> timer is 60s, unref'd, trims once.
  const w1 = makeWin();
  ctx.installMainWindowIdleReclaim(w1);
  w1._minimized = true;
  w1.emit("minimize");
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 60000);
  assert.equal(timers[0].unrefCalled, true);
  fireAll();
  assert.deepEqual(w1.throttling, [true]);
  assert.equal(w1.sent.length, 1);
  assert.equal(w1.sent[0][0], "memory:trim");
  assert.equal(w1.sent[0][1].reason, "minimized");
  assert.equal(gcCalls, 1);

  // 2) Minimize then restore before 60s -> timer cancelled, nothing trimmed.
  const w2 = makeWin();
  ctx.installMainWindowIdleReclaim(w2);
  w2._minimized = true;
  w2.emit("minimize");
  w2._minimized = false;
  w2.emit("restore");
  fireAll();
  assert.deepEqual(w2.throttling, []);
  assert.deepEqual(w2.sent, []);
  assert.equal(gcCalls, 1);

  // 3) Race: timer fires after window already un-minimized or destroyed -> safe no-op.
  const w3 = makeWin();
  assert.equal(ctx.runMinimizedIdleTrim(w3), false);
  w3._minimized = true;
  w3._destroyed = true;
  assert.equal(ctx.runMinimizedIdleTrim(w3), false);

  // 4) Repeated minimize events deduplicate to one live timer.
  const w4 = makeWin();
  ctx.installMainWindowIdleReclaim(w4);
  w4._minimized = true;
  w4.emit("minimize");
  w4.emit("minimize");
  assert.equal(timers.filter((t) => t.live).length, 1);
  w4.emit("closed");
  assert.equal(timers.filter((t) => t.live).length, 0);
});

test("v1.837.0: tray idle trim runs only when zero BrowserWindows remain and preserves disk/code caches", () => {
  const timers = [];
  const code = [
    liftDecl(MAIN_SRC, "MINIMIZE_IDLE_TRIM_MS"),
    liftDecl(MAIN_SRC, "TRAY_IDLE_TRIM_MS"),
    liftDecl(MAIN_SRC, "_minimizeIdleTimer"),
    liftDecl(MAIN_SRC, "_trayIdleTimer"),
    liftFunction(MAIN_SRC, "function cancelTrayIdleTrim("),
    liftFunction(MAIN_SRC, "function runTrayIdleTrim("),
    liftFunction(MAIN_SRC, "function scheduleTrayIdleTrim("),
  ].join("\n\n");

  let windows = [];
  let hostResolverCleared = 0;
  let forbiddenCacheCleared = 0;
  let gcCalls = 0;

  const fakeSession = {
    clearHostResolverCache: () => {
      hostResolverCleared += 1;
      return Promise.resolve();
    },
    clearCache: () => {
      forbiddenCacheCleared += 1;
      return Promise.resolve();
    },
    clearCodeCaches: () => {
      forbiddenCacheCleared += 1;
      return Promise.resolve();
    },
    clearStorageData: () => {
      forbiddenCacheCleared += 1;
      return Promise.resolve();
    },
  };

  const ctx = vm.createContext({
    setTimeout: (fn, ms) => {
      const t = { fn, ms, live: true, unrefCalled: false, unref() { this.unrefCalled = true; } };
      timers.push(t);
      return t;
    },
    clearTimeout: (t) => {
      if (t) t.live = false;
    },
    global: { gc: () => { gcCalls += 1; } },
    BrowserWindow: { getAllWindows: () => windows },
    session: { defaultSession: fakeSession },
  });
  vm.runInContext(code, ctx);

  // Zero live windows -> reclaims transient resolver cache + GC, never touches disk/code/storage caches.
  ctx.scheduleTrayIdleTrim();
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 2000);
  assert.equal(timers[0].unrefCalled, true);
  timers.splice(0).forEach((t) => { if (t.live) t.fn(); });
  assert.equal(hostResolverCleared, 1);
  assert.equal(gcCalls, 1);
  assert.equal(forbiddenCacheCleared, 0);

  // If a pop-out or Quick Ask window is still alive -> skips trim cleanly.
  windows = [{ isDestroyed: () => false }];
  assert.equal(ctx.runTrayIdleTrim(), false);
  assert.equal(hostResolverCleared, 1);
  assert.equal(gcCalls, 1);
  assert.equal(forbiddenCacheCleared, 0);
});

test("v1.837.0: main.js wiring preserves hideToTray/createMainWindow pins and clears loadingWin/timers on teardown", () => {
  // hideToTray stays compact (<= 600 chars for test_desktop_lifecycle_v1192) and calls scheduleTrayIdleTrim.
  const hideMatch = /function hideToTray\(\) \{([\s\S]{0,600}?)\n\}/.exec(MAIN_SRC);
  assert.ok(hideMatch, "hideToTray exceeded 600-char pin or moved");
  assert.ok(hideMatch[1].includes("scheduleTrayIdleTrim();"), "hideToTray must schedule tray idle trim");

  // createMainWindow wires installMainWindowIdleReclaim BEFORE mainWin.loadURL(DASHBOARD_URL).
  const createStart = MAIN_SRC.indexOf("function createMainWindow(");
  const createTail = MAIN_SRC.indexOf("mainWin.loadURL(DASHBOARD_URL);", createStart);
  const wireIdx = MAIN_SRC.indexOf("installMainWindowIdleReclaim(mainWin);", createStart);
  assert.ok(wireIdx > createStart && wireIdx < createTail, "installMainWindowIdleReclaim must run before loadURL tail");

  // createLoadingWindow nulls loadingWin on closed so early close never leaks a ref.
  const loadingBody = liftFunction(MAIN_SRC, "function createLoadingWindow(");
  assert.ok(loadingBody.includes('loadingWin.on("closed"'), "loadingWin must clear ref on closed");

  // will-quit clears both idle reclaim timers.
  const willQuitIdx = MAIN_SRC.indexOf('app.on("will-quit"');
  const willQuitTail = MAIN_SRC.slice(willQuitIdx, willQuitIdx + 1200);
  assert.ok(willQuitTail.includes("cancelMinimizeIdleTrim();"));
  assert.ok(willQuitTail.includes("cancelTrayIdleTrim();"));
});
