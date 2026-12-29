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

test("C16-C15: pickFolder strips UNC/SMB, device paths, NUL/control chars, relative paths, symlinks, and protected state dirs", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ij-c16-c15-"));
  const userDataDir = path.join(root, "Iron Jarvis");
  const stateHome = path.join(userDataDir, ".ironjarvis");
  const secretsDir = path.join(stateHome, "secrets");
  const safeDir = path.join(root, "workspace-project");
  const safeFile = path.join(safeDir, "readme.txt");
  const linkToState = path.join(root, "link-to-state");
  const linkToUserData = path.join(root, "link-to-userdata");
  const linkToSafe = path.join(root, "link-to-safe");

  try {
    fs.mkdirSync(secretsDir, { recursive: true });
    fs.mkdirSync(safeDir, { recursive: true });
    fs.writeFileSync(safeFile, "hello", "utf8");

    const linkType = process.platform === "win32" ? "junction" : "dir";
    let linkCreated = false;
    try {
      fs.symlinkSync(stateHome, linkToState, linkType);
      fs.symlinkSync(userDataDir, linkToUserData, linkType);
      fs.symlinkSync(safeDir, linkToSafe, linkType);
      linkCreated = true;
    } catch {
      linkCreated = false;
    }

    const calls = [];
    const dialogStub = {
      showOpenDialog: async (...args) => {
        calls.push(args);
        return { canceled: false, filePaths: [safeDir] };
      },
    };
    const appStub = {
      getPath: (name) => (name === "userData" ? userDataDir : root),
    };

    const code = [
      liftConst(MAIN_SRC, "PROTECTED_STATE_DIRS"),
      liftFunction(MAIN_SRC, "function isProtectedStatePath("),
      liftFunction(MAIN_SRC, "async function pickFolder(owner, raw)"),
    ].join("\n");

    const ctx = evalInContext(code, {
      dialog: dialogStub,
      app: appStub,
      codeHostHome: () => stateHome,
    });

    const owner = { isDestroyed: () => false };

    const blockedPaths = [
      "\\\\attacker.invalid\\share\\loot",
      "\\\\?\\UNC\\attacker.invalid\\share",
      "//attacker.invalid/share/loot",
      "\\??\\C:\\Windows\\System32",
      "\\\\.\\PhysicalDrive0",
      "C:\\Users\\demo\\AppData\\Roaming\\Iron Jarvis",
      "C:\\Users\\demo\\AppData\\Roaming\\Iron Jarvis\\secrets",
      "C:\\Users\\demo\\safe\\..\\AppData\\Roaming\\Iron Jarvis",
      "C:\\Users\\demo\\.ironjarvis",
      "C:\\Users\\demo\\.iron-proxy",
      "C:\\safe\\dir\0hidden",
      "C:\\safe\\dir\ninjected",
      "relative/folder/path",
      "../escape",
      "C:drive-relative",
      stateHome,
      secretsDir,
      userDataDir,
      safeFile,
      path.join(safeFile, "nonexistent"),
      path.join(stateHome, "nonexistent"),
      path.join(userDataDir, "nonexistent"),
    ];
    if (linkCreated) {
      blockedPaths.push(linkToState);
      blockedPaths.push(linkToState + path.sep);
      blockedPaths.push(path.join(linkToState, "secrets"));
      blockedPaths.push(path.join(linkToState, "nonexistent"));
      blockedPaths.push(path.join(linkToState, "secrets", "nonexistent"));
      blockedPaths.push(linkToUserData);
      blockedPaths.push(path.join(linkToUserData, "nonexistent"));
      blockedPaths.push(linkToSafe);
      blockedPaths.push(path.join(linkToSafe, "nonexistent"));
    }

    for (const badPath of blockedPaths) {
      calls.length = 0;
      const res = await ctx.pickFolder(owner, { defaultPath: badPath });
      assert.deepEqual({ ...res }, { path: safeDir }, `pickFolder should still open safely for ${JSON.stringify(badPath)}`);
      assert.equal(calls.length, 1);
      const [_win, opts] = calls[0];
      assert.equal(
        "defaultPath" in opts,
        false,
        `pickFolder MUST NOT forward unsafe defaultPath ${JSON.stringify(badPath)}, got ${JSON.stringify(opts)}`
      );
      assert.deepEqual([...opts.properties], ["openDirectory"]);
    }

    // Benign existing folder passes through cleanly.
    calls.length = 0;
    const okRes = await ctx.pickFolder(owner, { defaultPath: safeDir });
    assert.deepEqual({ ...okRes }, { path: safeDir });
    assert.equal(calls[0][1].defaultPath, safeDir);

    // Benign non-existent child under a clean real directory passes through.
    calls.length = 0;
    const futureSafeChild = path.join(safeDir, "new-subfolder");
    await ctx.pickFolder(owner, { defaultPath: futureSafeChild });
    assert.equal(calls[0][1].defaultPath, futureSafeChild);

    // Benign non-protected Windows path (matches test_desktop_pick_folder_v1412.py contract).
    calls.length = 0;
    await ctx.pickFolder(owner, { defaultPath: "C:\\Users\\demo\\Projects\\Iron-Jarvis" });
    assert.equal(calls[0][1].defaultPath, "C:\\Users\\demo\\Projects\\Iron-Jarvis");
  } finally {
    for (const lnk of [linkToState, linkToUserData, linkToSafe]) {
      try {
        if (fs.existsSync(lnk) || fs.lstatSync(lnk)) {
          fs.rmSync(lnk, { recursive: true, force: true });
        }
      } catch {
        /* ignore */
      }
    }
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("C16-C15: standalone lifted pickFolder preserves signature, return shape, and Linux POSIX sep guard", async () => {
  // Guard that the C15 Linux POSIX separator fix in desktop/main.js remains intact.
  assert.ok(
    MAIN_SRC.includes('const sep = rest.includes("\\\\") ? "\\\\" : "/";'),
    "Linux POSIX separator guard must be preserved in desktop/main.js"
  );

  // Lift pickFolder standalone (same minimal scope as tests/test_desktop_pick_folder_v1412.py).
  const calls = [];
  const ctx = evalInContext(liftFunction(MAIN_SRC, "async function pickFolder(owner, raw)"), {
    dialog: {
      showOpenDialog: async (...args) => {
        calls.push(args);
        return { canceled: true, filePaths: [] };
      },
    },
  });

  const cancelled = await ctx.pickFolder(null, { defaultPath: "\\\\attacker.invalid\\share" });
  assert.deepEqual({ ...cancelled }, { cancelled: true });
  assert.equal("defaultPath" in calls[0][0], false);

  calls.length = 0;
  await ctx.pickFolder(null, { defaultPath: "C:\\Users\\demo\\AppData\\Roaming\\Iron Jarvis" });
  assert.equal("defaultPath" in calls[0][0], false);

  calls.length = 0;
  await ctx.pickFolder(null, { defaultPath: "C:\\Users\\VR" });
  assert.equal(calls[0][0].defaultPath, "C:\\Users\\VR");
});
