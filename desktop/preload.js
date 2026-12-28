// Iron Jarvis — preload (runs in an isolated context with limited Node access).
// Exposes a tiny, read-only surface to the dashboard renderer.
const { contextBridge, ipcRenderer, webUtils } = require("electron");

// --- Per-install auth token injection (primary path, zero 401 race) ---------
// main.js generates a per-install token, passes it to the daemon as
// IRONJARVIS_TOKEN, and hands it to dashboard main-frame preloads via
// sender-checked synchronous IPC (`ij:get-token`) — never via renderer process
// argv (C8-C3), so the bearer token never appears in /proc/<pid>/cmdline or
// Win32_Process.CommandLine. Because the preload runs BEFORE the dashboard's
// own bundle executes, writing it into localStorage here means the very first
// HTTP fetch AND the first WebSocket connection already carry the token — the
// dashboard's lib/api.ts reads localStorage['ij_token'] for both the
// `Authorization: Bearer` header and the ws `?token=` query param.
//
// Belt-and-suspenders: even if this write is blocked (sandbox/timing), main.js
// (a) injects the Authorization header for daemon-origin HTTP via webRequest and
// (b) re-sets localStorage + reloads once on did-finish-load. So there is never
// a PERMANENT 401.
const IJ_TOKEN_KEY = "ij_token";

function readArg(prefix) {
  // additionalArguments are appended to process.argv (works in sandbox too).
  const arg = (process.argv || []).find((a) => typeof a === "string" && a.startsWith(prefix));
  return arg ? arg.slice(prefix.length) : "";
}

function readTokenFromMain() {
  try {
    const token = ipcRenderer.sendSync("ij:get-token");
    return typeof token === "string" ? token : "";
  } catch {
    return "";
  }
}

// Pop-out windows (v1.283.0): main.js hands a pop-out its dashboard path here,
// so the renderer knows it is one — through every in-window navigation, where
// a `?popout=1` in the first URL would not survive.
const POPOUT_PATH = readArg("--ij-popout=");

// v1.361.0 (lane 11A): does THIS pop-out speak for the app? Each window holds
// its own bell; main.js names the one that pings the desktop
// ("popout:speaker", sent whenever the main window or the set of pop-outs
// changes): the main window while it is open, else ONE pop-out. Starts quiet
// until main.js says otherwise, so a notice is never said twice.
let popoutSpeaks = false;
if (POPOUT_PATH) {
  ipcRenderer.on("popout:speaker", (_event, speaks) => {
    popoutSpeaks = speaks === true;
  });
}

// 36-a: is THIS window Quick Ask's answer window? main.js says so
// (`--ij-quick-answer=1`), so its chat page draws compact through a reload
// or a changed address, as a pop-out's path does.
const QUICK_ANSWER = readArg("--ij-quick-answer=") === "1";

// What `quickAsk.toMain` may carry: a chat id or a dashboard path, as plain
// strings, and (36-a review) the hand-over that goes with it, `{key, value}`
// strings (main.js checks all of it again).
function quickTarget(target) {
  if (!target || typeof target !== "object") return {};
  const c = target.carry;
  const carry =
    c && typeof c === "object" && typeof c.key === "string" && typeof c.value === "string"
      ? { carry: { key: c.key, value: c.value } }
      : {};
  if (typeof target.thread === "string") return { thread: target.thread, ...carry };
  if (typeof target.path === "string") return { path: target.path, ...carry };
  return {};
}

// 37-b: a listener for one message from main with no payload (the talk key's
// `quick-ask:listen`, `quick-ask:stop-listening`, `quick-ask:mic-off`).
// Returns the unsubscribe.
function quickHear(channel, cb) {
  if (typeof cb !== "function") return () => {};
  const handler = () => {
    try {
      cb();
    } catch {
      /* a listener's fault is its own */
    }
  };
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
}

// 36-a review: a door pressed in Quick Ask's window opens its page in the
// MAIN window with the request it carries (the coding door's words, the
// team's objective, a workflow draft, a file to open beside the chat).
// main.js holds it once (`quick-ask:carry`, answered only to the main
// window, only at the address it was meant for); taken HERE, before the
// page's own code runs, into this window's sessionStorage, where the page
// reads it as if the press had been made in this window. Only the pages
// that read one ask.
const QUICK_CARRY_PAGES = ["/chat", "/agents", "/workflows"];
(function takeQuickCarry() {
  if (POPOUT_PATH || QUICK_ANSWER) return;
  try {
    if (!QUICK_CARRY_PAGES.includes(window.location.pathname)) return;
    const c = ipcRenderer.sendSync("quick-ask:carry");
    if (c && typeof c.key === "string" && typeof c.value === "string") {
      window.sessionStorage.setItem(c.key, c.value);
    }
  } catch {
    /* the page opens without it, as before */
  }
})();

// v1.468.0: is THIS window the narrow chat window beside Excel? main.js says
// so ("excel:beside") after it places the window and after every page load;
// the page's "Working with Excel" line then starts switched on. Idea 32-c:
// it says beside WHICH program ("excel", "word", "powerpoint", or "" for
// several), and the line starts on for that program alone.
let besideExcel = false;
let besideApp = "";
const besideExcelListeners = new Set();
ipcRenderer.on("excel:beside", (_event, beside, app) => {
  besideExcel = beside === true;
  besideApp = besideExcel && typeof app === "string" ? app : "";
  for (const cb of besideExcelListeners) {
    try {
      cb(besideExcel, besideApp);
    } catch {
      /* a listener's fault is its own */
    }
  }
});

(function injectToken() {
  const token = readTokenFromMain();
  if (!token) return; // no token configured or non-dashboard frame
  try {
    if (window.localStorage.getItem(IJ_TOKEN_KEY) !== token) {
      window.localStorage.setItem(IJ_TOKEN_KEY, token);
    }
  } catch {
    /* covered by main.js webRequest header + did-finish-load fallback */
  }
})();

// Watchdog heartbeat (v1.130.0): main pings, we pong. This handler runs on
// the renderer's MAIN thread — if the page's event loop is wedged, the pong
// stops, which is precisely the signal: main.js then recovers the window.
// No page code involved, so it works even when the dashboard bundle is broken.
ipcRenderer.on("watchdog:ping", () => {
  try {
    ipcRenderer.send("watchdog:pong");
  } catch {
    /* mid-teardown */
  }
});

contextBridge.exposeInMainWorld("ironjarvis", {
  // Lets the dashboard detect it's running inside the desktop shell.
  isDesktop: true,
  version: process.versions.electron,
  // Idea 33-a: where a file dropped or picked in the window is on this PC,
  // so a recording too large to upload is read where it is. "" when the
  // file has no path (pasted, made in the page). Reads nothing itself.
  pathForFile: (file) => {
    try {
      return (webUtils && webUtils.getPathForFile(file)) || "";
    } catch {
      return "";
    }
  },
  // Native clipboard via the main process — the reliable path for terminal
  // paste/copy inside Electron (navigator.clipboard can be permission-gated).
  clipboardReadText: () => ipcRenderer.invoke("clipboard:read"),
  clipboardWriteText: (text) => ipcRenderer.invoke("clipboard:write", String(text ?? "")),
  // Image paste (v1.194.0): a screen snip (Win+Shift+S) lands on the clipboard
  // as a bitmap, and navigator.clipboard.read() is permission-gated in the
  // packaged app. Resolves null when the clipboard holds no image, otherwise
  // { base64, bytes, width, height } (PNG), or { error: "unreadable", ... } when
  // an image was there but would not encode. Consumed by the Build page paste.
  clipboardReadImage: () => ipcRenderer.invoke("clipboard:readImage"),
  // Rich copy: html + plain in ONE write, so a pasted draft keeps its
  // formatting. Consumed by components/chat/DraftCard.tsx.
  clipboardWriteHtml: (html, text) =>
    ipcRenderer.invoke("clipboard:writeHtml", String(html ?? ""), String(text ?? "")),
  // Theme-aware window controls: the dashboard pushes its resolved theme
  // colors so the native min/max/close strip matches the chosen Mark
  // (titleBarOverlay is frozen at window creation otherwise — v1.112.0).
  setTitleBarOverlay: (color, symbolColor) =>
    ipcRenderer.invoke("titlebar:set-overlay", { color, symbolColor }),
  // "This PC" notifications (v1.118.0): the dashboard's bridge component turns
  // comm.desktop events into native OS toasts. The renderer stays alive while
  // the window is minimized to the tray, so these land exactly when the user
  // is NOT looking at the app.
  notify: (title, body) =>
    ipcRenderer.invoke("notify:show", { title: String(title ?? ""), body: String(body ?? "") }),
  // Shell facts (v1.229.0): which global hotkeys are REALLY registered —
  // `{ hotkeys: { window: "Ctrl+Alt+J" | null, spotlight: ... }, preferred,
  // platform }`. The Overview tips card and Help read this instead of
  // hard-coding Ctrl+Shift+J, which another app can hold. Resolves null when
  // the main process refuses the sender.
  shell: {
    getState: () => ipcRenderer.invoke("shell:getState"),
    // Open userData/logs in the file manager (v1.229.0, audit D8/OBS5) —
    // Settings → Maintenance → "Open logs folder". Resolves { ok, path,
    // error? }, or null when the main process refuses the sender.
    openLogs: () => ipcRenderer.invoke("shell:openLogs"),
    // P0-4 / P1-9: open <stateHome>/custom-tools in the OS file manager.
    openCustomTools: () => ipcRenderer.invoke("shell:openCustomTools"),
    // Strictly constrained local folder opener (existing directories only).
    openFolder: (dirPath) => ipcRenderer.invoke("shell:openFolder", String(dirPath ?? "")),
    // Live Quick Ask shortcut label (e.g. "Ctrl+Shift+Space" or active fallback).
    quickAskShortcut: () => ipcRenderer.invoke("shell:quickAskShortcut"),
    // Restart ONLY the daemon (v1.312.0) — the offline banner's way forward
    // once the supervisor has stopped restarting it. Never the dashboard (that
    // would reload this page). Resolves true when a (re)spawn started, false
    // when there was nothing to restart, null when the sender is refused.
    restartDaemon: () => ipcRenderer.invoke("shell:restartDaemon"),
    // Settings › Maintenance's "Restart Iron Jarvis" (v1.433.0): a TIDY
    // restart the supervisor knows it asked for, so it is never counted as a
    // crash. `{stopping: true}` when Iron Jarvis is already stopping itself
    // (a restore from a backup). Resolves true when a restart is under way,
    // false when there was nothing to restart, null when refused.
    restartDaemonTidy: (opts) =>
      ipcRenderer.invoke("shell:restartDaemonTidy", {
        stopping: !!(opts && opts.stopping === true),
      }),
  },
  // Pop-out windows (v1.283.0): a module in its own window — on another screen
  // when the desk has one. `isPopout`/`path` say whether THIS window is one.
  // Every call is sender-checked in main.js and resolves null when refused.
  // v1.412.0: Windows' own folder picker, parented to this window. Resolves
  // {path} or {cancelled: true}; null when the shell refused the sender.
  dialog: {
    pickFolder: (defaultPath) =>
      ipcRenderer.invoke("dialog:pickFolder", {
        defaultPath: typeof defaultPath === "string" ? defaultPath : "",
      }),
  },
  popout: {
    isPopout: POPOUT_PATH !== "",
    path: POPOUT_PATH,
    open: (path) => ipcRenderer.invoke("popout:open", String(path ?? "")),
    list: () => ipcRenderer.invoke("popout:list"),
    focus: (path) => ipcRenderer.invoke("popout:focus", String(path ?? "")),
    close: (path) => ipcRenderer.invoke("popout:close", String(path ?? "")),
    // v1.361.0 (lane 11A): read at the moment a ping is decided (a function,
    // so it is never a copy taken when the bridge was exposed).
    speaks: () => popoutSpeaks,
  },
  // v1.468.0: the chat window beside Excel; idea 32-c: beside Word or
  // PowerPoint too (main.js openBeside). No program named = Excel.
  excel: {
    openBeside: (app) => ipcRenderer.invoke("office:openBeside", typeof app === "string" ? app : "excel"),
    beside: () => besideExcel,
    besideApp: () => besideApp,
    onBeside: (cb) => {
      if (typeof cb !== "function") return () => {};
      besideExcelListeners.add(cb);
      return () => besideExcelListeners.delete(cb);
    },
  },
  // v1.506.0 (north-star 6.5): the hotkey quick window's words, taken ONCE by
  // the chat page it opened (`/chat?new=1&quick=1`, dashboard/lib/chatAsk).
  // Resolves the words, "" when none wait, null when the sender is refused.
  // 36-a: the page that takes them is Quick Ask's answer window
  // (`isAnswerWindow`). `toMain({thread})` is "Continue in the main window",
  // `toMain({path})` a door to another page; `hide()` is Esc; `onFocus(cb)`
  // hears the hotkey pressed while the window is open. All sender-checked in
  // main.js (the answer window's own frame only) and null when refused.
  quickAsk: {
    take: () => ipcRenderer.invoke("quick-ask:take"),
    shortcut: () => ipcRenderer.invoke("shell:quickAskShortcut"),
    isAnswerWindow: QUICK_ANSWER,
    toMain: (target) => ipcRenderer.invoke("quick-ask:to-main", quickTarget(target)),
    hide: () => ipcRenderer.invoke("quick-ask:hide"),
    onFocus: (cb) => {
      if (typeof cb !== "function") return () => {};
      const handler = () => {
        try {
          cb();
        } catch {
          /* a listener's fault is its own */
        }
      };
      ipcRenderer.on("quick-ask:focus", handler);
      return () => ipcRenderer.removeListener("quick-ask:focus", handler);
    },
    // 37-b, the talk key: the page says whether it listens and whether its
    // microphone is open (`{active, mic}`, two booleans: main puts the
    // microphone sign on the tray (and the main window's taskbar button)
    // exactly while `mic`), and
    // hears a press: listen, send what was heard, or close the microphone
    // (the window was hidden; nothing is sent).
    listening: (state) =>
      ipcRenderer.invoke("quick-ask:listening", {
        active: !!(state && state.active === true),
        mic: !!(state && state.mic === true),
      }),
    onListen: (cb) => quickHear("quick-ask:listen", cb),
    onStopListening: (cb) => quickHear("quick-ask:stop-listening", cb),
    onMicOff: (cb) => quickHear("quick-ask:mic-off", cb),
    // 37-c, Hold to talk: whether the talk key is held DOWN now (resolves a
    // boolean; false when refused), and the moment it is let go after a tap
    // (`cb(false)`): while it is held the page sends on the release, never on
    // a pause.
    held: () => ipcRenderer.invoke("quick-ask:held"),
    onHold: (cb) => {
      if (typeof cb !== "function") return () => {};
      const handler = (_event, down) => {
        try {
          cb(down === true);
        } catch {
          /* a listener's fault is its own */
        }
      };
      ipcRenderer.on("quick-ask:hold", handler);
      return () => ipcRenderer.removeListener("quick-ask:hold", handler);
    },
    // 36-c: the page names the turn it is writing, its chat and whether the
    // turn still runs (`{turn, thread, running}`: two strings and a boolean;
    // main checks the ids and asks Iron Jarvis how the turn ended), and "New
    // question" starts over in the box.
    turn: (state) =>
      ipcRenderer.invoke("quick-ask:turn", {
        turn: state && typeof state.turn === "string" ? state.turn : "",
        thread: state && typeof state.thread === "string" ? state.thread : "",
        running: !!(state && state.running === true),
      }),
    newQuestion: () => ipcRenderer.invoke("quick-ask:new"),
  },
  // 37-b: the talk key's state as the desktop app holds it, read again now
  // (`{choice, key, wanted, taken}`: the setting, the key held or null, the
  // key picked, and whether another program holds it). Null when refused.
  talkKey: {
    refresh: () => ipcRenderer.invoke("talk-key:refresh"),
  },
  // 37-c: Hold to talk and "Hey Jarvis" as the desktop app holds them, read
  // again now (`{talkHold: {on, live, why}, wakeWord: {on, listening, why}}`).
  // Null when refused.
  voiceSwitches: {
    refresh: () => ipcRenderer.invoke("voice-switches:refresh"),
  },
  // Next leaps 35-a: the thin border on another program's window while Jarvis
  // reads it (main.js openDesktopOverlay). `show({id, rect, program})` on a
  // `desktop.reading` start, `hide(id)` on its end. Null when refused.
  desktopOverlay: {
    show: (payload) => {
      const p = payload && typeof payload === "object" ? payload : {};
      return ipcRenderer.invoke("desktopOverlay:show", {
        id: String(p.id ?? ""),
        rect: Array.isArray(p.rect) ? p.rect.slice(0, 4).map(Number) : null,
        program: String(p.program ?? ""),
      });
    },
    hide: (id) => ipcRenderer.invoke("desktopOverlay:hide", String(id ?? "")),
  },
  // Next leaps 35-b: the border, pointer, words and Stop button while Jarvis
  // acts in a program's window (main.js openDesktopActing). `show({id, rect,
  // point, program, words})` on a `desktop.acting` start, `hide(id)` on its
  // end. Null when refused.
  desktopActing: {
    show: (payload) => {
      const p = payload && typeof payload === "object" ? payload : {};
      return ipcRenderer.invoke("desktopActing:show", {
        id: String(p.id ?? ""),
        rect: Array.isArray(p.rect) ? p.rect.slice(0, 4).map(Number) : null,
        point: Array.isArray(p.point) ? p.point.slice(0, 2).map(Number) : null,
        program: String(p.program ?? ""),
        words: String(p.words ?? ""),
      });
    },
    hide: (id) => ipcRenderer.invoke("desktopActing:hide", String(id ?? "")),
  },
  // v1.456.0: the Text size setting (90-150 %), applied as the window's zoom.
  // `onChanged` hears a size the View menu's keys or Ctrl + wheel chose, so
  // the page saves it as the setting. Calls resolve null when refused.
  textSize: {
    set: (percent) => ipcRenderer.invoke("textSize:set", Number(percent)),
    get: () => ipcRenderer.invoke("textSize:get"),
    onChanged: (cb) => {
      const handler = (_e, percent) => cb(percent);
      ipcRenderer.on("textSize:changed", handler);
      return () => ipcRenderer.removeListener("textSize:changed", handler);
    },
  },
  // App auto-update control for the Updates page (the packaged-app updater).
  update: {
    getState: () => ipcRenderer.invoke("update:getState"),
    check: () => ipcRenderer.invoke("update:check"),
    apply: () => ipcRenderer.invoke("update:apply"),
    // v1.405.0: the version each channel (Fresh / Stable) offers right now,
    // plus this PC's channel and version. Null when refused.
    channels: () => ipcRenderer.invoke("update:channels"),
    // Subscribe to live status; returns an unsubscribe fn.
    onState: (cb) => {
      const handler = (_e, state) => cb(state);
      ipcRenderer.on("update:state", handler);
      return () => ipcRenderer.removeListener("update:state", handler);
    },
  },
});
