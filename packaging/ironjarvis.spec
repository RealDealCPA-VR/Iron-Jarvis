# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — freeze the Iron Jarvis daemon into a STANDALONE Windows
onedir application (`ironjarvis.exe`) that runs with NO Python/uv installed.

Build:
    pyinstaller packaging/ironjarvis.spec --noconfirm \
        --distpath packaging/dist --workpath packaging/build

Output: packaging/dist/ironjarvis/ironjarvis.exe  (+ _internal/ bundle)

Run the daemon (offline, mock provider):
    packaging/dist/ironjarvis/ironjarvis.exe serve --port 8799 --root <state_dir>
"""

import os
import sys

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
)

# SPECPATH is injected by PyInstaller and points at this file's directory, so
# the build works regardless of the current working directory.
ENTRY = os.path.join(SPECPATH, "ironjarvis_entry.py")
SRC = os.path.join(SPECPATH, os.pardir, "src")

hiddenimports: list[str] = []
datas: list = []
binaries: list = []


def _collect(pkg: str) -> None:
    """collect_all() a package, tolerating ones that aren't installed."""
    try:
        d, b, h = collect_all(pkg)
    except Exception as exc:  # pragma: no cover - build-time only
        print(f"[ironjarvis.spec] skip collect_all({pkg!r}): {exc}")
        return
    datas.extend(d)
    binaries.extend(b)
    hiddenimports.extend(h)


# --- The whole iron_jarvis package -----------------------------------------
# platform.py registers every SQLModel table by importing its package at module
# load; pull in EVERY submodule so nothing is missed by static analysis.
hiddenimports += collect_submodules("iron_jarvis")
# Bundled non-Python data (skills/builtin/*/SKILL.md, py.typed).
datas += collect_data_files("iron_jarvis")

# --- Help-page guides (v1.198.0) + the Guide's corpus (v1.223.0) ------------
# routes/helpdocs.py serves the first three to the dashboard's Help page and
# guide/corpus.py retrieves over ALL of them for the built-in Iron Jarvis
# Guide persona, both reading from sys._MEIPASS/ijdocs when frozen — a frozen
# build without them would 404 every guide forever and leave the Guide
# answering from nothing (it says so, but it is a worse product). The list is
# `iron_jarvis.guide.BUNDLED_DOCS`, imported here so the bundle can never
# drift from what the Guide expects. EXACTLY these allowlisted files, never a
# docs/*.md glob: the TOFIX/audit/plan files in docs/ must not ship to users.
sys.path.insert(0, os.path.join(SPECPATH, os.pardir, "src"))
from iron_jarvis.guide.corpus import BUNDLED_DOCS as _GUIDE_DOCS  # noqa: E402

for _slug, _rel, _title in _GUIDE_DOCS:
    datas.append((os.path.join(SPECPATH, os.pardir, *_rel.split("/")), "ijdocs"))

# --- Core runtime stack (collect everything: submodules + data + metadata) --
for pkg in (
    "fastapi",
    "starlette",
    "uvicorn",
    "sqlmodel",
    "sqlalchemy",
    "pydantic",
    "pydantic_core",
    "cryptography",
    "apscheduler",      # cron scheduler — started at daemon boot (lifespan)
    "anyio",
    "click",
    "typer",
    "rich",
    "httpx",
    "httpcore",
    "h11",
    "tomli_w",
    "yaml",             # pyyaml — skills frontmatter
    "websockets",       # Slack Socket Mode CLIENT (outbound wss:// — two-way
                        # Slack with no public URL); also uvicorn's ws impl
):
    _collect(pkg)

# numpy (MockEmbedder) — binaries are handled by PyInstaller's built-in hook;
# collect runtime submodules while excluding numpy/**/tests and numpy.f2py
# (unused test suites and Fortran wrapper generator).
_EXCLUDED_SQLA_DIALECTS = (
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.mysql",
    "sqlalchemy.dialects.oracle",
    "sqlalchemy.dialects.mssql",
)


def _keep_numpy_submodule(name: str) -> bool:
    parts = name.split(".")
    if "tests" in parts:
        return False
    if name == "numpy.f2py" or name.startswith("numpy.f2py."):
        return False
    return True


def _keep_hiddenimport(name: str) -> bool:
    if any(name == p or name.startswith(p + ".") for p in _EXCLUDED_SQLA_DIALECTS):
        return False
    if name.startswith("numpy.") and not _keep_numpy_submodule(name):
        return False
    return True


hiddenimports += collect_submodules("numpy", filter=_keep_numpy_submodule)
hiddenimports += ["greenlet"]  # SQLAlchemy's optional C-accel dependency

# anthropic SDK — the headline Claude provider (AnthropicAdapter imports it).
# Bundled so a user's Claude key works in the standalone app with no rebuild.
# (OpenAI/Google adapters use raw httpx — no SDK needed; openai stays excluded.)
_collect("anthropic")

# --- uvicorn[standard]: protocol/lifespan impls loaded dynamically by name --
hiddenimports += [
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "uvicorn.loops.asyncio",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
]
# Note: websockets submodules/datas/binaries are already collected via _collect("websockets") above.
hiddenimports += ["httptools"]  # optional fast HTTP parser (uvicorn standard)
# Next leaps 11-a: the QR code of the phone's pairing address (pure Python,
# imported inside routes/phone._qr_svg).
hiddenimports += ["segno"]

# --- Vosk: bundled OFFLINE speech-to-text (real-time voice dictation) --------
# vosk ships a native libvosk shared library + its own data; collect_all pulls
# the Python package AND the native lib so `import vosk` works in the FROZEN
# daemon. The speech MODEL is NOT bundled here — it's large and ships as an
# Electron extraResource (desktop/resources/vosk-model), pointed at by the
# IRONJARVIS_VOSK_MODEL env. Voice is a no-op if either is missing, so a build
# without vosk installed degrades gracefully (the daemon still boots).
_collect("vosk")

# --- PyAV: the decoder for phone voice notes (10-a) --------------------------
# A voice note from Telegram, Slack or email is OGG (Opus), M4A, MP3 or WebM;
# this PC has no ffmpeg, and PyAV's wheel carries its own ffmpeg libraries.
# Only the audio-worker child imports it (iron_jarvis/audio_worker.py), so a
# malformed file can only crash that child. collect_all pulls the native libs
# (av.libs / *.dll) with the package; the `doctor` check "phone_voice_notes"
# decodes the one-second clip that ships in iron_jarvis/comm/assets (the
# collect_data_files("iron_jarvis") above carries it) through the
# frozen exe's own audio-worker, so a build that lost a library says so.
_collect("av")

# --- SSH/SFTP (lazily imported by the remote LTM source) --------------------
# paramiko pulls native crypto helpers (bcrypt, pynacl -> _sodium, cffi); collect
# all three so `import paramiko` works in the FROZEN daemon (it's imported lazily
# only when a remote-SSH memory source is actually used).
for pkg in ("paramiko", "bcrypt", "nacl"):
    _collect(pkg)

# --- Document libraries (lazily imported in iron_jarvis.documents) ----------
# Included so doc read/write tools work out of the box. They add modest size;
# drop any you don't need from this tuple to shrink the bundle.
for pkg in ("pypdf", "docx", "openpyxl", "pptx", "fpdf", "PIL", "xlrd"):
    _collect(pkg)

# pikepdf (v1.154.0) — TRUE in-place PDF redaction. A NATIVE wheel (it wraps
# qpdf), so collect_all is required to pull the extension module and its
# bundled shared libraries; the CLAUDE.md rule about native deps needing spec
# entries is exactly what the terminals feature shipped dead for once. Its
# absence is survivable — documents/redact falls back to the rebuild path and
# says so — but a silently missing pikepdf would turn every packaged redaction
# back into the reflowed output this release exists to replace.
_collect("pikepdf")

# pdf_inspector (v1.176.0) — per-PAGE scan routing. A NATIVE Rust/PyO3
# extension, so collect_all is required for the same reason pikepdf is. Its
# absence is survivable BY DESIGN (documents/pdf_classify returns None and
# needs_ocr falls back to the whole-document heuristic), but a silently missing
# copy would quietly restore the exact blindness this release fixes: a mixed
# return whose stapled-in scanned pages read as empty. The fallback is what
# keeps that survivable; the spec entry is what keeps it from happening.
_collect("pdf_inspector")

# winrt (C-05) — the Windows OCR bindings documents/local_ocr.py uses to read
# scans ON THIS PC before any vision model is asked. A namespace package whose
# per-namespace modules are NATIVE .pyd extensions (`winrt._winrt_windows_*`),
# imported lazily inside functions — PyInstaller's analysis cannot see them, so
# collect_all + an explicit submodule sweep are both required. Its absence is
# survivable BY DESIGN (local_ocr.available() is False and every scan goes to
# the vision model exactly as before C-05), which is exactly why a silently
# missing copy would never be noticed without the doctor's "local_ocr" check.
if sys.platform == "win32":
    _collect("winrt")
    hiddenimports += collect_submodules("winrt")

# pywin32 (v1.466.0) -- the bridge iron_jarvis/excel_worker.py (and, since idea
# 32-a, iron_jarvis/office_worker.py, for Word) uses to reach an
# Excel the user has open. Imported lazily inside the worker's functions, so
# the analysis cannot see it. Native (pythoncom/pywintypes DLLs): its absence
# is survivable (the live-Excel tools say the bridge is missing), which is why
# the doctor has a "live_excel" check.
if sys.platform == "win32":
    hiddenimports += [
        "pythoncom", "pywintypes", "win32com", "win32com.client", "win32com.client.dynamic",
        "win32com.client.gencache", "win32timezone", "win32gui", "win32process", "win32api",
    ]

# comtypes + Windows UI Automation (next leaps 35-a) -- iron_jarvis/
# desktop_worker.py reads other programs' windows through UIAutomationCore.
# comtypes writes Python code for a type library the first time it is asked
# for it (comtypes.gen.*); a packaged app must never do that at run time, so
# it is made HERE, at build time, and bundled. The child answers "no_library"
# when it is missing, and the doctor's "desktop_read" check says so.
if sys.platform == "win32":
    import comtypes.client as _ct_client

    _ct_client.GetModule("UIAutomationCore.dll")
    import comtypes.gen.UIAutomationClient  # noqa: F401 -- proves it was made

    _collect("comtypes")
    hiddenimports += collect_submodules("comtypes")
    hiddenimports += collect_submodules("comtypes.gen")

# --- markitdown: structure-preserving PDF/office -> Markdown -----------------
# Lazily imported inside iron_jarvis.documents.pdf_markdown (only when a PDF is
# ingested into memory), so the daemon still BOOTS without any of these. But
# `import markitdown` eagerly pulls magika (an onnxruntime model) for content
# sniffing, so the whole stack must be bundled or structured conversion fails at
# runtime. NOTE: the converter falls back to flattened pypdf text on ANY import/
# convert error, so a missed dep here degrades PDF fidelity — it does NOT break
# ingestion. onnxruntime + magika carry native libs + an .onnx model (data), so
# collect_all is required to pull those non-Python artifacts.
for pkg in (
    "markitdown",
    "magika",          # ships an onnx model as package data
    "onnxruntime",     # native runtime for magika, and the natural voice (37-a, tts_worker.py)
    "pdfminer",        # pdfminer.six — markitdown's PDF text backend
    "pdfplumber",
    "pypdfium2",
    "markdownify",
    "bs4",             # beautifulsoup4 — markitdown HTML handling
    "mammoth",         # docx -> HTML for the Word-faithful document preview
    "cobble",          # mammoth's pure-python data-class dependency
):
    _collect(pkg)

# --- Windows terminals (PTY) — lazily `import winpty` at runtime -------------
if os.name == "nt":
    hiddenimports += collect_submodules("winpty")
    # CRITICAL: pywinpty's ConPTY backend spawns the shell inside a pseudo-
    # console HOSTED BY OpenConsole.exe; the legacy backend needs
    # winpty-agent.exe. collect_submodules/collect_all pull in winpty's .py +
    # .dll + .pyd but NOT these .exe helpers, so a frozen daemon creates a
    # pseudoconsole with no host and EVERY shell dies instantly (~1s) →
    # the dashboard terminal shows "session closed" and no work can be done.
    # Bundle the .exe helpers next to winpty's DLLs (its package dir, which is
    # _internal/winpty/ at runtime — where pywinpty looks for them).
    try:
        import winpty as _wp

        _wpdir = os.path.dirname(_wp.__file__)
        for _f in ("OpenConsole.exe", "winpty-agent.exe", "winpty.dll", "conpty.dll"):
            _p = os.path.join(_wpdir, _f)
            if os.path.exists(_p):
                datas.append((_p, "winpty"))
                print(f"[ironjarvis.spec] bundled winpty helper: {_f}")
    except Exception as exc:  # noqa: BLE001
        print(f"[ironjarvis.spec] WARN could not bundle winpty helpers: {exc}")

# --- Playwright: the IJ harness's AGENT BROWSER (v1.376.0) --------------------
# harness/page_browser drives the installed Microsoft Edge through Playwright's
# async API. Playwright is a Python package PLUS a driver it starts as a child:
# playwright/driver/node.exe and playwright/driver/package/ (cli.js + lib, ~15
# MB). Those are DATA files, which a bare import never pulls — the terminals
# feature once shipped dead for exactly this shape (helpers PyInstaller did not
# see). collect_all bundles the package, its submodules and the driver; pyee
# and greenlet are its own imports. No browser is bundled: the agent's browser
# is the user's installed Edge (`executable_path`), so PLAYWRIGHT_BROWSERS_PATH
# (which Playwright sets to "0" when frozen) is never read. Check after a
# build: `ironjarvis.exe page-browser-check http://127.0.0.1:<port>/` must
# print "ok": true (daemon/cli.py).
_collect("playwright")
hiddenimports += ["pyee", "pyee.asyncio"]
# v1.376.0 review (item 8): Playwright's own node.exe (88 MiB) is NOT
# shipped. The desktop app hands the daemon its own Electron
# (IRONJARVIS_PLAYWRIGHT_NODE, desktop/main.js) and harness/page_browser runs
# the driver on it with ELECTRON_RUN_AS_NODE=1 — measured: Electron 42.5.0 is
# Node 24.17.0 (the driver needs >= 18) and drives Edge exactly as node.exe
# did. Check after a build, with that variable set to the app's exe:
# `ironjarvis.exe page-browser-check http://127.0.0.1:<port>/` -> "ok": true.
# It is taken out of the ANALYSED lists below (a.datas / a.binaries): the
# package's own PyInstaller hook collects the driver as well, so filtering
# the lists handed to Analysis left it in (measured: node.exe still shipped).


def _not_playwright_node(entry) -> bool:
    """False for Playwright's own node.exe, whatever list it rides in (an
    Analysis TOC entry is (dest, src, kind); a collect_all one (src, dest))."""
    names = [str(part).replace("\\", "/").lower() for part in entry[:2]]
    return not any(n.endswith("playwright/driver/node.exe") for n in names)


_BLOAT_KEEP_PREFIXES = ("iron_jarvis/", "ijdocs/", "playwright/", "vosk/", "winpty/", "magika/", "onnxruntime/")
_BLOAT_DIR_PARTS = frozenset(("tests", "testing", "benchmarks", "examples"))
_BLOAT_EXTS = (".pyi", ".pxd", ".pyx", ".c", ".h", ".hpp")


def _not_bloat_data(entry) -> bool:
    """Drop non-runtime third-party test suites, type stubs, and C headers from
    a.datas so updates extract and scan fewer files with zero behaviour change."""
    dest = str(entry[0]).replace("\\", "/").lower()
    if dest.startswith(_BLOAT_KEEP_PREFIXES):
        return True
    parts = dest.split("/")
    if any(p in _BLOAT_DIR_PARTS for p in parts[:-1]):
        return False
    if dest.endswith(_BLOAT_EXTS):
        return False
    return True

# --- The SEALED ROOM (next leaps 29-a) ----------------------------------------
# Night tasks' commands run in a room driven through the `docker` / `podman`
# CLI as a child process (sandbox/room.py): nothing to bundle, and the docker
# library's exclusion below does not touch it. Check after a build, on a PC
# with Docker Desktop or Podman (Linux containers):
# `ironjarvis.exe room-check --pull` must print "ok": true (daemon/cli.py);
# it starts one room `ij-room-<tag>-check-…` and removes all it made. (Its
# modules ride `collect_submodules("iron_jarvis")` above.) 29-c: on Linux the
# room bubblewrap makes (the system's `bwrap`, nothing bundled) is proved from
# the INSTALLED .deb's service by `scripts/linux_room_check.sh`
# (`ironjarvis room-check --bubblewrap`), run by `scripts/linux_app_check.sh`.

# --- Excludes: heavy OPTIONAL deps the daemon must boot WITHOUT --------------
# All are imported lazily (only when a real key / opt-in feature is used), so
# excluding them keeps the daemon booting offline on the mock provider.
#   docker -> docker sandbox only (the sealed room never needs it)
#   anthropic / openai -> real LLM key only (mock is the default provider)
# (playwright left this list in v1.376.0: the agent's browser, above.)
# Re-include any of these by deleting it here and rebuilding.
excludes = [
    "docker",
    "openai",
    # Dev / notebook / GUI toolchains never used by the daemon.
    "tkinter",
    "matplotlib",
    "pytest",
    "IPython",
    "notebook",
    # Unused numpy test suites / Fortran wrapper generator (~150 submodules).
    "numpy.f2py",
    "numpy.tests",
    "numpy._core.tests",
    "numpy.linalg.tests",
    "numpy.random.tests",
    "numpy.fft.tests",
    "numpy.ma.tests",
    "numpy.polynomial.tests",
    "numpy.lib.tests",
    "numpy.typing.tests",
    "numpy.matrixlib.tests",
    "numpy._pyinstaller.tests",
    # Unused SQLAlchemy non-SQLite database dialects (daemon is SQLite-only).
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.mysql",
    "sqlalchemy.dialects.oracle",
    "sqlalchemy.dialects.mssql",
]

hiddenimports = [h for h in hiddenimports if _keep_hiddenimport(h)]

a = Analysis(
    [ENTRY],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# v1.376.0 review (item 8): no node.exe of Playwright's (see above), and strip
# non-runtime third-party test suites/headers/stubs to keep installs lean.
a.datas = [e for e in a.datas if _not_playwright_node(e)]
a.datas = [e for e in a.datas if _not_bloat_data(e)]
a.binaries = [e for e in a.binaries if _not_playwright_node(e)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # onedir: binaries live in _internal/
    name="ironjarvis",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,            # the daemon logs to stdout/stderr
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ironjarvis",
)

# --- The connected apps' bridge (v1.538.0, fourth review group 29: MS2/MS3) --
# Claude desktop, Claude Code and Codex start Iron Jarvis's bridge from their
# own settings. Naming the daemon's exe inside the install folder cut them off
# at every update and Quit (the installer and the desktop's sweep stop every
# program in that folder), and on a Linux AppImage that path is a temporary
# mount. So the bridge is its OWN small one-file program, built from
# mcpserver/stdio_shim.py ITSELF: it is standard library only, and importing
# it through the package would pull in mcpserver/__init__ -> jsonrpc -> most of
# the app. The daemon copies it to <home>/bridge/ at start
# (mcpserver/apps.ensure_bridge) once `--check` answers, and only when the
# content id below changed (every release re-signs, so the bytes always do).
# Output: packaging/dist/bridge/ironjarvis-bridge(.exe) + bridge-id.txt, which
# desktop/package.json ships to resources/bridge/ and desktop/afterPack.js
# requires. Pins: tests/test_fourth_review_bridge_packaging_v1538.py.
BRIDGE_SCRIPT = os.path.join(SRC, "iron_jarvis", "mcpserver", "stdio_shim.py")
BRIDGE_NAME = "ironjarvis-bridge"  # NEVER "ironjarvis": a pin keeps the two apart
BRIDGE_DIR = "bridge"
BRIDGE_ID_FILE = "bridge-id.txt"
BRIDGE_EXCLUDES = ["iron_jarvis", "ssl"]  # it only ever talks to 127.0.0.1 over http
#: The bridge starts once per connected app's session; a bundle past this
#: means something big was pulled in by mistake.
BRIDGE_MAX_BYTES = 25 * 1024 * 1024


def _bridge_content_id(data: bytes) -> str:
    """The bridge's content id: lowercase sha256 of stdio_shim.py with its line
    endings made LF. The SAME as ``mcpserver.apps.bridge_content_id`` (a test
    pins the two agree); spelled here because the spec must not import the app."""
    import hashlib

    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


bridge_a = Analysis(
    [BRIDGE_SCRIPT],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=BRIDGE_EXCLUDES,
    noarchive=False,
    optimize=0,
)
# Fail the BUILD when the bridge pulled in the app or TLS after all.
_bridge_leaks = sorted(
    entry[0]
    for entry in list(bridge_a.pure) + list(bridge_a.binaries)
    if os.path.basename(str(entry[0])).split(".")[0] in ("iron_jarvis", "ssl", "_ssl")
)
if _bridge_leaks:
    raise SystemExit(f"[ironjarvis.spec] the bridge must not bundle {_bridge_leaks}")

bridge_pyz = PYZ(bridge_a.pure)

# A one-file EXE is written straight into DISTPATH; point it at
# DISTPATH/bridge for this one build (PyInstaller makes the folder), then put
# DISTPATH back.
from PyInstaller.config import CONF as _CONF  # noqa: E402

_distpath = _CONF["distpath"]
_CONF["distpath"] = os.path.join(DISTPATH, BRIDGE_DIR)
try:
    bridge_exe = EXE(
        bridge_pyz,
        bridge_a.scripts,
        bridge_a.binaries,
        bridge_a.datas,
        [],
        name=BRIDGE_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=True,  # it speaks JSON-RPC over stdin/stdout
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
finally:
    _CONF["distpath"] = _distpath

_bridge_size = os.path.getsize(bridge_exe.name)
if _bridge_size > BRIDGE_MAX_BYTES:
    raise SystemExit(
        f"[ironjarvis.spec] the bridge is {_bridge_size} bytes, over {BRIDGE_MAX_BYTES}: "
        "something big was bundled into it"
    )
with open(BRIDGE_SCRIPT, "rb") as _fh:
    _bridge_id = _bridge_content_id(_fh.read())
with open(os.path.join(DISTPATH, BRIDGE_DIR, BRIDGE_ID_FILE), "w", encoding="ascii", newline="\n") as _fh:
    _fh.write(_bridge_id + "\n")
print(f"[ironjarvis.spec] bridge: {bridge_exe.name} ({_bridge_size} bytes, id {_bridge_id})")
