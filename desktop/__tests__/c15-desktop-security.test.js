"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..", "..");
const MAIN_JS = path.join(ROOT, "desktop", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");
const BG_RECORDER_TS = path.join(ROOT, "extensions", "chrome", "src", "background", "recorder.ts");
const SP_RECORDING_TS = path.join(ROOT, "extensions", "chrome", "src", "sidepanel", "recording.ts");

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
    setTimeout,
    clearTimeout,
    ...extraGlobals,
  });
  vm.runInContext(code, ctx);
  return ctx;
}

// ---------------------------------------------------------------------------
// C15-C4: desktop/main.js protects filesearch_cache.db*, phone/*,
// phone_secure_address.json, and loopback/this-PC Windows admin-share paths
// ---------------------------------------------------------------------------

test("C15-C4: isProtectedStatePath, quickReadFile, and validateOpenFolderPath block cache/phone roots and loopback admin shares", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c15-c4-"));
  const stateHome = path.join(root, ".ironjarvis");
  const phoneDir = path.join(stateHome, "phone");
  const secretsDir = path.join(stateHome, "secrets");
  const browserDir = path.join(stateHome, "browser");
  const userDir = path.join(root, "user-docs");

  try {
    fs.mkdirSync(phoneDir, { recursive: true });
    fs.mkdirSync(secretsDir, { recursive: true });
    fs.mkdirSync(browserDir, { recursive: true });
    fs.mkdirSync(userDir, { recursive: true });

    const cacheDb = path.join(stateHome, "filesearch_cache.db");
    const cacheWal = path.join(stateHome, "filesearch_cache.db-wal");
    const cacheShm = path.join(stateHome, "filesearch_cache.db-shm");
    const phonesJson = path.join(phoneDir, "phones.json");
    const phoneAddr = path.join(stateHome, "phone_secure_address.json");
    const tokenFile = path.join(stateHome, "token.txt");
    const tokenTmp = path.join(stateHome, "token.txt.tmp");
    const phoneAddrTmp = path.join(stateHome, "phone_secure_address.json.tmp");
    const vaultFile = path.join(secretsDir, "vault.enc");
    const cookiesFile = path.join(browserDir, "Cookies");
    const normalFile = path.join(userDir, "notes.txt");

    for (const f of [cacheDb, cacheWal, cacheShm, phonesJson, phoneAddr, phoneAddrTmp, tokenFile, tokenTmp, vaultFile, cookiesFile]) {
      fs.writeFileSync(f, "DUMMY_PROTECTED_DATA");
    }
    fs.writeFileSync(normalFile, "ordinary user doc");

    const fullCode = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      liftFunction(MAIN_SRC, "async function quickReadFile("),
    ].join("\n");

    const liveCtx = evalInContext(fullCode, { codeHostHome: () => stateHome });
    for (const blockedFile of [cacheDb, cacheWal, cacheShm, phonesJson, phoneAddr, phoneAddrTmp, tokenFile, tokenTmp, vaultFile]) {
      assert.equal(
        liveCtx.isProtectedStatePath(blockedFile, stateHome),
        true,
        `isProtectedStatePath must block ${blockedFile}`
      );
      const qr = await liveCtx.quickReadFile(blockedFile);
      assert.ok(qr.error, `quickReadFile must refuse ${blockedFile}`);
      assert.equal(qr.data, undefined);
    }
    assert.equal(liveCtx.isProtectedStatePath(normalFile, stateHome), false);
    const okQr = await liveCtx.quickReadFile(normalFile);
    assert.equal(okQr.error, undefined);
    assert.equal(okQr.data.toString("utf8"), "ordinary user doc");

    // validateOpenFolderPath must block <stateHome>/phone (primary and fallback).
    const phoneFolderRes = liveCtx.validateOpenFolderPath(phoneDir, stateHome);
    assert.equal(phoneFolderRes.ok, false);
    const userFolderRes = liveCtx.validateOpenFolderPath(userDir, stateHome);
    assert.equal(userFolderRes.ok, true);

    const fallbackFolderCtx = evalInContext(
      liftFunction(MAIN_SRC, "function validateOpenFolderPath("),
      {}
    );
    assert.equal(fallbackFolderCtx.validateOpenFolderPath(phoneDir, stateHome).ok, false);

    // Standalone quickReadFile fallback (without isProtectedStatePath in scope).
    const fallbackReadCtx = evalInContext(
      [liftConst(MAIN_SRC, "QUICK_ATTACH_MAX_BYTES"), liftFunction(MAIN_SRC, "async function quickReadFile(")].join(
        "\n"
      ),
      { codeHostHome: () => stateHome }
    );
    for (const blockedFile of [cacheDb, cacheWal, phonesJson, phoneAddr, phoneAddrTmp, tokenFile, tokenTmp]) {
      const qr = await fallbackReadCtx.quickReadFile(blockedFile);
      assert.ok(qr.error, `fallback quickReadFile must refuse ${blockedFile}`);
      assert.equal(qr.data, undefined);
    }

    // Cross-platform Linux simulation: stripping `\\?\` from a POSIX path must keep `/` separators.
    const posixHome = "/tmp/ij-c15-posix/.ironjarvis";
    const posixCtx = evalInContext(fullCode, {
      codeHostHome: () => posixHome,
      process: { ...process, platform: "win32" },
      path: path.posix,
    });
    assert.equal(
      posixCtx.isProtectedStatePath(`\\\\?\\${posixHome}/secrets/future.key`, posixHome),
      true
    );
    assert.equal(
      posixCtx.isProtectedStatePath(`${posixHome}/token.txt.tmp`, posixHome),
      true
    );
    assert.equal(
      posixCtx.isProtectedStatePath(`${posixHome}/phone_secure_address.json.bak`, posixHome),
      true
    );

    // Cross-platform Windows simulation (runs on both Linux CI and Windows):
    // loopback & this-PC admin-share spellings + 8.3 short-path canonicalization.
    const winHome = "C:\\Users\\owner\\.ironjarvis";
    const winCtx = evalInContext(fullCode, {
      codeHostHome: () => winHome,
      process: { ...process, platform: "win32", env: { ...process.env, COMPUTERNAME: "WORKBOX" } },
      path: path.win32,
      os: { ...os, hostname: () => "workbox" },
    });
    for (const uncBypass of [
      "\\\\127.0.0.1\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "\\\\localhost\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "\\\\sub.localhost\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "\\\\localhost.\\C$\\Users\\owner\\.ironjarvis\\browser\\Cookies",
      "\\\\127.1\\C$\\Users\\owner\\.ironjarvis\\browser\\Cookies",
      "\\\\0177.0.0.1\\C$\\Users\\owner\\.ironjarvis\\phone\\phones.json",
      "\\\\2130706433\\C$\\Users\\owner\\.ironjarvis\\hosted\\codehost.json",
      "\\\\--1.ipv6-literal.net\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "\\\\0--1.ipv6-literal.net\\C$\\Users\\owner\\.ironjarvis\\browser\\Cookies",
      "\\\\?\\UNC\\127.0.0.1\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "\\??\\UNC\\localhost\\C$\\Users\\owner\\.ironjarvis\\phone\\phones.json",
      "\\\\workbox\\C$\\Users\\owner\\.ironjarvis\\secrets\\vault.enc",
      "C:\\Users\\owner\\.ironjarvis\\filesearch_cache.db",
      "C:\\Users\\owner\\.ironjarvis\\filesearch_cache.db-wal",
      "C:\\Users\\owner\\.ironjarvis\\phone\\phones.json",
      "C:\\Users\\owner\\.ironjarvis\\phone_secure_address.json",
    ]) {
      assert.equal(
        winCtx.isProtectedStatePath(uncBypass, winHome),
        true,
        `Expected Windows isProtectedStatePath(${uncBypass}) === true`
      );
    }
    // Control: unrelated file on same drive or remote computer admin share outside protected roots.
    assert.equal(winCtx.isProtectedStatePath("C:\\Users\\owner\\Documents\\report.txt", winHome), false);
    assert.equal(
      winCtx.isProtectedStatePath("\\\\127.0.0.1\\C$\\Users\\owner\\Documents\\report.txt", winHome),
      false
    );

    // Windows 8.3 short-path canonicalization (`RUNNER~1`) via realpathSync.native on both sides.
    const shortHome = "C:\\Users\\RUNNER~1\\.ironjarvis";
    const longHome = "C:\\Users\\runneradmin\\.ironjarvis";
    const expand83 = (v) =>
      String(v)
        .replace(/RUNNER~1/gi, "runneradmin")
        .replace(/PHONE~1/gi, "phone")
        .replace(/FILESE~1\.DB/gi, "filesearch_cache.db");
    const fakeRealSync = (v) => String(v);
    fakeRealSync.native = (v) => expand83(v);
    const ctx83 = evalInContext(fullCode, {
      codeHostHome: () => shortHome,
      process: { ...process, platform: "win32", env: { ...process.env, COMPUTERNAME: "WORKBOX" } },
      path: path.win32,
      fs: { ...fs, realpathSync: fakeRealSync },
    });
    assert.equal(
      ctx83.isProtectedStatePath("\\\\127.0.0.1\\C$\\Users\\RUNNER~1\\.ironjarvis\\PHONE~1\\phones.json", longHome),
      true
    );
    assert.equal(
      ctx83.isProtectedStatePath("C:\\Users\\RUNNER~1\\.ironjarvis\\FILESE~1.DB", longHome),
      true
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// C15-C6: Chrome background/recorder.ts preserves target.autocomplete and
// sidepanel/recording.ts refuses fixed values on sensitive <select> controls
// ---------------------------------------------------------------------------

test("C15-C6: background/recorder.ts keeps autocomplete and sidepanel/recording.ts blocks fixed values on sensitive select", () => {
  const bgSrc = fs.readFileSync(BG_RECORDER_TS, "utf8").replace(/\r\n/g, "\n");
  const cleanStepJs = liftFunction(bgSrc, "export function cleanStep(")
    .replace("export function cleanStep(raw: unknown, now: number): KeptStep | null", "function cleanStep(raw, now)")
    .replace("const r = raw as Record<string, unknown>;", "const r = raw;")
    .replace("const out: KeptStep = { kind, at: now };", "const out = { kind, at: now };")
    .replace("const tt = t as Record<string, unknown>;", "const tt = t;")
    .replace(
      "const s = (k: string, n: number): string => String(tt[k] ?? \"\").slice(0, n);",
      "const s = (k, n) => String(tt[k] ?? \"\").slice(0, n);"
    )
    .replace("const target: KeptStepTarget = {", "const target = {");

  const bgCtx = evalInContext(
    `const STEP_KINDS = new Set(["click", "type", "select", "key", "file"]);\n${cleanStepJs}`
  );

  const rawSelectStep = {
    kind: "select",
    sensitive: true,
    target: {
      role: "combobox",
      name: "Month",
      text: "",
      tag: "select",
      input_type: "select-one",
      css: "#cc-exp-month",
      unique_name: true,
      autocomplete: "cc-exp-month",
    },
  };
  const cleaned = bgCtx.cleanStep(rawSelectStep, 1234);
  assert.ok(cleaned);
  assert.equal(cleaned.sensitive, true);
  assert.equal(cleaned.target.autocomplete, "cc-exp-month");

  // Long autocomplete is safely truncated to 80 chars and blank autocomplete is omitted.
  const longAc = bgCtx.cleanStep(
    { kind: "type", target: { role: "textbox", name: "Code", autocomplete: "a".repeat(120) } },
    1235
  );
  assert.equal(longAc.target.autocomplete.length, 80);
  const noAc = bgCtx.cleanStep({ kind: "click", target: { role: "button", name: "Next" } }, 1236);
  assert.equal(noAc.target.autocomplete, undefined);

  // Sidepanel: takesValue, stepWords, reviewRows, saveSteps.
  const spSrc = fs.readFileSync(SP_RECORDING_TS, "utf8").replace(/\r\n/g, "\n");
  const clipJs = liftFunction(spSrc, "function clip(").replace(
    "function clip(value: unknown, n: number): string",
    "function clip(value, n)"
  );
  const elWordsJs = liftFunction(spSrc, "export function elementWords(").replace(
    "export function elementWords(target: Record<string, unknown> | undefined): string",
    "function elementWords(target)"
  );
  const shortUrlJs = liftFunction(spSrc, "export function shortUrl(").replace(
    "export function shortUrl(url: unknown): string",
    "function shortUrl(url)"
  );
  const stepWordsJs = liftFunction(spSrc, "export function stepWords(").replace(
    "export function stepWords(step: RecordedStepIn): string",
    "function stepWords(step)"
  );
  const takesValueJs = liftFunction(spSrc, "export function takesValue(").replace(
    "export function takesValue(step: RecordedStepIn): boolean",
    "function takesValue(step)"
  );
  const placeholderJs = liftFunction(spSrc, "export function placeholderFor(").replace(
    "export function placeholderFor(target: Record<string, unknown> | undefined, used: Set<string>): string",
    "function placeholderFor(target, used)"
  );
  const reviewRowsJs = liftFunction(spSrc, "export function reviewRows(")
    .replace("export function reviewRows(steps: RecordedStepIn[]): ReviewRow[]", "function reviewRows(steps)")
    .replace("const used = new Set<string>();", "const used = new Set();");
  const saveStepsJs = liftFunction(spSrc, "export function saveSteps(")
    .replace("export function saveSteps(rows: ReviewRow[]): Record<string, unknown>[]", "function saveSteps(rows)")
    .replace("const out: Record<string, unknown> = { kind: s.kind };", "const out = { kind: s.kind };");

  const spCtx = evalInContext(
    [clipJs, elWordsJs, shortUrlJs, stepWordsJs, takesValueJs, placeholderJs, reviewRowsJs, saveStepsJs].join("\n")
  );

  assert.equal(spCtx.takesValue(cleaned), false, "sensitive select must not accept placeholder or fixed value");
  assert.ok(
    spCtx.stepWords(cleaned).includes("You choose in") && spCtx.stepWords(cleaned).includes("yourself"),
    `Expected sensitive phrasing, got: ${spCtx.stepWords(cleaned)}`
  );
  const rows = spCtx.reviewRows([cleaned]);
  assert.equal(rows[0].placeholder, "");
  rows[0].fixed = "12"; // simulate attempted tampering
  const saved = spCtx.saveSteps(rows);
  assert.equal(saved[0].sensitive, true);
  assert.equal(saved[0].fixed, undefined);
  assert.equal(saved[0].placeholder, undefined);
  assert.equal(saved[0].target.autocomplete, "cc-exp-month");

  // Control: non-sensitive select still takes values and emits fixed/placeholder.
  const benignSelect = bgCtx.cleanStep(
    { kind: "select", target: { role: "combobox", name: "Terms", tag: "select" } },
    2000
  );
  assert.equal(spCtx.takesValue(benignSelect), true);
  assert.equal(spCtx.stepWords(benignSelect), "Choose in combobox 'Terms'");
  const benignRows = spCtx.reviewRows([benignSelect]);
  benignRows[0].fixed = "Net 30";
  const benignSaved = spCtx.saveSteps(benignRows);
  assert.equal(benignSaved[0].placeholder, "terms");
  assert.equal(benignSaved[0].fixed, "Net 30");
});
