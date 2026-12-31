// Iron Jarvis — Electron main process (CommonJS).
//
// What this does:
//   1. Spawns the Python daemon (dev: `uv run ironjarvis serve`; packaged: the
//      frozen ironjarvis.exe) with a per-install IRONJARVIS_TOKEN.
//   2. Spawns the Next.js dashboard (dev: `pnpm start`; packaged: standalone
//      server.js via Electron's bundled Node).
//   3. Shows a dark "Starting Iron Jarvis…" splash while polling the dashboard.
//   4. When the dashboard answers, opens the real window (size/pos restored from
//      window-state.json) on http://localhost:<DASHBOARD_PORT>.
//   5. CLOSE BEHAVIOR (user-controlled): closing the window can either hide to a
//      system tray (daemon + dashboard keep running so scheduler/cron/webhooks
//      survive) or fully quit. The choice is a persisted preference
//      (desktop-settings.json); when unset, the first close prompts the user
//      (default: quit) and can remember the answer. A checkable "Keep running in
//      background" item in the tray + app menu flips it any time.
//   6. RELIABILITY: child stdout/stderr is teed to rotating log files under
//      userData/logs (a Start-Menu launch has no console — without this, failures
//      are undiagnosable); crashed children auto-restart with backoff and notify
//      after repeated failures; Quit asks the daemon to exit gracefully (POST
//      /shutdown) before force-killing; updates re-check periodically, not just
//      at boot; optional start-at-login boots hidden to the tray (--hidden).
//
// The repo (daemon + ./dashboard) is expected one directory above this file.

const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  shell,
  dialog,
  globalShortcut,
  session,
  screen,
  nativeImage,
  Notification,
  ipcMain,
  clipboard,
  desktopCapturer,
  powerMonitor,
  powerSaveBlocker,
} = require("electron");
const { spawn, spawnSync } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");
const { fileURLToPath } = require("url");

// LINUX ONLY. An update that is installed on Quit starts the NEW app file once
// with this variable set and WAITS for it to end (electron-updater's
// AppImageUpdater.doInstall). Nothing has been created yet: leave at once, or
// the old app's Quit hangs behind a second app. Windows never sets it.
if (process.platform === "linux" && process.env.APPIMAGE_EXIT_AFTER_INSTALL === "true") {
  process.exit(0);
}
// LINUX ONLY, the single-file app: the program it runs from sits in a folder
// that exists only while the app is open, so a restart (Retry, repair, the
// screen fallback) must start the FILE the user runs. Every `app.relaunch()`
// below goes through this; other systems keep Electron's own.
if (process.platform === "linux" && process.env.APPIMAGE) {
  const relaunchOwn = app.relaunch.bind(app);
  app.relaunch = (options) =>
    relaunchOwn({ execPath: process.env.APPIMAGE, args: process.argv.slice(1), ...(options || {}) });
}

const windowState = require("./windowState");
// FAIL-OPEN require: v1.126.0 shipped with integrity.js missing from
// build.files — the packaged main process died at this line before a single
// window existed. A helper module being absent from the bundle must degrade
// (integrity checking off, loudly logged) — never brick the boot.
let integrity = null;
try {
  integrity = require("./integrity");
} catch (err) {
  desktopLog("error", "[integrity] module missing — install verification disabled:", err && err.message);
}

// --- Configuration -------------------------------------------------------

// Two run modes:
//  - DEV (not packaged): the repo (daemon + ./dashboard) sits one dir above this
//    file; we drive it via `uv run ironjarvis serve` + `pnpm start`.
//  - PACKAGED (installed .exe): a frozen daemon exe + a Next.js *standalone*
//    server are bundled under resources/; we run them via the frozen exe and
//    Electron's own bundled Node — NO Python, uv, Node, or pnpm required.
const IS_PACKAGED = app.isPackaged;
const REPO_ROOT = path.join(__dirname, "..");
const DASHBOARD_DIR = path.join(REPO_ROOT, "dashboard");
const RES_DIR = process.resourcesPath || REPO_ROOT;
// The frozen daemon is "ironjarvis.exe" on Windows and "ironjarvis" on Linux
// and macOS (PyInstaller names it for the system it is built on).
const DAEMON_EXE = path.join(RES_DIR, "daemon", process.platform === "win32" ? "ironjarvis.exe" : "ironjarvis");
const DASHBOARD_SERVER = path.join(RES_DIR, "dashboard", "server.js");
// THE BROWSER ADD-ON (v1.239.0), in BOTH layouts, in one declaration — the same
// shape DAEMON_EXE and DASHBOARD_SERVER use above, and at the same scope FOR A
// REASON. It first landed inside the `if (IS_PACKAGED)` boot branch, which made
// its dev arm unreachable: in a source run the branch never executes, so the
// daemon was never told where the add-on is and the Browser page could only fall
// back to guessing. The packaging test that claimed to pin "both layouts" passed
// anyway, because it reads the declaration rather than reaching it.
//
// Packaged: electron-builder puts it in extraResources as "browser-addon" and
// afterPack.js inventories it. Source checkout: the repo's own extensions/chrome.
// The daemon is told which, so the doctor and the Browser page can name a REAL
// folder for Chrome's Load unpacked — a user who ran the installer has no
// checkout, which is the whole point of D27.
const BROWSER_ADDON_DIR = IS_PACKAGED
  ? path.join(RES_DIR, "browser-addon")
  : path.join(REPO_ROOT, "extensions", "chrome");

// v1.301.0: the Iron-Proxy account switcher ships INSIDE the app as one
// bundled ES module (desktop/vendor/iron-proxy, produced by
// scripts/vendor_iron_proxy.py from the RealDealCPA-VR/Iron-Proxy repo). The
// DAEMON starts it, only when the user turns it on in Connections, with
// Electron's own Node (ELECTRON_RUN_AS_NODE) — so we tell the daemon both
// paths, and only when the bundle really exists (a build that skipped it falls
// through to the daemon's own "not bundled" status instead of a broken path).
const IRON_PROXY_BUNDLE = IS_PACKAGED
  ? path.join(RES_DIR, "iron-proxy", "iron-proxy.mjs")
  : path.join(REPO_ROOT, "desktop", "vendor", "iron-proxy", "iron-proxy.mjs");

/** v1.376.0 review (IJ harness part 2, Phase 5): the packaged daemon ships
 *  no node.exe for Playwright's driver (88 MiB): the agent's browser runs
 *  that driver on THIS Electron, as Node (ELECTRON_RUN_AS_NODE, set by the
 *  daemon for the driver alone — harness/page_browser NODE_ENV). A source
 *  run keeps Playwright's own node.exe, which is there. */
function playwrightNodeEnv() {
  return { IRONJARVIS_PLAYWRIGHT_NODE: process.execPath };
}

/** The daemon's env for running the bundled Iron-Proxy, or {} when absent. */
function ironProxyEnv() {
  if (!fs.existsSync(IRON_PROXY_BUNDLE)) return {};
  return {
    IRONJARVIS_IRON_PROXY_NODE: process.execPath,
    IRONJARVIS_IRON_PROXY_BUNDLE: IRON_PROXY_BUNDLE,
  };
}

// --- Let other computers on my network reach this Iron Jarvis (v1.358.0, G61)
// The daemon listens on 127.0.0.1 and its Host guard (daemon/auth._host_ok)
// admits loopback names only, so another computer running Iron Jarvis could
// never reach this one's task door or remote inbound door from the app — the
// card told the user to run `ironjarvis serve --host` and set an environment
// variable, which nobody can do from the desktop app. The setting
// `lan_access` (Settings › Connections, "Let other computers on my network
// reach this Iron Jarvis") is OFF by default, asks every time from chat, and
// is saved by the daemon's ONE settings writer into <home>/config.toml. This
// shell reads it at EVERY daemon spawn (so "Restart Iron Jarvis" applies a
// change) and only when it is on AND this PC has a private network address
// does it start the daemon listening on every interface (the window keeps
// talking to 127.0.0.1: the dashboard's address is baked at build time, so a
// bind to the network address alone would cut the window off) with
// IRONJARVIS_HOST_ALLOWLIST naming this PC's own private addresses. Every
// request still needs the install token, and each door checks its own token.
// Off, unreadable, or no private address = exactly the spawn it always was.

//: The settings key (settings/schema.py, the Config field), pinned equal.
const LAN_ACCESS_KEY = "lan_access";

//: True only for a top-level `lan_access = true` in config.toml. tomli_w
//: (core/config.atomic_write_toml) writes every plain value BEFORE the first
//: [table], so the scan stops at a table header. Anything else (no file, an
//: unreadable file, false, a typo) is OFF: nothing opens by accident.
function lanAccessOn(tomlText) {
  const text = String(tomlText || "").replace(/^\uFEFF/, "");
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("[")) break;
    const m = /^(?:lan_access|"lan_access"|'lan_access')\s*=\s*(true|false)\s*(?:#.*)?$/.exec(line);
    if (m) return m[1] === "true";
  }
  return false;
}

//: This PC's PRIVATE network addresses (the shape of os.networkInterfaces()):
//: RFC1918 IPv4 (10/8, 172.16/12, 192.168/16), Tailscale IPv4 CGNAT (100.64/10),
//: and Tailscale IPv6 ULA (fd7a:115c:a1e0::/48). Loopback, link-local and public
//: addresses never qualify: the setting says "my network", not the internet.
function lanAddresses(ifaces) {
  const v4 = [];
  const v6 = [];
  let isIPv6Fn = null;
  try {
    isIPv6Fn = require("net").isIPv6;
  } catch {
    isIPv6Fn = null;
  }
  for (const list of Object.values(ifaces || {})) {
    for (const a of Array.isArray(list) ? list : []) {
      if (!a || a.internal) continue;
      if (a.family === "IPv4" || a.family === 4) {
        const ip = String(a.address || "");
        const p = ip.split(".").map((n) => (/^\d{1,3}$/.test(n) ? Number(n) : -1));
        if (p.length !== 4 || p.some((n) => n < 0 || n > 255)) continue;
        const priv =
          p[0] === 10 ||
          (p[0] === 172 && p[1] >= 16 && p[1] <= 31) ||
          (p[0] === 192 && p[1] === 168) ||
          (p[0] === 100 && p[1] >= 64 && p[1] <= 127);
        if (priv && !v4.includes(ip)) v4.push(ip);
      } else if (a.family === "IPv6" || a.family === 6) {
        // C2-48: include Tailscale IPv6 ULA (fd7a:115c:a1e0::/48), stripping zone.
        const ip = String(a.address || "").split("%")[0].trim().replace(/^\[|\]$/g, "").toLowerCase();
        if (!/^fd7a:115c:a1e0:/i.test(ip)) continue;
        const validV6 =
          typeof isIPv6Fn === "function"
            ? isIPv6Fn(ip)
            : /^fd7a:115c:a1e0(?::[0-9a-f]{0,4}){1,5}$/i.test(ip);
        if (validV6 && !v6.includes(ip)) v6.push(ip);
      }
    }
  }
  return v4.concat(v6);
}

//: Where the daemon listens and what it is told, from the setting and this
//: PC's addresses. A host allowlist the user already set is KEPT (ours is
//: added to it, never replaces it). Pure: the node pins drive it directly.
//: IRONJARVIS_LAN_ACCESS=1 tells the daemon the network is open on purpose,
//: so its token-free reads (/health, the API docs) want the install token
//: from another computer too (daemon/auth.LAN_ACCESS_ENV) and the dynamic
//: private/Tailscale allowlist stays active even if Wi-Fi/Tailscale connects
//: after boot (C2-48; HostOriginGuardMiddleware fails closed until then).
function daemonNetwork(on, addresses, ambientAllow) {
  const ips = (Array.isArray(addresses) ? addresses : []).filter((a) => typeof a === "string" && a);
  if (!on) return { host: "127.0.0.1", env: {}, lan: [] };
  const allow = [];
  const ambient = String(ambientAllow || "").split(",").map((s) => s.trim()).filter(Boolean);
  for (const name of ambient.concat(ips)) if (!allow.includes(name)) allow.push(name);
  const env = { IRONJARVIS_LAN_ACCESS: "1" };
  if (allow.length > 0) env.IRONJARVIS_HOST_ALLOWLIST = allow.join(",");
  return {
    host: "0.0.0.0",
    env,
    lan: ips,
  };
}

//: The daemon's spawn arguments — the ONE place `--host` is decided.
function daemonServeArgs(net, port, root) {
  return ["serve", "--host", (net && net.host) || "127.0.0.1", "--port", String(port), "--root", root];
}

//: Read the setting from the daemon's home at spawn time. `ifaces` is for the
//: node pins; the app passes nothing and reads this PC's own interfaces.
function readDaemonNetwork(homeDir, ifaces) {
  let text = "";
  try {
    text = fs.readFileSync(path.join(homeDir, "config.toml"), "utf8");
  } catch {
    /* no config yet: off */
  }
  const on = lanAccessOn(text);
  let ips = [];
  if (on) {
    try {
      ips = lanAddresses(ifaces || require("os").networkInterfaces());
    } catch {
      ips = [];
    }
  }
  const net = daemonNetwork(on, ips, process.env.IRONJARVIS_HOST_ALLOWLIST);
  if (on) {
    desktopLog(
      "warn",
      ips.length
        ? `[network] ${LAN_ACCESS_KEY} is on — other computers on this network can reach ${ips.join(", ")} (token required)`
        : `[network] ${LAN_ACCESS_KEY} is on with no private network address yet — listening on 0.0.0.0 with dynamic allowlist enabled (token required)`
    );
  }
  return net;
}

// The dashboard's API base (NEXT_PUBLIC_IJ_API) is baked at build time to
// 127.0.0.1:8787, so the bundled daemon MUST listen on 8787.
const DAEMON_PORT = parseInt(process.env.IJ_DAEMON_PORT || "8787", 10);
// 8788 (next to the daemon's 8787), NOT 3000: every Next/CRA dev server on the
// machine defaults to 3000, and a foreign app squatting there would break Iron
// Jarvis. The daemon's Host/Origin guard + CORS trust any loopback origin, so
// the port choice needs no daemon-side allowlist change.
const DASHBOARD_PORT = parseInt(process.env.IJ_DASHBOARD_PORT || "8788", 10);

const DASHBOARD_URL = `http://localhost:${DASHBOARD_PORT}`;
const DASHBOARD_PROBE_URL = `http://127.0.0.1:${DASHBOARD_PORT}/`;

//: The two origins the main window is ever allowed to be on. An ORIGIN, not a
//: prefix (v1.175.0): `will-navigate` used to allow anything starting with
//: DASHBOARD_URL, which has no trailing slash — so
//: `http://localhost:8788@evil.com/` satisfied it. That is userinfo; the real
//: host is evil.com. The main window carries the preload that exposes
//: `window.ironjarvis` (the per-install daemon TOKEN, clipboard, the update
//: bridge) and a preload survives navigation, so a single click on a link in
//: model-authored or fetched content could have handed all of it to a remote
//: page. URL parsing decides this now, because string prefixes cannot.
const DASHBOARD_ORIGINS = new Set([
  `http://localhost:${DASHBOARD_PORT}`,
  `http://127.0.0.1:${DASHBOARD_PORT}`,
]);

/** True only when `url` genuinely resolves to the local dashboard origin. */
function isDashboardUrl(url) {
  try {
    return DASHBOARD_ORIGINS.has(new URL(String(url)).origin);
  } catch {
    return false; // unparseable → not ours → goes to the system browser
  }
}

/**
 * v1.433.0 (D6): the only kinds of address a link in a window may hand to the
 * operating system — a web page or a new e-mail. `shell.openExternal` opens
 * ANY scheme with whatever program the system registered for it (`file:` runs
 * a file, `ms-settings:`, `search-ms:`, a custom app's own scheme…), and the
 * window's links come from model-written replies and fetched pages. Anything
 * else is refused quietly (logged by scheme only, never the address).
 */
const EXTERNAL_SCHEMES = new Set(["http:", "https:", "mailto:"]);

function isSafeExternalUrl(url) {
  try {
    return EXTERNAL_SCHEMES.has(new URL(String(url)).protocol);
  } catch {
    return false; // unparseable → never handed to the system
  }
}

/** Open `url` in the system browser / mail program when it is safe to; true
 *  when it was handed over. Never throws (openExternal's rejection is caught). */
function openExternalIfSafe(url) {
  if (!isSafeExternalUrl(url)) {
    let scheme = "unreadable";
    try {
      scheme = new URL(String(url)).protocol || scheme;
    } catch {
      /* keep "unreadable" */
    }
    try {
      desktopLog("warn", `[links] did not open a ${scheme} link: only web and mail addresses open outside the app`);
    } catch {
      /* logging never blocks a click */
    }
    return false;
  }
  try {
    const p = shell.openExternal(String(url));
    if (p && typeof p.catch === "function") p.catch(() => {});
  } catch {
    /* no system handler */
  }
  return true;
}

/**
 * True when an IPC message came from a frame still ON the dashboard origin
 * (v1.175.0). The privileged handlers below — reading the user's clipboard,
 * installing an update — used to answer whoever asked, because a handler that
 * ignores its `event` cannot tell one sender from another. A preload survives
 * navigation and is shared by every frame in the window, so this is what stops
 * an off-origin page (or an embedded frame) from reaching them. Checks the
 * SENDER FRAME rather than the window: an iframe is a different frame with the
 * same `webContents`.
 */
function isTrustedDashboardSender(event) {
  try {
    const frame = event && event.senderFrame;
    const url = frame ? String(frame.url || "") : "";
    return url ? isDashboardUrl(url) : false;
  } catch {
    return false; // frame already gone → not trusted
  }
}

/**
 * C8-C3: Deliver the per-install bearer token to preload.js via sender-checked
 * synchronous IPC instead of renderer OS process command-line arguments
 * (which are world-readable in `/proc/<pid>/cmdline` on Linux and captured by
 * `Win32_Process.CommandLine` on Windows). Only a dashboard-origin MAIN frame
 * receives the token; subframes and non-dashboard origins get "".
 */
function getTokenForSender(event, token) {
  try {
    const frame = event && event.senderFrame;
    const sender = event && event.sender;
    if (!frame || !sender || !sender.mainFrame) return "";
    const isMain =
      frame === sender.mainFrame ||
      (frame.routingId !== undefined &&
        sender.mainFrame.routingId !== undefined &&
        frame.routingId === sender.mainFrame.routingId &&
        frame.processId === sender.mainFrame.processId);
    if (!isMain) return "";
    if (frame.parent != null) return "";
    const url = String(frame.url || "");
    if (!url || !isDashboardUrl(url)) return "";
    return token || "";
  } catch {
    return "";
  }
}

/**
 * v1.412.0: Windows' own folder picker (the user: "a popup modal that is the
 * generic windows file selector … navigate all the drives available to me and
 * select the specific drive and folder"). Parented to the window that ASKED
 * (`owner`, the sender's window — a pop-out's picker sits over the pop-out),
 * modal there. Answers `{path}` or `{cancelled: true}`; never throws. Only a
 * folder can be chosen; the dashboard sends the path on to the daemon, whose
 * own folder checks decide whether it can be used. `raw.defaultPath` (a
 * string) is where the picker opens.
 */
async function pickFolder(owner, raw) {
  const opts = { title: "Choose a folder to work in", properties: ["openDirectory"] };
  const start = raw && typeof raw === "object" && typeof raw.defaultPath === "string" ? raw.defaultPath.trim() : "";
  if (start && start.length <= 4096) {
    // C16-C15: reject UNC/SMB/device paths, NUL/control chars, relative paths,
    // symlinks/reparse points, and protected Iron Jarvis state dirs before
    // forwarding defaultPath to dialog.showOpenDialog(). Invalid values simply
    // omit opts.defaultPath so the picker opens safely without error.
    let safeStart = "";
    const hasCtrl = /[\x00-\x1f\x7f]/.test(start);
    const slashNorm = start.replace(/\\/g, "/");
    const isUncOrDevice =
      start.startsWith("\\\\") ||
      slashNorm.startsWith("//") ||
      slashNorm.startsWith("/??/") ||
      slashNorm.startsWith("/./");
    const isWinAbs = /^[A-Za-z]:[\\/]/.test(start);
    const isPosixAbs = process.platform !== "win32" && start.startsWith("/") && !start.startsWith("//");
    if (!hasCtrl && !isUncOrDevice && (isWinAbs || isPosixAbs)) {
      const lexicalSegs = (rawPath) => {
        const s = String(rawPath || "").replace(/\\/g, "/");
        const parts = s.split("/");
        const out = [];
        const drive = /^[A-Za-z]:$/.test(parts[0] || "") ? parts[0].toLowerCase() : "";
        const startIdx = drive ? 1 : 0;
        for (let i = startIdx; i < parts.length; i += 1) {
          const seg = parts[i];
          if (!seg || seg === ".") continue;
          if (seg === "..") {
            if (out.length > 0) out.pop();
            continue;
          }
          const cleaned = seg.split(":")[0].replace(/[. ]+$/, "").toLowerCase();
          if (cleaned) out.push(cleaned);
        }
        return { drive, segs: out };
      };
      const isProtectedSpelling = (rawPath) => {
        const { segs } = lexicalSegs(rawPath);
        if (segs.includes(".ironjarvis") || segs.includes(".iron-proxy")) return true;
        const joined = "/" + segs.join("/") + "/";
        return (
          joined.includes("/appdata/roaming/iron jarvis/") ||
          joined.includes("/appdata/local/iron jarvis/") ||
          joined.includes("/library/application support/iron jarvis/") ||
          joined.includes("/.config/iron jarvis/")
        );
      };
      const cmpPath = (v) => {
        const { drive, segs } = lexicalSegs(v);
        return (drive ? drive + "/" : "/") + segs.join("/");
      };
      const matchesProtectedRoot = (candidate, root) => {
        if (!candidate || !root) return false;
        const c = cmpPath(candidate);
        const r = cmpPath(root);
        return c === r || c.startsWith(r + "/");
      };
      const pathMod = typeof path !== "undefined" && path ? path : require("path");
      const fsMod = typeof fs !== "undefined" && fs ? fs : require("fs");
      const stateHome = typeof codeHostHome === "function" ? codeHostHome() : "";
      const roots = [];
      const addRoot = (r) => {
        if (!r) return;
        if (!roots.includes(r)) roots.push(r);
        try {
          const rr =
            typeof fsMod.realpathSync.native === "function"
              ? fsMod.realpathSync.native(r)
              : fsMod.realpathSync(r);
          if (rr && !roots.includes(rr)) roots.push(rr);
        } catch {
          /* ignore */
        }
      };
      if (stateHome) {
        addRoot(stateHome);
        const parentDir = pathMod.dirname(stateHome);
        if (pathMod.basename(parentDir).toLowerCase() === "iron jarvis") {
          addRoot(parentDir);
        }
      }
      try {
        if (typeof app !== "undefined" && app && typeof app.getPath === "function") {
          const ud = app.getPath("userData");
          if (ud) addRoot(ud);
        }
      } catch {
        /* ignore */
      }
      const isProtectedPath = (candidate) =>
        isProtectedSpelling(candidate) ||
        (typeof isProtectedStatePath === "function" && isProtectedStatePath(candidate, stateHome)) ||
        roots.some((r) => matchesProtectedRoot(candidate, r));
      const isNativeAbsPath = (p) =>
        process.platform === "win32"
          ? /^[A-Za-z]:[\\/]/.test(p)
          : p.startsWith("/") && !p.startsWith("//");
      const stripTrailingSlashes = (p) => {
        if (/^[A-Za-z]:[\\/]+$/.test(p)) return p.slice(0, 3);
        if (/^\/+$/.test(p)) return "/";
        return p.replace(/[\\/]+$/, "");
      };
      let blocked = isProtectedPath(start);
      if (!blocked && isNativeAbsPath(start)) {
        // Strip trailing slashes so lstatSync inspects a symlink/junction itself
        // instead of following it. When the leaf does not exist yet (ENOENT /
        // ENOTDIR), walk upward to the nearest existing ancestor (up to 64 levels)
        // so `linkToProtected/nonexistent` and 8.3 short-path + nonexistent child
        // cannot bypass symlink or protected-state checks.
        let cur = stripTrailingSlashes(start);
        let existing = "";
        let existingStat = null;
        for (let depth = 0; depth < 64; depth += 1) {
          try {
            existingStat = fsMod.lstatSync(cur);
            existing = cur;
            break;
          } catch (err) {
            if (!err || (err.code !== "ENOENT" && err.code !== "ENOTDIR")) {
              blocked = true;
              break;
            }
            const parent = stripTrailingSlashes(pathMod.dirname(cur));
            if (!parent || parent === cur || !isNativeAbsPath(parent)) {
              break;
            }
            cur = parent;
          }
        }
        if (!blocked && existing && existingStat) {
          if (existingStat.isSymbolicLink() || !existingStat.isDirectory()) {
            blocked = true;
          } else {
            try {
              const real =
                typeof fsMod.realpathSync.native === "function"
                  ? fsMod.realpathSync.native(existing)
                  : fsMod.realpathSync(existing);
              if (isProtectedPath(real)) {
                blocked = true;
              }
            } catch {
              blocked = true;
            }
          }
          // Check every existing ancestor up to root for symlinks/junctions
          // (exempting OS-standard POSIX symlinks /var, /tmp, /etc).
          if (!blocked) {
            let anc = stripTrailingSlashes(pathMod.dirname(existing));
            for (let depth = 0; depth < 64; depth += 1) {
              if (!anc || !isNativeAbsPath(anc)) break;
              try {
                const ancStat = fsMod.lstatSync(anc);
                const isPosixOsLink =
                  process.platform !== "win32" &&
                  (anc === "/var" || anc === "/tmp" || anc === "/etc");
                if (ancStat.isSymbolicLink() && !isPosixOsLink) {
                  blocked = true;
                  break;
                }
              } catch {
                blocked = true;
                break;
              }
              const nextAnc = stripTrailingSlashes(pathMod.dirname(anc));
              if (!nextAnc || nextAnc === anc) break;
              anc = nextAnc;
            }
          }
        }
      }
      if (!blocked) safeStart = start;
    }
    if (safeStart) opts.defaultPath = safeStart;
  }
  try {
    const live = owner && typeof owner.isDestroyed === "function" && !owner.isDestroyed() ? owner : null;
    const res = live ? await dialog.showOpenDialog(live, opts) : await dialog.showOpenDialog(opts);
    const first = res && !res.canceled && Array.isArray(res.filePaths) ? res.filePaths[0] : "";
    if (!first || typeof first !== "string") return { cancelled: true };
    return { path: first };
  } catch {
    return { cancelled: true };
  }
}
// Packaged cold boots are slow the first time (AV scans the PyInstaller-frozen
// daemon exe) — give them 90s; dev keeps the tight 30s feedback loop.
const STARTUP_TIMEOUT_MS = IS_PACKAGED ? 90000 : 30000;
// How often the boot gates re-probe the daemon and the dashboard (v1.250.0,
// S-01). Was 500 ms, which on a boot that becomes ready at t+6.1s costs up to
// half a second of pure waiting — the splash stays up while both children are
// already answering. 150 ms is still far cheaper than what it waits for (each
// probe is one local HTTP GET with its own 2.5 s timeout) and shortens the
// average blind spot to ~75 ms.
const GATE_POLL_MS = 150;

const HOTKEY = "CommandOrControl+Shift+J"; // show/focus the main window (preferred)
const SPOTLIGHT_HOTKEY = "CommandOrControl+Shift+Space"; // quick-task overlay
// v1.229.0 (audit D2): the window hotkey is a LADDER. Ctrl+Shift+J was held by
// another app on the user's own machine (Win32 error 1409), registration
// failed once at boot, and every surface — tray, Help, README, the Overview
// tips card — kept advertising it as fact. Each ladder is tried in order; what
// actually registered (or null) lives in `hotkeyState`, which the tray label,
// the app menu, the tray hint and the dashboard (`shell:getState`) all read.
const HOTKEY_LADDER = [HOTKEY, "CommandOrControl+Alt+J"];
const SPOTLIGHT_LADDER = [SPOTLIGHT_HOTKEY];
const HOTKEY_RETRY_MS = 30 * 60 * 1000; // a taken key is retried while null
// 37-b: `talk` is the talk key when one is held (the third ladder, ONE rung:
// the key the user picked; see "The talk key" below). It is never registered
// by itself: `talkChoice` is the setting as last read (null = never answered).
const hotkeyState = { window: null, spotlight: null, talk: null, talkChoice: null, talkWanted: null, talkTaken: false };

// --hidden: boot straight to the tray with no window (start-at-login mode).
const START_HIDDEN = process.argv.includes("--hidden");

// --- State ---------------------------------------------------------------

let daemonProc = null;
let dashboardProc = null;
let loadingWin = null;
let mainWin = null;
let spotlightWin = null;
let lastSpotlightScheme = "dark";

function hexIsLight(hex) {
  const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(String(hex || ""));
  if (!m) return false;
  const lum = 0.299 * parseInt(m[1], 16) + 0.587 * parseInt(m[2], 16) + 0.114 * parseInt(m[3], 16);
  return lum > 140;
}

function syncSpotlightTheme() {
  if (!spotlightWin || spotlightWin.isDestroyed()) return;
  try {
    spotlightWin.webContents.send("spotlight:theme", lastSpotlightScheme);
  } catch {
    /* ignore while loading/closing */
  }
}
let tray = null;
let shuttingDown = false;
// isQuitting distinguishes "user wants to fully exit" (tear everything down)
// from a normal window close (just hide to the tray, keep the daemon alive).
let isQuitting = false;
let authToken = null; // per-install bearer token (also passed to the daemon)
let userDataDir = null; // app.getPath('userData') — set once app is ready
let saveBoundsTimer = null; // debounce timer for window-state writes
// What a window close does: true = keep running (hide to tray), false = fully
// quit, null = not chosen yet (prompt on close). Persisted to
// desktop-settings.json; the fresh-install default is "quit".
let keepRunningPref = null;
// Set once both children pass their health gates — lets a second launch (or the
// tray) reopen the window after a --hidden boot that never created one.
let bootComplete = false;
// v1.400.4: the boot restarts a hung daemon by itself at most ONCE per launch
// (shouldRetryHungDaemon). Retry relaunches the app, so it starts false again.
let bootDaemonRetried = false;
// A second launch DURING a --hidden boot has nothing to show: there is no main
// window, no splash, and bootComplete is still false (a packaged cold boot can
// take up to 90s while AV scans the frozen daemon). Record the intent here so
// startup() opens the window as soon as the health gate passes, instead of
// silently dropping the user's explicit launch.
let showWindowWhenReady = false;
// before-quit runs async teardown (graceful daemon stop) exactly once.
let quitProcessed = false;
// {version} once an update has finished downloading and is ready to install —
// surfaced as a clickable notification + a top-of-tray "Restart to update" item.
let pendingUpdateInfo = null;
// True between the start of an install handoff and either the app quitting or
// abortUpdateInstall() putting everything back. Guards against a second click
// (tray item, notification, Updates page) re-entering mid-teardown.
let updateInstallInFlight = false;
// Persistent restart-in-progress latch: once any self-relaunch or corrupt-install
// exit begins, asynchronous updater callbacks, timers, and IPCs must never
// rearm automatic install-on-quit or initiate a concurrent installer.
let _restartingApp = false;

function isUpdaterBlocked() {
  return Boolean(
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
      (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
      (typeof shuttingDown !== "undefined" && shuttingDown) ||
      (typeof isQuitting !== "undefined" && isQuitting)
  );
}

function disarmUpdaterStateOnly() {
  if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
  if (typeof _inFlight !== "undefined" && _inFlight) {
    const cur = _inFlight;
    _inFlight = null;
    try {
      if (cur.token && typeof cur.token.cancel === "function") cur.token.cancel();
    } catch {
      /* download already finished */
    }
  }
  if (typeof installWhenIdleTimer !== "undefined" && installWhenIdleTimer) {
    clearInterval(installWhenIdleTimer);
    installWhenIdleTimer = null;
  }
  if (typeof _updateRetryTimer !== "undefined" && _updateRetryTimer) {
    clearTimeout(_updateRetryTimer);
    _updateRetryTimer = null;
  }
  try {
    if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
      _autoUpdater.autoInstallOnAppQuit = false;
    }
  } catch {
    /* updater gone */
  }
}

function disarmUpdaterForRestart() {
  _restartingApp = true;
  isQuitting = true;
  disarmUpdaterStateOnly();
  if (typeof clearUpdatePending === "function") {
    try {
      clearUpdatePending();
    } catch {
      /* best effort */
    }
  }
}

if (app && typeof app.relaunch === "function") {
  const _baseAppRelaunch = app.relaunch.bind(app);
  app.relaunch = (options) => {
    disarmUpdaterForRestart();
    return _baseAppRelaunch(options);
  };
}

// --- Per-install auth token ---------------------------------------------
// The local daemon is RCE-by-design; a token blocks drive-by requests from any
// website (the daemon enforces IRONJARVIS_TOKEN when set). We generate one on
// first launch, persist it under userData, pass it to the daemon's env, and the
// browser sends it back (localStorage 'ij_token' -> header + ws ?token=).

function getOrCreateToken() {
  const file = path.join(userDataDir, "token.txt");
  try {
    const existing = (fs.readFileSync(file, "utf8") || "").trim();
    if (/^[a-f0-9]{32,}$/i.test(existing)) return existing;
  } catch {
    /* not created yet */
  }
  const token = crypto.randomBytes(32).toString("hex");
  try {
    fs.writeFileSync(file, token, { encoding: "utf8", mode: 0o600 });
  } catch (err) {
    // Non-fatal: a fresh token each launch is still internally consistent
    // (daemon env + browser localStorage both get THIS value this session).
    desktopLog("error", "[token] could not persist token.txt:", err && err.message);
  }
  return token;
}

// Inject the bearer token on the DASHBOARD's HTTP requests to the daemon (see
// shouldInjectAuth). This is the belt-and-suspenders for HTTP: the dashboard's
// requests are authorized even before the
// renderer's localStorage is populated (the WS guard still relies on the
// localStorage-driven ?token= query, which the preload sets pre-bundle).
//: v1.499.x review: WHO may have the token added. Pure (pinned under node,
//: tests/test_desktop_trust_fixes_v1499.py). The request must go to OUR daemon
//: (http, 127.0.0.1/localhost, the daemon's port) and carry no Authorization of
//: its own; then the browser-set Origin decides (only a dashboard origin — a
//: previewed dev page on localhost:5173 or a sandboxed "null" never gets it).
//: With no Origin (a plain GET: an <img>, an iframe's page) the referrer must
//: be the dashboard and the requesting frame, when known, must not be someone
//: else's page; with neither referrer nor a dashboard frame: no. Doubt says no.
function shouldInjectAuth(details, dashboardOrigins, daemonPort) {
  const originOf = (u) => {
    try {
      const o = new URL(String(u)).origin;
      return o && o !== "null" ? o : "";
    } catch {
      return "";
    }
  };
  let target;
  try {
    target = new URL(String((details && details.url) || ""));
  } catch {
    return false;
  }
  if (target.protocol !== "http:") return false;
  if (target.hostname !== "127.0.0.1" && target.hostname !== "localhost") return false;
  if (target.port !== String(daemonPort)) return false;
  const headers = (details && details.requestHeaders) || {};
  let origin = null;
  for (const k of Object.keys(headers)) {
    const lk = k.toLowerCase();
    if (lk === "authorization") return false; // the page's own header stands
    if (lk === "origin") origin = String(headers[k] || "");
  }
  if (origin) return dashboardOrigins.has(origin);
  const frame = String((details && details.frameUrl) || "").trim();
  const frameOrigin = /^https?:/i.test(frame) ? originOf(frame) : "";
  // C7-C12: fail closed on any known non-HTTP(S) frame URL (about:srcdoc,
  // data:, blob:, file:, javascript:, etc.). Only an uncommitted initial
  // "about:blank" frame (e.g. a dashboard iframe navigating to a daemon file
  // URL, pinned by test_desktop_trust_fixes_v1499.py) may defer to referrer.
  if (
    frame &&
    frame.toLowerCase() !== "about:blank" &&
    (!frameOrigin || !dashboardOrigins.has(frameOrigin))
  ) {
    return false;
  }
  const referrer = String((details && details.referrer) || "");
  if (referrer) return dashboardOrigins.has(originOf(referrer));
  return Boolean(frameOrigin) && dashboardOrigins.has(frameOrigin);
}

function installAuthHeaderInjection() {
  if (!authToken) return;
  // A webRequest match pattern matches ANY port on the host and must NOT contain a
  // port — Electron 42 hard-rejects `*://127.0.0.1:8787/*` ("Invalid port"), which
  // previously threw here and aborted startup BEFORE the daemon was ever spawned.
  const filter = { urls: ["*://127.0.0.1/*", "*://localhost/*"] };
  try {
    const daemonPortToken = `:${DAEMON_PORT}/`;
    const daemonPortExact = `:${DAEMON_PORT}`;
    session.defaultSession.webRequest.onBeforeSendHeaders(filter, (details, callback) => {
      const headers = details.requestHeaders || {};
      const urlStr = String((details && details.url) || "");
      // Fast-path: Next.js static assets and dashboard page fetches hit
      // DASHBOARD_PORT, never DAEMON_PORT. Skip URL parsing + frame inspection.
      if (!urlStr.includes(daemonPortToken) && !urlStr.endsWith(daemonPortExact)) {
        callback({ requestHeaders: headers });
        return;
      }
      // SCOPE: the pattern above matches ANY loopback port (Electron rejects
      // ports in match patterns), and this session also shows OTHER pages
      // (Chat › Code's Browser pane iframes any local dev page). The token goes
      // only to OUR daemon and only with a request the DASHBOARD made.
      let frameUrl = "";
      try {
        frameUrl = (details.frame && details.frame.url) || "";
      } catch {
        /* a frame that is gone has no url: unknown, decided by the rest */
      }
      const ask = { url: urlStr, requestHeaders: headers, referrer: details.referrer, frameUrl };
      if (shouldInjectAuth(ask, DASHBOARD_ORIGINS, DAEMON_PORT)) {
        headers.Authorization = `Bearer ${authToken}`;
      }
      callback({ requestHeaders: headers });
    });
  } catch (err) {
    // Non-fatal: the renderer also carries the token via localStorage / ?token=.
    // Never let this stop the app from booting the daemon + dashboard.
    desktopLog("error", "[auth] header injection unavailable:", err && err.message);
  }
}

// --- Media (microphone) permission --------------------------------------
// C3-C7: session.defaultSession also embeds third-party/local-dev iframes
// (Chat › Code BrowserPreview, PluginScreenFrame). Restrict both async
// permission requests and sync permission checks to our own dashboard origins
// (for the minimal allowlisted permissions) and our hidden `wake.html` page
// (for `media` only, main frame only). Everything else is denied fail-closed.
const ALLOWED_DASHBOARD_PERMISSIONS = new Set([
  "media",
  "mediaKeySystem",
  "clipboard-sanitized-write",
  "notifications",
]);

function isWakePageUrl(rawUrl, wakeHtmlPath) {
  try {
    const u = new URL(String(rawUrl || ""));
    if (u.protocol !== "file:") return false;
    const expected = path.resolve(wakeHtmlPath || path.join(__dirname, "wake.html"));
    const actual = path.resolve(fileURLToPath(u));
    return process.platform === "win32"
      ? actual.toLowerCase() === expected.toLowerCase()
      : actual === expected;
  } catch {
    return false;
  }
}

function isPermissionAllowed(wc, permission, requestingOrigin, details, opts = {}) {
  const perm = String(permission || "");
  const origins = opts.dashboardOrigins || DASHBOARD_ORIGINS;
  const wakeHtmlPath = opts.wakeHtmlPath || path.join(__dirname, "wake.html");
  const det = details && typeof details === "object" ? details : {};
  const reqUrl = typeof det.requestingUrl === "string" ? det.requestingUrl.trim() : "";
  const reqOrigin = typeof requestingOrigin === "string" ? requestingOrigin.trim() : "";
  const secOrigin = typeof det.securityOrigin === "string" ? det.securityOrigin.trim() : "";
  const isMainFrame = det.isMainFrame !== false;

  if (reqUrl) {
    try {
      const parsed = new URL(reqUrl);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        if (reqOrigin === "null" || secOrigin === "null") return false;
        if (!origins.has(parsed.origin)) return false;
        if (reqOrigin && /^https?:/i.test(reqOrigin)) {
          try {
            if (new URL(reqOrigin).origin !== parsed.origin) return false;
          } catch {
            return false;
          }
        }
        if (secOrigin && /^https?:/i.test(secOrigin)) {
          try {
            if (new URL(secOrigin).origin !== parsed.origin) return false;
          } catch {
            return false;
          }
        }
        return ALLOWED_DASHBOARD_PERMISSIONS.has(perm);
      }
      if (parsed.protocol === "file:") {
        return perm === "media" && isMainFrame && isWakePageUrl(reqUrl, wakeHtmlPath);
      }
    } catch {
      return false;
    }
    return false;
  }

  const hasHttpOrigin =
    (reqOrigin && /^https?:/i.test(reqOrigin)) ||
    (secOrigin && /^https?:/i.test(secOrigin));
  if (hasHttpOrigin) {
    try {
      if (reqOrigin && secOrigin) {
        const parsedReq = new URL(reqOrigin);
        const parsedSec = new URL(secOrigin);
        const reqIsHttp = parsedReq.protocol === "http:" || parsedReq.protocol === "https:";
        const secIsHttp = parsedSec.protocol === "http:" || parsedSec.protocol === "https:";
        if (!reqIsHttp || !secIsHttp || parsedReq.origin !== parsedSec.origin) {
          return false;
        }
        return origins.has(parsedReq.origin) && ALLOWED_DASHBOARD_PERMISSIONS.has(perm);
      }
      const parsed = new URL(reqOrigin || secOrigin);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
      return origins.has(parsed.origin) && ALLOWED_DASHBOARD_PERMISSIONS.has(perm);
    } catch {
      return false;
    }
  }

  const originCandidate = reqOrigin || secOrigin;

  if (reqOrigin && /^file:/i.test(reqOrigin) && reqOrigin !== "file://" && reqOrigin !== "file:///") {
    return perm === "media" && isMainFrame && isWakePageUrl(reqOrigin, wakeHtmlPath);
  }
  if (secOrigin && /^file:/i.test(secOrigin) && secOrigin !== "file://" && secOrigin !== "file:///") {
    return perm === "media" && isMainFrame && isWakePageUrl(secOrigin, wakeHtmlPath);
  }

  if (
    perm === "media" &&
    isMainFrame &&
    (!originCandidate ||
      originCandidate === "file://" ||
      originCandidate === "file:///" ||
      originCandidate === "null") &&
    wc &&
    typeof wc.getURL === "function"
  ) {
    return isWakePageUrl(wc.getURL(), wakeHtmlPath);
  }

  return false;
}

function installMediaPermissions() {
  try {
    const ses = session.defaultSession;
    ses.setPermissionRequestHandler((wc, permission, callback, details) => {
      const allowed = isPermissionAllowed(
        wc,
        permission,
        details && details.securityOrigin,
        details
      );
      callback(allowed);
    });
    ses.setPermissionCheckHandler((wc, permission, requestingOrigin, details) =>
      isPermissionAllowed(wc, permission, requestingOrigin, details)
    );
  } catch (err) {
    desktopLog("error", "[permissions] media handler unavailable:", err && err.message);
  }
}

// --- Desktop settings: close-to-tray preference -------------------------
// "Keep running in background" is user-controlled and persisted next to the
// other per-install state (token.txt, window-state.json). An absent/invalid
// file means "undecided" -> the window-close handler prompts once (default:
// quit) and can remember the answer.

function desktopSettingsFile() {
  return path.join(userDataDir, "desktop-settings.json");
}

let _desktopSettingsCache = null;

function readDesktopSettingsObj() {
  if (_desktopSettingsCache !== null) return _desktopSettingsCache;
  try {
    const raw = JSON.parse(fs.readFileSync(desktopSettingsFile(), "utf8"));
    _desktopSettingsCache = raw && typeof raw === "object" ? raw : {};
  } catch {
    _desktopSettingsCache = {};
  }
  return _desktopSettingsCache;
}

function loadDesktopSettings() {
  const raw = readDesktopSettingsObj();
  keepRunningPref =
    raw && typeof raw.keepRunningInBackground === "boolean"
      ? raw.keepRunningInBackground
      : null;
}

// Merge one key into desktop-settings.json without clobbering the others —
// the file now carries more than the close preference (hardware-acceleration
// opt-out for the GPU-crash fallback), so every writer must read-merge-write.
function writeDesktopSetting(key, value) {
  try {
    const raw = { ...readDesktopSettingsObj(), [key]: value };
    _desktopSettingsCache = raw;
    fs.writeFileSync(desktopSettingsFile(), JSON.stringify(raw), "utf8");
  } catch (err) {
    desktopLog("error", "[settings] could not persist desktop-settings.json:", err && err.message);
  }
}

function setKeepRunningPref(value) {
  keepRunningPref = !!value;
  writeDesktopSetting("keepRunningInBackground", keepRunningPref);
  refreshMenus(); // reflect the new state in the tray + app-menu checkboxes
  // v1.438.0 (Wave 4 group C): every caller is the USER's choice (the tray,
  // the app menu, the close question's "Remember my choice"), so Iron
  // Jarvis's own setting says it too.
  noteDesktopSwitchByUser(KEEP_IN_BACKGROUND_KEY, keepRunningPref);
}

// --- Text size (v1.456.0) ------------------------------------------------
// The owner: "change font sizes across the app in settings". Iron Jarvis's
// `device.text_size` setting (90-150 %) is applied as the WINDOW's own zoom,
// so text, icons and spacing grow together and no layout cuts a word off
// (most of the dashboard's sizes are whole pixels, which a root font size
// would not move). Chromium keeps zoom per origin, so one setZoomFactor
// reaches every dashboard window (pop-outs, Spotlight); it is not kept across
// restarts, so the size is kept in desktop-settings.json (`textSize`) and
// applied again whenever a dashboard page loads. The View menu's keys and
// Ctrl + mouse wheel step through the same sizes and tell the window, which
// saves the setting (dashboard/lib/deviceSettings `chooseTextSize`).
// Pinned equal to the schema's options and dashboard/lib/textSize.ts.
const TEXT_SIZES = [90, 100, 110, 125, 150];
const DEFAULT_TEXT_SIZE = 100;
let textSizePct = DEFAULT_TEXT_SIZE;

function cleanTextSize(raw) {
  const n = typeof raw === "number" ? raw : typeof raw === "string" && raw.trim() ? Number(raw) : NaN;
  return TEXT_SIZES.includes(n) ? n : null;
}

// The next size for a step: +1 larger, -1 smaller, 0 back to normal. A size
// at either end stays where it is.
function nextTextSize(current, step) {
  if (step === 0) return DEFAULT_TEXT_SIZE;
  const at = TEXT_SIZES.indexOf(cleanTextSize(current) ?? DEFAULT_TEXT_SIZE);
  const to = Math.min(TEXT_SIZES.length - 1, Math.max(0, at + (step > 0 ? 1 : -1)));
  return TEXT_SIZES[to];
}

function loadTextSize() {
  const raw = readDesktopSettingsObj();
  textSizePct = cleanTextSize(raw && raw.textSize) ?? DEFAULT_TEXT_SIZE;
}

// One window's zoom, for a dashboard page only (the loading splash and any
// other page keep their own size).
function applyTextZoom(wc) {
  try {
    if (!wc || wc.isDestroyed() || !isDashboardUrl(wc.getURL())) return;
    wc.setZoomFactor(textSizePct / 100);
  } catch {
    /* a window closing */
  }
}

function applyTextZoomEverywhere() {
  for (const win of BrowserWindow.getAllWindows()) {
    if (win && !win.isDestroyed()) applyTextZoom(win.webContents);
  }
}

function setTextSize(pct) {
  const clean = cleanTextSize(pct);
  if (clean === null) return false;
  if (clean !== textSizePct) {
    textSizePct = clean;
    writeDesktopSetting("textSize", clean);
  }
  applyTextZoomEverywhere();
  return true;
}

// A step from the keyboard or Ctrl + wheel: apply it here, then tell the
// window it came from so the page saves it as the setting (a page from an
// older shell simply keeps the zoom).
function stepTextSize(step, wc) {
  const next = nextTextSize(textSizePct, step);
  setTextSize(next);
  const target =
    wc && !wc.isDestroyed() && isDashboardUrl(wc.getURL())
      ? wc
      : mainWin && !mainWin.isDestroyed()
        ? mainWin.webContents
        : null;
  try {
    if (target) target.send("textSize:changed", next);
  } catch {
    /* window closing */
  }
}

function installTextSizeHooks() {
  app.on("web-contents-created", (_e, wc) => {
    wc.on("did-finish-load", () => applyTextZoom(wc));
    // Ctrl + mouse wheel (Electron leaves it to the app).
    wc.on("zoom-changed", (_ev, direction) => {
      if (isDashboardUrl(wc.getURL())) stepTextSize(direction === "in" ? 1 : -1, wc);
    });
  });
}

// One-time "where did it go?" hint (v1.197.0). The close prompt explains WHAT
// keep-running means, but after the window vanishes nothing says WHERE the app
// went — a non-technical user reads the empty taskbar as "it quit" and
// relaunches (or reinstalls). Shown once per install, on the first real hide,
// and never again: it is a signpost, not a nag.
function maybeShowTrayHint() {
  let shown = false;
  try {
    const raw = JSON.parse(fs.readFileSync(desktopSettingsFile(), "utf8"));
    shown = !!(raw && raw.trayHintShown);
  } catch {
    /* no settings file yet -> not shown */
  }
  if (shown) return;
  writeDesktopSetting("trayHintShown", true);
  try {
    new Notification({
      title: "Iron Jarvis is still running",
      body:
        "Find it in the system tray (near the clock). " +
        (hotkeyState.window
          ? `Press ${accelLabel(hotkeyState.window)} to reopen the window; `
          : "Click the tray icon to reopen the window; ") +
        "to stop it completely use the tray icon → Quit Iron Jarvis.",
    }).show();
  } catch {
    /* notifications unavailable — the tray tooltip still carries the truth */
  }
}

// Hide the window to the tray, keeping the daemon + dashboard alive.
// MEMORY: a hidden BrowserWindow keeps its whole renderer tree resident
// (~hundreds of MB) — destroy it after hiding and let showMainWindow() rebuild
// it on demand. hide() first so the visual response is instant; destroy() (not
// close()) skips the 'close' handler, so no prompt/recursion.
function hideToTray() {
  if (!mainWin || mainWin.isDestroyed()) return;
  // v1.360.0 (lane 10A): the bell was alive until now; the tray's run
  // watcher must not repeat what it already pinged.
  runOutcomeWindowSeenAt = Date.now();
  maybeShowTrayHint();
  flushWindowState();
  if (mainWin.isFullScreen()) mainWin.setFullScreen(false);
  const win = mainWin;
  win.hide();
  setImmediate(() => {
    try {
      if (!win.isDestroyed()) win.destroy(); // fires 'closed' -> mainWin = null
    } catch {
      /* already gone */
    }
  });
}

// --- Start at login --------------------------------------------------------
// A daily driver with "keep running in background" wants to survive reboots.
// Packaged builds only: in dev the login item would point at electron.exe and
// leave junk startup entries behind.

//: Where "start at login" is this shell's to set: the installed app on
//: Windows (a login item) and on Linux (an autostart entry).
function startAtLoginWorksHere() {
  return IS_PACKAGED && (process.platform === "win32" || process.platform === "linux");
}

// LINUX: Electron has no login item there (the calls did nothing, and the
// switch still read On). The desktop's own way is a small file under
// ~/.config/autostart that names the program to start.
function linuxAutostartFile() {
  const base = process.env.XDG_CONFIG_HOME || path.join(require("os").homedir(), ".config");
  return path.join(base, "autostart", "iron-jarvis.desktop");
}
//: What a Linux sign-in should start: the single file the user runs, else
//: this program itself (the installed package).
function linuxLaunchTarget() {
  return process.env.APPIMAGE || process.execPath;
}
//: v1.540.0 (fourth review LX4): the program path as ONE Exec argument, in
//: double quotes (the Desktop Entry spec's quoting, for spaces and marks
//: such as & ; ( ) # *). Pure. null for a path no Linux sign-in can start,
//: which the caller refuses in words. Read on a Linux runner (GLib 2.88,
//: systemd 259; tests/test_fourth_review_linux_autostart_real_v1540.py):
//: - a control character: a line break would end the line;
//: - " ' \ : systemd's service manager refuses such a program path
//:   ("Executable path contains special characters", string_is_safe);
//: - $ ` : systemd's autostart generator writes them back as \$ and \`,
//:   which the manager then refuses the same way;
//: - % : GLib and the generator both look for the program before %% is read
//:   as %, so it is never found (a lone % is a field code).
//: So nothing left needs an escape in either of the spec's two layers.
function desktopEntryExecArg(target) {
  const s = String(target);
  if (/[\x00-\x1f\x7f"'`$\\%]/.test(s)) return null;
  return '"' + s + '"';
}
//: The words for a path that cannot be written (logged, and said by the menu).
const LINUX_AUTOSTART_REFUSED = "Iron Jarvis cannot start at login from where it is now.";
const LINUX_AUTOSTART_REFUSED_HOW =
  "The path to the app has a character Linux cannot start it from at sign-in: a quote, an apostrophe, a backslash, $, `, %, a line break or another invisible character. Move the app to a folder with an ordinary name, then turn this on again.";
//: The entry's text, or null when the path cannot be written safely.
function linuxAutostartEntry(target) {
  const quoted = desktopEntryExecArg(target);
  if (quoted === null) return null;
  return [
    "[Desktop Entry]",
    "Type=Application",
    "Name=Iron Jarvis",
    `Exec=${quoted} --hidden`,
    "Terminal=false",
    "X-GNOME-Autostart-enabled=true",
    "",
  ].join("\n");
}
//: The single file may have been moved since the entry was written: an entry
//: that is ON is rewritten at start, so it names the file as it is now. An
//: entry this path cannot be written into is REMOVED (v1.540.0, LX4): kept,
//: it would read On and start nothing, or the file the app was moved from.
function refreshLinuxAutostart() {
  if (!IS_PACKAGED || process.platform !== "linux") return;
  try {
    const file = linuxAutostartFile();
    if (!fs.existsSync(file)) return;
    const want = linuxAutostartEntry(linuxLaunchTarget());
    if (want === null) {
      fs.rmSync(file, { force: true });
      desktopLog("warn", "[login-item] " + LINUX_AUTOSTART_REFUSED + " " + LINUX_AUTOSTART_REFUSED_HOW + " The old entry was removed.");
      return;
    }
    if (fs.readFileSync(file, "utf8") !== want) fs.writeFileSync(file, want, { mode: 0o644 });
  } catch (err) {
    desktopLog("warn", "[login-item] could not refresh the autostart entry:", err && err.message);
  }
}

function getStartAtLogin() {
  if (process.platform === "linux") {
    try {
      return fs.existsSync(linuxAutostartFile());
    } catch {
      return false;
    }
  }
  try {
    return app.getLoginItemSettings().openAtLogin;
  } catch {
    return false;
  }
}

//: Returns false only when Linux refused the path (v1.540.0, LX4): no entry
//: is written and the switch reads Off, which is true.
function setStartAtLogin(enabled) {
  if (process.platform === "linux") {
    let refused = false;
    try {
      const file = linuxAutostartFile();
      const entry = enabled ? linuxAutostartEntry(linuxLaunchTarget()) : null;
      if (enabled && entry === null) {
        refused = true;
        fs.rmSync(file, { force: true });
        desktopLog("warn", "[login-item] " + LINUX_AUTOSTART_REFUSED + " " + LINUX_AUTOSTART_REFUSED_HOW);
      } else if (enabled) {
        fs.mkdirSync(path.dirname(file), { recursive: true });
        fs.writeFileSync(file, entry, { mode: 0o644 });
      } else {
        fs.rmSync(file, { force: true });
      }
    } catch (err) {
      desktopLog("error", "[login-item] could not update:", err && err.message);
    }
    refreshMenus();
    return refused ? false : undefined;
  }
  try {
    app.setLoginItemSettings({
      openAtLogin: !!enabled,
      args: ["--hidden"], // boot straight to the tray, no window flash at login
    });
  } catch (err) {
    desktopLog("error", "[login-item] could not update:", err && err.message);
  }
  refreshMenus();
}

/** The tray / app-menu toggle (v1.310.0 review): flipping the switch IS the
 *  user's answer, so the later one-time question must never ask it again —
 *  the asked-flag is no longer written at first launch, so the toggle writes
 *  it. */
function setStartAtLoginFromMenu(enabled) {
  writeDesktopSetting("startWithWindowsAsked", true);
  const refused = setStartAtLogin(enabled) === false;
  noteDesktopSwitchByUser(START_WITH_WINDOWS_KEY, !!enabled && !refused); // v1.438.0
  if (refused) {
    // v1.540.0 (LX4): the click said On, the switch stays Off: say why.
    try {
      dialog
        .showMessageBox({
          type: "info",
          buttons: ["OK"],
          noLink: true,
          title: "Iron Jarvis",
          message: LINUX_AUTOSTART_REFUSED,
          detail: LINUX_AUTOSTART_REFUSED_HOW,
        })
        .catch(() => {});
    } catch {
      /* the log already says it */
    }
  }
}

// --- Shared config.toml cache + watcher (S1: collapse 3×15s disk polls) ---
// Desktop switches, talk key, and voice switches all read the same two files
// (<home>/config.toml and ~/.ironjarvis/config.toml). Instead of 3 separate
// 15s fs.readFileSync loops, cache each file's text by (mtimeMs, size) and
// watch the parent directories with ONE shared fs.watch (debounced) + ONE
// calm 60s fallback stat check.
const CONFIG_WATCH_FALLBACK_MS = 60000;
const CONFIG_WATCH_DEBOUNCE_MS = 150;
const _configTextCache = new Map(); // file -> { mtimeMs, size, text }
const _configWatchListeners = new Set();
const _configWatchers = [];
let _configWatchStarted = false;
let _configWatchFallbackTimer = null;
let _configWatchDebounceTimer = null;

function readConfigTextCached(file) {
  if (!file) return null;
  try {
    const st = fs.statSync(file);
    const hit = _configTextCache.get(file);
    if (hit && hit.mtimeMs === st.mtimeMs && hit.size === st.size) return hit.text;
    const text = fs.readFileSync(file, "utf8");
    _configTextCache.set(file, { mtimeMs: st.mtimeMs, size: st.size, text });
    return text;
  } catch {
    _configTextCache.delete(file);
    return null;
  }
}

function _notifyConfigWatchListeners() {
  for (const fn of _configWatchListeners) {
    try {
      fn();
    } catch {
      /* each sync logs its own errors */
    }
  }
}

function _scheduleConfigWatchNotify() {
  if (_configWatchDebounceTimer) clearTimeout(_configWatchDebounceTimer);
  _configWatchDebounceTimer = setTimeout(() => {
    _configWatchDebounceTimer = null;
    _notifyConfigWatchListeners();
  }, CONFIG_WATCH_DEBOUNCE_MS);
  if (_configWatchDebounceTimer && typeof _configWatchDebounceTimer.unref === "function") {
    _configWatchDebounceTimer.unref();
  }
}

function _configFilesChanged() {
  const files = [path.join(updateChannelHome() || "", "config.toml"), globalConfigFile()].filter(Boolean);
  let changed = false;
  for (const file of files) {
    try {
      const st = fs.statSync(file);
      const hit = _configTextCache.get(file);
      if (!hit || hit.mtimeMs !== st.mtimeMs || hit.size !== st.size) changed = true;
    } catch {
      if (_configTextCache.has(file)) {
        _configTextCache.delete(file);
        changed = true;
      }
    }
  }
  return changed;
}

function _ensureConfigWatcher() {
  if (_configWatchStarted) return;
  _configWatchStarted = true;
  const dirs = new Set();
  const home = updateChannelHome();
  if (home) dirs.add(home);
  const glob = globalConfigFile();
  if (glob) dirs.add(path.dirname(glob));
  for (const dir of dirs) {
    try {
      if (!fs.existsSync(dir)) continue;
      const w = fs.watch(dir, { persistent: false }, (_ev, filename) => {
        if (!filename || String(filename).toLowerCase() === "config.toml") {
          _scheduleConfigWatchNotify();
        }
      });
      w.on("error", () => {
        /* fallback timer covers it */
      });
      _configWatchers.push(w);
    } catch {
      /* directory unavailable — fallback timer covers it */
    }
  }
  // Calm 60s fallback: only re-reads when mtime/size actually changed, or when
  // active wake-word CPU/lock sampling or a pending tray push needs a tick.
  _configWatchFallbackTimer = setInterval(() => {
    if (shuttingDown || isQuitting) return;
    if (_configFilesChanged()) {
      _notifyConfigWatchListeners();
      return;
    }
    try {
      if (typeof wakeState !== "undefined" && wakeState && wakeState.wanted) syncVoiceSwitches();
    } catch {
      /* ignore */
    }
    try {
      const st = readAppSwitchState();
      if (st && st.pending && Object.keys(st.pending).length > 0) syncDesktopSwitches();
    } catch {
      /* ignore */
    }
  }, CONFIG_WATCH_FALLBACK_MS);
  if (_configWatchFallbackTimer && typeof _configWatchFallbackTimer.unref === "function") {
    _configWatchFallbackTimer.unref();
  }
}

function watchConfigFiles(fn) {
  _configWatchListeners.add(fn);
  _ensureConfigWatcher();
}

function closeConfigWatchers() {
  if (_configWatchDebounceTimer) {
    clearTimeout(_configWatchDebounceTimer);
    _configWatchDebounceTimer = null;
  }
  if (_configWatchFallbackTimer) {
    clearInterval(_configWatchFallbackTimer);
    _configWatchFallbackTimer = null;
  }
  for (const w of _configWatchers.splice(0)) {
    try {
      w.close();
    } catch {
      /* ignore */
    }
  }
  _configWatchStarted = false;
}

// --- The desktop app's own switches, in Iron Jarvis's settings (v1.438.0) --
// The chat-first plan's Wave 4 (decision D5): "Start Iron Jarvis with
// Windows" and "Keep running in the background when I close the window" are
// rows of the ONE settings schema (`start_with_windows`,
// `keep_running_in_background` — settings/schema.py and the Config fields,
// pinned equal), so chat and Settings can change them. The daemon never acts
// on either; this shell does, by ONE rule — THE TRAY AND THE SETTING ARE THE
// SAME SWITCH, AND THE NEWER CHOICE WINS:
//   * it READS them from config.toml (the state home's, then
//     ~/.ironjarvis/config.toml — the daemon's own layering) at start and
//     every DESKTOP_SWITCHES_POLL_MS after, and APPLIES a value only when it
//     differs from the value this shell last saw (`appSwitchesSeen` in
//     desktop-settings.json). A value it saw before is never applied again,
//     so a tray press made since is never undone by an older setting.
//   * a tray / app-menu press, the close question's "Remember my choice" and
//     the start-with-Windows question's Yes WRITE the new value back through
//     PUT /settings/values (actor "desktop"). Until the daemon has taken it
//     (it may not be running yet) it waits in `appSwitchesPending` and is
//     sent again at the next check; a setting changed elsewhere meanwhile is
//     the newer choice: it is applied and the waiting one dropped.
//   * "not set" (the row never chosen) changes nothing: the tray and the
//     close question decide, as they always did. The first time this shell
//     sees a row not set while its own switch IS chosen (a login item made
//     before, a remembered close choice) it writes that choice up once, so
//     Settings shows what the tray shows.
// Start with Windows is a login item of the INSTALLED app only (a dev run
// would point it at electron.exe): elsewhere the value is noted, never applied.

//: The settings keys, pinned equal to settings/schema.py and the Config fields.
const START_WITH_WINDOWS_KEY = "start_with_windows";
const KEEP_IN_BACKGROUND_KEY = "keep_running_in_background";
const DESKTOP_SWITCH_KEYS = [START_WITH_WINDOWS_KEY, KEEP_IN_BACKGROUND_KEY];
//: How often the setting is read again (chat's words: "within about 15 seconds").
const DESKTOP_SWITCHES_POLL_MS = 15000;

//: The value a config.toml SETS for `key`: true / false for a top-level
//: `key = true|false` (tomli_w writes plain values before the first [table],
//: so the scan stops there), null when it does not set it — or sets it to
//: anything but a boolean (the Config field's own tolerant reading).
function desktopSwitchSetting(tomlText, key) {
  const text = String(tomlText || "").replace(/^﻿/, "");
  const names = [key, `"${key}"`, `'${key}'`];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("[")) break;
    // Review (v1.438.0): plain index cuts, never a backtracking pattern —
    // this runs on the main process every 15 seconds over EVERY top-level
    // line, and a lazy `([^#]*?)\s*` took 1.4 s on one line holding a long
    // run of spaces (the window froze while it ran).
    const eq = line.indexOf("=");
    if (eq < 0 || !names.includes(line.slice(0, eq).trim())) continue;
    let value = line.slice(eq + 1);
    const hash = value.indexOf("#");
    if (hash >= 0) value = value.slice(0, hash);
    value = value.trim();
    return value === "true" ? true : value === "false" ? false : null;
  }
  return null;
}

//: Both switches as the daemon would read them: the state home's
//: config.toml, then ~/.ironjarvis/config.toml, per key; null when neither
//: sets it. Never throws. `globalFile` is for the node pins.
function readDesktopAppSettings(homeDir, globalFile = globalConfigFile()) {
  const out = { [START_WITH_WINDOWS_KEY]: null, [KEEP_IN_BACKGROUND_KEY]: null };
  for (const file of [path.join(homeDir || "", "config.toml"), globalFile]) {
    if (!file) continue;
    let text = "";
    if (typeof readConfigTextCached === "function") {
      const cached = readConfigTextCached(file);
      if (cached === null) continue;
      text = cached;
    } else {
      try {
        text = fs.readFileSync(file, "utf8");
      } catch {
        continue; /* no such file: the next layer */
      }
    }
    for (const key of DESKTOP_SWITCH_KEYS) {
      if (out[key] === null) out[key] = desktopSwitchSetting(text, key);
    }
  }
  return out;
}

//: Pure — what one check does for one switch, from the setting
//: (true/false/null), the value this shell last saw (`seen`, undefined when
//: never) and the user's own press still waiting to reach the daemon
//: (`pending`, undefined when none):
//:   "apply"   the setting changed since it was seen: apply it here;
//:   "confirm" the daemon now holds the waiting press: note it as seen;
//:   "push"    the waiting press has not reached the daemon: send it again;
//:   "adopt"   never set, never seen: write this shell's own choice up once;
//:   "keep"    nothing to do.
//:   "revert"  (review, v1.438.0) the setting went back to NOT SET — an Undo of
//:             the chat change that set it — and this shell still knows what
//:             its own switch was before it applied that change (`before`):
//:             put that back. Without it an Undo of "start with Windows"
//:             left the app starting with Windows.
function desktopSwitchDecision(setting, seen, pending, before) {
  const set = setting === true || setting === false;
  if (pending === true || pending === false) {
    if (setting === pending) return "confirm";
    if (set && setting !== seen) return "apply";
    return "push";
  }
  if (set && setting !== seen) return "apply";
  if (!set && seen === undefined) return "adopt";
  if (!set && (seen === true || seen === false) && before !== undefined) return "revert";
  return "keep";
}

//: This shell's own switch as it is (review, v1.438.0) — kept before a value
//: from Iron Jarvis's settings is first applied, so an Undo back to "not set"
//: can put it back: the login item (true/false; null off the installed app)
//: and the close choice (true/false, or null = ask when the window closes).
function rawDesktopSwitch(key) {
  if (key === START_WITH_WINDOWS_KEY) {
    return startAtLoginWorksHere() ? !!getStartAtLogin() : null;
  }
  return typeof keepRunningPref === "boolean" ? keepRunningPref : null;
}

//: Put back what `rawDesktopSwitch` kept. Never written back to the daemon.
function revertDesktopSwitch(key, before) {
  if (key === START_WITH_WINDOWS_KEY) {
    if (startAtLoginWorksHere() && (before === true || before === false)) {
      setStartAtLogin(before);
    }
  } else {
    keepRunningPref = before === true || before === false ? before : null;
    writeDesktopSetting("keepRunningInBackground", keepRunningPref);
    refreshMenus();
  }
  desktopLog("info", `[settings] ${key} is not set any more: put back what it was before`);
}

function readAppSwitchState() {
  let raw = null;
  try {
    raw = JSON.parse(fs.readFileSync(desktopSettingsFile(), "utf8"));
  } catch {
    raw = null;
  }
  const pick = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
  return {
    seen: { ...pick(raw && raw.appSwitchesSeen) },
    pending: { ...pick(raw && raw.appSwitchesPending) },
    before: { ...pick(raw && raw.appSwitchesBefore) },
  };
}

//: Merge (or, with `undefined`, drop) one switch in one of the three maps.
function writeAppSwitch(field, key, value) {
  const state = readAppSwitchState();
  const map =
    field === "appSwitchesSeen" ? state.seen : field === "appSwitchesBefore" ? state.before : state.pending;
  if (value === undefined) delete map[key];
  else map[key] = value;
  writeDesktopSetting(field, map);
}

//: This shell's own choice for a switch, or null when it has none.
function localDesktopSwitch(key) {
  if (key === START_WITH_WINDOWS_KEY) {
    // Only an existing login item is a choice; "off" may just be the default.
    return startAtLoginWorksHere() && getStartAtLogin() ? true : null;
  }
  return typeof keepRunningPref === "boolean" ? keepRunningPref : null;
}

//: Apply a value that came from Iron Jarvis's settings — never written back.
function applyDesktopSwitch(key, value) {
  if (key === START_WITH_WINDOWS_KEY) {
    if (startAtLoginWorksHere()) {
      setStartAtLogin(!!value);
      writeDesktopSetting("startWithWindowsAsked", true); // chosen: never asked again
    } else {
      desktopLog("info", "[settings] start with Windows applies to the installed app only — left alone here");
    }
  } else {
    keepRunningPref = !!value;
    writeDesktopSetting("keepRunningInBackground", keepRunningPref);
    refreshMenus();
  }
  desktopLog("info", `[settings] ${key} is now ${value ? "on" : "off"} (from Iron Jarvis's settings)`);
}

//: PUT one switch to the daemon (actor "desktop"). Resolves true when the
//: daemon took it, false otherwise. Never rejects or throws.
function putDesktopSwitch(key, value, timeoutMs = 3000) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (!done) {
        done = true;
        resolve(v);
      }
    };
    try {
      const data = JSON.stringify({ values: { [key]: !!value }, actor: "desktop" });
      const headers = {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(data),
        ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
      };
      const req = http.request(
        { host: "127.0.0.1", port: DAEMON_PORT, path: "/settings/values", method: "PUT", headers },
        (res) => {
          res.resume();
          finish(res.statusCode >= 200 && res.statusCode < 300);
        }
      );
      req.on("error", () => finish(false));
      req.setTimeout(timeoutMs, () => req.destroy(new Error("settings write timeout")));
      req.end(data);
    } catch {
      finish(false);
    }
  });
}

//: Send a switch and, once the daemon has it, note it as seen (and drop the
//: waiting press when it is still this one). Never throws.
//: Review (v1.438.0): one write per switch at a time, in press order — two
//: quick tray presses (on, then off) sent as two parallel requests could
//: land in the other order and leave the setting on under an unticked tray.
const desktopSwitchQueue = {};

function pushDesktopSwitch(key, value) {
  try {
    const prev = desktopSwitchQueue[key] || Promise.resolve();
    const next = prev
      .then(() => putDesktopSwitch(key, value))
      .then((ok) => {
        if (!ok) return; // still waiting: the next check sends it again
        writeAppSwitch("appSwitchesSeen", key, !!value);
        if (readAppSwitchState().pending[key] === !!value) writeAppSwitch("appSwitchesPending", key, undefined);
      })
      .catch(() => {
        /* the next check sends it again */
      });
    desktopSwitchQueue[key] = next;
  } catch {
    /* the next check sends it again */
  }
}

//: The USER changed a switch here (the tray, the app menu, a question's
//: answer): Iron Jarvis's setting is told. Never throws.
function noteDesktopSwitchByUser(key, value) {
  try {
    // Review (v1.438.0): the user's own press is the newer choice — an Undo
    // back to "not set" later never puts back what was there before it.
    writeAppSwitch("appSwitchesBefore", key, undefined);
    writeAppSwitch("appSwitchesPending", key, !!value);
    pushDesktopSwitch(key, !!value);
  } catch {
    /* never block a tray press */
  }
}

//: One check of both switches (see the section comment). `push` false at the
//: very start, before the daemon runs: settings are applied, nothing is sent.
function syncDesktopSwitches({ push = true } = {}) {
  try {
    const settings = readDesktopAppSettings(updateChannelHome());
    const state = readAppSwitchState();
    for (const key of DESKTOP_SWITCH_KEYS) {
      const setting = settings[key];
      const decision = desktopSwitchDecision(setting, state.seen[key], state.pending[key], state.before[key]);
      if (decision === "apply") {
        // Review (v1.438.0): the first value from settings since "not set" —
        // keep what this shell's switch was, for an Undo back to "not set".
        if (state.seen[key] === undefined && state.pending[key] === undefined) {
          writeAppSwitch("appSwitchesBefore", key, rawDesktopSwitch(key));
        }
        applyDesktopSwitch(key, setting);
        writeAppSwitch("appSwitchesSeen", key, setting);
        if (state.pending[key] !== undefined) writeAppSwitch("appSwitchesPending", key, undefined);
      } else if (decision === "confirm") {
        writeAppSwitch("appSwitchesSeen", key, setting);
        writeAppSwitch("appSwitchesPending", key, undefined);
      } else if (decision === "revert") {
        revertDesktopSwitch(key, state.before[key]);
        writeAppSwitch("appSwitchesSeen", key, undefined);
        writeAppSwitch("appSwitchesBefore", key, undefined);
      } else if (decision === "push" && push) {
        pushDesktopSwitch(key, state.pending[key]);
      } else if (decision === "adopt" && push) {
        const local = localDesktopSwitch(key);
        if (local !== null) pushDesktopSwitch(key, local);
      }
    }
  } catch (err) {
    desktopLog("error", "[settings] could not read the desktop switches:", err && err.message);
  }
}

function installDesktopSwitches() {
  syncDesktopSwitches();
  if (typeof watchConfigFiles === "function") {
    watchConfigFiles(syncDesktopSwitches);
  } else {
    setInterval(syncDesktopSwitches, DESKTOP_SWITCHES_POLL_MS);
  }
}

//: v1.310.0: how long after the FIRST launch before the question may come.
//: The first launch belongs to the first-run wizard; a day later the user has
//: something (a schedule, a goal, a phone channel) worth keeping alive.
const START_WITH_WINDOWS_AFTER_MS = 24 * 60 * 60 * 1000;

// One question, asked once (v1.249.0, R-04). A Windows Update restart at 03:29
// on 2026-09-09 left Iron Jarvis closed for ~18 hours — schedules, Slack and
// webhooks all off, and nothing on the machine would have brought it back.
// Start-at-login already exists (tray + app menu) but ships OFF and nobody
// finds it, so ASK, with Yes pre-selected, and never ask again once answered.
//
// v1.310.0 (wave 2, the first five minutes): NOT on the first launch. The
// dialog used to pop up in the same tick as the main window — over the
// first-run wizard, asking about "schedules, messages and jobs" the user had
// not heard of — and the asked-flag was written BEFORE it showed, so a
// reflexive close meant it never came back. Now the first launch only stamps
// firstLaunchAt; a launch a day or more later asks, as a sheet of the main
// window (never a free-floating box over the splash), and the flag is written
// only once the dialog is ANSWERED. A dialog left open simply asks again.
function maybeOfferStartWithWindows() {
  if (!IS_PACKAGED || process.platform !== "win32" || START_HIDDEN) return;
  let raw = null;
  try {
    raw = JSON.parse(fs.readFileSync(desktopSettingsFile(), "utf8"));
  } catch {
    /* no settings file yet -> never asked, never launched */
  }
  if (raw && raw.startWithWindowsAsked) return;
  const firstLaunchAt = raw && Number(raw.firstLaunchAt);
  if (!firstLaunchAt || !Number.isFinite(firstLaunchAt)) {
    // The first launch (or a pre-1.310 install that was never asked): start
    // the clock and leave the first click to the wizard.
    writeDesktopSetting("firstLaunchAt", Date.now());
    return;
  }
  if (Date.now() - firstLaunchAt < START_WITH_WINDOWS_AFTER_MS) return; // too soon
  if (getStartAtLogin()) return; // already on — nothing to offer
  const opts = {
    type: "question",
    buttons: ["Yes, start with Windows", "Not now"],
    defaultId: 0,
    cancelId: 1,
    noLink: true,
    title: "Iron Jarvis",
    message: "Start Iron Jarvis with Windows (in the tray)?",
    detail:
      "Then schedules, messages and tasks waiting for you keep working after Windows " +
      "restarts — an overnight update no longer leaves Iron Jarvis closed. It starts " +
      "quietly in the tray, and you can turn this off any time from the tray menu.",
  };
  // Parented when there is a live window (a sheet the user sees in context);
  // free-standing only if the window is already gone.
  const parent = mainWin && !mainWin.isDestroyed() ? mainWin : null;
  const ask = () => {
    try {
      const owner = parent && !parent.isDestroyed() ? parent : null;
      (owner ? dialog.showMessageBox(owner, opts) : dialog.showMessageBox(opts))
        .then(({ response }) => {
          writeDesktopSetting("startWithWindowsAsked", true); // answered, either way
          if (response === 0) {
            setStartAtLogin(true);
            noteDesktopSwitchByUser(START_WITH_WINDOWS_KEY, true); // v1.438.0
          }
        })
        .catch(() => {
          /* dialog unavailable — the tray toggle still works, and we ask next launch */
        });
    } catch {
      /* never block boot on a dialog */
    }
  };
  // Boot calls this in the same tick as createMainWindow(), and the window is
  // built hidden (show:false, shown on 'ready-to-show'). Asking now would put
  // the question over the splash, owned by a window nobody can see yet — so
  // wait for the window to actually appear. A window that never shows leaves
  // the flag unwritten, and the next launch asks.
  if (parent && typeof parent.isVisible === "function" && !parent.isVisible()) {
    parent.once("show", ask);
  } else {
    ask();
  }
}

// --- Windows shutting down is not a crash (v1.249.0, R-04) ----------------
// At a Windows restart the OS terminates our children. The supervisor read
// that as a crash ("unexpected exit — restart #1"), counted it toward the
// 24-hour crash toast, and respawned into a machine that was going away.
// 0x40010004 (DBG_TERMINATE_PROCESS) and 0xC000013A (CTRL_C at session end)
// are the codes Windows uses for it.
const WINDOWS_SHUTDOWN_EXIT_CODES = new Set([0x40010004, 0xc000013a, -1073741510]);
//: A shutdown-SHAPED exit with no session-end signal waits this long before
//: respawning: if Windows really is going down we are gone well before it,
//: and if it was a one-off the service still comes back by itself.
const WINDOWS_SHUTDOWN_GRACE_MS = 15000;
let windowsSessionEnding = false;

function isWindowsShutdownExit(code) {
  return typeof code === "number" && WINDOWS_SHUTDOWN_EXIT_CODES.has(code);
}

function markWindowsSessionEnding(why) {
  if (windowsSessionEnding) return;
  windowsSessionEnding = true;
  // Disarm silent install-on-quit WITHOUT setting isQuitting so supervisor
  // onGone keeps its windowsSessionEnding branch while electron-updater never
  // spawns silent NSIS extraction into a terminating Windows logon session.
  if (typeof disarmUpdaterStateOnly === "function") {
    disarmUpdaterStateOnly();
  } else {
    if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
    try {
      if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
        _autoUpdater.autoInstallOnAppQuit = false;
      }
    } catch {
      /* updater gone */
    }
  }
  desktopLog("warn", `[main] Windows is ${why} — the children will not be restarted`);
}

// --- Child log files ------------------------------------------------------
// A Start-Menu launch has NO console: without a file sink every [daemon] /
// [dashboard] line is lost and a 2am failure is undiagnosable. Each child gets
// userData/logs/<label>.log with a simple size rotation (current + .1).

const LOG_MAX_BYTES = 5 * 1024 * 1024;
const _fileLoggers = {}; // label -> write(chunk)

function fileLogger(label) {
  if (_fileLoggers[label]) return _fileLoggers[label];
  let stream = null;
  let size = 0;
  let logPath = null;
  const safeLabel = path.basename(String(label || "app")).replace(/[^A-Za-z0-9._-]/g, "_") || "app";
  const isLink = (p) => {
    try {
      return fs.lstatSync(p).isSymbolicLink();
    } catch (e) {
      return e && e.code !== "ENOENT";
    }
  };
  const redactLine = (chunk) => {
    const raw = String(chunk == null ? "" : chunk);
    const secrets = typeof authToken === "string" && authToken ? [authToken] : [];
    if (typeof redactSecrets === "function") return redactSecrets(raw, secrets);
    let out = raw
      .replace(/([?&]token=)[^&\s'"]+/gi, "$1***")
      .replace(/(\bBearer\s+)[^\s'",;]+/gi, "$1***");
    for (const sec of secrets) {
      if (sec.length >= 16) out = out.split(sec).join("***");
    }
    return out;
  };
  const write = (chunk) => {
    // Logging must never break the app — swallow every fs error.
    try {
      if (!stream) {
        const dir = path.join(userDataDir, "logs");
        if (isLink(dir)) return;
        fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
        if (isLink(dir)) return;
        logPath = path.join(dir, `${safeLabel}.log`);
        if (isLink(logPath)) return;
        try {
          size = fs.lstatSync(logPath).size;
        } catch {
          size = 0;
        }
        stream = fs.createWriteStream(logPath, { flags: "a", mode: 0o600 });
      }
      if (size > LOG_MAX_BYTES) {
        try {
          stream.end();
          const rotated = `${logPath}.1`;
          if (isLink(logPath) || isLink(rotated)) {
            stream = null;
            return;
          }
          fs.rmSync(rotated, { force: true });
          fs.renameSync(logPath, rotated);
        } catch {
          /* rotation is best-effort */
        }
        size = 0;
        if (isLink(logPath)) {
          stream = null;
          return;
        }
        stream = fs.createWriteStream(logPath, { flags: "a", mode: 0o600 });
      }
      const s = redactLine(chunk);
      size += Buffer.byteLength(s);
      stream.write(s);
    } catch {
      /* never throw from a logger */
    }
  };
  _fileLoggers[label] = write;
  return write;
}

// Open userData/logs in the OS file manager (v1.229.0, audit D8/OBS5). The
// tray item and Settings → Maintenance → "Open logs folder" (IPC
// `shell:openLogs`) both land here. The folder is created first so a fresh
// install opens an empty folder instead of an error. Resolves
// `{ ok: true, path }` or `{ ok: false, path, error }` — never throws, so a
// missing file manager is a sentence in the UI, not a swallowed rejection.
function openLogsFolder() {
  const base = userDataDir || "";
  const dir = path.join(base, "logs");
  const isUncOrDev = (v) => {
    const n = String(v || "").trim().replace(/\//g, "\\");
    return n.startsWith("\\\\") || n.startsWith("\\??\\");
  };
  if (!dir || isUncOrDev(dir) || (base && isUncOrDev(base))) {
    return Promise.resolve({ ok: false, path: dir, error: "Refused to open an unsafe folder path." });
  }
  const hasLstat = typeof fs.lstatSync === "function";
  const hasLinkOrNonDirAncestor = (targetPath) => {
    const osExempt = process.platform !== "win32" ? new Set(["/var", "/tmp", "/etc"]) : null;
    let cur = path.resolve(targetPath);
    for (let i = 0; i < 64; i += 1) {
      if (!osExempt || !osExempt.has(cur)) {
        try {
          const st = fs.lstatSync(cur);
          if (st.isSymbolicLink() || !st.isDirectory()) return true;
        } catch (e) {
          if (e && e.code !== "ENOENT") return true;
        }
      }
      const parent = path.dirname(cur);
      if (parent === cur) return false;
      cur = parent;
    }
    return true;
  };
  if (hasLstat && hasLinkOrNonDirAncestor(dir)) {
    return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
  }
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch {
    /* openPath or verification below reports the real failure */
  }
  if (hasLstat) {
    try {
      if (hasLinkOrNonDirAncestor(dir)) {
        return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
      }
      const st = fs.lstatSync(dir);
      if (st.isSymbolicLink() || !st.isDirectory()) {
        return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
      }
      if (typeof fs.realpathSync === "function") {
        const realDir = fs.realpathSync(dir);
        const parentRef = base ? base : path.dirname(path.resolve(dir));
        const realParent = fs.realpathSync(parentRef);
        const cmp = (v) => (process.platform === "win32" ? v.toLowerCase() : v);
        if (isUncOrDev(realDir) || cmp(path.dirname(realDir)) !== cmp(realParent)) {
          return Promise.resolve({ ok: false, path: dir, error: "Refused to open a folder outside its expected directory." });
        }
      }
    } catch (e) {
      return Promise.resolve({ ok: false, path: dir, error: String((e && e.message) || e) });
    }
  }
  return shell.openPath(dir).then(
    (err) => (err ? { ok: false, path: dir, error: String(err) } : { ok: true, path: dir }),
    (e) => ({ ok: false, path: dir, error: String((e && e.message) || e) })
  );
}

// P0-4 / P1-9: open the daemon's <stateHome>/custom-tools folder in the OS
// file manager (creates it first, no caller-supplied path).
function openCustomToolsFolder() {
  const home = codeHostHome();
  const base = home || path.join(userDataDir || "", ".ironjarvis");
  const dir = path.join(base, "custom-tools");
  const isUncOrDev = (v) => {
    const n = String(v || "").trim().replace(/\//g, "\\");
    return n.startsWith("\\\\") || n.startsWith("\\??\\");
  };
  if (!dir || isUncOrDev(dir) || (base && isUncOrDev(base))) {
    return Promise.resolve({ ok: false, path: dir, error: "Refused to open an unsafe folder path." });
  }
  const hasLstat = typeof fs.lstatSync === "function";
  const hasLinkOrNonDirAncestor = (targetPath) => {
    const osExempt = process.platform !== "win32" ? new Set(["/var", "/tmp", "/etc"]) : null;
    let cur = path.resolve(targetPath);
    for (let i = 0; i < 64; i += 1) {
      if (!osExempt || !osExempt.has(cur)) {
        try {
          const st = fs.lstatSync(cur);
          if (st.isSymbolicLink() || !st.isDirectory()) return true;
        } catch (e) {
          if (e && e.code !== "ENOENT") return true;
        }
      }
      const parent = path.dirname(cur);
      if (parent === cur) return false;
      cur = parent;
    }
    return true;
  };
  if (hasLstat && hasLinkOrNonDirAncestor(dir)) {
    return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
  }
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch {
    /* openPath or verification below reports the real failure */
  }
  if (hasLstat) {
    try {
      if (hasLinkOrNonDirAncestor(dir)) {
        return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
      }
      const st = fs.lstatSync(dir);
      if (st.isSymbolicLink() || !st.isDirectory()) {
        return Promise.resolve({ ok: false, path: dir, error: "Refused to open a linked or non-directory folder." });
      }
      if (typeof fs.realpathSync === "function") {
        const realDir = fs.realpathSync(dir);
        const parentRef = base ? base : path.dirname(path.resolve(dir));
        const realParent = fs.realpathSync(parentRef);
        const cmp = (v) => (process.platform === "win32" ? v.toLowerCase() : v);
        if (isUncOrDev(realDir) || cmp(path.dirname(realDir)) !== cmp(realParent)) {
          return Promise.resolve({ ok: false, path: dir, error: "Refused to open a folder outside its expected directory." });
        }
      }
    } catch (e) {
      return Promise.resolve({ ok: false, path: dir, error: String((e && e.message) || e) });
    }
  }
  return shell.openPath(dir).then(
    (err) => (err ? { ok: false, path: dir, error: String(err) } : { ok: true, path: dir }),
    (e) => ({ ok: false, path: dir, error: String((e && e.message) || e) })
  );
}

const PROTECTED_STATE_DIRS = [
  "secrets",
  "browser",
  "jarvis-browser",
  "undo",
  "backups",
  "terminals-mcp",
  "hosted",
  "phone",
  "shell-logs",
  "terminals-scrollback",
  "trash",
  "bridge",
  "mcp-packages",
  "kept-results",
  "handed-over",
];

// Shared protected-state guard (C9-C8, C10-C14): mirrors platform.py protected
// roots and key/token/database filenames so neither `shell:openFolder` nor
// Quick Ask file attachments can open or read secret, browser-profile, undo,
// backup, terminals-mcp, Iron-Proxy credential, token, or database files.
function isProtectedStatePath(realPath, stateHome) {
  if (typeof realPath !== "string" || !realPath) return true;
  const osMod = typeof os !== "undefined" ? os : require("os");
  const isWin = process.platform === "win32";
  const cmp = (v) => (isWin ? v.toLowerCase() : v);
  const parseLenientIpv4 = (host) => {
    if (!host || /[\s+\-_]/.test(host)) return null;
    const parts = host.split(".");
    if (parts.length < 1 || parts.length > 4 || parts.some((p) => !p)) return null;
    const nums = [];
    for (const part of parts) {
      const low = part.toLowerCase();
      let val;
      if (low.startsWith("0x")) {
        if (low.length <= 2 || !/^[0-9a-f]+$/.test(low.slice(2))) return null;
        val = parseInt(low.slice(2), 16);
      } else if (low.length > 1 && low[0] === "0") {
        if (!/^[0-7]+$/.test(low)) return null;
        val = parseInt(low, 8);
      } else {
        if (!/^[0-9]+$/.test(low)) return null;
        val = parseInt(low, 10);
      }
      if (!Number.isFinite(val)) return null;
      nums.push(val);
    }
    let packed;
    if (nums.length === 1) {
      if (nums[0] < 0 || nums[0] > 0xffffffff) return null;
      packed = nums[0] >>> 0;
    } else if (nums.length === 2) {
      if (nums[0] > 0xff || nums[1] > 0xffffff) return null;
      packed = (((nums[0] << 24) >>> 0) | nums[1]) >>> 0;
    } else if (nums.length === 3) {
      if (nums[0] > 0xff || nums[1] > 0xff || nums[2] > 0xffff) return null;
      packed = (((nums[0] << 24) >>> 0) | (nums[1] << 16) | nums[2]) >>> 0;
    } else {
      if (nums.some((n) => n > 0xff)) return null;
      packed = (((nums[0] << 24) >>> 0) | (nums[1] << 16) | (nums[2] << 8) | nums[3]) >>> 0;
    }
    return packed;
  };
  const isLoopbackOrUnspecIpv6 = (rawV6) => {
    const clean = String(rawV6 || "").split("%", 1)[0].trim().toLowerCase();
    if (!clean) return false;
    const dbl = clean.split("::");
    if (dbl.length > 2) return false;
    const parseSide = (side) => {
      if (!side) return [];
      const toks = side.split(":");
      const out = [];
      for (let i = 0; i < toks.length; i += 1) {
        const tok = toks[i];
        if (tok.includes(".")) {
          if (i !== toks.length - 1) return null;
          const packed = parseLenientIpv4(tok);
          if (packed === null) return null;
          out.push((packed >>> 16) & 0xffff, packed & 0xffff);
        } else {
          if (!/^[0-9a-f]{1,4}$/.test(tok)) return null;
          out.push(parseInt(tok, 16));
        }
      }
      return out;
    };
    const left = parseSide(dbl[0]);
    const right = dbl.length === 2 ? parseSide(dbl[1]) : [];
    if (left === null || right === null) return false;
    let groups;
    if (dbl.length === 2) {
      const missing = 8 - (left.length + right.length);
      if (missing < 1) return false;
      groups = [...left, ...new Array(missing).fill(0), ...right];
    } else {
      if (left.length !== 8) return false;
      groups = left;
    }
    const embeddedV4IsLoopbackOrUnspec = (hi16, lo16) =>
      (((hi16 >>> 8) & 0xff) === 127) || (hi16 === 0 && lo16 === 0);
    const prefixZero = (n) => groups.slice(0, n).every((g) => g === 0);
    if (prefixZero(7) && (groups[7] === 0 || groups[7] === 1)) return true;
    // IPv4-mapped ::ffff:x.x.x.x
    if (prefixZero(5) && groups[5] === 0xffff) {
      return embeddedV4IsLoopbackOrUnspec(groups[6], groups[7]);
    }
    // IPv4-compatible ::x.x.x.x (RFC 4291)
    if (prefixZero(6) && !(groups[6] === 0 && (groups[7] === 0 || groups[7] === 1))) {
      return embeddedV4IsLoopbackOrUnspec(groups[6], groups[7]);
    }
    // SIIT IPv4-translated ::ffff:0:x.x.x.x (RFC 2765)
    if (prefixZero(4) && groups[4] === 0xffff && groups[5] === 0) {
      return embeddedV4IsLoopbackOrUnspec(groups[6], groups[7]);
    }
    // NAT64 well-known 64:ff9b::/96 (RFC 6052) and local-use 64:ff9b:1::/48 (RFC 8215)
    if (
      groups[0] === 0x0064 &&
      groups[1] === 0xff9b &&
      ((groups[2] === 0 && groups[3] === 0 && groups[4] === 0 && groups[5] === 0) || groups[2] === 1)
    ) {
      return embeddedV4IsLoopbackOrUnspec(groups[6], groups[7]);
    }
    return false;
  };
  const isThisPcHost = (rawHost) => {
    let h = String(rawHost || "").trim().toLowerCase().replace(/\.+$/, "");
    if (!h) return false;
    if (h.startsWith("[") && h.endsWith("]")) h = h.slice(1, -1);
    if (h === "localhost" || h.endsWith(".localhost")) return true;
    const comp = String(process.env.COMPUTERNAME || "").trim().toLowerCase().replace(/\.+$/, "");
    if (comp && h === comp) return true;
    try {
      const hn = String(osMod.hostname() || "").trim().toLowerCase().replace(/\.+$/, "");
      if (hn && h === hn) return true;
    } catch {
      /* ignore */
    }
    if (h.endsWith(".ipv6-literal.net")) {
      let lit = h.slice(0, -".ipv6-literal.net".length);
      const zoneIdx = lit.indexOf("s");
      if (zoneIdx !== -1) lit = lit.slice(0, zoneIdx);
      const cand = lit.replace(/-/g, ":");
      return (
        isLoopbackOrUnspecIpv6(cand) ||
        /^(?:0+:)*0*[01]$/.test(cand) ||
        /^(?:0+:)*(?:ffff:(?:0+:)?|0*64:ff9b:(?:0*1:)?(?:[0-9a-f]{1,4}:)*)?0*7f[0-9a-f]{2}:0*[0-9a-f]{1,4}$/.test(cand) ||
        /^(?:0+:)*(?:ffff:(?:0+:)?|0*64:ff9b:(?:0*1:)?(?:[0-9a-f]{1,4}:)*)0+:0+$/.test(cand)
      );
    }
    if (h.includes(":")) {
      return isLoopbackOrUnspecIpv6(h);
    }
    const packed = parseLenientIpv4(h);
    if (packed !== null) {
      const firstOctet = (packed >>> 24) & 0xff;
      if (firstOctet === 127 || packed === 0) return true;
    }
    return false;
  };
  const stripWinAdsAndTrailing = (v) => {
    if (typeof v !== "string" || !v) return v;
    let rest = v;
    // Strip Windows extended-length / device prefixes (\\?\, \\.\, \??\, and
    // forward-slash equivalents), preserving \\?\UNC\host\share as \\host\share.
    const lowNorm = rest.replace(/\//g, "\\").toLowerCase();
    if (
      lowNorm.startsWith("\\\\?\\unc\\") ||
      lowNorm.startsWith("\\\\.\\unc\\") ||
      lowNorm.startsWith("\\??\\unc\\")
    ) {
      rest = "\\\\" + rest.slice(8);
    } else if (
      lowNorm.startsWith("\\\\?\\") ||
      lowNorm.startsWith("\\\\.\\") ||
      lowNorm.startsWith("\\??\\")
    ) {
      rest = rest.slice(4);
    }
    // C15-C4: normalize loopback / this-PC Windows admin-share UNC spellings
    // (\\127.0.0.1\C$\..., \\localhost\C$\..., \\--1.ipv6-literal.net\C$\...)
    // into their local drive-letter equivalents so protected roots match.
    const adminShare = /^[\\/]{2}([^\\/]+)[\\/]([A-Za-z])\$(?:[\\/](.*)|$)/.exec(rest);
    if (adminShare && isThisPcHost(adminShare[1])) {
      rest = `${adminShare[2].toUpperCase()}:\\${adminShare[3] || ""}`;
    }
    let prefix = "";
    const driveMatch = /^([A-Za-z]:)([\\/]*)/.exec(rest);
    if (driveMatch) {
      prefix = driveMatch[1] + driveMatch[2];
      rest = rest.slice(prefix.length);
    } else if (rest.startsWith("\\\\") || rest.startsWith("//")) {
      prefix = rest.slice(0, 2);
      rest = rest.slice(2);
    } else if (rest.startsWith("/") || rest.startsWith("\\")) {
      prefix = rest[0];
      rest = rest.slice(1);
    }
    const sep = rest.includes("\\") ? "\\" : "/";
    const parts = rest.split(/[\\/]/).map((seg) => {
      if (!seg || seg === "." || seg === "..") return seg;
      const colonIdx = seg.indexOf(":");
      const noAds = colonIdx !== -1 ? seg.slice(0, colonIdx) : seg;
      return noAds.replace(/[. ]+$/, "");
    });
    return prefix + parts.join(sep);
  };
  const realNative = (v) => {
    const fn = typeof fs.realpathSync.native === "function" ? fs.realpathSync.native : fs.realpathSync;
    try {
      return fn(v);
    } catch {
      let cur = path.resolve(v);
      const tail = [];
      for (let i = 0; i < 64; i++) {
        const parent = path.dirname(cur);
        if (parent === cur) break;
        tail.unshift(path.basename(cur));
        cur = parent;
        try {
          return path.join(fn(cur), ...tail);
        } catch {
          /* keep walking up */
        }
      }
      return path.resolve(v);
    }
  };
  const isUncOrDevice = (v) => {
    const s = String(v || "").replace(/\//g, "\\");
    return s.startsWith("\\\\") || s.startsWith("\\??\\");
  };
  const targets = new Set([cmp(path.resolve(realPath))]);
  if (!isWin || !isUncOrDevice(realPath)) {
    targets.add(cmp(realNative(realPath)));
  }
  if (isWin) {
    // C14-C2 + C15-C4: strip NTFS Alternate Data Streams (`:stream` / `::$DATA`),
    // trailing dots/spaces, and loopback admin-share prefixes before comparisons.
    const cleanInput = stripWinAdsAndTrailing(realPath);
    const winCands = [cleanInput, path.resolve(cleanInput), stripWinAdsAndTrailing(path.resolve(realPath))];
    if (!isUncOrDevice(cleanInput)) {
      winCands.push(realNative(cleanInput));
    }
    if (!isUncOrDevice(realPath)) {
      winCands.push(stripWinAdsAndTrailing(realNative(realPath)));
    }
    for (const v of winCands) {
      if (v) targets.add(cmp(v));
    }
  }
  const matchesRoot = (dirPath) => {
    const cmpDir = cmp(dirPath);
    for (const normTarget of targets) {
      if (normTarget === cmpDir || normTarget.startsWith(cmpDir + path.sep)) {
        return true;
      }
    }
    return false;
  };
  for (const normTarget of targets) {
    const base = path.basename(normTarget).toLowerCase();
    if (
      base.startsWith("token.txt") ||
      base.startsWith("phone_secure_address.json") ||
      base.startsWith(".secrets.key") ||
      base.startsWith(".vault.key") ||
      base.startsWith("ironjarvis.db") ||
      base.startsWith("iron_jarvis.db") ||
      base.startsWith("filesearch_cache.db")
    ) {
      return true;
    }
  }
  // C10-C14: block any path inside an `.iron-proxy` directory segment or
  // the active Iron-Proxy data directory (`IRON_PROXY_DATA_DIR` / `~/.iron-proxy`).
  for (const normTarget of targets) {
    const segs = normTarget.split(/[\\/]+/).filter(Boolean);
    if (segs.includes(".iron-proxy")) {
      return true;
    }
  }
  const proxyBases = [];
  try {
    const userHome = osMod.homedir();
    if (userHome) {
      proxyBases.push(path.join(userHome, ".iron-proxy"));
      proxyBases.push(path.join(realNative(userHome), ".iron-proxy"));
    }
  } catch {
    /* ignore */
  }
  const envProxy = (process.env.IRON_PROXY_DATA_DIR || "").trim();
  if (envProxy) {
    let expanded = envProxy;
    if (expanded === "~" || expanded.startsWith("~/") || expanded.startsWith("~\\")) {
      try {
        expanded = path.join(osMod.homedir(), expanded.slice(1));
      } catch {
        /* keep raw */
      }
    }
    proxyBases.push(expanded);
  }
  for (const pBase of proxyBases) {
    for (const candidate of new Set([path.resolve(pBase), realNative(pBase)])) {
      if (matchesRoot(candidate)) return true;
    }
  }
  if (stateHome) {
    const cleanHome = isWin ? stripWinAdsAndTrailing(stateHome) : stateHome;
    const homes = new Set([path.resolve(cleanHome), realNative(cleanHome)]);
    if (cleanHome !== stateHome) {
      homes.add(path.resolve(stateHome));
      homes.add(realNative(stateHome));
    }
    for (const dirName of PROTECTED_STATE_DIRS) {
      const dirs = new Set([realNative(path.join(stateHome, dirName))]);
      for (const h of homes) {
        dirs.add(path.join(h, dirName));
      }
      for (const dirPath of dirs) {
        if (matchesRoot(dirPath)) return true;
      }
    }
    for (const h of homes) {
      for (const stateFile of ["terminals.json", "task-door.json", "config.toml"]) {
        const fileCandidates = new Set([
          path.join(h, stateFile),
          realNative(path.join(h, stateFile)),
        ]);
        for (const fp of fileCandidates) {
          const cmpFp = cmp(fp);
          if (targets.has(cmpFp)) return true;
          if (stateFile !== "terminals.json") {
            for (const normTarget of targets) {
              if (normTarget.startsWith(cmpFp + ".")) return true;
            }
          }
        }
      }
      for (const stateLogsDir of new Set([path.join(h, "logs"), realNative(path.join(h, "logs"))])) {
        if (targets.has(cmp(stateLogsDir))) return true;
      }
      for (const logName of ["iron-proxy.log", "iron-proxy.log.1"]) {
        const logCandidates = new Set([
          path.join(h, "logs", logName),
          realNative(path.join(h, "logs", logName)),
        ]);
        for (const lp of logCandidates) {
          if (targets.has(cmp(lp))) return true;
        }
      }
      const siblingProxy = path.join(path.dirname(h), ".iron-proxy");
      for (const sp of new Set([path.resolve(siblingProxy), realNative(siblingProxy)])) {
        if (matchesRoot(sp)) return true;
      }
    }
    // C19-C14: protect Electron userData credential, token, cookie, and log stores
    // (Local Storage holds the live daemon bearer token ij_token).
    const userDataDirs = new Set();
    for (const h of homes) {
      const parentDir = path.dirname(h);
      if (path.basename(parentDir).toLowerCase() === "iron jarvis") {
        userDataDirs.add(path.resolve(parentDir));
        userDataDirs.add(realNative(parentDir));
      }
    }
    try {
      if (typeof app !== "undefined" && app && typeof app.getPath === "function") {
        const ud = app.getPath("userData");
        if (ud) {
          userDataDirs.add(path.resolve(ud));
          userDataDirs.add(realNative(ud));
        }
      }
    } catch {
      /* ignore */
    }
    const protectedUserDataEntries = [
      "Local Storage",
      "Session Storage",
      "Network",
      "IndexedDB",
      "Cookies",
      "Preferences",
      "Local State",
      "logs",
    ];
    const protectedUserDataPrefixes = ["Cookies", "Preferences", "Local State"];
    for (const ud of userDataDirs) {
      for (const entry of protectedUserDataEntries) {
        for (const ep of new Set([path.join(ud, entry), realNative(path.join(ud, entry))])) {
          if (matchesRoot(ep)) return true;
        }
      }
      for (const pf of protectedUserDataPrefixes) {
        for (const fp of new Set([path.join(ud, pf), realNative(path.join(ud, pf))])) {
          const cmpFp = cmp(fp);
          for (const normTarget of targets) {
            if (normTarget.startsWith(cmpFp + "-") || normTarget.startsWith(cmpFp + ".")) {
              return true;
            }
          }
        }
      }
    }
  }
  return false;
}

// Strictly constrained local-folder opener for trusted dashboard IPC
// (`shell:openFolder`): rejects relative paths, UNC/network shares, NUL bytes,
// symlinks/reparse points, protected state folders, and any non-directory so
// it can NEVER launch an executable or file.
function validateOpenFolderPath(rawPath, stateHome) {
  if (typeof rawPath !== "string") return { ok: false, error: "Folder path must be a string." };
  const trimmed = rawPath.trim();
  if (!trimmed || trimmed.length > 500 || trimmed.includes("\0")) {
    return { ok: false, error: "Folder path is invalid." };
  }
  const slashNorm = trimmed.replace(/\\/g, "/");
  if (slashNorm.startsWith("//") || slashNorm.startsWith("/??/") || trimmed.startsWith("\\\\")) {
    return { ok: false, error: "Network share paths cannot be opened here." };
  }
  if (process.platform === "win32" && !/^[A-Za-z]:[\\/]/.test(trimmed)) {
    return { ok: false, error: "An absolute local drive folder path is required." };
  }
  if (!path.isAbsolute(trimmed)) {
    return { ok: false, error: "An absolute local folder path is required." };
  }
  const stripTrailingSlashes = (p) => {
    if (/^[A-Za-z]:[\\/]+$/.test(p)) return p.slice(0, 3);
    if (/^\/+$/.test(p)) return "/";
    return p.replace(/[\\/]+$/, "");
  };
  const stripped = stripTrailingSlashes(trimmed);
  let lstat;
  try {
    lstat = fs.lstatSync(stripped);
  } catch {
    return { ok: false, error: "That folder does not exist." };
  }
  if (lstat.isSymbolicLink() || !lstat.isDirectory()) {
    return { ok: false, error: "Only an existing local folder can be opened." };
  }
  // C17-C15: walk every ancestor up to root and reject symlinks/junctions
  // (exempting OS-standard POSIX symlinks /var, /tmp, /etc).
  let anc = stripTrailingSlashes(path.dirname(stripped));
  for (let depth = 0; depth < 64; depth += 1) {
    if (!anc || !path.isAbsolute(anc)) break;
    const nextAnc = stripTrailingSlashes(path.dirname(anc));
    try {
      const ancStat = fs.lstatSync(anc);
      const isPosixOsLink =
        process.platform !== "win32" && (anc === "/var" || anc === "/tmp" || anc === "/etc");
      if (ancStat.isSymbolicLink() && !isPosixOsLink) {
        return { ok: false, error: "Only an existing local folder can be opened." };
      }
    } catch {
      return { ok: false, error: "That folder could not be verified." };
    }
    if (!nextAnc || nextAnc === anc) break;
    anc = nextAnc;
  }
  let real;
  try {
    real =
      typeof fs.realpathSync.native === "function"
        ? fs.realpathSync.native(stripped)
        : fs.realpathSync(stripped);
    if (!fs.statSync(real).isDirectory()) {
      return { ok: false, error: "Only an existing local folder can be opened." };
    }
  } catch {
    return { ok: false, error: "That folder could not be verified." };
  }
  const realNative = (v) => {
    try {
      return typeof fs.realpathSync.native === "function"
        ? fs.realpathSync.native(v)
        : fs.realpathSync(v);
    } catch {
      return path.resolve(v);
    }
  };
  const cmp = (v) => {
    const clean = stripTrailingSlashes(path.resolve(v));
    return process.platform === "win32" ? clean.toLowerCase() : clean;
  };
  const cmpTargets = new Set([cmp(real), cmp(stripped)]);
  if (typeof isProtectedStatePath === "function") {
    if (isProtectedStatePath(real, stateHome) || isProtectedStatePath(stripped, stateHome)) {
      return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
    }
  }
  // C17-C15: reject stateHome itself, userDataDir itself, stateHome/logs,
  // userDataDir/logs, and (when standalone) all protected state subdirectories.
  const homes = new Set();
  if (stateHome) {
    homes.add(path.resolve(stateHome));
    homes.add(realNative(stateHome));
  }
  const userDataDirs = new Set();
  for (const h of homes) {
    const parentDir = path.dirname(h);
    if (path.basename(parentDir).toLowerCase() === "iron jarvis") {
      userDataDirs.add(path.resolve(parentDir));
      userDataDirs.add(realNative(parentDir));
    }
  }
  try {
    if (typeof app !== "undefined" && app && typeof app.getPath === "function") {
      const ud = app.getPath("userData");
      if (ud) {
        userDataDirs.add(path.resolve(ud));
        userDataDirs.add(realNative(ud));
      }
    }
  } catch {
    /* ignore */
  }
  for (const h of homes) {
    const cmpH = cmp(h);
    if (cmpTargets.has(cmpH)) {
      return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
    }
    const logsDirs = new Set([path.join(h, "logs"), realNative(path.join(h, "logs"))]);
    for (const ld of logsDirs) {
      const cmpL = cmp(ld);
      for (const ct of cmpTargets) {
        if (ct === cmpL || ct.startsWith(cmpL + path.sep)) {
          return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
        }
      }
    }
  }
  for (const ud of userDataDirs) {
    const cmpU = cmp(ud);
    if (cmpTargets.has(cmpU)) {
      return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
    }
    for (const udEntry of [
      "Local Storage",
      "Session Storage",
      "Network",
      "IndexedDB",
      "Cookies",
      "Preferences",
      "Local State",
      "logs",
    ]) {
      const udDirs = new Set([path.join(ud, udEntry), realNative(path.join(ud, udEntry))]);
      for (const ld of udDirs) {
        const cmpL = cmp(ld);
        for (const ct of cmpTargets) {
          if (ct === cmpL || ct.startsWith(cmpL + path.sep)) {
            return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
          }
        }
      }
    }
  }
  if (typeof isProtectedStatePath !== "function" && stateHome) {
    try {
      for (const dirName of ["secrets", "browser", "jarvis-browser", "undo", "backups", "terminals-mcp", "hosted", "phone", "shell-logs", "terminals-scrollback", "trash", "bridge", "mcp-packages", "kept-results", "handed-over", "logs"]) {
        const dirs = new Set([realNative(path.join(stateHome, dirName))]);
        for (const h of homes) dirs.add(path.join(h, dirName));
        for (const protectedDir of dirs) {
          const cmpS = cmp(protectedDir);
          for (const ct of cmpTargets) {
            if (ct === cmpS || ct.startsWith(cmpS + path.sep)) {
              return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
            }
          }
        }
      }
      for (const h of homes) {
        const siblingProxy = path.join(path.dirname(h), ".iron-proxy");
        for (const sp of new Set([path.resolve(siblingProxy), realNative(siblingProxy)])) {
          const cmpS = cmp(sp);
          for (const ct of cmpTargets) {
            if (ct === cmpS || ct.startsWith(cmpS + path.sep)) {
              return { ok: false, error: "Protected Iron Jarvis folders cannot be opened from here." };
            }
          }
        }
      }
    } catch {
      /* continue */
    }
  }
  return { ok: true, path: real };
}

function openVerifiedFolder(rawPath) {
  const check = validateOpenFolderPath(rawPath, codeHostHome());
  if (!check.ok) return Promise.resolve({ ok: false, path: "", error: check.error });
  return shell.openPath(check.path).then(
    (err) => (err ? { ok: false, path: check.path, error: String(err) } : { ok: true, path: check.path }),
    (e) => ({ ok: false, path: check.path, error: String((e && e.message) || e) })
  );
}

// Main-process errors went to the console ONLY — and a Start-Menu launch has
// no console, so every console.error/warn in this file was written NOWHERE in
// the packaged app (v1.226.0, F-E-6). Same sink as the children get:
// userData/logs/desktop.log, plus the console for a dev run.
function desktopLog(level, ...args) {
  try {
    (level === "warn" ? console.warn : console.error)(...args);
  } catch {
    /* console may be gone */
  }
  try {
    const text = args
      .map((a) => {
        if (a instanceof Error) return a.stack || a.message;
        if (typeof a === "string") return a;
        try {
          return JSON.stringify(a);
        } catch {
          return String(a);
        }
      })
      .join(" ");
    const safe = redactSecrets(text, authToken ? [authToken] : []);
    fileLogger("desktop")(`${new Date().toISOString()} [${level}] ${safe}\n`);
  } catch {
    /* never throw from a logger */
  }
}

//: v1.499.x review: a log line never carries the install token. A failed
//: event socket prints `ws://127.0.0.1:8787/events?token=<hex>` to the console
//: (renderer.log), and the logs are what the user attaches to a bug report.
//: Masks `?token=`/`&token=` values, a `Bearer` value, and any of `secrets`
//: (16+ characters) wherever it appears. Pure (pinned under node).
function redactSecrets(text, secrets) {
  let out = String(text == null ? "" : text)
    .replace(/([?&]token=)[^&\s'"]+/gi, "$1***")
    .replace(/(\bBearer\s+)[^\s'",;]+/gi, "$1***");
  for (const s of secrets || []) {
    if (typeof s === "string" && s.length >= 16) out = out.split(s).join("***");
  }
  return out;
}

// --- Child process helpers ----------------------------------------------

function spawnChild(label, command, args, cwd, extraEnv, useShell = true) {
  const child = spawn(command, args, {
    cwd,
    // Dev resolves uv/pnpm via cmd.exe (shell:true); packaged spawns the frozen
    // exe and Electron's node binary directly (shell:false).
    shell: useShell,
    // P1-9: on Linux/macOS run children in their own process group so killChild
    // can signal the whole tree (-pid) and never leave orphan sub-processes.
    detached: process.platform !== "win32",
    windowsHide: true,
    env: { ...process.env, ...(extraEnv || {}) },
  });

  const toFile = fileLogger(label);
  const safeLog = (raw) => {
    const str = String(raw == null ? "" : raw);
    const secrets = typeof authToken === "string" && authToken ? [authToken] : [];
    if (typeof redactSecrets === "function") return redactSecrets(str, secrets);
    let out = str
      .replace(/([?&]token=)[^&\s'"]+/gi, "$1***")
      .replace(/(\bBearer\s+)[^\s'",;]+/gi, "$1***");
    for (const sec of secrets) {
      if (sec.length >= 16) out = out.split(sec).join("***");
    }
    return out;
  };
  // Every chunk carries an ISO time (v1.229.0, audit D5): a crash at 2am and
  // a kill at 9am used to be indistinguishable in the file — neither the
  // child's lines nor the supervisor's exit line said WHEN.
  const stamped = (d) => `${new Date().toISOString()} ${safeLog(d)}`;
  if (child.stdout) {
    child.stdout.on("data", (d) => {
      process.stdout.write(`[${label}] ${safeLog(d)}`);
      toFile(stamped(d));
    });
  }
  if (child.stderr) {
    child.stderr.on("data", (d) => {
      process.stderr.write(`[${label}] ${safeLog(d)}`);
      toFile(stamped(d));
    });
  }
  child.on("error", (err) => {
    // With shell:true the inner command (uv/pnpm) won't raise ENOENT here —
    // that's covered by the preflight check below. This catches shell failures.
    const msg = safeLog(err && err.message);
    desktopLog("error", `[${label}] spawn error:`, msg);
    toFile(`[main] spawn error: ${msg}\n`);
  });
  child.on("exit", (code, signal) => {
    console.log(`[${label}] exited (code=${code}, signal=${signal}, pid=${child.pid})`);
    toFile(`[main] ${new Date().toISOString()} exited (code=${code}, signal=${signal}, pid=${child.pid})\n`);
  });

  const startedCmd = safeLog(`${command} ${args.join(" ")}`);
  console.log(`[${label}] started pid=${child.pid}: ${startedCmd} (cwd=${cwd})`);
  toFile(`[main] ${new Date().toISOString()} started pid=${child.pid}: ${startedCmd}\n`);
  return child;
}

// --- Crash supervisor -----------------------------------------------------
// A daemon that dies at 2am while hidden in the tray must NOT stay dead with
// the tray still claiming "running" — schedules/webhooks would be silently off
// until a manual relaunch. Unexpected exits restart with backoff; repeated
// fast crashes surface a notification instead of looping forever silently.

const RESTART_BACKOFF_MS = [1000, 5000, 15000, 60000];
// The ladder has a CEILING (v1.229.0, audit D1): a child that dies within
// FAST_DEATH_MS of its spawn FAST_DEATHS_TO_VERIFY times in a row is checked
// against the install manifest first (a half-applied update → the Repair
// dialog, not a 60 s loop forever); a clean install that still cannot keep
// its child alive stops after RESTART_CAP_MAX restarts in RESTART_CAP_WINDOW_MS,
// says so once, and hands the user a tray "Restart Iron Jarvis" item.
const FAST_DEATH_MS = 3000;
const FAST_DEATHS_TO_VERIFY = 3;
const RESTART_CAP_MAX = 10;
const RESTART_CAP_WINDOW_MS = 15 * 60 * 1000;
// A child that dies every six minutes ran "healthy" by the ladder's 5-minute
// rule, so its counter reset before every increment and it was restarted
// forever with no toast (audit D3): a second window counts deaths in a day.
const DEATHS_DAY_MS = 24 * 60 * 60 * 1000;
const DEATHS_DAY_TOAST_AT = 3;
const _services = {}; // label -> { spawnFn, restarts, lastStart, fastDeaths, restartTimes, deaths, capped, restartTimer, restartSeq, lastExit, damaged, cappedCrashes, cappedWindowMin, stalled }

// Tray tooltip truth (audit D4): notifyCrashLoop/notifyWatchdogExhausted
// wrote "restarting repeatedly" and nothing ever wrote "running" back. Each
// warning marks its service degraded; the tooltip returns to "running" only
// when NO service is degraded (a healthy daemon must not clear a dashboard
// that is still looping).
const _trayDegraded = new Set();
function markTrayDegraded(label, text) {
  _trayDegraded.add(label);
  try {
    if (tray) tray.setToolTip(text);
  } catch {
    /* tray may be gone */
  }
}
function markTrayHealthy(label) {
  if (!_trayDegraded.delete(label) || _trayDegraded.size) return;
  try {
    if (tray) tray.setToolTip("Iron Jarvis — running");
  } catch {
    /* tray may be gone */
  }
}

function startService(label, spawnFn) {
  const rec = _services[label] || (_services[label] = { restarts: 0, lastStart: 0 });
  rec.spawnFn = spawnFn;
  rec.lastStart = Date.now();
  rec.adopted = false; // a child of our own is (being) started
  // v1.312.0 review: `stalled` describes the CHILD the watchdog gave up on.
  // A new spawn (the exit ladder respawning a stalled daemon that died on its
  // own, or any restart) is not that child — left set, the banner said
  // "automatic restarts are paused" over a daemon that WAS being restarted,
  // and its Restart button would have killed the booting child.
  if (rec.stalled) {
    rec.stalled = false;
    try {
      refreshTrayMenu();
    } catch {
      /* the tray may not exist yet at first boot */
    }
  }
  const child = spawnFn();
  if (label === "daemon") {
    daemonProc = child;
    // C3-C8: do NOT write daemon-pid.json on spawn; wait until readiness is
    // confirmed (recordReadyLinuxDaemonPid) so an exit-75 child never clobbers
    // a live adopted AppImage daemon's recorded PID.
  } else if (label === "dashboard") {
    dashboardProc = child;
    armDashboardReload(); // a window on the error page gets this spawn's answer (audit D1)
  }
  // The ladder hooks "close", not "exit" (v1.226.0, F-E-3): a spawn that FAILS
  // (ENOENT — AV quarantined the frozen exe right after killing the daemon)
  // emits error + close and never exit, so the old hook silently disarmed on
  // that first restart and the app stayed dead with the tray saying running.
  // close fires after a normal exit too; `gone` keeps the error-path fallback
  // from counting the same death twice.
  let gone = false;
  const onGone = (code) => {
    if (gone) return;
    gone = true;
    if (shuttingDown || isQuitting) return; // expected teardown
    // v1.249.0 (R-04): Windows taking the machine down is a normal close —
    // never a crash, never a respawn into a dying session.
    if (windowsSessionEnding) {
      fileLogger(label)(`[main] ${new Date().toISOString()} ended because Windows is shutting down — not restarting\n`);
      return;
    }
    if (isWindowsShutdownExit(code)) {
      // The exit code alone is not proof. Wait out the grace window: if this
      // process is still here, Windows was NOT shutting down and the service
      // comes back — without either outcome counting as a crash.
      fileLogger(label)(`[main] ${new Date().toISOString()} exit ${code} looks like a Windows shutdown — deciding in ${WINDOWS_SHUTDOWN_GRACE_MS}ms\n`);
      setTimeout(() => {
        if (shuttingDown || isQuitting || windowsSessionEnding) return;
        startService(label, rec.spawnFn);
      }, WINDOWS_SHUTDOWN_GRACE_MS);
      return;
    }
    // Contract C2 (v1.226.0, F-E-2): serve exits 75 when an Iron Jarvis daemon
    // ALREADY listens on the port — it attached, it did not start. That is not
    // a crash: restarting it looped forever against a stale daemon (13 spawns
    // in 10 minutes and a false "keeps crashing" toast).
    if (label === "daemon" && code === 75) {
      adoptOrReplaceExistingDaemon(rec);
      return;
    }
    const now = Date.now();
    if (rec.manualRestart) {
      // The tray's "Restart Iron Jarvis" killed it on purpose: respawn at
      // once, counters already reset, nothing counted as a crash.
      rec.manualRestart = false;
      fileLogger(label)(`[main] ${new Date(now).toISOString()} restarting on request\n`);
      startService(label, rec.spawnFn);
      return;
    }
    // v1.312.0: the exit code of the last UNEXPECTED death, for the window's
    // offline banner (`shellState().services`). Shutdown exits, exit 75 and a
    // requested restart returned above — none of them is a crash.
    rec.lastExit = code === undefined ? null : code;
    const uptime = now - rec.lastStart;
    if (uptime > 5 * 60 * 1000) {
      rec.restarts = 0; // ran healthy — reset the ladder
      rec.swept = false;
      markTrayHealthy(label); // audit D4: it ran, so the tooltip stops saying "repeatedly"
    }
    rec.restarts += 1;
    rec.fastDeaths = uptime < FAST_DEATH_MS ? (rec.fastDeaths || 0) + 1 : 0;
    rec.deaths = (rec.deaths || []).filter((t) => now - t < DEATHS_DAY_MS);
    rec.deaths.push(now);
    if (rec.fastDeaths === FAST_DEATHS_TO_VERIFY) {
      // Three deaths within seconds of spawn: is the install whole? (audit D1)
      const integrityResult = verifyInstallIntegrity();
      if (!integrityResult.ok) {
        fileLogger(label)(`[main] ${new Date(now).toISOString()} died ${rec.fastDeaths}x within ${FAST_DEATH_MS}ms of spawn and the install is damaged — offering repair\n`);
        // v1.312.0: reported to the window, but DEFENSIVE only — the repair
        // dialog below is modal (showMessageBoxSync) and quits on every
        // button, so no page normally gets to read it.
        rec.damaged = true;
        handleCorruptInstall(integrityResult);
        return;
      }
      fileLogger(label)(`[main] ${new Date(now).toISOString()} died ${rec.fastDeaths}x within ${FAST_DEATH_MS}ms of spawn; install verified intact (${integrityResult.checked} files)\n`);
    }
    rec.restartTimes = (rec.restartTimes || []).filter((t) => now - t < RESTART_CAP_WINDOW_MS);
    if (rec.restartTimes.length >= RESTART_CAP_MAX) {
      rec.capped = true;
      const minutes = Math.round(RESTART_CAP_WINDOW_MS / 60000);
      // v1.312.0: the numbers the toast below says, kept for the window's
      // banner. Never rec.restarts: that resets after any run over 5 minutes
      // while this window counts on, so it could say "stopped after 2 crashes".
      rec.cappedCrashes = rec.restartTimes.length;
      rec.cappedWindowMin = minutes;
      desktopLog("error", `[${label}] ${rec.restartTimes.length} restarts in ${minutes} minutes — giving up; use the tray's "Restart Iron Jarvis"`);
      fileLogger(label)(`[main] ${new Date(now).toISOString()} ${rec.restartTimes.length} restarts in ${minutes} minutes — giving up; use the tray's "Restart Iron Jarvis"\n`);
      notifyCrashLoop(label, (who) => `${who} crashed ${rec.restartTimes.length} times in ${minutes} minutes and is no longer being restarted. Use the tray's "Restart Iron Jarvis" to try again.`);
      refreshTrayMenu(); // adds the "Restart Iron Jarvis" item
      return;
    }
    rec.restartTimes.push(now);
    const delay = RESTART_BACKOFF_MS[Math.min(rec.restarts - 1, RESTART_BACKOFF_MS.length - 1)];
    desktopLog("error", `[${label}] unexpected exit — restart #${rec.restarts} in ${delay}ms`);
    fileLogger(label)(`[main] ${new Date(now).toISOString()} unexpected exit — restart #${rec.restarts} in ${delay}ms\n`);
    if (rec.restarts === 3) notifyCrashLoop(label);
    else if (rec.deaths.length === DEATHS_DAY_TOAST_AT) {
      notifyCrashLoop(label, (who) => `${who} has crashed ${rec.deaths.length} times in the last 24 hours and is being restarted each time. Logs: ${path.join(userDataDir || "", "logs")}`);
    }
    // The handle lives on the record (review of D1): the tray "Restart Iron
    // Jarvis" spawns a dead child at once and must cancel this pending spawn,
    // or two dashboards race for :8788 and the ladder supervises the loser.
    const seq = (rec.restartSeq = (rec.restartSeq || 0) + 1);
    rec.restartTimer = setTimeout(() => {
      if (rec.restartSeq !== seq) return; // superseded by a tray Restart
      rec.restartTimer = null;
      if (!shuttingDown && !isQuitting) startService(label, rec.spawnFn);
    }, delay);
  };
  child.on("close", (code) => onGone(code));
  child.on("error", () => {
    // Fallback should close never arrive for a failed spawn. Only once the
    // child is really dead: an error while it runs (a kill() failure) is not
    // an exit.
    setTimeout(() => {
      if (child.exitCode !== null || child.signalCode !== null) onGone(child.exitCode);
    }, 1000);
  });
  return child;
}

// Tray "Restart Iron Jarvis" (audit D1): resets every ladder counter, respawns
// a capped child, and restarts a live one on purpose (manualRestart keeps
// the ladder from counting that kill as a crash).
function restartServicesFromTray() {
  for (const [label, rec] of Object.entries(_services)) {
    if (!rec.spawnFn) continue;
    rec.restarts = 0;
    rec.fastDeaths = 0;
    rec.restartTimes = [];
    rec.capped = false;
    rec.stalled = false;
    rec.swept = false;
    rec.restartSeq = (rec.restartSeq || 0) + 1; // a backoff still pending: we spawn now instead
    if (rec.restartTimer) clearTimeout(rec.restartTimer);
    rec.restartTimer = null;
    markTrayHealthy(label);
    const child = label === "daemon" ? daemonProc : dashboardProc;
    const alive = !!child && child.exitCode === null && child.signalCode === null;
    if (alive) {
      rec.manualRestart = true;
      killChild(child, label, "restart"); // onGone respawns at once
    } else if (!rec.adopted) {
      startService(label, rec.spawnFn);
    }
  }
  // v1.312.0: the user asked for a fresh start, so the watchdog's breaker
  // (which also offers this item) starts over too — or a daemon that stalls
  // again would never be killed and restarted.
  _dwKills = [];
  _dwBreakerTripped = false;
  refreshTrayMenu();
}

// The window's "Restart Iron Jarvis" (v1.312.0, wave 4
// desktop-offline-banner-lies-when-capped): the DAEMON's ladder only. It must
// never reuse restartServicesFromTray, which also kills and respawns a live
// dashboard — the very page the user pressed the button on would reload under
// them. Same steps as the tray for the one record: reset the counters, cancel a
// pending backoff (or two daemons race for :8787), respawn a dead or capped
// daemon, restart a live one on purpose. Returns true when it started a
// (re)spawn, false when there is nothing here to restart (no record yet, or an
// adopted daemon the watchdog owns) — and then it changes NOTHING (review
// round): clearing `capped` first used to drop the tray's Restart item that
// the banner's "could not restart" note then sent the user to.
// It also clears the watchdog's breaker: the button is offered for a daemon
// that is up but stopped answering (`stalled`) too, and a breaker left open
// would never kill the next hang.
function restartDaemonFromShell(why) {
  const rec = _services.daemon;
  if (!rec || !rec.spawnFn) return false;
  const alive = !!daemonProc && daemonProc.exitCode === null && daemonProc.signalCode === null;
  if (!alive && rec.adopted) return false;
  rec.restarts = 0;
  rec.fastDeaths = 0;
  rec.restartTimes = [];
  rec.capped = false;
  rec.stalled = false;
  rec.swept = false;
  rec.damaged = false; // the next verdict comes from the next deaths, if any
  rec.cappedCrashes = null;
  rec.cappedWindowMin = null;
  rec.restartSeq = (rec.restartSeq || 0) + 1; // a backoff still pending: we spawn now instead
  if (rec.restartTimer) clearTimeout(rec.restartTimer);
  rec.restartTimer = null;
  _dwKills = [];
  _dwBreakerTripped = false;
  markTrayHealthy("daemon");
  fileLogger("daemon")(`[main] ${new Date().toISOString()} restarting ${why || "on request from the window"}\n`);
  if (alive) {
    rec.manualRestart = true;
    killChild(daemonProc, "daemon", "restart"); // onGone respawns at once
  } else {
    startService("daemon", rec.spawnFn);
  }
  refreshTrayMenu(); // the tray's Restart item goes once nothing is capped or stalled
  return true;
}

// How long a tidy restart waits for Iron Jarvis to stop by itself before it is
// stopped by force (still a restart the user asked for, never a crash).
const TIDY_RESTART_KILL_MS = 20000;

// Settings › Maintenance's "Restart Iron Jarvis" (v1.433.0, A8). The page used
// to post /shutdown with no body — the daemon's QUIT — and the supervisor then
// counted that exit as a crash (the 10-in-15-minutes cap, "has crashed N times"
// toasts, the offline banner's last exit). Now the shell does it: it marks the
// exit as asked for FIRST (`manualRestart`, read by onGone, which then respawns
// at once and counts nothing), then posts `{"restart": true}`, which keeps the
// code host and its coding tools running for the next Iron Jarvis to carry on.
// `opts.stopping`: the daemon is already stopping itself (a restore from a
// backup answers, then stops) — mark it, post nothing. A daemon that has not
// gone after TIDY_RESTART_KILL_MS is stopped by force, still as a restart.
// A dead (or capped) daemon has nothing to stop: that is the window's own
// restart. An ADOPTED daemon (exit 75) is restarted by restartAdoptedDaemonTidy.
// Returns true when a restart is under way, false when there is nothing here
// to restart (no record).
function restartDaemonTidy(opts) {
  const rec = _services.daemon;
  if (!rec || !rec.spawnFn) return false;
  const child = daemonProc;
  const alive = !!child && child.exitCode === null && child.signalCode === null;
  const stopping = !!(opts && opts.stopping === true);
  if (!alive && rec.adopted) return restartAdoptedDaemonTidy(rec, stopping);
  if (!alive) return restartDaemonFromShell("on request from Settings");
  rec.manualRestart = true; // BEFORE the request: the exit can come at once
  rec.restartSeq = (rec.restartSeq || 0) + 1; // a backoff still pending never spawns a second daemon
  if (rec.restartTimer) clearTimeout(rec.restartTimer);
  rec.restartTimer = null;
  // v1.433.0 review: a fresh start, like the tray's and the window's Restart
  // (restartDaemonFromShell) — the crash ladder and the watchdog's breaker
  // start over, or one more crash after it hit the cap and a daemon that
  // stalled again was never killed.
  rec.restarts = 0;
  rec.fastDeaths = 0;
  rec.restartTimes = [];
  rec.capped = false;
  rec.stalled = false;
  rec.swept = false;
  rec.damaged = false;
  rec.cappedCrashes = null;
  rec.cappedWindowMin = null;
  _dwKills = [];
  _dwBreakerTripped = false;
  markTrayHealthy("daemon");
  fileLogger("daemon")(
    `[main] ${new Date().toISOString()} restarting tidily on request from Settings${stopping ? " (it is already stopping)" : ""}\n`
  );
  refreshTrayMenu();
  if (!stopping && !postDaemonShutdown({ restart: true })) {
    killChild(child, "daemon", "restart"); // onGone respawns at once
    return true;
  }
  setTimeout(() => {
    if (child.exitCode === null && child.signalCode === null) {
      fileLogger("daemon")(
        `[main] ${new Date().toISOString()} did not stop within ${TIDY_RESTART_KILL_MS}ms of a restart — stopping it\n`
      );
      killChild(child, "daemon", "restart");
    }
  }, TIDY_RESTART_KILL_MS);
  return true;
}

// v1.433.0 review: Settings' restart of an ADOPTED daemon (exit 75: one of ours
// already held the port, so no child of ours runs and nothing here watches its
// exit). It used to be refused ("Quit Iron Jarvis from the tray menu…") where
// the old plain /shutdown had brought it back through the watchdog ~90 s
// later. Now: ask it to stop as a restart (the code host keeps its coding
// tools), wait for its PORT to be free, then start our own — the watchdog's
// own step for an adopted daemon that went away. The port, not /health: a
// wedged daemon answers nothing and still holds it, and our daemon would then
// exit 1 on the held port and the ladder loop. A port still held after
// TIDY_RESTART_KILL_MS is swept first, sparing the code host, as the watchdog
// sweeps a wedged adopted daemon (one that closed its port and is still
// finishing its stop is waited for by the new daemon's home lock). One at a
// time: a second press while it runs changes nothing. `stopping`: it is
// already stopping itself (a restore).
function restartAdoptedDaemonTidy(rec, stopping) {
  if (rec.adoptedRestartInFlight) return true;
  rec.adoptedRestartInFlight = true;
  fileLogger("daemon")(
    `[main] ${new Date().toISOString()} restarting the adopted daemon tidily on request from Settings${stopping ? " (it is already stopping)" : ""}\n`
  );
  if (!stopping) postDaemonShutdown({ restart: true });
  Promise.resolve(waitForDaemonPortFree(TIDY_RESTART_KILL_MS))
    .catch(() => false)
    .then((free) => {
      rec.adoptedRestartInFlight = false;
      if (shuttingDown || isQuitting) return;
      if (!rec.adopted) return; // the watchdog already started our own
      rec.adopted = false;
      if (!free) sweepOrphanDaemons({ spareCodeHost: true });
      startService("daemon", rec.spawnFn);
    });
  return true;
}

// True while something LISTENS on the daemon's port (v1.433.0 review). A
// listen probe, not a connect: on Windows a connect to a closed loopback port
// takes about two seconds to be refused; a listen answers at once
// (EADDRINUSE, or EACCES on Windows when a dual-stack daemon holds the port
// with SO_EXCLUSIVEADDRUSE — C4-4C-1). Any other error is "not known" and
// reads as free, so a guess never sweeps.
function daemonPortHeld() {
  return new Promise((resolve) => {
    let srv;
    try {
      srv = net.createServer();
    } catch {
      resolve(false);
      return;
    }
    srv.once(
      "error",
      (err) =>
        resolve(
          !!err &&
            (err.code === "EADDRINUSE" ||
              (process.platform === "win32" && err.code === "EACCES"))
        )
    );
    try {
      srv.listen({ host: "127.0.0.1", port: DAEMON_PORT, exclusive: true }, () => {
        srv.close(() => resolve(false));
      });
    } catch {
      resolve(false);
    }
  });
}

// Poll until the daemon's port is free (true) or the budget runs out (false).
function waitForDaemonPortFree(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve) => {
    const poll = () => {
      daemonPortHeld().then((held) => {
        if (!held) return resolve(true);
        if (Date.now() >= deadline) return resolve(false);
        setTimeout(poll, 250);
      });
    };
    poll();
  });
}

// v1.358.0 (G30): a tooltip or a toast names what the user knows, never the
// code's label. The labels "daemon" / "dashboard" stay ids (logs, the services
// map, killChild reasons); the program the window talks to is "Iron Jarvis"
// (VOCABULARY.md) and the window's own server is "the Iron Jarvis dashboard"
// (classifyStartupFailure's words). The table lives INSIDE this function on
// purpose: the node harnesses lift it by name (fnSource), so a top-level
// helper would be undefined there. A caller's body may be a function of the
// subject (`(who) => …`) so the words are written once, here.
function notifyCrashLoop(label, body) {
  const logsDir = path.join(userDataDir || "", "logs");
  const rec = _services[label];
  const who = label === "dashboard" ? "The Iron Jarvis dashboard" : "Iron Jarvis";
  const tip = label === "dashboard" ? "Iron Jarvis — the dashboard" : "Iron Jarvis";
  markTrayDegraded(
    label,
    rec && rec.capped
      ? `${tip} stopped (crashed too often; Restart from the tray)`
      : `${tip} is restarting repeatedly (check logs)`
  );
  const text = typeof body === "function" ? body(who) : body;
  try {
    new Notification({
      title: "Iron Jarvis — problem",
      body: text || `${who} keeps crashing and is being restarted. Logs: ${logsDir}`,
    }).show();
  } catch {
    /* notifications unavailable */
  }
}

// Exit 75 (contract C2 as amended, v1.226.0): an Iron Jarvis daemon already
// owns the port. "Ours" is decided by the OWNERSHIP PROBE — never by version
// alone, because a same-version dev daemon (no token) would have been adopted
// silently: the wrong HOME on screen, then killed by our Quit.
//   ours + our version      → adopt it: the user keeps working, no restart storm.
//   ours + another version  → a stale orphan of THIS install (after an update):
//                             sweep our image name and restart ONCE; a second
//                             75 after the sweep means we could not kill it.
//   not ours                → say so once (port + version); no restart, no sweep.
let _daemonClaimedThisSession = false; // we adopted or swept a daemon: it is ours to sweep on Quit

const OWNERSHIP_RETRY_MS = 2000;
const OWNERSHIP_MAX_TRIES = 3;

function adoptOrReplaceExistingDaemon(rec, attempt = 1) {
  Promise.all([
    probeDaemonHealth(DAEMON_WATCHDOG_PROBE_TIMEOUT_MS),
    probeDaemonOwnership(DAEMON_WATCHDOG_PROBE_TIMEOUT_MS),
  ]).then(([health, owner]) => {
    if (shuttingDown || isQuitting) return;
    const appVersion = app.getVersion();
    const found = health ? `v${health.version}` : "no /health answer";
    if (owner === "unknown") {
      // Not proven either way (review S3). Re-run the decision shortly; the
      // boot gate is doing the same. foreignNotified is NEVER latched here —
      // an unverifiable daemon is not a foreign one.
      if (attempt < OWNERSHIP_MAX_TRIES) {
        fileLogger("daemon")(`[main] could not verify who owns port ${DAEMON_PORT} (${found}) — retrying (${attempt}/${OWNERSHIP_MAX_TRIES})\n`);
        setTimeout(() => adoptOrReplaceExistingDaemon(rec, attempt + 1), OWNERSHIP_RETRY_MS);
        return;
      }
      if (!health) {
        // Nothing answers on the port any more — whoever held it is gone.
        // Start our own (no sweep: nothing was proven ours); a still-held
        // port comes back as another 75 or a 1 and is decided again.
        desktopLog("warn", `[daemon] port ${DAEMON_PORT} went quiet after exit 75 — starting our own daemon`);
        fileLogger("daemon")(`[main] port ${DAEMON_PORT} went quiet after exit 75 — starting our own daemon\n`);
        startService("daemon", rec.spawnFn);
        return;
      }
      desktopLog("error", `[daemon] could not verify who owns port ${DAEMON_PORT} (${found}) after ${OWNERSHIP_MAX_TRIES} tries — not adopting, not restarting`);
      fileLogger("daemon")(`[main] could not verify who owns port ${DAEMON_PORT} (${found}) after ${OWNERSHIP_MAX_TRIES} tries — not adopting, not restarting\n`);
      return;
    }
    if (owner === "foreign") {
      desktopLog("error", `[daemon] port ${DAEMON_PORT} is held by an Iron Jarvis daemon that is not ours (${found}) — not adopting, not restarting`);
      fileLogger("daemon")(`[main] port ${DAEMON_PORT} is held by an Iron Jarvis daemon that is not ours (${found}) — not adopting, not restarting\n`);
      if (!rec.foreignNotified) {
        rec.foreignNotified = true;
        notifyForeignDaemon(found);
      }
      return;
    }
    if (health && health.version === appVersion) {
      rec.adopted = true;
      rec.restarts = 0;
      rec.swept = false;
      _daemonClaimedThisSession = true;
      desktopLog("warn", `[daemon] adopted an existing daemon (v${health.version}) on port ${DAEMON_PORT}`);
      fileLogger("daemon")(`[main] adopted an existing daemon (v${health.version}) on port ${DAEMON_PORT}\n`);
      try {
        if (tray) tray.setToolTip("Iron Jarvis — running");
      } catch {
        /* tray may be gone */
      }
      return;
    }
    if (rec.swept) {
      desktopLog("error", `[daemon] port ${DAEMON_PORT} is still held by our stale daemon (${found}) after a sweep — not restarting again`);
      fileLogger("daemon")(`[main] port ${DAEMON_PORT} still held by our stale daemon (${found}) after a sweep — giving up\n`);
      if (!rec.foreignNotified) {
        rec.foreignNotified = true;
        notifyForeignDaemon(found);
      }
      return;
    }
    rec.swept = true;
    _daemonClaimedThisSession = true;
    desktopLog("warn", `[daemon] our stale daemon of another version (${found}; this app is v${appVersion}) holds port ${DAEMON_PORT} — sweeping orphans and restarting once`);
    fileLogger("daemon")(`[main] our stale daemon of another version (${found}; this app is v${appVersion}) holds port ${DAEMON_PORT} — sweeping orphans and restarting once\n`);
    sweepOrphanDaemons();
    startService("daemon", rec.spawnFn);
  });
}

// One GET, status only (null on any failure). Used by the ownership probe.
function httpStatus(apiPath, bearer, timeoutMs) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      resolve(v);
    };
    try {
      const req = http.get(
        `http://127.0.0.1:${DAEMON_PORT}${apiPath}`,
        { headers: { Authorization: `Bearer ${bearer}` } },
        (res) => {
          res.resume();
          finish(res.statusCode);
        }
      );
      req.on("error", () => finish(null));
      req.setTimeout(timeoutMs, () => req.destroy(new Error("status probe timeout")));
    } catch {
      finish(null);
    }
  });
}

// The OWNERSHIP PROBE (contract C2 as amended, v1.226.0): the daemon on the
// port is ours only if a token-guarded route answers 200 to OUR bearer AND
// refuses (401/403) a deliberately wrong one. A token-less dev daemon says 200
// to both → not ours. A stale orphan of this install shares token.txt → ours.
// TRI-STATE (review S3): "ours" / "foreign" / "unknown". Foreign is PROVEN —
// 200 to both bearers, or our own bearer refused. Anything with a missing
// status (timeout, refused connection) is unknown: a transient 5s stall of one
// localhost request must not be read as "someone else's daemon". Never
// rejects; no token of our own means we cannot prove anything → unknown.
function probeDaemonOwnership(timeoutMs) {
  if (!authToken) return Promise.resolve("unknown");
  const refused = (s) => s === 401 || s === 403;
  return Promise.all([
    httpStatus("/diagnostics/reliability", authToken, timeoutMs),
    httpStatus("/diagnostics/reliability", "deliberately-wrong-token", timeoutMs),
  ])
    .then(([mine, wrong]) => {
      if (mine === 200 && refused(wrong)) return "ours";
      if (mine === 200 && wrong === 200) return "foreign";
      if (refused(mine)) return "foreign";
      return "unknown";
    })
    .catch(() => "unknown");
}

function notifyForeignDaemon(found) {
  try {
    if (tray) tray.setToolTip(`Iron Jarvis — another copy of Iron Jarvis (${found}) holds port ${DAEMON_PORT}`);
  } catch {
    /* tray may be gone */
  }
  try {
    new Notification({
      title: "Iron Jarvis — problem",
      body: `Another copy of Iron Jarvis (${found}) is using port ${DAEMON_PORT} and could not be replaced. Close it, then Quit and relaunch.`,
    }).show();
  } catch {
    /* notifications unavailable */
  }
}

// Resolve whether a command is on PATH (so we can show a friendly dialog
// instead of silently timing out when uv/pnpm aren't installed).
const SAFE_COMMAND_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
function commandExists(cmd) {
  if (typeof cmd !== "string" || !SAFE_COMMAND_NAME_RE.test(cmd)) {
    return Promise.resolve(false);
  }
  return new Promise((resolve) => {
    const probe = process.platform === "win32" ? "where" : "which";
    const child = spawn(probe, [cmd], { shell: false, windowsHide: true });
    child.on("error", () => resolve(false));
    child.on("exit", (code) => resolve(code === 0));
  });
}

const KILL_GRACE_MS = 2000;

function killChild(child, label, reason = "quit") {
  if (!child) return;
  // Already exited?
  if (child.exitCode !== null || child.signalCode !== null) return;
  const pid = child.pid;
  if (!pid) return;
  try {
    if (process.platform === "win32") {
      // SYNCHRONOUS: an auto-update must overwrite the running frozen daemon exe
      // (resources/daemon/ironjarvis.exe) — if we return before the process tree
      // dies, NSIS hits a file lock and CORRUPTS the upgrade. spawnSync blocks
      // until taskkill has force-terminated the tree. /T = tree, /F = force.
      // Watchdog kills use a tight 2.5s budget so a WMI stall under 100% CPU
      // cannot freeze Electron's main thread for 15-19s; if taskkill /T times
      // out or fails, fall back immediately to direct Win32 TerminateProcess
      // (child.kill / process.kill, no WMI) — the daemon's own KILL_ON_JOB_CLOSE
      // handles then reap its child tree in the kernel.
      const tkTimeout = reason === "watchdog" ? 2500 : 15000;
      const tk = spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], {
        windowsHide: true,
        timeout: tkTimeout,
      });
      const childExited = () => child.exitCode !== null || child.signalCode !== null;
      if (!tk || tk.error || tk.status !== 0) {
        const realHandle = typeof child._handle !== "undefined";
        const maxAttempts = realHandle ? 3 : 1;
        let directKilled = false;
        let survived = false;
        const alreadyNotFound = Boolean(tk && !tk.error && tk.status === 128 && childExited());
        for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
          if (childExited()) break;
          try {
            if (typeof child.kill === "function" && child.kill()) directKilled = true;
          } catch {
            /* fall through */
          }
          if (!childExited() && !alreadyNotFound) {
            try {
              process.kill(pid);
              directKilled = true;
            } catch {
              /* already exited */
            }
          }
          if (!realHandle || childExited()) break;
          if (typeof _sleepSyncMs === "function") _sleepSyncMs(40);
          let stillRunning = false;
          try {
            if (!childExited()) {
              process.kill(pid, 0);
              stillRunning = true;
            }
          } catch (probeErr) {
            stillRunning = Boolean(probeErr && probeErr.code === "EPERM" && !childExited());
          }
          if (!stillRunning) break;
          if (attempt === maxAttempts - 1) survived = true;
        }
        const why = (tk && tk.error && tk.error.message) || `status=${tk ? tk.status : "none"}`;
        desktopLog(
          "warn",
          `[${label}] taskkill /T did not finish cleanly (pid=${pid}, ${why}); direct terminate=${directKilled}`
        );
        if (survived) {
          desktopLog(
            "error",
            `[${label}] process pid=${pid} survived ${maxAttempts} termination retries (reason=${reason})`
          );
          fileLogger(label)(
            `[main] ${new Date().toISOString()} survived termination retries pid=${pid} reason=${reason}\n`
          );
        }
      }
    } else {
      // P1-9: children are spawned detached on Linux/macOS (pgid === pid), so
      // signal the entire process group (-pid) first with bounded SIGKILL fallback.
      let signaledGroup = false;
      try {
        process.kill(-pid, "SIGTERM");
        signaledGroup = true;
      } catch {
        try {
          child.kill("SIGTERM");
        } catch {
          /* already gone */
        }
      }
      const graceMs = typeof KILL_GRACE_MS === "number" ? KILL_GRACE_MS : 2000;
      const killTimer = setTimeout(() => {
        if (child.exitCode !== null || child.signalCode !== null) return;
        try {
          process.kill(signaledGroup ? -pid : pid, "SIGKILL");
        } catch {
          try {
            process.kill(pid, "SIGKILL");
          } catch {
            /* already exited */
          }
        }
      }, graceMs);
      if (killTimer && typeof killTimer.unref === "function") killTimer.unref();
      if (typeof child.once === "function") {
        child.once("exit", () => clearTimeout(killTimer));
      }
    }
    console.log(`[${label}] killed (pid=${pid}, reason=${reason})`);
    // The file used to show only "exited (code=1)" for a kill AND for a crash
    // (audit D5) — say which, and why, next to the child's own last lines.
    fileLogger(label)(`[main] ${new Date().toISOString()} killed pid=${pid} reason=${reason}\n`);
  } catch (err) {
    desktopLog("error", `[${label}] failed to kill (pid=${pid}):`, err.message);
  }
}

function shutdown(reason) {
  if (shuttingDown) return;
  shuttingDown = true;
  const why = typeof reason === "string" ? reason : "quit"; // process.on("exit") passes the code
  // C2-27: on Linux, detached children (both daemon and dashboard) rely on an
  // .unref()'d SIGKILL timer that never fires if app.quit()/exit terminates
  // immediately. Track live PIDs so we wait synchronously (treating zombies as
  // exited) and escalate any survivor to SIGKILL before returning.
  const linuxPids = [];
  if (process.platform === "linux") {
    for (const proc of [daemonProc, dashboardProc]) {
      if (
        proc &&
        proc.exitCode === null &&
        proc.signalCode === null &&
        Number.isInteger(proc.pid) &&
        proc.pid > 0 &&
        proc.pid !== process.pid &&
        !linuxPids.includes(proc.pid)
      ) {
        linuxPids.push(proc.pid);
      }
    }
  }
  killChild(daemonProc, "daemon", why);
  killChild(dashboardProc, "dashboard", why);
  if (process.platform === "linux" && linuxPids.length > 0 && typeof waitAndKillLinuxPidsSync === "function") {
    waitAndKillLinuxPidsSync(linuxPids);
  }
  // C3-C8: do NOT clear daemon-pid.json here; sweepOwnDaemonOnQuit() and
  // sweepOrphanDaemons() run AFTER shutdown() during quit/update and need the
  // recorded PID/root to locate AppImage orphans. They clear it once done.
}

// C4-4C-6: on SIGINT/SIGTERM, let app.quit() drive `before-quit` (graceful
// daemon stop -> quitCodeHost -> shutdown -> sweepOwnDaemonOnQuit ->
// clearLinuxDaemonPid) instead of calling shutdown() first (which set
// shuttingDown = true and caused before-quit to bail out immediately, leaving
// daemon-pid.json stale and an adopted Linux AppImage daemon unswept). If a
// second signal arrives while teardown is already in flight, fall back to
// immediate synchronous cleanup.
function handleTerminationSignal(sig) {
  isQuitting = true;
  if (!shuttingDown && !quitProcessed) {
    app.quit();
    return;
  }
  shutdown(sig);
  if (typeof disarmUpdaterForRestart === "function") {
    disarmUpdaterForRestart();
  } else {
    if (typeof _restartingApp !== "undefined") _restartingApp = true;
    if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
    try {
      if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
        _autoUpdater.autoInstallOnAppQuit = false;
      }
    } catch {
      /* updater gone */
    }
  }
  if (process.platform === "linux") {
    if (_daemonClaimedThisSession && typeof sweepOrphanDaemons === "function") {
      sweepOrphanDaemons();
    }
    if (typeof clearLinuxDaemonPid === "function") {
      clearLinuxDaemonPid();
    }
  }
  if (typeof app.exit === "function") app.exit(0);
  else app.quit();
}

// Ask the daemon to exit cleanly (POST /shutdown -> uvicorn SIGTERM -> lifespan
// shutdown) and wait briefly for the process to die. Resolves true when it
// exited by itself; false means the caller should force-kill. The auto-update
// path deliberately SKIPS this and calls shutdown() synchronously — NSIS needs
// the process tree dead before it returns.
// POST /shutdown, best-effort; true when the request was issued. A daemon that
// is not answering is covered by the caller's force-kill fallback.
// v1.433.0: `body` (optional) rides as JSON. `{restart: true}` is the daemon's
// own word for "I am coming straight back" (routes/system.py): the coding
// tools the code host runs keep running. No body is a QUIT, as before.
function postDaemonShutdown(body) {
  try {
    const data = body && typeof body === "object" ? JSON.stringify(body) : "";
    const headers = authToken ? { Authorization: `Bearer ${authToken}` } : {};
    if (data) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = Buffer.byteLength(data);
    }
    const req = http.request(
      {
        host: "127.0.0.1",
        port: DAEMON_PORT,
        path: "/shutdown",
        method: "POST",
        headers,
      },
      (res) => res.resume()
    );
    req.on("error", () => {
      /* daemon not answering — the force-kill fallback covers it */
    });
    req.setTimeout(1000, () => req.destroy(new Error("shutdown request timeout")));
    if (data) req.end(data);
    else req.end();
    return true;
  } catch {
    return false;
  }
}

// Poll /health until it stops answering (true) or the budget runs out (false).
function waitForDaemonPortClosed(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve) => {
    const poll = () => {
      probeDaemonHealth(1000).then((health) => {
        if (!health) return resolve(true);
        if (Date.now() >= deadline) return resolve(false);
        setTimeout(poll, 250);
      });
    };
    setTimeout(poll, 250);
  });
}

// Quit-time sweep (contract C2 as amended, v1.226.0): the sweep used to kill
// by image name, EVERY ironjarvis.exe on the machine — including a dev `uv run
// ironjarvis serve` (.venv/Scripts/ironjarvis.exe) on any port. It now ends
// only this app's own daemon folder's processes (v1.499.x), and still never
// blind: sweep only when this session adopted or swept a daemon (it is ours),
// or when /health still answers AND the ownership probe says ours. Resolves
// whether a sweep ran; never rejects.
let _quitOwnershipVerdict = null; // requestDaemonShutdown's answer, reused so Quit probes at most once

function sweepOwnDaemonOnQuit() {
  if (_daemonClaimedThisSession) {
    sweepOrphanDaemons();
    return Promise.resolve(true);
  }
  if (_quitOwnershipVerdict) {
    const ours = _quitOwnershipVerdict === "ours";
    if (ours) sweepOrphanDaemons();
    return Promise.resolve(ours);
  }
  return probeDaemonHealth(1000)
    .then((health) => (health ? probeDaemonOwnership(1500) : "unknown"))
    .then((owner) => {
      const ours = owner === "ours";
      if (ours) sweepOrphanDaemons();
      return ours;
    })
    .catch(() => false);
}

function requestDaemonShutdown(timeoutMs) {
  return new Promise((resolve) => {
    if (!daemonProc || daemonProc.exitCode !== null || daemonProc.signalCode !== null) {
      // Our child is gone — the daemon may not be (v1.226.0, F-E-2): an
      // ADOPTED daemon (exit 75) or a stale one from a session that died hard
      // still owns the port, and resolving true here left it running after
      // Quit — schedules and webhooks firing from a "closed" app. If /health
      // still answers, ask it to stop too and wait (bounded) for the port to
      // close; the caller's sweep covers one that ignores us.
      probeDaemonHealth(1500).then((health) => {
        if (!health) return resolve(true); // never started or already gone
        // Only a daemon PROVEN ours gets the request (review S2): a token-less
        // dev daemon accepts POST /shutdown from anyone, so posting on "it
        // answers /health" killed the user's dev daemon by HTTP instead.
        const owned = _daemonClaimedThisSession
          ? Promise.resolve("ours")
          : probeDaemonOwnership(1500);
        owned.then((owner) => {
          _quitOwnershipVerdict = owner; // the quit sweep reuses this — no second probe
          if (owner !== "ours") return resolve(true); // not ours to stop
          if (!postDaemonShutdown()) return resolve(false);
          waitForDaemonPortClosed(timeoutMs).then(resolve);
        });
      });
      return;
    }
    if (!postDaemonShutdown()) return resolve(false);
    const deadline = Date.now() + timeoutMs;
    const timer = setInterval(() => {
      const gone =
        !daemonProc || daemonProc.exitCode !== null || daemonProc.signalCode !== null;
      if (gone || Date.now() >= deadline) {
        clearInterval(timer);
        resolve(gone);
      }
    }, 100);
  });
}

// --- Dashboard readiness polling ----------------------------------------
// Like the daemon gate below, this must not be fooled by a FOREIGN server on
// the port: "any HTTP response" would happily load someone else's app into the
// Iron Jarvis window. Require the dashboard's own marker (its <title>) in the
// response body before declaring ready.

function waitForDashboard(timeoutMs, intervalMs) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const retry = (why) => {
        if (Date.now() >= deadline) {
          reject(
            new Error(
              `dashboard did not answer with the Iron Jarvis app within ${timeoutMs}ms` +
                (why ? ` (${why})` : "")
            )
          );
        } else {
          setTimeout(attempt, intervalMs);
        }
      };
      const req = http.get(DASHBOARD_PROBE_URL, (res) => {
        let body = "";
        res.setEncoding("utf8");
        res.on("data", (c) => {
          if (body.length < 256 * 1024) body += c; // cap: the marker is in <head>
        });
        res.on("end", () => {
          if (/iron\s*jarvis/i.test(body)) {
            if (typeof onDashboardReady === "function") {
              try {
                onDashboardReady();
              } catch {
                /* prewarm never blocks the health gate */
              }
            }
            resolve();
          } else {
            retry("a different app answered on this port");
          }
        });
        res.on("error", () => retry());
      });
      req.on("error", () => retry());
      req.setTimeout(2500, () => req.destroy(new Error("probe timeout")));
    };
    attempt();
  });
}

// --- Daemon readiness polling -------------------------------------------
// A foreign process (or a stale daemon) squatting on port 8787 must NOT be
// mistaken for a healthy Iron Jarvis: the client URL is baked to 127.0.0.1:8787,
// so if the wrong thing answers there, the whole app is silently broken. We
// require a real /health 200 from OUR daemon (bearer token) before proceeding.
// A daemon that is STILL RUNNING when the startup gate runs out is restarted
// ONCE by the app itself before any dialog (v1.400.4). Twice on 2026-10-27 the
// first start after an update hung inside its own startup with nothing in the
// log; the user's Retry killed it, and the fresh start was ready in 2 s. A
// daemon that EXITED (port taken, a crash, a missing file) is not retried
// here: it goes to the dialog exactly as before, with its own cause.
function shouldRetryHungDaemon(proc, alreadyRetried) {
  if (alreadyRetried || !proc) return false;
  return proc.exitCode === null && proc.signalCode === null;
}

function waitForDaemon(timeoutMs, intervalMs) {
  const deadline = Date.now() + timeoutMs;
  let lastWhy = ""; // the most specific reason a probe was refused, for the timeout message
  return new Promise((resolve, reject) => {
    const attempt = () => {
      // Fail FAST if the daemon child already exited — e.g. serve()'s preflight
      // found a foreign program on the port and exited non-zero. Don't wait 30s.
      // 75 is contract C2 (v1.226.0): "attached to an existing Iron Jarvis
      // daemon" — the supervisor adopts or replaces it; keep polling.
      // C6-C5: while a deliberate restart (`manualRestart`) is stopping the
      // superseded child (between "exit" and "close" before `onGone` respawns),
      // do not fast-fail on the dying child's non-zero exitCode.
      const restarting = !!(
        typeof _services !== "undefined" &&
        _services &&
        _services.daemon &&
        _services.daemon.manualRestart
      );
      if (
        !restarting &&
        daemonProc &&
        daemonProc.exitCode !== null &&
        daemonProc.exitCode !== 0 &&
        daemonProc.exitCode !== 75
      ) {
        // A NEGATIVE code is a spawn failure (ENOENT/EACCES — v1.226.0, F-E-3):
        // the daemon program itself, not the port, is the problem.
        // v1.358.0 (G30): these reasons reach the startup dialog's
        // "Details:" line, so they say "Iron Jarvis", never "the daemon".
        if (daemonProc.exitCode < 0) {
          return reject(
            new Error(
              `the Iron Jarvis program could not be started (missing or blocked file; spawn code ${daemonProc.exitCode})`
            )
          );
        }
        return reject(new Error(`Iron Jarvis stopped while starting (code ${daemonProc.exitCode}) — port in use?`));
      }
      const req = http.get(
        `http://127.0.0.1:${DAEMON_PORT}/health`,
        { headers: authToken ? { Authorization: `Bearer ${authToken}` } : {} },
        (res) => {
          let body = "";
          res.setEncoding("utf8");
          res.on("data", (c) => (body += c));
          res.on("end", () => {
            // Require OUR daemon's health shape, not just any 200 — a foreign
            // server squatting on the baked port must not pass the gate.
            let ok = false;
            let why = "";
            if (res.statusCode === 200) {
              try {
                const d = JSON.parse(body);
                ok = d && d.status === "ok" && !!d.version;
                // A healthy daemon of ANOTHER version is not ours (v1.226.0,
                // F-B-2): the daily driver would run against a stale or dev
                // daemon's sessions and settings. The three version files are
                // kept equal by the suite, so this compares like with like.
                if (ok && d.version !== app.getVersion()) {
                  ok = false;
                  why = `a copy of Iron Jarvis of a different version (v${d.version}; this app is v${app.getVersion()}) answers on the port`;
                }
                // A version match is not ownership (review S1): a token-less
                // dev daemon of the same version passed this gate at t=1s and
                // the packaged app booted against ITS home. Require the
                // ownership probe; once the supervisor has proven the holder
                // foreign (exit 75 → foreignNotified) fail now, not at 90s.
                if (ok) {
                  const rec = _services.daemon;
                  const foreignWhy = `port ${DAEMON_PORT} is held by a copy of Iron Jarvis that is not ours (v${d.version}) — stop it or change its port`;
                  if (rec && rec.foreignNotified) return reject(new Error(foreignWhy));
                  probeDaemonOwnership(2500).then((owner) => {
                    if (owner === "ours") return resolve();
                    retry(owner === "foreign" ? foreignWhy : `could not verify who owns port ${DAEMON_PORT} (v${d.version})`);
                  });
                  return;
                }
              } catch {
                ok = false;
              }
            }
            retry(why);
          });
        }
      );
      req.on("error", () => retry());
      req.setTimeout(2500, () => req.destroy(new Error("probe timeout")));
      function retry(why) {
        if (why) lastWhy = why;
        if (Date.now() >= deadline) {
          reject(
            new Error(`Iron Jarvis did not answer within ${timeoutMs}ms` + (lastWhy ? ` (${lastWhy})` : ""))
          );
        } else setTimeout(attempt, intervalMs);
      }
    };
    attempt();
  });
}

// --- Daemon liveness watchdog (v1.226.0, F-E-1) --------------------------
// The crash supervisor only sees a daemon that DIES. One that stays bound on
// the port but stops answering (a wedged event loop) was never detected: the
// tray said running while schedules, webhooks, reflex and autonomy were dead
// until a manual Quit + relaunch. After boot, probe /health every 30s; three
// misses in a row with the child still alive → log, record the incident, kill
// it, and let the exit ladder bring it back. A breaker like the renderer's:
// three kills in 15 minutes means the cause is systemic — stop and say so.
const DAEMON_WATCHDOG_MS = 30000;
const DAEMON_WATCHDOG_PROBE_TIMEOUT_MS = 5000;
const DAEMON_WATCHDOG_MISS_LIMIT = 3;
const DAEMON_WATCHDOG_BREAKER_WINDOW_MS = 15 * 60 * 1000;
const DAEMON_WATCHDOG_BREAKER_MAX = 3;
let _dwTimer = null;
let _dwMissed = 0;
let _dwPid = null; // a fresh child (after a restart) gets a full grace period
let _dwKills = []; // timestamps of watchdog kills (breaker)
let _dwBreakerTripped = false;
let _dwProbeInFlight = false;
// A RESTARTED child gets the boot gate's grace (v1.226.0 review R4): no miss
// is counted until it has answered /health once or STARTUP_TIMEOUT_MS has
// passed since it was spawned — a cold packaged boot can take up to 90s and
// the old 60-90s (tick-phase dependent) grace killed a booting daemon three
// times in a row, tripped the breaker and left the app down for minutes.
let _dwBooting = false;
// P0-10 / P2-7: OS sleep/wake pause & post-resume grace window so a waking PC
// never trips the daemon watchdog before sockets and timers settle.
const RESUME_WATCHDOG_GRACE_MS = 15000;
let _systemSuspended = false;
let _resumeGraceUntil = 0;

// GET /health with the bearer. Resolves the parsed body when it is OUR daemon's
// healthy shape (status ok + version) — the same acceptance as the boot gate —
// else null. Never rejects.
function probeDaemonHealth(timeoutMs) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      resolve(v);
    };
    try {
      const req = http.get(
        `http://127.0.0.1:${DAEMON_PORT}/health`,
        { headers: authToken ? { Authorization: `Bearer ${authToken}` } : {} },
        (res) => {
          let body = "";
          res.setEncoding("utf8");
          res.on("data", (c) => {
            if (body.length < 64 * 1024) body += c;
          });
          res.on("end", () => {
            let d = null;
            if (res.statusCode === 200) {
              try {
                d = JSON.parse(body);
              } catch {
                d = null;
              }
            }
            finish(d && d.status === "ok" && d.version ? d : null);
          });
          res.on("error", () => finish(null));
        }
      );
      req.on("error", () => finish(null));
      req.setTimeout(timeoutMs, () => req.destroy(new Error("health probe timeout")));
    } catch {
      finish(null);
    }
  });
}

function daemonWatchdogPaused() {
  return (
    shuttingDown ||
    isQuitting ||
    updateInstallInFlight ||
    (typeof _systemSuspended !== "undefined" && _systemSuspended) ||
    (typeof _resumeGraceUntil !== "undefined" && Date.now() < _resumeGraceUntil)
  );
}

function daemonWatchdogTick() {
  if (daemonWatchdogPaused()) {
    _dwMissed = 0;
    return;
  }
  if (_dwProbeInFlight) return;
  const pid = daemonProc ? daemonProc.pid : null;
  if (pid !== _dwPid) {
    _dwPid = pid;
    _dwMissed = 0;
    _dwBooting = true;
  }
  _dwProbeInFlight = true;
  probeDaemonHealth(DAEMON_WATCHDOG_PROBE_TIMEOUT_MS).then((health) => {
    _dwProbeInFlight = false;
    if (daemonWatchdogPaused()) {
      _dwMissed = 0;
      return;
    }
    const rec = _services.daemon;
    if (health) {
      _dwMissed = 0;
      _dwBooting = false;
      if (typeof recordReadyLinuxDaemonPid === "function") recordReadyLinuxDaemonPid();
      markTrayHealthy("daemon"); // audit D4: the next healthy /health says so on the tray
      // v1.312.0: it recovered on its own — no longer "stalled", and the
      // tray's Restart item goes (the breaker itself stays as it was).
      if (rec && rec.stalled) {
        rec.stalled = false;
        refreshTrayMenu();
      }
      return;
    }
    if (_dwBooting && rec && Date.now() - rec.lastStart < STARTUP_TIMEOUT_MS) return; // still booting
    _dwMissed += 1;
    if (_dwMissed < DAEMON_WATCHDOG_MISS_LIMIT) return;
    _dwMissed = 0;
    const alive = !!daemonProc && daemonProc.exitCode === null && daemonProc.signalCode === null;
    if (!alive) {
      // Nothing of ours to kill: a dead child is the exit ladder's job. An
      // ADOPTED daemon (exit 75) has no child and no ladder, though — it went
      // away, so start our own.
      if (rec && rec.adopted && rec.spawnFn) {
        rec.adopted = false;
        desktopLog("warn", "[daemon] watchdog: the adopted daemon stopped answering /health — sweeping it and starting our own");
        fileLogger("daemon")("[main] watchdog: the adopted daemon stopped answering /health — sweeping it and starting our own\n");
        // It is OURS (adoption requires the ownership probe) and it may still
        // hold the port while wedged: sweep first, or serve's preflight sees a
        // held port with a dead /health, exits 1, and the ladder loops.
        // v1.422.0: a restart, so the code host (Build › Code's tools) stays.
        sweepOrphanDaemons({ spareCodeHost: true });
        startService("daemon", rec.spawnFn);
      }
      return;
    }
    const now = Date.now();
    _dwKills = _dwKills.filter((t) => now - t < DAEMON_WATCHDOG_BREAKER_WINDOW_MS);
    if (_dwKills.length >= DAEMON_WATCHDOG_BREAKER_MAX) {
      // v1.312.0 (wave 4 review): the second way the supervisor gives up. The
      // window's banner kept saying "restarting" here while nothing was, and
      // the tray offered no Restart. `stalled` on the record is what
      // shellState() reports and what puts the tray's Restart item back.
      if (rec && !rec.stalled) {
        rec.stalled = true;
        refreshTrayMenu();
      }
      if (!_dwBreakerTripped) {
        _dwBreakerTripped = true;
        desktopLog("error", `[daemon] watchdog: ${_dwKills.length} restarts in ${Math.round(DAEMON_WATCHDOG_BREAKER_WINDOW_MS / 60000)} minutes are not converging — breaker open, not killing again`);
        fileLogger("daemon")(`[main] watchdog: ${_dwKills.length} restarts in ${Math.round(DAEMON_WATCHDOG_BREAKER_WINDOW_MS / 60000)} minutes — breaker open, not killing again\n`);
        notifyWatchdogExhausted();
      }
      return;
    }
    _dwBreakerTripped = false;
    if (rec && rec.stalled) {
      rec.stalled = false; // killing again: the exit ladder restarts it
      refreshTrayMenu();
    }
    _dwKills.push(now);
    const detail = `/health missed ${DAEMON_WATCHDOG_MISS_LIMIT}x (~${Math.round((DAEMON_WATCHDOG_MS * DAEMON_WATCHDOG_MISS_LIMIT) / 1000)}s) while pid=${daemonProc.pid} was alive — killed for restart`;
    desktopLog("error", `[daemon] watchdog: ${detail}`);
    fileLogger("daemon")(`[main] watchdog: ${detail}\n`);
    reportIncident("daemon-wedged", detail);
    killChild(daemonProc, "daemon", "watchdog"); // the exit ladder restarts it
  });
}

function notifyWatchdogExhausted() {
  const logsDir = path.join(userDataDir || "", "logs");
  // v1.358.0 (G30): "Iron Jarvis", never "the daemon" (VOCABULARY.md).
  markTrayDegraded("daemon", "Iron Jarvis keeps stalling (Restart from the tray)");
  try {
    new Notification({
      title: "Iron Jarvis — problem",
      // v1.312.0: the tray offers "Restart Iron Jarvis" in this state now (so
      // does the window's offline banner) — the short way back, not a Quit.
      body: `Iron Jarvis stopped answering repeatedly and automatic restarts are paused. Use "Restart Iron Jarvis" in the tray menu to start it again. Logs: ${logsDir}`,
    }).show();
  } catch {
    /* notifications unavailable */
  }
}

function installDaemonWatchdog() {
  if (_dwTimer) clearInterval(_dwTimer);
  _dwMissed = 0;
  _dwBooting = false; // the boot gate just passed: this child has answered
  _dwPid = daemonProc ? daemonProc.pid : null;
  _dwTimer = setInterval(daemonWatchdogTick, DAEMON_WATCHDOG_MS);
}

// v1.450.0 (Wave D, item 39): WHERE the Releases page is and WHAT to take
// from it, in one sentence each dialog reuses — "reinstall the previous
// version from Releases" named a page the user had never seen and no file.
// One line each on purpose: the node pins lift them with a single-line regex.
const RELEASES_PAGE = "https://github.com/RealDealCPA-VR/Iron-Jarvis/releases";
const RELEASES_PREVIOUS_HOW = "Open the Releases page (github.com/RealDealCPA-VR/Iron-Jarvis/releases), find the version listed just below this one, download its file named Iron-Jarvis-Setup-<version>.exe and run it.";
const RELEASES_LATEST_HOW = "Open the Releases page (github.com/RealDealCPA-VR/Iron-Jarvis/releases), download the file named Iron-Jarvis-Setup-<version>.exe under the newest version and run it.";
const DATA_STAYS = "Your settings, chats and keys stay where they are.";
//: v1.540.0 (fourth review LX5): the sentence for THIS copy. Windows' words
//: come back exactly as given. A Linux copy is told its own file (the .deb,
//: else the AppImage, which an unpacked folder can use too) on the releases
//: LIST: the newest release gets its Linux files about 40 minutes after the
//: Windows one, and some versions have none. `windows` is one of the
//: constants above or the update dialog's own lower-case copy of the latest.
//: Every harness that lifts a caller lifts this with the constants.
function releasesHow(windows, platform = UPDATE_PLATFORM) {
  if (platform !== "linux") return windows;
  const deb = linuxInstallKind() === "deb";
  const file = deb ? "Iron-Jarvis-amd64.deb" : "Iron-Jarvis-x86_64.AppImage";
  const finish = deb ? "open it to install." : "mark it as a program and run it.";
  const page = "Open the Releases page (github.com/RealDealCPA-VR/Iron-Jarvis/releases), ";
  const words =
    windows === RELEASES_PREVIOUS_HOW
      ? `${page}find the newest version below this one that has a file named ${file}, download it, then ${finish}`
      : `${page}download the file named ${file} under the newest version that has it, then ${finish}`;
  return windows.charAt(0) === "o" ? "o" + words.slice(1) : words;
}

// --- Failed-update recovery sentinel ------------------------------------
// electron-updater/NSIS keep no prior version, so a bad auto-update that won't
// boot would strand the user. Before installing we drop a marker; each launch
// bumps its attempt count; a clean boot clears it; repeated boot failures with
// the marker present trigger a recovery dialog (reinstall the previous release).
function updatePendingFile() {
  return path.join(userDataDir, ".update-pending.json");
}
function markUpdatePending(version) {
  try {
    fs.writeFileSync(updatePendingFile(), JSON.stringify({ version: version || null, attempts: 0 }), "utf8");
  } catch (err) {
    desktopLog("error", "[update] could not write pending marker:", err && err.message);
  }
}
function readAndBumpUpdatePending() {
  let rec;
  try {
    rec = JSON.parse(fs.readFileSync(updatePendingFile(), "utf8"));
  } catch {
    return null; // no pending update
  }
  rec.attempts = (rec.attempts || 0) + 1;
  try {
    fs.writeFileSync(updatePendingFile(), JSON.stringify(rec), "utf8");
  } catch {
    /* best effort */
  }
  return rec;
}
function clearUpdatePending() {
  try {
    fs.unlinkSync(updatePendingFile());
  } catch {
    /* not present */
  }
}

// --- Bundled-install integrity gate (packaged only) -----------------------
// The v1.124.0 auto-update once landed HALF-EXTRACTED (NSIS interrupted):
// resources/dashboard/node_modules stopped partway through `next`, the
// dashboard crash-looped on "Cannot find module", and nothing told the user
// their INSTALL was damaged. afterPack now inventories every bundled file
// (install-manifest.json); this gate verifies the inventory BEFORE spawning
// anything and, on damage, offers a one-click repair from the already-
// downloaded installer instead of a crash loop.

function installVerifiedStampFile() {
  return userDataDir ? path.join(userDataDir, "install-verified.json") : "";
}

function readInstallManifestStat() {
  try {
    const p = integrity.manifestPath(RES_DIR);
    const st = fs.statSync(p);
    return { path: p, mtimeMs: st.mtimeMs, size: st.size };
  } catch {
    return null;
  }
}

function matchesVerifiedStamp(manifestStat) {
  if (!manifestStat) return null;
  const stampFile = installVerifiedStampFile();
  if (!stampFile) return null;
  try {
    const raw = JSON.parse(fs.readFileSync(stampFile, "utf8"));
    const curVer = safeAppVersion();
    if (
      raw &&
      raw.version === curVer &&
      raw.mtimeMs === manifestStat.mtimeMs &&
      raw.size === manifestStat.size &&
      typeof raw.checked === "number" &&
      raw.checked > 0
    ) {
      return raw;
    }
  } catch {
    /* absent or unreadable -> run full sync check */
  }
  return null;
}

function writeVerifiedStamp(manifestStat, checked) {
  const stampFile = installVerifiedStampFile();
  if (!stampFile || !manifestStat) return;
  try {
    fs.writeFileSync(
      stampFile,
      JSON.stringify({
        version: safeAppVersion(),
        mtimeMs: manifestStat.mtimeMs,
        size: manifestStat.size,
        checked,
      }),
      "utf8"
    );
  } catch {
    /* non-fatal */
  }
}

function verifyInstallIntegrityInBackground() {
  if (!IS_PACKAGED || !integrity || typeof integrity.verifyManifestAsync !== "function") return;
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(integrity.manifestPath(RES_DIR), "utf8"));
  } catch (err) {
    if (err && err.code === "ENOENT") return;
    const damaged = { ok: false, checked: 0, missing: [integrity.MANIFEST_NAME], mismatched: [] };
    const log = fileLogger("desktop");
    log(
      `[integrity] DAMAGED install manifest (background check): ` +
        `${(err && err.message) || err}\n`
    );
    try {
      const stampFile = installVerifiedStampFile();
      if (stampFile && fs.existsSync(stampFile)) fs.unlinkSync(stampFile);
    } catch {
      /* ignore */
    }
    if (!shuttingDown) handleCorruptInstall(damaged);
    return;
  }
  integrity
    .verifyManifestAsync(RES_DIR, manifest)
    .then((res) => {
      if (!res || res.ok) return;
      const log = fileLogger("desktop");
      log(
        `[integrity] DAMAGED install (background check): ${res.missing.length} missing, ` +
          `${res.mismatched.length} wrong-size (of ${res.checked} checked)\n`
      );
      for (const f of res.missing.slice(0, 20)) log(`[integrity] missing: ${f}\n`);
      for (const f of res.mismatched.slice(0, 20)) log(`[integrity] wrong size: ${f}\n`);
      try {
        const stampFile = installVerifiedStampFile();
        if (stampFile && fs.existsSync(stampFile)) fs.unlinkSync(stampFile);
      } catch {
        /* ignore */
      }
      if (!shuttingDown) handleCorruptInstall(res);
    })
    .catch(() => {
      /* background check never crashes the app */
    });
}

function verifyInstallIntegrity(opts = {}) {
  const clean = { ok: true, checked: 0, missing: [], mismatched: [] };
  if (!IS_PACKAGED || !integrity) return clean;
  const manifestStat = readInstallManifestStat();
  if (opts && opts.allowCached && manifestStat) {
    const hit = matchesVerifiedStamp(manifestStat);
    if (hit) {
      setImmediate(verifyInstallIntegrityInBackground);
      return { ok: true, checked: hit.checked, missing: [], mismatched: [], cached: true };
    }
  }
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(integrity.manifestPath(RES_DIR), "utf8"));
  } catch (err) {
    if (err && err.code === "ENOENT") {
      return clean; // pre-manifest install — nothing to verify against
    }
    const damaged = { ok: false, checked: 0, missing: [integrity.MANIFEST_NAME], mismatched: [] };
    const log = fileLogger("desktop");
    log(
      `[integrity] DAMAGED install manifest (${integrity.MANIFEST_NAME}): ` +
        `${(err && err.message) || err}\n`
    );
    return damaged;
  }
  const res = integrity.verifyManifest(RES_DIR, manifest);
  if (res.ok) {
    writeVerifiedStamp(manifestStat, res.checked);
  } else {
    const log = fileLogger("desktop");
    log(
      `[integrity] DAMAGED install: ${res.missing.length} missing, ` +
        `${res.mismatched.length} wrong-size (of ${res.checked} checked)\n`
    );
    for (const f of res.missing.slice(0, 20)) log(`[integrity] missing: ${f}\n`);
    for (const f of res.mismatched.slice(0, 20)) log(`[integrity] wrong size: ${f}\n`);
  }
  return res;
}

// Orphaned frozen daemons (a crashed session's child that never died) hold
// file locks inside resources/daemon — NSIS then can't replace those files and
// the next boot comes up half-installed. v1.499.x review: the image name is
// NOT unique to this install — a dev daemon (.venv\Scripts\ironjarvis.exe) and
// another install are ironjarvis.exe too — so the sweep ends only processes
// whose executable is in THIS app's own daemon folder, each by pid. A listing
// that fails falls back to the daemon this app started, never to everything.
// Best-effort, synchronous (the installer must not start until the locks are
// gone), the listing bounded by SWEEP_LIST_TIMEOUT_MS.
function sweepOrphanDaemons(opts = {}) {
  if (process.platform === "linux") {
    sweepLinuxOrphanDaemons(opts);
    return;
  }
  if (process.platform !== "win32") return;
  // v1.422.0: a RESTART-type sweep (a wedged adopted daemon) spares the code
  // host — it runs Build › Code's tools on purpose and the next daemon takes
  // them back. A Quit or an update sweep (no options) ends it like the rest.
  const spare = opts.spareCodeHost ? (codeHostRecord(codeHostHome()) || {}).pid : 0;
  const rows = listDaemonProcesses();
  let pids;
  if (rows) {
    pids = pickOwnDaemonPids(rows, ownDaemonDirs(), spare);
  } else {
    pids = knownDaemonPids().filter((pid) => pid !== spare);
    desktopLog("warn", `[daemon] could not list the running daemons — sweeping only the one this app started (${pids.join(", ") || "none"})`);
  }
  const survivors = [];
  for (const pid of pids) {
    if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid || pid === spare) continue;
    let tk = null;
    try {
      tk = spawnSync("taskkill", sweepArgs(pid), { windowsHide: true, timeout: 15000 });
    } catch (err) {
      tk = { status: null, error: err };
    }
    if (!tk || tk.error || (tk.status !== 0 && tk.status !== 128)) {
      const matchDaemon =
        typeof daemonProc !== "undefined" &&
        daemonProc &&
        daemonProc.pid === pid &&
        typeof daemonProc._handle !== "undefined";
      let stillAlive = false;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        if (matchDaemon && daemonProc.exitCode === null && daemonProc.signalCode === null) {
          try {
            if (typeof daemonProc.kill === "function") daemonProc.kill();
          } catch {
            /* fall through */
          }
        }
        if (!matchDaemon || (daemonProc.exitCode === null && daemonProc.signalCode === null)) {
          try {
            process.kill(pid);
          } catch {
            /* already exited */
          }
        }
        if (typeof _sleepSyncMs === "function") _sleepSyncMs(40);
        stillAlive = false;
        try {
          if (!matchDaemon || (daemonProc.exitCode === null && daemonProc.signalCode === null)) {
            process.kill(pid, 0);
            stillAlive = true;
          }
        } catch (probeErr) {
          stillAlive = Boolean(probeErr && probeErr.code === "EPERM");
        }
        if (!stillAlive) break;
      }
      if (stillAlive) survivors.push(pid);
    }
  }
  if (survivors.length > 0) {
    desktopLog(
      "error",
      `[daemon] orphan sweep processes survived termination retries: ${survivors.join(", ")}`
    );
  }
}

// P1-9 / C2-27: Linux /proc-verified own-folder + AppImage-safe orphan daemon
// listing and sweep. Reads /proc/<pid>/exe (stripping Linux's " (deleted)"
// suffix after in-place upgrades) and best-effort /proc/<pid>/cmdline so
// AppImage orphans across randomized /tmp/.mount_Iron-JXXXXXX/ paths are
// matched reliably by `--root <dataDir>` or a persisted daemon PID record.
function linuxDaemonRootDir() {
  if (typeof IS_PACKAGED !== "undefined" && IS_PACKAGED) {
    return typeof userDataDir === "string" && userDataDir ? userDataDir : "";
  }
  return typeof REPO_ROOT === "string" && REPO_ROOT ? REPO_ROOT : "";
}

function linuxDaemonPidPath() {
  return typeof userDataDir === "string" && userDataDir
    ? path.join(userDataDir, "daemon-pid.json")
    : "";
}

let _recordedLinuxDaemonPid = 0;

function writeLinuxDaemonPid(pid) {
  try {
    const file = linuxDaemonPidPath();
    if (!file || !Number.isInteger(pid) || pid <= 0) return;
    fs.writeFileSync(
      file,
      JSON.stringify({ pid, root: linuxDaemonRootDir(), startedAt: new Date().toISOString() }),
      "utf8"
    );
  } catch {
    /* best effort */
  }
}

function readLinuxDaemonPid() {
  try {
    const file = linuxDaemonPidPath();
    if (!file) return null;
    const raw = JSON.parse(fs.readFileSync(file, "utf8"));
    const pid = Number(raw && raw.pid);
    if (!Number.isInteger(pid) || pid <= 0) return null;
    return { pid, root: typeof raw.root === "string" ? raw.root : "" };
  } catch {
    return null;
  }
}

function clearLinuxDaemonPid() {
  if (typeof _recordedLinuxDaemonPid !== "undefined") _recordedLinuxDaemonPid = 0;
  try {
    const file = linuxDaemonPidPath();
    if (file) fs.unlinkSync(file);
  } catch {
    /* already absent */
  }
}

// C3-C8: true when daemon-pid.json already names a different, still-live Iron
// Jarvis daemon (e.g. a prior AppImage daemon our newly spawned child is about
// to adopt on exit 75). Never clobber that record before exit-75 is ruled out.
function isExistingRecordedLinuxDaemonLive(prev, ownPid, procDir = "/proc") {
  if (!prev || !Number.isInteger(prev.pid) || prev.pid <= 0) return false;
  if (prev.pid === ownPid || prev.pid === process.pid) return false;
  if (typeof isLinuxZombiePid === "function" && isLinuxZombiePid(prev.pid, procDir)) {
    return false;
  }
  try {
    process.kill(prev.pid, 0);
  } catch (err) {
    if (!err || err.code !== "EPERM") return false;
  }
  if (typeof listLinuxDaemonProcesses === "function" && typeof pickLinuxOwnDaemonPids === "function") {
    const rows = listLinuxDaemonProcesses(procDir);
    if (rows) {
      const dirs = typeof ownDaemonDirs === "function" ? ownDaemonDirs() : [];
      const dataDir =
        (typeof linuxDaemonRootDir === "function" ? linuxDaemonRootDir() : "") ||
        prev.root ||
        "";
      const matched = pickLinuxOwnDaemonPids(rows, dirs, 0, process.pid, {
        dataDir,
        recordedPid: prev.pid,
      });
      return matched.includes(prev.pid);
    }
  }
  return true;
}

// C3-C8: persist daemon-pid.json only once our spawned daemon passes readiness
// and is confirmed live (not adopted on exit 75 and not racing an existing live
// recorded daemon).
function recordReadyLinuxDaemonPid(procDir = "/proc") {
  if (process.platform !== "linux") return false;
  const rec = typeof _services !== "undefined" && _services ? _services.daemon : null;
  if (rec && rec.adopted) return false;
  if (
    typeof daemonProc === "undefined" ||
    !daemonProc ||
    daemonProc.exitCode !== null ||
    daemonProc.signalCode !== null ||
    !Number.isInteger(daemonProc.pid) ||
    daemonProc.pid <= 0
  ) {
    return false;
  }
  if (typeof _recordedLinuxDaemonPid !== "undefined" && _recordedLinuxDaemonPid === daemonProc.pid) {
    return true;
  }
  const prev = typeof readLinuxDaemonPid === "function" ? readLinuxDaemonPid() : null;
  if (isExistingRecordedLinuxDaemonLive(prev, daemonProc.pid, procDir)) {
    return false;
  }
  if (typeof writeLinuxDaemonPid === "function") {
    writeLinuxDaemonPid(daemonProc.pid);
    if (typeof _recordedLinuxDaemonPid !== "undefined") _recordedLinuxDaemonPid = daemonProc.pid;
    return true;
  }
  return false;
}

// C2-27: parse /proc/<pid>/stat safely (comm may contain spaces/parens, so
// locate the LAST ')') and treat state 'Z' (zombie) or 'X' (dead) as exited so
// blocking the event loop while libuv hasn't reaped SIGCHLD never spins 1000ms.
function isLinuxZombiePid(pid, procDir = "/proc") {
  try {
    if (typeof fs.readFileSync !== "function") return false;
    const statText = fs.readFileSync(path.join(procDir, String(pid), "stat"), "utf8");
    const closeIdx = statText.lastIndexOf(")");
    if (closeIdx === -1) return false;
    const state = statText.slice(closeIdx + 1).trim().charAt(0);
    return state === "Z" || state === "X";
  } catch {
    return false;
  }
}

function listLinuxDaemonProcesses(procDir = "/proc") {
  try {
    const entries = fs.readdirSync(procDir);
    const rows = [];
    for (const entry of entries) {
      if (!/^\d+$/.test(entry)) continue;
      const pid = Number(entry);
      if (!Number.isInteger(pid) || pid <= 0) continue;
      try {
        const rawExe = fs.readlinkSync(path.join(procDir, entry, "exe"));
        const exe = String(rawExe || "").replace(/ \(deleted\)$/, "");
        if (!exe) continue;
        const row = { ProcessId: pid, ExecutablePath: exe };
        if (typeof fs.readFileSync === "function") {
          try {
            const rawCmd = fs.readFileSync(path.join(procDir, entry, "cmdline"), "utf8");
            const args = String(rawCmd || "").split("\0").filter(Boolean);
            if (args.length) row.Cmdline = args;
          } catch {
            /* cmdline optional */
          }
        }
        rows.push(row);
      } catch {
        /* EACCES (another user) or ENOENT (process exited) — skip */
      }
    }
    return rows;
  } catch {
    return null;
  }
}

function pickLinuxOwnDaemonPids(rows, ownDirs, spareHostPid, selfPid, opts = {}) {
  const norm = (p) => path.posix.normalize(String(p).replace(/\\/g, "/")).replace(/\/+$/, "");
  const dirs = (ownDirs || []).filter(Boolean).map((d) => norm(d) + "/");
  const dataDir = opts && typeof opts.dataDir === "string" && opts.dataDir ? norm(opts.dataDir) : "";
  const recordedPid =
    opts && Number.isInteger(opts.recordedPid) && opts.recordedPid > 0 ? opts.recordedPid : 0;
  const out = [];
  for (const r of rows || []) {
    const pid = Number(r && r.ProcessId);
    const exe = r && r.ExecutablePath;
    if (!Number.isInteger(pid) || pid <= 0 || typeof exe !== "string" || !exe) continue;
    if (Number.isInteger(selfPid) && pid === selfPid) continue;
    if (Number.isInteger(spareHostPid) && spareHostPid > 0 && pid === spareHostPid) continue;
    const e = norm(exe);
    let match = dirs.some((d) => e.startsWith(d));
    const cmd = Array.isArray(r && r.Cmdline) ? r.Cmdline : [];
    const base = path.posix.basename(e);
    const isIronJarvisBin = /ironjarvis/i.test(base);
    const isPythonBin = /python/i.test(base);
    const cmdNamesIronJarvis = cmd.some((a) => /ironjarvis/i.test(String(a)));
    let cmdRoot = "";
    for (let i = 0; i < cmd.length - 1; i++) {
      if (cmd[i] === "--root" && cmd[i + 1]) {
        cmdRoot = norm(cmd[i + 1]);
        break;
      }
    }
    if (!match && dataDir && cmdRoot === dataDir && cmd.includes("serve")) {
      if (isIronJarvisBin || (isPythonBin && cmdNamesIronJarvis)) {
        match = true;
      }
    }
    if (!match && recordedPid && pid === recordedPid) {
      if (cmd.length > 0) {
        if (
          cmd.includes("serve") &&
          (isIronJarvisBin || cmdNamesIronJarvis) &&
          (!dataDir || !cmdRoot || cmdRoot === dataDir)
        ) {
          match = true;
        }
      } else if (isIronJarvisBin) {
        match = true;
      }
    }
    if (match && !out.includes(pid)) out.push(pid);
  }
  return out;
}

const LINUX_SWEEP_WAIT_MS = 1000;
const LINUX_SWEEP_POLL_MS = 50;

function _sleepSyncMs(ms) {
  const wait = Math.max(0, Number(ms) || 0);
  if (wait <= 0) return;
  try {
    if (typeof SharedArrayBuffer === "function" && typeof Atomics === "object") {
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, wait);
      return;
    }
  } catch {
    /* fallback below */
  }
  const until = Date.now() + wait;
  while (Date.now() < until) {
    /* bounded synchronous wait */
  }
}

function waitAndKillLinuxPidsSync(pids, procDir = "/proc") {
  const waitMs = typeof LINUX_SWEEP_WAIT_MS === "number" ? LINUX_SWEEP_WAIT_MS : 1000;
  const pollMs = typeof LINUX_SWEEP_POLL_MS === "number" ? LINUX_SWEEP_POLL_MS : 50;
  const readStatInfo = (pid) => {
    try {
      if (typeof fs.readFileSync !== "function") return null;
      const statText = fs.readFileSync(path.join(procDir, String(pid), "stat"), "utf8");
      const closeIdx = statText.lastIndexOf(")");
      if (closeIdx === -1) return null;
      const fields = statText.slice(closeIdx + 1).trim().split(/\s+/);
      return {
        state: fields[0] || "",
        startTime: fields.length > 19 ? fields[19] : "",
      };
    } catch {
      return null;
    }
  };
  const isZombie = (pid) => {
    if (typeof isLinuxZombiePid === "function") return isLinuxZombiePid(pid, procDir);
    const info = readStatInfo(pid);
    return Boolean(info && (info.state === "Z" || info.state === "X"));
  };
  const expectedStart = new Map();
  let alive = [];
  for (const pid of Array.isArray(pids) ? pids : []) {
    const info = readStatInfo(pid);
    if (info && info.startTime) expectedStart.set(pid, info.startTime);
    alive.push(pid);
  }
  const isSameLiveProcess = (pid) => {
    if (isZombie(pid)) return false;
    const exp = expectedStart.get(pid);
    if (exp) {
      const cur = readStatInfo(pid);
      if (cur && cur.startTime && cur.startTime !== exp) return false; // PID reused
    }
    try {
      process.kill(pid, 0);
      if (isZombie(pid)) return false;
      if (exp) {
        const cur = readStatInfo(pid);
        if (cur && cur.startTime && cur.startTime !== exp) return false;
      }
      return true;
    } catch (err) {
      return Boolean(err && err.code === "EPERM");
    }
  };
  const deadline = Date.now() + waitMs;
  while (alive.length > 0) {
    alive = alive.filter(isSameLiveProcess);
    if (!alive.length || Date.now() >= deadline) break;
    _sleepSyncMs(Math.min(pollMs, Math.max(1, deadline - Date.now())));
  }
  for (let attempt = 0; attempt < 3 && alive.length > 0; attempt += 1) {
    for (const pid of alive) {
      if (!isSameLiveProcess(pid)) continue;
      try {
        process.kill(-pid, "SIGKILL");
      } catch {
        try {
          process.kill(pid, "SIGKILL");
        } catch {
          /* already exited */
        }
      }
    }
    alive = alive.filter(isSameLiveProcess);
    if (!alive.length) break;
    _sleepSyncMs(Math.min(pollMs, 50));
    alive = alive.filter(isSameLiveProcess);
  }
  if (alive.length > 0 && typeof desktopLog === "function") {
    desktopLog("warn", `[daemon] processes survived SIGKILL cleanup: ${alive.join(", ")}`);
  }
  return alive;
}

function sweepLinuxOrphanDaemons(opts = {}) {
  const procDir = (opts && typeof opts.procDir === "string" && opts.procDir) || "/proc";
  const spare = opts.spareCodeHost ? (codeHostRecord(codeHostHome()) || {}).pid : 0;
  const isTeardownSweep =
    !opts.spareCodeHost &&
    ((typeof isQuitting !== "undefined" && isQuitting) ||
      (typeof shuttingDown !== "undefined" && shuttingDown));
  try {
    const rows = listLinuxDaemonProcesses(procDir);
    const rec = typeof readLinuxDaemonPid === "function" ? readLinuxDaemonPid() : null;
    const dataDir =
      (opts && typeof opts.dataDir === "string" && opts.dataDir) ||
      (typeof linuxDaemonRootDir === "function" ? linuxDaemonRootDir() : "") ||
      (rec && rec.root) ||
      "";
    const recordedPid =
      opts && Number.isInteger(opts.recordedPid) && opts.recordedPid > 0
        ? opts.recordedPid
        : rec && Number.isInteger(rec.pid)
          ? rec.pid
          : 0;
    let pids;
    if (rows) {
      pids = pickLinuxOwnDaemonPids(rows, ownDaemonDirs(), spare, process.pid, {
        dataDir,
        recordedPid,
      });
    } else {
      pids = knownDaemonPids().filter((pid) => pid !== spare);
      desktopLog("warn", `[daemon] could not read /proc — sweeping only the daemon this app started (${pids.join(", ") || "none"})`);
    }
    // C2-27: include detached dashboardProc during quit/update teardown so a
    // stalled Next.js server cannot outlive Electron holding port 8788.
    const wantDashboard = !!(opts && opts.includeDashboard) || isTeardownSweep;
    if (
      wantDashboard &&
      typeof dashboardProc !== "undefined" &&
      dashboardProc &&
      dashboardProc.exitCode === null &&
      dashboardProc.signalCode === null &&
      Number.isInteger(dashboardProc.pid) &&
      dashboardProc.pid > 0 &&
      dashboardProc.pid !== process.pid &&
      !pids.includes(dashboardProc.pid)
    ) {
      pids.push(dashboardProc.pid);
    }
    if (!pids.length) return;
    const remaining = [];
    for (const pid of pids) {
      let sent = false;
      try {
        process.kill(-pid, "SIGTERM");
        sent = true;
      } catch {
        try {
          process.kill(pid, "SIGTERM");
          sent = true;
        } catch {
          /* already gone */
        }
      }
      if (sent) remaining.push(pid);
    }
    if (!remaining.length) return;
    if (typeof waitAndKillLinuxPidsSync === "function") {
      waitAndKillLinuxPidsSync(remaining, procDir);
      return;
    }
    // Isolated-eval fallback (when sweepLinuxOrphanDaemons is lifted alone):
    // still checks /proc/<pid>/stat Z/X state to avoid the 1000ms zombie spin.
    const isZombie = (pid) => {
      try {
        if (typeof fs.readFileSync !== "function") return false;
        const statText = fs.readFileSync(path.join(procDir, String(pid), "stat"), "utf8");
        const closeIdx = statText.lastIndexOf(")");
        if (closeIdx === -1) return false;
        const st = statText.slice(closeIdx + 1).trim().charAt(0);
        return st === "Z" || st === "X";
      } catch {
        return false;
      }
    };
    const deadline = Date.now() + LINUX_SWEEP_WAIT_MS;
    let alive = remaining;
    while (alive.length > 0) {
      const nextAlive = [];
      for (const pid of alive) {
        if (isZombie(pid)) continue;
        try {
          process.kill(pid, 0);
          if (!isZombie(pid)) nextAlive.push(pid);
        } catch (err) {
          if (err && err.code === "EPERM") nextAlive.push(pid);
        }
      }
      alive = nextAlive;
      if (!alive.length || Date.now() >= deadline) break;
      _sleepSyncMs(Math.min(LINUX_SWEEP_POLL_MS, Math.max(1, deadline - Date.now())));
    }
    for (const pid of alive) {
      try {
        process.kill(-pid, "SIGKILL");
      } catch {
        try {
          process.kill(pid, "SIGKILL");
        } catch {
          /* already exited */
        }
      }
    }
  } finally {
    // C3-C8: clear daemon-pid.json AFTER sweeping finishes on quit/update so
    // the sweep reads rec.pid/rec.root before unlinking it.
    if (isTeardownSweep && typeof clearLinuxDaemonPid === "function") {
      clearLinuxDaemonPid();
    }
  }
}

const SWEEP_LIST_TIMEOUT_MS = 10000;
//: The listing: every ironjarvis.exe with its executable path, as a JSON list
//: (-InputObject keeps a one-process answer a list). It is sent as
//: -EncodedCommand, so no command-line quoting can break it.
const SWEEP_LIST_PS = [
  "$ErrorActionPreference = 'Stop'",
  "$p = @(Get-CimInstance Win32_Process -Filter \"Name='ironjarvis.exe'\" | Select-Object ProcessId, ExecutablePath)",
  "ConvertTo-Json -Compress -InputObject $p",
].join("; ");

/** The running ironjarvis.exe processes as [{ProcessId, ExecutablePath}], or null when they could not be listed. */
function listDaemonProcesses() {
  try {
    const res = spawnSync(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", Buffer.from(SWEEP_LIST_PS, "utf16le").toString("base64")],
      { windowsHide: true, timeout: SWEEP_LIST_TIMEOUT_MS, encoding: "utf8" }
    );
    if (!res || res.error || res.status !== 0) return null;
    return parseProcessRows(res.stdout);
  } catch {
    return null;
  }
}

/** The pids this app itself started and knows are alive (the sweep's fallback). */
function knownDaemonPids() {
  const p = daemonProc;
  if (!p || p.exitCode !== null || p.signalCode !== null) return [];
  return Number.isInteger(p.pid) && p.pid > 0 ? [p.pid] : [];
}

//: The folders that hold THIS app's own daemon: resources\daemon, and for a
//: dev run (never the packaged app) its own checkout's venv.
function ownDaemonDirs() {
  const dirs = [path.dirname(DAEMON_EXE)];
  if (!IS_PACKAGED) dirs.push(path.join(REPO_ROOT, ".venv", process.platform === "win32" ? "Scripts" : "bin"));
  return dirs;
}

//: Pure (pinned under node): PowerShell's JSON → rows. Empty output is no
//: process ([]); a single process prints as an object; anything unreadable
//: is a FAILED listing (null), never an empty one.
function parseProcessRows(stdout) {
  const text = String(stdout || "").trim();
  if (!text) return [];
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (data && !Array.isArray(data) && typeof data === "object") data = [data];
  return Array.isArray(data) ? data.filter((r) => r && typeof r === "object") : null;
}

//: Pure (pinned under node): the pids whose executable is INSIDE one of the
//: app's own daemon folders (case-insensitive, slashes and ".." normalised),
//: but the code host's when it is spared. A row with no path (another user's
//: or an elevated process) is unknown and left alone.
function pickOwnDaemonPids(rows, ownDirs, spareHostPid) {
  const norm = (p) => path.win32.normalize(String(p).replace(/\//g, "\\")).replace(/\\+$/, "").toLowerCase();
  const dirs = (ownDirs || []).filter(Boolean).map((d) => norm(d) + "\\");
  const out = [];
  for (const r of rows || []) {
    const pid = Number(r && r.ProcessId);
    const exe = r && r.ExecutablePath;
    if (!Number.isInteger(pid) || pid <= 0 || typeof exe !== "string" || !exe) continue;
    if (Number.isInteger(spareHostPid) && spareHostPid > 0 && pid === spareHostPid) continue;
    const e = norm(exe);
    if (dirs.some((d) => e.startsWith(d))) out.push(pid);
  }
  return out;
}

//: v1.499.x: the sweep's taskkill arguments for ONE pid (its tree). Never an
//: image name. Pure (pinned under node).
function sweepArgs(pid) {
  return ["/F", "/T", "/PID", String(pid)];
}

// v1.422.0: Build › Code's CODE HOST (iron_jarvis/codehost.py) runs the
// coding tools in a process of its own that OUTLIVES a daemon restart: a
// launcher starts it, so it is never in the daemon's tree and killChild's
// `taskkill /T` (a restart, the watchdog) leaves it and its tools running —
// the next daemon takes them back. A QUIT and an update must still end it:
// the daemon's tidy stop tells it (POST /shutdown with no body is a quit);
// quitCodeHost covers a daemon that could not. Its record names its pid,
// loopback port and token (the daemon's own home, so it is ours).
const CODE_HOST_RECORD = path.join("hosted", "codehost.json");

function codeHostHome() {
  return updateChannelHome(); // the state home the daemon runs in
}

function codeHostRecord(stateHome) {
  try {
    const rec = JSON.parse(fs.readFileSync(path.join(stateHome, CODE_HOST_RECORD), "utf8"));
    const pid = Number(rec && rec.pid);
    const port = Number(rec && rec.port);
    if (!Number.isInteger(pid) || pid <= 0 || !Number.isInteger(port) || port <= 0) return null;
    if (typeof rec.token !== "string" || !rec.token) return null;
    return { pid, port, token: rec.token };
  } catch {
    return null;
  }
}

//: What the desktop says to the code host: hello (protocol 0 — never the
//: daemon's, so the host takes only `quit` from it and never drops the
//: daemon's own connection) and quit, gracefully. Pure (pinned under node).
function codeHostQuitFrames(token) {
  return (
    JSON.stringify({ t: "hello", token, protocol: 0, version: "desktop" }) +
    "\n" +
    JSON.stringify({ t: "quit", re: 1, graceful: true }) +
    "\n"
  );
}

// Tell the code host to stop its tools gracefully and go. Resolves true once
// it answered, false when there is none or it did not answer in time (it
// still stops by itself once it got the message). Never rejects.
function quitCodeHost(stateHome, timeoutMs) {
  return new Promise((resolve) => {
    const rec = codeHostRecord(stateHome);
    if (!rec) return resolve(false);
    let done = false;
    let buf = "";
    let sock = null;
    const finish = (value) => {
      if (done) return;
      done = true;
      try {
        if (sock) sock.destroy();
      } catch {
        /* already closed */
      }
      resolve(value);
    };
    try {
      sock = net.createConnection({ host: "127.0.0.1", port: rec.port }, () =>
        sock.write(codeHostQuitFrames(rec.token))
      );
    } catch {
      return finish(false);
    }
    sock.on("data", (chunk) => {
      buf += chunk.toString("utf8");
      if (/"re":\s*1\b/.test(buf)) finish(true);
    });
    sock.on("error", () => finish(false));
    sock.on("close", () => finish(false));
    setTimeout(() => finish(false), timeoutMs);
  });
}

// The updater keeps the last downloaded installer + its sha512 under
// %LOCALAPPDATA%/iron-jarvis-desktop-updater/pending — re-running it is a full
// repair (the v1.124.0 incident's installer was INTACT; only the extraction
// was interrupted). Returns the exe path only when the digest matches; never
// run a half-downloaded installer.
function findCachedInstaller() {
  try {
    // C2-28: Linux pending .deb/.AppImage files are not directly spawnable
    // (non-executable / lack +x), so Linux corrupt installs route cleanly to
    // the Releases page instead of throwing async EACCES on spawn.
    if (UPDATE_PLATFORM === "linux") return null;
    const base = process.env.LOCALAPPDATA;
    if (!base) return null;
    const normBase = String(base).trim().replace(/\//g, "\\");
    if (normBase.startsWith("\\\\") || normBase.startsWith("\\??\\") || normBase.includes("\0")) return null;
    const updaterDir = path.resolve(base, "iron-jarvis-desktop-updater");
    const pending = path.resolve(updaterDir, "pending");
    const osExempt = path.sep === "/" ? new Set(["/var", "/tmp", "/etc"]) : null;
    let cur = pending;
    for (let i = 0; i < 64; i += 1) {
      if (!osExempt || !osExempt.has(cur)) {
        const ancStat = fs.lstatSync(cur);
        if (ancStat.isSymbolicLink() || !ancStat.isDirectory()) return null;
      }
      const parent = path.dirname(cur);
      if (parent === cur) break;
      if (i === 63) return null;
      cur = parent;
    }
    const infoPath = path.join(pending, "update-info.json");
    const infoStat = fs.lstatSync(infoPath);
    if (infoStat.isSymbolicLink() || !infoStat.isFile()) return null;
    const info = JSON.parse(fs.readFileSync(infoPath, "utf8"));
    if (!info || typeof info.fileName !== "string" || !info.fileName) return null;
    // C2-28: fail closed when sha512 is missing/empty (never run unverified installers).
    if (typeof info.sha512 !== "string" || !info.sha512.trim()) return null;
    // C2-28 + C20-C7: reject path separators, ADS colons, NUL bytes, traversal segments,
    // and non-.exe script/batch files before spawn().
    if (
      info.fileName.includes("/") ||
      info.fileName.includes("\\") ||
      info.fileName.includes(":") ||
      info.fileName.includes("\0") ||
      info.fileName === "." ||
      info.fileName === ".." ||
      path.basename(info.fileName) !== info.fileName ||
      !/\.exe$/i.test(info.fileName)
    ) {
      return null;
    }
    const exe = path.resolve(pending, info.fileName);
    if (path.dirname(exe) !== pending) return null;
    const exeStat = fs.lstatSync(exe);
    if (exeStat.isSymbolicLink() || !exeStat.isFile()) return null;
    const realPending = fs.realpathSync(pending);
    const realExe = fs.realpathSync(exe);
    const cmp = (v) => (process.platform === "win32" ? v.toLowerCase() : v);
    if (cmp(path.dirname(realExe)) !== cmp(realPending)) return null;
    const digest = crypto.createHash("sha512").update(fs.readFileSync(realExe)).digest("base64");
    if (digest !== info.sha512) return null;
    return exe;
  } catch {
    return null;
  }
}

// Damaged-install dialog: name the damage precisely, then repair with one
// click when a verified installer is cached (else point at Releases). Quits
// either way — booting half-installed code would only corrupt trust further.
function handleCorruptInstall(result) {
  const examples = result.missing.concat(result.mismatched).slice(0, 5).join("\n    ");
  const cached = findCachedInstaller();
  const buttons = cached
    ? ["Repair now", "Open releases page", "Quit"]
    : ["Open releases page", "Quit"];
  const choice = dialog.showMessageBoxSync({
    type: "error",
    buttons,
    defaultId: 0,
    cancelId: buttons.length - 1,
    noLink: true,
    title: "Iron Jarvis — installation damaged",
    message: "The last update did not install completely.",
    detail:
      `${result.missing.length} bundled file(s) are missing and ${result.mismatched.length} ` +
      `have the wrong size (of ${result.checked} checked) — the installer was likely ` +
      "interrupted.\n\n" +
      (cached
        ? "Repair re-runs the already-downloaded installer."
        : releasesHow(RELEASES_LATEST_HOW)) +
      " Your data, settings, and sessions are untouched.\n\n" +
      `First affected files:\n    ${examples}`,
  });
  isQuitting = true;
  if (typeof disarmUpdaterForRestart === "function") {
    disarmUpdaterForRestart();
  } else {
    if (typeof _restartingApp !== "undefined") _restartingApp = true;
    if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
    try {
      if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
        _autoUpdater.autoInstallOnAppQuit = false;
      }
    } catch {
      /* updater gone */
    }
  }
  if (cached && choice === 0) {
    sweepOrphanDaemons(); // clear any locks BEFORE the installer extracts
    try {
      const child = spawn(cached, [], { detached: true, stdio: "ignore" });
      if (child && typeof child.on === "function") {
        child.on("error", (err) => {
          desktopLog("error", "[integrity] repair installer error:", err && err.message);
        });
      }
      if (child && typeof child.unref === "function") child.unref();
    } catch (err) {
      desktopLog("error", "[integrity] could not launch repair installer:", err && err.message);
      shell.openExternal("https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest");
    }
  } else if (choice === (cached ? 1 : 0)) {
    // Linux (v1.540.0, LX5): the list, since "latest" may not have its files yet.
    shell.openExternal(
      UPDATE_PLATFORM === "linux" ? RELEASES_PAGE : "https://github.com/RealDealCPA-VR/Iron-Jarvis/releases/latest"
    );
  }
  shutdown();
  app.quit();
}

// --- Window-state persistence -------------------------------------------

function flushWindowState() {
  if (saveBoundsTimer) {
    clearTimeout(saveBoundsTimer);
    saveBoundsTimer = null;
  }
  if (!userDataDir || !mainWin || mainWin.isDestroyed()) return;
  // Don't persist a minimized/fullscreen rectangle — restore should bring back
  // the last "normal" size.
  if (mainWin.isMinimized() || mainWin.isFullScreen()) return;
  windowState.saveBounds(userDataDir, mainWin.getBounds());
}

function scheduleSaveWindowState() {
  if (!mainWin || mainWin.isDestroyed()) return;
  if (mainWin.isMinimized() || mainWin.isFullScreen()) return;
  if (saveBoundsTimer) clearTimeout(saveBoundsTimer);
  saveBoundsTimer = setTimeout(() => {
    saveBoundsTimer = null;
    if (mainWin && !mainWin.isDestroyed() && mainWin.isVisible()) {
      windowState.saveBounds(userDataDir, mainWin.getBounds());
    }
  }, 600);
}

// Compute the BrowserWindow bounds to open with: restore the saved rect when it
// is still visible on a connected display; keep just the size (centered) when
// the saved position is off-screen; otherwise the shipped 1440x900 default.
function initialBounds() {
  const fallback = { ...windowState.DEFAULT_BOUNDS };
  const saved = windowState.loadBounds(userDataDir);
  if (!saved) return { bounds: fallback, center: true };
  if (windowState.isVisibleOnDisplay(saved, screen.getAllDisplays())) {
    return { bounds: saved, center: false };
  }
  // Size is usable but the monitor it lived on is gone -> keep size, recenter.
  return { bounds: { width: saved.width, height: saved.height }, center: true };
}

// --- Windows -------------------------------------------------------------

function createLoadingWindow() {
  loadingWin = new BrowserWindow({
    width: 520,
    height: 380,
    // The night blue loading.html paints (its --night), so the window shows
    // no other colour for the moment before the page draws.
    backgroundColor: "#041027",
    frame: false,
    resizable: false,
    center: true,
    show: true,
    title: "Starting Iron Jarvis…",
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  loadingWin.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  loadingWin.webContents.on("will-navigate", (event) => event.preventDefault());
  loadingWin.webContents.on("will-redirect", (event) => event.preventDefault());
  loadingWin.loadFile(path.join(__dirname, "loading.html"));
}

// Chromium's spellchecker underlines misspellings out of the box, but
// Electron shows NO context menu unless the app builds one — so corrections
// were invisible. This surfaces the dictionary suggestions (click to replace),
// add-to-dictionary, and the standard edit actions on right-click.
function installSpellcheckMenu(win) {
  win.webContents.on("context-menu", (_event, params) => {
    const items = [];
    for (const suggestion of params.dictionarySuggestions || []) {
      items.push({
        label: suggestion,
        click: () => win.webContents.replaceMisspelling(suggestion),
      });
    }
    if (params.misspelledWord) {
      if (items.length === 0) items.push({ label: "No suggestions", enabled: false });
      items.push(
        {
          label: `Add "${params.misspelledWord}" to dictionary`,
          click: () =>
            win.webContents.session.addWordToSpellCheckerDictionary(
              params.misspelledWord
            ),
        },
        { type: "separator" }
      );
    }
    if (params.isEditable) {
      items.push(
        { role: "cut", enabled: params.selectionText.length > 0 },
        { role: "copy", enabled: params.selectionText.length > 0 },
        { role: "paste" },
        { role: "selectAll" }
      );
    } else if (params.selectionText && params.selectionText.trim()) {
      items.push({ role: "copy" });
    }
    if (items.length > 0) Menu.buildFromTemplate(items).popup({ window: win });
  });
}

let mainWinReadyToShow = false;
let mainWinShowAllowed = true;

function revealMainWindow() {
  if (!mainWin || mainWin.isDestroyed()) return;
  mainWin.show();
  if (loadingWin && !loadingWin.isDestroyed()) loadingWin.close();
  loadingWin = null;
}

function notifyWindowDaemonReady(win, detail) {
  if (!win || win.isDestroyed()) return;
  try {
    const js =
      detail && typeof detail === "object"
        ? `window.dispatchEvent(new CustomEvent('ij-service-ready', { detail: ${JSON.stringify(detail)} }))`
        : "window.dispatchEvent(new Event('ij-service-ready'))";
    win.webContents.executeJavaScript(js).catch(() => {});
  } catch {
    /* renderer not ready yet — it will poll on mount */
  }
}

// P0-10 / C2-24: notify every live dashboard window (main window, pop-outs, quick answer).
function notifyAllWindowsDaemonReady(detail) {
  notifyWindowDaemonReady(mainWin, detail);
  if (typeof popouts !== "undefined" && popouts && typeof popouts.values === "function") {
    for (const win of popouts.values()) notifyWindowDaemonReady(win, detail);
  }
  if (typeof quickAnswerWin !== "undefined" && quickAnswerWin) {
    notifyWindowDaemonReady(quickAnswerWin, detail);
  }
}

// C2-49: delay post-resume peer sync so Wi-Fi/Tailscale finishes re-associating
// before probing peers, with a 10s socket timeout and one follow-up retry.
const PEER_SYNC_RESUME_DELAY_MS = 3500;
const PEER_SYNC_RETRY_DELAY_MS = 6000;
const PEER_SYNC_TIMEOUT_MS = 10000;

// P0-10 / P1-10 / C2-49: best-effort background peer model & phone-secure sync on wake.
function kickPeerSyncOnResume(opts = {}) {
  if (shuttingDown || isQuitting) return false;
  const isRetry = !!(opts && opts.isRetry);
  const timeoutMs =
    typeof PEER_SYNC_TIMEOUT_MS === "number" && PEER_SYNC_TIMEOUT_MS > 0
      ? PEER_SYNC_TIMEOUT_MS
      : 10000;
  const retryDelayMs =
    typeof PEER_SYNC_RETRY_DELAY_MS === "number" && PEER_SYNC_RETRY_DELAY_MS >= 0
      ? PEER_SYNC_RETRY_DELAY_MS
      : 6000;
  let retryArmed = false;
  const scheduleRetry = () => {
    if (isRetry || retryArmed || shuttingDown || isQuitting) return;
    retryArmed = true;
    if (kickPeerSyncOnResume._retryTimer) {
      clearTimeout(kickPeerSyncOnResume._retryTimer);
      kickPeerSyncOnResume._retryTimer = null;
    }
    const timer = setTimeout(() => {
      kickPeerSyncOnResume._retryTimer = null;
      kickPeerSyncOnResume({ isRetry: true });
    }, retryDelayMs);
    if (timer && typeof timer.unref === "function") timer.unref();
    kickPeerSyncOnResume._retryTimer = timer;
  };
  try {
    const headers = authToken ? { Authorization: `Bearer ${authToken}` } : {};
    const req = http.request(
      {
        host: "127.0.0.1",
        port: DAEMON_PORT,
        path: "/peers/sync",
        method: "POST",
        headers,
      },
      (res) => {
        if (res && typeof res.resume === "function") res.resume();
        if (res && typeof res.statusCode === "number" && res.statusCode >= 400) {
          scheduleRetry();
        }
      }
    );
    req.on("error", () => {
      scheduleRetry();
    });
    req.setTimeout(timeoutMs, () => {
      scheduleRetry();
      if (typeof req.destroy === "function") req.destroy();
    });
    req.end();
    return true;
  } catch {
    scheduleRetry();
    return false;
  }
}

function handlePowerSuspend() {
  _systemSuspended = true;
  _dwMissed = 0;
  // C3-C10: also reset renderer watchdog counters & cancel pending unresponsive timer.
  if (typeof _wdMissed !== "undefined") _wdMissed = 0;
  if (typeof _wdUnresponsiveTimer !== "undefined" && _wdUnresponsiveTimer) {
    clearTimeout(_wdUnresponsiveTimer);
    _wdUnresponsiveTimer = null;
  }
  if (typeof kickPeerSyncOnResume === "function") {
    if (kickPeerSyncOnResume._resumeTimer) {
      clearTimeout(kickPeerSyncOnResume._resumeTimer);
      kickPeerSyncOnResume._resumeTimer = null;
    }
    if (kickPeerSyncOnResume._retryTimer) {
      clearTimeout(kickPeerSyncOnResume._retryTimer);
      kickPeerSyncOnResume._retryTimer = null;
    }
  }
  desktopLog("warn", "[power] system suspended — pausing daemon and renderer watchdogs");
}

function handlePowerResume() {
  _systemSuspended = false;
  _resumeGraceUntil = Date.now() + RESUME_WATCHDOG_GRACE_MS;
  _dwMissed = 0;
  // C3-C10: also reset renderer watchdog state for the post-resume grace window.
  if (typeof _wdMissed !== "undefined") _wdMissed = 0;
  if (typeof _wdUnresponsiveTimer !== "undefined" && _wdUnresponsiveTimer) {
    clearTimeout(_wdUnresponsiveTimer);
    _wdUnresponsiveTimer = null;
  }
  desktopLog("warn", "[power] system resumed — 15s watchdog grace, reconnecting events and scheduling peer sync");
  reconnectDaemonEvents();
  notifyAllWindowsDaemonReady({ reason: "resume" });
  const delayMs =
    typeof PEER_SYNC_RESUME_DELAY_MS === "number" && PEER_SYNC_RESUME_DELAY_MS >= 0
      ? PEER_SYNC_RESUME_DELAY_MS
      : 3500;
  if (kickPeerSyncOnResume._resumeTimer) {
    clearTimeout(kickPeerSyncOnResume._resumeTimer);
    kickPeerSyncOnResume._resumeTimer = null;
  }
  const timer = setTimeout(() => {
    kickPeerSyncOnResume._resumeTimer = null;
    kickPeerSyncOnResume();
  }, delayMs);
  if (timer && typeof timer.unref === "function") timer.unref();
  kickPeerSyncOnResume._resumeTimer = timer;
}

function prewarmMainWindow() {
  if (START_HIDDEN || shuttingDown || bootComplete || (mainWin && !mainWin.isDestroyed())) return;
  createMainWindow({ prewarm: true });
}

function discardPrewarmedMainWindow() {
  if (!mainWin || mainWin.isDestroyed() || mainWinShowAllowed) return;
  const win = mainWin;
  mainWin = null;
  mainWinReadyToShow = false;
  mainWinShowAllowed = true;
  try {
    win.destroy();
  } catch {
    /* already gone */
  }
}

function onDashboardReady() {
  prewarmMainWindow();
}

function createMainWindow() {
  const opts = arguments[0] || {};
  const prewarm = !!(opts && opts.prewarm);
  // Promoting a window that was pre-warmed while the daemon finished booting:
  // Chromium + Next.js + React are already loaded, so reveal immediately and
  // notify the renderer that the daemon is ready.
  if (!prewarm && mainWin && !mainWin.isDestroyed()) {
    mainWinShowAllowed = true;
    notifyWindowDaemonReady(mainWin);
    if (mainWinReadyToShow) revealMainWindow();
    if (pendingProtocolPath) {
      mainWin.loadURL(`${DASHBOARD_URL}${pendingProtocolPath}`);
      pendingProtocolPath = "";
    }
    return;
  }
  mainWinReadyToShow = false;
  mainWinShowAllowed = !prewarm;
  const { bounds, center } = initialBounds();

  mainWin = new BrowserWindow({
    width: bounds.width,
    height: bounds.height,
    ...(center ? { center: true } : { x: bounds.x, y: bounds.y }),
    backgroundColor: "#0a0a0f",
    show: false,
    title: "Iron Jarvis",
    // Custom title bar (v1.111.0) — the frontier-desktop chrome the user asked
    // for: the app draws its own top strip (hamburger · mark · global search)
    // while close/max/min stay NATIVE via the Windows controls overlay, so
    // Win11 snap layouts and OS conventions keep working. The dashboard's
    // <TitleBar> owns the strip; height here must match its h-10 (40px), or
    // the native buttons misalign against our row. Browser mode is unaffected
    // (no overlay outside Electron — the bar just renders as a normal header).
    titleBarStyle: "hidden",
    titleBarOverlay: {
      color: "#0a0a0f", // matches backgroundColor: the strip reads as one piece
      symbolColor: "#a6b0ba", // window-control glyphs: zinc, not pure white
      height: 40,
    },
    icon: windowIcon(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true, // OS spellchecker on Windows; suggestions via context menu
    },
  });
  installSpellcheckMenu(mainWin);
  // v1.249.0 (R-04): Windows warns a top-level window that the session is
  // ending before it terminates anything — record it so the supervisor reads
  // the children's deaths correctly.
  mainWin.on("session-end", () => markWindowsSessionEnding("ending this session"));
  // 37-b: opened while the talk key's microphone is open, its taskbar button
  // wears the microphone badge too.
  watchMainForListening(mainWin);
  // 36-c: and Quick Ask's progress or ready dot, while one is showing.
  watchMainForQuickSigns(mainWin);

  mainWin.once("ready-to-show", () => {
    mainWinReadyToShow = true;
    if (mainWinShowAllowed) revealMainWindow();
  });

  // Safety net for the token (C8-C11): skip non-dashboard URLs (e.g.
  // chrome-error://chromewebdata/) and only latch tokenEnsured once
  // localStorage actually succeeds ("set" or "present"), never on "error"
  // or a rejected promise.
  let tokenEnsured = false;
  let tokenEnsureInFlight = false;
  mainWin.webContents.on("did-finish-load", () => {
    if (tokenEnsured || tokenEnsureInFlight || !authToken) return;
    if (!mainWin || mainWin.isDestroyed()) return;
    if (typeof mainWin.webContents.getURL === "function" && !isDashboardUrl(mainWin.webContents.getURL())) return;
    const lit = JSON.stringify(authToken);
    const js =
      "(() => { try {" +
      `  if (localStorage.getItem('ij_token') !== ${lit}) {` +
      `    localStorage.setItem('ij_token', ${lit}); return 'set';` +
      "  } return 'present';" +
      "} catch (e) { return 'error'; } })()";
    tokenEnsureInFlight = true;
    mainWin.webContents
      .executeJavaScript(js)
      .then((result) => {
        tokenEnsureInFlight = false;
        if (result === "set" || result === "present") {
          tokenEnsured = true;
          if (result === "set" && mainWin && !mainWin.isDestroyed()) {
            // Token was missing when the page first loaded -> reload so the
            // already-issued (and any future) requests re-run WITH the token.
            mainWin.webContents.reload();
          }
        }
      })
      .catch((err) => {
        tokenEnsureInFlight = false;
        desktopLog("error", "[token] localStorage ensure failed:", err && err.message);
      });
  });

  // Open target=_blank / external links in the system browser, not in-app.
  mainWin.webContents.setWindowOpenHandler(({ url }) => {
    openExternalIfSafe(url);
    return { action: "deny" };
  });

  // Keep navigation inside the dashboard origin; everything else → browser.
  mainWin.webContents.on("will-navigate", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
    }
  });
  // A server-side redirect never fires will-navigate, so guard it too: without
  // this, a dashboard-origin URL that 302s off-origin lands in the window with
  // the preload still attached.
  mainWin.webContents.on("will-redirect", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
    }
  });

  // Persist size/position as the user moves/resizes.
  mainWin.on("resize", scheduleSaveWindowState);
  mainWin.on("move", scheduleSaveWindowState);

  // User-controlled close behavior. When the preference is set we honor it
  // directly; when it's undecided we prompt once (default button = Quit, the
  // fresh-install default) and optionally remember the answer. An explicit Quit
  // (isQuitting, e.g. tray/app-menu Quit) always falls straight through.
  mainWin.on("close", (event) => {
    flushWindowState();
    if (isQuitting) return;

    if (keepRunningPref === true) {
      event.preventDefault();
      hideToTray();
      return;
    }
    if (keepRunningPref === false) {
      // Fully quit: let this close proceed; before-quit tears down the children.
      isQuitting = true;
      app.quit();
      return;
    }

    // Undecided -> ask. Cancel the close now and act on the async answer. (The
    // sync dialog can't return the checkbox state, so we use the async form and
    // always preventDefault first, then hide/quit once the user responds.)
    event.preventDefault();
    dialog
      .showMessageBox(mainWin, {
        type: "question",
        buttons: ["Keep running", "Quit completely"],
        defaultId: 1, // Enter = Quit (the fresh-install default)
        cancelId: 0, // Esc aborts the teardown (safe: keep running)
        noLink: true,
        title: "Close Iron Jarvis?",
        message: "Keep Iron Jarvis running in the background?",
        detail:
          "Keeping it running lets schedules, rules and webhooks stay active " +
          "while the window is closed. Quitting stops everything until you next open the app.",
        checkboxLabel: "Remember my choice",
        checkboxChecked: false,
      })
      .then(({ response, checkboxChecked }) => {
        const keepRunning = response === 0;
        if (checkboxChecked) setKeepRunningPref(keepRunning);
        if (keepRunning) {
          hideToTray();
        } else {
          isQuitting = true;
          app.quit();
        }
      })
      .catch((err) => {
        // On a dialog failure don't tear anything down — hide to the tray; the
        // user can still Quit explicitly from the tray/app menu.
        desktopLog("error", "[close] prompt failed:", err && err.message);
        hideToTray();
      });
  });

  mainWin.on("closed", () => {
    mainWin = null;
    mainWinReadyToShow = false;
    mainWinShowAllowed = true;
    // v1.361.0 (lane 11A): closed to the tray, ONE pop-out speaks for the app.
    announcePopoutSpeaker();
  });
  // v1.361.0 (lane 11A): the main window speaks again; every pop-out is quiet.
  announcePopoutSpeaker();

  // A frozen or crashed renderer must self-heal, never strand the user
  // (v1.130.0). Attached per-creation: hide-to-tray destroys the window and
  // showMainWindow rebuilds it, so the watchdog rides every incarnation.
  installRendererWatchdog(mainWin);
  installDashboardReloadOnFailure(mainWin);

  mainWin.loadURL(DASHBOARD_URL);
  // v1.264.0: a window born from an ironjarvis:// link opens at that page —
  // AFTER the root load above, which tests/test_desktop_reliability_v1226.py
  // pins as this function's tail.
  if (pendingProtocolPath) {
    mainWin.loadURL(`${DASHBOARD_URL}${pendingProtocolPath}`);
    pendingProtocolPath = "";
  }
}

// A dashboard-child outage used to strand the window on Chromium's error page
// for good (v1.226.0, F-E-7): a reload during the 1-60s restart window failed
// and nothing ever retried. Wait for the dashboard to answer with the Iron
// Jarvis app again, then load it. -3 is ERR_ABORTED — a navigation superseded
// by another one — not a failure.
// That wait was ONE-SHOT (v1.229.0, audit D1): after 60 s it gave up and a
// dashboard the ladder brought back five minutes later never reached the
// window. It now loops while the window sits on the error page, pauses only
// when the ladder has given up on the dashboard, and is re-armed by every
// dashboard spawn (startService).
let _dashboardReloadPending = false;
let _dashboardLoadFailed = false; // the main frame is on Chromium's error page
let _dashboardReloadWc = null;
function armDashboardReload() {
  if (!_dashboardLoadFailed || _dashboardReloadPending) return;
  const wc = _dashboardReloadWc;
  if (!wc || wc.isDestroyed()) {
    _dashboardLoadFailed = false;
    return;
  }
  const rec = _services.dashboard;
  if (rec && rec.capped) return; // nothing is coming back until the tray Restart
  _dashboardReloadPending = true;
  waitForDashboard(60000, 500)
    .then(() => {
      _dashboardReloadPending = false;
      _dashboardLoadFailed = false; // a failed loadURL sets it again via did-fail-load
      if (!wc.isDestroyed()) wc.loadURL(DASHBOARD_URL);
    })
    .catch(() => {
      _dashboardReloadPending = false;
      armDashboardReload(); // still on the error page — keep waiting
    });
}
function installDashboardReloadOnFailure(win) {
  const wc = win.webContents;
  wc.on("did-fail-load", (_e, code, _desc, url, isMainFrame) => {
    if (code === -3 || !isMainFrame || !isDashboardUrl(url)) return;
    _dashboardLoadFailed = true;
    _dashboardReloadWc = wc;
    if (!_dashboardReloadPending) {
      desktopLog("warn", `[window] dashboard load failed (${code}) — waiting for the dashboard to come back`);
    }
    armDashboardReload();
  });
  wc.on("destroyed", () => {
    if (_dashboardReloadWc === wc) {
      _dashboardReloadWc = null;
      _dashboardLoadFailed = false;
    }
  });
}

// Show (and if necessary recreate) the main window — used by the tray, the
// global hotkey, and a second app launch.
function showMainWindow() {
  if (mainWin && !mainWin.isDestroyed()) {
    if (mainWin.isMinimized()) mainWin.restore();
    if (!mainWin.isVisible()) mainWin.show();
    mainWin.focus();
  } else {
    // Window was torn down but the app is still alive in the tray -> rebuild it.
    createMainWindow();
  }
}

// --- Spotlight: global quick-task overlay --------------------------------
// A frameless always-on-top input that opens ANYWHERE in Windows on
// Ctrl+Shift+Space: type what you want, Enter, and the main window opens on a
// new chat with those words sent (v1.506.0, north-star 6.5: `runSpotlightTask`
// below). This is the daily-driver gesture that makes Iron Jarvis ambient,
// not an app you have to go open.

// A tiny promise-based HTTP call to OUR daemon from the MAIN process (Node http,
// so no browser Origin/CORS — the Host/Origin guard passes) with the bearer.
function daemonRequest(method, apiPath, body) {
  return new Promise((resolve, reject) => {
    const payload = body ? Buffer.from(JSON.stringify(body)) : null;
    const req = http.request(
      {
        host: "127.0.0.1",
        port: DAEMON_PORT,
        path: apiPath,
        method,
        headers: {
          "Content-Type": "application/json",
          ...(payload ? { "Content-Length": payload.length } : {}),
          ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
        },
      },
      (res) => {
        let data = "";
        res.setEncoding("utf8");
        res.on("data", (c) => (data += c));
        res.on("end", () => {
          let json = null;
          try {
            json = data ? JSON.parse(data) : null;
          } catch {
            /* non-JSON */
          }
          if (res.statusCode >= 200 && res.statusCode < 300) resolve(json);
          else reject(new Error((json && json.detail) || `HTTP ${res.statusCode}`));
        });
      }
    );
    req.on("error", reject);
    req.setTimeout(15000, () => req.destroy(new Error("Iron Jarvis did not answer in time")));
    if (payload) req.write(payload);
    req.end();
  });
}

// --- Shared /events WebSocket for main-process watchers (S1) ----------------
// One lightweight WebSocket to the daemon's /events bus so desktopTaskTick,
// installAskWatcher, and installKeepAwake react immediately to relevant events
// and back off their fallback timers to 60s while idle and connected.
const DAEMON_EVENTS_RETRY_BASE_MS = 2500;
const DAEMON_EVENTS_RETRY_CAP_MS = 30000;
const _daemonEventListeners = new Set();
const _daemonEventConnectListeners = new Set();
let _daemonEventsWs = null;
let _daemonEventsConnected = false;
let _daemonEventsLastId = "";
let _daemonEventsAttempts = 0;
let _daemonEventsRetryTimer = null;
let _daemonEventsStarted = false;

function daemonEventsConnected() {
  return _daemonEventsConnected;
}

function onDaemonEvent(onEvent, onReconnect) {
  if (typeof onEvent === "function") _daemonEventListeners.add(onEvent);
  if (typeof onReconnect === "function") _daemonEventConnectListeners.add(onReconnect);
}

function isAskTriggerEvent(ev) {
  const type = ev && typeof ev.type === "string" ? ev.type : "";
  if (!type) return false;
  if (type.startsWith("approval.") || type.startsWith("terminal.") || type.startsWith("pane.")) return true;
  if (typeof RUN_OUTCOME_AUDIT_TYPES === "string" && RUN_OUTCOME_AUDIT_TYPES.split(",").includes(type)) return true;
  return false;
}

function isKeepAwakeTriggerEvent(ev) {
  const type = ev && typeof ev.type === "string" ? ev.type : "";
  if (!type) return false;
  return (
    type === "desktop.acting" ||
    type.startsWith("chat.") ||
    type.startsWith("session.") ||
    type.startsWith("workflow.") ||
    type.startsWith("build.") ||
    type.startsWith("terminal.") ||
    type.startsWith("settings.") ||
    type.startsWith("night.") ||
    type.startsWith("mission.") ||
    type.startsWith("browser.") ||
    type.startsWith("approval.")
  );
}

function _scheduleDaemonEventsRetry() {
  if (shuttingDown || isQuitting || !_daemonEventsStarted) return;
  if (_daemonEventsRetryTimer) clearTimeout(_daemonEventsRetryTimer);
  const delay = Math.min(DAEMON_EVENTS_RETRY_CAP_MS, DAEMON_EVENTS_RETRY_BASE_MS * Math.pow(2, _daemonEventsAttempts));
  _daemonEventsAttempts += 1;
  _daemonEventsRetryTimer = setTimeout(() => {
    _daemonEventsRetryTimer = null;
    _connectDaemonEvents();
  }, delay);
  if (_daemonEventsRetryTimer && typeof _daemonEventsRetryTimer.unref === "function") {
    _daemonEventsRetryTimer.unref();
  }
}

let _daemonEventsForceReconnected = false;
// C2-24: tear down and reconnect /events if no frame (including keepalive ping)
// arrives within 65s.
const DAEMON_EVENTS_STALE_MS = 65000;

function _connectDaemonEvents() {
  if (shuttingDown || isQuitting || !_daemonEventsStarted || _daemonEventsWs) return;
  const WS = typeof WebSocket === "function" ? WebSocket : null;
  if (!WS) return;
  const params = [];
  if (authToken) params.push(`token=${encodeURIComponent(authToken)}`);
  if (_daemonEventsLastId) params.push(`since=${encodeURIComponent(_daemonEventsLastId)}`);
  const qs = params.length ? `?${params.join("&")}` : "";
  let ws;
  try {
    ws = new WS(`ws://127.0.0.1:${DAEMON_PORT}/events${qs}`);
  } catch {
    _scheduleDaemonEventsRetry();
    return;
  }
  _daemonEventsWs = ws;
  const staleMs =
    typeof DAEMON_EVENTS_STALE_MS === "number" && DAEMON_EVENTS_STALE_MS > 0
      ? DAEMON_EVENTS_STALE_MS
      : 65000;
  const clearStale = () => {
    if (ws._ijStaleTimer) {
      clearTimeout(ws._ijStaleTimer);
      ws._ijStaleTimer = null;
    }
  };
  const armStale = () => {
    clearStale();
    if (shuttingDown || isQuitting || !_daemonEventsStarted || ws !== _daemonEventsWs) return;
    const t = setTimeout(() => {
      ws._ijStaleTimer = null;
      if (ws !== _daemonEventsWs) return;
      _daemonEventsWs = null;
      _daemonEventsConnected = false;
      _daemonEventsForceReconnected = true;
      ws.onopen = null;
      ws.onmessage = null;
      ws.onclose = null;
      ws.onerror = null;
      try {
        ws.close();
      } catch {
        /* ignore */
      }
      _scheduleDaemonEventsRetry();
    }, staleMs);
    if (t && typeof t.unref === "function") t.unref();
    ws._ijStaleTimer = t;
  };
  // C3-C11: arm stale timer immediately so a stalled HTTP Upgrade handshake
  // (stuck in CONNECTING) is bounded by DAEMON_EVENTS_STALE_MS.
  armStale();
  ws.onopen = () => {
    if (ws !== _daemonEventsWs) return;
    const reconnected = _daemonEventsAttempts > 0 || _daemonEventsForceReconnected;
    _daemonEventsForceReconnected = false;
    _daemonEventsAttempts = 0;
    _daemonEventsConnected = true;
    if (typeof recordReadyLinuxDaemonPid === "function") recordReadyLinuxDaemonPid();
    armStale();
    if (reconnected) {
      for (const fn of _daemonEventConnectListeners) {
        try {
          fn();
        } catch {
          /* ignore */
        }
      }
    }
  };
  ws.onmessage = (ev) => {
    if (ws !== _daemonEventsWs) return;
    // C2-24: reset stale-socket watchdog on EVERY frame (including keepalive pings).
    armStale();
    let data = null;
    try {
      data = JSON.parse(String(ev && ev.data));
    } catch {
      return;
    }
    if (!data || typeof data !== "object") return;
    // P0-10: ignore lightweight /events keepalive pings cleanly (no cursor overwrite).
    if (data.type === "ping") return;
    if (typeof data.id === "string" && data.id) _daemonEventsLastId = data.id;
    for (const fn of _daemonEventListeners) {
      try {
        fn(data);
      } catch {
        /* ignore */
      }
    }
  };
  ws.onclose = () => {
    clearStale();
    if (ws !== _daemonEventsWs) return;
    _daemonEventsWs = null;
    _daemonEventsConnected = false;
    _scheduleDaemonEventsRetry();
  };
  ws.onerror = () => {
    clearStale();
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  };
}

function installDaemonEvents() {
  if (_daemonEventsStarted) return;
  _daemonEventsStarted = true;
  _connectDaemonEvents();
}

// P0-10: force-drop any stale half-open /events socket on OS wake and
// reconnect immediately with backoff reset.
function reconnectDaemonEvents() {
  if (shuttingDown || isQuitting || !_daemonEventsStarted) return;
  if (_daemonEventsRetryTimer) {
    clearTimeout(_daemonEventsRetryTimer);
    _daemonEventsRetryTimer = null;
  }
  const ws = _daemonEventsWs;
  _daemonEventsWs = null;
  _daemonEventsConnected = false;
  if (ws) {
    if (ws._ijStaleTimer) {
      clearTimeout(ws._ijStaleTimer);
      ws._ijStaleTimer = null;
    }
    ws.onopen = null;
    ws.onmessage = null;
    ws.onclose = null;
    ws.onerror = null;
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  }
  _daemonEventsForceReconnected = true;
  _daemonEventsAttempts = 0;
  _connectDaemonEvents();
}

function closeDaemonEvents() {
  _daemonEventsStarted = false;
  _daemonEventsConnected = false;
  _daemonEventsForceReconnected = false;
  if (_daemonEventsRetryTimer) {
    clearTimeout(_daemonEventsRetryTimer);
    _daemonEventsRetryTimer = null;
  }
  if (_daemonEventsWs && _daemonEventsWs._ijStaleTimer) {
    clearTimeout(_daemonEventsWs._ijStaleTimer);
    _daemonEventsWs._ijStaleTimer = null;
  }
  const ws = _daemonEventsWs;
  _daemonEventsWs = null;
  if (ws) {
    ws.onopen = null;
    ws.onmessage = null;
    ws.onclose = null;
    ws.onerror = null;
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  }
}

function createSpotlightWindow() {
  if (spotlightWin && !spotlightWin.isDestroyed()) return spotlightWin;
  const { width } = screen.getPrimaryDisplay().workAreaSize;
  const w = 620;
  spotlightWin = new BrowserWindow({
    width: w,
    // 36-b: room for multiline input, the three presses and chips under the box.
    height: 260,
    x: Math.round((width - w) / 2),
    y: 180,
    frame: false,
    transparent: true,
    resizable: false,
    movable: true,
    show: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    fullscreenable: false,
    backgroundColor: "#00000000",
    webPreferences: {
      preload: path.join(__dirname, "spotlight-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
    },
  });
  installSpellcheckMenu(spotlightWin);
  spotlightWin.setAlwaysOnTop(true, "screen-saver");
  spotlightWin.loadFile(path.join(__dirname, "spotlight.html"));
  // 36-b / C17-C15: a file dropped on the box is added by the page (spotlight.html
  // prevents the drop's default); the box's page is never replaced, redirected,
  // or allowed to spawn popups.
  spotlightWin.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  spotlightWin.webContents.on("will-navigate", (event) => event.preventDefault());
  spotlightWin.webContents.on("will-redirect", (event) => event.preventDefault());
  // Close it if it loses focus (feels like a real spotlight). 36-b: not while
  // it holds something the user put there (typed words, a chip), so a click
  // away to start dragging a file in keeps it, and not while its own press
  // works (the screen picture hides it; the file picker takes the focus).
  spotlightWin.on("blur", () => {
    if (!spotlightWin || spotlightWin.isDestroyed()) return;
    if (spotlightKeepsOnBlur()) return;
    spotlightWin.hide();
  });
  // v1.333.0: a hidden overlay kept its whole renderer process alive for the
  // life of the app, used once a day or never again. After
  // SPOTLIGHT_IDLE_DESTROY_MS hidden it is destroyed; the next hotkey builds
  // it again exactly as the first one of the day does.
  const win = spotlightWin;
  win.on("hide", () => scheduleSpotlightDestroy(win));
  win.on("show", () => cancelSpotlightDestroy());
  win.on("show", () => {
    if (typeof syncSpotlightTheme === "function") syncSpotlightTheme();
  });
  win.webContents.on("did-finish-load", () => {
    if (typeof syncSpotlightTheme === "function") syncSpotlightTheme();
  });
  spotlightWin.on("closed", () => {
    cancelSpotlightDestroy();
    spotlightWin = null;
  });
  return spotlightWin;
}

const SPOTLIGHT_IDLE_DESTROY_MS = 10 * 60 * 1000;
let _spotlightDestroyTimer = null;

function cancelSpotlightDestroy() {
  if (_spotlightDestroyTimer) clearTimeout(_spotlightDestroyTimer);
  _spotlightDestroyTimer = null;
}

function scheduleSpotlightDestroy(win) {
  cancelSpotlightDestroy();
  _spotlightDestroyTimer = setTimeout(() => {
    _spotlightDestroyTimer = null;
    // Only the window that went hidden, and only while it is STILL hidden.
    if (!win || win.isDestroyed() || win.isVisible()) return;
    win.destroy();
  }, SPOTLIGHT_IDLE_DESTROY_MS);
  if (typeof _spotlightDestroyTimer.unref === "function") _spotlightDestroyTimer.unref();
}

// Next leaps 35-a: the thin border Jarvis draws on ANOTHER program's window
// while it reads it (desktop_look). The dashboard hears the daemon's
// `desktop.reading` event (start / end, one id per read) and asks for it
// through the preload's `desktopOverlay`; the window exists only while Jarvis
// reads: it ignores the mouse, never takes the focus, is not in the taskbar,
// and closes itself after DESKTOP_OVERLAY_MAX_MS whatever happens (a lost
// "end" never leaves a border behind). At most DESKTOP_OVERLAY_MAX at once.
const DESKTOP_OVERLAY_MAX_MS = 120 * 1000;
const DESKTOP_OVERLAY_MAX = 4;
const desktopOverlays = new Map(); // read id -> { win, timer }

/** The window's place from the daemon (`[left, top, right, bottom]`, in the
 *  screen's own pixels) as a rectangle in the window system's units, or null
 *  for anything that is not four finite numbers making a real rectangle. */
function desktopOverlayBounds(rect) {
  if (!Array.isArray(rect) || rect.length !== 4) return null;
  const [left, top, right, bottom] = rect.map(Number);
  if (![left, top, right, bottom].every(Number.isFinite)) return null;
  const width = Math.round(right - left);
  const height = Math.round(bottom - top);
  if (width < 8 || height < 8 || width > 20000 || height > 20000) return null;
  let r = { x: Math.round(left), y: Math.round(top), width, height };
  try {
    if (process.platform === "win32" && typeof screen.screenToDipRect === "function") {
      r = screen.screenToDipRect(null, r);
    }
  } catch {
    /* keep the pixels: a border slightly off beats none */
  }
  return r;
}

function closeDesktopOverlay(id) {
  const key = String(id || "");
  const entry = desktopOverlays.get(key);
  if (!entry) return false;
  desktopOverlays.delete(key);
  clearTimeout(entry.timer);
  try {
    if (!entry.win.isDestroyed()) entry.win.destroy();
  } catch {
    /* already gone */
  }
  return true;
}

function openDesktopOverlay(payload) {
  const p = payload && typeof payload === "object" ? payload : {};
  const id = String(p.id || "").slice(0, 64);
  if (!id) return false;
  if (desktopOverlays.has(id)) return true; // two dashboard windows heard the same read
  const bounds = desktopOverlayBounds(p.rect);
  if (!bounds) return false;
  if (desktopOverlays.size >= DESKTOP_OVERLAY_MAX) {
    closeDesktopOverlay(desktopOverlays.keys().next().value);
  }
  const win = new BrowserWindow({
    ...bounds,
    frame: false,
    transparent: true,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    focusable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    hasShadow: false,
    show: false,
    backgroundColor: "#00000000",
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  win.setIgnoreMouseEvents(true);
  win.setAlwaysOnTop(true, "screen-saver");
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.webContents.on("will-redirect", (event) => event.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const program = String(p.program || "").slice(0, 80);
  win.loadFile(path.join(__dirname, "reading-border.html"), { query: { program } }).catch(() => {});
  win.once("ready-to-show", () => {
    if (!win.isDestroyed()) win.showInactive();
  });
  const timer = setTimeout(() => closeDesktopOverlay(id), DESKTOP_OVERLAY_MAX_MS);
  if (typeof timer.unref === "function") timer.unref();
  win.on("closed", () => {
    const entry = desktopOverlays.get(id);
    if (entry && entry.win === win) {
      clearTimeout(entry.timer);
      desktopOverlays.delete(id);
    }
  });
  desktopOverlays.set(id, { win, timer });
  return true;
}

// Next leaps 35-b: while Jarvis ACTS in another program's window
// (desktop_press / desktop_type / desktop_choose / desktop_key), the dashboard
// hears the daemon's `desktop.acting` event (start / end, one id per action)
// and asks for a border like the reading one, with a pointer where Jarvis
// acts and the words of what it does (acting-border.html: it ignores the
// mouse and never takes the focus). Beside the window sits a small Stop
// button (acting-stop.html, never takes the focus either), and a global Stop
// key is registered. Both call the daemon's POST /desktop/stop, which cancels
// the calls under way at once and refuses the next ones in those replies.
// The button and key stay DESKTOP_ACTING_LINGER_MS after the last action
// ended (a run between two steps can still be stopped), then go away, and the
// key is registered only while they are up. Electron (42) has no accelerator
// for the Break key, so the key ladder is Ctrl+Alt+Esc, then Ctrl+Alt+F12.
// H-15: the Stop button and key come up for EVERY action, also when the
// border cannot be placed (no rectangle that gives bounds), and once they are
// up this app tells the daemon (POST /desktop/acting/shown {id}): the daemon
// does nothing in the window until it hears that, so with no desktop app (a
// chat in a plain browser tab) Jarvis does not act and says why.
const DESKTOP_ACTING_STOP_LADDER = ["Control+Alt+Escape", "Control+Alt+F12"];
const DESKTOP_ACTING_LINGER_MS = 15 * 1000;
const DESKTOP_ACTING_STOPPED_MS = 3 * 1000; // "Stopped" stays this long, then the button goes
const DESKTOP_ACTING_STOP_W = 260;
const DESKTOP_ACTING_STOP_H = 48;
const desktopActing = new Map(); // action id -> { win, timer }
const actingStop = { win: null, accel: null, linger: null, near: null, ready: false, waiting: [] };

/** Tell the daemon the Stop button and key are up for the action `id`. */
function tellActingShown(id) {
  daemonRequest("POST", "/desktop/acting/shown", { id: String(id || "") }).catch((err) => {
    desktopLog("warn", "[desktop] the Stop control's word did not reach the daemon:", err && err.message);
  });
}

/** The pointer's place (`[x, y]` in the screen's own pixels) inside the
 *  border's rectangle, in the window system's units; null when it is not two
 *  finite numbers inside the window. */
function desktopActingPoint(point, bounds) {
  if (!Array.isArray(point) || point.length !== 2) return null;
  const [x, y] = point.map(Number);
  if (![x, y].every(Number.isFinite)) return null;
  let p = { x: Math.round(x), y: Math.round(y) };
  try {
    if (process.platform === "win32" && typeof screen.screenToDipPoint === "function") {
      p = screen.screenToDipPoint(p);
    }
  } catch {
    /* keep the pixels */
  }
  const rx = Math.round(p.x - bounds.x);
  const ry = Math.round(p.y - bounds.y);
  if (rx < 0 || ry < 0 || rx > bounds.width || ry > bounds.height) return null;
  return { x: rx, y: ry };
}

/** The Stop button's place: just above the acting window's top right corner,
 *  or inside it when there is no room above, kept on the window's screen. */
function desktopActingStopBounds(near) {
  let area = null;
  try {
    area = (near ? screen.getDisplayMatching(near) : screen.getPrimaryDisplay()).workArea;
  } catch {
    area = { x: 0, y: 0, width: 1280, height: 720 };
  }
  const w = DESKTOP_ACTING_STOP_W;
  const h = DESKTOP_ACTING_STOP_H;
  let x = near ? near.x + near.width - w : area.x + area.width - w - 16;
  let y = near ? near.y - h - 4 : area.y + 16;
  if (near && y < area.y) y = near.y + 8;
  x = Math.min(Math.max(x, area.x), area.x + area.width - w);
  y = Math.min(Math.max(y, area.y), area.y + area.height - h);
  return { x: Math.round(x), y: Math.round(y), width: w, height: h };
}

function closeActingStop() {
  if (actingStop.linger) clearTimeout(actingStop.linger);
  actingStop.linger = null;
  if (actingStop.accel) {
    try {
      globalShortcut.unregister(actingStop.accel);
    } catch {
      /* already gone */
    }
    actingStop.accel = null;
  }
  const win = actingStop.win;
  actingStop.win = null;
  actingStop.near = null;
  actingStop.ready = false;
  actingStop.waiting = [];
  try {
    if (win && !win.isDestroyed()) win.destroy();
  } catch {
    /* already gone */
  }
}

/** Keep the Stop button and key up while an action runs; once none runs, they
 *  stay DESKTOP_ACTING_LINGER_MS more, then go. */
function lingerActingStop(ms = DESKTOP_ACTING_LINGER_MS) {
  if (desktopActing.size > 0) return;
  if (actingStop.linger) clearTimeout(actingStop.linger);
  actingStop.linger = setTimeout(() => {
    actingStop.linger = null;
    if (desktopActing.size === 0) closeActingStop();
  }, ms);
  if (typeof actingStop.linger.unref === "function") actingStop.linger.unref();
}

function openActingStop(near, id) {
  if (actingStop.linger) clearTimeout(actingStop.linger);
  actingStop.linger = null;
  if (!actingStop.accel) {
    actingStop.accel = registerLadder(DESKTOP_ACTING_STOP_LADDER, () => stopDesktopActing("key"));
  }
  if (actingStop.win && !actingStop.win.isDestroyed()) {
    if (id) {
      if (actingStop.ready) tellActingShown(id);
      else actingStop.waiting.push(id);
    }
    if (near && (!actingStop.near || near.x !== actingStop.near.x || near.y !== actingStop.near.y)) {
      actingStop.near = near;
      try {
        actingStop.win.setBounds(desktopActingStopBounds(near));
      } catch {
        /* it stays where it was */
      }
    }
    return;
  }
  actingStop.near = near || null;
  actingStop.ready = false;
  actingStop.waiting = id ? [id] : [];
  const win = new BrowserWindow({
    ...desktopActingStopBounds(near),
    frame: false,
    transparent: true,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    focusable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    hasShadow: false,
    show: false,
    backgroundColor: "#00000000",
    webPreferences: {
      preload: path.join(__dirname, "acting-stop-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.setAlwaysOnTop(true, "screen-saver");
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.webContents.on("will-redirect", (event) => event.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const key = actingStop.accel ? String(actingStop.accel).replace("Control", "Ctrl").replace("Escape", "Esc") : "";
  win.loadFile(path.join(__dirname, "acting-stop.html"), { query: { key } }).catch(() => {});
  actingStop.win = win;
  win.once("ready-to-show", () => {
    if (win.isDestroyed()) return;
    win.showInactive();
    if (actingStop.win !== win) return;
    actingStop.ready = true;
    for (const waiting of actingStop.waiting.splice(0)) tellActingShown(waiting);
  });
  win.on("closed", () => {
    if (actingStop.win === win) {
      actingStop.win = null;
      actingStop.ready = false;
      actingStop.waiting = [];
    }
  });
}

/** The Stop button or key: tell the daemon to stop every reply acting now or
 *  a moment ago (POST /desktop/stop naming no reply), take the borders away,
 *  and say on the button whether it was heard. */
function stopDesktopActing(how) {
  desktopLog("info", `[desktop] Stop (${how}) while Jarvis acts in a program's window`);
  for (const id of [...desktopActing.keys()]) closeDesktopActing(id);
  const win = actingStop.win;
  const tell = (ok) => {
    try {
      if (win && !win.isDestroyed()) win.webContents.send("desktopActing:result", ok);
    } catch {
      /* the button is gone */
    }
  };
  daemonRequest("POST", "/desktop/stop", {})
    .then(() => {
      tell(true);
      lingerActingStop(DESKTOP_ACTING_STOPPED_MS);
    })
    .catch((err) => {
      desktopLog("warn", "[desktop] Stop was not heard:", err && err.message);
      tell(false);
    });
  lingerActingStop();
  return true;
}

function closeDesktopActing(id) {
  const key = String(id || "");
  const entry = desktopActing.get(key);
  if (!entry) return false;
  desktopActing.delete(key);
  clearTimeout(entry.timer);
  try {
    if (entry.win && !entry.win.isDestroyed()) entry.win.destroy();
  } catch {
    /* already gone */
  }
  lingerActingStop();
  return true;
}

function openDesktopActing(payload) {
  const p = payload && typeof payload === "object" ? payload : {};
  const id = String(p.id || "").slice(0, 64);
  if (!id) return false;
  if (desktopActing.has(id)) return true; // two dashboard windows heard the same action
  const bounds = desktopOverlayBounds(p.rect);
  if (desktopActing.size >= DESKTOP_OVERLAY_MAX) {
    closeDesktopActing(desktopActing.keys().next().value);
  }
  if (!bounds) {
    // H-15: no border can be placed, but the Stop button and key still come
    // up (on the main screen), kept like a border's and closed by its end or
    // the same two-minute cap.
    const timer = setTimeout(() => closeDesktopActing(id), DESKTOP_OVERLAY_MAX_MS);
    if (typeof timer.unref === "function") timer.unref();
    desktopActing.set(id, { win: null, timer });
    openActingStop(null, id);
    return true;
  }
  const win = new BrowserWindow({
    ...bounds,
    frame: false,
    transparent: true,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    focusable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    hasShadow: false,
    show: false,
    backgroundColor: "#00000000",
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  win.setIgnoreMouseEvents(true);
  win.setAlwaysOnTop(true, "screen-saver");
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.webContents.on("will-redirect", (event) => event.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const query = {
    program: String(p.program || "").slice(0, 80),
    words: String(p.words || "").slice(0, 120),
  };
  const at = desktopActingPoint(p.point, bounds);
  if (at) Object.assign(query, { px: String(at.x), py: String(at.y) });
  win.loadFile(path.join(__dirname, "acting-border.html"), { query }).catch(() => {});
  win.once("ready-to-show", () => {
    if (!win.isDestroyed()) win.showInactive();
  });
  const timer = setTimeout(() => closeDesktopActing(id), DESKTOP_OVERLAY_MAX_MS);
  if (typeof timer.unref === "function") timer.unref();
  win.on("closed", () => {
    const entry = desktopActing.get(id);
    if (entry && entry.win === win) {
      clearTimeout(entry.timer);
      desktopActing.delete(id);
      lingerActingStop();
    }
  });
  desktopActing.set(id, { win, timer });
  openActingStop(bounds, id);
  return true;
}

// Next leaps 35-c: a recorded task runs from its schedule while nobody is at
// the PC, when the Iron Jarvis window is often closed to the tray
// (hideToTray destroys it) or was never opened since sign-in (start at login
// boots hidden). Then no dashboard page hears `desktop.acting` to ask for the
// Stop control above, and the daemon does no step until it is up (H-15). So
// this app reads the steps of recorded tasks under way itself
// (GET /desktop/acting/tasks), with or without a window: each one still
// waiting gets its border and its Stop button and key (openDesktopActing,
// which tells the daemon they are up), and each one the daemon no longer
// lists is taken away. Read every DESKTOP_TASK_POLL_MS while a task runs,
// else every DESKTOP_TASK_IDLE_MS; on Windows only (a task runs only there).
// A chat's actions are never listed: a chat still needs a dashboard window.
const DESKTOP_TASK_POLL_MS = 1000;
const DESKTOP_TASK_IDLE_MS = 3000;
const DESKTOP_TASK_CONNECTED_IDLE_MS = 60000;
const desktopTaskSteps = new Set(); // step ids this reader saw under way

/** One read of the steps under way; resolves to the delay before the next. */
function desktopTaskTick() {
  const idleMs =
    typeof daemonEventsConnected === "function" && daemonEventsConnected()
      ? DESKTOP_TASK_CONNECTED_IDLE_MS
      : DESKTOP_TASK_IDLE_MS;
  return daemonRequest("GET", "/desktop/acting/tasks", null)
    .then((res) => {
      const steps = res && Array.isArray(res.steps) ? res.steps : null;
      if (!steps) return idleMs;
      const now = new Set();
      for (const step of steps) {
        const id = String((step && step.id) || "").slice(0, 64);
        if (!id) continue;
        now.add(id);
        if (step.waiting === true && !desktopActing.has(id)) openDesktopActing(step);
        if (desktopActing.has(id)) desktopTaskSteps.add(id);
      }
      for (const id of [...desktopTaskSteps]) {
        if (now.has(id)) continue;
        desktopTaskSteps.delete(id);
        closeDesktopActing(id);
      }
      return steps.length > 0 || Number(res.tasks) > 0 ? DESKTOP_TASK_POLL_MS : idleMs;
    })
    .catch(() => idleMs); // daemon busy or down: read again later
}

function installDesktopTaskWatcher() {
  if (process.platform !== "win32") return false;
  let timer = null;
  let inFlight = false;
  let rerun = false;
  const next = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    if (inFlight) {
      rerun = true;
      return;
    }
    inFlight = true;
    desktopTaskTick().then((ms) => {
      inFlight = false;
      if (rerun) {
        rerun = false;
        next();
        return;
      }
      timer = setTimeout(next, ms);
      if (timer && typeof timer.unref === "function") timer.unref();
    });
  };
  if (typeof onDaemonEvent === "function") {
    onDaemonEvent((ev) => {
      if (ev && ev.type === "desktop.acting") next();
    }, next);
  }
  next();
  return true;
}

function toggleSpotlight() {
  // 36-a: while Quick Ask's answer window is on screen the hotkey goes back
  // to it (one at a time), with the cursor in its box.
  if (focusQuickAnswer()) return;
  // 36-c: off screen, the answer it remembers (finished while you looked
  // away, or still being written) is shown again, not an empty box, until a
  // new one starts.
  if (reopenQuickAnswer()) return;
  // 36-b (D-36.2): which of OUR windows was in front, and where the pointer
  // was, before the box takes the focus. No content is read here: "My
  // screen" uses it only if pressed.
  const front = rememberQuickFront();
  const win = createSpotlightWindow();
  if (win.isVisible()) {
    // 36-b: a box kept on screen after a click away (it holds words or a
    // chip) is brought back with what it holds, never emptied; this press
    // is the one "My screen" uses. Only a box that has the focus is closed.
    if (!win.isFocused()) {
      quickFront = front;
      win.show();
      win.focus();
      return;
    }
    win.__ijSpotlightShowGen = (win.__ijSpotlightShowGen || 0) + 1;
    win.hide();
    return;
  }
  quickFront = front;
  // A fresh box starts empty: what an earlier box added is not this question's.
  quickResetStage();
  // FE-P1-10: on a cold window whose spotlight.html is still loading, wait
  // for ready-to-show before showing (no unpainted flash, single focus) and
  // wait until BOTH ready-to-show and did-finish-load have settled before
  // sending spotlight:show. Any hide/dismiss between events invalidates
  // showGen so a dismissed box never ghosts back open. Warm windows and lifted
  // harnesses without isLoading() show + focus + send synchronously as before.
  const coldLoading =
    win.webContents &&
    typeof win.webContents.isLoading === "function" &&
    win.webContents.isLoading() &&
    typeof win.once === "function" &&
    typeof win.webContents.once === "function";
  if (coldLoading) {
    const showGen = (win.__ijSpotlightShowGen = (win.__ijSpotlightShowGen || 0) + 1);
    let shown = false;
    let loaded = false;
    win.once("hide", () => {
      if (win.__ijSpotlightShowGen === showGen) win.__ijSpotlightShowGen = showGen + 1;
    });
    win.once("ready-to-show", () => {
      if (win.isDestroyed() || win.__ijSpotlightShowGen !== showGen) return;
      shown = true;
      if (!win.isVisible()) win.show();
      win.focus();
      if (loaded) win.webContents.send("spotlight:show");
    });
    win.webContents.once("did-finish-load", () => {
      if (win.isDestroyed() || win.__ijSpotlightShowGen !== showGen) return;
      loaded = true;
      if (shown) win.webContents.send("spotlight:show");
    });
    return;
  }
  win.show();
  win.focus();
  win.webContents.send("spotlight:show"); // clear + focus the input
}

// v1.506.0 (north-star fix plan 6.5, decision D11): the quick window goes
// through CHAT. It used to start a coding agent (`POST /sessions`, agent_type
// "builder") that holds none of chat's settings tools, record tools, lookup
// or doors, so "switch to dark mode" did nothing and the toast said "Done".
// Now the words wait HERE, in the main process, and the main window opens on
// a fresh chat (`quickAskUrl`); the chat page takes them once over the
// sender-checked `quick-ask:take` bridge and sends them as its first message
// (dashboard/lib/chatAsk.takeQuickAsk). Chat runs the turn with every tool,
// card and door it has, saves the conversation, and hands off to an agent
// run only when chat itself does. The words never ride in the URL: a link
// anywhere could carry them, and only the Enter in the quick window is the
// user's send. Words not taken within QUICK_ASK_TTL_MS are dropped.
const QUICK_ASK_TTL_MS = 2 * 60 * 1000;
let pendingQuickAsk = null;

// The chat page address the quick window opens: a NEW conversation (never
// the one the window had open), told to take the waiting words. Pure.
function quickAskUrl(base) {
  return `${base}/chat?new=1&quick=1`;
}

// One-shot: the waiting words and the files added in the box (36-b), or
// `{text: "", attachments: []}` (none, or older than the hold). Cleared
// whatever the answer, so a reload never sends them twice. The files are
// paths Iron Jarvis gave back for what main uploaded (`quickAttach`).
function takeQuickAsk(now) {
  const p = pendingQuickAsk;
  pendingQuickAsk = null;
  const none = { text: "", attachments: [] };
  if (!p || typeof p.text !== "string" || !p.text) return none;
  const age = now - p.at;
  if (!(age >= 0 && age <= QUICK_ASK_TTL_MS)) return none;
  const files = Array.isArray(p.attachments) ? p.attachments.slice(0, QUICK_ATTACH_MAX) : [];
  return { text: p.text, attachments: files };
}

// Send the quick window's words to chat. Iron Jarvis is asked first whether
// it is answering, so a stopped app still reads "Iron Jarvis isn't running
// yet" in the quick window (spotlightErrorWords) instead of an empty chat.
// 36-a: the answer appears right there. The words wait as before, and the
// small answer window opens where the box was (openQuickAnswer); the main
// window is not touched.
// 36-b: what the box added (`quickStaged`) goes with the words, and the box
// starts empty next time. An Enter pressed while a press is still adding
// waits for it, in words, so a file is never left behind.
async function runSpotlightTask(task) {
  if (quickAttachInFlight > 0) return { ok: false, error: "Still adding. Press Enter again in a moment." };
  await daemonRequest("GET", "/health", null);
  const attachments = quickStaged.map((s) => ({ name: s.name, path: s.path, bytes: s.bytes }));
  quickResetStage();
  pendingQuickAsk = { text: task, attachments, at: Date.now() };
  openQuickAnswer();
  return { ok: true, opened: "answer" };
}

// --- Quick Ask: the answer appears right there (next leaps 36-a) ----------
// The box used to pull the WHOLE main window forward onto a new chat. Now
// Enter opens ONE small window where the box was: the chat page itself
// (`quickAnswerUrl`), which draws itself compact (dashboard/lib/quickAnswer:
// the messages, the composer at the bottom, "Continue in the main window"),
// takes the waiting words over the same sender-checked `quick-ask:take` and
// answers in the same stream lane, so a Quick Ask is an ordinary saved chat.
// It is built like a pop-out (the main preload and token, the external-link
// guards, a did-fail-load retry, the crash reload) but small, floating on
// top and with no taskbar button, and it is NOT a pop-out: not in `popouts`,
// never the window that speaks for the app (its bell stays quiet).
// D-36.1: clicking back into another program does not hide it; Esc (the
// page's `quick-ask:hide`) or its close button does. Hidden for
// SPOTLIGHT_IDLE_DESTROY_MS it is destroyed, like the box. One at a time:
// the hotkey pressed while it is on screen puts the cursor in its box
// (`focusQuickAnswer`). A page other than the chat opens in the MAIN window
// (`quick-ask:to-main`, the will-navigate guard and did-navigate-in-page),
// because it is another page; so does "Continue in the main window", which
// then hides the small one.
const QUICK_ANSWER_WIDTH = 480;
const QUICK_ANSWER_HEIGHT = 560;
const QUICK_ANSWER_ROUTE = "/chat";
const QUICK_THREAD_RX = /^[A-Za-z0-9_-]{1,128}$/;
let quickAnswerWin = null;
let _quickAnswerDestroyTimer = null;

// 36-a review: A HAND-OVER GOES WITH ITS PAGE. A door that carries the user's
// request stages it in the answer window's sessionStorage, which the main
// window cannot read, so its page opened there empty. The answer window now
// sends what it staged with the path (`quick-ask:to-main {path, carry}`,
// dashboard/lib/quickAnswer.MAIN_WINDOW_HAND_OVERS is the twin of
// QUICK_CARRY_KEYS); it is held HERE once, like the quick words, never in the
// address, and the main window's preload takes it (`quick-ask:carry`) for
// the page it was meant for, before that page's own code reads its storage.
// A file pressed in the answer window goes the same way with its chat
// (QUICK_CARRY_FILE_KEY). Not taken within QUICK_ASK_TTL_MS, it is dropped.
const QUICK_CARRY_KEYS = { "/chat?view=code": "ij.code.startRequest", "/agents?from=chat": "ij.agents.startRequest", "/workflows": "ij_pending_workflow" };
const QUICK_CARRY_FILE_KEY = "ij.chat.openFile";
const QUICK_CARRY_MAX_CHARS = 200000;
let pendingMainCarry = null;

// The address the answer window opens: a NEW chat told to take the waiting
// words, drawn compact, as a pop-out (no sidebar). Never the words. Pure.
function quickAnswerUrl(base) {
  return `${quickAskUrl(base)}&compact=1&popout=1`;
}

// Where the answer window goes (pure): centred under the box, at the box's
// top edge, inside the work area of the box's screen and never bigger than
// it. With no box (already destroyed) it takes the box's own place.
function quickAnswerBounds(box, work) {
  const area =
    work && [work.x, work.y, work.width, work.height].every(Number.isFinite)
      ? work
      : { x: 0, y: 0, width: QUICK_ANSWER_WIDTH, height: QUICK_ANSWER_HEIGHT };
  const width = Math.min(QUICK_ANSWER_WIDTH, area.width);
  const height = Math.min(QUICK_ANSWER_HEIGHT, area.height);
  const hasBox = box && [box.x, box.y, box.width].every(Number.isFinite);
  let x = hasBox ? box.x + Math.round((box.width - width) / 2) : area.x + Math.round((area.width - width) / 2);
  let y = hasBox ? box.y : area.y + 180;
  x = Math.min(Math.max(x, area.x), area.x + area.width - width);
  y = Math.min(Math.max(y, area.y), area.y + area.height - height);
  return { x, y, width, height };
}

// What the answer window may open in the MAIN window (pure): a saved chat by
// its id (`{thread}`), or a dashboard path (`{path}`, a door) with its query
// and anchor. Anything else, another host above all, is "".
function quickAnswerMainPath(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  if (typeof r.thread === "string") {
    const id = r.thread.trim();
    return QUICK_THREAD_RX.test(id) ? `/chat?thread=${id}` : "";
  }
  if (typeof r.path !== "string") return "";
  const p = r.path.trim();
  // A backslash is a slash to a URL parser ("/\\host" is another host).
  if (!p.startsWith("/") || p.startsWith("//") || /[\\\s]/.test(p) || p.length > 512) return "";
  let u;
  try {
    u = new URL(p, `${DASHBOARD_URL}/`);
  } catch {
    return "";
  }
  if (!DASHBOARD_ORIGINS.has(u.origin)) return "";
  return `${u.pathname}${u.search}${u.hash}`;
}

// The work area of the screen the box is on (else the primary screen's).
function quickAnswerWorkArea(box) {
  try {
    const d = box ? screen.getDisplayMatching(box) : screen.getPrimaryDisplay();
    return d && d.workArea ? d.workArea : null;
  } catch {
    return null;
  }
}

// The path, query and anchor of an address ("" when unreadable). Pure.
function dashboardPathOf(url) {
  try {
    const u = new URL(String(url));
    return `${u.pathname}${u.search}${u.hash}`;
  } catch {
    return "";
  }
}

// Is `url` the chat page, the one page the answer window shows?
function isQuickAnswerPage(url) {
  try {
    return new URL(String(url)).pathname === QUICK_ANSWER_ROUTE;
  } catch {
    return false;
  }
}

function liveQuickAnswer() {
  if (quickAnswerWin && quickAnswerWin.isDestroyed()) quickAnswerWin = null;
  return quickAnswerWin;
}

// Did this IPC message come from the answer window itself? (Each handler
// checks the dashboard origin too: isTrustedDashboardSender.)
function isFromQuickAnswer(event) {
  const win = liveQuickAnswer();
  const sender = event && event.sender;
  const own = win && win.webContents;
  if (!sender || !own) return false;
  // The same contents object, or the same contents by its unique id.
  return sender === own || (sender.id !== undefined && sender.id === own.id);
}

function cancelQuickAnswerDestroy() {
  if (_quickAnswerDestroyTimer) clearTimeout(_quickAnswerDestroyTimer);
  _quickAnswerDestroyTimer = null;
}

// Light on the PC: a hidden answer window keeps a whole renderer alive, so
// after the box's idle span hidden it is destroyed (its chat is saved; the
// next Quick Ask builds a new one). Its own timer: the box has its own.
function scheduleQuickAnswerDestroy(win) {
  cancelQuickAnswerDestroy();
  _quickAnswerDestroyTimer = setTimeout(() => {
    _quickAnswerDestroyTimer = null;
    if (!win || win.isDestroyed() || win.isVisible()) return;
    win.destroy();
  }, SPOTLIGHT_IDLE_DESTROY_MS);
  if (typeof _quickAnswerDestroyTimer.unref === "function") _quickAnswerDestroyTimer.unref();
}

// Show the window once its page has drawn (a reused window would otherwise
// flash its last chat first), or after a few seconds whatever happened.
function showQuickAnswerWhenDrawn(win) {
  let done = false;
  let timer = null;
  const show = () => {
    if (done || win.isDestroyed()) return;
    done = true;
    if (timer) clearTimeout(timer);
    win.show();
    win.focus();
  };
  win.webContents.once("did-finish-load", show);
  timer = setTimeout(show, 3000);
  if (timer && typeof timer.unref === "function") timer.unref();
}

function createQuickAnswerWindow(box) {
  const placed = quickAnswerBounds(box, quickAnswerWorkArea(box));
  const win = new BrowserWindow({
    x: placed.x,
    y: placed.y,
    width: placed.width,
    height: placed.height,
    // Narrower than this and the title bar's controls and the window's own
    // buttons would meet; the chat itself already works at a phone's 390 px.
    minWidth: 380,
    minHeight: 320,
    backgroundColor: "#0a0a0f",
    show: false,
    title: "Quick Ask — Iron Jarvis",
    titleBarStyle: "hidden",
    titleBarOverlay: { color: "#0a0a0f", symbolColor: "#a6b0ba", height: 40 },
    icon: windowIcon(),
    alwaysOnTop: true,
    skipTaskbar: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
      additionalArguments: [`--ij-popout=${QUICK_ANSWER_ROUTE}`, "--ij-quick-answer=1"],
    },
  });
  quickAnswerWin = win;
  installSpellcheckMenu(win);
  // "floating", not the box's "screen-saver": on top of the program you are
  // reading in, under the system's own overlays.
  win.setAlwaysOnTop(true, "floating");
  // The token safety net (C8-C11), guarded against non-dashboard error pages
  // and latching only on "set" or "present".
  let tokenEnsured = false;
  let tokenEnsureInFlight = false;
  win.webContents.on("did-finish-load", () => {
    if (tokenEnsured || tokenEnsureInFlight || !authToken) return;
    if (win.isDestroyed() || (typeof win.webContents.getURL === "function" && !isDashboardUrl(win.webContents.getURL()))) return;
    const lit = JSON.stringify(authToken);
    const js =
      "(() => { try {" +
      `  if (localStorage.getItem('ij_token') !== ${lit}) {` +
      `    localStorage.setItem('ij_token', ${lit}); return 'set';` +
      "  } return 'present';" +
      "} catch (e) { return 'error'; } })()";
    tokenEnsureInFlight = true;
    win.webContents
      .executeJavaScript(js)
      .then((result) => {
        tokenEnsureInFlight = false;
        if (result === "set" || result === "present") {
          tokenEnsured = true;
          if (result === "set" && !win.isDestroyed()) win.webContents.reload();
        }
      })
      .catch(() => {
        tokenEnsureInFlight = false;
      });
  });
  // Links leave for the system browser; the window stays on the chat page.
  // Another page of the app is the main window's: it opens there.
  win.webContents.setWindowOpenHandler(({ url }) => {
    openExternalIfSafe(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
      return;
    }
    if (!isQuickAnswerPage(url)) {
      event.preventDefault();
      const target = quickAnswerMainPath({ path: dashboardPathOf(url) });
      if (target) openDashboardPath(target);
    }
  });
  win.webContents.on("will-redirect", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
    }
  });
  // A page change made INSIDE the page (a link the page's router followed,
  // which no will-navigate sees) also goes to the main window, and the small
  // window steps back to its chat. The page catches the links itself first
  // (lib/quickAnswer.useAnswerWindow); this is for everything else.
  win.webContents.on("did-navigate-in-page", (_e, url, isMainFrame) => {
    if (isMainFrame === false || !isDashboardUrl(url) || isQuickAnswerPage(url)) return;
    const target = quickAnswerMainPath({ path: dashboardPathOf(url) });
    if (target) openDashboardPath(target);
    try {
      const history = win.webContents.navigationHistory;
      if (history && history.canGoBack()) history.goBack();
      else win.loadURL(`${DASHBOARD_URL}${QUICK_ANSWER_ROUTE}?compact=1&popout=1`);
    } catch {
      /* the window is closing */
    }
  });
  // A dashboard outage must not strand the window on Chromium's error page:
  // wait for the dashboard and load the same address again.
  let reloadPending = false;
  win.webContents.on("did-fail-load", (_e, code, _desc, url, isMainFrame) => {
    if (code === -3 || !isMainFrame || !isDashboardUrl(url) || reloadPending) return;
    reloadPending = true;
    waitForDashboard(60000, 500)
      .then(() => {
        reloadPending = false;
        if (!win.isDestroyed()) win.loadURL(url);
      })
      .catch(() => {
        reloadPending = false;
      });
  });
  installPopoutCrashReload(win, QUICK_ANSWER_ROUTE);
  // The close button hides it (the chat is saved; the turn is the daemon's).
  // Quit and an update's teardown close it for real.
  win.on("close", (event) => {
    if (isQuitting || shuttingDown) return;
    event.preventDefault();
    win.hide();
  });
  win.on("hide", () => scheduleQuickAnswerDestroy(win));
  win.on("show", () => cancelQuickAnswerDestroy());
  win.on("closed", () => {
    cancelQuickAnswerDestroy();
    if (quickAnswerWin === win) quickAnswerWin = null;
  });
  // 37-b: hidden, crashed, navigated or destroyed, the microphone's sign goes.
  watchQuickListening(win);
  // 36-c: on screen, what waited is seen; off it, an answer still being
  // written shows progress.
  watchQuickAnswer(win);
  return win;
}

// Open the answer window on a fresh Quick Ask: the box steps aside and the
// window (built, or the hidden one reused: ONE at a time) loads the chat
// page where the box was, and shows once the page has drawn.
// 37-b: the talk key opens it on its own address (`quickListenUrl`).
// 36-c: a fresh one starts a new answer, so the one the hotkey would have
// shown again (and its dot) is let go; `resume` (reopenQuickAnswer) is that
// answer shown again.
function openQuickAnswer(url = quickAnswerUrl(DASHBOARD_URL), { resume = false } = {}) {
  if (!resume) forgetQuickChat();
  let box = null;
  if (spotlightWin && !spotlightWin.isDestroyed()) {
    try {
      box = spotlightWin.getBounds();
    } catch {
      box = null;
    }
    spotlightWin.hide();
  }
  let win = liveQuickAnswer();
  if (!win) {
    win = createQuickAnswerWindow(box);
  } else {
    cancelQuickAnswerDestroy();
    if (!win.isVisible()) {
      try {
        win.setBounds(quickAnswerBounds(box, quickAnswerWorkArea(box)));
      } catch {
        /* keep where it was */
      }
    }
  }
  showQuickAnswerWhenDrawn(win);
  win.loadURL(url);
  return win;
}

// The hotkey while the answer window is on screen: back to it, cursor in
// its box (the page listens for "quick-ask:focus"). False when it is not on
// screen, and the box opens as before.
function focusQuickAnswer() {
  const win = liveQuickAnswer();
  if (!win || !win.isVisible()) return false;
  win.focus();
  try {
    win.webContents.send("quick-ask:focus");
  } catch {
    /* mid-teardown */
  }
  return true;
}

function hideQuickAnswer() {
  const win = liveQuickAnswer();
  if (win && win.isVisible()) win.hide();
}

// `quick-ask:to-main`: "Continue in the main window" (`{thread}`: that chat
// opens there and the small window steps aside) or a door (`{path}`: the
// page opens there, the answer stays on screen to read). Either may bring
// its hand-over (`carry`, held for the main window: quickCarryFor). Only the
// answer window's own dashboard frame may ask; null otherwise.
function quickAskToMain(event, raw) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return null;
  const target = quickAnswerMainPath(raw);
  if (!target) return { ok: false };
  // The newest press wins: a carry from an earlier one is not this page's.
  pendingMainCarry = quickCarryFor(target, raw && raw.carry, Date.now());
  openDashboardPath(target);
  if (raw && typeof raw.thread === "string") {
    // 36-c: the chat goes on in the main window, where its end is seen; the
    // hotkey no longer shows it, and no dot waits for it.
    forgetQuickChat({ release: true });
    hideQuickAnswer();
  }
  return { ok: true };
}

// What may go with `target` (pure): the one hand-over its page reads, by its
// own key, as a string no longer than QUICK_CARRY_MAX_CHARS; null otherwise.
function quickCarryFor(target, carry, now) {
  if (!carry || typeof carry !== "object") return null;
  if (typeof carry.key !== "string" || typeof carry.value !== "string") return null;
  if (!carry.value || carry.value.length > QUICK_CARRY_MAX_CHARS) return null;
  const key = target.startsWith("/chat?thread=")
    ? QUICK_CARRY_FILE_KEY
    : Object.prototype.hasOwnProperty.call(QUICK_CARRY_KEYS, target)
      ? QUICK_CARRY_KEYS[target]
      : "";
  if (!key || carry.key !== key) return null;
  return { path: target, key, value: carry.value, at: now };
}

// Did this IPC message come from the main window itself?
function isFromMainWindow(event) {
  const own = mainWin && !mainWin.isDestroyed() ? mainWin.webContents : null;
  const sender = event && event.sender;
  if (!sender || !own) return false;
  return sender === own || (sender.id !== undefined && sender.id === own.id);
}

// `quick-ask:carry` (sync, from the preload as a main-window page starts):
// the hand-over held for THIS page, once. Only the main window's own
// dashboard frame, only at the address it was meant for; null otherwise.
function quickAskCarry(event, now) {
  if (!isTrustedDashboardSender(event) || !isFromMainWindow(event)) return null;
  const c = pendingMainCarry;
  if (!c) return null;
  const age = now - c.at;
  if (age < 0 || age > QUICK_ASK_TTL_MS) {
    pendingMainCarry = null;
    return null;
  }
  if (dashboardPathOf(event.senderFrame.url) !== c.path) return null;
  pendingMainCarry = null;
  return { key: c.key, value: c.value };
}

// `quick-ask:hide`: Esc in the answer window. Only that window may ask.
function quickAskHide(event) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return false;
  hideQuickAnswer();
  return true;
}

// `quick-ask:take`: the waiting words, once. Only the answer window's own
// page takes them: they were typed for it, and another window opened on a
// `?quick=1` address (a link) must not send them.
function quickAskTake(event) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return null;
  return takeQuickAsk(Date.now());
}

// --- The talk key: talk to Iron Jarvis from any program (next leaps 37-b) --
// R4.9, D-37.2. A press of the talk key in any program opens Quick Ask's
// answer window LISTENING (`quickListenUrl`: a new chat, compact, `listen=1`);
// the page starts dictation at once and sends on a pause (the Voice Chat
// rule), or when the key is pressed again (`quick-ask:stop-listening`), and
// reads that one reply aloud. THE MICROPHONE IS OPEN ONLY BETWEEN THE PRESS
// AND THE SEND, and while it is open there is a sign outside the window too
// (`setListeningSign`): the tray icon turns into the microphone badge with
// the tooltip "Iron Jarvis — Listening" (the tray is the one sign that always
// exists: the answer window has no taskbar button and a main window closed to
// the tray is destroyed), and the main window's taskbar button, when there is
// one, wears the same badge (`setOverlayIcon`, Windows; also a main window
// opened mid-listen, `watchMainForListening`). All of it is cleared the moment
// the page says the microphone closed, and also when the window is hidden,
// navigates, crashes or is destroyed (`watchQuickListening`), whatever the
// page said last.
// NEVER REGISTERED BY ITSELF. A global key takes that key from every other
// program, so the key is the `talk_shortcut` setting (settings/schema.py, read
// from config.toml like the desktop switches, about every 15 seconds): not
// set (never answered: the page offers it once) and "off" register nothing;
// otherwise the ONE key the user picked. Its ladder has one rung: when
// another program holds that key nothing else is taken in its place (D-37.2);
// the state says "taken" and the key is tried again later.

//: The talk key's choices → the key registered. Pinned equal to
//: settings/schema.py `talk_shortcut` (minus "off") and core/config TALK_KEY_CHOICES.
const TALK_KEY_ACCELERATORS = Object.freeze({ "ctrl+alt+space": "CommandOrControl+Alt+Space", "ctrl+shift+alt+space": "CommandOrControl+Shift+Alt+Space", "ctrl+alt+enter": "CommandOrControl+Alt+Enter" });
const TALK_KEY_SETTING = "talk_shortcut";
//: The sign while the microphone is open: an icon AND words, never colour alone.
const LISTENING_WORDS = "Listening";
const LISTENING_TRAY_TIP = "Iron Jarvis — Listening";
//: A press asked the answer window to listen; not yet answered by a send.
let quickListenWanted = false;
//: What the answer window's page said last: listening mode on, microphone open.
let quickListenActive = false;
let quickMicOpen = false;
//: A second press came before the page said it was listening: said again
//: the moment it does, so the microphone never stays open after it.
let quickStopPending = false;
//: 37-c: the talk key is held DOWN right now (Hold to talk): the page sends
//: on the key's release, never on a pause, until it is let go.
let quickHeld = false;
let listeningSignOn = false;
//: The tray's own tooltip (the update and offline words), put back when the
//: microphone closes. `keepTrayTip` keeps it current.
let trayTipBase = "Iron Jarvis — running";
let _trayTipRaw = null;
//: The tray's own picture (createTray), put back when the microphone closes.
let trayImageBase = null;
let _listeningBadge = null;
//: The setting as this shell last read it (undefined before the first read).
let _talkChoiceSeen = undefined;
let _talkKeyTimer = null;

//: The talk key's ladder: the key the user picked, alone; [] for off / not set.
function talkLadder(choice) {
  return typeof choice === "string" && Object.prototype.hasOwnProperty.call(TALK_KEY_ACCELERATORS, choice)
    ? [TALK_KEY_ACCELERATORS[choice]]
    : [];
}

//: The value a config.toml SETS for `talk_shortcut` (pure): "off", one of the
//: offered keys, or null when it does not set it or sets anything else (the
//: Config field's own tolerant reading). Top-level lines only; plain index
//: cuts, never a backtracking pattern (it runs every 15 seconds).
function talkKeySetting(tomlText) {
  const text = String(tomlText || "").replace(/^﻿/, "");
  const names = [TALK_KEY_SETTING, `"${TALK_KEY_SETTING}"`, `'${TALK_KEY_SETTING}'`];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("[")) break;
    const eq = line.indexOf("=");
    if (eq < 0 || !names.includes(line.slice(0, eq).trim())) continue;
    let value = line.slice(eq + 1).trim();
    const q = value.charAt(0);
    if (q === '"' || q === "'") {
      const end = value.indexOf(q, 1);
      value = end > 0 ? value.slice(1, end) : "";
    } else {
      const hash = value.indexOf("#");
      if (hash >= 0) value = value.slice(0, hash);
    }
    value = value.trim().toLowerCase();
    if (value === "off") return "off";
    return talkLadder(value).length ? value : null;
  }
  return null;
}

//: The setting as the daemon would read it: the state home's config.toml,
//: then ~/.ironjarvis/config.toml; null when neither sets it. Never throws.
function readTalkKeySetting(homeDir, globalFile = globalConfigFile()) {
  for (const file of [path.join(homeDir || "", "config.toml"), globalFile]) {
    if (!file) continue;
    let text = "";
    if (typeof readConfigTextCached === "function") {
      const cached = readConfigTextCached(file);
      if (cached === null) continue;
      text = cached;
    } else {
      try {
        text = fs.readFileSync(file, "utf8");
      } catch {
        continue; /* no such file: the next layer */
      }
    }
    const value = talkKeySetting(text);
    if (value !== null) return value;
  }
  return null;
}

//: Hold exactly the key `choice` names, or none: a key held for an older
//: choice is let go first. A key another program holds is NOT replaced by
//: another one: `talkTaken` says so and `syncTalkKey({retry})` tries again.
function applyTalkKey(choice) {
  const ladder = talkLadder(choice);
  const want = ladder.length ? ladder[0] : null;
  const before = hotkeyState.talk;
  hotkeyState.talkChoice = choice === "off" || want ? choice : null;
  hotkeyState.talkWanted = want;
  if (hotkeyState.talk && hotkeyState.talk !== want) {
    try {
      globalShortcut.unregister(hotkeyState.talk);
    } catch {
      /* already gone */
    }
    hotkeyState.talk = null;
  }
  // 37-c: while Hold to talk's hook is live, the hook answers the key's down
  // and up (talkShortcutPressed); the key stays registered so other programs
  // still never get it.
  if (want && !hotkeyState.talk) hotkeyState.talk = registerLadder(ladder, () => talkShortcutPressed());
  hotkeyState.talkTaken = !!want && !hotkeyState.talk;
  if (before !== hotkeyState.talk) {
    desktopLog("warn", `[hotkey] talk=${hotkeyState.talk || "none"}`);
    try {
      refreshMenus(); // the tray's item names the key
    } catch {
      /* menus not built yet */
    }
  }
  return hotkeyState.talk;
}

//: The talk key's state for the page (Settings, the offer, Help): labels,
//: never the internal accelerator strings.
function talkKeyState() {
  return {
    choice: hotkeyState.talkChoice ?? null,
    key: accelLabel(hotkeyState.talk),
    wanted: accelLabel(hotkeyState.talkWanted),
    taken: hotkeyState.talkTaken === true,
  };
}

//: One read of the setting: applied when it changed since the last read, or
//: (`retry`) when the key was taken by another program.
function syncTalkKey({ retry = false } = {}) {
  try {
    const choice = readTalkKeySetting(updateChannelHome());
    if (choice !== _talkChoiceSeen || (retry && hotkeyState.talkTaken)) {
      _talkChoiceSeen = choice;
      applyTalkKey(choice);
    }
  } catch (err) {
    desktopLog("error", "[hotkey] could not read the talk key:", err && err.message);
  }
  return talkKeyState();
}

function installTalkKey() {
  if (_talkKeyTimer) return;
  syncTalkKey();
  if (typeof watchConfigFiles === "function") {
    _talkKeyTimer = true;
    watchConfigFiles(() => syncTalkKey());
  } else {
    _talkKeyTimer = setInterval(() => syncTalkKey(), DESKTOP_SWITCHES_POLL_MS);
    if (_talkKeyTimer && typeof _talkKeyTimer.unref === "function") _talkKeyTimer.unref();
  }
  // A key another program held may be free later, as for the other two keys.
  const retry = () => {
    if (hotkeyState.talkTaken) syncTalkKey({ retry: true });
  };
  const again = setInterval(retry, HOTKEY_RETRY_MS);
  if (again && typeof again.unref === "function") again.unref();
  app.on("browser-window-focus", retry);
}

//: The answer window's address for a press: a NEW chat, compact, listening.
//: Never `quick=1`: a press carries no words. Pure.
function quickListenUrl(base) {
  return `${base}/chat?new=1&compact=1&popout=1&listen=1`;
}

function sendToQuickAnswer(channel, payload) {
  const win = liveQuickAnswer();
  if (!win) return false;
  try {
    // 37-c: `quick-ask:hold` carries whether the key is still held.
    if (payload === undefined) win.webContents.send(channel);
    else win.webContents.send(channel, payload);
    return true;
  } catch {
    return false; /* mid-teardown */
  }
}

//: A press of the talk key (or the tray's "Talk to Iron Jarvis"). The first
//: opens the answer window listening (or, on screen and not listening, tells
//: its page to listen); the second, while a press is being answered, tells
//: the page to send what it heard. Returns what it did.
//: 37-c: `{hold: true}` is Hold to talk's key going DOWN (onTalkHookEvent):
//: the press is the same, and while the key stays down the page does not
//: send on a pause (`quickHeld`, asked by the page with `quick-ask:held`);
//: the key going up sends (releaseTalkKey).
function pressTalkKey(opts) {
  const hold = !!(opts && opts.hold === true);
  const win = liveQuickAnswer();
  if (win && (quickListenWanted || quickListenActive || quickMicOpen)) {
    quickHeld = false; // the second press sends at once, held or not
    quickListenWanted = false;
    // The page has not said it is listening yet (still loading): said again
    // the moment it does (quickAskListening).
    quickStopPending = !(quickListenActive || quickMicOpen);
    sendToQuickAnswer("quick-ask:stop-listening");
    return "send";
  }
  quickListenWanted = true;
  quickStopPending = false;
  quickHeld = hold;
  if (win && win.isVisible()) {
    win.focus();
    sendToQuickAnswer("quick-ask:listen");
    return "listen";
  }
  openQuickAnswer(quickListenUrl(DASHBOARD_URL));
  return "open";
}

//: The microphone badge (desktop/assets/listening-badge.png): the tray's
//: picture while listening, and the main window's taskbar overlay.
function listeningBadge() {
  if (_listeningBadge && !_listeningBadge.isEmpty()) return _listeningBadge;
  try {
    _listeningBadge = nativeImage.createFromPath(path.join(__dirname, "assets", "listening-badge.png"));
  } catch {
    _listeningBadge = nativeImage.createEmpty();
  }
  return _listeningBadge;
}

//: The badge on one window's taskbar button (Windows), as the sign is now:
//: on while the microphone is open, taken off when it closes.
//: 36-c: with the microphone closed, the button wears Quick Ask's ready dot
//: while a quick answer waits unseen (quickDotOn), else nothing.
function listeningOverlay(win) {
  if (!win || win.isDestroyed() || typeof win.setOverlayIcon !== "function") return false;
  try {
    win.setOverlayIcon(
      listeningSignOn ? listeningBadge() : quickDotOn ? quickReadyDot() : null,
      listeningSignOn ? LISTENING_WORDS : quickDotOn ? QUICK_READY_WORDS : ""
    );
    return true;
  } catch {
    return false; /* no taskbar button */
  }
}

//: The sign outside the window, on exactly while the microphone is open.
//: The TRAY is the sign that always exists (the answer window has no taskbar
//: button, and a main window closed to the tray is destroyed): its icon turns
//: into the microphone badge and its tooltip says "Iron Jarvis — Listening"
//: (on Linux the picture alone: no tooltip shows there). The main window's
//: taskbar button wears the badge too while there is one. Only a change is
//: drawn: a report that leaves the sign off touches nothing (36-c's own
//: taskbar sign is never wiped by a page that is not listening).
function setListeningSign(on) {
  const want = on === true;
  const was = listeningSignOn;
  listeningSignOn = want;
  if (!want && !was) return want;
  listeningOverlay(mainWin);
  if (tray) {
    // 36-c: when the microphone closes, the tray goes back to what it shows
    // without it: Quick Ask's ready dot while an answer waits unseen, else
    // its own picture and words (trayWordsNow, trayPictureNow).
    try {
      const raw = _trayTipRaw || ((t) => tray.setToolTip(t));
      raw(trayWordsNow());
    } catch {
      /* tray gone */
    }
    try {
      const pic = trayPictureNow();
      if (pic) tray.setImage(pic);
    } catch {
      /* tray gone */
    }
  }
  return want;
}

//: A main window shown while the microphone is open (built again from the
//: tray, or brought back) wears the badge too (createMainWindow).
function watchMainForListening(win) {
  if (!win || typeof win.on !== "function") return;
  win.on("show", () => {
    if (listeningSignOn) listeningOverlay(win);
  });
}

//: The tray's tooltip is set from many places (an update, the offline
//: words): each now sets the base, shown unless the microphone is open, so
//: the words come back when it closes. Once, as the tray is made.
//: 36-c: and the ready line stays under the newest words while a quick
//: answer waits unseen (trayWordsNow).
function keepTrayTip(t) {
  if (!t || typeof t.setToolTip !== "function" || _trayTipRaw) return;
  const raw = t.setToolTip.bind(t);
  _trayTipRaw = raw;
  t.setToolTip = (text) => {
    trayTipBase = String(text ?? "");
    raw(trayWordsNow());
  };
}

//: `quick-ask:listening {active, mic}`: the answer window's page says whether
//: it is listening and whether its microphone is open. Only that window's own
//: dashboard frame. The sign follows `mic` exactly.
function quickAskListening(event, raw) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return false;
  const r = raw && typeof raw === "object" ? raw : {};
  const active = r.active === true;
  const mic = r.mic === true;
  quickListenActive = active;
  quickMicOpen = mic;
  if (!active && !mic) {
    // Sent, stopped with Esc, nothing was heard, or the microphone could not
    // open at all (the page then never said it listened: the press is still
    // answered, so the next press listens again instead of being taken for
    // the second one). The page says nothing before its first press.
    quickListenWanted = false;
    quickStopPending = false;
    quickHeld = false; // 37-c: nothing is listening, so nothing is held
  }
  if ((active || mic) && quickStopPending) {
    quickStopPending = false;
    sendToQuickAnswer("quick-ask:stop-listening");
  }
  setListeningSign(mic);
  return true;
}

//: The window was hidden (Esc, its close button), crashed or destroyed: the
//: microphone closes and the sign goes, whatever the page said last. A
//: hidden window's page is told to close its microphone (`quick-ask:mic-off`,
//: nothing is sent).
function endQuickListening(win, why) {
  if (why === "hide" && win && !win.isDestroyed()) {
    try {
      win.webContents.send("quick-ask:mic-off");
    } catch {
      /* mid-teardown */
    }
  }
  quickListenWanted = false;
  quickListenActive = false;
  quickMicOpen = false;
  quickStopPending = false;
  quickHeld = false; // 37-c
  setListeningSign(false);
}

//: A whole new page loaded in the answer window: the old page and its
//: microphone are gone. A page that was not opened by a press is not one.
function quickListenNavigated(url) {
  let listening = false;
  try {
    listening = new URL(String(url)).searchParams.get("listen") === "1";
  } catch {
    listening = false;
  }
  if (!listening) quickListenWanted = false;
  quickListenActive = false;
  quickMicOpen = false;
  setListeningSign(false);
}

//: The answer window's ends, for the sign (createQuickAnswerWindow).
function watchQuickListening(win) {
  win.on("hide", () => endQuickListening(win, "hide"));
  win.on("closed", () => endQuickListening(win, "closed"));
  win.webContents.on("render-process-gone", () => endQuickListening(win, "gone"));
  win.webContents.on("did-navigate", (_e, url) => quickListenNavigated(url));
}

// --- Hold to talk, and "Hey Jarvis" if you want it (next leaps 37-c) ------
// R5.30, D-37.3. HOLD TO TALK: hold the talk key, talk while it is down, let
// go to send. Electron's global keys report a press and never a release, so
// key UP needs a low-level keyboard hook: `uiohook-napi` (MIT; its native
// file has libuiohook, LGPL-3.0, built in). IT IS LOADED ONLY WHILE HOLD TO
// TALK IS ON (the `talk_hold` setting, which starts off) and a talk key is
// picked: the first `require` happens then (`loadKeyHook`), `start()` puts
// the system's hook in and `stop()` takes it out the moment the setting goes
// off (the module itself stays loaded until the app restarts). The system's
// hook hears every key; `onTalkHookEvent` acts on the TALK KEY'S OWN KEY and
// returns at once for any other, before anything is kept: no other key is
// read past its number, kept, counted or logged. Down is the talk key's
// press (`pressTalkKey({hold: true})`: Quick Ask opens listening and, while
// the key stays down, sends on no pause); up after TALK_HOLD_MIN_MS sends what
// was heard (`releaseTalkKey`); a shorter tap leaves the press-twice rule as
// it always was (`holdTapped`). If the hook cannot load or start, the global
// key keeps pressing as before (press twice) and Settings says why
// (`shellState().talkHold`); the doctor reads the same report
// (`writeHoldReport`: <home>/hold-to-talk.json).
// "HEY JARVIS": off until the user turns it on (`wake_word`, D-37.3). While
// it is on there is ONE hidden window (`wake.html` + `wake-page.js`) that
// holds the microphone, and THIS process holds Iron Jarvis's `/voice/wake`
// socket (`openWakeSocket`: the offline model, with a two-phrase grammar).
// The page never reaches the network (its CSP allows nothing) and never sees
// the token: it hands its audio frames here (`wake:frame`), and this process
// passes them on. (A socket opened by a `file://` page would carry an Origin
// Iron Jarvis refuses; one opened here carries none.) Hearing the phrase is a
// press of the talk key (`wakeHeard`). It is PAUSED, socket and microphone
// closed, under Emergency stop, while the PC is locked and on battery below
// 20% (`wakePauseWhy`); the page is told to listen only once the socket is
// ready. While its microphone is really open (the page says so,
// `wakeReport`) the tray is the microphone with a line saying so
// (`trayWordsNow`, `trayPictureNow`).

//: The settings this shell reads (settings/schema.py; Emergency stop's own row).
const TALK_HOLD_SETTING = "talk_hold";
const WAKE_WORD_SETTING = "wake_word";
const EMERGENCY_STOP_SETTING = "autonomy_kill_switch";
//: The hook's number for each talk key's own key (Space 57; Enter 28 and the
//: number pad's Enter 3612, which the global key also takes). Pinned equal to
//: TALK_KEY_ACCELERATORS' choices.
const TALK_HOLD_KEYCODES = Object.freeze({ "ctrl+alt+space": [57], "ctrl+shift+alt+space": [57], "ctrl+alt+enter": [28, 3612] });
//: Let go sooner than this after the press: a tap, and the press-twice rule goes on.
const TALK_HOLD_MIN_MS = 500;
//: The global key and the hook report the same press this close together.
const TALK_HOOK_GRACE_MS = 250;
//: Hold to talk as this shell holds it: the setting, the hook live, why not ("no-key" | "failed" | "unsupported"), and the key's own moment.
const holdState = { wanted: false, live: false, why: null, detail: "", failedKey: "", down: false, downAt: 0, opened: false, lastDownAt: 0, shortcutAt: 0 };
let _keyHook = null;
let _keyHookHandlers = null;
let _holdReported = "";
//: The tray's line while "Hey Jarvis" really listens (under its own words).
const WAKE_TRAY_LINE = 'Listening for "Hey Jarvis"';
//: On battery below this share, it pauses.
const WAKE_LOW_BATTERY = 0.2;
//: After the phrase opened Quick Ask, it opens it again only after this.
const WAKE_COOLDOWN_MS = 3000;
//: A listening window that crashed this often is not built again until the setting changes.
const WAKE_CRASHES_MAX = 3;
//: Why the page's microphone is closed, in the page's words (wake-page.js).
const WAKE_PAGE_WHY = Object.freeze(["no-mic"]);
//: The largest audio frame passed on (one second of 16 kHz PCM16; Iron Jarvis drops bigger ones too).
const WAKE_FRAME_MAX = 32000;
//: After Iron Jarvis's socket closed by itself, it is opened again only after this; after "no speech model", after WAKE_NO_MODEL_RETRY_MS.
const WAKE_SOCKET_RETRY_MS = 15000;
const WAKE_NO_MODEL_RETRY_MS = 60000;
//: The systems on which this shell hears the PC lock (Electron's powerMonitor
//: "lock-screen" and "unlock-screen" are macOS and Windows only). Elsewhere
//: "Hey Jarvis" never listens: it could not pause while the PC is locked.
const WAKE_LOCK_PLATFORMS = Object.freeze(["win32", "darwin"]);
//: "Hey Jarvis" as this shell holds it. `socket`: "closed" | "opening" | "ready"; `socketWhy`: why Iron Jarvis's socket is not listening ("off" | "emergency" | "no-model" | "lost"); `platform`: this system (WAKE_LOCK_PLATFORMS).
const wakeState = { wanted: false, emergency: false, locked: false, battery: null, mic: false, why: null, pageWhy: null, heardAt: 0, crashes: 0, loaded: false, socket: "closed", socketWhy: null, retryAt: 0, platform: process.platform };
//: The listening window's processor share is measured over this much of the
//: latest listening (as Iron Jarvis measures the speech model's:
//: voice_wake.CPU_WINDOW_S).
const WAKE_CPU_WINDOW_MS = 60000;
//: The listening window's own processor time while it listens: its process
//: and samples [{t, s}] (s: the processor seconds that process has used).
const wakeCpu = { pid: 0, samples: [] };
let wakeWin = null;
let wakeSocket = null;
let _voiceSwitchesTimer = null;

//: The three switches as Iron Jarvis would read them (the state home's
//: config.toml, then ~/.ironjarvis/config.toml, per key): Hold to talk, the
//: wake word and Emergency stop. Only a literal `true` is on (the Config
//: fields' own reading); not set is off. Never throws.
function readVoiceSwitches(homeDir, globalFile = globalConfigFile()) {
  const keys = { hold: TALK_HOLD_SETTING, wake: WAKE_WORD_SETTING, emergency: EMERGENCY_STOP_SETTING };
  const out = { hold: null, wake: null, emergency: null };
  for (const file of [path.join(homeDir || "", "config.toml"), globalFile]) {
    if (!file) continue;
    let text = "";
    if (typeof readConfigTextCached === "function") {
      const cached = readConfigTextCached(file);
      if (cached === null) continue;
      text = cached;
    } else {
      try {
        text = fs.readFileSync(file, "utf8");
      } catch {
        continue; /* no such file: the next layer */
      }
    }
    for (const k of Object.keys(keys)) {
      if (out[k] === null) out[k] = desktopSwitchSetting(text, keys[k]);
    }
  }
  return { hold: out.hold === true, wake: out.wake === true, emergency: out.emergency === true };
}

//: The talk key's own key, as the hook numbers it; [] for off / not set.
function talkHoldCodes(choice) {
  return typeof choice === "string" && Object.prototype.hasOwnProperty.call(TALK_HOLD_KEYCODES, choice)
    ? TALK_HOLD_KEYCODES[choice]
    : [];
}

//: Is this hook event the talk key going down as the user picked it: its key
//: with exactly its modifiers (Ctrl and Alt, Shift only when it is in the
//: key, never the Windows key)? Pure.
function talkHoldMatch(choice, e) {
  if (!e || !talkHoldCodes(choice).includes(e.keycode)) return false;
  const shift = choice.includes("shift");
  return e.ctrlKey === true && e.altKey === true && (e.shiftKey === true) === shift && e.metaKey !== true;
}

//: One event from the hook. ANY OTHER KEY returns here at once, before
//: anything is kept: only the talk key's down and up go further. Acts only
//: while the hook is live and the talk key is really held by Iron Jarvis (a
//: key another program holds is that program's).
function onTalkHookEvent(type, e, now = Date.now()) {
  const choice = hotkeyState.talkChoice;
  if (!e || !talkHoldCodes(choice).includes(e.keycode)) return null;
  if (!holdState.live || !hotkeyState.talk) return null;
  if (type === "keydown") {
    if (!talkHoldMatch(choice, e)) return null;
    holdState.lastDownAt = now;
    if (holdState.down) return null; // the key repeating while it is held
    holdState.down = true;
    holdState.downAt = now;
    const did = pressTalkKey({ hold: true });
    holdState.opened = did === "open" || did === "listen";
    return did;
  }
  if (type === "keyup") {
    if (!holdState.down) return null;
    holdState.down = false;
    const opened = holdState.opened;
    holdState.opened = false;
    if (!opened) return null; // that press was the second one: it sent on the way down
    return now - holdState.downAt >= TALK_HOLD_MIN_MS ? releaseTalkKey() : holdTapped();
  }
  return null;
}

//: The key went up after a hold: send what was heard (the second press's
//: send; said again once the page listens, when it has not said so yet).
function releaseTalkKey() {
  quickHeld = false;
  const win = liveQuickAnswer();
  if (!win || !(quickListenWanted || quickListenActive || quickMicOpen)) return "none";
  quickListenWanted = false;
  quickStopPending = !(quickListenActive || quickMicOpen);
  sendToQuickAnswer("quick-ask:stop-listening");
  return "send";
}

//: A tap, not a hold: the page goes back to sending on a pause or on the next
//: press, as the talk key always has.
function holdTapped() {
  quickHeld = false;
  sendToQuickAnswer("quick-ask:hold", false);
  return "tap";
}

//: The global talk key, pressed. While the hook is live it has the press (its
//: down within TALK_HOOK_GRACE_MS of this, either side, is the same press);
//: with no word from it in that time (a window the hook cannot hear) this is
//: an ordinary press. Without the hook it is the press it always was.
function talkShortcutPressed(now = Date.now()) {
  if (!holdState.live) return pressTalkKey();
  if (holdState.down || now - holdState.lastDownAt < TALK_HOOK_GRACE_MS) return "hook";
  if (now - holdState.shortcutAt < TALK_HOOK_GRACE_MS) return "wait"; // the key repeating: one wait
  holdState.shortcutAt = now;
  const t = setTimeout(() => {
    if (holdState.lastDownAt < holdState.shortcutAt && !holdState.down) pressTalkKey();
  }, TALK_HOOK_GRACE_MS);
  if (t && typeof t.unref === "function") t.unref();
  return "wait";
}

//: `quick-ask:held`: is the talk key held down now? Only the answer window's
//: own dashboard frame asks (it sends on the release, not on a pause).
function quickAskHeld(event) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return false;
  return quickHeld === true;
}

//: The hook module, required the FIRST time Hold to talk starts, never before.
function loadKeyHook() {
  if (_keyHook) return _keyHook;
  const mod = require("uiohook-napi");
  const hook = mod && mod.uIOhook;
  if (!hook || typeof hook.start !== "function" || typeof hook.on !== "function") {
    throw new Error("the keyboard hook module has no hook in it");
  }
  _keyHook = hook;
  return _keyHook;
}

function holdFailed(err) {
  holdState.live = false;
  holdState.why = "failed";
  holdState.detail = String((err && err.message) || err || "").slice(0, 200);
  desktopLog("error", "[hold] Hold to talk could not start:", holdState.detail);
}

//: Put the system's hook in (loading the module the first time). False, with
//: `why` "failed" and the reason, when it cannot; the global key then presses
//: as before.
function startKeyHook() {
  if (holdState.live) return true;
  let hook;
  try {
    hook = loadKeyHook();
  } catch (err) {
    holdFailed(err);
    return false;
  }
  if (!_keyHookHandlers) {
    _keyHookHandlers = { down: (e) => onTalkHookEvent("keydown", e), up: (e) => onTalkHookEvent("keyup", e) };
  }
  try {
    hook.on("keydown", _keyHookHandlers.down);
    hook.on("keyup", _keyHookHandlers.up);
    hook.start();
  } catch (err) {
    try {
      hook.removeListener("keydown", _keyHookHandlers.down);
      hook.removeListener("keyup", _keyHookHandlers.up);
    } catch {
      /* never added */
    }
    holdFailed(err);
    return false;
  }
  holdState.live = true;
  holdState.why = null;
  holdState.detail = "";
  holdState.down = false;
  holdState.opened = false;
  desktopLog("warn", "[hold] Hold to talk is on");
  return true;
}

//: Take the system's hook out. A key held down at that moment is let go as a
//: release (what was heard is sent), so the microphone never waits for an up
//: that will not come.
function stopKeyHook() {
  const wasLive = holdState.live;
  const heldOpen = holdState.down && holdState.opened;
  holdState.live = false;
  holdState.down = false;
  holdState.opened = false;
  if (heldOpen) releaseTalkKey();
  if (!wasLive || !_keyHook) return false;
  try {
    _keyHook.removeListener("keydown", _keyHookHandlers.down);
    _keyHook.removeListener("keyup", _keyHookHandlers.up);
  } catch {
    /* already gone */
  }
  try {
    _keyHook.stop();
  } catch (err) {
    desktopLog("error", "[hold] the keyboard hook did not stop cleanly:", err && err.message);
  }
  desktopLog("warn", "[hold] Hold to talk is off");
  return true;
}

//: The doctor's copy of Hold to talk's state (<home>/hold-to-talk.json:
//: on, live, why, the reason), written only when it changes, and never
//: before Hold to talk was first turned on in this run. Never throws.
function writeHoldReport() {
  const report = { on: holdState.wanted, live: holdState.live, why: holdState.why, detail: holdState.detail };
  const text = JSON.stringify(report);
  if (text === _holdReported || (!report.on && !_holdReported)) return false;
  try {
    fs.writeFileSync(
      path.join(updateChannelHome(), "hold-to-talk.json"),
      JSON.stringify({ ...report, at: new Date().toISOString() })
    );
    _holdReported = text;
    return true;
  } catch {
    return false;
  }
}

//: The words the doctor shows for a session the hook cannot hear.
const KEY_HOOK_UNSUPPORTED_DETAIL = "this Linux desktop is a Wayland session, where a held key cannot be heard";
//: ... and for a Linux desktop that gives the app no X display (H-27).
const KEY_HOOK_NO_DISPLAY_DETAIL = "this Linux desktop gives the app no X11 display, where a held key cannot be heard";

//: Why the keyboard hook can NOT hear a held key here, or "" when it can.
//: Linux only. "wayland" in a Wayland session: the hook reads X11 only, and
//: under Wayland it starts but never hears another program's keys, so
//: Settings would say it works while it does nothing. "no-display" with no
//: X display (DISPLAY empty): loaded there, its start fails ("Failed to
//: open X11 display."), so Settings and the doctor would say to restart or
//: reinstall, which cannot help, and when the app ends, the hook's X
//: toolkit ends it with exit 1 (libXt's "Couldn't find per display
//: information": GitHub's screenless Linux builder, run 49018793271), which
//: no try/catch here could stop. Every other system, and an X11 session
//: with a display, can. Pure.
function keyHookUnsupported(platform, env) {
  if (platform !== "linux") return "";
  const e = env && typeof env === "object" ? env : {};
  const session = String(e.XDG_SESSION_TYPE || "").toLowerCase();
  if (session === "wayland") return "wayland";
  if (session !== "x11" && e.WAYLAND_DISPLAY) return "wayland";
  return String(e.DISPLAY || "").trim() ? "" : "no-display";
}

//: Hold to talk as the setting `on` says: the hook in while it is on AND a
//: talk key is picked AND this system lets it hear the key, out otherwise.
//: A hook that failed is tried again only once the setting or the key
//: changed (not every 15 seconds).
function applyTalkHold(on) {
  const choice = hotkeyState.talkChoice;
  holdState.wanted = on === true;
  const want = holdState.wanted && talkLadder(choice).length > 0;
  const key = `${want}|${choice}`;
  const unsupported = want ? keyHookUnsupported(process.platform, process.env) : "";
  if (!want) {
    stopKeyHook();
    holdState.why = holdState.wanted ? "no-key" : null;
    holdState.detail = "";
  } else if (unsupported) {
    // Never loaded here: the talk key keeps working by pressing it twice,
    // at once (no wait for a hook that would never speak).
    stopKeyHook();
    holdState.why = "unsupported";
    holdState.detail = unsupported === "no-display" ? KEY_HOOK_NO_DISPLAY_DETAIL : KEY_HOOK_UNSUPPORTED_DETAIL;
  } else if (!holdState.live && !(holdState.why === "failed" && holdState.failedKey === key)) {
    if (!startKeyHook()) holdState.failedKey = key;
  }
  writeHoldReport();
  return holdState.live;
}

//: Why "Hey Jarvis" does not listen now, from what this shell knows: "off";
//: "unsupported" (a system whose lock this shell cannot hear, so it could
//: not pause while the PC is locked: it never listens there); "failed" (its
//: listening window crashed WAKE_CRASHES_MAX times: nothing listens until the
//: setting changes); Emergency stop, the PC locked, on battery below 20%;
//: null = it may. Pure.
function wakePauseWhy(s) {
  if (!s || s.wanted !== true) return "off";
  if (!WAKE_LOCK_PLATFORMS.includes(s.platform)) return "unsupported";
  if (s.crashes >= WAKE_CRASHES_MAX) return "failed";
  if (s.emergency) return "emergency";
  if (s.locked) return "locked";
  const b = s.battery;
  if (b && b.charging === false && typeof b.level === "number" && b.level < WAKE_LOW_BATTERY) return "battery";
  return null;
}

//: Is "Hey Jarvis" really listening: on, and its page says its microphone is open?
function wakeSignOn() {
  return wakeState.wanted === true && wakeState.mic === true;
}

function liveWake() {
  return wakeWin && !wakeWin.isDestroyed() ? wakeWin : null;
}

//: Did this IPC message come from the hidden listening window itself?
function isFromWake(event) {
  const win = liveWake();
  const own = win && win.webContents;
  const sender = event && event.sender;
  if (!sender || !own) return false;
  return sender === own || (sender.id !== undefined && sender.id === own.id);
}

//: The tray as it should look now. While the talk key's microphone is open
//: its sign is in front, and it puts this back when it goes. Never throws.
function redrawTraySign() {
  if (!tray || listeningSignOn) return false;
  try {
    (_trayTipRaw || ((t) => tray.setToolTip(t)))(trayWordsNow());
  } catch {
    /* tray gone */
  }
  try {
    const pic = trayPictureNow();
    if (pic) tray.setImage(pic);
  } catch {
    /* tray gone */
  }
  return true;
}

//: The wake word's microphone, open or not, as its page said (or closed
//: because its window is gone). The tray follows it.
function setWakeMic(on) {
  const want = on === true;
  if (wakeState.mic === want) return want;
  wakeState.mic = want;
  sampleWakeCpu(); // opened: the first sample; closed: the count goes
  redrawTraySign();
  return want;
}

//: This PC's processor cores (Task Manager's 100% is all of them).
function wakeCpuCores() {
  try {
    return Math.max(1, require("os").cpus().length || 1);
  } catch {
    return 1;
  }
}

//: The listening window's process: its id, and the processor seconds it has
//: used since it started (Electron's app.getAppMetrics, cumulativeCPUUsage).
//: Null when there is no such figure. Never throws.
function wakeWindowCpu(win) {
  try {
    const pid = win.webContents.getOSProcessId();
    const m = (app.getAppMetrics() || []).find((p) => p && p.pid === pid);
    const s = m && m.cpu ? m.cpu.cumulativeCPUUsage : undefined;
    return pid && typeof s === "number" && Number.isFinite(s) ? { pid, s } : null;
  } catch {
    return null;
  }
}

//: One sample of the listening window's processor time: taken when its
//: microphone opens and on every read of the settings while it really
//: listens; none is kept while it does not. A new window (a new process)
//: starts a new count; only the last WAKE_CPU_WINDOW_MS counts. Never throws.
function sampleWakeCpu(now = Date.now()) {
  const win = liveWake();
  if (!win || !wakeSignOn()) {
    wakeCpu.pid = 0;
    wakeCpu.samples = [];
    return null;
  }
  const got = wakeWindowCpu(win);
  if (!got) return wakeCpuShare();
  if (got.pid !== wakeCpu.pid) {
    wakeCpu.pid = got.pid;
    wakeCpu.samples = [];
  }
  const last = wakeCpu.samples[wakeCpu.samples.length - 1];
  if (!last || now > last.t) wakeCpu.samples.push({ t: now, s: got.s });
  while (wakeCpu.samples.length > 2 && now - wakeCpu.samples[0].t > WAKE_CPU_WINDOW_MS) wakeCpu.samples.shift();
  return wakeCpuShare();
}

//: The listening window's share of this PC's whole processor (all its
//: cores, as Task Manager counts), in percent, over its samples; null until
//: two samples at least a second apart. Iron Jarvis measures the speech
//: model's share the same way (voice_wake.WakeMeter); Settings adds the two.
function wakeCpuShare() {
  const a = wakeCpu.samples[0];
  const b = wakeCpu.samples[wakeCpu.samples.length - 1];
  if (!a || !b || b.t - a.t < 1000) return null;
  const used = Math.max(0, b.s - a.s);
  return Math.round((used / ((b.t - a.t) / 1000) / wakeCpuCores()) * 100 * 100) / 100;
}

//: Iron Jarvis's `/voice/wake` socket, opened by THIS process (Node's own
//: WebSocket sends no Origin, and the token stays here). Opened only while
//: "Hey Jarvis" is on and not paused, and not before `retryAt`. Never throws.
function openWakeSocket(now = Date.now()) {
  if (wakeSocket || !wakeState.wanted || wakePauseWhy(wakeState) !== null || now < wakeState.retryAt) return false;
  const WS = typeof WebSocket === "function" ? WebSocket : null;
  if (!WS) {
    // Not in this build (Electron's Node has had it since Node 22): said as
    // "could not reach Iron Jarvis", tried again after the wait.
    wakeState.socketWhy = "lost";
    wakeState.retryAt = now + WAKE_SOCKET_RETRY_MS;
    return false;
  }
  let ws;
  try {
    ws = new WS(`ws://127.0.0.1:${DAEMON_PORT}/voice/wake?token=${encodeURIComponent(authToken || "")}`);
  } catch {
    wakeState.socketWhy = "lost";
    wakeState.retryAt = now + WAKE_SOCKET_RETRY_MS;
    return false;
  }
  ws.binaryType = "arraybuffer";
  wakeSocket = ws;
  wakeState.socket = "opening";
  ws.onmessage = (ev) => wakeSocketSaid(ws, ev && ev.data);
  ws.onclose = () => wakeSocketClosed(ws);
  ws.onerror = () => {}; // a close follows
  return true;
}

//: One word from Iron Jarvis's socket: ready, the phrase, paused or no model.
function wakeSocketSaid(ws, data, now = Date.now()) {
  if (ws !== wakeSocket) return null;
  let m = null;
  try {
    m = JSON.parse(String(data));
  } catch {
    return null;
  }
  if (!m || typeof m !== "object") return null;
  if (m.ready === true) {
    wakeState.socket = "ready";
    wakeState.socketWhy = null;
    tellWake();
    return "ready";
  }
  if (m.wake === true) return wakeHeard(now) ? "pressed" : "ignored";
  if (typeof m.paused === "string") {
    wakeState.socketWhy = m.paused === "emergency_stop" ? "emergency" : "off";
    wakeState.retryAt = now + WAKE_SOCKET_RETRY_MS;
    closeWakeSocket();
    tellWake(now); // the page's microphone closes at once
    return "paused";
  }
  if (m.error) {
    wakeState.socketWhy = "no-model";
    wakeState.retryAt = now + WAKE_NO_MODEL_RETRY_MS;
    closeWakeSocket();
    tellWake(now);
    return "no-model";
  }
  return null;
}

//: The socket closed by itself (Iron Jarvis restarting, a bad frame): the
//: page is told to stop at once, and it is opened again after a moment.
function wakeSocketClosed(ws, now = Date.now()) {
  if (ws !== wakeSocket) return false;
  wakeSocket = null;
  wakeState.socket = "closed";
  if (!wakeState.socketWhy) wakeState.socketWhy = "lost";
  wakeState.retryAt = Math.max(wakeState.retryAt, now + WAKE_SOCKET_RETRY_MS);
  tellWake(now);
  return true;
}

//: Close the socket (paused, turned off, quitting). Never throws.
function closeWakeSocket() {
  const ws = wakeSocket;
  wakeSocket = null;
  wakeState.socket = "closed";
  if (!ws) return false;
  ws.onmessage = null;
  ws.onclose = null;
  try {
    ws.close();
  } catch {
    /* already closed */
  }
  return true;
}

//: Tell the listening page whether to listen now (`wake:run {run, why}`):
//: to listen only while nothing pauses it AND Iron Jarvis's socket is ready
//: (opened here when it may be; closed here when it is paused). Said again
//: on every read of the settings; the page does nothing on a repeat.
function tellWake(now = Date.now()) {
  const why = wakePauseWhy(wakeState);
  wakeState.why = why;
  if (why !== null) {
    closeWakeSocket();
    if (why !== "off") wakeState.retryAt = 0; // released: try at once
  } else if (wakeState.socket === "closed") {
    openWakeSocket(now);
  }
  const run = why === null && wakeState.socket === "ready";
  const win = liveWake();
  if (!win || !wakeState.loaded) return false;
  try {
    win.webContents.send("wake:run", { run, why: run ? null : why || wakeState.socketWhy || "starting" });
    return true;
  } catch {
    return false; /* mid-teardown */
  }
}

//: The listening window went (closed or crashed). When it was the live one,
//: Iron Jarvis's socket closes with it: no socket stays open with no
//: microphone behind it (a new window opens a new one once it has loaded).
function wakeGone(win) {
  if (wakeWin === win) {
    wakeWin = null;
    wakeState.loaded = false;
    closeWakeSocket();
  }
  setWakeMic(false);
}

//: The ONE hidden listening window, built while "Hey Jarvis" is on. It is
//: never shown, has no taskbar button and takes no focus; it loads only the
//: app's own page and never another, and it reaches nothing over the network.
function ensureWakeWindow() {
  if (liveWake()) return wakeWin;
  if (wakeState.crashes >= WAKE_CRASHES_MAX) return null;
  wakeState.loaded = false;
  const win = new BrowserWindow({
    show: false,
    width: 240,
    height: 120,
    frame: false,
    skipTaskbar: true,
    focusable: false,
    webPreferences: {
      preload: path.join(__dirname, "wake-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      // A hidden window keeps hearing (its audio is not slowed), and its
      // microphone's audio starts without a press in the page.
      backgroundThrottling: false,
      autoplayPolicy: "no-user-gesture-required",
      spellcheck: false,
    },
  });
  wakeWin = win;
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.webContents.on("will-redirect", (event) => event.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("did-finish-load", () => {
    if (wakeWin !== win) return;
    wakeState.loaded = true;
    tellWake();
  });
  win.webContents.on("render-process-gone", () => {
    wakeState.crashes += 1;
    wakeGone(win);
    try {
      win.destroy();
    } catch {
      /* already gone */
    }
  });
  win.on("closed", () => wakeGone(win));
  win.loadFile(path.join(__dirname, "wake.html"));
  return win;
}

//: Close the listening window and Iron Jarvis's socket: the microphone
//: closes with them, and the sign goes.
function closeWakeWindow() {
  closeWakeSocket();
  const win = liveWake();
  wakeWin = null;
  wakeState.loaded = false;
  setWakeMic(false);
  if (win) {
    try {
      win.destroy();
    } catch {
      /* already gone */
    }
  }
  return !!win;
}

//: "Hey Jarvis" as the settings say: the listening window while it is on
//: (told to listen or to pause), none while it is off.
function applyWakeWord(sw) {
  wakeState.wanted = !!(sw && sw.wake === true);
  wakeState.emergency = !!(sw && sw.emergency === true);
  if (!wakeState.wanted) {
    closeWakeWindow();
    wakeState.crashes = 0;
    wakeState.pageWhy = null;
    wakeState.socketWhy = null;
    wakeState.retryAt = 0;
    wakeState.why = "off";
    return false;
  }
  if (wakePauseWhy(wakeState) === "unsupported") {
    // Not on this system: no window, no microphone, no socket.
    closeWakeWindow();
    wakeState.why = "unsupported";
    return false;
  }
  // The lock as the system says it NOW, before anything may listen: the lock
  // events never come for a PC that was locked before the app started.
  wakeState.locked = lockedNow(wakeState.locked);
  ensureWakeWindow();
  tellWake();
  return true;
}

//: Is the PC locked now, as the system says (Electron's
//: powerMonitor.getSystemIdleState: "locked" on Windows and macOS)? The
//: "lock-screen" and "unlock-screen" events say only when the lock CHANGES,
//: never for a PC that was already locked when the app started (an update
//: that installed itself while the PC was locked restarts it there), so this
//: is read on every read of the settings while "Hey Jarvis" is on, which
//: also covers an event that was missed. "active" or "idle" is unlocked; any
//: other answer ("unknown", which Windows and macOS do not give) or a read
//: that fails keeps what the events last said. Never throws.
function lockedNow(prev) {
  try {
    const s = powerMonitor.getSystemIdleState(1);
    if (s === "locked") return true;
    if (s === "active" || s === "idle") return false;
  } catch {
    /* no reading: the events' word stands */
  }
  return prev === true;
}

//: `wake:frame`: one frame of the page's microphone, passed on to Iron
//: Jarvis's socket. Only from the listening window, only while it may listen
//: and its microphone is open, at most WAKE_FRAME_MAX bytes. Never logged.
function wakeFrame(event, buf) {
  if (!isFromWake(event) || !wakeSocket || wakeState.socket !== "ready") return false;
  if (!wakeState.mic || wakePauseWhy(wakeState) !== null) return false;
  const n = buf && typeof buf.byteLength === "number" ? buf.byteLength : 0;
  if (!n || n > WAKE_FRAME_MAX) return false;
  try {
    wakeSocket.send(buf);
    return true;
  } catch {
    return false; /* closing: its close says so */
  }
}

//: `wake:state {mic, why}`: the page's microphone, open or not, and why not.
function wakeReport(event, raw) {
  if (!isFromWake(event)) return false;
  const r = raw && typeof raw === "object" ? raw : {};
  const mic = r.mic === true && wakeState.wanted;
  wakeState.pageWhy = mic ? null : typeof r.why === "string" && WAKE_PAGE_WHY.includes(r.why) ? r.why : null;
  setWakeMic(mic);
  return true;
}

//: `wake:battery {charging, level}`: the PC's battery as the page reads it.
//: Not known reads as charging (never paused for a battery nobody saw).
function wakeBattery(event, raw) {
  if (!isFromWake(event)) return false;
  const r = raw && typeof raw === "object" ? raw : {};
  const level = Number(r.level);
  wakeState.battery = {
    charging: r.charging !== false,
    level: Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 1,
  };
  tellWake();
  return true;
}

//: The phrase was heard (Iron Jarvis's socket said so). It is a press of the
//: talk key, unless it is off or paused, its microphone is not open, it
//: opened Quick Ask a moment ago, or the talk key is already listening (never
//: a send).
function wakeHeard(now = Date.now()) {
  if (!wakeState.wanted || wakePauseWhy(wakeState) !== null || !wakeState.mic) return false;
  if (now - wakeState.heardAt < WAKE_COOLDOWN_MS) return false;
  if (quickListenWanted || quickListenActive || quickMicOpen) return false;
  wakeState.heardAt = now;
  pressTalkKey();
  return true;
}

//: Hold to talk and "Hey Jarvis" for the page (Settings, the doctor's words):
//: labels and reasons, never a key's number. `cpu`: the listening window's
//: measured share of the processor while it listens, else null.
function voiceSwitchState() {
  const pause = wakeState.wanted ? wakePauseWhy(wakeState) : null;
  return {
    talkHold: { on: holdState.wanted === true, live: holdState.live === true, why: holdState.why ?? null },
    wakeWord: {
      on: wakeState.wanted === true,
      listening: wakeSignOn(),
      why: !wakeState.wanted || wakeSignOn() ? null : pause || wakeState.socketWhy || wakeState.pageWhy || null,
      cpu: wakeSignOn() ? wakeCpuShare() : null,
    },
  };
}

//: One read of the three switches, applied.
function syncVoiceSwitches() {
  let sw = { hold: false, wake: false, emergency: false };
  try {
    sw = readVoiceSwitches(updateChannelHome());
  } catch (err) {
    desktopLog("error", "[voice] could not read Hold to talk and Hey Jarvis:", err && err.message);
  }
  applyTalkHold(sw.hold);
  applyWakeWord(sw);
  sampleWakeCpu();
  return voiceSwitchState();
}

//: `voice-switches:refresh`: read them again now (just after Settings saved
//: one). Any dashboard frame of ours.
function voiceSwitchesRefresh(event) {
  if (!isTrustedDashboardSender(event)) return null;
  syncTalkKey({ retry: true });
  return syncVoiceSwitches();
}

//: Armed once at start-up: read now and every DESKTOP_SWITCHES_POLL_MS (the
//: settings' own words: "within about 15 seconds"), and the PC's lock pauses
//: the wake word (Windows and macOS say so; on any other system the wake word
//: never listens at all: wakePauseWhy says "unsupported"). The lock is read
//: on every read of the settings too (lockedNow, in applyWakeWord): the
//: events only say when it changes.
function installVoiceSwitches() {
  if (_voiceSwitchesTimer) return;
  syncVoiceSwitches();
  if (typeof watchConfigFiles === "function") {
    _voiceSwitchesTimer = true;
    watchConfigFiles(() => syncVoiceSwitches());
  } else {
    _voiceSwitchesTimer = setInterval(() => syncVoiceSwitches(), DESKTOP_SWITCHES_POLL_MS);
    if (_voiceSwitchesTimer && typeof _voiceSwitchesTimer.unref === "function") _voiceSwitchesTimer.unref();
  }
  try {
    powerMonitor.on("lock-screen", () => {
      wakeState.locked = true;
      tellWake();
    });
    powerMonitor.on("unlock-screen", () => {
      wakeState.locked = false;
      tellWake();
    });
  } catch {
    /* powerMonitor unavailable: never counted as locked */
  }
}

// --- Quick Ask keeps going when you look away (next leaps 36-c, R4.42) ----
// Close Quick Ask's window mid-answer and the answer carries on: the turn is
// Iron Jarvis's own (a named turn), and the window only hides. What 36-c adds
// is what you see meanwhile, and after:
//  * while the answer is being written OUT OF SIGHT (the window hidden or
//    gone), the main window's taskbar button shows progress
//    (`setProgressBar(2)`: no number, it only says work goes on);
//  * when it ends unseen, a SMALL DOT: on the main window's taskbar button
//    (`setOverlayIcon`, Windows) and on the tray icon (`tray-ready.png`, with
//    "Your quick answer is ready" under the tray's own words). The tray is the
//    sign that always exists: a main window closed to the tray is destroyed,
//    and the answer window has no taskbar button. An answer that could not
//    finish gets the same dot (the chat says what happened); one that was
//    stopped gets none;
//  * the hotkey (and the tray's Quick Ask…) then shows THAT answer, not an
//    empty box (`reopenQuickAnswer`), until a new one starts: Enter in the
//    box, the talk key, "New question" in the window, or "Continue in the
//    main window" (the chat is the main window's then). It is remembered for
//    QUICK_REMEMBER_MS after the answer ended or the window was last on
//    screen, whichever is later; the dot goes with the memory. An answer let
//    go stays let go (`quickLetGo`): those presses only HIDE the window, so a
//    reply still being written finishes in its page, and that page's word
//    brings back no dot, no bar, no notice and no flash;
//  * the dot, the progress and a flash are cleared the moment the window is
//    on screen (`quickSeen`).
// THE DEFAULT IS THE DOT ALONE (master plan R4.42 and its table of notices):
// a notice ("Your quick answer is ready") and a taskbar flash come only under
// the Notifications row `quick_ask_notice` (off until turned on; read from
// config.toml at the end, as the desktop switches are), once per answer
// (an end is final: `endQuickTurn` acts on a running turn only), and the
// notice names NO word from the chat, in any chat: a
// Local only chat's words never reach a screen that may be shared, and no
// other chat's do either. The tray's long-reply notice (`chat.turn_finished`,
// runOutcomeNotice) leaves a Quick Ask turn to this (`quickOwnsOutcome`), so
// one Quick Ask answer raises one notice at most, and none by default.
// WHERE THE END COMES FROM: the answer window's page names its turn and chat
// (`quick-ask:turn {turn, thread, running}`, only that window's own dashboard
// frame); the end and how it ended are Iron Jarvis's own record
// (`GET /chat/turns/<id>`, its `status`), asked when the page says the turn
// stopped running and, while the answer is written out of sight, every
// QUICK_TURN_POLL_MS (a page the idle timer or a crash destroyed says
// nothing) — never the page's word alone. Nothing is checked while nothing
// is being written out of sight, with one exception: the page's word and
// the record's end are not one moment (the daemon sets the status after the
// lane's own wrap-up), so an end the page showed ON SCREEN (said while the
// window is on screen, or the window shown after it was said) is SEEN
// (`endSeen`): that answer shows no bar, and its record is asked, on screen
// too, until it settles or QUICK_TURN_MISSES_MAX checks pass; that end gets
// no dot, no notice and no flash.
const QUICK_REMEMBER_MS = 30 * 60 * 1000;
const QUICK_TURN_POLL_MS = 5000;
//: A turn Iron Jarvis does not know this many checks in a row has no end to show.
const QUICK_TURN_MISSES_MAX = 12;
//: The newest Quick Ask turns, for the tray's long-reply notice (quickOwnsOutcome).
const QUICK_TURN_IDS_MAX = 20;
//: The Notifications row (settings/schema.py `quick_ask_notice`, core/config).
const QUICK_ASK_NOTICE_KEY = "quick_ask_notice";
const QUICK_READY_WORDS = "Your quick answer is ready";
const QUICK_FAILED_WORDS = "Your quick answer could not finish";
const QUICK_NOTICE_NO_KEY = "Open Quick Ask from the tray icon to read it.";
//: The Quick Ask answer the hotkey shows: {turn, thread, running, outcome,
//: unseen, at, misses, recheck, pageEnded, endSeen}, or null.
let quickChat = null;
//: The chat the answer window's page last said it shows ("" = none, or unknown).
let quickWindowThread = "";
let quickTurnIds = [];
//: The newest turns Quick Ask let go (forgetQuickChat), at most
//: QUICK_TURN_IDS_MAX: a later word from a page that names one brings back
//: nothing (noteQuickTurn), since the window only hides.
let quickLetGo = [];
let quickDotOn = false;
let quickProgressOn = false;
let quickFlashing = false;
let _quickPollTimer = null;
let _quickForgetTimer = null;
let _quickAsking = false;
let _quickReadyDot = null;
let _quickTrayReady = null;

//: A Quick Ask turn's or chat's id as the page gave it, or "" (pure).
function quickId(raw) {
  const s = typeof raw === "string" ? raw.trim() : "";
  return QUICK_THREAD_RX.test(s) ? s : "";
}

//: The address that shows a remembered answer again: its chat, compact, as
//: a pop-out. Never `new=1` or `quick=1`: nothing is sent. Pure.
function quickResumeUrl(base, thread) {
  return `${base}/chat?thread=${thread}&compact=1&popout=1`;
}

//: Is the answer window on screen now?
function quickAnswerOnScreen() {
  const win = liveQuickAnswer();
  return !!(win && win.isVisible());
}

//: The dot (desktop/assets/ready-dot.png): the main window's taskbar overlay.
function quickReadyDot() {
  if (_quickReadyDot && !_quickReadyDot.isEmpty()) return _quickReadyDot;
  try {
    _quickReadyDot = nativeImage.createFromPath(path.join(__dirname, "assets", "ready-dot.png"));
  } catch {
    _quickReadyDot = nativeImage.createEmpty();
  }
  return _quickReadyDot;
}

//: The tray's own icon with the dot in its corner (desktop/assets/tray-ready.png).
function quickTrayReady() {
  if (_quickTrayReady && !_quickTrayReady.isEmpty()) return _quickTrayReady;
  try {
    _quickTrayReady = nativeImage.createFromPath(path.join(__dirname, "assets", "tray-ready.png"));
  } catch {
    _quickTrayReady = nativeImage.createEmpty();
  }
  return _quickTrayReady;
}

//: What the tray says now: "Listening" while the microphone is open (37-b),
//: else its own words, with the ready line under them while a quick answer
//: waits unseen.
//: 37-c: while "Hey Jarvis" really listens, a line under the tray's own words
//: says so (its own words stay: an update or offline note is not hidden).
function trayWordsNow() {
  if (listeningSignOn) return LISTENING_TRAY_TIP;
  const base = wakeSignOn() ? `${trayTipBase}\n${WAKE_TRAY_LINE}` : trayTipBase;
  return quickDotOn ? `${base}\n${QUICK_READY_WORDS}` : base;
}

//: The tray's picture now: the microphone while it is open (37-b; null when
//: that picture is missing, so nothing changes), else the dotted icon while a
//: quick answer waits unseen, else its own.
//: 37-c: the microphone too while "Hey Jarvis" really listens (its
//: microphone is open), in front of the dot.
function trayPictureNow() {
  if (listeningSignOn) {
    const badge = listeningBadge();
    return badge.isEmpty() ? null : badge;
  }
  if (wakeSignOn()) {
    const badge = listeningBadge();
    if (!badge.isEmpty()) return badge;
  }
  if (quickDotOn) {
    const ready = quickTrayReady();
    if (!ready.isEmpty()) return ready;
  }
  return trayImageBase;
}

//: The main window's taskbar progress, as `quickProgressOn` says.
function quickProgress(win) {
  if (!win || win.isDestroyed() || typeof win.setProgressBar !== "function") return false;
  try {
    win.setProgressBar(quickProgressOn ? 2 : -1);
    return true;
  } catch {
    return false; /* no taskbar button */
  }
}

//: The dot as `quickDotOn` says: on the main window's button (the microphone
//: badge stays in front while it is open: listeningOverlay) and on the tray.
function quickDotSign() {
  listeningOverlay(mainWin);
  if (!tray || listeningSignOn) return; // the microphone's sign puts this back when it goes
  try {
    (_trayTipRaw || ((t) => tray.setToolTip(t)))(trayWordsNow());
  } catch {
    /* tray gone */
  }
  try {
    const pic = trayPictureNow();
    if (pic) tray.setImage(pic);
  } catch {
    /* tray gone */
  }
}

function stopQuickFlash() {
  if (!quickFlashing) return;
  quickFlashing = false;
  try {
    if (mainWin && !mainWin.isDestroyed()) mainWin.flashFrame(false);
  } catch {
    /* no taskbar button */
  }
}

//: Draw what 36-c shows now (only a change is drawn), and keep the check
//: running only while an answer is being written out of sight, or while
//: the record of an end already seen has not caught up (`endSeen`: the
//: check goes on on screen too, bounded, and that answer never shows a bar).
function quickSigns() {
  const c = quickChat;
  const onScreen = quickAnswerOnScreen();
  const writing = !!(c && c.running && !c.endSeen && !onScreen);
  const asking = !!(c && c.running && (c.endSeen || !onScreen));
  const dot = !!(c && c.unseen && !onScreen);
  if (writing !== quickProgressOn) {
    quickProgressOn = writing;
    quickProgress(mainWin);
  }
  if (dot !== quickDotOn) {
    quickDotOn = dot;
    quickDotSign();
  }
  if (asking && !_quickPollTimer) {
    _quickPollTimer = setInterval(quickPollTick, QUICK_TURN_POLL_MS);
    if (_quickPollTimer && typeof _quickPollTimer.unref === "function") _quickPollTimer.unref();
  } else if (!asking && _quickPollTimer) {
    clearInterval(_quickPollTimer);
    _quickPollTimer = null;
  }
}

//: Let the remembered answer go (its dot, its progress, its flash), for good:
//: its turn joins `quickLetGo`, so a later word from its page (the window
//: only hides, so a reply still being written goes on there and says its
//: end) never brings it back. With `release` (it went on in the main
//: window) its turn is an ordinary chat's again, for the tray's long-reply
//: notice.
function forgetQuickChat(opts) {
  const c = quickChat;
  quickChat = null;
  if (c) quickLetGo = [...quickLetGo.filter((t) => t !== c.turn), c.turn].slice(-QUICK_TURN_IDS_MAX);
  if (c && opts && opts.release) quickTurnIds = quickTurnIds.filter((t) => t !== c.turn);
  if (_quickForgetTimer) clearTimeout(_quickForgetTimer);
  _quickForgetTimer = null;
  stopQuickFlash();
  quickSigns();
}

//: The answer is remembered for QUICK_REMEMBER_MS after `at` (its end, or
//: the window last on screen): this timer lets it go, with its dot.
function armQuickForget() {
  if (_quickForgetTimer) clearTimeout(_quickForgetTimer);
  _quickForgetTimer = null;
  const c = quickChat;
  if (!c || c.running) return;
  _quickForgetTimer = setTimeout(() => {
    _quickForgetTimer = null;
    if (quickChat !== c || c.running || quickAnswerOnScreen()) return;
    if (Date.now() - c.at >= QUICK_REMEMBER_MS) forgetQuickChat();
    else armQuickForget();
  }, Math.max(0, c.at + QUICK_REMEMBER_MS - Date.now()));
  if (_quickForgetTimer && typeof _quickForgetTimer.unref === "function") _quickForgetTimer.unref();
}

//: The remembered answer, or null (none, or remembered too long: let go).
function quickRemembered(now) {
  const c = quickChat;
  if (!c) return null;
  if (!c.running && now - c.at > QUICK_REMEMBER_MS) {
    forgetQuickChat();
    return null;
  }
  return c;
}

//: Is the Notifications row on? Read as Iron Jarvis reads it (the state
//: home's config.toml, then ~/.ironjarvis/config.toml); not set is OFF.
function readQuickAskNotice(homeDir, globalFile = globalConfigFile()) {
  for (const file of [path.join(homeDir || "", "config.toml"), globalFile]) {
    if (!file) continue;
    let text = "";
    if (typeof readConfigTextCached === "function") {
      const cached = readConfigTextCached(file);
      if (cached === null) continue;
      text = cached;
    } else {
      try {
        text = fs.readFileSync(file, "utf8");
      } catch {
        continue; /* no such file: the next layer */
      }
    }
    const value = desktopSwitchSetting(text, QUICK_ASK_NOTICE_KEY);
    if (value !== null) return value;
  }
  return false;
}

function quickAskNoticeOn() {
  try {
    return readQuickAskNotice(updateChannelHome()) === true;
  } catch {
    return false;
  }
}

//: The notice and the flash (only under the Notifications row): the end's
//: own words and the key to press, never a word from the chat.
function quickNotice(c) {
  const title = c.outcome === "failed" ? QUICK_FAILED_WORDS : QUICK_READY_WORDS;
  const key = accelLabel(hotkeyState.spotlight);
  const body = key ? `Press ${key} to read it.` : QUICK_NOTICE_NO_KEY;
  try {
    const note = new Notification({ title, body });
    // A click shows the answer, as the key does; let go meanwhile, the main window.
    note.on("click", () => {
      if (focusQuickAnswer() || reopenQuickAnswer()) return;
      showMainWindow();
    });
    note.show();
  } catch {
    /* notices unavailable: the dot still says it */
  }
  try {
    if (mainWin && !mainWin.isDestroyed()) {
      mainWin.flashFrame(true);
      quickFlashing = true;
    }
  } catch {
    /* no taskbar button */
  }
}

//: The remembered turn ended, as Iron Jarvis's record says (`status`): done,
//: error / interrupted (could not finish), stopped, or "" (no end to show).
//: Unseen (the window not on screen, and the page's end not seen on screen
//: before the record said it: `endSeen`) a done or failed end gets the dot,
//: and under the row its ONE notice and flash.
function endQuickTurn(status, now) {
  const c = quickChat;
  if (!c || !c.running) return;
  c.running = false;
  c.outcome =
    status === "done" ? "done" : status === "error" || status === "interrupted" ? "failed" : status === "stopped" ? "stopped" : "";
  c.at = now;
  c.unseen = !c.endSeen && !quickAnswerOnScreen() && (c.outcome === "done" || c.outcome === "failed");
  if (c.unseen && quickAskNoticeOn()) quickNotice(c);
  armQuickForget();
  quickSigns();
}

//: Ask Iron Jarvis's record how the remembered turn stands. One question at a
//: time; an answer for a turn no longer remembered changes nothing.
//: `pageSaysDone`: the page said the turn stopped running just now (asked
//: again if a question is already on its way). Once the page has said so
//: (`pageEnded`), a turn the record does not know has no end to show. After
//: an end SEEN on screen (`endSeen`) the record is only catching up: every
//: check that does not settle it (still running, or no answer) counts, and
//: QUICK_TURN_MISSES_MAX of them end it with nothing shown.
function checkQuickTurn(pageSaysDone) {
  const c = quickChat;
  if (!c || !c.running) return;
  if (_quickAsking) {
    if (pageSaysDone) c.recheck = true; // asked again the moment this answer lands
    return;
  }
  _quickAsking = true;
  // Whichever answer is remembered when this one lands (a new turn may have
  // started meanwhile) is asked again if its page said it stopped meanwhile.
  const again = () => {
    _quickAsking = false;
    const now = quickChat;
    if (now && now.running && now.recheck) {
      now.recheck = false;
      checkQuickTurn(true);
    }
  };
  daemonRequest("GET", `/chat/turns/${encodeURIComponent(c.turn)}`, null)
    .then((res) => {
      if (quickChat !== c || !c.running) return;
      const r = res && typeof res === "object" ? res : {};
      const tid = quickId(r.thread_id);
      if (tid && !c.thread) c.thread = tid;
      if (r.running === true && !c.endSeen) {
        c.misses = 0;
        c.at = Date.now(); // still being written: remembered while it is
        return;
      }
      const status = typeof r.status === "string" ? r.status : "";
      if (["done", "error", "interrupted", "stopped"].includes(status)) {
        endQuickTurn(status, Date.now());
        return;
      }
      c.misses += 1; // a record not settled yet (or catching up with an end seen)
      if (c.misses >= QUICK_TURN_MISSES_MAX) endQuickTurn("", Date.now());
    })
    .catch((err) => {
      if (quickChat !== c || !c.running) return;
      const unknown = /no such chat turn/i.test(String((err && err.message) || ""));
      if (!unknown && !c.endSeen) return; // not answered: asked again
      c.misses += 1;
      if ((unknown && c.pageEnded) || c.misses >= QUICK_TURN_MISSES_MAX) endQuickTurn("", Date.now());
    })
    .then(again, again);
}

//: Every QUICK_TURN_POLL_MS while an answer is written out of sight, or an
//: end already seen waits for its record (quickSigns). A turn
//: nothing was heard of for QUICK_REMEMBER_MS (Iron Jarvis not answering) is
//: let go.
function quickPollTick() {
  const c = quickChat;
  if (!c || !c.running) {
    quickSigns();
    return;
  }
  if (Date.now() - c.at > QUICK_REMEMBER_MS) {
    forgetQuickChat();
    return;
  }
  checkQuickTurn(false);
}

//: What the answer window's page said (`{turn, thread, running}`, ids
//: checked). A new turn is the answer the hotkey shows from now on (the one
//: before it, and its dot, are let go); the chat a turn was given first is
//: kept (a later chat opened in the window is not that answer's). A turn
//: already let go (`quickLetGo`: New question, Continue in the main window,
//: a fresh answer window) stays let go: its page's later words, running or
//: ended, bring back no answer, no bar, no dot and no notice, and do not
//: hand it back to Quick Ask's notice (`quickTurnIds`).
function noteQuickTurn(r, now) {
  quickWindowThread = r.thread;
  if (!r.turn || quickLetGo.includes(r.turn)) return;
  let c = quickChat;
  if (!c || c.turn !== r.turn) {
    forgetQuickChat();
    c = {
      turn: r.turn,
      thread: r.thread,
      running: true,
      outcome: "",
      unseen: false,
      at: now,
      misses: 0,
      recheck: false,
      pageEnded: false,
      endSeen: false,
    };
    quickChat = c;
    quickTurnIds = [...quickTurnIds.filter((t) => t !== r.turn), r.turn].slice(-QUICK_TURN_IDS_MAX);
  } else if (!c.thread && r.thread) {
    c.thread = r.thread;
  }
  if (c.running) c.at = now;
  if (c.running && !r.running) {
    // The page shows the end. On screen, that end is SEEN, however late the
    // record says so (it is set after the lane's own wrap-up, and Iron
    // Jarvis may be busy): no bar, no dot, no notice for it from now on.
    c.pageEnded = true;
    if (quickAnswerOnScreen()) c.endSeen = true;
    checkQuickTurn(true);
  }
  quickSigns();
}

//: `quick-ask:turn {turn, thread, running}`: only the answer window's own
//: dashboard frame. A running word for a turn that already ended changes
//: nothing (an end is final).
function quickAskTurn(event, raw) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return false;
  const r = raw && typeof raw === "object" ? raw : {};
  noteQuickTurn({ turn: quickId(r.turn), thread: quickId(r.thread), running: r.running === true }, Date.now());
  return true;
}

//: The window is on screen: what waited is seen, and so is an end its page
//: already showed while the record has not caught up yet. An answer not
//: settled yet is asked about at once: a page opened again after the turn
//: ended (the window was destroyed meanwhile) shows that end without naming
//: the turn, and nothing else would ask while the window is on screen.
function quickSeen() {
  const c = quickChat;
  if (c) {
    c.unseen = false;
    c.at = Date.now();
    if (c.running && c.pageEnded) c.endSeen = true;
  }
  stopQuickFlash();
  armQuickForget();
  quickSigns();
  if (c && c.running) checkQuickTurn(false);
}

//: The window left the screen (Esc, its close button, Continue): remembered
//: from now; still being written, the progress and the check start.
function quickLookedAway() {
  const c = quickChat;
  if (c && !c.running) c.at = Date.now();
  armQuickForget();
  quickSigns();
}

//: The answer window's moments, for 36-c (createQuickAnswerWindow).
function watchQuickAnswer(win) {
  win.on("show", () => quickSeen());
  win.on("hide", () => quickLookedAway());
  win.on("closed", () => {
    quickWindowThread = "";
    quickSigns();
  });
  // A new page says again which chat it shows.
  win.webContents.on("did-navigate", () => {
    quickWindowThread = "";
  });
}

//: A main window shown while an answer is written out of sight, or waits
//: unseen (built again from the tray, or brought back), shows it too.
function watchMainForQuickSigns(win) {
  if (!win || typeof win.on !== "function") return;
  win.on("show", () => {
    if (quickProgressOn) quickProgress(win);
    if (quickDotOn) listeningOverlay(win);
  });
}

//: The hotkey with the window off screen: the remembered answer, not an
//: empty box. The window kept hidden on that chat is shown as it is (a reply
//: still streaming in it carries on); otherwise it opens on that chat again.
//: False when nothing is remembered (the box opens as before), or when what
//: is remembered cannot be shown (no chat known and no window: let go, its
//: dot with it).
function reopenQuickAnswer() {
  const c = quickRemembered(Date.now());
  if (!c) return false;
  const win = liveQuickAnswer();
  if (win && !win.isVisible() && (!c.thread || quickWindowThread === c.thread)) {
    cancelQuickAnswerDestroy();
    win.show();
    win.focus();
    return true;
  }
  if (!c.thread) {
    forgetQuickChat();
    return false;
  }
  openQuickAnswer(quickResumeUrl(DASHBOARD_URL, c.thread), { resume: true });
  return true;
}

//: `quick-ask:new`: "New question" in the window. The remembered answer is
//: let go, the window steps aside and the box opens empty. Only the answer
//: window's own dashboard frame.
function quickAskNew(event) {
  if (!isTrustedDashboardSender(event) || !isFromQuickAnswer(event)) return false;
  forgetQuickChat();
  hideQuickAnswer();
  toggleSpotlight();
  return true;
}

//: The tray's long-reply notice (`chat.turn_finished`) of a Quick Ask turn is
//: Quick Ask's to say (pure over `quickTurnIds`).
function quickOwnsOutcome(entry) {
  if (!entry || entry.type !== "chat.turn_finished") return false;
  const p = entry.payload && typeof entry.payload === "object" ? entry.payload : {};
  const turn = typeof p.turn_id === "string" ? p.turn_id : "";
  return turn !== "" && quickTurnIds.includes(turn);
}

// --- Quick Ask: add what you copied, your screen, or a file (36-b) --------
// Three presses under the box ("What I copied", "My screen", "Add a file")
// and a file dropped on it each add a CHIP that goes with the question.
// THE BOX NEVER SEES WHAT WAS ADDED: it is a local file page with no
// clipboard bridge. A press asks the MAIN process (`spotlight:attach`,
// answered only to the box itself: isFromSpotlight), which reads the
// clipboard, takes the picture or reads the file HERE, uploads it to Iron
// Jarvis on this PC (`POST /documents/upload`, as the chat's own attach does)
// and keeps only the returned path in `quickStaged`. The box gets back
// labels ("Copied text, 1,240 characters", "Screen picture", a file's name).
// Enter moves the staged files into `pendingQuickAsk` with the words
// (runSpotlightTask); the answer window's chat page takes both once
// (`quick-ask:take`) and sends the files as the turn's attachments, where the
// existing rules apply: they are data, read as an attachment is; a picture
// reaches only a model that can see, and in Local only only one on this
// network. Nothing is read until a press, and a screen picture is taken only
// by "My screen" (captureScreen has one caller).
// Copied text ALWAYS goes as a file ("Copied text.txt"), whatever its
// length, never inside the words: what was copied is data, and the message is
// the user's own words (the plan's 20,000-character line is where a copy
// would otherwise have ridden the message; it never does).
const QUICK_ATTACH_MAX = 4; // the chat's MAX_ATTACHMENTS (dashboard/app/chat/page.tsx)
const QUICK_ATTACH_MAX_BYTES = 20 * 1024 * 1024; // the chat's MAX_FILE_BYTES
// How long the box is out of sight before the picture (a frame or two for
// the compositor to draw what was under it).
const QUICK_CAPTURE_SETTLE_MS = 120;
// The screen picture's size. Windows hands back a picture of EVERY window
// at the size asked for, all held at once in this process, so: the long
// side at most QUICK_SHOT_MAX_SIDE (more than a model reads), and all of them
// together within QUICK_SHOT_BUDGET_BYTES, but never below
// QUICK_SHOT_MIN_SIDE on the long side (still readable).
const QUICK_SHOT_MAX_SIDE = 2560;
const QUICK_SHOT_MIN_SIDE = 1280;
const QUICK_SHOT_BUDGET_BYTES = 192 * 1024 * 1024;
let quickStaged = [];
// Bumped whenever the box starts over (a fresh box, an Enter): a press still
// on its way when that happened is not the new question's.
let quickStageGen = 0;
let quickStageSeq = 0;
let quickAttachInFlight = 0;
// Remembered at the key press (rememberQuickFront): our own window that was
// in front, if any, and where the pointer was. D-36.2.
let quickFront = null;
// While > 0 the box's own press is working (it is hidden for the picture, or
// the file picker has the focus): a blur then must not hide it.
let spotlightHolding = 0;
// The box holds typed words (the page says so: `spotlight:draft`, a yes/no).
let spotlightHasDraft = false;

// Did this IPC message come from the box itself?
function isFromSpotlight(event) {
  const win = spotlightWin && !spotlightWin.isDestroyed() ? spotlightWin : null;
  const own = win && win.webContents;
  const sender = event && event.sender;
  if (!sender || !own) return false;
  return sender === own || (sender.id !== undefined && sender.id === own.id);
}

// What the box is told: an id and a label per chip. Never a path, never what
// was copied.
function quickChips() {
  return quickStaged.map((s) => ({ id: s.id, label: s.label }));
}

function quickCopiedLabel(n) {
  return `Copied text, ${Number(n).toLocaleString("en-US")} character${n === 1 ? "" : "s"}`;
}

// The box starts over: nothing staged, no words, a new generation.
function quickResetStage() {
  quickStaged = [];
  quickStageGen += 1;
  spotlightHasDraft = false;
}

// Does the box stay on screen when it loses the focus?
function spotlightKeepsOnBlur() {
  return spotlightHolding > 0 || spotlightHasDraft || quickStaged.length > 0;
}

// What an attach failure says in the box (the raw text goes to the log).
function quickAttachErrorWords(raw) {
  const m = String(raw || "");
  if (/ECONNREFUSED|ECONNRESET|EPIPE|socket hang up|ENOTFOUND|EADDRNOTAVAIL/i.test(m)) {
    return "Iron Jarvis isn't running yet. Open the main window.";
  }
  if (/did not answer in time|ETIMEDOUT/i.test(m)) return "Iron Jarvis didn't answer in time. Try again.";
  return "That could not be added. Try again.";
}

// Hand the bytes to Iron Jarvis on this PC; its answer is where they are.
async function quickUpload(filename, data) {
  const res = await daemonRequest("POST", "/documents/upload", {
    filename,
    content_b64: data.toString("base64"),
  });
  if (!res || typeof res.path !== "string" || !res.path) throw new Error("the upload gave back no path");
  return {
    name: typeof res.name === "string" && res.name ? res.name : filename,
    path: res.path,
    bytes: Number.isFinite(res.bytes) ? res.bytes : data.length,
  };
}

// A file on this PC, by its full path: only a regular local file, never a
// symlink, network share, or protected Iron Jarvis state file, at most the
// chat's size.
async function quickReadFile(p, stateHomeOverride) {
  if (typeof p !== "string" || !p || p.length > 4096 || p.includes("\0")) {
    return { error: "That can't be added. Drop a file from a folder." };
  }
  const slashNorm = p.replace(/\\/g, "/");
  if (slashNorm.startsWith("//") || slashNorm.startsWith("/??/") || p.startsWith("\\\\")) {
    return { error: "Network share files cannot be added here." };
  }
  if (process.platform === "win32") {
    const afterDrive = /^[A-Za-z]:/.test(p) ? p.slice(2) : p;
    if (afterDrive.includes(":")) {
      return { error: "Protected Iron Jarvis files cannot be added here." };
    }
  }
  if (!path.isAbsolute(p)) {
    return { error: "That can't be added. Drop a file from a folder." };
  }
  let lst;
  try {
    lst = await fs.promises.lstat(p);
  } catch {
    return { error: "That file could not be read." };
  }
  if (lst.isSymbolicLink()) {
    return { error: "Symbolic links cannot be added here." };
  }
  if (!lst.isFile()) return { error: "Only a file can be added, not a folder." };
  // C17-C15: walk every ancestor up to root and reject symlinks/junctions
  // (exempting OS-standard POSIX symlinks /var, /tmp, /etc).
  const stripTrailing = (v) => {
    if (/^[A-Za-z]:[\\/]+$/.test(v)) return v.slice(0, 3);
    if (/^\/+$/.test(v)) return "/";
    return v.replace(/[\\/]+$/, "");
  };
  let anc = stripTrailing(path.dirname(stripTrailing(p)));
  for (let depth = 0; depth < 64; depth += 1) {
    if (!anc || !path.isAbsolute(anc)) break;
    const nextAnc = stripTrailing(path.dirname(anc));
    try {
      const ancStat = await fs.promises.lstat(anc);
      const isPosixOsLink =
        process.platform !== "win32" && (anc === "/var" || anc === "/tmp" || anc === "/etc");
      if (ancStat.isSymbolicLink() && !isPosixOsLink) {
        return { error: "Symbolic links cannot be added here." };
      }
    } catch {
      return { error: "That file could not be read." };
    }
    if (!nextAnc || nextAnc === anc) break;
    anc = nextAnc;
  }
  let real;
  let st;
  try {
    real = await fs.promises.realpath(p);
    st = await fs.promises.stat(real);
  } catch {
    return { error: "That file could not be read." };
  }
  if (!st.isFile()) return { error: "Only a file can be added, not a folder." };
  const home =
    stateHomeOverride !== undefined
      ? stateHomeOverride
      : typeof codeHostHome === "function"
        ? codeHostHome()
        : "";
  let blocked = false;
  if (typeof isProtectedStatePath === "function") {
    blocked = isProtectedStatePath(real, home) || isProtectedStatePath(p, home);
  } else {
    const isWin = process.platform === "win32";
    const cmp = (v) => (isWin ? v.toLowerCase() : v);
    const osMod = typeof os !== "undefined" ? os : require("os");
    const parseLenientIpv4 = (host) => {
      if (!host || /[\s+\-_]/.test(host)) return null;
      const parts = host.split(".");
      if (parts.length < 1 || parts.length > 4 || parts.some((p) => !p)) return null;
      const nums = [];
      for (const part of parts) {
        const low = part.toLowerCase();
        let val;
        if (low.startsWith("0x")) {
          if (low.length <= 2 || !/^[0-9a-f]+$/.test(low.slice(2))) return null;
          val = parseInt(low.slice(2), 16);
        } else if (low.length > 1 && low[0] === "0") {
          if (!/^[0-7]+$/.test(low)) return null;
          val = parseInt(low, 8);
        } else {
          if (!/^[0-9]+$/.test(low)) return null;
          val = parseInt(low, 10);
        }
        if (!Number.isFinite(val)) return null;
        nums.push(val);
      }
      let packed;
      if (nums.length === 1) {
        if (nums[0] < 0 || nums[0] > 0xffffffff) return null;
        packed = nums[0] >>> 0;
      } else if (nums.length === 2) {
        if (nums[0] > 0xff || nums[1] > 0xffffff) return null;
        packed = (((nums[0] << 24) >>> 0) | nums[1]) >>> 0;
      } else if (nums.length === 3) {
        if (nums[0] > 0xff || nums[1] > 0xff || nums[2] > 0xffff) return null;
        packed = (((nums[0] << 24) >>> 0) | (nums[1] << 16) | nums[2]) >>> 0;
      } else {
        if (nums.some((n) => n > 0xff)) return null;
        packed = (((nums[0] << 24) >>> 0) | (nums[1] << 16) | (nums[2] << 8) | nums[3]) >>> 0;
      }
      return packed;
    };
    const isLoopbackOrUnspecIpv6 = (rawV6) => {
      const clean = String(rawV6 || "").split("%", 1)[0].trim().toLowerCase();
      if (!clean) return false;
      const dbl = clean.split("::");
      if (dbl.length > 2) return false;
      const parseSide = (side) => {
        if (!side) return [];
        const toks = side.split(":");
        const out = [];
        for (let i = 0; i < toks.length; i += 1) {
          const tok = toks[i];
          if (tok.includes(".")) {
            if (i !== toks.length - 1) return null;
            const packed = parseLenientIpv4(tok);
            if (packed === null) return null;
            out.push((packed >>> 16) & 0xffff, packed & 0xffff);
          } else {
            if (!/^[0-9a-f]{1,4}$/.test(tok)) return null;
            out.push(parseInt(tok, 16));
          }
        }
        return out;
      };
      const left = parseSide(dbl[0]);
      const right = dbl.length === 2 ? parseSide(dbl[1]) : [];
      if (left === null || right === null) return false;
      let groups;
      if (dbl.length === 2) {
        const missing = 8 - (left.length + right.length);
        if (missing < 1) return false;
        groups = [...left, ...new Array(missing).fill(0), ...right];
      } else {
        if (left.length !== 8) return false;
        groups = left;
      }
      const prefixZero = (n) => groups.slice(0, n).every((g) => g === 0);
      if (prefixZero(7) && (groups[7] === 0 || groups[7] === 1)) return true;
      if (prefixZero(5) && groups[5] === 0xffff) {
        if (((groups[6] >>> 8) & 0xff) === 127) return true;
        if (groups[6] === 0 && groups[7] === 0) return true;
      }
      return false;
    };
    const isThisPcHost = (rawHost) => {
      let h = String(rawHost || "").trim().toLowerCase().replace(/\.+$/, "");
      if (!h) return false;
      if (h.startsWith("[") && h.endsWith("]")) h = h.slice(1, -1);
      if (h === "localhost" || h.endsWith(".localhost")) return true;
      const comp = String(process.env.COMPUTERNAME || "").trim().toLowerCase().replace(/\.+$/, "");
      if (comp && h === comp) return true;
      try {
        const hn = String(osMod.hostname() || "").trim().toLowerCase().replace(/\.+$/, "");
        if (hn && h === hn) return true;
      } catch {
        /* ignore */
      }
      if (h.endsWith(".ipv6-literal.net")) {
        let lit = h.slice(0, -".ipv6-literal.net".length);
        const zoneIdx = lit.indexOf("s");
        if (zoneIdx !== -1) lit = lit.slice(0, zoneIdx);
        const cand = lit.replace(/-/g, ":");
        return (
          isLoopbackOrUnspecIpv6(cand) ||
          /^(?:0+:)*0*[01]$/.test(cand) ||
          /^(?:0+:)*ffff:0*7f[0-9a-f]{2}:0*[0-9a-f]{1,4}$/.test(cand)
        );
      }
      if (h.includes(":")) {
        return isLoopbackOrUnspecIpv6(h);
      }
      const packed = parseLenientIpv4(h);
      return packed !== null && (((packed >>> 24) & 0xff) === 127 || packed === 0);
    };
    const stripWinAdsAndTrailing = (v) => {
      if (typeof v !== "string" || !v) return v;
      let rest = v;
      const lowNorm = rest.replace(/\//g, "\\").toLowerCase();
      if (
        lowNorm.startsWith("\\\\?\\unc\\") ||
        lowNorm.startsWith("\\\\.\\unc\\") ||
        lowNorm.startsWith("\\??\\unc\\")
      ) {
        rest = "\\\\" + rest.slice(8);
      } else if (
        lowNorm.startsWith("\\\\?\\") ||
        lowNorm.startsWith("\\\\.\\") ||
        lowNorm.startsWith("\\??\\")
      ) {
        rest = rest.slice(4);
      }
      const adminShare = /^[\\/]{2}([^\\/]+)[\\/]([A-Za-z])\$(?:[\\/](.*)|$)/.exec(rest);
      if (adminShare && isThisPcHost(adminShare[1])) {
        rest = `${adminShare[2].toUpperCase()}:\\${adminShare[3] || ""}`;
      }
      let prefix = "";
      const driveMatch = /^([A-Za-z]:)([\\/]*)/.exec(rest);
      if (driveMatch) {
        prefix = driveMatch[1] + driveMatch[2];
        rest = rest.slice(prefix.length);
      } else if (rest.startsWith("\\\\") || rest.startsWith("//")) {
        prefix = rest.slice(0, 2);
        rest = rest.slice(2);
      } else if (rest.startsWith("/") || rest.startsWith("\\")) {
        prefix = rest[0];
        rest = rest.slice(1);
      }
      const sep = rest.includes("\\") ? "\\" : "/";
      const parts = rest.split(/[\\/]/).map((seg) => {
        if (!seg || seg === "." || seg === "..") return seg;
        const colonIdx = seg.indexOf(":");
        const noAds = colonIdx !== -1 ? seg.slice(0, colonIdx) : seg;
        return noAds.replace(/[. ]+$/, "");
      });
      return prefix + parts.join(sep);
    };
    const realNative = (v) => {
      const fn = typeof fs.realpathSync.native === "function" ? fs.realpathSync.native : fs.realpathSync;
      try {
        return fn(v);
      } catch {
        let cur = path.resolve(v);
        const tail = [];
        for (let i = 0; i < 64; i++) {
          const parent = path.dirname(cur);
          if (parent === cur) break;
          tail.unshift(path.basename(cur));
          cur = parent;
          try {
            return path.join(fn(cur), ...tail);
          } catch {
            /* keep walking up */
          }
        }
        return path.resolve(v);
      }
    };
    const targets = new Set([cmp(path.resolve(real)), cmp(realNative(real)), cmp(path.resolve(p))]);
    if (isWin) {
      for (const raw of [p, real]) {
        const clean = stripWinAdsAndTrailing(raw);
        for (const v of [
          clean,
          path.resolve(clean),
          realNative(clean),
          stripWinAdsAndTrailing(path.resolve(raw)),
          stripWinAdsAndTrailing(realNative(raw)),
        ]) {
          if (v) targets.add(cmp(v));
        }
      }
    }
    for (const cmpTarget of targets) {
      const base = path.basename(cmpTarget).toLowerCase();
      if (
        base.startsWith("token.txt") ||
        base.startsWith("phone_secure_address.json") ||
        base.startsWith(".secrets.key") ||
        base.startsWith(".vault.key") ||
        base.startsWith("ironjarvis.db") ||
        base.startsWith("iron_jarvis.db") ||
        base.startsWith("filesearch_cache.db")
      ) {
        blocked = true;
        break;
      }
    }
    if (!blocked) {
      for (const cmpTarget of targets) {
        const segs = cmpTarget.split(/[\\/]+/).filter(Boolean);
        if (segs.includes(".iron-proxy")) {
          blocked = true;
          break;
        }
      }
    }
    if (!blocked && home) {
      const homes = new Set([path.resolve(home), realNative(home)]);
      for (const dirName of ["secrets", "browser", "jarvis-browser", "undo", "backups", "terminals-mcp", "hosted", "phone", "shell-logs", "terminals-scrollback", "trash", "bridge", "mcp-packages", "kept-results", "handed-over"]) {
        const dirs = new Set([realNative(path.join(home, dirName))]);
        for (const h of homes) dirs.add(path.join(h, dirName));
        for (const dirPath of dirs) {
          const cmpDir = cmp(dirPath);
          for (const cmpTarget of targets) {
            if (cmpTarget === cmpDir || cmpTarget.startsWith(cmpDir + path.sep)) {
              blocked = true;
              break;
            }
          }
          if (blocked) break;
        }
        if (blocked) break;
      }
      if (!blocked) {
        for (const h of homes) {
          for (const stateFile of ["terminals.json", "task-door.json", "config.toml"]) {
            const fileCandidates = new Set([
              path.join(h, stateFile),
              realNative(path.join(h, stateFile)),
            ]);
            for (const fp of fileCandidates) {
              const cmpFp = cmp(fp);
              for (const cmpTarget of targets) {
                if (
                  cmpTarget === cmpFp ||
                  (stateFile !== "terminals.json" && cmpTarget.startsWith(cmpFp + "."))
                ) {
                  blocked = true;
                  break;
                }
              }
              if (blocked) break;
            }
            if (blocked) break;
          }
          if (blocked) break;
          for (const logName of ["iron-proxy.log", "iron-proxy.log.1"]) {
            const logCandidates = new Set([
              path.join(h, "logs", logName),
              realNative(path.join(h, "logs", logName)),
            ]);
            for (const lp of logCandidates) {
              if (targets.has(cmp(lp))) {
                blocked = true;
                break;
              }
            }
            if (blocked) break;
          }
          if (blocked) break;
        }
      }
    }
  }
  // C17-C15: enforce stateHome/config.toml (incl. backups/tmp/trailing-dot/ADS),
  // stateHome/logs, and userDataDir/logs protection uniformly across both the
  // primary and standalone fallback paths.
  if (!blocked && home) {
    const isWin = process.platform === "win32";
    const cmp = (v) => (isWin ? stripTrailing(path.resolve(v)).toLowerCase() : stripTrailing(path.resolve(v)));
    const realNative = (v) => {
      try {
        return typeof fs.realpathSync.native === "function"
          ? fs.realpathSync.native(v)
          : fs.realpathSync(v);
      } catch {
        return path.resolve(v);
      }
    };
    const normTargets = new Set([cmp(real), cmp(realNative(real)), cmp(p)]);
    if (isWin) {
      for (const raw of [p, real]) {
        const cleaned = raw
          .split(/[\\/]/)
          .map((seg, idx) => (idx === 0 && /^[A-Za-z]:$/.test(seg) ? seg : seg.split(":")[0].replace(/[. ]+$/, "")))
          .join(path.sep);
        if (cleaned) normTargets.add(cmp(cleaned));
      }
    }
    const homes = new Set([path.resolve(home), realNative(home)]);
    const userDataDirs = new Set();
    for (const h of homes) {
      const parentDir = path.dirname(h);
      if (path.basename(parentDir).toLowerCase() === "iron jarvis") {
        userDataDirs.add(path.resolve(parentDir));
        userDataDirs.add(realNative(parentDir));
      }
    }
    try {
      if (typeof app !== "undefined" && app && typeof app.getPath === "function") {
        const ud = app.getPath("userData");
        if (ud) {
          userDataDirs.add(path.resolve(ud));
          userDataDirs.add(realNative(ud));
        }
      }
    } catch {
      /* ignore */
    }
    for (const h of homes) {
      const cmpH = cmp(h);
      const cmpCfg = cmp(path.join(h, "config.toml"));
      const cmpTaskDoor = cmp(path.join(h, "task-door.json"));
      const cmpLogs = cmp(path.join(h, "logs"));
      const extraDirs = ["bridge", "mcp-packages", "kept-results", "handed-over"].map((d) =>
        cmp(path.join(h, d))
      );
      for (const t of normTargets) {
        if (
          t === cmpH ||
          t === cmpCfg ||
          t.startsWith(cmpCfg + ".") ||
          t === cmpTaskDoor ||
          t.startsWith(cmpTaskDoor + ".") ||
          t === cmpLogs ||
          t.startsWith(cmpLogs + path.sep) ||
          extraDirs.some((ed) => t === ed || t.startsWith(ed + path.sep))
        ) {
          blocked = true;
          break;
        }
      }
      if (blocked) break;
    }
    if (!blocked) {
      const udEntries = [
        "Local Storage",
        "Session Storage",
        "Network",
        "IndexedDB",
        "Cookies",
        "Preferences",
        "Local State",
        "logs",
      ];
      const udPrefixes = ["Cookies", "Preferences", "Local State"];
      for (const ud of userDataDirs) {
        const cmpU = cmp(ud);
        const entryCmps = udEntries.map((e) => cmp(path.join(ud, e)));
        const prefixCmps = udPrefixes.map((e) => cmp(path.join(ud, e)));
        for (const t of normTargets) {
          if (
            t === cmpU ||
            entryCmps.some((ec) => t === ec || t.startsWith(ec + path.sep)) ||
            prefixCmps.some((pc) => t.startsWith(pc + "-") || t.startsWith(pc + "."))
          ) {
            blocked = true;
            break;
          }
        }
        if (blocked) break;
      }
    }
  }
  if (blocked) {
    return { error: "Protected Iron Jarvis files cannot be added here." };
  }
  const name = path.basename(real);
  if (st.size > QUICK_ATTACH_MAX_BYTES) return { error: `${name} is too large (max 20 MB).` };
  try {
    return { filename: name, data: await fs.promises.readFile(real), label: name };
  } catch {
    return { error: "That file could not be read." };
  }
}

// Read what one press adds, HERE in main: `{filename, data, label}`, or
// `{error}` in words, or `{cancelled: true}` (the picker was closed).
async function quickReadForAttach(kind, raw) {
  if (kind === "copied") {
    const text = clipboard.readText() || "";
    if (text.trim()) {
      const data = Buffer.from(text, "utf8");
      if (data.length > QUICK_ATTACH_MAX_BYTES) return { error: "What you copied is too large to add (max 20 MB)." };
      return { filename: "Copied text.txt", data, label: quickCopiedLabel(text.length) };
    }
    // A snip (Win+Shift+S) is a picture on the clipboard.
    const img = clipboard.readImage();
    if (img && !img.isEmpty()) {
      const png = img.toPNG();
      if (!png || !png.length) return { error: "The copied picture could not be read." };
      if (png.length > QUICK_ATTACH_MAX_BYTES) return { error: "The copied picture is too large to add (max 20 MB)." };
      return { filename: "Copied picture.png", data: png, label: "Copied picture" };
    }
    if (text) return { error: "What you copied is only blank space. Copy some words, then press What I copied." };
    // Something else is copied (a file copied in File Explorer puts only file
    // formats there): say what it is not, never that nothing is copied.
    let formats = [];
    try {
      formats = clipboard.availableFormats() || [];
    } catch {
      formats = [];
    }
    if (formats.length) {
      return { error: "What you copied isn't text or a picture. To add a file, press Add a file or drop it here." };
    }
    return { error: "Nothing is copied right now. Copy something, then press What I copied." };
  }
  if (kind === "screen") {
    const png = await captureScreen();
    if (!png) return { error: "The screen picture could not be taken." };
    if (png.length > QUICK_ATTACH_MAX_BYTES) return { error: "The screen picture is too large to add (max 20 MB)." };
    return { filename: "Screen picture.png", data: png, label: "Screen picture" };
  }
  if (kind === "file") {
    // Windows' own picker, over the box; the path comes from main's dialog.
    const box = spotlightWin && !spotlightWin.isDestroyed() ? spotlightWin : null;
    let res;
    spotlightHolding += 1;
    try {
      const opts = { title: "Add a file", properties: ["openFile"] };
      res = box ? await dialog.showOpenDialog(box, opts) : await dialog.showOpenDialog(opts);
    } catch {
      res = null;
    } finally {
      spotlightHolding -= 1;
      if (box && !box.isDestroyed()) box.focus();
    }
    const first = res && !res.canceled && Array.isArray(res.filePaths) ? res.filePaths[0] : "";
    if (!first) return { cancelled: true };
    return quickReadFile(first);
  }
  if (kind === "drop") return quickReadFile(raw && raw.path);
  return { error: "That can't be added." };
}

// `spotlight:attach {kind}`: one press of the box. Answers `{ok, chips,
// error?}`; the chips are labels only. "My screen" is one picture per
// question: a second press replaces the first.
async function quickAttach(event, raw) {
  if (!isFromSpotlight(event)) return { ok: false, error: "", chips: [] };
  const kind = raw && typeof raw === "object" ? raw.kind : "";
  const full = () => kind !== "screen" || !quickStaged.some((s) => s.kind === "screen");
  if (quickStaged.length >= QUICK_ATTACH_MAX && full()) {
    return { ok: false, error: `Up to ${QUICK_ATTACH_MAX} things per question.`, chips: quickChips() };
  }
  const gen = quickStageGen;
  quickAttachInFlight += 1;
  try {
    const item = await quickReadForAttach(kind, raw);
    if (item.cancelled) return { ok: true, chips: quickChips() };
    if (item.error) return { ok: false, error: item.error, chips: quickChips() };
    const up = await quickUpload(item.filename, item.data);
    // The box started over meanwhile: this press is not the new question's.
    if (gen !== quickStageGen) return { ok: false, error: "", chips: quickChips() };
    if (kind === "screen") quickStaged = quickStaged.filter((s) => s.kind !== "screen");
    if (quickStaged.length >= QUICK_ATTACH_MAX) {
      return { ok: false, error: `Up to ${QUICK_ATTACH_MAX} things per question.`, chips: quickChips() };
    }
    quickStageSeq += 1;
    quickStaged.push({ id: `a${quickStageSeq}`, kind, label: item.label, name: up.name, path: up.path, bytes: up.bytes });
    return { ok: true, chips: quickChips() };
  } catch (err) {
    const why = (err && err.message) || String(err);
    desktopLog("warn", `[spotlight] could not add (${String(kind).slice(0, 12)}): ${why}`);
    return { ok: false, error: quickAttachErrorWords(why), chips: quickChips() };
  } finally {
    quickAttachInFlight -= 1;
  }
}

// `spotlight:detach {id}`: a chip's remove press. The box's own only.
function quickDetach(event, raw) {
  if (!isFromSpotlight(event)) return { ok: false, chips: [] };
  const id = raw && typeof raw === "object" && typeof raw.id === "string" ? raw.id : "";
  quickStaged = quickStaged.filter((s) => s.id !== id);
  return { ok: true, chips: quickChips() };
}

// At the key press, before the box shows (D-36.2: "My screen" is the window
// that was in front). Electron can name the focused window only when it is
// one of OURS (the main window, a pop-out); for another program the window
// list's own front-to-back order says it (pickFrontWindowSource). The pointer
// is where the screen fallback looks. Reads no content.
function rememberQuickFront() {
  let sourceId = "";
  let cursor = null;
  try {
    const f = BrowserWindow.getFocusedWindow();
    if (f && !f.isDestroyed() && f !== spotlightWin && f !== quickAnswerWin) sourceId = String(f.getMediaSourceId() || "");
  } catch {
    sourceId = "";
  }
  try {
    cursor = screen.getCursorScreenPoint();
  } catch {
    cursor = null;
  }
  return { sourceId, cursor };
}

function quickWait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// The display the pointer was on at the key press (else the primary one).
function quickCaptureDisplay(front) {
  try {
    if (front && front.cursor) return screen.getDisplayNearestPoint(front.cursor);
  } catch {
    /* falls through */
  }
  try {
    return screen.getPrimaryDisplay();
  } catch {
    return null;
  }
}

// The picture's size (pure): the display's, in its real pixels, with the
// long side at most QUICK_SHOT_MAX_SIDE, and smaller still when `count`
// pictures of that size (one per window listed) would pass
// QUICK_SHOT_BUDGET_BYTES, down to QUICK_SHOT_MIN_SIDE on the long side.
function quickThumbSize(display, count) {
  const size = display && display.size ? display.size : { width: 1920, height: 1080 };
  const scale = display && Number.isFinite(display.scaleFactor) && display.scaleFactor > 0 ? display.scaleFactor : 1;
  const w = size.width * scale;
  const h = size.height * scale;
  const long = Math.max(w, h, 1);
  let k = long > QUICK_SHOT_MAX_SIDE ? QUICK_SHOT_MAX_SIDE / long : 1;
  const n = Number.isFinite(count) && count > 1 ? Math.floor(count) : 1;
  const bytes = w * k * h * k * 4 * n;
  if (bytes > QUICK_SHOT_BUDGET_BYTES) {
    const fit = k * Math.sqrt(QUICK_SHOT_BUDGET_BYTES / bytes);
    k = Math.max(fit, Math.min(k, QUICK_SHOT_MIN_SIDE / long));
  }
  return { width: Math.round(w * k), height: Math.round(h * k) };
}

// The window part of a capture id ("window:<handle>:0" → "<handle>").
function sourceWindowOf(id) {
  return String(id || "").split(":")[1] || "";
}

// Every window of ours, which is never the picture when the key was pressed
// over another program: the box, the answer window, and also "Chat beside"
// (always on top) and pop-outs, which a front-to-back list puts ahead of the
// program the user was in.
function quickOwnSourceIds() {
  const own = new Set();
  let all = [];
  try {
    all = BrowserWindow.getAllWindows() || [];
  } catch {
    all = [];
  }
  for (const w of [spotlightWin, quickAnswerWin, ...all]) {
    try {
      if (w && !w.isDestroyed()) own.add(sourceWindowOf(w.getMediaSourceId()));
    } catch {
      /* gone */
    }
  }
  return own;
}

// Which window is the picture (pure): the remembered one of ours if listed,
// else the frontmost window that is not one of ours.
function pickFrontWindowSource(sources, remembered, own) {
  const list = Array.isArray(sources) ? sources.filter((s) => s && typeof s.id === "string") : [];
  const want = sourceWindowOf(remembered);
  if (want) {
    const hit = list.find((s) => sourceWindowOf(s.id) === want);
    if (hit) return hit;
  }
  return list.find((s) => !own.has(sourceWindowOf(s.id))) || null;
}

// A picture that is all black (pure, over a BGRA bitmap): what a window
// drawn with hardware overlays gives back.
function bitmapLooksBlank(buf) {
  if (!buf || !buf.length) return true;
  for (let i = 0; i + 2 < buf.length; i += 4) {
    if (buf[i] > 8 || buf[i + 1] > 8 || buf[i + 2] > 8) return false;
  }
  return true;
}

function imageLooksBlank(img) {
  try {
    if (!img || img.isEmpty()) return true;
    return bitmapLooksBlank(img.resize({ width: 32 }).toBitmap());
  } catch {
    return true;
  }
}

// "My screen": a PNG of the window that was in front when the key was
// pressed, at its display's size, with the box out of the picture (hidden
// for the shot, then shown again). A window that comes back empty or black
// falls back to the whole screen under the pointer. Called ONLY from the
// press (quickReadForAttach), never on its own.
async function captureScreen() {
  const box = spotlightWin && !spotlightWin.isDestroyed() ? spotlightWin : null;
  const front = quickFront || {};
  spotlightHolding += 1;
  try {
    if (box && box.isVisible()) box.hide();
    await quickWait(QUICK_CAPTURE_SETTLE_MS);
    const display = quickCaptureDisplay(front);
    const thumbnailSize = quickThumbSize(display);
    let png = null;
    try {
      // The list alone first (a 0x0 size takes no pictures), so the pictures
      // of every window together stay within QUICK_SHOT_BUDGET_BYTES.
      const listed = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 0, height: 0 }, fetchWindowIcons: false });
      const windowSize = quickThumbSize(display, Array.isArray(listed) ? listed.length : 1);
      const wins = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: windowSize, fetchWindowIcons: false });
      const pick = pickFrontWindowSource(wins, front.sourceId || "", quickOwnSourceIds());
      if (pick && !imageLooksBlank(pick.thumbnail)) png = pick.thumbnail.toPNG();
    } catch {
      png = null;
    }
    if (!png || !png.length) {
      const screens = await desktopCapturer.getSources({ types: ["screen"], thumbnailSize });
      const list = Array.isArray(screens) ? screens : [];
      const mine = display ? list.find((s) => String(s.display_id) === String(display.id)) : null;
      const s = mine || list[0];
      if (s && s.thumbnail && !s.thumbnail.isEmpty()) png = s.thumbnail.toPNG();
    }
    return png && png.length ? png : null;
  } finally {
    spotlightHolding -= 1;
    if (box && !box.isDestroyed()) {
      box.show();
      box.focus();
    }
  }
}

// v1.450.0 (Wave D, item 39): what Spotlight says when its task did not
// start — "connect ECONNREFUSED 127.0.0.1:8787" told the user nothing. A
// connection that never opened means Iron Jarvis is not running (or still
// starting); a sentence Iron Jarvis answered with (a refusal written for the
// user) is kept; anything else is one plain line. The raw text is logged.
function spotlightErrorWords(raw) {
  const m = String(raw || "");
  if (/ECONNREFUSED|ECONNRESET|EPIPE|socket hang up|ENOTFOUND|EADDRNOTAVAIL/i.test(m)) {
    return "Iron Jarvis isn't running yet. Open the main window.";
  }
  if (/did not answer in time|ETIMEDOUT/i.test(m)) {
    return "Iron Jarvis didn't answer in time. Open the main window and try again.";
  }
  if (!m || /^HTTP \d{3}$/.test(m) || /could not start the task/i.test(m)) {
    return "The task didn't start. Open the main window and try again.";
  }
  // AN review: only a SENTENCE Iron Jarvis wrote for the user is kept. A 500's
  // "internal error [err_…]: KeyError: …", a 422's detail list (which reaches
  // here as "[object Object]"), a stack or a JSON body is developer text: the
  // plain line, with the raw text already in the desktop log.
  if (isUserSentence(m)) return m;
  return "The task didn't start. Open the main window and try again.";

  function isUserSentence(m) {
    if (m.length > 300 || /[\r\n]/.test(m)) return false;
    if (!/^[A-Z]/.test(m) || !/[.!?]$/.test(m)) return false;
    if (/internal error|\[object |Traceback|\berr_[0-9a-f]+|[{}[\]]|Error:|Exception\b|\bat \S+:\d+/.test(m)) return false;
    return true;
  }
}

function installSpotlightIpc() {
  ipcMain.handle("spotlight:submit", async (event, task) => {
    if (!isFromSpotlight(event)) return { ok: false, error: "" };
    const t = String(task || "").trim();
    if (!t) return { ok: false, error: "Type a task first." };
    try {
      return await runSpotlightTask(t);
    } catch (err) {
      const raw = (err && err.message) || String(err);
      desktopLog("warn", `[spotlight] the quick task did not start: ${raw}`);
      return { ok: false, error: spotlightErrorWords(raw) };
    }
  });
  ipcMain.on("spotlight:close", (event) => {
    if (!isFromSpotlight(event)) return;
    if (spotlightWin && !spotlightWin.isDestroyed()) spotlightWin.hide();
  });
  // 36-b: the box's presses ("What I copied", "My screen", "Add a file", a
  // dropped file) and a chip's remove. Answered only to the box itself; main
  // reads, uploads and keeps the path, the box gets labels (quickAttach).
  ipcMain.handle("spotlight:attach", (event, raw) => quickAttach(event, raw));
  ipcMain.handle("spotlight:detach", (event, raw) => quickDetach(event, raw));
  // Whether the box holds typed words (a yes/no, never the words): a box
  // that holds something stays on screen when it loses the focus.
  ipcMain.on("spotlight:draft", (event, has) => {
    if (isFromSpotlight(event)) spotlightHasDraft = has === true;
  });
  // v1.506.0 (north-star 6.5): the chat page takes the quick window's words,
  // once (`takeQuickAsk`). Only the dashboard may ask: the words are the
  // user's send, and no other frame gets to read or spend them. 36-a: only
  // the answer window's page (quickAskTake).
  ipcMain.handle("quick-ask:take", (event) => quickAskTake(event));
  // 36-a: "Continue in the main window" and a door pressed in the answer
  // window; Esc there. Sender-checked: the answer window's own dashboard frame.
  ipcMain.handle("quick-ask:to-main", (event, raw) => quickAskToMain(event, raw));
  ipcMain.handle("quick-ask:hide", (event) => quickAskHide(event));
  // 37-b: the answer window's page says whether it listens and whether its
  // microphone is open; the sign outside the window follows. Sender-checked.
  ipcMain.handle("quick-ask:listening", (event, raw) => quickAskListening(event, raw));
  // 36-c: the answer window's page names the turn it is writing and its
  // chat; "New question" starts over in the box. Both sender-checked.
  ipcMain.handle("quick-ask:turn", (event, raw) => quickAskTurn(event, raw));
  ipcMain.handle("quick-ask:new", (event) => quickAskNew(event));
  // 37-b: the talk key's state, read again now (Settings and the offer, just
  // after the setting was saved). Any dashboard frame of ours may ask.
  ipcMain.handle("talk-key:refresh", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    const state = syncTalkKey({ retry: true });
    syncVoiceSwitches(); // 37-c: Hold to talk follows the key at once
    return state;
  });
  // 37-c: whether the talk key is held DOWN now (Hold to talk): the answer
  // window's page then sends on its release, never on a pause. Sender-checked.
  ipcMain.handle("quick-ask:held", (event) => quickAskHeld(event));
  // 37-c: Hold to talk and "Hey Jarvis" read again now (Settings, just after a
  // change), and what this shell holds. Any dashboard frame of ours may ask.
  ipcMain.handle("voice-switches:refresh", (event) => voiceSwitchesRefresh(event));
  // 37-c: the hidden listening window's page (wake.html), and ONLY it: its
  // microphone's frames (passed on to Iron Jarvis's socket, which THIS
  // process holds), whether the microphone is open, and the battery.
  ipcMain.on("wake:frame", (event, buf) => wakeFrame(event, buf));
  ipcMain.handle("wake:state", (event, raw) => wakeReport(event, raw));
  ipcMain.handle("wake:battery", (event, raw) => wakeBattery(event, raw));
  // C8-C3: synchronous bearer token handoff to dashboard main-frame preloads
  // (replaces renderer process argv so the token never appears in /proc/cmdline
  // or Win32_Process.CommandLine). Synchronous, so it must always set returnValue.
  ipcMain.on("ij:get-token", (event) => {
    event.returnValue = getTokenForSender(event, authToken);
  });
  // 36-a review: the main window's preload takes a door's hand-over before
  // its page runs. Synchronous, so it must always answer.
  ipcMain.on("quick-ask:carry", (event) => {
    let answer = null;
    try {
      answer = quickAskCarry(event, Date.now());
    } catch {
      answer = null;
    }
    event.returnValue = answer;
  });
  // Native clipboard for the terminal (paste/copy) — never permission-gated.
  // Native toast for the "This PC" notification destination (v1.118.0).
  // Clicking it restores the window — the alert is an invitation back in.
  // v1.433.0 review (D5): sender-checked like the clipboard. A toast titled
  // "Iron Jarvis" is a voice the user trusts; a frame that is not the
  // dashboard must not be able to make it say "sign in again at …".
  ipcMain.handle("notify:show", (event, opts) => {
    if (!isTrustedDashboardSender(event)) return false;
    try {
      const note = new Notification({
        title: String(opts?.title || "Iron Jarvis"),
        body: String(opts?.body || ""),
      });
      note.on("click", () => {
        try {
          // showMainWindow(), not a guarded show(): hideToTray() DESTROYS the
          // window (mainWin = null), which is the most common state a toast is
          // clicked in — a bare show/focus made the "invitation back in" a
          // no-op there. Matches the Spotlight notification's handler.
          showMainWindow();
        } catch {}
      });
      note.show();
      return true;
    } catch {
      return false;
    }
  });
  // Sender-checked: this hands back whatever the user last copied — passwords,
  // client data — so it answers the dashboard only (v1.175.0). Refusal returns
  // the same empty string as an unavailable clipboard, which callers handle.
  ipcMain.handle("clipboard:read", (event) => {
    if (!isTrustedDashboardSender(event)) return "";
    try {
      return clipboard.readText();
    } catch {
      return "";
    }
  });
  // Image clipboard (v1.194.0): Win+Shift+S puts a BITMAP on the clipboard, and
  // in the packaged app `navigator.clipboard.read()` is permission-gated — the
  // same reason the text read above goes through IPC. Without this, pasting a
  // snip into the Build page works in a browser tab and silently does nothing in
  // the app the user actually runs. Sender-checked exactly like clipboard:read
  // (a screenshot is at least as sensitive as copied text); refusal returns the
  // same `null` as an empty clipboard, which callers already handle.
  // Shape: null = the clipboard holds no image; `{error:"unreadable"}` = there
  // WAS one and it would not encode (never reported as "nothing copied" — a
  // silent downgrade reads as user error); otherwise PNG base64 + its size.
  ipcMain.handle("clipboard:readImage", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    let size = { width: 0, height: 0 };
    try {
      const img = clipboard.readImage();
      if (!img || img.isEmpty()) return null;
      size = img.getSize() || size;
      const png = img.toPNG();
      if (png && png.length)
        return {
          base64: png.toString("base64"),
          bytes: png.length,
          width: size.width | 0,
          height: size.height | 0,
        };
    } catch {
      /* falls through to the honest unreadable report */
    }
    return {
      error: "unreadable",
      bytes: 0,
      width: size.width | 0,
      height: size.height | 0,
    };
  });
  // v1.433.0 (D5): sender-checked like clipboard:read. Writing the clipboard is
  // how a hostile frame would plant a command or an account number for the
  // user's next paste. Refused = false, never a write.
  // v1.456.0: the Text size setting, applied as the window's zoom. Refused
  // (null) for an untrusted sender; false for a size not on the list.
  // Next leaps 35-a: the reading border (openDesktopOverlay). Sender-checked:
  // only the dashboard may draw it. Refused = null.
  ipcMain.handle("desktopOverlay:show", (event, payload) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openDesktopOverlay(payload);
  });
  ipcMain.handle("desktopOverlay:hide", (event, id) => {
    if (!isTrustedDashboardSender(event)) return null;
    return closeDesktopOverlay(id);
  });
  // Next leaps 35-b: the acting border, pointer and Stop button
  // (openDesktopActing). Sender-checked: only the dashboard may draw them.
  ipcMain.handle("desktopActing:show", (event, payload) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openDesktopActing(payload);
  });
  ipcMain.handle("desktopActing:hide", (event, id) => {
    if (!isTrustedDashboardSender(event)) return null;
    return closeDesktopActing(id);
  });
  // The Stop button's own page is the only sender heard here.
  ipcMain.on("desktopActing:stop", (event) => {
    const win = actingStop.win;
    if (!win || win.isDestroyed() || event.sender !== win.webContents) return;
    stopDesktopActing("button");
  });
  ipcMain.handle("textSize:set", (event, pct) => {
    if (!isTrustedDashboardSender(event)) return null;
    return setTextSize(pct);
  });
  ipcMain.handle("textSize:get", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return textSizePct;
  });
  ipcMain.handle("clipboard:write", (event, text) => {
    if (!isTrustedDashboardSender(event)) return false;
    try {
      clipboard.writeText(String(text ?? ""));
    } catch {
      /* clipboard unavailable */
    }
    return true;
  });
  // Rich copy (v1.161.0): BOTH flavours in one write, which is what makes a
  // drafted email keep its bold, lists and links when pasted into Outlook or
  // Gmail. Two separate writeText/writeHTML calls would not do — the second
  // clears the first, leaving whichever ran last and losing the other. The
  // plain text is not optional: a composer that cannot take HTML (or a paste
  // into a plain-text field) falls back to it, and without it that paste is
  // empty. Throws are reported, never swallowed, so the renderer can say
  // "Copied as text" instead of claiming a rich copy that did not happen.
  ipcMain.handle("clipboard:writeHtml", (event, html, text) => {
    if (!isTrustedDashboardSender(event)) return false; // v1.433.0 (D5)
    clipboard.write({ text: String(text ?? ""), html: String(html ?? "") });
    return true;
  });
  // Theme-aware window controls (v1.112.0). The native min/max/close strip is
  // painted by WINDOWS from titleBarOverlay colors frozen at window creation —
  // it cannot see CSS, so a light theme (Mark 8) left a black button strip on
  // a white bar. The renderer resolves its theme's actual colors and pushes
  // them here on boot and on every theme flip. Hex-validated because this
  // crosses the IPC trust boundary; height stays pinned to the bar's 40px.
  ipcMain.handle("titlebar:set-overlay", (event, opts) => {
    if (!isTrustedDashboardSender(event)) return false;
    try {
      const color = String(opts?.color ?? "");
      const symbolColor = String(opts?.symbolColor ?? "");
      if (!/^#[0-9a-f]{6}$/i.test(color) || !/^#[0-9a-f]{6}$/i.test(symbolColor))
        return false;
      lastSpotlightScheme = hexIsLight(color) ? "light" : "dark";
      syncSpotlightTheme();
      // v1.317.0: the window that ASKED — a pop-out themes its own buttons
      // (they stayed dark on a light theme, because only mainWin was set).
      let target = null;
      try {
        target = event && event.sender ? BrowserWindow.fromWebContents(event.sender) : null;
      } catch {
        target = null;
      }
      if (!target || target.isDestroyed()) target = mainWin;
      if (
        target &&
        !target.isDestroyed() &&
        typeof target.setTitleBarOverlay === "function"
      ) {
        target.setTitleBarOverlay({ color, symbolColor, height: 40 });
        return true;
      }
    } catch {
      /* overlay unsupported on this platform — the bar itself still themes */
    }
    return false;
  });
  // Update control for the dashboard Updates page (the packaged-app updater —
  // distinct from the git self-update the page previously only knew about).
  ipcMain.handle("update:getState", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return {
      ..._updateState,
      current: _updateState.current || safeAppVersion(),
      // v1.405.0: the channel the NEXT check reads (config.toml, read now).
      channel: readUpdateChannel(updateChannelHome()),
    };
  });
  // v1.405.0: which version each channel offers right now, for the Updates
  // page's Stable / Fresh choice. Sender-checked like every privileged
  // handler (it makes network requests on the user's PC). Never throws: a
  // branch that cannot be read is null.
  ipcMain.handle("update:channels", async (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    const versions = await readChannelVersions(fetch, UPDATE_CHANNELS_TIMEOUT_MS).catch(() => ({
      fresh: null,
      stable: null,
    }));
    return {
      channel: readUpdateChannel(updateChannelHome()),
      current: _updateState.current || safeAppVersion(),
      ...versions,
    };
  });
  // Shell facts the dashboard must not guess (v1.229.0, audit D2): which
  // global hotkeys ARE registered right now, as the label a user presses
  // ("Ctrl+Alt+J") or null when every rung of the ladder was taken. Sender-
  // checked like the other privileged handlers.
  ipcMain.handle("shell:getState", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return shellState();
  });
  // Open the logs folder (v1.229.0, audit D8/OBS5). Sender-checked: it
  // launches the OS file manager on the user's machine.
  ipcMain.handle("shell:openLogs", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openLogsFolder();
  });
  // P0-4 / P1-9: open <stateHome>/custom-tools (no arbitrary path).
  ipcMain.handle("shell:openCustomTools", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openCustomToolsFolder();
  });
  // Strictly constrained local folder opener (directories only; never files/UNC).
  ipcMain.handle("shell:openFolder", (event, rawPath) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openVerifiedFolder(rawPath);
  });
  // Live Quick Ask shortcut label (e.g. "Ctrl+Shift+Space" or active ladder rung).
  ipcMain.handle("shell:quickAskShortcut", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return quickAskShortcutLabel();
  });
  // Restart the DAEMON from the window's offline banner (v1.312.0). Sender-
  // checked like every privileged handler (it spawns a process); resolves null
  // when refused. Daemon only — never the tray's whole restart, which would
  // reload the page the user pressed it on.
  ipcMain.handle("shell:restartDaemon", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return restartDaemonFromShell();
  });
  // Settings › Maintenance's "Restart Iron Jarvis" (v1.433.0, A8): a TIDY
  // restart — marked as asked for, then `/shutdown {"restart": true}`, so the
  // exit is never counted as a crash and the coding tools keep running.
  // `{stopping: true}` = the daemon is already stopping itself (a restore).
  // Sender-checked like every privileged handler; null when refused.
  ipcMain.handle("shell:restartDaemonTidy", (event, raw) => {
    if (!isTrustedDashboardSender(event)) return null;
    const stopping = !!(raw && typeof raw === "object" && raw.stopping === true);
    return restartDaemonTidy({ stopping });
  });
  // v1.412.0: the folder picker (Windows' own). Sender-checked like every
  // privileged handler: a page that is not the dashboard gets nothing and opens
  // no dialog. Parented to the SENDER's window.
  ipcMain.handle("dialog:pickFolder", (event, raw) => {
    if (!isTrustedDashboardSender(event)) return null;
    let owner = null;
    try {
      owner = BrowserWindow.fromWebContents(event.sender);
    } catch {
      owner = null;
    }
    return pickFolder(owner, raw);
  });
  // POP-OUT WINDOWS (v1.283.0). Sender-checked like every privileged handler:
  // a page that is not the dashboard must not open windows on the user's desk.
  ipcMain.handle("popout:open", (event, rawPath) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openPopout(rawPath);
  });
  // v1.468.0: the chat window beside Excel; idea 32-c: beside Word or
  // PowerPoint too (``app``: "excel", "word", "powerpoint", or "" for beside
  // several, none switched on by itself). Sender-checked like every
  // window-opening call; refused = null; a program not on the list opens
  // nothing.
  ipcMain.handle("office:openBeside", (event, app) => {
    if (!isTrustedDashboardSender(event)) return null;
    return openBeside(app, BrowserWindow.fromWebContents(event.sender));
  });
  ipcMain.handle("excel:isBeside", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    const win = BrowserWindow.fromWebContents(event.sender);
    return !!(win && besideWins.has(win));
  });
  ipcMain.handle("popout:list", (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    return popoutPaths();
  });
  ipcMain.handle("popout:focus", (event, rawPath) => {
    if (!isTrustedDashboardSender(event)) return null;
    return focusPopout(rawPath);
  });
  ipcMain.handle("popout:close", (event, rawPath) => {
    if (!isTrustedDashboardSender(event)) return null;
    return closePopout(rawPath);
  });
  // v1.433.0 (D5): sender-checked like update:apply — it makes network
  // requests and starts a download on the user's PC. Refused = null.
  ipcMain.handle("update:check", async (event) => {
    if (!isTrustedDashboardSender(event)) return null;
    if (typeof isUpdaterBlocked === "function" && isUpdaterBlocked()) return _updateState;
    const au = initUpdater();
    if (!au) {
      _emitUpdateState({ status: "unsupported" });
      return _updateState;
    }
    _emitUpdateState({ status: "checking", error: null });
    try {
      await runUpdateCheck(au);
    } catch (err) {
      // The updater's "error" event has normally already said this (v1.260.0:
      // onUpdaterError); this is the net for a rejection that emitted nothing.
      if (_updateState.status !== "error") {
        _emitUpdateState({
          status: "error",
          error: (_updateSource === "stable" ? friendlyStableError : friendlyUpdateError)(
            (err && err.message) || "check failed"
          ),
        });
      }
    }
    return _updateState;
  });
  // Sender-checked (v1.175.0): this quits the app and runs an installer. The
  // tray item and the update notification call requestUpdateInstall() directly —
  // they are main-process code and never come through here.
  ipcMain.handle("update:apply", (event) => {
    if (!isTrustedDashboardSender(event)) return false;
    if (typeof isUpdaterBlocked === "function" && isUpdaterBlocked()) return false;
    if (pendingUpdateInfo) requestUpdateInstall();
    return true;
  });
}

// --- System tray ---------------------------------------------------------

// Built fresh each time so the "Keep running in background" checkbox reflects
// the current preference (toggled from either menu or set by the close prompt).
function buildTrayContextMenu() {
  const template = [];
  // A downloaded update surfaces as a PROMINENT, one-click tray item at the very
  // top (plus the OS notification) so it's never buried in an easy-to-miss modal.
  if (pendingUpdateInfo) {
    template.push(
      {
        label: `Restart to update (v${pendingUpdateInfo.version})`,
        click: () => requestUpdateInstall(),
      },
      { type: "separator" }
    );
  }
  // v1.391.0 (long jobs, Phase 2): said ONLY while the sleep blocker is held
  // (a line, not a switch — the setting lives in Settings › System).
  if (keepAwakeHeld()) {
    template.push({ label: KEEP_AWAKE_TRAY_WORDS, enabled: false }, { type: "separator" });
  }
  template.push(
    {
      label: hotkeyState.window
        ? `Open Iron Jarvis (${accelLabel(hotkeyState.window)})`
        : "Open Iron Jarvis — hotkey unavailable (taken by another app)",
      click: () => showMainWindow(),
    },
    {
      // 36-a: one name, Quick Ask ("quick task" stays a search word).
      label: hotkeyState.spotlight
        ? `Quick Ask…  (${accelLabel(hotkeyState.spotlight)})`
        : "Quick Ask… — hotkey unavailable (taken by another app)",
      click: () => toggleSpotlight(),
    },
    {
      // 37-b: the talk key's own item: a click is a press (it opens Quick
      // Ask listening; a second click sends). The key is named only while
      // it is really held.
      label: hotkeyState.talk
        ? `Talk to Iron Jarvis  (${accelLabel(hotkeyState.talk)})`
        : hotkeyState.talkTaken
          ? "Talk to Iron Jarvis — talk key taken by another app"
          : "Talk to Iron Jarvis",
      click: () => pressTalkKey(),
    },
    // The always-available unfreeze: reloads just the UI (state lives in the
    // daemon). Discoverable here because a frozen window can't show its own
    // menus — the tray keeps working even when the renderer doesn't.
    { label: "Reload UI", click: () => reloadUI() },
    // Shown only once the ladder has given up on a child (audit D1), or the
    // watchdog's breaker has stopped restarting a daemon that hangs (`stalled`,
    // v1.312.0) — the user's way back without a Quit + relaunch.
    ...(Object.values(_services).some((r) => r.capped || r.stalled)
      ? [{ label: "Restart Iron Jarvis", click: () => restartServicesFromTray() }]
      : []),
    // Where the daemon/dashboard/desktop logs live (v1.229.0, audit D8): the
    // path used to appear only inside a crash toast.
    { label: "Open logs folder", click: () => openLogsFolder() },
    { type: "separator" },
    {
      label: "Keep running in background",
      type: "checkbox",
      checked: keepRunningPref === true,
      click: (item) => setKeepRunningPref(item.checked),
    },
    {
      label: "Use hardware acceleration",
      type: "checkbox",
      checked: !hwAccelDisabled,
      click: (item) => setHwAccelPref(!item.checked),
    }
  );
  if (IS_PACKAGED) {
    template.push({
      label: "Start at login",
      type: "checkbox",
      checked: getStartAtLogin(),
      click: (item) => setStartAtLoginFromMenu(item.checked),
    });
  }
  template.push(
    { type: "separator" },
    {
      label: "Quit Iron Jarvis",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    }
  );
  return Menu.buildFromTemplate(template);
}

function refreshTrayMenu() {
  if (!tray) return;
  try {
    tray.setContextMenu(buildTrayContextMenu());
  } catch (err) {
    desktopLog("error", "[tray] could not refresh menu:", err && err.message);
  }
}

// Rebuild both menus so their "Keep running in background" checkboxes stay in
// sync after a toggle (from either menu) or a close-prompt answer.
function refreshMenus() {
  buildMenu();
  refreshTrayMenu();
}

// --- Jobs waiting for you, with no window open (v1.249.0, R-03) ----------
// Since v1.247.0 an attended ask WAITS instead of expiring — and closing the
// window to the tray destroys the renderer, so the page's bell (the only thing
// that raised a Windows toast) is gone exactly when the wait starts. The tray
// said "running" and a job could sit there all day. The main process now
// watches the same listing the bell polls and speaks for it.

//: How often the tray checks for waiting jobs.
const ASK_WATCH_MS = 25000;
//: Reminders after the first notice, measured from when we first saw the ask.
const ASK_REMINDER_MS = [60 * 60 * 1000, 8 * 60 * 60 * 1000];
let askSeen = {}; // id -> { first: ms, sent: number }
let askWaitingCount = 0;

//: Plain words for the common asks; anything else names the tool as it is.
//: v1.316.0 (UX wave 4, carry-desktop-ask-words): these AGREE with the
//: approval card's words (dashboard/lib/toolWords.ts) — the toast and the card
//: must not describe one ask two ways. rename_file renames OR moves a file (a
//: `new_path` in another folder moves it), so "rename a file" was untrue for a
//: move; write_file reads "save", as on the card. BUILT-INS ONLY, by exact
//: name, the same rule as toolWords: `rename_real_file`, `delete_file` and
//: `move_file` are not built-in tools (an agent-made or connected tool runs
//: whatever its author wrote — tools/dynamic.py), so the app cannot vouch for
//: them in its own words; they fall back to "use <its name>" below.
//: v1.350.0: approve_plan is the daemon's own plan approval (a name no custom
//: tool may take — tools/dynamic.RESERVED_TOOL_NAMES); the card says "follow
//: this plan".
//:
//: v1.358.0 (lane 8E): ONE TABLE. These are the approval card's OWN words,
//: entry for entry (dashboard/lib/toolWords.ts WORDS) — this process cannot
//: import the dashboard's TypeScript, so tests/test_desktop_words_v13580.py
//: reads both files and fails on any key or phrase that differs. (The
//: integrator gave the card write_document, excel_edit and generate_media in
//: v1.358.0, so no entry is desktop-only any more.) The toast used
//: to keep its own six-entry table, so `edit_file` read "use edit file"
//: beside the card's "change a file".
const TOOL_WORDS = {
  write_file: "save a file",
  edit_file: "change a file",
  rename_file: "rename or move a file",
  download_manage: "rename, move or copy a file your browser downloaded",
  shell: "run a command",
  repl: "run some code",
  run_code: "run some code",
  web_fetch: "read a web page",
  web_search: "search the web",
  rest_call: "call one of your saved web services",
  brain_save: "save a note to your memory base",
  brain_change: "change a note in your memory base",
  config_change: "change a setting",
  config_change_protected: "change a protected setting",
  schedule_update: "change a schedule",
  schedule_delete: "remove a schedule",
  workflow_update: "change a saved workflow",
  workflow_put_back: "put an earlier version of a workflow back",
  workflow_versions: "list a workflow's earlier versions",
  document_versions: "list a document's earlier versions",
  restore_document_version: "put an earlier version of a document back",
  workflow_delete: "remove a saved workflow",
  workflow_schedule: "put a saved workflow on a schedule",
  channel_toggle: "turn a channel's two-way messages on or off",
  channel_connect: "add a notification channel",
  app_connect: "connect an app",
  app_switch: "turn an app on or off",
  app_disconnect: "disconnect an app",
  app_import: "add an app from another program on this PC",
  channel_remove: "remove a notification destination",
  channel_alerts: "choose which alerts a destination gets",
  webhook_update: "change a webhook",
  webhook_delete: "remove a webhook",
  sentinel_update: "pause or resume a watcher",
  sentinel_delete: "remove a watcher",
  goal_update: "change a goal",
  goal_delete: "drop a goal",
  // Leap 08-a: lib/toolWords twin (the toast says what the card says).
  goal_start: "start a goal an agent keeps at until it is done",
  reflex_create: "add a rule that acts on its own",
  reflex_update: "change a rule that acts on its own",
  reflex_delete: "remove a rule that acts on its own",
  config_undo: "undo your last change",
  // v1.435.0 (Wave 3 group I): mission.ASK_WORDS == lib/toolWords WORDS.
  change_undo: "undo what it changed",
  chat_local_only: "change Local only for this chat",
  model_server_add: "add a model server",
  model_server_default: "set the default model to one of a model server's",
  model_server_remove: "remove a model server",
  account_add: "add an account",
  memory_base_add: "add a memory base",
  // v1.448.0 (Wave A item 4): a tool server, a web service.
  mcp_server_add: "add an extension",
  web_service_add: "save a web service",
  approve_plan: "follow this plan",
  write_document: "create a document",
  excel_edit: "edit a workbook",
  excel_live_edit: "change a workbook that is open in Excel",
  // Idea 32-a: a change to the document open in Word.
  word_live_edit: "change a document that is open in Word",
  // Idea 32-b: a change to the deck open in PowerPoint (lib/toolWords twin).
  slides_live_edit: "change a deck that is open in PowerPoint",
  // v1.564.0 (idea 31-a): the sorting plan's Confirm (lib/toolWords twin).
  stack_apply: "save the documents sorted from a scan",
  // Idea 31-b: a folder's sorting plan, carried out (lib/toolWords twin).
  files_move: "move several files at once",
  generate_media: "make an image, video or sound",
  process_start: "start a program that keeps running",
  process_write: "type into a running program",
  mcp_read_resource: "read something from one of your apps",
  // v1.577.0: looks up more of an extension's tools (lib/toolWords twin).
  app_tools_find: "look up more of an app's tools",
  multi_edit: "change a file",
  apply_patch: "change files with a patch",
  notebook_edit: "change a notebook",
  exit_plan_mode: "start working on this plan",
  page_screenshot: "take a screenshot of a page on your computer or network",
  page_open: "open a page on your computer or network in its browser",
  page_click: "click on a page in its browser",
  page_type: "type into a page in its browser",
  page_read: "read the page in its browser",
  delegate: "hand part of the work to a helper agent",
  spawn_agent: "start a helper agent",
  project_create: "make a project",
  project_update: "change a project",
  project_archive: "archive or bring back a project",
  project_focus: "switch the focused project",
  agent_create: "make an agent",
  agent_update: "change an agent",
  agent_pause: "pause or resume an agent",
  agent_delete: "remove an agent",
  // v1.438.0 (chat-first plan Wave 4 group C): preferences, lessons and
  // personas from chat (lib/toolWords.ts says the same; pinned equal).
  preference_edit: "change one of your kept preferences",
  preference_forget: "forget one of your kept preferences",
  // Next leaps 15-b: That's wrong from chat.
  memory_fix: "fix something memory gave a reply",
  lesson_add: "add a lesson to your preferences",
  persona_create: "make a chat persona",
  persona_update: "change a chat persona",
  persona_delete: "remove or reset a chat persona",
  // v1.506.0: answering a waiting suggestion from chat (pinned equal).
  suggestion_answer: "answer a suggestion on the Improvements page",
  // 17-b: the night review run now (lib/toolWords.ts, pinned equal).
  night_review_run: "run the night review now",
  // Next leaps 41-a: a paired computer's switch, turned off from chat
  // (lib/toolWords.ts, pinned equal).
  peer_allow_off: "turn off something a paired computer may do here",
  // Next leaps 41-c: this chat sent to a paired computer (lib/toolWords.ts,
  // pinned equal).
  send_to_computer: "send this chat to another computer",
  app_tasks_off: "stop an app handing Jarvis tasks",
  // Next leaps 11-a: a paired phone, switched off from chat
  // (lib/toolWords.ts, pinned equal).
  phone_switch_off: "switch off a paired phone",
  // 10-c: a file sent to the phone (lib/toolWords.ts, pinned equal).
  phone_send: "send a file to your phone",
  // Next leaps 43-a: a model downloaded into a model server (lib/toolWords.ts,
  // pinned equal).
  model_download: "download a model into your model server",
  // Next leaps 43-b: a model removed from a model server (lib/toolWords.ts,
  // pinned equal).
  model_remove: "remove a model from your model server",
  // Next leaps 04-b: what a call of each may do (lib/toolWords.ts, pinned
  // equal).
  open_item_close: "close an open item",
  open_item_reopen: "reopen an open item",
  // v1.499.0: your clients from chat (the card's own words, pinned equal).
  client_answer: "say whether a name is one of your clients",
  client_update: "change one of your clients",
  client_preference_add: "keep a preference for one client",
  client_preference_change: "change a preference kept for one client",
  client_preference_forget: "forget a preference kept for one client",
  night_task_add: "queue a coding task for tonight",
  night_task_cancel: "cancel a task queued for tonight",
  night_task_move: "change the order of tonight's tasks",
  build_defaults_set: "set a folder's defaults for new coding sessions",
  build_defaults_clear: "clear a folder's defaults for new coding sessions",
  build_team_set: "set a folder's coding team",
  build_team_clear: "stop using a coding team in a folder",
  // 22-a (R1.9): Iron Jarvis's check after each Build › Code reply (pinned equal).
  build_checks_set: "turn tests after each Build › Code reply on or off in a folder",
  // 29-a (R3.9): a folder's sealed room for night tasks (pinned equal).
  night_room_set: "answer whether a folder's night tasks use the sealed room",
  coding_session_sealed: "turn the sealed room on or off for a coding session",
  // Next leaps 12-a: the phone's card before coding work starts (pinned equal).
  code_start: "ask on your phone before starting coding work in a folder",
  // Next leaps 12-b: what you started from the phone, and carrying it on (pinned equal).
  code_list: "list the coding work you started from your phone today",
  code_carry_on: "ask on your phone before carrying coding work on in the same session",
  // Next leaps 23-c: the council asked in chat; its card is the start card (pinned equal).
  council_start: "start the council on a coding task in a folder",
  // 25-c (R5.17): merge from chat (its card is the merge preview), and its Undo (pinned equal).
  night_land: "merge coding branches that passed into the branch each started from",
  night_land_undo: "undo a merge of coding branches",
  // 26-a (R2.16): "Stop telling me about comments here" from chat (pinned equal).
  pr_comments_quiet: "stop or start telling you about new review comments on a pull request",
  // 26-c (R3.11): a folder's "Queue issues labelled jarvis" switch from chat (pinned equal).
  night_issues_set: "turn a folder's GitHub switches for tonight on or off (issues labelled jarvis, review comments answered overnight), or set an issue aside",
  // 46-b (R3.31): the two presses on a task held for its account, from chat (pinned equal).
  night_task_answer: "start a task that waits for its account anyway, or wait for that account's reset",
};

//: The batch forms ("rename or move 4 files") for the asks that come in
//: batches. Every other phrase says how many times after it.
const TOOL_WORDS_MANY = {
  write_file: "save {n} files",
  edit_file: "change {n} files",
  rename_file: "rename or move {n} files",
  write_document: "create {n} documents",
  excel_edit: "edit {n} workbooks",
  excel_live_edit: "make {n} changes in a workbook that is open in Excel",
  word_live_edit: "make {n} changes in a document that is open in Word",
  slides_live_edit: "make {n} changes in a deck that is open in PowerPoint",
  shell: "run {n} commands",
  approve_plan: "follow {n} plans",
};

//: The 15 built-in browser tools, by EXACT name — lib/toolWords.ts
//: BROWSER_TOOLS, pinned equal. Never a `browser_` prefix: a custom tool may
//: take any other name and runs what its author wrote.
const ASK_BROWSER_TOOLS = new Set([
  "browser_get_status",
  "browser_list_tabs",
  "browser_get_active_tab",
  "browser_read_page",
  "browser_get_elements",
  "browser_screenshot",
  "browser_activate_tab",
  "browser_scroll",
  "browser_create_tab",
  "browser_close_tab",
  "browser_click",
  "browser_type",
  "browser_press_key",
  "browser_navigate",
  "browser_fill_form",
]);

// tool-words:start (GENERATED by scripts/gen_tool_words.py from agents/mission.py
//: card_words — do not edit by hand; tests/test_tool_words_everywhere_v1387.py
//: fails when it is stale). Readiness 12A (G24): the card's words for EVERY
//: registered built-in, so no toast says "use pack restart".
const TOOL_WORDS_BUILTIN = {
  account_add: "add an account",
  agent_create: "make an agent",
  agent_delete: "remove an agent",
  agent_pause: "pause or resume an agent",
  agent_update: "change an agent",
  app_connect: "connect an app",
  app_disconnect: "disconnect an app",
  app_health: "check how Iron Jarvis is doing",
  app_import: "add an app from another program on this PC",
  app_search: "search your Iron Jarvis setup",
  app_status: "check your Iron Jarvis setup",
  app_switch: "turn an app on or off",
  app_tasks: "list which other apps may hand Jarvis tasks",
  app_tasks_off: "stop an app handing Jarvis tasks",
  app_tools_find: "look up more of an app's tools",
  apply_changes: "make a batch of file changes",
  apply_patch: "change files with a patch",
  approve_plan: "follow this plan",
  ask_lead: "ask the team lead a question",
  ask_sender: "ask the computer that sent the task a question",
  ask_user: "ask you a question",
  assign_work: "queue a task for a teammate",
  assignment_list: "list queued tasks",
  assignment_manage: "update the task queue",
  backup_now: "back up Iron Jarvis",
  batch_documents: "work through a folder of documents",
  blackboard_post: "post a note for the team",
  blackboard_read: "read the team's notes",
  brain_change: "change a note in your memory base",
  brain_read: "read a note from your memory base",
  brain_save: "save a note to your memory base",
  brain_search: "search your memory base",
  browse: "open a web page",
  browser_activate_tab: "act in a browser tab",
  browser_click: "act in a browser tab",
  browser_close_tab: "act in a browser tab",
  browser_create_tab: "act in a browser tab",
  browser_fill_form: "act in a browser tab",
  browser_get_active_tab: "act in a browser tab",
  browser_get_elements: "act in a browser tab",
  browser_get_status: "act in a browser tab",
  browser_list_tabs: "act in a browser tab",
  browser_navigate: "act in a browser tab",
  browser_press_key: "act in a browser tab",
  browser_read_page: "act in a browser tab",
  browser_replay: "run a recorded task in the Jarvis browser",
  browser_screenshot: "act in a browser tab",
  browser_scroll: "act in a browser tab",
  browser_type: "act in a browser tab",
  build_checks_set: "turn tests after each Build › Code reply on or off in a folder",
  build_defaults_clear: "clear a folder's defaults for new coding sessions",
  build_defaults_set: "set a folder's defaults for new coding sessions",
  build_folder_show: "look up a folder's coding settings",
  build_team_clear: "stop using a coding team in a folder",
  build_team_set: "set a folder's coding team",
  calculate: "work out the figures",
  capability_propose: "suggest a new ability for Iron Jarvis",
  change_results: "check the results of changes you accepted",
  change_undo: "undo what it changed",
  changes_list: "list its recent changes",
  channel_alerts: "choose which alerts a destination gets",
  channel_connect: "add a notification channel",
  channel_remove: "remove a notification destination",
  channel_toggle: "turn a channel's two-way messages on or off",
  chat_fullness: "look up what is filling this chat",
  chat_local_only: "change Local only for this chat",
  chat_record: "save a chat to the work record",
  checks_list: "look up what Iron Jarvis checked",
  client_answer: "say whether a name is one of your clients",
  client_list: "list your clients",
  client_preference_add: "keep a preference for one client",
  client_preference_change: "change a preference kept for one client",
  client_preference_forget: "forget a preference kept for one client",
  client_update: "change one of your clients",
  code_carry_on: "ask on your phone before carrying coding work on in the same session",
  code_handoff_check: "check on a helper coding tool",
  code_handoff_list: "list the coding tools that can help",
  code_handoff_start: "hand work to another coding tool",
  code_handoff_stop: "stop a helper coding tool",
  code_list: "list the coding work you started from your phone today",
  code_load: "open a saved script",
  code_run: "run a saved script",
  code_search: "search its saved scripts",
  code_start: "ask on your phone before starting coding work in a folder",
  coding_board: "look at the board's coding work",
  coding_record: "look up how each model did in this folder",
  coding_reply_check: "look up whether a coding reply's tests passed",
  coding_session_list: "list your coding sessions",
  coding_session_sealed: "turn the sealed room on or off for a coding session",
  coding_session_start: "start a coding session",
  coding_session_steer: "send a note to a coding session",
  coding_tool_protection: "look up what a coding tool reports about its protection",
  compare_documents: "compare documents",
  computer_use_status: "check the computer control settings",
  config_change: "change a setting",
  config_change_protected: "change a protected setting",
  config_list: "look up your settings",
  config_secret: "ask for a key",
  config_set: "change a setting",
  config_undo: "undo your last change",
  consult: "ask a teammate for advice",
  convert_document: "make a file",
  council_start: "start the council on a coding task in a folder",
  create_agent: "create a new agent",
  delegate: "hand part of the work to a helper agent",
  delegate_remote: "hand work to another computer",
  desktop_choose: "choose an item in a program's window",
  desktop_key: "press a key in a program's window",
  desktop_look: "read a program's window",
  desktop_press: "press a control in a program's window",
  desktop_program_off: "stop Jarvis reading a program",
  desktop_programs: "list which programs Jarvis may read",
  desktop_replay: "run a recorded task in a program's window",
  desktop_save_task: "save a recorded task from a program's window",
  desktop_type: "type in a program's window",
  desktop_windows: "list the programs with a window open",
  document_versions: "list a document's earlier versions",
  docx_edit: "change a file",
  download_manage: "rename, move or copy a file your browser downloaded",
  downloads_list: "list your browser's downloads",
  edit_file: "change a file",
  excel_accounts_diff: "compare a workbook's accounts",
  excel_apply_spec: "change a file",
  excel_edit: "edit a workbook",
  excel_formula_check: "check a formula",
  excel_live_edit: "change a workbook that is open in Excel",
  excel_live_look: "look at the workbook open in Excel",
  excel_profile: "read a file",
  excel_query: "query a workbook",
  excel_read: "read a file",
  excel_reconcile: "match two lists of transactions",
  excel_sheet_spec: "capture a sheet's layout",
  excel_trace: "trace how a number is built",
  exit_plan_mode: "start working on this plan",
  extract_pdf: "read a file",
  file_outline: "check a file's outline",
  file_search: "search your drives",
  files_move: "move several files at once",
  find_capability: "look up what Iron Jarvis can do",
  generate_media: "make an image, video or sound",
  git_read: "look something up in git",
  glob: "search files",
  goal_add: "add a goal",
  goal_delete: "drop a goal",
  goal_list: "check your goals",
  goal_start: "start a goal an agent keeps at until it is done",
  goal_update: "change a goal",
  grant_revoke: "take back an always-allow",
  grep: "search files",
  guide_read: "read the Iron Jarvis guide",
  guide_search: "search the Iron Jarvis guide",
  history_search: "search your chats",
  image_convert: "make a file",
  image_info: "read a file",
  image_resize: "make a file",
  integration_list: "list your web services",
  integration_test: "test a web service",
  jarvis_browser_open: "open the Jarvis browser for you to sign in",
  jarvis_browser_site: "set what the Jarvis browser may do on a site",
  jarvis_browser_status: "check the Jarvis browser",
  jarvis_task_check: "check on a task another app handed in",
  jarvis_task_start: "start a task another app handed in",
  jarvis_task_stop: "stop a task another app handed in",
  jarvis_workflow_start: "run a saved workflow another app asked for",
  kept_result_read: "read more of a long result",
  lesson_add: "add a lesson to your preferences",
  list_agents: "list the agents",
  list_files: "look in a folder",
  list_folder: "look in a folder",
  ltm_append: "add to your knowledge base",
  ltm_search: "search your knowledge base",
  mcp_list_resources: "list an app's resources",
  mcp_read_resource: "read something from one of your apps",
  mcp_server_add: "add an extension",
  memory_base_add: "add a memory base",
  memory_fix: "fix something memory gave a reply",
  memory_propose: "suggest something to remember",
  memory_read: "look up a memory",
  memory_search: "search its memory",
  memory_used: "look up what memory gave a reply",
  memory_write: "save to its memory",
  message_agent: "message a teammate",
  mission_list: "list your team objectives",
  mission_start: "start a team objective",
  model_download: "download a model into your model server",
  model_library: "look at which models fit this PC",
  model_load: "load a model",
  model_measure: "start measuring one of your own models",
  model_remove: "remove a model from your model server",
  model_report: "look at what your own models are good at",
  model_server_add: "add a model server",
  model_server_default: "set the default model to one of a model server's",
  model_server_remove: "remove a model server",
  model_try: "start a model try on your last questions",
  model_unload: "unload a model",
  multi_edit: "change a file",
  night_issues_set: "turn a folder's GitHub switches for tonight on or off (issues labelled jarvis, review comments answered overnight), or set an issue aside",
  night_land: "merge coding branches that passed into the branch each started from",
  night_land_preview: "look at what would be merged",
  night_land_undo: "undo a merge of coding branches",
  night_review_run: "run the night review now",
  night_room_set: "answer whether a folder's night tasks use the sealed room",
  night_task_add: "queue a coding task for tonight",
  night_task_answer: "start a task that waits for its account anyway, or wait for that account's reset",
  night_task_cancel: "cancel a task queued for tonight",
  night_task_list: "list tonight's tasks",
  night_task_move: "change the order of tonight's tasks",
  notebook: "update its notebook",
  notebook_edit: "change a notebook",
  notify: "send a notification",
  open_item_close: "close an open item",
  open_item_reopen: "reopen an open item",
  pack_restart: "restart an extension",
  pack_status: "check your extensions",
  page_click: "click on a page in its browser",
  page_open: "open a page on your computer or network in its browser",
  page_read: "read the page in its browser",
  page_screenshot: "take a screenshot of a page on your computer or network",
  page_type: "type into a page in its browser",
  pane_list: "list your terminals",
  pane_read: "read a terminal",
  pane_send: "type into a terminal",
  pane_spawn: "open a terminal",
  pane_wait: "wait for a terminal",
  pdf_arrange: "change a file",
  pdf_form_fields: "read a file",
  pdf_form_fill: "change a file",
  pdf_split: "make a file",
  peer_allow_off: "turn off something a paired computer may do here",
  peer_allows: "list what your paired computers may do",
  persona_create: "make a chat persona",
  persona_delete: "remove or reset a chat persona",
  persona_update: "change a chat persona",
  phone_send: "send a file to your phone",
  phone_status: "look at your paired phones",
  phone_switch_off: "switch off a paired phone",
  pixio_generate: "make an image, video or sound",
  pixio_models: "list the media models",
  pixio_params: "check a media model's options",
  pixio_status: "check on a media generation",
  pixio_upload: "publish a file for a media generation",
  plan_update: "update its plan",
  plugin_inspect: "check something to plug in",
  plugin_list: "list what you plugged in",
  plugin_scope_set: "change which project uses an extension or web service",
  pptx_edit: "change a file",
  pr_comments_list: "read the review comments on a pull request",
  pr_comments_quiet: "stop or start telling you about new review comments on a pull request",
  preference_edit: "change one of your kept preferences",
  preference_forget: "forget one of your kept preferences",
  preference_list: "list your kept preferences",
  process_read: "read a running program's output",
  process_start: "start a program that keeps running",
  process_stop: "stop a running program",
  process_write: "type into a running program",
  project_archive: "archive or bring back a project",
  project_create: "make a project",
  project_focus: "switch the focused project",
  project_update: "change a project",
  provider_rescan: "look again for your models",
  read_document: "read a file",
  read_file: "read a file",
  recall: "search everything Jarvis knows",
  recall_lessons: "check its lessons",
  redact_pii: "make a file",
  redact_scan: "scan a document for private details",
  reflex_create: "add a rule that acts on its own",
  reflex_delete: "remove a rule that acts on its own",
  reflex_update: "change a rule that acts on its own",
  rehearse: "run a rehearsal",
  remember_preference: "note a preference",
  rename_file: "rename or move a file",
  repl: "run some code",
  rest_call: "call one of your saved web services",
  restore_document_version: "put an earlier version of a document back",
  run_code: "run some code",
  run_data_script: "run a data script",
  run_doctor: "run the health checks",
  schedule_create: "make a schedule",
  schedule_delete: "remove a schedule",
  schedule_list: "list your schedules",
  schedule_update: "change a schedule",
  secret_list: "list your saved keys",
  secret_set: "save a key",
  send_to_computer: "send this chat to another computer",
  sentinel_add: "set up a watcher",
  sentinel_delete: "remove a watcher",
  sentinel_update: "pause or resume a watcher",
  shell: "run a command",
  skill_create: "save a new skill",
  skill_load: "load a skill",
  skill_search: "look for a skill",
  skill_update: "change a skill",
  slides_live_edit: "change a deck that is open in PowerPoint",
  slides_live_look: "look at the deck open in PowerPoint",
  spawn_agent: "start a helper agent",
  stack_apply: "save the documents sorted from a scan",
  stack_plan: "make a sorting plan",
  start_list: "list what runs on its own",
  suggestion_answer: "answer a suggestion on the Improvements page",
  suggestion_list: "list the waiting suggestions",
  swarm_merge: "merge a swarm worker's changes",
  swarm_plan: "update the swarm plan",
  swarm_post: "post a message on the swarm board",
  swarm_read: "read the swarm board",
  swarm_retire: "stop a swarm worker",
  swarm_spawn: "start a swarm worker",
  swarm_wait: "wait for the swarm board",
  symbol_info: "look up a symbol in code",
  tell_team: "add a note for the team",
  tool_create: "make a new tool",
  tool_delete: "remove a custom tool",
  tool_list: "list the custom tools",
  tool_script: "run a script over its tools",
  transcribe_recording: "make a transcript and notes from a recording",
  usage_report: "look up what your work cost",
  view_image: "read a file",
  web_action: "act on a web page",
  web_extract: "read part of a web page",
  web_fetch: "read a web page",
  web_look: "look at a web page",
  web_search: "search the web",
  web_service_add: "save a web service",
  webhook_add: "add a webhook",
  webhook_delete: "remove a webhook",
  webhook_update: "change a webhook",
  word_live_edit: "change a document that is open in Word",
  word_live_look: "look at the document open in Word",
  work_history: "look up earlier work",
  work_search: "look up earlier work",
  workflow_create: "save a workflow",
  workflow_delete: "remove a saved workflow",
  workflow_list: "list your workflows",
  workflow_put_back: "put an earlier version of a workflow back",
  workflow_run: "start a workflow",
  workflow_schedule: "put a saved workflow on a schedule",
  workflow_update: "change a saved workflow",
  workflow_versions: "list a workflow's earlier versions",
  worklist_add: "list the items to work through",
  worklist_done: "finish an item on its list",
  worklist_next: "pick the next item to work on",
  worklist_status: "check its list",
  write_document: "create a document",
  write_file: "save a file",
};
// tool-words:end

//: What the card says for a tool id, or null when it says nothing of its own
//: (the card then shows the exact id) — lib/toolWords.ts `toolWords`, the
//: same rules in the same order: the table, the built-in browser tools,
//: (readiness 12A) every other registered built-in from the generated table
//: above, a connected app's tool read off its `mcp__<app>__<tool>` id.
function askToolWords(tool) {
  const id = String(tool || "").trim();
  if (!id) return null;
  if (Object.prototype.hasOwnProperty.call(TOOL_WORDS, id)) return TOOL_WORDS[id];
  if (ASK_BROWSER_TOOLS.has(id)) return "act in a browser tab";
  if (Object.prototype.hasOwnProperty.call(TOOL_WORDS_BUILTIN, id)) return TOOL_WORDS_BUILTIN[id];
  if (id.startsWith("mcp__")) {
    const rest = id.slice("mcp__".length);
    const cut = rest.indexOf("__");
    if (cut > 0) {
      const app = rest.slice(0, cut);
      const name = rest.slice(cut + 2);
      // eslint-disable-next-line no-control-regex
      if (/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(app) && name.trim() && !/[\u0000-\u001f\u007f]/.test(name)) {
        const cutWords = (s, max) => (s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s);
        const words = name
          .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
          .split(/[\s_-]+/)
          .filter(Boolean)
          .map((w) => (/^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w));
        return `use ${cutWords(app, 40)} (${cutWords(words.join(" ") || name, 60)})`;
      }
    }
  }
  return null;
}

function plainAskSummary(ask) {
  const count = Number(ask && ask.count) > 1 ? Math.floor(Number(ask.count)) : 1;
  const tool = String((ask && ask.tool) || "a tool");
  if (count > 1 && Object.prototype.hasOwnProperty.call(TOOL_WORDS_MANY, tool)) {
    return TOOL_WORDS_MANY[tool].replace("{n}", String(count));
  }
  const words = askToolWords(tool);
  if (words) {
    if (count === 1) return words;
    return words.endsWith(")") ? `${words}, ${count} times` : `${words} (${count} times)`;
  }
  const spoken = tool.replace(/_/g, " ");
  return count > 1 ? `use ${spoken} (${count} times)` : `use ${spoken}`;
}

//: v1.358.0 (lane 8E): the asking run's task, said in the toast — the first
//: line the daemon already cut and masked for the bell's "for: …" line
//: (GET /chat/approvals/pending `task`), cut again to one short quote.
//: Empty when the row has none (a chat ask, an older daemon).
function askTaskWords(ask) {
  const raw = ask && typeof ask.task === "string" ? ask.task : "";
  // eslint-disable-next-line no-control-regex
  const flat = raw.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim();
  if (!flat) return "";
  return flat.length > 80 ? `${flat.slice(0, 79).trimEnd()}…` : flat;
}

// Next leaps 44-b: the apps that can ask through the tools door, by the
// daemon's id (mcpserver/apps.LABELS; the bell's lib/appTasks APP_LABELS).
const DOOR_APP_LABELS = { "claude-desktop": "Claude desktop", "claude-code": "Claude Code", codex: "Codex" };
//: The tool an app asks to run a saved workflow with (app_work.TOOL_WORKFLOW).
const DOOR_APP_WORKFLOW_TOOL = "jarvis_workflow_start";

// The door an ask came through (`mcp:<grant>`), or null for any other ask:
// {title, sentence, where, target}. The sentence is the daemon's own (`why`,
// masked and cut there), cut again to one short line.
function doorOfAsk(ask) {
  const sid = ask && typeof ask.session_id === "string" ? ask.session_id : "";
  if (!sid.startsWith("mcp:")) return null;
  const grant = sid.slice("mcp:".length);
  const raw = ask && typeof ask.why === "string" ? ask.why : "";
  // eslint-disable-next-line no-control-regex
  const flat = raw.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim();
  const sentence = flat.length > 200 ? `${flat.slice(0, 199).trimEnd()}…` : flat;
  if (grant.startsWith("app:")) {
    const label = DOOR_APP_LABELS[grant.slice("app:".length)] || "Another app";
    const workflow = ask.tool === DOOR_APP_WORKFLOW_TOOL;
    return {
      title: `${label} is asking permission`,
      sentence,
      where: workflow ? "Workflows" : "Other tools",
      target: { href: workflow ? "/workflows" : "/chat" },
    };
  }
  if (grant.startsWith("code:")) {
    return {
      title: "A coding tool is asking permission",
      sentence,
      where: "the coding session",
      target: { href: `/terminals?view=code&code=${encodeURIComponent(grant.slice("code:".length))}` },
    };
  }
  return { title: "A coding tool is asking permission", sentence, where: "the terminal", target: { paneId: grant } };
}

// WHAT TO SAY, and to whom — pure, so the schedule is testable without toasts.
// While a window is open the page's bell owns the announcing: the ask is still
// RECORDED here (so closing the window later does not re-announce it), but
// nothing is raised, and reminders stay with the surface the user can see.
//
// A CHAT waiting for your OK (v1.351.0, G05): the listing carries one row per
// chat whose turn is parked on the user with no window following it
// ({id: "chat:<thread id>", kind: "chat", thread_id, tool} — names only). It
// is announced like any ask, in its own words, and its click opens THAT chat
// (where the card shows what it would do), not a job page.
function planAskNotifications(seen, approvals, now, windowOpen) {
  const next = {};
  const notify = [];
  for (const ask of Array.isArray(approvals) ? approvals : []) {
    const id = ask && typeof ask.id === "string" ? ask.id : "";
    if (!id) continue;
    const prev = seen[id];
    const rec = prev ? { first: prev.first, sent: prev.sent } : { first: now, sent: 0 };
    const isChat = ask.kind === "chat";
    // v1.369.0 (IJ harness Phase 6): a Build session parked on the user lists
    // as a chat row with `surface: "build"`. It reads as the session and its
    // click opens it (v1.406.0: /chat?view=code&session=<id>, Chat › Code) —
    // a session never shows in the Chat view.
    const isBuild = isChat && ask.surface === "build";
    // v1.409.0: Build's Code view — the user's real Claude Code / Codex
    // parked on a permission question lists as a chat row with
    // `surface: "build_app"` + `app_session` + `harness`. It reads as THAT tool
    // in plain words and its click opens the session in Build's Code view.
    const isApp = isChat && ask.surface === "build_app";
    const appId = isApp && typeof ask.app_session === "string" ? ask.app_session : "";
    const appName = isApp
      ? ({ "claude-code": "Claude Code", codex: "Codex", pi: "Pi", opencode: "OpenCode", grok: "Grok", antigravity: "Antigravity" })[ask.harness] || "Your coding tool"
      : "";
    const hasTool = typeof ask.tool === "string" && ask.tool !== "";
    // v1.358.0 (lane 8E): the card's words, then WHICH task is asking —
    // `save a file for “Draft the Q3 letter”` — so a toast on a closed
    // window says what the run is, not only what it wants to do.
    const task = isChat ? "" : askTaskWords(ask);
    const summary = task ? `${plainAskSummary(ask)} for “${task}”` : plainAskSummary(ask);
    // Next leaps 44-b: an ask through Iron Jarvis's tools door is filed under
    // `mcp:<grant>`: a connected app (`mcp:app:<app>`, its ask to run a saved
    // workflow), a Build › Code session (`mcp:code:<id>`) or a Build terminal
    // (`mcp:<pane>`). It is no run (there is no /sessions/mcp:… page): it says
    // who asks, in the daemon's own sentence, and opens where that is, as the
    // bell's door card does.
    const door = !isChat ? doorOfAsk(ask) : null;
    const sessionId = !isChat && !door && typeof ask.session_id === "string" ? ask.session_id : "";
    const threadId = isChat && typeof ask.thread_id === "string" ? ask.thread_id : "";
    // v1.372.0: a Build session's HELPER agent names the session it works
    // for (`build_session`); its click opens THAT session (Chat › Code), where
    // the helper's row carries this same question — like the bell's row.
    const helperOf =
      !isChat && typeof ask.build_session === "string" ? ask.build_session.trim() : "";
    // v1.357.0 (G76): the canon's words — the click opens the RUN that is
    // waiting (the bell's "Open run"), never the retired "job".
    const where = door ? door.where : isBuild || isApp || helperOf ? "the session" : isChat ? "the chat" : "the run";
    // A chat parked on an app's question names no tool: say what to do, not
    // "use a tool".
    const what = isChat && !hasTool ? "" : `${summary} — `;
    const target = door
      ? door.target
      : isApp
      ? { href: `/terminals?view=code&code=${encodeURIComponent(appId)}` }
      : isBuild
      ? { chat: true, build: true, threadId }
      : isChat
        ? { chat: true, threadId }
        : helperOf
          ? { href: `/chat?view=code&session=${encodeURIComponent(helperOf)}` }
          : {};
    if (!prev) {
      if (windowOpen) {
        rec.sent = 1; // the bell in front of the user has it
      } else {
        notify.push({
          id,
          sessionId,
          ...target,
          title: door
            ? door.title
            : isApp
            ? `${appName} is waiting for your OK`
            : isBuild
            ? "A coding session is waiting for your OK"
            : isChat
              ? "A chat is waiting for your OK"
              : "Jarvis is waiting for you",
          body: door && door.sentence
            ? `${door.sentence} Click to open ${where}.`
            : what ? `${what}click to open ${where}.` : `Click to open ${where}.`,
        });
        rec.sent = 1;
      }
    } else if (!windowOpen) {
      const due = ASK_REMINDER_MS[rec.sent - 1];
      if (due !== undefined && now - rec.first >= due) {
        // How long it has ACTUALLY waited, not which reminder this is: the
        // first reminder can land hours late (the window was open until now),
        // and "waiting 1 hour" for a job that has sat for five is a lie.
        const hours = Math.max(1, Math.floor((now - rec.first) / (60 * 60 * 1000)));
        const waited = `waiting ${hours} hour${hours === 1 ? "" : "s"}`;
        notify.push({
          id,
          sessionId,
          ...target,
          title: isApp
            ? `${appName} is still waiting for your OK`
            : isBuild
            ? "A coding session is still waiting for your OK"
            : isChat
              ? "A chat is still waiting for your OK"
              : "Still waiting for you",
          body: what
            ? `${summary} has been ${waited} — click to open ${where}.`
            : `It has been ${waited} — click to open ${where}.`,
        });
        rec.sent += 1;
      }
    }
    next[id] = rec;
  }
  return { seen: next, notify, waiting: Object.keys(next).length };
}

// A BUILD PANE WAITING ON YOU (v1.353.0, G52). A coding CLI in a Build pane
// that stops on a question ("Allow this edit?") wears "needs you" on Build —
// and nowhere else, so a window closed to the tray never heard of it. The
// watcher reads the same tiny listing the Build page and the bell poll
// (GET /terminals/activity: ids, names, CLI ids and the classifier's state,
// never the screen) and raises ONE toast per pane that turns `blocked` while
// no window is open. Keyed only on `blocked`: a pane that leaves the state
// and comes back is a new episode. While a window is open the bell owns it —
// the pane is recorded here, so closing the window later does not
// re-announce it. The words are the bell's own (dashboard/lib/paneAsks.ts):
// the CLI's catalog name, pinned equal to it and to terminals/ai_clis.py.
const PANE_CLI_NAMES = {
  claude: "Claude Code",
  codex: "Codex",
  grok: "Grok CLI",
  opencode: "opencode",
  pi: "Pi",
  agy: "Antigravity",
  gemini: "Gemini CLI",
  "cursor-agent": "Cursor Agent",
  aider: "Aider",
  crush: "Crush",
  goose: "Goose",
  qwen: "Qwen Code",
  llm: "llm",
  ollama: "Ollama",
};
let paneBlockedSeen = {}; // pane id -> true while it stays blocked

function paneWaitingTitle(cli) {
  const id = typeof cli === "string" ? cli.trim() : "";
  if (!id) return "A Build terminal is waiting for you";
  const name = Object.prototype.hasOwnProperty.call(PANE_CLI_NAMES, id) ? PANE_CLI_NAMES[id] : id;
  return `${name} in Build is waiting for you`;
}

// WHAT TO SAY about waiting panes — pure, like planAskNotifications.
function planPaneNotifications(seen, panes, windowOpen) {
  const next = {};
  const notify = [];
  for (const pane of Array.isArray(panes) ? panes : []) {
    const id = pane && typeof pane.id === "string" ? pane.id.trim() : "";
    if (!id || pane.state !== "blocked" || pane.alive === false) continue;
    if (!seen[id] && !windowOpen) {
      const name = typeof pane.name === "string" ? pane.name.trim() : "";
      notify.push({
        id: `pane:${id}`,
        paneId: id,
        title: paneWaitingTitle(pane.agent_cli),
        body: name ? `${name}: click to open the terminal.` : "Click to open the terminal.",
      });
    }
    next[id] = true;
  }
  return { seen: next, notify };
}

// A RUN THAT ENDED BADLY WHILE THE APP SITS IN THE TRAY (v1.360.0, lane 10A).
// The re-audit's "Did it fail?" remainder: a failed unattended run raised no
// OS notice while the window was closed to the tray (the renderer — the
// bell AND the "This PC" bridge — is destroyed there), so a 3 am schedule
// that failed was seen only when the window came back. The watcher reads the
// same persisted events the bell replays (GET /audit, session.completed +
// workflow.completed) on the ask watcher's tick and says the bell's
// ATTENTION rows — a schedule, goal, workflow step, reflex, phone request,
// autonomy run or another computer's task that failed or fell short, and a
// workflow that failed — in the bell's own words (dashboard
// components/NotificationBell `toActivity`; both read
// dashboard/__tests__/fixtures/one-notice-v13600.json). ONE notice per
// outcome: while a window is open the bell owns it (the event is recorded
// here, never announced, so a later close does not repeat it); a failed
// workflow is one notice — its step's notice stands in for it, or it stands
// in for its step; and the daemon keeps "This PC" quiet for exactly these.
// v1.374.0 (IJ harness part 2, Phase 3): and a Build turn that ran longer
// than a minute and ended (`build.turn_finished`), said once from the tray in
// the bell's words ("Your coding session finished"); the click opens
// that session (v1.406.0: Chat › Code).
// v1.392.0 (long jobs, Phase 3): and a Build reply that made no progress for
// ten minutes (`build.turn_stalled`, once per stall episode), said in the
// bell's words ("Your coding session has stopped making progress").
// v1.399.0 (night shift N2): and a night's Last night summary
// (`build.night_summary`, ONE per night), in the words the daemon wrote for
// the bell, the tray and the phone alike; the click opens Coding sessions ›
// Last night.
// v1.406.0 part 3: and a coding session's pull-request NEWS (`build.ci_done`:
// Iron Jarvis stopped fixing its failing checks, or they pass now after the
// reviewed fix it pushed), in the words the daemon wrote for the bell.
// v1.420.0 (C6.10): and what used to end in silence while the app sat in the
// tray — a MISSION that ended (the bell's mission words), a run the user
// started from chat, and a chat reply that ran longer than a minute
// (`chat.turn_finished`, comm/notifier.CHAT_FINISHED_TITLE). The daemon's twin
// is comm/notifier.tray_says (the fixture's `tray` key).
// v1.446.0 (ease-of-use review items 20, 22): and a rule that could not start
// its action (`reflex.failed`), and a workflow that finished with a failed
// step it was told to skip (`workflow.completed` `completed_with_failures`).
// Readiness 0j.5 item 10: and a remote agent's report-back (`remote.message`,
// never its progress lines), opening the chat it came home to.
// 17-a: and last night's review's suggestions (`improvement.night_review`, ONE
// a night, only when it made something), in the daemon's words; the click
// opens Improvements.
const RUN_OUTCOME_AUDIT_TYPES =
  "session.completed,workflow.completed,build.turn_finished,build.turn_stalled,build.night_summary,build.ci_done,chat.turn_finished,reflex.failed,remote.message,improvement.night_review,browser.replay_finished";
//: Entries one read asks for (the bell's own replay reads 50).
const RUN_OUTCOME_LIMIT = 50;
//: How many seen ids the watcher remembers (newest kept).
const RUN_OUTCOME_SEEN_MAX = 400;
let runOutcomeState = { seen: {}, announced: {} };
//: The audit `since` of the next read: the app's start, then the newest
//: entry seen (inclusive — `seen` drops the repeat).
let runOutcomeSince = new Date().toISOString();
//: The last moment a window was open (ms; 0 = none yet). The bell pinged
//: what ended before it, so the tray never says it again.
let runOutcomeWindowSeenAt = 0;

//: How a row names each unattended door (the bell's UNATTENDED_SUBJECT; a
//: goal's suffix is an internal id and is never shown).
const RUN_OUTCOME_SUBJECT = {
  schedule: (n) => (n ? `Your schedule ${n}` : "A schedule"),
  goal: () => "Your goal's run",
  workflow: (n) => (n ? `A step of your workflow ${n}` : "A workflow step"),
  reflex: (n) => (n ? `Your rule ${n}` : "A rule"),
  comm: (n) => (n ? `Your request from ${n}` : "A request from your phone"),
  autonomy: () => "An autonomy run",
  // lib/remoteTask.remoteTaskSubject
  remote: (n) => `A task from ${(n || "").trim() || "another computer"}`,
};

// lib/plainText.plainText + summaryLine: a run's summary as one line of
// plain words (a model writes markdown; a toast shows text).
function runOutcomePlainText(md) {
  return String(md || "")
    .replace(/```[^\n]*\n?/g, "")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^\s{0,3}#{1,6}\s+/gm, "")
    .replace(/^\s{0,3}>\s?/gm, "")
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/gm, "")
    .replace(/(\*\*|__)(?=\S)([\s\S]+?)(?<=\S)\1/g, "$2")
    .replace(/\*(?=\S)([^*]+?)(?<=\S)\*/g, "$1")
    .replace(/(?<![\w])_(?=\S)([^_]+?)(?<=\S)_(?![\w])/g, "$1")
    .replace(/~~(.+?)~~/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

// v1.360.0 integrate (lane 10A note f): what the bell's PING says when its row
// has no body (NotificationBell: `latest.body || "Open the dashboard for
// details."`), so the tray notice is never a bare title. Pinned equal to the
// bell's literal (tests/test_integrate_wave10_v13600.py).
const RUN_OUTCOME_NO_DETAIL = "Open the dashboard for details.";

// The bell's `clip`: flattened first, then cut at 140.
function runOutcomeClip(text) {
  const raw = typeof text === "string" ? text : "";
  const s = runOutcomePlainText(raw.replace(/(^|\s)#{1,6}(?=\s)/g, "$1")).trim();
  return s.length > 140 ? `${s.slice(0, 139)}…` : s;
}

// An audit `ts` (naive UTC, or with a zone) in ms, or 0.
function runOutcomeTsMs(ts) {
  const s = typeof ts === "string" ? ts.trim() : "";
  if (!s) return 0;
  const ms = Date.parse(/(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s) ? s : `${s}Z`);
  return Number.isFinite(ms) ? ms : 0;
}

// How long a Build turn took (lib/buildLinks.buildTookWords, the bell's
// words; comm/notifier.build_took_words): "took 3 min 12 s", or "".
function runOutcomeBuildTook(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
  const whole = Math.round(seconds);
  if (whole < 60) return `took ${whole} s`;
  const min = Math.floor(whole / 60);
  const rest = whole % 60;
  return rest ? `took ${min} min ${rest} s` : `took ${min} min`;
}

// v1.446.0 (review item 22): which steps a part-failed workflow went on past
// (`failed_steps`, names) — the bell's words (NotificationBell partFailedBody,
// comm/notifier.workflow_part_failed_body; one fixture).
function runOutcomePartFailedBody(raw) {
  const names = Array.isArray(raw)
    ? raw.filter((n) => typeof n === "string" && n.trim() !== "").map((n) => n.trim())
    : [];
  if (!names.length) return "The Workflows page shows which step failed.";
  const quoted = names.slice(0, 5).map((n) => `“${n}”`).join(", ");
  return `${names.length === 1 ? "Its step" : "Its steps"} ${quoted} failed. The Workflows page shows why.`;
}

// One audit entry ({id, type, session_id, payload}) as the bell's ATTENTION
// row, or null (a clean finish of an unattended run, a run the user stopped,
// an untagged run). v1.420.0 (C6.10): also a mission that ended, a run the
// user started from chat, and a long chat reply that ended — each said once.
function runOutcomeNotice(entry) {
  if (!entry || typeof entry !== "object") return null;
  const id = typeof entry.id === "string" ? entry.id : "";
  const p = entry.payload && typeof entry.payload === "object" ? entry.payload : {};
  if (!id) return null;
  if (entry.type === "browser.replay_finished") {
    // Next leaps 07-b: a schedule's recorded task in the Jarvis browser that
    // did not end Done — the bell's attention row, word for word
    // (NotificationBell; comm/notifier.bell_pings). Done is its quiet row, and
    // so is a run Emergency stop stopped (the person's own stop).
    if (p.status === "done" || p.status === "cancelled") return null;
    const name = typeof p.schedule === "string" && p.schedule.trim() ? p.schedule.trim() : "a schedule";
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title: `Recorded task needs a look: ${name}`,
      body: runOutcomeClip(p.words) || RUN_OUTCOME_NO_DETAIL,
      href: "/schedules",
    };
  }
  if (entry.type === "build.night_summary") {
    // v1.399.0 (night shift N2): ONE night's summary — the daemon wrote the
    // words (harness/night_morning.notice_words: the bell's row and the
    // phone's first line say exactly these); the click opens Last night.
    const night = typeof p.night === "string" ? p.night.trim() : "";
    if (!night) return null;
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Last night's tasks ended";
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title,
      body: runOutcomeClip(p.body) || RUN_OUTCOME_NO_DETAIL,
      href: `/chat?view=code&night=${encodeURIComponent(night)}`,
    };
  }
  if (entry.type === "improvement.night_review") {
    // 17-a: the bell's row, word for word (the daemon wrote it:
    // improve/night_review.notice_title); the click opens Improvements.
    // 18-b: `worse` (changes you accepted that may be making things worse,
    // the count only) gives a night with only those a notice too.
    const night = typeof p.night === "string" ? p.night.trim() : "";
    const made = typeof p.made === "number" && Number.isFinite(p.made) ? Math.floor(p.made) : 0;
    const worse = typeof p.worse === "number" && Number.isFinite(p.worse) ? Math.floor(p.worse) : 0;
    if (!night || (made <= 0 && worse <= 0)) return null;
    const fallback =
      made > 0
        ? `${made} suggestion${made === 1 ? "" : "s"} from yesterday's review`
        : `${worse} change${worse === 1 ? "" : "s"} you accepted may be making things worse`;
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : fallback;
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title,
      body: runOutcomeClip(p.body) || RUN_OUTCOME_NO_DETAIL,
      href: "/improvements",
    };
  }
  if (entry.type === "build.ci_done") {
    // v1.406.0 part 3: the bell's row, word for word (the daemon wrote it:
    // routes/ci_watch); the click opens the coding session.
    // 22-c (R4.10): a Build › Code session's pull request too (`surface:
    // "build_app"`, session id "build_app:<id>"): opened in Build › Code.
    const sid = typeof entry.session_id === "string" ? entry.session_id : "";
    const app = p.surface === "build_app" || sid.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (sid.startsWith("build_app:") ? sid.slice("build_app:".length) : "") ||
      (sid.startsWith("build:") ? sid.slice("build:".length) : "");
    if (!thread) return null;
    const title = typeof p.title === "string" && p.title.trim() ? p.title.trim() : "Your pull request's checks";
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title,
      body: runOutcomeClip(p.body) || RUN_OUTCOME_NO_DETAIL,
      href: app
        ? `/terminals?view=code&code=${encodeURIComponent(thread)}`
        : `/chat?view=code&session=${encodeURIComponent(thread)}`,
    };
  }
  if (entry.type === "build.turn_stalled") {
    // v1.392.0: a Build reply that made no progress for ten minutes (the
    // bell's row, word for word: lib/buildLinks BUILD_STALLED_HEADLINE —
    // "coding session", lib/buildWords; the one-notice fixture holds the
    // three equal).
    // Next leaps 23-c (review 1): a council a Build › Code session asked
    // (`surface: "build_app"`, session id "build_app:<id>"): opened on that
    // session in Build › Code, where the council's card is.
    const sid = typeof entry.session_id === "string" ? entry.session_id : "";
    const app = p.surface === "build_app" || sid.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (sid.startsWith("build_app:") ? sid.slice("build_app:".length) : "") ||
      (sid.startsWith("build:") ? sid.slice("build:".length) : "");
    if (!thread) return null;
    const title = typeof p.title === "string" ? p.title.trim() : "";
    const words = typeof p.words === "string" ? p.words.trim() : "";
    const bits = [title.length > 120 ? `${title.slice(0, 119)}…` : title, words].filter((b) => b);
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title: "Your coding session has stopped making progress",
      body: bits.join(" · ") || RUN_OUTCOME_NO_DETAIL,
      href: app
        ? `/terminals?view=code&code=${encodeURIComponent(thread)}`
        : `/chat?view=code&session=${encodeURIComponent(thread)}`,
    };
  }
  if (entry.type === "build.turn_finished") {
    // v1.374.0: a long Build turn that ended (the bell's row, word for word).
    // v1.414.0: a Build › Code reply too (`surface: "build_app"`, session id
    // "build_app:<id>"): the same words, opened on that session in
    // Build › Code.
    const sid = typeof entry.session_id === "string" ? entry.session_id : "";
    const app = p.surface === "build_app" || sid.startsWith("build_app:");
    const thread =
      (typeof p.thread_id === "string" && p.thread_id.trim()) ||
      (sid.startsWith("build_app:") ? sid.slice("build_app:".length) : "") ||
      (sid.startsWith("build:") ? sid.slice("build:".length) : "");
    if (!thread) return null;
    const title = typeof p.title === "string" ? p.title.trim() : "";
    const bits = [title.length > 120 ? `${title.slice(0, 119)}…` : title, runOutcomeBuildTook(p.seconds)].filter(
      (b) => b,
    );
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      // v1.503.0: "needs_you" = the finish check found failing tests or open points (the bell's words).
      // Third plan RB10: "limit" = stopped at its step or reply limit, waiting for Keep going
      // (comm/notifier.build_finished_title, dashboard/lib/buildLinks.ts: the same words).
      // Fourth review C-CS-3: "choose" = a "Try on several models" turn with a finished attempt.
      title:
        p.outcome === "failed"
          ? "Your coding session could not finish"
          : p.outcome === "limit"
            ? "Your coding session stopped at its limit and needs you"
            : p.outcome === "choose"
              ? "Your attempts are ready: choose the one to keep"
              : p.outcome === "needs_you"
                ? "Your coding session finished, but something needs you"
                : "Your coding session finished",
      body: bits.join(" · ") || RUN_OUTCOME_NO_DETAIL,
      href: app
        ? `/terminals?view=code&code=${encodeURIComponent(thread)}`
        : `/chat?view=code&session=${encodeURIComponent(thread)}`,
    };
  }
  if (entry.type === "reflex.failed") {
    // v1.446.0 (review item 20): the bell's row, word for word
    // (NotificationBell `toActivity`, comm/notifier.reflex_failed_title).
    const name = typeof p.rule === "string" ? p.rule.trim() : "";
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title: name ? `Your rule ${name} couldn't start` : "A rule couldn't start",
      body: runOutcomeClip(p.reason) || RUN_OUTCOME_NO_DETAIL,
      href: "/reflex",
    };
  }
  if (entry.type === "remote.message") {
    // Readiness 0j.5 item 10: the bell's row, word for word (NotificationBell
    // `toActivity`, comm/notifier.remote_message_title). A progress line is
    // the bell's quiet row and is never said from the tray.
    const kind = typeof p.kind === "string" ? p.kind : "";
    if (kind === "progress") return null;
    const name = typeof p.agent === "string" && p.agent.trim() ? p.agent.trim() : "A remote agent";
    const chat = typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
    const room = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
    const files = Array.isArray(p.documents) ? p.documents.length : 0;
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title:
        kind === "done"
          ? `${name} reported back`
          : kind === "question"
            ? `${name} has a question`
            : `${name} sent a message`,
      body: files ? `It sent ${files} file${files === 1 ? "" : "s"}.` : RUN_OUTCOME_NO_DETAIL,
      href: chat
        ? `/chat?thread=${encodeURIComponent(chat)}`
        : room
          ? `/agents?thread=${encodeURIComponent(room)}`
          : "/agents",
    };
  }
  if (entry.type === "workflow.completed") {
    // v1.446.0 (review item 22): a run that finished with a failed step it
    // was told to skip rings like a failure, in the bell's words.
    const partFailed = p.status === "completed_with_failures";
    if (p.status !== "failed" && !partFailed) return null;
    const name = typeof p.workflow === "string" ? p.workflow.trim() : "";
    const covers = Array.isArray(p.sessions)
      ? p.sessions.filter((s) => typeof s === "string" && s !== "")
      : [];
    // Idea 39 (39-a): a run from a chat reported its end there; the notice
    // opens that chat (the bell's row, word for word).
    const chat = typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title: `${name ? `Your workflow ${name}` : "A workflow"} ${
        partFailed ? "finished, but part of it failed" : "could not finish"
      }`,
      body: partFailed
        ? runOutcomePartFailedBody(p.failed_steps)
        : chat
          ? "Its report in the chat says which step stopped."
          : "The Workflows page shows which step stopped.",
      href: chat ? `/chat?thread=${encodeURIComponent(chat)}` : "/workflows",
      covers,
      // v1.361.0 (lane 11A): the run of the step that ENDED it ("" = a step
      // with no run of its own); absent on an event an older build wrote.
      ...(typeof p.failed_session === "string" ? { endedBy: p.failed_session } : {}),
    };
  }
  if (entry.type === "chat.turn_finished") {
    // v1.420.0 (C6.10): a chat reply longer than a minute ended
    // (comm/notifier.CHAT_FINISHED_TITLE / CHAT_FAILED_TITLE, word for word);
    // the click opens that chat.
    const thread = typeof p.thread_id === "string" ? p.thread_id.trim() : "";
    if (!thread || (p.outcome !== "done" && p.outcome !== "failed")) return null;
    const title = typeof p.title === "string" ? p.title.trim() : "";
    const bits = [title.length > 120 ? `${title.slice(0, 119)}…` : title, runOutcomeBuildTook(p.seconds)].filter(
      (b) => b,
    );
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title: p.outcome === "failed" ? "Jarvis could not finish your chat's answer" : "Jarvis finished your chat's answer",
      body: bits.join(" · ") || RUN_OUTCOME_NO_DETAIL,
      href: `/chat?thread=${encodeURIComponent(thread)}`,
    };
  }
  if (entry.type !== "session.completed") return null;
  const sid = typeof entry.session_id === "string" ? entry.session_id : "";
  if (!sid) return null;
  // Leap 06-a: a REHEARSAL's run says nothing from the tray (the daemon's
  // comm/notifier.is_rehearsal_run, the bell's isRehearsalRun).
  if (p.outcome === "rehearsed" || p.rehearsal === true) return null;
  // Leap 08-c (review 3): nor a try a goal's own wake started (or its
  // helper): the goal's report says it (comm/notifier.is_woken_goal_run,
  // the bell's isWokenGoalRun).
  if (p.woken === true) return null;
  const origin = typeof p.origin === "string" ? p.origin.trim() : "";
  if (origin === "job:mission" || origin === "chat") {
    // v1.420.0 (C6.10): a MISSION's root run (the bell's mission row, word
    // for word: NotificationBell `toActivity`) and a run the user started
    // from chat. A run the user stopped says nothing.
    const status = typeof p.status === "string" ? p.status : "";
    if (status === "cancelled") return null;
    const outcome = typeof p.outcome === "string" ? p.outcome : "";
    const ran = status === "completed" && p.ok !== false;
    const done = ran && outcome === "completed";
    let title;
    let href;
    if (origin === "job:mission") {
      title = !ran
        ? "Your objective could not be finished"
        : done
          ? "Your objective is done"
          : outcome === "needs_you"
            ? "Your objective finished, but something needs you"
            : outcome === "completed_with_failures"
              ? "Your objective finished, but part of it failed"
              : outcome === ""
                ? "Your objective finished"
                : "Your objective finished. Check what it did";
      const project = typeof p.project_id === "string" ? p.project_id : "";
      const q = [];
      if (project) q.push(`project=${encodeURIComponent(project)}`);
      q.push(`mission=${encodeURIComponent(sid)}`);
      href = `/agents?${q.join("&")}`;
    } else {
      const who = "The agent you started from chat";
      title = !ran
        ? `${who} could not finish`
        : done
          ? `${who} finished`
          : outcome === "needs_you"
            ? `${who} needs you`
            : outcome === "completed_with_failures"
              ? `${who} finished, but part of it failed`
              : `${who} finished. Check what it did`;
      // Fourth fix plan C-DT-1: the run's reply is already in the chat it
      // was asked in (`chat_thread_id`, orchestrator._completion_payload),
      // so the notice opens THAT chat, as `remote.message` does; a run with
      // no chat opens the run.
      const chat = typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
      href = chat
        ? `/chat?thread=${encodeURIComponent(chat)}`
        : `/sessions/${encodeURIComponent(sid)}`;
    }
    return {
      id,
      ts: runOutcomeTsMs(entry.ts),
      title,
      body: runOutcomeClip(p.summary) || RUN_OUTCOME_NO_DETAIL,
      href,
    };
  }
  const i = origin.indexOf(":");
  const kind = (i >= 0 ? origin.slice(0, i) : origin).trim();
  if (!Object.prototype.hasOwnProperty.call(RUN_OUTCOME_SUBJECT, kind)) return null;
  const name = i >= 0 ? origin.slice(i + 1).trim() : "";
  const status = typeof p.status === "string" ? p.status : "";
  if (status === "cancelled") return null;
  const outcome = typeof p.outcome === "string" ? p.outcome : "";
  const ran = status === "completed" && p.ok !== false;
  if (ran && outcome === "completed") return null; // a clean finish is quiet
  const words = !ran
    ? "could not finish"
    : outcome === "needs_you"
      ? "needs you"
      : outcome === "completed_with_failures"
        ? "finished, but part of it failed"
        : "finished. Check what it did";
  // Idea 39 (39-a): a run set up from a chat (a schedule's, a goal's try)
  // reports in that chat, so the notice opens THAT chat (the bell's row).
  const chat = typeof p.chat_thread_id === "string" ? p.chat_thread_id.trim() : "";
  return {
    id,
    ts: runOutcomeTsMs(entry.ts),
    title: `${RUN_OUTCOME_SUBJECT[kind](name)} ${words}`,
    body: runOutcomeClip(p.summary) || RUN_OUTCOME_NO_DETAIL,
    href: chat ? `/chat?thread=${encodeURIComponent(chat)}` : `/sessions/${encodeURIComponent(sid)}`,
    ...(kind === "workflow" ? { session: sid } : {}),
  };
}

function runOutcomeBounded(map) {
  const keys = Object.keys(map);
  if (keys.length <= RUN_OUTCOME_SEEN_MAX) return map;
  const out = {};
  for (const k of keys.slice(-RUN_OUTCOME_SEEN_MAX)) out[k] = map[k];
  return out;
}

// WHAT TO SAY — pure, like planAskNotifications. `entries` are the audit's,
// newest first. Every entry is recorded once; only with no window open is a
// notice raised, and never for a run that ended while a window was still
// open (`windowSeenAt`, ms: the bell pinged it). A failed workflow and its
// failed step are ONE notice: in one read the workflow's stands in for the
// step's; across reads a step already announced (or seen while a window was
// open) stands in for the workflow's — v1.361.0 (lane 11A): only the step
// that ENDED the run (`endedBy`, the bell's `standsInFor`); an earlier attempt
// that failed and was retried is another outcome, so the workflow's own
// failure is still said (an event an older build wrote names no step: any
// covered step stands in, as in v1.360.0).
function planRunOutcomeNotifications(state, entries, windowOpen, windowSeenAt) {
  const seen = { ...((state && state.seen) || {}) };
  const announced = { ...((state && state.announced) || {}) };
  const fresh = [];
  const list = Array.isArray(entries) ? [...entries].reverse() : []; // oldest first
  for (const entry of list) {
    const id = entry && typeof entry.id === "string" ? entry.id : "";
    if (!id || seen[id]) continue;
    seen[id] = true;
    const notice = runOutcomeNotice(entry);
    if (notice) fresh.push(notice);
  }
  const coveredHere = new Set();
  for (const n of fresh) for (const s of n.covers || []) coveredHere.add(s);
  const notify = [];
  for (const n of fresh) {
    if (n.session && coveredHere.has(n.session)) continue; // its workflow's notice says it
    const standsIn =
      typeof n.endedBy === "string" ? (n.endedBy ? [n.endedBy] : []) : n.covers || [];
    if (standsIn.some((s) => announced[s])) continue; // its step's notice said it
    if (n.session) announced[n.session] = true;
    const bellHadIt = windowOpen || (windowSeenAt > 0 && n.ts > 0 && n.ts <= windowSeenAt);
    if (!bellHadIt) notify.push({ id: n.id, title: n.title, body: n.body, href: n.href });
  }
  return {
    state: { seen: runOutcomeBounded(seen), announced: runOutcomeBounded(announced) },
    notify,
  };
}

// The newest `ts` in an audit answer (newest first), or "" — the next read's
// `since`. The audit stamps naive UTC; the daemon reads it back the same way.
function runOutcomeNewestTs(entries) {
  const first = Array.isArray(entries) && entries.length ? entries[0] : null;
  return first && typeof first.ts === "string" ? first.ts : "";
}

function runOutcomePath(since) {
  const q = new URLSearchParams({
    type: RUN_OUTCOME_AUDIT_TYPES,
    since,
    limit: String(RUN_OUTCOME_LIMIT),
  });
  return `/audit?${q.toString()}`;
}

function setAskWaitingTooltip(count) {
  askWaitingCount = count;
  if (_trayDegraded.size) return; // a degraded service is the louder truth
  try {
    if (!tray) return;
    tray.setToolTip(
      count > 0
        ? `Iron Jarvis — ${count} task${count === 1 ? "" : "s"} waiting for you`
        : "Iron Jarvis — running"
    );
  } catch {
    /* tray may be gone */
  }
}

function showAskNotification(item) {
  try {
    const note = new Notification({ title: item.title, body: item.body });
    note.on("click", () => {
      showMainWindow();
      if (!mainWin || mainWin.isDestroyed()) return;
      if (item.chat && item.build) {
        // v1.369.0: a waiting CODING SESSION opens on that session —
        // v1.406.0 (part 1): in the chat page's Code view.
        const q = item.threadId ? `&session=${encodeURIComponent(item.threadId)}` : "";
        mainWin.loadURL(`${DASHBOARD_URL}/chat?view=code${q}`);
      } else if (item.chat) {
        // v1.351.0 (G05): a waiting CHAT opens that chat, where its card is.
        const q = item.threadId ? `?thread=${encodeURIComponent(item.threadId)}` : "";
        mainWin.loadURL(`${DASHBOARD_URL}/chat${q}`);
      } else if (item.paneId) {
        // v1.353.0 (G52): a waiting Build pane opens Build on THAT pane.
        mainWin.loadURL(`${DASHBOARD_URL}/terminals?focus=${encodeURIComponent(item.paneId)}`);
      } else if (typeof item.href === "string" && item.href.startsWith("/")) {
        // v1.360.0 (lane 10A): a run that ended badly opens where its bell
        // row opens (the run, or the Workflows page).
        mainWin.loadURL(`${DASHBOARD_URL}${item.href}`);
      } else if (item.sessionId) {
        mainWin.loadURL(`${DASHBOARD_URL}/sessions/${item.sessionId}`);
      }
    });
    note.show();
  } catch {
    /* notifications unavailable — the tray tooltip still carries the count */
  }
}

function installAskWatcher() {
  let lastPollAt = 0;
  let eventDebounce = null;
  let inFlight = false;
  const runPoll = () => {
    if (inFlight) return;
    inFlight = true;
    lastPollAt = Date.now();
    // v1.361.0 (lane 11A): a window whose bell speaks — the main window, or
    // (closed to the tray) the pop-out that speaks in its place. Keyed on the
    // main window alone, a popped-out module's bell and this watcher both
    // went quiet (v1.360.1) and most notices raised no toast at all.
    const windowOpen = speakingWindowOpen();
    const p1 = daemonRequest("GET", "/chat/approvals/pending", null)
      .then((res) => {
        const list = res && Array.isArray(res.approvals) ? res.approvals : null;
        if (!list) return; // nothing answerable — keep what we know
        const plan = planAskNotifications(askSeen, list, Date.now(), windowOpen);
        askSeen = plan.seen;
        setAskWaitingTooltip(plan.waiting);
        for (const item of plan.notify) showAskNotification(item);
      })
      .catch(() => {
        /* daemon busy or down — try again on the next tick */
      });
    // v1.353.0 (G52): Build panes waiting on their CLI's question, on the
    // same tick (the listing the Build page and the bell read).
    const p2 = daemonRequest("GET", "/terminals/activity", null)
      .then((res) => {
        const panes = res && Array.isArray(res.panes) ? res.panes : null;
        if (!panes) return; // nothing readable — keep what we know
        const plan = planPaneNotifications(paneBlockedSeen, panes, windowOpen);
        paneBlockedSeen = plan.seen;
        for (const item of plan.notify) showAskNotification(item);
      })
      .catch(() => {
        /* daemon busy or down — try again on the next tick */
      });
    // v1.360.0 (lane 10A): unattended runs that failed or fell short, read
    // on the same tick from the events the bell replays. Read with a window
    // open too, so what the bell already pinged is recorded and a later
    // close never repeats it.
    const p3 = daemonRequest("GET", runOutcomePath(runOutcomeSince), null)
      .then((res) => {
        const all = res && Array.isArray(res.entries) ? res.entries : null;
        if (!all) return; // nothing readable — keep what we know
        // 36-c: a Quick Ask answer's end is Quick Ask's to say (a dot, and a
        // notice only under its Notifications row): never said twice.
        const entries = all.filter((e) => !quickOwnsOutcome(e));
        const open = speakingWindowOpen(); // v1.361.0 (lane 11A): pop-outs too
        if (open) runOutcomeWindowSeenAt = Date.now();
        const plan = planRunOutcomeNotifications(
          runOutcomeState,
          entries,
          open,
          runOutcomeWindowSeenAt,
        );
        runOutcomeState = plan.state;
        runOutcomeSince = runOutcomeNewestTs(all) || runOutcomeSince;
        for (const item of plan.notify) showAskNotification(item);
      })
      .catch(() => {
        /* daemon busy or down (or an older daemon) — try again on the next tick */
      });
    Promise.allSettled([p1, p2, p3]).finally(() => {
      inFlight = false;
    });
  };
  const tick = () => {
    if (typeof isQuitting !== "undefined" && (isQuitting || shuttingDown)) return;
    // S1: while connected to /events WS, back off the calm fallback from 25s
    // to 60s; relevant events below trigger runPoll() immediately.
    if (
      typeof daemonEventsConnected === "function" &&
      daemonEventsConnected() &&
      lastPollAt > 0 &&
      Date.now() - lastPollAt < 60000
    ) {
      return;
    }
    runPoll();
  };
  if (typeof onDaemonEvent === "function") {
    const triggerSoon = () => {
      if (eventDebounce) return;
      eventDebounce = setTimeout(() => {
        eventDebounce = null;
        if (!(typeof isQuitting !== "undefined" && (isQuitting || shuttingDown))) runPoll();
      }, 250);
      if (eventDebounce && typeof eventDebounce.unref === "function") eventDebounce.unref();
    };
    onDaemonEvent((ev) => {
      if (typeof isAskTriggerEvent === "function" && isAskTriggerEvent(ev)) triggerSoon();
    }, triggerSoon);
  }
  setInterval(tick, ASK_WATCH_MS);
}

// The window's own icon (the taskbar button). On Windows the multi-size .ico
// (16–256) draws crisper at taskbar sizes than one 256 px PNG scaled down.
function windowIcon() {
  const ico = path.join(__dirname, "assets", "icon.ico");
  if (process.platform === "win32" && fs.existsSync(ico)) return ico;
  return path.join(__dirname, "assets", "icon.png");
}

function createTray() {
  if (tray) return;
  // Windows renders tray icons crispest from .ico; fall back to the png.
  // Linux cannot read an .ico at all (the tray came up blank there): the png.
  const icoPath = path.join(__dirname, "assets", "icon.ico");
  const iconPath = process.platform !== "linux" && fs.existsSync(icoPath)
    ? icoPath
    : path.join(__dirname, "assets", "icon.png");
  let image;
  try {
    image = nativeImage.createFromPath(iconPath);
  } catch {
    image = nativeImage.createEmpty();
  }
  // 37-b: kept, so the tray's own picture comes back when the microphone
  // badge (the talk key's sign) goes.
  trayImageBase = image.isEmpty() ? nativeImage.createEmpty() : image;
  try {
    tray = new Tray(trayImageBase);
  } catch (err) {
    desktopLog("error", "[tray] could not create tray:", err && err.message);
    return;
  }
  keepTrayTip(tray); // 37-b: "Listening" goes back to these words when the mic closes
  tray.setToolTip("Iron Jarvis — running");
  tray.setContextMenu(buildTrayContextMenu());
  // Left-click / double-click both reopen the window (idempotent).
  tray.on("click", () => showMainWindow());
  tray.on("double-click", () => showMainWindow());
}

// --- Auto-update (packaged builds only) ---------------------------------
// Dev mode uses the in-app git self-update (ironjarvis self-update / the
// Updates page); a packaged installer self-updates from GitHub Releases via
// electron-updater (publish config in package.json -> build.publish).

// A tray app can stay resident for WEEKS — checking only at boot means never
// seeing an update. init once (listeners), then re-check every 30 minutes so a
// freshly-pushed release is detected + downloaded promptly (not up to 12h later).
const UPDATE_RECHECK_MS = 30 * 60 * 1000;
// v1.260.0: after a TRANSIENT failure — GitHub answered 5xx, timed out, or the
// network blinked — the next check comes after this, once, instead of waiting
// out the whole half hour. One pending retry at a time; a check clears it.
const UPDATE_RETRY_MS = 5 * 60 * 1000;
// v1.260.0: WHERE UPDATES COME FROM. electron-updater's GitHub provider starts
// every check by reading github.com/<repo>/releases.atom — a page GitHub takes
// 2–10 s to render and cuts off at ~10 s, so on 2026-09-14 about every other
// check on both of the user's PCs ended in a 504 (the raw HttpError dump reached
// the Updates page, session cookie and all). The release job now also publishes
// latest.yml — with ABSOLUTE installer URLs — to the repo's `updates` branch,
// which raw.githubusercontent.com serves in ~0.2 s with no feed involved. That
// manifest is the FIRST source; the GitHub feed stays as the FALLBACK, so a
// missing or stale branch degrades to exactly the pre-v1.260.0 behaviour.
// Keep owner/repo in step with desktop/package.json's publish config — a test
// reads both.
const UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/RealDealCPA-VR/Iron-Jarvis/updates";
const UPDATE_GITHUB_FEED = { provider: "github", owner: "RealDealCPA-VR", repo: "Iron-Jarvis" };
// v1.405.0: THE STABLE CHANNEL. A release reaches this branch only once it has
// been out for a day with its commit's Tests run green and nobody held it back
// (.github/workflows/stable.yml + scripts/promote_stable.py write it, nothing
// else). Owner/repo pinned equal to UPDATE_MANIFEST_URL's by a test.
const UPDATE_STABLE_MANIFEST_URL = "https://raw.githubusercontent.com/RealDealCPA-VR/Iron-Jarvis/updates-stable";
//: The system the updater serves. ONE name, so the node pins can run the
//: Windows and the Linux paths on any machine.
const UPDATE_PLATFORM = process.platform;
// LINUX READS ITS OWN BRANCHES: `updates-linux` and `updates-stable-linux`.
// Only the Linux release workflow writes them; the Windows release never does,
// and the Linux one never writes `updates` or `updates-stable`. On every other
// system the address comes back as it was given.
function updateBaseFor(url, platform = UPDATE_PLATFORM) {
  return platform === "linux" ? `${url}-linux` : url;
}
//: The file a channel's branch holds for this system (electron-updater's name).
function updateManifestFileFor(platform = UPDATE_PLATFORM) {
  return platform === "linux" ? "latest-linux.yml" : "latest.yml";
}
// LINUX ONLY: the update REHEARSAL. Before any user is offered a version, the
// Linux release workflow starts the previous version and has it update itself
// to the new files, served by a web server on the SAME machine. Nothing but
// plain http on 127.0.0.1 with a port is accepted, and only on Linux.
function updateRehearsalUrl(env = process.env, platform = UPDATE_PLATFORM) {
  if (platform !== "linux") return "";
  const raw = String((env && env.IRONJARVIS_UPDATE_REHEARSAL_URL) || "").trim();
  return /^http:\/\/127\.0\.0\.1:\d{2,5}$/.test(raw) ? raw : "";
}
//: Can THIS Linux copy replace itself? The single-file app can (it knows its
//: own file through APPIMAGE) and so can an installed package (the builder
//: leaves a `package-type` note beside the app). An unpacked folder cannot.
function linuxCanSelfUpdate(env = process.env, resourcesDir = process.resourcesPath, exists = fs.existsSync) {
  if (env && env.APPIMAGE) return true;
  try {
    return !!resourcesDir && !!exists(path.join(resourcesDir, "package-type"));
  } catch {
    return false;
  }
}
//: v1.540.0 (fourth review LX5, C-LX-2): WHICH Linux copy this is, by the
//: same two signs: "appimage" (the single file), "deb" (the installed
//: package; only the .deb is shipped as one) or "folder" (unpacked by hand).
function linuxInstallKind(env = process.env, resourcesDir = process.resourcesPath, exists = fs.existsSync) {
  if (env && env.APPIMAGE) return "appimage";
  try {
    return resourcesDir && exists(path.join(resourcesDir, "package-type")) ? "deb" : "folder";
  } catch {
    return "folder";
  }
}
let _autoUpdater = null;
let _updateSource = "manifest"; // "manifest" | "stable" | "feed" — which source the NEXT check reads
let _updateRetryTimer = null;
// True only while the manifest attempt of checkForUpdatesWithFallback is in
// flight: electron-updater EMITS "error" before it rejects, and the feed attempt
// that follows is the one whose outcome the user should see.
let _updateFallbackArmed = false;

// Live update state, mirrored to the dashboard's Updates page (so the packaged
// app finally has a real "check for updates" UI instead of the git-only page).
let _updateState = {
  status: "idle", // idle | checking | up-to-date | available | downloading | downloaded | error | unsupported
  current: null,
  version: null,
  percent: 0,
  error: null,
  channel: null, // "fresh" | "stable" — the channel the last check read (v1.405.0)
  // v1.540.0 (C-LX-2): Linux only, how THIS copy updates, for the Updates
  // card's one line. Windows sends no such field, so its card is unchanged.
  ...(UPDATE_PLATFORM === "linux" ? { install: linuxInstallKind() } : {}),
};

// --- Update channel: Fresh or Stable (v1.405.0) ----------------------------
// "fresh" (the default) = every release as soon as it is published, read from
// the `updates` branch with the GitHub feed as the fallback — byte for byte the
// pre-v1.405.0 order. "stable" = the `updates-stable` branch ONLY: never the
// releases feed, which names the NEWEST release and would skip the very wait
// Stable exists for. The setting `update_channel` (settings/schema.py, the
// Config field) is saved by the daemon's one settings writer into config.toml;
// this shell reads it at EVERY update check (like lan_access at every spawn),
// so a change applies at the next check with no restart.

//: The settings key, pinned equal to settings/schema.py and the Config field.
const UPDATE_CHANNEL_KEY = "update_channel";
//: How long update:channels waits for each branch's manifest.
const UPDATE_CHANNELS_TIMEOUT_MS = 8000;

//: The value a config.toml SETS: "stable" only for a top-level
//: `update_channel = "stable"` (tomli_w writes plain values before the first
//: [table], so the scan stops there; a hand edit's case and spaces are
//: forgiven, like the daemon's own validator), "fresh" for any other quoted
//: value, null when the file does not set it at all.
function updateChannelSetting(tomlText) {
  const text = String(tomlText || "").replace(/^﻿/, "");
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith("[")) break;
    const m = /^(?:update_channel|"update_channel"|'update_channel')\s*=\s*(["'])([^"']*)\1\s*(?:#.*)?$/.exec(line);
    if (m) return m[2].trim().toLowerCase() === "stable" ? "stable" : "fresh";
  }
  return null;
}

//: One file's answer: anything not stable — no file, unreadable, "fresh", a
//: typo — is "fresh": today's behaviour, never a surprise.
function updateChannelOf(tomlText) {
  return updateChannelSetting(tomlText) || "fresh";
}

//: ~/.ironjarvis/config.toml — the daemon layers it UNDER the state home's
//: config.toml (core/config.global_config_path), so this shell does too.
function globalConfigFile() {
  try {
    return path.join(require("os").homedir(), ".ironjarvis", "config.toml");
  } catch {
    return "";
  }
}

//: The daemon home whose config.toml holds the setting: the packaged app's
//: userData/.ironjarvis (IRONJARVIS_HOME is blanked for the packaged daemon),
//: or the dev home resolve_home() picks for --root REPO_ROOT.
function updateChannelHome() {
  if (IS_PACKAGED) return path.join(userDataDir || "", ".ironjarvis");
  return (process.env.IRONJARVIS_HOME || "").trim() || path.join(REPO_ROOT, ".ironjarvis");
}

//: The channel the daemon would read: the state home's config.toml, else
//: ~/.ironjarvis/config.toml (the daemon's own layering), else fresh. Never
//: throws. `globalFile` is for the node pins.
function readUpdateChannel(homeDir, globalFile = globalConfigFile()) {
  for (const file of [path.join(homeDir, "config.toml"), globalFile]) {
    if (!file) continue;
    let text = "";
    if (typeof readConfigTextCached === "function") {
      const cached = readConfigTextCached(file);
      if (cached === null) continue;
      text = cached;
    } else {
      try {
        text = fs.readFileSync(file, "utf8");
      } catch {
        continue; /* no such file: the next layer */
      }
    }
    const set = updateChannelSetting(text);
    if (set) return set;
  }
  return "fresh";
}

//: The `version:` line of a latest.yml, or null.
function manifestVersionOf(text) {
  const m = /^version:\s*['"]?(\d+\.\d+\.\d+)['"]?\s*$/m.exec(String(text || ""));
  return m ? m[1] : null;
}

//: Which version each channel offers right now, for the Updates page: both
//: manifests read at once, each bounded by `timeoutMs`; a failure is null for
//: that channel, never a throw. `fetchImpl` is the global fetch in the app.
async function readChannelVersions(fetchImpl, timeoutMs) {
  const one = async (base) => {
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const timer = setTimeout(() => {
      try {
        if (ctrl) ctrl.abort();
      } catch {
        /* already done */
      }
    }, timeoutMs);
    try {
      const res = await fetchImpl(
        `${updateBaseFor(base)}/${updateManifestFileFor()}`,
        ctrl ? { signal: ctrl.signal } : {}
      );
      if (!res || !res.ok) return null;
      return manifestVersionOf(await res.text());
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  };
  const [fresh, stable] = await Promise.all([one(UPDATE_MANIFEST_URL), one(UPDATE_STABLE_MANIFEST_URL)]);
  return { fresh, stable };
}

// v1.405.0 review: WHERE each version was found ("manifest"/"feed" = Fresh,
// "stable" = Stable), recorded at `update-available` — which fires BEFORE its
// download starts — so a download can be judged against the channel the PC is
// on when it LANDS, not the one it was on when it began. Once a version was
// offered by Stable it stays "stable".
const _foundOn = new Map();
//: The download running now: { version, token } (the check result's
//: cancellationToken), so a switch to Stable can stop a Fresh download.
let _inFlight = null;
//: After a dropped download, one check this long later fetches what Stable
//: offers (electron-updater still holds the finished download's promise for a
//: moment, so an immediate check would get that promise back).
const UPDATE_DROP_RECHECK_MS = 15 * 1000;

//: Pure: may a version found on `foundOn` be downloaded, offered or installed
//: while the PC is on `channel`? Fresh takes anything; Stable only a version
//: the Stable manifest offered — an unknown origin is not.
function downloadFitsChannel(channel, foundOn) {
  return channel !== "stable" || foundOn === "stable";
}

//: Remember where an offered version came from (the update-available event).
function noteFoundOn(version, source) {
  if (!version) return;
  if (_foundOn.get(version) !== "stable") _foundOn.set(version, source === "stable" ? "stable" : source || "manifest");
}

//: After a check: the download it started (if any), with its token.
function noteCheckResult(result) {
  if (!result || !result.isUpdateAvailable || !result.downloadPromise || !result.updateInfo) return;
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    try {
      if (result.cancellationToken && typeof result.cancellationToken.cancel === "function") {
        result.cancellationToken.cancel();
      }
    } catch {
      /* already finished */
    }
    return;
  }
  const rec = { version: result.updateInfo.version, token: result.cancellationToken || null };
  _inFlight = rec;
  Promise.resolve(result.downloadPromise)
    .catch(() => {})
    .finally(() => {
      if (_inFlight === rec) _inFlight = null;
    });
}

//: The PC's channel, applied to what is already under way: a Fresh download
//: still running is cancelled (electron-updater emits "update-cancelled", not
//: an error) and a Fresh download already waiting is forgotten. Runs before
//: EVERY check, so a Stable check that fails still drops them.
function enforceUpdateChannel(channel) {
  if (_inFlight && !downloadFitsChannel(channel, _foundOn.get(_inFlight.version))) {
    desktopLog("warn", `[update] this PC is on Stable now — stopping the v${_inFlight.version} download from Fresh`);
    try {
      if (_inFlight.token) _inFlight.token.cancel();
    } catch {
      /* already finished */
    }
    _inFlight = null;
  }
  dropPendingIfOffChannel();
}

//: True when a downloaded update is waiting that the PC's channel does not
//: offer — and then it is forgotten (no tray item, no install on Quit).
function dropPendingIfOffChannel() {
  if (!pendingUpdateInfo) return false;
  const channel = readUpdateChannel(updateChannelHome());
  if (downloadFitsChannel(channel, _foundOn.get(pendingUpdateInfo.version))) return false;
  forgetPendingUpdate(_autoUpdater);
  return true;
}

//: The channel for the check about to run, recorded on _updateState (the page
//: shows it) and applied to what is under way. Read from config.toml every time.
function currentUpdateChannel() {
  const channel = readUpdateChannel(updateChannelHome());
  if (_updateState.channel !== channel) _emitUpdateState({ channel });
  enforceUpdateChannel(channel);
  return channel;
}

//: ONE check, for the timer and the Updates page alike: the channel read and
//: applied, the check, and the download it started remembered.
async function runUpdateCheck(au) {
  const channel = currentUpdateChannel();
  const result = await checkForUpdatesWithFallback(au, channel);
  noteCheckResult(result);
  return result;
}

function _emitUpdateState(patch) {
  _updateState = { ..._updateState, ...patch, current: _updateState.current || safeAppVersion() };
  try {
    if (mainWin && !mainWin.isDestroyed()) {
      mainWin.webContents.send("update:state", _updateState);
    }
  } catch {
    /* window gone */
  }
  // v1.433.0 (D3): every pop-out too — a Settings window popped out onto the
  // other screen showed no download progress and no "ready to install". Each
  // window on its own try, so one that is closing never stops the others.
  let wins = [];
  try {
    wins = Array.from(popouts.values());
  } catch {
    wins = []; // no pop-out map yet
  }
  for (const win of wins) {
    try {
      if (win && !win.isDestroyed()) win.webContents.send("update:state", _updateState);
    } catch {
      /* window gone */
    }
  }
}

function safeAppVersion() {
  try {
    return app.getVersion();
  } catch {
    return null;
  }
}

// Install a downloaded update. TWO invariants, and they used to be in the wrong
// order:
//   1. The daemon+dashboard must die SYNCHRONOUSLY (shutdown() blocks on
//      taskkill) before NSIS extracts, or it hits a file lock on the running
//      frozen exe and CORRUPTS the upgrade. Do NOT pre-set shuttingDown —
//      shutdown() would early-return and ORPHAN the children.
//   2. Nothing may be torn down until the installer handoff is CONFIRMED.
//      quitAndInstall never throws to us: electron-updater's install() returns
//      false and routes every failure through its 'error' event (the real
//      trigger is a cached download that went away — e.g. the 30-min re-check
//      invalidated it while pendingUpdateInfo stayed set). Killing first meant
//      that failure left the app RESIDENT with dead children, shuttingDown
//      permanently true (the crash supervisor disabled for the session),
//      schedules/webhooks silently off, and no dialog anywhere.
// Both hold because the failure surfaces SYNCHRONOUSLY, inside the
// quitAndInstall call, while a success only QUEUES app.quit() on setImmediate —
// so the teardown below still runs ahead of the quit and long before NSIS
// reaches the extraction step.
// Shared by the notification click, the tray item, and the in-app
// "Restart to update" affordance — all through requestUpdateInstall() below.
//: The tidy stop an update gets before NSIS runs (v1.249.0, R-02) — the same
//: budget Quit uses, because it is the same teardown: uvicorn drains open
//: streams, then the lifespan folds the WAL and writes the terminal snapshot.
//: Before this, an update force-killed the tree in 0.6 s and none of that ran.
const UPDATE_TIDY_SHUTDOWN_MS = 5000;

// Is the downloaded installer still there, and whole (v1.249.0, R-02; C11-C3)?
// "ok" | "missing" | "corrupt" | "unknown". Missing update-info.json (ENOENT)
// or unset cache dir reports "unknown"; a present update-info.json with
// missing/empty sha512, malformed JSON, traversal fileName, or symlink escape
// reports "corrupt". Callers fail closed whenever state !== "ok".
function cachedInstallerState() {
  try {
    // Windows: %LOCALAPPDATA%. Linux: the user's cache folder (the updater's own choice).
    const base =
      UPDATE_PLATFORM === "linux"
        ? process.env.XDG_CACHE_HOME || path.join(require("os").homedir(), ".cache")
        : process.env.LOCALAPPDATA;
    if (!base) return "unknown";
    // C21-C4: lexically reject UNC/NT-device/NUL cache dirs BEFORE any fs call.
    const normBase = String(base).trim().replace(/\//g, "\\");
    if (normBase.startsWith("\\\\") || normBase.startsWith("\\??\\") || normBase.includes("\0")) {
      return "corrupt";
    }
    const pendingResolved = path.resolve(base, "iron-jarvis-desktop-updater", "pending");
    // C21-C4: walk every ancestor of pending rejecting symlinks/junctions/non-dirs.
    if (typeof fs.lstatSync === "function") {
      const osExempt = path.sep === "/" ? new Set(["/var", "/tmp", "/etc"]) : null;
      let cur = pendingResolved;
      for (let i = 0; i < 64; i += 1) {
        if (!osExempt || !osExempt.has(cur)) {
          let ancStat;
          try {
            ancStat = fs.lstatSync(cur);
          } catch (err) {
            if (err && err.code === "ENOENT") return "unknown";
            return "corrupt";
          }
          if (
            !ancStat ||
            (typeof ancStat.isSymbolicLink === "function" && ancStat.isSymbolicLink()) ||
            (typeof ancStat.isDirectory === "function" && !ancStat.isDirectory())
          ) {
            return "corrupt";
          }
        }
        const parent = path.dirname(cur);
        if (parent === cur) break;
        if (i === 63) return "corrupt";
        cur = parent;
      }
    }
    const infoPath = path.join(pendingResolved, "update-info.json");
    if (typeof fs.lstatSync === "function") {
      let infoStat;
      try {
        infoStat = fs.lstatSync(infoPath);
      } catch (err) {
        if (err && err.code === "ENOENT") return "unknown";
        return "corrupt";
      }
      if (
        !infoStat ||
        (typeof infoStat.isSymbolicLink === "function" && infoStat.isSymbolicLink()) ||
        (typeof infoStat.isFile === "function" && !infoStat.isFile())
      ) {
        return "corrupt";
      }
    }
    let raw;
    try {
      raw = fs.readFileSync(infoPath, "utf8");
    } catch (err) {
      if (err && err.code === "ENOENT") return "unknown"; // no marker on disk
      return "corrupt";
    }
    let info;
    try {
      info = JSON.parse(raw);
    } catch {
      return "corrupt"; // C11-C3: malformed update-info.json fails closed
    }
    if (!info || typeof info.fileName !== "string" || !info.fileName) return "corrupt";
    if (
      info.fileName.includes("/") ||
      info.fileName.includes("\\") ||
      info.fileName.includes(":") ||
      info.fileName.includes("\0") ||
      info.fileName === "." ||
      info.fileName === ".." ||
      path.basename(info.fileName) !== info.fileName
    ) {
      return "corrupt";
    }
    let exe = path.resolve(pendingResolved, info.fileName);
    if (path.dirname(exe) !== pendingResolved) return "corrupt";
    if (!fs.existsSync(exe)) return "missing";
    if (UPDATE_PLATFORM !== "linux" && !/\.exe$/i.test(info.fileName)) return "corrupt";
    if (typeof fs.lstatSync === "function") {
      const st = fs.lstatSync(exe);
      if (
        !st ||
        (typeof st.isSymbolicLink === "function" && st.isSymbolicLink()) ||
        (typeof st.isFile === "function" && !st.isFile())
      ) {
        return "corrupt";
      }
    }
    const realFn = (fs.realpathSync && fs.realpathSync.native) || fs.realpathSync;
    if (typeof realFn === "function") {
      const realPending = realFn(pendingResolved);
      const realExe = realFn(exe);
      const norm = (p) => (process.platform === "win32" ? p.toLowerCase() : p);
      if (norm(path.dirname(realExe)) !== norm(realPending)) return "corrupt";
      if (fs.existsSync(realExe)) {
        exe = realExe;
      } else {
        if (typeof fs.lstatSync === "function") {
          const st2 = fs.lstatSync(exe);
          if (
            !st2 ||
            (typeof st2.isSymbolicLink === "function" && st2.isSymbolicLink()) ||
            (typeof st2.isFile === "function" && !st2.isFile())
          ) {
            return "corrupt";
          }
        }
        if (realFn(exe) !== realExe) return "corrupt";
      }
    }
    // C11-C3: fail closed when sha512 is missing or blank (matching findCachedInstaller C2-28).
    if (typeof info.sha512 !== "string" || !info.sha512.trim()) return "corrupt";
    const digest = crypto.createHash("sha512").update(fs.readFileSync(exe)).digest("base64");
    return digest === info.sha512.trim() ? "ok" : "corrupt";
  } catch {
    return "corrupt";
  }
}

// Streaming non-blocking equivalent of cachedInstallerState() used by
// applyPendingUpdate() so hashing a 300-600 MB installer never stalls the
// Electron main thread (FE-P1-3, C11-C3). Keeps sync cachedInstallerState()
// intact for handleCorruptInstall and lifted sync harnesses.
async function cachedInstallerStateAsync() {
  try {
    const base =
      UPDATE_PLATFORM === "linux"
        ? process.env.XDG_CACHE_HOME || path.join(require("os").homedir(), ".cache")
        : process.env.LOCALAPPDATA;
    if (!base) return "unknown";
    // C21-C4: lexically reject UNC/NT-device/NUL cache dirs BEFORE any fs call.
    const normBase = String(base).trim().replace(/\//g, "\\");
    if (normBase.startsWith("\\\\") || normBase.startsWith("\\??\\") || normBase.includes("\0")) {
      return "corrupt";
    }
    const pendingResolved = path.resolve(base, "iron-jarvis-desktop-updater", "pending");
    // C21-C4: walk every ancestor of pending rejecting symlinks/junctions/non-dirs.
    if (fs.promises && typeof fs.promises.lstat === "function") {
      const osExempt = path.sep === "/" ? new Set(["/var", "/tmp", "/etc"]) : null;
      let cur = pendingResolved;
      for (let i = 0; i < 64; i += 1) {
        if (!osExempt || !osExempt.has(cur)) {
          let ancStat;
          try {
            ancStat = await fs.promises.lstat(cur);
          } catch (err) {
            if (err && err.code === "ENOENT") return "unknown";
            return "corrupt";
          }
          if (
            !ancStat ||
            (typeof ancStat.isSymbolicLink === "function" && ancStat.isSymbolicLink()) ||
            (typeof ancStat.isDirectory === "function" && !ancStat.isDirectory())
          ) {
            return "corrupt";
          }
        }
        const parent = path.dirname(cur);
        if (parent === cur) break;
        if (i === 63) return "corrupt";
        cur = parent;
      }
    }
    const infoPath = path.join(pendingResolved, "update-info.json");
    if (fs.promises && typeof fs.promises.lstat === "function") {
      let infoStat;
      try {
        infoStat = await fs.promises.lstat(infoPath);
      } catch (err) {
        if (err && err.code === "ENOENT") return "unknown";
        return "corrupt";
      }
      if (
        !infoStat ||
        (typeof infoStat.isSymbolicLink === "function" && infoStat.isSymbolicLink()) ||
        (typeof infoStat.isFile === "function" && !infoStat.isFile())
      ) {
        return "corrupt";
      }
    }
    let raw;
    try {
      raw = await fs.promises.readFile(infoPath, "utf8");
    } catch (err) {
      if (err && err.code === "ENOENT") return "unknown";
      return "corrupt";
    }
    let info;
    try {
      info = JSON.parse(raw);
    } catch {
      return "corrupt";
    }
    if (!info || typeof info.fileName !== "string" || !info.fileName) return "corrupt";
    if (
      info.fileName.includes("/") ||
      info.fileName.includes("\\") ||
      info.fileName.includes(":") ||
      info.fileName.includes("\0") ||
      info.fileName === "." ||
      info.fileName === ".." ||
      path.basename(info.fileName) !== info.fileName
    ) {
      return "corrupt";
    }
    let exe = path.resolve(pendingResolved, info.fileName);
    if (path.dirname(exe) !== pendingResolved) return "corrupt";
    try {
      if (fs.promises && typeof fs.promises.lstat === "function") {
        const st = await fs.promises.lstat(exe);
        if (
          !st ||
          (typeof st.isSymbolicLink === "function" && st.isSymbolicLink()) ||
          (typeof st.isFile === "function" && !st.isFile())
        ) {
          return "corrupt";
        }
      } else {
        await fs.promises.access(exe, fs.constants.F_OK);
      }
    } catch (err) {
      if (err && err.code === "ENOENT") return "missing";
      return "corrupt";
    }
    if (UPDATE_PLATFORM !== "linux" && !/\.exe$/i.test(info.fileName)) return "corrupt";
    const realFn = (fs.realpathSync && fs.realpathSync.native) || fs.realpathSync;
    if (typeof realFn === "function") {
      const realPending = realFn(pendingResolved);
      const realExe = realFn(exe);
      const norm = (p) => (process.platform === "win32" ? p.toLowerCase() : p);
      if (norm(path.dirname(realExe)) !== norm(realPending)) return "corrupt";
      let realReadable = false;
      try {
        await fs.promises.access(realExe, fs.constants.F_OK);
        realReadable = true;
      } catch {
        realReadable = false;
      }
      if (realReadable) {
        exe = realExe;
      } else {
        if (fs.promises && typeof fs.promises.lstat === "function") {
          const st2 = await fs.promises.lstat(exe);
          if (
            !st2 ||
            (typeof st2.isSymbolicLink === "function" && st2.isSymbolicLink()) ||
            (typeof st2.isFile === "function" && !st2.isFile())
          ) {
            return "corrupt";
          }
        }
        if (realFn(exe) !== realExe) return "corrupt";
      }
    }
    // C11-C3: fail closed when sha512 is missing or blank.
    if (typeof info.sha512 !== "string" || !info.sha512.trim()) return "corrupt";
    const digest = await new Promise((resolve, reject) => {
      const hash = crypto.createHash("sha512");
      const rs = fs.createReadStream(exe);
      rs.on("data", (chunk) => hash.update(chunk));
      rs.on("end", () => resolve(hash.digest("base64")));
      rs.on("error", reject);
    });
    return digest === info.sha512.trim() ? "ok" : "corrupt";
  } catch (err) {
    if (err && err.code === "ENOENT") return "missing";
    return "corrupt";
  }
}

// Bring back any child that is not running (v1.249.0, R-02). The install path
// stops the daemon BEFORE the handoff, so a handoff that never happens must
// not leave the app sitting there with a dead service.
function respawnStoppedServices() {
  for (const [label, rec] of Object.entries(_services)) {
    if (!rec.spawnFn || rec.adopted) continue;
    const child = label === "daemon" ? daemonProc : dashboardProc;
    const alive = !!child && child.exitCode === null && child.signalCode === null;
    if (!alive) startService(label, rec.spawnFn);
  }
}

async function applyPendingUpdate() {
  // v1.405.0 review: every install path ends here — re-judged by the channel now.
  if (dropPendingIfOffChannel()) return;
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return;
  }
  if (!pendingUpdateInfo || !_autoUpdater || updateInstallInFlight) return;
  updateInstallInFlight = true;
  // R-02: check the download BEFORE anything is stopped — a missing or
  // half-downloaded installer can then never cost the user a live daemon.
  // Use streaming async hashing in production; fall back to sync stub when
  // applyPendingUpdate is lifted in isolation by legacy test harnesses.
  const cached =
    typeof cachedInstallerStateAsync === "function"
      ? await cachedInstallerStateAsync()
      : cachedInstallerState();
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting) ||
    !pendingUpdateInfo ||
    !_autoUpdater
  ) {
    updateInstallInFlight = false;
    return;
  }
  if (cached !== "ok") {
    abortUpdateInstall(
      new Error(
        cached === "missing"
          ? "the downloaded update is no longer on disk"
          : cached === "corrupt"
            ? "the downloaded update is incomplete (its checksum does not match)"
            : "the downloaded update could not be verified"
      )
    );
    return;
  }
  isQuitting = true; // allow the window to actually close
  markUpdatePending(pendingUpdateInfo.version); // recovery marker for a bad update
  // R-02: close the daemon the SAME tidy way Quit does, so the WAL is folded
  // and the terminal snapshot is written; force-kill only if it will not go.
  let stopped = false;
  try {
    stopped = await requestDaemonShutdown(UPDATE_TIDY_SHUTDOWN_MS);
  } catch {
    stopped = false;
  }
  if (!stopped) killChild(daemonProc, "daemon", "update");
  // C6-C7: if the daemon was adopted (exit-75 handoff), we just stopped it —
  // clear `adopted` so respawnStoppedServices() respawns a fresh daemon if
  // installing the update fails below.
  if (typeof _services !== "undefined" && _services && _services.daemon) {
    _services.daemon.adopted = false;
  }
  // v1.422.0: Build › Code's code host runs from the install folder too —
  // its tools save and stop before the installer replaces the files (the
  // sweep below and the installer's own taskkill end what is left).
  try {
    await quitCodeHost(codeHostHome(), 4000);
  } catch {
    /* best effort */
  }
  const droppedLate = dropPendingIfOffChannel();
  const restartOrSessionEnd =
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding);
  const concurrentQuit =
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof quitProcessed !== "undefined" && quitProcessed);
  if (droppedLate || restartOrSessionEnd || concurrentQuit || !pendingUpdateInfo || !_autoUpdater) {
    updateInstallInFlight = false;
    if (!(concurrentQuit && pendingUpdateInfo) && typeof clearUpdatePending === "function") {
      clearUpdatePending();
    }
    if (!restartOrSessionEnd && !concurrentQuit) {
      isQuitting = false;
      respawnStoppedServices();
    }
    return;
  }
  let failure = null;
  const onInstallError = (err) => {
    failure = err || new Error("the installer did not start");
  };
  _autoUpdater.once("error", onInstallError);
  try {
    _autoUpdater.quitAndInstall(false, true);
  } catch (err) {
    failure = err;
  }
  try {
    if (_autoUpdater) _autoUpdater.removeListener("error", onInstallError);
  } catch {
    /* listener already gone */
  }
  if (failure) {
    // R-02: the daemon was stopped for an install that never started — bring
    // it back BEFORE the dialog, so the app is whole while the user reads it.
    // C7-C7: if the daemon was signalled (e.g. async SIGTERM via killChild on
    // Linux) and has not exited yet, wait/SIGKILL synchronously on Linux and
    // mark manualRestart so its delayed onGone respawns cleanly without
    // incrementing crash counters.
    const daemonStillAlive = () =>
      Boolean(daemonProc) &&
      daemonProc.exitCode === null &&
      daemonProc.signalCode === null;
    if (daemonStillAlive()) {
      if (
        process.platform === "linux" &&
        Number.isInteger(daemonProc.pid) &&
        daemonProc.pid > 0 &&
        typeof waitAndKillLinuxPidsSync === "function"
      ) {
        waitAndKillLinuxPidsSync([daemonProc.pid]);
      }
      if (daemonStillAlive() && typeof _services !== "undefined" && _services && _services.daemon) {
        _services.daemon.manualRestart = true;
      }
    }
    isQuitting = false;
    respawnStoppedServices();
    abortUpdateInstall(failure);
    return;
  }
  // Handoff accepted: the installer is launching and app.quit() is queued. Kill
  // whatever is still alive (the dashboard, and the daemon if it ignored the
  // tidy stop). An ORPHANED daemon from an earlier crashed session also locks
  // resources/daemon, so sweep by image name too.
  shutdown("update");
  sweepOrphanDaemons();
  if (process.platform === "linux" && typeof clearLinuxDaemonPid === "function") {
    clearLinuxDaemonPid();
  }
}

// A ready update installs only when the USER asks (tray item, notification
// click, Updates page) — but "Restart to update" used to taskkill the daemon
// with agent sessions and workflow runs mid-flight and no warning, while the
// Updates page promised the opposite (v1.226.0, F-E-4). Ask the daemon what is
// running first (contract C6, GET /system/activity); if it is busy, let the
// user choose. Best-effort: a daemon that cannot answer does not block the
// install — that is exactly the behaviour this had before.
const ACTIVITY_PROBE_TIMEOUT_MS = 3000;
let updatePromptInFlight = false;

// The work in progress, in the user's words (v1.249.0, R-02). Pure: the dialog
// and its test read the same sentence. The old dialog counted agent sessions
// and workflow runs only, so a chat reply being written and a Build pane with
// Claude working in it were killed without ever being mentioned.
function describeBusyWork(activity) {
  const a = activity || {};
  const n = (key) => {
    const v = Number(a[key]);
    return Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
  };
  const plural = (c, one, many) => `${c} ${c === 1 ? one : many}`;
  const parts = [];
  const chats = n("chat_replies");
  if (chats) parts.push(`${plural(chats, "chat reply", "chat replies")} in progress`);
  const panes = n("busy_panes");
  if (panes) {
    const seen = [];
    for (const raw of Array.isArray(a.busy_pane_clis) ? a.busy_pane_clis : []) {
      const name = String(raw || "").trim();
      if (!name) continue;
      const label = name.charAt(0).toUpperCase() + name.slice(1);
      if (!seen.includes(label)) seen.push(label);
    }
    parts.push(
      `${plural(panes, "Build terminal", "Build terminals")} working${seen.length ? ` (${seen.join(", ")})` : ""}`
    );
  }
  // v1.414.0: a reply of the user's own coding tool in Build › Code.
  const code = n("code_replies");
  if (code) {
    const seen = [];
    for (const raw of Array.isArray(a.code_tools) ? a.code_tools : []) {
      const name = String(raw || "").trim();
      if (name && !seen.includes(name)) seen.push(name);
    }
    parts.push(
      `${plural(code, "coding session", "coding sessions")} in Build › Code working${seen.length ? ` (${seen.join(", ")})` : ""}`
    );
  }
  // v1.422.0: a Build › Code session whose coding tool runs a program it
  // started (a dev server) — an update stops that program too.
  const serving = n("code_serving");
  if (serving) {
    const seen = [];
    for (const raw of Array.isArray(a.code_serving_tools) ? a.code_serving_tools : []) {
      const name = String(raw || "").trim();
      if (name && !seen.includes(name)) seen.push(name);
    }
    const what = serving === 1 ? "running a program it started" : "running programs they started";
    parts.push(
      `${plural(serving, "coding session", "coding sessions")} in Build › Code ${what}${seen.length ? ` (${seen.join(", ")})` : ""}`
    );
  }
  const sessions = n("active_sessions");
  if (sessions) parts.push(`${plural(sessions, "background task", "background tasks")} running`);
  const runs = n("running_workflow_runs");
  if (runs) parts.push(`${plural(runs, "workflow run", "workflow runs")} running`);
  return parts.join(" · ") || "Work is still in progress";
}

//: How often "Install when idle" re-checks (v1.249.0, R-02).
const INSTALL_WHEN_IDLE_MS = 60 * 1000;
let installWhenIdleTimer = null;

// The third answer to the busy dialog: wait, then install by itself. A daemon
// that cannot answer counts as idle — the same best-effort rule the prompt
// itself follows, so a dead daemon never strands a ready update.
function installWhenIdle() {
  if (
    installWhenIdleTimer ||
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return;
  }
  try {
    if (tray) tray.setToolTip("Iron Jarvis — update installs when the work finishes");
  } catch {
    /* tray may be gone */
  }
  installWhenIdleTimer = setInterval(() => {
    if (
      !pendingUpdateInfo ||
      updateInstallInFlight ||
      (typeof _restartingApp !== "undefined" && _restartingApp) ||
      (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
      (typeof shuttingDown !== "undefined" && shuttingDown) ||
      (typeof isQuitting !== "undefined" && isQuitting)
    ) {
      clearInterval(installWhenIdleTimer);
      installWhenIdleTimer = null;
      return;
    }
    probeDaemonActivity(ACTIVITY_PROBE_TIMEOUT_MS).then((activity) => {
      if (
        !pendingUpdateInfo ||
        updateInstallInFlight ||
        (typeof _restartingApp !== "undefined" && _restartingApp) ||
        (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
        (typeof shuttingDown !== "undefined" && shuttingDown) ||
        (typeof isQuitting !== "undefined" && isQuitting)
      ) {
        if (installWhenIdleTimer) {
          clearInterval(installWhenIdleTimer);
          installWhenIdleTimer = null;
        }
        return;
      }
      if (activity && activity.busy) return; // still working — ask again in a minute
      clearInterval(installWhenIdleTimer);
      installWhenIdleTimer = null;
      applyPendingUpdate();
    });
  }, INSTALL_WHEN_IDLE_MS);
}

// Resolves the parsed /system/activity body, or null on any failure. Never rejects.
function probeDaemonActivity(timeoutMs) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      resolve(v);
    };
    try {
      const req = http.get(
        `http://127.0.0.1:${DAEMON_PORT}/system/activity`,
        { headers: authToken ? { Authorization: `Bearer ${authToken}` } : {} },
        (res) => {
          let body = "";
          res.setEncoding("utf8");
          res.on("data", (c) => {
            if (body.length < 64 * 1024) body += c;
          });
          res.on("end", () => {
            let d = null;
            if (res.statusCode === 200) {
              try {
                d = JSON.parse(body);
              } catch {
                d = null;
              }
            }
            finish(d && typeof d === "object" ? d : null);
          });
          res.on("error", () => finish(null));
        }
      );
      req.on("error", () => finish(null));
      req.setTimeout(timeoutMs, () => req.destroy(new Error("activity probe timeout")));
    } catch {
      finish(null);
    }
  });
}

// --- Keep this PC awake while work runs (v1.391.0) -----------------------
// The long-jobs plan's Phase 2, decision 1: a coding reply runs for an hour
// and Windows put the PC to sleep in the middle of it. While the daemon says
// work RUNS (GET /system/activity `working`: a chat or coding reply, an agent
// run or a mission, a workflow run, a Build terminal whose coding tool is
// working — never one of these parked on the user's answer, v1.391.0 review)
// the app holds Electron's sleep blocker, and lets go the moment nothing
// runs. ONE blocker id, never stacked; "prevent-app-suspension"
// ONLY — the screen still turns off (never the blocker that holds the display).
//
// THE SETTING ("Keep this PC awake while work runs", the System group, on by
// default) is read LIVE from the same answer (`keep_awake`), never from
// config.toml at spawn like `lan_access`: the daemon is asked every check
// anyway, and a change then applies at the next check with no restart.
// A daemon that does not answer keeps the blocker for a few checks (a busy
// moment is not the end of the work), then lets go; Quit always lets go.
const KEEP_AWAKE_POLL_MS = 15000;
const KEEP_AWAKE_CONNECTED_IDLE_MS = 60000;
//: Unanswered checks in a row before a held blocker is let go.
const KEEP_AWAKE_MISSES_RELEASE = 3;
//: The blocker's type — sleep only, never the display.
const KEEP_AWAKE_TYPE = "prevent-app-suspension";
//: The tray's line while the blocker is held.
const KEEP_AWAKE_TRAY_WORDS = "Keeping this PC awake while work runs";
const keepAwakeState = { id: null, misses: 0 };

// Pure: should the blocker be held, given one /system/activity answer (null
// = no answer) and the state so far? Returns { want, misses }.
//
// v1.391.0 review: WORK THAT RUNS, never work parked on the user. `busy` also
// counts a reply on an approval card, a Build terminal whose coding tool
// shows its question ("blocked"), a workflow waiting for an answer — none of
// it goes on until the person answers, and a laptop left with one card open
// overnight never slept. The daemon answers `working` beside `busy`
// (routes/system `_working`); an older daemon that does not is read by
// `busy`, as before.
function keepAwakeDecision(activity, state) {
  const held = !!(state && state.id !== null && state.id !== undefined);
  if (!activity || typeof activity !== "object") {
    const prior = state && Number.isFinite(Number(state.misses)) ? Number(state.misses) : 0;
    const misses = prior + 1;
    return { want: held && misses < KEEP_AWAKE_MISSES_RELEASE, misses };
  }
  const working = typeof activity.working === "boolean" ? activity.working : activity.busy === true;
  // v1.398.0 (night shift N1): a night task is running, or one is queued
  // while the night window is open (`night_shift`). Its questions wait only
  // the night's card wait, so the PC stays awake for it even while a turn of
  // it is parked on one — `working` keeps its own meaning (the update warning
  // reads it). An older daemon answers no `night_shift`: as before.
  const night = activity.night_shift === true;
  return { want: activity.keep_awake !== false && (working || night), misses: 0 };
}

// Hold or let go of THE one blocker (`blocker` is Electron's powerSaveBlocker;
// a test passes a stand-in). Returns true when it changed.
function applyKeepAwake(want, blocker, state) {
  const held = state.id !== null && state.id !== undefined;
  if (want) {
    if (held && blocker.isStarted(state.id)) return false; // already held: never stacked
    state.id = blocker.start(KEEP_AWAKE_TYPE);
    return true;
  }
  if (!held) return false;
  try {
    if (blocker.isStarted(state.id)) blocker.stop(state.id);
  } finally {
    state.id = null;
  }
  return true;
}

function keepAwakeHeld() {
  return keepAwakeState.id !== null && keepAwakeState.id !== undefined;
}

// 17-c (build-out plan R4.36, D-17.2): a night review the PC slept through
// runs the next day once the PC has been idle for 30 minutes. While one waits
// (`/system/activity` answers `idle_wanted: true`), the PC's idle time
// (seconds with no keyboard or mouse input) goes to the daemon every 5
// minutes; otherwise nothing is sent. The daemon treats no report as "not
// known" and goes by its own activity.
const IDLE_REPORT_MS = 5 * 60 * 1000;
let idleReportedAt = 0;

// Pure: should the idle time be sent now, given one /system/activity answer?
function idleReportDue(activity, lastAt, now) {
  if (!activity || typeof activity !== "object" || activity.idle_wanted !== true) return false;
  return !(lastAt > 0) || now - lastAt >= IDLE_REPORT_MS;
}

// POST the PC's idle seconds. Never throws.
function reportSystemIdle(seconds, timeoutMs = 3000) {
  try {
    const data = JSON.stringify({ seconds: Math.max(0, Number(seconds) || 0) });
    const headers = {
      "Content-Type": "application/json",
      "Content-Length": Buffer.byteLength(data),
      ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
    };
    const req = http.request(
      { host: "127.0.0.1", port: DAEMON_PORT, path: "/system/idle", method: "POST", headers },
      (res) => res.resume()
    );
    req.on("error", () => {});
    req.setTimeout(timeoutMs, () => req.destroy(new Error("idle report timeout")));
    req.end(data);
  } catch {
    /* the daemon goes by its own activity */
  }
}

function maybeReportIdle(activity) {
  const now = Date.now();
  if (!idleReportDue(activity, idleReportedAt, now)) return;
  idleReportedAt = now;
  let seconds = 0;
  try {
    seconds = powerMonitor.getSystemIdleTime();
  } catch {
    return;
  }
  reportSystemIdle(seconds);
}

function keepAwakeTick() {
  if (isQuitting || keepAwakeTick._inFlight) return;
  keepAwakeTick._inFlight = true;
  probeDaemonActivity(ACTIVITY_PROBE_TIMEOUT_MS)
    .then((activity) => {
      if (isQuitting) return;
      maybeReportIdle(activity);
      const d = keepAwakeDecision(activity, keepAwakeState);
      keepAwakeState.misses = d.misses;
      try {
        if (applyKeepAwake(d.want, powerSaveBlocker, keepAwakeState)) {
          desktopLog("info", d.want ? "[power] keeping this PC awake while work runs" : "[power] work finished — this PC may sleep");
          refreshTrayMenu();
        }
      } catch (err) {
        desktopLog("error", "[power] sleep blocker failed:", err && err.message);
      }
    })
    .finally(() => {
      keepAwakeTick._inFlight = false;
    });
}

function releaseKeepAwake() {
  try {
    if (applyKeepAwake(false, powerSaveBlocker, keepAwakeState)) refreshTrayMenu();
  } catch {
    /* quitting: nothing to keep */
  }
}

function installKeepAwake() {
  let lastCheckAt = Date.now();
  let debounce = null;
  const checkNow = () => {
    lastCheckAt = Date.now();
    keepAwakeTick();
  };
  keepAwakeTick();
  const timer = setInterval(() => {
    if (
      typeof daemonEventsConnected === "function" &&
      daemonEventsConnected() &&
      !keepAwakeHeld() &&
      Date.now() - lastCheckAt < KEEP_AWAKE_CONNECTED_IDLE_MS
    ) {
      return;
    }
    checkNow();
  }, KEEP_AWAKE_POLL_MS);
  if (timer && typeof timer.unref === "function") timer.unref();
  if (typeof onDaemonEvent === "function") {
    const triggerSoon = () => {
      if (debounce) return;
      debounce = setTimeout(() => {
        debounce = null;
        if (!isQuitting && !shuttingDown) checkNow();
      }, 300);
      if (debounce && typeof debounce.unref === "function") debounce.unref();
    };
    onDaemonEvent((ev) => {
      if (typeof isKeepAwakeTriggerEvent === "function" && isKeepAwakeTriggerEvent(ev)) triggerSoon();
    }, triggerSoon);
  }
}

function requestUpdateInstall() {
  // v1.405.0 review: the PC moved to Stable after a Fresh download landed.
  if (dropPendingIfOffChannel()) return;
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return;
  }
  if (!pendingUpdateInfo || updateInstallInFlight || updatePromptInFlight) return;
  updatePromptInFlight = true;
  probeDaemonActivity(ACTIVITY_PROBE_TIMEOUT_MS)
    .then((activity) => {
      if (
        !pendingUpdateInfo ||
        updateInstallInFlight ||
        (typeof _restartingApp !== "undefined" && _restartingApp) ||
        (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
        (typeof shuttingDown !== "undefined" && shuttingDown) ||
        (typeof isQuitting !== "undefined" && isQuitting)
      ) {
        return;
      }
      if (activity && activity.busy) {
        let choice = 1;
        try {
          choice = dialog.showMessageBoxSync({
            type: "warning",
            buttons: ["Install now", "Later", "Install when idle"],
            defaultId: 1,
            cancelId: 1,
            noLink: true,
            title: "Iron Jarvis — work in progress",
            message: `${describeBusyWork(activity)}.`,
            detail:
              "Installing now stops that work: a reply being written stops, programs running in " +
              "Build terminals are closed, and background tasks are interrupted — you can continue " +
              "them after the restart. Later keeps the update ready in the tray. Install when " +
              "idle waits and installs it as soon as nothing is running.",
          });
        } catch {
          choice = 0; // a dialog failure must not block the install — proceed as before
        }
        if (choice === 2) {
          installWhenIdle();
          return;
        }
        if (choice !== 0) return; // Later
      }
      applyPendingUpdate();
    })
    .catch((err) => {
      desktopLog("error", "[update] activity check failed:", err && err.message);
      if (
        !updateInstallInFlight &&
        !(typeof _restartingApp !== "undefined" && _restartingApp) &&
        !(typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) &&
        !(typeof shuttingDown !== "undefined" && shuttingDown) &&
        !(typeof isQuitting !== "undefined" && isQuitting)
      ) {
        applyPendingUpdate();
      }
    })
    .finally(() => {
      updatePromptInFlight = false;
    });
}

// The installer never started, so the app is staying on this version. Put
// everything back the way it was and SAY SO — silence here is what stranded the
// user with a dead-looking app.
function abortUpdateInstall(err) {
  const raw = (err && err.message) || String(err || "the installer did not start");
  desktopLog("error", "[update] install did not start:", raw);
  updateInstallInFlight = false;
  clearUpdatePending(); // no install happened; the marker would misreport the next boot
  // Ordering above means the children are normally still alive and the crash
  // supervisor was never disabled — so we simply stay resident. If a teardown
  // DID already run, there is nothing left to be resident for (dead children,
  // shuttingDown latched, so the supervisor cannot bring them back): tell the
  // user, then quit cleanly so a relaunch restores a working app. Never leave
  // the half-torn-down zombie this function exists to prevent.
  const childrenGone = shuttingDown;
  if (!childrenGone) isQuitting = false; // a close must hide to the tray again
  // The update is NOT ready — stop the tray claiming it is. The next 30-min
  // check re-downloads it if it is still available.
  pendingUpdateInfo = null;
  // v1.433.0 (A9): and stop the NEXT Quit installing it. electron-updater's own
  // quit handler reads only this flag, so an install that failed here still ran
  // NSIS on Quit — skipping before-quit's recovery marker and orphan sweep,
  // which run only `if (pendingUpdateInfo)`. The update-downloaded handler
  // turns it back on when a download lands again (forgetPendingUpdate's rule).
  try {
    if (_autoUpdater) _autoUpdater.autoInstallOnAppQuit = false;
  } catch {
    /* updater gone */
  }
  refreshTrayMenu();
  try {
    if (tray) tray.setToolTip("Iron Jarvis — running");
  } catch {
    /* tray may be gone */
  }
  const friendly = friendlyUpdateError(raw);
  _emitUpdateState({ status: "error", error: friendly });
  try {
    // Sync, like the other update/install dialogs here: an error the user must
    // see, and no promise rejection to leak.
    dialog.showMessageBoxSync({
      type: "error",
      buttons: ["OK"],
      defaultId: 0,
      noLink: true,
      title: "Iron Jarvis — update did not install",
      message: "The update could not be started, so Iron Jarvis is still running the current version.",
      detail:
        `${friendly}\n\n` +
        "Nothing was changed and Iron Jarvis keeps working on the current version " +
        "meanwhile. It will look for the update again shortly. To install it by hand " +
        "instead, " +
        releasesHow(
          "open the Releases page (github.com/RealDealCPA-VR/Iron-Jarvis/releases), " +
            "download the file named Iron-Jarvis-Setup-<version>.exe under the newest version " +
            "and run it."
        ),
    });
  } catch (dlgErr) {
    desktopLog("error", "[update] could not show the abort dialog:", dlgErr && dlgErr.message);
  }
  if (childrenGone) app.quit();
}

// A checkForUpdates 404 on latest.yml is the PUBLISHING WINDOW, not a fault: CI
// pre-creates the release, then uploads the installer + latest.yml over the next
// several minutes. Translate that (and any opaque updater failure) into a plain
// sentence so NEITHER the auto-check NOR the manual "Check for updates" ever
// surfaces a raw HttpError stack trace.
// v1.260.0: WHAT KIND of failure an updater message describes.
//   "publishing" — latest.yml not there yet: CI is still uploading the release.
//   "transient"  — GitHub answered 5xx / rate-limited / timed out, the network
//                  blinked, or the feed came back as something other than a
//                  feed (GitHub's "Unicorn" HTML page arrives with a 200 too).
//                  Nothing is wrong with the install; a later check will do.
//   "other"      — everything else: shown as its first line, bounded.
// Pure and adjacent to friendlyUpdateError so the two are lifted together.
function updateErrorKind(msg) {
  const m = (msg || "").toString();
  if (/latest(?:-linux)?\.yml/i.test(m) && /404|not.*found|cannot find/i.test(m)) return "publishing";
  if (/^\s*(5\d\d|429)\b/.test(m) || /HTTP_ERROR_(5\d\d|429)\b/.test(m)) return "transient";
  if (/\b(5\d\d)\s+(Gateway|Bad Gateway|Service Unavailable|Internal Server)/i.test(m)) return "transient";
  if (/Gateway Time-?out|couldn't respond to your request in time|Unicorn!/i.test(m)) return "transient";
  if (/ETIMEDOUT|ECONNRESET|ECONNREFUSED|ENOTFOUND|EAI_AGAIN|EPIPE|socket hang up|net::ERR_|ERR_UPDATER_INVALID_RELEASE_FEED|Cannot parse releases feed/i.test(m)) {
    return "transient";
  }
  return "other";
}

// The status GitHub answered with, when the message carries one ("504").
function _updateErrorStatus(m) {
  const lead = /^\s*(\d{3})\b/.exec(m) || /HTTP_ERROR_(\d{3})\b/.exec(m) || /\b(5\d\d)\s+(?:Gateway|Bad Gateway|Service Unavailable|Internal Server)/i.exec(m);
  return lead ? lead[1] : "";
}

function friendlyUpdateError(msg) {
  const m = (msg || "update failed").toString();
  const kind = updateErrorKind(m);
  if (kind === "publishing") {
    return (
      "A new version is being prepared — its files are still uploading (this " +
      "takes a few minutes after a release goes out). You're on the latest " +
      "available version until then; check again shortly."
    );
  }
  if (kind === "transient") {
    // ONE sentence, and nothing of the response: the raw dump of a 504 carried
    // GitHub's whole error page and its Set-Cookie header into the Updates page.
    const status = _updateErrorStatus(m);
    const minutes = Math.round(UPDATE_RETRY_MS / 60000);
    return (
      `GitHub did not answer the update check${status ? ` (HTTP ${status})` : ""}. ` +
      `Nothing is wrong with your install — Iron Jarvis will try again in ${minutes} minutes.`
    );
  }
  // Unknown: the first line only, cut before any response body or header dump.
  const firstLine = m.split(/\r?\n/)[0].replace(/\s*(Data:|Headers:).*$/i, "").trim() || "update failed";
  return firstLine.length > 200 ? `${firstLine.slice(0, 197)}…` : firstLine;
}

// v1.405.0: the same words for a Stable check, except a missing latest.yml: on
// the updates-stable branch that is not "a release still uploading" — it means
// Stable has nothing to offer yet (the branch is written by the hourly Stable
// workflow, which has not promoted a release so far).
function friendlyStableError(msg) {
  if (updateErrorKind(msg) === "publishing") {
    return (
      "The Stable channel has no version to offer yet. This PC stays on its version, " +
      "and Iron Jarvis checks again on its own."
    );
  }
  return friendlyUpdateError(msg);
}

// v1.260.0: one earlier re-check after a transient failure — never a storm.
// Returns whether a retry was armed. `checkForUpdates` clears a pending one, so
// a manual check never stacks a second timer behind it.
function scheduleUpdateRetry(msg) {
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return false;
  }
  if (updateErrorKind(msg) !== "transient") return false;
  if (_updateRetryTimer) return false;
  _updateRetryTimer = setTimeout(() => {
    _updateRetryTimer = null;
    checkForUpdates();
  }, UPDATE_RETRY_MS);
  if (_updateRetryTimer && typeof _updateRetryTimer.unref === "function") _updateRetryTimer.unref();
  return true;
}

function clearUpdateRetry() {
  if (_updateRetryTimer) {
    clearTimeout(_updateRetryTimer);
    _updateRetryTimer = null;
  }
}

// The updater's "error" event, in one place: electron-updater emits it for a
// failed check AND for a failed download. Suppressed only while the manifest
// attempt is armed for a fallback — the feed attempt reports instead.
function onUpdaterError(msg) {
  desktopLog("error", "[update] error:", (msg || "").toString().split(/\r?\n/)[0]);
  if (_updateFallbackArmed) return false;
  _emitUpdateState({
    status: "error",
    error: _updateSource === "stable" ? friendlyStableError(msg) : friendlyUpdateError(msg),
  });
  scheduleUpdateRetry(msg);
  return true;
}

function _setUpdateSource(au, which) {
  _updateSource = which === "feed" ? "feed" : which === "stable" ? "stable" : "manifest";
  const rehearsal = updateRehearsalUrl();
  if (rehearsal) {
    au.setFeedURL({ provider: "generic", url: rehearsal });
    return;
  }
  au.setFeedURL(
    _updateSource === "feed"
      ? UPDATE_GITHUB_FEED
      : _updateSource === "stable"
        ? { provider: "generic", url: updateBaseFor(UPDATE_STABLE_MANIFEST_URL) }
        : { provider: "generic", url: updateBaseFor(UPDATE_MANIFEST_URL) }
  );
}

// v1.260.0: the manifest first, the GitHub feed if the manifest fails, and the
// manifest restored for the next check either way. Both call sites (the timer
// and the Updates page's button) come through here.
// v1.405.0: `channel` "stable" reads the updates-stable manifest and NOTHING
// else — a failed Stable check is reported (onUpdaterError: the transient words
// and one early retry) and rethrown, never answered from the releases feed,
// which names the newest release and would bypass the day's wait. Any other
// channel value is Fresh: exactly the order above.
async function checkForUpdatesWithFallback(au, channel) {
  clearUpdateRetry();
  const stable = String(channel || "").trim().toLowerCase() === "stable";
  _setUpdateSource(au, stable ? "stable" : "manifest");
  _updateFallbackArmed = !stable;
  try {
    return await au.checkForUpdates();
  } catch (err) {
    if (stable) throw err;
    _updateFallbackArmed = false;
    desktopLog(
      "warn",
      "[update] manifest source failed; trying the GitHub releases feed:",
      ((err && err.message) || String(err)).split(/\r?\n/)[0]
    );
    _setUpdateSource(au, "feed");
    try {
      return await au.checkForUpdates();
    } finally {
      _setUpdateSource(au, "manifest");
    }
  } finally {
    _updateFallbackArmed = false;
  }
}

function initUpdater() {
  if (_autoUpdater || !IS_PACKAGED) return _autoUpdater;
  if (UPDATE_PLATFORM === "linux" && !updateRehearsalUrl() && !linuxCanSelfUpdate()) return null;
  try {
    ({ autoUpdater: _autoUpdater } = require("electron-updater"));
  } catch (err) {
    desktopLog("error", "[update] electron-updater unavailable:", err.message);
    return null;
  }
  const autoUpdater = _autoUpdater;
  const blocked = () =>
    Boolean(
      (typeof _restartingApp !== "undefined" && _restartingApp) ||
        (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
        (typeof shuttingDown !== "undefined" && shuttingDown) ||
        (typeof isQuitting !== "undefined" && isQuitting)
    );
  autoUpdater.autoDownload = !blocked();
  // Also apply a downloaded update on a REAL Quit (tray/menu Quit) as a bonus,
  // unless a restart or shutdown is already in progress.
  autoUpdater.autoInstallOnAppQuit = !blocked();
  autoUpdater.on("checking-for-update", () =>
    _emitUpdateState({ status: "checking", error: null })
  );
  autoUpdater.on("update-not-available", (info) => {
    _emitUpdateState({ status: "up-to-date", version: (info && info.version) || null });
  });
  autoUpdater.on("download-progress", (p) =>
    _emitUpdateState({ status: "downloading", percent: Math.round((p && p.percent) || 0) })
  );
  autoUpdater.on("error", (err) => onUpdaterError((err && err.message) || "update failed"));
  // v1.260.0: the feed-independent manifest is the first source (see
  // UPDATE_MANIFEST_URL); checkForUpdatesWithFallback re-applies it per check.
  _setUpdateSource(autoUpdater, "manifest");
  autoUpdater.on("update-available", (info) => {
    if (blocked()) {
      try {
        autoUpdater.autoInstallOnAppQuit = false;
      } catch {
        /* updater gone */
      }
      return;
    }
    console.log("[update] available:", info && info.version);
    // v1.405.0 review: where it was found, before its download starts.
    noteFoundOn(info && info.version, _updateSource);
    _emitUpdateState({ status: "available", version: (info && info.version) || null });
  });
  autoUpdater.on("update-downloaded", (info) => {
    if (blocked()) {
      if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
      try {
        autoUpdater.autoInstallOnAppQuit = false;
      } catch {
        /* updater gone */
      }
      return;
    }
    // v1.405.0 review: a download judged by the channel the PC is on NOW. A
    // Fresh download that finishes after the switch to Stable (it was running,
    // or electron-updater handed a Stable check the download already under
    // way) is not offered and does not install on Quit — and, because it
    // replaced the cached installer, nothing waiting before it is either.
    const version = (info && info.version) || "";
    if (!downloadFitsChannel(readUpdateChannel(updateChannelHome()), _foundOn.get(version))) {
      desktopLog("warn", `[update] v${version} came from Fresh and this PC is on Stable — not offered`);
      pendingUpdateInfo = { version };
      forgetPendingUpdate(autoUpdater);
      _emitUpdateState({ status: "idle", version: null, percent: 0 });
      const t = setTimeout(() => {
        if (!blocked()) checkForUpdates();
      }, UPDATE_DROP_RECHECK_MS);
      if (t && typeof t.unref === "function") t.unref();
      return;
    }
    // v1.405.0: a download installs on Quit again (forgetPendingUpdate may
    // have turned that off for a Fresh download Stable did not offer).
    autoUpdater.autoInstallOnAppQuit = true;
    _emitUpdateState({ status: "downloaded", version: (info && info.version) || null, percent: 100 });
    // Surface a ready update PROMINENTLY but non-intrusively (the user chose
    // notify + one-click): a clickable OS notification + a top-of-tray
    // "Restart to update" item. NOTHING restarts until they choose to — so a
    // running agent session is never interrupted by surprise.
    pendingUpdateInfo = { version: (info && info.version) || "" };
    console.log("[update] downloaded + ready:", pendingUpdateInfo.version);
    if (updateRehearsalUrl() && process.env.IRONJARVIS_UPDATE_REHEARSAL_INSTALL === "restart") {
      // The rehearsal has no one to press the button (Linux only, see above).
      const t = setTimeout(() => {
        if (!blocked()) applyPendingUpdate();
      }, 2000);
      if (t && typeof t.unref === "function") t.unref();
    }
    refreshTrayMenu(); // inserts the "Restart to update (vX)" item
    try {
      if (tray) {
        tray.setToolTip(
          `Iron Jarvis — update v${pendingUpdateInfo.version} ready (restart to install)`
        );
      }
    } catch {
      /* tray may be gone */
    }
    try {
      const note = new Notification({
        title: `Iron Jarvis v${pendingUpdateInfo.version} is ready`,
        body: "Click to restart and install now — or do it later from the tray icon.",
      });
      note.on("click", () => requestUpdateInstall());
      note.show();
    } catch (err) {
      desktopLog("error", "[update] notification unavailable:", err && err.message);
    }
  });
  return autoUpdater;
}

function checkForUpdates() {
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding) ||
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return;
  }
  const autoUpdater = initUpdater();
  if (!autoUpdater) return;
  // checkForUpdates (not ...AndNotify): autoDownload fetches it, and our own
  // update-downloaded handler shows the clickable notification — we don't want
  // electron-updater's separate default notification competing with ours.
  // v1.405.0: the channel is read from config.toml at EVERY check.
  runUpdateCheck(autoUpdater).catch((err) =>
    desktopLog("error", "[update] check failed:", ((err && err.message) || String(err)).split(/\r?\n/)[0])
  );
}

// v1.405.0: a downloaded update this PC's channel no longer offers (it was
// fetched on Fresh, then the user chose Stable): no "Restart to update", and
// it does not install on Quit. If Stable offers that version later, the next
// check downloads it again (electron-updater reuses the cached file) and the
// update-downloaded handler turns install-on-quit back on. Called before any
// check (enforceUpdateChannel), when a download lands, and before an install
// (requestUpdateInstall, applyPendingUpdate, the Quit path).
function forgetPendingUpdate(au) {
  desktopLog(
    "warn",
    `[update] the Stable channel does not offer v${pendingUpdateInfo && pendingUpdateInfo.version} — it will not install`
  );
  pendingUpdateInfo = null;
  try {
    au.autoInstallOnAppQuit = false;
  } catch {
    /* updater gone */
  }
  refreshTrayMenu();
  try {
    if (tray) tray.setToolTip("Iron Jarvis — running");
  } catch {
    /* tray may be gone */
  }
}

// --- Application menu ----------------------------------------------------

function buildMenu() {
  const template = [
    {
      label: "Iron Jarvis",
      submenu: [
        {
          label: "Open / Show Window",
          // Only a key that is really ours — an accelerator the OS gave to
          // another app would render in the menu and do nothing.
          ...(hotkeyState.window ? { accelerator: hotkeyState.window } : {}),
          click: () => showMainWindow(),
        },
        {
          // v1.468.0: a narrow chat window that stays on top at the edge of
          // the screen, for working beside a workbook; idea 32-c: beside a
          // document or a deck the same way.
          label: "Open Chat Beside",
          submenu: [
            { label: "Excel", click: () => openBeside("excel", mainWin) },
            { label: "Word", click: () => openBeside("word", mainWin) },
            { label: "PowerPoint", click: () => openBeside("powerpoint", mainWin) },
          ],
        },
        { type: "separator" },
        {
          label: "Keep running in background when window is closed",
          type: "checkbox",
          checked: keepRunningPref === true,
          click: (item) => setKeepRunningPref(item.checked),
        },
        ...(IS_PACKAGED
          ? [
              {
                label: "Start at login (hidden in tray)",
                type: "checkbox",
                checked: getStartAtLogin(),
                click: (item) => setStartAtLoginFromMenu(item.checked),
              },
            ]
          : []),
        { type: "separator" },
        { role: "reload" },
        { role: "forceReload" },
        { role: "toggleDevTools" },
        { type: "separator" },
        {
          label: "Quit Iron Jarvis",
          accelerator: "CommandOrControl+Q",
          click: () => {
            isQuitting = true;
            app.quit();
          },
        },
      ],
    },
    { role: "editMenu" },
    {
      label: "View",
      submenu: [
        // v1.456.0: the Text size setting's own steps (never Chromium's
        // zoom roles, which would leave the setting saying something else).
        {
          label: "Larger text",
          accelerator: "CommandOrControl+=",
          click: (_item, win) => stepTextSize(1, win && win.webContents),
        },
        {
          label: "Smaller text",
          accelerator: "CommandOrControl+-",
          click: (_item, win) => stepTextSize(-1, win && win.webContents),
        },
        {
          label: "Normal text size",
          accelerator: "CommandOrControl+0",
          click: (_item, win) => stepTextSize(0, win && win.webContents),
        },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
    { role: "windowMenu" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// --- Startup sequence ----------------------------------------------------

async function startup() {
  userDataDir = app.getPath("userData"); // writable per-user state dir
  // Windows toast notifications (crash-loop, hotkey conflicts) need a stable
  // AppUserModelID that matches the installer's appId.
  app.setAppUserModelId("com.realdealcpa.ironjarvis");
  loadDesktopSettings(); // load the close-to-tray preference before menus/tray
  loadTextSize(); // v1.456.0: the Text size, applied as each dashboard page loads
  installTextSizeHooks();
  // v1.438.0: a desktop switch changed in Iron Jarvis's settings while this
  // app was closed applies now (nothing is sent: the daemon is not up yet).
  syncDesktopSwitches({ push: false });
  authToken = getOrCreateToken();
  installAuthHeaderInjection();
  installMediaPermissions(); // let the dashboard's voice dictation use the mic
  // If a just-applied update exists, bump its attempt count now; a clean boot
  // below clears it, repeated failures trigger the recovery dialog.
  const pendingUpdate = readAndBumpUpdatePending();

  buildMenu();
  installSpotlightIpc(); // wire the quick-task overlay's IPC before the hotkey
  installGpuFallback(); // GPU-crash counter -> offer software rendering
  createTray();
  // v1.249.0 (R-04): on the platforms that emit it, the OS says the session is
  // ending before it kills anything (Windows also tells the window itself).
  // P0-10 / P2-7: also wire suspend/resume so sleep/wake pauses the watchdog,
  // reconnects /events, refreshes all windows, and re-syncs peers.
  try {
    powerMonitor.on("shutdown", () => markWindowsSessionEnding("shutting down"));
    powerMonitor.on("suspend", () => handlePowerSuspend());
    powerMonitor.on("resume", () => handlePowerResume());
  } catch {
    /* powerMonitor unavailable — the exit-code path still covers it */
  }
  if (!START_HIDDEN) createLoadingWindow(); // login-boot goes straight to tray
  registerHotkey();
  installHotkeyRetry();

  if (IS_PACKAGED) {
    // PACKAGED: frozen daemon exe + standalone dashboard run by Electron's Node.
    // No Python/uv/Node/pnpm required on the user's machine. Both children run
    // under the crash supervisor (auto-restart with backoff).
    //
    // FIRST: the install-integrity gate. A half-extracted update must repair,
    // not boot into a crash loop (the v1.124.0 incident). A post-update boot
    // always verifies synchronously; a repeat boot of an already-verified
    // install checks its stamp and verifies asynchronously in the background.
    const integrityResult = verifyInstallIntegrity({ allowCached: !pendingUpdate });
    if (!integrityResult.ok) {
      handleCorruptInstall(integrityResult);
      return;
    }
    const stateDir = userDataDir; // the daemon's .ironjarvis lives here
    // Bundled OFFLINE voice model (Vosk). extraResources ships it next to the
    // daemon; point the daemon at it so speech-to-text works with no key/server/
    // internet. Only set when the model is actually present (dev has none), so
    // resolution falls through cleanly otherwise.
    // The add-on's folder is resolved at module scope (BROWSER_ADDON_DIR); this
    // only decides whether to TELL the daemon about it. Guarded by the manifest
    // rather than the directory: an extraResources entry that shipped empty (the
    // dist/ output is gitignored, so a build that skipped the add-on step
    // produces exactly that) must fall through and be reported by the doctor,
    // not exported as if it were loadable.
    const addonEnv = fs.existsSync(path.join(BROWSER_ADDON_DIR, "manifest.json"))
      ? { IRONJARVIS_BROWSER_ADDON_DIR: BROWSER_ADDON_DIR }
      : {};
    const voskModelDir = path.join(RES_DIR, "vosk-model");
    const voskEnv =
      fs.existsSync(path.join(voskModelDir, "am"))
        ? { IRONJARVIS_VOSK_MODEL: voskModelDir }
        : {};
    // Next leaps 16-b: the search model that comes with Iron Jarvis (fetched
    // at build time, every file SHA-256 checked: scripts/fetch_meaning_model.py).
    // Only set when the model is there; the service checks its hashes again
    // before it runs it, and loads it only after a Yes or the negligible rule.
    const meaningModelDir = path.join(RES_DIR, "meaning-model");
    const meaningEnv = fs.existsSync(path.join(meaningModelDir, "model.onnx"))
      ? { IRONJARVIS_MEANING_MODEL: meaningModelDir }
      : {};
    const resourceEnv = { ...voskEnv, ...meaningEnv, ...addonEnv, ...ironProxyEnv(), ...playwrightNodeEnv() };
    // 1) Frozen daemon. Must serve on 8787 to match the build-time-baked client URL.
    // v1.358.0 (G61): where it listens is read from the "Let other computers
    // on my network reach this Iron Jarvis" setting at EVERY spawn (the
    // home is userData/.ironjarvis — IRONJARVIS_HOME is blanked below).
    startService("daemon", () => {
      const net = readDaemonNetwork(path.join(stateDir, ".ironjarvis"));
      return spawnChild(
        "daemon",
        DAEMON_EXE,
        daemonServeArgs(net, DAEMON_PORT, stateDir),
        path.dirname(DAEMON_EXE),
        // Blank out any ambient IRONJARVIS_HOME (e.g. left over from source/dev use)
        // so the packaged app's per-install userData home always wins — an empty
        // value makes resolve_home() fall back to --root (userData/.ironjarvis).
        { IRONJARVIS_TOKEN: authToken, IRONJARVIS_HOME: "", ...resourceEnv, ...net.env },
        false
      );
    });
    // 2) Next.js standalone server (server.js) via Electron's bundled Node.
    startService("dashboard", () =>
      spawnChild(
        "dashboard",
        process.execPath,
        [DASHBOARD_SERVER],
        path.dirname(DASHBOARD_SERVER),
        {
          ELECTRON_RUN_AS_NODE: "1",
          PORT: String(DASHBOARD_PORT),
          HOSTNAME: "127.0.0.1",
          NODE_ENV: "production",
        },
        false
      )
    );
  } else {
    // DEV: drive the repo via uv + pnpm; preflight that they're installed.
    const [hasUv, hasPnpm] = await Promise.all([
      commandExists("uv"),
      commandExists("pnpm"),
    ]);
    const missing = [];
    if (!hasUv) missing.push("uv          → https://docs.astral.sh/uv/getting-started/installation/");
    if (!hasPnpm) missing.push("pnpm        → https://pnpm.io/installation");
    if (missing.length) {
      dialog.showErrorBox(
        "Iron Jarvis — missing prerequisites",
        "Could not find the required tool(s) on your PATH:\n\n" +
          "  - " + missing.join("\n  - ") + "\n\n" +
          "Iron Jarvis (dev mode) launches the local repo's Python service (via uv) and\n" +
          "the Next.js dashboard (via pnpm). Install the tool(s) above, then relaunch."
      );
      isQuitting = true;
      shutdown();
      app.quit();
      return;
    }
    // 1) Python daemon (FastAPI on DAEMON_PORT) with the per-install token.
    // v1.358.0 (G61): the same setting, read from the home resolve_home()
    // picks for --root REPO_ROOT (IRONJARVIS_HOME when set, else the repo's
    // own .ironjarvis).
    startService("daemon", () => {
      const home = (process.env.IRONJARVIS_HOME || "").trim() || path.join(REPO_ROOT, ".ironjarvis");
      const net = readDaemonNetwork(home);
      return spawnChild(
        "daemon",
        "uv",
        ["run", "ironjarvis", ...daemonServeArgs(net, DAEMON_PORT, REPO_ROOT)],
        REPO_ROOT,
        { IRONJARVIS_TOKEN: authToken, ...ironProxyEnv(), ...playwrightNodeEnv(), ...net.env }
      );
    });
    // 2) Next.js dashboard. `next start` honours the PORT env var.
    startService("dashboard", () =>
      spawnChild("dashboard", "pnpm", ["start"], DASHBOARD_DIR, {
        PORT: String(DASHBOARD_PORT),
      })
    );
  }

  // 3) Health-gate the DAEMON (guards a foreign process squatting on the baked
  //    port) and the dashboard AT THE SAME TIME, then swap the splash for the
  //    real window.
  //
  // WHY BOTH AT ONCE (v1.250.0, S-01): these gates used to run one after the
  // other, and the dashboard is ready in ~0.1 s while the daemon takes seconds
  // — so the app sat on the splash for the daemon, and only THEN started
  // probing (and rendering) a dashboard that had been up the whole time. The
  // window's first paint was pushed ~2 s past the moment it could have
  // happened. The gates are independent probes of independent children; the
  // ONLY ordering that ever mattered is that both must pass before a window is
  // shown, which `Promise.allSettled` below preserves exactly.
  //
  // The daemon's verdict is still reported FIRST when both fail: its failure is
  // the one that explains the other (no daemon → the dashboard renders an
  // offline shell), and `classifyStartupFailure` keys off the daemon's child
  // exit + log tail (v1.249.0, R-06).
  let [daemonGate, dashboardGate] = await Promise.allSettled([
    waitForDaemon(STARTUP_TIMEOUT_MS, GATE_POLL_MS),
    waitForDashboard(STARTUP_TIMEOUT_MS, GATE_POLL_MS),
  ]);
  // v1.400.4: a daemon that is running but never answered gets ONE restart
  // from the app itself (what the user's Retry did) before the dialog.
  if (daemonGate.status === "rejected" && shouldRetryHungDaemon(daemonProc, bootDaemonRetried)) {
    bootDaemonRetried = true;
    const waited = Math.round(STARTUP_TIMEOUT_MS / 1000);
    if (restartDaemonFromShell(`once by itself: it did not answer within ${waited} s while still running`)) {
      daemonGate = await waitForDaemon(STARTUP_TIMEOUT_MS, GATE_POLL_MS).then(
        (value) => ({ status: "fulfilled", value }),
        (reason) => ({ status: "rejected", reason })
      );
    }
  }
  try {
    if (daemonGate.status === "rejected") throw daemonGate.reason;
  } catch (err) {
    discardPrewarmedMainWindow();
    // A failed health gate on a DAMAGED install (e.g. files were still being
    // extracted when the pre-spawn check ran) routes to repair, not the
    // generic port-conflict message.
    const integrityResult = verifyInstallIntegrity();
    if (!integrityResult.ok) {
      handleCorruptInstall(integrityResult);
      return;
    }
    // v1.358.0 (G30): the window title a person reads says the program's
    // name, never the code's "daemon" (VOCABULARY.md).
    handleStartupFailure(
      "Iron Jarvis did not start",
      (err && err.message) || "no details",
      pendingUpdate,
      {
        label: "daemon",
        exitCode: daemonProc ? daemonProc.exitCode : null,
        gateError: (err && err.message) || "",
        port: DAEMON_PORT,
        timeoutS: Math.round(STARTUP_TIMEOUT_MS / 1000),
      }
    );
    return;
  }
  try {
    // Already probed ABOVE, concurrently with the daemon (v1.250.0, S-01) —
    // re-awaiting here would reinstate the serial wait this change removes.
    if (dashboardGate.status === "rejected") throw dashboardGate.reason;
  } catch (err) {
    const integrityResult = verifyInstallIntegrity();
    if (!integrityResult.ok) {
      handleCorruptInstall(integrityResult);
      return;
    }
    handleStartupFailure(
      "Iron Jarvis — dashboard did not start",
      (err && err.message) ||
        (IS_PACKAGED ? "no details" : "the dashboard may not have been built yet (pnpm build)"),
      pendingUpdate,
      {
        label: "dashboard",
        exitCode: dashboardProc ? dashboardProc.exitCode : null,
        gateError: (err && err.message) || "",
        port: DASHBOARD_PORT,
        timeoutS: Math.round(STARTUP_TIMEOUT_MS / 1000),
      }
    );
    return;
  }

  // C3-C8: record daemon-pid.json only after readiness passes (never clobbering
  // an existing live adopted daemon on exit 75).
  recordReadyLinuxDaemonPid();
  clearUpdatePending(); // a clean, healthy boot means the current version is good
  bootComplete = true;
  // showWindowWhenReady: a second launch arrived DURING this boot with no
  // window and no splash to focus (the --hidden case) — that launch was the
  // user asking for the app, so open it now rather than staying invisible.
  if (START_HIDDEN && !showWindowWhenReady) {
    discardPrewarmedMainWindow();
    // Login boot: stay in the tray — the window is created on demand (tray
    // click / hotkey / second launch). Close the splash if one exists.
    if (loadingWin && !loadingWin.isDestroyed()) loadingWin.close();
    loadingWin = null;
  } else {
    createMainWindow();
  }
  showWindowWhenReady = false;
  installDaemonWatchdog(); // v1.226.0: a daemon that is up but not answering gets restarted
  installAskWatcher(); // v1.249.0 (R-03): waiting jobs reach a closed window
  maybeOfferStartWithWindows(); // v1.249.0 (R-04); v1.310.0: a day after the first launch
  checkForUpdates();
  // Long-lived tray apps must keep looking for updates, not just at boot.
  setInterval(checkForUpdates, UPDATE_RECHECK_MS);
  installDaemonEvents(); // S1: one /events WS to event-drive idle tray/task/power watchers
  installKeepAwake(); // v1.391.0: no sleep while work runs (Settings › System)
  installDesktopTaskWatcher(); // 35-c: a recorded task's Stop control, window or not
  installDesktopSwitches(); // v1.438.0: Start with Windows / keep running, from settings
  installTalkKey(); // 37-b: the talk key, only once the user said yes in settings
  installVoiceSwitches(); // 37-c: Hold to talk and "Hey Jarvis", both off until turned on
  refreshLinuxAutostart(); // Linux: an entry that is on names the file as it is now
}

// The last lines a child wrote, for the failure classifier (v1.249.0, R-06).
// Best-effort: no log, no tail, and the classifier simply has less to go on.
function readLogTail(label, maxBytes = 16 * 1024) {
  try {
    const file = path.join(userDataDir || "", "logs", `${label}.log`);
    const stat = fs.statSync(file);
    const length = Math.min(stat.size, maxBytes);
    const fd = fs.openSync(file, "r");
    try {
      const buf = Buffer.alloc(length);
      fs.readSync(fd, buf, 0, length, Math.max(0, stat.size - length));
      return buf.toString("utf8");
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return "";
  }
}

// WHY it did not start, in words the user can act on (v1.249.0, R-06). Every
// failure used to read "another program is already using port 8787" — including
// a locked database and a failed data upgrade — and then the app quit. Pure:
// the dialog and its test read the same sentences.
function classifyStartupFailure(context) {
  const c = context || {};
  const label = c.label === "dashboard" ? "dashboard" : "daemon";
  const service = label === "dashboard" ? "The Iron Jarvis dashboard" : "The Iron Jarvis service";
  const port = c.port || DAEMON_PORT;
  const seconds = c.timeoutS || Math.round(STARTUP_TIMEOUT_MS / 1000);
  const hay = `${String(c.logTail || "")}\n${String(c.gateError || "")}`;
  const has = (re) => re.test(hay);
  // 10048 is the Windows socket code; uvicorn prints it as "[Errno 10048]"
  // there and as EADDRINUSE elsewhere, so match the NUMBER, not one wording.
  if (has(/in use by another program|EADDRINUSE|address already in use|10048|only one usage of each socket address/i)) {
    return {
      cause: "port",
      message: `Another program is using the connection ${service.toLowerCase()} needs.`,
      detail:
        `Port ${port} is taken — often a second copy of Iron Jarvis, or a development server. ` +
        "Close it and press Retry.",
    };
  }
  if (has(/database is locked|database table is locked/i)) {
    return {
      cause: "db-locked",
      message: "Iron Jarvis's database is locked by another program.",
      detail:
        "Usually a second copy of Iron Jarvis, or a backup/sync tool (OneDrive, antivirus) " +
        "holding the file. Close it and press Retry. Your data is untouched.",
    };
  }
  if (has(/no such column|no such table|alembic|migration failed|OperationalError/i)) {
    return {
      cause: "upgrade",
      message: "The step that updates your saved data for this version did not finish.",
      detail:
        "Nothing has been deleted. Press Retry. If it fails again, go back to the version " +
        "you had: " + releasesHow(RELEASES_PREVIOUS_HOW) + " " + DATA_STAYS,
    };
  }
  if (has(/ENOENT|EACCES|EPERM|not recognized as an internal|cannot find the (file|path)/i)) {
    return {
      cause: "missing",
      message: `${service} could not be started.`,
      detail:
        "Its program file is missing or was blocked — antivirus software sometimes quarantines " +
        "it. Press Retry; if it fails again, reinstall Iron Jarvis.",
    };
  }
  if (has(/Traceback \(most recent call last\)/) || (typeof c.exitCode === "number" && c.exitCode !== 0)) {
    return {
      cause: "crash",
      message: `${service} stopped with an error while starting.`,
      detail: "Press Retry. If it happens again, Open logs shows what went wrong.",
    };
  }
  return {
    cause: "timeout",
    message: `${service} did not answer within ${seconds} seconds.`,
    detail: "Your PC may still be busy starting up. Press Retry.",
  };
}

// v1.450.0 (Wave D, item 39): the line under every startup dialog's cause.
const STARTUP_LOG_LINE = "The technical details are in the logs (Open logs).";

// Shared startup-failure path. After a just-applied update that repeatedly fails
// to boot, offer a concrete recovery (reinstall the previous release) instead of
// looping on a generic error — electron-updater/NSIS keep no prior version.
// Otherwise (v1.249.0, R-06): name the likely cause and offer Retry / Open logs
// / Quit, instead of an error box that only ever quit.
function handleStartupFailure(title, message, pendingUpdate, context) {
  if (pendingUpdate && pendingUpdate.attempts >= 2) {
    // AN review: this branch's dialog shows no technical text either, so the
    // raw gate error is logged here too (it was logged on the other branch only).
    desktopLog("error", `[startup] ${title} (update ${pendingUpdate.version || "unknown"} not starting): ${(context && context.gateError) || message}`);
    const choice = dialog.showMessageBoxSync({
      type: "error",
      buttons: ["Open Releases page", "Quit"],
      defaultId: 0,
      title: "Iron Jarvis — update failed to start",
      message: `The update to version ${pendingUpdate.version || "(unknown)"} is not starting.`,
      detail:
        "Go back to the version you had, then open Iron Jarvis again. " +
        releasesHow(RELEASES_PREVIOUS_HOW) + " " + DATA_STAYS,
    });
    if (choice === 0) {
      shell.openExternal(RELEASES_PAGE);
    }
  } else {
    const info = classifyStartupFailure({
      label: (context && context.label) || "daemon",
      exitCode: context && context.exitCode,
      logTail: readLogTail((context && context.label) || "daemon"),
      gateError: (context && context.gateError) || message,
      port: context && context.port,
      timeoutS: context && context.timeoutS,
    });
    // v1.450.0 (Wave D, item 39): the raw gate error goes to the LOG (where
    // Open logs shows it), never into the dialog: the dialog says the cause
    // in one sentence and offers Open logs.
    desktopLog("error", `[startup] ${title} (${info.cause}): ${(context && context.gateError) || message}`);
    for (;;) {
      let choice = 2;
      try {
        choice = dialog.showMessageBoxSync({
          type: "error",
          buttons: ["Retry", "Open logs", "Quit"],
          defaultId: 0,
          cancelId: 2,
          noLink: true,
          title,
          message: info.message,
          detail: `${info.detail}\n\n${STARTUP_LOG_LINE}`,
        });
      } catch {
        choice = 2; // no dialog (no display?) — fall through to the quit below
      }
      if (choice === 1) {
        openLogsFolder(); // and ask again, so Retry stays one click away
        continue;
      }
      if (choice === 0) {
        isQuitting = true;
        if (typeof disarmUpdaterForRestart === "function") {
          disarmUpdaterForRestart();
        } else {
          if (typeof _restartingApp !== "undefined") _restartingApp = true;
          if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
          try {
            if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
              _autoUpdater.autoInstallOnAppQuit = false;
            }
          } catch {
            /* updater gone */
          }
        }
        shutdown();
        app.relaunch();
        app.exit(0);
        return;
      }
      break;
    }
  }
  isQuitting = true;
  if (typeof disarmUpdaterForRestart === "function") {
    disarmUpdaterForRestart();
  } else {
    if (typeof _restartingApp !== "undefined") _restartingApp = true;
    if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
    try {
      if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
        _autoUpdater.autoInstallOnAppQuit = false;
      }
    } catch {
      /* updater gone */
    }
  }
  shutdown();
  app.quit();
}

// --- Global hotkey -------------------------------------------------------

/** "CommandOrControl+Alt+J" -> "Ctrl+Alt+J" (Cmd on macOS): the label a user presses. */
function accelLabel(accel) {
  if (!accel) return null;
  return String(accel).replace("CommandOrControl", process.platform === "darwin" ? "Cmd" : "Ctrl");
}

/** A supervised service as the window may see it (v1.312.0): numbers and flags
 *  read off the ladder's record — never a path, a log line or a pid.
 *  `restarts` is the ladder counter, which is NOT cleared while the child
 *  stays up — so the page may only say "restart attempt N" when `restarting`
 *  is true: a backoff is pending, or the child it spawned is still inside its
 *  boot allowance (the same STARTUP_TIMEOUT_MS the watchdog grants). Once
 *  capped, `cappedCrashes`/`cappedWindowMin` are the toast's own numbers. */
function serviceState(label) {
  const rec = _services[label];
  if (!rec) {
    return {
      capped: false, restarts: 0, lastExit: null, damaged: false,
      restarting: false, cappedCrashes: null, cappedWindowMin: null, stalled: false,
    };
  }
  const child = label === "daemon" ? daemonProc : dashboardProc;
  const alive = !!child && child.exitCode === null && child.signalCode === null;
  // `stalled` (wave 4 review): up, not answering, and the watchdog's breaker
  // has stopped killing it. Only the daemon has a watchdog.
  const stalled = label === "daemon" && !!rec.stalled && alive;
  // A capped, damaged or stalled service is, by definition, not being
  // restarted (and the check short-circuits before reading the clock).
  const restarting =
    !rec.capped &&
    !rec.damaged &&
    !stalled &&
    (!!rec.restartTimer || (alive && Date.now() - (rec.lastStart || 0) < STARTUP_TIMEOUT_MS));
  return {
    capped: !!rec.capped,
    restarts: rec.restarts || 0,
    lastExit: rec.lastExit === undefined ? null : rec.lastExit,
    damaged: !!rec.damaged,
    restarting,
    cappedCrashes: rec.capped && typeof rec.cappedCrashes === "number" ? rec.cappedCrashes : null,
    cappedWindowMin: rec.capped && typeof rec.cappedWindowMin === "number" ? rec.cappedWindowMin : null,
    stalled,
  };
}

function quickAskShortcutLabel() {
  return accelLabel(hotkeyState.spotlight) || accelLabel(SPOTLIGHT_HOTKEY);
}

/** What the dashboard is told (`shell:getState`): labels, never the internal accelerator strings. */
function shellState() {
  return {
    platform: process.platform,
    hotkeys: {
      window: accelLabel(hotkeyState.window),
      spotlight: accelLabel(hotkeyState.spotlight),
      // 37-b: the talk key while it is really held, else null.
      talk: accelLabel(hotkeyState.talk),
    },
    quickAskShortcut:
      typeof quickAskShortcutLabel === "function"
        ? quickAskShortcutLabel()
        : accelLabel(hotkeyState.spotlight) || accelLabel(SPOTLIGHT_HOTKEY),
    // The preferred keys, so a page can say WHICH one was taken. 37-b: the
    // talk key's is the one the user picked (null when off or not set).
    preferred: { window: accelLabel(HOTKEY), spotlight: accelLabel(SPOTLIGHT_HOTKEY), talk: accelLabel(hotkeyState.talkWanted) },
    // 37-b: the talk key's setting as the shell read it: "off", a key, or
    // null (never answered: the page offers it once), and whether another
    // program holds the key picked.
    talkKey: { choice: hotkeyState.talkChoice ?? null, taken: hotkeyState.talkTaken === true },
    // 37-c: Hold to talk (on, its hook live, why not) and "Hey Jarvis" (on,
    // really listening, why not) as this shell holds them.
    ...voiceSwitchState(),
    // v1.312.0: what the supervisor knows about the daemon, so the offline
    // banner can tell "restarting (attempt N)" from "stopped after N crashes".
    services: { daemon: serviceState("daemon") },
  };
}

/** Try each accelerator in order; return the first one that registered, else null. */
function registerLadder(ladder, handler) {
  for (const accel of ladder) {
    try {
      if (globalShortcut.register(accel, handler)) return accel;
      desktopLog("warn", `[hotkey] ${accel} registration failed (taken by another app?)`);
    } catch (err) {
      desktopLog("error", `[hotkey] ${accel} registration error:`, err && err.message);
    }
  }
  return null;
}

let _hotkeyNotified = false;
function registerHotkey() {
  const before = { window: hotkeyState.window, spotlight: hotkeyState.spotlight };
  // The Spotlight quick-task overlay — best-effort; a taken combo just no-ops
  // (the tray "Quick task…" item + the in-app UI still work).
  if (!hotkeyState.spotlight) {
    hotkeyState.spotlight = registerLadder(SPOTLIGHT_LADDER, () => toggleSpotlight());
  }
  if (!hotkeyState.window) {
    hotkeyState.window = registerLadder(HOTKEY_LADDER, () => showMainWindow());
    if (hotkeyState.window && hotkeyState.window !== HOTKEY) {
      desktopLog("warn", `[hotkey] ${HOTKEY} is taken — using ${hotkeyState.window} instead`);
    }
    if (!hotkeyState.window && !_hotkeyNotified) {
      _hotkeyNotified = true; // once per process, not once per 30-min retry
      desktopLog("warn", `[hotkey] no window hotkey could be registered (${HOTKEY_LADDER.join(", ")} all taken)`);
      // Tell the user instead of failing silently — the hotkey is a primary way
      // back to a window that closes to the tray.
      try {
        new Notification({
          title: "Iron Jarvis",
          body: `The global hotkeys ${HOTKEY_LADDER.map(accelLabel).join(" and ")} are taken by other apps — use the tray icon to open Iron Jarvis.`,
        }).show();
      } catch {
        /* notifications unavailable */
      }
    }
  }
  if (before.window !== hotkeyState.window || before.spotlight !== hotkeyState.spotlight) {
    desktopLog("warn", `[hotkey] window=${hotkeyState.window || "none"} spotlight=${hotkeyState.spotlight || "none"}`);
    try {
      refreshMenus(); // the tray label + app-menu accelerator read hotkeyState
    } catch {
      /* menus not built yet */
    }
  }
  return hotkeyState;
}

// A key another app held at boot may be free later (that app quit, or the
// user changed its binding): retry every 30 min and whenever a window of ours
// takes focus, but only while a rung is still null — never re-register a key
// we already hold.
let _hotkeyRetryTimer = null;
function installHotkeyRetry() {
  if (_hotkeyRetryTimer) return;
  const retry = () => {
    if (!hotkeyState.window || !hotkeyState.spotlight) registerHotkey();
  };
  _hotkeyRetryTimer = setInterval(retry, HOTKEY_RETRY_MS);
  if (_hotkeyRetryTimer && typeof _hotkeyRetryTimer.unref === "function") _hotkeyRetryTimer.unref();
  app.on("browser-window-focus", retry);
}

// --- Renderer watchdog (v1.130.0) ----------------------------------------
// The daemon and dashboard children have a crash supervisor; until now the
// RENDERER — the process the user actually looks at — had nothing. A wedged
// or dead renderer left a frozen window forever (the 2026-08-03 incident).
// Three layers fix that:
//   detect   'unresponsive' (Chromium's own hang signal) + a main->preload
//            heartbeat that catches soft freezes Chromium never flags.
//   recover  kill the hung renderer; 'render-process-gone' reloads it. The
//            dashboard is stateless-by-design (all state in the daemon), so a
//            reload is a ~3s blip, not data loss. A breaker stops reload
//            storms and levels with the user instead.
//   learn    every incident goes to logs/renderer.log AND the daemon's event
//            log (desktop.incident) so the NEXT freeze arrives with evidence.

const WATCHDOG_PING_MS = 5000;
const WATCHDOG_MISSED_LIMIT = 3; // ≥15s of a blocked renderer thread = frozen
const RECOVERY_WINDOW_MS = 5 * 60 * 1000;
const RECOVERY_MAX_IN_WINDOW = 3;
const FORCE_CRASH_GRACE_MS = 15000;

let _wdMissed = 0;
let _wdTimer = null;
let _wdRecoveries = []; // timestamps of recent auto-recoveries (breaker)
let _wdUnresponsiveTimer = null;
let _wdExhaustedOpen = false; // prevents stacking duplicate warning dialogs every 15s while open
let _wdAutoHealPaused = false; // honours "auto-heal paused" after "Not now" until the window answers again
let _wdRendererGen = 0; // monotonic renderer generation token across crashes/reloads
let _wdOpSeq = 0; // monotonic recovery operation id
let _wdActiveRecovery = null; // single-flight active recovery operation bound to targetGen
const _popoutPauseResetters = new Set(); // per-popout pause reset callbacks for reloadUI()

function isAutoRecoveryAuthorized() {
  return !(
    (typeof _wdExhaustedOpen !== "undefined" && _wdExhaustedOpen) ||
    (typeof _wdAutoHealPaused !== "undefined" && _wdAutoHealPaused)
  );
}

function activeWatchdogRecovery(now = Date.now()) {
  if (typeof _wdActiveRecovery === "undefined" || !_wdActiveRecovery) return null;
  if (now > _wdActiveRecovery.deadlineAt) {
    if (_wdActiveRecovery.reloadTimer) clearTimeout(_wdActiveRecovery.reloadTimer);
    _wdActiveRecovery = null;
    return null;
  }
  return _wdActiveRecovery;
}

function clearWatchdogRecovery() {
  if (typeof _wdActiveRecovery !== "undefined" && _wdActiveRecovery) {
    if (_wdActiveRecovery.reloadTimer) clearTimeout(_wdActiveRecovery.reloadTimer);
    _wdActiveRecovery = null;
  }
}

function rendererLog(line) {
  const stamp = new Date().toISOString();
  fileLogger("renderer")(`${stamp} ${redactSecrets(line, authToken ? [authToken] : [])}\n`);
}

// Fire-and-forget incident record into the daemon's event log — makes freezes
// first-class, queryable events (SELECT .. FROM eventrecord WHERE type LIKE
// 'desktop.%'). Must never throw and never block recovery.
function reportIncident(kind, detail) {
  rendererLog(`[incident] ${kind}: ${detail}`);
  try {
    fetch(`http://127.0.0.1:${DAEMON_PORT}/system/incident`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
      },
      body: JSON.stringify({ kind, detail: String(detail || "") }),
    }).catch(() => {});
  } catch {
    /* daemon down — renderer.log still has it */
  }
}

// The breaker: recovery is only a cure if it converges. A renderer that dies
// 3+ times in 5 minutes has a systemic cause (GPU driver, bad state) — stop
// the reload loop and tell the user what to try, honestly.
function recoveryAllowed() {
  const now = Date.now();
  _wdRecoveries = _wdRecoveries.filter((t) => now - t < RECOVERY_WINDOW_MS);
  return _wdRecoveries.length < RECOVERY_MAX_IN_WINDOW;
}

// v1.450.0 (Wave D, item 39): what the notice says after the window was
// reloaded — in words, never Chromium's reason code ("oom", "crashed",
// "unresponsive"), which goes to renderer.log. v1.455.0 (Wave F, item 17):
// no reload says "Nothing was lost". The chat saves a half-typed message on
// `pagehide` / unmount, which a renderer that ran out of memory never runs,
// and this process cannot know whether a draft was saved — so every reload
// says what IS kept and that typing may need doing again.
// (Self-contained: the tests lift this function alone and run it under node.)
function recoveredWords(reason) {
  const kept = "Your chats and settings are kept; anything you were typing may need typing again.";
  if (reason === "oom") return `The window ran out of memory and was reloaded. ${kept}`;
  return `The window stopped working and was reloaded. ${kept}`;
}

function notifyRecovered(reason) {
  rendererLog(`[watchdog] reloaded the window (${reason})`);
  try {
    new Notification({
      title: "Iron Jarvis",
      body: recoveredWords(reason),
    }).show();
  } catch {
    /* notifications unavailable */
  }
}

function recoveryExhausted(targetWin, opts) {
  const customPaused = Boolean(opts && opts.paused === true);
  const hasCustomPause = Boolean(opts && typeof opts.onPause === "function");
  if (
    (typeof _wdExhaustedOpen !== "undefined" && _wdExhaustedOpen) ||
    customPaused ||
    (!hasCustomPause && typeof _wdAutoHealPaused !== "undefined" && _wdAutoHealPaused)
  ) {
    return;
  }
  reportIncident("recovery-exhausted", "renderer failed repeatedly; auto-heal paused");
  const parentWin =
    targetWin && !targetWin.isDestroyed()
      ? targetWin
      : typeof mainWin !== "undefined" && mainWin && !mainWin.isDestroyed()
        ? mainWin
        : null;
  if (!parentWin) return;
  if (typeof _wdExhaustedOpen !== "undefined") _wdExhaustedOpen = true;
  dialog
    .showMessageBox(parentWin, {
      type: "warning",
      buttons: ["Restart Iron Jarvis", "Turn off hardware acceleration + restart", "Not now"],
      defaultId: 0,
      cancelId: 2,
      noLink: true,
      title: "Iron Jarvis — the window keeps failing",
      message: "The app window has stopped responding several times in a row.",
      detail:
        "A full restart usually clears this. If it keeps happening, turning off " +
        "hardware acceleration works around GPU-driver problems (the most common " +
        "cause). Your data is safe either way.",
    })
    .then(({ response }) => {
      if (typeof _wdExhaustedOpen !== "undefined") _wdExhaustedOpen = false;
      if (response === 1) writeDesktopSetting("disableHardwareAcceleration", true);
      if (response === 0 || response === 1) {
        isQuitting = true;
        // Persistently disarm install-on-quit before relaunching so async updater
        // callbacks cannot rearm NSIS extraction during shutdown or relaunch.
        if (typeof disarmUpdaterForRestart === "function") {
          disarmUpdaterForRestart();
        } else {
          if (typeof _restartingApp !== "undefined") _restartingApp = true;
          if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
          try {
            if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
              _autoUpdater.autoInstallOnAppQuit = false;
            }
          } catch {
            /* updater gone */
          }
        }
        app.relaunch();
        app.quit();
      } else if (hasCustomPause) {
        opts.onPause();
      } else if (typeof _wdAutoHealPaused !== "undefined") {
        _wdAutoHealPaused = true;
      }
    })
    .catch(() => {
      if (typeof _wdExhaustedOpen !== "undefined") _wdExhaustedOpen = false;
    });
}

// Recover from a HUNG (still-alive) renderer: kill it so 'render-process-gone'
// runs the one shared reload path. Single-flight and guarded by the breaker.
function recoverRenderer(reason) {
  if (!mainWin || mainWin.isDestroyed()) return;
  if (
    (typeof shuttingDown !== "undefined" && shuttingDown) ||
    (typeof isQuitting !== "undefined" && isQuitting)
  ) {
    return;
  }
  if (
    typeof isAutoRecoveryAuthorized === "function"
      ? !isAutoRecoveryAuthorized()
      : (typeof _wdExhaustedOpen !== "undefined" && _wdExhaustedOpen) ||
        (typeof _wdAutoHealPaused !== "undefined" && _wdAutoHealPaused)
  ) {
    return;
  }
  const now = Date.now();
  if (typeof activeWatchdogRecovery === "function" && activeWatchdogRecovery(now)) {
    return;
  }
  if (typeof _wdUnresponsiveTimer !== "undefined" && _wdUnresponsiveTimer) {
    clearTimeout(_wdUnresponsiveTimer);
    _wdUnresponsiveTimer = null;
  }
  if (typeof _wdMissed !== "undefined") _wdMissed = 0;
  if (!recoveryAllowed()) {
    recoveryExhausted();
    return;
  }
  const wc = mainWin.webContents;
  const grace = typeof FORCE_CRASH_GRACE_MS === "number" ? FORCE_CRASH_GRACE_MS : 15000;
  let targetPid = 0;
  try {
    if (wc && typeof wc.getOSProcessId === "function") targetPid = Number(wc.getOSProcessId()) || 0;
  } catch {
    targetPid = 0;
  }
  _wdRecoveries.push(now);
  reportIncident("renderer-frozen", reason);
  if (typeof _wdActiveRecovery !== "undefined") {
    _wdOpSeq = (typeof _wdOpSeq === "number" ? _wdOpSeq : 0) + 1;
    _wdActiveRecovery = {
      opId: _wdOpSeq,
      reason,
      targetGen: typeof _wdRendererGen === "number" ? _wdRendererGen : 0,
      targetPid,
      phase: "terminating",
      startedAt: now,
      deadlineAt: now + grace,
      reloadTimer: null,
    };
  }
  try {
    wc.forcefullyCrashRenderer();
  } catch (err) {
    if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
    _wdRecoveries.pop();
    rendererLog(`[watchdog] forcefullyCrashRenderer failed: ${err && err.message}`);
    return;
  }
  notifyRecovered(reason);
}

// Heartbeat pong — registered ONCE (createMainWindow can run many times as the
// window is destroyed/rebuilt on hide-to-tray).
let _wdPongInstalled = false;
function installWatchdogPong() {
  if (_wdPongInstalled) return;
  _wdPongInstalled = true;
  ipcMain.on("watchdog:pong", (event) => {
    if (
      event &&
      event.sender &&
      typeof mainWin !== "undefined" &&
      mainWin &&
      !mainWin.isDestroyed() &&
      mainWin.webContents &&
      event.sender !== mainWin.webContents
    ) {
      return;
    }
    _wdMissed = 0;
    if (typeof _wdAutoHealPaused !== "undefined") _wdAutoHealPaused = false;
  });
}

function installRendererWatchdog(win) {
  installWatchdogPong();
  const wc = win.webContents;
  if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
  if (typeof _wdAutoHealPaused !== "undefined") _wdAutoHealPaused = false;
  if (typeof _wdRendererGen !== "undefined") _wdRendererGen += 1;
  try {
    if (wc && typeof wc.getOSProcessId === "function") {
      const initPid = Number(wc.getOSProcessId()) || 0;
      if (initPid > 0) wc._ijLastWatchdogPid = initPid;
    }
  } catch {
    /* optional on stand-in webContents */
  }
  // C3-C10: pause renderer watchdog ticks & unresponsive recovery while the
  // system is suspended or inside the post-resume grace window.
  const isPowerPaused = () =>
    (typeof _systemSuspended !== "undefined" && _systemSuspended) ||
    (typeof _resumeGraceUntil !== "undefined" && Date.now() < _resumeGraceUntil);
  const recoveryAuthorized = () =>
    typeof isAutoRecoveryAuthorized === "function"
      ? isAutoRecoveryAuthorized()
      : !(
          (typeof _wdExhaustedOpen !== "undefined" && _wdExhaustedOpen) ||
          (typeof _wdAutoHealPaused !== "undefined" && _wdAutoHealPaused)
        );
  const hasInFlightRecovery = (now = Date.now()) =>
    typeof activeWatchdogRecovery === "function"
      ? Boolean(activeWatchdogRecovery(now))
      : Boolean(
          typeof _wdActiveRecovery !== "undefined" &&
            _wdActiveRecovery &&
            now <= _wdActiveRecovery.deadlineAt
        );

  // Chromium's own hang detector. Give it a short grace ('responsive' often
  // follows a momentary stall, e.g. the OS paging under memory pressure) —
  // only a hang that OUTLIVES the grace gets recovered.
  wc.on("unresponsive", () => {
    if (isPowerPaused()) {
      rendererLog("[watchdog] renderer reported unresponsive during suspend/resume grace — ignoring");
      if (_wdUnresponsiveTimer) {
        clearTimeout(_wdUnresponsiveTimer);
        _wdUnresponsiveTimer = null;
      }
      return;
    }
    if (hasInFlightRecovery() || !recoveryAuthorized()) {
      return;
    }
    rendererLog("[watchdog] renderer reported unresponsive");
    if (_wdUnresponsiveTimer) clearTimeout(_wdUnresponsiveTimer);
    _wdUnresponsiveTimer = setTimeout(() => {
      _wdUnresponsiveTimer = null;
      if (isPowerPaused() || hasInFlightRecovery() || !recoveryAuthorized()) return;
      recoverRenderer("unresponsive");
    }, 5000);
  });
  wc.on("responsive", () => {
    rendererLog("[watchdog] renderer responsive again");
    if (_wdUnresponsiveTimer) {
      clearTimeout(_wdUnresponsiveTimer);
      _wdUnresponsiveTimer = null;
    }
  });

  // The one shared recovery path: any renderer death that isn't an intentional
  // teardown reloads the window in place. Covers forcefullyCrashRenderer
  // (watchdog), real crashes, external kills, and OOM kills.
  wc.on("render-process-gone", (_event, details) => {
    if (_wdUnresponsiveTimer) {
      clearTimeout(_wdUnresponsiveTimer);
      _wdUnresponsiveTimer = null;
    }
    _wdMissed = 0;
    const deadGen = typeof _wdRendererGen === "number" ? _wdRendererGen : 0;
    if (typeof _wdRendererGen !== "undefined") _wdRendererGen = deadGen + 1;
    const why = `${details.reason} (exit ${details.exitCode})`;
    if (details.reason === "clean-exit" || shuttingDown || isQuitting) {
      if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
      rendererLog(`[watchdog] renderer gone: ${why} — intentional, no action`);
      return;
    }
    reportIncident("renderer-gone", why);
    // Attribute intentional termination strictly to an active watchdog recovery
    // operation targeting THIS renderer generation (never blanket `reason === "killed"`,
    // which would let unexpected external kills bypass the breaker forever, and
    // never carrying credit across to the next reloaded renderer generation).
    const now = Date.now();
    const op = typeof activeWatchdogRecovery === "function" ? activeWatchdogRecovery(now) : null;
    let pidMatches = true;
    if (op && op.targetPid > 0 && typeof wc.getOSProcessId === "function") {
      try {
        const curPid = Number(wc.getOSProcessId()) || 0;
        if (curPid > 0 && curPid !== op.targetPid) pidMatches = false;
      } catch {
        /* dead webContents may return 0 or throw */
      }
    }
    const ownWatchdogKill = Boolean(
      op && op.phase === "terminating" && op.targetGen === deadGen && pidMatches
    );
    if (!ownWatchdogKill) {
      if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
      if (!recoveryAuthorized()) {
        return;
      }
      if (!recoveryAllowed()) {
        recoveryExhausted();
        return;
      }
      _wdRecoveries.push(now);
      notifyRecovered(details.reason);
    }
    const reloadOp =
      ownWatchdogKill && op
        ? op
        : {
            opId: typeof _wdOpSeq === "number" ? (_wdOpSeq += 1) : 0,
            reason: details.reason,
            targetGen: typeof _wdRendererGen === "number" ? _wdRendererGen : 0,
            targetPid: 0,
            phase: "reloading",
            startedAt: now,
            deadlineAt: now + 5000,
            reloadTimer: null,
          };
    reloadOp.phase = "reloading";
    reloadOp.deadlineAt = now + 5000;
    if (reloadOp.reloadTimer) clearTimeout(reloadOp.reloadTimer);
    if (typeof _wdActiveRecovery !== "undefined") _wdActiveRecovery = reloadOp;
    reloadOp.reloadTimer = setTimeout(() => {
      if (typeof _wdActiveRecovery !== "undefined" && _wdActiveRecovery === reloadOp) {
        _wdActiveRecovery = null;
      }
      _wdMissed = 0;
      try {
        if (mainWin && !mainWin.isDestroyed()) mainWin.webContents.reload();
      } catch (err) {
        rendererLog(`[watchdog] reload after crash failed: ${err && err.message}`);
      }
    }, 250);
  });

  // Renderer console errors -> logs/renderer.log. This is the observability
  // this incident lacked: until now the UI's errors were written NOWHERE.
  // (Supports both the legacy positional and the newer event-object shapes.)
  wc.on("console-message", (eventOrLegacy, level, message) => {
    try {
      const isNew = eventOrLegacy && typeof eventOrLegacy.level === "string";
      const lvl = isNew ? eventOrLegacy.level : level;
      const text = isNew ? eventOrLegacy.message : message;
      if (lvl === "error" || lvl === 3) rendererLog(`[console] ${text}`);
    } catch {
      /* logging must never break the app */
    }
  });

  // Heartbeat: catches soft freezes 'unresponsive' never fires for (input
  // dead but compositor alive). Only enforced while the window is visible —
  // a hidden/minimized window may be throttled and must not false-positive.
  // Health monitoring (ping -> pong) stays active even when automatic recovery
  // is paused so responsiveness can be detected without unauthorized recovery.
  if (_wdTimer) clearInterval(_wdTimer);
  _wdMissed = 0;
  _wdTimer = setInterval(() => {
    if (!mainWin || mainWin.isDestroyed()) return;
    if (isPowerPaused()) {
      _wdMissed = 0;
      return;
    }
    if (!mainWin.isVisible() || mainWin.isMinimized()) {
      _wdMissed = 0;
      return;
    }
    if (wc.isLoading() || hasInFlightRecovery()) {
      _wdMissed = 0; // navigation/reload or single-flight recovery in flight
      return;
    }
    if (typeof _wdRendererGen !== "undefined" && typeof wc.getOSProcessId === "function") {
      try {
        const livePid = Number(wc.getOSProcessId()) || 0;
        if (livePid > 0 && wc._ijLastWatchdogPid && wc._ijLastWatchdogPid !== livePid) {
          _wdRendererGen += 1;
        }
        if (livePid > 0) wc._ijLastWatchdogPid = livePid;
      } catch {
        /* optional on stand-in webContents */
      }
    }
    if (_wdMissed <= WATCHDOG_MISSED_LIMIT) _wdMissed += 1;
    if (_wdMissed > WATCHDOG_MISSED_LIMIT && recoveryAuthorized()) {
      _wdMissed = 0;
      recoverRenderer("heartbeat");
      return;
    }
    try {
      wc.send("watchdog:ping");
    } catch {
      /* webContents mid-teardown */
    }
  }, WATCHDOG_PING_MS);

  win.on("closed", () => {
    if (_wdTimer) clearInterval(_wdTimer);
    _wdTimer = null;
    if (_wdUnresponsiveTimer) clearTimeout(_wdUnresponsiveTimer);
    _wdUnresponsiveTimer = null;
    if (typeof _wdAutoHealPaused !== "undefined") _wdAutoHealPaused = false;
    if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
  });
}

// Always-available escape hatch (tray + Ctrl+R): reload just the UI. All
// state lives in the daemon, so this is always safe.
function reloadUI() {
  if (typeof _wdAutoHealPaused !== "undefined") _wdAutoHealPaused = false;
  if (typeof _popoutPauseResetters !== "undefined" && _popoutPauseResetters) {
    for (const reset of _popoutPauseResetters) {
      try {
        reset();
      } catch {
        /* ignore */
      }
    }
  }
  if (typeof clearWatchdogRecovery === "function") clearWatchdogRecovery();
  _wdMissed = 0;
  if (mainWin && !mainWin.isDestroyed()) {
    try {
      mainWin.webContents.reloadIgnoringCache();
      return;
    } catch {
      /* fall through to a rebuild */
    }
  }
  showMainWindow();
}

// --- GPU-crash fallback (v1.130.0) ----------------------------------------
// Repeated GPU-process deaths are the classic driver-vs-Chromium fight and a
// prime suspect for compositor freezes. After 2 in one session, offer a
// relaunch with hardware acceleration off — persisted, reversible in the tray.

let _gpuCrashes = 0;
let _gpuPromptShown = false;

function installGpuFallback() {
  app.on("child-process-gone", (_event, details) => {
    if (!details || details.type !== "GPU") return;
    if (details.reason === "clean-exit") return;
    _gpuCrashes += 1;
    reportIncident("gpu-process-gone", `${details.reason} (#${_gpuCrashes} this session)`);
    if (_gpuCrashes < 2 || _gpuPromptShown || hwAccelDisabled) return;
    _gpuPromptShown = true;
    dialog
      .showMessageBox({
        type: "warning",
        buttons: ["Restart without hardware acceleration", "Not now"],
        defaultId: 0,
        cancelId: 1,
        noLink: true,
        title: "Iron Jarvis — graphics driver trouble",
        message: "The graphics process has crashed twice this session.",
        detail:
          "This is almost always a GPU-driver issue. Running without hardware " +
          "acceleration avoids it (slightly higher CPU use; you can turn it back " +
          "on any time from the tray menu).",
      })
      .then(({ response }) => {
        if (response === 0) {
          writeDesktopSetting("disableHardwareAcceleration", true);
          isQuitting = true;
          if (typeof disarmUpdaterForRestart === "function") {
            disarmUpdaterForRestart();
          } else {
            if (typeof _restartingApp !== "undefined") _restartingApp = true;
            if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
            try {
              if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
                _autoUpdater.autoInstallOnAppQuit = false;
              }
            } catch {
              /* updater gone */
            }
          }
          app.relaunch();
          app.quit();
        }
      })
      .catch(() => {});
  });
}

// --- App lifecycle -------------------------------------------------------

// Hardware-acceleration opt-out must apply BEFORE app ready — read the
// persisted flag early (userDataDir isn't set yet; derive the path directly).
let hwAccelDisabled = false;
try {
  const early = JSON.parse(
    fs.readFileSync(path.join(app.getPath("userData"), "desktop-settings.json"), "utf8")
  );
  if (early && early.disableHardwareAcceleration === true) {
    app.disableHardwareAcceleration();
    hwAccelDisabled = true;
  }
} catch {
  /* no settings yet — hardware acceleration stays on (the default) */
}

function setHwAccelPref(disabled) {
  writeDesktopSetting("disableHardwareAcceleration", !!disabled);
  dialog
    .showMessageBox({
      type: "question",
      buttons: ["Restart now", "Later"],
      defaultId: 0,
      cancelId: 1,
      noLink: true,
      title: "Iron Jarvis",
      message: "Restart to apply the graphics change?",
      detail: "The hardware-acceleration setting takes effect on the next launch.",
    })
    .then(({ response }) => {
      if (response === 0) {
        isQuitting = true;
        if (typeof disarmUpdaterForRestart === "function") {
          disarmUpdaterForRestart();
        } else {
          if (typeof _restartingApp !== "undefined") _restartingApp = true;
          if (typeof pendingUpdateInfo !== "undefined") pendingUpdateInfo = null;
          try {
            if (typeof _autoUpdater !== "undefined" && _autoUpdater) {
              _autoUpdater.autoInstallOnAppQuit = false;
            }
          } catch {
            /* updater gone */
          }
        }
        app.relaunch();
        app.quit();
      } else {
        refreshMenus();
      }
    })
    .catch(() => refreshMenus());
}

// --- ironjarvis:// (v1.264.0) --------------------------------------------
// The browser add-on's "Open Jarvis" button opens the dashboard in a BROWSER
// TAB, and a browser tab has no token: the user landed on "Daemon rejected
// your token" with every card empty. The dashboard's token banner now offers
// "Open in the Iron Jarvis app" — a link to `ironjarvis://<path>` — and this
// is the other end of it: the app owns the scheme, a launch with that URL
// (argv on Windows/Linux, `open-url` on macOS) focuses the window and shows
// that page. ONLY a dashboard path is honoured — never a host, never `..`.
const APP_PROTOCOL = "ironjarvis";
// No dots: dashboard paths never carry one, and `ironjarvis://evil.example.com/`
// must read as "not ours" rather than as a page named after a host.
const PROTOCOL_PATH_RX = /^\/[A-Za-z0-9/_\-?=&%]*$/;
let pendingProtocolPath = "";

/** The dashboard path an `ironjarvis://` URL names, or "" when it is not one
 *  of ours. `ironjarvis://computeruse` and `ironjarvis:///computeruse` both
 *  mean `/computeruse`; anything with a second host, a `..`, a stray
 *  character, or over 200 chars is refused. */
function dashboardPathFromProtocolUrl(raw) {
  const url = String(raw || "").trim();
  const prefix = `${APP_PROTOCOL}://`;
  if (!url.toLowerCase().startsWith(prefix)) return "";
  let path = url.slice(prefix.length).replace(/^\/+/, "");
  path = `/${path}`;
  // `..` needs no clause of its own: the character class above has no dot, so
  // any dotted segment (a traversal, a host) already fails the test below.
  if (path.length > 200 || path.includes("//")) return "";
  if (!PROTOCOL_PATH_RX.test(path)) return "";
  return path;
}

/** Show the window at a dashboard path — now when a window exists, or on the
 *  first window when the app is still booting (the cold-start launch). */
function openDashboardPath(path) {
  if (!path) return false;
  if (mainWin && !mainWin.isDestroyed()) {
    showMainWindow();
    mainWin.loadURL(`${DASHBOARD_URL}${path}`);
    return true;
  }
  pendingProtocolPath = path;
  if (bootComplete) showMainWindow();
  else showWindowWhenReady = true;
  return true;
}

// --- Pop-out windows (v1.283.0) ---------------------------------------------
// A module in its OWN window, so Chat can sit on one screen while Build fills
// another. One BrowserWindow per dashboard route, the same chrome as the main
// window (hidden title bar + native controls overlay, the preload, the token,
// the external-link guards), placed by windowState.popoutPlacement — on the
// other screen when the desk has one — and remembered per route. A pop-out is
// never the tray window: closing it just closes it, the main window keeps its
// keep-running prompt, and Quit closes them all. The renderer learns it is a
// pop-out from the preload (`--ij-popout=<route>`), which survives in-window
// navigation where a query string would not.
const popouts = new Map(); // dashboard route -> BrowserWindow

/** A dashboard route a pop-out may open ("/chat", "/terminals", …) or "". Same
 *  rules as the ironjarvis:// link: route only, no host, no dots, no "//", and
 *  the query string dropped — a pop-out is a module, not a filter. */
function normalizePopoutPath(raw) {
  let p = String(raw || "").trim();
  if (!p) return "";
  const cut = p.search(/[?#]/);
  if (cut >= 0) p = p.slice(0, cut);
  p = `/${p.replace(/^\/+/, "")}`;
  if (p.length > 200 || p.includes("//")) return "";
  if (!PROTOCOL_PATH_RX.test(p)) return "";
  if (p === "/") return ""; // the Overview is the main window's job
  return p;
}

function popoutPaths() {
  return [...popouts.keys()];
}

function livePopout(route) {
  const win = popouts.get(route);
  if (!win || win.isDestroyed()) {
    popouts.delete(route);
    return null;
  }
  return win;
}

// WHICH WINDOW SPEAKS FOR THE APP (v1.361.0, lane 11A). Every window holds
// its own bell (and its own events socket), and one notice must be said
// once: the main window speaks while it is open; closed to the tray, the
// FIRST pop-out still open speaks in its place (pure — the route, or "").
// v1.360.1 silenced every pop-out's bell while the tray watchers keyed on
// the main window alone, so with the main window in the tray and a module
// popped out most notices raised no toast at all.
function popoutSpeakerRoute(mainOpen, routes) {
  if (mainOpen) return "";
  const list = Array.isArray(routes) ? routes : [];
  return list.length ? String(list[0]) : "";
}

// Tell every pop-out whether it is the one that speaks (preload.js keeps it
// for the bell). Called whenever the main window opens or closes and a
// pop-out loads or closes.
function announcePopoutSpeaker() {
  const mainOpen = !!(mainWin && !mainWin.isDestroyed());
  const routes = popoutPaths().filter((route) => !!livePopout(route));
  const speaker = popoutSpeakerRoute(mainOpen, routes);
  for (const route of routes) {
    const win = livePopout(route);
    try {
      if (win) win.webContents.send("popout:speaker", route === speaker);
    } catch {
      /* mid-teardown */
    }
  }
}

// Is a window open whose bell speaks for the app? The tray watchers stay
// quiet for exactly what that bell says, and speak when no window is left.
function speakingWindowOpen() {
  if (mainWin && !mainWin.isDestroyed()) return true;
  return popoutPaths().some((route) => !!livePopout(route));
}

function focusPopout(rawPath) {
  const route = normalizePopoutPath(rawPath);
  const win = route ? livePopout(route) : null;
  if (!win) return { ok: false, path: route };
  if (win.isMinimized()) win.restore();
  if (!win.isVisible()) win.show();
  win.focus();
  return { ok: true, path: route };
}

function closePopout(rawPath) {
  const route = normalizePopoutPath(rawPath);
  const win = route ? livePopout(route) : null;
  if (!win) return { ok: false, path: route };
  win.close();
  return { ok: true, path: route };
}

function initialPopoutBounds(route) {
  const saved = userDataDir ? windowState.loadPopoutBounds(userDataDir, route) : null;
  const main = mainWin && !mainWin.isDestroyed() ? mainWin.getBounds() : null;
  return windowState.popoutPlacement(saved, screen.getAllDisplays(), main, popouts.size);
}

function openPopout(rawPath) {
  const route = normalizePopoutPath(rawPath);
  if (!route) return { ok: false, path: "", reason: "not a dashboard route" };
  const existing = livePopout(route);
  if (existing) {
    focusPopout(route);
    return { ok: true, path: route, reused: true };
  }
  const placed = initialPopoutBounds(route);
  const win = new BrowserWindow({
    width: placed.width,
    height: placed.height,
    ...(Number.isFinite(placed.x) && Number.isFinite(placed.y)
      ? { x: placed.x, y: placed.y }
      : { center: true }),
    backgroundColor: "#0a0a0f",
    show: false,
    title: "Iron Jarvis",
    titleBarStyle: "hidden",
    titleBarOverlay: { color: "#0a0a0f", symbolColor: "#a6b0ba", height: 40 },
    icon: windowIcon(),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
      additionalArguments: [`--ij-popout=${route}`],
    },
  });
  popouts.set(route, win);
  installSpellcheckMenu(win);
  win.once("ready-to-show", () => {
    if (!win.isDestroyed()) win.show();
  });
  // The token safety net (C8-C11), guarded against non-dashboard error pages
  // and latching only on "set" or "present".
  let tokenEnsured = false;
  let tokenEnsureInFlight = false;
  win.webContents.on("did-finish-load", () => {
    if (tokenEnsured || tokenEnsureInFlight || !authToken) return;
    if (win.isDestroyed() || (typeof win.webContents.getURL === "function" && !isDashboardUrl(win.webContents.getURL()))) return;
    const lit = JSON.stringify(authToken);
    const js =
      "(() => { try {" +
      `  if (localStorage.getItem('ij_token') !== ${lit}) {` +
      `    localStorage.setItem('ij_token', ${lit}); return 'set';` +
      "  } return 'present';" +
      "} catch (e) { return 'error'; } })()";
    tokenEnsureInFlight = true;
    win.webContents
      .executeJavaScript(js)
      .then((result) => {
        tokenEnsureInFlight = false;
        if (result === "set" || result === "present") {
          tokenEnsured = true;
          if (result === "set" && !win.isDestroyed()) win.webContents.reload();
        }
      })
      .catch(() => {
        tokenEnsureInFlight = false;
      });
  });
  // Links leave for the system browser; the window stays on the dashboard.
  win.webContents.setWindowOpenHandler(({ url }) => {
    openExternalIfSafe(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
    }
  });
  win.webContents.on("will-redirect", (event, url) => {
    if (!isDashboardUrl(url)) {
      event.preventDefault();
      openExternalIfSafe(url);
    }
  });
  // A dashboard-child outage must not strand the window on Chromium's error
  // page: wait for the dashboard and load again (the main window's loop,
  // per window here).
  let reloadPending = false;
  win.webContents.on("did-fail-load", (_e, code, _desc, url, isMainFrame) => {
    if (code === -3 || !isMainFrame || !isDashboardUrl(url) || reloadPending) return;
    reloadPending = true;
    waitForDashboard(60000, 500)
      .then(() => {
        reloadPending = false;
        if (!win.isDestroyed()) win.loadURL(popoutUrl(route));
      })
      .catch(() => {
        reloadPending = false;
      });
  });
  // A crashed renderer reloads in place, like the main window's (v1.333.0).
  installPopoutCrashReload(win, route);
  // Remember the rectangle per route as the user moves/resizes it, and flush
  // any pending bounds when the pop-out closes (FE-P1-10) without intercepting
  // the close.
  let saveTimer = null;
  const flushPopoutBounds = () => {
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    if (userDataDir && !win.isDestroyed() && !win.isMinimized() && !win.isFullScreen()) {
      // v1.468.0: the narrow window beside Excel (or Word or PowerPoint,
      // idea 32-c) keeps its own rectangle; saved under the route it would
      // replace the chat pop-out's.
      if (besideWins.has(win)) {
        windowState.savePopoutBounds(userDataDir, windowState.BESIDE_KEY, win.getBounds());
      } else {
        windowState.savePopoutBounds(userDataDir, route, win.getBounds());
      }
    }
  };
  const scheduleSave = () => {
    if (win.isDestroyed() || win.isMinimized() || win.isFullScreen()) return;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      saveTimer = null;
      if (!win.isDestroyed() && win.isVisible()) flushPopoutBounds();
    }, 600);
  };
  win.on("resize", scheduleSave);
  win.on("move", scheduleSave);
  win.once("close", flushPopoutBounds);
  win.on("closed", () => {
    if (saveTimer) clearTimeout(saveTimer);
    if (popouts.get(route) === win) popouts.delete(route);
    announcePopoutSpeaker(); // v1.361.0 (lane 11A): the next one may speak now
  });
  // v1.361.0 (lane 11A): a (re)loaded page starts quiet; tell it who speaks.
  win.webContents.on("did-finish-load", () => announcePopoutSpeaker());
  win.loadURL(popoutUrl(route));
  return { ok: true, path: route, reused: false, secondary: !!placed.secondary };
}

// THE CHAT BESIDE EXCEL, WORD OR POWERPOINT (v1.468.0; idea 32-c). The
// chat's pop-out window, made narrow, kept on top and put at the right edge
// of the screen the press came from (or where the user last left it), so it
// sits beside the workbook, the document or the deck like a panel. It is the
// ordinary /chat pop-out: the same page, the same guards, ONE placement rule
// and one remembered rectangle for all three. The program itself is never
// moved or resized. The page is told ("excel:beside", with the program) so
// its "Working with ..." line starts switched on for THAT program alone.
const BESIDE_APPS = ["excel", "word", "powerpoint"];
const besideWins = new WeakMap(); // window -> the program it sits beside ("" = several)

/** The program a press asks the window to sit beside: one of BESIDE_APPS,
 *  "" (beside several, none switched on by itself), or null (not a program
 *  this opens beside: nothing is opened). */
function besideAppOf(app) {
  if (app === "") return "";
  return typeof app === "string" && BESIDE_APPS.includes(app) ? app : null;
}

function tellBeside(win) {
  try {
    if (!win.isDestroyed()) {
      win.webContents.send("excel:beside", besideWins.has(win), besideWins.has(win) ? besideWins.get(win) : "");
    }
  } catch {
    /* the window is closing */
  }
}

function openBeside(app, fromWin) {
  const which = besideAppOf(app);
  if (which === null) return { ok: false };
  const opened = openPopout("/chat");
  const win = opened && opened.ok ? livePopout("/chat") : null;
  if (!win) return { ok: false };
  const first = !besideWins.has(win);
  besideWins.set(win, which);
  let point = null;
  try {
    const src = fromWin && !fromWin.isDestroyed() ? fromWin.getBounds() : null;
    if (src) point = { x: src.x + Math.round(src.width / 2), y: src.y + Math.round(src.height / 2) };
  } catch {
    point = null;
  }
  const saved = userDataDir ? windowState.loadBesideBounds(userDataDir) : null;
  const placed = windowState.besidePlacement(saved, screen.getAllDisplays(), point);
  try {
    if (win.isMaximized()) win.unmaximize();
    win.setMinimumSize(windowState.BESIDE_MIN_WIDTH, windowState.BESIDE_MIN_HEIGHT);
    if (Number.isFinite(placed.x) && Number.isFinite(placed.y)) win.setBounds(placed);
    else win.setSize(placed.width, placed.height);
    win.setAlwaysOnTop(true, "floating");
  } catch (e) {
    desktopLog("warn", `[beside] could not place the window: ${e && e.message}`);
  }
  if (first) win.webContents.on("did-finish-load", () => tellBeside(win));
  tellBeside(win);
  if (win.isMinimized()) win.restore();
  // FE-P1-10: let a freshly created pop-out reveal via its ready-to-show
  // handler instead of calling show() early onto a blank surface.
  if (
    !opened.reused &&
    win.webContents &&
    typeof win.webContents.isLoading === "function" &&
    win.webContents.isLoading() &&
    typeof win.once === "function"
  ) {
    win.once("ready-to-show", () => {
      if (!win.isDestroyed()) win.focus();
    });
  } else {
    if (!win.isVisible()) win.show();
    win.focus();
  }
  return { ok: true };
}

function popoutUrl(route) {
  return `${DASHBOARD_URL}${route}${route.includes("?") ? "&" : "?"}popout=1`;
}

// A pop-out's renderer death (a crash, an OOM kill) reloads it in place, the
// main window's recovery (installRendererWatchdog) applied per window
// (v1.333.0): a dead pop-out used to sit on a blank page until the user
// closed it. Same rules: an intentional teardown does nothing, and every
// reload passes the SAME breaker, so a crash loop across windows still stops
// and levels with the user. The watchdog never kills a pop-out itself, so
// `killed` here is an outside kill and is counted like any other death.
function installPopoutCrashReload(win, route) {
  let popoutPaused = false;
  const resetPause = () => {
    popoutPaused = false;
  };
  if (typeof _popoutPauseResetters !== "undefined" && _popoutPauseResetters) {
    _popoutPauseResetters.add(resetPause);
  }
  if (typeof win.on === "function") {
    win.on("closed", () => {
      if (typeof _popoutPauseResetters !== "undefined" && _popoutPauseResetters) {
        _popoutPauseResetters.delete(resetPause);
      }
    });
  }
  win.webContents.on("did-finish-load", resetPause);
  win.webContents.on("render-process-gone", (_event, details) => {
    const why = `${details.reason} (exit ${details.exitCode})`;
    if (details.reason === "clean-exit" || shuttingDown || isQuitting) {
      rendererLog(`[watchdog] pop-out ${route} renderer gone: ${why} — intentional, no action`);
      return;
    }
    reportIncident("renderer-gone", `pop-out ${route}: ${why}`);
    if ((typeof _wdExhaustedOpen !== "undefined" && _wdExhaustedOpen) || popoutPaused) {
      return;
    }
    if (!recoveryAllowed()) {
      recoveryExhausted(win, {
        paused: popoutPaused,
        onPause: () => {
          popoutPaused = true;
        },
      });
      return;
    }
    _wdRecoveries.push(Date.now());
    notifyRecovered(details.reason);
    setTimeout(() => {
      try {
        if (!win.isDestroyed()) win.webContents.reload();
      } catch (err) {
        rendererLog(`[watchdog] pop-out reload after crash failed: ${err && err.message}`);
      }
    }, 250);
  });
}

function protocolUrlIn(argv) {
  for (const arg of argv || []) {
    if (typeof arg === "string" && arg.toLowerCase().startsWith(`${APP_PROTOCOL}://`)) return arg;
  }
  return "";
}

// Single-instance: a second launch focuses/opens the existing window instead of
// spawning a duplicate daemon/dashboard pair.
//: LINUX ONLY: the new app file, started by the updater (it sets
//: APPIMAGE_SILENT_INSTALL) while the old app is still closing. Wait for the
//: old one to let go of the lock, up to `waitMs`, checking every quarter second.
function lockAfterUpdate(waitMs) {
  const until = Date.now() + waitMs;
  const pause = new Int32Array(new SharedArrayBuffer(4));
  while (Date.now() < until) {
    Atomics.wait(pause, 0, 0, 250);
    if (app.requestSingleInstanceLock()) return true;
  }
  return false;
}
const gotLock =
  app.requestSingleInstanceLock() ||
  (process.platform === "linux" && process.env.APPIMAGE_SILENT_INSTALL === "true" && lockAfterUpdate(20000));
if (!gotLock) {
  app.quit();
} else {
  try {
    // Packaged: the installed exe owns the scheme. Dev (`electron .`): the
    // scheme must point at electron + this script, or Windows launches a bare
    // electron with no app.
    if (IS_PACKAGED) app.setAsDefaultProtocolClient(APP_PROTOCOL);
    else app.setAsDefaultProtocolClient(APP_PROTOCOL, process.execPath, [path.resolve(process.argv[1] || ".")]);
  } catch (err) {
    desktopLog("warn", "[protocol] could not register ironjarvis://:", err && err.message);
  }
  // A cold start FROM the link: the URL is in this process's own argv.
  pendingProtocolPath = dashboardPathFromProtocolUrl(protocolUrlIn(process.argv)) || "";
  app.on("open-url", (event, url) => {
    event.preventDefault();
    openDashboardPath(dashboardPathFromProtocolUrl(url));
  });
  app.on("second-instance", () => {
    if (mainWin && !mainWin.isDestroyed()) {
      showMainWindow();
    } else if (loadingWin && !loadingWin.isDestroyed()) {
      if (loadingWin.isMinimized()) loadingWin.restore();
      loadingWin.focus();
    } else if (bootComplete) {
      // Hidden in the tray with no window (e.g. --hidden login boot, or the
      // window was destroyed on hide) — a second launch means "show me the app".
      showMainWindow();
    } else {
      // Still booting with NOTHING to focus. This is the --hidden login boot:
      // startup() skips the splash and its START_HIDDEN branch deliberately
      // creates no window, so the in-flight startup would NOT open one and the
      // launch used to vanish. Record the intent; startup() honours it once the
      // health gate passes.
      showWindowWhenReady = true;
    }
  });

  // A second launch that carries an ironjarvis:// URL is the link being
  // followed: show THAT page. Its own listener, registered AFTER the plain
  // second-launch handler above — which stays exactly what it was, because
  // tests/test_desktop_lifecycle_v1192.py lifts the FIRST "second-instance"
  // block verbatim — so the window is shown first and then moved to the page.
  app.on("second-instance", (_event, argv) => {
    openDashboardPath(dashboardPathFromProtocolUrl(protocolUrlIn(argv)));
  });

  app.whenReady().then(startup);

  app.on("activate", () => {
    // macOS: re-open/show a window if the app is still alive. Don't create one
    // mid-boot (the splash is up and startup will open the real window).
    if (shuttingDown) return;
    if (mainWin && !mainWin.isDestroyed()) {
      showMainWindow();
    } else if (!loadingWin) {
      createMainWindow();
    }
  });

  // ALWAYS-ON: do NOT quit when the window is closed. The window hides to the
  // tray (see the 'close' handler) and the daemon + dashboard keep running.
  // Teardown happens only via an explicit Quit (isQuitting -> before-quit).
  app.on("window-all-closed", () => {
    // Intentionally empty: stay resident in the tray.
  });

// P1-9: verify a pending quit-time installer asynchronously before marking
// update-pending or sweeping daemons; cancels autoInstallOnAppQuit if the
// cached download is missing or corrupt.
async function verifyPendingUpdateBeforeQuit() {
  if (
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding)
  ) {
    pendingUpdateInfo = null;
    try {
      if (_autoUpdater) _autoUpdater.autoInstallOnAppQuit = false;
    } catch {
      /* updater gone */
    }
    return;
  }
  if (!pendingUpdateInfo) return;
  const st = await cachedInstallerStateAsync();
  if (
    st !== "ok" ||
    (typeof _restartingApp !== "undefined" && _restartingApp) ||
    (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding)
  ) {
    if (st !== "ok") {
      desktopLog("warn", `[update] cached installer is ${st} on quit; skipping install on quit`);
    }
    pendingUpdateInfo = null;
    try {
      if (_autoUpdater) _autoUpdater.autoInstallOnAppQuit = false;
    } catch {
      /* updater gone */
    }
  }
}

  // Quit path: ask the daemon to exit CLEANLY first (drains requests, runs the
  // FastAPI lifespan shutdown) and only force-kill as the fallback. The auto-
  // update path never gets here with work to do — it runs shutdown() itself
  // synchronously (shuttingDown set) before quitAndInstall, so this falls through.
  app.on("before-quit", (event) => {
    isQuitting = true;
    if (
      (typeof _restartingApp !== "undefined" && _restartingApp) ||
      (typeof windowsSessionEnding !== "undefined" && windowsSessionEnding)
    ) {
      pendingUpdateInfo = null;
      try {
        if (_autoUpdater) _autoUpdater.autoInstallOnAppQuit = false;
      } catch {
        /* updater gone */
      }
    }
    releaseKeepAwake(); // v1.391.0: Quit always lets the PC sleep again
    flushWindowState();
    if (shuttingDown || quitProcessed) return; // teardown already done/in-flight
    event.preventDefault();
    quitProcessed = true;
    // 5s, not 2s (v1.226.0, F-E-5): uvicorn drains open streams before the
    // lifespan runs, so a Quit with a chat/session stream open never finished
    // in 2s and the terminal snapshot + browser close were routinely skipped.
    requestDaemonShutdown(5000).finally(() => {
      // v1.422.0 / FE-P1-4: wait for quitCodeHost before force-killing children
      // so Build › Code tools stop cleanly before shutdown() tears everything down.
      quitCodeHost(codeHostHome(), 2500)
        .catch(() => false)
        .finally(() => {
          shutdown(); // force-kills whatever is still alive (incl. the dashboard)
          // A stale or adopted daemon that ignored /shutdown must not outlive Quit
          // (v1.226.0, F-E-2) — but only OURS is swept (contract C2 as amended).
          sweepOwnDaemonOnQuit().finally(() => {
            dropPendingIfOffChannel();
            const checked =
              pendingUpdateInfo && typeof verifyPendingUpdateBeforeQuit === "function"
                ? verifyPendingUpdateBeforeQuit()
                : Promise.resolve();
            checked.catch(() => {}).finally(() => {
              if (pendingUpdateInfo) {
                markUpdatePending(pendingUpdateInfo.version);
                sweepOrphanDaemons();
              }
              if (process.platform === "linux" && typeof clearLinuxDaemonPid === "function") {
                clearLinuxDaemonPid();
              }
              app.quit(); // re-enters before-quit; falls through this time
            });
          });
        });
    });
  });

  app.on("will-quit", () => {
    globalShortcut.unregisterAll();
    if (_dwTimer) clearInterval(_dwTimer);
    _dwTimer = null;
    if (_hotkeyRetryTimer) clearInterval(_hotkeyRetryTimer);
    _hotkeyRetryTimer = null;
    stopKeyHook(); // 37-c: the system's keyboard hook goes with the app
    closeWakeWindow(); // 37-c: and the wake word's microphone and socket
    closeDaemonEvents(); // S1: close shared /events WebSocket
    closeConfigWatchers(); // S1: close shared config.toml fs.watch + fallback
    releaseKeepAwake(); // v1.391.0: also on a quit that skipped before-quit's teardown
    if (
      process.platform === "linux" &&
      !quitProcessed &&
      (shuttingDown || _daemonClaimedThisSession || _recordedLinuxDaemonPid > 0) &&
      typeof clearLinuxDaemonPid === "function"
    ) {
      clearLinuxDaemonPid();
    }
    if (tray) {
      try {
        tray.destroy();
      } catch {
        /* ignore */
      }
      tray = null;
    }
  });

  // Belt-and-suspenders: kill children if the main process is torn down.
  process.on("exit", shutdown);
  process.on("SIGINT", () => handleTerminationSignal("SIGINT"));
  process.on("SIGTERM", () => handleTerminationSignal("SIGTERM"));
}
