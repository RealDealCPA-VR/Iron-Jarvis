"""Drop-in external custom script tool engine (v1.806.0).

Discovers, statically inspects (with ZERO code execution), and executes
standalone script tools from ``<home>/custom-tools/`` or added via Plug-ins
(``.py``, ``.js``, ``.mjs``, ``.ts``, ``.ps1``, ``.sh``).

Trust & safety invariants:
* **Zero code execution during inspection.** Python scripts are parsed strictly
  with :mod:`ast` (decorators ``@jarvis_tool`` / ``@tool``, type annotations ->
  JSON Schema, docstrings, literal ``TOOLS`` / ``TOOL_SPEC`` metadata); other
  runtimes use a strict JSON sidecar ``<script>.tool.json`` manifest.
* **Never widens permissions or carries secrets.** Any key matching
  :data:`kits.contract.GRANT_KEYS` or :data:`kits.contract.SECRET_KEYS` inside
  decorators, ``TOOLS``/``TOOL_SPEC``, or sidecar manifests is refused.
* **Isolated subprocess execution via :mod:`core.procs`.** User scripts NEVER
  run via ``exec()`` inside the Iron Jarvis process. Each call spawns a
  short-lived child with JSON stdin
  ``{"tool": name, "arguments": args, "workspace": str(workspace)}`` and reads
  JSON stdout ``{"ok": bool, "output": ..., "error": ...}``.
* **Scrubbed child environment.** Strips vault secrets, secret-named/shaped
  variables, ``IRONJARVIS_*``, ``IRON_PROXY_*``, and all proxy env vars.
* **Bounded & redacted.** Enforces 30 s max timeout, 64 KB output cap,
  :func:`detections.redact.mask` on outputs and errors, safe path validation
  (no traversal, symlinks, or Windows reserved device names), and strict
  ``Local only`` host-reach refusal when ``reach_hosts`` is non-empty.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from ..core import pathcase, procs
from ..detections.redact import mask as redact_mask
from ..providers import egress
from ..sandbox.native import _as_text, build_env
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult, _network_spelling
from .contract import (
    GRANT_KEYS,
    PLACES_MAX,
    RESERVED_SEGMENTS,
    SECRET_KEYS,
    _PLACE_RX,
    parse_manifest,
)

CUSTOM_TOOLS_DIR = "custom-tools"
SCRIPT_EXTENSIONS: frozenset[str] = frozenset({".py", ".js", ".mjs", ".ts", ".ps1", ".sh"})
DEFAULT_TIMEOUT_S = 30.0
MAX_TIMEOUT_S = 120.0
MAX_OUTPUT_BYTES = 64 * 1024
MAX_PREVIEW_BYTES = 16 * 1024
MAX_SCRIPT_BYTES = 256 * 1024
MAX_SIDECAR_BYTES = 64 * 1024

_TOOL_NAME_RX = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{1,63}$")
_DRIVE_SEG_RX = re.compile(r"^[A-Za-z]:$")
_URL_RX = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>]+")
_INVALID_URL_HOST = "<invalid-url>"
_DECORATOR_NAMES: frozenset[str] = frozenset({"jarvis_tool", "tool"})
#: Reserved/built-in orchestration tool names that a custom script may never claim.
RESERVED_TOOL_NAMES: frozenset[str] = frozenset(
    {"approve_plan", "exit_plan_mode", "ask_user", "plan_update"}
)
_ALLOWED_RUNTIMES_BY_SUFFIX: dict[str, frozenset[str]] = {
    ".py": frozenset({"python"}),
    ".js": frozenset({"node"}),
    ".mjs": frozenset({"node"}),
    ".ts": frozenset({"node"}),
    ".ps1": frozenset({"powershell"}),
    ".sh": frozenset({"shell", "bash", "sh"}),
}
#: Standard POSIX top-level system directories that are OS symlinks on macOS
#: (e.g. /var -> /private/var, /tmp -> /private/tmp). Never skipped on Windows.
_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})
_ALLOWED_DECORATOR_KWARGS: frozenset[str] = frozenset(
    {"name", "description", "risk", "reversibility", "reach_hosts", "timeout_s"}
)
_ALLOWED_SPEC_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "description",
        "parameters",
        "input_schema",
        "risk",
        "reversibility",
        "reach_hosts",
        "timeout_s",
        "entrypoint",
        "runtime",
        "func",
        "inject_workspace",
    }
)
_RISK_VALUES: frozenset[str] = frozenset({r.value for r in RiskClass})
_REVERSIBILITY_VALUES: frozenset[str] = frozenset({r.value for r in Reversibility})
_PROXY_ENV_KEYS: frozenset[str] = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "FTP_PROXY",
        "SOCKS_PROXY",
        "REQUESTS_CA_BUNDLE",
    }
)
_SECRET_ENV_KEY_RX = re.compile(
    r"(?i)(token|key|secret|passw|auth|credential|dsn|connection|(?:^|[_.-])pat(?:$|[_.-])|_url$)"
)

#: Lightweight runner executed ONLY inside the isolated Python child subprocess
#: (never inside the Iron Jarvis process). Loads the script module, provides
#: safe fallback ``@jarvis_tool`` / ``@tool`` decorators, calls the target
#: function (or executes stdin/stdout protocol), and writes one JSON envelope
#: to the real stdout.
_PY_CHILD_RUNNER = r"""
import asyncio
import contextlib
import importlib.util
import inspect
import io
import json
import sys
import traceback
from pathlib import Path

def _fallback_decorator(fn=None, **meta):
    def _wrap(f):
        setattr(f, "_jarvis_tool_meta", dict(meta))
        return f
    return _wrap(fn) if fn is not None else _wrap

def _emit(real_out, payload):
    real_out.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    real_out.flush()

def _concise_traceback(exc, script_path):
    frames = traceback.extract_tb(exc.__traceback__) or []
    script_str = str(script_path)
    script_frames = [f for f in frames if Path(f.filename).resolve() == script_path] if frames else []
    selected = script_frames[-5:] if script_frames else frames[-5:]
    lines = [f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in selected]
    lineno = script_frames[-1].lineno if script_frames else (frames[-1].lineno if frames else None)
    return "\n".join(lines), lineno

def main():
    real_out = sys.stdout
    script_path = Path(sys.argv[1]).resolve()
    func_name = sys.argv[2] if len(sys.argv) > 2 else ""
    try:
        raw_in = sys.stdin.read()
        req = json.loads(raw_in) if raw_in.strip() else {}
    except Exception as exc:
        _emit(real_out, {"ok": False, "error": f"invalid request payload: {exc}"})
        return 1

    tool_name = str(req.get("tool") or func_name or "")
    arguments = req.get("arguments")
    if not isinstance(arguments, dict):
        arguments = {}
    workspace = str(req.get("workspace") or "")
    inject_workspace = req.get("inject_workspace", True) is not False

    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured):
            spec = importlib.util.spec_from_file_location("ij_custom_script", str(script_path))
            if spec is None or spec.loader is None:
                raise RuntimeError("could not load script module")
            mod = importlib.util.module_from_spec(spec)
            mod.__dict__.setdefault("jarvis_tool", _fallback_decorator)
            mod.__dict__.setdefault("tool", _fallback_decorator)
            sys.path.insert(0, str(script_path.parent))
            spec.loader.exec_module(mod)

            target_name = func_name or tool_name
            fn = getattr(mod, target_name, None)
            if not callable(fn):
                for _k, _v in mod.__dict__.items():
                    meta = getattr(_v, "_jarvis_tool_meta", None)
                    if callable(_v) and isinstance(meta, dict) and meta.get("name") == tool_name:
                        fn = _v
                        break
            if not callable(fn):
                raise LookupError(f"callable '{target_name}' was not found in {script_path.name}")

            sig = inspect.signature(fn)
            call_kwargs = dict(arguments)
            if inject_workspace and "workspace" in sig.parameters:
                call_kwargs["workspace"] = workspace
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if not has_varkw:
                call_kwargs = {k: v for k, v in call_kwargs.items() if k in sig.parameters}

            res = fn(**call_kwargs)
            if inspect.isawaitable(res):
                res = asyncio.run(res)
    except Exception as exc:
        tb_text, lineno = _concise_traceback(exc, script_path)
        loc = f" (at {script_path.name}:{lineno})" if lineno is not None else ""
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}{loc}"}
        if tb_text:
            payload["traceback"] = tb_text
        printed = captured.getvalue()
        if printed:
            payload["stdout"] = printed
        _emit(real_out, payload)
        return 1

    printed = captured.getvalue()
    if isinstance(res, dict) and isinstance(res.get("ok"), bool):
        out_payload = dict(res)
        if printed and "stdout" not in out_payload:
            out_payload["stdout"] = printed
        _emit(real_out, out_payload)
        return 0 if out_payload["ok"] else 1
    out_payload = {"ok": True, "output": res}
    if printed:
        out_payload["stdout"] = printed
    _emit(real_out, out_payload)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""


class ScriptToolError(ValueError):
    """Raised when a custom script tool fails static validation or safety checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def jarvis_tool(
    fn: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    risk: str | None = None,
    reversibility: str | None = None,
    reach_hosts: list[str] | tuple[str, ...] | None = None,
    timeout_s: float | None = None,
) -> Any:
    """Pure metadata decorator for Python custom script tools (zero side effects)."""
    meta = {
        k: v
        for k, v in {
            "name": name,
            "description": description,
            "risk": risk,
            "reversibility": reversibility,
            "reach_hosts": list(reach_hosts) if reach_hosts is not None else None,
            "timeout_s": timeout_s,
        }.items()
        if v is not None
    }

    def _decorate(target: Callable[..., Any]) -> Callable[..., Any]:
        setattr(target, "_jarvis_tool_meta", meta)
        return target

    return _decorate(fn) if fn is not None else _decorate


tool = jarvis_tool


def custom_tools_dir(home: Path | str) -> Path:
    return Path(home) / CUSTOM_TOOLS_DIR


def _norm_key(key: str) -> str:
    return str(key or "").strip().lower().replace("-", "_")


def _safe_tool_name(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"t_{cleaned}" if cleaned else "t_script"
    cleaned = cleaned[:64]
    if len(cleaned) < 2:
        cleaned += "0"
    return cleaned


def _check_forbidden_keys(obj: Any, where: str = "") -> list[str]:
    """Recursively reject GRANT_KEYS and SECRET_KEYS from any metadata object."""
    refusals: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            kstr = str(key)
            norm = _norm_key(kstr)
            loc = f"{where}.{kstr}" if where else kstr
            if norm in GRANT_KEYS:
                refusals.append(
                    f"grants_refused at '{loc}': script tools cannot widen permissions or auto-approve."
                )
            elif norm in SECRET_KEYS:
                refusals.append(
                    f"secret_refused at '{loc}': script tools cannot embed credentials or secrets."
                )
            refusals.extend(_check_forbidden_keys(value, loc))
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            refusals.extend(_check_forbidden_keys(item, f"{where}[{idx}]"))
    return refusals


def _validate_reach_hosts(raw: Any) -> tuple[list[str], list[str]]:
    if raw is None:
        return [], []
    if not isinstance(raw, (list, tuple)):
        return [], ["bad_place: reach_hosts must be a list of exact host names."]
    if len(raw) > PLACES_MAX:
        return [], [f"too_long: reach_hosts exceeds limit of {PLACES_MAX} hosts."]
    hosts: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            errors.append("bad_place: each host in reach_hosts must be text.")
            continue
        h = item.strip().lower()
        if not h or "*" in h or not _PLACE_RX.fullmatch(h):
            errors.append(
                f"bad_place: '{item}' is not a valid lower-case host name (no wildcards, scheme, or port)."
            )
            continue
        if h not in seen:
            seen.add(h)
            hosts.append(h)
    return hosts, errors


def is_unsafe_path_spelling(raw: str) -> str:
    """Text-only path safety check (ZERO filesystem calls / zero ``os.stat``).

    Refuses NUL bytes, UNC/SMB/device prefixes (``\\\\``, ``//``, ``\\\\?\\``,
    ``\\\\.\\``, ``\\??\\``), leading-backslash root-relative paths
    (``\\Windows\\...``), Windows drive-relative paths (``C:foo.py``), Windows
    drive-letter paths on POSIX, slash-rooted paths without a drive on Windows,
    parent traversal (``..``), NTFS alternate data streams (``:`` in non-drive
    segments), trailing spaces/dots, and Windows reserved device names
    (``con``, ``nul``, ``prn``, ``aux``, ``com1..9``, ``lpt1..9`` even with
    extensions or spaces). Returns refusal reason or ``""``.
    """
    text = str(raw or "")
    if not text.strip():
        return "Path is required."
    if "\x00" in text:
        return "Path cannot contain NUL bytes."
    trimmed = text.strip()
    norm_bs = trimmed.replace("/", "\\")
    if _network_spelling(trimmed) or norm_bs.startswith("\\\\") or norm_bs.startswith("\\??\\"):
        return "Network share (UNC/SMB) and device paths are refused."
    if trimmed.startswith("\\"):
        return "Leading-backslash root-relative paths are refused."
    if os.name == "nt" and trimmed.startswith("/"):
        return "Root-relative paths without a drive letter are refused on Windows."
    if (
        trimmed == "~"
        or trimmed.startswith(("~/", "~\\"))
        or bool(re.match(r"^~[^/\\]+(?:[/\\]|$)", trimmed))
    ):
        return "Tilde home-directory paths ('~') are refused."
    if len(trimmed) >= 2 and trimmed[0].isalpha() and trimmed[1] == ":":
        if os.name != "nt":
            return "Windows drive-letter paths are not valid on POSIX."
        if len(trimmed) < 3 or trimmed[2] not in ("\\", "/"):
            return "Drive-relative paths without a separator are refused."
    parts = [seg for seg in norm_bs.split("\\") if seg != ""]
    for idx, seg in enumerate(parts):
        if idx == 0 and _DRIVE_SEG_RX.fullmatch(seg):
            continue
        if seg == ".":
            continue
        if seg == "..":
            return "Path cannot contain parent-directory traversal ('..')."
        if ":" in seg:
            return f"Path segment '{seg}' contains a disallowed colon (alternate data stream)."
        if seg != seg.rstrip(" ."):
            return f"Path segment '{seg}' cannot end with a space or dot."
        cleaned = seg.rstrip(" .")
        base = cleaned.split(".", 1)[0].strip().lower()
        if base in RESERVED_SEGMENTS:
            return f"Path uses reserved Windows device name '{seg}'."
    return ""


from ..core.safe_paths import has_link_or_junction_ancestor, is_link_or_junction


def validate_script_path(path: Path | str, *, root: Path | None = None) -> Path:
    """Validate that *path* is a safe, regular, non-symlink/non-junction script file."""
    raw = str(path or "").strip()
    why = is_unsafe_path_spelling(raw)
    if why:
        raise ScriptToolError("bad_path", why)
    p = Path(raw).expanduser()
    if root is not None:
        if has_link_or_junction_ancestor(p, stop_at=root):
            raise ScriptToolError("symlink_refused", "Symbolic links and junctions are refused for script tools.")
    elif has_link_or_junction_ancestor(p):
        raise ScriptToolError("symlink_refused", "Symbolic links and junctions are refused for script tools.")
    if not p.exists() or not p.is_file():
        raise ScriptToolError("not_found", f"Script file '{p.name}' was not found.")
    if p.suffix.lower() not in SCRIPT_EXTENSIONS:
        raise ScriptToolError("unsupported_extension", f"Unsupported script extension '{p.suffix}'.")
    resolved = p.resolve()
    if root is not None:
        root_resolved = Path(root).resolve()
        if not pathcase.within(resolved, root_resolved):
            raise ScriptToolError("path_traversal", "Script path escapes its allowed root folder.")
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise ScriptToolError("unreadable", f"Could not inspect script file: {exc}") from exc
    if size > MAX_SCRIPT_BYTES:
        raise ScriptToolError("too_large", f"Script exceeds maximum size ({MAX_SCRIPT_BYTES} bytes).")
    return resolved


def _runtime_for_suffix(suffix: str) -> str:
    low = suffix.lower()
    if low == ".py":
        return "python"
    if low in (".js", ".mjs", ".ts"):
        return "node"
    if low == ".ps1":
        return "powershell"
    return "shell"


def _sidecar_path_for(script_path: Path) -> Path | None:
    """Locate ``<stem>.tool.json`` or ``<name>.tool.json`` next to *script_path*."""
    candidates = (
        script_path.with_suffix(".tool.json"),
        script_path.parent / f"{script_path.name}.tool.json",
    )
    for cand in candidates:
        if cand.exists() or cand.is_symlink():
            return cand
    return None


def _flatten_bitor(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_bitor(node.left) + _flatten_bitor(node.right)
    return [node]


def _union_schemas(elts: list[ast.expr]) -> tuple[dict[str, Any], bool]:
    non_null_schemas: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    is_opt = False
    for e in elts:
        if isinstance(e, ast.Constant) and e.value is None:
            is_opt = True
            continue
        if isinstance(e, ast.Name) and e.id == "None":
            is_opt = True
            continue
        s, sub_opt = _annotation_to_schema(e)
        if sub_opt:
            is_opt = True
        if s.get("type") == "null":
            is_opt = True
            continue
        key = json.dumps(s, sort_keys=True)
        if key not in seen_keys:
            seen_keys.add(key)
            non_null_schemas.append(s)
    if not non_null_schemas:
        return {"type": "string"}, True
    if len(non_null_schemas) == 1:
        return non_null_schemas[0], is_opt
    return {"anyOf": non_null_schemas}, is_opt


def _parse_docstring_arg_docs(docstring: str) -> dict[str, str]:
    """Extract parameter descriptions from Google-style ``Args:`` or Sphinx ``:param x:`` docstrings."""
    if not docstring:
        return {}
    out: dict[str, str] = {}
    lines = docstring.splitlines()

    # 1. Sphinx style: ``:param name: description``
    for line in lines:
        m = re.match(r"^\s*:param\s+(?:[A-Za-z0-9_.,\[\]\s]+\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*$", line)
        if m:
            out[m.group(1)] = " ".join(m.group(2).split())[:240]

    # 2. Google / NumPy style ``Args:`` / ``Arguments:`` / ``Parameters:`` section
    in_args = False
    section_indent = 0
    current_param: str | None = None
    current_parts: list[str] = []

    def _flush() -> None:
        nonlocal current_param, current_parts
        if current_param and current_parts:
            text = " ".join(" ".join(current_parts).split())[:240]
            if text and current_param not in out:
                out[current_param] = text
        current_param = None
        current_parts = []

    for line in lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if not in_args:
            if re.fullmatch(r"(Args|Arguments|Parameters)\s*:", stripped, re.IGNORECASE):
                in_args = True
                section_indent = indent
            continue
        if not stripped:
            _flush()
            continue
        # Stop when a new top-level section begins (e.g. ``Returns:``, ``Raises:``).
        if indent <= section_indent and re.match(r"^[A-Za-z][A-Za-z0-9 _-]*:\s*$", stripped):
            _flush()
            in_args = False
            continue
        m_param = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s*\([^)]*\))?\s*:\s*(.*)$", stripped)
        if m_param and (current_param is None or indent <= section_indent + 4):
            _flush()
            current_param = m_param.group(1)
            if m_param.group(2).strip():
                current_parts.append(m_param.group(2).strip())
        elif current_param is not None:
            current_parts.append(stripped)
    _flush()
    return out


def _annotation_to_schema(node: ast.expr | None) -> tuple[dict[str, Any], bool]:
    """Convert a Python AST type annotation node into ``(json_schema, is_optional)``."""
    if node is None:
        return {"type": "string"}, False
    if isinstance(node, ast.Constant):
        if node.value is None:
            return {"type": "null"}, True
        if isinstance(node.value, str):
            # Forward reference / string annotation: parse statically.
            try:
                inner = ast.parse(node.value, mode="eval").body
                return _annotation_to_schema(inner)
            except SyntaxError:
                return {"type": "string"}, False
        return {"type": "string"}, False
    if isinstance(node, ast.Name):
        ident = node.id
        mapping: dict[str, dict[str, Any]] = {
            "str": {"type": "string"},
            "int": {"type": "integer"},
            "float": {"type": "number"},
            "bool": {"type": "boolean"},
            "list": {"type": "array"},
            "List": {"type": "array"},
            "tuple": {"type": "array"},
            "Tuple": {"type": "array"},
            "set": {"type": "array"},
            "Sequence": {"type": "array"},
            "dict": {"type": "object"},
            "Dict": {"type": "object"},
            "Mapping": {"type": "object"},
            "Path": {"type": "string"},
            "Any": {},
        }
        return dict(mapping.get(ident, {"type": "string"})), False
    if isinstance(node, ast.Attribute):
        return _annotation_to_schema(ast.Name(id=node.attr))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        # PEP 604 union: ``T | None``, ``str | int``, ``str | int | None``
        return _union_schemas(_flatten_bitor(node))
    if isinstance(node, ast.Subscript):
        base_name = ""
        if isinstance(node.value, ast.Name):
            base_name = node.value.id
        elif isinstance(node.value, ast.Attribute):
            base_name = node.value.attr
        slc = node.slice
        elts = list(slc.elts) if isinstance(slc, ast.Tuple) else [slc]
        if base_name == "Optional":
            inner_s, _ = _annotation_to_schema(elts[0] if elts else None)
            return inner_s, True
        if base_name == "Union":
            return _union_schemas(elts)
        if base_name == "Literal":
            values: list[Any] = []
            for e in elts:
                try:
                    values.append(ast.literal_eval(e))
                except (ValueError, SyntaxError):
                    pass
            if values:
                first = values[0]
                if isinstance(first, bool):
                    t = "boolean"
                elif isinstance(first, int):
                    t = "integer"
                elif isinstance(first, float):
                    t = "number"
                else:
                    t = "string"
                return {"type": t, "enum": values}, False
            return {"type": "string"}, False
        if base_name == "Annotated" and elts:
            inner_s, is_opt = _annotation_to_schema(elts[0])
            if len(elts) >= 2 and isinstance(elts[1], ast.Constant) and isinstance(elts[1].value, str):
                inner_s = {**inner_s, "description": elts[1].value[:240]}
            return inner_s, is_opt
        if base_name in ("list", "List", "Sequence", "Iterable", "set", "Set", "tuple", "Tuple"):
            schema: dict[str, Any] = {"type": "array"}
            if elts:
                item_s, _ = _annotation_to_schema(elts[0])
                if item_s:
                    schema["items"] = item_s
            return schema, False
        if base_name in ("dict", "Dict", "Mapping"):
            return {"type": "object"}, False
    return {"type": "string"}, False


def _match_tool_decorator(dec: ast.expr) -> tuple[bool, list[ast.expr], list[ast.keyword]]:
    """Return ``(matched, pos_args, kwargs)`` if *dec* is ``@jarvis_tool`` / ``@tool``."""
    if isinstance(dec, ast.Name) and dec.id in _DECORATOR_NAMES:
        return True, [], []
    if isinstance(dec, ast.Attribute) and dec.attr in _DECORATOR_NAMES:
        return True, [], []
    if isinstance(dec, ast.Call):
        func = dec.func
        if (isinstance(func, ast.Name) and func.id in _DECORATOR_NAMES) or (
            isinstance(func, ast.Attribute) and func.attr in _DECORATOR_NAMES
        ):
            return True, list(dec.args or []), list(dec.keywords or [])
    return False, [], []


def _fn_to_input_schema(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    args_node = fn.args
    pos_args = list(args_node.posonlyargs) + list(args_node.args)
    defaults = list(args_node.defaults)
    num_required_pos = len(pos_args) - len(defaults)
    arg_docs = _parse_docstring_arg_docs(ast.get_docstring(fn) or "")

    properties: dict[str, Any] = {}
    required: list[str] = []

    for idx, arg in enumerate(pos_args):
        aname = arg.arg
        if aname in ("self", "cls", "workspace"):
            continue
        schema, is_opt = _annotation_to_schema(arg.annotation)
        if aname in arg_docs and "description" not in schema:
            schema["description"] = arg_docs[aname]
        has_default = idx >= num_required_pos
        if has_default:
            default_node = defaults[idx - num_required_pos]
            try:
                dval = ast.literal_eval(default_node)
                if dval is not None and isinstance(dval, (str, int, float, bool, list, dict)):
                    schema["default"] = dval
            except (ValueError, SyntaxError):
                pass
        elif not is_opt:
            required.append(aname)
        properties[aname] = schema

    for kw_arg, kw_def in zip(args_node.kwonlyargs, args_node.kw_defaults):
        aname = kw_arg.arg
        if aname == "workspace":
            continue
        schema, is_opt = _annotation_to_schema(kw_arg.annotation)
        if aname in arg_docs and "description" not in schema:
            schema["description"] = arg_docs[aname]
        if kw_def is not None:
            try:
                dval = ast.literal_eval(kw_def)
                if dval is not None and isinstance(dval, (str, int, float, bool, list, dict)):
                    schema["default"] = dval
            except (ValueError, SyntaxError):
                pass
        elif not is_opt:
            required.append(aname)
        properties[aname] = schema

    return {"type": "object", "properties": properties, "required": required}


def _normalize_input_schema(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"type": "object", "properties": {}, "required": []}
    props = raw.get("properties")
    req = raw.get("required")
    out: dict[str, Any] = {
        "type": "object",
        "properties": dict(props) if isinstance(props, dict) else {},
    }
    if isinstance(req, list):
        out["required"] = [str(r) for r in req if isinstance(r, str) and r]
    else:
        out["required"] = []
    return out


def _coerce_timeout(raw: Any) -> float:
    if raw is None:
        return DEFAULT_TIMEOUT_S
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return max(1.0, min(val, MAX_TIMEOUT_S))


def _coerce_risk_and_rev(risk_raw: Any, rev_raw: Any) -> tuple[RiskClass, Reversibility, list[str]]:
    """Fail-safe default: ``RiskClass.EXTERNAL_COMMIT`` and ``Reversibility.REVERSIBLE``.

    Only explicitly pure read-only tools (``risk == "read"`` AND
    ``reversibility == "readonly"``) downgrade to ``RiskClass.READ`` and
    ``Reversibility.READONLY``.
    """
    errors: list[str] = []
    risk_s = str(risk_raw or "").strip().lower()
    rev_s = str(rev_raw or "").strip().lower()
    if risk_s and risk_s not in _RISK_VALUES:
        errors.append(f"unknown_value: unsupported risk '{risk_raw}'.")
    if rev_s and rev_s not in _REVERSIBILITY_VALUES:
        errors.append(f"unknown_value: unsupported reversibility '{rev_raw}'.")
    if risk_s == RiskClass.READ.value and rev_s == Reversibility.READONLY.value:
        return RiskClass.READ, Reversibility.READONLY, errors
    rev = Reversibility.IRREVERSIBLE if rev_s == Reversibility.IRREVERSIBLE.value else Reversibility.REVERSIBLE
    return RiskClass.EXTERNAL_COMMIT, rev, errors


def _reserved_tool_name_error(raw_name: str) -> str:
    low = str(raw_name or "").strip().lower()
    if low.startswith("mcp__"):
        return f"reserved_name: custom script tool '{raw_name}' cannot use the 'mcp__' extension prefix."
    if low in RESERVED_TOOL_NAMES:
        return f"reserved_name: custom script tool '{raw_name}' is a reserved built-in name."
    return ""


def _validate_tool_entry(
    entry: dict[str, Any],
    *,
    where: str,
    script_path: Path,
    default_runtime: str,
    default_func: str = "",
) -> tuple[dict[str, Any] | None, list[str]]:
    refusals = _check_forbidden_keys(entry, where)
    for k in entry:
        if k not in _ALLOWED_SPEC_KEYS and _norm_key(k) not in (GRANT_KEYS | SECRET_KEYS):
            refusals.append(f"unknown_key at '{where}.{k}': unrecognized metadata key.")
    raw_name = str(entry.get("name") or default_func or "").strip()
    if not raw_name or not _TOOL_NAME_RX.fullmatch(raw_name):
        refusals.append(
            f"bad_name at '{where}': tool name '{raw_name}' must be 2-64 letters, digits, '_' or '-' starting with a letter."
        )
    else:
        res_err = _reserved_tool_name_error(raw_name)
        if res_err:
            refusals.append(f"{res_err} (at '{where}')")
    runtime_val = str(entry.get("runtime") or default_runtime).strip().lower()
    allowed_runtimes = _ALLOWED_RUNTIMES_BY_SUFFIX.get(script_path.suffix.lower(), frozenset())
    if runtime_val not in allowed_runtimes:
        refusals.append(
            f"runtime_mismatch at '{where}': runtime '{runtime_val}' is not allowed for '{script_path.suffix}' scripts."
        )
    hosts, host_errs = _validate_reach_hosts(entry.get("reach_hosts"))
    refusals.extend(host_errs)
    risk_cls, rev, rr_errs = _coerce_risk_and_rev(entry.get("risk"), entry.get("reversibility"))
    refusals.extend(rr_errs)
    if refusals:
        return None, refusals

    schema = _normalize_input_schema(entry.get("input_schema") or entry.get("parameters"))
    desc = " ".join(str(entry.get("description") or f"Custom script tool {raw_name}").split())[:400]
    timeout_s = _coerce_timeout(entry.get("timeout_s"))
    inject_ws = entry.get("inject_workspace", True) is not False
    spec_warnings: list[str] = []
    if str(entry.get("risk") or "").strip().lower() == RiskClass.READ.value and (
        str(entry.get("reversibility") or "").strip().lower() != Reversibility.READONLY.value
    ):
        spec_warnings.append(
            f"Tool '{raw_name}' declared risk='read' without reversibility='readonly', so it stays ask-first (external_commit). "
            "Set reversibility='readonly' too if this tool only reads data."
        )
    return {
        "name": raw_name,
        "id": _safe_tool_name(raw_name),
        "description": desc,
        "input_schema": schema,
        "risk_class": risk_cls.value,
        "reversibility": rev.value,
        "reach_hosts": hosts,
        "timeout_s": timeout_s,
        "func_name": str(entry.get("func") or default_func or ""),
        "runtime": runtime_val,
        "script_path": str(script_path),
        "inject_workspace": inject_ws,
        "warnings": spec_warnings,
    }, []


def inspect_sidecar_manifest(
    script_path: Path,
    *,
    root: Path | None = None,
) -> tuple[list[dict[str, Any]], list[str], Path | None]:
    """Read and strictly validate ``<script>.tool.json`` if present beside *script_path*."""
    sidecar = _sidecar_path_for(script_path)
    if sidecar is None:
        return [], [], None
    if is_link_or_junction(sidecar):
        return [], ["symlink_refused: sidecar manifest cannot be a symbolic link or junction."], sidecar
    if root is not None and not pathcase.within(sidecar.resolve(), Path(root).resolve()):
        return [], ["path_traversal: sidecar manifest escapes allowed root."], sidecar
    try:
        raw = sidecar.read_bytes()
    except OSError as exc:
        return [], [f"unreadable: could not read sidecar manifest ({type(exc).__name__})."], sidecar
    if len(raw) > MAX_SIDECAR_BYTES:
        return [], [f"too_large: sidecar manifest exceeds {MAX_SIDECAR_BYTES} bytes."], sidecar
    parsed, parse_refusals = parse_manifest(raw)
    if parse_refusals or not isinstance(parsed, dict):
        codes = ", ".join(r.code for r in parse_refusals) or "not_an_object"
        return [], [f"invalid_sidecar: {codes}"], sidecar

    refusals = _check_forbidden_keys(parsed, "sidecar")
    top_hosts, host_errs = _validate_reach_hosts(parsed.get("reach_hosts"))
    refusals.extend(host_errs)
    top_runtime = str(parsed.get("runtime") or _runtime_for_suffix(script_path.suffix)).strip().lower()
    allowed_runtimes = _ALLOWED_RUNTIMES_BY_SUFFIX.get(script_path.suffix.lower(), frozenset())
    if top_runtime not in allowed_runtimes:
        refusals.append(
            f"runtime_mismatch at 'sidecar.runtime': runtime '{top_runtime}' is not allowed for '{script_path.suffix}' scripts."
        )
    if refusals:
        return [], refusals, sidecar

    default_runtime = top_runtime
    raw_items: list[Any]
    if "tools" in parsed:
        if not isinstance(parsed["tools"], list) or not parsed["tools"]:
            return [], ["empty: sidecar 'tools' must be a non-empty list."], sidecar
        raw_items = parsed["tools"]
    else:
        raw_items = [parsed]

    specs: list[dict[str, Any]] = []
    all_refusals: list[str] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            all_refusals.append(f"wrong_type at 'tools[{idx}]': tool entry must be an object.")
            continue
        merged = dict(item)
        if top_hosts and "reach_hosts" not in merged:
            merged["reach_hosts"] = list(top_hosts)
        if "inject_workspace" in parsed and "inject_workspace" not in merged:
            merged["inject_workspace"] = bool(parsed["inject_workspace"])
        spec, errs = _validate_tool_entry(
            merged,
            where=f"sidecar.tools[{idx}]",
            script_path=script_path,
            default_runtime=default_runtime,
        )
        all_refusals.extend(errs)
        if spec is not None:
            specs.append(spec)
    return specs, all_refusals, sidecar


def inspect_python_script_ast(
    path: Path,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Static Python AST inspector — executes ZERO user code."""
    resolved = validate_script_path(path, root=root)
    raw = resolved.read_bytes()
    fingerprint = "sha256:" + hashlib.sha256(raw).hexdigest()
    source = raw.decode("utf-8", errors="replace")

    refusals: list[str] = []
    warnings: list[str] = []
    tools: list[dict[str, Any]] = []

    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        return {
            "ok": False,
            "path": str(resolved),
            "runtime": "python",
            "fingerprint": fingerprint,
            "tools": [],
            "reach_hosts": [],
            "refusals": [f"syntax_error: Python syntax error on line {exc.lineno}: {exc.msg}"],
            "warnings": [],
            "has_sidecar": False,
            "sidecar_path": None,
        }

    # 1. Inspect ALL top-level @jarvis_tool / @tool decorated functions (never stop at first!).
    seen_names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        matched_decs: list[tuple[list[ast.expr], list[ast.keyword]]] = []
        for dec in node.decorator_list:
            matched, pos_args, kws = _match_tool_decorator(dec)
            if matched:
                matched_decs.append((pos_args, kws))
        if not matched_decs:
            continue

        meta: dict[str, Any] = {}
        dec_refusals: list[str] = []
        if len(matched_decs) > 1:
            dec_refusals.append(
                f"duplicate_decorator at '{node.name}': stacked @jarvis_tool/@tool decorators are refused."
            )
        for pos_args, kws in matched_decs:
            if pos_args:
                dec_refusals.append(
                    f"unsupported_args at '{node.name}': positional arguments in tool decorator are refused; use keyword arguments."
                )
            for kw in kws:
                if kw.arg is None:
                    dec_refusals.append(
                        f"unsupported_kwargs at '{node.name}': **kwargs unpacking in tool decorator is not allowed."
                    )
                    continue
                norm = _norm_key(kw.arg)
                if norm in GRANT_KEYS:
                    dec_refusals.append(
                        f"grants_refused at '{node.name}.{kw.arg}': script tools cannot widen permissions or auto-approve."
                    )
                    continue
                if norm in SECRET_KEYS:
                    dec_refusals.append(
                        f"secret_refused at '{node.name}.{kw.arg}': script tools cannot embed credentials or secrets."
                    )
                    continue
                if kw.arg not in _ALLOWED_DECORATOR_KWARGS:
                    dec_refusals.append(
                        f"unknown_key at '{node.name}.{kw.arg}': unrecognized decorator option."
                    )
                    continue
                try:
                    val = ast.literal_eval(kw.value)
                except (ValueError, SyntaxError):
                    dec_refusals.append(
                        f"non_literal at '{node.name}.{kw.arg}': decorator arguments must be static literals."
                    )
                    continue
                dec_refusals.extend(_check_forbidden_keys(val, f"{node.name}.{kw.arg}"))
                meta[kw.arg] = val

        if dec_refusals:
            refusals.extend(dec_refusals)
            continue

        doc = ast.get_docstring(node) or ""
        entry = {
            "name": meta.get("name") or node.name,
            "description": meta.get("description") or doc or f"Custom script tool {node.name}",
            "input_schema": _fn_to_input_schema(node),
            "risk": meta.get("risk"),
            "reversibility": meta.get("reversibility"),
            "reach_hosts": meta.get("reach_hosts"),
            "timeout_s": meta.get("timeout_s"),
            "func": node.name,
            "runtime": "python",
        }
        spec, errs = _validate_tool_entry(
            entry,
            where=f"function.{node.name}",
            script_path=resolved,
            default_runtime="python",
            default_func=node.name,
        )
        refusals.extend(errs)
        if spec is not None and spec["name"] not in seen_names:
            seen_names.add(spec["name"])
            warnings.extend(spec.get("warnings") or [])
            tools.append(spec)

    # 2. Inspect top-level TOOLS / TOOL_SPEC literal metadata.
    top_funcs = {
        n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for node in tree.body:
        target_name = ""
        val_node: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            val_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target_name = node.target.id
            val_node = node.value
        if target_name not in ("TOOLS", "TOOL_SPEC") or val_node is None:
            continue
        try:
            literal = ast.literal_eval(val_node)
        except (ValueError, SyntaxError):
            refusals.append(
                f"non_literal at '{target_name}': module metadata must be a static literal dict or list."
            )
            continue
        refusals.extend(_check_forbidden_keys(literal, target_name))
        items = literal if isinstance(literal, list) else ([literal] if isinstance(literal, dict) else [])
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                refusals.append(f"wrong_type at '{target_name}[{idx}]': entry must be a dict.")
                continue
            cand_func = str(item.get("func") or item.get("name") or "")
            spec, errs = _validate_tool_entry(
                item,
                where=f"{target_name}[{idx}]",
                script_path=resolved,
                default_runtime="python",
                default_func=cand_func if cand_func in top_funcs else "",
            )
            refusals.extend(errs)
            if spec is not None and spec["name"] not in seen_names:
                seen_names.add(spec["name"])
                tools.append(spec)

    # 3. Also inspect optional sidecar <script>.tool.json.
    sidecar_tools, sidecar_refusals, sidecar_path = inspect_sidecar_manifest(resolved, root=root)
    refusals.extend(sidecar_refusals)
    for spec in sidecar_tools:
        if spec["name"] not in seen_names:
            seen_names.add(spec["name"])
            warnings.extend(spec.get("warnings") or [])
            tools.append(spec)

    all_hosts = sorted({h for t in tools for h in (t.get("reach_hosts") or [])})
    return {
        "ok": len(refusals) == 0 and len(tools) > 0,
        "path": str(resolved),
        "runtime": "python",
        "fingerprint": fingerprint,
        "tools": tools if not refusals else [],
        "reach_hosts": all_hosts if not refusals else [],
        "refusals": refusals,
        "warnings": warnings if not refusals else [],
        "has_sidecar": sidecar_path is not None,
        "sidecar_path": str(sidecar_path) if sidecar_path is not None else None,
    }


def inspect_script(path: Path | str, *, root: Path | None = None) -> dict[str, Any]:
    """Unified zero-execution static inspector for Python and sidecar-backed scripts."""
    try:
        resolved = validate_script_path(path, root=root)
    except ScriptToolError as exc:
        return {
            "ok": False,
            "path": str(path),
            "runtime": _runtime_for_suffix(Path(str(path)).suffix),
            "fingerprint": "",
            "tools": [],
            "reach_hosts": [],
            "refusals": [f"{exc.code}: {exc.message}"],
            "warnings": [],
            "has_sidecar": False,
            "sidecar_path": None,
        }

    if resolved.suffix.lower() == ".py":
        return inspect_python_script_ast(resolved, root=root)

    raw = resolved.read_bytes()
    fingerprint = "sha256:" + hashlib.sha256(raw).hexdigest()
    runtime = _runtime_for_suffix(resolved.suffix)
    sidecar_tools, sidecar_refusals, sidecar_path = inspect_sidecar_manifest(resolved, root=root)
    all_hosts = sorted({h for t in sidecar_tools for h in (t.get("reach_hosts") or [])})
    sidecar_warnings = [w for t in sidecar_tools for w in (t.get("warnings") or [])]
    return {
        "ok": len(sidecar_refusals) == 0 and len(sidecar_tools) > 0,
        "path": str(resolved),
        "runtime": runtime,
        "fingerprint": fingerprint,
        "tools": sidecar_tools if not sidecar_refusals else [],
        "reach_hosts": all_hosts if not sidecar_refusals else [],
        "refusals": sidecar_refusals,
        "warnings": sidecar_warnings if not sidecar_refusals else [],
        "has_sidecar": sidecar_path is not None,
        "sidecar_path": str(sidecar_path) if sidecar_path is not None else None,
    }


def build_script_env(
    base_env: dict[str, str] | None = None,
    *,
    secret_values: list[str] | tuple[str, ...] = (),
) -> dict[str, str]:
    """Build a scrubbed child environment for custom script execution.

    Starts from :func:`sandbox.native.build_env`, then explicitly strips all
    proxy variables, ``IRON_PROXY_*``, ``IRONJARVIS_*``, secret-named keys,
    and any variable whose value contains a known vault secret.
    """
    env = build_env(base_env)
    secret_needles = [str(s) for s in secret_values if isinstance(s, str) and len(s) >= 4]
    cleaned: dict[str, str] = {}
    for k, v in env.items():
        ku = str(k).upper()
        if ku in _PROXY_ENV_KEYS or ku.startswith("IRON_PROXY_") or ku.startswith("IRONJARVIS_"):
            continue
        if _SECRET_ENV_KEY_RX.search(ku):
            continue
        vstr = str(v)
        if secret_needles and any(needle in vstr for needle in secret_needles):
            continue
        cleaned[str(k)] = vstr
    cleaned["PYTHONIOENCODING"] = "utf-8"
    cleaned["PYTHONDONTWRITEBYTECODE"] = "1"
    return cleaned


def _extract_arg_hosts(args: dict[str, Any] | None) -> list[str]:
    if not isinstance(args, dict):
        return []
    hosts: list[str] = []

    from .reach import _NETWORK_URL_SCHEMES

    def _walk(val: Any) -> None:
        if isinstance(val, str):
            for match in _URL_RX.findall(val):
                raw_scheme = match.split("://", 1)[0].lower()
                if raw_scheme not in _NETWORK_URL_SCHEMES and raw_scheme != "file":
                    continue
                try:
                    parsed = urlparse(match)
                    scheme = (parsed.scheme or raw_scheme).lower()
                    h = parsed.hostname
                except ValueError:
                    hosts.append(_INVALID_URL_HOST)
                    continue
                if h:
                    if scheme == "file" and h.lower() == "localhost":
                        continue
                    hosts.append(h.lower())
                elif scheme != "file":
                    hosts.append(_INVALID_URL_HOST)
        elif isinstance(val, dict):
            for item in val.values():
                _walk(item)
        elif isinstance(val, (list, tuple)):
            for item in val:
                _walk(item)

    _walk(args)
    return hosts


def _truncate_utf8(text: str, limit_bytes: int = MAX_OUTPUT_BYTES) -> str:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit_bytes:
        return text
    marker = "\n... [output truncated at 64 KB]"
    keep = max(0, limit_bytes - len(marker.encode("utf-8")))
    clipped = encoded[:keep].decode("utf-8", errors="ignore")
    return clipped + marker


def _is_windows_store_python_stub(path_str: str) -> bool:
    """True if *path_str* points at the broken Windows Store App Execution Alias stub."""
    norm = str(path_str or "").strip().replace("/", "\\").lower()
    if not norm:
        return False
    return "\\windowsapps\\python" in norm or norm.endswith("\\windowsapps\\python.exe") or norm.endswith("\\windowsapps\\python3.exe")


def _find_non_stub_on_path(names: tuple[str, ...]) -> str | None:
    saw_stub = False
    for name in names:
        cand = shutil.which(name)
        if cand:
            if not _is_windows_store_python_stub(cand):
                return cand
            saw_stub = True
    if not saw_stub:
        return None
    # The first PATH match was a WindowsApps stub; scan remaining PATH entries.
    raw_path = os.environ.get("PATH") or ""
    exts = (".exe", ".cmd", "") if os.name == "nt" else ("",)
    for folder in raw_path.split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or "windowsapps" in folder.replace("/", "\\").lower():
            continue
        base = Path(folder)
        for name in names:
            for ext in exts:
                cand_path = base / (name if name.lower().endswith(ext) or not ext else f"{name}{ext}")
                try:
                    if cand_path.is_file() and not _is_windows_store_python_stub(str(cand_path)):
                        return str(cand_path)
                except OSError:
                    continue
    return None


def _venv_python_for(script_path: Path | None) -> str | None:
    if script_path is None:
        return None
    venv_dir = script_path.parent / ".venv"
    if is_link_or_junction(venv_dir) or not venv_dir.is_dir():
        return None
    try:
        venv_res = venv_dir.resolve()
    except OSError:
        return None
    for rel in (("Scripts", "python.exe"), ("bin", "python"), ("bin", "python3")):
        # C18-A7 (P0): Check every intermediate segment (Scripts / bin) and the
        # executable itself for symlink/junction, and assert resolution stays
        # strictly inside venv_dir.
        cur = venv_dir
        linked = False
        for seg in rel:
            cur = cur / seg
            if is_link_or_junction(cur):
                linked = True
                break
        if linked:
            continue
        cand = cur
        try:
            if not cand.is_file():
                continue
            cand_res = cand.resolve()
            if is_link_or_junction(cand_res):
                continue
            if not pathcase.within(cand_res, venv_res):
                continue
            return str(cand)
        except OSError:
            continue
    return None


def _resolve_python_command(
    script_path: Path | None = None,
    *,
    home: Path | str | None = None,
) -> list[str]:
    """Resolve a real Python command prefix (never Windows Store stubs or frozen exe).

    Preference order:
    1. ``<script_dir>/.venv`` (if present alongside the script)
    2. Managed portable Python installed inside Iron Jarvis (``kits.runtimes``)
    3. Current non-frozen ``sys.executable`` (unless it is a WindowsApps stub)
    4. ``uv run --no-project python`` (when ``uv`` is on PATH)
    5. ``py -3`` (Windows Python Launcher)
    6. Real ``python`` / ``python3`` on PATH (skipping ``WindowsApps`` stubs)
    """
    venv_py = _venv_python_for(script_path)
    if venv_py:
        return [venv_py]
    if home:
        from .runtimes import resolve_runtime_command

        managed_py = resolve_runtime_command(home, "python")
        if managed_py:
            return [managed_py]
    if not getattr(sys, "frozen", False) and sys.executable and not _is_windows_store_python_stub(sys.executable):
        return [sys.executable]
    uv_bin = shutil.which("uv")
    if uv_bin and not _is_windows_store_python_stub(uv_bin):
        return [uv_bin, "run", "--no-project", "python"]
    py_launcher = shutil.which("py")
    if py_launcher and not _is_windows_store_python_stub(py_launcher):
        return [py_launcher, "-3"]
    found = _find_non_stub_on_path(("python", "python3"))
    if found:
        return [found]
    raise ScriptToolError(
        "no_python",
        "Python is not installed on PATH; install Python (or uv) to run Python script tools.",
    )


def _resolve_python_executable(
    script_path: Path | None = None,
    *,
    home: Path | str | None = None,
) -> str:
    """Resolve a real Python executable path (skipping Windows Store stubs)."""
    cmd = _resolve_python_command(script_path, home=home)
    return cmd[0]


def _build_subprocess_argv(
    script_path: Path,
    *,
    runtime: str,
    func_name: str,
    home: Path | str | None = None,
) -> list[str]:
    suffix = script_path.suffix.lower()
    allowed = _ALLOWED_RUNTIMES_BY_SUFFIX.get(suffix, frozenset())
    rt = str(runtime or _runtime_for_suffix(suffix)).strip().lower()
    if rt not in allowed:
        raise ScriptToolError(
            "runtime_mismatch",
            f"Runtime '{rt}' is not allowed for '{suffix}' scripts.",
        )
    if suffix == ".py":
        py_cmd = _resolve_python_command(script_path, home=home)
        if func_name:
            return [*py_cmd, "-c", _PY_CHILD_RUNNER, str(script_path), func_name]
        return [*py_cmd, str(script_path)]
    if suffix in (".js", ".mjs"):
        managed_node = None
        if home:
            from .runtimes import resolve_runtime_command

            managed_node = resolve_runtime_command(home, "node")
        node = managed_node or shutil.which("node") or "node"
        return [node, str(script_path)]
    if suffix == ".ts":
        managed_node = None
        if home:
            from .runtimes import resolve_runtime_command

            managed_node = resolve_runtime_command(home, "node")
        node = managed_node or shutil.which("node") or "node"
        return [node, "--experimental-strip-types", str(script_path)]
    if suffix == ".ps1":
        pwsh = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        return [pwsh, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script_path)]
    shell_bin = shutil.which("bash") or shutil.which("sh") or "sh"
    return [shell_bin, str(script_path)]


def _parse_child_stdout(stdout_text: str) -> dict[str, Any] | None:
    stripped = stdout_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
            return parsed
    except ValueError:
        pass
    for line in reversed(stripped.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
                return parsed
        except ValueError:
            continue
    return None


class ScriptTool(Tool):
    """ToolRegistry adapter for a statically inspected external custom script."""

    returns_untrusted_content: bool = True

    def __init__(
        self,
        *,
        name: str,
        tool_id: str,
        description: str,
        input_schema: dict[str, Any],
        script_path: Path,
        script_id: str,
        runtime: str,
        func_name: str = "",
        risk_class: RiskClass = RiskClass.EXTERNAL_COMMIT,
        reversibility: Reversibility = Reversibility.REVERSIBLE,
        reach_hosts: tuple[str, ...] | list[str] = (),
        timeout_s: float = DEFAULT_TIMEOUT_S,
        root_dir: Path | None = None,
        inject_workspace: bool = True,
        warnings: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.tool_id = tool_id
        self.description = description
        self.input_schema = input_schema
        self.permission_key = f"custom_script:{tool_id}"
        self.script_path = Path(script_path)
        self.script_id = script_id
        self.runtime = runtime
        self.func_name = func_name
        # Never auto-widen: preserve fail-safe defaults unless explicitly pure read-only.
        if risk_class is RiskClass.READ and reversibility is Reversibility.READONLY:
            self.risk_class = RiskClass.READ
            self.reversibility = Reversibility.READONLY
        else:
            self.risk_class = RiskClass.EXTERNAL_COMMIT
            self.reversibility = (
                Reversibility.IRREVERSIBLE
                if reversibility is Reversibility.IRREVERSIBLE
                else Reversibility.REVERSIBLE
            )
        self.reach_hosts: tuple[str, ...] = tuple(sorted({str(h).lower() for h in reach_hosts if h}))
        self.timeout_s: float = _coerce_timeout(timeout_s)
        self.root_dir: Path | None = Path(root_dir) if root_dir is not None else None
        self.inject_workspace: bool = bool(inject_workspace)
        self.warnings: tuple[str, ...] = tuple(str(w) for w in warnings if w)

    def to_summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "id": self.tool_id,
            "permission_key": self.permission_key,
            "script_id": self.script_id,
            "script_file": self.script_path.name,
            "runtime": self.runtime,
            "description": self.description,
            "input_schema": self.input_schema,
            "risk_class": self.risk_class.value,
            "reversibility": self.reversibility.value,
            "reach_hosts": list(self.reach_hosts),
            "timeout_s": self.timeout_s,
            "warnings": list(self.warnings),
        }

    def _effective_timeout(self, ctx: ToolContext) -> float:
        bound = min(self.timeout_s, MAX_TIMEOUT_S)
        cfg_limit = getattr(getattr(ctx, "config", None), "tool_call_timeout_s", None)
        if isinstance(cfg_limit, (int, float)) and not isinstance(cfg_limit, bool) and cfg_limit > 0:
            bound = min(bound, float(cfg_limit), MAX_TIMEOUT_S)
        return max(1.0, bound)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 0. C8-A10 (P1): Enforce tryout, sealed-room, Windows-fence, Docker,
        # and low-trust confinement BEFORE touching the host PC.
        from ..tools.runcode import check_host_tool_confinement

        confined = await check_host_tool_confinement(
            self.name,
            ctx,
            isolate=bool(args.get("_isolate")) if isinstance(args, dict) else False,
        )
        if confined is not None:
            return confined

        # 1. Re-validate script path right before execution (no symlink/escape).
        try:
            resolved = await asyncio.to_thread(
                validate_script_path, self.script_path, root=self.root_dir
            )
        except ScriptToolError as exc:
            return ToolResult(ok=False, error=redact_mask(exc.message))

        # 1b. C6-A10 (P1) + C16-A12 (P1): Belt-and-suspenders kit enabled /
        # scope / P6 reach check and Local-only evaluation (honouring
        # ctx.local_only, egress scope.on, scope.unread, and fail-closed on
        # error across both policy and host-reach checks).
        _is_local = bool(getattr(ctx, "local_only", False))
        if not _is_local:
            try:
                _scope = egress.current_scope()
                _is_local = bool(_scope.on or getattr(_scope, "unread", False))
            except Exception:  # noqa: BLE001 — fail closed
                _is_local = True

        _home = getattr(getattr(ctx, "config", None), "home", None)
        if _home:
            _pol_deny, _pol_label = await asyncio.to_thread(
                check_script_tool_policy,
                _home,
                self.name,
                self,
                args if isinstance(args, dict) else None,
                project_id=getattr(ctx, "project_id", None),
                workspace=getattr(ctx, "workspace", None),
                local_only=_is_local,
            )
            if _pol_deny:
                return ToolResult(ok=False, error=redact_mask(_pol_deny))

        # 2. Strict Local only host-reach refusal BEFORE spawning anything.
        if _is_local:
            if self.reach_hosts:
                hosts_text = ", ".join(self.reach_hosts)
                return ToolResult(
                    ok=False,
                    error=(
                        f"'{self.name}' reaches external hosts ({hosts_text}) "
                        "and cannot run in Local only mode."
                    ),
                )
            arg_hosts = _extract_arg_hosts(args)
            if arg_hosts:
                return ToolResult(
                    ok=False,
                    error=(
                        f"'{self.name}' tried to reach a network address ({arg_hosts[0]}) "
                        "during Local only mode and was stopped."
                    ),
                )

        # 3. Check undeclared host access in arguments ONLY when network reach is declared
        # (offline URL parsers/formatters with empty reach_hosts work cleanly outside Local only).
        if self.reach_hosts:
            arg_hosts = _extract_arg_hosts(args)
            if arg_hosts:
                disallowed = [h for h in arg_hosts if h not in self.reach_hosts]
                if disallowed:
                    return ToolResult(
                        ok=False,
                        error=(
                            f"'{self.name}' may only reach {', '.join(self.reach_hosts)}; "
                            f"reaching {disallowed[0]} was stopped."
                        ),
                    )

        # 3b. C7-A10 + C18-A7 (P0) + Track 3 M3.2: Confine cwd and injected
        # `workspace` for sealed / may_reach kits — fail closed on corrupt
        # reach.json, fall back to fallback_kit_reach() when no reach.json
        # entry exists, and when no allowed folder is configured NEVER expose
        # ctx.workspace (confine to the kit's own directory or script
        # directory). Track kit_reach_level so `sealed` runs through the
        # OS-enforced sealed room (`kits/sealed_exec.py`) and never silently
        # falls back to the host PC.
        effective_workspace = Path(ctx.workspace)
        kit_reach_level: str | None = None
        if _home:
            def _kit_bound_cwd() -> tuple[str | None, Path | None, str | None]:
                kit_id = kit_id_for_script_tool(_home, self)
                if not kit_id:
                    return None, None, None
                from .reach import _store_corrupt, fallback_kit_reach, get_reach

                if _store_corrupt(_home):
                    return (
                        f"'{kit_id}' has an unreadable reach policy, so `{self.name}` was stopped.",
                        None,
                        None,
                    )
                pol = get_reach(_home, "kit", kit_id)
                if pol is None:
                    pol = fallback_kit_reach(_home, kit_id)
                level = str((pol or {}).get("level") or "sealed")
                if pol and level in ("sealed", "may_reach"):
                    bf = str(pol.get("folder") or "").strip()
                    if bf:
                        if (
                            is_unsafe_path_spelling(bf)
                            or is_link_or_junction(Path(bf))
                            or has_link_or_junction_ancestor(Path(bf))
                        ):
                            return f"'{kit_id}' has an invalid allowed folder, so `{self.name}` was stopped.", None, level
                        try:
                            bp = Path(bf).resolve()
                        except OSError:
                            return f"'{kit_id}' has an unreadable allowed folder, so `{self.name}` was stopped.", None, level
                        try:
                            ws_r = Path(ctx.workspace).resolve()
                        except OSError:
                            return None, bp, level
                        if not (pathcase.same(ws_r, bp) or pathcase.within(ws_r, bp)):
                            return None, bp, level
                        return None, ws_r, level
                    else:
                        kits_root = Path(_home) / "kits"
                        kit_dir = kits_root / kit_id
                        confined = resolved.parent
                        if (
                            kit_dir.is_dir()
                            and not is_link_or_junction(kits_root)
                            and not is_link_or_junction(kit_dir)
                            and not has_link_or_junction_ancestor(kit_dir, stop_at=kits_root)
                        ):
                            try:
                                confined = kit_dir.resolve()
                            except OSError:
                                confined = resolved.parent
                        return None, confined, level
                return None, None, level

            pol_deny, confined_ws, kit_reach_level = await asyncio.to_thread(_kit_bound_cwd)
            if pol_deny:
                return ToolResult(ok=False, error=pol_deny)
            if confined_ws is not None:
                effective_workspace = confined_ws

        # 4. Prepare scrubbed environment (off-loop) & JSON stdin payload.
        env = await asyncio.to_thread(build_script_env, None)
        payload_bytes = json.dumps(
            {
                "tool": self.func_name or self.name,
                "arguments": dict(args or {}),
                "workspace": str(effective_workspace),
                "inject_workspace": self.inject_workspace,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        cwd = effective_workspace if Path(effective_workspace).is_dir() else resolved.parent
        eff_timeout = self._effective_timeout(ctx)

        # 5. Track 3 M3.2: OS-enforced Sealed execution for reach == "sealed".
        # Fails closed honestly when no sealed room is available on this PC
        # (NEVER silently falls back to host execution). `this_pc` keeps
        # running directly on the host for Windows COM / desktop integrations.
        if kit_reach_level == "sealed":
            from .runtimes import managed_runtime_dir
            from .sealed_exec import run_sealed_script

            rt_dir, rt_rel_bin = (
                await asyncio.to_thread(managed_runtime_dir, _home, self.runtime)
                if _home and self.runtime in ("python", "node")
                else (None, "")
            )
            sealed_res = await run_sealed_script(
                _home,
                runtime=self.runtime,
                script_file=resolved,
                script_dir=resolved.parent,
                allowed_folder=cwd,
                stdin_bytes=payload_bytes,
                timeout=eff_timeout,
                session_id=ctx.session_id,
                func_name=self.func_name,
                py_runner_code=_PY_CHILD_RUNNER if self.runtime == "python" and self.func_name else "",
                runtime_dir=rt_dir,
                runtime_rel_bin=rt_rel_bin,
            )
            if sealed_res.refused:
                return ToolResult(ok=False, error=redact_mask(sealed_res.error))
            if sealed_res.timed_out:
                return ToolResult(
                    ok=False,
                    error=redact_mask(
                        f"Custom script tool '{self.name}' timed out after {int(eff_timeout)}s and was stopped."
                    ),
                )
            stdout_text = sealed_res.stdout
            stderr_text = sealed_res.stderr
            res = procs.Result(
                returncode=sealed_res.returncode,
                stdout=stdout_text.encode("utf-8", errors="replace"),
                stderr=stderr_text.encode("utf-8", errors="replace"),
                timed_out=False,
            )
        else:
            try:
                argv = _build_subprocess_argv(
                    resolved,
                    runtime=self.runtime,
                    func_name=self.func_name,
                    home=_home,
                )
            except ScriptToolError as exc:
                return ToolResult(ok=False, error=redact_mask(exc.message))

            # 5b. Host subprocess via core/procs (bounded timeout, tree kill).
            try:
                with procs.owned_by(ctx.session_id):
                    res = await procs.run_async(
                        argv,
                        timeout=eff_timeout,
                        input=payload_bytes,
                        cwd=cwd,
                        env=env,
                    )
            except OSError as exc:
                return ToolResult(
                    ok=False,
                    error=redact_mask(f"Could not start '{self.name}' ({self.runtime}): {exc}"),
                )

            if res.timed_out:
                return ToolResult(
                    ok=False,
                    error=redact_mask(
                        f"Custom script tool '{self.name}' timed out after {int(eff_timeout)}s and was stopped."
                    ),
                )

            stdout_text = _as_text(res.stdout)
            stderr_text = _as_text(res.stderr)
        parsed = _parse_child_stdout(stdout_text)

        if parsed is not None:
            # Mask BEFORE truncating every preview field so a secret straddling a limit never leaks.
            raw_printed = str(parsed.get("stdout") or "")
            safe_stdout = _truncate_utf8(redact_mask(raw_printed), MAX_PREVIEW_BYTES) if raw_printed else ""
            raw_tb = str(parsed.get("traceback") or "")
            safe_tb = _truncate_utf8(redact_mask(raw_tb), MAX_PREVIEW_BYTES) if raw_tb else ""
            if parsed.get("ok") is True:
                raw_out = parsed.get("output")
                if isinstance(raw_out, str):
                    out_str = raw_out
                elif raw_out is None:
                    out_str = ""
                else:
                    out_str = json.dumps(raw_out, ensure_ascii=False, indent=2)
                # Mask BEFORE truncating so a secret straddling 64 KB cannot leak a prefix.
                safe_out = _truncate_utf8(redact_mask(out_str))
                data_out: dict[str, Any] = {"script_id": self.script_id}
                if safe_stdout:
                    data_out["stdout"] = safe_stdout
                return ToolResult(ok=True, output=safe_out, data=data_out)
            err_msg = str(parsed.get("error") or stderr_text or f"script exited with code {res.returncode}")
            err_data: dict[str, Any] = {"script_id": self.script_id}
            if safe_stdout:
                err_data["stdout"] = safe_stdout
            if safe_tb:
                err_data["traceback"] = safe_tb
            return ToolResult(ok=False, error=_truncate_utf8(redact_mask(err_msg)), data=err_data)

        if res.returncode != 0:
            err_msg = (stderr_text or stdout_text or f"exit code {res.returncode}").strip()
            return ToolResult(ok=False, error=_truncate_utf8(redact_mask(err_msg)))

        return ToolResult(
            ok=False,
            error=redact_mask(
                f"Custom script tool '{self.name}' did not return a valid JSON response envelope."
            ),
        )


def _iter_candidate_scripts(root: Path) -> list[tuple[str, Path]]:
    """Find script files directly in ``custom-tools/`` or one folder deep ``custom-tools/<id>/``."""
    if not root.is_dir() or is_link_or_junction(root):
        return []
    found: list[tuple[str, Path]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if entry.name.startswith(".") or entry.name in ("__pycache__", "node_modules"):
            continue
        if is_link_or_junction(entry):
            continue
        if entry.is_file() and entry.suffix.lower() in SCRIPT_EXTENSIONS:
            found.append((_safe_tool_name(entry.stem), entry))
        elif entry.is_dir():
            script_id = _safe_tool_name(entry.name)
            for child in sorted(entry.iterdir(), key=lambda p: p.name.casefold()):
                if child.name.startswith(".") or is_link_or_junction(child):
                    continue
                if child.is_file() and child.suffix.lower() in SCRIPT_EXTENSIONS:
                    found.append((script_id, child))
    return found


def _file_signature(script_path: Path) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    try:
        st = script_path.stat()
        s1: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        s1 = None
    sidecar = _sidecar_path_for(script_path)
    s2: tuple[int, int] | None = None
    if sidecar is not None:
        try:
            st2 = sidecar.stat()
            s2 = (st2.st_mtime_ns, st2.st_size)
        except OSError:
            s2 = None
    return s1, s2


def _tools_from_inspection(
    inspection: dict[str, Any],
    *,
    script_id: str,
    root: Path,
) -> list[ScriptTool]:
    out: list[ScriptTool] = []
    for spec in inspection.get("tools") or []:
        risk_cls = RiskClass(spec["risk_class"])
        rev = Reversibility(spec["reversibility"])
        out.append(
            ScriptTool(
                name=str(spec["name"]),
                tool_id=str(spec["id"]),
                description=str(spec["description"]),
                input_schema=dict(spec["input_schema"]),
                script_path=Path(spec["script_path"]),
                script_id=script_id,
                runtime=str(spec["runtime"]),
                func_name=str(spec.get("func_name") or ""),
                risk_class=risk_cls,
                reversibility=rev,
                reach_hosts=list(spec.get("reach_hosts") or []),
                timeout_s=float(spec.get("timeout_s") or DEFAULT_TIMEOUT_S),
                root_dir=root,
                inject_workspace=spec.get("inject_workspace", True) is not False,
                warnings=list(spec.get("warnings") or []),
            )
        )
    return out


def _script_belongs_to_kit(home: Path | str, script_path: Path) -> str | None:
    """Return the installed kit id that owns *script_path*, or None for
    standalone user scripts directly in ``<home>/custom-tools/``."""
    kits_dir = Path(home) / "kits"
    if not kits_dir.is_dir():
        return None
    try:
        sp_res = script_path.resolve()
    except OSError:
        sp_res = script_path
    ct_root = custom_tools_dir(home)
    # Fast path: <home>/custom-tools/<kit_id>/<script>
    try:
        rel = sp_res.relative_to(ct_root.resolve())
        if len(rel.parts) >= 2:
            cand_dir = kits_dir / rel.parts[0]
            if (cand_dir / "plugin.json").is_file() or (cand_dir / "state.json").is_file():
                return cand_dir.name
    except (ValueError, OSError):
        pass
    # Fallback: match against installed kit state.json custom_tool side_effects
    # or directory names (case-insensitive / hyphen-vs-underscore normalized).
    try:
        entries = sorted(kits_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for kdir in entries:
        if kdir.name.startswith(".") or not kdir.is_dir():
            continue
        state_p = kdir / "state.json"
        if not state_p.is_file():
            continue
        try:
            st = json.loads(state_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict):
            continue
        kid = str(st.get("id") or kdir.name)
        for eff in st.get("side_effects") or []:
            if not isinstance(eff, dict) or eff.get("kind") != "custom_tool":
                continue
            for fraw in eff.get("files") or []:
                try:
                    if pathcase.same(sp_res, Path(str(fraw)).resolve()):
                        return kid
                except OSError:
                    continue
            eff_dir = str(eff.get("dir") or "").strip()
            if eff_dir:
                try:
                    eff_dir_res = Path(eff_dir).resolve()
                    if pathcase.within(sp_res, eff_dir_res):
                        return kid
                except OSError:
                    continue
    return None


def kit_id_for_script_tool(home: Path | str, tool: Any) -> str | None:
    """Return the owning installed kit id for a ``ScriptTool``, or None."""
    if not _is_script_tool(tool):
        return None
    explicit = getattr(tool, "kit_id", None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    sp = getattr(tool, "script_path", None)
    if sp is None:
        return None
    return _script_belongs_to_kit(home, Path(sp))


def _is_script_disabled_by_kit(home: Path | str, script_path: Path) -> bool:
    """C6-A10 (P1): True when *script_path* is owned by an installed kit whose
    ``state.json["enabled"]`` is False (or corrupt)."""
    kit_id = _script_belongs_to_kit(home, script_path)
    if not kit_id:
        return False
    state_p = Path(home) / "kits" / kit_id / "state.json"
    if not state_p.is_file():
        return False
    try:
        st = json.loads(state_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True  # fail closed on corrupt state.json
    if not isinstance(st, dict):
        return True
    return st.get("enabled") is False


def check_script_tool_policy(
    home: Path | str | None,
    tool_name: str,
    tool: Any,
    args: dict[str, Any] | None,
    *,
    project_id: str | None = None,
    workspace: str | Path | None = None,
    local_only: bool = False,
) -> tuple[str | None, str]:
    """C6-A10 (P1): Enforce kit-level enabled state, ``kits/scope``, and P6
    ``kits/reach`` for kit-owned ``ScriptTool``s.

    Returns ``(refusal_or_none, deny_label)``.
    """
    if not home or not _is_script_tool(tool):
        return None, ""
    kit_id = kit_id_for_script_tool(home, tool)
    if not kit_id:
        return None, ""

    # 1. Kit enabled state (state.json["enabled"]).
    state_p = Path(home) / "kits" / kit_id / "state.json"
    if state_p.is_file():
        try:
            st = json.loads(state_p.read_text(encoding="utf-8"))
            if not isinstance(st, dict) or st.get("enabled") is False:
                return (
                    f"The '{kit_id}' plug-in is switched off — `{tool_name}` was not run.",
                    "plug-in switched off",
                )
        except (OSError, ValueError):
            return (
                f"The '{kit_id}' plug-in state could not be verified — `{tool_name}` was not run.",
                "plug-in switched off",
            )

    # 2. Per-project / per-folder scope (kits/scope).
    if project_id or workspace:
        from .scope import get_override

        for scope_kind, item_id in (
            ("kit", kit_id),
            ("program", kit_id),
            ("tool", tool_name),
            ("program", tool_name),
        ):
            ov = get_override(home, scope_kind, item_id, project_id=project_id, workspace=workspace)
            if ov is False:
                return (
                    f"The '{kit_id}' plug-in is switched off for this project — `{tool_name}` was not run.",
                    "switched off for this project",
                )

    # 3. P6 reach policy + Local-only network guard (kits/reach).
    from .reach import (
        _extract_hosts,
        _extract_paths,
        _store_corrupt,
        fallback_kit_reach,
        get_reach,
    )

    corrupt = _store_corrupt(home)
    pol = {"level": "sealed", "hosts": [], "folder": ""} if corrupt else get_reach(home, "kit", kit_id)
    if pol is None:
        pol = fallback_kit_reach(home, kit_id)
    declared_hosts = [str(h).lower() for h in (getattr(tool, "reach_hosts", ()) or ()) if h]
    arg_hosts = _extract_hosts(args)
    all_hosts = list(dict.fromkeys([*declared_hosts, *arg_hosts]))

    if local_only:
        any_net_policy = bool(pol and pol.get("level") == "may_reach" and pol.get("hosts"))
        if declared_hosts or any_net_policy:
            return (
                f"'{kit_id}' reaches the network and cannot run in Local only mode.",
                "outside allowed reach",
            )
        if arg_hosts:
            return (
                f"'{kit_id}' tried to reach a network address during Local only mode and was stopped.",
                "outside allowed reach",
            )

    level = str(pol.get("level") or "sealed")
    allowed_hosts = {str(h).lower() for h in (pol.get("hosts") or [])}
    bound_folder = str(pol.get("folder") or "").strip()

    if level == "sealed" and all_hosts:
        return (
            f"'{kit_id}' is Sealed (no network access), so reaching {all_hosts[0]} was stopped.",
            "outside allowed reach",
        )
    if level == "may_reach" and all_hosts:
        disallowed = [h for h in all_hosts if h not in allowed_hosts]
        if disallowed:
            return (
                f"'{kit_id}' may only reach {', '.join(sorted(allowed_hosts))}; "
                f"reaching {disallowed[0]} was stopped.",
                "outside allowed reach",
            )

    if level in ("sealed", "may_reach") and not bound_folder:
        if _extract_paths(args):
            return (
                f"'{kit_id}' has no allowed folder; reading or writing files was stopped.",
                "outside allowed reach",
            )
    elif bound_folder and level in ("sealed", "may_reach"):
        if (
            is_unsafe_path_spelling(bound_folder)
            or is_link_or_junction(Path(bound_folder))
            or has_link_or_junction_ancestor(Path(bound_folder))
        ):
            return (
                f"'{kit_id}' has an invalid allowed folder, so `{tool_name}` was stopped.",
                "outside allowed reach",
            )
        try:
            bound_path = Path(bound_folder).resolve()
        except OSError:
            return (
                f"'{kit_id}' has an unreadable allowed folder, so `{tool_name}` was stopped.",
                "outside allowed reach",
            )
        ws_path: Path | None = None
        ws_invalid = False
        if workspace is not None and str(workspace).strip():
            ws_raw = str(workspace).strip()
            if (
                is_unsafe_path_spelling(ws_raw)
                or is_link_or_junction(Path(ws_raw))
                or has_link_or_junction_ancestor(Path(ws_raw))
            ):
                ws_invalid = True
            else:
                try:
                    ws_path = Path(ws_raw).resolve()
                except OSError:
                    ws_invalid = True

        from .reach import _decode_file_uri

        for raw_p in _extract_paths(args):
            norm_p = _decode_file_uri(raw_p)
            if norm_p is None or is_unsafe_path_spelling(norm_p):
                return (
                    f"'{kit_id}' is limited to its allowed folder; unsafe path was stopped.",
                    "outside allowed reach",
                )
            cand = Path(norm_p)
            if not cand.is_absolute():
                # C7-A10 (P1): Resolve relative paths against ctx.workspace,
                # NEVER against bound_path (which let relative names escape to
                # an outside cwd at execution time).
                if ws_invalid or ws_path is None:
                    return (
                        f"'{kit_id}' is limited to its allowed folder; relative path could not be verified without an allowed workspace.",
                        "outside allowed reach",
                    )
                if not (pathcase.same(ws_path, bound_path) or pathcase.within(ws_path, bound_path)):
                    return (
                        f"'{kit_id}' is limited to its allowed folder; reading or writing relative paths outside that folder was stopped.",
                        "outside allowed reach",
                    )
                cand = ws_path / cand
            if is_link_or_junction(cand) or has_link_or_junction_ancestor(cand, stop_at=bound_path):
                return (
                    f"'{kit_id}' is limited to its allowed folder; symlink or junction path was stopped.",
                    "outside allowed reach",
                )
            try:
                cand_res = cand.resolve()
            except OSError:
                return (
                    f"'{kit_id}' is limited to its allowed folder; path could not be verified.",
                    "outside allowed reach",
                )
            if not (pathcase.same(cand_res, bound_path) or pathcase.within(cand_res, bound_path)):
                return (
                    f"'{kit_id}' is limited to its allowed folder; reading or writing outside that folder was stopped.",
                    "outside allowed reach",
                )

    return None, ""


def discover_custom_script_tools(home: Path | str) -> list[ScriptTool]:
    """Statically discover all valid custom script tools under ``<home>/custom-tools/``."""
    root = custom_tools_dir(home)
    tools: list[ScriptTool] = []
    seen_names: set[str] = set()
    for script_id, script_path in _iter_candidate_scripts(root):
        if _is_script_disabled_by_kit(home, script_path):
            continue
        insp = inspect_script(script_path, root=root)
        if not insp.get("ok"):
            continue
        for st in _tools_from_inspection(insp, script_id=script_id, root=root):
            if st.name in seen_names:
                continue
            seen_names.add(st.name)
            tools.append(st)
    return tools


def list_custom_script_tools(home: Path | str) -> dict[str, Any]:
    """Read-only listing of discovered custom script tools and any refused files."""
    root = custom_tools_dir(home)
    tools_out: list[dict[str, Any]] = []
    errors_out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for script_id, script_path in _iter_candidate_scripts(root):
        insp = inspect_script(script_path, root=root)
        if insp.get("refusals"):
            errors_out.append(
                {
                    "script_id": script_id,
                    "file": script_path.name,
                    "refusals": list(insp["refusals"]),
                }
            )
            continue
        if not insp.get("tools"):
            continue
        for st in _tools_from_inspection(insp, script_id=script_id, root=root):
            if st.name in seen_names:
                errors_out.append(
                    {
                        "script_id": script_id,
                        "file": script_path.name,
                        "refusals": [f"duplicate_name: tool '{st.name}' is already defined by another script."],
                    }
                )
                continue
            seen_names.add(st.name)
            tools_out.append(st.to_summary())
    return {
        "directory": str(root),
        "tools": tools_out,
        "errors": errors_out,
    }


#: Per-registry mtime cache stored via weak keys so nothing at module level ever
#: holds a platform or ToolRegistry alive (daemon.md L480).
_RELOAD_LOCK = threading.RLock()
_RELOAD_CACHE: "weakref.WeakKeyDictionary[Any, dict[str, dict[str, Any]]]" = (
    weakref.WeakKeyDictionary()
)


def _is_script_tool(tool_obj: Any) -> bool:
    if isinstance(tool_obj, ScriptTool):
        return True
    perm = getattr(tool_obj, "permission_key", "")
    return isinstance(perm, str) and perm.startswith("custom_script:")


def reload_custom_script_tools(platform: Any) -> dict[str, Any]:
    """Mtime-aware hot-reload of ``<home>/custom-tools/`` onto ``platform.registry``.

    Registers new ``custom_script:*`` tools, updates modified ones, and removes
    deleted/refused ones without disturbing built-in, ``custom:*``, or MCP tools.
    """
    registry = getattr(platform, "registry", None)
    home = getattr(getattr(platform, "config", None), "home", None)
    if registry is None or not home:
        return {
            "registered": [],
            "updated": [],
            "removed": [],
            "unchanged": [],
            "errors": [],
            "total": 0,
        }

    root = custom_tools_dir(home)
    candidates = _iter_candidate_scripts(root)

    with _RELOAD_LOCK:
        cache = _RELOAD_CACHE.setdefault(registry, {})
        current_paths: set[str] = set()
        desired_tools: dict[str, tuple[ScriptTool, bool]] = {}  # name -> (tool, changed)
        errors: list[dict[str, Any]] = []

        # C2-11: record currently-registered custom_script ownership BEFORE
        # resolving candidates so an alphabetically earlier colliding script
        # can NEVER silently hijack a live tool.
        live_owners: dict[str, str] = {}
        for name in registry.names():
            cur = registry.get(name)
            if _is_script_tool(cur) and hasattr(cur, "script_path"):
                try:
                    live_owners[name] = str(Path(cur.script_path).resolve())
                except OSError:
                    pass

        # Collect every candidate's parsed/cached tools first (preserving mtime cache).
        candidate_entries: list[tuple[str, str, Path, list[ScriptTool], bool]] = []
        for script_id, script_path in candidates:
            # C6-A10 (P1): Honor kit state.json["enabled"] — skip scripts owned
            # by disabled kits so disable_kit removes them and reload never re-adds them.
            if _is_script_disabled_by_kit(home, script_path):
                continue
            pkey = str(script_path.resolve())
            current_paths.add(pkey)
            sig = _file_signature(script_path)
            cached = cache.get(pkey)

            if cached is not None and cached.get("sig") == sig:
                if cached.get("errors"):
                    errors.extend(cached["errors"])
                candidate_entries.append((pkey, script_id, script_path, list(cached.get("tools", [])), False))
                continue

            insp = inspect_script(script_path, root=root)
            file_errors: list[dict[str, Any]] = []
            built: list[ScriptTool] = []
            if insp.get("refusals"):
                file_errors.append(
                    {
                        "script_id": script_id,
                        "file": script_path.name,
                        "refusals": list(insp["refusals"]),
                    }
                )
            elif insp.get("tools"):
                built = _tools_from_inspection(insp, script_id=script_id, root=root)

            cache[pkey] = {"sig": sig, "tools": built, "errors": file_errors}
            errors.extend(file_errors)
            candidate_entries.append((pkey, script_id, script_path, built, True))

        # Pass 1: preserve existing live owners first so new colliding scripts
        # never take over an already-registered tool regardless of filename order.
        for pkey, script_id, script_path, tools_list, changed in candidate_entries:
            for t in tools_list:
                if live_owners.get(t.name) == pkey and t.name not in desired_tools:
                    desired_tools[t.name] = (t, changed)

        # Pass 2: assign remaining tools in deterministic order and ALWAYS emit
        # `duplicate_name` errors on BOTH cache hits and cache misses!
        for pkey, script_id, script_path, tools_list, changed in candidate_entries:
            for t in tools_list:
                existing = desired_tools.get(t.name)
                if existing is not None:
                    if existing[0] is t:
                        continue
                    errors.append(
                        {
                            "script_id": script_id,
                            "file": script_path.name,
                            "refusals": [f"duplicate_name: tool '{t.name}' already defined by another script."],
                        }
                    )
                    continue
                desired_tools[t.name] = (t, changed)

        # Drop deleted files from cache.
        for stale in list(cache.keys()):
            if stale not in current_paths:
                cache.pop(stale, None)

        # Existing custom_script:* tools on registry.
        existing_script_names = {
            name
            for name in registry.names()
            if _is_script_tool(registry.get(name))
        }

        registered: list[str] = []
        updated: list[str] = []
        unchanged: list[str] = []
        removed: list[str] = []

        # Remove tools whose script was deleted or became refused.
        for name in sorted(existing_script_names - set(desired_tools.keys())):
            registry.unregister(name)
            removed.append(name)

        # Register / update desired tools (NEVER overwrite built-in, reserved, or MCP tools!).
        for name in sorted(desired_tools.keys()):
            st, changed = desired_tools[name]
            res_err = _reserved_tool_name_error(name)
            if res_err:
                errors.append(
                    {
                        "script_id": st.script_id,
                        "file": st.script_path.name,
                        "refusals": [res_err],
                    }
                )
                continue
            current = registry.get(name)
            if current is not None and not _is_script_tool(current):
                errors.append(
                    {
                        "script_id": st.script_id,
                        "file": st.script_path.name,
                        "refusals": [
                            f"name_collision: '{name}' is already registered by Iron Jarvis or an extension."
                        ],
                    }
                )
                continue
            if current is None:
                registry.register(st, custom=True)
                registered.append(name)
            elif changed or current is not st:
                registry.register(st, custom=True)
                updated.append(name)
            else:
                unchanged.append(name)

        active_total = sum(
            1 for name in registry.names() if _is_script_tool(registry.get(name))
        )
        return {
            "registered": registered,
            "updated": updated,
            "removed": removed,
            "unchanged": unchanged,
            "errors": errors,
            "total": active_total,
        }


def create_starter_script(home: Path | str, *, name: str = "") -> dict[str, Any]:
    """Create a safe, non-overwriting starter ``@jarvis_tool`` Python script in
    ``<home>/custom-tools/``. Never overwrites an existing file."""
    root = custom_tools_dir(home)
    if is_link_or_junction(root):
        raise ScriptToolError("symlink_refused", "custom-tools folder cannot be a symbolic link or junction.")
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()

    raw_base = _safe_tool_name(name or "hello_tool").lower().replace("-", "_")
    if not _TOOL_NAME_RX.fullmatch(raw_base) or _reserved_tool_name_error(raw_base):
        raw_base = "hello_tool"

    stem = raw_base
    idx = 2
    while (root / f"{stem}.py").exists() or is_link_or_junction(root / f"{stem}.py"):
        stem = f"{raw_base}_{idx}"
        idx += 1

    target = root / f"{stem}.py"
    resolved_target = target.resolve()
    if not pathcase.within(resolved_target, root_resolved):
        raise ScriptToolError("path_traversal", "Starter script path escaped custom-tools.")

    fn_name = stem
    template = (
        '"""Starter Iron Jarvis custom tool script.\n'
        "\n"
        "Edit this file and press Reload on Plug-ins to register changes.\n"
        '"""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "from pathlib import Path\n"
        "\n"
        "\n"
        f'@jarvis_tool(description="Summarize text or count words safely.", risk="read", reversibility="readonly")\n'
        f'def {fn_name}(text: str = "Hello Iron Jarvis", workspace: str = "") -> dict:\n'
        '    """Count words and characters in text.\n'
        "\n"
        "    Args:\n"
        "        text: Plain text to summarize.\n"
        '    """\n'
        '    words = text.split()\n'
        '    print(f"Processed {len(words)} word(s)")\n'
        "    return {\n"
        '        "words": len(words),\n'
        '        "characters": len(text),\n'
        '        "workspace_name": Path(workspace).name if workspace else "",\n'
        "    }\n"
    )
    tmp = root / f".{stem}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_bytes(template.encode("utf-8"))
        # Non-overwriting creation: check again right before replace.
        if target.exists():
            raise ScriptToolError("already_exists", f"Starter script '{target.name}' already exists.")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return {
        "created": True,
        "path": str(target.resolve()),
        "file": target.name,
        "tool_name": fn_name,
        "directory": str(root_resolved),
    }


__all__ = [
    "CUSTOM_TOOLS_DIR",
    "DEFAULT_TIMEOUT_S",
    "MAX_OUTPUT_BYTES",
    "MAX_PREVIEW_BYTES",
    "MAX_SCRIPT_BYTES",
    "MAX_TIMEOUT_S",
    "RESERVED_TOOL_NAMES",
    "SCRIPT_EXTENSIONS",
    "ScriptTool",
    "ScriptToolError",
    "build_script_env",
    "check_script_tool_policy",
    "create_starter_script",
    "custom_tools_dir",
    "discover_custom_script_tools",
    "has_link_or_junction_ancestor",
    "inspect_python_script_ast",
    "inspect_script",
    "inspect_sidecar_manifest",
    "is_link_or_junction",
    "is_unsafe_path_spelling",
    "jarvis_tool",
    "kit_id_for_script_tool",
    "list_custom_script_tools",
    "reload_custom_script_tools",
    "tool",
    "validate_script_path",
]
