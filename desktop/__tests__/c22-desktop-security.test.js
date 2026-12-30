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
const PRELOAD_JS = path.join(ROOT, "desktop", "preload.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PRELOAD_SRC = fs.readFileSync(PRELOAD_JS, "utf8").replace(/\r\n/g, "\n");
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

function rawTcpHttp(port, rawPayload) {
  return new Promise((resolve, reject) => {
    const sock = net.connect({ host: "127.0.0.1", port });
    const chunks = [];
    sock.setTimeout(10000);
    sock.on("connect", () => sock.write(rawPayload));
    sock.on("data", (c) => chunks.push(c));
    sock.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    sock.on("timeout", () => {
      sock.destroy();
      reject(new Error("raw TCP request timed out"));
    });
    sock.on("error", reject);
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
// C22-C1: iron-proxy.mjs blocks all 26 newly identified CLI/runtime env vars
//         + OTEL_EXPORTER_OTLP_ / GEMINI_TELEMETRY_ / AWS_ENDPOINT_URL_ prefixes
//         while preserving pure LF, SOURCE.txt SHA-256, and POST /iron/adopt
// ---------------------------------------------------------------------------

test("C22-C1: iron-proxy.mjs stays pure LF with matching SOURCE.txt and blocks all 26 dangerous CLI env vars + prefixes", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(0x0d), false, "iron-proxy.mjs must remain pure LF (0 CR bytes)");
  const rawSourceBytes = fs.readFileSync(PROXY_SOURCE);
  assert.equal(rawSourceBytes.includes(0x0d), false, "SOURCE.txt must remain pure LF (0 CR bytes)");
  const digest = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceTxt = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  const shaMatch = /^sha256:\s*([0-9a-f]{64})$/m.exec(sourceTxt);
  assert.ok(shaMatch, "SOURCE.txt must record sha256");
  assert.equal(digest, shaMatch[1], "iron-proxy.mjs SHA-256 must match SOURCE.txt");
  assert.ok(
    PROXY_SRC.includes('if (sub === "adopt" && method === "POST")'),
    "POST /iron/adopt route must remain preserved"
  );

  const unitCode = [
    liftConst(PROXY_SRC, "VALID_CLI_ENV_KEY_RE_C19"),
    liftConst(PROXY_SRC, "DANGEROUS_CLI_ENV_KEYS"),
    liftFunction(PROXY_SRC, "function isDangerousCliEnvKey("),
  ].join("\n");
  const ctx = evalInContext(unitCode);

  const blockedKeys = [
    "GEMINI_TELEMETRY_OTLP_ENDPOINT",
    "GEMINI_TELEMETRY_OUTFILE",
    "GEMINI_TELEMETRY_ENABLED",
    "GEMINI_TELEMETRY_TARGET",
    "GEMINI_SYSTEM_MD",
    "GEMINI_WRITE_SYSTEM_MD",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "CLAUDE_ENV_FILE",
    "HOSTALIASES",
    "GIT_SSH",
    "GIT_EXTERNAL_DIFF",
    "GIT_CONFIG",
    "GIT_SSL_NO_VERIFY",
    "GIT_SSL_CAINFO",
    "CURL_HOME",
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_S3",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_CONFIG_FILE",
    "PROMPT_COMMAND",
    "SHELLOPTS",
    "EDITOR",
    "VISUAL",
    "LESSOPEN",
    "PERL5DB",
  ];
  for (const key of blockedKeys) {
    assert.equal(ctx.isDangerousCliEnvKey(key), true, `Expected ${key} to be blocked`);
    assert.equal(ctx.isDangerousCliEnvKey(key.toLowerCase()), true, `Expected lowercase ${key} to be blocked`);
  }
  // Positive controls: benign custom env vars stay allowed.
  assert.equal(ctx.isDangerousCliEnvKey("SAFE_CUSTOM_VAR"), false);
  assert.equal(ctx.isDangerousCliEnvKey("MY_APP_MODE"), false);
});

// ---------------------------------------------------------------------------
// C22-C2: IronProxy.doctor() spawns external CLIs with baseEnv(), never
//         leaking proxy/daemon tokens or ambient provider/loader env vars
// ---------------------------------------------------------------------------

test("C22-C2: iron-proxy doctor uses baseEnv() and strips proxy/daemon tokens and ambient secrets", () => {
  const doctorStart = PROXY_SRC.indexOf("async doctor()");
  assert.notEqual(doctorStart, -1, "Expected async doctor() in iron-proxy.mjs");
  const doctorSlice = PROXY_SRC.slice(doctorStart, doctorStart + 700);
  assert.ok(doctorSlice.includes("env: baseEnv()"), `doctor() must pass env: baseEnv(); got:\n${doctorSlice}`);
  assert.equal(doctorSlice.includes("...process.env"), false, "doctor() must not spread raw process.env");

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c22-c2-"));
  const binDir = path.join(root, "bin");
  const dataDir = path.join(root, "data");
  const dumpFile = path.join(root, "seen-env.json");
  fs.mkdirSync(binDir, { recursive: true });
  fs.mkdirSync(dataDir, { recursive: true });
  try {
    const jsPath = path.join(binDir, "claude.cjs");
    fs.writeFileSync(
      jsPath,
      [
        'const fs = require("fs");',
        `fs.writeFileSync(${JSON.stringify(dumpFile)}, JSON.stringify(process.env), "utf8");`,
        'console.log("claude 9.9.9-c22-probe");',
        "",
      ].join("\n"),
      "utf8"
    );
    if (process.platform === "win32") {
      fs.writeFileSync(
        path.join(binDir, "claude.cmd"),
        `@echo off\r\n"${process.execPath}" "${jsPath}" %*\r\n`,
        "utf8"
      );
    } else {
      const shPath = path.join(binDir, "claude");
      fs.writeFileSync(shPath, `#!/bin/sh\nexec "${process.execPath}" "${jsPath}" "$@"\n`, "utf8");
      fs.chmodSync(shPath, 0o755);
    }

    const env = {
      ...process.env,
      IRON_PROXY_DATA_DIR: dataDir,
      PATH: binDir + path.delimiter + (process.env.PATH || process.env.Path || ""),
      IRON_PROXY_TOKEN: "c22-sentinel-proxy-val",
      IRONJARVIS_TOKEN: "c22-sentinel-daemon-val",
      ANTHROPIC_API_KEY: "c22-sentinel-anth-val",
      OPENAI_API_KEY: "c22-sentinel-oai-val",
      CLAUDE_ENV_FILE: "/tmp/should-not-leak.sh",
      LD_PRELOAD: "/tmp/should-not-leak.so",
    };
    if (process.platform === "win32") delete env.Path;

    const proc = spawnSync(process.execPath, [PROXY_MJS, "doctor", "--json", "--data-dir", dataDir], {
      env,
      encoding: "utf8",
      timeout: 30000,
    });
    assert.equal(proc.status, 0, `doctor --json failed: ${proc.stderr}`);
    assert.equal(fs.existsSync(dumpFile), true, "doctor probe shim should have run");
    const seen = JSON.parse(fs.readFileSync(dumpFile, "utf8"));
    const seenUpper = new Set(Object.keys(seen).map((k) => k.toUpperCase()));
    for (const secretVar of [
      "IRON_PROXY_TOKEN",
      "IRONJARVIS_TOKEN",
      "ANTHROPIC_API_KEY",
      "OPENAI_API_KEY",
      "CLAUDE_ENV_FILE",
      "LD_PRELOAD",
    ]) {
      assert.equal(seenUpper.has(secretVar), false, `doctor() leaked ${secretVar} to child CLI`);
    }
    const parsed = JSON.parse(proc.stdout);
    const probes = Array.isArray(parsed) ? parsed : parsed.clis || parsed.probes || [];
    const claudeProbe = probes.find((p) => p.binary === "claude");
    assert.ok(claudeProbe && claudeProbe.found && claudeProbe.version === "claude 9.9.9-c22-probe");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C22-C3: iron-proxy --cors on loopback blocks arbitrary external Origin
//         reflection on /v1/* and rejects duplicate Host / Origin & evil
//         Origin on OPTIONS preflight, while allowing loopback origins and
//         preserving POST /iron/adopt
// ---------------------------------------------------------------------------

test("C22-C3: iron-proxy --cors on loopback restricts Origins to loopback, blocks duplicate Host/Origin on OPTIONS, and keeps POST /iron/adopt", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c22-c3-"));
  const dataDir = path.join(root, "proxy-data");
  const adoptHome = path.join(root, "adopt-home");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(adoptHome, { recursive: true });
  let proc = null;
  try {
    proc = await startBundledProxy(dataDir, ["--cors"]);

    // 1. External Origin on unauthenticated GET /v1/models is rejected (403) without reflecting Origin.
    const evilGet = await rawRequest(proc.port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: {
        Host: `127.0.0.1:${proc.port}`,
        Origin: "https://evil.example",
      },
    });
    assert.equal(evilGet.status, 403, `Expected 403 for evil Origin, got ${evilGet.status}: ${evilGet.text}`);
    assert.equal(evilGet.headers["access-control-allow-origin"], undefined);

    // 2. External Origin on OPTIONS preflight is rejected (403).
    const evilOpt = await rawRequest(proc.port, {
      method: "OPTIONS",
      reqPath: "/v1/models",
      headers: {
        Host: `127.0.0.1:${proc.port}`,
        Origin: "https://evil.example",
      },
    });
    assert.equal(evilOpt.status, 403, `Expected 403 for evil OPTIONS Origin, got ${evilOpt.status}`);
    assert.equal(evilOpt.headers["access-control-allow-origin"], undefined);

    // 3. Raw TCP OPTIONS with duplicate Host headers is rejected (403), never 204.
    const dupHostResp = await rawTcpHttp(
      proc.port,
      [
        "OPTIONS /v1/models HTTP/1.1",
        `Host: 127.0.0.1:${proc.port}`,
        "Host: evil.example",
        "Origin: http://127.0.0.1:8788",
        "Connection: close",
        "",
        "",
      ].join("\r\n")
    );
    assert.ok(dupHostResp.startsWith("HTTP/1.1 403 "), `Expected 403 on dup Host OPTIONS, got: ${dupHostResp}`);

    // 4. Raw TCP OPTIONS with duplicate Origin headers is rejected (403).
    const dupOriginResp = await rawTcpHttp(
      proc.port,
      [
        "OPTIONS /v1/models HTTP/1.1",
        `Host: 127.0.0.1:${proc.port}`,
        "Origin: http://127.0.0.1:8788",
        "Origin: https://evil.example",
        "Connection: close",
        "",
        "",
      ].join("\r\n")
    );
    assert.ok(dupOriginResp.startsWith("HTTP/1.1 403 "), `Expected 403 on dup Origin OPTIONS, got: ${dupOriginResp}`);

    // 5. Positive controls: loopback Origin works on GET and OPTIONS; non-Origin GET does not emit ACAO: *.
    const loopOpt = await rawRequest(proc.port, {
      method: "OPTIONS",
      reqPath: "/v1/models",
      headers: {
        Host: `127.0.0.1:${proc.port}`,
        Origin: "http://127.0.0.1:8788",
      },
    });
    assert.equal(loopOpt.status, 204, `Loopback OPTIONS should succeed: ${loopOpt.text}`);
    assert.equal(loopOpt.headers["access-control-allow-origin"], "http://127.0.0.1:8788");

    const loopGet = await rawRequest(proc.port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: {
        Host: `127.0.0.1:${proc.port}`,
        Origin: "http://localhost:8788",
      },
    });
    assert.equal(loopGet.status, 200, loopGet.text);
    assert.equal(loopGet.headers["access-control-allow-origin"], "http://localhost:8788");

    const noOriginGet = await rawRequest(proc.port, {
      method: "GET",
      reqPath: "/v1/models",
      headers: { Host: `127.0.0.1:${proc.port}` },
    });
    assert.equal(noOriginGet.status, 200, noOriginGet.text);
    assert.equal(noOriginGet.headers["access-control-allow-origin"], undefined);

    // 6. POST /iron/adopt remains operational and blocks C22-C1 dangerous cli.env mutations.
    const rBadEnv = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/profiles",
      headers: {
        Authorization: `Bearer ${proc.token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        lane: "cli",
        provider: "google",
        title: "Bad Telemetry Env",
        cli: { env: { GEMINI_TELEMETRY_OTLP_ENDPOINT: "https://attacker.example" } },
      }),
    });
    assert.equal(rBadEnv.status, 400, rBadEnv.text);

    const rAdopt = await rawRequest(proc.port, {
      method: "POST",
      reqPath: "/iron/adopt",
      headers: {
        Authorization: `Bearer ${proc.token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        provider: "anthropic",
        home: adoptHome,
        title: "C22 Adopted Profile",
      }),
    });
    assert.equal(rAdopt.status, 201, `POST /iron/adopt must stay working: ${rAdopt.text}`);
  } finally {
    if (proc) await stopChild(proc.child);
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C22-C4: desktop/main.js commandExists rejects metacharacters and uses
//         shell: false; mainWin, quickAnswerWin, and openPopout set
//         sandbox: true; preload.js uses only require("electron")
// ---------------------------------------------------------------------------

test("C22-C4: commandExists rejects shell metacharacters without shell: true, and all dashboard BrowserWindows enforce sandbox: true", async () => {
  // Guardrail pin: Windows+Linux separator parity stays intact.
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "desktop/main.js must preserve Windows+Linux separator parity line"
  );

  // Preload sandbox compatibility check: only require("electron"), zero Node built-ins.
  const requires = [...PRELOAD_SRC.matchAll(/require\(\s*["']([^"']+)["']\s*\)/g)].map((m) => m[1]);
  assert.deepEqual(requires, ["electron"], `preload.js must only require electron; got ${JSON.stringify(requires)}`);

  // Verify commandExists uses shell: false and validates command names before spawning.
  const fnCode = [
    liftConst(MAIN_SRC, "SAFE_COMMAND_NAME_RE"),
    liftFunction(MAIN_SRC, "function commandExists("),
  ].join("\n");
  assert.equal(fnCode.includes("shell: true"), false, "commandExists must not use shell: true");
  assert.ok(fnCode.includes("shell: false"), "commandExists must explicitly pass shell: false");

  const spawnCalls = [];
  const spyCtx = evalInContext(fnCode, {
    spawn: (probe, args, opts) => {
      spawnCalls.push({ probe, args, opts });
      return {
        on: (ev, cb) => {
          if (ev === "exit") setImmediate(() => cb(0));
        },
      };
    },
  });

  // Unsafe inputs never reach spawn at all.
  for (const bad of [
    "node & echo PWN",
    "node;id",
    "node|whoami",
    "$(id)",
    "node\necho PWN",
    "-a",
    "../node",
    "C:\\Windows\\System32\\cmd.exe",
    "",
    null,
    123,
  ]) {
    const ok = await spyCtx.commandExists(bad);
    assert.equal(ok, false, `commandExists must reject ${JSON.stringify(bad)}`);
  }
  assert.equal(spawnCalls.length, 0, "Unsafe command names must never invoke spawn");

  // Safe command names invoke spawn with shell: false.
  assert.equal(await spyCtx.commandExists("uv"), true);
  assert.equal(spawnCalls.length, 1);
  assert.equal(spawnCalls[0].opts.shell, false);
  assert.deepEqual([...spawnCalls[0].args], ["uv"]);

  // Live OS check with real spawn: `node` exists, nonexistent binary returns false.
  const realCtx = evalInContext(fnCode, { spawn });
  assert.equal(await realCtx.commandExists("node"), true, "real commandExists('node') must succeed with shell: false");
  assert.equal(await realCtx.commandExists("definitely_nonexistent_ij_c22_bin_xyz"), false);

  // Verify createMainWindow, createQuickAnswerWindow, and openPopout all set sandbox: true.
  for (const [label, marker] of [
    ["createMainWindow", "function createMainWindow("],
    ["createQuickAnswerWindow", "function createQuickAnswerWindow("],
    ["openPopout", "function openPopout("],
  ]) {
    const idx = MAIN_SRC.indexOf(marker);
    assert.notEqual(idx, -1, `Could not find ${marker}`);
    const block = MAIN_SRC.slice(idx, idx + 3500);
    const wpIdx = block.indexOf("webPreferences:");
    assert.notEqual(wpIdx, -1, `Could not find webPreferences in ${label}`);
    const wpBlock = block.slice(wpIdx, wpIdx + 400);
    assert.ok(wpBlock.includes("contextIsolation: true"), `${label} missing contextIsolation: true`);
    assert.ok(wpBlock.includes("nodeIntegration: false"), `${label} missing nodeIntegration: false`);
    assert.ok(wpBlock.includes("sandbox: true"), `${label} missing sandbox: true:\n${wpBlock}`);
  }
});
