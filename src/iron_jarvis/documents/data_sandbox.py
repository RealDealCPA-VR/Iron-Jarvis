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
import asyncio
import builtins
import http.client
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
import urllib.request

_NET_MSG = "Network access is disabled inside run_data_script"
_SUBPROC_MSG = "Subprocess execution is disabled inside run_data_script"
_FFI_MSG = "Native library loading (ctypes) is disabled inside run_data_script"
_INTROSPECT_MSG = "Frame, debugger, and GC introspection is disabled inside run_data_script"
_GUARD_MUTATE_MSG = "Modifying sandbox guards is disabled inside run_data_script"

_REAL_REALPATH = os.path.realpath
_REAL_ABSPATH = os.path.abspath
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
_NO_IMPORT_SUBPROC = frozenset({"multiprocessing", "_multiprocessing"})
_NO_IMPORT_GUI = frozenset({"tkinter", "_tkinter"})

_WRITE_FLAGS = (
    os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    | getattr(os, "O_EXCL", 0)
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
        "_getfinalpathname", "_getvolumepathname", "_nt_readlink",
        "realpath", "abspath",
    ),
}

_UNAUDITED_POSIX = {
    "os": ("stat", "lstat", "access", "readlink"),
    "posix": ("stat", "lstat", "access", "readlink"),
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
            if low == ".git":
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
    return types.FunctionType(fn.__code__, {}, fn.__name__, fn.__defaults__, fn.__closure__)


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
    for name in (
        "create_connection", "create_server", "getaddrinfo",
        "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
        "getnameinfo", "fromfd", "socketpair",
    ):
        if hasattr(socket, name):
            setattr(socket, name, _deny_net)

    urllib.request.urlopen = _deny_net
    urllib.request.urlretrieve = _deny_net
    urllib.request.OpenerDirector.open = _deny_net
    http.client.HTTPConnection.connect = _deny_net
    http.client.HTTPSConnection.connect = _deny_net
    http.client.HTTPConnection.request = _deny_net
    http.client.HTTPSConnection.request = _deny_net

    # Patch asyncio network and loop-creation entrypoints synchronously so
    # asyncio.run(...) and open_connection(...) fail cleanly with PermissionError
    # before constructing any Selector/Proactor event loop on Windows or POSIX.
    asyncio.run = _deny_asyncio_run
    for name in (
        "open_connection", "start_server", "open_unix_connection", "start_unix_server",
        "new_event_loop",
    ):
        if hasattr(asyncio, name):
            setattr(asyncio, name, _deny_net)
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
        pol = asyncio.get_event_loop_policy()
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
        if hasattr(asyncio.BaseEventLoop, name):
            setattr(asyncio.BaseEventLoop, name, _deny_net)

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


def _build_guards(input_dir, output_dir, scratch_dir, deny_raw, exclude_raw, *, clean_sys_path=True):
    # Snapshot EVERY helper dependency and policy table into immutable locals so
    # user code cannot subvert _hook or _check_path by mutating any globals dict
    # (e.g. builtins.__import__.__globals__, os.stat.__globals__, or boot_ns).
    _os_name = str(os.name)
    _os_sep = str(os.sep)
    _normcase = os.path.normcase
    _basename = os.path.basename
    _dirname = os.path.dirname
    _islink = os.path.islink
    _fspath = os.fspath
    _fsdecode = os.fsdecode
    _real_realpath = _REAL_REALPATH
    _real_abspath = _REAL_ABSPATH
    _ext_suffixes = tuple(_EXT_SUFFIXES)
    _stdlib = frozenset(_STDLIB)
    _script_modules = frozenset(_SCRIPT_MODULES)
    _allow_native = frozenset(_ALLOW_NATIVE_MODULES)
    _no_import_ffi = frozenset(_NO_IMPORT_FFI)
    _no_import_subproc = frozenset(_NO_IMPORT_SUBPROC)
    _no_import_gui = frozenset(_NO_IMPORT_GUI)
    _reserved = frozenset(_RESERVED)
    _write_flags = int(_WRITE_FLAGS)
    _write_events = types.MappingProxyType(dict(_WRITE_EVENTS))
    _copy_events = types.MappingProxyType(dict(_COPY_EVENTS))
    _read_events = types.MappingProxyType(dict(_READ_EVENTS))
    _link_events = frozenset(_LINK_EVENTS)
    _spawn_events = frozenset(_SPAWN_EVENTS)
    _ffi_events = frozenset(_FFI_EVENTS)
    _network_events = frozenset(_NETWORK_EVENTS)
    _introspect_events = frozenset(_INTROSPECT_EVENTS)
    _blocked_hints = types.MappingProxyType(dict(_BLOCKED_IMPORT_HINTS))
    _net_msg = str(_NET_MSG)
    _subproc_msg = str(_SUBPROC_MSG)
    _ffi_msg = str(_FFI_MSG)
    _introspect_msg = str(_INTROSPECT_MSG)
    _guard_mutate_msg = str(_GUARD_MUTATE_MSG)
    _PermissionError = PermissionError
    _ImportError = ImportError
    _Exception = Exception
    _isinstance = isinstance
    _str = str
    _int = int
    _bool = bool
    _bytes = bytes
    _len = len
    _any = any
    _getattr = getattr
    _id = id

    # Pure closure-less helper functions (zero __closure__, zero __defaults__,
    # empty {} __globals__, and their ids protected against object.__setattr__
    # inside _hook so even traceback frame inspection cannot tamper with them).
    def _p_canonical(path, os_name, real_realpath, real_abspath, normcase):
        if os_name == "nt":
            text = path.replace("/", "\\")
            low = text.lower()
            if low.startswith("\\\\?\\unc\\"):
                text = "\\\\" + text[8:]
            elif low.startswith("\\\\?\\") or low.startswith("\\\\.\\"):
                text = text[4:]
            path = text
        return normcase(real_realpath(real_abspath(path)))

    def _p_within(target, root, os_sep):
        return target == root or target.startswith(root.rstrip(os_sep) + os_sep)

    def _p_blocked_raw(path, to_str):
        text = to_str(path).strip()
        if not text:
            return False
        if text.startswith("\\") or text.startswith("//"):
            return True
        norm = text.replace("/", "\\")
        if norm.startswith("\\\\") or norm.startswith("\\??\\"):
            return True
        return False

    def _p_network_spelled(path, to_str, get_len):
        text = to_str(path).strip().replace("/", "\\")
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

    def _p_as_path(value, isinst, int_t, bool_t, bytes_t, str_t, fsdecode, fspath, exc_t):
        if value is None or isinst(value, (int_t, bool_t)):
            return None
        if isinst(value, bytes_t):
            try:
                return fsdecode(value)
            except exc_t:
                return None
        if isinst(value, str_t):
            return value
        try:
            return fspath(value)
        except exc_t:
            return None

    def _p_parts_of(path, os_name, to_str, get_len):
        norm = to_str(path).replace("/", "\\")
        if os_name == "nt":
            low = norm.lower()
            if low.startswith(("\\\\?\\", "\\\\.\\")):
                norm = norm[4:]
            if get_len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha():
                norm = norm[2:]
        return [p for p in norm.split("\\") if p]

    def _p_has_reserved_or_ads(raw_path, parts_fn, os_name, to_str, get_len, reserved):
        for seg in parts_fn(raw_path, os_name, to_str, get_len):
            if ":" in seg:
                return True
            cleaned = seg.rstrip(" .")
            if cleaned and cleaned.split(".", 1)[0].upper() in reserved:
                return True
        return False

    def _p_is_sensitive_path(raw_path, canonical_path, parts_fn, os_name, to_str, get_len):
        for p in (raw_path, canonical_path):
            segs = parts_fn(p, os_name, to_str, get_len)
            for seg in segs:
                low = seg.strip().rstrip(" .").lower()
                if low == ".git":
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

    def _p_is_stdlib_secrets(canonical_path, rt_roots, basename, within_fn, os_sep):
        base = basename(canonical_path).lower()
        if not (base == "secrets.py" or (base.startswith("secrets.") and base.endswith(".pyc"))):
            return False
        for r in rt_roots:
            if within_fn(canonical_path, r, os_sep):
                return True
        return False

    def _p_disabled_import_error(name, top, hints, imp_err, to_str):
        base = f"Importing {name[:80]} is disabled inside run_data_script"
        hint = hints.get(to_str(top or "").lower())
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
        real_realpath,
        real_abspath,
        normcase,
        basename,
        reserved,
        perm_err,
        exc_t,
        to_str,
        get_len,
        get_attr,
        blocked_raw_fn,
        net_spelled_fn,
        parts_fn,
        has_reserved_fn,
        canonical_fn,
        within_fn,
        sensitive_fn,
        stdlib_secrets_fn,
    ):
        if target is None:
            return
        if blocked_raw_fn(target, to_str) or net_spelled_fn(target, to_str, get_len):
            raise perm_err(f"Network or device path is blocked inside run_data_script: {target}")
        if has_reserved_fn(target, parts_fn, os_name, to_str, get_len, reserved):
            raise perm_err(f"Reserved Windows name or alternate data stream is blocked: {target}")
        prev_checking = get_attr(tls, "checking", False)
        tls.checking = True
        try:
            canonical = canonical_fn(target, os_name, real_realpath, real_abspath, normcase)
        except exc_t as exc:
            raise perm_err(f"Path could not be resolved safely: {target}") from exc
        finally:
            tls.checking = prev_checking
        if has_reserved_fn(canonical, parts_fn, os_name, to_str, get_len, reserved):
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
        if sensitive_fn(target, canonical, parts_fn, os_name, to_str, get_len):
            if not (in_runtime and stdlib_secrets_fn(canonical, rt_roots, basename, within_fn, os_sep)):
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
            return
        if in_runtime:
            return
        if not (
            within_fn(canonical, input_root, os_sep)
            or within_fn(canonical, output_root, os_sep)
            or (scratch_root and within_fn(canonical, scratch_root, os_sep))
        ):
            raise perm_err(
                f"Reads outside INPUT_DIR are blocked inside run_data_script: {target}"
            )

    _p_canonical = _isolate_fn(_p_canonical)
    _p_within = _isolate_fn(_p_within)
    _p_blocked_raw = _isolate_fn(_p_blocked_raw)
    _p_network_spelled = _isolate_fn(_p_network_spelled)
    _p_as_path = _isolate_fn(_p_as_path)
    _p_parts_of = _isolate_fn(_p_parts_of)
    _p_has_reserved_or_ads = _isolate_fn(_p_has_reserved_or_ads)
    _p_is_sensitive_path = _isolate_fn(_p_is_sensitive_path)
    _p_is_stdlib_secrets = _isolate_fn(_p_is_stdlib_secrets)
    _p_disabled_import_error = _isolate_fn(_p_disabled_import_error)
    _p_check_path = _isolate_fn(_p_check_path)

    input_root = _p_canonical(input_dir, _os_name, _real_realpath, _real_abspath, _normcase)
    output_root = _p_canonical(output_dir, _os_name, _real_realpath, _real_abspath, _normcase)
    scratch_root = (
        _p_canonical(scratch_dir, _os_name, _real_realpath, _real_abspath, _normcase)
        if scratch_dir
        else ""
    )
    input_abs = _normcase(_real_abspath(input_dir))
    output_abs = _normcase(_real_abspath(output_dir))
    scratch_abs = _normcase(_real_abspath(scratch_dir)) if scratch_dir else ""
    deny_roots = tuple(
        _p_canonical(r, _os_name, _real_realpath, _real_abspath, _normcase) for r in deny_raw if r
    )
    exclude_roots = tuple(
        _p_canonical(r, _os_name, _real_realpath, _real_abspath, _normcase) for r in exclude_raw if r
    )

    # Remove CWD, workspace, scratch, and editable app source dirs from sys.path
    # so workspace files or Iron Jarvis internals cannot be imported.
    if clean_sys_path:
        clean_path = []
        for entry in sys.path:
            if not entry or entry == ".":
                continue
            try:
                c = _p_canonical(entry, _os_name, _real_realpath, _real_abspath, _normcase)
            except Exception:
                continue
            if (
                _p_within(c, input_root, _os_sep)
                or _p_within(c, output_root, _os_sep)
                or (scratch_root and _p_within(c, scratch_root, _os_sep))
                or any(_p_within(c, ex, _os_sep) for ex in exclude_roots)
            ):
                continue
            clean_path.append(entry)
        sys.path[:] = clean_path

    rt_roots = _runtime_roots(input_root, output_root, exclude_roots)
    if scratch_root:
        rt_roots = tuple(r for r in rt_roots if not _p_within(r, scratch_root, _os_sep))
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

    _tls = threading.local()

    _guard_fn_ids = frozenset((
        _id(_p_canonical),
        _id(_p_within),
        _id(_p_blocked_raw),
        _id(_p_network_spelled),
        _id(_p_as_path),
        _id(_p_parts_of),
        _id(_p_has_reserved_or_ads),
        _id(_p_is_sensitive_path),
        _id(_p_is_stdlib_secrets),
        _id(_p_disabled_import_error),
        _id(_p_check_path),
        _id(_normcase),
        _id(_basename),
        _id(_dirname),
        _id(_islink),
        _id(_real_realpath),
        _id(_real_abspath),
        _id(_fspath),
        _id(_fsdecode),
    ))

    def _check_path(target, writing):
        return _p_check_path(
            target,
            writing,
            _tls,
            input_root,
            output_root,
            scratch_root,
            deny_roots,
            exclude_roots,
            rt_roots,
            _os_name,
            _os_sep,
            _real_realpath,
            _real_abspath,
            _normcase,
            _basename,
            _reserved,
            _PermissionError,
            _Exception,
            _str,
            _len,
            _getattr,
            _p_blocked_raw,
            _p_network_spelled,
            _p_parts_of,
            _p_has_reserved_or_ads,
            _p_canonical,
            _p_within,
            _p_is_sensitive_path,
            _p_is_stdlib_secrets,
        )

    def _hook(event, args):
        if event == "open":
            path = (
                _p_as_path(args[0], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception)
                if args
                else None
            )
            mode = args[1] if _len(args) > 1 else None
            flags = args[2] if _len(args) > 2 else None
            writing = False
            if _isinstance(mode, _str) and mode:
                for ch in mode:
                    if ch in "wxa+":
                        writing = True
                        break
            elif _isinstance(flags, _int):
                writing = _bool(flags & _write_flags)
            _p_check_path(
                path,
                writing,
                _tls,
                input_root,
                output_root,
                scratch_root,
                deny_roots,
                exclude_roots,
                rt_roots,
                _os_name,
                _os_sep,
                _real_realpath,
                _real_abspath,
                _normcase,
                _basename,
                _reserved,
                _PermissionError,
                _Exception,
                _str,
                _len,
                _getattr,
                _p_blocked_raw,
                _p_network_spelled,
                _p_parts_of,
                _p_has_reserved_or_ads,
                _p_canonical,
                _p_within,
                _p_is_sensitive_path,
                _p_is_stdlib_secrets,
            )
            return
        if event in _write_events:
            for idx in _write_events[event]:
                if idx < _len(args):
                    _p_check_path(
                        _p_as_path(args[idx], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception),
                        True,
                        _tls,
                        input_root,
                        output_root,
                        scratch_root,
                        deny_roots,
                        exclude_roots,
                        rt_roots,
                        _os_name,
                        _os_sep,
                        _real_realpath,
                        _real_abspath,
                        _normcase,
                        _basename,
                        _reserved,
                        _PermissionError,
                        _Exception,
                        _str,
                        _len,
                        _getattr,
                        _p_blocked_raw,
                        _p_network_spelled,
                        _p_parts_of,
                        _p_has_reserved_or_ads,
                        _p_canonical,
                        _p_within,
                        _p_is_sensitive_path,
                        _p_is_stdlib_secrets,
                    )
            return
        if event in _copy_events:
            r_idx, w_idx = _copy_events[event]
            if r_idx < _len(args):
                _p_check_path(
                    _p_as_path(args[r_idx], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception),
                    False,
                    _tls,
                    input_root,
                    output_root,
                    scratch_root,
                    deny_roots,
                    exclude_roots,
                    rt_roots,
                    _os_name,
                    _os_sep,
                    _real_realpath,
                    _real_abspath,
                    _normcase,
                    _basename,
                    _reserved,
                    _PermissionError,
                    _Exception,
                    _str,
                    _len,
                    _getattr,
                    _p_blocked_raw,
                    _p_network_spelled,
                    _p_parts_of,
                    _p_has_reserved_or_ads,
                    _p_canonical,
                    _p_within,
                    _p_is_sensitive_path,
                    _p_is_stdlib_secrets,
                )
            if w_idx < _len(args):
                _p_check_path(
                    _p_as_path(args[w_idx], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception),
                    True,
                    _tls,
                    input_root,
                    output_root,
                    scratch_root,
                    deny_roots,
                    exclude_roots,
                    rt_roots,
                    _os_name,
                    _os_sep,
                    _real_realpath,
                    _real_abspath,
                    _normcase,
                    _basename,
                    _reserved,
                    _PermissionError,
                    _Exception,
                    _str,
                    _len,
                    _getattr,
                    _p_blocked_raw,
                    _p_network_spelled,
                    _p_parts_of,
                    _p_has_reserved_or_ads,
                    _p_canonical,
                    _p_within,
                    _p_is_sensitive_path,
                    _p_is_stdlib_secrets,
                )
            return
        if event in _read_events:
            for idx in _read_events[event]:
                if idx < _len(args):
                    _p_check_path(
                        _p_as_path(args[idx], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception),
                        False,
                        _tls,
                        input_root,
                        output_root,
                        scratch_root,
                        deny_roots,
                        exclude_roots,
                        rt_roots,
                        _os_name,
                        _os_sep,
                        _real_realpath,
                        _real_abspath,
                        _normcase,
                        _basename,
                        _reserved,
                        _PermissionError,
                        _Exception,
                        _str,
                        _len,
                        _getattr,
                        _p_blocked_raw,
                        _p_network_spelled,
                        _p_parts_of,
                        _p_has_reserved_or_ads,
                        _p_canonical,
                        _p_within,
                        _p_is_sensitive_path,
                        _p_is_stdlib_secrets,
                    )
            return
        if event in _introspect_events:
            raise _PermissionError(_introspect_msg)
        if event in ("object.__setattr__", "object.__delattr__") and args and _id(args[0]) in _guard_fn_ids:
            raise _PermissionError(_guard_mutate_msg)
        if event in _link_events:
            raise _PermissionError("Creating links or junctions is disabled inside run_data_script")
        if event in _spawn_events:
            raise _PermissionError(_subproc_msg)
        if event in _ffi_events:
            raise _PermissionError(_ffi_msg)
        if event in _network_events or (event.startswith("socket.") and event != "socket.gethostname"):
            raise _PermissionError(_net_msg)
        if event.startswith("winreg.") or event.startswith("sqlite3.") or event == "_wmi.exec_query":
            raise _PermissionError(f"Operation {event} is disabled inside run_data_script")
        if event == "import" and args:
            name = _str(args[0])
            top = name.partition(".")[0]
            if top in _no_import_ffi:
                raise _PermissionError(_ffi_msg)
            if top in _no_import_subproc:
                raise _PermissionError(_subproc_msg)
            if top in _no_import_gui:
                raise _PermissionError("GUI toolkit imports are disabled inside run_data_script")
            native = _len(args) > 1 and args[1] is not None
            if native:
                mod_path = _p_as_path(args[1], _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception)
                if (
                    mod_path is None
                    or _p_blocked_raw(mod_path, _str)
                    or _p_network_spelled(mod_path, _str, _len)
                    or _p_has_reserved_or_ads(mod_path, _p_parts_of, _os_name, _str, _len, _reserved)
                ):
                    raise _PermissionError(_ffi_msg)
                prev_checking = _getattr(_tls, "checking", False)
                _tls.checking = True
                try:
                    if _islink(mod_path):
                        raise _PermissionError(_ffi_msg)
                    raw_abs = _normcase(_real_abspath(mod_path))
                    c_mod = _p_canonical(mod_path, _os_name, _real_realpath, _real_abspath, _normcase)
                except _PermissionError:
                    raise
                except _Exception as exc:
                    raise _PermissionError(_ffi_msg) from exc
                finally:
                    _tls.checking = prev_checking
                blocked_hit = _p_has_reserved_or_ads(c_mod, _p_parts_of, _os_name, _str, _len, _reserved)
                if not blocked_hit:
                    for b in blocked_native_roots:
                        if _p_within(c_mod, b, _os_sep) or _p_within(raw_abs, b, _os_sep):
                            blocked_hit = True
                            break
                if blocked_hit:
                    raise _PermissionError(_ffi_msg)
                leaf = name.rpartition(".")[2].lower()
                base_low = _basename(c_mod).lower()
                sfx_ok = False
                for sfx in _ext_suffixes:
                    if base_low.endswith(sfx):
                        sfx_ok = True
                        break
                if not base_low.startswith(leaf + ".") or not sfx_ok:
                    raise _PermissionError(_ffi_msg)
                if name in _allow_native:
                    mod_dirs = [seg.lower() for seg in _p_parts_of(c_mod, _os_name, _str, _len)[:-1]]
                    expected_pkg = [seg.lower() for seg in name.split(".")[:-1]]
                    in_rt = False
                    for r in rt_roots:
                        if _p_within(c_mod, r, _os_sep):
                            in_rt = True
                            break
                    if not (
                        in_rt
                        and "fonttools" in mod_dirs
                        and _len(mod_dirs) >= _len(expected_pkg)
                        and mod_dirs[-_len(expected_pkg):] == expected_pkg
                    ):
                        raise _PermissionError(_ffi_msg)
                elif _stdlib and top in _stdlib and "." not in name:
                    in_dyn = False
                    for r in stdlib_dynload_roots:
                        if _p_within(c_mod, r, _os_sep):
                            in_dyn = True
                            break
                    if not in_dyn:
                        raise _PermissionError(_ffi_msg)
                else:
                    raise _p_disabled_import_error(name, top, _blocked_hints, _ImportError, _str)
                return
            if _stdlib and (top not in _stdlib and top not in _script_modules):
                raise _p_disabled_import_error(name, top, _blocked_hints, _ImportError, _str)

    def _guard_unaudited_fn(real):
        def _wrapped(path=None, *a, **kw):
            if path is not None:
                raw_arg = path
            elif "path" in kw:
                raw_arg = kw["path"]
            elif "filename" in kw:
                raw_arg = kw["filename"]
            elif "s" in kw:
                raw_arg = kw["s"]
            else:
                raw_arg = None
            text = _p_as_path(raw_arg, _isinstance, _int, _bool, _bytes, _str, _fsdecode, _fspath, _Exception)
            checking = _getattr(_tls, "checking", False)
            if text is not None and (
                (not checking and _p_blocked_raw(text, _str))
                or _p_network_spelled(text, _str, _len)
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
                            _os_name,
                            _os_sep,
                            _real_realpath,
                            _real_abspath,
                            _normcase,
                            _basename,
                            _reserved,
                            _PermissionError,
                            _Exception,
                            _str,
                            _len,
                            _getattr,
                            _p_blocked_raw,
                            _p_network_spelled,
                            _p_parts_of,
                            _p_has_reserved_or_ads,
                            _p_canonical,
                            _p_within,
                            _p_is_sensitive_path,
                            _p_is_stdlib_secrets,
                        )
                    finally:
                        _tls.checking = False
            _tls.checking = True
            try:
                if path is None and ("path" in kw or "filename" in kw or "s" in kw):
                    return real(*a, **kw)
                return real(path, *a, **kw)
            finally:
                _tls.checking = checking

        _isolated = _isolate_fn(_wrapped)
        _isolated.__name__ = _getattr(real, "__name__", "guarded")
        _isolated.__doc__ = _getattr(real, "__doc__", None)
        return _isolated

    return _isolate_fn(_check_path), _isolate_fn(_hook), _guard_unaudited_fn, rt_roots, stdlib_dynload_roots


def _scrub_preloaded_modules():
    """Remove pre-imported blocked or non-allowlisted modules from sys.modules
    (essential when invoked inside the frozen ``data-sandbox-worker`` process
    where ``ironjarvis_entry`` or ``daemon.cli`` ran before the bootstrap)."""
    for mod_name in list(sys.modules):
        top = mod_name.partition(".")[0]
        if top in _NO_IMPORT_FFI or top in _NO_IMPORT_SUBPROC or top in _NO_IMPORT_GUI:
            sys.modules.pop(mod_name, None)
            continue
        if mod_name.startswith("_frozen_importlib") or top in ("__main__", "builtins"):
            continue
        if _STDLIB and top not in _STDLIB and top not in _SCRIPT_MODULES:
            sys.modules.pop(mod_name, None)


def _install_import_guard():
    """Defense-in-depth builtins.__import__ allowlist check on top of the audit hook.

    Captures all policy sets and hints as immutable closure locals and isolates
    ``__globals__`` to an empty dict so ``__import__.__globals__`` never exposes
    or affects bootstrap helpers or audit-hook policy."""
    orig_import = builtins.__import__
    _no_import_ffi = frozenset(_NO_IMPORT_FFI)
    _no_import_subproc = frozenset(_NO_IMPORT_SUBPROC)
    _no_import_gui = frozenset(_NO_IMPORT_GUI)
    _stdlib = frozenset(_STDLIB)
    _script_modules = frozenset(_SCRIPT_MODULES)
    _blocked_hints = types.MappingProxyType(dict(_BLOCKED_IMPORT_HINTS))
    _ffi_msg = str(_FFI_MSG)
    _subproc_msg = str(_SUBPROC_MSG)
    _PermissionError = PermissionError
    _ImportError = ImportError
    _str = str

    def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0:
            name_s = _str(name or "")
            top = name_s.partition(".")[0]
            if top in _no_import_ffi:
                raise _PermissionError(_ffi_msg)
            if top in _no_import_subproc:
                raise _PermissionError(_subproc_msg)
            if top in _no_import_gui:
                raise _PermissionError("GUI toolkit imports are disabled inside run_data_script")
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
        return orig_import(name, globals, locals, fromlist, level)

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
        raw_payload = sys.stdin.read()
        payload = json.loads(raw_payload)
    sys.stdin = io.StringIO("")
    code = str(payload["code"])
    input_dir = str(payload["input_dir"])
    output_dir = str(payload["output_dir"])
    scratch_dir = str(payload.get("scratch_dir") or "")
    deny_raw = list(payload.get("deny_roots") or [])
    exclude_raw = list(payload.get("exclude_roots") or [])

    _check_path, _hook, _guard_unaudited_fn, _rt_roots, _stdlib_dynload_roots = _build_guards(
        input_dir, output_dir, scratch_dir, deny_raw, exclude_raw, clean_sys_path=True
    )
    os.chdir(input_dir)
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
    _scrub_preloaded_modules()
    _patch_network_and_subproc()
    _install_import_guard()
    sys.addaudithook(_hook)

    unaudited_map = _UNAUDITED_NT if os.name == "nt" else _UNAUDITED_POSIX
    for mod_name, fn_names in unaudited_map.items():
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for fn_name in fn_names:
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                try:
                    setattr(mod, fn_name, _guard_unaudited_fn(fn))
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
    # Clear bootstrap namespace and drop all guard/payload locals before exec so
    # no live reference to _hook, helpers, or payload survives in globals/frames.
    globals().clear()
    del (
        payload, code, input_dir, output_dir, scratch_dir, deny_raw, exclude_raw,
        _check_path, _hook, _guard_unaudited_fn, _rt_roots, _stdlib_dynload_roots,
        unaudited_map, user_main,
    )
    _exec(compiled, user_ns, user_ns)


_main()
'''


def worker_main(argv: list[str] | None = None) -> int:
    """Entry point for the frozen ``data-sandbox-worker`` child subcommand.

    Replaces ``__main__`` with a fresh empty module and executes
    :data:`_BOOTSTRAP_SOURCE` inside a private namespace (never attached to
    ``sys.modules["__main__"]``) so entry-point globals and sandbox helpers are
    never exposed to user scripts, with all Windows & Linux confinement guards
    active. Returns an integer process exit code.
    """
    del argv
    import traceback
    import types

    source = _BOOTSTRAP_SOURCE
    sys.modules["__main__"] = types.ModuleType("__main__")
    boot_ns: dict[str, Any] = {"__name__": "__sandbox_bootstrap__"}
    try:
        exec(compile(source, "<data_sandbox_bootstrap>", "exec"), boot_ns, boot_ns)  # noqa: S102
        return 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        try:
            sys.stderr.write(f"{code}\n")
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        return 1
    except BaseException:  # noqa: BLE001 — surface script/guard tracebacks on stderr
        traceback.print_exc(file=sys.stderr)
        try:
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        return 1


async def run_data_script(
    code: str,
    workspace: Path,
    *,
    output_subdir: str = DEFAULT_OUTPUT_SUBDIR,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    env_base: dict[str, str] | None = None,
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

    argv = _sandbox_argv()
    if not argv:
        return DataSandboxResult(
            ok=False,
            stdout="",
            stderr="",
            returncode=-1,
            timed_out=False,
            output_dir=str(output_dir),
            error="no Python interpreter was found on this computer to run the data script",
        )

    timeout = clamp_timeout(timeout_s)
    ws_real = Path(os.path.realpath(os.path.abspath(str(ws))))
    before_snap = await asyncio.to_thread(_snapshot_dir, output_dir)
    env = await asyncio.to_thread(build_sandbox_env, env_base)
    deny_roots = sorted(str(r) for r in _PROTECTED_ROOTS)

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

    after_snap = await asyncio.to_thread(_snapshot_dir, output_dir)
    created_rels = {rel for rel in after_snap if rel not in before_snap}
    changed_rels = sorted(
        rel for rel, meta in after_snap.items()
        if rel not in before_snap or before_snap[rel] != meta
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
