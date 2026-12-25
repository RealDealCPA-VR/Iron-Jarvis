"""Check a code file right after a tool wrote it (v1.364.0, IJ harness).

Codex's system prompt tells its model not to re-read a file after
``apply_patch`` because a failed patch says so; Claude Code shows its model
diagnostics after an edit. The IJ harness does the cheap, honest part of
both: after ``write_file``, ``edit_file``, ``multi_edit``, ``apply_patch`` or
``notebook_edit`` writes a CODE file, a fast syntax check for its type runs
and ONE line rides the tool output:

* ``Check: the file parses.``
* ``Check: SyntaxError at line 12: invalid syntax``

Rules: never on the event loop (callers run :func:`check_file` in a worker
thread), bounded (a file over :data:`MAX_CHECK_BYTES` is skipped and says so;
a Python file over :data:`MAX_PY_CHECK_BYTES` gets no line at all;
``node --check`` goes through ``core.procs`` with a timeout), and NEVER fails
the write — a check that cannot run says nothing or says it was skipped.

``.py`` is compiled in memory (``compile``: no ``.pyc`` is written), ``.json``
/ ``.ipynb`` parsed, ``.toml`` read with ``tomllib``, and ``.js`` / ``.mjs`` /
``.cjs`` checked with ``node --check`` only when node is on PATH.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import tomllib
import warnings
from pathlib import Path

#: A bigger file is not checked (a generated bundle, a data dump).
MAX_CHECK_BYTES = 2_000_000
#: A bigger PYTHON file is not checked and gets NO line (v1.367.0, the Phase 1
#: review): ``compile`` holds the GIL for its whole run — ~0.5 s on a 1.6 MB
#: file, which stalls the daemon's event loop for every request while it runs.
#: 256 KB compiles in a few tens of milliseconds; a hand-written module is
#: far below it, a generated one is not worth the stall.
MAX_PY_CHECK_BYTES = 256 * 1024
#: ``node --check`` is given this long.
NODE_TIMEOUT_S = 10.0
#: Fast TypeScript syntax checks are strictly capped at 2.0s.
TS_TIMEOUT_S = 2.0
#: Single-file ``ruff check --select F,E9`` semantic lint cap (seconds).
RUFF_TIMEOUT_S = 0.35
#: Maximum ruff semantic diagnostics included in one ``Check:`` line.
RUFF_MAX_ISSUES = 3
#: The message part of a failing line is cut to this.
_MSG_MAX = 160

PYTHON_SUFFIXES = frozenset({".py", ".pyw"})
JSON_SUFFIXES = frozenset({".json", ".ipynb"})
TOML_SUFFIXES = frozenset({".toml"})
JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs"})
TS_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts"})
CODE_SUFFIXES = PYTHON_SUFFIXES | JSON_SUFFIXES | TOML_SUFFIXES | JS_SUFFIXES | TS_SUFFIXES

PARSES = "Check: the file parses."


def is_code_file(path: str | Path) -> bool:
    """Whether a check exists for this file's type."""
    return Path(str(path)).suffix.lower() in CODE_SUFFIXES


def _cut(text: str) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= _MSG_MAX else flat[: _MSG_MAX - 1] + "…"


def _check_python_ast(source: str, name: str) -> str | None:
    """Fast, pure in-process Python AST sanity pass after ``compile()`` passes.

    NEVER spawns any subprocess (project-level ``ruff`` runs once at turn
    finish via ``harness/checkers.py``). Flags only zero-false-positive bugs
    that are always mistakes in Python:
      * ``assert (a, b)`` — non-empty tuple assertion test (always truthy);
      * ``if (a, b):`` — non-empty tuple condition (always truthy);
      * ``x is "s"`` / ``x is 123`` — identity check on a non-singleton literal.
    Returns ``None`` when clean so callers emit exact :data:`PARSES`.
    """
    try:
        tree = ast.parse(source, filename=name, mode="exec")
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Tuple) and len(node.test.elts) > 0:
            where = f" at line {node.lineno}" if getattr(node, "lineno", None) else ""
            return f"Check: assert test is a non-empty tuple{where} (always true)"
        if isinstance(node, ast.If) and isinstance(node.test, ast.Tuple) and len(node.test.elts) > 0:
            where = f" at line {node.lineno}" if getattr(node, "lineno", None) else ""
            return f"Check: if condition is a non-empty tuple{where} (always true)"
        if isinstance(node, ast.Compare):
            for op, comp in zip(node.ops, node.comparators):
                if isinstance(op, (ast.Is, ast.IsNot)) and isinstance(comp, ast.Constant):
                    val = comp.value
                    if val is not None and not isinstance(val, bool) and val is not Ellipsis:
                        where = f" at line {node.lineno}" if getattr(node, "lineno", None) else ""
                        op_word = "is" if isinstance(op, ast.Is) else "is not"
                        return f"Check: '{op_word}' with a literal{where} (use '==' or '!=' instead)"
        if isinstance(node, ast.Dict) and len(node.keys) >= 2:
            seen_keys: set[tuple[type, object]] = set()
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, (str, int, bytes)) and not isinstance(key.value, bool):
                    sig = (type(key.value), key.value)
                    if sig in seen_keys:
                        where = f" at line {key.lineno}" if getattr(key, "lineno", None) else ""
                        return f"Check: duplicate dict key {key.value!r}{where}"
                    seen_keys.add(sig)
    return None


_RUFF_CONCISE_RE = re.compile(r":(\d+)(?::\d+)?:\s+((?:F|E9)\d+)\s+(.+)$")


def _check_python_ruff(path: Path) -> str | None:
    """Optional sub-350ms single-file ``ruff check --select F,E9`` semantic lint.

    Runs only when ``semantic=True`` is requested (coding-session edits) and
    ``ruff`` is on PATH. Returns ``None`` when clean, unavailable, timed out,
    or unparseable so callers emit exact :data:`PARSES` and never fail a write.
    BLOCKING — call from a worker thread.
    """
    if not path.is_file():
        return None
    ruff = shutil.which("ruff")
    if not ruff:
        return None
    from ..core import procs

    try:
        res = procs.run(
            [
                ruff,
                "check",
                "--no-cache",
                "--select",
                "F,E9",
                "--output-format",
                "concise",
                "--no-fix",
                "--",
                str(path),
            ],
            timeout=RUFF_TIMEOUT_S,
        )
    except OSError:
        return None
    if res.timed_out or res.returncode == 0:
        return None
    out = procs.text(res.stdout, encoding="utf-8")
    issues: list[str] = []
    for raw_ln in out.splitlines():
        m = _RUFF_CONCISE_RE.search(raw_ln.strip())
        if not m:
            continue
        lineno, code, msg = m.group(1), m.group(2), m.group(3).strip()
        issues.append(f"line {lineno} {code} {msg}")
        if len(issues) >= RUFF_MAX_ISSUES:
            break
    if not issues:
        return None
    return f"Check: {_cut('; '.join(issues))}"


def _check_python(
    source: str,
    name: str,
    *,
    path: "Path | None" = None,
    semantic: bool = False,
) -> str:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            compile(source, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        return f"Check: {type(exc).__name__}{where}: {_cut(exc.msg)}"
    except ValueError as exc:  # a NUL byte in the source
        return f"Check: the file does not parse: {_cut(str(exc))}"
    ast_err = _check_python_ast(source, name)
    if ast_err:
        return ast_err
    if semantic and path is not None:
        ruff_err = _check_python_ruff(path)
        if ruff_err:
            return ruff_err
    return PARSES


_REAL_CHECK_PYTHON = _check_python


def _check_json(source: str) -> str:
    try:
        json.loads(source)
    except json.JSONDecodeError as exc:
        return f"Check: JSON error at line {exc.lineno}, column {exc.colno}: {_cut(exc.msg)}"
    return PARSES


def _check_toml(source: str) -> str:
    try:
        tomllib.loads(source)
    except tomllib.TOMLDecodeError as exc:
        return f"Check: TOML error: {_cut(str(exc))}"
    return PARSES


_NODE_LINE = re.compile(r":(\d+)\s*$")


def _check_js(path: Path) -> str | None:
    node = shutil.which("node")
    if not node:
        return None  # no node on PATH: no check, and no line about it
    from ..core import procs

    try:
        res = procs.run([node, "--check", str(path)], timeout=NODE_TIMEOUT_S)
    except OSError:
        return None
    if res.timed_out:
        return f"Check: skipped — node --check took over {NODE_TIMEOUT_S:g} s"
    if res.returncode == 0:
        return PARSES
    err = procs.text(res.stderr, encoding="utf-8")
    lines = [ln for ln in err.splitlines() if ln.strip()]
    lineno = ""
    if lines:
        m = _NODE_LINE.search(lines[0])
        if m:
            lineno = f" at line {m.group(1)}"
    msg = next((ln.strip() for ln in lines if re.match(r"^\w*Error\b", ln.strip())), "")
    if msg:
        kind, _, rest = msg.partition(":")
        return f"Check: {kind.strip()}{lineno}: {_cut(rest.strip() or msg)}"
    return f"Check: node --check failed{lineno}"


def _check_ts(path: Path) -> str | None:
    """Fast TypeScript syntax check (2.0s cap via ``core.procs.run``).

    Tries ``esbuild`` first (supports ``.ts``/``.tsx``/``.mts``/``.cts`` in
    milliseconds), else ``node --experimental-strip-types --check`` for
    non-JSX ``.ts``/``.mts``/``.cts``. Returns ``None`` cleanly when no checker
    is available, unsupported, or timed out."""
    from ..core import procs

    suffix = path.suffix.lower()
    esbuild = shutil.which("esbuild")
    if esbuild:
        loader = "tsx" if suffix == ".tsx" else "ts"
        try:
            res = procs.run(
                [esbuild, str(path), f"--loader={loader}", "--log-level=error"],
                timeout=TS_TIMEOUT_S,
            )
        except OSError:
            return None
        if res.timed_out:
            return None
        if res.returncode == 0:
            return PARSES
        err = procs.text(res.stderr, encoding="utf-8") or procs.text(res.stdout, encoding="utf-8")
        first = next((ln.strip() for ln in err.splitlines() if ln.strip()), "")
        return f"Check: TypeScript syntax error: {_cut(first)}" if first else "Check: TypeScript syntax error"

    if suffix != ".tsx":
        node = shutil.which("node")
        if node:
            try:
                res = procs.run(
                    [node, "--experimental-strip-types", "--check", str(path)],
                    timeout=TS_TIMEOUT_S,
                )
            except OSError:
                return None
            if res.timed_out:
                return None
            if res.returncode == 0:
                return PARSES
            err = procs.text(res.stderr, encoding="utf-8")
            low = err.lower()
            if (
                "bad option" in low
                or "unknown option" in low
                or "invalid option" in low
                or "unsupported_typescript_syntax" in low
                or "strip-only" in low
                or "cannot use import statement outside a module" in low
            ):
                return None
            # Skip Node experimental warning banners before finding location & error line.
            lines = [
                ln for ln in err.splitlines()
                if ln.strip()
                and not ln.lstrip().startswith("(node:")
                and not ln.lstrip().startswith("(Use `node ")
            ]
            lineno = ""
            if lines:
                m = _NODE_LINE.search(lines[0])
                if m:
                    lineno = f" at line {m.group(1)}"
            msg = next((ln.strip() for ln in lines if re.match(r"^\w*Error\b", ln.strip())), "")
            if msg:
                kind, _, rest = msg.partition(":")
                return f"Check: {kind.strip()}{lineno}: {_cut(rest.strip() or msg)}"
            return f"Check: TypeScript check failed{lineno}"
    return None


def check_file(
    path: str | Path,
    *,
    source: "str | None" = None,
    semantic: bool = False,
) -> str | None:
    """The one check line for ``path``, or ``None`` when its type has no check
    (or node/esbuild is missing for a ``.js``/``.ts`` file). When ``source`` is
    supplied for in-process formats (Python/JSON/TOML), checks it directly
    without re-reading the file from disk. When ``semantic=True`` for Python,
    runs a bounded sub-350ms ``ruff check --select F,E9`` pass after syntax and
    AST checks pass (still returning :data:`PARSES` when clean, missing, or
    timed out). BLOCKING; never raises."""
    p = Path(str(path))
    suffix = p.suffix.lower()
    if suffix not in CODE_SUFFIXES:
        return None
    try:
        if suffix in JS_SUFFIXES or suffix in TS_SUFFIXES or source is None:
            size = p.stat().st_size
            if suffix in PYTHON_SUFFIXES and size > MAX_PY_CHECK_BYTES:
                return None  # v1.367.0: no compile, and no line about it
            if size > MAX_CHECK_BYTES:
                return f"Check: skipped — the file is over {MAX_CHECK_BYTES // 1_000_000} MB"
            if suffix in JS_SUFFIXES:
                return _check_js(p)
            if suffix in TS_SUFFIXES:
                return _check_ts(p)
            raw = p.read_bytes()
            if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                text = raw.decode("utf-16")
            else:
                text = raw.decode("utf-8-sig")
        else:
            size = len(source.encode("utf-8", errors="replace"))
            if suffix in PYTHON_SUFFIXES and size > MAX_PY_CHECK_BYTES:
                return None  # v1.367.0: no compile, and no line about it
            if size > MAX_CHECK_BYTES:
                return f"Check: skipped — the file is over {MAX_CHECK_BYTES // 1_000_000} MB"
            text = source.lstrip("\ufeff")
    except UnicodeDecodeError:
        return "Check: the file is not UTF-8 text, so it could not be checked"
    except OSError:
        return None
    except Exception:  # noqa: BLE001 — a check never fails the write
        return None
    try:
        if suffix in PYTHON_SUFFIXES:
            if _check_python is _REAL_CHECK_PYTHON:
                return _check_python(text, p.name, path=p, semantic=semantic)
            return _check_python(text, p.name)
        if suffix in JSON_SUFFIXES:
            return _check_json(text)
        if suffix in TOML_SUFFIXES:
            return _check_toml(text)
    except Exception:  # noqa: BLE001
        return None
    return None


_REAL_CHECK_FILE = check_file


def check_line_sync(
    path: str | Path,
    *,
    source: "str | None" = None,
    semantic: bool = False,
) -> str | None:
    """Synchronous :func:`check_file` wrapper that never raises and stays
    compatible with 1-argument monkeypatches on :func:`check_file`."""
    try:
        if check_file is _REAL_CHECK_FILE:
            return check_file(path, source=source, semantic=semantic)
        return check_file(path)
    except Exception:  # noqa: BLE001 — a check never fails the write
        return None


def check_files(
    paths: list[tuple[str, str | Path]],
    *,
    semantic: bool = False,
) -> str | None:
    """ONE line for several written files (``apply_patch``): ``[(label,
    path), ...]``. Every file parses → the plain line (a count when more than
    one); otherwise each failing file named with its own message. ``None``
    when no file had a check. BLOCKING; never raises."""
    results: list[tuple[str, str]] = []
    for label, path in paths:
        line = check_file(path, semantic=semantic) if check_file is _REAL_CHECK_FILE else check_file(path)
        if line is not None:
            results.append((label, line))
    if not results:
        return None
    bad = [(label, line) for label, line in results if line != PARSES]
    if not bad:
        if len(results) == 1:
            return PARSES
        return f"Check: all {len(results)} changed code files parse."
    parts = [f"{label}: {line[len('Check: '):]}" for label, line in bad]
    return "Check: " + "; ".join(parts)


async def check_line(
    path: str | Path,
    *,
    source: "str | None" = None,
    semantic: bool = False,
) -> str | None:
    """:func:`check_file` off the event loop; ``None`` on any failure."""
    import asyncio

    try:
        return await asyncio.to_thread(check_line_sync, path, source=source, semantic=semantic)
    except Exception:  # noqa: BLE001 — a check never fails the write
        return None


def with_check(output: str, line: str | None) -> str:
    """``output`` with the check line appended (unchanged when there is none)."""
    if not line:
        return output
    return f"{output}\n{line}" if output else line
