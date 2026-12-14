"""This folder's record, by kind of work, with time and cost beside it (next
leaps 28-b, R4.32; idea 28 of
``docs/next-leaps/07-coding-github-evidence-scoreboard-sealed-room.md``).

The model menu of a coding session says one line per model (28-a,
``harness/scoreboard``). Its quiet press **This folder's record** opens a
panel that reads the SAME rows (never the nightly test's: ``scoreboard._real``)
and says, for each tool and model:

* its 28-a line ("In this folder: kept 7 of 9, ...");
* the same split by the kind of work (``scoreboard.kind_of``'s fixed rule):
  "Small fix: kept 3 of 4 (too few to judge)", "Feature: ...", "Test work:
  ...";
* the usual (the middle) time of a KEPT piece, with how many pieces it is
  read from;
* the usual cost of a kept piece, its three figures KEPT APART and never
  added (idea 46's rule): **Pay per use** money (measured or estimated),
  **Your plan** in tokens (never money: a plan's dollars are a list-price
  equivalent), **Free** (your own models) in tokens, and "cost not known"
  counted apart (never $0).

Beside them, the model team's members, each role's record read through
``agents/team_record.records_for`` UNCHANGED (the same words Settings › Model
team shows; across every folder, and the panel says so).

THE ONE SENTENCE (:func:`comparison`): "Here, Codex's work was kept more
often than Claude Code's (7 of 9 against 5 of 9)." It is said only when both
sides have at least :data:`COMPARE_MIN` decided pieces AND the gap clears a
rule fixed here before any record was read: the lower end of a 95% Newcombe
interval for the difference of two proportions (Wilson score intervals,
:data:`COMPARE_Z`) is above zero. Otherwise nothing is said. The record
chooses nothing (D-28.1): no percentage, no "best".

EVERY FIGURE CARRIES ITS COUNT. BLOCKING (SQLite): the route is a plain def;
chat's ``coding_record`` runs off the loop.
"""

from __future__ import annotations

import logging
import math
import statistics
from typing import Any, Iterable

from sqlmodel import select

from ..core.db import session_scope
from . import scoreboard as SB

log = logging.getLogger(__name__)

#: Each side needs at least this many decided pieces before the sentence.
COMPARE_MIN = 8
#: The 95% two-sided normal quantile the interval is read at.
COMPARE_Z = 1.959964

TITLE = "This folder's record"
USUAL_TIME = "Usual time for a kept piece"
USUAL_PAY = "Pay per use"
USUAL_PLAN = "Your plan"
USUAL_FREE = "Free"
COST_NOT_KNOWN = "Cost not known"
#: Chat › Code's own coding tool, as the menus name it.
JARVIS_LABEL = "Iron Jarvis"
TEAM_NOTE = "The model team's members, from their work in every folder:"
CHOOSE_NOTE = "The record only shows the numbers; you choose the model."


# --------------------------------------------------------------------------- #
# the comparison (pure)
# --------------------------------------------------------------------------- #


def _wilson(k: int, n: int, z: float = COMPARE_Z) -> tuple[float, float]:
    """The Wilson score interval of ``k`` of ``n``. Pure."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    z2 = z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = (z / (1 + z2 / n)) * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return max(0.0, centre - half), min(1.0, centre + half)


def gap_low(k1: int, n1: int, k2: int, n2: int, z: float = COMPARE_Z) -> float:
    """The LOWER end of Newcombe's hybrid score interval for ``k1/n1 -
    k2/n2`` (method 10). Above zero: the first was kept more often, by more
    than chance would easily give. Pure."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = _wilson(k1, n1, z)
    l2, u2 = _wilson(k2, n2, z)
    return (p1 - p2) - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)


def clears(k1: int, n1: int, k2: int, n2: int) -> bool:
    """Does "the first was kept more often" clear the rule? Both sides at
    least :data:`COMPARE_MIN` decided pieces and :func:`gap_low` above
    zero. Pure."""
    if min(n1, n2) < COMPARE_MIN or not (0 <= k1 <= n1) or not (0 <= k2 <= n2):
        return False
    return gap_low(k1, n1, k2, n2) > 0


def sentence(first: str, k1: int, n1: int, second: str, k2: int, n2: int) -> str:
    return f"Here, {first}'s work was kept more often than {second}'s ({k1} of {n1} against {k2} of {n2})."


def comparison(rows: list[dict[str, Any]]) -> str:
    """The one sentence for a folder's rows (each with ``kept``, ``samples``
    and ``name``), or "". Of every pair that clears the rule, the one whose
    gap clears it by most; a tie keeps the rows' own order. Pure."""
    best: "tuple[float, int, int] | None" = None
    for i, a in enumerate(rows):
        for j, b in enumerate(rows):
            if i == j:
                continue
            ka, na, kb, nb = int(a["kept"]), int(a["samples"]), int(b["kept"]), int(b["samples"])
            if not clears(ka, na, kb, nb):
                continue
            low = gap_low(ka, na, kb, nb)
            if best is None or low > best[0]:
                best = (low, i, j)
    if best is None:
        return ""
    a, b = rows[best[1]], rows[best[2]]
    return sentence(a["name"], int(a["kept"]), int(a["samples"]), b["name"], int(b["kept"]), int(b["samples"]))


# --------------------------------------------------------------------------- #
# the words (pure)
# --------------------------------------------------------------------------- #


def _pieces(n: int) -> str:
    return f"{n} piece" if n == 1 else f"{n} pieces"


def time_words(seconds: float) -> str:
    s = max(0, int(round(float(seconds))))
    if s < 60:
        return f"{s} s"
    m = int(round(s / 60.0))
    if m < 60:
        return f"{m} min"
    h, rest = divmod(m, 60)
    return f"{h} h" if not rest else f"{h} h {rest} min"


def money_words(usd: float) -> str:
    v = float(usd)
    if v <= 0:
        return "$0.00"
    if v < 0.01:
        return "under $0.01"
    return f"${v:,.2f}"


def token_words(n: float) -> str:
    return f"{int(round(float(n))):,} tokens"


def kind_line(kind: str, kept: int, thrown: int, undecided: int) -> str:
    """"Small fix: kept 3 of 4 (too few to judge); 1 not decided yet"; ""
    when nothing of that kind is on record. Pure."""
    decided = int(kept) + int(thrown)
    label = SB.KIND_WORDS.get(kind, "")
    if not label or (decided <= 0 and int(undecided) <= 0):
        return ""
    parts = []
    if decided > 0:
        part = f"kept {int(kept)} of {decided}"
        if decided < SB.MIN_SAMPLES:
            part += f" ({SB.TOO_FEW})"
        parts.append(part)
    if int(undecided) > 0:
        parts.append(f"{int(undecided)} not decided yet")
    return f"{label}: " + "; ".join(parts)


def _median(values: list[float]) -> float:
    return float(statistics.median(values))


def time_line(seconds: list[float]) -> str:
    if not seconds:
        return ""
    return f"{USUAL_TIME}: {time_words(_median(seconds))} ({_pieces(len(seconds))})"


def cost_lines(usages: list[dict[str, Any]]) -> list[str]:
    """The usual cost of a kept piece, each figure with its own pieces and
    NEVER added to another: money only from pay-per-use parts; a plan's and
    your own models' work in tokens only. Pure."""
    pay = [u for u in usages if SB.PAY_USD in u]
    plan = [u for u in usages if SB.PLAN_TOKENS in u]
    free = [u for u in usages if SB.FREE_TOKENS in u]
    unknown = [u for u in usages if SB.UNPRICED_TOKENS in u]
    out: list[str] = []
    if pay:
        how = "measured" if all(u.get(SB.PAY_MEASURED) is True for u in pay) else "estimated"
        usual = _median([float(u[SB.PAY_USD]) for u in pay])
        out.append(f"{USUAL_PAY}: usually {money_words(usual)} a kept piece, {how} ({_pieces(len(pay))})")
    if plan:
        usual = _median([float(u[SB.PLAN_TOKENS]) for u in plan])
        out.append(f"{USUAL_PLAN}: usually {token_words(usual)} a kept piece ({_pieces(len(plan))})")
    if free:
        usual = _median([float(u[SB.FREE_TOKENS]) for u in free])
        out.append(f"{USUAL_FREE}: usually {token_words(usual)} a kept piece, on your own models "
                   f"({_pieces(len(free))})")
    if unknown:
        out.append(f"{COST_NOT_KNOWN}: {_pieces(len(unknown))}")
    return out


# --------------------------------------------------------------------------- #
# the panel (BLOCKING)
# --------------------------------------------------------------------------- #


def tool_label(tool: str) -> str:
    """The coding tool as the menus name it. Never raises."""
    if tool == SB.TOOL_JARVIS:
        return JARVIS_LABEL
    try:
        from ..hosted.words import label

        return label(tool) or tool or "a coding tool"
    except Exception:  # noqa: BLE001
        return tool or "a coding tool"


def model_label(row: dict[str, Any]) -> str:
    provider, model = str(row.get("provider") or ""), str(row.get("model") or "")
    if provider and model:
        return f"{provider}/{model}"
    return model or provider or "its default model"


def _name(row: dict[str, Any], tools_seen: dict[str, int]) -> str:
    """The tool's name in the sentence; with its model when the folder has
    that tool on more than one model (so the two sides are never the same
    words)."""
    tool = tool_label(str(row.get("tool") or ""))
    if tools_seen.get(str(row.get("tool") or ""), 0) <= 1:
        return tool
    return f"{tool} ({model_label(row)})"


def rows_of(engine: Any, key: str, *, withhold_local: bool = False) -> list[Any]:
    """The folder's real-work rows (never the nightly test's), with no Local
    only piece when ``withhold_local``. BLOCKING."""
    with session_scope(engine) as db:
        q = SB._real(select(SB.CodingOutcome).where(SB.CodingOutcome.folder_key == key))  # noqa: SLF001
        if withhold_local:
            q = q.where(SB.CodingOutcome.local_only == False)  # noqa: E712
        got = list(db.exec(q).all())
        for r in got:
            db.expunge(r)
    return got


def build(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """The panel's rows from a folder's ``CodingOutcome`` rows. Pure."""
    groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in rows:
        g = groups.setdefault((r.surface, r.tool, r.provider, r.model), {
            "kept": 0, "thrown": 0, "undecided": 0, "passed": 0, "failed": 0,
            "kinds": {k: {"kept": 0, "thrown": 0, "undecided": 0} for k in SB.KINDS},
            "seconds": [], "usages": [],
        })
        verdict = "kept" if r.verdict == SB.KEPT else "thrown" if r.verdict == SB.THROWN else "undecided"
        g[verdict] += 1
        if r.checked == SB.CHECK_PASSED:
            g["passed"] += 1
        elif r.checked == SB.CHECK_FAILED:
            g["failed"] += 1
        kind = str(r.kind or "")
        if kind in g["kinds"]:
            g["kinds"][kind][verdict] += 1
        if r.verdict == SB.KEPT:
            if r.seconds is not None:
                g["seconds"].append(float(r.seconds))
            used = SB.usage_of(r)
            if used:
                g["usages"].append(used)
    out: list[dict[str, Any]] = []
    for (surface, tool, provider, model), g in groups.items():
        samples = g["kept"] + g["thrown"]
        kinds = []
        for k in SB.KINDS:
            c = g["kinds"][k]
            said = kind_line(k, c["kept"], c["thrown"], c["undecided"])
            if said:
                kinds.append({"kind": k, "label": SB.KIND_WORDS[k], **c,
                              "samples": c["kept"] + c["thrown"], "words": said})
        out.append({
            "surface": surface, "tool": tool, "provider": provider, "model": model,
            "kept": g["kept"], "thrown": g["thrown"], "undecided": g["undecided"],
            "passed": g["passed"], "failed": g["failed"], "samples": samples,
            "words": SB.words(g["kept"], g["thrown"], g["undecided"], g["passed"], g["failed"]),
            "kinds": kinds,
            "time": time_line(g["seconds"]),
            "cost": cost_lines(g["usages"]),
        })
    out.sort(key=lambda x: (-x["samples"], -(x["samples"] + x["undecided"]), x["tool"], x["provider"], x["model"]))
    seen: dict[str, int] = {}
    for x in out:
        seen[x["tool"]] = seen.get(x["tool"], 0) + 1
    for x in out:
        x["name"] = _name(x, seen)
        x["label"] = f"{tool_label(x['tool'])} · {model_label(x)}"
    return [x for x in out if x["words"]]


def team(platform: Any) -> list[dict[str, Any]]:
    """The model team's members, each role it holds with its record's words,
    read through ``team_record.records_for`` as Settings › Model team reads
    them (each member on the model it runs on now). ``[]`` when there is no
    team or it cannot be read. BLOCKING; never raises."""
    try:
        from ..agents import model_team as T
        from ..agents.team_record import RoleRecord, records_for

        members = T.team_members(platform)
        if not members:
            return []
        models = {r.name: (str(r.provider).strip(), T.pinned_model(platform, r))
                  for r in members if str(getattr(r, "provider", "") or "").strip()}
        records = records_for(getattr(platform, "engine", None), [r.name for r in members], "", models)
        labels = dict(T.ROLES)
        out = []
        for r in members:
            mine = records.get(r.name) or {}
            roles = [{"role": role, "label": labels.get(role, role),
                      "words": (mine.get(role) or RoleRecord()).words()} for role in T.roles_of(r)]
            prov, model = models.get(r.name, ("", ""))
            out.append({"name": r.name, "model": f"{prov}/{model}" if prov and model else (model or prov),
                        "roles": roles})
        return out
    except Exception:  # noqa: BLE001 — the panel is still the folder's record
        return []


def panel(engine: Any, folder: str, *, platform: Any = None, withhold_local: bool = False) -> dict[str, Any]:
    """``GET /build/scoreboard/panel?folder=``: ``{folder, title, min_samples,
    compare_min, rows, sentence, team, team_note, note}``. BLOCKING."""
    key = SB.folder_key(folder)
    out: dict[str, Any] = {"folder": key, "title": TITLE, "min_samples": SB.MIN_SAMPLES,
                           "compare_min": COMPARE_MIN, "rows": [], "sentence": "", "team": [],
                           "team_note": TEAM_NOTE, "note": CHOOSE_NOTE}
    if engine is None or not key:
        return out
    rows = build(rows_of(engine, key, withhold_local=withhold_local))
    add_nightly(engine, key, rows, withhold_local=withhold_local)
    out["rows"] = rows
    out["sentence"] = comparison(rows)
    out["team"] = team(platform) if platform is not None else []
    if platform is not None:
        out["nightly"] = nightly_switch(platform, folder)
    return out


def add_nightly(engine: Any, key: str, rows: list[dict[str, Any]], *, withhold_local: bool = False) -> None:
    """28-c: each row's second line, "Nightly test: passed 4 of 6", read
    through the nightly test's one view (``harness_bench/replay.nightly``:
    never mixed into the real-work figures above). "" where the model has
    no graded nightly run. BLOCKING; never raises."""
    try:
        from ..harness_bench import replay as R

        lines = R.nightly(engine, key, withhold_local=withhold_local)
    except Exception:  # noqa: BLE001 — the real-work record still shows
        log.warning("the nightly test's lines could not be read for %s", key, exc_info=True)
        lines = {}
    for r in rows:
        got = lines.get((r["surface"], r["tool"], r["provider"], r["model"])) or {}
        r["nightly"] = str(got.get("words") or "")


def nightly_switch(platform: Any, folder: str) -> dict[str, Any]:
    """28-c: the panel's switch for the folder (``replay.switch``): ``{on,
    label, offered, note, why, last}``; the switch is offered only where a
    model can be tested on a kept change, else ``why`` says so. BLOCKING;
    never raises (the record still shows)."""
    from ..harness_bench import replay as R

    try:
        return R.switch(platform, folder)
    except Exception:  # noqa: BLE001
        log.warning("the nightly test's switch could not be read for %s", folder, exc_info=True)
        from ..harness_bench import replay_folders as RF

        return {"on": RF.is_on(getattr(platform, "config", None), folder), "label": R.SWITCH_LABEL,
                "offered": False, "note": "", "why": "", "last": ""}


__all__ = [
    "COMPARE_MIN", "COMPARE_Z", "TITLE", "add_nightly", "build", "clears", "comparison", "cost_lines", "gap_low",
    "kind_line", "nightly_switch", "panel", "rows_of", "sentence", "team", "time_line", "time_words",
]
