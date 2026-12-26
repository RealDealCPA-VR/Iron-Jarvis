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


def _patch_network_and_subproc():
    def _deny_net(*_a, **_kw):
        raise PermissionError(_NET_MSG)

    def _deny_asyncio_run(main, *_a, **_kw):
        close = getattr(main, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        raise PermissionError(_NET_MSG)

    class _BlockedSocket:
        def __init__(self, *_a, **_kw):
            raise PermissionError(_NET_MSG)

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
                def _safe_close(self, _orig=orig_close):
                    if not hasattr(self, "_ssock") or not hasattr(self, "_csock"):
                        return
                    return _orig(self)
                setattr(cls, "_close_self_pipe", _safe_close)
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
                    def _safe_unix_close(self, _orig=orig_u_close):
                        if not hasattr(self, "_signal_handlers"):
                            self._signal_handlers = {}
                        return _orig(self)
                    setattr(u_cls, "close", _safe_unix_close)
        except Exception:
            pass

    def _deny_subproc(*_a, **_kw):
        raise PermissionError(_SUBPROC_MSG)

    class _BlockedPopen:
        def __init__(self, *_a, **_kw):
            raise PermissionError(_SUBPROC_MSG)

    subprocess.Popen = _BlockedPopen
    shutil.which = lambda *_a, **_kw: None
    for name in (
        "system", "popen", "spawnl", "spawnle", "spawnlp", "spawnlpe",
        "spawnv", "spawnve", "spawnvp", "spawnvpe",
        "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
        "fork", "forkpty", "startfile",
    ):
        if hasattr(os, name):
            setattr(os, name, _deny_subproc)


def _build_guards(input_dir, output_dir, scratch_dir, deny_raw, exclude_raw, *, clean_sys_path=True):
    input_root = _canonical(input_dir)
    output_root = _canonical(output_dir)
    scratch_root = _canonical(scratch_dir) if scratch_dir else ""
    input_abs = os.path.normcase(_REAL_ABSPATH(input_dir))
    output_abs = os.path.normcase(_REAL_ABSPATH(output_dir))
    scratch_abs = os.path.normcase(_REAL_ABSPATH(scratch_dir)) if scratch_dir else ""
    deny_roots = tuple(_canonical(r) for r in deny_raw if r)
    exclude_roots = tuple(_canonical(r) for r in exclude_raw if r)

    # Remove CWD, workspace, scratch, and editable app source dirs from sys.path
    # so workspace files or Iron Jarvis internals cannot be imported.
    if clean_sys_path:
        clean_path = []
        for entry in sys.path:
            if not entry or entry == ".":
                continue
            try:
                c = _canonical(entry)
            except Exception:
                continue
            if (
                _within(c, input_root)
                or _within(c, output_root)
                or (scratch_root and _within(c, scratch_root))
                or any(_within(c, ex) for ex in exclude_roots)
            ):
                continue
            clean_path.append(entry)
        sys.path[:] = clean_path

    rt_roots = _runtime_roots(input_root, output_root, exclude_roots)
    if scratch_root:
        rt_roots = tuple(r for r in rt_roots if not _within(r, scratch_root))
    stdlib_dynload_roots = _stdlib_dynload_roots(
        input_root, output_root, scratch_root, deny_roots, exclude_roots
    )

    _tls = threading.local()

    def _check_path(target, writing):
        if target is None:
            return
        if _is_blocked_raw_path(target) or _network_spelled(target):
            raise PermissionError(f"Network or device path is blocked inside run_data_script: {target}")
        if _has_reserved_or_ads(target):
            raise PermissionError(f"Reserved Windows name or alternate data stream is blocked: {target}")
        prev_checking = getattr(_tls, "checking", False)
        _tls.checking = True
        try:
            canonical = _canonical(target)
        except Exception as exc:
            raise PermissionError(f"Path could not be resolved safely: {target}") from exc
        finally:
            _tls.checking = prev_checking
        if _has_reserved_or_ads(canonical):
            raise PermissionError(f"Reserved Windows name or alternate data stream is blocked: {target}")
        for droot in deny_roots:
            if _within(canonical, droot):
                raise PermissionError(f"Access to protected path is blocked: {target}")
        for exroot in exclude_roots:
            if _within(canonical, exroot) and not (
                _within(canonical, input_root) or _within(canonical, output_root)
            ):
                raise PermissionError(f"Access to protected path is blocked: {target}")
        in_runtime = (not writing) and any(_within(canonical, r) for r in rt_roots)
        if _is_sensitive_path(target, canonical):
            if not (in_runtime and _is_stdlib_secrets_module(canonical, rt_roots)):
                action = "Writing" if writing else "Reading"
                raise PermissionError(f"{action} sensitive path is blocked inside run_data_script: {target}")
        if writing:
            if not (_within(canonical, output_root) or (scratch_root and _within(canonical, scratch_root))):
                raise PermissionError(
                    f"Writes outside OUTPUT_DIR are blocked inside run_data_script: {target}"
                )
            return
        if in_runtime:
            return
        if not (
            _within(canonical, input_root)
            or _within(canonical, output_root)
            or (scratch_root and _within(canonical, scratch_root))
        ):
            raise PermissionError(
                f"Reads outside INPUT_DIR are blocked inside run_data_script: {target}"
            )

    def _hook(event, args):
        if event == "open":
            path = _as_path(args[0]) if args else None
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else None
            writing = False
            if isinstance(mode, str) and mode:
                writing = any(c in mode for c in "wxa+")
            elif isinstance(flags, int):
                writing = bool(flags & _WRITE_FLAGS)
            _check_path(path, writing=writing)
            return
        if event in _WRITE_EVENTS:
            for idx in _WRITE_EVENTS[event]:
                if idx < len(args):
                    _check_path(_as_path(args[idx]), writing=True)
            return
        if event in _COPY_EVENTS:
            r_idx, w_idx = _COPY_EVENTS[event]
            if r_idx < len(args):
                _check_path(_as_path(args[r_idx]), writing=False)
            if w_idx < len(args):
                _check_path(_as_path(args[w_idx]), writing=True)
            return
        if event in _READ_EVENTS:
            for idx in _READ_EVENTS[event]:
                if idx < len(args):
                    _check_path(_as_path(args[idx]), writing=False)
            return
        if event in _LINK_EVENTS:
            raise PermissionError("Creating links or junctions is disabled inside run_data_script")
        if event in _SPAWN_EVENTS:
            raise PermissionError(_SUBPROC_MSG)
        if event in _FFI_EVENTS:
            raise PermissionError(_FFI_MSG)
        if event in _NETWORK_EVENTS or (event.startswith("socket.") and event != "socket.gethostname"):
            raise PermissionError(_NET_MSG)
        if event.startswith("winreg.") or event.startswith("sqlite3.") or event == "_wmi.exec_query":
            raise PermissionError(f"Operation {event} is disabled inside run_data_script")
        if event == "import" and args:
            name = str(args[0])
            top = name.partition(".")[0]
            if top in _NO_IMPORT_FFI:
                raise PermissionError(_FFI_MSG)
            if top in _NO_IMPORT_SUBPROC:
                raise PermissionError(_SUBPROC_MSG)
            if top in _NO_IMPORT_GUI:
                raise PermissionError("GUI toolkit imports are disabled inside run_data_script")
            native = len(args) > 1 and args[1] is not None
            if native:
                mod_path = _as_path(args[1])
                if mod_path is None or _is_blocked_raw_path(mod_path) or _network_spelled(mod_path) or _has_reserved_or_ads(mod_path):
                    raise PermissionError(_FFI_MSG)
                prev_checking = getattr(_tls, "checking", False)
                _tls.checking = True
                try:
                    if os.path.islink(mod_path):
                        raise PermissionError(_FFI_MSG)
                    raw_abs = os.path.normcase(_REAL_ABSPATH(mod_path))
                    c_mod = _canonical(mod_path)
                except PermissionError:
                    raise
                except Exception as exc:
                    raise PermissionError(_FFI_MSG) from exc
                finally:
                    _tls.checking = prev_checking
                blocked_roots = (input_root, output_root, input_abs, output_abs, *deny_roots, *exclude_roots)
                if scratch_root:
                    blocked_roots = (*blocked_roots, scratch_root)
                if scratch_abs:
                    blocked_roots = (*blocked_roots, scratch_abs)
                if (
                    _has_reserved_or_ads(c_mod)
                    or any(_within(c_mod, b) or _within(raw_abs, b) for b in blocked_roots if b)
                ):
                    raise PermissionError(_FFI_MSG)
                leaf = name.rpartition(".")[2].lower()
                base_low = os.path.basename(c_mod).lower()
                if not base_low.startswith(leaf + ".") or not any(base_low.endswith(sfx) for sfx in _EXT_SUFFIXES):
                    raise PermissionError(_FFI_MSG)
                if name in _ALLOW_NATIVE_MODULES:
                    mod_dirs = [seg.lower() for seg in _parts_of(c_mod)[:-1]]
                    expected_pkg = [seg.lower() for seg in name.split(".")[:-1]]
                    if not (
                        any(_within(c_mod, r) for r in rt_roots)
                        and "fonttools" in mod_dirs
                        and len(mod_dirs) >= len(expected_pkg)
                        and mod_dirs[-len(expected_pkg):] == expected_pkg
                    ):
                        raise PermissionError(_FFI_MSG)
                elif _STDLIB and top in _STDLIB and "." not in name:
                    if not any(_within(c_mod, r) for r in stdlib_dynload_roots):
                        raise PermissionError(_FFI_MSG)
                else:
                    raise _disabled_import_error(name, top)
                return
            if _STDLIB and (top not in _STDLIB and top not in _SCRIPT_MODULES):
                raise _disabled_import_error(name, top)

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
            text = _as_path(raw_arg)
            checking = getattr(_tls, "checking", False)
            if text is not None and ((not checking and _is_blocked_raw_path(text)) or _network_spelled(text)):
                raise PermissionError(
                    f"Network or device path is blocked inside run_data_script: {text}"
                )
            if not checking:
                if kw.get("dir_fd") is not None:
                    raise PermissionError("dir_fd path lookups are disabled inside run_data_script")
                if text is not None:
                    _tls.checking = True
                    try:
                        _check_path(text, writing=False)
                    finally:
                        _tls.checking = False
            _tls.checking = True
            try:
                if path is None and ("path" in kw or "filename" in kw or "s" in kw):
                    return real(*a, **kw)
                return real(path, *a, **kw)
            finally:
                _tls.checking = checking

        _wrapped.__name__ = getattr(real, "__name__", "guarded")
        _wrapped.__doc__ = getattr(real, "__doc__", None)
        return _wrapped

    return _check_path, _hook, _guard_unaudited_fn, rt_roots, stdlib_dynload_roots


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
    """Defense-in-depth builtins.__import__ allowlist check on top of the audit hook."""
    orig_import = builtins.__import__

    def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0:
            top = str(name or "").partition(".")[0]
            if top in _NO_IMPORT_FFI:
                raise PermissionError(_FFI_MSG)
            if top in _NO_IMPORT_SUBPROC:
                raise PermissionError(_SUBPROC_MSG)
            if top in _NO_IMPORT_GUI:
                raise PermissionError("GUI toolkit imports are disabled inside run_data_script")
            if (
                _STDLIB
                and top
                and top != "__main__"
                and top not in _STDLIB
                and top not in _SCRIPT_MODULES
            ):
                raise _disabled_import_error(str(name), top)
        return orig_import(name, globals, locals, fromlist, level)

    builtins.__import__ = _guarded_import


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
    exec(compiled, user_main.__dict__, user_main.__dict__)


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
        "`decimal`, `math`, `xml.etree.ElementTree`) plus `openpyxl`, `xlsxwriter`, "
        "`fpdf`, `pypdf`, `defusedxml`, and `dateutil`. Native C-extensions "
        "(`docx`, `pptx`, `lxml`, `PIL`, `pandas`, `numpy`, `ctypes`) are disabled: "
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
