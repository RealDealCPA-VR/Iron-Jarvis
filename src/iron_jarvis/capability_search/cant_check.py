"""BEFORE IRON JARVIS SAYS "I CAN'T", IT CHECKS (intent-first release 3).

THE OWNER'S OCTOBER REQUEST. A local model, asked to combine the documents of
a folder into one PDF, answered "I have no PDF merger tool in this chat". It
was true of that reply: the merge tool (``pdf_arrange``) was never handed to
it. Iron Jarvis has the tool. Models almost never look things up themselves
(finding 10 of ``docs/INTENT-FIRST-TOOLS-PLAN-2026-12-03.md``), and the
look-first check that asks them to was switched off by ANY answer of the
understanding step, an empty or failed one included (finding 7).

WHAT HAPPENS NOW. When a plain chat reply ENDS by saying it cannot do the job
or has no tool for it (``core/cannot.ends_saying_cannot``, the one reader
for "I can't"), Iron Jarvis looks the job up ITSELF, with no model call
(:func:`look_up`, the same list ``find_capability`` searches), and:

* a TOOL (or a setting) for it: it joins the reply through the lookup's own
  join (``route.join_routed`` -> ``join.join_found``: every rule of it, so a
  change is a forced approval card in the stream lane and gets no place in
  the POST lane, which cannot ask; Never run, Local only, Ask first and a
  weak model's tool limit hold), and the model is asked ONCE more with
  :data:`CHECK_NOTE` (``chat_turn.look_first_call``). One extra try, never a
  loop: the lanes' ``_looked_first`` stands for every check of this kind.
* a PAGE (the job lives on a page, not in a tool): the reply stands and the
  page's door goes under it (``join.FOUND.note_pages`` ->
  ``chat_turn.with_looked_up_pages``, the existing open-a-page path). No
  extra model call: the honest reply plus the door is the answer.
* NOTHING covers the job (a word of the job no entry knows that the user's
  own message holds too, "fax this form" / "I can't send faxes", and no
  entry for the rest of the job the user said; a "not offered" line first):
  nothing changes, and the honest reply stands. The look-first check is not
  asked either: Iron Jarvis already looked.
* the check COULD NOT TELL (no entry holds both the job and the user's own
  words, or there are no words to look up): the look-first check asks as it
  did before this release (:func:`looked`).

WHAT IS SEARCHED: the words the reply used for the job, then the user's own
message. An entry is taken only when it holds a word of the job (when the
reply named one) AND a word of the user's own message (two, when the reply
named nothing: "I don't have a tool for that"), so a job the user did not ask
for is never brought by the reply's words alone. A name ("Smith"), a file
name and a number are not job words. Agent nouns are read as their verb
("merger" -> merge).

THE SIX OTHER LANGUAGES: their stop words and the words of saying "I can't"
are passed over and the commonest job words are read in English
(:data:`_GLOSS`); a word left over that no entry knows means nothing is
found. A reply in any other language is not read as "I can't" at all.

WHAT IS KEPT: the reply's record (``understood.Understood.cant``) names what
the check found and what became of each, feature names only.

Pure apart from the join (the caller's lists, changed in place). Never
raises.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from . import index as _index

log = logging.getLogger("iron_jarvis.capability_search.cant_check")

#: At most this many features are brought for one "I can't".
MAX_ADDED = 3
#: How long the lookup may take (it builds the list on first use).
LOOK_TIMEOUT_S = 8.0
#: How much of the user's message is read for its words.
QUESTION_CHARS = 2000

#: The note the model is asked with, ONCE. ``{found}`` is the numbered
#: lines and the join's own note (what joined, what asks first, what got no
#: place and why).
CHECK_NOTE = (
    "(From Iron Jarvis, not from the user. Your reply above says you cannot do "
    "this, or that you have no tool for it. Before it is sent, Iron Jarvis "
    "looked up what it has for the task:\n{found}\n"
    "If one of these does what the user asked, use it now instead of the reply "
    "above: a change shows the user an approval card when you call its tool, so "
    "do not ask in words first. If one could not be given to you here, the line "
    "above says why: say that plainly. If none of these does what the user "
    "asked, or the user did not ask Iron Jarvis to do anything, answer with the "
    "single word KEEP and the reply above is sent as it is. You are asked this "
    "once.)"
)

#: What the check decided (the record's ``state``).
STATE_ADDED = "added"
STATE_PAGE = "page"
STATE_NOTHING = "nothing"
STATE_FAILED = "failed"
#: The reasons for "nothing" that are a real answer: a word of the user's
#: no entry knows, with nothing for the rest of the job; Iron Jarvis's own
#: "not offered" line; a tool found that could not be given here. Any OTHER
#: "nothing" (no entry holds the job and the user's words, no words to look
#: up) means the check could not tell, and the look-first check asks as it
#: did before this release (review of release 3).
SURE_NOTHING = frozenset({"unknown", "not_offered", "no_place"})


def looked(look: "Look") -> bool:
    """Did the check give an answer that stands in for the look-first check
    (a tool, a page, or a sure "nothing")? A fault or an unsure "nothing"
    leaves that check to ask as before."""
    if look.state in (STATE_ADDED, STATE_PAGE):
        return True
    return look.state == STATE_NOTHING and look.why in SURE_NOTHING

#: Words that say "a tool" or "here" and name no job (passed over).
_FILLER = frozenset(_index.tokens(
    "tool tools feature features integration integrations capability capabilities ability abilities way ways "
    "means option options access function functions command commands plugin plugins extension extensions "
    "utility utilities chat chats conversation session here now currently current available armed right moment "
    "directly myself yourself itself this that these those it them thing things something anything everything "
    "help assist handle do does doing done make making get getting actually really able unable our your my "
    "their his her its you we us me any some all every each one ones the a an "
    # Every page of the app is opened, shown and seen: these name no job
    # ("I can't open the usage page" is about usage).
    "page pages open opening show showing see view screen tab tabs button take go"
))
_FILE_NAME_RX = re.compile(r"[^\s\"'`]+\.[A-Za-z][A-Za-z0-9]{1,4}\b")
_WORD_RX = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)
_HAS_DIGIT_RX = re.compile(r"\d")

#: The six other languages: words of saying "I can't" / "I have no tool"
#: and the commonest small words, passed over (``core/claim_languages``'s
#: own stop words are added to these).
_OTHER_SKIP = frozenset("""
no puedo pude podido logré conseguí consigo fui soy capaz posible puede tengo dispongo cuento hay
herramienta herramientas función funciones opción forma manera acceso para con esta este estos estas
je ne peux pouvais pas pu arrive suis parvenu parvenue réussi il impossible ai aucun aucune outil outils
fonction fonctions fonctionnalité fonctionnalités moyen moyens option options accès pour ce ces cette
ich konnte kann könnte nicht leider habe gibt steht kein keine keinen keinerlei werkzeug tool funktion
möglichkeit zugriff zum zur um diese dieser dieses
non sono riuscito riuscita riesco posso ho potuto grado c'è dispongo strumento strumenti funzione modo
opzione accesso per questo questa questi
não nao consegui consigo pude posso fui tenho há disponho ferramenta ferramentas função funções opção
maneira acesso esta este estes estas
ik kon kan niet ben geslaagd heb geen er tool hulpmiddel functie mogelijkheid manier toegang om deze
uno una unos unas solo sola todos todas todo toda en de del al
un une seul seule seuls tous toutes tout dans du au aux
einen einem einer eines alle allen nur in im zu
tutti tutte tutto solo sola uno una nel nella
um uma só todos todas tudo em no na
een alle alleen in
""".split())
#: The commonest job words of the six languages, in the list's English. A
#: word is read by its start ("combinar", "combiner", "kombinieren").
_GLOSS: tuple[tuple[str, str], ...] = (
    ("combin", "merge"), ("fusion", "merge"), ("unir", "merge"), ("unire", "merge"), ("junt", "merge"),
    ("zusammenf", "merge"), ("kombin", "merge"), ("vereine", "merge"), ("fonder", "merge"),
    ("mescl", "merge"), ("samenvoeg", "merge"), ("assembl", "merge"), ("regroup", "merge"),
    ("envi", "send"), ("envoy", "send"), ("mand", "send"), ("schick", "send"), ("versend", "send"),
    ("send", "send"), ("invi", "send"), ("verzend", "send"), ("verstur", "send"), ("stur", "send"),
    ("convert", "convert"), ("konvert", "convert"), ("umwandel", "convert"), ("omzet", "convert"),
    ("renombr", "rename"), ("renomm", "rename"), ("umbenenn", "rename"), ("rinomin", "rename"),
    ("renome", "rename"), ("hernoem", "rename"),
    ("archivo", "file"), ("fichero", "file"), ("fichier", "file"), ("datei", "file"), ("arquivo", "file"),
    ("ficheiro", "file"), ("bestand", "file"),
    ("document", "document"), ("dokument", "document"),
    ("carpeta", "folder"), ("dossier", "folder"), ("ordner", "folder"), ("cartella", "folder"),
)


@dataclass
class Look:
    """What the check found for one "I can't"."""

    state: str = STATE_NOTHING
    #: Tools and settings to bring (``index.Capability``), best first.
    entries: list = field(default_factory=list)
    #: A page of the page table that does the job (``index.Capability``).
    page: Any = None
    #: ``en`` or the code of one of the six languages.
    lang: str = "en"
    #: Why nothing was found (a code: ``unknown``, ``not_offered``,
    #: ``no_match``, ``no_words``), for the log.
    why: str = ""


def _known(idx: Any, word: str) -> bool:
    toks = _index.tokens(word)
    return bool(toks) and not idx.unknown_words(word)


def _as_verb(idx: Any, word: str) -> str:
    """An agent noun read as its verb when the list knows the verb and not
    the noun ("merger" -> "merge", "converter" -> "convert"); else ""."""
    w = word.lower()
    if w.endswith("s") and (w.endswith("ers") or w.endswith("ors")):
        w = w[:-1]
    if not (w.endswith("er") or w.endswith("or")):
        return ""
    for cut in (1, 2, 3):
        candidate = w[:-cut]
        if len(candidate) >= 3 and _known(idx, candidate):
            return candidate
    return ""


def job_words(idx: Any, job: str, lang: str = "en") -> tuple[list[str], list[str], list[str]]:
    """``(known search words, unknown search words, the words to search
    with)`` of the words a reply used for the job (module docstring)."""
    known: list[str] = []
    unknown: list[str] = []
    kept: list[str] = []
    text = _FILE_NAME_RX.sub(" ", str(job or ""))
    skip = set(_OTHER_SKIP)
    if lang != "en":
        try:
            from ..core.claim_languages import _STOPWORDS

            skip |= set(_STOPWORDS.get(lang, ()))
        except Exception:  # noqa: BLE001
            pass
    for at, raw in enumerate(_WORD_RX.findall(text)):
        if _HAS_DIGIT_RX.search(raw):
            continue
        if lang == "en" and at > 0 and raw[:1].isupper() and raw[1:].islower():
            continue  # a name ("Smith"), not the job; "PDFs" is a job word
        word = raw.lower()
        if lang != "en":
            if word in skip:
                continue
            gloss = next((en for start, en in _GLOSS if word.startswith(start)), "")
            if gloss:
                word = gloss
        toks = [t for t in _index.tokens(word) if t not in _FILLER]
        if not toks:
            continue
        if _known(idx, word):
            known.extend(t for t in toks if t not in known)
            kept.append(word)
            continue
        verb = _as_verb(idx, word) if lang == "en" else ""
        if verb:
            known.extend(t for t in _index.tokens(verb) if t not in known)
            kept.append(verb)
            continue
        unknown.extend(t for t in toks if t not in unknown)
    return known, unknown, kept


def look_up(platform: Any, said: Any, question: Any) -> Look:
    """What Iron Jarvis has for the job the reply said it cannot do.
    BLOCKING (the list may be built on first use): the caller runs it in a
    worker thread. Never raises (a fault is ``failed``)."""
    lang = str(getattr(said, "language", "en") or "en")
    try:
        from .join import joinable, usable_first
        from .route import _listed
        from .tool import _not_needed

        idx = _index.index_for(platform)
        own = " ".join(str(question or "")[:QUESTION_CHARS].split())
        user = set(_index.tokens(own))
        if not user:
            return Look(lang=lang, why="no_words")
        known, unknown, kept = job_words(idx, str(getattr(said, "job", "") or ""), lang)
        if lang != "en" and not known:
            # Another language, and nothing of the job read in English: not
            # guessed from the user's words alone.
            return Look(lang=lang, why="no_words")
        query = " ".join(kept + [own])
        need_user = 1 if known else 2
        job = set(known)
        stranger = any(word in user for word in unknown)
        if stranger:
            # The job is named, in the user's OWN words too, by a word no
            # entry knows ("fax this form" / "I can't send faxes", "collate
            # these pdfs into one file"). A word only the reply used ("no
            # shell/PDF merger tool") is the model's own framing and decides
            # nothing. The unknown word is passed over and the rest of the
            # job is looked up, held to the job words the USER said too
            # ("pdfs", not the reply's "send") and to two of the user's
            # words: "collate these pdfs into one file" finds the merge tool;
            # "fax this form" (the user never said "send") and "book me a
            # flight" (one word, "book") find nothing, and nothing changes.
            job = {word for word in known if word in user}
            if not job:
                return Look(lang=lang, why="unknown")
            need_user = 2
        passing: list[Any] = []
        for _score, entry in idx.search(query, _index.MAX_RESULTS):
            words = idx.words_of(entry)
            if job and not (words & job):
                continue
            if len(words & user) < need_user:
                continue
            passing.append(entry)
        if not passing:
            return Look(lang=lang, why="unknown" if stranger else "no_match")
        if passing[0].kind == "not_offered":
            # Iron Jarvis's own list says it does not do this: the reply is
            # right.
            return Look(lang=lang, why="not_offered")
        can = joinable()
        tools = [
            e for e in usable_first(passing)
            if e.kind in ("tool", "setting", "secret") and _listed(e, can) and not _not_needed(e)
        ][:MAX_ADDED]
        if tools:
            # A tool for the job beats a page that shows it ("which of my
            # schedules run on Mondays": the list tool, not the page).
            return Look(state=STATE_ADDED, entries=tools, lang=lang)
        page = next((e for e in passing if e.kind == "page"), None)
        if page is not None and getattr(page, "place", False) and not _not_needed(page):
            return Look(state=STATE_PAGE, page=page, lang=lang)
        return Look(lang=lang, why="no_match")
    except Exception:  # noqa: BLE001 — a fault: nothing changes
        log.debug("cant check lookup failed", exc_info=True)
        return Look(state=STATE_FAILED, lang=lang, why="error")


def bring(platform: Any, look: Look, *, ctx: Any, join: Any, record: Any = None) -> str:
    """Act on *look*: join its tools (``join(routed)`` is the lane's own
    ``chat_turn.join_route_first`` with its lists) and return the note the
    model is asked once with, or leave its page's door for the reply's end
    and return "". Writes the reply's record. Never raises."""
    routed = None
    try:
        from .join import FOUND, turn_key
        from .route import Routed

        if look.state == STATE_PAGE and look.page is not None:
            from .tool import entry_line

            _line, row = entry_line(platform, look.page)
            FOUND.note_pages(turn_key(ctx), [row])
            return ""
        if look.state != STATE_ADDED or not look.entries:
            return ""
        routed = Routed(entries=list(look.entries))
        found = str(join(routed) or "").strip()
        if not found:
            look.state, look.why = STATE_NOTHING, "no_place"
            return ""
        return CHECK_NOTE.format(found=found)
    except Exception:  # noqa: BLE001
        log.debug("cant check join failed", exc_info=True)
        look.state = STATE_FAILED
        return ""
    finally:
        _keep(record, look, routed)
        # Names only, never a word of the reply or of the user.
        log.info(
            "cant check: %s lang=%s found=%s page=%s why=%s", look.state, look.lang,
            [getattr(e, "id", "") for e in look.entries], getattr(look.page, "id", ""), look.why,
        )


def _keep(record: Any, look: Look, routed: Any) -> None:
    if record is None:
        return
    try:
        record.cant = look
        record.cant_routed = routed
    except Exception:  # noqa: BLE001
        pass


__all__ = ["CHECK_NOTE", "Look", "MAX_ADDED", "SURE_NOTHING", "bring", "job_words", "look_up", "looked"]
