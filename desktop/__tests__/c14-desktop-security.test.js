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
const RECORDER_TS = path.join(ROOT, "extensions", "chrome", "src", "content", "recorder.ts");
const MASK_TS = path.join(ROOT, "extensions", "chrome", "src", "content", "mask.ts");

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

function rawHttpExchange(port, rawHttpText) {
  return new Promise((resolve, reject) => {
    const sock = net.createConnection({ host: "127.0.0.1", port }, () => {
      sock.write(rawHttpText);
    });
    const chunks = [];
    sock.on("data", (c) => chunks.push(c));
    sock.on("end", () => {
      const text = Buffer.concat(chunks).toString("utf8");
      const m = /^HTTP\/1\.\d\s+(\d{3})/.exec(text);
      resolve({ status: m ? Number(m[1]) : 0, text });
    });
    sock.on("error", reject);
  });
}

function startBundledProxy(dataDir, extraArgs = []) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      process.execPath,
      [PROXY_MJS, "serve", "--port", "0", "--data-dir", dataDir, ...extraArgs],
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
// C14-C2: desktop/main.js NTFS ADS, trailing dot/space, and 8.3 path hardening
// ---------------------------------------------------------------------------

test("C14-C2: isProtectedStatePath and quickReadFile block NTFS ADS, trailing dots, and 8.3 short paths", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c14-c2-"));
  const stateHome = path.join(root, ".ironjarvis");
  const secretsDir = path.join(stateHome, "secrets");
  const userDir = path.join(root, "user-docs");

  try {
    fs.mkdirSync(secretsDir, { recursive: true });
    fs.mkdirSync(userDir, { recursive: true });
    const tokenFile = path.join(stateHome, "token.txt");
    const vaultFile = path.join(secretsDir, "vault.enc");
    const normalFile = path.join(userDir, "notes.txt");
    fs.writeFileSync(tokenFile, "DUMMY_TOKEN");
    fs.writeFileSync(vaultFile, "DUMMY_VAULT");
    fs.writeFileSync(normalFile, "ordinary user doc");

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    // Cross-platform win32 simulation (runs on both Linux CI and Windows).
    const winCtx = evalInContext(fullCode, {
      codeHostHome: () => stateHome,
      process: { ...process, platform: "win32" },
    });
    for (const bypassPath of [
      `${tokenFile}:hidden`,
      `${tokenFile}:hidden:$DATA`,
      `${tokenFile}::$DATA`,
      `${tokenFile}.`,
      `${tokenFile}.  `,
      path.join(stateHome, "secrets.", "vault.enc"),
      path.join(stateHome, "secrets:$I30:$INDEX_ALLOCATION", "vault.enc"),
      path.join(stateHome, "ironjarvis.db:hidden"),
      path.join(stateHome, "ironjarvis.db."),
      `\\\\?\\${path.join(stateHome, "secrets", "future.key")}`,
      `\\\\?\\${path.join(stateHome, "secrets", "vault.enc")}:hidden`,
      `\\\\.\\${path.join(stateHome, "secrets", "future.key")}`,
    ]) {
      assert.equal(
        winCtx.isProtectedStatePath(bypassPath, stateHome),
        true,
        `Expected isProtectedStatePath(${bypassPath}) === true`
      );
    }
    assert.equal(winCtx.isProtectedStatePath(normalFile, stateHome), false);

    // Windows 8.3 short-path + ADS parity via realpathSync.native.
    const shortHome = path.join(root, "RUNNER~1", ".ironjarvis");
    const longHome = path.join(root, "runneradmin", ".ironjarvis");
    const expand83 = (v) =>
      String(v)
        .replace(/RUNNER~1/gi, "runneradmin")
        .replace(/SECRET~1/gi, "secrets")
        .replace(/TOKEN~1\.TXT/gi, "token.txt");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const ctx83 = evalInContext(fullCode, {
      codeHostHome: () => shortHome,
      process: { ...process, platform: "win32" },
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "TOKEN~1.TXT:hidden"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "SECRET~1.", "vault.enc:alt"), longHome), true);

    // Live Windows NTFS ADS & trailing-dot quickReadFile test (primary + fallback).
    if (process.platform === "win32") {
      const adsPath = `${tokenFile}:hidden`;
      fs.writeFileSync(adsPath, "DUMMY_ADS_SECRET_ON_TOKEN");

      const liveCtx = evalInContext(fullCode, { codeHostHome: () => stateHome });
      for (const bad of [adsPath, `${adsPath}:$DATA`, `${tokenFile}.`]) {
        assert.equal(liveCtx.isProtectedStatePath(bad, stateHome), true, bad);
        const res = await liveCtx.quickReadFile(bad);
        assert.ok(res.error, `quickReadFile(${bad}) must refuse`);
        assert.equal(res.data, undefined);
      }
      // Standalone quickReadFile fallback (without isProtectedStatePath in scope).
      const fallbackCtx = evalInContext(
        [liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"), liftFunction(MAIN_SRC, "async function quickReadFile(")].join(
          "\n"
        ),
        { codeHostHome: () => stateHome }
      );
      for (const bad of [adsPath, `${adsPath}:$DATA`, `${tokenFile}.`]) {
        const res = await fallbackCtx.quickReadFile(bad);
        assert.ok(res.error, `fallback quickReadFile(${bad}) must refuse`);
        assert.equal(res.data, undefined);
      }
      const okRes = await liveCtx.quickReadFile(normalFile);
      assert.equal(okRes.error, undefined);
      assert.equal(okRes.data.toString("utf8"), "ordinary user doc");
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C14-C4: iron-proxy.mjs pure LF, SOURCE.txt SHA-256, auth on /v1/*,
// same-port loopback Origin enforcement, and duplicate Host/Origin refusal
// ---------------------------------------------------------------------------

test("C14-C4: iron-proxy.mjs stays pure LF, matches SOURCE.txt, enforces /v1/* auth and same-port Origin", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(Buffer.from("\r")), false, "iron-proxy.mjs must stay pure LF (0 CR / 0 CRLF)");
  const sha = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceText = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  assert.ok(sourceText.includes(`sha256: ${sha}`), `SOURCE.txt must pin sha256: ${sha}`);

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c14-c4-proxy-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir, ["--require-auth-for-models"]);
    const { port, token } = proc;
    const validHost = `127.0.0.1:${port}`;
    const chatBody = JSON.stringify({ model: "claude-sonnet-5", messages: [{ role: "user", content: "hi" }] });
    const msgBody = JSON.stringify({
      model: "claude-sonnet-5",
      max_tokens: 16,
      messages: [{ role: "user", content: "hi" }],
    });

    // 1. Unauthenticated /v1/* endpoints MUST return 401 AUTH_REQUIRED.
    const rModels = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: validHost },
    });
    assert.equal(rModels.status, 401);

    const rChat = await rawRequest(port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: { Host: validHost, "Content-Type": "application/json" },
      body: chatBody,
    });
    assert.equal(rChat.status, 401);

    const rMsg = await rawRequest(port, {
      method: "POST",
      reqPath: "/v1/messages",
      headers: { Host: validHost, "Content-Type": "application/json" },
      body: msgBody,
    });
    assert.equal(rMsg.status, 401);

    // 2. Cross-port loopback Origin (e.g. dev preview tab on localhost:3000) MUST return 403.
    const otherPort = port === 3000 ? 3001 : 3000;
    const rCrossPort = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: {
        Host: validHost,
        Origin: `http://localhost:${otherPort}`,
        Authorization: `Bearer ${token}`,
      },
    });
    assert.equal(rCrossPort.status, 403, `Expected 403 for cross-port Origin localhost:${otherPort}, got ${rCrossPort.status}`);

    // 3. Duplicate Origin header MUST return 403.
    const rawDupOrigin =
      `GET /v1/models HTTP/1.1\r\n` +
      `Host: ${validHost}\r\n` +
      `Origin: https://evil.example\r\n` +
      `Origin: http://127.0.0.1:${port}\r\n` +
      `Authorization: Bearer ${token}\r\n` +
      `Connection: close\r\n\r\n`;
    const dupRes = await rawHttpExchange(port, rawDupOrigin);
    assert.equal(dupRes.status, 403, `Expected 403 for duplicate Origin, got ${dupRes.status}`);

    // 4. Same-origin loopback Origin + valid bearer token succeeds.
    const okAuth = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: {
        Host: validHost,
        Origin: `http://127.0.0.1:${port}`,
        Authorization: `Bearer ${token}`,
      },
    });
    assert.equal(okAuth.status, 200);
  } finally {
    await stopChild(proc && proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C14-C9: Chrome recorder.ts sets sensitive on <select>, carries autocomplete,
// and omits secret-shaped CSS selectors
// ---------------------------------------------------------------------------

test("C14-C9: Chrome recorder.ts marks sensitive <select>, keeps autocomplete, and scrubs secret-shaped CSS", () => {
  const maskSrc = fs.readFileSync(MASK_TS, "utf8").replace(/\r\n/g, "\n");
  const maskJs = maskSrc
    .replace("export const DETAIL_MASK_RULES: ReadonlyArray<readonly [RegExp, string]> =", "const DETAIL_MASK_RULES =")
    .replace("export function maskText(text: string): string {", "function maskText(text) {");

  const recSrc = fs.readFileSync(RECORDER_TS, "utf8").replace(/\r\n/g, "\n");
  const isSensControl = liftFunction(recSrc, "function isSensitiveControl(").replace("(el: Element): boolean", "(el)");
  const targetOfJs = liftFunction(recSrc, "export function targetOf(")
    .replace("export function targetOf(el: Element): RecordedTarget", "function targetOf(el)")
    .replace("const target: RecordedTarget =", "const target =");
  const stepChangeJs = liftFunction(recSrc, "export function stepForChange(")
    .replace("export function stepForChange(el: Element, at = Date.now()): RecordedStep | null", "function stepForChange(el, at = Date.now())");

  const dummySecretKey = "sk" + "-ant-" + "api03-" + "DUMMYTESTKEY1234567890ABCDEF";
  const ctx = evalInContext([maskJs, isSensControl, targetOfJs, stepChangeJs].join("\n"), {
    describePicked: (el) => ({
      role: el.role || "combobox",
      name: el.label || "Month",
      text: "",
      tag: el.tagName.toLowerCase(),
      input_type: el.inputType || "",
      css: el.css || "#cc-exp-month",
      unique_name: true,
    }),
    autocompleteTokens: (el) =>
      String(el.autocomplete || "")
        .trim()
        .toLowerCase()
        .split(/\s+/)
        .filter(Boolean),
    fieldType: (el) => el.inputType || el.tagName.toLowerCase(),
    isSensitiveField: (el) => Boolean(el.sensitive),
  });

  // 1. Payment <select autocomplete="cc-exp-month"> gets sensitive: true + autocomplete carried.
  const ccSelect = { tagName: "SELECT", autocomplete: "cc-exp-month", sensitive: true, css: "#cc-exp-month" };
  const ccStep = ctx.stepForChange(ccSelect, 1000);
  assert.equal(ccStep.kind, "select");
  assert.equal(ccStep.sensitive, true);
  assert.equal(ccStep.target.autocomplete, "cc-exp-month");

  // 2. Even if isSensitiveField didn't know one-time-code, isSensitiveControl catches it.
  const otpSelect = { tagName: "SELECT", autocomplete: "one-time-code", sensitive: false, css: "#otp" };
  const otpStep = ctx.stepForChange(otpSelect, 1000);
  assert.equal(otpStep.sensitive, true);
  assert.equal(otpStep.target.autocomplete, "one-time-code");

  // 3. Secret-shaped CSS ID is scrubbed to "".
  const secretEl = { tagName: "BUTTON", role: "button", label: "Next", css: `#${dummySecretKey}` };
  const secretTarget = ctx.targetOf(secretEl);
  assert.equal(secretTarget.css, "");

  // 4. Benign <select> remains sensitive: false and preserves normal CSS.
  const plainSelect = { tagName: "SELECT", label: "Terms", autocomplete: "", sensitive: false, css: "#terms" };
  const plainStep = ctx.stepForChange(plainSelect, 1000);
  assert.equal(plainStep.sensitive, false);
  assert.equal(plainStep.target.css, "#terms");
});
