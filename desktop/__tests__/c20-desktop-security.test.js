"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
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
const WAKE_JS = path.join(ROOT, "desktop", "wake-page.js");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");
const PROXY_SRC = fs.readFileSync(PROXY_MJS, "utf8").replace(/\r\n/g, "\n");

function liftFunction(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 3);
}

function liftClass(src, signature) {
  const start = src.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature}`);
  const end = src.indexOf("\n};\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return src.slice(start, end + 4);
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
    if (body !== null) req.write(body);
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

function makeDirLink(linkPath, targetDir) {
  if (process.platform === "win32") {
    const res = spawnSync("cmd", ["/c", "mklink", "/J", linkPath, targetDir], { encoding: "utf8" });
    return res.status === 0;
  }
  try {
    fs.symlinkSync(targetDir, linkPath, "dir");
    return true;
  } catch {
    return false;
  }
}

function removeDirLink(linkPath) {
  if (process.platform === "win32") {
    spawnSync("cmd", ["/c", "rmdir", linkPath], { encoding: "utf8" });
  } else {
    try {
      fs.unlinkSync(linkPath);
    } catch {
      /* ignore */
    }
  }
}

// ---------------------------------------------------------------------------
// C20-C1: iron-proxy.mjs pure LF, SOURCE.txt SHA-256 lockstep, POST /iron/adopt
// preserved, and GoogleApiLane.modelPath blocks path traversal & query/fragment injection
// ---------------------------------------------------------------------------

test("C20-C1: iron-proxy.mjs stays pure LF with matching SOURCE.txt SHA-256 and GoogleApiLane.modelPath blocks traversal/query/fragment injection", () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF (0 CR bytes)");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");
  assert.ok(
    PROXY_SRC.includes('if (sub === "adopt" && method === "POST")'),
    "POST /iron/adopt route must remain preserved"
  );

  class FakeIronProxyError extends Error {
    constructor(code, msg) {
      super(msg);
      this.code = code;
    }
  }
  const code = [
    'var GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta";',
    'var GOOGLE_DEFAULT_MODEL = "gemini-2.5-pro";',
    "function sanitizeApiHeadersC19(h) { return h || {}; }",
    "function validateApiKeyBaseUrlC18(u) { return u; }",
    liftClass(PROXY_SRC, "var GoogleApiLane = class {"),
    "var lane = new GoogleApiLane();",
  ].join("\n");
  const ctx = evalInContext(code, { IronProxyError: FakeIronProxyError });

  // Valid Gemini model identifiers pass.
  assert.equal(ctx.lane.modelPath("gemini-2.5-pro"), "models/gemini-2.5-pro");
  assert.equal(ctx.lane.modelPath("models/gemini-2.5-flash"), "models/gemini-2.5-flash");
  assert.equal(ctx.lane.modelPath("gemini-2.0-flash-exp_01"), "models/gemini-2.0-flash-exp_01");

  // Path traversal, query/fragment injection, percent-encoding, backslashes, whitespace, and control chars fail closed.
  const hostileModels = [
    "gemini/../../../v1/files#",
    "gemini/../../../v1/models?pageSize=1#",
    "models/gemini/../../../v1/files#",
    "models/..",
    "..",
    ".",
    "gemini..pro",
    "gemini-2.5-pro?key=override",
    "gemini-2.5-pro#fragment",
    "gemini-2.5-pro%2f..%2fv1%2ffiles",
    "gemini-2.5-pro\\..\\files",
    "gemini-2.5-pro bad",
    "gemini-2.5-pro\r\nX-Injected: 1",
    "",
    "models/",
    "models/sub/nested",
  ];
  for (const bad of hostileModels) {
    assert.throws(
      () => ctx.lane.modelPath(bad),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `Expected INVALID_REQUEST for model=${JSON.stringify(bad)}`
    );
  }
});

// ---------------------------------------------------------------------------
// C20-C2: iron-proxy.mjs blocks SIIT IPv4-translated IPv6 and re-validates
// baseUrl at request time (postJson / listModels / base)
// ---------------------------------------------------------------------------

test("C20-C2: iron-proxy.mjs blocks SIIT IPv4-translated IPv6 SSRF and re-validates tampered profiles.json baseUrl at request time", async () => {
  class FakeIronProxyError extends Error {
    constructor(code, msg) {
      super(msg);
      this.code = code;
    }
  }
  const unitCode = [
    liftFunction(PROXY_SRC, "function expandIpv6C18("),
    liftFunction(PROXY_SRC, "function ipv4OctetsFromHostC18("),
    liftFunction(PROXY_SRC, "function isLoopbackHostC18("),
    liftFunction(PROXY_SRC, "function isBlockedMetadataOrLinkLocalC18("),
    liftFunction(PROXY_SRC, "function validateApiKeyBaseUrlC18("),
    liftFunction(PROXY_SRC, "async function postJson("),
  ].join("\n");
  const ctx = evalInContext(unitCode, {
    IronProxyError: FakeIronProxyError,
    isIPC18: net.isIP,
  });

  // SIIT IPv4-translated IPv6 and RFC 8215 NAT64 local-use addresses must be rejected.
  const blockedUrls = [
    ["anthropic", "https://[::ffff:0:169.254.169.254]/v1"],
    ["anthropic", "https://[::ffff:0:127.0.0.1]:8787/v1"],
    ["anthropic", "https://[::ffff:0:0.0.0.0]/v1"],
    ["google", "https://[::ffff:0:169.254.169.254]/v1beta"],
    ["openai", "https://[::ffff:0:127.0.0.1]/v1"],
    ["openai-compatible", "https://[::ffff:0:169.254.169.254]/v1"],
    ["openai-compatible", "https://[::ffff:0:0.0.0.0]/v1"],
    ["anthropic", "https://[64:ff9b:1:1234::169.254.169.254]/v1"],
    ["anthropic", "https://[64:ff9b:1:1234::127.0.0.1]/v1"],
  ];
  for (const [provider, url] of blockedUrls) {
    assert.throws(
      () => ctx.validateApiKeyBaseUrlC18(url, provider),
      (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST",
      `Expected ${provider} to reject ${url}`
    );
  }
  // Benign remote HTTPS and openai-compatible loopback remain allowed.
  assert.equal(ctx.validateApiKeyBaseUrlC18("https://api.example.test/v1", "anthropic"), "https://api.example.test/v1");
  assert.equal(ctx.validateApiKeyBaseUrlC18("http://127.0.0.1:11434/v1", "openai-compatible"), "http://127.0.0.1:11434/v1");

  // postJson itself re-validates call.url BEFORE calling ctx.fetch.
  let fetchCalled = 0;
  await assert.rejects(
    () =>
      ctx.postJson(
        "anthropic",
        { url: "https://[::ffff:0:169.254.169.254]/v1/messages", headers: {}, body: {} },
        {
          profile: { provider: "anthropic" },
          fetch: async () => {
            fetchCalled += 1;
            throw new Error("should not be reached");
          },
        }
      ),
    (err) => err instanceof FakeIronProxyError && err.code === "INVALID_REQUEST"
  );
  assert.equal(fetchCalled, 0, "postJson must never call fetch for a blocked URL");

  // End-to-end live iron-proxy check: tampered profiles.json with unsafe baseUrl is blocked at request time!
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c20-c2-"));
  const dataDir = path.join(root, "proxy-data");
  fs.mkdirSync(dataDir, { recursive: true });
  const hits = [];
  const stub = await startStubServer((req, res) => {
    hits.push({ url: req.url, headers: { ...req.headers } });
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ id: "ok", choices: [{ message: { role: "assistant", content: "hi" }, finish_reason: "stop" }] }));
  });

  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const authHeaders = { Authorization: `Bearer ${proc.token}`, "Content-Type": "application/json" };

    // 1. Live POST /iron/profiles rejects SIIT IPv4-translated baseUrl.
    const rBad = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "anthropic",
        title: "SIIT Bad",
        apiKey: { baseUrl: "https://[::ffff:0:169.254.169.254]/v1" },
      }),
    });
    assert.equal(rBad.status, 400, rBad.text);

    // 2. Create a valid openai profile with an API key stored in the vault, then tamper its baseUrl on disk
    //    to point at our local stub (which is forbidden for provider="openai"!).
    const rCreate = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai",
        title: "Tampered OpenAI",
        apiKey: { baseUrl: "https://api.openai.com/v1" },
      }),
    });
    assert.equal(rCreate.status, 201, rCreate.text);
    const created = JSON.parse(rCreate.text);
    const rKey = await rawRequest(proc.port, {
      method: "POST",
      reqPath: `/iron/profiles/${created.id}/api-key`,
      headers: authHeaders,
      body: JSON.stringify({ secret: "placeholder-c20-test-val-not-real" }),
    });
    assert.equal(rKey.status, 200, rKey.text);

    await stopChild(proc.child);
    proc = null;

    const profilesPath = path.join(dataDir, "profiles.json");
    const db = JSON.parse(fs.readFileSync(profilesPath, "utf8"));
    const row = db.profiles.find((p) => p.id === created.id);
    row.apiKey.baseUrl = `http://127.0.0.1:${stub.port}/v1`;
    fs.writeFileSync(profilesPath, JSON.stringify(db, null, 2), "utf8");

    proc = await startBundledProxy(dataDir);
    const authHeaders2 = { Authorization: `Bearer ${proc.token}`, "Content-Type": "application/json" };

    // Request against the tampered openai profile MUST NOT send the key to 127.0.0.1!
    const rChat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: { ...authHeaders2, "x-iron-provider": "openai", "x-iron-profile": created.id },
      body: JSON.stringify({
        model: "gpt-4o-mini",
        messages: [{ role: "user", content: "ping" }],
      }),
    });
    assert.equal(rChat.status, 400, `Tampered baseUrl must be rejected with 400, got ${rChat.status}: ${rChat.text}`);
    assert.ok(rChat.text.includes("INVALID_REQUEST"), rChat.text);
    assert.equal(hits.length, 0, `Tampered openai baseUrl must never reach local stub: ${JSON.stringify(hits)}`);

    // Positive control: benign openai-compatible loopback profile still works cleanly.
    const rCompat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: authHeaders2,
      body: JSON.stringify({
        lane: "api-key",
        provider: "openai-compatible",
        title: "Local Loopback Stub",
        apiKey: { baseUrl: `http://127.0.0.1:${stub.port}/v1` },
      }),
    });
    assert.equal(rCompat.status, 201, rCompat.text);
    const compat = JSON.parse(rCompat.text);
    const rCompatKey = await rawRequest(proc.port, {
      method: "POST",
      reqPath: `/iron/profiles/${compat.id}/api-key`,
      headers: authHeaders2,
      body: JSON.stringify({ secret: "placeholder-c20-compat-val" }),
    });
    assert.equal(rCompatKey.status, 200, rCompatKey.text);
    const rCompatChat = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: { ...authHeaders2, "x-iron-provider": "openai-compatible", "x-iron-profile": compat.id },
      body: JSON.stringify({
        model: "local-test-model",
        messages: [{ role: "user", content: "ping" }],
      }),
    });
    assert.equal(rCompatChat.status, 200, rCompatChat.text);
    assert.equal(hits.length, 1);
  } finally {
    if (proc) await stopChild(proc.child);
    await closeServer(stub.server);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C20-C6: iron-proxy.mjs blocks GROK_HOME/IRONJARVIS_*/CLAUDE_CODE_* env keys
// and skips relative / drive-relative / UNC PATH entries in which/whichSyncC12
// ---------------------------------------------------------------------------

test("C20-C6: iron-proxy.mjs blocks additional CLI hijack env keys and ignores relative/UNC PATH entries in which/whichSyncC12", async () => {
  const code = [
    liftConst(PROXY_SRC, "VALID_CLI_ENV_KEY_RE_C19"),
    liftConst(PROXY_SRC, "DANGEROUS_CLI_ENV_KEYS"),
    liftFunction(PROXY_SRC, "function isDangerousCliEnvKey("),
    liftFunction(PROXY_SRC, "function envLookupC12("),
    liftFunction(PROXY_SRC, "function isExistingFileSyncC12("),
    liftFunction(PROXY_SRC, "function candidateExtensions("),
    liftFunction(PROXY_SRC, "function isUncOrDevicePathC18("),
    liftFunction(PROXY_SRC, "function isSafePathDirC20("),
    liftFunction(PROXY_SRC, "function whichSyncC12("),
  ].join("\n");

  const statCalls = [];
  const wrappedStatSync = (p) => {
    statCalls.push(String(p));
    return fs.statSync(p);
  };
  const ctx = evalInContext(code, {
    statSyncC12: wrappedStatSync,
    delimiter: path.delimiter,
    isAbsoluteC12: path.isAbsolute,
    joinC12: path.join,
  });
  // Evaluate async `which` in the main realm so dynamic `import("fs/promises")` works on all Node versions.
  const whichAsync = new Function(
    "isUncOrDevicePathC18",
    "isSafePathDirC20",
    "envLookupC12",
    "candidateExtensions",
    "delimiter",
    "process",
    `${liftFunction(PROXY_SRC, "async function which(")}\nreturn which;`
  )(
    ctx.isUncOrDevicePathC18,
    ctx.isSafePathDirC20,
    ctx.envLookupC12,
    ctx.candidateExtensions,
    path.delimiter,
    process
  );

  for (const dangerous of [
    "GROK_HOME",
    "GROK_API_KEY",
    "IRONJARVIS_TOKEN",
    "IRONJARVIS_MCP_TOKEN",
    "IRONJARVIS_ANY_SETTING",
    "CLAUDE_CODE_GIT_BASH_PATH",
    "CLAUDE_CODE_SHELL",
    "CLAUDE_CODE_PLUGIN_DIRS",
    "CLAUDE_CODE_EXTRA_HOOK",
    "ANTHROPIC_CUSTOM_HEADERS",
    "HOMEDRIVE",
    "HOMEPATH",
    "SYSTEMROOT",
    "WINDIR",
  ]) {
    assert.equal(ctx.isDangerousCliEnvKey(dangerous), true, `Expected ${dangerous} to be blocked`);
  }
  assert.equal(ctx.isDangerousCliEnvKey("SAFE_CUSTOM_VAR"), false);

  // Relative (`.`, `rel/bin`) and UNC/device PATH entries must be skipped without probing UNC.
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c20-c6-"));
  const safeDir = path.join(tmpDir, "safe-bin");
  fs.mkdirSync(safeDir, { recursive: true });
  const origCwd = process.cwd();
  try {
    const ext = process.platform === "win32" ? ".cmd" : "";
    const decoyCwdFile = path.join(tmpDir, `fakecli${ext}`);
    fs.writeFileSync(decoyCwdFile, "echo decoy\n", "utf8");
    const safeFile = path.join(safeDir, `goodcli${ext}`);
    fs.writeFileSync(safeFile, "echo good\n", "utf8");

    process.chdir(tmpDir);
    statCalls.length = 0;
    const hostilePath = [
      ".",
      "rel/bin",
      "\\\\192.0.2.99\\share",
      "\\/192.0.2.99\\share",
      "\\??\\UNC\\192.0.2.99\\share",
    ].join(path.delimiter);
    const envHostile = { PATH: hostilePath, PATHEXT: ".CMD;.EXE" };

    assert.equal(ctx.whichSyncC12("fakecli", envHostile), undefined, "whichSyncC12 must not resolve CWD '.'");
    assert.equal(await whichAsync("fakecli", envHostile), undefined, "which must not resolve CWD '.'");
    assert.equal(
      statCalls.some((p) => p.includes("192.0.2.99")),
      false,
      `UNC PATH entry must never be stat'd: ${JSON.stringify(statCalls)}`
    );

    // Explicit absolute local dir resolves cleanly.
    const envGood = { PATH: safeDir, PATHEXT: ".CMD;.EXE" };
    assert.equal(ctx.whichSyncC12("goodcli", envGood), safeFile);
    assert.equal(await whichAsync("goodcli", envGood), safeFile);
  } finally {
    process.chdir(origCwd);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C20-C7: desktop/main.js findCachedInstaller() blocks non-.exe / symlinks,
// and openLogsFolder() / openCustomToolsFolder() block symlinks & junctions
// ---------------------------------------------------------------------------

test("C20-C7: findCachedInstaller blocks scripts and symlinks; openLogsFolder and openCustomToolsFolder block junctions/symlinks", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c20-c7-"));
  const outside = path.join(root, "outside");
  fs.mkdirSync(outside, { recursive: true });
  const localApp = path.join(root, "localapp");
  const pending = path.join(localApp, "iron-jarvis-desktop-updater", "pending");
  fs.mkdirSync(pending, { recursive: true });

  const opened = [];
  const fakeShell = {
    openPath: (p) => {
      opened.push(p);
      return Promise.resolve("");
    },
  };
  let userDataDir = path.join(root, "userdata");
  let stateHome = path.join(root, "statehome");
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.mkdirSync(stateHome, { recursive: true });

  const code = [
    'let UPDATE_PLATFORM = "win32";',
    liftFunction(MAIN_SRC, "function findCachedInstaller("),
    liftFunction(MAIN_SRC, "function openLogsFolder("),
    liftFunction(MAIN_SRC, "function openCustomToolsFolder("),
  ].join("\n");

  const origLocalAppData = process.env.LOCALAPPDATA;
  const ctx = evalInContext(code, {
    shell: fakeShell,
    userDataDir,
    codeHostHome: () => stateHome,
  });

  const logsLink = path.join(userDataDir, "logs");
  const customLink = path.join(stateHome, "custom-tools");
  const juncPendingBase = path.join(root, "junc-localapp");
  const juncUpdaterDir = path.join(juncPendingBase, "iron-jarvis-desktop-updater");
  fs.mkdirSync(juncUpdaterDir, { recursive: true });
  const juncPending = path.join(juncUpdaterDir, "pending");

  let madeLogsLink = false;
  let madeCustomLink = false;
  let madePendingLink = false;
  try {
    process.env.LOCALAPPDATA = localApp;

    // 1. Non-.exe payload (.bat) with matching sha512 MUST be refused.
    const batPayload = Buffer.from("@echo off\r\necho pwned\r\n");
    const batSha = crypto.createHash("sha512").update(batPayload).digest("base64");
    fs.writeFileSync(path.join(pending, "evil.bat"), batPayload);
    fs.writeFileSync(path.join(pending, "update-info.json"), JSON.stringify({ fileName: "evil.bat", sha512: batSha }));
    assert.equal(ctx.findCachedInstaller(), null, "findCachedInstaller must reject .bat files");

    // 2. Valid .exe payload with matching sha512 succeeds.
    const exePayload = Buffer.from("valid-installer-bytes");
    const exeSha = crypto.createHash("sha512").update(exePayload).digest("base64");
    const goodExe = path.join(pending, "Iron-Jarvis-Setup-1.827.0.exe");
    fs.writeFileSync(goodExe, exePayload);
    fs.writeFileSync(
      path.join(pending, "update-info.json"),
      JSON.stringify({ fileName: "Iron-Jarvis-Setup-1.827.0.exe", sha512: exeSha })
    );
    assert.equal(ctx.findCachedInstaller(), path.resolve(goodExe));

    // 3. Symlinked/junctioned pending directory MUST be refused even with matching sha512.
    fs.writeFileSync(path.join(outside, "Iron-Jarvis-Setup-1.827.0.exe"), exePayload);
    fs.writeFileSync(
      path.join(outside, "update-info.json"),
      JSON.stringify({ fileName: "Iron-Jarvis-Setup-1.827.0.exe", sha512: exeSha })
    );
    madePendingLink = makeDirLink(juncPending, outside);
    if (madePendingLink) {
      process.env.LOCALAPPDATA = juncPendingBase;
      assert.equal(ctx.findCachedInstaller(), null, "findCachedInstaller must reject linked pending dir");
    }

    // 4. UNC LOCALAPPDATA refused without probing.
    process.env.LOCALAPPDATA = "\\\\192.0.2.99\\share";
    assert.equal(ctx.findCachedInstaller(), null);

    // 5. openLogsFolder & openCustomToolsFolder refuse symlink/junction target folders.
    madeLogsLink = makeDirLink(logsLink, outside);
    if (madeLogsLink) {
      const resLogs = await ctx.openLogsFolder();
      assert.equal(resLogs.ok, false, `openLogsFolder must refuse junction/symlink: ${JSON.stringify(resLogs)}`);
      assert.equal(opened.length, 0, "shell.openPath must not be called on linked logs dir");
    }

    madeCustomLink = makeDirLink(customLink, outside);
    if (madeCustomLink) {
      const resCustom = await ctx.openCustomToolsFolder();
      assert.equal(resCustom.ok, false, `openCustomToolsFolder must refuse junction/symlink: ${JSON.stringify(resCustom)}`);
      assert.equal(opened.length, 0, "shell.openPath must not be called on linked custom-tools dir");
    }

    // 6. Ancestor junction/symlink above base: junctioned userDataDir with nonexistent .ironjarvis
    //    must be refused BEFORE fs.mkdirSync creates anything inside outside/, and junctioned
    //    LOCALAPPDATA must be refused by findCachedInstaller().
    const udJunc = path.join(root, "ud-junc");
    const madeUdJunc = makeDirLink(udJunc, outside);
    if (madeUdJunc) {
      try {
        const ctxJunc = evalInContext(code, {
          shell: fakeShell,
          userDataDir: udJunc,
          codeHostHome: () => "",
        });
        const resJuncCustom = await ctxJunc.openCustomToolsFolder();
        assert.equal(resJuncCustom.ok, false, `openCustomToolsFolder must refuse junctioned userDataDir: ${JSON.stringify(resJuncCustom)}`);
        assert.equal(fs.existsSync(path.join(outside, ".ironjarvis")), false, "must NOT create .ironjarvis inside junction target");
        const resJuncLogs = await ctxJunc.openLogsFolder();
        assert.equal(resJuncLogs.ok, false, `openLogsFolder must refuse junctioned userDataDir: ${JSON.stringify(resJuncLogs)}`);
        assert.equal(fs.existsSync(path.join(outside, "logs")), false, "must NOT create logs inside junction target");
        assert.equal(opened.length, 0, "shell.openPath must never run for junctioned ancestor");

        // Junctioned LOCALAPPDATA pointing to valid localApp tree must also be rejected by findCachedInstaller().
        const laJunc = path.join(root, "la-junc");
        const madeLaJunc = makeDirLink(laJunc, localApp);
        if (madeLaJunc) {
          try {
            process.env.LOCALAPPDATA = laJunc;
            assert.equal(ctx.findCachedInstaller(), null, "findCachedInstaller must reject junctioned LOCALAPPDATA ancestor");
          } finally {
            removeDirLink(laJunc);
          }
        }
      } finally {
        removeDirLink(udJunc);
      }
    }

    // 7. Positive control: genuine non-linked logs and custom-tools dirs open cleanly.
    if (madeLogsLink) {
      removeDirLink(logsLink);
      madeLogsLink = false;
    }
    if (madeCustomLink) {
      removeDirLink(customLink);
      madeCustomLink = false;
    }
    const okLogs = await ctx.openLogsFolder();
    assert.equal(okLogs.ok, true, JSON.stringify(okLogs));
    const okCustom = await ctx.openCustomToolsFolder();
    assert.equal(okCustom.ok, true, JSON.stringify(okCustom));
    assert.deepEqual(opened, [logsLink, customLink]);
  } finally {
    if (origLocalAppData === undefined) delete process.env.LOCALAPPDATA;
    else process.env.LOCALAPPDATA = origLocalAppData;
    if (madeLogsLink) removeDirLink(logsLink);
    if (madeCustomLink) removeDirLink(customLink);
    if (madePendingLink) removeDirLink(juncPending);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C20-C8: desktop/main.js isProtectedStatePath blocks IPv4-compatible, SIIT,
// and NAT64 loopback admin-share UNC paths (and preserves sep parity)
// ---------------------------------------------------------------------------

test("C20-C8: desktop/main.js isProtectedStatePath blocks IPv4-compatible, SIIT, and NAT64 loopback admin-share UNC paths", () => {
  // Guardrail pin: Windows+Linux separator parity line stays intact.
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "desktop/main.js must preserve Windows+Linux separator parity line"
  );

  const code = [
    liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
    liftFunction(MAIN_SRC, "function isProtectedStatePath("),
  ].join("\n");
  const ctx = evalInContext(code, {
    userDataDir: process.platform === "win32" ? "C:\\Users\\test\\AppData\\Roaming\\Iron Jarvis" : "/tmp/ij-ud",
  });

  if (process.platform === "win32") {
    const stateHome = "C:\\Users\\test\\.ironjarvis";
    const protectedUncHosts = [
      "127.0.0.1",
      "--ffff-7f00-1.ipv6-literal.net",
      "0-0-0-0-0-0-7f00-0001.ipv6-literal.net",
      "0-0-0-0-ffff-0-7f00-0001.ipv6-literal.net",
      "0-0-0-0-ffff-0-0-0.ipv6-literal.net",
      "64-ff9b--7f00-1.ipv6-literal.net",
      "64-ff9b-1--7f00-1.ipv6-literal.net",
      "64-ff9b-1-abcd--7f00-1.ipv6-literal.net",
      "::127.0.0.1",
      "::ffff:0:127.0.0.1",
      "64:ff9b::127.0.0.1",
      "64:ff9b:1::127.0.0.1",
    ];
    for (const host of protectedUncHosts) {
      const target = `\\\\${host}\\C$\\Users\\test\\.ironjarvis\\secrets\\vault.db`;
      assert.equal(
        ctx.isProtectedStatePath(target, stateHome),
        true,
        `Expected protected=true for ${target}`
      );
    }
    // Positive control: benign user doc outside protected state home stays allowed.
    assert.equal(ctx.isProtectedStatePath("C:\\Users\\test\\Documents\\report.txt", stateHome), false);
    // Remote non-loopback IPv6-literal host is not rewritten to local C:\.
    assert.equal(
      ctx.isProtectedStatePath("\\\\64-ff9b--0808-0808.ipv6-literal.net\\C$\\Users\\test\\Documents\\ok.txt", stateHome),
      false
    );
  } else {
    // On Linux, also verify direct Linux state-home protection works cleanly.
    const stateHome = "/tmp/ij-c20-state";
    assert.equal(ctx.isProtectedStatePath(`${stateHome}/secrets/vault.db`, stateHome), true);
    assert.equal(ctx.isProtectedStatePath("/tmp/ij-c20-docs/report.txt", stateHome), false);
  }
});

// ---------------------------------------------------------------------------
// C20-C15: desktop/wake-page.js stops mic stream and resets st.want on
// AudioContext / node setup failure without permanent lockout
// ---------------------------------------------------------------------------

test("C20-C15: desktop/wake-page.js cleans up mic stream and resets st.want on AudioContext/node setup failure", async () => {
  const wake = require(WAKE_JS);

  // Case 1: new AudioContext() throws on both calls.
  {
    let clock = 1000;
    let gumCalls = 0;
    let trackStopped = 0;
    let shouldFailAudioCtx = true;
    const states = [];
    const env = {
      now: () => clock,
      bridge: {
        state: (s) => states.push(s),
        frame: () => {},
        battery: () => {},
      },
      getUserMedia: async () => {
        gumCalls += 1;
        return {
          getTracks: () => [
            {
              stop: () => {
                trackStopped += 1;
              },
            },
          ],
        };
      },
      AudioContext: function FakeAudioCtx() {
        if (shouldFailAudioCtx) throw new Error("AudioContext blocked");
        this.sampleRate = 16000;
        this.destination = {};
        this.resume = async () => {};
        this.close = async () => {};
        this.createMediaStreamSource = () => ({ connect: () => {}, disconnect: () => {} });
        this.createScriptProcessor = () => ({ connect: () => {}, disconnect: () => {}, onaudioprocess: null });
      },
    };

    const listener = wake.createListener(env);
    await listener.start(); // must NOT throw unhandled!
    assert.equal(gumCalls, 1);
    assert.equal(trackStopped, 1, "active mic track must be stopped when AudioContext throws");
    assert.equal(listener.state.want, false, "st.want must reset to false on setup error");
    assert.equal(listener.state.mic, false);
    assert.deepEqual(states[states.length - 1], { mic: false, why: wake.WHY.noMic });

    // During backoff window, retry waits cleanly.
    await listener.start();
    assert.equal(gumCalls, 1);

    // After retry window elapses, wake listener recovers instead of staying permanently locked out!
    shouldFailAudioCtx = false;
    clock += wake.RETRY_AFTER_MS + 1;
    await listener.start();
    assert.equal(gumCalls, 2, "listener must recover and retry getUserMedia after backoff");
    assert.equal(listener.state.mic, true);
    assert.deepEqual(states[states.length - 1], { mic: true, why: "" });
    listener.stop("");
  }

  // Case 2: createMediaStreamSource / connect throws -> closes ctx, disconnects src, stops track, resets state.
  for (const failStage of ["source", "processor", "connect"]) {
    let trackStopped = 0;
    let ctxClosed = 0;
    let srcDisconnected = 0;
    const states = [];
    const env = {
      now: () => 5000,
      bridge: {
        state: (s) => states.push(s),
        frame: () => {},
      },
      getUserMedia: async () => ({
        getTracks: () => [{ stop: () => (trackStopped += 1) }],
      }),
      AudioContext: function FakeAudioCtx() {
        this.sampleRate = 16000;
        this.destination = {};
        this.resume = async () => {};
        this.close = async () => {
          ctxClosed += 1;
        };
        this.createMediaStreamSource = () => {
          if (failStage === "source") throw new Error("source failed");
          return {
            connect: () => {
              if (failStage === "connect") throw new Error("connect failed");
            },
            disconnect: () => {
              srcDisconnected += 1;
            },
          };
        };
        this.createScriptProcessor = () => {
          if (failStage === "processor") throw new Error("processor failed");
          return { connect: () => {}, disconnect: () => {}, onaudioprocess: null };
        };
      },
    };

    const listener = wake.createListener(env);
    await listener.start();
    assert.equal(trackStopped, 1, `failStage=${failStage}: track must stop`);
    assert.equal(ctxClosed, 1, `failStage=${failStage}: AudioContext must close`);
    if (failStage !== "source") {
      assert.equal(srcDisconnected, 1, `failStage=${failStage}: source node must disconnect`);
    }
    assert.equal(listener.state.want, false);
    assert.equal(listener.state.mic, false);
    assert.deepEqual(states[states.length - 1], { mic: false, why: wake.WHY.noMic });
  }

  // Case 3: Stale-generation post-resume resolution AND stale-generation catch must NEVER tear down
  // a newer active mic session or leave st.want=true / st.mic=false lockout.
  {
    // 3a: Stale post-resume resolution while Call 2 is live.
    let seq = 0;
    const stopped = [];
    const closed = [];
    let releaseResume1 = null;
    const env = {
      now: () => 10000,
      bridge: { state: () => {}, frame: () => {} },
      getUserMedia: async () => {
        const id = ++seq;
        return { _id: id, getTracks: () => [{ stop: () => stopped.push(id) }] };
      },
      AudioContext: function FakeAudioCtx() {
        const id = seq;
        this._id = id;
        this.sampleRate = 16000;
        this.destination = {};
        this.resume = () =>
          id === 1
            ? new Promise((resolve) => {
                releaseResume1 = () => resolve();
              })
            : Promise.resolve();
        this.close = () => {
          closed.push(id);
          return Promise.resolve();
        };
        this.createMediaStreamSource = () => ({ connect: () => {}, disconnect: () => {} });
        this.createScriptProcessor = () => ({ connect: () => {}, disconnect: () => {}, onaudioprocess: null });
      },
    };
    const listener = wake.createListener(env);
    const p1 = listener.start();
    await new Promise((r) => setImmediate(r));
    assert.equal(typeof releaseResume1, "function", "Call 1 must be awaiting ctx1.resume()");

    listener.stop("");
    await listener.start();
    assert.equal(listener.state.mic, true);
    assert.equal(listener.state.want, true);
    assert.deepEqual(stopped, [1]);
    assert.deepEqual(closed, [1]);

    releaseResume1();
    await p1;
    assert.equal(listener.state.mic, true, "stale post-resume: Call 2 mic must stay live");
    assert.equal(listener.state.want, true, "stale post-resume: Call 2 want must stay true");
    assert.deepEqual(stopped, [1], "stale post-resume: Call 2 track must NOT be stopped");
    assert.deepEqual(closed, [1], "stale post-resume: Call 2 AudioContext must NOT be closed");
    listener.stop("");
  }
  {
    // 3b: Stale catch branch (generation superseded before synchronous throw in node setup).
    let seq = 0;
    const stopped = [];
    const closed = [];
    let listener = null;
    let p2 = null;
    const env = {
      now: () => 20000,
      bridge: { state: () => {}, frame: () => {} },
      getUserMedia: async () => {
        const id = ++seq;
        return { _id: id, getTracks: () => [{ stop: () => stopped.push(id) }] };
      },
      AudioContext: function FakeAudioCtx() {
        const id = seq;
        this._id = id;
        this.sampleRate = 16000;
        this.destination = {};
        this.resume = () => Promise.resolve();
        this.close = () => {
          closed.push(id);
          return Promise.resolve();
        };
        this.createMediaStreamSource = () => {
          if (id === 1) {
            // Supersede Call 1 with stop + Call 2 start, then throw into Call 1's catch!
            listener.stop("");
            p2 = listener.start();
            throw new Error("stale-gen node setup failure");
          }
          return { connect: () => {}, disconnect: () => {} };
        };
        this.createScriptProcessor = () => ({ connect: () => {}, disconnect: () => {}, onaudioprocess: null });
      },
    };
    listener = wake.createListener(env);
    await listener.start();
    assert.ok(p2, "Call 2 must have started");
    await p2;
    assert.equal(listener.state.mic, true, "stale catch: Call 2 mic must stay live");
    assert.equal(listener.state.want, true, "stale catch: Call 2 want must stay true");
    assert.deepEqual(stopped, [1], "stale catch: Call 2 track must NOT be stopped");
    assert.deepEqual(closed, [1], "stale catch: Call 2 AudioContext must NOT be closed");
    listener.stop("");
  }
});
