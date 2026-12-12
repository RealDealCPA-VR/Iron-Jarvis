// Preload for the hidden "Hey Jarvis" listening window (next leaps 37-c,
// R5.30, D-37.3; desktop/main.js ensureWakeWindow, desktop/wake-page.js).
// The page gets exactly what it needs and nothing more: main's word to
// listen or pause, and three reports (a frame of its microphone, which main
// passes on to Iron Jarvis; whether the microphone is open and why not; the
// battery). No Node, no network, no token, no clipboard, no files.
const { contextBridge, ipcRenderer } = require("electron");

// One frame is at most a second of 16 kHz PCM16 (main and Iron Jarvis drop bigger ones too).
const FRAME_MAX = 32000;

contextBridge.exposeInMainWorld("wake", {
  frame: (buf) => {
    const bytes =
      buf instanceof ArrayBuffer
        ? new Uint8Array(buf)
        : ArrayBuffer.isView(buf)
          ? new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength)
          : null;
    if (!bytes || !bytes.byteLength || bytes.byteLength > FRAME_MAX) return;
    ipcRenderer.send("wake:frame", bytes);
  },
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
