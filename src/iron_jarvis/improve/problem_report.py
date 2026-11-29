"""A problem report for the Iron Jarvis team (problem reports, Phase 2b).

``docs/PROBLEM-REPORTS-PLAN-2026-11-28.md``. A report is made of FIXED FIELDS
ONLY and every one is checked here before a report can exist:

* ``tool``     — a built-in tool's id (``read_file``); never an extension's
  (``mcp__…``), whose errors are someone else's words;
* ``kind``     — ``harness`` (a fault in Iron Jarvis), ``missing`` (something
  a tool does not support yet) or ``model`` (a model's repeated mistake);
* ``problem``  — :func:`iron_jarvis.harness.failure_kind.shape_id`: a name
  written in Iron Jarvis's own source, never the error's text;
* ``count`` / ``days``, the Iron Jarvis ``version``, the ``os`` and the
  ``build`` (installed app / from source);
* ``fingerprint`` — a short hash of tool + kind + problem, the same on every
  PC for the same problem.

So a report holds nothing a user, a page, a file or an extension wrote: no
message text, path, argument or name. The preview a user sees is
:meth:`Report.text`, which is exactly what is sent.

HOW IT IS SENT is separate (:func:`github_new_issue_url`, :func:`copy_text`):
a later way of sending is a new function here, never a new report.

ALIASES: a problem id is never renamed without a row in
:data:`PROBLEM_ALIASES` (old id -> new id); ``tests/fixtures/shape_ids.json``
holds the shipped ids and fails a rename that has none. Kept in code, not a
data file, so the installed app carries it with nothing to package.

Pure: no network, no database. Never raises except :class:`ValueError` from
:func:`make_report` for a field that does not fit.
"""

from __future__ import annotations

import hashlib
import platform
import re
import sys
from dataclasses import dataclass
from urllib.parse import quote, urlencode

#: Where reports go (the owner's decision: GitHub issues only).
REPO = "RealDealCPA-VR/Iron-Jarvis"
#: The issue form (``.github/ISSUE_TEMPLATE/from-jarvis.yml``) and its label.
ISSUE_TEMPLATE = "from-jarvis.yml"
LABEL = "from-jarvis"

#: The kinds a report can be, in the words the card and the issue use.
KIND_WORDS: dict[str, str] = {
    "harness": "A fault in Iron Jarvis",
    "missing": "Something a tool does not support yet",
    "model": "A model's repeated mistake",
}

#: Old problem id -> the id it became. Add a row whenever a shape id in
#: ``harness/failure_kind`` is renamed or merged, in the same change.
PROBLEM_ALIASES: dict[str, str] = {}

#: Phase 3: fingerprint -> the version that fixes that problem. Add a row in
#: the change that fixes a reported problem (and close its issue). A version
#: that has the row knows the problem is fixed with no network call: the user
#: who sent it is told once, and its card stays away unless it still happens.
FIXED_IN: dict[str, str] = {}

#: The field order of the report, the issue form and the checker.
FIELDS: tuple[str, ...] = ("tool", "kind", "problem", "count", "days", "version", "os", "build", "fingerprint")

_TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PROBLEM = re.compile(
    r"^(?:model|missing)\.[a-z][a-z0-9_]{0,63}$"
    r"|^harness\.internal$"
    r"|^harness\.[A-Za-z_][A-Za-z0-9_]{0,59}@[A-Za-z_][A-Za-z0-9_.]{0,79}$"
)
_VERSION = re.compile(r"^\d{1,4}\.\d{1,5}\.\d{1,6}$")
_SAFE = re.compile(r"[^A-Za-z0-9 ._()-]")
MAX_COUNT = 100_000
MAX_DAYS = 366


def fingerprint(tool: str, kind: str, problem: str) -> str:
    """12 hex characters, the same on every PC for the same problem."""
    return hashlib.sha256(f"{tool}|{kind}|{problem}".encode("utf-8")).hexdigest()[:12]


def current_problem(problem: str) -> str:
    """The id a problem has now, following :data:`PROBLEM_ALIASES` (bounded,
    so a loop in the table can never hang)."""
    seen = 0
    while problem in PROBLEM_ALIASES and seen < 16:
        problem = PROBLEM_ALIASES[problem]
        seen += 1
    return problem


def known_fingerprints(tool: str, kind: str, problem: str) -> list[str]:
    """This problem's fingerprint and those of every old id that became it:
    what a search for an existing issue looks for."""
    now = current_problem(problem)
    ids = [now] + sorted(old for old in PROBLEM_ALIASES if current_problem(old) == now and old != now)
    return [fingerprint(tool, kind, i) for i in ids]


def version_tuple(version: str) -> tuple[int, ...]:
    """``"1.615.0"`` -> ``(1, 615, 0)``; anything else -> ``()`` (never newer)."""
    v = str(version or "").strip().lstrip("v")
    return tuple(int(x) for x in v.split(".")) if _VERSION.match(v) else ()


def fixed_here(fp: str) -> str:
    """The version that fixes this problem, when THIS install has it; ""
    otherwise (no fix recorded, or a fix in a newer version)."""
    fixed = FIXED_IN.get(str(fp or ""), "")
    here, then = version_tuple(this_version()), version_tuple(fixed)
    return fixed if then and here and here >= then else ""


def this_os() -> str:
    """``Windows 11`` / ``Linux 6.8`` / ``Darwin 24.1``, safe characters only."""
    try:
        words = f"{platform.system()} {platform.release()}".strip()
    except Exception:  # noqa: BLE001
        words = ""
    return _SAFE.sub("", words)[:40] or "unknown"


def this_build() -> str:
    return "installed app" if getattr(sys, "frozen", False) else "from source"


def this_version() -> str:
    from .. import __version__

    return str(__version__)


@dataclass(frozen=True)
class Report:
    tool: str
    kind: str
    problem: str
    count: int
    days: int
    version: str
    os: str
    build: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.tool, self.kind, self.problem)

    def fields(self) -> dict[str, str]:
        """Every field, in :data:`FIELDS` order, as text."""
        return {
            "tool": self.tool, "kind": self.kind, "problem": self.problem, "count": str(self.count),
            "days": str(self.days), "version": self.version, "os": self.os, "build": self.build,
            "fingerprint": self.fingerprint,
        }

    def title(self) -> str:
        return f"{KIND_WORDS[self.kind]}: {self.tool} [{self.fingerprint}]"

    def text(self) -> str:
        """The report, word for word: the card's preview and the issue body."""
        lines = [f"{self.title()}", ""]
        lines += [f"- {k}: {v}" for k, v in self.fields().items()]
        lines += ["", f"Seen {self.count} times in the last {self.days} days. Sent from Iron Jarvis; "
                      "it holds no text, file names or paths from the computer it came from."]
        return "\n".join(lines)


def make_report(tool: str, kind: str, problem: str, count: int, days: int, *,
                version: str | None = None, os: str | None = None, build: str | None = None) -> Report:
    """A :class:`Report`, or :class:`ValueError` naming the field that does
    not fit. Nothing free-form passes: every field is checked against its
    own fixed shape."""
    tool = str(tool or "")
    if not _TOOL.match(tool) or tool.startswith("mcp_"):
        raise ValueError("tool")
    if kind not in KIND_WORDS:
        raise ValueError("kind")
    problem = current_problem(str(problem or ""))
    if not _PROBLEM.match(problem) or not problem.startswith(kind + "."):
        raise ValueError("problem")
    try:
        count, days = int(count), int(days)
    except (TypeError, ValueError):
        raise ValueError("count") from None
    if not (1 <= count <= MAX_COUNT) or not (1 <= days <= MAX_DAYS):
        raise ValueError("count")
    version = this_version() if version is None else str(version)
    if not _VERSION.match(version):
        raise ValueError("version")
    os_words = this_os() if os is None else _SAFE.sub("", str(os))[:40]
    build = this_build() if build is None else str(build)
    if build not in ("installed app", "from source"):
        raise ValueError("build")
    return Report(tool, kind, problem, count, days, version, os_words or "unknown", build)


# --------------------------------------------------------------------------- #
# how a report is sent (one function per way; the report never changes)
# --------------------------------------------------------------------------- #


def github_new_issue_url(report: Report) -> str:
    """The repository's new-issue page, filled from the ``from-jarvis`` form.
    The user reads it and presses Submit with their own account; Iron Jarvis
    posts nothing and holds no token."""
    query = {"template": ISSUE_TEMPLATE, "labels": LABEL, "title": report.title(), **report.fields()}
    return f"https://github.com/{REPO}/issues/new?{urlencode(query, quote_via=quote)}"


def github_search_query(report: Report) -> str:
    """The search for an open issue about the same problem (its fingerprint or
    an old one, in the title). Sent only after the user presses Send."""
    fps = " OR ".join(known_fingerprints(report.tool, report.kind, report.problem))
    return f"repo:{REPO} is:issue is:open label:{LABEL} in:title {fps}"


def copy_text(report: Report) -> str:
    """For someone with no GitHub account: the same report, plus the link a
    colleague with an account can open to file it."""
    return f"{report.text()}\n\nFile it here: {github_new_issue_url(report)}"


__all__ = [
    "FIELDS", "FIXED_IN", "fixed_here", "version_tuple", "ISSUE_TEMPLATE", "KIND_WORDS", "LABEL", "PROBLEM_ALIASES", "REPO", "Report", "copy_text",
    "current_problem", "fingerprint", "github_new_issue_url", "github_search_query", "known_fingerprints",
    "make_report", "this_build", "this_os", "this_version",
]
