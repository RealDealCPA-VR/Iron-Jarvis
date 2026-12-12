"""Compare with last time (next leaps 04-d; build-out plan R5.3, idea 04 "Pick
up where you left off"; ``docs/next-leaps/01-comes-to-you-and-scroll-back.md``).

Two things, both read from the record with NO model call:

* :func:`same_job`: the earlier time the same work was done. "The same work"
  is a piece whose title says the same thing in the same words, months and
  days of the week aside (:func:`job_words`, :func:`same_words`: "March
  newsletter" and "April newsletter" are the same work, "Newsletter" and
  "Garden photos" are not). It is looked for in EXACTLY the folder (a coding
  session's own copy counts as its repository) and, when the folder is a
  CONFIRMED client's, in that client's other folders (decision D-04.2: only
  inside one confirmed client; a piece any other owner shares is never
  offered). Only pieces at least :data:`MIN_DAYS` days older than the work
  it is compared with. Every piece goes through the turn's ONE reader
  (``lookup.Reader``): its source asked again, archived and excluded work
  left out, Local only work only for a reader that may see it, and THE WALL
  (``Reader.told``). ``last_time`` is the newest such piece; ``a_year_ago``
  the one nearest a year before (within :data:`YEAR_SLACK_DAYS` days), and
  None when it is ``last_time`` itself.
* :func:`compare_part`: what a chat turn is told when the owner asks to
  compare. The pick-up card's Compare sends ONE fixed sentence written in
  code, :data:`COMPARE_SENTENCE` ("Compare this with the last time we did
  it."), with the chat body's ``compare_with`` (the earlier piece's id). The
  owner can also ASK in their own words (:func:`asked`: "compare this with
  last time", "compare it to a year ago"); then the piece is the one
  :func:`same_job` finds. The turn is told that ONE piece's line (its title,
  when, its file names) and its current recap lines, under
  :data:`COMPARE_LEAD`; the work it is compared with is already told under
  "In this folder" (with its own recap). A piece that may not be told (gone,
  archived, Local only for a turn that leaves the network, another client's,
  another folder that is no client's) is NEVER told: the turn is told
  :data:`COMPARE_REFUSED` instead, which names nothing, so the reply says so
  rather than guess. An earlier time an ask in words FOUND but may not tell
  is :data:`COMPARE_WITHHELD` (H-21: names nothing of it, never "nothing on
  record"); nothing of the time asked for on record is
  :data:`COMPARE_NOTHING`; words inside the ask with any word outside the
  work's name that find no piece are :data:`COMPARE_WHICH` (ask which
  work), never this work's earlier time, and so is a work whose own name
  (:func:`name_words`: a chat is titled with its first message, so with
  the ask) says nothing of which work, or holds one word whose look-alike
  is on record, or is the words before an ask that names no work ("Draft
  the report and compare it with last time", review 2 of H-21) and nothing
  of exactly that name is found. Never on the phone, never to another app.

The fixed sentence points at the record and at nothing else, so the block
and the turn's recall query take it out of the owner's words before they
match anything (``block.without_continue``), as Continue's.

BLOCKING (SQLite). :func:`same_job` RAISES when the record cannot be read
(the card says so in words); :func:`compare_part` never raises.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from ..core.db import session_scope
from . import keys

log = logging.getLogger(__name__)

#: What the pick-up card's Compare sends, word for word (``lib/pickUp.ts``
#: ``COMPARE_SENTENCE``; a test reads it there). Which piece rides the chat
#: body's ``compare_with``.
COMPARE_SENTENCE = "Compare this with the last time we did it."
#: The earlier time is at least this many days older than the work it is
#: compared with (a monthly piece of work's last month counts; yesterday's
#: retry does not).
MIN_DAYS = 25
#: "A year ago": the piece nearest this many days earlier ...
YEAR_DAYS = 365
#: ... and no further from it than this.
YEAR_SLACK_DAYS = 45
#: Earlier pieces read from the record, at most (newest first).
CANDIDATES_READ = 400
#: Of those, pieces asked again at their source, at most (the newest that
#: say the same thing).
MATCHES_ASKED = 40
#: Rows of the folder read to find the work an ask in the owner's words
#: compares with.
JOB_ROWS_READ = 36

#: What an ask is about.
LAST_TIME = "last_time"
A_YEAR_AGO = "a_year_ago"

#: The part of the block (said once, above the one piece).
COMPARE_LEAD = (
    "The owner asked to compare this with an earlier time the same work was done. "
    "That earlier time, from the record:"
)
#: Said when the piece asked for may not be told here. Names nothing.
COMPARE_REFUSED = (
    "(The owner asked to compare this with earlier work, but that work cannot be told in this chat: "
    "it is gone, set aside, kept on this PC, or not this folder's or this client's. Say so plainly; "
    "do not guess what it held.)"
)
#: Said when the owner asked in words and the time they asked for is not on
#: record (H-21: "last time" at least :data:`MIN_DAYS` days before, "a year
#: ago" about a year before; said only when NOTHING of that time is on
#: record, never when a piece was found and withheld).
COMPARE_NOTHING = (
    "(The owner asked to compare this with an earlier time of the same work, but no such time is on "
    f"record here: last time means at least {MIN_DAYS} days before, a year ago means about a year before. "
    "Say so plainly; do not guess, and do not take another time for it.)"
)
#: H-21: said when the owner asked in words and the earlier time WAS found
#: but may not be told in this chat (Local only work for a turn that leaves
#: this network, work set aside, work behind the wall). True, and names
#: nothing of that piece: no title, no date, no client.
COMPARE_WITHHELD = (
    "(The owner asked to compare this with an earlier time of the same work. Such a time is on record, "
    "but it cannot be told in this chat: it is set aside, kept on this PC, or not this folder's or this "
    "client's. Say so plainly: do not say there is none, and do not guess what it held.)"
)
#: Said when the words INSIDE the owner's ask hold a word outside the work's
#: name and found no piece (reviews 4 and 5 of 04-d): they may name other
#: work, so the work's own earlier time is never told in their place. The
#: work they name may still be on record (one word is held to a whole name),
#: so this claims nothing about what is on record, and names nothing.
COMPARE_WHICH = (
    "(The owner asked to compare with an earlier time of the work their words name, but Iron Jarvis "
    "could not tell for sure which earlier work that is. Ask which work they mean; do not guess, and do "
    "not take other work for it.)"
)
#: Room the part may take of the block (``block.BLOCK_CHARS``), at most.
COMPARE_CHARS = 900

_MONTHS = (
    "january february march april may june july august september october november december "
    "sept monday tuesday wednesday thursday friday saturday sunday weekly monthly yearly "
    "annual quarterly daily"
).split()
#: Words that say WHEN, never WHICH work, plus the marks Iron Jarvis adds to
#: a name ("… (continued)").
IGNORED_WORDS = frozenset([*_MONTHS, "continued", "compare", "compared", "again", "time"])
#: "Compare" and its forms: a work's name that holds one is an ask, or made
#: of an ask's words (H-21).
_COMPARE_FORMS = frozenset(["compare", "compared", "compares", "comparing", "comparison"])
#: H-21: the words an ask is made of that ``keys.words`` keeps ("compare" and
#: its forms, "against" of "compare against", "same" of "the same time last
#: year"; "with", "to", "the", "last", "this", "year" are stop words, "time"
#: and "compare" are in :data:`IGNORED_WORDS`). They say THAT the owner
#: compares, never WHICH work: never a work's name, in a title as in the
#: owner's words.
ASK_WORDS = frozenset([*_COMPARE_FORMS, "against", "same"])

_COMPARE_RX = re.compile(r"compare\s+this\s+with\s+the\s+last\s+time\s+we\s+did\s+it\.?", re.IGNORECASE)
#: The owner's own ask: "compare" and, a few words on, "with/to/against"
#: last time, a year ago, last year, or the same time last year. The words
#: between (``work``) may say WHICH work ("compare the garden photos with
#: last time"): :func:`without_ask` keeps them.
_ASK_RX = re.compile(
    r"\bcompar(?:e|ing)\b(?P<work>[^.?!\n]{0,60}?)\b(?:with|to|against)\s+(?:the\s+)?"
    r"(?:(?P<last>last\s+time)|(?P<year>a\s+year\s+ago|last\s+year|(?:the\s+)?same\s+time\s+last\s+year))\b",
    re.IGNORECASE,
)


def asked(text: object) -> str:
    """What the owner's own words ask to compare with: :data:`LAST_TIME`,
    :data:`A_YEAR_AGO` or "". The fixed sentence is :data:`LAST_TIME`."""
    words = " ".join(str(text or "")[:4000].split())
    if _COMPARE_RX.search(words):
        return LAST_TIME
    m = _ASK_RX.search(words)
    if not m:
        return ""
    return LAST_TIME if m.group("last") else A_YEAR_AGO


def without_ask(text: object) -> str:
    """``text`` with the fixed sentence and the owner's ask taken out, the
    words inside the ask kept (what is left may say WHICH work)."""
    return _ASK_RX.sub(lambda m: " " + m.group("work") + " ", _COMPARE_RX.sub(" ", str(text or "")))


def ask_words(text: object) -> str:
    """The words INSIDE the owner's ask that say WHICH work ("compare the
    garden photos with last time": "the garden photos"), or "" (the fixed
    sentence, "compare this/it with ...", or no ask). Only these: words
    elsewhere in the message ("... and send me a summary") or in earlier
    messages never say which work is compared (review 2 of 04-d)."""
    words = " ".join(str(text or "")[:4000].split())
    if _COMPARE_RX.search(words):
        return ""
    m = _ASK_RX.search(words)
    return m.group("work").strip() if m else ""


def job_words(title: object) -> set[str]:
    """The words of a title that say WHICH work (``keys.words``, months,
    days and the "continued" mark left out)."""
    return {w for w in keys.words(title) if w not in IGNORED_WORDS}


def is_ask(title: object) -> bool:
    """H-21: is a work's name an ask to compare (:func:`asked`), or made of
    an ask's words ("compare" or one of its forms)? A chat is titled with
    its first message, so a chat started by typing "Compare the results
    with last time" is NAMED so."""
    text = str(title or "")
    return bool(asked(text)) or bool(keys.words(text) & _COMPARE_FORMS)


def name_words(title: object) -> "tuple[set[str], bool]":
    """``(words, held)``: the words of a work's NAME that say which work,
    and whether only a name of exactly those words may match it.

    H-21: a name that HOLDS a whole ask (:func:`asked`: a chat is titled
    with its first message) is read as the owner's words are
    (:func:`_said_words`): only the words INSIDE the ask (:func:`ask_words`),
    less :data:`ASK_WORDS`. "Compare the results with last time" and
    "Compare the results with last time and draft the report" are both the
    work "results": words around the ask ("and draft the report", "then
    email the team") never count as the work's name (review 1 of H-21).
    What is left with ONE word is held to an exact match, as review 3 of
    04-d holds one word of the owner's ("Survey results" is never the work
    "results").

    Review 2 of H-21: when the ask itself names no work ("compare it /
    this / with last time") and words come BEFORE it ("Draft the report and
    compare it with last time"), those words (:func:`_before_words`) are
    the name, held to an EXACT match whatever their count
    (:func:`named_before_ask`; with none found, :func:`find` answers
    :data:`UNSURE`): the ask's "it" points back at them, and an exact name
    only ever makes a match harder. Words AFTER such an ask ("Compare this
    with last time and send me a summary") still never count; with no word
    before it either, the name says nothing of which work.

    A name made of an ask's words that holds no whole ask ("Comparing the
    results", "Price comparison", or a first message cut short inside its
    ask: "Draft the report and compare the results with la…", the chat
    lane's 48-character title) cannot say which of its words are inside an
    ask: its words less :data:`ASK_WORDS` are held to an EXACT match
    whatever their count, so a word outside an ask only ever makes it
    harder to match, never picks other work (:func:`unfinished_ask`: with
    nothing of exactly it found, :func:`find` answers :data:`UNSURE`).

    Review 3 of H-21: the words before an ask and those of an unfinished
    one are read from the first word that may name work
    (:func:`_without_opening`: "Jarvis," "Hello," "Great," name none).

    Any other name is :func:`job_words` as before (``held`` False: "April
    newsletter" still matches "Write the March newsletter")."""
    if not is_ask(title):
        return job_words(title), False
    if asked(title):
        left = _said_words(title)
        if left:
            return left, len(left) < 2
        return _before_words(title), True
    return job_words(_without_opening(str(title or ""))) - ASK_WORDS, True


def _said_words(words: object) -> set[str]:
    """The words INSIDE the owner's ask that say which work
    (:func:`ask_words`), the ask's own words (:data:`ASK_WORDS`) left out."""
    return job_words(ask_words(words)) - ASK_WORDS


#: Review 3 of H-21: words that open a message and never name work: the
#: app's own name ("Jarvis"; "Iron" only as "Iron Jarvis") and a greeting.
OPENING_NAMES = frozenset(["jarvis", "hello", "hiya", "howdy", "greetings"])
#: ... and a word that only agrees or praises, when a comma or stop follows
#: it ("Great, now compare it with last time"); with none ("Great lakes
#: report") it is a word of the name.
OPENING_AGREES = frozenset([
    "great", "perfect", "awesome", "alright", "excellent", "amazing", "brilliant", "lovely", "wonderful",
    "cool", "nice", "good", "fine", "right", "well", "cheers",
])
_TOKEN_RX = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_AFTER_AGREES_RX = re.compile(r"\s*[,!.:;]")
_IRON_JARVIS_RX = re.compile(r"\biron\s+jarvis\b", re.IGNORECASE)


def _without_opening(text: str) -> str:
    """Review 3 of H-21: ``text`` from its first word that may name work:
    the opening words that never do (:data:`OPENING_NAMES`;
    :data:`OPENING_AGREES` before a comma or stop; words ``keys.words``
    never keeps: stop words, words under four letters) left out. "Jarvis,
    compare this with last time" opens with no word of a name, so it names
    no work and the newest work in the folder is compared (the Handbook's
    nameless ask); before, ``jarvis`` was the work's name and the reply
    asked which work. Only the opening: "Write the report, great" keeps
    "great"."""
    s = _IRON_JARVIS_RX.sub("jarvis", text)
    for m in _TOKEN_RX.finditer(s):
        w = m.group(0).lower().replace("'", "")
        if w in OPENING_NAMES or not keys.words(w):
            continue
        if w in OPENING_AGREES and _AFTER_AGREES_RX.match(s, m.end()):
            continue
        return s[m.start():]
    return ""


def _before_words(text: object) -> set[str]:
    """Review 2 of H-21: the words of ``text`` BEFORE its first whole ask
    (the fixed sentence or :data:`_ASK_RX`) that say which work, the ask's
    own words (:data:`ASK_WORDS`) and (review 3) the opening words that
    never name work (:func:`_without_opening`) left out (set() for no
    ask)."""
    s = " ".join(str(text or "")[:4000].split())
    starts = [m.start() for m in (_COMPARE_RX.search(s), _ASK_RX.search(s)) if m]
    return job_words(_without_opening(s[:min(starts)])) - ASK_WORDS if starts else set()


def named_before_ask(title: object) -> bool:
    """Review 2 of H-21: is a work's name the words BEFORE a whole ask that
    itself names no work ("Draft the report and compare it with last time":
    "draft report")? :func:`name_words` holds such a name to an exact match,
    and :func:`find` answers :data:`UNSURE` when nothing of it is found."""
    return bool(asked(title)) and not _said_words(title) and bool(_before_words(title))


def unfinished_ask(title: object) -> bool:
    """Review 3 of H-21: is a work's name made of an ask's words with no
    whole ask in it (a first message cut short inside its ask by the chat
    lane's 48 characters, "Comparing the results")? It cannot say which of
    its words name the work, so :func:`find` answers :data:`UNSURE` when
    nothing of exactly its name is found, never "nothing on record" (before,
    "Draft the report and compare the results with la…" said nothing was on
    record while "Results" was)."""
    return is_ask(title) and not asked(title)


def _matches(wanted: "set[str]", exact: bool, title: object) -> "tuple[bool, bool]":
    """``(match, near)`` for a piece named ``title``: does its name say
    ``wanted`` (exactly, when either side is held to it: ``exact``, or the
    piece's own name is held, :func:`name_words`: an ask left with one
    word, or a name of an ask's words that holds no whole ask)?
    ``near``: it would match loosely and only exactness kept it out, so it
    MAY be the same work (H-21: nothing found is then not "nothing on
    record")."""
    have, held = name_words(title)
    if not have or not wanted:
        return False, False
    loose = same_words(wanted, have)
    if exact or held:
        hit = have == wanted
        return hit, loose and not hit
    return loose, False


def same_words(a: "set[str]", b: "set[str]") -> bool:
    """Do two titles' :func:`job_words` say the same work? Equal; one the
    other plus one word ("newsletter", "write newsletter"); or at least two
    shared words that are at least half of all their words."""
    if not a or not b:
        return False
    if a == b:
        return True
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    if small <= large and len(large) <= len(small) + 1:
        return True
    shared = a & b
    return len(shared) >= 2 and len(shared) * 2 >= len(a | b)


def _home_key(folder: object) -> str:
    return keys.folder_key(keys.home_folder(str(folder or "")))


def _when(value: Any) -> "datetime | None":
    if isinstance(value, str) and value.strip():
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _at(row: dict[str, Any]) -> "datetime | None":
    """When a piece last changed AS IT IS NOW: its source's own stamp
    (``live_updated``, from ``Reader.live``) when the source gave one, else
    the record's."""
    return _when(row.get("live_updated")) or _when(row.get("updated"))


def _client_id(reader: Any) -> str:
    """The confirmed client whose folder the reader's turn is in ("" for
    none, or when the client tables could not be read)."""
    t = getattr(reader, "turn", None)
    root = getattr(t, "client", None) if getattr(t, "ok", False) else None
    return str(getattr(root, "client_id", "") or "") if root is not None else ""


def may_compare(reader: Any, folder: str, row: dict[str, Any]) -> bool:
    """May a turn in ``folder`` compare with ``row``? Work in EXACTLY the
    folder (a coding session's own copy counts as its repository), or
    (D-04.2) work that is the turn's own confirmed client's ALONE (a row any
    other owner shares is never). Then the reader's own three questions:
    ``allowed`` (archived, excluded, Local only) and THE WALL (``told``).
    Never on the phone, never for another app. Never raises."""
    try:
        if getattr(reader, "phone", False) or getattr(reader, "outside", False):
            return False
        own = _home_key(folder)
        if not own:
            return False
        if _home_key(row.get("folder")) != own:
            cid = _client_id(reader)
            if not cid:
                return False
            from .clients import wall

            owners = wall.owners_of(reader.cmap, folder=row.get("folder") or "", title=row.get("title") or "",
                                    files=[f["path"] for f in row.get("files") or []], waiting=True)
            if owners != frozenset({"client:" + cid}):
                return False
        return bool(reader.allowed(row) and reader.told(row))
    except Exception:  # noqa: BLE001 — unsure: never told
        log.debug("compare: a piece of work could not be cleared; left out", exc_info=True)
        return False


def _places(reader: Any, folder: str) -> list[str]:
    """The folders read for earlier times: the folder, and the turn's
    confirmed client's own folders."""
    out = [_home_key(folder)]
    cid = _client_id(reader)
    if cid:
        try:
            out += [str(r.key or keys.folder_key(r.folder)) for r in reader.cmap.roots_of(cid)]
        except Exception:  # noqa: BLE001 — the folder alone
            log.debug("compare: the client's folders could not be read", exc_info=True)
    return list(dict.fromkeys(k for k in out if k))


def _wanted(words: object, title: object) -> "list[tuple[set[str], bool]]":
    """The way of saying WHICH work (a list of one, or none), with
    whether only a piece named EXACTLY so may answer: the words INSIDE the
    owner's ask (:func:`ask_words` of ``words``, the owner's own last
    message: never the rest of it, never an earlier message) and the work's
    own name.

    * Words that are ALL in the name ("the newsletter" for "Write the April
      newsletter") speak of this work: the name alone.
    * Words with ANY word outside the name (:func:`names_other_work`),
      whether they share a word with it ("the garden budget" for "Sort the
      garden photos", review 5 of 04-d) or none (review 4), are tried
      ALONE, never the name after them: they may name other work, and this
      work's earlier time is never told as the time of the work they name.
      Two words or more are matched as names are
      (:func:`same_words`); ONE word ("the results", "the newsletter") only
      by a piece whose name is that word alone ("Results"), never "Survey
      results" (review 3). What they do not find is :data:`COMPARE_WHICH`.
    * An ask that names no work ("compare this with last time ...") is the
      name alone, so a word outside the ask ("... and send me a summary")
      never picks other work.
    * H-21: the work's NAME is :func:`name_words`: a chat titled with the
      ask ("Compare the results with last time", "... and draft the
      report") is the work "results", held to an exact match: only the
      words inside a title's ask count, as only those of the owner's words
      do, and the ask's own words (:data:`ASK_WORDS`) never count; when the
      title's ask names no work, the words BEFORE it ("Draft the report and
      compare it with last time"), held exact (review 2 of H-21)."""
    said = _said_words(words)
    name, held = name_words(title)
    if said - name:
        order = [(said, len(said) < 2)]
    else:
        order = [(name, held)]
    out: "list[tuple[set[str], bool]]" = []
    for w, exact in order:
        if w and all(w != seen for seen, _ in out):
            out.append((w, exact))
    return out


def names_other_work(words: object, title: object) -> bool:
    """Do the words INSIDE the owner's ask (:func:`ask_words` of ``words``)
    hold any word outside the work's name ``title`` (sharing one word with
    it or none), so that they may name other work? Then only they choose
    the work (:func:`_wanted`)."""
    return bool(_said_words(words) - name_words(title)[0])


def _earlier(reader: Any, folder: str, rows: "list[dict[str, Any]]", wanted: "set[str]", *,
             job: "dict[str, Any] | None", skip: "set[str]", since: datetime,
             cutoff: datetime, exact: bool = False
             ) -> "tuple[list[dict[str, Any]], list[dict[str, Any]], bool]":
    """``(cleared, withheld, near)``: the earlier pieces among ``rows`` whose
    names say ``wanted`` (:func:`_matches`), asked again and still old
    enough AS THEY ARE NOW, split by :func:`may_compare` into those that may
    be told and those found but WITHHELD (H-21: the turn is then told so,
    never "nothing on record"); ``near``: a piece whose name only exactness
    kept out. RAISES when the sources cannot be read."""
    matches: list[dict[str, Any]] = []
    near = False
    for r in rows:
        if job is not None and r["id"] == job.get("id"):
            continue
        if str(r.get("ref") or "") in skip:
            continue
        hit, close = _matches(wanted, exact, r.get("title"))
        near = near or close
        if not hit:
            continue
        matches.append(r)
        if len(matches) >= MATCHES_ASKED:
            break
    if not matches:
        return [], [], near
    live = reader.live(matches)
    cleared: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    for r in matches:
        got = live.get(r["id"])
        # As it is now: a piece that moved on since the record was read may
        # no longer be old enough; a piece gone at its source is not on
        # record at all.
        if got is None or (_at(got) or since) > cutoff:
            continue
        (cleared if may_compare(reader, folder, got) else withheld).append(got)
    return cleared, withheld, near


#: H-21: why :func:`find` found no piece to tell for the time asked for.
#: A piece of it was found and may not be told here.
WITHHELD = "withheld"
#: The way of saying which work was held to an exact name and a piece only
#: exactness kept out may be it, or the work's name says nothing of which
#: work: nothing found is not "nothing on record".
UNSURE = "unsure"


def find(reader: Any, folder: str, *, job: "dict[str, Any] | None" = None, words: str = "",
         now: "datetime | None" = None, exclude_refs: "tuple[str, ...] | list[str]" = (),
         distinct: bool = True, need: str = LAST_TIME
         ) -> "tuple[dict[str, dict[str, Any] | None], str]":
    """:func:`same_job`'s answer and, when it holds no piece for ``need``,
    why: :data:`WITHHELD`, :data:`UNSURE` or "" (nothing of it on record).
    RAISES when the record or the sources cannot be read."""
    none: dict[str, "dict[str, Any] | None"] = {LAST_TIME: None, A_YEAR_AGO: None}
    title = (job or {}).get("title")
    wants = _wanted(words, title)
    if not wants:
        return none, UNSURE
    # Review 2 of H-21: the work's name is the words before an ask that
    # names no work: nothing of exactly that name found is UNSURE (the ask's
    # "it" may point elsewhere), never "nothing on record". Review 3: so is
    # a name of an ask's words with no whole ask (cut short inside it): it
    # cannot say which of its words name the work.
    before = (named_before_ask(title) or unfinished_ask(title)) and not names_other_work(words, title)
    since = (_at(job or {}) or _when(now)
             or datetime.now(timezone.utc).replace(tzinfo=None))
    cutoff = since - timedelta(days=MIN_DAYS)
    places = _places(reader, folder)
    if not places:
        return none, ""
    skip = {str(r) for r in exclude_refs or () if str(r or "").strip()}
    rows = reader.wm.between(before=cutoff, folder_keys=places, limit=CANDIDATES_READ)
    first = none
    why = ""
    # The way of saying WHICH work (``_wanted``, one at most since review 5
    # of 04-d): words inside the ask that find nothing never fall back to
    # the work's own name.
    for wanted, exact in wants:
        cleared, withheld, near = _earlier(reader, folder, rows, wanted, job=job, skip=skip, since=since,
                                           cutoff=cutoff, exact=exact)
        got = _pick(cleared, since, distinct=distinct)
        if got[need] is not None:
            return got, ""
        if first[LAST_TIME] is None:
            first = got
        # H-21: a piece that would answer the time asked for, found and
        # withheld, is said so (never "nothing on record").
        if withheld and _pick([*cleared, *withheld], since, distinct=distinct)[need] is not None:
            why = WITHHELD
        elif not why and (near or before) and not cleared and not withheld:
            why = UNSURE
    return first, why


def same_job(reader: Any, folder: str, *, job: "dict[str, Any] | None" = None, words: str = "",
             now: "datetime | None" = None, exclude_refs: "tuple[str, ...] | list[str]" = (),
             distinct: bool = True, need: str = LAST_TIME) -> dict[str, "dict[str, Any] | None"]:
    """``{"last_time": row | None, "a_year_ago": row | None}`` (see the module
    docstring): earlier pieces of the same work as ``job`` (a row, as it is
    now) or, when the owner's ask in ``words`` (their own last message)
    names WHICH work inside it (:func:`ask_words`), as those words. Measured from
    ``job``'s last change (else ``now``). Rows are as they are NOW (asked
    again). ``distinct`` False keeps ``a_year_ago`` when it is
    ``last_time`` too (an ask for a year ago). ``need``: the time the caller
    answers with; the way of saying which work (:func:`_wanted`: the
    owner's words when any of them is outside the work's name, else the
    work's own name, :func:`name_words`) is tried. RAISES when the record or
    the sources cannot be read."""
    return find(reader, folder, job=job, words=words, now=now, exclude_refs=exclude_refs,
                distinct=distinct, need=need)[0]


def _pick(found: "list[dict[str, Any]]", since: datetime, *, distinct: bool
          ) -> dict[str, "dict[str, Any] | None"]:
    """``{"last_time", "a_year_ago"}`` among ``found`` (see :func:`same_job`)."""
    if not found:
        return {LAST_TIME: None, A_YEAR_AGO: None}
    found = sorted(found, key=lambda r: (_at(r) or datetime.min, r["id"]), reverse=True)
    last = found[0]
    year = None
    target = since - timedelta(days=YEAR_DAYS)
    best = None
    for r in found:
        when = _at(r)
        if when is None:
            continue
        off = abs((when - target).total_seconds())
        if off <= YEAR_SLACK_DAYS * 86400 and (best is None or off < best):
            best, year = off, r
    if distinct and year is not None and year["id"] == last["id"]:
        year = None
    return {LAST_TIME: last, A_YEAR_AGO: year}


def _recap_of(engine: Any, row: dict[str, Any]) -> list[str]:
    """The piece's CURRENT recap lines, each masked and scanned, an Open line
    whose item the owner closed left out ([] for none). RAISES."""
    from . import block as _block
    from . import open_items
    from . import recap as _recap

    with session_scope(engine) as db:
        kept = _recap.recaps_for(db, [row["id"]])
        got = kept.get(row["id"])
        if not got or not _recap.current_for(got, row.get("live_updated") or row.get("updated")):
            return []
        closed = open_items.closed_keys(db, [row["id"]]).get(row["id"])
    lines = open_items.without_closed(got.get("lines") or [], closed) if closed else got.get("lines") or []
    return [ln.strip() for ln in _block.recap_lines({"lines": lines}) if ln.strip()]


def describe(reader: Any, folder: str, row: "dict[str, Any] | None") -> "dict[str, Any] | None":
    """One earlier time as the card answers it: ``{id, kind, title, at, link,
    folder_name, same_folder, files, decisions}`` (``files`` the piece's file
    count, ``decisions`` the Decided lines of its current recap), or None
    when its title cannot be told. RAISES when its recap cannot be read."""
    if row is None:
        return None
    from . import block as _block
    from .index import _iso, link_for

    title = _block._safe(_block._clip(row.get("title") or "", _block.TITLE_CHARS)).strip()
    if not title:
        return None
    lines = _recap_of(reader.engine, row)
    same = _home_key(row.get("folder")) == _home_key(folder)
    return {
        "id": row["id"], "kind": row["kind"], "title": title, "at": _iso(_at(row)),
        "link": link_for(row["kind"], row["ref"]),
        "folder_name": "" if same else keys.folder_name(keys.home_folder(row.get("folder") or "")),
        "same_folder": same,
        "files": int(row.get("files_total") or len(row.get("files") or [])),
        "decisions": sum(1 for ln in lines if ln.startswith("Decided:")),
    }


def _row_by_id(reader: Any, entry_id: str) -> "dict[str, Any] | None":
    from .index import _row
    from .models import WorkEntry

    with session_scope(reader.engine) as db:
        e = db.get(WorkEntry, entry_id)
        return _row(e) if e is not None else None


#: The chat lane's own name for a chat saved with none (``PUT
#: /chat/threads/{id}``): its first message, cut at this many characters
#: with "…" (``test_the_auto_title_rule_is_the_chat_lanes_own`` holds the
#: two in step).
TITLE_TO_BE_CHARS = 48


def title_to_be(first: object) -> str:
    """Review 2 of H-21: the name a chat will have, from its first message,
    as the chat lane gives it (:data:`TITLE_TO_BE_CHARS`)."""
    text = str(first or "")
    return text[:TITLE_TO_BE_CHARS] + ("…" if len(text) > TITLE_TO_BE_CHARS else "")


def saved_name(reader: Any, ref: str) -> str:
    """Review 4 of H-21: the name the turn's own chat is SAVED under (its
    first message as the chat lane names it, or the owner's rename), read as
    the record will read it (``collect.thread_candidates``: one line, at most
    ``collect.TITLE_CHARS``; a coding session's "New session" is no name).
    "" when no chat of that id is saved or it cannot be read. BLOCKING
    (SQLite); never raises."""
    if not str(ref or "").strip():
        return ""
    try:
        from sqlmodel import select

        from ..core.models import BUILD_SURFACE, ChatThreadRecord as T
        from ..harness.sessions import NEW_SESSION_TITLE
        from .collect import TITLE_CHARS, _one_line

        with session_scope(reader.engine) as db:
            got = db.exec(select(T.title, T.surface, T.owner).where(T.id == str(ref))).first()
        if not got:
            return ""
        title, surface, owner = got
        if str(owner or "") == "daemon":
            return ""  # a phone conversation: never on record
        words = _one_line(title, TITLE_CHARS)
        if str(surface or "") == BUILD_SURFACE and words == NEW_SESSION_TITLE:
            return ""
        return words
    except Exception:  # noqa: BLE001 — the name to be stands in
        log.debug("compare: the chat's saved name could not be read", exc_info=True)
        return ""


def _job_of(reader: Any, folder: str, exclude_ref: str, title: str = "", words: str = ""
            ) -> "dict[str, Any] | None":
    """The work an ask in the owner's words compares: the turn's own
    conversation when it is on record in this folder, else the newest piece
    in exactly the folder (by the folder's own key). H-21: a piece whose
    NAME says nothing of which work (:func:`name_words`: a chat titled
    "Compare this with last time") is never that work; the newest piece in
    exactly the folder whose name does is, as for a new chat not yet on
    record.

    Review 2 of H-21: ``title`` is a chat's name to be on its FIRST turn
    (:func:`title_to_be`; the chat lane saves a chat after its reply and the
    record refreshes at most every 20 s). When the record does not have the
    turn's own chat yet and that name says which work (:func:`name_words`),
    the work is that name (a row of no id), never the newest other piece in
    the folder.

    Review 3 of H-21: whenever the owner's ask (``words``, their own last
    message) names no work inside it (:func:`_said_words` empty), not only
    when the name is :func:`named_before_ask`. A first message over 48
    characters is cut short in its name to be ("Write the quarterly budget
    report and compare it…"), so it holds no whole ask; it was swapped for
    the newest other piece (March's newsletter told as last time), while
    every later turn, the chat on record under that same name, told the
    right older chat: the first turn now reads the name as the record will.
    An ask that names work inside it ("compare the garden budget with last
    time") reads as before: those words choose the work.

    Review 4 of H-21: not only on the first turn. A LATER turn sent inside
    the record's refresh window (a second message within 20 s of the last
    refresh) reads a record without the chat too, and was told the newest
    other piece in the folder. Whenever the record does not have the turn's
    own chat, its name is the one it is SAVED under (:func:`saved_name`: the
    record's own name for it once it catches up, a rename included), else
    ``title`` (the chat lane passes the name to be of the body's first
    message on every turn)."""
    own = _home_key(folder)
    rows, _n = reader.wm.for_folder(folder, limit=JOB_ROWS_READ)
    exact = [r for r in rows if _home_key(r.get("folder")) == own]
    mine = [r for r in exact if exclude_ref and str(r.get("ref") or "") == exclude_ref]
    if mine and name_words(mine[0].get("title"))[0]:
        return mine[0]
    if not mine:
        title = saved_name(reader, exclude_ref) or title
    if not mine and name_words(title)[0] and not _said_words(words):
        return {"id": None, "ref": exclude_ref, "title": str(title)}
    others = [r for r in exact if str(r.get("ref") or "") != exclude_ref and name_words(r.get("title"))[0]]
    if not others:
        return None
    live = reader.live(others)
    for r in others:
        got = live.get(r["id"])
        if got is not None and reader.allowed(got) and reader.told(got):
            return got
    return None


def compare_part(reader: Any, folder: str, now: datetime, *, compare_with: str = "", ask: str = "",
                 words: str = "", exclude_ref: str = "", room: int = COMPARE_CHARS, title: str = ""
                 ) -> "tuple[list[str], int, dict[str, Any] | None, list[str]]":
    """THE COMPARE PART of a turn's block: ``(lines, chars used, the piece
    told or None, its recap lines told)``. ``compare_with``: the piece the
    card's Compare named (refused, in words, unless :func:`may_compare`);
    else ``ask`` (:func:`asked` of the owner's words) finds it with
    :func:`same_job`; ``words`` is the owner's OWN LAST MESSAGE, and only
    the words inside its ask may say which work (:func:`_wanted`); ``title``
    the name to be of the chat's first message, for when the record does
    not have the chat (:func:`_job_of`). Nothing asked:
    ``([], 0, None, [])``. Never raises: a record that cannot be read says
    the piece cannot be told."""
    from . import block as _block

    if not (compare_with or ask) or not str(folder or "").strip():
        return [], 0, None, []
    if getattr(reader, "phone", False) or getattr(reader, "outside", False):
        return [], 0, None, []
    room = max(0, min(int(room), COMPARE_CHARS))

    def said(line: str) -> "tuple[list[str], int, None, list[str]]":
        return ([line], len(line) + 1, None, []) if len(line) + 1 <= room else ([], 0, None, [])

    try:
        row: "dict[str, Any] | None" = None
        if compare_with:
            got = _row_by_id(reader, str(compare_with))
            if got is not None:
                live = reader.live([got])
                row = live.get(got["id"])
            if row is None or not may_compare(reader, folder, row):
                return said(COMPARE_REFUSED)
        else:
            job = _job_of(reader, folder, exclude_ref, title, words)
            found, why = find(reader, folder, job=job, words=words, now=now,
                              exclude_refs=[exclude_ref] if exclude_ref else (), distinct=False,
                              need=A_YEAR_AGO if ask == A_YEAR_AGO else LAST_TIME)
            # Only the time asked for: "a year ago" is never answered with
            # last month's.
            row = found.get(A_YEAR_AGO if ask == A_YEAR_AGO else LAST_TIME)
            if row is None:
                # H-21: the time asked for WAS found and may not be told
                # here (Local only, set aside, behind the wall): said so in
                # words that name nothing of it, never "nothing on record".
                if why == WITHHELD:
                    return said(COMPARE_WITHHELD)
                # Words inside the ask with a word outside the work's name
                # (they may name other work) found no piece at all: ask
                # which work (reviews 4 and 5 of 04-d). H-21: so does a
                # name held to one word whose look-alike is on record, and a
                # name that says nothing of which work.
                if found.get(LAST_TIME) is None and found.get(A_YEAR_AGO) is None and (
                        why == UNSURE or names_other_work(words, (job or {}).get("title"))):
                    return said(COMPARE_WHICH)
                return said(COMPARE_NOTHING)
        same = _home_key(row.get("folder")) == _home_key(folder)
        line = _block._safe(_block.entry_line(row, now, with_folder=not same, dated=True))
        if not line:
            return said(COMPARE_REFUSED)
        head = [COMPARE_LEAD, line]
        used = sum(len(x) + 1 for x in head)
        if used > room:
            return said(COMPARE_REFUSED)
        told: list[str] = []
        for ln in _recap_of(reader.engine, row):
            text = "  " + ln
            if used + len(text) + 1 > room:
                break
            told.append(text)
            used += len(text) + 1
        return [*head, *told], used, row, [t.strip() for t in told]
    except Exception:  # noqa: BLE001 — the record is extra; said, never guessed
        log.debug("compare: the earlier time could not be read", exc_info=True)
        return said(COMPARE_REFUSED)


__all__ = [
    "ASK_WORDS", "A_YEAR_AGO", "COMPARE_CHARS", "COMPARE_LEAD", "COMPARE_NOTHING", "COMPARE_REFUSED",
    "COMPARE_SENTENCE", "COMPARE_WHICH", "COMPARE_WITHHELD", "UNSURE", "WITHHELD", "names_other_work",
    "LAST_TIME", "MIN_DAYS", "YEAR_DAYS", "YEAR_SLACK_DAYS", "asked", "compare_part", "describe", "find",
    "is_ask", "job_words", "name_words", "named_before_ask", "title_to_be", "unfinished_ask",
    "ask_words", "may_compare", "same_job", "same_words", "without_ask",
]
