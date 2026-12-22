// electron-builder afterPack hook.
//
// The Next.js standalone bundle's `node_modules` (which contains `next` and its
// runtime deps) is silently DROPPED by electron-builder's default extraResources
// copy — so the packaged `resources/dashboard/server.js` dies at launch with
// "Cannot find module 'next'". A `filter` doesn't override it. This hook runs after
// the app dir is packed but BEFORE the installer is built, and copies the traced
// node_modules into the packaged dashboard (dereferencing any symlinks) so the
// standalone server is self-contained.
const fs = require("fs");
const path = require("path");

const integrity = require("./integrity");

// A real bundle has thousands of files (frozen daemon alone is >1000). A count
// under this floor means extraResources silently dropped something big — fail
// the BUILD, not the user's boot.
const MANIFEST_FLOOR = 1000;

// Next leaps 37-c: electron-builder's processor names, by its Arch number.
const HOLD_HOOK_ARCHES = ["ia32", "x64", "armv7l", "arm64", "universal"];
function holdHookArch(n) {
  return HOLD_HOOK_ARCHES[n] || String(n);
}
// Where the packed app keeps Hold to talk's native file for this system and
// processor (the doctor's `hold_hook_file` reads the same place).
function holdHookFile(appOutDir, platform, arch) {
  return path.join(appOutDir, "resources", "app.asar.unpacked", "node_modules", "uiohook-napi", "prebuilds", `${platform}-${arch}`, "uiohook-napi.node");
}
exports.holdHookArch = holdHookArch;
exports.holdHookFile = holdHookFile;

// The libuiohook source that ships beside the native file (its licence,
// LGPL-3.0-or-later, is met by shipping the source unchanged; the notice in
// resources/licenses says where it is).
function holdHookSourceDir(appOutDir) {
  return path.join(appOutDir, "resources", "app.asar.unpacked", "node_modules", "uiohook-napi", "libuiohook", "src");
}
// The notices that ship in resources/licenses (desktop/licenses, through
// package.json extraResources): libuiohook's and uiohook-napi's terms and the
// full licence texts they name.
const HOLD_HOOK_NOTICES = ["THIRD-PARTY-NOTICES.txt", "LGPL-3.0.txt", "GPL-3.0.txt", "LGPL-2.1.txt"];

// The packed app's own program, as electron-builder named it.
function packedExecutable(context) {
  const p = context.packager || {};
  const info = p.appInfo || {};
  if (context.electronPlatformName === "win32") return path.join(context.appOutDir, `${info.productFilename}.exe`);
  return path.join(context.appOutDir, p.executableName || info.productFilename || "");
}

// Does Hold to talk's hook LOAD from the packed app, not only sit in it? The
// packed program runs as Node (ELECTRON_RUN_AS_NODE) and requires uiohook-napi
// from resources/app.asar, as main.js does: the archive sends the native file
// to app.asar.unpacked. Required only, never started (nothing on the build
// machine's keyboard is hooked). Bounded: 60 seconds. The module's path goes
// in as an argument, so the script holds no double quote to escape.
const HOLD_HOOK_LOADS = "hold-to-talk-hook-loads";
const HOLD_HOOK_PROBE =
  "const m=require(process.argv[1]);const h=m&&m.uIOhook;" +
  "if(!h||typeof h.start!=='function'||typeof h.stop!=='function'||typeof h.on!=='function')" +
  "{console.error('uiohook-napi loaded with no hook in it');process.exit(3)}" +
  `console.log('${HOLD_HOOK_LOADS}')`;
// A system library the hook's native file needs, missing on THIS machine:
// the dynamic linker names it bare ("libXt.so.6: cannot open shared object
// file"), never by a path (a path is a packed file that is missing, which IS
// the build's fault). The packed program itself failing to start ("error while
// loading shared libraries") is never this.
const HOLD_HOOK_MISSING_LIB = /(?:^|[\s:])(lib[\w+.-]*\.so(?:\.\d+)*): cannot open shared object file/m;
// What the hook's X11 toolkit says when there is no screen to open (H-27):
// libXt's own error, which then ends the process with exit 1 ("Couldn't
// find per display information": GitHub's Linux builder, run 49018793271),
// or X's "Can't open display". Only words about the screen: a missing or
// broken native file, or a missing module, ends before the library loads
// and never says them. A module that loads the library and then breaks
// does (as the library closes), so checkHoldHookLoads also wants nothing
// else wrong.
const HOLD_HOOK_NO_SCREEN = /Couldn't find per display information|[Cc]an(?:no|')t open display/;
function checkHoldHookLoads(exe, resourcesDir, spawn = require("child_process").spawnSync, env = process.env) {
  const mod = path.join(resourcesDir, "app.asar", "node_modules", "uiohook-napi");
  const r = spawn(exe, ["-e", HOLD_HOOK_PROBE, mod], {
    env: { ...env, ELECTRON_RUN_AS_NODE: "1" },
    encoding: "utf8",
    timeout: 60000,
    windowsHide: true,
  }) || {};
  const out = String(r.stdout || "");
  if (r.status === 0 && out.includes(HOLD_HOOK_LOADS)) return { ok: true, detail: out.trim(), missingLib: "" };
  // The error's own line (Electron prints its internal source line first).
  const err = String(r.stderr || "").trim();
  const said = (err.split(/\r?\n/).find((l) => /\b\w*Error\b:/.test(l)) || err.slice(-600)).trim();
  const detail = r.error ? String(r.error.message || r.error) : `exit ${r.status}${r.signal ? ` (${r.signal})` : ""}: ${said}`;
  const started = !r.error && !/error while loading shared libraries/.test(err);
  const lib = started ? (err.match(HOLD_HOOK_MISSING_LIB) || [])[1] || "" : "";
  // The toolkit's no-screen words, from a program that started and was
  // ended by them (exit 1, its error handler's own code), and nothing else
  // wrong: either the probe said the hook loaded first (the words then came
  // as the library closed), or they are all it said. A broken module also
  // loads the native library, whose closing then says the same words and
  // turns its exit into 1, so its own error line keeps it a failure.
  const errLines = err.split(/\r?\n/).filter((l) => l.trim());
  const onlyNoScreen = errLines.length > 0 && errLines.every((l) => HOLD_HOOK_NO_SCREEN.test(l));
  const noScreen = started && r.status === 1 && HOLD_HOOK_NO_SCREEN.test(err) && (out.includes(HOLD_HOOK_LOADS) || onlyNoScreen);
  return { ok: false, detail, missingLib: lib, noScreen };
}

// Hold to talk's part of the packed app (next leaps 37-c): the native file
// outside the archive, its licence's source and notices beside it, and, on
// the system and processor it was built for, that it LOADS. Throws to fail
// the build. `deps`: { spawn, platform, arch } (this machine's, by default).
// On Linux a system library the build machine lacks (named, see
// HOLD_HOOK_MISSING_LIB) is said and the build goes on: the file is there
// and is the right kind, the .deb recommends the library (libxt6:
// package.json build.deb), and a PC without it is told Hold to talk could
// not start while the talk key works by pressing it twice. On Linux a build
// machine with NO SCREEN (no X display: GitHub's Linux builder, unless the
// build runs under xvfb-run, as .github/workflows/linux-release.yml does)
// cannot prove the load either: the hook's X11 toolkit has no display to
// open and ends the check (HOLD_HOOK_NO_SCREEN, exit 1). That is said in
// plain words ("not proven here") and the build goes on, but only when this
// machine has no DISPLAY: with a screen there, those words fail the build.
// A desktop with no X display never loads the hook (desktop/main.js
// keyHookUnsupported). Anything else that keeps it from loading still fails
// the build, on every system. `deps.env`: the environment the check judges
// and the probe runs with (this process's, by default).
function checkHoldToTalkPacked(context, deps = {}) {
  const platform = context.electronPlatformName;
  if (platform !== "win32" && platform !== "linux") return { checked: false };
  const archName = typeof context.arch === "number" ? holdHookArch(context.arch) : String(context.arch || "");
  const hookFile = holdHookFile(context.appOutDir, platform, archName);
  if (!fs.existsSync(hookFile) || fs.statSync(hookFile).size === 0) {
    throw new Error(`[afterPack] Hold to talk's keyboard hook is missing or packed inside the archive: ${hookFile} — desktop/package.json lists uiohook-napi in dependencies and asarUnpack`);
  }
  console.log(`[afterPack] Hold to talk's hook unpacked -> ${hookFile}`);
  // Its licence's terms ship with it: the source beside it, the notices
  // and the licence texts in resources/licenses.
  const hookSrc = holdHookSourceDir(context.appOutDir);
  if (!fs.existsSync(hookSrc) || fs.readdirSync(hookSrc).length === 0) {
    throw new Error(`[afterPack] libuiohook's source did not ship beside Hold to talk's hook: ${hookSrc} — the notice in desktop/licenses says it is there`);
  }
  const licensesDir = path.join(context.appOutDir, "resources", "licenses");
  for (const name of HOLD_HOOK_NOTICES) {
    const f = path.join(licensesDir, name);
    if (!fs.existsSync(f) || fs.statSync(f).size === 0) {
      throw new Error(`[afterPack] the notice ${f} is missing or empty — desktop/package.json extraResources copies desktop/licenses to resources/licenses`);
    }
  }
  console.log(`[afterPack] libuiohook's source and notices shipped -> ${hookSrc}, ${licensesDir}`);
  // And it LOADS from the packed app (only on the system and processor it
  // was built for: a program built for another cannot run here).
  const herePlatform = deps.platform || process.platform;
  const hereArch = deps.arch || process.arch;
  if (platform !== herePlatform || archName !== hereArch) {
    console.log(`[afterPack] Hold to talk's hook load not tried: built for ${platform}-${archName} on ${herePlatform}-${hereArch}`);
    return { checked: true, loads: "not-tried" };
  }
  const exe = packedExecutable(context);
  const env = deps.env || process.env;
  const loaded = checkHoldHookLoads(exe, path.join(context.appOutDir, "resources"), deps.spawn, env);
  if (loaded.ok) {
    console.log(`[afterPack] Hold to talk's hook loads from the packed app -> ${exe}`);
    return { checked: true, loads: "yes" };
  }
  if (platform === "linux" && loaded.missingLib) {
    console.warn(`[afterPack] Hold to talk's hook is in the packed app, but this build machine has no ${loaded.missingLib}, which it needs, so its load is not proven here. The .deb recommends libxt6; a PC without the library is told Hold to talk could not start, and the talk key works by pressing it twice.`);
    return { checked: true, loads: "not-proven", missingLib: loaded.missingLib };
  }
  if (platform === "linux" && loaded.noScreen && !String(env.DISPLAY || "").trim()) {
    console.warn(`[afterPack] Hold to talk's hook is in the packed app, but this build machine has no screen (no X display), so its load is not proven here (it said: ${loaded.detail}). Package under a virtual screen (xvfb-run, as .github/workflows/linux-release.yml does) to prove it. A PC with no X display never loads the hook: Settings says Hold to talk does not work on that desktop, and the talk key works by pressing it twice.`);
    return { checked: true, loads: "not-proven", noScreen: true };
  }
  throw new Error(`[afterPack] Hold to talk's keyboard hook does not load from the packed app (${exe}): ${loaded.detail}`);
}
exports.holdHookSourceDir = holdHookSourceDir;
exports.HOLD_HOOK_NOTICES = HOLD_HOOK_NOTICES;
exports.packedExecutable = packedExecutable;
exports.checkHoldHookLoads = checkHoldHookLoads;
exports.checkHoldToTalkPacked = checkHoldToTalkPacked;

exports.default = async function afterPack(context, deps = {}) {
  // Local-module drift check: every `require("./x")` in the desktop sources
  // must be listed in build.files, or the packaged main process dies at its
  // require line before any window exists (v1.126.0 shipped without
  // integrity.js exactly this way). Fail the BUILD, not the user's launch.
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "package.json"), "utf8"));
  const bundled = new Set(pkg.build.files);
  for (const entry of ["main.js", "preload.js", "spotlight-preload.js"]) {
    const srcText = fs.readFileSync(path.join(__dirname, entry), "utf8");
    for (const m of srcText.matchAll(/require\(["']\.\/([\w-]+)["']\)/g)) {
      const dep = `${m[1]}.js`;
      if (!bundled.has(dep)) {
        throw new Error(`[afterPack] ${entry} requires ./${m[1]} but build.files omits ${dep} — the packaged app would crash at boot`);
      }
    }
  }

  // The connected apps' bridge (v1.538.0, fourth review group 29). extraResources
  // copies packaging/dist/bridge -> resources/bridge; the daemon copies it into
  // the user's home at start, and Claude desktop, Claude Code and Codex start
  // THAT copy, so an update or Quit no longer cuts them off. A build without it
  // would leave every connected app on the install folder. Checked BEFORE the
  // dashboard step below, which returns early on a machine with no dashboard
  // build: a missing bridge always fails the BUILD.
  const bridgeDir = path.join(context.appOutDir, "resources", "bridge");
  const bridgeExe = path.join(bridgeDir, context.electronPlatformName === "win32" ? "ironjarvis-bridge.exe" : "ironjarvis-bridge");
  if (!fs.existsSync(bridgeExe) || fs.statSync(bridgeExe).size === 0) {
    throw new Error(`[afterPack] the connected apps' bridge is missing or empty: ${bridgeExe} — packaging/ironjarvis.spec builds it into packaging/dist/bridge`);
  }
  const bridgeIdFile = path.join(bridgeDir, "bridge-id.txt");
  const bridgeId = fs.existsSync(bridgeIdFile) ? fs.readFileSync(bridgeIdFile, "utf8").trim() : "";
  if (!/^[0-9a-f]{64}$/.test(bridgeId)) {
    throw new Error(`[afterPack] ${bridgeIdFile} is missing or does not hold one content id — packaging/ironjarvis.spec writes it beside the bridge`);
  }
  console.log(`[afterPack] bridge staged -> ${bridgeExe} (id ${bridgeId})`);

  // Next leaps 37-c: Hold to talk's keyboard hook (uiohook-napi) loads a
  // native file, which must sit OUTSIDE the archive (package.json asarUnpack)
  // for this system and processor; without it Hold to talk could not start on
  // any PC. The prebuilt file ships as is (npmRebuild false: it uses the
  // system's stable add-on interface, so no rebuild for Electron is needed).
  // Checked here so a build without it FAILS, not a user's press. macOS keeps
  // its resources inside the .app and is not built: skipped there.
  checkHoldToTalkPacked(context, deps);

  const src = path.join(__dirname, "..", "dashboard", ".next", "standalone", "node_modules");
  const dst = path.join(context.appOutDir, "resources", "dashboard", "node_modules");
  if (!fs.existsSync(src)) {
    console.warn(`[afterPack] standalone node_modules missing (${src}) — did the dashboard build run?`);
    return;
  }
  const SKIP_STANDALONE_PKGS = new Set(["typescript", "sharp", "@img"]);
  fs.cpSync(src, dst, {
    recursive: true,
    dereference: true,
    force: true,
    filter: (sourcePath) => {
      const rel = path.relative(src, sourcePath).replace(/\\/g, "/");
      if (!rel) return true;
      const top = rel.split("/")[0];
      return !SKIP_STANDALONE_PKGS.has(top);
    },
  });
  const ok = fs.existsSync(path.join(dst, "next"));
  console.log(`[afterPack] staged dashboard node_modules -> ${dst} (next present: ${ok})`);
  if (!ok) throw new Error("[afterPack] node_modules/next did not land — dashboard would not boot");

  const resourcesDir = path.join(context.appOutDir, "resources");

  // The browser add-on (v1.239.0). extraResources copies extensions/chrome ->
  // resources/browser-addon, and that folder is what the Browser page tells the
  // user to point Chrome's "Load unpacked" at — so it must be COMPLETE, not
  // merely present.
  //
  // The failure this catches: extensions/chrome/dist is gitignored and produced
  // by extensions/chrome/scripts/build.mjs. If that build did not run (a fresh
  // clone, a `-SkipDashboard`-style shortcut, a CI step quietly reordered),
  // electron-builder still copies manifest.json — the filter matches it — and
  // ships an add-on folder with no service worker in it. Chrome's answer is
  // "Service worker registration failed. Status code: 15", which names no file,
  // on the user's machine, after an install. Fail the BUILD instead.
  const addonDir = path.join(resourcesDir, "browser-addon");
  for (const rel of ["manifest.json", path.join("dist", "background.js")]) {
    const abs = path.join(addonDir, rel);
    if (!fs.existsSync(abs) || fs.statSync(abs).size === 0) {
      throw new Error(`[afterPack] browser add-on incomplete: ${abs} is missing or empty — run extensions/chrome/scripts/build.mjs before packaging (build-installer.ps1 stage 3c)`);
    }
  }
  console.log(`[afterPack] browser add-on staged -> ${addonDir}`);

  // Iron-Proxy (v1.301.0): one bundled ES module the daemon starts with
  // Electron's own Node when the user turns it on in Connections. It is
  // committed (desktop/vendor/iron-proxy, see scripts/vendor_iron_proxy.py), so
  // a missing or empty file here means the copy itself failed — fail the BUILD.
  const ironProxy = path.join(resourcesDir, "iron-proxy", "iron-proxy.mjs");
  if (!fs.existsSync(ironProxy) || fs.statSync(ironProxy).size === 0) {
    throw new Error(`[afterPack] Iron-Proxy bundle missing or empty: ${ironProxy} — run scripts/vendor_iron_proxy.py`);
  }
  console.log(`[afterPack] Iron-Proxy bundle staged -> ${ironProxy}`);

  // Inventory everything we just shipped so the packaged app can verify at boot
  // that the NSIS extraction actually completed (see integrity.js for the
  // v1.124.0 truncated-update incident this guards against).
  //
  // A BUNDLED DIRECTORY MISSING FROM THIS LIST IS NOT INVENTORIED AT ALL, and
  // therefore cannot fail the boot-time check — which is precisely the
  // half-installed-bundle failure integrity.js was written for. Adding a
  // `to:` target to build.extraResources means adding it here in the same
  // change; tests/test_browser_packaging_v1239.py pins the two lists together.
  const version = context.packager.appInfo.version;
  const manifest = integrity.buildManifest(resourcesDir, ["daemon", "bridge", "dashboard", "vosk-model", "meaning-model", "browser-addon", "iron-proxy", "licenses"], version);
  const count = Object.keys(manifest.files).length;
  if (count < MANIFEST_FLOOR) {
    throw new Error(`[afterPack] install manifest has only ${count} files — the bundle is hollow`);
  }
  fs.writeFileSync(integrity.manifestPath(resourcesDir), JSON.stringify(manifest));
  console.log(`[afterPack] install manifest: ${count} files recorded (v${version})`);
};
