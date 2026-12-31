"""Fast local pre-CI gate for Iron Jarvis (~6-15s in --diff mode).

Runs all deterministic lockstep, syntax, generator, typecheck, and static/diff
hygiene checks locally with ZERO network calls, ZERO browser/daemon launches,
and ZERO full-suite pytest/vitest runs.

Usage:
    uv run python scripts/pre_ci_check.py [--diff | --all] [--base origin/master]
                                          [--skip-tsc | --require-tsc] [--lint]

Exit codes:
    0 — all executed checks passed (conditional skips allowed unless --require-tsc)
    1 — one or more checks failed
"""

from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Callable


REPO_ROOT = Path(__file__).resolve().parents[1]

#: Always-fast generators (<1s each) that support ``--check``.
FAST_GENERATORS: tuple[tuple[str, str], ...] = (
    ("gen_agent_rules", "scripts/gen_agent_rules.py"),
    ("gen_kit_contract", "scripts/gen_kit_contract.py"),
    ("gen_changelog", "scripts/gen_changelog.py"),
    ("gen_closing_offer_ts", "scripts/gen_closing_offer_ts.py"),
    ("gen_subscription_clis", "scripts/gen_subscription_clis.py"),
    ("gen_answer_yardstick", "scripts/gen_answer_yardstick.py"),
    ("gen_answer_yardstick_hard", "scripts/gen_answer_yardstick_hard.py"),
)

#: Medium generators (~3.5-4.6s each); gated in --diff mode on relevant files.
MEDIUM_GENERATORS: tuple[tuple[str, str], ...] = (
    ("gen_tool_words", "scripts/gen_tool_words.py"),
    ("gen_capability_phrasings", "scripts/gen_capability_phrasings.py"),
)

_MEDIUM_GEN_FILES = frozenset({
    "dashboard/lib/builtinToolWords.ts",
    "dashboard/lib/toolWords.ts",
    "desktop/main.js",
    "scripts/gen_tool_words.py",
    "scripts/gen_capability_phrasings.py",
})

_DEP_GRAPH_TRIGGER_FILES = frozenset({
    "pyproject.toml",
    "dashboard/package.json",
    "scripts/gen_agent_rules.py",
    "scripts/gen_dep_graph.py",
    "docs/DEPENDENCIES.md",
})

#: H-37 allowlist: exact 4 modules permitted to call ``load_map(`` directly
#: (must stay in sync with ``tests/test_h37_real_folders.py::_RECORDED_READERS``).
_LOAD_MAP_RECORDED_READERS = frozenset({
    "workmap/clients/store.py",
    "workmap/clients/wall.py",
    "settings/records_clients.py",
    "documents/sort_memory.py",
})

_LOAD_MAP_CALL_RE = re.compile(r"\bload_map\(")

#: Known pre-existing bare ``os.path.isjunction(`` calls in ``src/iron_jarvis/``
#: (baseline ratchet until safe_paths consolidation removes them).
_LEGACY_BARE_ISJUNCTION_MAX: dict[str, int] = {
    "harness/branches.py": 4,
    "motivation/notices.py": 1,
    "skills/native.py": 1,
}

#: Modularity ratchet: hard LF-normalized line ceilings on the largest legacy
#: monoliths (Track 0). New features must land in focused domain modules with
#: only thin wiring hooks here; lower a ceiling whenever a file shrinks.
_MONOLITH_LINE_CEILINGS: dict[str, int] = {
    "dashboard/app/chat/page.tsx": 19500,
    "src/iron_jarvis/daemon/chat_turn.py": 18000,
    "src/iron_jarvis/daemon/routes/chat.py": 10700,
    "src/iron_jarvis/agents/runtime.py": 8000,
    "src/iron_jarvis/daemon/routes/build.py": 7700,
    "src/iron_jarvis/hosted/service.py": 7150,
    "src/iron_jarvis/daemon/app.py": 5760,
    "src/iron_jarvis/platform.py": 4560,
}

#: Clean modular Python packages/files that must never pull in legacy monoliths.
_MODULAR_PY_BOUNDARIES: tuple[str, ...] = (
    "src/iron_jarvis/kits/",
    "src/iron_jarvis/core/trace.py",
    "src/iron_jarvis/core/faults.py",
)
_FORBIDDEN_PY_IMPORT_PREFIXES: tuple[str, ...] = (
    "iron_jarvis.daemon.chat_turn",
    "iron_jarvis.daemon.routes",
    "iron_jarvis.agents.runtime",
    "iron_jarvis.hosted.service",
)

#: Clean modular dashboard surfaces that must never import from the chat monolith.
_MODULAR_TS_BOUNDARIES: tuple[str, ...] = (
    "dashboard/components/canvas/",
    "dashboard/components/plugins/",
    "dashboard/components/settings/MaintenanceIssuesCard.tsx",
)
_FORBIDDEN_TS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:type\s+)?[^;"']*?\bfrom\s+|import\s+|export\s+[^;"']*?\bfrom\s+|import\s*\(\s*)['"](?:@/app/chat/page|(?:\.\./)+app/chat/page)['"]"""
)

#: GitHub secret-scanning shapes (zero tolerance across the entire repo,
#: matching ``tests/test_no_secret_shaped_values_v14340.py``).
GITHUB_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "MongoDB Atlas password URI",
        re.compile(r"mongodb(\+srv)?://[^\s\"'/@]+:[^\s\"'@]+@[^\s\"'/]*mongodb\.net"),
    ),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("Telegram bot token", re.compile(r"\b[0-9]{8,10}:AA[0-9A-Za-z_-]{33}\b")),
)

#: Broader secret-shaped literal patterns enforced strictly on added diff lines
#: (and ratcheted in --all mode).
BROAD_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    *GITHUB_SECRET_PATTERNS,
    ("OpenAI/Anthropic key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}")),
    ("GitHub classic token", re.compile(r"\bgh[po]_[A-Za-z0-9]{36}\b")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{15,}")),
    (
        "PEM private key header",
        re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----"),
    ),
)

_SPACED_DASH_RE = re.compile(r"\s[\u2014\u2013]\s")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_POLISHED_DASHBOARD_FILES: tuple[str, ...] = (
    "dashboard/components/capability/ProposalsCard.tsx",
    "dashboard/components/memory/baseCatalog.ts",
    "dashboard/components/memory/LongTerm.tsx",
    "dashboard/components/memory/ImportFromAI.tsx",
)

_IMPORT_LINE_RE = re.compile(r"^\s*(?:import\s+\S|from\s+\S+\s+import\s+)")
_ROUTE_DEC_RE = re.compile(
    r"^\s*@(?:app|router)\.(?:get|post|put|patch|delete|websocket|api_route)\("
)

_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".svg", ".woff", ".woff2",
    ".ttf", ".eot", ".otf", ".pdf", ".zip", ".gz", ".tar", ".whl", ".exe",
    ".dll", ".so", ".dylib", ".pyd", ".pyc", ".db", ".sqlite", ".sqlite3",
    ".onnx", ".bin", ".mp3", ".wav", ".ogg", ".mp4", ".xlsx", ".xls", ".docx",
    ".pptx",
})


@dataclass
class CheckResult:
    name: str
    status: str  # "PASS" | "FAIL" | "SKIP"
    elapsed_s: float
    detail: str = ""


def _subproc_env(repo: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for child processes: pin ``PYTHONPATH=<repo>/src`` so
    worktrees never import another checkout's editable install, and set
    ``PYTHONDONTWRITEBYTECODE=1``."""
    env = dict(os.environ)
    src_path = str(repo / "src")
    prev_pypath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{prev_pypath}" if prev_pypath else src_path
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _read_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _run_timed(name: str, fn: Callable[[], tuple[str, str]]) -> CheckResult:
    t0 = time.perf_counter()
    try:
        status, detail = fn()
    except Exception as exc:  # noqa: BLE001
        status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
    return CheckResult(name=name, status=status, elapsed_s=time.perf_counter() - t0, detail=detail)


def _run_cmd(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _trim_output(proc: subprocess.CompletedProcess[str], limit: int = 600) -> str:
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if len(combined) <= limit:
        return combined
    return combined[:limit] + "... [truncated]"


# --------------------------------------------------------------------------- #
# Git diff discovery (strictly local, zero network)
# --------------------------------------------------------------------------- #


def resolve_base_ref(repo: Path, preferred: str) -> str | None:
    """Resolve a valid git commit/ref for diff comparison without network."""
    if not (repo / ".git").exists() or shutil.which("git") is None:
        return None
    candidates = [preferred]
    if preferred != "master":
        candidates.append("master")
    candidates.append("HEAD")
    for ref in candidates:
        if not ref:
            continue
        r = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode == 0 and r.stdout.strip():
            return ref
    return None


def collect_diff_state(
    repo: Path, base_ref: str | None
) -> tuple[list[str], dict[str, list[tuple[int, str]]], list[str]]:
    """Return ``(touched_files, added_lines_by_file, changed_lines_all)``.

    Covers committed changes since ``base_ref``, staged/unstaged modifications,
    and untracked non-ignored files. Paths are POSIX relative to *repo*.
    """
    if base_ref is None or shutil.which("git") is None:
        return [], {}, []

    touched_set: set[str] = set()
    added_by_file: dict[str, list[tuple[int, str]]] = {}
    changed_lines: list[str] = []

    def _parse_unified_diff(diff_text: str) -> None:
        cur_file: str | None = None
        cur_lineno = 0
        for raw in diff_text.splitlines():
            if raw.startswith("+++ b/"):
                cur_file = raw[6:].strip()
                touched_set.add(cur_file)
            elif raw.startswith("@@ "):
                m = re.search(r"\+(\d+)", raw)
                cur_lineno = int(m.group(1)) if m else 0
            elif cur_file is not None:
                if raw.startswith("+") and not raw.startswith("+++"):
                    line_txt = raw[1:]
                    added_by_file.setdefault(cur_file, []).append((cur_lineno, line_txt))
                    changed_lines.append(line_txt)
                    cur_lineno += 1
                elif raw.startswith("-") and not raw.startswith("---"):
                    changed_lines.append(raw[1:])
                elif not raw.startswith("\\"):
                    cur_lineno += 1

    # Diff working tree directly against merge-base (or base_ref) so committed,
    # staged, and unstaged edits are captured once without double-counting.
    mb = subprocess.run(
        ["git", "merge-base", base_ref, "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=15,
    )
    diff_target = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else base_ref

    diff_proc = subprocess.run(
        ["git", "diff", "--unified=0", "--no-color", diff_target],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if diff_proc.returncode == 0:
        _parse_unified_diff(diff_proc.stdout)

    # Also include untracked non-ignored files so brand-new files are checked!
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if untracked.returncode == 0:
        for rel in untracked.stdout.splitlines():
            rel = rel.strip().replace("\\", "/")
            if not rel:
                continue
            p = repo / rel
            if not p.is_file():
                continue
            touched_set.add(rel)
            if p.suffix.lower() in _BINARY_SUFFIXES:
                continue
            try:
                lines = _read_lf(p).split("\n")
            except (OSError, UnicodeDecodeError):
                continue
            pairs = [(idx, ln) for idx, ln in enumerate(lines, 1)]
            added_by_file[rel] = pairs
            changed_lines.extend(lines)

    existing_touched = sorted(rel for rel in touched_set if (repo / rel).is_file())
    return existing_touched, added_by_file, changed_lines


# --------------------------------------------------------------------------- #
# Stage 1 checks (lockstep, syntax, generators)
# --------------------------------------------------------------------------- #


def check_iron_proxy_bundle(repo: Path) -> tuple[str, str]:
    """Verify vendored ``iron-proxy.mjs`` and ``SOURCE.txt`` pure-LF, exact
    SHA-256, ``POST /iron/adopt`` handler, ``.gitattributes`` ``-text`` pin,
    and ``node --check``."""
    vendor_dir = repo / "desktop" / "vendor" / "iron-proxy"
    proxy_path = vendor_dir / "iron-proxy.mjs"
    source_path = vendor_dir / "SOURCE.txt"
    gitattrs_path = repo / ".gitattributes"

    if not proxy_path.is_file() or not source_path.is_file():
        return "FAIL", f"missing iron-proxy bundle or SOURCE.txt under {vendor_dir}"

    proxy_raw = proxy_path.read_bytes()
    source_raw = source_path.read_bytes()

    errors: list[str] = []
    if b"\r" in proxy_raw:
        errors.append("iron-proxy.mjs contains CR byte(s); must stay pure LF")
    if b"\r" in source_raw:
        errors.append("SOURCE.txt contains CR byte(s); must stay pure LF")

    source_text = source_raw.decode("utf-8", errors="replace")
    sha_match = re.search(r"^sha256:\s*([0-9a-f]{64})\s*$", source_text, re.MULTILINE)
    actual_sha = hashlib.sha256(proxy_raw).hexdigest()
    if not sha_match:
        errors.append("SOURCE.txt missing valid sha256: <64-hex> line")
    elif sha_match.group(1) != actual_sha:
        errors.append(
            f"iron-proxy.mjs sha256 mismatch: actual={actual_sha} SOURCE.txt={sha_match.group(1)}"
        )

    if b'if (sub === "adopt" && method === "POST")' not in proxy_raw:
        errors.append("iron-proxy.mjs missing POST /iron/adopt handler")

    if gitattrs_path.is_file():
        ga_text = _read_lf(gitattrs_path)
        if "desktop/vendor/iron-proxy/** -text" not in ga_text:
            errors.append(".gitattributes missing 'desktop/vendor/iron-proxy/** -text' pin")
    else:
        errors.append("missing .gitattributes")

    node = shutil.which("node")
    if node is not None:
        proc = _run_cmd([node, "--check", str(proxy_path)], cwd=repo, env=dict(os.environ), timeout=30)
        if proc.returncode != 0:
            errors.append(f"node --check iron-proxy.mjs failed: {_trim_output(proc, 300)}")

    if errors:
        return "FAIL", "; ".join(errors)
    return "PASS", f"pure LF, sha256={actual_sha[:12]}..., adopt OK"


def check_desktop_js_syntax(repo: Path) -> tuple[str, str]:
    """Run ``node --check`` on every ``desktop/*.js`` file (all 10 files)."""
    node = shutil.which("node")
    if node is None:
        return "SKIP", "node not on PATH"
    desktop_dir = repo / "desktop"
    js_files = sorted(desktop_dir.glob("*.js"))
    if not js_files:
        return "FAIL", "no desktop/*.js files found"
    env = dict(os.environ)
    failures: list[str] = []
    for path in js_files:
        proc = _run_cmd([node, "--check", str(path)], cwd=repo, env=env, timeout=30)
        if proc.returncode != 0:
            failures.append(f"{path.name}: {_trim_output(proc, 200)}")
    if failures:
        return "FAIL", "; ".join(failures)
    return "PASS", f"{len(js_files)} desktop/*.js files OK"


def check_chrome_addon_hygiene(repo: Path) -> tuple[str, str]:
    """Run ``extensions/chrome/scripts/verify-id.mjs`` and verify neither
    ``extensions/chrome/node_modules`` nor ``extensions/chrome/dist`` is tracked."""
    errors: list[str] = []
    verify_script = repo / "extensions" / "chrome" / "scripts" / "verify-id.mjs"
    node = shutil.which("node")
    if not verify_script.is_file():
        errors.append("missing extensions/chrome/scripts/verify-id.mjs")
    elif node is not None:
        proc = _run_cmd([node, str(verify_script)], cwd=repo, env=dict(os.environ), timeout=30)
        if proc.returncode != 0:
            errors.append(f"verify-id.mjs failed: {_trim_output(proc, 300)}")

    if (repo / ".git").exists() and shutil.which("git") is not None:
        tracked = _run_cmd(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=repo,
            env=dict(os.environ),
            timeout=15,
        )
        if tracked.returncode != 0:
            errors.append(f"git ls-files failed: {_trim_output(tracked, 200)}")
        elif tracked.stdout.strip():
            sample = tracked.stdout.strip().splitlines()[:5]
            errors.append(f"tracked chrome build/deps found: {sample}")

    if errors:
        return "FAIL", "; ".join(errors)
    return "PASS", "verify-id.mjs OK, zero tracked chrome dist/node_modules"


def check_browser_protocol_parity(repo: Path) -> tuple[str, str]:
    """Check ``extensions/chrome/src/protocol.ts`` matches
    ``iron_jarvis.browser.gen_protocol.render()`` (CRLF-normalized at reader)."""
    code = (
        "from pathlib import Path; "
        "from iron_jarvis.browser import gen_protocol; "
        "committed = gen_protocol.OUTPUT_PATH.read_bytes().decode('utf-8').replace('\\r\\n', '\\n'); "
        "expected = gen_protocol.render(); "
        "assert committed == expected, 'extensions/chrome/src/protocol.ts is out of step with browser/protocol.py'"
    )
    proc = _run_cmd([sys.executable, "-c", code], cwd=repo, env=_subproc_env(repo), timeout=45)
    if proc.returncode != 0:
        return "FAIL", _trim_output(proc, 400)
    return "PASS", "protocol.ts matches gen_protocol.render()"


def check_trust_words_parity(repo: Path) -> tuple[str, str]:
    """Check ``dashboard/lib/trustWords.ts`` covers exact
    ``core.trust.LOW_TRUST_DENY | CODE_DENY`` with no duplicates or drift."""
    code = (
        "import re\n"
        "from pathlib import Path\n"
        "from iron_jarvis.core.trust import CODE_DENY, LOW_TRUST_DENY\n"
        "kept = frozenset(LOW_TRUST_DENY | CODE_DENY)\n"
        "src = Path('dashboard/lib/trustWords.ts').read_bytes().decode('utf-8').replace('\\r\\n', '\\n')\n"
        "block = src[src.index('export const LOW_TRUST_FAMILIES'):src.index('export const LOW_TRUST_CANNOT')]\n"
        "seen = {}\n"
        "for m in re.finditer(r'words:\\s*\"([^\"]+)\",\\s*tools:\\s*\\[([^\\]]*)\\]', block):\n"
        "    for t in re.findall(r'\"([a-z_]+)\"', m.group(2)):\n"
        "        assert t not in seen, f'duplicate tool {t} in trustWords.ts'\n"
        "        seen[t] = m.group(1)\n"
        "missing = sorted(kept - set(seen))\n"
        "extra = sorted(set(seen) - kept)\n"
        "assert not missing and not extra, f'trustWords mismatch missing={missing} extra={extra}'\n"
    )
    proc = _run_cmd([sys.executable, "-c", code], cwd=repo, env=_subproc_env(repo), timeout=30)
    if proc.returncode != 0:
        return "FAIL", _trim_output(proc, 400)
    return "PASS", "trustWords.ts matches LOW_TRUST_DENY | CODE_DENY"


def _make_generator_check(repo: Path, rel_script: str) -> Callable[[], tuple[str, str]]:
    def _run() -> tuple[str, str]:
        script = repo / rel_script
        if not script.is_file():
            return "FAIL", f"missing {rel_script}"
        proc = _run_cmd(
            [sys.executable, str(script), "--check"],
            cwd=repo,
            env=_subproc_env(repo),
            timeout=120,
        )
        if proc.returncode != 0:
            return "FAIL", _trim_output(proc, 400)
        return "PASS", "in step"

    return _run


def should_run_medium_generators(mode: str, touched_files: list[str]) -> bool:
    if mode == "all":
        return True
    for rel in touched_files:
        if rel.startswith("src/iron_jarvis/") or rel in _MEDIUM_GEN_FILES:
            return True
    return False


def should_run_dep_graph(
    mode: str, touched_files: list[str], changed_lines: list[str]
) -> bool:
    if mode == "all":
        return True
    for rel in touched_files:
        if rel in _DEP_GRAPH_TRIGGER_FILES:
            return True
    has_src_py = any(
        rel.startswith("src/iron_jarvis/") and rel.endswith(".py")
        for rel in touched_files
    )
    if has_src_py:
        for ln in changed_lines:
            if _IMPORT_LINE_RE.match(ln) or _ROUTE_DEC_RE.match(ln):
                return True
    return False


# --------------------------------------------------------------------------- #
# Stage 2 checks (conditional tsc --noEmit)
# --------------------------------------------------------------------------- #


def check_tsc_project(
    repo: Path,
    rel_dir: str,
    *,
    require_tsc: bool,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str]:
    proj_dir = repo / rel_dir
    if not proj_dir.is_dir():
        return "SKIP", f"{rel_dir} absent"
    if not (proj_dir / "node_modules").is_dir():
        if require_tsc:
            return "FAIL", f"{rel_dir}/node_modules missing (--require-tsc)"
        return "SKIP", "no node_modules"
    npx = "npx.cmd" if sys.platform == "win32" else "npx"
    if shutil.which(npx) is None:
        if require_tsc:
            return "FAIL", f"{npx} not on PATH (--require-tsc)"
        return "SKIP", f"{npx} not on PATH"
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = _run_cmd([npx, "tsc", "--noEmit"], cwd=proj_dir, env=env, timeout=180)
    if proc.returncode != 0:
        return "FAIL", _trim_output(proc, 500)
    return "PASS", "0 type errors"


# --------------------------------------------------------------------------- #
# Stage 3 checks (pure static & diff hygiene helpers)
# --------------------------------------------------------------------------- #


def _is_overload_decorator(node: ast.AST) -> bool:
    for d in getattr(node, "decorator_list", []):
        target = d.func if isinstance(d, ast.Call) else d
        if (isinstance(target, ast.Name) and target.id == "overload") or (
            isinstance(target, ast.Attribute) and target.attr == "overload"
        ):
            return True
    return False


def find_duplicate_top_level_defs(
    source: str, filename: str = "<string>", *, tree: ast.AST | None = None
) -> dict[str, list[int]]:
    """H-26: Find top-level ``def``/``async def``/``class`` names defined more
    than once in a module (skipping ``@overload`` and ``if``/``try``/class bodies)."""
    seen: dict[str, list[int]] = {}
    parsed = tree if tree is not None else ast.parse(source, filename=filename)
    for stmt in getattr(parsed, "body", ()):
        if isinstance(
            stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and not _is_overload_decorator(stmt):
            seen.setdefault(stmt.name, []).append(stmt.lineno)
    return {name: lines for name, lines in seen.items() if len(lines) > 1}


def find_load_map_violations(rel_from_pkg: str, source: str) -> list[str]:
    """H-37: Flag direct ``load_map(`` calls outside ``_LOAD_MAP_RECORDED_READERS``
    unless wrapped in ``map_for(`` on the same line."""
    if rel_from_pkg in _LOAD_MAP_RECORDED_READERS:
        return []
    hits: list[str] = []
    for lineno, line in enumerate(source.replace("\r\n", "\n").split("\n"), 1):
        stripped = line.lstrip()
        if not _LOAD_MAP_CALL_RE.search(line) or stripped.startswith(("#", "def ")):
            continue
        if "map_for(" in line:
            continue
        hits.append(f"src/iron_jarvis/{rel_from_pkg}:{lineno}: {stripped}")
    return hits


def _is_zero_literal(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
        and node.value == 0
    )


def find_bare_sleep_calls(
    rel_path: str,
    source: str,
    *,
    added_lines: set[int] | None = None,
    tree: ast.AST | None = None,
) -> list[str]:
    """Flag ``time.sleep(...)`` in ``tests/`` or directly inside ``async def``
    in ``src/`` (nested sync ``def`` helpers passed to ``asyncio.to_thread``
    are allowed), and ``asyncio.sleep(>0)`` in ``tests/`` (allowing
    ``asyncio.sleep(0)``)."""
    is_test = rel_path.startswith("tests/")
    is_src = rel_path.startswith("src/iron_jarvis/")
    if not (is_test or is_src):
        return []
    if "sleep" not in source:
        return []
    if tree is None:
        try:
            tree = ast.parse(source, filename=rel_path)
        except SyntaxError:
            return []

    hits: list[str] = []

    class _Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.in_async_stack: list[bool] = [False]

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self.in_async_stack.append(True)
            self.generic_visit(node)
            self.in_async_stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.in_async_stack.append(False)
            self.generic_visit(node)
            self.in_async_stack.pop()

        def visit_Call(self, node: ast.Call) -> None:
            lineno = getattr(node, "lineno", 0)
            if added_lines is None or lineno in added_lines:
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "sleep":
                    base = func.value
                    if isinstance(base, ast.Name) and base.id in ("time", "_time"):
                        if is_test or (is_src and self.in_async_stack[-1]):
                            hits.append(f"{rel_path}:{lineno}: {base.id}.sleep()")
                    elif isinstance(base, ast.Name) and base.id in ("asyncio", "_asyncio"):
                        if is_test:
                            arg0 = node.args[0] if node.args else None
                            if arg0 is None or not _is_zero_literal(arg0):
                                hits.append(f"{rel_path}:{lineno}: {base.id}.sleep(>0)")
            self.generic_visit(node)

    _Visitor().visit(tree)
    return hits


def find_bare_isjunction_calls(
    rel_path: str,
    source: str,
    *,
    added_lines: set[int] | None = None,
    tree: ast.AST | None = None,
) -> list[int]:
    """Return line numbers of bare ``os.path.isjunction(...)`` calls (ignoring
    Linux-safe ``getattr(os.path, 'isjunction', None)``)."""
    if "isjunction" not in source:
        return []
    if tree is None:
        try:
            tree = ast.parse(source, filename=rel_path)
        except SyntaxError:
            return []
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        lineno = getattr(node, "lineno", 0)
        if added_lines is not None and lineno not in added_lines:
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "isjunction"
            and isinstance(func.value, ast.Attribute)
            and func.value.attr == "path"
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id in ("os", "_os")
        ):
            lines.append(lineno)
    return sorted(lines)


def find_secret_literals_in_lines(
    rel_path: str,
    lines: list[tuple[int, str]],
    patterns: tuple[tuple[str, re.Pattern[str]], ...] = BROAD_SECRET_PATTERNS,
) -> list[str]:
    """Scan ``(lineno, line_text)`` pairs for secret-shaped literals."""
    hits: list[str] = []
    for lineno, text in lines:
        for label, rx in patterns:
            if rx.search(text):
                hits.append(f"{rel_path}:{lineno}: {label}")
                break
    return hits


def strip_js_comments(source: str) -> str:
    """Remove ``/* ... */`` block comments and ``//`` line comments."""
    no_blocks = _BLOCK_COMMENT_RE.sub(
        lambda m: "\n" * m.group(0).count("\n"), source.replace("\r\n", "\n")
    )
    out_lines: list[str] = []
    for ln in no_blocks.split("\n"):
        stripped = ln.lstrip()
        if stripped.startswith("//"):
            out_lines.append("")
        else:
            out_lines.append(ln)
    return "\n".join(out_lines)


def find_spaced_dashes_in_ts(
    rel_path: str, source: str, *, added_lines: set[int] | None = None
) -> list[str]:
    """Flag spaced em/en dashes (``\\s[\\u2014\\u2013]\\s``) in comment-stripped
    dashboard UI code."""
    cleaned = strip_js_comments(source)
    hits: list[str] = []
    for lineno, ln in enumerate(cleaned.split("\n"), 1):
        if added_lines is not None and lineno not in added_lines:
            continue
        if _SPACED_DASH_RE.search(ln):
            hits.append(f"{rel_path}:{lineno}")
    return hits


def _is_dashboard_ui_source(rel: str) -> bool:
    if not rel.startswith(("dashboard/app/", "dashboard/components/", "dashboard/lib/")):
        return False
    if "/__tests__/" in rel or "/e2e/" in rel:
        return False
    return rel.endswith((".ts", ".tsx"))


def check_h26_duplicates(repo: Path, mode: str, touched_files: list[str]) -> tuple[str, str]:
    src_root = repo / "src" / "iron_jarvis"
    if mode == "all":
        paths = sorted(src_root.rglob("*.py"))
    else:
        paths = [
            repo / rel
            for rel in touched_files
            if rel.startswith("src/iron_jarvis/") and rel.endswith(".py") and (repo / rel).is_file()
        ]
    violations: list[str] = []
    for path in paths:
        rel = path.relative_to(src_root).as_posix()
        repeats = find_duplicate_top_level_defs(_read_lf(path), filename=str(path))
        for name, lines in sorted(repeats.items()):
            violations.append(f"src/iron_jarvis/{rel} defines {name} at lines {lines}")
    if violations:
        return "FAIL", "; ".join(violations[:10])
    return "PASS", f"scanned {len(paths)} module(s), 0 repeats"


def check_h37_load_map(repo: Path, mode: str, touched_files: list[str]) -> tuple[str, str]:
    src_root = repo / "src" / "iron_jarvis"
    if mode == "all":
        paths = sorted(src_root.rglob("*.py"))
    else:
        paths = [
            repo / rel
            for rel in touched_files
            if rel.startswith("src/iron_jarvis/") and rel.endswith(".py") and (repo / rel).is_file()
        ]
    violations: list[str] = []
    for path in paths:
        rel = path.relative_to(src_root).as_posix()
        violations.extend(find_load_map_violations(rel, _read_lf(path)))
    if violations:
        return "FAIL", "; ".join(violations[:10])
    return "PASS", f"scanned {len(paths)} module(s), 0 direct load_map( leaks"


def check_bare_sleep(
    repo: Path,
    mode: str,
    touched_files: list[str],
    added_by_file: dict[str, list[tuple[int, str]]],
) -> tuple[str, str]:
    if mode == "diff":
        violations: list[str] = []
        scanned = 0
        for rel in touched_files:
            if not rel.endswith(".py") or not (
                rel.startswith("tests/") or rel.startswith("src/iron_jarvis/")
            ):
                continue
            p = repo / rel
            if not p.is_file():
                continue
            added = {ln for ln, _ in added_by_file.get(rel, ())}
            if not added:
                continue
            scanned += 1
            violations.extend(find_bare_sleep_calls(rel, _read_lf(p), added_lines=added))
        if violations:
            return "FAIL", "; ".join(violations[:10])
        return "PASS", f"scanned {scanned} touched Python file(s), 0 added bare sleep("

    # --all: enforce zero time.sleep() inside async def in src/, report test count.
    src_root = repo / "src" / "iron_jarvis"
    src_hits: list[str] = []
    for p in sorted(src_root.rglob("*.py")):
        rel = p.relative_to(repo).as_posix()
        src_hits.extend(find_bare_sleep_calls(rel, _read_lf(p)))
    if src_hits:
        return "FAIL", f"time.sleep() inside async def in src: {'; '.join(src_hits[:10])}"
    return "PASS", "0 time.sleep() calls inside async def in src/iron_jarvis"


def check_bare_isjunction(
    repo: Path,
    mode: str,
    touched_files: list[str],
    added_by_file: dict[str, list[tuple[int, str]]],
) -> tuple[str, str]:
    if mode == "diff":
        violations: list[str] = []
        scanned = 0
        for rel in touched_files:
            if not rel.endswith(".py"):
                continue
            p = repo / rel
            if not p.is_file():
                continue
            added = {ln for ln, _ in added_by_file.get(rel, ())}
            if not added:
                continue
            scanned += 1
            for lineno in find_bare_isjunction_calls(rel, _read_lf(p), added_lines=added):
                violations.append(f"{rel}:{lineno}: bare os.path.isjunction(")
        if violations:
            return "FAIL", "; ".join(violations[:10])
        return "PASS", f"scanned {scanned} touched Python file(s), 0 added bare os.path.isjunction("

    # --all: enforce shrinking ratchet against known legacy sites.
    src_root = repo / "src" / "iron_jarvis"
    extra: list[str] = []
    legacy_total = 0
    for p in sorted(src_root.rglob("*.py")):
        rel_pkg = p.relative_to(src_root).as_posix()
        lines = find_bare_isjunction_calls(f"src/iron_jarvis/{rel_pkg}", _read_lf(p))
        if not lines:
            continue
        allowed = _LEGACY_BARE_ISJUNCTION_MAX.get(rel_pkg, 0)
        if len(lines) > allowed:
            extra.append(f"src/iron_jarvis/{rel_pkg} lines {lines} (max legacy={allowed})")
        else:
            legacy_total += len(lines)
    if extra:
        return "FAIL", "new bare os.path.isjunction(: " + "; ".join(extra[:10])
    return "PASS", f"0 new bare os.path.isjunction( ({legacy_total} legacy ratcheted)"


def check_secret_literals(
    repo: Path,
    mode: str,
    touched_files: list[str],
    added_by_file: dict[str, list[tuple[int, str]]],
) -> tuple[str, str]:
    if mode == "diff":
        hits: list[str] = []
        scanned = 0
        for rel in touched_files:
            p = repo / rel
            if not p.is_file() or p.suffix.lower() in _BINARY_SUFFIXES:
                continue
            lines = added_by_file.get(rel, [])
            if not lines:
                continue
            scanned += 1
            hits.extend(find_secret_literals_in_lines(rel, lines, BROAD_SECRET_PATTERNS))
        if hits:
            return "FAIL", "; ".join(hits[:10])
        return "PASS", f"scanned {scanned} touched file(s), 0 secret-shaped literals"

    # --all: zero tolerance on GitHub secret-scanning shapes across tracked and
    # untracked non-ignored text files using Python's compiled regexes (avoids
    # POSIX ERE `[^\s]` vs literal 's' drift across git grep platforms).
    candidate_paths: list[str] = []
    if (repo / ".git").exists() and shutil.which("git") is not None:
        tracked = _run_cmd(["git", "ls-files", "-z"], cwd=repo, env=dict(os.environ), timeout=30)
        untracked = _run_cmd(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=repo,
            env=dict(os.environ),
            timeout=30,
        )
        if tracked.returncode != 0 or untracked.returncode != 0:
            return "FAIL", f"git ls-files failed: {_trim_output(tracked, 200)}"
        seen: set[str] = set()
        for blob in (tracked.stdout, untracked.stdout):
            for entry in blob.split("\0"):
                rel = entry.strip().replace("\\", "/")
                if rel and rel not in seen:
                    seen.add(rel)
                    candidate_paths.append(rel)
    else:
        for p in sorted(repo.rglob("*")):
            if p.is_file() and ".git" not in p.parts:
                candidate_paths.append(p.relative_to(repo).as_posix())

    gh_hits: list[str] = []
    scanned = 0
    for rel in candidate_paths:
        p = repo / rel
        if not p.is_file() or p.suffix.lower() in _BINARY_SUFFIXES:
            continue
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192]:
            continue
        scanned += 1
        # Exact literal superset pre-filter for the 3 GITHUB_SECRET_PATTERNS.
        if b"mongodb.net" not in raw and b"AIza" not in raw and b":AA" not in raw:
            continue
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        for lineno, line in enumerate(text.split("\n"), 1):
            for label, rx in GITHUB_SECRET_PATTERNS:
                if rx.search(line):
                    gh_hits.append(f"{rel}:{lineno}: {label}")
                    break
    if gh_hits:
        return "FAIL", "; ".join(gh_hits[:10])
    return "PASS", f"scanned {scanned} text file(s), 0 GitHub secret-scanning shape hits"


def check_spaced_dashes(
    repo: Path,
    mode: str,
    touched_files: list[str],
    added_by_file: dict[str, list[tuple[int, str]]],
) -> tuple[str, str]:
    hits: list[str] = []
    scanned = 0
    if mode == "diff":
        for rel in touched_files:
            if not _is_dashboard_ui_source(rel):
                continue
            p = repo / rel
            if not p.is_file():
                continue
            added = {ln for ln, _ in added_by_file.get(rel, ())}
            if not added:
                continue
            scanned += 1
            hits.extend(find_spaced_dashes_in_ts(rel, _read_lf(p), added_lines=added))
        if hits:
            return "FAIL", f"spaced em/en dash in dashboard copy: {', '.join(hits[:10])}"
        return "PASS", f"scanned {scanned} touched dashboard file(s), 0 spaced dashes"

    # --all: verify the pinned polished dashboard components + builtin agent roster.
    for rel in _POLISHED_DASHBOARD_FILES:
        p = repo / rel
        if p.is_file():
            scanned += 1
            hits.extend(find_spaced_dashes_in_ts(rel, _read_lf(p)))
    roster_file = repo / "src" / "iron_jarvis" / "agents" / "roster.py"
    if roster_file.is_file():
        roster_probe = (
            "import re\n"
            "from iron_jarvis.agents import roster\n"
            "rx = re.compile(r'(^|\\s)[\\u2014\\u2013](\\s|$)')\n"
            "bad = [k for k, v in roster._BUILTIN_STRENGTHS.items() if rx.search(v)]\n"
            "assert not bad, f'builtin roster spaced dash in {bad}'\n"
        )
        proc = _run_cmd(
            [sys.executable, "-c", roster_probe],
            cwd=repo,
            env=_subproc_env(repo),
            timeout=30,
        )
        if proc.returncode != 0:
            hits.append(_trim_output(proc, 200))
    if hits:
        return "FAIL", f"spaced em/en dash in user-facing copy: {', '.join(hits[:10])}"
    return "PASS", f"checked {scanned} pinned dashboard file(s) + builtin roster, 0 spaced dashes"


def _resolve_py_import(rel_posix: str, module: str | None, level: int) -> str:
    """Resolve a Python AST import target to a dotted ``iron_jarvis.*`` name."""
    if level == 0:
        return module or ""
    if not rel_posix.startswith("src/"):
        return module or ""
    parts = rel_posix[4:].removesuffix(".py").split("/")
    pkg = parts[:-1]
    up = level - 1
    if up > len(pkg):
        return module or ""
    base = pkg[: len(pkg) - up] if up > 0 else list(pkg)
    if module:
        base.extend(module.split("."))
    return ".".join(base)


def check_monolith_ratchet(
    repo: Path,
    mode: str,
    touched_files: list[str],
    ceilings: dict[str, int] | None = None,
) -> tuple[str, str]:
    """Ensure legacy monoliths do not grow past their LF-normalized line caps."""
    caps = _MONOLITH_LINE_CEILINGS if ceilings is None else ceilings
    if mode == "diff":
        candidates = [rel for rel in touched_files if rel in caps]
    else:
        candidates = sorted(caps.keys())

    breaches: list[str] = []
    checked = 0
    for rel in candidates:
        p = repo / rel
        if not p.is_file():
            continue
        checked += 1
        lines = _read_lf(p).count("\n") + 1
        cap = caps[rel]
        if lines > cap:
            breaches.append(
                f"{rel}: {lines} lines exceeds ratchet ceiling {cap} "
                f"(put new logic in a focused module and keep only a thin hook here)"
            )
    if breaches:
        return "FAIL", "; ".join(breaches[:10])
    return "PASS", f"checked {checked} guarded monolith(s), all within line ceilings"


def _matches_boundary(rel: str, prefixes: tuple[str, ...]) -> bool:
    return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in prefixes)


def find_module_boundary_violations(repo: Path, rel: str) -> list[str]:
    """Return forbidden-import violations for one file under a modular boundary."""
    p = repo / rel
    if not p.is_file():
        return []
    hits: list[str] = []
    if rel.endswith(".py") and _matches_boundary(rel, _MODULAR_PY_BOUNDARIES):
        src = _read_lf(p)
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError:
            return []
        for node in ast.walk(tree):
            targets: list[tuple[int, str]] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    targets.append((node.lineno, alias.name))
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_py_import(rel, node.module, node.level or 0)
                if resolved:
                    targets.append((node.lineno, resolved))
                    for alias in node.names:
                        if alias.name != "*":
                            targets.append((node.lineno, f"{resolved}.{alias.name}"))
            for lineno, mod_name in targets:
                for bad in _FORBIDDEN_PY_IMPORT_PREFIXES:
                    if mod_name == bad or mod_name.startswith(bad + "."):
                        hits.append(f"{rel}:{lineno}: forbidden import '{mod_name}'")
                        break
    elif rel.endswith((".ts", ".tsx")) and _matches_boundary(rel, _MODULAR_TS_BOUNDARIES):
        src = strip_js_comments(_read_lf(p))
        for m in _FORBIDDEN_TS_IMPORT_RE.finditer(src):
            lineno = src[: m.start()].count("\n") + 1
            hits.append(f"{rel}:{lineno}: forbidden import from chat page monolith")
    return hits


def check_module_boundaries(
    repo: Path,
    mode: str,
    touched_files: list[str],
) -> tuple[str, str]:
    """Enforce downward-only imports for clean modular packages and UI surfaces."""
    if mode == "diff":
        candidates = [
            rel
            for rel in touched_files
            if _matches_boundary(rel, _MODULAR_PY_BOUNDARIES)
            or _matches_boundary(rel, _MODULAR_TS_BOUNDARIES)
        ]
    else:
        found: list[str] = []
        for entry in (*_MODULAR_PY_BOUNDARIES, *_MODULAR_TS_BOUNDARIES):
            target = repo / entry
            if entry.endswith("/") and target.is_dir():
                for f in sorted(target.rglob("*")):
                    if f.is_file() and f.suffix in (".py", ".ts", ".tsx"):
                        found.append(f.relative_to(repo).as_posix())
            elif target.is_file():
                found.append(entry)
        candidates = found

    hits: list[str] = []
    for rel in candidates:
        hits.extend(find_module_boundary_violations(repo, rel))
    if hits:
        return "FAIL", "; ".join(hits[:10])
    return "PASS", f"checked {len(candidates)} modular file(s), 0 boundary violations"


def check_lint(repo: Path, base_ref: str) -> tuple[str, str]:
    script = repo / "scripts" / "lint_redesign.py"
    if not script.is_file():
        return "SKIP", "scripts/lint_redesign.py absent"
    proc = _run_cmd(
        [sys.executable, str(script), base_ref],
        cwd=repo,
        env=_subproc_env(repo),
        timeout=180,
    )
    if proc.returncode != 0:
        return "FAIL", _trim_output(proc, 500)
    return "PASS", "ruff/eslint clean"


# --------------------------------------------------------------------------- #
# Orchestrator & CLI
# --------------------------------------------------------------------------- #


def run_pre_ci(
    *,
    repo: Path = REPO_ROOT,
    mode: str = "diff",
    base: str = "origin/master",
    skip_tsc: bool = False,
    require_tsc: bool = False,
    lint: bool = False,
) -> list[CheckResult]:
    base_ref = resolve_base_ref(repo, base)
    touched_files, added_by_file, changed_lines = (
        collect_diff_state(repo, base_ref) if mode == "diff" else ([], {}, [])
    )

    results: list[CheckResult] = []

    # --- Stage 1: Parallel fast lockstep, syntax & generators ---
    stage1_tasks: list[tuple[str, Callable[[], tuple[str, str]]]] = [
        ("iron-proxy bundle", lambda: check_iron_proxy_bundle(repo)),
        ("desktop/*.js syntax", lambda: check_desktop_js_syntax(repo)),
        ("chrome addon hygiene", lambda: check_chrome_addon_hygiene(repo)),
        ("browser protocol.ts", lambda: check_browser_protocol_parity(repo)),
        ("trustWords.ts parity", lambda: check_trust_words_parity(repo)),
    ]
    for name, rel_script in FAST_GENERATORS:
        stage1_tasks.append((name, _make_generator_check(repo, rel_script)))

    if should_run_medium_generators(mode, touched_files):
        for name, rel_script in MEDIUM_GENERATORS:
            stage1_tasks.append((name, _make_generator_check(repo, rel_script)))
    else:
        for name, _ in MEDIUM_GENERATORS:
            results.append(CheckResult(name=name, status="SKIP", elapsed_s=0.0, detail="no matching diff"))

    if should_run_dep_graph(mode, touched_files, changed_lines):
        stage1_tasks.append(("gen_dep_graph", _make_generator_check(repo, "scripts/gen_dep_graph.py")))
    else:
        results.append(
            CheckResult(name="gen_dep_graph", status="SKIP", elapsed_s=0.0, detail="no import/route/manifest diff")
        )

    stage1_out: dict[str, CheckResult] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_run_timed, name, fn): name for name, fn in stage1_tasks}
        for fut in as_completed(futs):
            res = fut.result()
            stage1_out[res.name] = res
    for name, _ in stage1_tasks:
        results.append(stage1_out[name])

    # --- Stage 2: Conditional tsc --noEmit ---
    if skip_tsc:
        results.append(CheckResult(name="tsc (dashboard)", status="SKIP", elapsed_s=0.0, detail="--skip-tsc"))
        results.append(CheckResult(name="tsc (chrome)", status="SKIP", elapsed_s=0.0, detail="--skip-tsc"))
    else:
        run_dash_tsc = mode == "all" or any(
            rel.startswith("dashboard/") and rel.endswith((".ts", ".tsx", ".mts", ".cts", ".json"))
            for rel in touched_files
        )
        run_chrome_tsc = mode == "all" or any(
            rel.startswith("extensions/chrome/") and rel.endswith((".ts", ".tsx", ".mts", ".cts", ".json"))
            for rel in touched_files
        )
        if run_dash_tsc:
            results.append(
                _run_timed(
                    "tsc (dashboard)",
                    lambda: check_tsc_project(
                        repo,
                        "dashboard",
                        require_tsc=require_tsc,
                        extra_env={"NODE_OPTIONS": "--max-old-space-size=4096"},
                    ),
                )
            )
        else:
            results.append(
                CheckResult(name="tsc (dashboard)", status="SKIP", elapsed_s=0.0, detail="no dashboard TS diff")
            )
        if run_chrome_tsc:
            results.append(
                _run_timed(
                    "tsc (chrome)",
                    lambda: check_tsc_project(
                        repo, "extensions/chrome", require_tsc=require_tsc
                    ),
                )
            )
        else:
            results.append(
                CheckResult(name="tsc (chrome)", status="SKIP", elapsed_s=0.0, detail="no chrome TS diff")
            )

    # --- Stage 3: Static & Diff Hygiene ---
    results.append(_run_timed("H-26 duplicate defs", lambda: check_h26_duplicates(repo, mode, touched_files)))
    results.append(_run_timed("H-37 load_map(", lambda: check_h37_load_map(repo, mode, touched_files)))
    results.append(
        _run_timed(
            "bare sleep(",
            lambda: check_bare_sleep(repo, mode, touched_files, added_by_file),
        )
    )
    results.append(
        _run_timed(
            "bare os.path.isjunction(",
            lambda: check_bare_isjunction(repo, mode, touched_files, added_by_file),
        )
    )
    results.append(
        _run_timed(
            "secret-shaped literals",
            lambda: check_secret_literals(repo, mode, touched_files, added_by_file),
        )
    )
    results.append(
        _run_timed(
            "spaced em/en dashes",
            lambda: check_spaced_dashes(repo, mode, touched_files, added_by_file),
        )
    )
    results.append(
        _run_timed(
            "monolith ratchet",
            lambda: check_monolith_ratchet(repo, mode, touched_files),
        )
    )
    results.append(
        _run_timed(
            "module boundaries",
            lambda: check_module_boundaries(repo, mode, touched_files),
        )
    )

    if lint:
        results.append(_run_timed("lint (ruff/eslint)", lambda: check_lint(repo, base_ref or base)))

    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Fast local pre-CI check for Iron Jarvis.")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--diff", action="store_true", help="Check diff against --base (default)")
    grp.add_argument("--all", action="store_true", help="Run full static/generator checks across the repo")
    ap.add_argument("--base", default="origin/master", help="Git base ref for --diff (default: origin/master)")
    ap.add_argument("--skip-tsc", action="store_true", help="Skip TypeScript checks")
    ap.add_argument(
        "--require-tsc",
        action="store_true",
        help="Fail instead of skipping when node_modules is absent",
    )
    ap.add_argument("--lint", action="store_true", help="Also run scripts/lint_redesign.py")
    ap.add_argument("--repo", default=str(REPO_ROOT), help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mode = "all" if args.all else "diff"
    repo = Path(args.repo).resolve()
    t0 = time.perf_counter()
    results = run_pre_ci(
        repo=repo,
        mode=mode,
        base=args.base,
        skip_tsc=args.skip_tsc,
        require_tsc=args.require_tsc,
        lint=args.lint,
    )
    total_s = time.perf_counter() - t0
    passed = sum(1 for r in results if r.status == "PASS")
    skipped = sum(1 for r in results if r.status == "SKIP")
    failed = [r for r in results if r.status == "FAIL"]

    print(f"pre_ci_check ({mode}) on {repo.name}:")
    for r in results:
        tag = f"[{r.status:<4}]"
        suffix = f" -- {r.detail}" if r.detail else ""
        print(f"  {tag} {r.name:<28} ({r.elapsed_s:5.2f}s){suffix}")
    print(
        f"Summary: {passed} passed, {skipped} skipped, {len(failed)} failed in {total_s:.2f}s"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
