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

exports.default = async function afterPack(context) {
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
  if (context.electronPlatformName === "win32" || context.electronPlatformName === "linux") {
    const archName = typeof context.arch === "number" ? holdHookArch(context.arch) : String(context.arch || "");
    const hookFile = holdHookFile(context.appOutDir, context.electronPlatformName, archName);
    if (!fs.existsSync(hookFile) || fs.statSync(hookFile).size === 0) {
      throw new Error(`[afterPack] Hold to talk's keyboard hook is missing or packed inside the archive: ${hookFile} — desktop/package.json lists uiohook-napi in dependencies and asarUnpack`);
    }
    console.log(`[afterPack] Hold to talk's hook unpacked -> ${hookFile}`);
  }

  const src = path.join(__dirname, "..", "dashboard", ".next", "standalone", "node_modules");
  const dst = path.join(context.appOutDir, "resources", "dashboard", "node_modules");
  if (!fs.existsSync(src)) {
    console.warn(`[afterPack] standalone node_modules missing (${src}) — did the dashboard build run?`);
    return;
  }
  fs.cpSync(src, dst, { recursive: true, dereference: true, force: true });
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
  const manifest = integrity.buildManifest(resourcesDir, ["daemon", "bridge", "dashboard", "vosk-model", "meaning-model", "browser-addon", "iron-proxy"], version);
  const count = Object.keys(manifest.files).length;
  if (count < MANIFEST_FLOOR) {
    throw new Error(`[afterPack] install manifest has only ${count} files — the bundle is hollow`);
  }
  fs.writeFileSync(integrity.manifestPath(resourcesDir), JSON.stringify(manifest));
  console.log(`[afterPack] install manifest: ${count} files recorded (v${version})`);
};
