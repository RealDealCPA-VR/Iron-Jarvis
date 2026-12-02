"""Who decides a goal made in chat is done (leap 08-a, D-08.1).

By default JARVIS decides: the checks it derived BY CODE from the goal's
"Done when" words must pass (a file one of its tries made, words its report
must hold), and then a second model, briefed to prove the goal is NOT done,
must fail to (the engine's ``adversarial`` tier, one small model call per
try, its cost counted against the goal's budget). When no real model is
chosen for the goal's work, that second model cannot run, so the goal says
**Only you can mark this done** (``manual``): never a silent fallback to the
checks alone, never a made-up verdict (``goals/models.py`` VERIFIER_KINDS).

Pure, apart from :func:`work_model` (one agent read). Nothing here calls a
model.
"""

from __future__ import annotations

import re
from typing import Any

#: The label of a goal only its owner can finish (the card, the tool's
#: answer, the Autonomy page).
ONLY_YOU = "Only you can mark this done"
#: Why, in one clause, when no real model is chosen.
ONLY_YOU_WHY = "no model is chosen to check it"
#: Leap 08-a (review): HOW, in the step that really exists — the Mark done
#: press on its Autonomy card (``POST /goals/{id}/done``) or chat's
#: ``goal_update`` ``status: done``; both have an Undo.
ONLY_YOU_HOW = "Press Mark done on Autonomy, or say it is done in chat"
#: What the checker costs, said wherever the default is offered.
CHECKER_COST = "one small model call per try, counted in the budget"

#: At most this many checks of each kind are derived (a "Done when" is a
#: sentence, not a spec).
_MAX_EACH = 5
_MAX_WORDS = 120

#: Words in quotes: "…", '…', “…”, ‘…’.
_QUOTED = re.compile(r"\"([^\"\n]{2,160})\"|“([^”\n]{2,160})”|‘([^’\n]{2,160})’|(?<![\w])'([^'\n]{2,160})'(?![\w])")
#: A file name: a stem and an extension of 2-5 characters with a letter,
#: under its folders; review 4: those may start at a root (``C:\``, ``/``),
#: so a full path without quotes is ONE check, not none.
_FILE = re.compile(
    r"(?<![\w./\\:-])((?:[A-Za-z]:[\\/]|[\\/])?(?:[\w-]+[\\/])*[\w-][\w.-]*\.([A-Za-z0-9]{2,5}))(?![\w-])"
)
#: Extensions that name a web address, not a file ("example.com").
_NOT_FILES = frozenset({"com", "org", "net", "io", "gov", "edu", "co", "uk", "ai", "dev", "app", "us", "info"})


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())


#: A file name in quotes may hold spaces ("Q3 summary.xlsx").
_QUOTED_FILE = re.compile(r"((?:[^\n\"]*)\.([A-Za-z0-9]{2,5}))")


def _is_file(token: str, *, quoted: bool = False) -> bool:
    m = (_QUOTED_FILE if quoted else _FILE).fullmatch(token.strip())
    if m is None:
        return False
    ext = m.group(2)
    stem = m.group(1)[: -len(ext) - 1]
    if quoted and (not stem.strip() or stem != stem.strip()):
        return False
    return (
        any(c.isalpha() for c in ext)
        and any(c.isalpha() for c in stem)
        and ext.lower() not in _NOT_FILES
    )


def derive_checks(done_when: str) -> list[dict[str, list[str]]]:
    """The checks a "Done when" sentence gives, BY CODE (never a model):
    each file it names (``report.md``, ``"Q3 summary.xlsx"``) becomes
    ``{files: [name]}`` (one of the goal's tries made or changed it, by the
    ledger), and each phrase in quotes that is not a file becomes
    ``{summary_contains: [phrase]}`` (the try's report holds it). The
    workflows ``expect:`` shapes, so the store's write-time rule and the
    engine's check read them unchanged. ``[]`` when it names neither."""
    text = _clean(done_when)
    files: list[str] = []
    words: list[str] = []
    rest = text
    for m in _QUOTED.finditer(text):
        phrase = _clean(next(g for g in m.groups() if g is not None)).strip(" .,;:")
        if not phrase:
            continue
        if _is_file(phrase, quoted=True):
            if phrase not in files:
                files.append(phrase)
        elif phrase.casefold() not in (w.casefold() for w in words):
            words.append(phrase[:_MAX_WORDS])
        rest = rest.replace(m.group(0), " ")
    for m in _FILE.finditer(rest):
        name = m.group(1).rstrip(".")
        if _is_file(name) and name not in files:
            files.append(name)
    checks: list[dict[str, list[str]]] = [{"files": [f]} for f in files[:_MAX_EACH]]
    checks += [{"summary_contains": [w]} for w in words[:_MAX_EACH]]
    return checks


def checks_words(checks: list[Any]) -> str:
    """The derived checks in plain words ("the file report.md is made, and
    its report says “all quotes in”"); "" for none. Pure."""
    parts: list[str] = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        for f in check.get("files") or []:
            parts.append(f"the file {f} is made")
        for w in check.get("summary_contains") or []:
            parts.append(f"its report says “{w}”")
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def real_model(provider: str) -> bool:
    """Is ``provider`` a real model (one that can judge)? The demo model
    (``mock``) and no provider at all are not. Pure."""
    p = str(provider or "").strip().lower()
    return bool(p) and p != "mock"


def work_model(platform: Any, agent_name: str = "") -> tuple[str, str]:
    """``(provider, model)`` a goal's tries would run on: the named custom
    agent's own pair when it has one, else the app's default provider and
    model (what ``orchestrator.create_session`` uses for a run that names
    none). BLOCKING (one agent read); never raises."""
    provider = model = ""
    name = _clean(agent_name)
    if name:
        try:
            rec = platform.agents_registry.get(name)
        except Exception:  # noqa: BLE001 - a builtin, or none: the default
            rec = None
        if rec is not None:
            provider = _clean(getattr(rec, "provider", "") or "")
            model = _clean(getattr(rec, "model", "") or "")
    if provider:
        return provider, model
    cfg = getattr(platform, "config", None)
    return _clean(getattr(cfg, "default_provider", "") or ""), model or _clean(getattr(cfg, "default_model", "") or "")


def default_verifier(platform: Any, done_when: str, *, agent_name: str = "") -> tuple[dict[str, Any], str]:
    """D-08.1: ``(verifier, words)`` for a goal made in chat. With a real
    model chosen for its work: ``adversarial`` with the checks
    :func:`derive_checks` gives (none = the second model alone, which the
    Autonomy page labels as such), and words that name the checks and the
    checker's cost. Without one: ``manual`` and :data:`ONLY_YOU`. BLOCKING
    (:func:`work_model`); never raises."""
    try:
        provider, _model = work_model(platform, agent_name)
    except Exception:  # noqa: BLE001
        provider = ""
    if not real_model(provider):
        return {"kind": "manual"}, f"{ONLY_YOU} ({ONLY_YOU_WHY}). {ONLY_YOU_HOW}."
    checks = derive_checks(done_when)
    said = checks_words(checks)
    lead = f"Jarvis checks it after each try: {said}, then" if said else "After each try,"
    return (
        {"kind": "adversarial", "checks": checks},
        f"{lead} a second model tries to prove it is not done ({CHECKER_COST}).",
    )


def verifier_words(verifier: Any, *, name_checks: bool = True) -> str:
    """The goal's checker in the words :func:`default_verifier` uses, for a
    goal already made. Pure.

    ``name_checks=False`` (leap 08-a review, H-1): the same sentence without
    WHAT the checks are. They are derived from the goal's "Done when" words
    (a file name, a phrase in quotes), so a Local only goal listed in a turn
    that is not Local only says only that Jarvis checks it."""
    v = verifier if isinstance(verifier, dict) else {}
    kind = str(v.get("kind") or "manual")
    if kind == "manual":
        return f"{ONLY_YOU}. {ONLY_YOU_HOW}."
    said = checks_words(v.get("checks") or [])
    if said and not name_checks:
        if kind == "checks":
            return "Jarvis checks it after each try."
        if kind == "adversarial":
            return f"Jarvis checks it after each try, then a second model tries to prove it is not done ({CHECKER_COST})."
        said = ""
    if kind == "checks":
        return f"Jarvis checks it after each try: {said}." if said else "Jarvis checks it after each try."
    lead = f"Jarvis checks it after each try: {said}, then" if said and kind == "adversarial" else "After each try,"
    return f"{lead} a second model tries to prove it is not done ({CHECKER_COST})."
