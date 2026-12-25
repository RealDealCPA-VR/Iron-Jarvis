"""Fast, bounded AST + ripgrep symbol navigation (v1.804.0).

Zero heavy LSP servers: answers definitions (signatures, 1-based line ranges,
1-line docstrings) and bounded call-site references within a hard wall-clock
deadline (:data:`SYMBOL_DEADLINE_S` = 0.5 s).

* Python (``.py``, ``.pyi``, ``.pyw``): ``ast.parse`` for exact classes,
  functions, and methods with signatures, ``Lstart-Lend`` ranges, and 1-line
  docstrings; ``rg`` (or a bounded byte-prefiltered Python scan when ``rg`` is
  absent) for references.
* TypeScript / JavaScript / Go / Rust: fast ``rg`` / regex definition extraction
  plus bounded references.

All helpers here are BLOCKING and designed to run off the event loop via
``asyncio.to_thread``. Every workspace access is confined via ``safe_path`` and
skips symlinks, junctions, hidden directories, and heavy build/dependency trees
(``_SKIP_DIRS``). Never executes project code.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tools.base import safe_path
from ..tools.builtins import _SKIP_DIRS, _decode_text
from .search import _rel, _rg_binary

#: Hard wall-clock deadline for one symbol lookup (seconds).
SYMBOL_DEADLINE_S = 0.5
#: Default and hard maximum reference count returned per lookup.
DEFAULT_MAX_REFS = 20
HARD_MAX_REFS = 50
#: Maximum definitions returned per lookup.
MAX_DEFS = 20
#: Maximum file size (bytes) inspected during symbol lookup.
MAX_FILE_BYTES = 512_000
#: Maximum candidate files scanned in the Python fallback walk.
MAX_SCAN_FILES = 4_000
#: Maximum Python files AST-parsed per lookup (keeps latency well under 0.5 s).
MAX_AST_FILES = 40
#: Maximum characters kept for a reference line or docstring summary.
_REF_LINE_MAX = 160
_DOC_MAX = 140
_SIG_MAX = 180

_PY_SUFFIXES = frozenset({".py", ".pyi", ".pyw"})
_JS_TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"})
_GO_SUFFIXES = frozenset({".go"})
_RS_SUFFIXES = frozenset({".rs"})
SYMBOL_SUFFIXES = _PY_SUFFIXES | _JS_TS_SUFFIXES | _GO_SUFFIXES | _RS_SUFFIXES

_VALID_SYMBOL_RE = re.compile(r"^[A-Za-z_$][\w$]{0,79}(?:\.[A-Za-z_$][\w$]{0,79})?$")


@dataclass(frozen=True)
class SymbolDef:
    """One symbol definition located in the workspace."""

    name: str
    kind: str
    path: str
    line: int
    end_line: int
    signature: str
    docstring: str = ""


@dataclass(frozen=True)
class SymbolRef:
    """One non-definition reference / call site of a symbol."""

    path: str
    line: int
    text: str


@dataclass(frozen=True)
class SymbolReport:
    """Result of :func:`lookup_symbol`."""

    symbol: str
    definitions: list[SymbolDef] = field(default_factory=list)
    references: list[SymbolRef] = field(default_factory=list)
    total_refs: int = 0
    truncated: bool = False
    reason: str = ""
    elapsed_ms: float = 0.0
    matched_paths: tuple[str, ...] = ()


def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_j = getattr(path, "is_junction", None)
        if callable(is_j) and is_j():
            return True
    except OSError:
        return True
    return False


def _entry_is_link_or_junction(ent: os.DirEntry[str]) -> bool:
    try:
        if ent.is_symlink():
            return True
        is_j = getattr(ent, "is_junction", None)
        if callable(is_j) and is_j():
            return True
    except OSError:
        return True
    return False


def _cut(text: str, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _first_doc_line(doc: str | None) -> str:
    if not doc:
        return ""
    for line in doc.splitlines():
        s = line.strip()
        if s:
            return _cut(s, _DOC_MAX)
    return ""


def _unparse_short(node: ast.AST | None, limit: int = 40) -> str:
    if node is None:
        return ""
    try:
        text = ast.unparse(node)
    except Exception:  # noqa: BLE001
        return ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _py_func_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args_obj = node.args
    parts: list[str] = []

    def _fmt_arg(a: ast.arg) -> str:
        ann = _unparse_short(a.annotation, 32)
        return f"{a.arg}: {ann}" if ann else a.arg

    for a in args_obj.posonlyargs:
        parts.append(_fmt_arg(a))
    if args_obj.posonlyargs:
        parts.append("/")
    for a in args_obj.args:
        parts.append(_fmt_arg(a))
    if args_obj.vararg is not None:
        parts.append("*" + _fmt_arg(args_obj.vararg))
    elif args_obj.kwonlyargs:
        parts.append("*")
    for a in args_obj.kwonlyargs:
        parts.append(_fmt_arg(a))
    if args_obj.kwarg is not None:
        parts.append("**" + _fmt_arg(args_obj.kwarg))

    if len(parts) > 8:
        arg_str = ", ".join(parts[:8]) + ", ..."
    else:
        arg_str = ", ".join(parts)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = _unparse_short(node.returns, 36)
    sig = f"{prefix} {node.name}({arg_str})" + (f" -> {ret}" if ret else "")
    return _cut(sig, _SIG_MAX)


def _py_class_signature(node: ast.ClassDef) -> str:
    bases = [_unparse_short(b, 32) for b in node.bases[:4]]
    bases = [b for b in bases if b]
    sig = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
    return _cut(sig, _SIG_MAX)


def _extract_python_defs(source: str, rel: str, owner: str, leaf: str) -> list[SymbolDef]:
    """Parse Python source with ``ast.parse`` and extract matching definitions."""
    try:
        tree = ast.parse(source, filename=rel)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return _extract_python_defs_fallback(source, rel, owner, leaf)

    defs: list[SymbolDef] = []

    def _visit(body: list[ast.stmt], enclosing: tuple[str, ...]) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
                if node.name == leaf and (not owner or (enclosing and enclosing[-1] == owner)):
                    qname = ".".join((*enclosing, node.name))
                    defs.append(
                        SymbolDef(
                            name=qname,
                            kind="class",
                            path=rel,
                            line=node.lineno,
                            end_line=end,
                            signature=_py_class_signature(node),
                            docstring=_first_doc_line(ast.get_docstring(node)),
                        )
                    )
                if len(enclosing) < 2:
                    _visit(node.body, (*enclosing, node.name))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
                if node.name == leaf and (not owner or (enclosing and enclosing[-1] == owner)):
                    is_method = bool(enclosing)
                    is_async = isinstance(node, ast.AsyncFunctionDef)
                    if is_method:
                        kind = "async method" if is_async else "method"
                    else:
                        kind = "async function" if is_async else "function"
                    qname = ".".join((*enclosing, node.name))
                    defs.append(
                        SymbolDef(
                            name=qname,
                            kind=kind,
                            path=rel,
                            line=node.lineno,
                            end_line=end,
                            signature=_py_func_signature(node),
                            docstring=_first_doc_line(ast.get_docstring(node)),
                        )
                    )

    _visit(tree.body, ())
    return defs


def _extract_python_defs_fallback(source: str, rel: str, owner: str, leaf: str) -> list[SymbolDef]:
    """Regex fallback used only if a Python file currently has a SyntaxError."""
    defs: list[SymbolDef] = []
    esc = re.escape(leaf)
    rx = re.compile(rf"^(?P<indent>[ \t]*)(?P<kind>async[ \t]+def|def|class)[ \t]+{esc}\b")
    for lineno, line in enumerate(source.splitlines(), 1):
        m = rx.match(line)
        if not m:
            continue
        kind_raw = " ".join(m.group("kind").split())
        if owner and kind_raw == "class":
            continue
        kind = "class" if kind_raw == "class" else ("async function" if "async" in kind_raw else "function")
        defs.append(
            SymbolDef(
                name=f"{owner}.{leaf}" if owner else leaf,
                kind=kind,
                path=rel,
                line=lineno,
                end_line=lineno,
                signature=_cut(line.strip().rstrip(":"), _SIG_MAX),
            )
        )
    return defs


def _non_py_def_match(line: str, suffix: str, owner: str, leaf: str) -> tuple[str, str] | None:
    """Return ``(kind, signature)`` if ``line`` defines ``leaf`` in TS/JS/Go/Rust."""
    if len(line) > 500:
        return None
    esc = re.escape(leaf)
    if suffix in _JS_TS_SUFFIXES:
        if owner:
            # Dotted lookup `Class.method`: match class method declarations or `Owner.leaf = ...`.
            m_meth = re.match(
                rf"^[ \t]*(?:(?:public|private|protected|static|readonly|override|async)[ \t]+)*"
                rf"(?P<async>async[ \t]+)?{esc}[ \t]*\([^)\n]{{0,160}}\)[ \t]*(?::[^{{=\n]{{0,80}})?\{{",
                line,
            )
            if m_meth:
                kind = "async method" if m_meth.group("async") else "method"
                return kind, _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
            m_prop = re.match(
                rf"^[ \t]*{re.escape(owner)}(?:\.prototype)?\.{esc}[ \t]*=",
                line,
            )
            if m_prop:
                return "method", _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
            return None
        m = re.match(
            rf"^[ \t]*(?:export[ \t]+(?:default[ \t]+)?)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
            rf"(?:(?:public|private|protected|static|readonly|override)[ \t]+)*"
            rf"(?:(?P<async>async)[ \t]+)?"
            rf"(?:(?P<kind>function\*?|class|interface|type|enum)[ \t]+{esc}\b"
            rf"|(?P<vkind>const|let|var)[ \t]+{esc}\b[ \t]*(?::[^=\n]{{0,80}})?="
            rf"|(?P<meth>{esc})[ \t]*\([^)\n]{{0,160}}\)[ \t]*(?::[^{{=\n]{{0,80}})?\{{)",
            line,
        )
        if not m:
            return None
        if m.group("kind"):
            kind = m.group("kind").rstrip("*")
            if m.group("async") and kind == "function":
                kind = "async function"
        elif m.group("vkind"):
            kind = "const"
        else:
            kind = "async method" if m.group("async") else "method"
        sig = _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
        return kind, sig
    if suffix in _GO_SUFFIXES:
        m_func = re.match(
            rf"^[ \t]*func[ \t]+(?:\((?P<recv>[^)]*)\)[ \t]+)?{esc}\b",
            line,
        )
        if m_func:
            recv = (m_func.group("recv") or "").strip()
            if owner and owner not in recv:
                return None
            kind = "method" if recv else "func"
            return kind, _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
        if not owner:
            m_type = re.match(rf"^[ \t]*type[ \t]+{esc}\b[ \t]+(?P<tkind>struct|interface|\S+)", line)
            if m_type:
                tk = m_type.group("tkind")
                kind = tk if tk in ("struct", "interface") else "type"
                return kind, _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
        return None
    if suffix in _RS_SUFFIXES:
        m_rs = re.match(
            rf"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:unsafe[ \t]+)?(?:async[ \t]+)?(?:const[ \t]+)?"
            rf"(?P<kind>fn|struct|enum|trait|type|mod)[ \t]+{esc}\b",
            line,
        )
        if m_rs:
            kind = m_rs.group("kind")
            if owner and kind != "fn":
                return None
            return kind, _cut(line.strip().rstrip("{").strip(), _SIG_MAX)
    return None


def _decode_source(raw: bytes) -> str | None:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return _decode_text(raw)
        except Exception:  # noqa: BLE001
            return None


def _rg_collect(
    base: Path,
    root: Path,
    leaf: str,
    *,
    deadline: float,
) -> tuple[dict[str, tuple[Path, list[tuple[int, str]]]], bool] | None:
    """Use ``rg --json -F -w`` via ``core.procs`` to collect candidate hits fast.

    Returns ``(by_rel, timed_out)`` or ``None`` if ``rg`` is unavailable/errors.
    Never follows symlinks (no ``-L`` / ``--follow``). Positive extension globs
    are emitted BEFORE negative exclusions (including ``**/<skip>/**``) because
    later ``--glob`` arguments take precedence in ripgrep. BLOCKING.
    """
    rg = _rg_binary()
    if not rg:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0.02:
        return {}, True

    from ..core import procs

    cmd: list[str] = [
        rg,
        "--json",
        "--no-ignore",
        "--hidden",
        "--max-filesize",
        str(MAX_FILE_BYTES),
        "-F",
        "-w",
    ]
    if base.is_dir():
        # Positive extension globs MUST precede negative exclusions in ripgrep.
        for suf in sorted(SYMBOL_SUFFIXES):
            cmd.extend(["--glob", f"*{suf}"])
        cmd.extend(["--glob", "!.*/**", "--glob", "!**/.*/**"])
        for skip in sorted(_SKIP_DIRS):
            cmd.extend(["--glob", f"!{skip}/**", "--glob", f"!**/{skip}/**", "--glob", f"!{skip}"])
    else:
        cmd.extend(["--glob", "!.*/**", "--glob", "!**/.*/**"])
    cmd.extend(["-e", leaf, "--", str(base)])

    try:
        res = procs.run(cmd, timeout=max(0.05, remaining))
    except OSError:
        return None

    if not res.timed_out and res.returncode not in (0, 1):
        return None

    by_rel: dict[str, tuple[Path, list[tuple[int, str]]]] = {}
    path_cache: dict[str, tuple[Path, str] | None] = {}
    root_resolved = root.resolve()
    timed_out = bool(res.timed_out)

    for idx, raw_line in enumerate((res.stdout or b"").split(b"\n")):
        if idx and (idx & 63) == 0 and time.monotonic() >= deadline:
            timed_out = True
            break
        if not raw_line.strip():
            continue
        try:
            ev = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "match":
            continue
        data = ev.get("data") or {}
        raw_path = (data.get("path") or {}).get("text")
        if not isinstance(raw_path, str) or not raw_path:
            continue
        cached = path_cache.get(raw_path, False)  # type: ignore[arg-type]
        if cached is False:
            fp = Path(raw_path)
            if not fp.is_absolute():
                fp = (base.parent if base.is_file() else base) / fp
            resolved_entry: tuple[Path, str] | None = None
            if not _is_link_or_junction(fp):
                try:
                    resolved = fp.resolve()
                    rel = _rel(resolved, root_resolved)
                    if rel and resolved.suffix.lower() in SYMBOL_SUFFIXES and ".git" not in Path(rel).parts:
                        resolved_entry = (resolved, rel)
                except OSError:
                    resolved_entry = None
            path_cache[raw_path] = resolved_entry
            cached = resolved_entry
        if cached is None:
            continue
        resolved, rel = cached
        lno = data.get("line_number")
        if not isinstance(lno, int) or lno <= 0:
            continue
        lines_obj = data.get("lines") or {}
        raw_text = lines_obj.get("text")
        if isinstance(raw_text, str):
            line_text = raw_text.rstrip("\r\n")
        elif isinstance(lines_obj.get("bytes"), str):
            try:
                line_text = base64.b64decode(lines_obj["bytes"]).decode("utf-8", errors="replace").rstrip("\r\n")
            except Exception:  # noqa: BLE001
                line_text = ""
        else:
            line_text = ""
        bucket = by_rel.get(rel)
        if bucket is None:
            by_rel[rel] = (resolved, [(lno, line_text)])
        else:
            bucket[1].append((lno, line_text))

    return by_rel, timed_out


def _walk_collect(
    base: Path,
    root: Path,
    leaf: str,
    *,
    deadline: float,
) -> tuple[dict[str, tuple[Path, list[tuple[int, str]]]], str]:
    """Bounded, pruned Python scan with C-speed byte pre-filter when ``rg`` is absent.

    Returns ``(by_rel, trunc_reason)``. BLOCKING.
    """
    by_rel: dict[str, tuple[Path, list[tuple[int, str]]]] = {}
    root_resolved = root.resolve()
    leaf_bytes = leaf.encode("utf-8")
    leaf_rx = re.compile(rf"\b{re.escape(leaf)}\b")
    trunc_reason = ""

    def _scan_one(fp: Path) -> None:
        if _is_link_or_junction(fp):
            return
        if fp.suffix.lower() not in SYMBOL_SUFFIXES:
            return
        try:
            resolved = fp.resolve()
            rel = _rel(resolved, root_resolved)
            if not rel or ".git" in Path(rel).parts:
                return
            st = resolved.stat()
            if st.st_size > MAX_FILE_BYTES:
                return
            raw = resolved.read_bytes()
        except OSError:
            return
        # Fast byte pre-check skips >99% of non-matching files without decoding.
        if leaf_bytes not in raw and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            return
        text = _decode_source(raw)
        if text is None or leaf not in text:
            return
        hits: list[tuple[int, str]] = []
        for lineno, line in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
            if leaf in line and leaf_rx.search(line):
                hits.append((lineno, line))
        if hits:
            by_rel[rel] = (resolved, hits)

    if base.is_file():
        _scan_one(base)
        return by_rel, ""

    stack: list[Path] = [base]
    seen_files = 0
    while stack:
        if time.monotonic() >= deadline:
            trunc_reason = "deadline"
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        subdirs: list[Path] = []
        for ent in entries:
            if time.monotonic() >= deadline:
                trunc_reason = "deadline"
                break
            if _entry_is_link_or_junction(ent):
                continue
            try:
                if ent.is_dir(follow_symlinks=False):
                    if ent.name in _SKIP_DIRS or ent.name.startswith("."):
                        continue
                    subdirs.append(Path(ent.path))
                    continue
                if not ent.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            p = Path(ent.path)
            if p.suffix.lower() not in SYMBOL_SUFFIXES:
                continue
            seen_files += 1
            if seen_files > MAX_SCAN_FILES:
                trunc_reason = "file_limit"
                break
            _scan_one(p)
        if trunc_reason:
            break
        # Push in reverse so alphabetical order pops first.
        for sd in reversed(subdirs):
            stack.append(sd)

    return by_rel, trunc_reason


def lookup_symbol(
    workspace: Path,
    symbol: str,
    *,
    path: str | None = None,
    max_refs: int = DEFAULT_MAX_REFS,
    include_refs: bool = True,
    deadline_s: float = SYMBOL_DEADLINE_S,
) -> SymbolReport:
    """Look up definitions and call-site references for ``symbol`` inside ``workspace``.

    Supports plain names (``plan_tools``) and dotted class members
    (``Billing.charge``). Confined to ``workspace`` via ``safe_path``; skips
    symlinks/junctions and pruned trees. Strictly bounded by ``deadline_s``.
    BLOCKING — call from a worker thread.
    """
    t0 = time.monotonic()
    raw_sym = str(symbol or "").strip()
    if not raw_sym or not _VALID_SYMBOL_RE.match(raw_sym):
        raise ValueError(
            f"invalid `symbol` {symbol!r} — give a valid identifier like 'plan_tools' or 'ClassName.method'"
        )
    ref_cap = max(0, min(int(max_refs), HARD_MAX_REFS))
    budget = max(0.05, min(float(deadline_s), 5.0))
    deadline = t0 + budget

    base = safe_path(workspace, path or ".")
    if path and str(path).strip() not in ("", "."):
        # Check unresolved target and intermediate path segments inside workspace
        # (after `safe_path` has already rejected UNC/network spellings and escapes)
        # because `safe_path` returns a resolved path where `is_symlink()` is False.
        ws_path = Path(workspace)
        raw_p = Path(str(path))
        if raw_p.is_absolute():
            if _is_link_or_junction(raw_p):
                raise PermissionError(f"refusing to traverse symlink/junction: {path}")
            try:
                rel_parts = raw_p.relative_to(ws_path).parts
            except ValueError:
                rel_parts = ()
        else:
            rel_parts = raw_p.parts
        cur = ws_path
        for part in rel_parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if _is_link_or_junction(cur):
                raise PermissionError(f"refusing to traverse symlink/junction: {path}")
    if not base.exists():
        raise FileNotFoundError(f"no such file or folder: {path or '.'}")

    root = workspace.resolve()
    if "." in raw_sym:
        owner, leaf = raw_sym.split(".", 1)
    else:
        owner, leaf = "", raw_sym

    trunc_reason = ""
    if base.is_file():
        by_rel, trunc_reason = _walk_collect(base, root, leaf, deadline=deadline)
    else:
        rg_res = _rg_collect(base, root, leaf, deadline=deadline)
        if rg_res is not None:
            by_rel, timed_out = rg_res
            if timed_out:
                trunc_reason = "deadline"
        else:
            by_rel, trunc_reason = _walk_collect(base, root, leaf, deadline=deadline)

    definitions: list[SymbolDef] = []
    def_locations: set[tuple[str, int]] = set()
    ast_parsed = 0

    py_def_hint = re.compile(rf"\b(?:def|class)\s+{re.escape(leaf)}\b")

    # Pass 1: Extract definitions cleanly (prioritize files whose hit lines look like defs).
    sorted_rels = sorted(by_rel.keys())
    for rel in sorted_rels:
        if len(definitions) >= MAX_DEFS:
            trunc_reason = trunc_reason or "def_limit"
            break
        if time.monotonic() >= deadline:
            trunc_reason = trunc_reason or "deadline"
            break
        resolved, hits = by_rel[rel]
        suffix = resolved.suffix.lower()
        if suffix in _PY_SUFFIXES:
            has_def_line = any(py_def_hint.search(line) for _lno, line in hits)
            if not has_def_line:
                continue
            if ast_parsed >= MAX_AST_FILES:
                trunc_reason = trunc_reason or "file_limit"
                continue
            try:
                raw = resolved.read_bytes()
            except OSError:
                continue
            if len(raw) > MAX_FILE_BYTES:
                continue
            src = _decode_source(raw)
            if src is None:
                continue
            ast_parsed += 1
            for d in _extract_python_defs(src, rel, owner, leaf):
                definitions.append(d)
                def_locations.add((d.path, d.line))
                if len(definitions) >= MAX_DEFS:
                    break
        else:
            for lno, line in hits:
                matched = _non_py_def_match(line, suffix, owner, leaf)
                if matched is not None:
                    kind, sig = matched
                    qname = f"{owner}.{leaf}" if owner else leaf
                    definitions.append(
                        SymbolDef(
                            name=qname,
                            kind=kind,
                            path=rel,
                            line=lno,
                            end_line=lno,
                            signature=sig,
                        )
                    )
                    def_locations.add((rel, lno))
                    if len(definitions) >= MAX_DEFS:
                        break

    # Pass 2: Extract bounded non-definition references.
    references: list[SymbolRef] = []
    total_refs = 0
    if include_refs and ref_cap > 0:
        leaf_rx = re.compile(rf"\b{re.escape(leaf)}\b")
        owner_rx = (
            re.compile(rf"\b{re.escape(owner)}\s*\.\s*{re.escape(leaf)}\b")
            if owner
            else None
        )
        dot_leaf_rx = re.compile(rf"\.\s*{re.escape(leaf)}\b") if owner else None
        checked_refs = 0
        for rel in sorted_rels:
            if time.monotonic() >= deadline:
                trunc_reason = trunc_reason or "deadline"
                break
            _resolved, hits = by_rel[rel]
            for lno, line in hits:
                checked_refs += 1
                if (checked_refs & 63) == 0 and time.monotonic() >= deadline:
                    trunc_reason = trunc_reason or "deadline"
                    break
                if (rel, lno) in def_locations:
                    continue
                if owner_rx is not None:
                    if not (owner_rx.search(line) or (dot_leaf_rx is not None and dot_leaf_rx.search(line))):
                        continue
                elif not leaf_rx.search(line):
                    continue
                total_refs += 1
                if len(references) < ref_cap:
                    references.append(SymbolRef(path=rel, line=lno, text=_cut(line.strip(), _REF_LINE_MAX)))
            if trunc_reason == "deadline":
                break
        if total_refs > len(references) and not trunc_reason:
            trunc_reason = "ref_limit"

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    matched_paths = tuple(sorted({d.path for d in definitions} | {r.path for r in references}))
    return SymbolReport(
        symbol=raw_sym,
        definitions=definitions,
        references=references,
        total_refs=total_refs,
        truncated=bool(trunc_reason),
        reason=trunc_reason,
        elapsed_ms=elapsed_ms,
        matched_paths=matched_paths,
    )


def render_symbol_report(report: SymbolReport) -> str:
    """Format a :class:`SymbolReport` into compact, line-numbered text."""
    lines: list[str] = []
    if not report.definitions and not report.references:
        base = f"Symbol `{report.symbol}`: no definitions or references found."
        if report.truncated and report.reason:
            base += f"\n[search stopped early ({report.reason}) after {report.elapsed_ms:.0f} ms — pass `path` to narrow]"
        return base

    lines.append(f"Symbol `{report.symbol}`:")
    if report.definitions:
        lines.append(f"Definitions ({len(report.definitions)}):")
        for d in report.definitions:
            span = f"L{d.line}-L{d.end_line}" if d.end_line > d.line else f"L{d.line}"
            lines.append(f"  {d.path}:{span} [{d.kind}] {d.signature}")
            if d.docstring:
                lines.append(f"    {d.docstring}")
    else:
        lines.append("Definitions (0): none found")

    if report.references:
        ref_head = (
            f"References ({len(report.references)} of {report.total_refs}):"
            if report.total_refs > len(report.references)
            else f"References ({len(report.references)}):"
        )
        lines.append(ref_head)
        for r in report.references:
            lines.append(f"  {r.path}:{r.line}: {r.text}")

    if report.truncated and report.reason:
        if report.reason == "ref_limit":
            lines.append(
                f"[showing first {len(report.references)} of {report.total_refs} references; "
                "pass `max_refs` or `path` to narrow]"
            )
        else:
            lines.append(
                f"[search truncated ({report.reason}) after {report.elapsed_ms:.0f} ms — pass `path` to narrow]"
            )
    return "\n".join(lines)


__all__ = [
    "DEFAULT_MAX_REFS",
    "HARD_MAX_REFS",
    "MAX_DEFS",
    "MAX_FILE_BYTES",
    "MAX_SCAN_FILES",
    "SYMBOL_DEADLINE_S",
    "SYMBOL_SUFFIXES",
    "SymbolDef",
    "SymbolRef",
    "SymbolReport",
    "lookup_symbol",
    "render_symbol_report",
]
