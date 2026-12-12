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

#: Review 5: product names written like files ("the Node.js tests pass",
#: "the Next.js app builds"). Without quotes, one of THESE before ``.js``
#: (any case) is a name, not a file a try must make; in quotes it is a file.
#: Review 6: only these, never "any capitalised word": App.js, Header.js and
#: Gruntfile.js are files the owner asks for, and a goal must not end done
#: without them. "chart" and "express" are left out on purpose: chart.js and
#: express.js are common file names (a page's chart, an Express app's setup),
#: so they are a file check; said as the product ("the Chart.js graph") that
#: check cannot pass, the safe side, and the card names it before the yes.
#: The rest are, as files, the library's own bundle, which a try links or
#: copies rather than writes.
_JS_NAMES = frozenset({"node", "next", "nuxt", "vue", "react", "angular", "ember", "three", "d3", "p5", "nest"})

#: Review 5: an unquoted file name may start with the words right before it
#: ("Q3 summary.xlsx"), and the code cannot tell where, so the check counts
#: each name the owner's own words give. These words are where a name never
#: starts: a joining word, "is", "the file", a verb that says what is done
#: with it. A name holding one of them needs quotes. Casefolded.
_NAME_STOPS = frozenset(
    {
        "the", "a", "an", "and", "or", "but", "nor", "then", "so", "if", "when", "once", "until",
        "after", "before", "while", "because", "is", "are", "was", "were", "be", "been", "being",
        "has", "have", "had", "will", "would", "should", "must", "can", "could", "it", "its", "it's",
        "this", "that", "these", "those", "there", "my", "our", "your", "their", "his", "her", "them",
        "they", "we", "i", "you", "he", "she", "file", "files", "named", "called", "as", "in", "into",
        "make", "makes", "made", "write", "writes", "wrote", "written", "save", "saves", "saved",
        "create", "creates", "created", "produce", "produces", "produced", "generate", "generates",
        "generated", "say", "says", "said", "contain", "contains", "put", "puts", "send", "sends",
        "sent", "exist", "exists", "add", "adds", "added",
    }
)
#: At most this many words before an unquoted name may be part of it (a
#: folder piece of a path, ``Clients\\Q3``, is not counted, up to
#: :data:`_LEAD_MAX_WORDS` words in all).
_LEAD_MAX_NAME_WORDS = 3
_LEAD_MAX_WORDS = 6
#: Where a part of the sentence ends: a name never reaches past one.
_CLAUSE_MARKS = frozenset(",;!?()[]{}|\"“”‘’")
#: The key of a derived check that lists the names any ONE of which counts
#: (longest first); ``files`` then holds the longest. Goals only: the
#: workflows ``expect:`` shape (``_coerce_expect``) drops it, leaving the
#: stricter longest name.
ANY_OF = "any_of"


def names_a_full_path(name: Any) -> bool:
    """Leap 08-a (review 4): does a file name start at a root (a drive,
    ``C:\\`` or ``C:/``; a leading slash or backslash, a share) rather than
    inside a try's folder? The ONE rule: ``derive_checks`` reads a full path
    by it and the goal engine matches one against full paths by it. Pure;
    the same answer on every OS."""
    text = str(name or "").strip()
    return text[:1] in ("/", "\\") or (len(text) > 2 and text[0].isalpha() and text[1] == ":" and text[2] in "/\\")


_rooted = names_a_full_path


def _is_file(token: str, *, quoted: bool = False) -> bool:
    m = (_QUOTED_FILE if quoted else _FILE).fullmatch(token.strip())
    if m is None:
        return False
    ext = m.group(2)
    stem = m.group(1)[: -len(ext) - 1]
    if quoted and (not stem.strip() or stem != stem.strip()):
        return False
    if (
        not quoted
        and ext.casefold() == "js"
        and not any(c in stem for c in "/\\")
        and stem.casefold() in _JS_NAMES
    ):
        return False
    return (
        any(c.isalpha() for c in ext)
        and any(c.isalpha() for c in stem)
        and ext.lower() not in _NOT_FILES
    )


def _names_for(name: str, before: str) -> list[str]:
    """Review 5: the names an UNQUOTED file name ``name`` may stand for,
    longest first, from ``before`` (the words right before it): the name
    with one, two or three of those words, and the name alone, since the code
    cannot tell where it starts ("the Q3 report.md" may mean report.md).
    Never a name the owner's words do not give, so a file whose name merely
    ends the same way ("Q2 summary.xlsx") never counts. A path decides it: a
    word that starts at a root makes the full path the ONE name (nothing
    before a drive belongs to it; never its last word alone), and a folder
    piece (``Clients\\Q3``) must be in every name. Pure."""
    if _rooted(name) or not before[-1:].isspace():
        return [name]
    lead: list[str] = []
    for word in reversed(before.split()):
        if len(lead) >= _LEAD_MAX_WORDS or any(c in _CLAUSE_MARKS for c in word) or word[-1:] in ".:":
            break
        if word.casefold() in _NAME_STOPS:
            break
        lead.append(word)
        if _rooted(word):
            return [" ".join([*reversed(lead), name])]
        if sum(1 for w in lead if not any(c in w for c in "/\\")) >= _LEAD_MAX_NAME_WORDS:
            break
    # The nearest folder piece: every name holds it (k > folder); with none
    # (-1), the name alone (k = 0) is one of them.
    folder = next((i for i, w in enumerate(lead) if any(c in w for c in "/\\")), -1)
    return [" ".join([*reversed(lead[:k]), name]) for k in range(len(lead), folder, -1)]


def _own_names(files: list[list[str]]) -> list[list[str]]:
    """Review 6: each check keeps only the shorter names no OTHER check
    gives. "Hartley letter.docx and Smith letter.docx" are two files, so a
    made letter.docx counts for neither (else one file passed both checks and
    the goal could end done with neither letter). A check's own name as
    written (its first, longest) always stays. Casefolded, as the ledger
    match is. Pure."""
    out: list[list[str]] = []
    for i, names in enumerate(files):
        others = {n.casefold() for j, o in enumerate(files) if j != i for n in o}
        out.append(names[:1] + [n for n in names[1:] if n.casefold() not in others])
    return out


def derive_checks(done_when: str) -> list[dict[str, list[str]]]:
    """The checks a "Done when" sentence gives, BY CODE (never a model):
    each file it names (``report.md``, ``"Q3 summary.xlsx"``) becomes
    ``{files: [name]}`` (one of the goal's tries made or changed it, by the
    ledger), and each phrase in quotes that is not a file becomes
    ``{summary_contains: [phrase]}`` (the try's report holds it). The
    workflows ``expect:`` shapes, so the store's write-time rule and the
    engine's check read them unchanged. ``[]`` when it names neither.

    Review 5: an unquoted name the words right before it may belong to
    (``Q3 summary.xlsx is made``) is ONE check, ``{files: [longest],
    any_of: [every name, longest first]}`` (:func:`_names_for`); any one of
    those names counts (``GoalEngine._verify_checks``). A name in quotes is
    exactly that name. Review 6: a shorter name another check also gives
    counts for neither (:func:`_own_names`)."""
    text = _clean(done_when)
    files: list[list[str]] = []
    words: list[str] = []
    rest = text
    for m in _QUOTED.finditer(text):
        phrase = _clean(next(g for g in m.groups() if g is not None)).strip(" .,;:")
        if not phrase:
            continue
        if _is_file(phrase, quoted=True):
            if [phrase] not in files:
                files.append([phrase])
        elif phrase.casefold() not in (w.casefold() for w in words):
            words.append(phrase[:_MAX_WORDS])
        rest = rest.replace(m.group(0), " ")
    for m in _FILE.finditer(rest):
        name = m.group(1).rstrip(".")
        if not _is_file(name):
            continue
        names = _names_for(name, rest[: m.start(1)])
        if names not in files:
            files.append(names)
    checks: list[dict[str, list[str]]] = [
        {"files": [names[0]], ANY_OF: names} if len(names) > 1 else {"files": names}
        for names in _own_names(files[:_MAX_EACH])
    ]
    checks += [{"summary_contains": [w]} for w in words[:_MAX_EACH]]
    return checks


def names_any(check: Any) -> list[str]:
    """The names any ONE of which a derived check counts (review 5), longest
    first; ``[]`` for a check without them (its ``files`` are each needed,
    the workflows way). Pure."""
    if not isinstance(check, dict) or not isinstance(check.get(ANY_OF), list):
        return []
    return [str(n).strip() for n in check[ANY_OF] if str(n).strip()]


def checks_words(checks: list[Any]) -> str:
    """The derived checks in plain words ("the file report.md is made, and
    its report says “all quotes in”"); "" for none. Review 5: a check with
    several names says each one that counts ("the file Q3 summary.xlsx (or
    summary.xlsx) is made"). Pure."""
    parts: list[str] = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        names = names_any(check)
        if len(names) == 2:
            parts.append(f"the file {names[0]} (or {names[1]}) is made")
            continue
        if len(names) > 2:
            parts.append(
                f"the file {names[0]} (or the same name without its first words, down to {names[-1]}) is made"
            )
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
    none). BLOCKING (one agent read); never raises.

    Leap 08-d: a goal given to the team (``models.names_the_team``) runs its
    coordinator on the default pair, so that is its pair, whatever agent of
    the user's own may be named "team"."""
    from .models import names_the_team

    provider = model = ""
    name = _clean(agent_name)
    if name and not names_the_team(name):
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
