"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const PROXY_MJS = path.join(ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");
const PROXY_SOURCE = path.join(ROOT, "desktop", "vendor", "iron-proxy", "SOURCE.txt");
const PROXY_SRC = fs.readFileSync(PROXY_MJS, "utf8").replace(/\r\n/g, "\n");
const MASK_TS = path.join(ROOT, "extensions", "chrome", "src", "content", "mask.ts");
const INDEX_TS = path.join(ROOT, "extensions", "chrome", "src", "content", "index.ts");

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
// C13-C5: Desktop protection for shell-logs/, terminals-scrollback/, trash/,
// terminals.json, and ironjarvis.db.corrupt-* (primary + fallback + 8.3 paths)
// ---------------------------------------------------------------------------

test("C13-C5: desktop/main.js protects shell-logs, terminals-scrollback, trash, terminals.json, and corrupt DBs (incl. 8.3 paths)", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c13-c5-"));
  const stateHome = path.join(root, ".ironjarvis");
  const shellLogsDir = path.join(stateHome, "shell-logs", "abc123");
  const scrollbackDir = path.join(stateHome, "terminals-scrollback");
  const trashDir = path.join(stateHome, "trash", "20261228", "claude-carry");
  const logsDir = path.join(stateHome, "logs");
  const userDir = path.join(root, "user-docs");

  try {
    for (const d of [shellLogsDir, scrollbackDir, trashDir, logsDir, userDir]) {
      fs.mkdirSync(d, { recursive: true });
    }
    const shellLogFile = path.join(shellLogsDir, "cmd.log");
    const scrollbackFile = path.join(scrollbackDir, "pane1.bin");
    const trashFile = path.join(trashDir, "conv.jsonl");
    const terminalsJson = path.join(stateHome, "terminals.json");
    const corruptDb = path.join(stateHome, "ironjarvis.db.corrupt-20261228-120000");
    const normalLog = path.join(logsDir, "daemon.log");
    const normalUserFile = path.join(userDir, "notes.txt");

    fs.writeFileSync(shellLogFile, "raw stdout");
    fs.writeFileSync(scrollbackFile, "scrollback");
    fs.writeFileSync(trashFile, '{"msg":"private"}');
    fs.writeFileSync(terminalsJson, '{"terminals":[]}');
    fs.writeFileSync(corruptDb, "corrupt sqlite bytes");
    fs.writeFileSync(normalLog, "daemon ok\n");
    fs.writeFileSync(normalUserFile, "user ok");

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const ctx = evalInContext(fullCode, { codeHostHome: () => stateHome });

    for (const p of [shellLogsDir, scrollbackDir, trashDir, shellLogFile, scrollbackFile, trashFile, terminalsJson, corruptDb]) {
      assert.equal(ctx.isProtectedStatePath(p, stateHome), true, `Expected isProtectedStatePath(${p}) === true`);
    }
    for (const dir of [
      path.join(stateHome, "shell-logs"),
      scrollbackDir,
      path.join(stateHome, "trash"),
    ]) {
      assert.equal(ctx.validateOpenFolderPath(dir, stateHome).ok, false, `Expected validateOpenFolderPath(${dir}) refused`);
    }
    for (const f of [shellLogFile, scrollbackFile, trashFile, terminalsJson, corruptDb]) {
      const res = await ctx.quickReadFile(f);
      assert.ok(res.error, `Expected quickReadFile(${f}) refused`);
      assert.equal(res.data, undefined);
    }

    // Controls: normal user docs and daemon.log remain accessible.
    assert.equal(ctx.isProtectedStatePath(normalUserFile, stateHome), false);
    assert.equal(ctx.isProtectedStatePath(normalLog, stateHome), false);
    assert.equal(ctx.validateOpenFolderPath(userDir, stateHome).ok, true);
    const okRead = await ctx.quickReadFile(normalUserFile);
    assert.equal(okRead.error, undefined);
    assert.equal(okRead.data.toString("utf8"), "user ok");

    // Standalone fallback guards (without isProtectedStatePath in scope).
    const fallbackValidate = evalInContext(liftFunction(MAIN_SRC, "function validateOpenFolderPath("));
    for (const dir of [path.join(stateHome, "shell-logs"), scrollbackDir, path.join(stateHome, "trash")]) {
      assert.equal(fallbackValidate.validateOpenFolderPath(dir, stateHome).ok, false);
    }
    assert.equal(fallbackValidate.validateOpenFolderPath(userDir, stateHome).ok, true);

    const fallbackQuick = evalInContext(
      [liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"), liftFunction(MAIN_SRC, "async function quickReadFile(")].join("\n"),
      { codeHostHome: () => stateHome }
    );
    for (const f of [shellLogFile, scrollbackFile, trashFile, terminalsJson, corruptDb]) {
      const res = await fallbackQuick.quickReadFile(f);
      assert.ok(res.error, `Expected standalone quickReadFile(${f}) refused`);
      assert.equal(res.data, undefined);
    }

    // Windows 8.3 short-path parity on both sides via realpathSync.native.
    const shortHome = path.join(root, "RUNNER~1", ".ironjarvis");
    const longHome = path.join(root, "runneradmin", ".ironjarvis");
    const expand83 = (v) =>
      String(v)
        .replace(/RUNNER~1/gi, "runneradmin")
        .replace(/SHELL-~1/gi, "shell-logs")
        .replace(/TERMIN~1\.JSO/gi, "terminals.json")
        .replace(/TERMIN~2/gi, "terminals-scrollback")
        .replace(/IRONJA~1\.COR/gi, "ironjarvis.db.corrupt-20261228-120000");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const ctx83 = evalInContext(fullCode, {
      codeHostHome: () => shortHome,
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    assert.equal(ctx83.isProtectedStatePath(path.join(longHome, "shell-logs", "abc", "cmd.log"), shortHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "SHELL-~1", "abc", "cmd.log"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "TERMIN~1.JSO"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "TERMIN~2", "pane1.bin"), longHome), true);
    assert.equal(ctx83.isProtectedStatePath(path.join(shortHome, "IRONJA~1.COR"), longHome), true);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C13-C14: iron-proxy.mjs pure LF, SOURCE.txt SHA-256, and canonical symlink /
// NTFS-junction containment in deleteProfile / isSafeCliHomeToDeleteC13
// ---------------------------------------------------------------------------

test("C13-C14: iron-proxy.mjs stays pure LF, matches SOURCE.txt SHA-256, and refuses symlink/junction escape in deleteProfile", async () => {
  const rawBytes = fs.readFileSync(PROXY_MJS);
  assert.equal(rawBytes.includes(Buffer.from("\r\n")), false, "iron-proxy.mjs must stay pure LF (0 CRLF)");
  const sha = crypto.createHash("sha256").update(rawBytes).digest("hex");
  const sourceText = fs.readFileSync(PROXY_SOURCE, "utf8").replace(/\r\n/g, "\n");
  assert.ok(sourceText.includes(`sha256: ${sha}`), `SOURCE.txt must pin sha256: ${sha}`);

  const code = [
    'const { dirname: dirnameC13, isAbsolute, join: join6, relative, resolve, sep } = require("path");',
    'const { lstat: lstatC13, realpath: realpathC13, rm: rm2 } = require("fs/promises");',
    'const { realpathSync: realpathSyncC13 } = require("fs");',
    liftFunction(PROXY_SRC, "function samePath("),
    liftFunction(PROXY_SRC, "function isStrictlyInside("),
    liftFunction(PROXY_SRC, "async function canonicalPathC13("),
    liftFunction(PROXY_SRC, "async function isSafeCliHomeToDeleteC13("),
  ].join("\n");
  const ctx = evalInContext(code);

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c13-c14-"));
  const cliHomes = path.join(root, "data", "cli-homes");
  const providerDir = path.join(cliHomes, "anthropic");
  const legHome = path.join(providerDir, "prof_legit");
  const victimDir = path.join(root, "victim-outside");
  const victimFile = path.join(victimDir, "important.txt");

  try {
    fs.mkdirSync(legHome, { recursive: true });
    fs.mkdirSync(victimDir, { recursive: true });
    fs.writeFileSync(path.join(legHome, "creds.json"), "{}");
    fs.writeFileSync(victimFile, "DO_NOT_DELETE");

    // Control: genuine directory strictly inside cli-homes is allowed.
    assert.equal(await ctx.isSafeCliHomeToDeleteC13(cliHomes, legHome), true);
    // Lexical escape is refused.
    assert.equal(await ctx.isSafeCliHomeToDeleteC13(cliHomes, victimDir), false);
    assert.equal(await ctx.isSafeCliHomeToDeleteC13(cliHomes, cliHomes), false);

    // Symlink / NTFS junction directly at cli-homes/anthropic/prof_escape -> victimDir MUST be refused!
    const linkType = process.platform === "win32" ? "junction" : "dir";
    const escapedHome = path.join(providerDir, "prof_escape");
    fs.symlinkSync(victimDir, escapedHome, linkType);
    assert.equal(
      await ctx.isSafeCliHomeToDeleteC13(cliHomes, escapedHome),
      false,
      "symlink/junction profile home pointing outside cli-homes must be refused"
    );

    // Symlink / NTFS junction on an ANCESTOR directory (cli-homes/evil-provider -> victimDir) MUST be refused!
    const escapedProvider = path.join(cliHomes, "evil-provider");
    const victimSub = path.join(victimDir, "prof_child");
    fs.mkdirSync(victimSub, { recursive: true });
    fs.writeFileSync(path.join(victimSub, "keep.txt"), "KEEP");
    fs.symlinkSync(victimDir, escapedProvider, linkType);
    assert.equal(
      await ctx.isSafeCliHomeToDeleteC13(cliHomes, path.join(escapedProvider, "prof_child")),
      false,
      "profile home under a symlinked/junctioned provider ancestor must be refused"
    );
    assert.equal(fs.readFileSync(victimFile, "utf8"), "DO_NOT_DELETE");

    // Paths nested >32 levels deep MUST fail closed (reachedRoot guard).
    const deepParts = Array.from({ length: 34 }, (_, i) => `d${i}`);
    const deepHome = path.join(cliHomes, ...deepParts);
    fs.mkdirSync(deepHome, { recursive: true });
    assert.equal(
      await ctx.isSafeCliHomeToDeleteC13(cliHomes, deepHome),
      false,
      "path >32 levels deep must fail closed instead of skipping upper ancestor lstat checks"
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C13-C10 & C13-C3: Chrome add-on mask.ts multi-'@' & content/index.ts guard
// ---------------------------------------------------------------------------

test("C13-C10: Chrome add-on mask.ts masks multi-'@' URL credentials linearly without leaking suffix", () => {
  const src = fs.readFileSync(MASK_TS, "utf8").replace(/\r\n/g, "\n");
  const js = src
    .replace("export const DETAIL_MASK_RULES: ReadonlyArray<readonly [RegExp, string]> =", "const DETAIL_MASK_RULES =")
    .replace("export function maskText(text: string): string {", "function maskText(text) {");
  const ctx = evalInContext(js);

  assert.equal(
    ctx.maskText("https://alice:myP@ssWord99@api.example.com/v1"),
    "https://alice:***@api.example.com/v1"
  );
  assert.equal(
    ctx.maskText("https://alice:simple@api.example.com/v1"),
    "https://alice:***@api.example.com/v1"
  );
  const t0 = Date.now();
  const big = ctx.maskText("https://alice:" + "p@".repeat(15000) + "api.example.com/v1");
  const elapsedMs = Date.now() - t0;
  assert.equal(big, "https://alice:***@api.example.com/v1");
  assert.ok(elapsedMs < 2000, `Expected linear runtime, took ${elapsedMs}ms`);
});

test("C13-C3: Chrome add-on content/index.ts enforces sensitive-field refusal before typeText unless approved", () => {
  const src = fs.readFileSync(INDEX_TS, "utf8").replace(/\r\n/g, "\n");
  const fnStart = src.indexOf("function refuseUnapprovedSensitiveField(");
  assert.notEqual(fnStart, -1, "refuseUnapprovedSensitiveField must exist in content/index.ts");
  const fnEnd = src.indexOf("\n}\n", fnStart);
  assert.notEqual(fnEnd, -1);
  const fnJs = src
    .slice(fnStart, fnEnd + 3)
    .replace("params: Record<string, unknown>): void", "params)")
    .replace(/ as Record<string, unknown> \| undefined/g, "")
    .replace(/ as string \| undefined/g, "");

  class BridgeError extends Error {
    constructor(code, fmt) {
      super(code);
      this.code = code;
      this.fmt = fmt;
    }
  }
  const ctx = evalInContext(fnJs, {
    BridgeError,
    requireSameOrigin: () => {},
    resolveTarget: (t) => ({ node: { sensitive: !!(t && t.isPw) } }),
    isSensitiveField: (node) => Boolean(node && node.sensitive),
  });

  // Unapproved sensitive field throws EXTENSION_ERROR (never PERMISSION_DENIED) with approval detail.
  assert.throws(
    () => ctx.refuseUnapprovedSensitiveField({ target: { isPw: true } }),
    (err) =>
      err &&
      err.code === "EXTENSION_ERROR" &&
      err.fmt &&
      typeof err.fmt.detail === "string" &&
      err.fmt.detail.includes("without approval")
  );
  // Benign field passes.
  assert.doesNotThrow(() => ctx.refuseUnapprovedSensitiveField({ target: { isPw: false } }));
  // Explicitly approved sensitive field passes.
  assert.doesNotThrow(() =>
    ctx.refuseUnapprovedSensitiveField({ target: { isPw: true }, sensitive_approved: true })
  );
});
