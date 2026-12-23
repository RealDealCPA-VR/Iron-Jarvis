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

import json
import re
import shutil
import tomllib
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
#: Fast TypeScript / Ruff checks are strictly capped at 2.0s.
TS_TIMEOUT_S = 2.0
RUFF_TIMEOUT_S = 2.0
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


def _check_python(source: str, name: str) -> str:
    try:
        compile(source, name, "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        return f"Check: {type(exc).__name__}{where}: {_cut(exc.msg)}"
    except ValueError as exc:  # a NUL byte in the source
        return f"Check: the file does not parse: {_cut(str(exc))}"
    return PARSES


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


def _check_python_ruff(path: Path) -> str | None:
    """Optional fast Ruff check (``E9,F63,F7,F82`` — syntax & undefined-name
    errors only) after Python ``compile()`` passes. Returns an error line ONLY
    when ruff reports an issue; returns ``None`` if ruff is absent, clean,
    timed out, or errored (so callers emit exact :data:`PARSES`)."""
    ruff = shutil.which("ruff")
    if not ruff:
        return None
    from ..core import procs

    try:
        res = procs.run(
            [
                ruff, "check", "--isolated", "--output-format=concise",
                "--select", "E9,F63,F7,F82", "--no-fix", "--no-cache", "--quiet",
                str(path),
            ],
            timeout=RUFF_TIMEOUT_S,
        )
    except OSError:
        return None
    if res.timed_out or res.returncode != 1:
        return None
    out = procs.text(res.stdout, encoding="utf-8") or procs.text(res.stderr, encoding="utf-8")
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    if not first:
        return None
    return f"Check: {_cut(first)}"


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


def check_file(path: str | Path) -> str | None:
    """The one check line for ``path``, or ``None`` when its type has no check
    (or node/esbuild is missing for a ``.js``/``.ts`` file). BLOCKING; never raises."""
    p = Path(str(path))
    suffix = p.suffix.lower()
    if suffix not in CODE_SUFFIXES:
        return None
    try:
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
            source = raw.decode("utf-16")
        else:
            source = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "Check: the file is not UTF-8 text, so it could not be checked"
    except OSError:
        return None
    except Exception:  # noqa: BLE001 — a check never fails the write
        return None
    try:
        if suffix in PYTHON_SUFFIXES:
            py_res = _check_python(source, p.name)
            if py_res == PARSES:
                ruff_err = _check_python_ruff(p)
                if ruff_err:
                    return ruff_err
            return py_res
        if suffix in JSON_SUFFIXES:
            return _check_json(source)
        if suffix in TOML_SUFFIXES:
            return _check_toml(source)
    except Exception:  # noqa: BLE001
        return None
    return None


def check_files(paths: list[tuple[str, str | Path]]) -> str | None:
    """ONE line for several written files (``apply_patch``): ``[(label,
    path), ...]``. Every file parses → the plain line (a count when more than
    one); otherwise each failing file named with its own message. ``None``
    when no file had a check. BLOCKING; never raises."""
    results: list[tuple[str, str]] = []
    for label, path in paths:
        line = check_file(path)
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


async def check_line(path: str | Path) -> str | None:
    """:func:`check_file` off the event loop; ``None`` on any failure."""
    import asyncio

    try:
        return await asyncio.to_thread(check_file, path)
    except Exception:  # noqa: BLE001 — a check never fails the write
        return None


def with_check(output: str, line: str | None) -> str:
    """``output`` with the check line appended (unchanged when there is none)."""
    if not line:
        return output
    return f"{output}\n{line}" if output else line
