// Next leaps 35-b: preload for the Stop button shown while Jarvis acts in a
// program's window (main.js openActingStop, acting-stop.html). The page can
// only say "stop" and hear whether the daemon heard it; nothing else.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("jarvisActing", {
  stop: () => ipcRenderer.send("desktopActing:stop"),
  onResult: (cb) => {
    ipcRenderer.on("desktopActing:result", (_e, ok) => {
      try {
        cb(ok === true);
      } catch {
        /* a listener's fault is its own */
      }
    });
  },
});
