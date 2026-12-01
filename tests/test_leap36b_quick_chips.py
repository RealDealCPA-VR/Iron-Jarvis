"""Quick Ask: add what you copied, your screen, or a file (next leaps 36-b, R3.18).

Three presses under the box ("What I copied", "My screen", "Add a file") and
a file dropped on it each add a CHIP that goes with the question. The box is
a local file page and never sees what was added: a press asks the MAIN
process (``spotlight:attach``, only from the box itself), which reads the
clipboard, takes the picture or reads the file there, uploads it to Iron
Jarvis on this PC (``POST /documents/upload``) and keeps only the returned
path. The box gets back labels. Enter moves the staged files into
``pendingQuickAsk`` with the words, and the answer window's chat page takes
both once (``quick-ask:take``) and sends the files as the turn's attachments
(``dashboard/__tests__/leap-36b-quick-attachments.test.tsx`` drives that half
on the real page).

Nothing here reads the owner's clipboard or screen: every Electron call is a
stand-in. House idiom (``test_desktop_idle_v1333.py``): the shipped functions
are LIFTED out of ``desktop/main.js`` and run under node against stubs.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from tests.test_desktop_idle_v1333 import _decl, _lift, _run, _src, requires_node

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


_DECLS = (
    "QUICK_ASK_TTL_MS",
    "pendingQuickAsk",
    "QUICK_ATTACH_MAX",
    "QUICK_CAPTURE_SETTLE_MS",
    "quickStaged",
    "quickStageGen",
    "quickStageSeq",
    "quickAttachInFlight",
    "quickFront",
    "spotlightHolding",
    "spotlightHasDraft",
)

_FUNCS = (
    "function isFromSpotlight(",
    "function quickChips(",
    "function quickCopiedLabel(",
    "function quickResetStage(",
    "function quickAttachErrorWords(",
    "async function quickUpload(",
    "async function quickReadFile(",
    "async function quickReadForAttach(",
    "async function quickAttach(",
    "function quickDetach(",
    "function spotlightKeepsOnBlur(",
    "function rememberQuickFront(",
    "function quickWait(",
    "function quickCaptureDisplay(",
    "function quickThumbSize(",
    "function quickOwnSourceIds(",
    "function sourceWindowOf(",
    "function pickFrontWindowSource(",
    "function bitmapLooksBlank(",
    "function imageLooksBlank(",
    "async function captureScreen(",
    "function takeQuickAsk(",
    "async function runSpotlightTask(",
)


def _lifted(*, small_cap: bool = False) -> str:
    parts = [_decl(n) for n in _DECLS]
    # The size cap: the real one (20 MB), or a tiny one so a "too large"
    # file costs no disk.
    parts.append("const QUICK_ATTACH_MAX_BYTES = 64;" if small_cap else _decl("QUICK_ATTACH_MAX_BYTES"))
    parts += [_lift(f) for f in _FUNCS]
    return "\n".join(parts)


# Every Electron piece is a stand-in: no real clipboard, screen or dialog.
_STUBS = r"""
const path = require("path");
const fs = require("fs");
const log = [];
const calls = [];
const reads = { text: 0, image: 0, sources: [], dialogs: 0 };
let CLIP_TEXT = "";
let CLIP_IMAGE = null;
const clipboard = {
  readText() { reads.text += 1; return CLIP_TEXT; },
  readImage() { reads.image += 1; return CLIP_IMAGE || { isEmpty() { return true; } }; },
};
function fakeImage(tag, blank) {
  return {
    tag,
    isEmpty() { return false; },
    resize() { return { toBitmap() { return Buffer.alloc(16, blank ? 0 : 200); } }; },
    toPNG() { return Buffer.from("PNG:" + tag); },
  };
}
let WINDOW_SOURCES = [];
let SCREEN_SOURCES = [];
const desktopCapturer = {
  async getSources(opts) {
    reads.sources.push({ types: opts.types, size: opts.thumbnailSize, boxVisible: spotlightWin.visible });
    return opts.types[0] === "window" ? WINDOW_SOURCES : SCREEN_SOURCES;
  },
};
let DIALOG = { canceled: true, filePaths: [] };
const dialog = { async showOpenDialog() { reads.dialogs += 1; return DIALOG; } };
const screen = {
  getCursorScreenPoint() { return { x: 2500, y: 300 }; },
  getDisplayNearestPoint(p) { return p && p.x > 1920 ? { id: 2, size: { width: 1280, height: 720 }, scaleFactor: 1.5 } : { id: 1, size: { width: 1920, height: 1080 }, scaleFactor: 1 }; },
  getPrimaryDisplay() { return { id: 1, size: { width: 1920, height: 1080 }, scaleFactor: 1 }; },
};
let FOCUSED = null;
let OTHER_WINDOWS = [];
const BrowserWindow = {
  getFocusedWindow() { return FOCUSED; },
  getAllWindows() { return [spotlightWin, ...OTHER_WINDOWS]; },
};
const boxContents = { id: 7 };
const spotlightWin = {
  visible: true,
  shows: 0,
  webContents: boxContents,
  isDestroyed() { return false; },
  isVisible() { return this.visible; },
  hide() { this.visible = false; },
  show() { this.visible = true; this.shows += 1; },
  focus() {},
  getMediaSourceId() { return "window:777:0"; },
};
let quickAnswerWin = null;
const fromBox = { sender: boxContents };
const fromElsewhere = { sender: { id: 99 } };
let FAIL = "";
const uploads = [];
async function daemonRequest(method, p, body) {
  calls.push({ method, path: p });
  if (FAIL) throw new Error(FAIL);
  if (p === "/documents/upload") {
    uploads.push({ filename: body.filename, content_b64: body.content_b64 });
    const n = uploads.length;
    return { path: "C:\\home\\uploads\\" + n + "-" + body.filename, name: body.filename, bytes: Buffer.from(body.content_b64, "base64").length };
  }
  return { status: "ok" };
}
function desktopLog(level, line) { log.push(line); }
let answered = 0;
function openQuickAnswer() { answered += 1; }
let NOW = 1000;
const Date = { now: () => NOW };
"""


# ---------------------------------------------------------------------------
# What I copied: main reads it, uploads it, the box gets a label only
# ---------------------------------------------------------------------------

_COPIED = _STUBS + r"""
__LIFTED__
(async () => {
  const out = {};
  const paragraph = "The lessee shall indemnify the lessor. ".repeat(31) + "End.";
  CLIP_TEXT = paragraph;
  out.chars = paragraph.length;
  // A press from a frame that is not the box: refused, the clipboard unread.
  out.refused = await quickAttach(fromElsewhere, { kind: "copied" });
  out.readsAfterRefusal = reads.text;
  // The box's own press.
  out.attached = await quickAttach(fromBox, { kind: "copied" });
  out.uploads = uploads.slice();
  out.calls = calls.slice();
  // Enter: the words and the staged file wait together, once.
  out.submit = await runSpotlightTask("plain English?");
  out.staged = quickStaged.length;
  out.answered = answered;
  out.first = takeQuickAsk(NOW + 5);
  out.second = takeQuickAsk(NOW + 6);
  // A long copy (over 20,000 characters) is a file too, never the words.
  quickResetStage();
  CLIP_TEXT = "x".repeat(25000);
  out.long = await quickAttach(fromBox, { kind: "copied" });
  await runSpotlightTask("summarise");
  out.longTake = takeQuickAsk(NOW + 5);
  out.longUpload = uploads[uploads.length - 1].filename;
  out.longBytes = Buffer.from(uploads[uploads.length - 1].content_b64, "base64").length;
  // A copied PICTURE (Win+Shift+S) goes as a picture.
  quickResetStage();
  CLIP_TEXT = "";
  CLIP_IMAGE = fakeImage("snip", false);
  out.picture = await quickAttach(fromBox, { kind: "copied" });
  // Nothing copied: said in words, nothing uploaded.
  quickResetStage();
  CLIP_IMAGE = null;
  const before = uploads.length;
  out.nothing = await quickAttach(fromBox, { kind: "copied" });
  out.nothingUploaded = uploads.length - before;
  console.log(JSON.stringify(out));
})();
"""


@requires_node
def test_what_i_copied_is_read_and_uploaded_by_main_and_the_box_gets_a_label_only(tmp_path):
    out = _run(_COPIED.replace("__LIFTED__", _lifted()), tmp_path, "copied")
    # Only the box itself may ask; anything else reads nothing.
    assert out["refused"]["ok"] is False and out["readsAfterRefusal"] == 0
    # The press uploads what was copied to Iron Jarvis on this PC, as a file.
    assert [c["path"] for c in out["calls"]] == ["/documents/upload"]
    assert out["uploads"][0]["filename"] == "Copied text.txt"
    sent = base64.b64decode(out["uploads"][0]["content_b64"]).decode("utf-8")
    assert sent.endswith("End.") and len(sent) == out["chars"]
    # The box gets back a LABEL: never the copied words, never the path.
    att = out["attached"]
    assert att["ok"] is True
    assert out["chars"] == 1213
    assert att["chips"] == [{"id": att["chips"][0]["id"], "label": "Copied text, 1,213 characters"}]
    blob = json.dumps(att)
    assert "lessee" not in blob and "uploads" not in blob and "C:" not in blob
    # Enter: the words and the file wait together; taken ONCE.
    assert out["submit"] == {"ok": True, "opened": "answer"}
    assert out["staged"] == 0 and out["answered"] == 1
    first = out["first"]
    assert first["text"] == "plain English?"
    assert [a["name"] for a in first["attachments"]] == ["Copied text.txt"]
    assert first["attachments"][0]["path"].endswith("Copied text.txt")
    assert first["attachments"][0]["bytes"] == out["chars"]
    assert out["second"] == {"text": "", "attachments": []}
    # A long copy is a file too, and the words stay the user's own.
    assert out["long"]["chips"][0]["label"] == "Copied text, 25,000 characters"
    assert out["longTake"]["text"] == "summarise"
    assert out["longUpload"] == "Copied text.txt" and out["longBytes"] == 25000
    # A copied picture goes as a picture.
    assert out["picture"]["chips"][0]["label"] == "Copied picture"
    # Nothing copied: a sentence, nothing uploaded.
    assert out["nothing"]["ok"] is False and out["nothingUploaded"] == 0
    assert out["nothing"]["error"].startswith("Nothing is copied")


# ---------------------------------------------------------------------------
# My screen: the window in front when the key was pressed, the box out of it
# ---------------------------------------------------------------------------

_SCREEN = _STUBS + r"""
__LIFTED__
(async () => {
  const out = {};
  // The key was pressed over another program: nothing of ours was focused.
  quickFront = rememberQuickFront();
  out.front = quickFront;
  // Windows in front-to-back order: the box itself first (it was on top),
  // then our own "Chat beside" (always on top, so ahead of the program),
  // then the program the user was in, then another.
  OTHER_WINDOWS = [{ isDestroyed() { return false; }, getMediaSourceId() { return "window:8412:0"; } }];
  WINDOW_SOURCES = [
    { id: "window:777:0", thumbnail: fakeImage("box", false) },
    { id: "window:8412:0", thumbnail: fakeImage("beside", false) },
    { id: "window:4242:0", thumbnail: fakeImage("pdf", false) },
    { id: "window:5151:0", thumbnail: fakeImage("mail", false) },
  ];
  SCREEN_SOURCES = [
    { id: "screen:1:0", display_id: "1", thumbnail: fakeImage("screen1", false) },
    { id: "screen:2:0", display_id: "2", thumbnail: fakeImage("screen2", false) },
  ];
  out.shot = await quickAttach(fromBox, { kind: "screen" });
  out.firstPicture = Buffer.from(uploads[0].content_b64, "base64").toString();
  out.boxShownAgain = spotlightWin.visible;
  out.holdingAfter = spotlightHolding;
  // One picture per question: a second press replaces the first chip.
  out.again = await quickAttach(fromBox, { kind: "screen" });
  // A window that comes back black (a hardware overlay): the screen under
  // the pointer instead (display 2, where the pointer was).
  WINDOW_SOURCES = [{ id: "window:4242:0", thumbnail: fakeImage("pdf", true) }];
  out.black = await quickAttach(fromBox, { kind: "screen" });
  out.blackPicture = Buffer.from(uploads[uploads.length - 1].content_b64, "base64").toString();
  // The main Iron Jarvis window was the one in front: that window is taken.
  FOCUSED = { isDestroyed() { return false; }, getMediaSourceId() { return "window:3030:0"; } };
  quickFront = rememberQuickFront();
  WINDOW_SOURCES = [
    { id: "window:4242:0", thumbnail: fakeImage("pdf", false) },
    { id: "window:3030:0", thumbnail: fakeImage("main", false) },
  ];
  await quickAttach(fromBox, { kind: "screen" });
  out.mainPicture = Buffer.from(uploads[uploads.length - 1].content_b64, "base64").toString();
  out.sources = reads.sources;
  out.chips = quickChips();
  console.log(JSON.stringify(out));
})();
"""


@requires_node
def test_my_screen_takes_the_window_in_front_with_the_box_out_of_the_picture(tmp_path):
    out = _run(_SCREEN.replace("__LIFTED__", _lifted()), tmp_path, "screen")
    # Remembered at the key press: no window of ours was focused; the pointer.
    assert out["front"] == {"sourceId": "", "cursor": {"x": 2500, "y": 300}}
    assert out["shot"]["ok"] is True
    assert out["shot"]["chips"][0]["label"] == "Screen picture"
    # The program the user was in, never the box (which was hidden first)
    # and never another window of ours that sits on top ("Chat beside").
    assert out["firstPicture"] == "PNG:pdf"
    assert all(s["boxVisible"] is False for s in out["sources"])
    assert out["boxShownAgain"] is True and out["holdingAfter"] == 0
    # At the size of the display the pointer was on (1280x720 at 150 %).
    assert out["sources"][0]["size"] == {"width": 1920, "height": 1080}
    # One per question: the second press replaced the first.
    assert [c["label"] for c in out["again"]["chips"]] == ["Screen picture"]
    assert out["again"]["chips"][0]["id"] != out["shot"]["chips"][0]["id"]
    # A black window falls back to the screen under the pointer.
    assert out["blackPicture"] == "PNG:screen2"
    # Our own main window in front is the one taken.
    assert out["mainPicture"] == "PNG:main"
    assert [c["label"] for c in out["chips"]] == ["Screen picture"]


# ---------------------------------------------------------------------------
# Add a file / drop: main reads the file; folders, big files and fakes refused
# ---------------------------------------------------------------------------

_FILES = _STUBS + r"""
__LIFTED__
(async () => {
  const out = {};
  const dir = process.argv[2];
  const small = path.join(dir, "lease.txt");
  const big = path.join(dir, "big.bin");
  fs.writeFileSync(small, "short lease");
  fs.writeFileSync(big, Buffer.alloc(65, 1));
  out.drop = await quickAttach(fromBox, { kind: "drop", path: small });
  out.dropName = uploads[0].filename;
  out.folder = await quickAttach(fromBox, { kind: "drop", path: dir });
  out.big = await quickAttach(fromBox, { kind: "drop", path: big });
  out.relative = await quickAttach(fromBox, { kind: "drop", path: "lease.txt" });
  out.noPath = await quickAttach(fromBox, { kind: "drop" });
  out.unknown = await quickAttach(fromBox, { kind: "everything" });
  // Add a file: the picker is main's own; cancelled adds nothing.
  out.cancel = await quickAttach(fromBox, { kind: "file" });
  DIALOG = { canceled: false, filePaths: [small] };
  out.picked = await quickAttach(fromBox, { kind: "file" });
  out.dialogs = reads.dialogs;
  // Up to four per question.
  await quickAttach(fromBox, { kind: "drop", path: small });
  await quickAttach(fromBox, { kind: "drop", path: small });
  out.fifth = await quickAttach(fromBox, { kind: "drop", path: small });
  out.count = quickStaged.length;
  // Remove one by its chip (only from the box).
  out.removeElsewhere = quickDetach(fromElsewhere, { id: quickStaged[0].id });
  out.removed = quickDetach(fromBox, { id: quickStaged[0].id });
  // Iron Jarvis not running: said in words, the raw text only in the log.
  FAIL = "connect ECONNREFUSED 127.0.0.1:8787";
  out.down = await quickAttach(fromBox, { kind: "drop", path: small });
  FAIL = "";
  out.log = log;
  console.log(JSON.stringify(out));
})();
"""


@requires_node
def test_a_dropped_or_picked_file_is_read_by_main_and_only_a_file_is_added(tmp_path):
    script = _FILES.replace("__LIFTED__", _lifted(small_cap=True))
    f = tmp_path / "files.js"
    f.write_text(script, encoding="utf-8")
    import subprocess

    # Run FROM the folder that holds lease.txt, so the relative "lease.txt"
    # exists: only the absolute-path guard can refuse it.
    proc = subprocess.run(
        ["node", str(f), str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        cwd=str(tmp_path),
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["drop"]["ok"] is True and out["drop"]["chips"][0]["label"] == "lease.txt"
    assert out["dropName"] == "lease.txt"
    assert out["folder"]["ok"] is False and "folder" in out["folder"]["error"]
    assert out["big"]["ok"] is False and "too large" in out["big"]["error"]
    for refused in ("relative", "noPath", "unknown"):
        assert out[refused]["ok"] is False, refused
    assert out["relative"]["error"] == "That can't be added. Drop a file from a folder."
    assert out["noPath"]["error"] == "That can't be added. Drop a file from a folder."
    assert out["cancel"]["ok"] is True and len(out["cancel"]["chips"]) == 1
    assert out["picked"]["ok"] is True and len(out["picked"]["chips"]) == 2
    assert out["dialogs"] == 2
    assert out["fifth"]["ok"] is False and out["fifth"]["error"].startswith("Up to 4")
    assert out["count"] == 4
    assert out["removeElsewhere"]["ok"] is False
    assert out["removed"]["ok"] is True and len(out["removed"]["chips"]) == 3
    assert out["down"]["ok"] is False
    assert out["down"]["error"] == "Iron Jarvis isn't running yet. Open the main window."
    assert any("ECONNREFUSED" in line for line in out["log"])


# ---------------------------------------------------------------------------
# A fresh box starts empty; a stale press never joins the next question
# ---------------------------------------------------------------------------

_STALE = _STUBS + r"""
__LIFTED__
(async () => {
  const out = {};
  CLIP_TEXT = "copied before";
  // The box is reset (the key opened it fresh) while an upload is on its way.
  const pending = quickAttach(fromBox, { kind: "copied" });
  quickResetStage();
  out.late = await pending;
  out.stagedAfterLate = quickStaged.length;
  // An Enter while a press is still adding: told to wait, nothing sent.
  quickAttachInFlight = 1;
  out.early = await runSpotlightTask("too soon");
  out.earlyPending = pendingQuickAsk;
  quickAttachInFlight = 0;
  // The box stays on screen when it holds something (a click away to start
  // a drag keeps it); an empty one hides as before.
  out.keepsEmpty = spotlightKeepsOnBlur();
  spotlightHasDraft = true;
  out.keepsDraft = spotlightKeepsOnBlur();
  spotlightHasDraft = false;
  await quickAttach(fromBox, { kind: "copied" });
  out.keepsChip = spotlightKeepsOnBlur();
  quickResetStage();
  out.keepsAfterReset = spotlightKeepsOnBlur();
  console.log(JSON.stringify(out));
})();
"""


@requires_node
def test_a_reset_box_drops_a_late_press_and_an_early_enter_waits(tmp_path):
    out = _run(_STALE.replace("__LIFTED__", _lifted()), tmp_path, "stale")
    assert out["late"]["ok"] is False and out["stagedAfterLate"] == 0
    assert out["early"]["ok"] is False and out["earlyPending"] is None
    assert out["keepsEmpty"] is False
    assert out["keepsDraft"] is True and out["keepsChip"] is True
    assert out["keepsAfterReset"] is False


# ---------------------------------------------------------------------------
# Static: the box never reads the clipboard; the channels are wired and checked
# ---------------------------------------------------------------------------


def test_the_box_bridge_exposes_no_clipboard_read_and_sends_files_not_paths():
    preload = _read("desktop/spotlight-preload.js")
    html = _read("desktop/spotlight.html")
    assert "clipboard" not in preload.lower()
    assert "navigator.clipboard" not in html and "execCommand" not in html
    # A drop's path is read from a REAL dropped file in the preload; the page
    # hands over the File, never a path it made up.
    assert "webUtils.getPathForFile(file)" in preload
    assert re.search(r'attach:\s*\(kind\)\s*=>\s*ipcRenderer\.invoke\("spotlight:attach",\s*\{\s*kind\s*\}\)', preload)
    # The three presses, in plain words.
    for words in ("What I copied", "My screen", "Add a file"):
        assert words in html, words
    # A chip with no words says so; the presses rest while the question is
    # sent (a press landing after Enter would never go with it).
    assert '"Type your question first."' in html
    assert "b.disabled = adding > 0 || sending;" in html
    # A dropped file never replaces the box's page.
    assert 'e.preventDefault()' in html and '"drop"' in html and '"dragover"' in html
    body = _lift("function createSpotlightWindow(")
    assert 'webContents.on("will-navigate"' in body
    assert "spotlightKeepsOnBlur()" in body


def test_the_attach_channels_answer_only_the_box():
    src = _src()
    for ch in ('"spotlight:attach"', '"spotlight:detach"', '"spotlight:draft"'):
        assert f"ipcMain.handle({ch}" in src or f"ipcMain.on({ch}" in src, ch
    assert "isFromSpotlight(event)" in _lift("async function quickAttach(")
    assert "isFromSpotlight(event)" in _lift("function quickDetach(")
    # The draft yes/no is the box's own too.
    j = src.index('ipcMain.on("spotlight:draft"')
    assert "if (isFromSpotlight(event)) spotlightHasDraft" in src[j : j + 200]
    # The submit is the box's own too.
    i = src.index('ipcMain.handle("spotlight:submit"')
    assert "isFromSpotlight(" in src[i : i + 300]
    # The screen picture is taken only by the press: its definition and the
    # one call in the "My screen" branch, nothing else.
    assert src.count("captureScreen(") == 2
    assert "await captureScreen()" in _lift("async function quickReadForAttach(")
    toggle = _lift("function toggleSpotlight(")
    assert "rememberQuickFront()" in toggle and "quickResetStage()" in toggle
    assert "captureScreen" not in toggle and "clipboard" not in toggle
