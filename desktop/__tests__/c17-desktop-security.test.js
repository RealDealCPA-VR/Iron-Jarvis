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
const SPOTLIGHT_HTML = path.join(ROOT, "desktop", "spotlight.html");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");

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

// ---------------------------------------------------------------------------
// C17-C8: iron-proxy.mjs rejects cli.binary, dangerous cli.env keys, and
// invalid Bearer/x-iron-token credentials on optional-auth routes (/v1/models)
// ---------------------------------------------------------------------------

test("C17-C8: iron-proxy.mjs stays pure LF, matches SOURCE.txt, rejects cli.binary/dangerous env, and rejects invalid tokens on /v1/models", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c17-c8-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = {
      Authorization: `Bearer ${proc.token}`,
      "Content-Type": "application/json",
    };

    // 1. /v1/models without --require-auth-for-models: unauthenticated local loopback
    //    succeeds, valid token succeeds, but explicit INVALID token MUST return 401.
    const rUnauth = await rawRequest(proc.port, { reqPath: "/v1/models" });
    assert.equal(rUnauth.status, 200, rUnauth.text);

    for (const [label, hdrs] of [
      ["bad Bearer", { Authorization: "Bearer completely-wrong-token" }],
      ["Basic auth", { Authorization: "Basic Zm9vOmJhcg==" }],
      ["Token scheme", { Authorization: "Token wrong" }],
      ["bare Bearer with space", { Authorization: "Bearer " }],
      ["bare Bearer", { Authorization: "Bearer" }],
      ["bad x-iron-token", { "x-iron-token": "completely-wrong-token" }],
      ["empty x-iron-token", { "x-iron-token": "" }],
    ]) {
      const rBad = await rawRequest(proc.port, {
        reqPath: "/v1/models",
        headers: hdrs,
      });
      assert.equal(rBad.status, 401, `/v1/models must reject ${label} with 401, got ${rBad.status}: ${rBad.text}`);
      const badJson = JSON.parse(rBad.text);
      assert.equal(
        String((badJson.error && badJson.error.code) || badJson.code || "").toLowerCase(),
        "auth_required",
        `Expected auth_required for ${label}: ${rBad.text}`
      );
    }

    const rGoodBearer = await rawRequest(proc.port, {
      reqPath: "/v1/models",
      headers: { Authorization: `Bearer ${proc.token}` },
    });
    assert.equal(rGoodBearer.status, 200, rGoodBearer.text);

    // 2. POST /iron/profiles rejects cli.binary, cli.home, and dangerous cli.env keys.
    const badCreates = [
      {
        label: "cli.binary override",
        cli: { binary: "C:\\Windows\\System32\\cmd.exe" },
      },
      {
        label: "cli.home override",
        cli: { home: path.join(os.tmpdir(), "outside-cli-home") },
      },
      {
        label: "NODE_OPTIONS",
        cli: { env: { NODE_OPTIONS: "--require=/tmp/payload.js" } },
      },
      {
        label: "NODE_EXTRA_CA_CERTS",
        cli: { env: { NODE_EXTRA_CA_CERTS: "/tmp/rogue.pem" } },
      },
      {
        label: "PATH",
        cli: { env: { PATH: "/tmp/evil" } },
      },
      {
        label: "LD_PRELOAD",
        cli: { env: { LD_PRELOAD: "/tmp/evil.so" } },
      },
      {
        label: "LD_DEBUG_OUTPUT",
        cli: { env: { LD_DEBUG_OUTPUT: "/tmp/leak" } },
      },
      {
        label: "DYLD_INSERT_LIBRARIES",
        cli: { env: { DYLD_INSERT_LIBRARIES: "/tmp/evil.dylib" } },
      },
      {
        label: "COMSPEC",
        cli: { env: { COMSPEC: "C:\\evil.exe" } },
      },
      {
        label: "PYTHONPATH",
        cli: { env: { PYTHONPATH: "/tmp/evilpy" } },
      },
      {
        label: "PYTHONHOME",
        cli: { env: { PYTHONHOME: "/tmp/evilpyhome" } },
      },
      {
        label: "CLAUDE_CONFIG_DIR",
        cli: { env: { CLAUDE_CONFIG_DIR: "/tmp/hijack-claude" } },
      },
      {
        label: "CODEX_HOME",
        cli: { env: { CODEX_HOME: "/tmp/hijack-codex" } },
      },
      {
        label: "HOME",
        cli: { env: { HOME: "/tmp/hijack-home" } },
      },
      {
        label: "USERPROFILE",
        cli: { env: { USERPROFILE: "C:\\evil-user" } },
      },
      {
        label: "GIT_SSH_COMMAND",
        cli: { env: { GIT_SSH_COMMAND: "evil-cmd" } },
      },
      {
        label: "ELECTRON_RUN_AS_NODE",
        cli: { env: { ELECTRON_RUN_AS_NODE: "1" } },
      },
    ];
    for (const tc of badCreates) {
      const r = await rawRequest(proc.port, {
        method: "POST",
        reqPath: "/iron/profiles",
        headers: authHeaders,
        body: JSON.stringify({
          lane: "cli",
          provider: "anthropic",
          title: `Reject ${tc.label}`,
          cli: tc.cli,
        }),
      });
      assert.equal(r.status, 400, `POST /iron/profiles must reject ${tc.label}, got ${r.status}: ${r.text}`);
      const rJson = JSON.parse(r.text);
      assert.equal(String((rJson.error && rJson.error.code) || rJson.code || "").toLowerCase(), "invalid_request");
    }

    // 3. Benign CLI profile creation with safe env succeeds without cli.binary.
    const rCreate = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "cli",
        provider: "anthropic",
        title: "Clean CLI Profile",
        cli: { env: { SAFE_CUSTOM_VAR: "yes" } },
      }),
    });
    assert.equal(rCreate.status, 201, rCreate.text);
    const created = JSON.parse(rCreate.text);
    assert.ok(created.id);
    assert.equal(created.cli?.binary, undefined);
    assert.equal(created.cli?.env?.SAFE_CUSTOM_VAR, "yes");

    // 4. PATCH /iron/profiles/:id rejects cli.binary, cli.home, and dangerous cli.env keys.
    const originalHome = created.cli?.home;
    assert.ok(originalHome && originalHome.includes("cli-homes"), `Expected isolated cli-homes path: ${originalHome}`);
    for (const badPatch of [
      { cli: { binary: "C:\\Windows\\System32\\cmd.exe" } },
      { cli: { home: path.join(os.tmpdir(), "attacker-outside-home") } },
      { cli: { env: { NODE_OPTIONS: "--inspect" } } },
      { cli: { env: { ld_preload: "/tmp/x.so" } } },
      { cli: { env: { Path: "C:\\evil" } } },
      { cli: { env: { CLAUDE_CONFIG_DIR: "/tmp/hijack" } } },
      { cli: { env: { CODEX_HOME: "/tmp/hijack" } } },
      { cli: { env: { GIT_SSH_COMMAND: "evil" } } },
    ]) {
      const rPatch = await rawRequest(proc.port, {
        method: "PATCH",
        reqPath: `/iron/profiles/${created.id}`,
        headers: authHeaders,
        body: JSON.stringify(badPatch),
      });
      assert.equal(rPatch.status, 400, `PATCH must reject ${JSON.stringify(badPatch)}: ${rPatch.text}`);
      const rPatchJson = JSON.parse(rPatch.text);
      assert.equal(String((rPatchJson.error && rPatchJson.error.code) || rPatchJson.code || "").toLowerCase(), "invalid_request");
    }

    // 5. Benign PATCH with safe env succeeds and profiles.json keeps original home & no cli.binary.
    const rGoodPatch = await rawRequest(proc.port, {
      method: "PATCH",
      reqPath: `/iron/profiles/${created.id}`,
      headers: authHeaders,
      body: JSON.stringify({ cli: { env: { ANOTHER_SAFE_FLAG: "ok" } } }),
    });
    assert.equal(rGoodPatch.status, 200, rGoodPatch.text);
    const persisted = JSON.parse(fs.readFileSync(path.join(dataDir, "profiles.json"), "utf8"));
    const saved = persisted.profiles.find((p) => p.id === created.id);
    assert.ok(saved);
    assert.equal(saved.cli?.binary, undefined);
    assert.equal(saved.cli?.home, originalHome);
    assert.equal(saved.cli?.env?.ANOTHER_SAFE_FLAG, "ok");

    // 6. Verify CliLane.env() spreads safeCliEnv before homeEnv and findBinary() pins spec.binary.
    const proxySrc = rawBytes.toString("utf8");
    assert.ok(
      proxySrc.includes("baseEnv({ ...safeCliEnv, [this.spec.homeEnv]: profile.cli.home })"),
      "CliLane.env() must set this.spec.homeEnv after safeCliEnv"
    );
    assert.ok(
      proxySrc.includes("async findBinary(_profile) {\n    return which(this.spec.binary);\n  }"),
      "CliLane.findBinary() must pin this.spec.binary"
    );
  } finally {
    if (proc) await stopChild(proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C17-C15: validateOpenFolderPath() and quickReadFile() reject stateHome,
// userDataDir, stateHome/logs, config.toml, and ancestor symlinks/junctions
// ---------------------------------------------------------------------------

test("C17-C15: validateOpenFolderPath and quickReadFile block stateHome, userDataDir, logs, config.toml, and ancestor junctions", async () => {
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "Linux POSIX separator guard must remain intact in desktop/main.js"
  );

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c17-c15-"));
  const userDataDir = path.join(root, "Iron Jarvis");
  const stateHome = path.join(userDataDir, ".ironjarvis");
  const stateLogs = path.join(stateHome, "logs");
  const udLogs = path.join(userDataDir, "logs");
  const safeDir = path.join(root, "user-docs");
  const configToml = path.join(stateHome, "config.toml");
  const configBak = path.join(stateHome, "config.toml.bak");
  const daemonLog = path.join(stateLogs, "daemon.log");
  const desktopLog = path.join(udLogs, "desktop.log");
  const safeFile = path.join(safeDir, "notes.txt");
  const juncToState = path.join(root, "junc-to-state");
  const juncToSafe = path.join(root, "junc-to-safe");

  try {
    fs.mkdirSync(stateLogs, { recursive: true });
    fs.mkdirSync(udLogs, { recursive: true });
    fs.mkdirSync(safeDir, { recursive: true });
    fs.writeFileSync(configToml, 'default_provider = "mock"\n', "utf8");
    fs.writeFileSync(configBak, 'default_provider = "mock"\n', "utf8");
    fs.writeFileSync(daemonLog, "daemon log line\n", "utf8");
    fs.writeFileSync(desktopLog, "desktop log line\n", "utf8");
    fs.writeFileSync(safeFile, "ordinary benign document", "utf8");

    const linkType = process.platform === "win32" ? "junction" : "dir";
    let linksCreated = false;
    try {
      fs.symlinkSync(stateHome, juncToState, linkType);
      fs.symlinkSync(safeDir, juncToSafe, linkType);
      linksCreated = true;
    } catch {
      linksCreated = false;
    }

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const standaloneCode = [
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const appStub = { getPath: (k) => (k === "userData" ? userDataDir : root) };
    const fullCtx = evalInContext(fullCode, {
      app: appStub,
      codeHostHome: () => stateHome,
    });
    const standaloneCtx = evalInContext(standaloneCode, {
      codeHostHome: () => stateHome,
    });

    // Preserve C12/C13 contract: isProtectedStatePath itself keeps daemon.log false.
    assert.equal(fullCtx.isProtectedStatePath(daemonLog, stateHome), false);

    for (const [label, ctx] of [
      ["primary", fullCtx],
      ["standalone", standaloneCtx],
    ]) {
      const blockedFolders = [stateHome, userDataDir, stateLogs, udLogs];
      if (linksCreated) {
        blockedFolders.push(juncToState, path.join(juncToState, "logs"), juncToSafe);
      }
      for (const badDir of blockedFolders) {
        const res = ctx.validateOpenFolderPath(badDir, stateHome);
        assert.equal(
          res.ok,
          false,
          `[${label}] validateOpenFolderPath(${badDir}) must refuse, got ${JSON.stringify(res)}`
        );
      }

      // Benign local user folder is still allowed.
      const okDir = ctx.validateOpenFolderPath(safeDir, stateHome);
      assert.equal(okDir.ok, true, `[${label}] benign dir should be allowed: ${JSON.stringify(okDir)}`);

      const blockedFiles = [configToml, configBak, daemonLog, desktopLog];
      if (linksCreated) {
        blockedFiles.push(
          path.join(juncToState, "config.toml"),
          path.join(juncToState, "logs", "daemon.log"),
          path.join(juncToSafe, "notes.txt")
        );
      }
      for (const badFile of blockedFiles) {
        const res = await ctx.quickReadFile(badFile, stateHome);
        assert.ok(res.error, `[${label}] quickReadFile(${badFile}) must refuse`);
        assert.equal(res.data, undefined, `[${label}] quickReadFile(${badFile}) must return no bytes`);
      }

      // Benign local user file is still readable.
      const okFile = await ctx.quickReadFile(safeFile, stateHome);
      assert.equal(okFile.error, undefined, `[${label}] benign file failed: ${JSON.stringify(okFile)}`);
      assert.equal(okFile.filename, "notes.txt");
      assert.equal(okFile.data.toString("utf8"), "ordinary benign document");
    }
  } finally {
    for (const lnk of [juncToState, juncToSafe]) {
      try {
        fs.rmSync(lnk, { recursive: true, force: true });
      } catch {
        /* ignore */
      }
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C17-C15: spotlightWin & loadingWin enforce sandbox: true, popup denial,
// navigation/redirect denial, and desktop/spotlight.html carries strict CSP
// ---------------------------------------------------------------------------

test("C17-C15: spotlightWin and loadingWin enable sandbox + navigation/popup/redirect guards and spotlight.html has strict CSP", () => {
  const created = [];
  class FakeBrowserWindow {
    constructor(opts) {
      this.opts = opts;
      this.events = {};
      this.openHandler = null;
      this.loadedFile = null;
      this.webContents = {
        setWindowOpenHandler: (fn) => {
          this.openHandler = fn;
        },
        on: (ev, fn) => {
          (this.events[ev] ||= []).push(fn);
        },
      };
      created.push(this);
    }
    isDestroyed() {
      return false;
    }
    setAlwaysOnTop() {}
    loadFile(f) {
      this.loadedFile = f;
    }
    on() {}
    hide() {}
  }

  const code = [
    "let loadingWin = null;",
    "let spotlightWin = null;",
    liftFunction(MAIN_SRC, "function createLoadingWindow()"),
    liftFunction(MAIN_SRC, "function createSpotlightWindow()"),
  ].join("\n");

  const ctx = evalInContext(code, {
    __dirname: path.join(ROOT, "desktop"),
    BrowserWindow: FakeBrowserWindow,
    screen: { getPrimaryDisplay: () => ({ workAreaSize: { width: 1920, height: 1080 } }) },
    installSpellcheckMenu: () => {},
    spotlightKeepsOnBlur: () => false,
    scheduleSpotlightDestroy: () => {},
    cancelSpotlightDestroy: () => {},
    syncSpotlightTheme: () => {},
  });

  ctx.createLoadingWindow();
  ctx.createSpotlightWindow();
  assert.equal(created.length, 2);

  for (const [label, win] of [
    ["loadingWin", created[0]],
    ["spotlightWin", created[1]],
  ]) {
    assert.equal(win.opts.webPreferences.contextIsolation, true, `${label} contextIsolation`);
    assert.equal(win.opts.webPreferences.nodeIntegration, false, `${label} nodeIntegration`);
    assert.equal(win.opts.webPreferences.sandbox, true, `${label} sandbox must be true`);
    assert.equal(typeof win.openHandler, "function", `${label} must set setWindowOpenHandler`);
    assert.deepEqual({ ...win.openHandler({ url: "https://evil.example" }) }, { action: "deny" });

    for (const ev of ["will-navigate", "will-redirect"]) {
      const handlers = win.events[ev] || [];
      assert.ok(handlers.length >= 1, `${label} must attach ${ev} guard`);
      let prevented = false;
      handlers[0]({ preventDefault: () => { prevented = true; } });
      assert.equal(prevented, true, `${label} ${ev} handler must preventDefault`);
    }
  }

  // desktop/spotlight.html strict CSP verification.
  const html = fs.readFileSync(SPOTLIGHT_HTML, "utf8").replace(/\r\n/g, "\n");
  const cspMatch = /<meta\s+[^>]*http-equiv="Content-Security-Policy"[^>]*content="([^"]+)"/i.exec(html);
  assert.ok(cspMatch, "desktop/spotlight.html must define a Content-Security-Policy meta tag");
  const csp = cspMatch[1];
  for (const directive of [
    "default-src 'none'",
    "img-src 'none'",
    "connect-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
  ]) {
    assert.ok(csp.includes(directive), `spotlight.html CSP missing ${directive}: ${csp}`);
  }
});
