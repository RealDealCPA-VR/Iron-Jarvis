"""Other apps connected to Iron Jarvis (v1.528.0): Claude desktop and Codex.

Claude desktop keeps its Chat-tab conversations on claude.ai, so Iron Jarvis
cannot read them from this PC. Instead the owner CONNECTS the app: one press
adds Iron Jarvis to that app's own list of connectors, and from then on the
app's model records each chat it has (``chat_record``) and can look up the
owner's work (``work_search``). Codex gets the same connector; its chats are
already read from its own files, so a Codex report only adds a summary.

THE KEY. Each connected app holds its OWN key: 32 random bytes, accepted at
``POST /mcp`` and nowhere else, opening ONE box (``record``: the two tools
above, ``mcpserver/server.CAPABILITY_TOOLS``) and nothing more: no browser,
no memory tools, no files, no shell. Unlike a Build pane's key (memory only,
it dies with its terminal) an app's key must outlive restarts, because the
app keeps running the bridge long after: so its DIGEST is kept in
``<home>/secrets/app-connections.json`` and the key itself in
``<home>/secrets/app-<app>.key``, where the bridge reads it
(``IRONJARVIS_MCP_TOKEN_FILE``). The key never appears in the other app's
config, in a command line, a log line, an event or an answer. Disconnect
deletes both, and the key stops working at once.

THE BRIDGE (v1.538.0). The entry names ``<home>/bridge/ironjarvis-bridge``,
a copy of the shipped program refreshed at every start (:func:`ensure_bridge`),
so an update or Quit never cuts a connected app; with no checked copy it
names the daemon's own ``mcp-stdio`` as before.

THE OTHER APP'S CONFIG is changed only by the owner's press (and, once, by
the start-up move to the bridge, :func:`migrate_entries`, decision D7), only
by adding or removing Iron Jarvis's own entry (named :data:`SERVER_NAME`),
and safely:

* Claude desktop: ``claude_desktop_config.json`` (``mcpServers``), read as
  JSON and written back whole (atomically) with every other key as it was.
* Codex: ``config.toml``, where Iron Jarvis adds ONE marked block at the end
  and removes its own tables from that block (v1.538.0, OT6: anything else
  written inside the markers stays); every other byte stays as it was. The
  new text must parse as TOML before it is written, and a removal must parse
  as the file minus Iron Jarvis's entry, or nothing is written.
* A copy of the file as it was is kept in ``<home>/backups/other-apps/``
  before every change (the newest 3 per file, OT10).
* A busy file is tried 3 times over about 3 s (C-OT-1).
* v1.643.0: a refused change says Claude desktop is using the file ONLY when
  Claude desktop is running. When it is not, a swap Windows refuses ("Access
  is denied") is written into the file in place instead, and every write is
  read back before the press says it worked.
* A connector of the same name that Iron Jarvis did not write is never
  overwritten or removed (the press is refused and says so).

TESTS never touch the developer's own apps: ``tests/conftest.py`` points
:data:`TEST_ROOT` at an empty folder for the whole session, and Codex's home
is already isolated there (``CODEX_HOME``).

BLOCKING (file reads and writes): a route calls these off the event loop.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..core.logging import get_logger

logger = get_logger(__name__)

APP_CLAUDE = "claude-desktop"
APP_CODEX = "codex"
#: v1.530.0: Claude Code itself (a terminal, and Claude desktop's Code tab,
#: which reads Claude Code's own settings, not Claude desktop's). Its settings
#: are changed ONLY through its own command (``claude mcp add`` / ``remove``):
#: Claude Code rewrites its settings file all the time, so Iron Jarvis only
#: READS it, to check the entry.
APP_CLAUDE_CODE = "claude-code"
#: v1.807.0 (P2-10): Cursor, VS Code, and OpenCode one-click Connect targets
#: reusing ``mcp/import_sources.py`` config paths.
APP_CURSOR = "cursor"
APP_VSCODE = "vscode"
APP_OPENCODE = "opencode"
APPS: tuple[str, ...] = (
    APP_CLAUDE,
    APP_CODEX,
    APP_CLAUDE_CODE,
    APP_CURSOR,
    APP_VSCODE,
    APP_OPENCODE,
)
LABELS = {
    APP_CLAUDE: "Claude desktop",
    APP_CODEX: "Codex",
    APP_CLAUDE_CODE: "Claude Code",
    APP_CURSOR: "Cursor",
    APP_VSCODE: "VS Code",
    APP_OPENCODE: "OpenCode",
}
#: The most one ``claude mcp`` command may take.
CLI_TIMEOUT_S = 30.0
#: The connector's name in the other app's own list.
SERVER_NAME = "iron-jarvis"
#: The box an app's key opens (``mcpserver/server.CAPABILITY_TOOLS``).
CAPABILITY = "record"
#: Next leaps 44-a (D-44.2): the second box, "hand Jarvis tasks"
#: (``mcpserver/app_work``). An app's key holds it only while the owner's
#: switch for THAT app is on (``work`` on the app's row of the state file,
#: off until the owner turns it on, off again after a Disconnect).
WORK_CAPABILITY = "work"
#: The grant's pane id: ``app:<app>`` (``reported.SESSION_PREFIX`` reads it
#: back off ``mcp:app:<app>``).
PANE_PREFIX = "app:"
TOKEN_FILE_ENV = "IRONJARVIS_MCP_TOKEN_FILE"
TOKEN_BYTES = 32

#: v1.538.0 (MS2, MS3): the small program a connected app starts. It lives in
#: ``<home>/bridge/``, OUTSIDE the install folder an update must replace (and,
#: on a Linux AppImage, outside the temporary mount), and its file name is
#: never the daemon's (the installer and the desktop's sweep kill
#: ``ironjarvis.exe`` by name). Built from ``stdio_shim.py`` alone.
BRIDGE_STEM = "ironjarvis-bridge"
#: One line beside the program: its content id (:func:`bridge_content_id`).
BRIDGE_ID_FILE = "bridge-id.txt"
#: What ``ironjarvis-bridge --check`` prints (and exits 0): no network, no key.
BRIDGE_OK_LINE = "ironjarvis-bridge ok"
#: Tests and a dev run: the folder holding the shipped program and its id.
BRIDGE_DIR_ENV = "IRONJARVIS_BRIDGE_DIR"
#: The most one ``--check`` run may take (Defender may scan a new program).
BRIDGE_CHECK_TIMEOUT_S = 20.0
#: ``os.replace`` of a just-written program may meet a scanner holding it.
SWAP_TRIES = 5
SWAP_PAUSE_S = 0.5
#: C-OT-1: another app's settings file busy for a moment is tried 3 times.
WRITE_TRIES = 3
WRITE_PAUSE_S = 1.5
#: OT10 (D15): the newest copies of another app's settings file kept.
KEEP_COPIES = 3

#: The waits above, injected (tests pass a recorder; never a real sleep).
_sleep = time.sleep


def _utcnow() -> datetime:
    """The clock the kept copies are stamped with (tests inject it)."""
    return datetime.now(timezone.utc)

#: Set by ``tests/conftest.py``: every other app's file is looked for under
#: this folder instead of the real one.
TEST_ROOT: str | None = None

CODEX_BEGIN = "# >>> Iron Jarvis connector (added by Iron Jarvis; Disconnect in Iron Jarvis removes it) >>>"
CODEX_END = "# <<< Iron Jarvis connector <<<"

NOT_INSTALLED = "{label} is not set up on this PC, so there is nothing to connect."
NOT_ANOTHER = "{label} already has a tool named \"iron-jarvis\" that Iron Jarvis did not add, so it was left as it is."
UNREADABLE = "{label}'s settings file could not be read, so nothing was changed: {why}"
NOT_WRITTEN = "{label}'s settings file could not be changed, so nothing was changed: {why}"
#: v1.639.1: Windows answers "Access is denied" (WinError 5) when Iron Jarvis
#: swaps a new copy in over a file Claude desktop holds open. Closing its
#: window is not enough: Claude desktop keeps running by the clock.
CLAUDE_IN_USE_WHY = "Claude desktop is still running"
#: v1.645.0: every Claude desktop failure ends with ONE plain step that fixes
#: it. ``{press}`` is the button to press again (Connect or Remove).
FIX_QUIT_CLAUDE = (
    "To fix it: right-click the Claude icon by the clock (it may be under the ^ arrow) and choose Quit, "
    "then press {press} again.")
FIX_MAYBE_QUIT_CLAUDE = (
    "To fix it: if there is a Claude icon by the clock (it may be under the ^ arrow), right-click it and "
    "choose Quit, then press {press} again.")
FIX_READ_ONLY = (
    "To fix it: in File Explorer, right-click {path}, choose Properties, untick Read-only, press OK, "
    "then press {{press}} again.")
FIX_PERMISSION = (
    "To fix it: in File Explorer, right-click {path}, choose Properties, then Security, and give your "
    "Windows account Full control (or ask whoever looks after this PC), then press {{press}} again.")
CLAUDE_IN_USE = (
    "Claude desktop is still running in the background (closing its window does not quit it), so nothing "
    "was changed. " + FIX_QUIT_CLAUDE.format(press="Connect"))
#: v1.643.0: the refusal is blamed on Claude desktop only when it is running.
#: Seen on an office PC: Claude desktop quit, and the swap still refused.
READ_ONLY_WHY = "the file is set to read-only"
CLAUDE_READ_ONLY = "Claude desktop's settings file is set to read-only, so nothing was changed. {fix}"
CLAUDE_BLOCKED = (
    "Windows did not let Iron Jarvis change Claude desktop's settings file ({why}), so nothing was changed. "
    "Claude desktop is not running, so it is not the cause: your Windows account may not be allowed to "
    "change this file, or security software stopped it. {fix}")
CLAUDE_MAYBE_IN_USE = (
    "Claude desktop's settings file could not be changed ({why}), so nothing was changed. Claude desktop "
    "may still be running in the background. {fix}")
#: The write went through but the file read back different.
NOT_KEPT_WHY = "the file did not keep the change"
UNKNOWN_APP = "Iron Jarvis connects to Claude desktop, Claude Code, Codex, Cursor, VS Code or OpenCode."
#: 44-a: the switch "Let <app> hand Jarvis tasks" needs the app connected.
NOT_CONNECTED_FOR_TASKS = "{label} is not connected, so it cannot hand Jarvis tasks. Connect it first."
CLI_FAILED = "Claude Code did not take the change, so nothing was changed: {why}"
NO_CLI_IN_TESTS = "A test never runs the real claude program."
#: OT4: Disconnect has already cut the key when the other app's file cannot be
#: changed, so "nothing was changed" would be false. ``{why}`` is the reason
#: the change failed (kept on :class:`AppConnectError`).
CUT_OFF_ENTRY_LEFT = (
    "{label} can no longer reach Iron Jarvis, but its settings still list it ({why}). "
    "Quit {label} fully, then press Remove.")
#: v1.645.0: the same for Claude desktop, ending with the step that fixes it.
CUT_OFF_ENTRY_FIX = "{label} can no longer reach Iron Jarvis, but its settings still list it ({why}). {fix}"
CUT_OFF_CLI_LEFT = (
    "Claude Code can no longer reach Iron Jarvis, but Claude Code did not take it off its list ({why}). "
    "Press Remove to try again.")
#: OT4: Connect again ran ``claude mcp remove`` and then ``add`` failed.
READD_FAILED = (
    "Claude Code took Iron Jarvis off its list but did not add it back ({why}). "
    "Press Connect Claude Code again.")
#: OT6: removing Iron Jarvis's own Codex tables would not give back the file
#: minus those tables, so nothing is written (a copy is kept first).
CODEX_CANNOT_UNDO = (
    "Codex's settings changed in a way Iron Jarvis cannot safely undo, so its file was left as it is. "
    "Remove \"iron-jarvis\" in Codex's settings yourself; a copy of the file is in Iron Jarvis's "
    "backups folder.")
CUT_OFF_CODEX_CANNOT_UNDO = (
    "Codex can no longer reach Iron Jarvis, but its settings still list it: they changed in a way "
    "Iron Jarvis cannot safely undo, so its file was left as it is. Remove \"iron-jarvis\" in Codex's "
    "settings yourself; a copy of the file is in Iron Jarvis's backups folder.")

#: MS5: what each app needs after Connect (the route adds it after
#: "<label> is connected.").
AFTER_CONNECT = {
    APP_CLAUDE: "Restart Claude desktop to start using it.",
    APP_CODEX: "New Codex chats use it; restart Codex if it is open.",
    APP_CLAUDE_CODE: "New Claude Code sessions use it; one that is open now needs a restart.",
    APP_CURSOR: "Restart Cursor (or reload its MCP servers) to start using it.",
    APP_VSCODE: "New VS Code chats use it; reload VS Code if it is open.",
    APP_OPENCODE: "New OpenCode sessions use it; restart OpenCode if it is open.",
}


class AppConnectError(Exception):
    """A connect or disconnect that failed, in a plain sentence. ``why`` keeps
    the plain reason it was raised with (OT4), so a caller can re-word it."""

    def __init__(self, message: str, *, why: str = "", whole: bool = False,
                 fix: str = "") -> None:
        super().__init__(message)
        self.why = why or message
        #: The sentence already says everything (OT6): never wrapped again.
        self.whole = whole
        #: v1.645.0: the one plain step that fixes it ("To fix it: ...") with
        #: ``{press}`` left for the button the owner presses again, so Remove
        #: can re-word a failure and keep the step.
        self.fix = fix


def _os_why(exc: OSError) -> str:
    """The plain reason a file could not be read or written."""
    if getattr(exc, "winerror", None) in (32, 33):  # sharing / lock violation
        return "the file is in use"
    return exc.strerror or "it is locked"


def _in_use(exc: OSError) -> bool:
    """Another program holds the file: a sharing or lock violation, or the
    "Access is denied" Windows gives when a file held open is replaced."""
    return getattr(exc, "winerror", None) in (5, 32, 33)


#: Where Claude desktop's own program lives on Windows (lower case): the
#: Squirrel install and any Microsoft Store (MSIX) package. Claude Code's
#: program is also ``claude.exe``, so the name alone proves nothing: one in a
#: Claude Code folder is skipped, one anywhere else makes it "cannot tell".
_CLAUDE_DESKTOP_DIRS = ("\\anthropicclaude\\", "\\windowsapps\\")
_CLAUDE_CODE_DIRS = ("\\.local\\bin\\", "\\claude-code\\", "\\npm\\", "\\node_modules\\", "\\.claude\\")


def _claude_running() -> "bool | None":
    """Is Claude desktop running on this PC? ``None`` when it cannot be told
    (not Windows, the process list cannot be read, a ``claude.exe`` whose
    folder cannot be read, or a test run). Tests replace this function."""
    if TEST_ROOT or sys.platform != "win32":
        return None
    try:
        import psutil  # noqa: PLC0415

        unsure = False
        for proc in psutil.process_iter(["name", "exe"]):
            name = (proc.info.get("name") or "").lower()
            if name != "claude.exe":
                continue
            exe = (proc.info.get("exe") or "").lower()
            if not exe:
                unsure = True
            elif any(d in exe for d in _CLAUDE_DESKTOP_DIRS):
                return True
            elif not any(d in exe for d in _CLAUDE_CODE_DIRS):
                unsure = True
        return None if unsure else False
    except Exception:  # noqa: BLE001 - any failure is "cannot tell"
        logger.debug("could not read the process list", exc_info=True)
        return None


def _read_only(path: Path) -> bool:
    try:
        return path.is_file() and not os.access(path, os.W_OK)
    except OSError:
        return False


def _press(fix: str, press: str) -> str:
    """The fix step with the button's name in (no ``format``: a path may hold braces)."""
    return fix.replace("{press}", press)


def _claude_write_failed(label: str, exc: OSError, *, connecting: bool,
                         running: "bool | None") -> AppConnectError:
    """Claude desktop's settings file could not be changed, in plain words.
    Claude desktop is named as the cause only when it is running."""
    path = claude_config_path()
    logger.info("Claude desktop's settings file was not changed (winerror %s, running %s)",
                getattr(exc, "winerror", None), running)
    def failed(message: str, why: str, fix: str) -> AppConnectError:
        if not connecting:  # Remove re-words it and keeps the step (``fix``)
            message = NOT_WRITTEN.format(label=label, why=why) + (" " + _press(fix, "Remove") if fix else "")
        return AppConnectError(message, why=why, fix=fix)

    if running is True and _in_use(exc):
        return failed(CLAUDE_IN_USE, CLAUDE_IN_USE_WHY, FIX_QUIT_CLAUDE)
    if running is False:
        if _read_only(path):
            fix = FIX_READ_ONLY.format(path=path)
            return failed(CLAUDE_READ_ONLY.format(fix=_press(fix, "Connect")), READ_ONLY_WHY, fix)
        why = _os_why(exc)
        fix = FIX_PERMISSION.format(path=path)
        return failed(CLAUDE_BLOCKED.format(why=why, fix=_press(fix, "Connect")), why, fix)
    why = _os_why(exc)
    if _in_use(exc) or why == NOT_KEPT_WHY:
        fix = FIX_MAYBE_QUIT_CLAUDE
        return failed(CLAUDE_MAYBE_IN_USE.format(why=why, fix=_press(fix, "Connect")), why, fix)
    return failed(NOT_WRITTEN.format(label=label, why=why), why, "")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# where the other apps keep their settings
# --------------------------------------------------------------------------- #
def claude_config_path() -> Path:
    """Claude desktop's ``claude_desktop_config.json`` on this system."""
    if TEST_ROOT:
        return Path(TEST_ROOT) / "Claude" / "claude_desktop_config.json"
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "Claude" / "claude_desktop_config.json"


def codex_config_path() -> Path:
    """Codex's ``config.toml`` (``CODEX_HOME``, else ``~/.codex``)."""
    home = (os.environ.get("CODEX_HOME") or "").strip()
    if home:
        return Path(home) / "config.toml"
    if TEST_ROOT:
        return Path(TEST_ROOT) / ".codex" / "config.toml"
    return Path.home() / ".codex" / "config.toml"


def claude_code_config_path() -> Path:
    """Claude Code's own settings file (``.claude.json`` in
    ``CLAUDE_CONFIG_DIR``, else in the home folder). READ only."""
    if TEST_ROOT:
        return Path(TEST_ROOT) / ".claude.json"
    home = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(home) / ".claude.json" if home else Path.home() / ".claude.json"


def cursor_config_path() -> Path:
    """Cursor's global ``~/.cursor/mcp.json`` (reusing ``mcp/import_sources.py``)."""
    if TEST_ROOT:
        return Path(TEST_ROOT) / ".cursor" / "mcp.json"
    from ..mcp import import_sources as _imp

    home = _imp._home() or Path.home()
    return home / ".cursor" / "mcp.json"


def vscode_config_path() -> Path:
    """VS Code's user ``Code/User/mcp.json`` (reusing ``mcp/import_sources.py``)."""
    if TEST_ROOT:
        return Path(TEST_ROOT) / "Code" / "User" / "mcp.json"
    from ..mcp import import_sources as _imp

    base = _imp.app_data_dir()
    if base is None:
        base = Path.home() / ".config"
    return base / "Code" / "User" / "mcp.json"


def opencode_config_path() -> Path:
    """OpenCode's global ``opencode.jsonc`` or ``opencode.json`` (reusing ``mcp/import_sources.py``)."""
    if TEST_ROOT:
        test_dir = Path(TEST_ROOT) / "opencode"
        for name in ("opencode.jsonc", "opencode.json"):
            cand = test_dir / name
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
        return test_dir / "opencode.json"
    from ..mcp import import_sources as _imp

    all_files = [
        p for p in _imp._opencode_global_files()
        if p.suffix.lower() in (".jsonc", ".json")
    ]
    for p in all_files:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    json_defaults = [p for p in all_files if p.name.lower() == "opencode.json"]
    if json_defaults:
        return json_defaults[0]
    json_fallback = [p for p in all_files if p.suffix.lower() == ".json"]
    if json_fallback:
        return json_fallback[0]
    base = _imp.app_data_dir() or (Path.home() / ".config")
    return base / "opencode" / "opencode.json"


def config_path(app: str) -> Path:
    if app == APP_CLAUDE:
        return claude_config_path()
    if app == APP_CODEX:
        return codex_config_path()
    if app == APP_CLAUDE_CODE:
        return claude_code_config_path()
    if app == APP_CURSOR:
        return cursor_config_path()
    if app == APP_VSCODE:
        return vscode_config_path()
    if app == APP_OPENCODE:
        return opencode_config_path()
    raise AppConnectError(UNKNOWN_APP)


def claude_cli() -> "list[str] | None":
    """The argv prefix that starts Claude Code, or None (not installed).
    Through the Code view's own lookup, the one chokepoint tests replace."""
    from ..hosted.process import binary_for

    return binary_for("claude-code")


def run_cli(argv: list[str]) -> tuple[int, str]:
    """Run one ``claude`` command through the bounded process helper:
    ``(exit code, its words)``. Tests replace this; with ``TEST_ROOT`` set
    the real one refuses (a test never runs the real program)."""
    if TEST_ROOT:
        raise AppConnectError(NO_CLI_IN_TESTS)
    from ..core import procs

    res = procs.run(argv, timeout=CLI_TIMEOUT_S)
    if getattr(res, "timed_out", False):
        return 124, "it did not answer in time"
    words = (res.stdout or b"").decode("utf-8", "replace") + (res.stderr or b"").decode("utf-8", "replace")
    return int(res.returncode), words.strip()


def installed(app: str) -> bool:
    """Is the app set up on this PC? (Its settings folder exists; for Claude
    Code, its program is installed.)"""
    if app == APP_CLAUDE_CODE:
        return claude_cli() is not None
    try:
        return config_path(app).parent.is_dir()
    except AppConnectError:
        return False


def launch_argv(url: str, home: Any = None) -> tuple[str, list[str]]:
    """``(command, args)`` that start Iron Jarvis's bridge.

    v1.538.0 (MS2, MS3): the checked copy in ``<home>/bridge/`` when there is
    one (it outlives updates and the AppImage mount). Otherwise, the way back:
    the packaged app runs its own hidden ``mcp-stdio`` command; a source
    checkout runs the module (``terminals/recipes.CodexRecipe._shim_launch``'s
    two shapes)."""
    if home is not None:
        bridge = installed_bridge(home)
        if bridge is not None:
            return str(bridge), [url]
    if getattr(sys, "frozen", False):
        return sys.executable, ["mcp-stdio", url]
    return sys.executable, ["-m", "iron_jarvis.mcpserver.stdio_shim", url]


# --------------------------------------------------------------------------- #
# the bridge program (v1.538.0, MS2 / MS3)
# --------------------------------------------------------------------------- #
def bridge_content_id(source_bytes: bytes) -> str:
    """The bridge's content id: the lowercase sha256 of ``stdio_shim.py``'s
    bytes with CRLF line endings made LF. The build writes it beside the
    program (``bridge-id.txt``); a re-signed program with the same source has
    the same id, so it is never copied again for nothing."""
    return hashlib.sha256(bytes(source_bytes).replace(b"\r\n", b"\n")).hexdigest()


def _exe_suffix() -> str:
    return ".exe" if sys.platform == "win32" else ""


def bridge_name() -> str:
    """``ironjarvis-bridge.exe`` (Windows) or ``ironjarvis-bridge``."""
    return BRIDGE_STEM + _exe_suffix()


def bridge_path(home: Any) -> Path:
    """Where the connected apps' bridge lives: ``<home>/bridge/<name>``."""
    return Path(home) / "bridge" / bridge_name()


def shipped_bridge_dir() -> "Path | None":
    """The folder the install ships the bridge in, or None (a source run:
    the entry stays the module, as before). ``IRONJARVIS_BRIDGE_DIR`` first;
    frozen, the daemon is ``<resources>/daemon/ironjarvis(.exe)``, so it is
    ``<resources>/bridge``."""
    env = (os.environ.get(BRIDGE_DIR_ENV) or "").strip()
    if env:
        return Path(env)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent / "bridge"
    return None


def _read_id(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8").strip().splitlines()
    except (OSError, ValueError):
        return ""
    return lines[0].strip().lower() if lines else ""


def installed_bridge(home: Any) -> "Path | None":
    """The checked copy in ``<home>/bridge/``, or None. Its id file is written
    only after a copy answered ``--check`` and was swapped in."""
    dest = bridge_path(home)
    if dest.is_file() and _read_id(dest.parent / BRIDGE_ID_FILE):
        return dest
    return None


def _bridge_answers(path: Path) -> bool:
    """Does the program at ``path`` answer ``--check`` (exit 0, the one ok
    line)? Through the bounded process helper; never raises."""
    from ..core import procs

    try:
        res = procs.run([str(path), "--check"], timeout=BRIDGE_CHECK_TIMEOUT_S)
    except (OSError, ValueError):
        return False
    if getattr(res, "timed_out", False) or int(res.returncode) != 0:
        return False
    out = (res.stdout or b"").decode("utf-8", "replace").strip()
    return out == BRIDGE_OK_LINE


@dataclass(frozen=True)
class BridgeState:
    """What :func:`ensure_bridge` found or did."""

    #: A checked copy is in ``<home>/bridge/`` (the entries name it).
    installed: bool
    #: Its path ("" when there is none).
    path: str
    #: Its content id ("" when there is none).
    content_id: str
    #: This call swapped a new copy in.
    changed: bool = False
    #: Why nothing was swapped in, in plain words (the log, the doctor).
    note: str = ""


_bridge_lock = threading.Lock()


def _sweep_old(folder: Path, name: str) -> None:
    """Old copies renamed aside while they ran, and a ``.new`` a stopped run
    left: removed when free (a copy still running stays until a later start)."""
    try:
        items = list(folder.iterdir())
    except OSError:
        return
    for item in items:
        if item.name.startswith(BRIDGE_STEM + ".old-") or item.name == name + ".new":
            try:
                item.unlink()
            except OSError:
                pass


def _aside_name(folder: Path) -> Path:
    n = 1
    while (folder / f"{BRIDGE_STEM}.old-{n}{_exe_suffix()}").exists():
        n += 1
    return folder / f"{BRIDGE_STEM}.old-{n}{_exe_suffix()}"


def ensure_bridge(home: Any) -> BridgeState:
    """Copy the shipped bridge to ``<home>/bridge/`` when its content id
    differs from the installed one, and only once the new copy answered
    ``--check``. BLOCKING (a file copy and one bounded child run): the daemon
    calls it off the event loop. Never raises.

    The new copy is written as ``<name>.new`` and checked first; a copy that
    fails is removed and the installed one (if any) stays, so with no checked
    bridge the entries keep naming the daemon's own ``mcp-stdio`` (the way
    back). On Windows the installed copy may be RUNNING (a connected app
    started it): a running program may be renamed, not overwritten, so it is
    renamed aside first and removed once free. The swap is tried again a few
    times, because a scanner may hold the just-written file."""
    home = Path(home)
    dest = bridge_path(home)
    folder = dest.parent
    with _bridge_lock:
        _sweep_old(folder, dest.name)
        have = _read_id(folder / BRIDGE_ID_FILE) if dest.is_file() else ""

        def state(changed: bool = False, note: str = "") -> BridgeState:
            cid = _read_id(folder / BRIDGE_ID_FILE) if dest.is_file() else ""
            return BridgeState(bool(cid), str(dest) if cid else "", cid, changed, note)

        src_dir = shipped_bridge_dir()
        if src_dir is None:
            return state(note="Iron Jarvis runs from its source, so there is no bridge program to copy.")
        src = src_dir / bridge_name()
        want = _read_id(src_dir / BRIDGE_ID_FILE)
        if not src.is_file() or not want:
            logger.warning("the connector bridge is missing from %s", src_dir)
            return state(note="The bridge program is missing from this install.")
        if want == have:
            return state()
        new = folder / (dest.name + ".new")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, new)
            if sys.platform != "win32":
                os.chmod(new, 0o755)
        except OSError as exc:
            logger.warning("the connector bridge could not be copied: %s", _os_why(exc))
            _unlink_quietly(new)
            return state(note="The bridge program could not be copied.")
        if not _bridge_answers(new):
            logger.warning("the new connector bridge did not answer its check; the current one stays")
            _unlink_quietly(new)
            return state(note="The new bridge program did not answer its check, so it was not used.")
        aside: "Path | None" = None
        if sys.platform == "win32" and dest.exists():
            try:
                aside = _aside_name(folder)
                os.replace(dest, aside)
            except OSError as exc:
                logger.warning("the running connector bridge could not be moved aside: %s", _os_why(exc))
                _unlink_quietly(new)
                return state(note="The bridge program in use could not be replaced.")
        swapped = False
        for attempt in range(SWAP_TRIES):
            try:
                os.replace(new, dest)
                swapped = True
                break
            except OSError:
                if attempt + 1 < SWAP_TRIES:
                    _sleep(SWAP_PAUSE_S)
        if not swapped:
            if aside is not None:
                try:
                    os.replace(aside, dest)
                except OSError:
                    pass
            _unlink_quietly(new)
            logger.warning("the connector bridge could not be swapped in")
            return state(note="The bridge program in use could not be replaced.")
        try:
            _atomic_write(folder / BRIDGE_ID_FILE, want + "\n")
        except OSError as exc:
            logger.warning("the connector bridge's id could not be written: %s", _os_why(exc))
        if aside is not None:
            _unlink_quietly(aside)  # still running: a later start removes it
        logger.info("the connector bridge was updated")
        return state(changed=True)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def migrate_entries(home: Any, url: "str | None" = None) -> list[str]:
    """D7: at start, once a checked bridge is installed, each connected app
    whose OWN entry names another program is moved to the bridge (same key
    file; a copy of its settings kept first), and its row asks for one restart
    (``first_used_at`` is cleared). Under the Connect lock, so a press cannot
    race it. Returns the apps moved. BLOCKING; never raises."""
    if url is None:
        from ..platform import own_mcp_url

        url = own_mcp_url()
    return AppConnections(home).migrate_entries(url)


# --------------------------------------------------------------------------- #
# the keys
# --------------------------------------------------------------------------- #
_locks_guard = threading.Lock()
_home_locks: dict[str, tuple[threading.Lock, threading.Lock]] = {}


def _locks_for(home: Path) -> tuple[threading.Lock, threading.Lock]:
    """One pair of locks per home folder, shared by every
    :class:`AppConnections` on it (the daemon's own and the start-up
    migration's)."""
    try:
        key = os.path.normcase(str(home.resolve()))
    except OSError:
        key = os.path.normcase(str(home))
    with _locks_guard:
        pair = _home_locks.get(key)
        if pair is None:
            pair = _home_locks[key] = (threading.Lock(), threading.Lock())
        return pair


class AppConnections:
    """The connected apps' keys (digests on disk, the key in its own file).

    v1.538.0 (MS7): two locks. ``_lock`` covers ONLY the state file and the
    key files (read on every call, so it is never held long); ``_change_lock``
    serialises Connect, Disconnect and the start-up move (D7), and is held
    across the change to the other app's settings and the ``claude mcp`` runs,
    so a slow Connect never holds up a connected app's calls."""

    def __init__(self, home: Any) -> None:
        self.home = Path(home)
        self._lock, self._change_lock = _locks_for(self.home)

    # files --------------------------------------------------------------
    @property
    def _state_path(self) -> Path:
        return self.home / "secrets" / "app-connections.json"

    def key_path(self, app: str) -> Path:
        return self.home / "secrets" / f"app-{app}.key"

    def _read_state(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out: dict[str, dict[str, str]] = {}
        for app, row in (data.items() if isinstance(data, dict) else []):
            if app in APPS and isinstance(row, dict) and isinstance(row.get("sha256"), str):
                out[app] = {"sha256": row["sha256"], "minted_at": str(row.get("minted_at") or "")}
                # C-OT-2: kept, or the next press's write-back would lose it.
                if isinstance(row.get("first_used_at"), str) and row["first_used_at"]:
                    out[app]["first_used_at"] = row["first_used_at"]
                # 44-a: ON only when the file says exactly true.
                if row.get(WORK_CAPABILITY) is True:
                    out[app][WORK_CAPABILITY] = True
        return out

    def _write_state(self, state: dict[str, dict[str, str]]) -> None:
        _atomic_write(self._state_path, json.dumps(state, indent=2, sort_keys=True))

    # the door -----------------------------------------------------------
    def resolve(self, token: str) -> Any:
        """The grant a connected app's key names, or None (constant time)."""
        if not token:
            return None
        digest = _digest(token).encode("ascii")
        with self._lock:
            state = self._read_state()
        match = ""
        for app, row in state.items():
            if hmac.compare_digest(row["sha256"].encode("ascii"), digest):
                match = app
        if not match:
            return None
        if not state[match].get("first_used_at"):
            self.note_first_use(match, sha256=state[match]["sha256"])
        return self._grant(match, state[match])

    def _grant(self, app: str, row: dict[str, Any]) -> Any:
        """The grant of ``app``'s key, its boxes read from its row as it is
        NOW: "record", and (44-a) "work" only while the owner's switch is on."""
        from ..browser.panetokens import PaneGrant

        try:
            minted = datetime.fromisoformat(row["minted_at"])
        except ValueError:
            minted = datetime.now(timezone.utc)
        boxes = {CAPABILITY: True}
        if row.get(WORK_CAPABILITY) is True:
            boxes[WORK_CAPABILITY] = True
        return PaneGrant(
            pane_id=PANE_PREFIX + app,
            capabilities=MappingProxyType(boxes),
            minted_at=minted,
            live=True,
        )

    def grant_now(self, pane_id: str) -> Any:
        """44-a: the grant of a connected app's key AS IT IS NOW (the switch
        read again), or None when the app is no longer connected. The tools
        door's recheck after a card reads this."""
        app = str(pane_id or "")[len(PANE_PREFIX):] if str(pane_id or "").startswith(PANE_PREFIX) else ""
        if not app:
            return None
        with self._lock:
            row = self._read_state().get(app)
        return self._grant(app, row) if row is not None else None

    def tasks_on(self, app: str) -> bool:
        """44-a (D-44.2): may ``app`` hand Iron Jarvis tasks NOW? Only a
        connected app whose switch the owner turned on."""
        with self._lock:
            row = self._read_state().get(str(app or ""))
        return bool(row) and row.get(WORK_CAPABILITY) is True

    def set_tasks(self, app: str, on: bool) -> bool:
        """44-a: the owner's switch "Let <app> hand Jarvis tasks". Returns
        whether it was on before. Turning it ON needs a connected app
        (:data:`NOT_CONNECTED_FOR_TASKS`); OFF always works."""
        if app not in APPS:
            raise AppConnectError(UNKNOWN_APP)
        with self._lock:
            state = self._read_state()
            row = state.get(app)
            was = bool(row) and row.get(WORK_CAPABILITY) is True
            if row is None:
                if on:
                    raise AppConnectError(NOT_CONNECTED_FOR_TASKS.format(label=LABELS[app]))
                return was
            if on:
                row[WORK_CAPABILITY] = True
            else:
                row.pop(WORK_CAPABILITY, None)
            if was != bool(on):
                self._write_state(state)
        return was

    def has_pane(self, pane_id: str) -> bool:
        app = str(pane_id or "")[len(PANE_PREFIX):] if str(pane_id or "").startswith(PANE_PREFIX) else ""
        with self._lock:
            return bool(app) and app in self._read_state()

    def connected(self) -> set[str]:
        with self._lock:
            return set(self._read_state())

    def note_first_use(self, app: str, *, sha256: str = "") -> None:
        """C-OT-2: the app's key was used for the first time since Connect
        (or since the start-up move): written ONCE per key, never per call.
        ``resolve`` calls it, so every request through ``POST /mcp`` counts.
        ``sha256``: only for that key (a press may have replaced it since)."""
        with self._lock:
            state = self._read_state()
            row = state.get(app)
            if row is None or row.get("first_used_at") or (sha256 and row["sha256"] != sha256):
                return
            row["first_used_at"] = _now()
            try:
                self._write_state(state)
            except OSError as exc:
                logger.warning("could not note the first use of %s's key: %s", LABELS.get(app, app), _os_why(exc))

    # connect / disconnect ------------------------------------------------
    def connect(self, app: str, url: str) -> dict[str, Any]:
        """Mint the app's key and add Iron Jarvis to the app's connectors.
        A second press replaces the key (the app must be restarted)."""
        if app not in APPS:
            raise AppConnectError(UNKNOWN_APP)
        if not installed(app):
            raise AppConnectError(NOT_INSTALLED.format(label=LABELS[app]))
        token = secrets.token_urlsafe(TOKEN_BYTES)
        key_path = self.key_path(app)
        with self._change_lock:
            ensure_bridge(self.home)  # a press before the start-up step ran
            command, args = launch_argv(url, self.home)
            entry = {"command": command, "args": args, "env": {TOKEN_FILE_ENV: str(key_path)}}
            # The other app's file first: a refusal there leaves no key behind.
            # Outside ``_lock``: Claude Code's own command may take a while.
            _add_entry(app, entry, self.home)
            with self._lock:
                _atomic_write(key_path, token)
                state = self._read_state()
                # 44-a: a second press (a new key for the SAME connected app)
                # keeps the owner's "hand Jarvis tasks" switch as it was.
                kept = (state.get(app) or {}).get(WORK_CAPABILITY) is True
                # A new key: no first use yet (the row says so).
                state[app] = {"sha256": _digest(token), "minted_at": _now()}
                if kept:
                    state[app][WORK_CAPABILITY] = True
                self._write_state(state)
        logger.info("connected %s to Iron Jarvis", LABELS[app])
        return self.status_of(app)

    def disconnect(self, app: str) -> dict[str, Any]:
        """Remove Iron Jarvis from the app's connectors and end its key.
        Also the row's Remove (OT4): with no key left, it only removes our own
        entry."""
        if app not in APPS:
            raise AppConnectError(UNKNOWN_APP)
        with self._change_lock:
            with self._lock:
                state = self._read_state()
                state.pop(app, None)
                # The key goes first: whatever happens to the other file, the
                # app can no longer reach Iron Jarvis.
                self._write_state(state)
                try:
                    self.key_path(app).unlink()
                except FileNotFoundError:
                    pass
            if installed(app):
                try:
                    _remove_entry(app, self.home)
                except AppConnectError as exc:
                    # OT4: the key is gone, so "nothing was changed" is false.
                    if exc.whole and app == APP_CODEX:
                        raise AppConnectError(CUT_OFF_CODEX_CANNOT_UNDO, why=exc.why) from exc
                    if app == APP_CLAUDE_CODE:
                        raise AppConnectError(CUT_OFF_CLI_LEFT.format(why=exc.why), why=exc.why) from exc
                    if exc.fix:
                        raise AppConnectError(
                            CUT_OFF_ENTRY_FIX.format(label=LABELS[app], why=exc.why,
                                                     fix=_press(exc.fix, "Remove")),
                            why=exc.why, fix=exc.fix) from exc
                    raise AppConnectError(
                        CUT_OFF_ENTRY_LEFT.format(label=LABELS[app], why=exc.why), why=exc.why) from exc
        logger.info("disconnected %s from Iron Jarvis", LABELS[app])
        return self.status_of(app)

    def migrate_entries(self, url: str) -> list[str]:
        """See the module function :func:`migrate_entries` (D7)."""
        bridge = installed_bridge(self.home)
        if bridge is None:
            return []  # the way back: nothing moves before a checked copy
        moved: list[str] = []
        with self._change_lock:
            for app in sorted(self.connected()):
                try:
                    if not installed(app):
                        continue
                    entry = _our_entry(app)
                    if entry is None or not _stale(entry, bridge):
                        continue
                    new = {"command": str(bridge), "args": [url],
                           "env": {TOKEN_FILE_ENV: str(self.key_path(app))}}
                    _add_entry(app, new, self.home)
                except (AppConnectError, OSError) as exc:
                    # Claude Code's ``add`` failing after its ``remove`` leaves
                    # the row "entry_missing": it says Connect again.
                    why = exc.why if isinstance(exc, AppConnectError) else _os_why(exc)
                    logger.warning("could not move %s to the connector bridge: %s", LABELS[app], why)
                    continue
                with self._lock:
                    state = self._read_state()
                    if app in state:
                        state[app].pop("first_used_at", None)  # the row asks for one restart
                        self._write_state(state)
                moved.append(app)
        if moved:
            logger.info("moved %d connected app(s) to the connector bridge", len(moved))
        return moved

    def status_of(self, app: str) -> dict[str, Any]:
        with self._lock:
            state = self._read_state()
        present = False
        try:
            present = _entry_present(app)
        except AppConnectError:
            present = False
        connected = app in state and present
        stale = False
        if connected:
            entry = _our_entry(app)
            stale = entry is not None and _stale(entry, Path(launch_argv("", self.home)[0]))
        return {
            "app": app,
            "label": LABELS[app],
            "installed": installed(app),
            "connected": connected,
            # Connected here but the app's own list lost the entry (the owner
            # removed it there, or reinstalled the app): Connect puts it back.
            "entry_missing": app in state and not present,
            # OT4: our entry is still in the app's list but its key is gone
            # (a Disconnect that could not change the file): Remove finishes it.
            "entry_left": app not in state and present,
            # MS2 / MS3: the entry names another program than the current one
            # (an older install's, or a mount that is gone).
            "entry_stale": stale,
            # C-OT-2: connected, and the app has not used its key yet.
            "waiting_for_app": connected and not state[app].get("first_used_at"),
            # 44-a (D-44.2): the owner's "Let <app> hand Jarvis tasks" switch.
            WORK_CAPABILITY: app in state and state[app].get(WORK_CAPABILITY) is True,
        }

    def status(self) -> list[dict[str, Any]]:
        return [self.status_of(app) for app in APPS]


# --------------------------------------------------------------------------- #
# the other apps' files
# --------------------------------------------------------------------------- #
def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_in_place(path: Path, text: str) -> None:
    """Write ``text`` into the EXISTING file (no swap). Used only when Windows
    refused the swap and the app is not running: replacing a file needs the
    right to delete it, which a file owned by another account or guarded by
    security software may refuse while writing it is still allowed. On a
    failure part way, the file is put back as it was."""
    before = path.read_bytes()
    try:
        with open(path, "r+b") as fh:
            fh.write(text.encode("utf-8"))
            fh.truncate()
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        try:
            with open(path, "r+b") as fh:
                fh.write(before)
                fh.truncate()
        except OSError:
            logger.warning("could not put %s back after a failed write; a copy is in the backups folder",
                           path.name)
        raise


def _check_kept(path: Path, text: str) -> None:
    """Read the file back: the press says it worked only if it did."""
    try:
        kept = path.read_bytes()
    except OSError as exc:
        raise OSError(exc.errno, NOT_KEPT_WHY) from exc
    if kept != text.encode("utf-8"):
        raise OSError(0, NOT_KEPT_WHY)


def _write_other(path: Path, text: str, *, in_place: bool = False) -> None:
    """C-OT-1: write ANOTHER app's settings file, tried :data:`WRITE_TRIES`
    times over about 3 s when it is busy (the app writing its own settings at
    that moment). Iron Jarvis's own files go through :func:`_atomic_write`.

    v1.643.0: with ``in_place`` (the app is not running, or it is Codex), a
    swap Windows refuses with "Access is denied" is written into the file in
    place instead. Either way the file is read back before returning."""
    for attempt in range(WRITE_TRIES):
        try:
            _atomic_write(path, text)
            break
        except OSError as exc:
            if attempt + 1 >= WRITE_TRIES:
                if in_place and getattr(exc, "winerror", None) == 5 and path.is_file() and not _read_only(path):
                    logger.info("the swap of %s was refused; writing it in place", path.name)
                    try:
                        _write_in_place(path, text)
                    except OSError:
                        raise exc from None  # the swap's reason is the one to give
                    break
                raise
            _sleep(WRITE_PAUSE_S)
    _check_kept(path, text)


_COPY_STAMP = re.compile(r"\d{8}-\d{6}")


def _keep_copy(path: Path, home: Path) -> None:
    """The file as it was, before Iron Jarvis changes it. OT10 (D15): only
    the newest :data:`KEEP_COPIES` copies of that file are kept (Iron Jarvis's
    own copies in its own folder; they may hold the other app's tokens)."""
    if not path.is_file():
        return
    stamp = _utcnow().strftime("%Y%m%d-%H%M%S")
    folder = home / "backups" / "other-apps"
    prefix, suffix = f"{path.parent.name}-", f"-{path.name}"
    dest = folder / f"{prefix}{stamp}{suffix}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    try:
        mine = sorted(
            p for p in folder.iterdir()
            if p.name.startswith(prefix) and p.name.endswith(suffix)
            and _COPY_STAMP.fullmatch(p.name[len(prefix):len(p.name) - len(suffix)])
        )
    except OSError:
        return
    for old in mine[:-KEEP_COPIES]:
        _unlink_quietly(old)


def _ours(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    env = entry.get("env")
    if isinstance(env, dict) and TOKEN_FILE_ENV in env:
        return True
    environment = entry.get("environment")
    if isinstance(environment, dict) and TOKEN_FILE_ENV in environment:
        return True
    return False


def _json_section_key(app: str) -> str:
    if app == APP_VSCODE:
        return "servers"
    if app == APP_OPENCODE:
        return "mcp"
    return "mcpServers"


def _strip_jsonc_trailing_commas(text: str) -> str:
    """Remove trailing commas before ``}`` or ``]`` OUTSIDE string literals."""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = False
    escape = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _read_json_app(app: str, app_label: str) -> tuple[dict[str, Any], str]:
    from ..mcp.import_config import strip_json_comments

    path = config_path(app)
    section = _json_section_key(app)
    try:
        raw = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError as exc:
        why = _os_why(exc)
        raise AppConnectError(UNREADABLE.format(label=app_label, why=why), why=why) from exc
    if not raw.strip():
        return {}, raw
    cleaned = raw.lstrip("\ufeff")
    try:
        data = json.loads(cleaned)
    except ValueError:
        try:
            data = json.loads(_strip_jsonc_trailing_commas(strip_json_comments(cleaned)))
        except ValueError as exc:
            why = "it is not valid JSON"
            raise AppConnectError(UNREADABLE.format(label=app_label, why=why), why=why) from exc
    if not isinstance(data, dict):
        why = "it is not a settings object"
        raise AppConnectError(UNREADABLE.format(label=app_label, why=why), why=why)
    servers = data.get(section, {})
    if not isinstance(servers, dict):
        why = "its list of tools is not a list of names"
        raise AppConnectError(UNREADABLE.format(label=app_label, why=why), why=why)
    return data, raw


def _read_claude(app_label: str) -> tuple[dict[str, Any], str]:
    return _read_json_app(APP_CLAUDE, app_label)


def _codex_text() -> str:
    path = codex_config_path()
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError as exc:
        why = _os_why(exc)
        raise AppConnectError(UNREADABLE.format(label=LABELS[APP_CODEX], why=why), why=why) from exc


#: The block with the one blank line Connect puts before it, so removing it
#: gives back the file exactly as it was.
_BLOCK = re.compile(r"\n?" + re.escape(CODEX_BEGIN) + r".*?" + re.escape(CODEX_END) + r"\n?", re.S)


#: A table header naming Iron Jarvis's own Codex entry or one of its
#: sub-tables (bare or quoted name).
_OUR_HEADER = re.compile(
    r"^\[\s*mcp_servers\s*\.\s*(?:iron-jarvis|\"iron-jarvis\"|'iron-jarvis')\s*(?:\.[^\]]*)?\]\s*(?:#.*)?$")
_ANY_HEADER = re.compile(r"^\[\[?[^\[\]]+\]\]?\s*(?:#.*)?$")


def _without_block(text: str) -> str:
    """The Codex file without Iron Jarvis's marked block, removed BY TABLE
    (OT6): the markers and Iron Jarvis's own tables go; any other table Codex
    (or the owner) wrote inside the markers stays where it was. When
    everything inside was ours, the one blank line Connect put before the
    block goes too, so the file comes back byte for byte. Line endings are
    kept as they are. A begin marker with no end marker is left alone."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].rstrip("\r\n") != CODEX_BEGIN:
            out.append(lines[i])
            i += 1
            continue
        j = i + 1
        kept: list[str] = []
        ours = False  # lines before any header belong to the table above: kept
        while j < len(lines) and lines[j].rstrip("\r\n") != CODEX_END:
            s = lines[j].strip()
            if _ANY_HEADER.match(s):
                ours = bool(_OUR_HEADER.match(s))
            if not ours:
                kept.append(lines[j])
            j += 1
        if j >= len(lines):  # no end marker: not a block Iron Jarvis wrote
            out.extend(lines[i:])
            break
        if not kept and out and out[-1] in ("\n", "\r\n"):
            out.pop()
        out.extend(kept)  # each ends with its own line ending (END follows)
        i = j + 1
    return "".join(out)


def _codex_minus_ours(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    servers = out.get("mcp_servers")
    if isinstance(servers, dict):
        servers = {k: v for k, v in servers.items() if k != SERVER_NAME}
        if servers:
            out["mcp_servers"] = servers
        else:
            out.pop("mcp_servers", None)
    return out


def _codex_strip(text: str, home: Path) -> str:
    """:func:`_without_block`, proved (OT6): the result must parse as the
    original minus Iron Jarvis's own entry (an emptied ``mcp_servers`` counts
    as absent). If not, a copy of the file is kept and nothing is written."""
    import tomllib

    new = _without_block(text)
    if new == text:
        return new
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        why = "it is not valid TOML"
        raise AppConnectError(UNREADABLE.format(label=LABELS[APP_CODEX], why=why), why=why) from exc
    try:
        after = tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        after = None
    if after is None or _codex_minus_ours(after) != _codex_minus_ours(before):
        try:
            _keep_copy(codex_config_path(), home)
        except OSError:
            pass
        raise AppConnectError(CODEX_CANNOT_UNDO, why="it changed in a way Iron Jarvis cannot safely undo",
                              whole=True)
    return new


def _codex_block(entry: dict[str, Any]) -> str:
    import tomli_w

    table = tomli_w.dumps({"mcp_servers": {SERVER_NAME: entry}})
    return f"{CODEX_BEGIN}\n{table.strip()}\n{CODEX_END}\n"


def _codex_has_other(text: str) -> bool:
    import tomllib

    try:
        data = tomllib.loads(_without_block(text))
    except tomllib.TOMLDecodeError as exc:
        raise AppConnectError(UNREADABLE.format(label=LABELS[APP_CODEX], why="it is not valid TOML")) from exc
    servers = data.get("mcp_servers")
    return isinstance(servers, dict) and SERVER_NAME in servers


_cc_cache: dict[str, Any] = {}


def _claude_code_entry() -> Any:
    """Claude Code's own ``mcpServers.iron-jarvis`` entry (user scope), READ
    from its settings file (cached per size and modified time: the file is
    large and rewritten often). None when there is none or it cannot be read."""
    path = claude_code_config_path()
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _cc_cache.get("key") != key:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        _cc_cache.update(key=key, entry=(servers or {}).get(SERVER_NAME) if isinstance(servers, dict) else None)
    return _cc_cache.get("entry")


def _entry_present(app: str) -> bool:
    if app in (APP_CLAUDE, APP_CURSOR, APP_VSCODE, APP_OPENCODE):
        data, _raw = _read_json_app(app, LABELS[app])
        section = _json_section_key(app)
        return _ours((data.get(section) or {}).get(SERVER_NAME))
    if app == APP_CODEX:
        return bool(_BLOCK.search(_codex_text()))
    if app == APP_CLAUDE_CODE:
        return _ours(_claude_code_entry())
    raise AppConnectError(UNKNOWN_APP)


def _our_entry(app: str) -> "dict[str, Any] | None":
    """Iron Jarvis's own entry in the app's list (``command``, ``args``,
    ``env``), or None (none, not ours, or the file cannot be read)."""
    try:
        if app in (APP_CLAUDE, APP_CURSOR, APP_VSCODE, APP_OPENCODE):
            data, _raw = _read_json_app(app, LABELS[app])
            section = _json_section_key(app)
            entry = (data.get(section) or {}).get(SERVER_NAME)
        elif app == APP_CODEX:
            import tomllib

            text = _codex_text()
            if not _BLOCK.search(text):
                return None
            servers = tomllib.loads(text).get("mcp_servers")
            entry = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
        elif app == APP_CLAUDE_CODE:
            entry = _claude_code_entry()
        else:
            return None
    except (AppConnectError, ValueError):
        return None
    return entry if _ours(entry) else None


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _stale(entry: dict[str, Any], current: Path) -> bool:
    """MS2 / MS3: the entry names another program than ``current`` (an older
    install's daemon, a mount that is gone), or a program that is not there."""
    raw_cmd = entry.get("command")
    if isinstance(raw_cmd, list):
        command = str(raw_cmd[0] or "") if raw_cmd else ""
    else:
        command = str(raw_cmd or "")
    if not command:
        return True
    return not _same_file(command, str(current)) or not Path(command).is_file()


def _cli_change(argv_tail: list[str]) -> None:
    exe = claude_cli()
    if exe is None:
        raise AppConnectError(NOT_INSTALLED.format(label=LABELS[APP_CLAUDE_CODE]))
    code, words = run_cli([*exe, *argv_tail])
    if code != 0:
        why = (words.splitlines() or ["it said nothing"])[-1][:200]
        raise AppConnectError(CLI_FAILED.format(why=why), why=why)
    _cc_cache.clear()


def _change_claude(label: str, path: Path, data: dict[str, Any], home: Path, *, connecting: bool) -> None:
    """Write Claude desktop's settings. Whether Claude desktop is running is
    asked only when the plain swap fails (most presses never ask)."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    try:
        _keep_copy(path, home)
        _write_other(path, text)
        return
    except OSError as exc:
        first = exc  # the name ``exc`` is cleared when the block ends
        running = _claude_running()
        if running is not False or getattr(first, "winerror", None) != 5:
            raise _claude_write_failed(label, first, connecting=connecting, running=running) from first
    # Not running and Windows refused the swap: write into the file in place
    # (the busy-file retries already ran), then read it back.
    if _read_only(path) or not path.is_file():
        raise _claude_write_failed(label, first, connecting=connecting, running=False) from first
    logger.info("the swap of %s was refused and Claude desktop is not running; writing it in place", path.name)
    try:
        _write_in_place(path, text)
        _check_kept(path, text)
    except OSError as exc:
        logger.info("writing %s in place failed too: %s", path.name, exc.strerror)
        raise _claude_write_failed(label, first, connecting=connecting, running=False) from exc


def _add_entry(app: str, entry: dict[str, Any], home: Path) -> None:
    label = LABELS[app]
    if app == APP_CLAUDE_CODE:
        current = _claude_code_entry()
        if current is not None and not _ours(current):
            raise AppConnectError(NOT_ANOTHER.format(label=label))
        path = claude_code_config_path()
        if path.is_file():
            _keep_copy(path, home)
        if current is not None:  # ours from an earlier Connect: replaced
            _cli_change(["mcp", "remove", "--scope", "user", SERVER_NAME])
        env = [f"--env={k}={v}" for k, v in entry["env"].items()]
        try:
            _cli_change(["mcp", "add", "--scope", "user", *env, SERVER_NAME, "--", entry["command"], *entry["args"]])
        except AppConnectError as exc:
            if current is None:
                raise
            # OT4: the remove went through, so "nothing was changed" is false.
            raise AppConnectError(READD_FAILED.format(why=exc.why), why=exc.why) from exc
        return
    if app == APP_CLAUDE:
        data, _raw = _read_claude(label)
        servers = dict(data.get("mcpServers") or {})
        if SERVER_NAME in servers and not _ours(servers[SERVER_NAME]):
            raise AppConnectError(NOT_ANOTHER.format(label=label))
        servers[SERVER_NAME] = entry
        data["mcpServers"] = servers
        path = claude_config_path()
        _change_claude(label, path, data, home, connecting=True)
        return
    if app in (APP_CURSOR, APP_VSCODE, APP_OPENCODE):
        section = _json_section_key(app)
        data, _raw = _read_json_app(app, label)
        servers = dict(data.get(section) or {})
        if SERVER_NAME in servers and not _ours(servers[SERVER_NAME]):
            raise AppConnectError(NOT_ANOTHER.format(label=label))
        if app == APP_VSCODE:
            formatted: dict[str, Any] = {
                "type": "stdio",
                "command": entry["command"],
                "args": list(entry["args"]),
                "env": dict(entry["env"]),
            }
        elif app == APP_OPENCODE:
            formatted = {
                "type": "local",
                "command": [entry["command"], *list(entry["args"])],
                "environment": dict(entry["env"]),
                "enabled": True,
            }
        else:
            formatted = dict(entry)
        servers[SERVER_NAME] = formatted
        data[section] = servers
        path = config_path(app)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        try:
            _keep_copy(path, home)
            _write_other(path, text, in_place=True)
        except OSError as exc:
            why = _os_why(exc)
            raise AppConnectError(NOT_WRITTEN.format(label=label, why=why), why=why) from exc
        return
    import tomllib

    text = _codex_text()
    if _codex_has_other(text):
        raise AppConnectError(NOT_ANOTHER.format(label=label))
    base = _codex_strip(text, home)
    if base and not base.endswith("\n"):
        base += "\n"
    new = base + ("\n" if base.strip() else "") + _codex_block(entry)
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        why = "the result would not be valid TOML"
        raise AppConnectError(NOT_WRITTEN.format(label=label, why=why), why=why) from exc
    path = codex_config_path()
    try:
        _keep_copy(path, home)
        _write_other(path, new, in_place=True)
    except OSError as exc:
        why = _os_why(exc)
        raise AppConnectError(NOT_WRITTEN.format(label=label, why=why), why=why) from exc


def _remove_entry(app: str, home: Path) -> None:
    label = LABELS[app]
    if app == APP_CLAUDE_CODE:
        if not _ours(_claude_code_entry()):
            return  # not ours (or gone): left as it is
        path = claude_code_config_path()
        if path.is_file():
            _keep_copy(path, home)
        _cli_change(["mcp", "remove", "--scope", "user", SERVER_NAME])
        return
    if app == APP_CLAUDE:
        data, _raw = _read_claude(label)
        servers = dict(data.get("mcpServers") or {})
        if not _ours(servers.get(SERVER_NAME)):
            return  # not ours (or gone): left as it is
        servers.pop(SERVER_NAME, None)
        if servers:
            data["mcpServers"] = servers
        else:
            # Connect may have made the list; an empty one goes with our entry.
            data.pop("mcpServers", None)
        path = claude_config_path()
        _change_claude(label, path, data, home, connecting=False)
        return
    if app in (APP_CURSOR, APP_VSCODE, APP_OPENCODE):
        section = _json_section_key(app)
        data, _raw = _read_json_app(app, label)
        servers = dict(data.get(section) or {})
        if not _ours(servers.get(SERVER_NAME)):
            return  # not ours (or gone): left as it is
        servers.pop(SERVER_NAME, None)
        if servers:
            data[section] = servers
        else:
            data.pop(section, None)
        path = config_path(app)
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        try:
            _keep_copy(path, home)
            _write_other(path, text, in_place=True)
        except OSError as exc:
            why = _os_why(exc)
            raise AppConnectError(NOT_WRITTEN.format(label=label, why=why), why=why) from exc
        return
    text = _codex_text()
    if not _BLOCK.search(text):
        return
    new = _codex_strip(text, home)
    path = codex_config_path()
    try:
        _keep_copy(path, home)
        _write_other(path, new, in_place=True)
    except OSError as exc:
        why = _os_why(exc)
        raise AppConnectError(NOT_WRITTEN.format(label=label, why=why), why=why) from exc


__all__ = [
    "APPS", "APP_CLAUDE", "APP_CLAUDE_CODE", "APP_CODEX", "APP_CURSOR", "APP_OPENCODE", "APP_VSCODE",
    "AppConnectError", "claude_cli", "claude_code_config_path", "run_cli", "AppConnections", "CAPABILITY", "LABELS",
    "PANE_PREFIX", "SERVER_NAME", "TOKEN_FILE_ENV", "claude_config_path", "codex_config_path",
    "cursor_config_path", "opencode_config_path", "vscode_config_path",
    "config_path", "installed", "launch_argv",
    "AFTER_CONNECT", "BRIDGE_DIR_ENV", "BRIDGE_ID_FILE", "BRIDGE_OK_LINE", "BridgeState", "bridge_content_id",
    "bridge_name", "bridge_path", "ensure_bridge", "installed_bridge", "migrate_entries", "shipped_bridge_dir",
    "NOT_CONNECTED_FOR_TASKS", "WORK_CAPABILITY",
]
