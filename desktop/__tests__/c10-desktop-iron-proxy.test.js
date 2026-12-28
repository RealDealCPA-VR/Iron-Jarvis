"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const MAIN_JS = path.resolve(__dirname, "..", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PROXY_MJS = path.resolve(__dirname, "..", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SRC = fs.readFileSync(PROXY_MJS, "utf8").replace(/\r\n/g, "\n");

function liftFunction(signature) {
  const start = MAIN_SRC.indexOf(signature);
  assert.notEqual(start, -1, `Could not find ${signature} in desktop/main.js`);
  const end = MAIN_SRC.indexOf("\n}\n", start);
  assert.notEqual(end, -1, `Could not find closing brace for ${signature}`);
  return MAIN_SRC.slice(start, end + 3);
}

function liftConst(name) {
  const m = new RegExp(`^const ${name} = [\\s\\S]*?;`, "m").exec(MAIN_SRC);
  assert.ok(m, `Could not find const ${name} in desktop/main.js`);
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
    const env = {
      ...process.env,
      IRON_PROXY_DATA_DIR: dataDir,
    };
    const child = spawn(
      process.execPath,
      [PROXY_MJS, "serve", "--port", "0", "--data-dir", dataDir, ...extraArgs],
      {
        cwd: dataDir,
        env,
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

test("C10-C13: bundled iron-proxy enforces Host allowlist, Origin/Sec-Fetch-Site CSRF guards, and JSON Content-Type", async () => {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c10-proxy-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir);
    const { port, token } = proc;
    const validHost = `127.0.0.1:${port}`;

    // 1. Foreign Host header (DNS rebinding) -> 403 on all endpoints.
    for (const badHost of ["evil.invalid", `rebind.example:${port}`, `127.0.0.1.evil.example:${port}`]) {
      const rModels = await rawRequest(port, {
        method: "GET",
        reqPath: "/v1/models",
        headers: { Host: badHost },
      });
      assert.equal(rModels.status, 403, `Expected 403 for Host=${badHost} on /v1/models, got ${rModels.status}`);

      const rChat = await rawRequest(port, {
        method: "POST",
        reqPath: "/v1/chat/completions",
        headers: { Host: badHost, "Content-Type": "application/json" },
        body: JSON.stringify({ model: "gpt-5", messages: [{ role: "user", content: "hi" }] }),
      });
      assert.equal(rChat.status, 403, `Expected 403 for Host=${badHost} on /v1/chat/completions`);
    }

    // 2. Non-loopback Origin and Origin: null -> 403.
    for (const badOrigin of ["https://evil.example", "http://attacker.invalid:8080", "null"]) {
      const r = await rawRequest(port, {
        method: "POST",
        reqPath: "/v1/chat/completions",
        headers: { Host: validHost, Origin: badOrigin, "Content-Type": "application/json" },
        body: JSON.stringify({ model: "gpt-5", messages: [{ role: "user", content: "hi" }] }),
      });
      assert.equal(r.status, 403, `Expected 403 for Origin=${badOrigin}, got ${r.status}`);
    }

    // 3. Sec-Fetch-Site: cross-site -> 403 even with valid Host and JSON Content-Type.
    const rCross = await rawRequest(port, {
      method: "POST",
      reqPath: "/v1/messages",
      headers: {
        Host: validHost,
        "Sec-Fetch-Site": "cross-site",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ model: "claude-sonnet-5", max_tokens: 16, messages: [{ role: "user", content: "hi" }] }),
    });
    assert.equal(rCross.status, 403, `Expected 403 for Sec-Fetch-Site: cross-site, got ${rCross.status}`);

    // 4. CSRF text/plain, form-urlencoded, and missing Content-Type -> 415 on model POST endpoints.
    const chatPayload = JSON.stringify({ model: "claude-sonnet-5", messages: [{ role: "user", content: "hi" }] });
    const msgPayload = JSON.stringify({
      model: "claude-sonnet-5",
      max_tokens: 16,
      messages: [{ role: "user", content: "hi" }],
    });
    for (const [reqPath, payload] of [
      ["/v1/chat/completions", chatPayload],
      ["/v1/messages", msgPayload],
    ]) {
      for (const badCt of ["text/plain", "text/plain; charset=utf-8", "application/x-www-form-urlencoded"]) {
        const r = await rawRequest(port, {
          method: "POST",
          reqPath,
          headers: { Host: validHost, "Content-Type": badCt },
          body: payload,
        });
        assert.equal(r.status, 415, `Expected 415 for ${reqPath} Content-Type=${badCt}, got ${r.status}`);
      }
      const rMissing = await rawRequest(port, {
        method: "POST",
        reqPath,
        headers: { Host: validHost, "Content-Length": String(Buffer.byteLength(payload)) },
        body: payload,
      });
      assert.equal(rMissing.status, 415, `Expected 415 for ${reqPath} missing Content-Type, got ${rMissing.status}`);
    }

    // 5. Legitimate loopback requests succeed.
    const okModels = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: validHost },
    });
    assert.equal(okModels.status, 200);
    assert.equal(JSON.parse(okModels.text).object, "list");

    const okLocalhost = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: `localhost:${port}` },
    });
    assert.equal(okLocalhost.status, 200);

    const okControl = await rawRequest(port, {
      method: "GET",
      reqPath: "/iron/profiles",
      headers: { Host: validHost, Authorization: `Bearer ${token}` },
    });
    assert.equal(okControl.status, 200);
    assert.deepEqual(JSON.parse(okControl.text), []);

    // Valid JSON POST reaches handler (returns 404 no_profile, NOT 403/415).
    const okChat = await rawRequest(port, {
      method: "POST",
      reqPath: "/v1/chat/completions",
      headers: { Host: validHost, "Content-Type": "application/json" },
      body: chatPayload,
    });
    assert.equal(okChat.status, 404);
    assert.equal(JSON.parse(okChat.text).error.code, "no_profile");

    // 6. CliLane.stream uses an isolated temp cwd rather than ctx.profile.cli.home.
    const cliLaneStart = PROXY_SRC.indexOf("var CliLane = class");
    assert.notEqual(cliLaneStart, -1);
    const streamStart = PROXY_SRC.indexOf("async *stream(req, ctx)", cliLaneStart);
    assert.notEqual(streamStart, -1);
    const streamEnd = PROXY_SRC.indexOf("async checkAuth(", streamStart);
    assert.notEqual(streamEnd, -1);
    const streamBody = PROXY_SRC.slice(streamStart, streamEnd);
    assert.equal(streamBody.includes("cwd: ctx.profile.cli.home"), false, "CliLane.stream must not run with cwd=profile.cli.home");
    assert.equal(streamBody.includes("cwd: workDir"), true, "CliLane.stream must pass isolated temp workDir as cwd");
    assert.equal(streamBody.includes("mkdtemp"), true, "CliLane.stream must create isolated temp dir");
  } finally {
    await stopChild(proc && proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

test("C10-C13: --require-auth-for-models enforces bearer auth on /v1/models on loopback", async () => {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c10-proxy-auth-"));
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir, ["--require-auth-for-models"]);
    const { port, token } = proc;
    const validHost = `127.0.0.1:${port}`;

    const unauth = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: validHost },
    });
    assert.equal(unauth.status, 401);

    const auth = await rawRequest(port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: validHost, Authorization: `Bearer ${token}` },
    });
    assert.equal(auth.status, 200);
  } finally {
    await stopChild(proc && proc.child);
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
});

test("C10-C14: desktop/main.js protects .iron-proxy, IRON_PROXY_DATA_DIR, terminals-mcp, and iron-proxy.log (including Windows 8.3 paths)", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c10-desktop-"));
  const stateHome = path.join(root, ".ironjarvis");
  const siblingProxy = path.join(root, ".iron-proxy");
  const customProxy = path.join(root, "custom-proxy-state");
  const fakeUserHome = path.join(root, "fake-home");
  const homeProxy = path.join(fakeUserHome, ".iron-proxy");
  const userDir = path.join(root, "user-docs");

  try {
    for (const dir of [
      path.join(stateHome, "secrets"),
      path.join(stateHome, "terminals-mcp"),
      path.join(stateHome, "logs"),
      path.join(siblingProxy, "cli-homes", "prof_1"),
      path.join(customProxy, "cli-homes", "prof_2"),
      homeProxy,
      userDir,
    ]) {
      fs.mkdirSync(dir, { recursive: true });
    }

    fs.writeFileSync(path.join(stateHome, "terminals-mcp", "pane1.json"), '{"pane":1}');
    fs.writeFileSync(path.join(stateHome, "logs", "iron-proxy.log"), "proxy log text");
    fs.writeFileSync(path.join(stateHome, "logs", "iron-proxy.log.1"), "rotated proxy log");
    fs.writeFileSync(path.join(siblingProxy, "proxy.json"), '{"url":"http://127.0.0.1:9999"}');
    fs.writeFileSync(path.join(siblingProxy, "vault.key"), "local-test-vault-key-placeholder");
    fs.writeFileSync(path.join(siblingProxy, "vault.json"), "{}");
    fs.writeFileSync(path.join(siblingProxy, "cli-homes", "prof_1", ".credentials.json"), "{}");
    fs.writeFileSync(path.join(customProxy, "proxy.json"), '{"url":"http://127.0.0.1:9998"}');
    fs.writeFileSync(path.join(customProxy, "vault.key"), "custom-vault-key-placeholder");
    fs.writeFileSync(path.join(homeProxy, "vault.key"), "home-vault-key-placeholder");
    fs.writeFileSync(path.join(userDir, "report.txt"), "ordinary user report");

    const code = [
      liftConst("PROTECTED_STATE_DIRS"),
      liftConst("QUICK_ATTACH_MAX_BYTES"),
      liftFunction("function isProtectedStatePath("),
      liftFunction("function validateOpenFolderPath("),
      liftFunction("async function quickReadFile("),
    ].join("\n");

    const fakeEnv = { ...process.env, IRON_PROXY_DATA_DIR: customProxy };
    const ctx = evalInContext(code, {
      codeHostHome: () => stateHome,
      os: { ...os, homedir: () => fakeUserHome },
      process: { ...process, env: fakeEnv, platform: process.platform },
    });

    const mustProtect = [
      path.join(stateHome, "terminals-mcp"),
      path.join(stateHome, "terminals-mcp", "pane1.json"),
      path.join(stateHome, "logs", "iron-proxy.log"),
      path.join(stateHome, "logs", "iron-proxy.log.1"),
      path.join(siblingProxy, "proxy.json"),
      path.join(siblingProxy, "vault.key"),
      path.join(siblingProxy, "vault.json"),
      path.join(siblingProxy, "cli-homes", "prof_1", ".credentials.json"),
      path.join(customProxy, "proxy.json"),
      path.join(customProxy, "vault.key"),
      path.join(homeProxy, "vault.key"),
    ];
    for (const p of mustProtect) {
      assert.equal(ctx.isProtectedStatePath(p, stateHome), true, `Expected isProtectedStatePath(${p}) === true`);
    }

    for (const dir of [path.join(stateHome, "terminals-mcp"), siblingProxy, customProxy, homeProxy]) {
      const res = ctx.validateOpenFolderPath(dir, stateHome);
      assert.equal(res.ok, false, `Expected validateOpenFolderPath(${dir}) to refuse`);
    }

    for (const f of [
      path.join(stateHome, "terminals-mcp", "pane1.json"),
      path.join(stateHome, "logs", "iron-proxy.log"),
      path.join(siblingProxy, "proxy.json"),
      path.join(siblingProxy, "vault.key"),
      path.join(customProxy, "vault.key"),
      path.join(homeProxy, "vault.key"),
    ]) {
      const res = await ctx.quickReadFile(f);
      assert.ok(res.error, `Expected quickReadFile(${f}) to refuse`);
      assert.equal(res.data, undefined);
    }

    // Normal user files/folders remain allowed.
    assert.equal(ctx.isProtectedStatePath(path.join(userDir, "report.txt"), stateHome), false);
    assert.equal(ctx.validateOpenFolderPath(userDir, stateHome).ok, true);
    const okRead = await ctx.quickReadFile(path.join(userDir, "report.txt"));
    assert.equal(okRead.error, undefined);
    assert.equal(okRead.data.toString("utf8"), "ordinary user report");

    // Windows 8.3 short-path parity (RUNNER~1 vs runneradmin, plus 8.3 filenames
    // like IRONJA~1.DB / SECRET~1.KEY / VAULT~1.KEY resolved via realpathSync.native).
    const shortHome = path.join(root, "RUNNER~1", ".ironjarvis");
    const longHome = path.join(root, "runneradmin", ".ironjarvis");
    const shortProxy = path.join(root, "RUNNER~1", "custom-proxy");
    const longProxy = path.join(root, "runneradmin", "custom-proxy");
    const expand83 = (v) =>
      String(v)
        .replace(/RUNNER~1/gi, "runneradmin")
        .replace(/IRONJA~1\.DB/gi, "ironjarvis.db")
        .replace(/IRONJA~2\.DB-/gi, "ironjarvis.db-wal")
        .replace(/SECRET~1\.KEY/gi, ".secrets.key")
        .replace(/VAULT~1\.KEY/gi, ".vault.key");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const ctx83 = evalInContext(code, {
      codeHostHome: () => shortHome,
      os: { ...os, homedir: () => path.join(root, "RUNNER~1") },
      process: { ...process, env: { ...process.env, IRON_PROXY_DATA_DIR: shortProxy }, platform: process.platform },
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    assert.equal(ctx83.isProtectedStatePath(path.join(longHome, "terminals-mcp", "p.json"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "logs", "iron-proxy.log"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(longProxy, "vault.key"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortProxy, "proxy.json"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "IRONJA~1.DB"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "IRONJA~2.DB-"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(root, "RUNNER~1", "SomeDir", "SECRET~1.KEY"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(root, "RUNNER~1", "SomeDir", "VAULT~1.KEY"), shortHome), true);

    // Standalone quickReadFile fallback (without isProtectedStatePath in scope)
    // must also block Windows 8.3 short filenames resolved via realpathSync.native.
    const shortDbFile = path.join(userDir, "IRONJA~1.DB");
    const shortKeyFile = path.join(userDir, "SECRET~1.KEY");
    fs.writeFileSync(shortDbFile, "sqlite-placeholder");
    fs.writeFileSync(shortKeyFile, "key-placeholder");
    const quickOnlyCode = [
      liftConst("QUICK_ATTACH_MAX_BYTES"),
      liftFunction("async function quickReadFile("),
    ].join("\n");
    const ctxQuickFallback = evalInContext(quickOnlyCode, {
      codeHostHome: () => stateHome,
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    const resShortDb = await ctxQuickFallback.quickReadFile(shortDbFile);
    assert.ok(resShortDb.error, "Expected standalone quickReadFile to refuse IRONJA~1.DB");
    assert.equal(resShortDb.data, undefined);
    const resShortKey = await ctxQuickFallback.quickReadFile(shortKeyFile);
    assert.ok(resShortKey.error, "Expected standalone quickReadFile to refuse SECRET~1.KEY");
    assert.equal(resShortKey.data, undefined);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
