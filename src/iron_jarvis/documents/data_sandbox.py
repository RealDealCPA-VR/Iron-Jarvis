"""Confined, zero-network Python data & office script sandbox (``run_data_script``).

Runs short-lived Python scripts for deterministic data processing and Office
document creation (CSV/JSON/Excel ``.xlsx``/PDF) in an isolated child process
started through :mod:`iron_jarvis.core.procs` — never in-process ``exec()``.

Security & honesty guarantees:

* **Zero network**: the child bootstrap installs a strict ``sys.addaudithook``
  AND monkeypatches ``socket``, ``urllib.request``, ``http.client``, and
  ``asyncio`` network APIs to raise
  ``PermissionError("Network access is disabled inside run_data_script")``.
  Proxy, cloud, and API-key environment variables are stripped via
  :func:`iron_jarvis.sandbox.native.build_env` plus an explicit proxy/cloud drop
  list. Because the sandbox never reaches outside this PC, it works safely
  under ``Local only`` without requiring network egress.
* **Strict pure-Python import allowlist**: allows Python's standard library
  (minus ``tkinter``/``ctypes``/``multiprocessing``) plus audited pure-Python
  data/office packages (``openpyxl``, ``xlsxwriter``, ``et_xmlfile``,
  ``defusedxml``, ``pypdf``, ``fpdf``, ``fontTools``, ``dateutil``, ``six``,
  ``tzdata``). Blocks native extensions with C-level file/network/OS bypasses
  (``lxml``, ``docx``, ``pptx``, ``pywin32``/``win32*``, ``winpty``, ``psutil``,
  ``cffi``, ``playwright``, ``PIL``, ``numpy``, ``iron_jarvis``, etc.).
* **Read-only workspace inputs, confined outputs**: the bootstrap exposes
  ``INPUT_DIR`` (the bound workspace, read-only) and ``OUTPUT_DIR``
  (``<workspace>/<safe_output_subdir>``, writable). Writes outside
  ``OUTPUT_DIR`` are refused. Reads and metadata probes (``os.stat``,
  ``os.path.exists``, ``nt._getfinalpathname``, etc.) outside ``INPUT_DIR``
  (except Python runtime stdlib/site-packages roots), reads into ``.git/``,
  ``.env``, ``.env.*``, ``*.pem``, ``*.key``, ``secrets.*``, ``id_rsa*``,
  protected Iron Jarvis roots, symlink/junction escapes, network/device paths,
  and Windows reserved device names are refused.
* **Zero subprocess spawning / native FFI loading**: the audit hook and
  wrappers block ``subprocess.Popen``, ``os.system``, ``os.popen``,
  ``os.spawn*``, ``os.exec*``, ``os.fork*``, ``os.startfile``,
  ``_winapi.CreateProcess``, ``multiprocessing``, ``os.add_dll_directory``, and
  ``ctypes`` DLL loading.
* **Automatic Excel recalculation**: after a clean exit, any ``.xlsx`` or
  ``.xlsm`` file created or modified inside ``OUTPUT_DIR`` is recalculated off
  the event loop with :func:`iron_jarvis.documents.excel_recalc.store_results`,
  so formula cells carry real cached values for every downstream reader.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import procs
from ..core.fs_policy import _PROTECTED_ROOTS, fs_read_ok
from ..detections.redact import mask as redact_mask
from ..sandbox.native import _as_text, build_env
from ..tools.base import Reversibility, Tool, ToolContext, ToolResult, _network_spelling, marks_its_failures

#: Default relative subfolder inside the workspace where outputs may be written.
DEFAULT_OUTPUT_SUBDIR = "outputs"
#: Frozen PyInstaller / CLI hidden subcommand that executes ``_BOOTSTRAP_SOURCE``.
WORKER_SUBCOMMAND = "data-sandbox-worker"
#: Default, minimum, and maximum script execution timeouts (seconds).
DEFAULT_TIMEOUT_S = 30
MIN_TIMEOUT_S = 1
MAX_TIMEOUT_S = 60
#: Hard character bounds on returned stdout, stderr, and input code.
MAX_STDOUT_CHARS = 16_000
MAX_STDERR_CHARS = 8_000
MAX_CODE_CHARS = 100_000
#: Maximum files scanned in OUTPUT_DIR when snapshotting before/after.
_MAX_OUTPUT_FILES = 2_000

#: Exact error message raised when a script attempts network access.
NETWORK_DISABLED_MSG = "Network access is disabled inside run_data_script"

#: Windows reserved DOS device names (case-insensitive, with or without extension).
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(10)),
    *(f"LPT{i}" for i in range(10)),
})

#: Proxy, TLS bundle, and cloud/SSH selector env vars stripped ON TOP of
#: :func:`sandbox.native.build_env` so no network/cloud config reaches the child.
_EXTRA_STRIP_ENV_EXACT = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY",
    "SOCKS_PROXY", "SOCKS5_PROXY", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL",
    "UV_INDEX_URL", "UV_EXTRA_INDEX_URL",
    # Selectors that build_env keeps for developer git/cloud CLIs are stripped here.
    "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION",
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
    "AZURE_CONFIG_DIR", "GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS",
    "GH_HOST", "GH_CONFIG_DIR", "SSH_AUTH_SOCK",
})
_EXTRA_STRIP_ENV_PREFIXES = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SOCKS_",
    "AWS_", "AZURE_", "GOOGLE_", "GCP_", "GCLOUD_", "OPENAI_", "ANTHROPIC_",
    "GEMINI_", "XAI_", "GROQ_", "OPENROUTER_", "PIXIO_", "HF_", "HUGGINGFACE_",
    "HUGGING_FACE_", "GH_", "GITHUB_", "GITLAB_", "NPM_", "PYPI_", "DOCKER_",
    "KUBE", "IRONJARVIS_", "IRON_PROXY_",
)

_SENSITIVE_DIR_NAMES = frozenset({".git"})


@dataclass(frozen=True)
class OutputFileInfo:
    """One file created or modified inside ``OUTPUT_DIR`` by a sandbox run."""

    path: str
    rel_path: str
    size: int
    xlsx_recalc: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "path": self.path,
            "rel_path": self.rel_path,
            "size": self.size,
        }
        if self.xlsx_recalc is not None:
            d["xlsx_recalc"] = self.xlsx_recalc
        return d


@dataclass
class DataSandboxResult:
    """Structured result of one ``run_data_script`` invocation."""

    ok: bool
    stdout: str
    stderr: str
    returncode: int
    timed_out: bool
    output_dir: str
    output_files: list[OutputFileInfo] = field(default_factory=list)
    created_paths: list[str] = field(default_factory=list)
    formula_errors: list[str] = field(default_factory=list)
    formulas_recalculated: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "output_dir": self.output_dir,
            "output_files": [f.to_dict() for f in self.output_files],
            "formula_errors": list(self.formula_errors),
            "formulas_recalculated": self.formulas_recalculated,
            "error": self.error,
        }


def _is_reserved_win_name(segment: str) -> bool:
    cleaned = segment.rstrip(" .")
    if not cleaned:
        return False
    stem = cleaned.split(".", 1)[0].upper()
    return stem in _WIN_RESERVED_NAMES


def _is_sensitive_segment(segment: str) -> bool:
    low = segment.strip().rstrip(" .").lower()
    if not low:
        return False
    if low in _SENSITIVE_DIR_NAMES:
        return True
    if low == ".env" or low.startswith(".env."):
        return True
    if low.endswith(".pem") or low.endswith(".key"):
        return True
    if low == "secrets" or low.startswith("secrets.") or low.startswith((".secrets.key", ".vault.key")):
        return True
    if low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")):
        return True
    return False


def sanitize_output_subdir(raw: str | None) -> str:
    """Validate and normalize *raw* as a safe relative folder under workspace.

    Raises :class:`ValueError` if *raw* escapes the workspace, names an
    absolute or network path, touches sensitive directories/files, uses an
    alternate data stream, or contains a Windows reserved device name.
    """
    if raw is None:
        return DEFAULT_OUTPUT_SUBDIR
    text = str(raw).strip()
    if not text:
        return DEFAULT_OUTPUT_SUBDIR
    if "\x00" in text:
        raise ValueError("output_subdir must not contain NUL bytes")
    if _network_spelling(text):
        raise ValueError("output_subdir must not be a network or device path")
    # Reject absolute paths on either Windows or POSIX, plus drive prefixes or ADS colons.
    if text.startswith(("/", "\\")) or ":" in text:
        raise ValueError("output_subdir must be a relative path inside the workspace")
    parts = [p for p in re.split(r"[\\/]+", text) if p]
    if not parts:
        return DEFAULT_OUTPUT_SUBDIR
    safe_parts: list[str] = []
    for part in parts:
        if part in (".", ".."):
            raise ValueError("output_subdir must not contain '.' or '..' traversal")
        if part.endswith((" ", ".")):
            raise ValueError(f"output_subdir segment {part!r} has a trailing space or dot")
        if _is_reserved_win_name(part):
            raise ValueError(f"output_subdir segment {part!r} is a reserved Windows device name")
        if _is_sensitive_segment(part):
            raise ValueError(f"output_subdir segment {part!r} is not allowed")
        safe_parts.append(part)
    return "/".join(safe_parts)


def clamp_timeout(raw: Any) -> int:
    """Clamp *raw* timeout seconds to ``[MIN_TIMEOUT_S, MAX_TIMEOUT_S]``."""
    if raw is None or isinstance(raw, bool):
        return DEFAULT_TIMEOUT_S
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, val))


def build_sandbox_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Build the child process environment from :func:`sandbox.native.build_env`,
    additionally stripping all proxy, cloud, and API-key environment variables."""
    env = build_env(base)
    for key in list(env):
        up = key.upper()
        if up in _EXTRA_STRIP_ENV_EXACT or any(up.startswith(p) for p in _EXTRA_STRIP_ENV_PREFIXES):
            env.pop(key, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    # Ensure Python resolves our virtualenv packages when launched from a dev venv.
    return env


def _python_interpreter() -> str | None:
    """Return the executable to launch the sandbox child with.

    When frozen (packaged Windows ``.exe`` / Linux AppImage / ``.deb``), always
    return ``sys.executable`` so we launch our own ``data-sandbox-worker`` fast
    path with all bundled pure-Python document packages instead of hitting the
    Windows Store alias or an isolated system Python.
    """
    return sys.executable or None


_NON_FROZEN_TRAMPOLINE = (
    "import json,sys,types;"
    "_p=json.loads(sys.stdin.read());"
    "_b=_p.pop('_bootstrap');"
    "_ns={'__name__':'__sandbox_bootstrap__','_PRELOADED_PAYLOAD':_p};"
    "del _p;"
    "sys.modules['__main__']=types.ModuleType('__main__');"
    "exec(compile(_b,'<data_sandbox_bootstrap>','exec'),_ns,_ns)"
)


def _sandbox_argv() -> list[str] | None:
    """Return the child command argv for frozen vs source execution."""
    interp = _python_interpreter()
    if not interp:
        return None
    if getattr(sys, "frozen", False):
        return [interp, WORKER_SUBCOMMAND]
    return [interp, "-s", "-c", _NON_FROZEN_TRAMPOLINE]


def _resolve_output_dir(workspace: Path, subdir: str) -> Path:
    """Resolve and create ``workspace / subdir`` while preventing symlink escapes."""
    ws_real = Path(os.path.realpath(os.path.abspath(str(workspace))))
    cur = ws_real
    for part in subdir.split("/"):
        nxt = cur / part
        if nxt.exists() or nxt.is_symlink():
            if nxt.is_symlink():
                raise PermissionError(f"output_subdir cannot traverse symlink: {part}")
            is_junc = getattr(nxt, "is_junction", None)
            if callable(is_junc) and is_junc():
                raise PermissionError(f"output_subdir cannot traverse junction: {part}")
        cur = nxt
    cur.mkdir(parents=True, exist_ok=True)
    out_real = Path(os.path.realpath(os.path.abspath(str(cur))))
    ws_cmp = os.path.normcase(str(ws_real))
    out_cmp = os.path.normcase(str(out_real))
    if out_cmp != ws_cmp and not out_cmp.startswith(ws_cmp.rstrip(os.sep) + os.sep):
        raise PermissionError("output_subdir resolves outside the workspace")
    return out_real


def _snapshot_dir(root: Path) -> dict[str, tuple[int, int]]:
    """Record ``rel_posix -> (size, mtime_ns)`` for regular files under *root*."""
    out: dict[str, tuple[int, int]] = {}
    if not root.is_dir():
        return out
    stack: list[tuple[str, Path]] = [("", root)]
    while stack and len(out) < _MAX_OUTPUT_FILES:
        rel_dir, cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            if len(out) >= _MAX_OUTPUT_FILES:
                break
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                if entry.is_symlink():
                    continue
                is_junc = getattr(entry, "is_junction", None)
                if callable(is_junc) and is_junc():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append((rel, Path(entry.path)))
                    continue
                st = entry.stat(follow_symlinks=False)
                out[rel] = (int(st.st_size), int(st.st_mtime_ns))
            except OSError:
                continue
    return out


def _cap_text(text: str, limit: int, label: str) -> str:
    if len(text) <= limit:
        return text
    dropped = len(text) - limit
    head = limit * 3 // 4
    tail = limit - head
    marker = f"\n\n[{label} truncated: dropped {dropped} of {len(text)} characters]\n\n"
    return text[:head] + marker + (text[-tail:] if tail > 0 else "")


def _recalc_xlsx_outputs(
    output_dir: Path,
    workspace: Path,
    changed_rels: list[str],
    created_rels: set[str],
) -> tuple[list[OutputFileInfo], list[str], list[str], int]:
    """Recalculate any created/modified ``.xlsx``/``.xlsm`` files in *output_dir*.

    Runs synchronously (call off-loop via ``asyncio.to_thread``). Never raises.
    """
    from .excel_recalc import store_results

    files: list[OutputFileInfo] = []
    created_abs: list[str] = []
    all_formula_errors: list[str] = []
    total_recalc = 0
    ws_real = Path(os.path.realpath(os.path.abspath(str(workspace))))

    for rel in sorted(changed_rels):
        abs_p = (output_dir / rel).resolve()
        if not abs_p.is_file():
            continue
        recalc_info: dict[str, Any] | None = None
        if abs_p.suffix.lower() in (".xlsx", ".xlsm"):
            res = store_results(abs_p, force_recalc=True)
            total_recalc += res.stored
            file_errors = [f"{cell}: {why}" for cell, why in res.failed.items()]
            all_formula_errors.extend(file_errors)
            recalc_info = {
                "found": res.found,
                "computed": res.computed,
                "stored": res.stored,
                "errors": file_errors,
                "error_count": len(file_errors),
                "skipped": res.skipped,
                "why_not": res.why_not,
            }
        try:
            size = abs_p.stat().st_size
        except OSError:
            size = 0
        try:
            ws_rel = str(abs_p.relative_to(ws_real)).replace("\\", "/")
        except ValueError:
            ws_rel = rel
        abs_str = str(abs_p)
        files.append(OutputFileInfo(path=abs_str, rel_path=ws_rel, size=size, xlsx_recalc=recalc_info))
        if rel in created_rels:
            created_abs.append(abs_str)
    return files, created_abs, all_formula_errors, total_recalc


# --------------------------------------------------------------------------- #
# Isolated child bootstrap (stdlib only; runs BEFORE user code)               #
# --------------------------------------------------------------------------- #

_BOOTSTRAP_SOURCE = r'''
import builtins
import importlib
import importlib.machinery
import io
import json
import mimetypes
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import sysconfig
import threading
import types

# Lazily imported inside _patch_network_and_subproc() AFTER _main() stubs
# sys.modules["ssl"] = None and sys.modules["_ssl"] = None so OpenSSL/_ssl is
# never loaded into the sandbox child process (and offline unit tests executing
# this bootstrap without _main() can still inject fake module doubles here).
asyncio = None
http = None
urllib = None

_NET_MSG = "Network access is disabled inside run_data_script"
_SUBPROC_MSG = "Subprocess execution is disabled inside run_data_script"
_FFI_MSG = "Native library loading (ctypes) is disabled inside run_data_script"
_INTROSPECT_MSG = "Frame, debugger, and GC introspection is disabled inside run_data_script"
_GUARD_MUTATE_MSG = "Modifying sandbox guards is disabled inside run_data_script"

_ORIG_OS = os
_REAL_REALPATH = os.path.realpath
_REAL_ABSPATH = os.path.abspath
_ORIG_REAL_REALPATH = _REAL_REALPATH
_ORIG_REAL_ABSPATH = _REAL_ABSPATH
_C_FSPATH = os.fspath
_FS_ENC = str.__str__(sys.getfilesystemencoding())
_FS_ERR = str.__str__(sys.getfilesystemencodeerrors())
_S_IFMT = 0o170000
_S_IFLNK = 0o120000
_REPARSE_LINK_TAGS = frozenset((0xA000000C, 0xA0000003))
if os.name == "nt":
    import nt as _c_os_mod
    _C_GETFULLPATHNAME = _c_os_mod._getfullpathname
    _C_GETFINALPATHNAME = _c_os_mod._getfinalpathname
    _C_LSTAT = _c_os_mod.lstat
    _C_GETCWD = _c_os_mod.getcwd
    _C_READLINK = _c_os_mod.readlink
    del _c_os_mod
else:
    import posix as _c_os_mod
    _C_GETFULLPATHNAME = None
    _C_GETFINALPATHNAME = None
    _C_LSTAT = _c_os_mod.lstat
    _C_GETCWD = _c_os_mod.getcwd
    _C_READLINK = _c_os_mod.readlink
    del _c_os_mod
_EXT_SUFFIXES = tuple(
    s.lower() for s in (getattr(importlib.machinery, "EXTENSION_SUFFIXES", ()) or (".pyd", ".so"))
)

_BLOCKED_IMPORT_HINTS = {
    "docx": (
        "use Iron-Jarvis's built-in Word tools (`write_document`, `docx_edit`, "
        "`word_live_look`, `word_live_edit`) for .docx files"
    ),
    "pptx": (
        "use Iron-Jarvis's built-in PowerPoint tools (`write_document`, `pptx_edit`, "
        "`slides_live_look`, `slides_live_edit`) for .pptx slide decks"
    ),
    "lxml": (
        "use stdlib `xml.etree.ElementTree`, `defusedxml`, or Iron-Jarvis's built-in "
        "Office tools (`excel_*`, `word_live_*`/`docx_edit`, `pptx_edit`) instead"
    ),
    "pil": (
        "use Iron-Jarvis's built-in image/document tools (`view_image`, `image_resize`, "
        "`image_convert`, `write_document`, `docx_edit`, `pptx_edit`) or pure-Python `fpdf` instead"
    ),
    "pillow": (
        "use Iron-Jarvis's built-in image/document tools (`view_image`, `image_resize`, "
        "`image_convert`, `write_document`, `docx_edit`, `pptx_edit`) or pure-Python `fpdf` instead"
    ),
    "pandas": (
        "use pure-Python `csv`, `statistics`, `decimal`, `collections`, and `openpyxl` "
        "inside `run_data_script` (or Iron-Jarvis's built-in `excel_*` tools) instead"
    ),
    "numpy": (
        "use pure-Python `math`, `statistics`, `decimal`, `csv`, and `openpyxl` "
        "inside `run_data_script` (or Iron-Jarvis's built-in `excel_*` tools) instead"
    ),
}


def _disabled_import_error(name, top):
    base = f"Importing {name[:80]} is disabled inside run_data_script"
    hint = _BLOCKED_IMPORT_HINTS.get(str(top or "").lower())
    if hint:
        return ImportError(f"{base}: {hint}")
    return ImportError(base)

_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM0", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT0", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})

# Strict third-party import allowlist (mirroring repl/worker.py): audited
# pure-Python data/office packages whose file I/O routes through Python open().
# Blocks lxml, docx, pptx, pywin32/win32*, winpty, psutil, cffi, playwright,
# PIL, numpy, cryptography, iron_jarvis, and all other non-allowlisted modules.
_SCRIPT_MODULES = frozenset({
    "openpyxl", "et_xmlfile", "defusedxml", "xlsxwriter",
    "pypdf", "fpdf", "fontTools",
    "dateutil", "six", "tzdata",
})
# Pure-math Cython helpers shipped inside fontTools (used by fpdf2; zero OS/file/net I/O).
_ALLOW_NATIVE_MODULES = frozenset({
    "fontTools.cu2qu.cu2qu",
    "fontTools.feaLib.lexer",
    "fontTools.misc.bezierTools",
    "fontTools.pens.momentsPen",
    "fontTools.qu2cu.qu2cu",
    "fontTools.varLib.iup",
})
_STDLIB = frozenset(getattr(sys, "stdlib_module_names", ()) or ())
_NO_IMPORT_FFI = frozenset({"ctypes", "_ctypes"})
_NO_IMPORT_SUBPROC = frozenset({"multiprocessing", "_multiprocessing", "_posixsubprocess"})
_NO_IMPORT_GUI = frozenset({"tkinter", "_tkinter"})
_NO_IMPORT_OS_LOW = frozenset({
    "_overlapped", "_winapi", "msvcrt", "_wmi", "winreg", "_msi", "winsound",
    "sqlite3", "_sqlite3", "pwd", "grp", "spwd",
    "fcntl", "termios", "pty", "resource", "syslog", "_socket",
    "ssl", "_ssl", "dbm", "_dbm", "_gdbm", "_ndbm",
    "_posixshmem", "mmap", "_scproxy", "ossaudiodev", "nis",
})

_S_IFDIR = 0o040000
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_TEMPORARY = getattr(os, "O_TEMPORARY", 0)
_O_SHORT_LIVED = getattr(os, "O_SHORT_LIVED", 0)
_O_TMPFILE = getattr(os, "O_TMPFILE", 0)
_DEFAULT_DIR_FDS = frozenset((-1, -2, -100))

_DIR_FD_ARGS = {
    "os.remove": (1,),
    "os.rmdir": (1,),
    "os.mkdir": (2,),
    "os.chmod": (2,),
    "os.chown": (3,),
    "os.rename": (2, 3),
    "os.utime": (3,),
}

_WRITE_FLAGS = (
    os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    | getattr(os, "O_EXCL", 0)
    | _O_TEMPORARY | _O_SHORT_LIVED | _O_TMPFILE
)

_WRITE_EVENTS = {
    "os.mkdir": (0,),
    "os.rmdir": (0,),
    "os.remove": (0,),
    "os.rename": (0, 1),
    "os.truncate": (0,),
    "os.chmod": (0,),
    "os.chown": (0,),
    "os.utime": (0,),
    "os.setxattr": (0,),
    "os.removexattr": (0,),
    "shutil.copyfile": (1,),
    "shutil.copymode": (1,),
    "shutil.copystat": (1,),
    "shutil.move": (1,),
    "shutil.rmtree": (0,),
    "shutil.unpack_archive": (1,),
}

_COPY_EVENTS = {
    "_winapi.CopyFile2": (0, 1),
}

_READ_EVENTS = {
    "os.listdir": (0,),
    "os.scandir": (0,),
    "os.chdir": (0,),
    "os.getxattr": (0,),
    "os.listxattr": (0,),
}

_LINK_EVENTS = frozenset({
    "os.link", "os.symlink", "_winapi.CreateJunction",
})

_SPAWN_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
    "os.fork", "os.forkpty", "os.startfile", "os.kill", "os.killpg",
    "_winapi.CreateProcess", "_winapi.CreateFile", "_winapi.CreateNamedPipe",
    "_winapi.OpenProcess", "_winapi.TerminateProcess", "signal.pthread_kill",
})

_FFI_EVENTS = frozenset({
    "ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle", "os.add_dll_directory",
})

_NETWORK_EVENTS = frozenset({
    "urllib.Request", "http.client.connect", "ftplib.connect", "smtplib.connect",
    "imaplib.open", "poplib.connect", "nntplib.connect", "telnetlib.Telnet.open",
    "webbrowser.open",
})

_INTROSPECT_EVENTS = frozenset({
    "sys._getframe",
    "sys.settrace",
    "sys.setprofile",
    "sys._current_frames",
    "sys._current_exceptions",
    "sys.monitoring.register_callback",
    "gc.get_objects",
    "gc.get_referrers",
    "gc.get_referents",
})

_UNAUDITED_NT = {
    "os": ("stat", "lstat", "access", "readlink"),
    "nt": (
        "stat", "lstat", "access", "readlink", "_path_exists", "_path_isdir",
        "_path_isfile", "_path_islink", "_path_isdevdrive", "_getfinalpathname",
        "_getvolumepathname", "_getdiskusage",
    ),
    "ntpath": (
        "exists", "lexists", "isdir", "isfile", "islink", "isdevdrive",
        "_path_isdevdrive", "_path_exists", "_path_isdir", "_path_isfile",
        "_path_islink", "_getfinalpathname", "_getfinalpathname_nonstrict",
        "_getvolumepathname", "_nt_readlink", "_readlink_deep",
        "realpath", "abspath",
    ),
}

_UNAUDITED_POSIX = {
    "os": ("stat", "lstat", "access", "readlink", "statvfs", "pathconf"),
    "posix": ("stat", "lstat", "access", "readlink", "statvfs", "pathconf"),
    "posixpath": (
        "exists", "lexists", "isdir", "isfile", "islink",
        "realpath", "abspath",
    ),
}


def _canonical(path):
    if os.name == "nt":
        text = path.replace("/", "\\")
        low = text.lower()
        if low.startswith("\\\\?\\unc\\"):
            text = "\\\\" + text[8:]
        elif low.startswith("\\\\?\\") or low.startswith("\\\\.\\"):
            text = text[4:]
        path = text
    return os.path.normcase(_REAL_REALPATH(_REAL_ABSPATH(path)))


def _within(target, root):
    return target == root or target.startswith(root.rstrip(os.sep) + os.sep)


def _is_blocked_raw_path(path):
    text = str(path).strip()
    if not text:
        return False
    # Reject UNC/network/device prefixes (\\, //, \\?\, \\.\, \??\) and any
    # leading backslash (\Windows\...) on ALL OSes before resolution or stat/lstat.
    if text.startswith("\\") or text.startswith("//"):
        return True
    norm = text.replace("/", "\\")
    if norm.startswith("\\\\") or norm.startswith("\\??\\"):
        return True
    return False


def _network_spelled(path):
    text = str(path).strip().replace("/", "\\")
    if text.startswith("\\??\\"):
        rest_nt = text[4:]
        if len(rest_nt) >= 2 and rest_nt[0].isalpha() and rest_nt[1] == ":" and (len(rest_nt) == 2 or rest_nt[2] == "\\"):
            return False
        return True
    if not text.startswith("\\\\"):
        return False
    rest = text[2:]
    if (
        rest[:2] in ("?\\", ".\\")
        and len(rest) >= 4
        and rest[2].isalpha()
        and rest[3] == ":"
        and (len(rest) == 4 or rest[4] == "\\")
    ):
        return False
    return True


def _as_path(value):
    if value is None or isinstance(value, (int, bool)):
        return None
    if isinstance(value, bytes):
        try:
            return os.fsdecode(value)
        except Exception:
            return None
    if isinstance(value, str):
        return value
    try:
        return os.fspath(value)
    except Exception:
        return None


def _parts_of(path):
    norm = str(path).replace("/", "\\")
    # Strip Windows extended prefix / drive letter before inspecting path segments.
    if os.name == "nt":
        low = norm.lower()
        if low.startswith(("\\\\?\\", "\\\\.\\")):
            norm = norm[4:]
        if len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
            norm = norm[2:]
    return [p for p in norm.split("\\") if p]


def _has_reserved_or_ads(raw_path):
    for seg in _parts_of(raw_path):
        if ":" in seg:
            return True
        cleaned = seg.rstrip(" .")
        if cleaned and cleaned.split(".", 1)[0].upper() in _RESERVED:
            return True
    return False


def _is_sensitive_path(raw_path, canonical_path):
    for p in (raw_path, canonical_path):
        segs = _parts_of(p)
        for seg in segs:
            low = seg.strip().rstrip(" .").lower()
            if low == ".git" or low == "secrets":
                return True
        if segs:
            base = segs[-1].strip().rstrip(" .").lower()
            if (
                base == ".env"
                or base.startswith(".env.")
                or base.endswith(".pem")
                or base.endswith(".key")
                or base == "secrets"
                or base.startswith("secrets.")
                or base.startswith((".secrets.key", ".vault.key"))
                or base.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
            ):
                return True
    return False


def _is_stdlib_secrets_module(canonical_path, rt_roots):
    base = os.path.basename(canonical_path).lower()
    if not (base == "secrets.py" or (base.startswith("secrets.") and base.endswith(".pyc"))):
        return False
    return any(_within(canonical_path, r) for r in rt_roots)


def _stdlib_dynload_roots(input_root, output_root, scratch_root, deny_roots, exclude_roots):
    cand = []
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for base in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix):
        if not base:
            continue
        cand.append(os.path.join(base, "DLLs"))
        cand.append(os.path.join(base, "lib", ver, "lib-dynload"))
        cand.append(os.path.join(base, "lib64", ver, "lib-dynload"))
        cand.append(os.path.join(base, "Lib", "lib-dynload"))
    try:
        destshared = sysconfig.get_config_var("DESTSHARED")
        if destshared:
            cand.append(str(destshared))
        for key in ("platstdlib", "stdlib"):
            p = sysconfig.get_path(key)
            if p:
                cand.append(os.path.join(str(p), "lib-dynload"))
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        cand.append(meipass)
    for loaded_mod in ("_socket", "_json", "math", "select", "_struct", "binascii", "zlib", "_hashlib", "unicodedata"):
        m = sys.modules.get(loaded_mod)
        mf = getattr(m, "__file__", None)
        if mf:
            cand.append(os.path.dirname(mf))
    roots = []
    for part in cand:
        if not part:
            continue
        try:
            c = _canonical(part)
        except Exception:
            continue
        if (
            c == os.path.dirname(c)
            or _within(c, input_root)
            or _within(c, output_root)
            or (scratch_root and _within(c, scratch_root))
            or any(_within(c, d) for d in deny_roots)
            or any(_within(c, ex) for ex in exclude_roots)
            or os.path.basename(c).lower() in ("site-packages", "dist-packages")
        ):
            continue
        roots.append(c)
    return tuple(dict.fromkeys(roots))


def _runtime_roots(input_root, output_root, exclude_roots):
    raw = [
        sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
        getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable or ""),
        *sys.path,
    ]
    roots = []
    for part in raw:
        if not part:
            continue
        try:
            c = _canonical(part)
        except Exception:
            continue
        if c == os.path.dirname(c):
            continue
        if _within(c, input_root) or _within(c, output_root):
            continue
        if any(_within(c, ex) for ex in exclude_roots):
            continue
        roots.append(c)
    if os.name != "nt":
        for mod_name, attr in (("mimetypes", "knownfiles"), ("zoneinfo", "TZPATH")):
            try:
                mod = __import__(mod_name)
                for p in getattr(mod, attr, ()):
                    roots.append(_canonical(str(p)))
            except Exception:
                pass
    return tuple(dict.fromkeys(roots))


def _isolate_fn(fn):
    out = types.FunctionType(fn.__code__, {}, fn.__name__, fn.__defaults__, fn.__closure__)
    if fn.__kwdefaults__ is not None:
        out.__kwdefaults__ = dict(fn.__kwdefaults__)
    return out


def _patch_network_and_subproc():
    _net_msg = str(_NET_MSG)
    _subproc_msg = str(_SUBPROC_MSG)
    _introspect_msg = str(_INTROSPECT_MSG)
    _PermissionError = PermissionError
    _Exception = Exception
    _getattr = getattr
    _hasattr = hasattr
    _callable = callable

    def _deny_net(*_a, **_kw):
        raise _PermissionError(_net_msg)

    def _deny_asyncio_run(main, *_a, **_kw):
        close = _getattr(main, "close", None)
        if _callable(close):
            try:
                close()
            except _Exception:
                pass
        raise _PermissionError(_net_msg)

    def _deny_introspect(*_a, **_kw):
        raise _PermissionError(_introspect_msg)

    _deny_net = _isolate_fn(_deny_net)
    _deny_asyncio_run = _isolate_fn(_deny_asyncio_run)
    _deny_introspect = _isolate_fn(_deny_introspect)

    def _blocked_socket_init(self, *_a, **_kw):
        raise _PermissionError(_net_msg)

    _BlockedSocket = type("_BlockedSocket", (), {"__init__": _isolate_fn(_blocked_socket_init)})

    socket.socket = _BlockedSocket
    if hasattr(socket, "SocketType"):
        socket.SocketType = _BlockedSocket
    for name in (
        "create_connection", "create_server", "getaddrinfo",
        "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
        "getnameinfo", "fromfd", "socketpair",
        "if_nameindex", "if_nametoindex", "if_indextoname",
        "getservbyname", "getservbyport", "getprotobyname",
        "getfqdn", "fromshare", "sethostname",
    ):
        if hasattr(socket, name):
            setattr(socket, name, _deny_net)
    if hasattr(socket, "_socket"):
        try:
            delattr(socket, "_socket")
        except Exception:
            pass

    _urllib_request = urllib.request if urllib is not None else importlib.import_module("urllib.request")
    _http_client = http.client if http is not None else importlib.import_module("http.client")
    _asyncio = asyncio if asyncio is not None else importlib.import_module("asyncio")

    _urllib_request.urlopen = _deny_net
    _urllib_request.urlretrieve = _deny_net
    _urllib_request.OpenerDirector.open = _deny_net
    _http_client.HTTPConnection.connect = _deny_net
    _http_client.HTTPConnection.request = _deny_net
    if hasattr(_http_client, "HTTPSConnection"):
        _http_client.HTTPSConnection.__init__ = _deny_net
        _http_client.HTTPSConnection.connect = _deny_net
        _http_client.HTTPSConnection.request = _deny_net

    # Patch asyncio network and loop-creation entrypoints synchronously so
    # asyncio.run(...) and open_connection(...) fail cleanly with PermissionError
    # before constructing any Selector/Proactor event loop on Windows or POSIX.
    _asyncio.run = _deny_asyncio_run
    for name in (
        "open_connection", "start_server", "open_unix_connection", "start_unix_server",
        "new_event_loop",
    ):
        if hasattr(_asyncio, name):
            setattr(_asyncio, name, _deny_net)
    for mod_name in ("asyncio.events", "asyncio.runners"):
        try:
            mod = importlib.import_module(mod_name)
            if hasattr(mod, "new_event_loop"):
                setattr(mod, "new_event_loop", _deny_net)
            if hasattr(mod, "run"):
                setattr(mod, "run", _deny_asyncio_run)
            base_pol = getattr(mod, "BaseDefaultEventLoopPolicy", None)
            if base_pol is not None and hasattr(base_pol, "new_event_loop"):
                setattr(base_pol, "new_event_loop", _deny_net)
        except Exception:
            pass
    try:
        pol = _asyncio.get_event_loop_policy()
        if pol is not None and hasattr(type(pol), "new_event_loop"):
            setattr(type(pol), "new_event_loop", _deny_net)
    except Exception:
        pass
    for name in (
        "create_connection", "create_server", "create_datagram_endpoint",
        "getaddrinfo", "getnameinfo", "connect_accepted_socket",
        "sock_connect", "sock_accept", "sock_recv", "sock_sendall",
        "sock_sendto", "sock_recvfrom",
        "create_unix_connection", "create_unix_server",
    ):
        if hasattr(_asyncio.BaseEventLoop, name):
            setattr(_asyncio.BaseEventLoop, name, _deny_net)

    # Guard BaseProactorEventLoop / BaseSelectorEventLoop / _UnixSelectorEventLoop
    # cleanup so even direct instantiation (blocked socketpair in _make_self_pipe)
    # never emits AttributeError in __del__/close().
    for mod_name, cls_name in (
        ("asyncio.proactor_events", "BaseProactorEventLoop"),
        ("asyncio.selector_events", "BaseSelectorEventLoop"),
    ):
        try:
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name, None)
            orig_close = getattr(cls, "_close_self_pipe", None)
            if callable(orig_close):
                def _make_safe_close(_orig):
                    def _safe_close(self):
                        if not _hasattr(self, "_ssock") or not _hasattr(self, "_csock"):
                            return
                        return _orig(self)
                    return _isolate_fn(_safe_close)
                setattr(cls, "_close_self_pipe", _make_safe_close(orig_close))
        except Exception:
            pass
    if os.name != "nt":
        try:
            u_mod = importlib.import_module("asyncio.unix_events")
            u_cls = getattr(u_mod, "_UnixSelectorEventLoop", None)
            if u_cls is not None:
                for m_name in ("create_unix_connection", "create_unix_server"):
                    if hasattr(u_cls, m_name):
                        setattr(u_cls, m_name, _deny_net)
                orig_u_close = getattr(u_cls, "close", None)
                if callable(orig_u_close):
                    def _make_safe_unix_close(_orig):
                        def _safe_unix_close(self):
                            if not _hasattr(self, "_signal_handlers"):
                                self._signal_handlers = {}
                            return _orig(self)
                        return _isolate_fn(_safe_unix_close)
                    setattr(u_cls, "close", _make_safe_unix_close(orig_u_close))
        except Exception:
            pass

    def _deny_subproc(*_a, **_kw):
        raise _PermissionError(_subproc_msg)

    def _blocked_popen_init(self, *_a, **_kw):
        raise _PermissionError(_subproc_msg)

    def _no_which(*_a, **_kw):
        return None

    _deny_subproc = _isolate_fn(_deny_subproc)
    _BlockedPopen = type("_BlockedPopen", (), {"__init__": _isolate_fn(_blocked_popen_init)})

    subprocess.Popen = _BlockedPopen
    shutil.which = _isolate_fn(_no_which)
    for name in (
        "system", "popen", "spawnl", "spawnle", "spawnlp", "spawnlpe",
        "spawnv", "spawnve", "spawnvp", "spawnvpe",
        "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
        "fork", "forkpty", "startfile",
    ):
        if hasattr(os, name):
            setattr(os, name, _deny_subproc)

    # Block PEP 669 sys.monitoring callbacks in Python 3.12+ (defense-in-depth
    # alongside sys._getframe / sys.settrace / sys.setprofile audit-hook blocks).
    mon = getattr(sys, "monitoring", None)
    if mon is not None:
        for m_name in ("use_tool_id", "register_callback", "set_events", "set_local_events"):
            if hasattr(mon, m_name):
                try:
                    setattr(mon, m_name, _deny_introspect)
                except Exception:
                    pass


def _make_path_helpers():
    """Return a fresh, independent tuple of pure closure-less helper functions
    (zero __closure__, zero __defaults__, empty {} __globals__, zero LOAD_GLOBAL).
    Called separately by _make_audit_hook and _make_unaudited_guard so no helper
    function or closure cell is EVER shared between _hook and user-reachable wrappers."""
    def _p_normcase(path, os_name):
        if os_name == "nt":
            return path.replace("/", "\\").lower()
        return path

    def _p_basename(path, os_name):
        if os_name == "nt":
            p = path.replace("/", "\\")
            if p[1:2] == ":" and p[:1].isalpha():
                p = p[2:]
            return p.rpartition("\\")[2]
        return path.rpartition("/")[2]

    def _p_c_islink(path, os_name, c_lstat, s_ifmt, s_iflnk, reparse_tags, get_attr, exc_t):
        try:
            st = c_lstat(path)
        except exc_t:
            return False
        if (st.st_mode & s_ifmt) == s_iflnk:
            return True
        if os_name == "nt" and get_attr(st, "st_reparse_tag", 0) in reparse_tags:
            return True
        return False

    def _p_c_realpath_nt(
        path, c_full, c_final, c_lstat, c_readlink, s_ifmt, s_iflnk, reparse_tags, get_attr, get_len, exc_t
    ):
        work = path
        hops = 0
        while True:
            full = c_full(work)
            try:
                return c_final(full)
            except exc_t:
                pass
            cur = full.rstrip("\\/")
            if get_len(cur) == 2 and cur[1] == ":" and cur[0].isalpha():
                cur = cur + "\\"
            tail = []
            restarted = False
            while True:
                # Detect broken/dangling symlinks or junctions even when c_final fails.
                try:
                    st = c_lstat(cur)
                except exc_t:
                    st = None
                if st is not None and (
                    (st.st_mode & s_ifmt) == s_iflnk
                    or get_attr(st, "st_reparse_tag", 0) in reparse_tags
                ):
                    hops += 1
                    if hops > 40:
                        raise exc_t("symlink loop")
                    target = c_readlink(cur)
                    tlow = target.lower()
                    if tlow.startswith("\\\\?\\unc\\"):
                        target = "\\\\" + target[8:]
                    elif tlow.startswith("\\\\?\\") or tlow.startswith("\\\\.\\"):
                        target = target[4:]
                    if not (
                        target.startswith("\\")
                        or target.startswith("/")
                        or (get_len(target) >= 2 and target[1] == ":" and target[0].isalpha())
                    ):
                        pidx = cur.rfind("\\")
                        base_dir = cur[:pidx] if pidx > 2 else cur[:3]
                        target = base_dir.rstrip("\\") + "\\" + target
                    if tail:
                        tail.reverse()
                        work = target.rstrip("\\") + "\\" + "\\".join(tail)
                    else:
                        work = target
                    restarted = True
                    break
                idx = cur.rfind("\\")
                if idx <= 2 and get_len(cur) >= 2 and cur[1] == ":":
                    if idx == 2 and get_len(cur) > 3:
                        tail.append(cur[3:])
                        cur = cur[:3]
                        try:
                            resolved = c_final(cur)
                        except exc_t:
                            resolved = cur
                        break
                    resolved = cur
                    break
                if idx < 0:
                    resolved = cur
                    break
                part = cur[idx + 1:]
                parent = cur[:idx]
                if part:
                    tail.append(part)
                if not parent or parent == cur:
                    resolved = cur
                    break
                cur = parent
                if get_len(cur) == 2 and cur[1] == ":" and cur[0].isalpha():
                    cur = cur + "\\"
                try:
                    resolved = c_final(cur)
                    break
                except exc_t:
                    if get_len(cur) == 3 and cur[1] == ":":
                        resolved = cur
                        break
                    continue
            if restarted:
                continue
            if tail:
                tail.reverse()
                resolved = resolved.rstrip("\\") + "\\" + "\\".join(tail)
            return resolved

    def _p_c_realpath_posix(path, c_getcwd, c_lstat, c_readlink, s_ifmt, s_iflnk, get_len, exc_t):
        if path.startswith("/"):
            cur = ""
            queue = [p for p in path.split("/") if p]
        else:
            cwd = c_getcwd()
            cur = ""
            queue = [p for p in cwd.split("/") if p] + [p for p in path.split("/") if p]
        hops = 0
        idx = 0
        while idx < get_len(queue):
            seg = queue[idx]
            idx += 1
            if not seg or seg == ".":
                continue
            if seg == "..":
                if cur:
                    slash = cur.rfind("/")
                    cur = cur[:slash] if slash > 0 else ""
                continue
            nxt = cur + "/" + seg
            try:
                st = c_lstat(nxt)
            except exc_t:
                cur = nxt
                continue
            if (st.st_mode & s_ifmt) == s_iflnk:
                hops += 1
                if hops > 40:
                    raise exc_t("symlink loop")
                target = c_readlink(nxt)
                rest = queue[idx:]
                if target.startswith("/"):
                    cur = ""
                    queue = [p for p in target.split("/") if p] + rest
                else:
                    queue = [p for p in target.split("/") if p] + rest
                idx = 0
            else:
                cur = nxt
        return cur or "/"

    def _p_canonical(
        path,
        os_name,
        use_c_path,
        c_full,
        c_final,
        c_getcwd,
        c_lstat,
        c_readlink,
        s_ifmt,
        s_iflnk,
        reparse_tags,
        real_realpath,
        real_abspath,
        normcase_fb,
        get_attr,
        get_len,
        exc_t,
        c_realpath_nt_fn,
        c_realpath_posix_fn,
        normcase_fn,
    ):
        if os_name == "nt":
            text = path.replace("/", "\\")
            low = text.lower()
            if low.startswith("\\\\?\\unc\\"):
                text = "\\\\" + text[8:]
            elif low.startswith("\\\\?\\") or low.startswith("\\\\.\\"):
                text = text[4:]
            path = text
        if use_c_path:
            if os_name == "nt":
                resolved = c_realpath_nt_fn(
                    path, c_full, c_final, c_lstat, c_readlink, s_ifmt, s_iflnk, reparse_tags, get_attr, get_len, exc_t
                )
                rlow = resolved.lower()
                if rlow.startswith("\\\\?\\unc\\"):
                    resolved = "\\\\" + resolved[8:]
                elif rlow.startswith("\\\\?\\") or rlow.startswith("\\\\.\\"):
                    resolved = resolved[4:]
                return normcase_fn(resolved, os_name)
            resolved = c_realpath_posix_fn(
                path, c_getcwd, c_lstat, c_readlink, s_ifmt, s_iflnk, get_len, exc_t
            )
            return normcase_fn(resolved, os_name)
        return normcase_fb(real_realpath(real_abspath(path)))

    def _p_within(target, root, os_sep):
        return target == root or target.startswith(root.rstrip(os_sep) + os_sep)

    def _p_blocked_raw(path):
        text = path.strip()
        if not text:
            return False
        if text.startswith("\\") or text.startswith("//"):
            return True
        norm = text.replace("/", "\\")
        if norm.startswith("\\\\") or norm.startswith("\\??\\"):
            return True
        return False

    def _p_network_spelled(path, get_len):
        text = path.strip().replace("/", "\\")
        if text.startswith("\\??\\"):
            rest_nt = text[4:]
            if (
                get_len(rest_nt) >= 2
                and rest_nt[0].isalpha()
                and rest_nt[1] == ":"
                and (get_len(rest_nt) == 2 or rest_nt[2] == "\\")
            ):
                return False
            return True
        if not text.startswith("\\\\"):
            return False
        rest = text[2:]
        if (
            rest[:2] in ("?\\", ".\\")
            and get_len(rest) >= 4
            and rest[2].isalpha()
            and rest[3] == ":"
            and (get_len(rest) == 4 or rest[4] == "\\")
        ):
            return False
        return True

    def _p_as_path(value, isinst, int_t, bool_t, bytes_t, str_t, str_str, bytes_dec, fs_enc, fs_err, fspath, exc_t, perm_err):
        if value is None or isinst(value, (int_t, bool_t)):
            return None
        if isinst(value, bytes_t):
            try:
                return str_str(bytes_dec(value, fs_enc, fs_err))
            except exc_t as exc:
                raise perm_err("Path bytes could not be decoded safely inside run_data_script") from exc
        if isinst(value, str_t):
            return str_str(value)
        try:
            raw = fspath(value)
        except exc_t:
            return None
        if isinst(raw, bytes_t):
            try:
                return str_str(bytes_dec(raw, fs_enc, fs_err))
            except exc_t as exc:
                raise perm_err("Path bytes could not be decoded safely inside run_data_script") from exc
        if isinst(raw, str_t):
            return str_str(raw)
        return None

    def _p_strict_path(value, get_type, int_t, bytes_t, str_t, bytes_dec, fs_enc, fs_err, exc_t, perm_err):
        if value is None:
            return None
        vt = get_type(value)
        if vt is str_t:
            return value
        if vt is bytes_t:
            try:
                return bytes_dec(value, fs_enc, fs_err)
            except exc_t as exc:
                raise perm_err("Path bytes could not be decoded safely inside run_data_script") from exc
        if vt is int_t:
            return None
        raise perm_err("Non-primitive path argument is blocked inside run_data_script")

    def _p_parts_of(path, os_name, get_len):
        norm = path.replace("/", "\\")
        if os_name == "nt":
            low = norm.lower()
            if low.startswith(("\\\\?\\", "\\\\.\\")):
                norm = norm[4:]
            if get_len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
                norm = norm[2:]
        return [p for p in norm.split("\\") if p]

    def _p_has_reserved_or_ads(raw_path, parts_fn, os_name, get_len, reserved):
        for seg in parts_fn(raw_path, os_name, get_len):
            if ":" in seg:
                return True
            cleaned = seg.rstrip(" .")
            if cleaned and cleaned.split(".", 1)[0].upper() in reserved:
                return True
        return False

    def _p_is_sensitive_path(raw_path, canonical_path, parts_fn, os_name, get_len):
        for p in (raw_path, canonical_path):
            segs = parts_fn(p, os_name, get_len)
            for seg in segs:
                low = seg.strip().rstrip(" .").lower()
                if low == ".git" or low == "secrets":
                    return True
            if segs:
                base = segs[-1].strip().rstrip(" .").lower()
                if (
                    base == ".env"
                    or base.startswith(".env.")
                    or base.endswith(".pem")
                    or base.endswith(".key")
                    or base == "secrets"
                    or base.startswith("secrets.")
                    or base.startswith((".secrets.key", ".vault.key"))
                    or base.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
                ):
                    return True
        return False

    def _p_is_stdlib_secrets(canonical_path, rt_roots, basename_fn, os_name, within_fn, os_sep):
        base = basename_fn(canonical_path, os_name).lower()
        if not (base == "secrets.py" or (base.startswith("secrets.") and base.endswith(".pyc"))):
            return False
        for r in rt_roots:
            if within_fn(canonical_path, r, os_sep):
                return True
        return False

    def _p_disabled_import_error(name, top, hints, imp_err):
        base = f"Importing {name[:80]} is disabled inside run_data_script"
        hint = hints.get((top or "").lower())
        if hint:
            return imp_err(f"{base}: {hint}")
        return imp_err(base)

    def _p_check_path(
        target,
        writing,
        tls,
        input_root,
        output_root,
        scratch_root,
        deny_roots,
        exclude_roots,
        rt_roots,
        os_name,
        os_sep,
        use_c_path,
        c_full,
        c_final,
        c_getcwd,
        c_lstat,
        c_readlink,
        s_ifmt,
        s_iflnk,
        reparse_tags,
        real_realpath,
        real_abspath,
        normcase_fb,
        reserved,
        perm_err,
        exc_t,
        get_len,
        get_attr,
        blocked_raw_fn,
        net_spelled_fn,
        parts_fn,
        has_reserved_fn,
        canonical_fn,
        c_realpath_nt_fn,
        c_realpath_posix_fn,
        normcase_fn,
        basename_fn,
        within_fn,
        sensitive_fn,
        stdlib_secrets_fn,
    ):
        if target is None:
            return
        if blocked_raw_fn(target) or net_spelled_fn(target, get_len):
            raise perm_err(f"Network or device path is blocked inside run_data_script: {target}")
        if has_reserved_fn(target, parts_fn, os_name, get_len, reserved):
            raise perm_err(f"Reserved Windows name or alternate data stream is blocked: {target}")
        if tls is not None:
            prev_checking = get_attr(tls, "checking", False)
            tls.checking = True
        try:
            canonical = canonical_fn(
                target,
                os_name,
                use_c_path,
                c_full,
                c_final,
                c_getcwd,
                c_lstat,
                c_readlink,
                s_ifmt,
                s_iflnk,
                reparse_tags,
                real_realpath,
                real_abspath,
                normcase_fb,
                get_attr,
                get_len,
                exc_t,
                c_realpath_nt_fn,
                c_realpath_posix_fn,
                normcase_fn,
            )
        except exc_t as exc:
            raise perm_err(f"Path could not be resolved safely: {target}") from exc
        finally:
            if tls is not None:
                tls.checking = prev_checking
        if net_spelled_fn(canonical, get_len):
            raise perm_err(f"Network or device path is blocked inside run_data_script: {target}")
        if has_reserved_fn(canonical, parts_fn, os_name, get_len, reserved):
            raise perm_err(f"Reserved Windows name or alternate data stream is blocked: {target}")
        for droot in deny_roots:
            if within_fn(canonical, droot, os_sep):
                raise perm_err(f"Access to protected path is blocked: {target}")
        for exroot in exclude_roots:
            if within_fn(canonical, exroot, os_sep) and not (
                within_fn(canonical, input_root, os_sep) or within_fn(canonical, output_root, os_sep)
            ):
                raise perm_err(f"Access to protected path is blocked: {target}")
        in_runtime = False
        if not writing:
            for r in rt_roots:
                if within_fn(canonical, r, os_sep):
                    in_runtime = True
                    break
        if sensitive_fn(target, canonical, parts_fn, os_name, get_len):
            if not (in_runtime and stdlib_secrets_fn(canonical, rt_roots, basename_fn, os_name, within_fn, os_sep)):
                action = "Writing" if writing else "Reading"
                raise perm_err(f"{action} sensitive path is blocked inside run_data_script: {target}")
        if writing:
            if not (
                within_fn(canonical, output_root, os_sep)
                or (scratch_root and within_fn(canonical, scratch_root, os_sep))
            ):
                raise perm_err(
                    f"Writes outside OUTPUT_DIR are blocked inside run_data_script: {target}"
                )
            return canonical
        if in_runtime:
            return canonical
        if not (
            within_fn(canonical, input_root, os_sep)
            or within_fn(canonical, output_root, os_sep)
            or (scratch_root and within_fn(canonical, scratch_root, os_sep))
        ):
            raise perm_err(
                f"Reads outside INPUT_DIR are blocked inside run_data_script: {target}"
            )
        return canonical

    def _p_coerce_once(
        arg, allow_int, get_type, isinst, str_t, bytes_t, int_t, bool_t,
        str_str, bytes_slice, slice_all, fspath, perm_err, type_err,
    ):
        if arg is None:
            return None
        t = get_type(arg)
        if t is str_t or t is bytes_t:
            return arg
        if t is int_t:
            if allow_int:
                return arg
            raise perm_err("Non-primitive path argument is blocked inside run_data_script")
        if t is bool_t:
            raise perm_err("Non-primitive path argument is blocked inside run_data_script")
        if isinst(arg, str_t):
            return str_str(arg)
        if isinst(arg, bytes_t):
            return bytes_slice(arg, slice_all)
        raw = fspath(arg)
        rt = get_type(raw)
        if rt is str_t or rt is bytes_t:
            return raw
        if isinst(raw, str_t):
            return str_str(raw)
        if isinst(raw, bytes_t):
            return bytes_slice(raw, slice_all)
        raise type_err("os.fspath() must return str or bytes")

    return (
        _isolate_fn(_p_normcase),
        _isolate_fn(_p_basename),
        _isolate_fn(_p_c_islink),
        _isolate_fn(_p_c_realpath_nt),
        _isolate_fn(_p_c_realpath_posix),
        _isolate_fn(_p_canonical),
        _isolate_fn(_p_within),
        _isolate_fn(_p_blocked_raw),
        _isolate_fn(_p_network_spelled),
        _isolate_fn(_p_as_path),
        _isolate_fn(_p_strict_path),
        _isolate_fn(_p_parts_of),
        _isolate_fn(_p_has_reserved_or_ads),
        _isolate_fn(_p_is_sensitive_path),
        _isolate_fn(_p_is_stdlib_secrets),
        _isolate_fn(_p_disabled_import_error),
        _isolate_fn(_p_check_path),
        _isolate_fn(_p_coerce_once),
    )


def _make_audit_proxy_fn(op_name, orig_name="guarded", orig_doc=None):
    """Build a minimal guarded wrapper that closes over ONLY an op-name string
    and the public ``sys`` module (ZERO callable C builtins, ZERO raw ``real``
    or ``c_lstat``/``c_final``/``c_full``/``_real_open`` cells, empty ``{}``
    ``__globals__``, ZERO ``LOAD_GLOBAL``). All validation and raw C dispatch
    execute exclusively inside ``_hook`` in CPython's unreachable audit hook list."""
    _op = str(op_name)
    _sys_mod = sys

    def _audit_proxy(*args, **kwargs):
        box = []
        _sys_mod.audit("_ij_sandbox_op", _op, args, kwargs, box)
        return box[0]

    _iso = _isolate_fn(_audit_proxy)
    _iso.__name__ = orig_name
    _iso.__doc__ = orig_doc
    return _iso


def _make_audit_hook(
    input_root,
    output_root,
    scratch_root,
    deny_roots,
    exclude_roots,
    rt_roots,
    stdlib_dynload_roots,
    blocked_native_roots,
    os_name,
    os_sep,
    use_c_path,
    c_full,
    c_final,
    c_getcwd,
    c_lstat,
    c_readlink,
    s_ifmt,
    s_iflnk,
    s_ifdir,
    reparse_tags,
    fs_enc,
    fs_err,
    c_fspath,
    real_realpath,
    real_abspath,
    normcase_fb,
    islink_fb,
    ext_suffixes,
    stdlib,
    script_modules,
    allow_native,
    no_import_ffi,
    no_import_subproc,
    no_import_gui,
    no_import_os_low,
    reserved,
    write_flags,
    o_directory,
    o_temporary,
    default_dir_fds,
    dir_fd_args,
    write_events,
    copy_events,
    read_events,
    link_events,
    spawn_events,
    ffi_events,
    network_events,
    introspect_events,
    blocked_hints,
    net_msg,
    subproc_msg,
    ffi_msg,
    introspect_msg,
    guard_mutate_msg,
    raw_ops=None,
):
    """Build the C-level sys.addaudithook callback in its own isolated scope.

    Shares ZERO closure cells, ZERO helper functions, and ZERO mutable state
    (_tls) with _guard_unaudited_fn, _install_import_guard, or any user-reachable
    object. Holds the private raw C op dispatch table (``raw_ops``) exclusively
    inside CPython's unreachable audit-hook list so no user-inspectable
    ``__closure__`` exposes raw C builtins. Resolves paths directly via unbound
    C builtins (nt/posix) so mutating ntpath.__dict__ / posixpath.__dict__ /
    os.__dict__ cannot alter confinement.
    """
    (
        _p_normcase,
        _p_basename,
        _p_c_islink,
        _p_c_realpath_nt,
        _p_c_realpath_posix,
        _p_canonical,
        _p_within,
        _p_blocked_raw,
        _p_network_spelled,
        _p_as_path,
        _p_strict_path,
        _p_parts_of,
        _p_has_reserved_or_ads,
        _p_is_sensitive_path,
        _p_is_stdlib_secrets,
        _p_disabled_import_error,
        _p_check_path,
        _p_coerce_once,
    ) = _make_path_helpers()

    _PermissionError = PermissionError
    _ImportError = ImportError
    _TypeError = TypeError
    _Exception = Exception
    _isinstance = isinstance
    _type = type
    _str = str
    _int = int
    _bool = bool
    _bytes = bytes
    _tuple = tuple
    _dict = dict
    _list = list
    _list_append = list.append
    _list_clear = list.clear
    _len = len
    _getattr = getattr
    _id = id
    _str_str = str.__str__
    _str_enc = str.encode
    _bytes_dec = bytes.decode
    _bytes_slice = bytes.__getitem__
    _slice_all = slice(None)
    _int_and = int.__and__
    _int_bool = int.__bool__
    _int_index = int.__index__
    op_table = raw_ops
    open_ops = frozenset(("os.open", "nt.open", "posix.open"))

    _guard_fn_ids = frozenset((
        _id(_p_normcase),
        _id(_p_basename),
        _id(_p_c_islink),
        _id(_p_c_realpath_nt),
        _id(_p_c_realpath_posix),
        _id(_p_canonical),
        _id(_p_within),
        _id(_p_blocked_raw),
        _id(_p_network_spelled),
        _id(_p_as_path),
        _id(_p_strict_path),
        _id(_p_parts_of),
        _id(_p_has_reserved_or_ads),
        _id(_p_is_sensitive_path),
        _id(_p_is_stdlib_secrets),
        _id(_p_disabled_import_error),
        _id(_p_check_path),
        _id(_p_coerce_once),
        _id(real_realpath),
        _id(real_abspath),
        _id(normcase_fb),
        _id(islink_fb),
    ))

    def _hook(event, args):
        ev = _str_str(event) if _isinstance(event, _str) else ""
        if ev == "_ij_sandbox_op":
            if op_table is None or _len(args) != 4:
                raise _PermissionError("Invalid sandbox dispatch inside run_data_script")
            op_name, call_args, call_kwargs, result_box = args
            if (
                _type(op_name) is not _str
                or _type(call_args) is not _tuple
                or _type(call_kwargs) is not _dict
                or _type(result_box) is not _list
            ):
                raise _PermissionError("Invalid sandbox dispatch arguments inside run_data_script")
            real_fn = op_table.get(op_name)
            if real_fn is None:
                raise _PermissionError("Unknown sandbox operation inside run_data_script")
            for k in call_kwargs:
                if _type(k) is not _str:
                    raise _PermissionError("Invalid keyword argument name inside run_data_script")
            _list_clear(result_box)
            if op_name in open_ops:
                if "dir_fd" in call_kwargs and call_kwargs["dir_fd"] is not None:
                    raise _PermissionError("dir_fd path operations are disabled inside run_data_script")
                for k in call_kwargs:
                    if k not in ("path", "flags", "mode", "dir_fd"):
                        raise _TypeError(f"open() got an unexpected keyword argument {k!r}")
                n_pos = _len(call_args)
                if n_pos > 3:
                    raise _TypeError(f"open() takes at most 3 positional arguments ({n_pos} given)")
                if n_pos >= 1:
                    if "path" in call_kwargs:
                        raise _TypeError("open() got multiple values for argument 'path'")
                    raw_path = call_args[0]
                elif "path" in call_kwargs:
                    raw_path = call_kwargs["path"]
                else:
                    raise _TypeError("open() missing required argument 'path' (pos 1)")
                if n_pos >= 2:
                    if "flags" in call_kwargs:
                        raise _TypeError("open() got multiple values for argument 'flags'")
                    raw_flags = call_args[1]
                elif "flags" in call_kwargs:
                    raw_flags = call_kwargs["flags"]
                else:
                    raise _TypeError("open() missing required argument 'flags' (pos 2)")
                if n_pos >= 3:
                    if "mode" in call_kwargs:
                        raise _TypeError("open() got multiple values for argument 'mode'")
                    raw_mode = call_args[2]
                elif "mode" in call_kwargs:
                    raw_mode = call_kwargs["mode"]
                else:
                    raw_mode = 0o777
                coerced_path = _p_coerce_once(
                    raw_path, False, _type, _isinstance, _str, _bytes, _int, _bool,
                    _str_str, _bytes_slice, _slice_all, c_fspath, _PermissionError, _TypeError,
                )
                coerced_flags = _int_index(raw_flags) if _isinstance(raw_flags, _int) else raw_flags
                coerced_mode = _int_index(raw_mode) if _isinstance(raw_mode, _int) else raw_mode
                _list_append(result_box, real_fn(coerced_path, coerced_flags, coerced_mode))
                return
            if "dir_fd" in call_kwargs and call_kwargs["dir_fd"] is not None:
                raise _PermissionError("dir_fd path lookups are disabled inside run_data_script")
            kw_key = None
            if _len(call_args) >= 1:
                raw_arg = call_args[0]
                rest_args = call_args[1:]
            elif "path" in call_kwargs:
                kw_key = "path"
                raw_arg = call_kwargs["path"]
                rest_args = ()
            elif "filename" in call_kwargs:
                kw_key = "filename"
                raw_arg = call_kwargs["filename"]
                rest_args = ()
            elif "s" in call_kwargs:
                kw_key = "s"
                raw_arg = call_kwargs["s"]
                rest_args = ()
            else:
                raw_arg = None
                rest_args = ()
            text = _p_as_path(
                raw_arg, _isinstance, _int, _bool, _bytes, _str, _str_str, _bytes_dec,
                fs_enc, fs_err, c_fspath, _Exception, _PermissionError,
            )
            if text is not None:
                _p_check_path(
                    text,
                    False,
                    None,
                    input_root,
                    output_root,
                    scratch_root,
                    deny_roots,
                    exclude_roots,
                    rt_roots,
                    os_name,
                    os_sep,
                    use_c_path,
                    c_full,
                    c_final,
                    c_getcwd,
                    c_lstat,
                    c_readlink,
                    s_ifmt,
                    s_iflnk,
                    reparse_tags,
                    real_realpath,
                    real_abspath,
                    normcase_fb,
                    reserved,
                    _PermissionError,
                    _Exception,
                    _len,
                    _getattr,
                    _p_blocked_raw,
                    _p_network_spelled,
                    _p_parts_of,
                    _p_has_reserved_or_ads,
                    _p_canonical,
                    _p_c_realpath_nt,
                    _p_c_realpath_posix,
                    _p_normcase,
                    _p_basename,
                    _p_within,
                    _p_is_sensitive_path,
                    _p_is_stdlib_secrets,
                )
                fwd = _str_enc(text, fs_enc, fs_err) if _isinstance(raw_arg, _bytes) else text
                if kw_key is not None:
                    fwd_kw = _dict(call_kwargs)
                    fwd_kw[kw_key] = fwd
                    _list_append(result_box, real_fn(*call_args, **fwd_kw))
                    return
                _list_append(result_box, real_fn(fwd, *rest_args, **call_kwargs))
                return
            _list_append(result_box, real_fn(*call_args, **call_kwargs))
            return
        if ev == "open":
            path = (
                _p_strict_path(
                    args[0], _type, _int, _bytes, _str, _bytes_dec,
                    fs_enc, fs_err, _Exception, _PermissionError,
                )
                if args
                else None
            )
            mode = args[1] if _len(args) > 1 else None
            flags = args[2] if _len(args) > 2 else None
            writing = False
            if _isinstance(mode, _str):
                mode_s = _str_str(mode)
                if mode_s:
                    for ch in mode_s:
                        if ch in "wxa+":
                            writing = True
                            break
            has_o_temp = (
                _int_bool(_int_and(flags, o_temporary))
                if (o_temporary and _isinstance(flags, _int))
                else False
            )
            if not writing and _isinstance(flags, _int):
                writing = _int_bool(_int_and(flags, write_flags))
            if has_o_temp:
                writing = True
            if os_name != "nt" and mode is None:
                if o_directory and _isinstance(flags, _int) and _int_bool(_int_and(flags, o_directory)):
                    raise _PermissionError("Opening directory file descriptors is disabled inside run_data_script")
            canonical = _p_check_path(
                path,
                writing,
                None,
                input_root,
                output_root,
                scratch_root,
                deny_roots,
                exclude_roots,
                rt_roots,
                os_name,
                os_sep,
                use_c_path,
                c_full,
                c_final,
                c_getcwd,
                c_lstat,
                c_readlink,
                s_ifmt,
                s_iflnk,
                reparse_tags,
                real_realpath,
                real_abspath,
                normcase_fb,
                reserved,
                _PermissionError,
                _Exception,
                _len,
                _getattr,
                _p_blocked_raw,
                _p_network_spelled,
                _p_parts_of,
                _p_has_reserved_or_ads,
                _p_canonical,
                _p_c_realpath_nt,
                _p_c_realpath_posix,
                _p_normcase,
                _p_basename,
                _p_within,
                _p_is_sensitive_path,
                _p_is_stdlib_secrets,
            )
            if has_o_temp and (
                canonical is None
                or not (
                    _p_within(canonical, output_root, os_sep)
                    or (scratch_root and _p_within(canonical, scratch_root, os_sep))
                )
            ):
                raise _PermissionError(
                    "O_TEMPORARY is only permitted inside OUTPUT_DIR or scratch space inside run_data_script"
                )
            if os_name != "nt" and mode is None and canonical is not None and use_c_path and c_lstat is not None:
                try:
                    st_open = c_lstat(canonical)
                    if (st_open.st_mode & s_ifmt) == s_ifdir:
                        raise _PermissionError(
                            "Opening directory file descriptors is disabled inside run_data_script"
                        )
                except _PermissionError:
                    raise
                except _Exception:
                    pass
            return
        if ev in write_events:
            if ev in dir_fd_args:
                for dfd_idx in dir_fd_args[ev]:
                    if dfd_idx < _len(args):
                        dfd = args[dfd_idx]
                        if dfd is not None and not (_type(dfd) is _int and dfd in default_dir_fds):
                            raise _PermissionError(
                                "dir_fd path operations are disabled inside run_data_script"
                            )
            for idx in write_events[ev]:
                if idx < _len(args):
                    raw_arg = args[idx]
                    if _isinstance(raw_arg, _int):
                        raise _PermissionError(
                            "Integer file descriptor write operations are disabled inside run_data_script"
                        )
                    _p_check_path(
                        _p_strict_path(
                            raw_arg, _type, _int, _bytes, _str, _bytes_dec,
                            fs_enc, fs_err, _Exception, _PermissionError,
                        ),
                        True,
                        None,
                        input_root,
                        output_root,
                        scratch_root,
                        deny_roots,
                        exclude_roots,
                        rt_roots,
                        os_name,
                        os_sep,
                        use_c_path,
                        c_full,
                        c_final,
                        c_getcwd,
                        c_lstat,
                        c_readlink,
                        s_ifmt,
                        s_iflnk,
                        reparse_tags,
                        real_realpath,
                        real_abspath,
                        normcase_fb,
                        reserved,
                        _PermissionError,
                        _Exception,
                        _len,
                        _getattr,
                        _p_blocked_raw,
                        _p_network_spelled,
                        _p_parts_of,
                        _p_has_reserved_or_ads,
                        _p_canonical,
                        _p_c_realpath_nt,
                        _p_c_realpath_posix,
                        _p_normcase,
                        _p_basename,
                        _p_within,
                        _p_is_sensitive_path,
                        _p_is_stdlib_secrets,
                    )
            return
        if ev in copy_events:
            r_idx, w_idx = copy_events[ev]
            if r_idx < _len(args):
                _p_check_path(
                    _p_strict_path(
                        args[r_idx], _type, _int, _bytes, _str, _bytes_dec,
                        fs_enc, fs_err, _Exception, _PermissionError,
                    ),
                    False,
                    None,
                    input_root,
                    output_root,
                    scratch_root,
                    deny_roots,
                    exclude_roots,
                    rt_roots,
                    os_name,
                    os_sep,
                    use_c_path,
                    c_full,
                    c_final,
                    c_getcwd,
                    c_lstat,
                    c_readlink,
                    s_ifmt,
                    s_iflnk,
                    reparse_tags,
                    real_realpath,
                    real_abspath,
                    normcase_fb,
                    reserved,
                    _PermissionError,
                    _Exception,
                    _len,
                    _getattr,
                    _p_blocked_raw,
                    _p_network_spelled,
                    _p_parts_of,
                    _p_has_reserved_or_ads,
                    _p_canonical,
                    _p_c_realpath_nt,
                    _p_c_realpath_posix,
                    _p_normcase,
                    _p_basename,
                    _p_within,
                    _p_is_sensitive_path,
                    _p_is_stdlib_secrets,
                )
            if w_idx < _len(args):
                _p_check_path(
                    _p_strict_path(
                        args[w_idx], _type, _int, _bytes, _str, _bytes_dec,
                        fs_enc, fs_err, _Exception, _PermissionError,
                    ),
                    True,
                    None,
                    input_root,
                    output_root,
                    scratch_root,
                    deny_roots,
                    exclude_roots,
                    rt_roots,
                    os_name,
                    os_sep,
                    use_c_path,
                    c_full,
                    c_final,
                    c_getcwd,
                    c_lstat,
                    c_readlink,
                    s_ifmt,
                    s_iflnk,
                    reparse_tags,
                    real_realpath,
                    real_abspath,
                    normcase_fb,
                    reserved,
                    _PermissionError,
                    _Exception,
                    _len,
                    _getattr,
                    _p_blocked_raw,
                    _p_network_spelled,
                    _p_parts_of,
                    _p_has_reserved_or_ads,
                    _p_canonical,
                    _p_c_realpath_nt,
                    _p_c_realpath_posix,
                    _p_normcase,
                    _p_basename,
                    _p_within,
                    _p_is_sensitive_path,
                    _p_is_stdlib_secrets,
                )
            return
        if ev in read_events:
            for idx in read_events[ev]:
                if idx < _len(args):
                    raw_arg = args[idx]
                    if _isinstance(raw_arg, _int):
                        raise _PermissionError(
                            "Integer file descriptor directory operations are disabled inside run_data_script"
                        )
                    _p_check_path(
                        _p_strict_path(
                            raw_arg, _type, _int, _bytes, _str, _bytes_dec,
                            fs_enc, fs_err, _Exception, _PermissionError,
                        ),
                        False,
                        None,
                        input_root,
                        output_root,
                        scratch_root,
                        deny_roots,
                        exclude_roots,
                        rt_roots,
                        os_name,
                        os_sep,
                        use_c_path,
                        c_full,
                        c_final,
                        c_getcwd,
                        c_lstat,
                        c_readlink,
                        s_ifmt,
                        s_iflnk,
                        reparse_tags,
                        real_realpath,
                        real_abspath,
                        normcase_fb,
                        reserved,
                        _PermissionError,
                        _Exception,
                        _len,
                        _getattr,
                        _p_blocked_raw,
                        _p_network_spelled,
                        _p_parts_of,
                        _p_has_reserved_or_ads,
                        _p_canonical,
                        _p_c_realpath_nt,
                        _p_c_realpath_posix,
                        _p_normcase,
                        _p_basename,
                        _p_within,
                        _p_is_sensitive_path,
                        _p_is_stdlib_secrets,
                    )
            return
        if ev in introspect_events:
            raise _PermissionError(introspect_msg)
        if ev in ("object.__setattr__", "object.__delattr__") and args and _id(args[0]) in _guard_fn_ids:
            raise _PermissionError(guard_mutate_msg)
        if ev in link_events:
            raise _PermissionError("Creating links or junctions is disabled inside run_data_script")
        if ev in spawn_events:
            raise _PermissionError(subproc_msg)
        if ev in ffi_events:
            raise _PermissionError(ffi_msg)
        if ev in network_events or (ev.startswith("socket.") and ev != "socket.gethostname"):
            raise _PermissionError(net_msg)
        if (
            ev.startswith("winreg.")
            or ev.startswith("sqlite3.")
            or ev.startswith("ssl.")
            or ev.startswith("mmap.")
            or ev in ("_wmi.exec_query", "os.listvolumes", "os.listmounts", "os.listdrives")
        ):
            raise _PermissionError(f"Operation {ev} is disabled inside run_data_script")
        if ev == "import" and args:
            raw_name = args[0]
            name = _str_str(raw_name) if _isinstance(raw_name, _str) else _str(raw_name)
            top = name.partition(".")[0]
            if top in no_import_ffi:
                raise _PermissionError(ffi_msg)
            if top in no_import_subproc:
                raise _PermissionError(subproc_msg)
            if top in no_import_gui:
                raise _PermissionError("GUI toolkit imports are disabled inside run_data_script")
            if top in no_import_os_low:
                raise _p_disabled_import_error(name, top, blocked_hints, _ImportError)
            native = _len(args) > 1 and args[1] is not None
            if native:
                mod_path = _p_strict_path(
                    args[1], _type, _int, _bytes, _str, _bytes_dec,
                    fs_enc, fs_err, _Exception, _PermissionError,
                )
                if (
                    mod_path is None
                    or _p_blocked_raw(mod_path)
                    or _p_network_spelled(mod_path, _len)
                    or _p_has_reserved_or_ads(mod_path, _p_parts_of, os_name, _len, reserved)
                ):
                    raise _PermissionError(ffi_msg)
                try:
                    if use_c_path:
                        if _p_c_islink(mod_path, os_name, c_lstat, s_ifmt, s_iflnk, reparse_tags, _getattr, _Exception):
                            raise _PermissionError(ffi_msg)
                        if os_name == "nt":
                            raw_abs = _p_normcase(c_full(mod_path), os_name)
                        else:
                            raw_abs = _p_normcase(
                                mod_path if mod_path.startswith("/") else (c_getcwd() + "/" + mod_path),
                                os_name,
                            )
                    else:
                        if islink_fb(mod_path):
                            raise _PermissionError(ffi_msg)
                        raw_abs = normcase_fb(real_abspath(mod_path))
                    c_mod = _p_canonical(
                        mod_path,
                        os_name,
                        use_c_path,
                        c_full,
                        c_final,
                        c_getcwd,
                        c_lstat,
                        c_readlink,
                        s_ifmt,
                        s_iflnk,
                        reparse_tags,
                        real_realpath,
                        real_abspath,
                        normcase_fb,
                        _getattr,
                        _len,
                        _Exception,
                        _p_c_realpath_nt,
                        _p_c_realpath_posix,
                        _p_normcase,
                    )
                except _PermissionError:
                    raise
                except _Exception as exc:
                    raise _PermissionError(ffi_msg) from exc
                blocked_hit = (
                    _p_network_spelled(c_mod, _len)
                    or _p_has_reserved_or_ads(c_mod, _p_parts_of, os_name, _len, reserved)
                )
                if not blocked_hit:
                    for b in blocked_native_roots:
                        if _p_within(c_mod, b, os_sep) or _p_within(raw_abs, b, os_sep):
                            blocked_hit = True
                            break
                if blocked_hit:
                    raise _PermissionError(ffi_msg)
                leaf = name.rpartition(".")[2].lower()
                base_low = _p_basename(c_mod, os_name).lower()
                sfx_ok = False
                for sfx in ext_suffixes:
                    if base_low.endswith(sfx):
                        sfx_ok = True
                        break
                if not base_low.startswith(leaf + ".") or not sfx_ok:
                    raise _PermissionError(ffi_msg)
                if name in allow_native:
                    mod_dirs = [seg.lower() for seg in _p_parts_of(c_mod, os_name, _len)[:-1]]
                    expected_pkg = [seg.lower() for seg in name.split(".")[:-1]]
                    in_rt = False
                    for r in rt_roots:
                        if _p_within(c_mod, r, os_sep):
                            in_rt = True
                            break
                    if not (
                        in_rt
                        and "fonttools" in mod_dirs
                        and _len(mod_dirs) >= _len(expected_pkg)
                        and mod_dirs[-_len(expected_pkg):] == expected_pkg
                    ):
                        raise _PermissionError(ffi_msg)
                elif stdlib and top in stdlib and "." not in name:
                    in_dyn = False
                    for r in stdlib_dynload_roots:
                        if _p_within(c_mod, r, os_sep):
                            in_dyn = True
                            break
                    if not in_dyn:
                        raise _PermissionError(ffi_msg)
                else:
                    raise _p_disabled_import_error(name, top, blocked_hints, _ImportError)
                return
            if stdlib and (top not in stdlib and top not in script_modules):
                raise _p_disabled_import_error(name, top, blocked_hints, _ImportError)

    return _isolate_fn(_hook)


def _make_unaudited_guard(
    input_root,
    output_root,
    scratch_root,
    deny_roots,
    exclude_roots,
    rt_roots,
    os_name,
    os_sep,
    use_c_path,
    c_full,
    c_final,
    c_getcwd,
    c_lstat,
    c_readlink,
    s_ifmt,
    s_iflnk,
    reparse_tags,
    fs_enc,
    fs_err,
    c_fspath,
    real_realpath,
    real_abspath,
    normcase_fb,
    reserved,
):
    """Build _check_path and _guard_unaudited_fn in their own isolated scope so
    mutating any wrapper's __closure__ CANNOT reach or alter _hook."""
    (
        _p_normcase,
        _p_basename,
        _p_c_islink,
        _p_c_realpath_nt,
        _p_c_realpath_posix,
        _p_canonical,
        _p_within,
        _p_blocked_raw,
        _p_network_spelled,
        _p_as_path,
        _p_strict_path,
        _p_parts_of,
        _p_has_reserved_or_ads,
        _p_is_sensitive_path,
        _p_is_stdlib_secrets,
        _p_disabled_import_error,
        _p_check_path,
        _p_coerce_once,
    ) = _make_path_helpers()

    _PermissionError = PermissionError
    _Exception = Exception
    _isinstance = isinstance
    _str = str
    _int = int
    _bool = bool
    _bytes = bytes
    _len = len
    _dict = dict
    _getattr = getattr
    _str_str = str.__str__
    _str_enc = str.encode
    _bytes_dec = bytes.decode
    _tls = None if use_c_path else threading.local()

    def _check_path(target, writing):
        t = (
            _p_as_path(
                target, _isinstance, _int, _bool, _bytes, _str, _str_str, _bytes_dec,
                fs_enc, fs_err, c_fspath, _Exception, _PermissionError,
            )
            if target is not None
            else None
        )
        return _p_check_path(
            t,
            writing,
            _tls,
            input_root,
            output_root,
            scratch_root,
            deny_roots,
            exclude_roots,
            rt_roots,
            os_name,
            os_sep,
            use_c_path,
            c_full,
            c_final,
            c_getcwd,
            c_lstat,
            c_readlink,
            s_ifmt,
            s_iflnk,
            reparse_tags,
            real_realpath,
            real_abspath,
            normcase_fb,
            reserved,
            _PermissionError,
            _Exception,
            _len,
            _getattr,
            _p_blocked_raw,
            _p_network_spelled,
            _p_parts_of,
            _p_has_reserved_or_ads,
            _p_canonical,
            _p_c_realpath_nt,
            _p_c_realpath_posix,
            _p_normcase,
            _p_basename,
            _p_within,
            _p_is_sensitive_path,
            _p_is_stdlib_secrets,
        )

    def _guard_unaudited_fn(real, op_name=None):
        if op_name is not None:
            return _make_audit_proxy_fn(
                op_name,
                _getattr(real, "__name__", "guarded"),
                _getattr(real, "__doc__", None),
            )
        if use_c_path:
            # C-path wrappers never recurse back into ntpath/posixpath/os, so
            # omit _tls completely from their closure (no mutable _tls.checking
            # cell exposed via fn.__closure__).
            def _wrapped_c(path=None, *a, **kw):
                kw_key = None
                if path is not None:
                    raw_arg = path
                elif "path" in kw:
                    kw_key = "path"
                    raw_arg = kw["path"]
                elif "filename" in kw:
                    kw_key = "filename"
                    raw_arg = kw["filename"]
                elif "s" in kw:
                    kw_key = "s"
                    raw_arg = kw["s"]
                else:
                    raw_arg = None
                text = _p_as_path(
                    raw_arg, _isinstance, _int, _bool, _bytes, _str, _str_str, _bytes_dec,
                    fs_enc, fs_err, c_fspath, _Exception, _PermissionError,
                )
                if kw.get("dir_fd") is not None:
                    raise _PermissionError("dir_fd path lookups are disabled inside run_data_script")
                if text is not None:
                    _p_check_path(
                        text,
                        False,
                        None,
                        input_root,
                        output_root,
                        scratch_root,
                        deny_roots,
                        exclude_roots,
                        rt_roots,
                        os_name,
                        os_sep,
                        True,
                        c_full,
                        c_final,
                        c_getcwd,
                        c_lstat,
                        c_readlink,
                        s_ifmt,
                        s_iflnk,
                        reparse_tags,
                        None,
                        None,
                        None,
                        reserved,
                        _PermissionError,
                        _Exception,
                        _len,
                        _getattr,
                        _p_blocked_raw,
                        _p_network_spelled,
                        _p_parts_of,
                        _p_has_reserved_or_ads,
                        _p_canonical,
                        _p_c_realpath_nt,
                        _p_c_realpath_posix,
                        _p_normcase,
                        _p_basename,
                        _p_within,
                        _p_is_sensitive_path,
                        _p_is_stdlib_secrets,
                    )
                    fwd = _str_enc(text, fs_enc, fs_err) if _isinstance(raw_arg, _bytes) else text
                    if kw_key is not None:
                        call_kw = _dict(kw)
                        call_kw[kw_key] = fwd
                        return real(*a, **call_kw)
                    return real(fwd, *a, **kw)
                if kw_key is not None:
                    return real(*a, **kw)
                return real(path, *a, **kw)

            _isolated_c = _isolate_fn(_wrapped_c)
            _isolated_c.__name__ = _getattr(real, "__name__", "guarded")
            _isolated_c.__doc__ = _getattr(real, "__doc__", None)
            return _isolated_c

        def _wrapped(path=None, *a, **kw):
            kw_key = None
            if path is not None:
                raw_arg = path
            elif "path" in kw:
                kw_key = "path"
                raw_arg = kw["path"]
            elif "filename" in kw:
                kw_key = "filename"
                raw_arg = kw["filename"]
            elif "s" in kw:
                kw_key = "s"
                raw_arg = kw["s"]
            else:
                raw_arg = None
            text = _p_as_path(
                raw_arg, _isinstance, _int, _bool, _bytes, _str, _str_str, _bytes_dec,
                fs_enc, fs_err, c_fspath, _Exception, _PermissionError,
            )
            checking = _getattr(_tls, "checking", False)
            if text is not None and (
                (not checking and _p_blocked_raw(text))
                or _p_network_spelled(text, _len)
            ):
                raise _PermissionError(
                    f"Network or device path is blocked inside run_data_script: {text}"
                )
            if not checking:
                if kw.get("dir_fd") is not None:
                    raise _PermissionError("dir_fd path lookups are disabled inside run_data_script")
                if text is not None:
                    _tls.checking = True
                    try:
                        _p_check_path(
                            text,
                            False,
                            _tls,
                            input_root,
                            output_root,
                            scratch_root,
                            deny_roots,
                            exclude_roots,
                            rt_roots,
                            os_name,
                            os_sep,
                            False,
                            c_full,
                            c_final,
                            c_getcwd,
                            c_lstat,
                            c_readlink,
                            s_ifmt,
                            s_iflnk,
                            reparse_tags,
                            real_realpath,
                            real_abspath,
                            normcase_fb,
                            reserved,
                            _PermissionError,
                            _Exception,
                            _len,
                            _getattr,
                            _p_blocked_raw,
                            _p_network_spelled,
                            _p_parts_of,
                            _p_has_reserved_or_ads,
                            _p_canonical,
                            _p_c_realpath_nt,
                            _p_c_realpath_posix,
                            _p_normcase,
                            _p_basename,
                            _p_within,
                            _p_is_sensitive_path,
                            _p_is_stdlib_secrets,
                        )
                    finally:
                        _tls.checking = False
            _tls.checking = True
            try:
                # Always forward the validated coerced exact str/bytes (never
                # the raw EvilPath/EvilStr/EvilBytes) so __fspath__/__str__
                # cannot TOCTOU on a second call inside real().
                if text is not None:
                    fwd = _str_enc(text, fs_enc, fs_err) if _isinstance(raw_arg, _bytes) else text
                    if kw_key is not None:
                        call_kw = _dict(kw)
                        call_kw[kw_key] = fwd
                        return real(*a, **call_kw)
                    return real(fwd, *a, **kw)
                if kw_key is not None:
                    return real(*a, **kw)
                return real(path, *a, **kw)
            finally:
                _tls.checking = checking

        _isolated = _isolate_fn(_wrapped)
        _isolated.__name__ = _getattr(real, "__name__", "guarded")
        _isolated.__doc__ = _getattr(real, "__doc__", None)
        return _isolated

    return _isolate_fn(_check_path), _guard_unaudited_fn


def _build_guards(
    input_dir, output_dir, scratch_dir, deny_raw, exclude_raw, *, clean_sys_path=True, raw_ops=None
):
    # Use direct C builtins (nt/posix) in all real runs; only fall back to
    # os.path.* / _REAL_* when an offline simulation test explicitly swapped
    # module globals (e.g. simulating POSIX on Windows).
    use_c_path = (
        os is _ORIG_OS
        and _REAL_ABSPATH is _ORIG_REAL_ABSPATH
        and _REAL_REALPATH is _ORIG_REAL_REALPATH
    )
    os_name = str(os.name)
    os_sep = str(os.sep)
    normcase_fb = os.path.normcase
    islink_fb = os.path.islink
    c_fspath = _C_FSPATH if use_c_path else os.fspath
    real_realpath = _REAL_REALPATH
    real_abspath = _REAL_ABSPATH

    (
        _p_normcase,
        _p_basename,
        _p_c_islink,
        _p_c_realpath_nt,
        _p_c_realpath_posix,
        _p_canonical,
        _p_within,
        *_rest,
    ) = _make_path_helpers()

    def _canon_init(p):
        return _p_canonical(
            str(p),
            os_name,
            use_c_path,
            _C_GETFULLPATHNAME,
            _C_GETFINALPATHNAME,
            _C_GETCWD,
            _C_LSTAT,
            _C_READLINK,
            _S_IFMT,
            _S_IFLNK,
            _REPARSE_LINK_TAGS,
            real_realpath,
            real_abspath,
            normcase_fb,
            getattr,
            len,
            Exception,
            _p_c_realpath_nt,
            _p_c_realpath_posix,
            _p_normcase,
        )

    def _abs_init(p):
        s = str(p)
        if use_c_path:
            if os_name == "nt":
                return _p_normcase(_C_GETFULLPATHNAME(s), os_name)
            return _p_normcase(s if s.startswith("/") else (_C_GETCWD() + "/" + s), os_name)
        return normcase_fb(real_abspath(s))

    input_root = _canon_init(input_dir)
    output_root = _canon_init(output_dir)
    scratch_root = _canon_init(scratch_dir) if scratch_dir else ""
    input_abs = _abs_init(input_dir)
    output_abs = _abs_init(output_dir)
    scratch_abs = _abs_init(scratch_dir) if scratch_dir else ""
    deny_roots = tuple(_canon_init(r) for r in deny_raw if r)
    exclude_roots = tuple(_canon_init(r) for r in exclude_raw if r)

    # Remove CWD, workspace, scratch, and editable app source dirs from sys.path
    # so workspace files or Iron Jarvis internals cannot be imported.
    if clean_sys_path:
        clean_path = []
        for entry in sys.path:
            if not entry or entry == ".":
                continue
            try:
                c = _canon_init(entry)
            except Exception:
                continue
            if (
                _p_within(c, input_root, os_sep)
                or _p_within(c, output_root, os_sep)
                or (scratch_root and _p_within(c, scratch_root, os_sep))
                or any(_p_within(c, ex, os_sep) for ex in exclude_roots)
            ):
                continue
            clean_path.append(entry)
        sys.path[:] = clean_path

    rt_roots = _runtime_roots(input_root, output_root, exclude_roots)
    if scratch_root:
        rt_roots = tuple(r for r in rt_roots if not _p_within(r, scratch_root, os_sep))
    stdlib_dynload_roots = _stdlib_dynload_roots(
        input_root, output_root, scratch_root, deny_roots, exclude_roots
    )
    blocked_native_roots = tuple(
        b
        for b in (
            input_root,
            output_root,
            input_abs,
            output_abs,
            *deny_roots,
            *exclude_roots,
            scratch_root,
            scratch_abs,
        )
        if b
    )

    eff_o_temp = int(getattr(os, "O_TEMPORARY", 0))
    eff_o_short = int(getattr(os, "O_SHORT_LIVED", 0))
    eff_o_tmpfile = int(getattr(os, "O_TMPFILE", 0))
    eff_write_flags = (
        int(getattr(os, "O_WRONLY", 0))
        | int(getattr(os, "O_RDWR", 0))
        | int(getattr(os, "O_APPEND", 0))
        | int(getattr(os, "O_CREAT", 0))
        | int(getattr(os, "O_TRUNC", 0))
        | int(getattr(os, "O_EXCL", 0))
        | eff_o_temp
        | eff_o_short
        | eff_o_tmpfile
    )

    _hook = _make_audit_hook(
        input_root,
        output_root,
        scratch_root,
        deny_roots,
        exclude_roots,
        rt_roots,
        stdlib_dynload_roots,
        blocked_native_roots,
        os_name,
        os_sep,
        use_c_path,
        _C_GETFULLPATHNAME,
        _C_GETFINALPATHNAME,
        _C_GETCWD,
        _C_LSTAT,
        _C_READLINK,
        _S_IFMT,
        _S_IFLNK,
        _S_IFDIR,
        _REPARSE_LINK_TAGS,
        _FS_ENC,
        _FS_ERR,
        c_fspath,
        None if use_c_path else real_realpath,
        None if use_c_path else real_abspath,
        None if use_c_path else normcase_fb,
        None if use_c_path else islink_fb,
        tuple(_EXT_SUFFIXES),
        frozenset(_STDLIB),
        frozenset(_SCRIPT_MODULES),
        frozenset(_ALLOW_NATIVE_MODULES),
        frozenset(_NO_IMPORT_FFI),
        frozenset(_NO_IMPORT_SUBPROC),
        frozenset(_NO_IMPORT_GUI),
        frozenset(_NO_IMPORT_OS_LOW),
        frozenset(_RESERVED),
        eff_write_flags,
        int(_O_DIRECTORY),
        eff_o_temp,
        frozenset(_DEFAULT_DIR_FDS),
        types.MappingProxyType(dict(_DIR_FD_ARGS)),
        types.MappingProxyType(dict(_WRITE_EVENTS)),
        types.MappingProxyType(dict(_COPY_EVENTS)),
        types.MappingProxyType(dict(_READ_EVENTS)),
        frozenset(_LINK_EVENTS),
        frozenset(_SPAWN_EVENTS),
        frozenset(_FFI_EVENTS),
        frozenset(_NETWORK_EVENTS),
        frozenset(_INTROSPECT_EVENTS),
        types.MappingProxyType(dict(_BLOCKED_IMPORT_HINTS)),
        str(_NET_MSG),
        str(_SUBPROC_MSG),
        str(_FFI_MSG),
        str(_INTROSPECT_MSG),
        str(_GUARD_MUTATE_MSG),
        raw_ops=types.MappingProxyType(dict(raw_ops)) if raw_ops is not None else None,
    )

    _check_path, _guard_unaudited_fn = _make_unaudited_guard(
        input_root,
        output_root,
        scratch_root,
        deny_roots,
        exclude_roots,
        rt_roots,
        os_name,
        os_sep,
        use_c_path,
        _C_GETFULLPATHNAME,
        _C_GETFINALPATHNAME,
        _C_GETCWD,
        _C_LSTAT,
        _C_READLINK,
        _S_IFMT,
        _S_IFLNK,
        _REPARSE_LINK_TAGS,
        _FS_ENC,
        _FS_ERR,
        c_fspath,
        real_realpath,
        real_abspath,
        normcase_fb,
        frozenset(_RESERVED),
    )

    return _check_path, _hook, _guard_unaudited_fn, rt_roots, stdlib_dynload_roots


def _wrap_fileio_and_os_open(*, wrap_os_open=True):
    """Wrap io.FileIO/_io.FileIO, os.open/fchdir (and posix/nt equivalents), and
    shutil path helpers so:
    1) PathLike objects (like pathlib.Path) are coerced ONCE to exact str/bytes
       before entering C FileIO/os.open/shutil (preventing RevEvilPath TOCTOU
       while keeping normal Path usage seamless alongside _hook's exact-type rule);
    2) os.open refuses non-None dir_fd unconditionally;
    3) os.fchdir / posix.fchdir are disabled unconditionally."""
    _PermissionError = PermissionError
    _TypeError = TypeError
    _isinstance = isinstance
    _issubclass = issubclass
    _type = type
    _str = str
    _bytes = bytes
    _int = int
    _bool = bool
    _list = list
    _len = len
    _tuple = tuple
    _dict = dict
    _str_str = str.__str__
    _bytes_slice = bytes.__getitem__
    _slice_all = slice(None)
    _c_fspath = _C_FSPATH

    def _coerce_once(arg, allow_int=False):
        if arg is None:
            return None
        t = _type(arg)
        if t is _str or t is _bytes:
            return arg
        if t is _int:
            if allow_int:
                return arg
            raise _PermissionError("Non-primitive path argument is blocked inside run_data_script")
        if t is _bool:
            raise _PermissionError("Non-primitive path argument is blocked inside run_data_script")
        if _isinstance(arg, _str):
            return _str_str(arg)
        if _isinstance(arg, _bytes):
            return _bytes_slice(arg, _slice_all)
        raw = _c_fspath(arg)
        rt = _type(raw)
        if rt is _str or rt is _bytes:
            return raw
        if _isinstance(raw, _str):
            return _str_str(raw)
        if _isinstance(raw, _bytes):
            return _bytes_slice(raw, _slice_all)
        raise _TypeError("os.fspath() must return str or bytes")

    _coerce_once = _isolate_fn(_coerce_once)

    # 1. Wrap io.FileIO and _io.FileIO so PathLike is coerced ONCE before C FileIO
    #    calls PyUnicode_FSConverter + sys.audit("open", ...).
    import _io as _c_io_mod
    _orig_fileio = io.FileIO

    def _meta_instancecheck(cls, inst):
        return _isinstance(inst, _orig_fileio)

    def _meta_subclasscheck(cls, sub):
        return sub is cls or _issubclass(sub, _orig_fileio)

    _FileIOMeta = type(
        "_FileIOMeta",
        (type,),
        {
            "__instancecheck__": _isolate_fn(_meta_instancecheck),
            "__subclasscheck__": _isolate_fn(_meta_subclasscheck),
        },
    )

    def _safe_fileio_init(self, file, mode="r", closefd=True, opener=None):
        coerced = _coerce_once(file, True)
        return _orig_fileio.__init__(self, coerced, mode, closefd, opener)

    _SafeFileIO = _FileIOMeta(
        "FileIO",
        (_orig_fileio,),
        {"__init__": _isolate_fn(_safe_fileio_init)},
    )
    io.FileIO = _SafeFileIO
    try:
        _c_io_mod.FileIO = _SafeFileIO
    except Exception:
        pass

    # 2. Wrap os.open / posix.open / nt.open to refuse non-None dir_fd & coerce once;
    #    disable os.fchdir / os.mkfifo / os.mknod (and posix equivalents) unconditionally.
    def _make_deny_os(op_name):
        _msg = f"os.{op_name} is disabled inside run_data_script"

        def _deny(*_a, **_kw):
            raise _PermissionError(_msg)

        _iso = _isolate_fn(_deny)
        _iso.__name__ = op_name
        return _iso

    def _make_guarded_open(_real_open):
        def _guarded_open(path, flags, mode=0o777, **kw):
            if kw:
                if "dir_fd" in kw and kw["dir_fd"] is not None:
                    raise _PermissionError("dir_fd path operations are disabled inside run_data_script")
                for k in kw:
                    if k != "dir_fd":
                        raise _TypeError(f"open() got an unexpected keyword argument {k!r}")
            coerced = _coerce_once(path, False)
            return _real_open(coerced, flags, mode)
        _iso = _isolate_fn(_guarded_open)
        _iso.__name__ = "open"
        return _iso

    target_os_mods = [os]
    try:
        c_mod = importlib.import_module("nt" if os.name == "nt" else "posix")
        target_os_mods.append(c_mod)
    except Exception:
        pass
    for mod in target_os_mods:
        if wrap_os_open:
            real_open = getattr(mod, "open", None)
            if callable(real_open):
                try:
                    setattr(mod, "open", _make_guarded_open(real_open))
                except Exception:
                    pass
        for blocked_op in ("fchdir", "mkfifo", "mknod"):
            if hasattr(mod, blocked_op):
                try:
                    setattr(mod, blocked_op, _make_deny_os(blocked_op))
                except Exception:
                    pass

    # 3. Wrap pure-Python shutil path helpers so PathLike arguments (like INPUT_DIR / "x")
    #    are coerced ONCE to exact str/bytes before shutil calls sys.audit("shutil.*", ...).
    def _make_shutil_wrapper(_real_fn, _pos_idxs, _kw_names):
        def _wrapped(*args, **kwargs):
            new_args = _list(args)
            for idx in _pos_idxs:
                if idx < _len(new_args) and new_args[idx] is not None:
                    new_args[idx] = _coerce_once(new_args[idx], False)
            if kwargs:
                new_kw = _dict(kwargs)
                for k in _kw_names:
                    if k in new_kw and new_kw[k] is not None:
                        new_kw[k] = _coerce_once(new_kw[k], False)
                return _real_fn(*_tuple(new_args), **new_kw)
            return _real_fn(*_tuple(new_args))
        _iso = _isolate_fn(_wrapped)
        _iso.__name__ = getattr(_real_fn, "__name__", "shutil_wrapped")
        return _iso

    # Disable POSIX fd-based shutil.rmtree (which uses O_DIRECTORY, dir_fd, and
    # os.scandir(fd) — all intentionally blocked by _hook) so shutil.rmtree uses
    # path-based ops validated by _hook on both Linux/macOS and Windows.
    if hasattr(shutil, "_use_fd_functions"):
        try:
            shutil._use_fd_functions = False
        except Exception:
            pass

    for fn_name, pos_idxs, kw_names in (
        ("copyfile", (0, 1), ("src", "dst")),
        ("copymode", (0, 1), ("src", "dst")),
        ("copystat", (0, 1), ("src", "dst")),
        ("move", (0, 1), ("src", "dst")),
        ("rmtree", (0,), ("path",)),
        ("unpack_archive", (0, 1), ("filename", "extract_dir")),
    ):
        real_sh = getattr(shutil, fn_name, None)
        if callable(real_sh):
            if fn_name == "rmtree" and hasattr(real_sh, "avoids_symlink_attacks"):
                try:
                    real_sh.avoids_symlink_attacks = False
                except Exception:
                    pass
            try:
                wrapped_sh = _make_shutil_wrapper(real_sh, pos_idxs, kw_names)
                if fn_name == "rmtree":
                    wrapped_sh.avoids_symlink_attacks = False
                setattr(shutil, fn_name, wrapped_sh)
            except Exception:
                pass


def _scrub_preloaded_modules():
    """Remove pre-imported blocked or non-allowlisted modules from sys.modules
    (essential when invoked inside the frozen ``data-sandbox-worker`` process
    where ``ironjarvis_entry`` or ``daemon.cli`` ran before the bootstrap, and
    after ``_patch_network_and_subproc()`` so preloaded ``_overlapped``,
    ``_winapi``, ``msvcrt``, ``winreg``, and ``_socket`` cannot be reached)."""
    blocked_tops = _NO_IMPORT_FFI | _NO_IMPORT_SUBPROC | _NO_IMPORT_GUI | _NO_IMPORT_OS_LOW
    blocked_mod_ids = {
        id(mod)
        for mname, mod in list(sys.modules.items())
        if mod is not None and mname.partition(".")[0] in blocked_tops
    }
    for mod_name in list(sys.modules):
        top = mod_name.partition(".")[0]
        if top in blocked_tops:
            sys.modules.pop(mod_name, None)
            continue
        if mod_name.startswith("_frozen_importlib") or top in ("__main__", "builtins"):
            continue
        if _STDLIB and top not in _STDLIB and top not in _SCRIPT_MODULES:
            sys.modules.pop(mod_name, None)

    # Scrub cached references to blocked OS/socket/ssl/dbm C modules from
    # preloaded stdlib modules (subprocess._winapi, http.client.ssl,
    # asyncio.sslproto.ssl, asyncio.windows_events._overlapped, shutil._winapi,
    # mimetypes._mimetypes_read_windows_registry, socket._socket, etc.).
    _scrub_explicit = {
        "subprocess", "shutil", "mimetypes", "socket",
        "http.client", "urllib.request", "smtplib", "imaplib", "poplib",
        "ftplib", "nntplib", "xmlrpc.client",
        "asyncio", "asyncio.sslproto", "asyncio.base_events",
        "asyncio.windows_events", "asyncio.windows_utils",
        "asyncio.proactor_events", "asyncio.selector_events",
        "asyncio.base_subprocess", "asyncio.unix_events",
    }
    for mname, mod in list(sys.modules.items()):
        if mod is None or mname.startswith("_frozen_importlib") or mname in ("__main__", "builtins"):
            continue
        mdict = getattr(mod, "__dict__", None)
        if not isinstance(mdict, dict):
            continue
        explicit = mname in _scrub_explicit
        for attr, val in list(mdict.items()):
            is_blocked_mod = id(val) in blocked_mod_ids
            is_blocked_fn = (
                explicit
                and mname != "socket"
                and callable(val)
                and getattr(val, "__module__", None) in blocked_tops
            )
            if not (is_blocked_mod or is_blocked_fn):
                continue
            if mname == "shutil" and attr == "_winapi":
                mdict[attr] = None
            elif mname == "mimetypes" and attr in ("_winreg", "_mimetypes_read_windows_registry"):
                mdict[attr] = None
            elif mname in ("http.client", "asyncio.sslproto", "urllib.request") and attr in ("ssl", "_ssl"):
                mdict[attr] = None
            else:
                mdict.pop(attr, None)

    # Stub ssl/_ssl and _posixsubprocess to None so neither CPython's import
    # machinery nor stdlib helpers can load OpenSSL or unaudited fork_exec.
    sys.modules["ssl"] = None
    sys.modules["_ssl"] = None
    sys.modules["_posixsubprocess"] = None
    _sub_mod = sys.modules.get("subprocess")
    if _sub_mod is not None and isinstance(getattr(_sub_mod, "__dict__", None), dict):
        _sub_mod.__dict__.pop("_fork_exec", None)
        _sub_mod.__dict__.pop("_posixsubprocess", None)

    for imp_mod_name in ("_frozen_importlib_external", "importlib._bootstrap_external"):
        imp_mod = sys.modules.get(imp_mod_name)
        if imp_mod is not None and hasattr(imp_mod, "winreg"):
            try:
                imp_mod.winreg = None
            except Exception:
                pass
    sys.meta_path[:] = [
        f for f in sys.meta_path if getattr(f, "__name__", "") != "WindowsRegistryFinder"
    ]


def _install_import_guard():
    """Defense-in-depth builtins.__import__ allowlist check on top of the audit hook.

    Captures all policy sets and hints as immutable closure locals, coerces
    str/int subclasses via C slot wrappers, and isolates ``__globals__`` to an
    empty dict so ``__import__.__globals__`` never exposes or affects bootstrap
    helpers or audit-hook policy."""
    orig_import = builtins.__import__
    _no_import_ffi = frozenset(_NO_IMPORT_FFI)
    _no_import_subproc = frozenset(_NO_IMPORT_SUBPROC)
    _no_import_gui = frozenset(_NO_IMPORT_GUI)
    _no_import_os_low = frozenset(_NO_IMPORT_OS_LOW)
    _stdlib = frozenset(_STDLIB)
    _script_modules = frozenset(_SCRIPT_MODULES)
    _blocked_hints = types.MappingProxyType(dict(_BLOCKED_IMPORT_HINTS))
    _ffi_msg = str(_FFI_MSG)
    _subproc_msg = str(_SUBPROC_MSG)
    _PermissionError = PermissionError
    _ImportError = ImportError
    _isinstance = isinstance
    _str = str
    _int = int
    _str_str = str.__str__
    _int_index = int.__index__

    def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        name_s = _str_str(name) if _isinstance(name, _str) else _str(name or "")
        int_level = _int_index(level) if _isinstance(level, _int) else level
        if int_level == 0:
            top = name_s.partition(".")[0]
            if top in _no_import_ffi:
                raise _PermissionError(_ffi_msg)
            if top in _no_import_subproc:
                raise _PermissionError(_subproc_msg)
            if top in _no_import_gui:
                raise _PermissionError("GUI toolkit imports are disabled inside run_data_script")
            if top in _no_import_os_low:
                raise _ImportError(f"Importing {name_s[:80]} is disabled inside run_data_script")
            if (
                _stdlib
                and top
                and top != "__main__"
                and top not in _stdlib
                and top not in _script_modules
            ):
                base = f"Importing {name_s[:80]} is disabled inside run_data_script"
                hint = _blocked_hints.get(top.lower())
                raise _ImportError(f"{base}: {hint}" if hint else base)
        return orig_import(name_s, globals, locals, fromlist, int_level)

    builtins.__import__ = _isolate_fn(_guarded_import)


def _main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    payload = globals().pop("_PRELOADED_PAYLOAD", None)
    if payload is None:
        payload = json.loads(sys.stdin.read())
    sys.stdin = io.StringIO("")
    code = str(payload["code"])
    input_dir = str(payload["input_dir"])
    output_dir = str(payload["output_dir"])
    scratch_dir = str(payload.get("scratch_dir") or "")
    deny_raw = list(payload.get("deny_roots") or [])
    exclude_raw = list(payload.get("exclude_roots") or [])

    # Stub ssl/_ssl before lazily importing asyncio/http.client/urllib.request
    # so OpenSSL/_ssl is never loaded in fresh sandbox child processes.
    if "ssl" not in sys.modules:
        sys.modules["ssl"] = None
    if "_ssl" not in sys.modules:
        sys.modules["_ssl"] = None

    # Capture every raw os.open / nt.open / posix.open and unaudited C/stdlib
    # callable into a private dispatch table stored EXCLUSIVELY inside _hook
    # (CPython's unreachable sys.addaudithook list). Each user-facing wrapper
    # closes over ONLY an op-name string and the public sys module — ZERO raw
    # C builtins or path helpers appear in any __closure__.
    unaudited_map = _UNAUDITED_NT if os.name == "nt" else _UNAUDITED_POSIX
    raw_ops = {}
    raw_meta = []
    target_open_mods = [("os", os)]
    _c_os = None
    try:
        _c_os = importlib.import_module("nt" if os.name == "nt" else "posix")
        target_open_mods.append((_c_os.__name__, _c_os))
    except Exception:
        pass
    _mname = _mod = _ropen = _key = _attr = _oname = _odoc = None
    for _mname, _mod in target_open_mods:
        _ropen = getattr(_mod, "open", None)
        if callable(_ropen):
            _key = f"{_mname}.open"
            raw_ops[_key] = _ropen
            raw_meta.append((_mod, "open", _key, "open", getattr(_ropen, "__doc__", None)))
    mod_name = fn_names = mod = fn_name = fn = None
    for mod_name, fn_names in unaudited_map.items():
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for fn_name in fn_names:
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                _key = f"{mod_name}.{fn_name}"
                raw_ops[_key] = fn
                raw_meta.append(
                    (mod, fn_name, _key, getattr(fn, "__name__", fn_name), getattr(fn, "__doc__", None))
                )

    _check_path, _hook, _guard_unaudited_fn, _rt_roots, _stdlib_dynload_roots = _build_guards(
        input_dir, output_dir, scratch_dir, deny_raw, exclude_raw,
        clean_sys_path=True, raw_ops=raw_ops,
    )
    os.chdir(input_dir)
    _tempfile = None
    if scratch_dir:
        os.environ["TEMP"] = scratch_dir
        os.environ["TMP"] = scratch_dir
        os.environ["TMPDIR"] = scratch_dir
        try:
            import tempfile as _tempfile
            _tempfile.tempdir = scratch_dir
        except Exception:
            pass
    # Initialize stdlib MIME types from in-memory defaults only (no host /etc/mime.types
    # probes or Windows registry lookups when openpyxl.packaging.manifest loads).
    try:
        mimetypes.init(files=[])
    except Exception:
        pass
    _patch_network_and_subproc()
    _wrap_fileio_and_os_open(wrap_os_open=False)
    _scrub_preloaded_modules()
    _install_import_guard()
    sys.addaudithook(_hook)

    for _mod, _attr, _key, _oname, _odoc in raw_meta:
        try:
            setattr(_mod, _attr, _make_audit_proxy_fn(_key, _oname, _odoc))
        except Exception:
            pass

    user_main = types.ModuleType("__main__")
    user_main.__dict__.update({
        "__name__": "__main__",
        "__builtins__": builtins,
        "INPUT_DIR": pathlib.Path(input_dir),
        "OUTPUT_DIR": pathlib.Path(output_dir),
    })
    sys.modules["__main__"] = user_main
    compiled = compile(code, "<data_script>", "exec")
    user_ns = user_main.__dict__
    _exec = builtins.exec
    # Clear bootstrap namespace and drop EVERY guard/payload/loop local before
    # exec so no live reference to _hook, helpers, raw unguarded fn, or payload
    # survives in globals or parent frame f_locals.
    globals().clear()
    del (
        payload, code, input_dir, output_dir, scratch_dir, deny_raw, exclude_raw,
        _check_path, _hook, _guard_unaudited_fn, _rt_roots, _stdlib_dynload_roots,
        unaudited_map, raw_ops, raw_meta, target_open_mods, _c_os,
        _mname, _mod, _ropen, _key, _attr, _oname, _odoc,
        user_main, _tempfile, mod_name, fn_names, mod, fn_name, fn,
    )
    _exec(compiled, user_ns, user_ns)


_main()
'''


def worker_main(argv: list[str] | None = None) -> int:
    """Entry point for the frozen ``data-sandbox-worker`` child subcommand.

    Replaces ``__main__`` with a fresh empty module, clears ``data_sandbox``
    module globals so exception traceback frame-walks cannot inspect host
    references (``_PROTECTED_ROOTS``, ``procs``, ``build_env``, ``fs_read_ok``),
    and executes :data:`_BOOTSTRAP_SOURCE` inside a private namespace with all
    Windows & Linux confinement guards active. Returns an integer exit code.
    """
    del argv
    import traceback
    import types

    _source = _BOOTSTRAP_SOURCE
    _compile = compile
    _exec = exec
    _sys = sys
    _print_exc = traceback.print_exc
    _ModuleType = types.ModuleType
    _SystemExit = SystemExit
    _BaseException = BaseException
    _Exception = Exception
    _isinstance = isinstance
    _int = int

    _sys.modules["__main__"] = _ModuleType("__main__")
    boot_ns: dict[str, Any] = {"__name__": "__sandbox_bootstrap__"}
    compiled = _compile(_source, "<data_sandbox_bootstrap>", "exec")
    # Isolate this child worker's module globals before running user code so
    # walking e.__traceback__.tb_frame.f_back exposes zero host sandbox refs.
    globals().clear()
    del traceback, types, _source, _compile, _ModuleType
    try:
        _exec(compiled, boot_ns, boot_ns)  # noqa: S102
        return 0
    except _SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if _isinstance(code, _int):
            return code
        try:
            _sys.stderr.write(f"{code}\n")
            _sys.stderr.flush()
        except _Exception:  # noqa: BLE001
            pass
        return 1
    except _BaseException:  # noqa: BLE001 — surface script/guard tracebacks on stderr
        _print_exc(file=_sys.stderr)
        try:
            _sys.stderr.flush()
        except _Exception:  # noqa: BLE001
            pass
        return 1


_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _sandbox_wall_preflight(
    ws: Path, ws_real: Path, engine: Any
) -> tuple[bool, list[str], str, Any, Any]:
    """C7-A3 (P0): Enforce Client Wall BEFORE spawning the data sandbox child.

    Returns ``(ok, extra_deny_roots, refusal_error, turn, cmap)``.
    Refuses when ``not turn.ok``, ``turn.outside``, ``turn.spans``, when
    ``ws`` belongs to a non-allowed client, or when ``ws`` holds any
    non-allowed client folder (confirmed, waiting, or provisional). Fails
    closed if the Client Wall map cannot be read. BLOCKING.
    """
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return True, [], "", None, None
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return False, [], "The Client Wall could not be verified, so the data script was not run.", turn, None
    if getattr(turn, "outside", False):
        return False, [], "Data scripts cannot run across client boundaries for another app.", turn, None
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return True, [], "", turn, None
            return False, [], "The Client Wall could not be verified, so the data script was not run.", turn, None
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        if engine is None and not strict:
            return True, [], "", turn, None
        return False, [], "The Client Wall could not be verified, so the data script was not run.", turn, None

    has_clients = bool(
        cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names
    )
    if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
        return True, [], "", turn, None

    if getattr(turn, "spans", False):
        return (
            False,
            [],
            "This folder spans multiple clients, so a data script cannot run here. Open one client's folder first.",
            turn,
            cmap,
        )

    for cand in (ws, ws_real):
        if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
            return (
                False,
                [],
                "That folder belongs to a client and cannot be accessed by a data script here.",
                turn,
                cmap,
            )

    # Check if ws_real contains any confirmed/waiting/provisional client folder
    # that this turn may NOT tell, and collect non-allowed client roots into
    # deny_roots as defense-in-depth.
    extra_deny: list[str] = []
    ws_norm = os.path.normcase(str(ws_real))
    ws_prefix = ws_norm.rstrip("\\/") + os.sep

    def _is_under_ws(p_str: str) -> bool:
        try:
            r = os.path.normcase(os.path.realpath(os.path.abspath(p_str)))
        except OSError:
            return False
        return r == ws_norm or r.startswith(ws_prefix)

    for root in getattr(cmap, "confirmed", ()) or ():
        folder = str(getattr(root, "folder", "") or "").strip()
        if not folder:
            continue
        if not wall.may_tell(turn, cmap, folder=folder, title=Path(folder).name):
            extra_deny.append(folder)
            if _is_under_ws(folder):
                return (
                    False,
                    [],
                    "This folder contains client folders that cannot be accessed by a data script here.",
                    turn,
                    cmap,
                )
    for wait in getattr(cmap, "waiting", ()) or ():
        for folder in getattr(wait, "homes", ()) or ():
            f = str(folder or "").strip()
            if not f:
                continue
            if not wall.may_tell(turn, cmap, folder=f, title=Path(f).name):
                extra_deny.append(f)
                if _is_under_ws(f):
                    return (
                        False,
                        [],
                        "This folder contains client folders that cannot be accessed by a data script here.",
                        turn,
                        cmap,
                    )

    # Also walk subdirectories (bounded BFS, follow_symlinks=False) so nested
    # provisional client subtrees (e.g. WorkPlain/2026/Clients/AcmeProv) cannot
    # be opened by run_data_script even if turn.spans was False.
    from collections import deque

    _SKIP_WALL_DIRS = frozenset({
        ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", ".next", "dist", "build",
    })
    _MAX_WALL_DEPTH = 6
    _MAX_WALL_DIRS = 2000
    _MAX_WALL_FILES = 10000
    _is_path_junction = getattr(os.path, "isjunction", None)

    def _entry_is_link(ent: Any) -> bool:
        if ent.is_symlink():
            return True
        ent_is_junc = getattr(ent, "is_junction", None)
        if callable(ent_is_junc):
            return bool(ent_is_junc())
        if callable(_is_path_junction):
            return bool(_is_path_junction(ent.path))
        return False

    def _file_name_wall_ok(file_path: Path) -> bool:
        if not wall.may_tell(
            turn, cmap, folder=str(file_path.parent), title=file_path.stem, files=[str(file_path)]
        ):
            return False
        return _sandbox_wall_slug_ok(wall, turn, cmap, file_path.stem, file_path.name)

    queue: deque[tuple[Path, int]] = deque([(ws_real, 0)])
    visited = 0
    visited_files = 0
    while queue:
        cur, depth = queue.popleft()
        if depth >= _MAX_WALL_DEPTH:
            extra_deny.append(str(cur))
            continue
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            extra_deny.append(str(cur))
            continue
        for entry_idx, entry in enumerate(entries):
            name = entry.name
            if not name:
                continue
            ep = Path(entry.path)
            try:
                is_link = _entry_is_link(entry)
                is_dir = False if is_link else entry.is_dir(follow_symlinks=False)
            except OSError:
                extra_deny.append(str(ep))
                continue
            if is_link:
                try:
                    resolved_ep = Path(os.path.realpath(os.path.abspath(str(ep))))
                except OSError:
                    return (
                        False,
                        [],
                        "This folder contains a linked client folder that cannot be accessed by a data script here.",
                        turn,
                        cmap,
                    )
                if (
                    not wall.may_tell(turn, cmap, folder=str(resolved_ep), title=resolved_ep.name)
                    or not wall.may_tell(turn, cmap, folder=str(resolved_ep / "probe"), title="probe")
                    or not _file_name_wall_ok(ep)
                    or not _file_name_wall_ok(resolved_ep)
                ):
                    return (
                        False,
                        [],
                        "This folder contains a linked client folder that cannot be accessed by a data script here.",
                        turn,
                        cmap,
                    )
                if name.startswith(".") or name in _SKIP_WALL_DIRS or not _is_under_ws(str(resolved_ep)):
                    extra_deny.append(str(ep))
                    if str(resolved_ep) != str(ep):
                        extra_deny.append(str(resolved_ep))
                continue
            if not is_dir:
                # C21-B8: check non-directory files in shared workspaces so
                # client-named files (e.g. Acme_Corp_balances.csv) are walled
                # off in deny_roots rather than silently readable.
                visited_files += 1
                if visited_files > _MAX_WALL_FILES:
                    extra_deny.append(str(ep))
                    for rem_entry in entries[entry_idx + 1:]:
                        extra_deny.append(str(Path(rem_entry.path)))
                    while queue:
                        rem_cur, _ = queue.popleft()
                        extra_deny.append(str(rem_cur))
                    break
                if not _file_name_wall_ok(ep):
                    extra_deny.append(str(ep))
                    try:
                        resolved_file = os.path.realpath(os.path.abspath(str(ep)))
                        if resolved_file != str(ep):
                            extra_deny.append(resolved_file)
                    except OSError:
                        pass
                continue
            if name.startswith(".") or name in _SKIP_WALL_DIRS:
                extra_deny.append(str(ep))
                continue
            visited += 1
            if not wall.may_tell(turn, cmap, folder=str(ep), title=ep.name):
                return (
                    False,
                    [],
                    "This folder contains a client folder that cannot be accessed by a data script here.",
                    turn,
                    cmap,
                )
            # Check one level below a Clients-type folder (e.g. 2026/Clients/probe).
            if not wall.may_tell(turn, cmap, folder=str(ep / "probe"), title="probe"):
                return (
                    False,
                    [],
                    "This folder contains client folders that cannot be accessed by a data script here.",
                    turn,
                    cmap,
                )
            if visited >= _MAX_WALL_DIRS:
                extra_deny.append(str(ep))
                for rem_entry in entries[entry_idx + 1:]:
                    rem_p = Path(rem_entry.path)
                    try:
                        if _entry_is_link(rem_entry) or rem_entry.is_dir(follow_symlinks=False):
                            extra_deny.append(str(rem_p))
                    except OSError:
                        extra_deny.append(str(rem_p))
                break
            queue.append((ep, depth + 1))
        if visited >= _MAX_WALL_DIRS:
            while queue:
                rem_cur, _ = queue.popleft()
                extra_deny.append(str(rem_cur))
            break

    return True, extra_deny, "", turn, cmap


def _sandbox_wall_slug_ok(
    wall: Any, turn: Any, cmap: Any, *tokens: str
) -> bool:
    """Case-insensitive, unslugified Client Wall check for file stems and
    relative paths inside shared workspaces and sandbox outputs (C21-B8)."""
    import re as _re

    for raw in tokens:
        text = str(raw or "").strip()
        if not text:
            continue
        candidates: list[str] = [text]
        for seg in _re.split(r"[/\\]+", text):
            seg = seg.strip()
            if not seg:
                continue
            candidates.append(seg)
            stem = Path(seg).stem
            if stem and stem != seg:
                candidates.append(stem)
        seen: set[str] = set()
        for cand in candidates:
            spaced = " ".join(_re.sub(r"[-_./\\]+", " ", cand).split())
            if not spaced or spaced in seen:
                continue
            seen.add(spaced)
            try:
                found = wall.names_in(cmap, spaced)
            except Exception:  # noqa: BLE001 — fail closed
                return False
            if found is None:
                return False
            if not found:
                continue
            if (
                not getattr(turn, "ok", True)
                or getattr(turn, "outside", False)
                or getattr(turn, "spans", False)
            ):
                return False
            owner = getattr(turn, "owner", None)
            if owner is not None:
                if not (found <= {owner}):
                    return False
                continue
            named = set(getattr(turn, "named", ()) or ())
            confirmed = {
                str(o)[len("client:") :]
                for o in found
                if str(o).startswith("client:")
            }
            if confirmed and not (confirmed <= named):
                return False
            if any(not str(o).startswith("client:") for o in found):
                return False
    return True


_WALL_OUTPUT_MAX_BYTES = 20 * 1024 * 1024
_WALL_DOC_SUFFIXES = frozenset({
    ".xlsx", ".xlsm", ".xls", ".docx", ".pptx", ".pdf", ".odt", ".rtf",
})


def _sandbox_wall_check_output_files(
    output_dir: Path,
    changed_rels: list[str],
    created_rels: set[str],
    ws_real: Path,
    turn: Any,
    cmap: Any,
) -> bool:
    """C21-B8: Scan every newly created or modified output file (filename +
    extracted text) against the active Client Wall. On any violation, delete
    newly created files and return False (fail closed on unreadable, oversized,
    or opaque binary files)."""
    if not changed_rels or turn is None or cmap is None:
        return True
    try:
        from ..workmap.clients import wall
        from . import readers

        for rel in changed_rels:
            out_path = output_dir / rel
            if not out_path.is_file():
                continue
            if not wall.may_tell(
                turn, cmap, folder="", title=out_path.stem, files=[str(out_path)]
            ) or not _sandbox_wall_slug_ok(wall, turn, cmap, rel, out_path.stem, out_path.name):
                _cleanup_leaking_outputs(output_dir, created_rels)
                return False
            try:
                size = out_path.stat().st_size
            except OSError:
                _cleanup_leaking_outputs(output_dir, created_rels)
                return False
            if size > _WALL_OUTPUT_MAX_BYTES:
                _cleanup_leaking_outputs(output_dir, created_rels)
                return False
            suffix = out_path.suffix.lower()
            extracted = ""
            if suffix in _WALL_DOC_SUFFIXES:
                try:
                    extracted = readers.extract_text(out_path)
                except Exception:  # noqa: BLE001 — fail closed on unreadable document
                    _cleanup_leaking_outputs(output_dir, created_rels)
                    return False
            else:
                try:
                    raw_bytes = out_path.read_bytes()
                except OSError:
                    _cleanup_leaking_outputs(output_dir, created_rels)
                    return False
                if raw_bytes[:2] in (b"\xff\xfe", b"\xfe\xff") and len(raw_bytes) % 2 == 0:
                    try:
                        extracted = raw_bytes.decode("utf-16")
                    except UnicodeDecodeError:
                        _cleanup_leaking_outputs(output_dir, created_rels)
                        return False
                elif b"\x00" in raw_bytes:
                    # Opaque binary output whose text cannot be inspected under
                    # an active Client Wall fails closed.
                    _cleanup_leaking_outputs(output_dir, created_rels)
                    return False
                else:
                    extracted = raw_bytes.decode("utf-8", errors="replace")
            if extracted and not _sandbox_wall_check_output(
                extracted, ws_real, turn, cmap
            ):
                _cleanup_leaking_outputs(output_dir, created_rels)
                return False
        return True
    except Exception:  # noqa: BLE001 — fail closed
        _cleanup_leaking_outputs(output_dir, created_rels)
        return False


def _cleanup_leaking_outputs(output_dir: Path, created_rels: set[str]) -> None:
    for rel in created_rels:
        p = output_dir / rel
        try:
            if p.is_file() or p.is_symlink():
                p.unlink()
        except OSError:
            pass


def _sandbox_wall_chunk_ok(
    wall: Any, turn: Any, cmap: Any, chunk: str
) -> bool:
    """Enforce both ``wall.may_tell`` and case-insensitive / unslugified
    ``wall.names_in`` checks on one stdout/stderr/output-file chunk (C21-B8)."""
    import re as _re

    if not wall.may_tell(turn, cmap, folder="", title="", snippet=chunk):
        return False
    normalized = " ".join(_re.sub(r"[-_./\\]+", " ", chunk).split())
    for text in (chunk, normalized):
        if not text:
            continue
        try:
            found = wall.names_in(cmap, text)
        except Exception:  # noqa: BLE001 — fail closed
            return False
        if found is None:
            return False
        if not found:
            continue
        if (
            not getattr(turn, "ok", True)
            or getattr(turn, "outside", False)
            or getattr(turn, "spans", False)
        ):
            return False
        owner = getattr(turn, "owner", None)
        if owner is not None:
            if not (found <= {owner}):
                return False
            continue
        named = set(getattr(turn, "named", ()) or ())
        confirmed = {
            str(o)[len("client:") :]
            for o in found
            if str(o).startswith("client:")
        }
        if confirmed and not (confirmed <= named):
            return False
        if any(not str(o).startswith("client:") for o in found):
            return False
    return True


def _sandbox_wall_check_output(
    text: str, ws_real: Path, turn: Any, cmap: Any
) -> bool:
    """C7-A3 + C21-B8 (P0): Verify stdout/stderr/output-file text against
    Client Wall in overlapping chunks (case-insensitive & unslugified)."""
    if not text or turn is None or cmap is None:
        return True
    try:
        from ..workmap.clients import wall

        full = str(text)
        # Pass folder="" so wall.may_tell runs named-attribution across stdout/stderr
        # rather than short-circuiting on turn.owner when ws_real belongs to turn.owner.
        if not _sandbox_wall_chunk_ok(wall, turn, cmap, full[:_WALL_CHUNK_CHARS]):
            return False
        if len(full) <= _WALL_CHUNK_CHARS:
            return True
        pos = _WALL_CHUNK_STEP
        while pos < len(full):
            if not _sandbox_wall_chunk_ok(
                wall, turn, cmap, full[pos : pos + _WALL_CHUNK_CHARS]
            ):
                return False
            pos += _WALL_CHUNK_STEP
        return True
    except Exception:  # noqa: BLE001 — fail closed
        return False


async def run_data_script(
    code: str,
    workspace: Path,
    *,
    output_subdir: str = DEFAULT_OUTPUT_SUBDIR,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    env_base: dict[str, str] | None = None,
    engine: Any = None,
) -> DataSandboxResult:
    """Execute *code* inside the zero-network confined data sandbox child process.

    Spawns a short-lived Python child via :func:`iron_jarvis.core.procs.run_async`,
    enforces read-only ``INPUT_DIR`` and writable ``OUTPUT_DIR`` confinement,
    recalculates any created/modified ``.xlsx``/``.xlsm`` files off-loop, and
    returns a :class:`DataSandboxResult`.
    """
    raw_code = str(code or "")
    if not raw_code.strip():
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error="code is required and must not be empty",
        )
    if len(raw_code) > MAX_CODE_CHARS:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=f"code is too large ({len(raw_code)} chars; limit {MAX_CODE_CHARS})",
        )

    ws = Path(workspace)
    ok_read, read_reason = await asyncio.to_thread(fs_read_ok, str(ws))
    if not ok_read:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=f"workspace is not readable: {read_reason}",
        )
    if not await asyncio.to_thread(ws.is_dir):
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=f"workspace folder does not exist: {ws}",
        )

    try:
        safe_subdir = sanitize_output_subdir(output_subdir)
    except (ValueError, PermissionError, OSError) as exc:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=f"invalid output_subdir: {exc}",
        )

    # C13-B4: enforce Client Wall preflight BEFORE creating output_subdir on disk
    # so a refused run never mutates directories inside a walled client folder.
    ws_real = Path(os.path.realpath(os.path.abspath(str(ws))))
    wall_ok, wall_deny_roots, wall_err, wall_turn, wall_cmap = await asyncio.to_thread(
        _sandbox_wall_preflight, ws, ws_real, engine
    )
    if not wall_ok:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=wall_err or "That folder belongs to a client and cannot be accessed here.",
        )

    argv = _sandbox_argv()
    if not argv:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error="no Python interpreter was found on this computer to run the data script",
        )

    try:
        output_dir = await asyncio.to_thread(_resolve_output_dir, ws, safe_subdir)
    except (ValueError, PermissionError, OSError) as exc:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir="",
            error=f"invalid output_subdir: {exc}",
        )

    timeout = clamp_timeout(timeout_s)
    before_snap = await asyncio.to_thread(_snapshot_dir, output_dir)
    env = await asyncio.to_thread(build_sandbox_env, env_base)
    deny_roots = sorted({*(str(r) for r in _PROTECTED_ROOTS), *wall_deny_roots})

    # Exclude the iron_jarvis package (and editable src/ parent if outside
    # site-packages / PyInstaller _MEIPASS) from the child's sys.path and runtime roots.
    pkg_root = Path(__file__).resolve().parents[1]
    src_parent = pkg_root.parent
    exclude_roots: list[str] = [str(pkg_root)]
    meipass = getattr(sys, "_MEIPASS", "")
    src_is_meipass = bool(
        meipass
        and os.path.normcase(os.path.realpath(str(src_parent)))
        == os.path.normcase(os.path.realpath(str(meipass)))
    )
    if (
        not getattr(sys, "frozen", False)
        and not src_is_meipass
        and src_parent.name.lower() not in ("site-packages", "dist-packages")
    ):
        exclude_roots.append(str(src_parent))

    scratch_ctx = tempfile.TemporaryDirectory(prefix="ij-data-sandbox-")
    try:
        scratch_dir = os.path.realpath(os.path.abspath(scratch_ctx.name))
        # Libraries like openpyxl use tempfile internally while building archives.
        # Point TEMP/TMP/TMPDIR at a private empty folder deleted right after exit.
        env["TEMP"] = scratch_dir
        env["TMP"] = scratch_dir
        env["TMPDIR"] = scratch_dir

        payload_obj: dict[str, Any] = {
            "code": raw_code,
            "input_dir": str(ws_real),
            "output_dir": str(output_dir),
            "scratch_dir": scratch_dir,
            "deny_roots": deny_roots,
            "exclude_roots": exclude_roots,
        }
        if not getattr(sys, "frozen", False):
            payload_obj["_bootstrap"] = _BOOTSTRAP_SOURCE
        payload = json.dumps(payload_obj).encode("utf-8")

        try:
            proc_res = await procs.run_async(
                argv,
                timeout=float(timeout),
                input=payload,
                cwd=str(ws_real),
                env=env,
                no_window=True,
                keep_windows=False,
            )
        except OSError as exc:
            return DataSandboxResult(
                ok=False,
                stdout="",
                stderr="",
                returncode=-1,
                timed_out=False,
                output_dir=str(output_dir),
                error=f"could not start Python sandbox process: {redact_mask(str(exc))}",
            )
    finally:
        await asyncio.to_thread(scratch_ctx.cleanup)

    raw_stdout = _as_text(proc_res.stdout).replace("\r\n", "\n").replace("\r", "\n")
    raw_stderr = _as_text(proc_res.stderr).replace("\r\n", "\n").replace("\r", "\n")
    stdout = _cap_text(redact_mask(raw_stdout), MAX_STDOUT_CHARS, "stdout")
    stderr = _cap_text(redact_mask(raw_stderr), MAX_STDERR_CHARS, "stderr")

    after_snap = await asyncio.to_thread(_snapshot_dir, output_dir)
    created_rels = {rel for rel in after_snap if rel not in before_snap}
    changed_rels = sorted(
        rel for rel, meta in after_snap.items()
        if rel not in before_snap or before_snap[rel] != meta
    )

    if wall_turn is not None and wall_cmap is not None:
        out_ok = await asyncio.to_thread(
            _sandbox_wall_check_output,
            f"{raw_stdout}\n{raw_stderr}",
            ws_real,
            wall_turn,
            wall_cmap,
        )
        if not out_ok:
            await asyncio.to_thread(_cleanup_leaking_outputs, output_dir, created_rels)
            return DataSandboxResult(
                ok=False,
                stdout="",
                stderr="",
                returncode=-1,
                timed_out=False,
                output_dir=str(output_dir),
                error="Data script output referenced another client and was withheld.",
            )
        files_ok = await asyncio.to_thread(
            _sandbox_wall_check_output_files,
            output_dir,
            changed_rels,
            created_rels,
            ws_real,
            wall_turn,
            wall_cmap,
        )
        if not files_ok:
            return DataSandboxResult(
                ok=False,
                stdout="",
                stderr="",
                returncode=-1,
                timed_out=False,
                output_dir=str(output_dir),
                error="Data script output file referenced another client and was withheld.",
            )

    if proc_res.timed_out:
        return DataSandboxResult(
            ok=False,
            stdout=stdout,
            stderr=stderr,
            returncode=proc_res.returncode,
            timed_out=True,
            output_dir=str(output_dir),
            error=f"data script timed out after {timeout} s and was stopped",
        )

    if proc_res.returncode != 0:
        err_line = next((ln.strip() for ln in reversed(stderr.splitlines()) if ln.strip()), "")
        err_msg = err_line or f"data script exited with code {proc_res.returncode}"
        return DataSandboxResult(
            ok=False,
            stdout=stdout,
            stderr=stderr,
            returncode=proc_res.returncode,
            timed_out=False,
            output_dir=str(output_dir),
            error=err_msg,
        )

    output_files, created_abs, formula_errors, total_recalc = await asyncio.to_thread(
        _recalc_xlsx_outputs, output_dir, ws_real, changed_rels, created_rels
    )

    return DataSandboxResult(
        ok=True,
        stdout=stdout,
        stderr=stderr,
        returncode=0,
        timed_out=False,
        output_dir=str(output_dir),
        output_files=output_files,
        created_paths=created_abs,
        formula_errors=formula_errors,
        formulas_recalculated=total_recalc,
    )


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


@marks_its_failures
class DataSandboxTool(Tool):
    """Confined, zero-network Python data & office script sandbox tool."""

    name = "run_data_script"
    reversibility = Reversibility.IRREVERSIBLE
    returns_untrusted_content = True
    description = (
        "Run a short Python script inside a confined, zero-network sandbox to "
        "transform data (CSV, JSON, tables) and build formatted Excel (.xlsx) or "
        "PDF (.pdf) files using pure-Python stdlib (`csv`, `json`, `statistics`, "
        "`decimal`, `math`, `datetime`, `xml.etree.ElementTree`) plus bundled "
        "`openpyxl` (for Excel .xlsx workbooks), `fpdf`, `pypdf`, and `defusedxml`. "
        "Native C-extensions (`docx`, `pptx`, `lxml`, `PIL`, `pandas`, `numpy`, "
        "`ctypes`) are disabled: "
        "use Iron-Jarvis's built-in `word_live_*`/`docx_edit`/`write_document` for "
        "Word, `pptx_edit`/`slides_live_*`/`write_document` for PowerPoint, "
        "`excel_*` for spreadsheet edits, and `view_image`/`image_*` for images. "
        "The script receives INPUT_DIR (read-only workspace) and OUTPUT_DIR "
        "(<workspace>/<output_subdir>, writable). Network access, subprocess "
        "spawning, and reading sensitive files (.env, .git, *.key, *.pem) are "
        "disabled. Any .xlsx created or updated in OUTPUT_DIR is automatically "
        "recalculated so formula cells hold real cached values."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Python script to execute inside the confined zero-network sandbox.",
            },
            "output_subdir": {
                "type": "string",
                "description": "Relative subfolder inside the workspace for outputs (default: 'outputs').",
                "default": DEFAULT_OUTPUT_SUBDIR,
            },
            "timeout_s": {
                "type": "integer",
                "description": "Execution timeout in seconds, clamped to 1..60 (default: 30).",
                "default": DEFAULT_TIMEOUT_S,
            },
        },
        "required": ["code"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        code = str(args.get("code") or "")
        output_subdir = args.get("output_subdir", DEFAULT_OUTPUT_SUBDIR)
        timeout_s = clamp_timeout(args.get("timeout_s", DEFAULT_TIMEOUT_S))

        res = await run_data_script(
            code,
            ctx.workspace,
            output_subdir=DEFAULT_OUTPUT_SUBDIR if output_subdir is None else str(output_subdir),
            timeout_s=timeout_s,
            engine=getattr(ctx, "engine", None),
        )

        if not res.ok:
            parts: list[str] = []
            if res.stdout.strip():
                parts.append(f"stdout:\n{res.stdout.rstrip()}")
            if res.stderr.strip():
                parts.append(f"stderr:\n{res.stderr.rstrip()}")
            output = "\n\n".join(parts)
            return ToolResult(
                ok=False,
                output=output,
                data=res.to_dict(),
                error=res.error or "data script failed",
            )

        lines: list[str] = []
        if res.stdout.strip():
            lines.append(res.stdout.rstrip())
        if res.output_files:
            lines.append("Output files:")
            for info in res.output_files:
                extra = ""
                if info.xlsx_recalc is not None:
                    stored = info.xlsx_recalc.get("stored", 0)
                    err_cnt = info.xlsx_recalc.get("error_count", 0)
                    notes: list[str] = []
                    if stored:
                        notes.append(f"{stored} formula(s) recalculated")
                    if err_cnt:
                        notes.append(f"{err_cnt} formula error(s)")
                    if notes:
                        extra = " — " + ", ".join(notes)
                lines.append(f"- {info.rel_path} ({_format_size(info.size)}) at {info.path}{extra}")
        else:
            lines.append(f"Script finished with no files written to {res.output_dir}.")

        if res.formula_errors:
            shown = "; ".join(res.formula_errors[:8])
            more = len(res.formula_errors) - 8
            if more > 0:
                shown += f"; and {more} more"
            lines.append(f"Formula errors detected: {shown}")

        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data=res.to_dict(),
            created_paths=res.created_paths or None,
        )
