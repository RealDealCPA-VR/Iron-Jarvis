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
MAX_TIMEOUT_S = 30.0
MAX_OUTPUT_BYTES = 64 * 1024
MAX_SCRIPT_BYTES = 256 * 1024
MAX_SIDECAR_BYTES = 64 * 1024

_TOOL_NAME_RX = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{1,63}$")
_DRIVE_SEG_RX = re.compile(r"^[A-Za-z]:$")
_URL_RX = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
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
            if "workspace" in sig.parameters and "workspace" not in call_kwargs:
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
        _emit(real_out, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1

    if isinstance(res, dict) and isinstance(res.get("ok"), bool):
        _emit(real_out, res)
        return 0 if res["ok"] else 1
    _emit(real_out, {"ok": True, "output": res})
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


def is_link_or_junction(path: Path) -> bool:
    """True if *path* is a symbolic link OR a Windows NTFS directory junction.

    On Windows Python 3.12, ``Path.is_symlink()`` returns False for NTFS
    junctions (``mklink /J``); ``Path.is_junction()`` catches them. Fails closed
    on OS errors.
    """
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
    except OSError:
        return True
    return False


def has_link_or_junction_ancestor(path: Path, *, stop_at: Path | None = None) -> bool:
    """True if *path* itself or any ancestor up to *stop_at* (or root) is a
    symbolic link or Windows NTFS directory junction.

    Anchors relative paths against CWD via ``os.path.abspath`` WITHOUT
    resolving symlinks/junctions so relative paths inside a junction cannot
    bypass ancestor checks.
    """
    cur = Path(os.path.abspath(str(path)))
    if is_link_or_junction(cur):
        return True
    stop_abs = Path(os.path.abspath(str(stop_at))) if stop_at is not None else None
    stop_resolved = Path(stop_at).resolve() if stop_at is not None else None
    while True:
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
        if stop_resolved is not None:
            if cur == stop_abs:
                return is_link_or_junction(cur)
            try:
                if cur.resolve() == stop_resolved:
                    return is_link_or_junction(cur)
            except OSError:
                return True
        elif os.name != "nt" and str(cur) in _POSIX_OS_SYMLINK_DIRS:
            continue
        if is_link_or_junction(cur):
            return True
    return False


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
        # PEP 604 union: ``T | None`` or ``None | T``
        left_s, left_opt = _annotation_to_schema(node.left)
        right_s, right_opt = _annotation_to_schema(node.right)
        if left_s.get("type") == "null":
            return right_s, True
        if right_s.get("type") == "null":
            return left_s, True
        return left_s, (left_opt or right_opt)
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
            non_null = [e for e in elts if not (isinstance(e, ast.Constant) and e.value is None)]
            is_opt = len(non_null) < len(elts)
            if non_null:
                inner_s, _ = _annotation_to_schema(non_null[0])
                return inner_s, is_opt
            return {"type": "string"}, True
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

    properties: dict[str, Any] = {}
    required: list[str] = []

    for idx, arg in enumerate(pos_args):
        aname = arg.arg
        if aname in ("self", "cls"):
            continue
        schema, is_opt = _annotation_to_schema(arg.annotation)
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
        schema, is_opt = _annotation_to_schema(kw_arg.annotation)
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
        "warnings": warnings,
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
    return {
        "ok": len(sidecar_refusals) == 0 and len(sidecar_tools) > 0,
        "path": str(resolved),
        "runtime": runtime,
        "fingerprint": fingerprint,
        "tools": sidecar_tools if not sidecar_refusals else [],
        "reach_hosts": all_hosts if not sidecar_refusals else [],
        "refusals": sidecar_refusals,
        "warnings": [],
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

    def _walk(val: Any) -> None:
        if isinstance(val, str):
            for match in _URL_RX.findall(val):
                h = urlparse(match).hostname
                if h:
                    hosts.append(h.lower())
        elif isinstance(val, dict):
            for item in val.values():
                _walk(item)
        elif isinstance(val, list):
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


def _resolve_python_executable() -> str:
    """Resolve a real Python interpreter (never the frozen PyInstaller exe)."""
    if getattr(sys, "frozen", False):
        found = shutil.which("python") or shutil.which("python3")
        if not found:
            raise ScriptToolError(
                "no_python",
                "Python is not installed on PATH; install Python to run Python script tools.",
            )
        return found
    return sys.executable


def _build_subprocess_argv(
    script_path: Path,
    *,
    runtime: str,
    func_name: str,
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
        py_bin = _resolve_python_executable()
        if func_name:
            return [py_bin, "-c", _PY_CHILD_RUNNER, str(script_path), func_name]
        return [py_bin, str(script_path)]
    if suffix in (".js", ".mjs"):
        node = shutil.which("node") or "node"
        return [node, str(script_path)]
    if suffix == ".ts":
        node = shutil.which("node") or "node"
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
        }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 1. Re-validate script path right before execution (no symlink/escape).
        try:
            resolved = await asyncio.to_thread(
                validate_script_path, self.script_path, root=self.root_dir
            )
        except ScriptToolError as exc:
            return ToolResult(ok=False, error=redact_mask(exc.message))

        # 2. Strict Local only host-reach refusal BEFORE spawning anything.
        if egress.current_scope().on:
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

        # 3. Check undeclared host access in arguments against declared reach_hosts.
        arg_hosts = _extract_arg_hosts(args)
        if arg_hosts:
            if not self.reach_hosts:
                return ToolResult(
                    ok=False,
                    error=(
                        f"'{self.name}' has no network reach declared, "
                        f"so reaching {arg_hosts[0]} was stopped."
                    ),
                )
            disallowed = [h for h in arg_hosts if h not in self.reach_hosts]
            if disallowed:
                return ToolResult(
                    ok=False,
                    error=(
                        f"'{self.name}' may only reach {', '.join(self.reach_hosts)}; "
                        f"reaching {disallowed[0]} was stopped."
                    ),
                )

        # 4. Prepare scrubbed environment (off-loop) & JSON stdin payload.
        env = await asyncio.to_thread(build_script_env, None)
        payload_bytes = json.dumps(
            {
                "tool": self.func_name or self.name,
                "arguments": dict(args or {}),
                "workspace": str(ctx.workspace),
            },
            ensure_ascii=False,
        ).encode("utf-8")

        try:
            argv = _build_subprocess_argv(
                resolved,
                runtime=self.runtime,
                func_name=self.func_name,
            )
        except ScriptToolError as exc:
            return ToolResult(ok=False, error=redact_mask(exc.message))
        cwd = ctx.workspace if Path(ctx.workspace).is_dir() else resolved.parent

        # 5. Isolated subprocess via core/procs (bounded timeout, tree kill).
        try:
            with procs.owned_by(ctx.session_id):
                res = await procs.run_async(
                    argv,
                    timeout=self.timeout_s,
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
                    f"Custom script tool '{self.name}' timed out after {int(self.timeout_s)}s and was stopped."
                ),
            )

        stdout_text = _as_text(res.stdout)
        stderr_text = _as_text(res.stderr)
        parsed = _parse_child_stdout(stdout_text)

        if parsed is not None:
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
                return ToolResult(ok=True, output=safe_out, data={"script_id": self.script_id})
            err_msg = str(parsed.get("error") or stderr_text or f"script exited with code {res.returncode}")
            return ToolResult(ok=False, error=_truncate_utf8(redact_mask(err_msg)))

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
            )
        )
    return out


def discover_custom_script_tools(home: Path | str) -> list[ScriptTool]:
    """Statically discover all valid custom script tools under ``<home>/custom-tools/``."""
    root = custom_tools_dir(home)
    tools: list[ScriptTool] = []
    seen_names: set[str] = set()
    for script_id, script_path in _iter_candidate_scripts(root):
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

        for script_id, script_path in candidates:
            pkey = str(script_path.resolve())
            current_paths.add(pkey)
            sig = _file_signature(script_path)
            cached = cache.get(pkey)

            if cached is not None and cached.get("sig") == sig:
                for t in cached.get("tools", []):
                    if t.name not in desired_tools:
                        desired_tools[t.name] = (t, False)
                if cached.get("errors"):
                    errors.extend(cached["errors"])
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
            for t in built:
                if t.name in desired_tools:
                    errors.append(
                        {
                            "script_id": script_id,
                            "file": script_path.name,
                            "refusals": [f"duplicate_name: tool '{t.name}' already defined by another script."],
                        }
                    )
                    continue
                desired_tools[t.name] = (t, True)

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


__all__ = [
    "CUSTOM_TOOLS_DIR",
    "DEFAULT_TIMEOUT_S",
    "MAX_OUTPUT_BYTES",
    "MAX_SCRIPT_BYTES",
    "MAX_TIMEOUT_S",
    "RESERVED_TOOL_NAMES",
    "SCRIPT_EXTENSIONS",
    "ScriptTool",
    "ScriptToolError",
    "build_script_env",
    "custom_tools_dir",
    "discover_custom_script_tools",
    "has_link_or_junction_ancestor",
    "inspect_python_script_ast",
    "inspect_script",
    "inspect_sidecar_manifest",
    "is_link_or_junction",
    "is_unsafe_path_spelling",
    "jarvis_tool",
    "list_custom_script_tools",
    "reload_custom_script_tools",
    "tool",
    "validate_script_path",
]
