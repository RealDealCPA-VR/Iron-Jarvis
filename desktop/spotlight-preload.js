// Preload for the Spotlight quick-task overlay. Exposes a tiny, safe bridge so
// the overlay's HTML can submit a task + close without any Node access.
const { contextBridge, ipcRenderer, webUtils } = require("electron");

contextBridge.exposeInMainWorld("spotlight", {
  // Send the typed words to the main process, which opens them in Quick Ask's
  // answer window (36-a). Resolves { ok: true, opened: "answer" } or
  // { ok: false, error }.
  submit: (task) => ipcRenderer.invoke("spotlight:submit", task),
  // Hide the overlay.
  close: () => ipcRenderer.send("spotlight:close"),
  // Register a callback fired each time the overlay is shown (clear + focus).
  onShow: (cb) => ipcRenderer.on("spotlight:show", () => cb()),
  // Theme scheme sync ("light" | "dark") from the dashboard's active theme.
  onTheme: (cb) => ipcRenderer.on("spotlight:theme", (_e, scheme) => cb(scheme)),
  // 36-b: "What I copied" ("copied"), "My screen" ("screen"), "Add a file"
  // ("file"). The MAIN process reads, uploads and keeps what was added; this
  // page gets back labels only ({ok, chips: [{id, label}], error?}). Nothing
  // here can read what was copied, on purpose.
  attach: (kind) => ipcRenderer.invoke("spotlight:attach", { kind }),
  // A file dropped on the box: its path is read from the REAL dropped file
  // here (a File the page made up has none), and main reads the file itself.
  addDropped: (file) => {
    let p = "";
    try {
      p = (webUtils && webUtils.getPathForFile(file)) || "";
    } catch {
      p = "";
    }
    if (!p) return Promise.resolve({ ok: false, error: "That can't be added. Drop a file from a folder." });
    return ipcRenderer.invoke("spotlight:attach", { kind: "drop", path: p });
  },
  // A chip's remove press.
  remove: (id) => ipcRenderer.invoke("spotlight:detach", { id: String(id || "") }),
  // Whether the box holds typed words (yes or no, never the words).
  draft: (has) => ipcRenderer.send("spotlight:draft", has === true),
});
