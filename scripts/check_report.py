"""Check a "from-jarvis" problem report on GitHub (problem reports, Phase 2d).

Run by ``.github/workflows/report-check.yml`` on every issue with the
``from-jarvis`` label. It reads the issue's TITLE and BODY from environment
variables (never from a shell line: issue text is untrusted) and prints ONE
JSON line: ``{"ok": true}`` or ``{"ok": false, "reason": "<a fixed code>"}``.
The workflow turns the code into a fixed sentence; nothing from the issue is
ever echoed back.

What it checks (it cannot prove a report came from a real Iron Jarvis: the
code is public, so no secret in the app stays secret; it makes a hand-typed
or edited report fail):

* the body is exactly the form's fields, in order, and nothing else;
* every field fits its own shape (the same rules as
  ``improve/problem_report.make_report``, read from that file);
* the problem id is one Iron Jarvis has shipped (``tests/fixtures/
  shape_ids.json``) or an alias of one, or a fault's ``harness.…`` shape;
* the fingerprint is the hash of the fields, worked out again;
* the title is the one Iron Jarvis writes for those fields;
* the version is a published release (``--released`` names a file with one
  version per line, from ``gh release list``).

Standard library only: the workflow installs nothing.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "iron_jarvis" / "improve" / "problem_report.py"
SHIPPED = ROOT / "tests" / "fixtures" / "shape_ids.json"

#: The reasons, as codes (the workflow owns the sentences).
REASONS = ("not_the_form", "field", "unknown_problem", "fingerprint", "title", "version")


def _constants() -> dict:
    """``FIELDS``, ``KIND_WORDS``, ``PROBLEM_ALIASES`` and the field rules,
    read as literals from ``improve/problem_report.py`` (never imported: the
    workflow runs with no dependencies)."""
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    want = {"FIELDS", "KIND_WORDS", "PROBLEM_ALIASES", "MAX_COUNT", "MAX_DAYS"}
    got: dict = {}
    for node in tree.body:
        target = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target, value = node.target.id, node.value
        if target in want:
            got[target] = ast.literal_eval(value)
    missing = want - set(got)
    if missing:
        raise SystemExit(f"problem_report.py lost {sorted(missing)}")
    return got


C = _constants()
_TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PROBLEM = re.compile(
    r"^(?:model|missing)\.[a-z][a-z0-9_]{0,63}$"
    r"|^harness\.internal$"
    r"|^harness\.[A-Za-z_][A-Za-z0-9_]{0,59}@[A-Za-z_][A-Za-z0-9_.]{0,79}$"
)
_VERSION = re.compile(r"^\d{1,4}\.\d{1,5}\.\d{1,6}$")
_OS = re.compile(r"^[A-Za-z0-9 ._()-]{1,40}$")
_FP = re.compile(r"^[0-9a-f]{12}$")
_HEADING = re.compile(r"^### (.+)$")


def fingerprint(tool: str, kind: str, problem: str) -> str:
    return hashlib.sha256(f"{tool}|{kind}|{problem}".encode("utf-8")).hexdigest()[:12]


def parse_body(body: str) -> dict[str, str] | None:
    """GitHub renders an issue form as ``### <label>`` then the value. The
    fields, in order, or None when the body is anything else."""
    lines = [ln.rstrip() for ln in str(body or "").replace("\r\n", "\n").split("\n")]
    out: dict[str, str] = {}
    current = None
    for ln in lines:
        m = _HEADING.match(ln)
        if m:
            current = m.group(1).strip()
            if current in out:
                return None
            out[current] = ""
            continue
        if not ln.strip():
            continue
        if current is None or out[current]:
            return None  # text outside a field, or a second line in one
        out[current] = ln.strip()
    return out if list(out) == list(C["FIELDS"]) else None


def check(title: str, body: str, released: set[str] | None) -> tuple[bool, str]:
    f = parse_body(body)
    if f is None:
        return False, "not_the_form"
    kind = f["kind"]
    try:
        count, days = int(f["count"]), int(f["days"])
    except ValueError:
        return False, "field"
    if (not _TOOL.match(f["tool"]) or f["tool"].startswith("mcp_") or kind not in C["KIND_WORDS"]
            or not _PROBLEM.match(f["problem"]) or not f["problem"].startswith(kind + ".")
            or not (1 <= count <= C["MAX_COUNT"]) or not (1 <= days <= C["MAX_DAYS"])
            or not _VERSION.match(f["version"]) or not _OS.match(f["os"])
            or f["build"] not in ("installed app", "from source") or not _FP.match(f["fingerprint"])):
        return False, "field"
    shipped = set(json.loads(SHIPPED.read_text(encoding="utf-8"))["ids"]) | set(C["PROBLEM_ALIASES"])
    if not kind == "harness" and f["problem"] not in shipped:
        return False, "unknown_problem"
    if fingerprint(f["tool"], kind, f["problem"]) != f["fingerprint"]:
        return False, "fingerprint"
    if str(title or "").strip() != f"{C['KIND_WORDS'][kind]}: {f['tool']} [{f['fingerprint']}]":
        return False, "title"
    if released is not None and f["version"] not in released:
        return False, "version"
    return True, ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--released", help="a file with one published version per line (no leading v)")
    args = ap.parse_args(argv)
    released = None
    if args.released:
        released = {ln.strip().lstrip("v") for ln in Path(args.released).read_text(encoding="utf-8").splitlines()
                    if ln.strip()}
    ok, reason = check(os.environ.get("ISSUE_TITLE", ""), os.environ.get("ISSUE_BODY", ""), released)
    print(json.dumps({"ok": ok, "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
