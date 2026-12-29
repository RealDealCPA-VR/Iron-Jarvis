"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const INTEGRITY_JS = path.join(ROOT, "desktop", "integrity.js");
const integrity = require(INTEGRITY_JS);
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
    crypto,
    setTimeout,
    clearTimeout,
    ...extraGlobals,
  });
  vm.runInContext(code, ctx);
  return ctx;
}

// ---------------------------------------------------------------------------
// C12-C1: hosted/ (codehost.json) & logs/iron-proxy.log{,.1} desktop guards
// ---------------------------------------------------------------------------

test("C12-C1: desktop/main.js protects hosted/codehost.json and logs/iron-proxy.log* in primary and fallback guards (incl. 8.3 short paths)", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c12-c1-"));
  const stateHome = path.join(root, ".ironjarvis");
  const hostedDir = path.join(stateHome, "hosted");
  const logsDir = path.join(stateHome, "logs");
  const userDir = path.join(root, "user-docs");

  try {
    fs.mkdirSync(hostedDir, { recursive: true });
    fs.mkdirSync(logsDir, { recursive: true });
    fs.mkdirSync(userDir, { recursive: true });

    const codehostFile = path.join(hostedDir, "codehost.json");
    const proxyLog = path.join(logsDir, "iron-proxy.log");
    const proxyLog1 = path.join(logsDir, "iron-proxy.log.1");
    const normalLog = path.join(logsDir, "daemon.log");
    const normalUserFile = path.join(userDir, "notes.txt");

    fs.writeFileSync(codehostFile, JSON.stringify({ pid: 99999, port: 54321, token: "demo-codehost-tok-555555" }));
    fs.writeFileSync(proxyLog, "Control API token: demo-admin-tok-111111\n");
    fs.writeFileSync(proxyLog1, "Control API token: demo-admin-tok-222222\n");
    fs.writeFileSync(normalLog, "daemon started\n");
    fs.writeFileSync(normalUserFile, "hello user");

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const ctx = evalInContext(fullCode, { codeHostHome: () => stateHome });

    // Primary guards block hosted/, hosted/codehost.json, logs/iron-proxy.log{,.1}.
    for (const p of [hostedDir, codehostFile, proxyLog, proxyLog1]) {
      assert.equal(ctx.isProtectedStatePath(p, stateHome), true, `Expected isProtectedStatePath(${p}) === true`);
    }
    assert.equal(ctx.validateOpenFolderPath(hostedDir, stateHome).ok, false);
    for (const f of [codehostFile, proxyLog, proxyLog1]) {
      const res = await ctx.quickReadFile(f);
      assert.ok(res.error, `Expected quickReadFile(${f}) to refuse`);
      assert.equal(res.data, undefined);
    }

    // Normal user files/folders and unrelated logs stay allowed.
    assert.equal(ctx.isProtectedStatePath(normalUserFile, stateHome), false);
    assert.equal(ctx.isProtectedStatePath(normalLog, stateHome), false);
    assert.equal(ctx.validateOpenFolderPath(userDir, stateHome).ok, true);
    const okRead = await ctx.quickReadFile(normalUserFile);
    assert.equal(okRead.error, undefined);
    assert.equal(okRead.data.toString("utf8"), "hello user");

    // Standalone fallback guards (without isProtectedStatePath in scope).
    const fallbackValidate = evalInContext(liftFunction(MAIN_SRC, "function validateOpenFolderPath("));
    assert.equal(fallbackValidate.validateOpenFolderPath(hostedDir, stateHome).ok, false);
    assert.equal(fallbackValidate.validateOpenFolderPath(userDir, stateHome).ok, true);

    const fallbackQuick = evalInContext(
      [liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"), liftFunction(MAIN_SRC, "async function quickReadFile(")].join("\n"),
      { codeHostHome: () => stateHome }
    );
    for (const f of [codehostFile, proxyLog, proxyLog1]) {
      const res = await fallbackQuick.quickReadFile(f);
      assert.ok(res.error, `Expected standalone quickReadFile(${f}) to refuse`);
      assert.equal(res.data, undefined);
    }
    const okFallback = await fallbackQuick.quickReadFile(normalUserFile);
    assert.equal(okFallback.error, undefined);

    // Windows 8.3 short-path parity on both sides via realpathSync.native.
    const shortHome = path.join(root, "RUNNER~1", ".ironjarvis");
    const longHome = path.join(root, "runneradmin", ".ironjarvis");
    const expand83 = (v) =>
      String(v)
        .replace(/RUNNER~1/gi, "runneradmin")
        .replace(/CODEHO~1\.JSO/gi, "codehost.json")
        .replace(/IRON-P~1\.LOG/gi, "iron-proxy.log");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const ctx83 = evalInContext(fullCode, {
      codeHostHome: () => shortHome,
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    assert.equal(ctx83.isProtectedStatePath(path.join(longHome, "hosted", "codehost.json"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "hosted", "CODEHO~1.JSO"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "logs", "IRON-P~1.LOG"), longHome), true);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C12-C6: Bundled iron-proxy.mjs spawns Windows .cmd/.bat CLIs cleanly
// ---------------------------------------------------------------------------

test("C12-C6: bundled iron-proxy.mjs stays pure LF, matches SOURCE.txt SHA-256, and doctor/run/spawnLines execute .cmd shims safely", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(Buffer.from("\r\n")), false, "iron-proxy.mjs must stay pure LF (0 CRLF)");
  const sha = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceText = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  assert.ok(sourceText.includes(`sha256: ${sha}`), `SOURCE.txt must pin sha256: ${sha}`);

  // Exercise real `iron-proxy.mjs doctor --json` with isolated PATH + data dir.
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij c12 proxy "));
  const binDir = path.join(root, "bin dir");
  const dataDir = path.join(root, "proxy-data");
  fs.mkdirSync(binDir, { recursive: true });
  fs.mkdirSync(dataDir, { recursive: true });

  try {
    const shims = [
      ["claude", "claude 1.2.3-c12demo"],
      ["codex", "codex 2.3.4-c12demo"],
      ["gemini", "gemini 3.4.5-c12demo"],
    ];
    for (const [name, ver] of shims) {
      const jsPath = path.join(binDir, `${name}.cjs`);
      fs.writeFileSync(
        jsPath,
        `const args = process.argv.slice(2);\nif (args[0] === "--version") console.log(${JSON.stringify(ver)});\nelse console.log(JSON.stringify(args));\n`,
        "utf8"
      );
      if (process.platform === "win32") {
        const p = path.join(binDir, `${name}.cmd`);
        fs.writeFileSync(p, `@echo off\r\n"${process.execPath}" "${jsPath}" %*\r\n`, "utf8");
      } else {
        const p = path.join(binDir, name);
        fs.writeFileSync(p, `#!/bin/sh\nexec "${process.execPath}" "${jsPath}" "$@"\n`, "utf8");
        fs.chmodSync(p, 0o755);
      }
    }

    const env = {
      ...process.env,
      IRON_PROXY_DATA_DIR: dataDir,
      PATH: binDir + path.delimiter + (process.env.PATH || process.env.Path || ""),
    };
    if (process.platform === "win32") {
      delete env.Path;
    }

    const docProc = spawnSync(
      process.execPath,
      [PROXY_MJS, "doctor", "--json", "--data-dir", dataDir],
      { env, encoding: "utf8", timeout: 30000 }
    );
    assert.equal(docProc.status, 0, `doctor --json failed: ${docProc.stderr}`);
    const parsed = JSON.parse(docProc.stdout);
    const probes = Array.isArray(parsed) ? parsed : parsed.clis || parsed.probes || [];
    for (const [name, ver] of shims) {
      const entry = probes.find((p) => p.binary === name);
      assert.ok(entry, `Expected doctor probe for ${name} in ${docProc.stdout}`);
      assert.equal(entry.found, true, `Expected ${name} found=true`);
      assert.equal(entry.version, ver, `Expected ${name} version=${ver}, got ${JSON.stringify(entry)}`);
    }

    // Lift runner helpers from iron-proxy.mjs and test run() + spawnLines() with
    // bare binary names AND metacharacter arguments (proving zero shell injection).
    const runnerCode = [
      'const { spawn } = require("child_process");',
      'const { statSync: statSyncC12 } = require("fs");',
      'const { delimiter, isAbsolute: isAbsoluteC12, join: joinC12 } = require("path");',
      "class CliError extends Error { constructor(code, message, details = {}) { super(message); this.code = code; this.details = details; } }",
      'const CMD_META = /([()\\][%!^"`<>&|;, *?])/g;',
      liftFunction(PROXY_SRC, "function escapeCmdCommand("),
      liftFunction(PROXY_SRC, "function escapeCmdArgument("),
      liftFunction(PROXY_SRC, "function buildLaunch("),
      liftFunction(PROXY_SRC, "function candidateExtensions("),
      liftFunction(PROXY_SRC, "function envLookupC12("),
      liftFunction(PROXY_SRC, "function isExistingFileSyncC12("),
      liftFunction(PROXY_SRC, "function isUncOrDevicePathC18("),
      liftFunction(PROXY_SRC, "function isSafePathDirC20("),
      liftFunction(PROXY_SRC, "function whichSyncC12("),
      liftFunction(PROXY_SRC, "function resolveCliLaunchC12("),
      liftFunction(PROXY_SRC, "function run("),
      liftFunction(PROXY_SRC, "function spawnLines("),
    ].join("\n");

    const rCtx = evalInContext(runnerCode);
    const metaArgs = ["hello & echo PWNED", "a|b", "foo bar", "100%safe"];

    const runRes = await rCtx.run({
      binary: "claude",
      args: metaArgs,
      env,
      timeoutMs: 15000,
    });
    assert.equal(runRes.code, 0, `run() stderr=${runRes.stderr}`);
    assert.deepEqual(JSON.parse(runRes.stdout.trim()), metaArgs);

    const streamProc = rCtx.spawnLines({
      binary: "codex",
      args: metaArgs,
      env,
      timeoutMs: 15000,
    });
    const outLines = [];
    for await (const item of streamProc.lines) {
      if (item.source === "stdout") outLines.push(item.line);
    }
    const streamExit = await streamProc.exit;
    assert.equal(streamExit.code, 0);
    assert.deepEqual(JSON.parse(outLines.join("\n").trim()), metaArgs);

    // Nonexistent binary still rejects with CLI_NOT_FOUND.
    await assert.rejects(
      () => rCtx.run({ binary: "definitely-missing-c12-cli-xyz", args: ["--version"], env, timeoutMs: 5000 }),
      (err) => err && err.code === "CLI_NOT_FOUND"
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C12-C12: verifyInstallIntegrity fails closed on corrupt JSON; integrity.js
//          rejects empty manifests and path traversal / escape keys
// ---------------------------------------------------------------------------

test("C12-C12: verifyInstallIntegrity and integrity.js fail closed on corrupt JSON, empty manifests, and traversal keys (incl. 8.3 paths)", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c12-integrity-"));
  const resDir = path.join(root, "resources");
  const daemonDir = path.join(resDir, "daemon");
  const outsideFile = path.join(root, "outside.txt");
  const stampFile = path.join(root, "install-verified.json");

  try {
    fs.mkdirSync(daemonDir, { recursive: true });
    fs.writeFileSync(path.join(daemonDir, "ok.bin"), "hello");
    fs.writeFileSync(outsideFile, "12345");

    // 1. integrity.js: empty / missing / non-object files -> ok: false.
    for (const badManifest of [null, undefined, {}, { files: null }, { files: {} }, { files: [] }]) {
      const s = integrity.verifyManifest(resDir, badManifest);
      const a = await integrity.verifyManifestAsync(resDir, badManifest, 2);
      assert.equal(s.ok, false, `verifyManifest must fail closed on ${JSON.stringify(badManifest)}`);
      assert.equal(a.ok, false, `verifyManifestAsync must fail closed on ${JSON.stringify(badManifest)}`);
      assert.deepEqual(a, s);
    }

    // 2. integrity.js: traversal and absolute keys rejected even when target exists on disk!
    const traversalManifest = {
      version: "1.817.0",
      files: {
        "../outside.txt": 5,
        "daemon/../../outside.txt": 5,
        [outsideFile]: 5,
        ".": 0,
      },
    };
    const ts = integrity.verifyManifest(resDir, traversalManifest);
    const ta = await integrity.verifyManifestAsync(resDir, traversalManifest, 2);
    assert.equal(ts.ok, false);
    assert.equal(ta.ok, false);
    assert.equal(ts.missing.length, 4);
    assert.deepEqual(ta, ts);

    // 3. integrity.js: valid manifest passes both sync & async identically.
    const validManifest = integrity.buildManifest(resDir, ["daemon"], "1.817.0");
    const vs = integrity.verifyManifest(resDir, validManifest);
    const va = await integrity.verifyManifestAsync(resDir, validManifest, 2);
    assert.equal(vs.ok, true);
    assert.equal(vs.checked, 1);
    assert.deepEqual(va, vs);

    // 4. integrity.js: Windows 8.3 short-path parity (RUNNER~1 vs runneradmin) via realpathSync.native.
    const shortRes = path.join(root, "RUNNER~1", "resources");
    fs.mkdirSync(path.join(shortRes, "daemon"), { recursive: true });
    fs.writeFileSync(path.join(shortRes, "daemon", "ok.bin"), "hello");
    const expand83 = (v) => String(v).replace(/RUNNER~1/gi, "runneradmin");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const fakeFs = {
      ...fs,
      realpathSync: fakeRealSync,
      promises: {
        ...fs.promises,
        realpath: async (v) => expand83(v),
      },
    };
    const intSrc = fs.readFileSync(INTEGRITY_JS, "utf8").replace(/\r\n/g, "\n");
    const intMod = { exports: {} };
    evalInContext(intSrc, {
      module: intMod,
      exports: intMod.exports,
      require: (name) => (name === "fs" ? fakeFs : require(name)),
    });
    const m83 = { version: "1.817.0", files: { "daemon/ok.bin": 5 } };
    assert.equal(intMod.exports.verifyManifest(shortRes, m83).ok, true);
    assert.equal((await intMod.exports.verifyManifestAsync(shortRes, m83, 2)).ok, true);

    // 4b. integrity.js: realpath failure MUST fail closed (never fall open to lexical path.resolve).
    const throwingRealSync = () => {
      throw new Error("EACCES: realpath failed");
    };
    throwingRealSync.native = () => {
      throw new Error("EACCES: realpath.native failed");
    };
    const throwingFs = {
      ...fs,
      realpathSync: throwingRealSync,
      promises: {
        ...fs.promises,
        realpath: async () => {
          throw new Error("EACCES: async realpath failed");
        },
      },
    };
    const intFailMod = { exports: {} };
    evalInContext(intSrc, {
      module: intFailMod,
      exports: intFailMod.exports,
      require: (name) => (name === "fs" ? throwingFs : require(name)),
    });
    const failSync = intFailMod.exports.verifyManifest(resDir, validManifest);
    const failAsync = await intFailMod.exports.verifyManifestAsync(resDir, validManifest, 2);
    assert.equal(failSync.ok, false);
    assert.equal(failAsync.ok, false);
    assert.deepEqual(Array.from(failSync.missing), ["daemon/ok.bin"]);
    assert.deepEqual(Array.from(failAsync.missing), ["daemon/ok.bin"]);

    // 5. desktop/main.js: verifyInstallIntegrity + verifyInstallIntegrityInBackground
    const logs = [];
    const corruptCalls = [];
    const mainCode = [
      "const IS_PACKAGED = true;",
      `const RES_DIR = ${JSON.stringify(resDir)};`,
      "let shuttingDown = false;",
      "function readInstallManifestStat() { return null; }",
      "function matchesVerifiedStamp() { return null; }",
      "function writeVerifiedStamp() {}",
      `function installVerifiedStampFile() { return ${JSON.stringify(stampFile)}; }`,
      "function fileLogger() { return (line) => logs.push(line); }",
      "function handleCorruptInstall(res) { corruptCalls.push(res); }",
      liftFunction(MAIN_SRC, "function verifyInstallIntegrityInBackground("),
      liftFunction(MAIN_SRC, "function verifyInstallIntegrity("),
    ].join("\n");

    const mCtx = evalInContext(mainCode, { integrity, logs, corruptCalls });
    const mPath = integrity.manifestPath(resDir);

    // 5a. Missing manifest (ENOENT) -> pre-manifest install -> ok: true.
    assert.equal(fs.existsSync(mPath), false);
    const missingRes = mCtx.verifyInstallIntegrity();
    assert.equal(missingRes.ok, true);
    assert.equal(missingRes.checked, 0);

    // 5b. Truncated / corrupt JSON -> ok: false, missing: ["install-manifest.json"], logs DAMAGED.
    fs.writeFileSync(mPath, '{"version":"1.817.0","files":{"daemon/ok.bin":', "utf8");
    const corruptRes = mCtx.verifyInstallIntegrity();
    assert.equal(corruptRes.ok, false);
    assert.deepEqual(Array.from(corruptRes.missing), [integrity.MANIFEST_NAME]);
    assert.ok(logs.some((l) => l.includes("DAMAGED install manifest")), `Expected DAMAGED log, got: ${logs}`);

    // 5c. Background check on corrupt JSON removes cached stamp and triggers handleCorruptInstall.
    fs.writeFileSync(stampFile, '{"checked":1}', "utf8");
    mCtx.verifyInstallIntegrityInBackground();
    assert.equal(fs.existsSync(stampFile), false, "Background check must unlink stale verified stamp");
    assert.equal(corruptCalls.length, 1);
    assert.equal(corruptCalls[0].ok, false);
    assert.deepEqual(Array.from(corruptCalls[0].missing), [integrity.MANIFEST_NAME]);

    // 5d. Empty manifest JSON on disk -> ok: false.
    fs.writeFileSync(mPath, JSON.stringify({ version: "1.817.0", files: {} }), "utf8");
    const emptyDiskRes = mCtx.verifyInstallIntegrity();
    assert.equal(emptyDiskRes.ok, false);

    // 5e. Valid manifest JSON on disk -> ok: true.
    fs.writeFileSync(mPath, JSON.stringify(validManifest), "utf8");
    const okDiskRes = mCtx.verifyInstallIntegrity();
    assert.equal(okDiskRes.ok, true);
    assert.equal(okDiskRes.checked, 1);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
