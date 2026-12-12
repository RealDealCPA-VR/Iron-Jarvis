// Preload for the hidden "Hey Jarvis" listening window (next leaps 37-c,
// R5.30, D-37.3; desktop/main.js ensureWakeWindow, desktop/wake-page.js).
// The page gets exactly what it needs and nothing more: where its microphone
// streams (asked of main, which answers only this window and only while the
// setting is on), main's word to listen or pause, and four reports (its
// microphone open or not and why, the battery, the phrase heard). No Node, no
// clipboard, no files, no dashboard.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("wake", {
  address: () => ipcRenderer.invoke("wake:address"),
  state: (s) =>
    ipcRenderer.invoke("wake:state", {
      mic: !!(s && s.mic === true),
      why: s && typeof s.why === "string" ? s.why.slice(0, 20) : "",
    }),
  battery: (b) => {
    const level = Number(b && b.level);
    return ipcRenderer.invoke("wake:battery", {
      charging: !(b && b.charging === false),
      level: Number.isFinite(level) ? level : 1,
    });
  },
  heard: () => ipcRenderer.invoke("wake:heard"),
  onRun: (cb) => {
    if (typeof cb !== "function") return () => {};
    const handler = (_event, r) => {
      try {
        cb({ run: !!(r && r.run === true), why: r && typeof r.why === "string" ? r.why : null });
      } catch {
        /* a listener's fault is its own */
      }
    };
    ipcRenderer.on("wake:run", handler);
    return () => ipcRenderer.removeListener("wake:run", handler);
  },
});
