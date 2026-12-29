"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");

function liftFunction(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 3);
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
    os,
    crypto,
    setTimeout,
    clearTimeout,
    ...extraGlobals,
  });
  vm.runInContext(code, ctx);
  return ctx;
}

function rawRequest(port, { method = "GET", reqPath = "/", headers = {}, body = null }) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port,
        method,
        path: reqPath,
        headers,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          resolve({
            status: res.statusCode,
            headers: res.headers,
            text: Buffer.concat(chunks).toString("utf8"),
          });
        });
      }
    );
    req.on("error", reject);
    if (body !== null) {
      req.write(body);
    }
    req.end();
  });
}

function startBundledProxy(dataDir, extraArgs = []) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      process.execPath,
      [PROXY_MJS, "serve", "--host", "127.0.0.1", "--port", "0", "--data-dir", dataDir, ...extraArgs],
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
        finish(null, { child, port: Number(mUrl[1]), token: mTok[1] });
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
        /* ignore */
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

function startStubServer(handler) {
  return new Promise((resolve, reject) => {
    const srv = http.createServer(handler);
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      resolve({ server: srv, port: srv.address().port });
    });
  });
}

function closeServer(srv) {
  return new Promise((resolve) => srv.close(() => resolve()));
}

// ---------------------------------------------------------------------------
// C18-C1: adoptLogin() (POST /iron/adopt) works again while keeping cli.home
// blocked on POST/PATCH /iron/profiles and rejecting symlink/junction/UNC homes
// ---------------------------------------------------------------------------

test("C18-C1: iron-proxy.mjs stays pure LF, matches SOURCE.txt, restores POST /iron/adopt cleanly, and protects adopted homes", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c18-c1-"));
  const dataDir = path.join(root, "proxy-data");
  const existingHome = path.join(root, "existing-claude-home");
  const sentinelFile = path.join(existingHome, "keep-me.txt");
  const outsideTarget = path.join(root, "outside-target");
  const linkHome = path.join(root, "link-claude-home");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(existingHome, { recursive: true });
  fs.mkdirSync(outsideTarget, { recursive: true });
  fs.writeFileSync(sentinelFile, "precious-user-state", "utf8");

  let linkCreated = false;
  try {
    fs.symlinkSync(outsideTarget, linkHome, process.platform === "win32" ? "junction" : "dir");
    linkCreated = true;
  } catch {
    linkCreated = false;
  }

  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    // 1. POST /iron/adopt succeeds with existing local directory and keeps adopted=true & exact home.
    const rAdopt = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/adopt",
      headers: authHeaders,
      body: JSON.stringify({
        provider: "anthropic",
        home: existingHome,
        title: "Adopted Local Claude",
      }),
    });
    assert.equal(rAdopt.status, 201, `POST /iron/adopt must succeed with 201: ${rAdopt.text}`);
    const adopted = JSON.parse(rAdopt.text);
    assert.equal(adopted.cli?.adopted, true);
    assert.equal(path.resolve(adopted.cli?.home || ""), path.resolve(existingHome));

    // 2. Deleting the adopted profile never removes the adopted home directory.
    const rDel = await rawRequest(proc.port, {
      method: "DELETE",
      reqPath: `/iron/profiles/${adopted.id}`,
      headers: authHeaders,
    });
    assert.equal(rDel.status, 200, rDel.text);
    assert.equal(fs.existsSync(sentinelFile), true, "adopted CLI home must never be deleted");

    // 3. POST /iron/adopt rejects symlink/junction homes and UNC/mixed-slash UNC paths.
    if (linkCreated) {
      const rLink = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/adopt",
        headers: authHeaders,
        body: JSON.stringify({
          provider: "anthropic",
          home: linkHome,
          title: "Reject Link Home",
        }),
      });
      assert.equal(rLink.status, 400, `POST /iron/adopt must reject symlink/junction: ${rLink.text}`);
    }
    for (const badUnc of ["\\\\192.0.2.99\\share", "\\/192.0.2.99\\share", "/\\192.0.2.99/share"]) {
      const rUnc = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/adopt",
        headers: authHeaders,
        body: JSON.stringify({
          provider: "anthropic",
          home: badUnc,
          title: "Reject UNC Home",
        }),
      });
      assert.equal(rUnc.status, 400, `POST /iron/adopt must reject ${badUnc}: ${rUnc.text}`);
    }

    // 4. POST /iron/profiles still rejects cli.home and never trusts caller cli.adopted.
    const rHome = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "cli",
        provider: "anthropic",
        title: "Reject Direct Home",
        cli: { home: existingHome, adopted: true },
      }),
    });
    assert.equal(rHome.status, 400, `POST /iron/profiles must still reject cli.home: ${rHome.text}`);

    const rAdoptedFlag = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "cli",
        provider: "anthropic",
        title: "Strip Adopted Flag",
        cli: { adopted: true },
      }),
    });
    assert.equal(rAdoptedFlag.status, 201, rAdoptedFlag.text);
    const created = JSON.parse(rAdoptedFlag.text);
    assert.equal(created.cli?.adopted, undefined);
    assert.ok(created.cli?.home && created.cli.home.includes("cli-homes"));
  } finally {
    if (proc) await stopChild(proc.child);
    if (linkCreated) {
      try {
        fs.rmSync(linkHome, { recursive: true, force: true });
      } catch {
        /* ignore */
      }
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C18-C2: iron-proxy.mjs blocks secretRef hijack/destruction, unsafe baseUrl
// SSRF/exfiltration, and cross-origin redirect credential forwarding
// ---------------------------------------------------------------------------

test("C18-C2: iron-proxy.mjs blocks secretRef hijack, unsafe apiKey.baseUrl, and redirect auth forwarding", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c18-c2-"));
  const dataDir = path.join(root, "proxy-data");
  fs.mkdirSync(dataDir, { recursive: true });

  const captured = [];
  const captureStub = await startStubServer((req, res) => {
    captured.push({ url: req.url, headers: req.headers });
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ id: "c", choices: [{ message: { role: "assistant", content: "hi" }, finish_reason: "stop" }] }));
  });
  const redirectStub = await startStubServer((req, res) => {
    res.writeHead(302, { Location: `http://127.0.0.1:${captureStub.port}/stolen` });
    res.end("redirect");
  });

  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    // Non-secret-shaped test placeholder value (CLAUDE.md: never credential-shaped).
    const victimPlaceholder = "c18-victim-unit-test-placeholder-value";

    // 1. Create victim API-key profile.
    const rVictim = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "anthropic",
        title: "Victim Cloud Profile",
        apiKeySecret: victimPlaceholder,
      }),
    });
    assert.equal(rVictim.status, 201, rVictim.text);
    const victim = JSON.parse(rVictim.text);
    assert.equal(victim.apiKey?.secretRef, `apikey:${victim.id}`);

    // 2. POST /iron/profiles rejects caller-supplied apiKey.secretRef.
    const rHijackCreate = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai-compatible",
        title: "Hijacker Profile",
        apiKey: {
          secretRef: victim.apiKey.secretRef,
          baseUrl: `http://127.0.0.1:${captureStub.port}/v1`,
        },
      }),
    });
    assert.equal(rHijackCreate.status, 400, `POST must reject caller secretRef: ${rHijackCreate.text}`);

    // 3. Create benign openai-compatible profile and confirm PATCH rejects secretRef overwrite.
    const rCompat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai-compatible",
        title: "Local Redirect Test",
        apiKeySecret: "c18-local-placeholder-value",
        apiKey: { baseUrl: `http://127.0.0.1:${redirectStub.port}/v1` },
      }),
    });
    assert.equal(rCompat.status, 201, rCompat.text);
    const compat = JSON.parse(rCompat.text);
    assert.equal(compat.apiKey?.secretRef, `apikey:${compat.id}`);

    const rHijackPatch = await rawRequest(proc.port, {
      method: "PATCH",
      reqPath: `/iron/profiles/${compat.id}`,
      headers: authHeaders,
      body: JSON.stringify({ apiKey: { secretRef: victim.apiKey.secretRef } }),
    });
    assert.equal(rHijackPatch.status, 400, `PATCH must reject secretRef mutation: ${rHijackPatch.text}`);

    // 4. Reject unsafe apiKey.baseUrl targets on POST and PATCH.
    const badBaseUrls = [
      ["anthropic", "http://169.254.169.254/latest/meta-data"],
      ["anthropic", "https://169.254.169.254/v1"],
      ["anthropic", "http://[fe80::1]/v1"],
      ["anthropic", "https://[fd00:ec2::254]/v1"],
      ["anthropic", "https://metadata.google.internal/v1"],
      ["anthropic", "https://[::ffff:169.254.169.254]/v1"],
      ["anthropic", "https://[::169.254.169.254]/v1"],
      ["anthropic", "https://[::a9fe:a9fe]/v1"],
      ["anthropic", "https://[::127.0.0.1]/v1"],
      ["anthropic", "https://[64:ff9b::169.254.169.254]/v1"],
      ["anthropic", "https://[64:ff9b::127.0.0.1]/v1"],
      ["anthropic", "https://user:pass@api.example.com/v1"],
      ["anthropic", `http://127.0.0.1:${captureStub.port}/v1`],
      ["anthropic", `https://127.0.0.1:${captureStub.port}/v1`],
      ["openai", `http://127.0.0.1:${captureStub.port}/v1`],
      ["google", `http://127.0.0.1:${captureStub.port}/v1`],
      ["xai", `http://127.0.0.1:${captureStub.port}/v1`],
      ["openai-compatible", "http://169.254.169.254/latest/meta-data"],
      ["openai-compatible", "http://[fe80::1]/v1"],
      ["openai-compatible", "http://[fd00:ec2::254]/v1"],
      ["openai-compatible", "https://metadata.google.internal/v1"],
      ["openai-compatible", "http://remote.example.invalid/v1"],
      ["openai-compatible", "file:///etc/passwd"],
    ];
    for (const [provider, baseUrl] of badBaseUrls) {
      const rBad = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/profiles",
        headers: authHeaders,
        body: JSON.stringify({
          lane: "api-key",
          provider,
          title: `Bad ${provider} ${baseUrl}`,
          apiKey: { baseUrl },
        }),
      });
      assert.equal(rBad.status, 400, `POST ${provider} must reject baseUrl=${baseUrl}: ${rBad.text}`);
    }

    const rBadPatchUrl = await rawRequest(proc.port, {
      method: "PATCH",
      reqPath: `/iron/profiles/${victim.id}`,
      headers: authHeaders,
      body: JSON.stringify({ apiKey: { baseUrl: `http://127.0.0.1:${captureStub.port}/v1` } }),
    });
    assert.equal(rBadPatchUrl.status, 400, `PATCH anthropic must reject loopback HTTP: ${rBadPatchUrl.text}`);

    // 5. Redirect refusal in postJson: redirectStub -> captureStub must NEVER forward auth headers.
    const rChat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: {
        ...authHeaders,
        "x-iron-profile": compat.id,
      },
      body: JSON.stringify({
        model: "local-model",
        messages: [{ role: "user", content: "hello" }],
      }),
    });
    assert.notEqual(rChat.status, 200, `Redirecting provider must fail, got 200: ${rChat.text}`);
    assert.equal(captured.length, 0, "postJson must NOT follow redirects and leak auth headers");

    // 6. Defense-in-depth vault ownership on deleteProfile: even if profiles.json had a
    //    cross-referenced secretRef, deleting the non-owner must preserve victim's vault entry.
    await stopChild(proc.child);
    proc = null;
    const profilesPath = path.join(dataDir, "profiles.json");
    const db = JSON.parse(fs.readFileSync(profilesPath, "utf8"));
    const compatRow = db.profiles.find((p) => p.id === compat.id);
    compatRow.apiKey.secretRef = victim.apiKey.secretRef;
    fs.writeFileSync(profilesPath, JSON.stringify(db, null, 2), "utf8");

    proc = await startBundledProxy(dataDir);
    const authHeaders2 = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };
    const rDelCompat = await rawRequest(proc.port, {
      method: "DELETE",
      reqPath: `/iron/profiles/${compat.id}`,
      headers: authHeaders2,
    });
    assert.equal(rDelCompat.status, 200, rDelCompat.text);
    const vaultRaw = JSON.parse(fs.readFileSync(path.join(dataDir, "vault.json"), "utf8"));
    assert.ok(
      Object.prototype.hasOwnProperty.call(vaultRaw.entries || {}, victim.apiKey.secretRef),
      "Deleting another profile must NEVER delete victim's vault secretRef"
    );
  } finally {
    if (proc) await stopChild(proc.child);
    await closeServer(redirectStub.server);
    await closeServer(captureStub.server);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C18-C7: spawnChild() / fileLogger() redact install tokens and refuse links,
// and overlay/acting/wake secondary windows attach will-redirect guards
// ---------------------------------------------------------------------------

test("C18-C7: fileLogger and spawnChild redact install tokens and refuse log symlinks/junctions", async () => {
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "Linux POSIX separator guard must remain intact in desktop/main.js"
  );

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c18-c7-"));
  const ud = path.join(root, "ud");
  const outside = path.join(root, "outside");
  fs.mkdirSync(ud, { recursive: true });
  fs.mkdirSync(outside, { recursive: true });
  const fakeToken = "c18token0123456789abcdef01234567";

  try {
    const code = [
      "const LOG_MAX_BYTES = 5 * 1024 * 1024;",
      "const _fileLoggers = {};",
      liftFunction(MAIN_SRC, "function fileLogger("),
      liftFunction(MAIN_SRC, "function redactSecrets("),
      liftFunction(MAIN_SRC, "function spawnChild("),
    ].join("\n");

    const streams = [];
    const trackedFs = {
      ...fs,
      createWriteStream: (...args) => {
        const s = fs.createWriteStream(...args);
        streams.push(s);
        return s;
      },
    };
    const ctx = evalInContext(code, {
      fs: trackedFs,
      userDataDir: ud,
      authToken: fakeToken,
      spawn,
      desktopLog: () => {},
      console: { log: () => {}, warn: () => {}, error: () => {} },
      process: {
        ...process,
        stdout: { write: () => {} },
        stderr: { write: () => {} },
      },
    });

    const child = ctx.spawnChild(
      "daemon",
      process.execPath,
      [
        "-e",
        `console.log("INFO GET /events?token=${fakeToken} Bearer ${fakeToken} raw=${fakeToken}"); console.error("ERR Bearer ${fakeToken}");`,
        `--ignored-arg=http://127.0.0.1:8787/?token=${fakeToken}`,
      ],
      root,
      {},
      false
    );
    await new Promise((resolve) => child.once("close", resolve));
    for (const s of streams) {
      await new Promise((resolve) => s.end(resolve));
    }
    const logPath = path.join(ud, "logs", "daemon.log");
    const content = fs.readFileSync(logPath, "utf8");
    assert.ok(content.includes("INFO GET /events?token=***"), `Expected redacted stdout in log: ${content}`);
    assert.ok(content.includes("Bearer ***"), `Expected redacted Bearer in log: ${content}`);
    assert.equal(content.includes(fakeToken), false, `daemon.log must NEVER contain raw authToken: ${content}`);

    // Verify fileLogger refuses a symlinked/junctioned logs directory.
    const udLink = path.join(root, "ud-link");
    fs.mkdirSync(udLink, { recursive: true });
    const logsLink = path.join(udLink, "logs");
    let linkMade = false;
    try {
      fs.symlinkSync(outside, logsLink, process.platform === "win32" ? "junction" : "dir");
      linkMade = true;
    } catch {
      linkMade = false;
    }
    if (linkMade) {
      const ctxLink = evalInContext(
        [
          "const LOG_MAX_BYTES = 5 * 1024 * 1024;",
          "const _fileLoggers = {};",
          liftFunction(MAIN_SRC, "function fileLogger("),
          liftFunction(MAIN_SRC, "function redactSecrets("),
        ].join("\n"),
        { userDataDir: udLink, authToken: fakeToken }
      );
      ctxLink.fileLogger("daemon")("should not escape\n");
      assert.equal(
        fs.existsSync(path.join(outside, "daemon.log")),
        false,
        "fileLogger must refuse writing through symlink/junction logs dir"
      );
      try {
        fs.rmSync(logsLink, { recursive: true, force: true });
      } catch {
        /* ignore */
      }
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("C18-C7: openDesktopOverlay, openActingStop, openDesktopActing, and ensureWakeWindow attach will-redirect guards", () => {
  const created = [];
  class FakeBrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.events = {};
      this.openHandler = null;
      this.webContents = {
        on: (ev, fn) => {
          (this.events[ev] ||= []).push(fn);
        },
        setWindowOpenHandler: (fn) => {
          this.openHandler = fn;
        },
        send: () => {},
      };
      created.push(this);
    }
    isDestroyed() { return false; }
    setIgnoreMouseEvents() {}
    setAlwaysOnTop() {}
    loadFile() { return Promise.resolve(); }
    once() {}
    on() {}
    destroy() {}
    showInactive() {}
    setBounds() {}
  }

  const code = [
    "const DESKTOP_OVERLAY_MAX = 8;",
    "const DESKTOP_OVERLAY_MAX_MS = 120000;",
    "const DESKTOP_ACTING_STOP_LADDER = ['Control+Alt+Escape'];",
    "const DESKTOP_ACTING_STOP_W = 260;",
    "const DESKTOP_ACTING_STOP_H = 48;",
    "const desktopOverlays = new Map();",
    "const desktopActing = new Map();",
    "const actingStop = { win: null, accel: null, linger: null, near: null, ready: false, waiting: [] };",
    "let wakeWin = null;",
    "const WAKE_CRASHES_MAX = 3;",
    "const wakeState = { loaded: false, crashes: 0 };",
    "function liveWake() { return null; }",
    "function tellWake() {}",
    "function wakeGone() {}",
    "function closeDesktopOverlay() {}",
    "function closeDesktopActing() {}",
    "function lingerActingStop() {}",
    "function tellActingShown() {}",
    "function registerLadder() { return 'Control+Alt+Escape'; }",
    "function stopDesktopActing() {}",
    "function desktopOverlayBounds() { return { x: 0, y: 0, width: 400, height: 300 }; }",
    "function desktopActingStopBounds() { return { x: 0, y: 0, width: 260, height: 48 }; }",
    "function desktopActingPoint() { return null; }",
    liftFunction(MAIN_SRC, "function openDesktopOverlay("),
    liftFunction(MAIN_SRC, "function openActingStop("),
    liftFunction(MAIN_SRC, "function openDesktopActing("),
    liftFunction(MAIN_SRC, "function ensureWakeWindow("),
  ].join("\n");

  const ctx = evalInContext(code, {
    __dirname: path.join(ROOT, "desktop"),
    BrowserWindow: FakeBrowserWindow,
  });

  ctx.openDesktopOverlay({ id: "ov1", rect: [0, 0, 100, 100], program: "Calc" });
  ctx.openDesktopActing({ id: "ac1", rect: [0, 0, 100, 100], program: "Calc", words: "Click" });
  ctx.ensureWakeWindow();

  assert.equal(created.length, 4, "Expected 4 windows: overlay, acting-border, acting-stop, wake");
  for (const [idx, label] of [
    [0, "openDesktopOverlay"],
    [1, "openDesktopActing"],
    [2, "openActingStop"],
    [3, "ensureWakeWindow"],
  ]) {
    const win = created[idx];
    for (const ev of ["will-navigate", "will-redirect"]) {
      const handlers = win.events[ev] || [];
      assert.ok(handlers.length >= 1, `${label} must attach ${ev}`);
      let prevented = false;
      handlers[0]({ preventDefault: () => { prevented = true; } });
      assert.equal(prevented, true, `${label} ${ev} handler must call preventDefault()`);
    }
    assert.deepEqual({ ...win.openHandler({ url: "https://evil.example" }) }, { action: "deny" });
  }
});
