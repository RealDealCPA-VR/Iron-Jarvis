"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");
const PROTOCOL_TS = path.join(ROOT, "extensions", "chrome", "src", "protocol.ts");
const TABS_TS = path.join(ROOT, "extensions", "chrome", "src", "background", "tabs.ts");

function liftFunction(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 3);
}

function liftConst(src, name) {
  const m = new RegExp(`^const ${name} = [\\s\\S]*?;`, "m").exec(src);
  assert.ok(m, `Could not find const ${name}`);
  return m[0];
}

function evalInContext(code, extraGlobals = {}) {
  const ctx = vm.createContext({
    require,
    process,
    Buffer,
    URL,
    console,
    fs,
    path,
    crypto,
    ...extraGlobals,
  });
  vm.runInContext(code, ctx);
  return ctx;
}

function startBundledProxy(dataDir) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      process.execPath,
      [PROXY_MJS, "serve", "--host", "127.0.0.1", "--port", "0", "--data-dir", dataDir],
      {
        cwd: dataDir,
        env: { ...process.env, IRON_PROXY_DATA_DIR: dataDir },
        stdio: ["ignore", "pipe", "pipe"],
      }
    );
    let stdout = "";
    let stderr = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill();
        reject(new Error(`iron-proxy timed out starting. stdout=${stdout} stderr=${stderr}`));
      }
    }, 15000);

    const finish = (err, val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (err) reject(err);
      else resolve(val);
    };

    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
      const mUrl = /Iron-Proxy listening on http:\/\/127\.0\.0\.1:(\d+)/.exec(stdout);
      const mTok = /Control API token:\s+(\S+)/.exec(stdout);
      if (mUrl && mTok) {
        finish(null, { child, port: Number(mUrl[1]), token: mTok[1], getStderr: () => stderr });
      }
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });
    child.once("exit", (code) => {
      if (!settled) {
        finish(new Error(`iron-proxy exited early (${code}). stdout=${stdout} stderr=${stderr}`));
      }
    });
    child.once("error", (err) => finish(err));
  });
}

function stopChild(child) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null || child.killed) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      try {
        child.kill("SIGKILL");
      } catch {
        /* already dead */
      }
      resolve();
    }, 5000);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    try {
      child.kill("SIGTERM");
    } catch {
      clearTimeout(timer);
      resolve();
    }
  });
}

function sendRawTcp(port, payload) {
  return new Promise((resolve, reject) => {
    const sock = net.createConnection({ host: "127.0.0.1", port }, () => {
      sock.write(payload);
    });
    const chunks = [];
    sock.setTimeout(5000);
    sock.on("data", (c) => chunks.push(c));
    sock.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    sock.on("timeout", () => {
      sock.destroy();
      reject(new Error("raw TCP request timed out"));
    });
    sock.on("error", reject);
  });
}

function httpGet(port, reqPath, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method: "GET", path: reqPath, headers }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString("utf8") }));
    });
    req.on("error", reject);
    req.end();
  });
}

test("C11-C2: iron-proxy.mjs is pure LF, matches SOURCE.txt SHA-256, and survives malformed request URLs with 400", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(Buffer.from("\r\n")), false, "iron-proxy.mjs must stay pure LF (0 CRLF)");
  const sha = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceText = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  assert.ok(sourceText.includes(`sha256: ${sha}`), `SOURCE.txt must pin sha256: ${sha}`);

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c11-proxy-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const { child, port } = proc;

    const payloads = [
      `GET //127.0.0.1:99999/ HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nConnection: close\r\n\r\n`,
      `GET http://[::1 HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nConnection: close\r\n\r\n`,
      `GET //127.0.0.1:99999/ HTTP/1.1\r\nHost: attacker.invalid\r\nConnection: close\r\n\r\n`,
    ];

    for (const rawReq of payloads) {
      const resp = await sendRawTcp(port, rawReq);
      assert.ok(resp.startsWith("HTTP/1.1 400 "), `Expected HTTP 400, got: ${resp.slice(0, 120)}`);
      assert.ok(resp.includes("INVALID_REQUEST"), `Expected INVALID_REQUEST error code in: ${resp}`);
      assert.equal(child.exitCode, null, "iron-proxy process must stay alive after malformed URL");
    }

    // Same live process must still serve valid requests cleanly.
    const okRoot = await httpGet(port, "/", { Host: `127.0.0.1:${port}` });
    assert.equal(okRoot.status, 200);
    assert.equal(JSON.parse(okRoot.text).name, "iron-proxy");
    assert.equal(child.exitCode, null);
  } finally {
    await stopChild(proc && proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

test("C11-C3: cachedInstallerState/Async, applyPendingUpdate, and verifyPendingUpdateBeforeQuit fail closed on unverified installers", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c11-updater-"));
  const pending = path.join(root, "iron-jarvis-desktop-updater", "pending");
  fs.mkdirSync(pending, { recursive: true });
  const installerName = "IronJarvis-Setup-9.9.9.exe";
  const installerPath = path.join(pending, installerName);
  const body = Buffer.from("verified-installer-payload-bytes");
  const goodSha = crypto.createHash("sha512").update(body).digest("base64");
  const infoPath = path.join(pending, "update-info.json");

  try {
    fs.writeFileSync(installerPath, body);

    const stateCode = [
      'const UPDATE_PLATFORM = "win32";',
      liftFunction(MAIN_SRC, "function cachedInstallerState("),
      liftFunction(MAIN_SRC, "async function cachedInstallerStateAsync("),
    ].join("\n");

    const envLocal = { ...process.env, LOCALAPPDATA: root };
    const ctxState = evalInContext(stateCode, {
      process: { ...process, env: envLocal, platform: process.platform },
    });

    // 1. Valid checksum -> ok
    fs.writeFileSync(infoPath, JSON.stringify({ fileName: installerName, sha512: goodSha }));
    assert.equal(ctxState.cachedInstallerState(), "ok");
    assert.equal(await ctxState.cachedInstallerStateAsync(), "ok");

    // 2. Missing, empty, whitespace sha512, malformed JSON, missing fileName, traversal -> corrupt
    const corruptCases = [
      ["empty sha512", JSON.stringify({ fileName: installerName, sha512: "" })],
      ["whitespace sha512", JSON.stringify({ fileName: installerName, sha512: "   " })],
      ["missing sha512", JSON.stringify({ fileName: installerName })],
      ["malformed json", "{not-valid-json"],
      ["missing fileName", JSON.stringify({ sha512: goodSha })],
      ["traversal fileName", JSON.stringify({ fileName: "../evil.exe", sha512: goodSha })],
      ["wrong sha512", JSON.stringify({ fileName: installerName, sha512: "AAAA" })],
    ];
    for (const [label, content] of corruptCases) {
      fs.writeFileSync(infoPath, content);
      assert.equal(ctxState.cachedInstallerState(), "corrupt", `sync ${label}`);
      assert.equal(await ctxState.cachedInstallerStateAsync(), "corrupt", `async ${label}`);
    }

    // 3. Missing update-info.json (ENOENT) -> unknown (preserves FE-P1-3 pin)
    fs.unlinkSync(infoPath);
    assert.equal(ctxState.cachedInstallerState(), "unknown");
    assert.equal(await ctxState.cachedInstallerStateAsync(), "unknown");

    // 4. Symlink installer -> corrupt
    fs.writeFileSync(infoPath, JSON.stringify({ fileName: installerName, sha512: goodSha }));
    const symCtx = evalInContext(stateCode, {
      process: { ...process, env: envLocal, platform: process.platform },
      fs: {
        ...fs,
        lstatSync: () => ({ isSymbolicLink: () => true }),
        promises: {
          ...fs.promises,
          lstat: async () => ({ isSymbolicLink: () => true }),
        },
      },
    });
    assert.equal(symCtx.cachedInstallerState(), "corrupt");
    assert.equal(await symCtx.cachedInstallerStateAsync(), "corrupt");

    // 5. Windows 8.3 short-path parity (RUNNER~1 vs runneradmin) via realpathSync.native
    const shortRoot = path.join(root, "RUNNER~1");
    const shortPending = path.join(shortRoot, "iron-jarvis-desktop-updater", "pending");
    fs.mkdirSync(shortPending, { recursive: true });
    fs.writeFileSync(path.join(shortPending, installerName), body);
    fs.writeFileSync(
      path.join(shortPending, "update-info.json"),
      JSON.stringify({ fileName: installerName, sha512: goodSha })
    );
    const fakeRealOk = (p) => String(p);
    fakeRealOk.native = (p) => String(p).replace(/RUNNER~1/gi, "runneradmin");
    const ctx83Ok = evalInContext(stateCode, {
      process: { ...process, env: { ...process.env, LOCALAPPDATA: shortRoot }, platform: "win32" },
      fs: { ...fs, realpathSync: fakeRealOk },
    });
    assert.equal(ctx83Ok.cachedInstallerState(), "ok");
    assert.equal(await ctx83Ok.cachedInstallerStateAsync(), "ok");

    // Escape outside pending via realpathSync.native -> corrupt
    const fakeRealEscape = (p) => String(p);
    fakeRealEscape.native = (p) =>
      String(p).endsWith(installerName) ? path.join(root, "elsewhere", installerName) : String(p);
    const ctx83Escape = evalInContext(stateCode, {
      process: { ...process, env: envLocal, platform: process.platform },
      fs: { ...fs, realpathSync: fakeRealEscape },
    });
    assert.equal(ctx83Escape.cachedInstallerState(), "corrupt");
    assert.equal(await ctx83Escape.cachedInstallerStateAsync(), "corrupt");

    // 6. applyPendingUpdate must abort without stopping daemon or calling quitAndInstall
    //    for empty sha512, missing sha512, malformed JSON, AND unknown (missing update-info.json).
    async function runApply(setupFn) {
      setupFn();
      const events = [];
      let abortedWith = null;
      const applyCode = [
        'const UPDATE_PLATFORM = "win32";',
        liftConst(MAIN_SRC, "UPDATE_TIDY_SHUTDOWN_MS"),
        "let pendingUpdateInfo = { version: '9.9.9' };",
        "let updateInstallInFlight = false;",
        "let isQuitting = false;",
        "let shuttingDown = false;",
        "let daemonProc = { pid: 101, exitCode: null, signalCode: null };",
        "let dashboardProc = { pid: 102, exitCode: null, signalCode: null };",
        "const _services = { daemon: { adopted: false, spawnFn: () => daemonProc } };",
        "function dropPendingIfOffChannel() { return false; }",
        "function desktopLog() {}",
        "function markUpdatePending(v) { events.push('markUpdatePending:' + v); }",
        "function clearUpdatePending() { events.push('clearUpdatePending'); }",
        "async function requestDaemonShutdown() { events.push('requestDaemonShutdown'); return true; }",
        "function killChild() { events.push('killChild'); }",
        "function codeHostHome() { return ''; }",
        "async function quitCodeHost() { events.push('quitCodeHost'); return true; }",
        "function shutdown(r) { events.push('shutdown:' + r); shuttingDown = true; }",
        "function sweepOrphanDaemons() { events.push('sweepOrphanDaemons'); }",
        "function abortUpdateInstall(err) { abortedWith = err.message; updateInstallInFlight = false; pendingUpdateInfo = null; }",
        "const _autoUpdater = { once() {}, removeListener() {}, quitAndInstall(...a) { events.push('quitAndInstall:' + JSON.stringify(a)); } };",
        liftFunction(MAIN_SRC, "function cachedInstallerState("),
        liftFunction(MAIN_SRC, "async function cachedInstallerStateAsync("),
        liftFunction(MAIN_SRC, "async function applyPendingUpdate("),
        "function snapshot() { return { events, abortedWith, pendingUpdateInfo, updateInstallInFlight, isQuitting }; }",
      ].join("\n");
      const ctx = evalInContext(applyCode, {
        events,
        abortedWith,
        process: { ...process, env: envLocal, platform: process.platform },
      });
      await ctx.applyPendingUpdate();
      return ctx.snapshot();
    }

    for (const [label, setupFn] of [
      ["empty sha512", () => fs.writeFileSync(infoPath, JSON.stringify({ fileName: installerName, sha512: "" }))],
      ["missing sha512", () => fs.writeFileSync(infoPath, JSON.stringify({ fileName: installerName }))],
      ["malformed json", () => fs.writeFileSync(infoPath, "{broken")],
      ["missing update-info.json (unknown)", () => { if (fs.existsSync(infoPath)) fs.unlinkSync(infoPath); }],
    ]) {
      const snap = await runApply(setupFn);
      assert.ok(snap.abortedWith, `applyPendingUpdate must abort on ${label}`);
      assert.equal(snap.pendingUpdateInfo, null, `pendingUpdateInfo cleared on ${label}`);
      assert.equal(snap.updateInstallInFlight, false, `updateInstallInFlight cleared on ${label}`);
      assert.equal(snap.events.includes("requestDaemonShutdown"), false, `daemon must not stop on ${label}`);
      assert.equal(snap.events.some((e) => e.startsWith("quitAndInstall")), false, `quitAndInstall must not fire on ${label}`);
    }

    // Positive control: valid installer proceeds to shutdown + quitAndInstall.
    const okSnap = await runApply(() =>
      fs.writeFileSync(infoPath, JSON.stringify({ fileName: installerName, sha512: goodSha }))
    );
    assert.equal(okSnap.abortedWith, null);
    assert.equal(okSnap.events.includes("requestDaemonShutdown"), true);
    assert.equal(okSnap.events.some((e) => e.startsWith("quitAndInstall")), true);

    // 7. verifyPendingUpdateBeforeQuit disables autoInstallOnAppQuit for unknown/corrupt/missing, keeps ok.
    const quitCode = [
      "let pendingUpdateInfo = { version: '9.9.9' };",
      "let mode = 'unknown';",
      "const _autoUpdater = { autoInstallOnAppQuit: true };",
      "function desktopLog() {}",
      "async function cachedInstallerStateAsync() { return mode; }",
      liftFunction(MAIN_SRC, "async function verifyPendingUpdateBeforeQuit("),
      "function setCase(m) { mode = m; pendingUpdateInfo = { version: '9.9.9' }; _autoUpdater.autoInstallOnAppQuit = true; }",
      "function readCase() { return { pending: pendingUpdateInfo, autoInstall: _autoUpdater.autoInstallOnAppQuit }; }",
    ].join("\n");
    const quitCtx = evalInContext(quitCode);
    for (const badState of ["unknown", "corrupt", "missing"]) {
      quitCtx.setCase(badState);
      await quitCtx.verifyPendingUpdateBeforeQuit();
      const got = quitCtx.readCase();
      assert.equal(got.pending, null, `verifyPendingUpdateBeforeQuit must clear pendingUpdateInfo on ${badState}`);
      assert.equal(got.autoInstall, false, `verifyPendingUpdateBeforeQuit must disable autoInstallOnAppQuit on ${badState}`);
    }
    quitCtx.setCase("ok");
    await quitCtx.verifyPendingUpdateBeforeQuit();
    const okQuit = quitCtx.readCase();
    assert.ok(okQuit.pending && okQuit.pending.version === "9.9.9");
    assert.equal(okQuit.autoInstall, true);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("C11-C8: Chrome add-on tabs.ts unsupportedScheme blocks port, query, fragment, trailing dot, and http:// variants", () => {
  const protoSrc = fs.readFileSync(PROTOCOL_TS, "utf8").replace(/\r\n/g, "\n");
  const tabsSrc = fs.readFileSync(TABS_TS, "utf8").replace(/\r\n/g, "\n");

  const schemesMatch = /export const UNSUPPORTED_SCHEMES\s*=\s*(\[[\s\S]*?\])\s*as const;/.exec(protoSrc);
  const hostsMatch = /export const UNSUPPORTED_HOSTS\s*=\s*(\[[\s\S]*?\])\s*as const;/.exec(protoSrc);
  assert.ok(schemesMatch && hostsMatch, "Could not locate UNSUPPORTED_SCHEMES/UNSUPPORTED_HOSTS in protocol.ts");

  const fnRaw = liftFunction(tabsSrc, "export function unsupportedScheme(");
  const fnJs = fnRaw.replace(
    /^export function unsupportedScheme\(url: string\): string \{/,
    "function unsupportedScheme(url) {"
  );

  const ctx = evalInContext(
    [
      `const UNSUPPORTED_SCHEMES = ${schemesMatch[1]};`,
      `const UNSUPPORTED_HOSTS = ${hostsMatch[1]};`,
      fnJs,
    ].join("\n")
  );

  const blocked = [
    ["https://chromewebstore.google.com/", "https:"],
    ["https://chromewebstore.google.com:443/", "https:"],
    ["https://chromewebstore.google.com:443/detail/foo", "https:"],
    ["https://chromewebstore.google.com?hl=en", "https:"],
    ["https://chromewebstore.google.com#top", "https:"],
    ["https://chromewebstore.google.com./detail/foo", "https:"],
    ["http://chromewebstore.google.com/", "http:"],
    ["http://chromewebstore.google.com:80/detail", "http:"],
    ["https://microsoftedge.microsoft.com:443/addons", "https:"],
    ["https://chrome.google.com:443/webstore", "https:"],
    ["https://user@chromewebstore.google.com/detail", "https:"],
    ["  https://CHROMEWEBSTORE.GOOGLE.COM:443/  ", "https:"],
    ["chrome://settings", "chrome:"],
    ["javascript:alert(1)", "javascript:"],
  ];
  for (const [url, expected] of blocked) {
    assert.equal(ctx.unsupportedScheme(url), expected, `Expected ${url} to be blocked as ${expected}`);
  }

  const allowed = [
    "https://chromewebstore.google.com.evil.example/",
    "https://evil.example/chromewebstore.google.com",
    "https://example.com:443/page?q=1#top",
    "http://example.com/",
  ];
  for (const url of allowed) {
    assert.equal(ctx.unsupportedScheme(url), "", `Expected ${url} to be allowed`);
  }
});
