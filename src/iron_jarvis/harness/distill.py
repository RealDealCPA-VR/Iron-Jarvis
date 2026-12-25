"""Deterministic command output distiller for noisy test/build/lint output (v1.804.0).

Pure, fast, zero-LLM output compaction for long command outputs from recognized
developer tools: ``pytest``, ``vitest``/``jest``, ``tsc``/``mypy``/``pyright``,
``ruff``/``eslint``, ``cargo test``, ``go test``, and ``pnpm``/``npm``/``uv``
build/install commands.

Design rules:
* Triggers ONLY when ``len(output) > max_chars`` OR line count ``> 60`` AND the
  command or output matches a recognized tool family. Short or unrecognized
  output is returned verbatim with ``was_distilled = False``.
* Preserves exact summary counts, failing test names, assertion diffs,
  project-only stack frames (dropping ``.venv``/``node_modules``/site-packages
  noise), and deduplicated ``file:line`` diagnostics.
* ALWAYS appends an honest footer stating the exact line/character reduction,
  exit code, and ``raw_path`` (when the full output was saved on disk) so
  nothing is silently hidden.
"""

from __future__ import annotations

import re

#: Minimum line count that can trigger distillation even when total chars <= max_chars.
DISTILL_MIN_LINES = 60

#: Patterns identifying third-party/runtime stack frames to drop.
_NOISE_FRAME_RE = re.compile(
    r"(?:[/\\](?:\.venv|venv|site-packages|dist-packages|node_modules|_pytest|pluggy|importlib)[/\\]"
    r"|node:internal/|internal/modules/|<frozen importlib|/rustc/|std::panicking|core::ops::function)",
    re.IGNORECASE,
)

#: ANSI escape sequences (stripped for matching, kept clean in output).
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _detect_kind(command: str, text: str) -> str | None:
    """Identify the runner family from ``command`` first, then ``text`` markers."""
    cmd = str(command or "").lower()
    if re.search(r"\bpytest\b", cmd):
        return "pytest"
    if re.search(r"\b(?:vitest|jest)\b", cmd):
        return "vitest"
    if re.search(r"\b(?:tsc|mypy|pyright|basedpyright)\b", cmd):
        return "typecheck"
    if re.search(r"\b(?:ruff|eslint)\b", cmd):
        return "lint"
    if re.search(r"\bcargo\s+test\b", cmd):
        return "cargo_test"
    if re.search(r"\bgo\s+test\b", cmd):
        return "go_test"
    if re.search(r"\b(?:pnpm|npm)\s+(?:install|i|ci|build|run\s+build)\b", cmd) or re.search(
        r"\buv\s+(?:sync|pip\s+install|build)\b", cmd
    ):
        return "build_install"

    # Fallback: detect from unmistakable output signatures (e.g. `pnpm test` running vitest).
    sample = text[:6000] + "\n" + text[-4000:] if len(text) > 10_000 else text
    if "short test summary info" in sample or re.search(
        r"=+\s+\d+\s+(?:failed|passed|error|errors|skipped)\b.*=+", sample
    ):
        return "pytest"
    if re.search(r"Test Files\s+\d+|Test Suites:\s+\d+", sample):
        return "vitest"
    if re.search(r"test result:\s+(?:ok|FAILED)\.\s+\d+\s+passed;", sample):
        return "cargo_test"
    if re.search(r"^---\s+(?:FAIL|PASS):\s+Test\w+", sample, re.M):
        return "go_test"
    if re.search(r"\berror TS\d{4}:|Found \d+ errors? in \d+ files?", sample):
        return "typecheck"
    if re.search(r"^[^\s][^:\n]*:\d+:\d+:\s+[A-Z]\d{3,4}\s+", sample, re.M) or re.search(
        r"✖\s+\d+\s+problems?", sample
    ):
        return "lint"
    if re.search(r"Generating static pages|ERR_PNPM_|npm ERR!|Installed \d+ packages in ", sample):
        return "build_install"
    return None


def _is_noise_frame(line: str) -> bool:
    return bool(_NOISE_FRAME_RE.search(line))


def _dedup_preserve(lines: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for ln in lines:
        key = ln.strip()
        if not key:
            continue
        if key not in seen:
            seen.add(key)
            out.append(ln.rstrip())
    return out


def _distill_pytest(lines: list[str], exit_code: int) -> list[str]:
    summary_lines: list[str] = []
    short_summary: list[str] = []
    failures: list[str] = []
    in_failures = False
    in_short_summary = False
    skip_noise_block = False

    _banner_re = re.compile(r"^={3,}\s+(.+?)\s+={3,}$")
    _summary_re = re.compile(r"\b(?:passed|failed|error|errors|skipped|xfailed|xpassed)\b", re.IGNORECASE)
    _collected_re = re.compile(r"^collected\s+\d+\s+item")
    _fail_hdr_re = re.compile(r"^_{3,}\s+.+\s+_{3,}$")
    _frame_re = re.compile(r"^(?:\s*File\s+\"|[\w./\\:-]+:\d+:)")

    for ln in lines:
        s = ln.strip()
        if _collected_re.match(s):
            summary_lines.append(s)
            continue
        m_ban = _banner_re.match(s)
        if m_ban:
            title = m_ban.group(1).strip()
            low_title = title.lower()
            if low_title in ("failures", "errors") or "failures" in low_title or "errors" in low_title:
                if _summary_re.search(title) and re.search(r"\b\d+\s+(?:failed|passed|error)", low_title):
                    summary_lines.append(s)
                    in_failures = False
                    in_short_summary = False
                else:
                    in_failures = True
                    in_short_summary = False
                    skip_noise_block = False
                continue
            if "short test summary info" in low_title:
                in_short_summary = True
                in_failures = False
                continue
            if "warnings summary" in low_title:
                in_failures = False
                in_short_summary = False
                continue
            if _summary_re.search(title):
                summary_lines.append(s)
                in_failures = False
                in_short_summary = False
                continue
            continue

        if in_short_summary:
            if s.startswith(("FAILED ", "ERROR ", "XPASS ")):
                short_summary.append(s)
            continue

        if in_failures:
            if _fail_hdr_re.match(s):
                failures.append(s)
                skip_noise_block = False
                continue
            if _frame_re.match(ln):
                if _is_noise_frame(ln):
                    skip_noise_block = True
                    continue
                skip_noise_block = False
                failures.append(ln.rstrip())
                continue
            if s.startswith("E ") or s.startswith("E\t") or s == "E":
                skip_noise_block = False
                failures.append(ln.rstrip())
                continue
            if s.startswith(">"):
                if not skip_noise_block:
                    failures.append(ln.rstrip())
                continue
            if not skip_noise_block and (
                "AssertionError" in s
                or "Error:" in s
                or "Exception:" in s
                or s.startswith(("- ", "+ ", "? ", "assert "))
            ):
                failures.append(ln.rstrip())

    out: list[str] = []
    if short_summary:
        out.append("Failed tests:")
        out.extend(f"  {item}" for item in _dedup_preserve(short_summary)[:40])
    if failures and exit_code != 0:
        if out:
            out.append("")
        out.append("Failure details:")
        out.extend(failures[:120])
    if summary_lines:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary_lines)[-4:])
    elif not out:
        # Clean pass or minimal format: keep last non-empty lines.
        tail = [ln.rstrip() for ln in lines if ln.strip()][-10:]
        out.extend(tail)
    return out


def _distill_vitest_jest(lines: list[str], exit_code: int) -> list[str]:
    summary: list[str] = []
    failed_names: list[str] = []
    details: list[str] = []
    _sum_re = re.compile(
        r"^(?:Test Files|Tests|Test Suites:|Snapshots|Start at|Duration|Time:|Ran all test suites)"
    )
    _fail_re = re.compile(r"^(?:FAIL\s+|×\s+|✕\s+|●\s+|❯\s+)")
    _diff_re = re.compile(
        r"^(?:AssertionError|Error:|TypeError:|ReferenceError:|Expected\b|Received\b|- Expected|\+ Received|\s*[-+]\s+\S)"
    )
    _stack_re = re.compile(r"^\s*(?:at\s+|❯\s+)")

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if _sum_re.match(s):
            summary.append(s)
            continue
        if _fail_re.match(s):
            failed_names.append(s)
            continue
        if exit_code != 0:
            if _stack_re.match(ln):
                if not _is_noise_frame(ln):
                    details.append(ln.rstrip())
                continue
            if _diff_re.match(s):
                details.append(ln.rstrip())

    out: list[str] = []
    if failed_names:
        out.append("Failed tests:")
        out.extend(f"  {n}" for n in _dedup_preserve(failed_names)[:40])
    if details and exit_code != 0:
        if out:
            out.append("")
        out.append("Failure details:")
        out.extend(details[:100])
    if summary:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary)[-8:])
    return out


def _distill_typecheck(lines: list[str], exit_code: int) -> list[str]:
    diags: list[str] = []
    summary: list[str] = []
    _diag_re = re.compile(
        r"^(?:.+?\(\d+,\d+\):\s*(?:error|warning)\s+TS\d+:|.+?:\d+(?::\d+)?:\s*(?:error|warning|note):)"
    )
    _sum_re = re.compile(r"^(?:Found \d+ error|\d+ errors?, \d+ warnings?|Success: no issues found)")
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if _sum_re.match(s):
            summary.append(s)
        elif _diag_re.match(s) or "error TS" in s:
            if not _is_noise_frame(s):
                diags.append(s)
    out: list[str] = []
    deduped = _dedup_preserve(diags)
    if deduped:
        out.extend(deduped[:80])
        if len(deduped) > 80:
            out.append(f"[... {len(deduped) - 80} more unique diagnostics omitted ...]")
    if summary:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary)[-4:])
    return out


def _distill_lint(lines: list[str], exit_code: int) -> list[str]:
    diags: list[str] = []
    summary: list[str] = []
    cur_file = ""
    _ruff_re = re.compile(r"^[^\s][^:\n]*:\d+(?::\d+)?:\s+[A-Z]+\d+\b")
    _eslint_pos_re = re.compile(r"^\s*\d+:\d+\s+(?:error|warning)\s+")
    _eslint_file_re = re.compile(r"^(?:[A-Za-z]:\\|/|[\w.-]+/).+\.(?:[cm]?[jt]sx?|vue|svelte)$")
    _sum_re = re.compile(r"^(?:Found \d+ error|All checks passed|✖\s+\d+\s+problem)")
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if _sum_re.match(s):
            summary.append(s)
            continue
        if _ruff_re.match(s):
            diags.append(s)
            continue
        if _eslint_file_re.match(s):
            cur_file = s
            continue
        if _eslint_pos_re.match(ln):
            prefix = f"{cur_file}:" if cur_file else ""
            diags.append(f"{prefix}{s}")
    out: list[str] = []
    deduped = _dedup_preserve(diags)
    if deduped:
        out.extend(deduped[:80])
        if len(deduped) > 80:
            out.append(f"[... {len(deduped) - 80} more unique lint diagnostics omitted ...]")
    if summary:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary)[-4:])
    return out


def _distill_cargo_test(lines: list[str], exit_code: int) -> list[str]:
    summary: list[str] = []
    failures: list[str] = []
    fail_list: list[str] = []
    in_stdout = False
    in_fail_list = False
    for ln in lines:
        s = ln.strip()
        if s.startswith("test result:"):
            summary.append(s)
            in_stdout = False
            in_fail_list = False
            continue
        if s == "failures:":
            in_fail_list = True
            in_stdout = False
            continue
        if s.startswith("---- ") and s.endswith(" stdout ----"):
            in_stdout = True
            in_fail_list = False
            failures.append(s)
            continue
        if in_fail_list:
            if s and not s.startswith("test "):
                fail_list.append(s)
            elif not s:
                in_fail_list = False
            continue
        if in_stdout and exit_code != 0:
            if not s or _is_noise_frame(ln):
                continue
            if any(
                tok in s
                for tok in ("panicked at", "assertion", "left:", "right:", "Error:", "failed")
            ) or re.search(r"src[/\\].+:\d+:\d+", s):
                failures.append(ln.rstrip())

    out: list[str] = []
    if fail_list:
        out.append("Failed tests:")
        out.extend(f"  {t}" for t in _dedup_preserve(fail_list)[:40])
    if failures and exit_code != 0:
        if out:
            out.append("")
        out.extend(failures[:100])
    if summary:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary)[-6:])
    return out


def _distill_go_test(lines: list[str], exit_code: int) -> list[str]:
    ok_pkgs = 0
    fail_pkgs: list[str] = []
    fail_blocks: list[str] = []
    in_fail = False
    for ln in lines:
        s = ln.strip()
        if s.startswith("ok\t") or s.startswith("ok  "):
            ok_pkgs += 1
            in_fail = False
            continue
        if s.startswith("FAIL\t") or s.startswith("FAIL  "):
            fail_pkgs.append(s)
            in_fail = False
            continue
        if s.startswith("--- FAIL:"):
            fail_blocks.append(s)
            in_fail = True
            continue
        if s.startswith(("=== RUN", "--- PASS:", "PASS")):
            in_fail = False
            continue
        if in_fail and s and not _is_noise_frame(ln):
            fail_blocks.append(ln.rstrip())
    out: list[str] = []
    if fail_blocks:
        out.extend(fail_blocks[:100])
    if fail_pkgs:
        if out:
            out.append("")
        out.extend(_dedup_preserve(fail_pkgs)[:40])
    if ok_pkgs:
        if out:
            out.append("")
        out.append(f"Passed packages: {ok_pkgs}")
    return out


def _distill_build_install(lines: list[str], exit_code: int) -> list[str]:
    errors: list[str] = []
    warnings: list[str] = []
    summary: list[str] = []
    _err_re = re.compile(
        r"(?:ERR!|ERR_PNPM_|Failed to compile|Module not found|Type error:|SyntaxError|error:|× No solution|Build error occurred)",
        re.IGNORECASE,
    )
    _warn_re = re.compile(r"\b(?:WARN|warning:)\b", re.IGNORECASE)
    _sum_re = re.compile(
        r"(?:Done in |Installed \d+ packages|Resolved \d+ packages|Audited \d+ packages|Generating static pages|Compiled successfully|Built in |up to date)",
        re.IGNORECASE,
    )
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if _err_re.search(s) and not _is_noise_frame(s):
            errors.append(s)
        elif _sum_re.search(s):
            summary.append(s)
        elif _warn_re.search(s):
            warnings.append(s)

    out: list[str] = []
    if errors:
        out.append("Errors:")
        out.extend(_dedup_preserve(errors)[:60])
    if warnings:
        dedup_w = _dedup_preserve(warnings)
        if out:
            out.append("")
        out.append(f"Warnings ({len(dedup_w)}):")
        out.extend(dedup_w[:10])
    if summary:
        if out:
            out.append("")
        out.extend(_dedup_preserve(summary)[-6:])
    return out


_DISPATCH = {
    "pytest": _distill_pytest,
    "vitest": _distill_vitest_jest,
    "typecheck": _distill_typecheck,
    "lint": _distill_lint,
    "cargo_test": _distill_cargo_test,
    "go_test": _distill_go_test,
    "build_install": _distill_build_install,
}


def distill_command_output(
    command: str,
    output: str,
    *,
    exit_code: int,
    max_chars: int = 4000,
    raw_path: str | None = None,
) -> tuple[str, bool]:
    """Distill noisy test/typecheck/lint/build command output deterministically.

    Returns ``(text, was_distilled)``. Returns ``(output, False)`` unchanged
    when output is short (``len(output) <= max_chars`` and ``<= 60`` lines) or
    does not match a recognized tool family.
    """
    raw = str(output or "")
    if not raw:
        return raw, False
    budget = max(400, int(max_chars or 4000))
    clean = _strip_ansi(raw).replace("\r\n", "\n")
    orig_lines = clean.split("\n")
    line_count = len(orig_lines)
    if len(raw) <= budget and line_count <= DISTILL_MIN_LINES:
        return raw, False

    kind = _detect_kind(command, clean)
    if kind is None:
        return raw, False

    extractor = _DISPATCH[kind]
    extracted = extractor(orig_lines, int(exit_code))
    body = "\n".join(extracted).strip()
    if not body:
        # Fallback within recognized runner: preserve head + tail lines honestly.
        head = [ln.rstrip() for ln in orig_lines[:10] if ln.strip()]
        tail = [ln.rstrip() for ln in orig_lines[-15:] if ln.strip()]
        body = "\n".join([*head, "...", *tail]).strip()

    # Reserve room for the honest reduction footer so final text respects `budget`.
    raw_note = f"; full output saved at {raw_path}" if raw_path else ""
    footer_template = (
        f"\n\n[distilled {kind} output: {line_count:,} lines ({len(raw):,} chars) -> "
        f"{{out_lines:,}} lines ({{out_chars:,}} chars); exit={int(exit_code)}{raw_note}]"
    )
    sample_footer = footer_template.format(out_lines=9999, out_chars=999999)
    body_budget = max(200, budget - len(sample_footer))

    if len(body) > body_budget:
        # Keep the top failures and the trailing summary lines intact.
        head_cap = int(body_budget * 0.65)
        tail_cap = max(80, body_budget - head_cap - 50)
        omitted_chars = len(body) - head_cap - tail_cap
        body = (
            body[:head_cap].rstrip()
            + f"\n[... {omitted_chars:,} distilled chars omitted ...]\n"
            + body[-tail_cap:].lstrip()
        )

    out_lines_count = len(body.split("\n")) if body else 0
    footer = footer_template.format(out_lines=out_lines_count, out_chars=len(body))
    final = body + footer
    return final, True


__all__ = ["DISTILL_MIN_LINES", "distill_command_output"]
