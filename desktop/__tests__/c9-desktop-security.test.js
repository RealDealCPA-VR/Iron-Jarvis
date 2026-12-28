"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const MAIN_JS = path.resolve(__dirname, "..", "main.js");
const MAIN_SRC = fs.readFileSync(MAIN_JS, "utf8").replace(/\r\n/g, "\n");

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

function makeTempStateTree() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c9-desktop-"));
  const stateHome = path.join(root, ".ironjarvis");
  const userDir = path.join(root, "user-docs");
  for (const sub of ["secrets", "browser", "jarvis-browser", "undo", "backups"]) {
    fs.mkdirSync(path.join(stateHome, sub), { recursive: true });
  }
  fs.mkdirSync(path.join(stateHome, "jarvis-browser", "profile"), { recursive: true });
  fs.mkdirSync(userDir, { recursive: true });

  fs.writeFileSync(path.join(stateHome, "secrets", ".secrets.key"), "local-test-key-bytes");
  fs.writeFileSync(path.join(stateHome, "secrets", "notes.txt"), "secret-dir-file");
  fs.writeFileSync(path.join(stateHome, "browser", ".vault.key"), "local-vault-key-bytes");
  fs.writeFileSync(path.join(stateHome, "jarvis-browser", "profile", "Cookies"), "cookie-bytes");
  fs.writeFileSync(path.join(stateHome, "undo", "preimage.txt"), "undo-bytes");
  fs.writeFileSync(path.join(stateHome, "backups", "snap.db"), "backup-bytes");
  fs.writeFileSync(path.join(stateHome, "ironjarvis.db"), "db-bytes");
  fs.writeFileSync(path.join(stateHome, "ironjarvis.db-wal"), "wal-bytes");
  fs.writeFileSync(path.join(stateHome, "iron_jarvis.db"), "db-alt-bytes");
  fs.writeFileSync(path.join(root, "token.txt"), "install-token-placeholder");
  fs.writeFileSync(path.join(userDir, "report.txt"), "hello world");
  return { root, stateHome, userDir };
}

test("C9-C8: isProtectedStatePath and validateOpenFolderPath block all protected roots", () => {
  const { root, stateHome, userDir } = makeTempStateTree();
  try {
    const code = [
      liftConst("PROTECTED_STATE_DIRS"),
      liftFunction("function isProtectedStatePath("),
      liftFunction("function validateOpenFolderPath("),
    ].join("\n");
    const ctx = evalInContext(code);

    // Every protected root and nested subdir must be refused by validateOpenFolderPath.
    for (const dir of [
      path.join(stateHome, "secrets"),
      path.join(stateHome, "browser"),
      path.join(stateHome, "jarvis-browser"),
      path.join(stateHome, "jarvis-browser", "profile"),
      path.join(stateHome, "undo"),
      path.join(stateHome, "backups"),
    ]) {
      const res = ctx.validateOpenFolderPath(dir, stateHome);
      assert.equal(res.ok, false, `Expected ${dir} to be blocked`);
      assert.equal(ctx.isProtectedStatePath(dir, stateHome), true);
    }

    // Protected files by name must be flagged by isProtectedStatePath.
    for (const filePath of [
      path.join(stateHome, "secrets", ".secrets.key"),
      path.join(stateHome, "browser", ".vault.key"),
      path.join(root, "token.txt"),
      path.join(stateHome, "ironjarvis.db"),
      path.join(stateHome, "ironjarvis.db-wal"),
      path.join(stateHome, "iron_jarvis.db"),
      path.join(userDir, ".secrets.key.bak"),
      path.join(userDir, ".vault.key.tmp"),
    ]) {
      assert.equal(
        ctx.isProtectedStatePath(filePath, stateHome),
        true,
        `Expected ${filePath} to be protected`
      );
    }

    // Normal user folder is allowed.
    const okRes = ctx.validateOpenFolderPath(userDir, stateHome);
    assert.equal(okRes.ok, true, `Expected normal dir to be allowed, got: ${okRes.error}`);
    assert.equal(ctx.isProtectedStatePath(path.join(userDir, "report.txt"), stateHome), false);

    // Standalone lift compatibility (without isProtectedStatePath in scope).
    const standaloneCtx = evalInContext(liftFunction("function validateOpenFolderPath("));
    for (const sub of ["secrets", "browser", "jarvis-browser", "undo", "backups"]) {
      const r = standaloneCtx.validateOpenFolderPath(path.join(stateHome, sub), stateHome);
      assert.equal(r.ok, false, `Standalone validateOpenFolderPath must block ${sub}`);
    }
    assert.equal(standaloneCtx.validateOpenFolderPath(userDir, stateHome).ok, true);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("C9-C8: quickReadFile rejects protected files, UNC paths, symlinks, and reads normal local files", async () => {
  const { root, stateHome, userDir } = makeTempStateTree();
  try {
    const code = [
      liftConst("PROTECTED_STATE_DIRS"),
      liftConst("QUICK_ATTACH_MAX_BYTES"),
      liftFunction("function isProtectedStatePath("),
      liftFunction("async function quickReadFile("),
    ].join("\n");
    const ctx = evalInContext(code, {
      codeHostHome: () => stateHome,
    });

    // Protected files inside stateHome and by filename must be refused.
    for (const badFile of [
      path.join(stateHome, "secrets", ".secrets.key"),
      path.join(stateHome, "secrets", "notes.txt"),
      path.join(stateHome, "browser", ".vault.key"),
      path.join(stateHome, "jarvis-browser", "profile", "Cookies"),
      path.join(stateHome, "undo", "preimage.txt"),
      path.join(stateHome, "backups", "snap.db"),
      path.join(stateHome, "ironjarvis.db"),
      path.join(stateHome, "ironjarvis.db-wal"),
      path.join(stateHome, "iron_jarvis.db"),
      path.join(root, "token.txt"),
    ]) {
      const res = await ctx.quickReadFile(badFile);
      assert.ok(res.error, `Expected quickReadFile to block ${badFile}`);
      assert.equal(res.data, undefined, `Must not return data for ${badFile}`);
    }

    // UNC paths must be rejected BEFORE any filesystem stat call.
    let lstatCalls = 0;
    const uncCtx = evalInContext(code, {
      codeHostHome: () => stateHome,
      fs: {
        ...fs,
        promises: {
          ...fs.promises,
          lstat: async (...a) => {
            lstatCalls += 1;
            return fs.promises.lstat(...a);
          },
        },
      },
    });
    for (const unc of ["\\\\evil.example\\share\\secret.txt", "//evil.example/share/secret.txt"]) {
      const res = await uncCtx.quickReadFile(unc);
      assert.ok(res.error, `Expected UNC path ${unc} to be refused`);
      assert.equal(res.data, undefined);
    }
    assert.equal(lstatCalls, 0, "UNC rejection must occur before fs.promises.lstat");

    // Symlink rejection (tested via mocked lstat so it runs even on Windows without Developer Mode).
    const symCtx = evalInContext(code, {
      codeHostHome: () => stateHome,
      fs: {
        ...fs,
        promises: {
          ...fs.promises,
          lstat: async () => ({
            isSymbolicLink: () => true,
            isFile: () => false,
          }),
        },
      },
    });
    const symRes = await symCtx.quickReadFile(path.join(userDir, "link.txt"));
    assert.ok(symRes.error, "Expected symlink to be rejected");
    assert.equal(symRes.data, undefined);

    // Real normal file succeeds.
    const okRes = await ctx.quickReadFile(path.join(userDir, "report.txt"));
    assert.equal(okRes.error, undefined);
    assert.equal(okRes.filename, "report.txt");
    assert.equal(okRes.data.toString("utf8"), "hello world");

    // Standalone lift (without isProtectedStatePath or codeHostHome, matching test_leap36b_quick_chips.py).
    const standaloneCtx = evalInContext(
      [liftConst("QUICK_ATTACH_MAX_BYTES"), liftFunction("async function quickReadFile(")].join("\n")
    );
    const standaloneOk = await standaloneCtx.quickReadFile(path.join(userDir, "report.txt"));
    assert.equal(standaloneOk.filename, "report.txt");
    const standaloneBlocked = await standaloneCtx.quickReadFile(path.join(root, "token.txt"));
    assert.ok(standaloneBlocked.error, "Standalone quickReadFile must still reject token.txt");

    // Windows 8.3 short-path vs native-realpath parity (e.g. RUNNER~1 vs runneradmin on CI):
    // stateHome spelled with an 8.3 short segment while fs.promises.realpath returns the long name.
    const shortHome = path.join(root, "RUNNER~1", ".ironjarvis");
    const longHome = path.join(root, "runneradmin", ".ironjarvis");
    const expand83 = (v) => String(v).replace(/RUNNER~1/gi, "runneradmin");
    const fakeRealSync = (v) => String(v); // mimics Node fs.realpathSync NOT expanding 8.3 names
    fakeRealSync.native = (v) => expand83(v); // mimics Node fs.realpathSync.native expanding 8.3 names
    const shortPathCtx = evalInContext(code, {
      codeHostHome: () => shortHome,
      fs: {
        ...fs,
        realpathSync: fakeRealSync,
      },
    });
    assert.equal(
      shortPathCtx.isProtectedStatePath(path.join(longHome, "secrets", "notes.txt"), shortHome),
      true,
      "isProtectedStatePath must match long realpath against 8.3 short-path stateHome"
    );
    assert.equal(
      shortPathCtx.isProtectedStatePath(path.join(shortHome, "secrets", "notes.txt"), longHome),
      true,
      "isProtectedStatePath must match 8.3 short target against long stateHome"
    );
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("C9-C8: spotlight:close, titlebar:set-overlay, and update:getState enforce sender guards", async () => {
  const onHandlers = new Map();
  const handleHandlers = new Map();
  let spotlightHidden = 0;
  let overlayCalls = 0;
  let lastSpotlightScheme = "dark";
  const spotlightWebContents = { id: 101 };
  const spotlightWin = {
    isDestroyed: () => false,
    webContents: spotlightWebContents,
    hide: () => {
      spotlightHidden += 1;
    },
  };
  const mainWin = {
    isDestroyed: () => false,
    setTitleBarOverlay: () => {
      overlayCalls += 1;
    },
  };

  // Extract spotlight:close registration from installSpotlightIpc
  const spotStart = MAIN_SRC.indexOf('ipcMain.on("spotlight:close"');
  assert.notEqual(spotStart, -1);
  const spotEnd = MAIN_SRC.indexOf("});", spotStart) + 3;
  const spotSnippet = MAIN_SRC.slice(spotStart, spotEnd);

  // Extract titlebar:set-overlay and update:getState registrations
  const tbStart = MAIN_SRC.indexOf('ipcMain.handle("titlebar:set-overlay"');
  assert.notEqual(tbStart, -1);
  const tbEnd = MAIN_SRC.indexOf('ipcMain.handle("update:channels"', tbStart);
  assert.notEqual(tbEnd, -1);
  const tbAndUpdateSnippet = MAIN_SRC.slice(tbStart, tbEnd);

  const code = [
    "const DASHBOARD_PORT = 8788;",
    liftConst("DASHBOARD_ORIGINS"),
    liftFunction("function isDashboardUrl("),
    liftFunction("function isTrustedDashboardSender("),
    liftFunction("function isFromSpotlight("),
    "function hexIsLight() { return true; }",
    "function syncSpotlightTheme() {}",
    "function safeAppVersion() { return '1.814.0'; }",
    "function readUpdateChannel() { return 'fresh'; }",
    "function updateChannelHome() { return ''; }",
    "const _updateState = { status: 'idle', current: '1.814.0' };",
    "let lastSpotlightScheme = 'dark';",
    spotSnippet,
    tbAndUpdateSnippet,
    "function getScheme() { return lastSpotlightScheme; }",
  ].join("\n");

  const ctx = evalInContext(code, {
    spotlightWin,
    mainWin,
    BrowserWindow: { fromWebContents: () => mainWin },
    ipcMain: {
      on: (ch, fn) => onHandlers.set(ch, fn),
      handle: (ch, fn) => handleHandlers.set(ch, fn),
    },
  });

  // 1. spotlight:close
  const closeFn = onHandlers.get("spotlight:close");
  assert.equal(typeof closeFn, "function");
  closeFn({ sender: { id: 999 } });
  closeFn(undefined);
  assert.equal(spotlightHidden, 0, "Untrusted sender must not hide spotlightWin");
  closeFn({ sender: spotlightWebContents });
  assert.equal(spotlightHidden, 1, "Spotlight sender must be able to hide spotlightWin");

  // 2. titlebar:set-overlay
  const overlayFn = handleHandlers.get("titlebar:set-overlay");
  assert.equal(typeof overlayFn, "function");
  const evilEvent = { senderFrame: { url: "https://evil.example/" }, sender: {} };
  const okEvent = { senderFrame: { url: "http://localhost:8788/chat" }, sender: {} };
  assert.equal(overlayFn(evilEvent, { color: "#ffffff", symbolColor: "#000000" }), false);
  assert.equal(overlayCalls, 0);
  assert.equal(ctx.getScheme(), "dark", "Untrusted sender must not mutate lastSpotlightScheme");
  assert.equal(overlayFn(okEvent, { color: "#ffffff", symbolColor: "#000000" }), true);
  assert.equal(overlayCalls, 1);
  assert.equal(ctx.getScheme(), "light");

  // 3. update:getState
  const updateStateFn = handleHandlers.get("update:getState");
  assert.equal(typeof updateStateFn, "function");
  assert.equal(updateStateFn(evilEvent), null, "Untrusted sender must receive null from update:getState");
  assert.equal(updateStateFn(undefined), null);
  const trustedState = updateStateFn(okEvent);
  assert.equal(trustedState.current, "1.814.0");
  assert.equal(trustedState.channel, "fresh");
});
