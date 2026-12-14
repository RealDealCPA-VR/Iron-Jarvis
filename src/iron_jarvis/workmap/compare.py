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
  record"); an older time told while the newest on record is withheld is
  told under :data:`COMPARE_NOT_LAST` (review 5 of H-21: never as the last
  time; the card then shows none); nothing of the time asked for on record is
  :data:`COMPARE_NOTHING`; words inside the ask with any word outside the
  work's name that find no piece are :data:`COMPARE_WHICH` (ask which
  work), never this work's earlier time, and so is a work whose own name
  (:func:`name_words`) holds one word whose look-alike is on record, or is
  the words before an ask that names no work ("Draft the report and compare
  it with last time", review 2 of H-21) and nothing of exactly that name is
  found. The turn's own chat is named by ONE function in every state,
  :func:`chat_name` (review 5 of H-21: the name it is saved under wins).
  Review 7 of H-21, THE OWNER'S DECISION of 2026-12-12 ("Ship simple
  rule"): a chat is named by its first message, so a chat started by typing
  the ask is named ONLY by it (:func:`only_the_ask`); its work is never
  guessed: its first message, and any ask that names no work, is told
  :data:`COMPARE_ASK_WHICH` with the folder's recent work by name (no time,
  never "nothing on record"), and a later ask whose words name the work is
  that work (:func:`_job_of`). Never on the phone, never to another app.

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
#: Review 5 of H-21: said ABOVE :data:`COMPARE_LEAD` when the newest earlier
#: time of the work on record (the true last time) may not be told in this
#: chat and an older time is told: whatever is told as last time is the
#: newest time on record, or the turn is told it is not. Names nothing of
#: the later time: no title, no date, no client.
COMPARE_NOT_LAST = (
    "(A later time of this same work is on record, but it cannot be told in this chat: it is set aside, "
    "kept on this PC, or not this folder's or this client's. So the earlier time below is NOT the last "
    "time: say so plainly, and do not guess what the later time held.)"
)
#: ... and when the time nearest a year before may not be told and a farther
#: one is.
COMPARE_NOT_YEAR = (
    "(A time of this same work nearer to a year ago is on record, but it cannot be told in this chat: it "
    "is set aside, kept on this PC, or not this folder's or this client's. So the earlier time below is "
    "NOT the time nearest a year ago: say so plainly, and do not guess what the other time held.)"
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
#: Review 7 of H-21, THE OWNER'S DECISION of 2026-12-12 ("Ship simple rule"):
#: said when the turn's own chat is named only by the ask (a chat is named by
#: its first message: "Compare the results with last time", "Compare this
#: with last time"; :func:`only_the_ask`) and this ask is its first message
#: or names no work. Iron Jarvis does not guess which work the chat is about:
#: no earlier time, no time at all, never "nothing on record"; the reply asks
#: which work. Names nothing.
COMPARE_ASK_WHICH = (
    "(The owner asked to compare with an earlier time, but this chat is named only by that ask, so Iron "
    "Jarvis cannot tell which work it is about. Ask the owner, in plain words, which work they mean; do "
    "not guess, do not give any time, and do not say there is none.)"
)
#: ... and under it, when this folder has work this turn may be told, its
#: names (newest first, one per work, no date), so the owner can answer in
#: one line: an ask that names the work (:func:`_job_of`).
COMPARE_CHOICES = (
    'Recent work in this folder: {names}. The owner can answer in one line, such as "compare {name} with {when}".'
)
#: H-34 part D (H-30's open item): when two works on the line have the same
#: name (two long names cut to the same words), each carries the day it was
#: last worked on, "(11 Dec)" (:func:`_told_apart`), and the line ends with
#: this. A name and its day, copied into the answer, is still read as an ask
#: (at most 48 + 9 characters) and finds THAT work (:func:`_copied_cut`).
COMPARE_CHOICES_DATED = (
    " Two of these have the same name, told apart by the day each was last worked on; the owner can name "
    'one with its day, such as "compare {dated} with {when}".'
)
#: The month as a day on the line is written (English, whatever the PC's
#: own language, so the answer copied from it is read back the same).
_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
#: A day the line gave a name, at the end of the words inside an ask.
_DAY_TAIL_RX = re.compile(r"\s*\((\d{1,2}) (" + "|".join(_MONTH_ABBR) + r")\)$", re.IGNORECASE)
#: ... or anywhere in the owner's message ("..., the one from 11 Dec").
_DAY_ANY_RX = re.compile(r"\b(\d{1,2})\s+(" + "|".join(_MONTH_ABBR) + r")[a-z]*\b", re.IGNORECASE)
#: Names offered under :data:`COMPARE_ASK_WHICH`, at most ...
CHOICES_NAMED = 5
#: ... each cut to this many characters (an answer that repeats one is still
#: read as an ask: ``_ASK_RX`` reads up to 60 between "compare" and "with").
CHOICE_CHARS = 48
#: Room the part may take of the block (``block.BLOCK_CHARS``), at most.
COMPARE_CHARS = 900
#: The record's own mark for a piece saved with no name (``collect.UNTITLED``;
#: ``test_the_chats_name_now_reads_every_state_in_one_place`` holds the two in
#: step).
_UNTITLED = "(no title)"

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


#: H-30 (B3): one more end of an ask after the first, in the same sentence:
#: ``compare Budget with last time's figures with last time`` (a name that
#: holds "with last time", copied from the line of choices) asks about
#: "Budget with last time's figures", never about "Budget". Linear: each
#: try reads at most 60 characters.
_ASK_END_RX = re.compile(
    r"(?P<between>[^.?!\n]{0,60}?)(?P<end>\b(?:with|to|against)\s+(?:the\s+)?"
    r"(?:(?P<last>last\s+time)|(?P<year>a\s+year\s+ago|last\s+year|(?:the\s+)?same\s+time\s+last\s+year)))\b",
    re.IGNORECASE,
)
#: ... unless what comes between starts a second ask of its own ("... with
#: last time and with a year ago", "..., to last year").
_SECOND_ASK_RX = re.compile(r"^\s*(?:[,;:&]|(?:and|or|but|then|also|plus|vs|versus)\b)", re.IGNORECASE)
#: How many more ends one ask may take in.
_ASK_ENDS = 3
#: H-31 (part D; H-30's open item, review 5; review 6 of H-31, the brief's
#: rule): right after an end of an ask, an apostrophe s (straight or curly):
#: the end says WHOSE something is ("last time's figures", "last year's
#: venue"), so it is part of a name and the ask may run past it.
_PART_OF_A_NAME_RX = re.compile(r"['\u2019]s\b")


def _ask(words: str) -> "tuple[str, str, bool] | None":
    """``(the words inside the owner's ask, LAST_TIME or A_YEAR_AGO, held)``
    for ``words`` (spaces already folded), or None for no ask. H-30 (B3):
    the ask ends at its LAST end in the sentence when what comes between is
    part of a name (:data:`_ASK_END_RX`, not :data:`_SECOND_ASK_RX`, and no
    word of an ask): ``held`` then, and only a piece of exactly those words
    may answer (:func:`_wanted`). Before, the first end closed the ask, so
    the answer the line of choices suggests for "Budget with last time's
    figures" asked about "Budget" and told that other work's time.

    H-31 (part D, the brief's rule): the ask runs past an end only when
    that end is itself part of a name: followed straight away by an
    apostrophe s (:data:`_PART_OF_A_NAME_RX`: "Budget with last time's
    figures"), or by the next end with nothing between ("with last time
    with last year"). Any other words after an end are the owner's own
    sentence going on ("compare the newsletter with last time before I send
    it to last year's subscribers", "... to check it against last year"),
    so the ask ends there; a name holding an end with no apostrophe s
    ("Budget with last time figures") is read to that end."""
    m = _ASK_RX.search(words)
    if not m:
        return None
    start, stop, at, last = m.start("work"), m.end("work"), m.end(), bool(m.group("last"))
    held = False
    for _ in range(_ASK_ENDS):
        n = _ASK_END_RX.match(words, at)
        if n is None:
            break
        between = n.group("between")
        if _SECOND_ASK_RX.match(between) or keys.words(between) & _COMPARE_FORMS:
            break
        if between.strip() and not _PART_OF_A_NAME_RX.match(words, at):
            break
        stop, at, last, held = n.start("end"), n.end(), bool(n.group("last")), True
    return words[start:stop], (LAST_TIME if last else A_YEAR_AGO), held


def asked(text: object) -> str:
    """What the owner's own words ask to compare with: :data:`LAST_TIME`,
    :data:`A_YEAR_AGO` or "". The fixed sentence is :data:`LAST_TIME`. H-30:
    the ask's LAST end in the sentence says which (:func:`_ask`)."""
    words = " ".join(str(text or "")[:4000].split())
    if _COMPARE_RX.search(words):
        return LAST_TIME
    got = _ask(words)
    return got[1] if got is not None else ""


def ask_held(text: object) -> bool:
    """H-30 (B3): do the words inside the owner's ask run past an end of an
    ask ("Budget with last time's figures")? Only a piece of exactly those
    words may then answer."""
    words = " ".join(str(text or "")[:4000].split())
    if _COMPARE_RX.search(words):
        return False
    got = _ask(words)
    return bool(got and got[2])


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
    got = _ask(words)
    return got[0].strip() if got is not None else ""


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
    newsletter" still matches "Write the March newsletter").

    Review 5 of H-21: the record's own mark for a piece saved with no name
    (``collect.UNTITLED``, "(no title)") says nothing of which work: no
    word (before, it was the work "title")."""
    if str(title or "").strip() == _UNTITLED:
        return set(), False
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
#: H-30 (B1, B2): words of a greeting, thanks or small talk that never name
#: work (``keys.STOP_WORDS`` holds the shortest and commonest already). A
#: name made only of them ("Good morning", "Quick question", "Hello there")
#: names no work, and neither do such words before an ask that names none
#: ("Thanks for yesterday, that was really helpful. Now compare this with
#: last time"): :func:`names_no_work` (a name's words are unchanged:
#: "Great lakes report" keeps "great"). Any other word
#: beside them still names work ("Quick question about the pond pump").
#: Words that are a short work's whole name beside a three-letter word
#: ("Mind map", "Back up", "Time off", "Reply to Sam") are left out, so such
#: a name is still read as a name.
NO_WORK_WORDS = frozenset("""
    hello hiya howdy greetings jarvis iron morning afternoon evening night good great hope hoping hoped well
    kindly cheers dear appreciate appreciated helpful really lovely nice cool awesome perfect wonderful
    brilliant amazing excellent alright fine right weekend minute minutes moment while earlier later soon
    before after since still already ever always been being thinking think thought wondering wonder quick
    question questions something anything everything nothing stuff else went going gone maybe perhaps
    actually basically honestly anyway able know hear heard said says sorry mean means finished busy slow
    wait forget remember quickly briefly whenever happy glad
""".split())
_TOKEN_RX = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_AFTER_AGREES_RX = re.compile(r"\s*[,!.:;]")
_IRON_JARVIS_RX = re.compile(r"\biron\s+jarvis\b", re.IGNORECASE)


def _without_opening(text: str) -> str:
    """Review 3 of H-21: ``text`` from its first word that may name work:
    the opening words that never do (:data:`OPENING_NAMES`;
    :data:`OPENING_AGREES` before a comma or stop; words ``keys.words``
    never keeps: stop words, words under four letters) left out. "Jarvis,
    draft the report and compare it with last time" names the work "draft
    report"; "Jarvis, compare this with last time" opens with no word of a
    name, so it is only its ask (review 7 of H-21: asked which work; before
    review 3, ``jarvis`` was the work's name). Only the opening: "Write the
    report, great" keeps "great"."""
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


def names_no_work(text: object) -> bool:
    """H-30 (B1, B2): do ``text``'s words name no work at all? Of an ask or
    a name of an ask's words (:func:`is_ask`): it is only the ask
    (:func:`only_the_ask`, THE one predicate: a greeting or thanks before
    the ask names no work, any other word there does, "Great lakes report:
    compare it with last time") and the words inside it name none
    (:func:`_said_words` less :data:`NO_WORK_WORDS`). Of any other text: its
    name words (:func:`name_words`) are all :data:`NO_WORK_WORDS` ("Hi",
    "Good morning", "Quick question"). Read on a chat's UNCUT first message
    whenever its name is that message's cut (:func:`_job_of`)."""
    if is_ask(text):
        return only_the_ask(text) and not (_said_words(text) - NO_WORK_WORDS)
    return not (name_words(text)[0] - NO_WORK_WORDS)


def named_before_ask(title: object) -> bool:
    """Review 2 of H-21: is a work's name the words BEFORE a whole ask that
    itself names no work ("Draft the report and compare it with last time":
    "draft report")? :func:`name_words` holds such a name to an exact match,
    and :func:`find` answers :data:`UNSURE` when nothing of it is found.
    H-30 (B1): words of a greeting, thanks or small talk there
    (:data:`NO_WORK_WORDS`) name no work, so "Thanks for yesterday, that was
    really helpful. Now compare this with last time." is only the ask
    (:func:`only_the_ask`), whatever its length."""
    return bool(asked(title)) and not _said_words(title) and bool(_before_words(title) - NO_WORK_WORDS)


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
    record").

    Review 1 of H-30: a name the chat lane CUT ("… and comp…") may end in a
    piece of a word; held to an exact name, it is also read without its last
    word (:func:`_kept_whole`), so a long first message whose work is read
    whole (:func:`_whole_name`) still finds its earlier time saved under the
    cut of the same words."""
    have, held = name_words(title)
    if not have or not wanted:
        return False, False
    loose = same_words(wanted, have)
    if exact or held:
        hit = have == wanted or _kept_whole(title) == wanted
        return hit, loose and not hit
    return loose, False


_CUT_TAIL_RX = re.compile(r"\S*…$")


def _kept_whole(title: object) -> "set[str] | None":
    """Review 1 of H-30: the name words of a name the chat lane cut (it ends
    in "…", :func:`title_to_be`) less its last word, which the cut may have
    split ("comp…"); None for a name that was not cut. Pure."""
    s = str(title or "").rstrip()
    if not s.endswith("…"):
        return None
    return name_words(_CUT_TAIL_RX.sub("", s))[0] or None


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


def only_the_ask(title: object) -> bool:
    """Review 7 of H-21 (THE OWNER'S DECISION of 2026-12-12, "Ship simple
    rule"): is a chat's name ONLY an ask, so that it names no work of the
    chat's own? A whole ask (:func:`asked`) whose work words, if any, are
    the words inside it (:func:`name_words`): "Compare the results with last
    time", "Compare this with last time", "Jarvis, compare this with last
    time", "Compare the results with last time and draft the report" (words
    around an ask that names work never count, review 1), the fixed
    sentence. Not a name whose words BEFORE an ask that names no work name
    the work (:func:`named_before_ask`: "Draft the report and compare it
    with last time"), nor a name cut short inside its ask
    (:func:`unfinished_ask`), nor any other name: those are real names.
    :func:`_job_of` never guesses the work of a chat so named: it asks.

    Review 10 of H-21 (THE OWNER'S DECISION of 2026-12-13, "Fix first"): so
    is a name made of an ask's words (:func:`is_ask`) that keeps no word
    naming work (:func:`name_words`): a first message that is only an ask,
    over 48 characters, whose cut (the chat's name) keeps no such word
    ("Can you please compare what we have done so far …"), and a name of an
    ask's words alone ("Could you do a comparison for me, please?"). An ask
    that names no work is asked which work, whatever its length (before,
    such a name was not "only the ask" and said no work, so 04-d's newest
    other piece stood in for the work: a guessed last time, on its first
    message too)."""
    if asked(title) and not named_before_ask(title):
        return True
    return is_ask(title) and not name_words(title)[0]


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
        # H-30 (B3): words that run past an end of an ask are a whole name.
        order = [(said, len(said) < 2 or ask_held(words))]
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


def _fold(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


_MARK_RX = re.compile(r"[.?!]")
_END_MARKS_RX = re.compile(r"^[.?!\s]+|[.?!]+$")


def choice_name(name: object) -> str:
    """Review 10 of H-21: a work's name as the line of choices offers it
    (:func:`_choices`) and as :func:`_copied_cut` reads an answer copied
    from it. Chats are named by their first message, so a name often holds
    ".", "?" or "!", which end the words of an ask (:data:`_ASK_RX`): copied
    into the answer the line suggests, such a name was not read as an ask
    at all. Each is made a comma when a space follows it ("Sort the garden
    photos, Then rename them by date"), a space inside a word
    ("report.docx": "report docx"), and left off at the name's start and
    end: one character for one inside the name, so a cut name (it ends in
    "…") keeps its length unless it starts with a mark. Words are unchanged
    (``keys.words`` reads letters and digits only)."""
    s = _END_MARKS_RX.sub("", str(name or "").strip())
    return _MARK_RX.sub(lambda m: "," if m.end() < len(s) and s[m.end()].isspace() else " ", s)


def _copied_cut(reader: Any, folder: str, words: object, rows: "list[dict[str, Any]]", *,
                skip: "set[str]", job: "dict[str, Any] | None") -> "tuple[set[str], bool]":
    """Review 9 of H-21 (the owner's decision of 2026-12-12, "One more
    round"): ``(the work's whole name, two works)`` for the words INSIDE the
    owner's ask (:func:`ask_words`) when they are a name the line of choices
    (:func:`_choices`) had to CUT, copied into the answer it suggests
    ("compare Plan the spring seed swap with the allotment so… with last
    time"). Such words are a few of the work's words, so they did not find
    it by words (:func:`same_words`) and the reply asked which work again.
    When they equal a piece's name cut by the same ``block._clip``
    (:data:`CHOICE_CHARS`), with or without its trailing mark, and that name
    WAS cut, the answer is THAT work's whole name (:func:`name_words`), to be
    matched exactly; when they are the names (cut, or whole) of two works,
    ``(set(), True)``: the reply asks which work. ``(set(), False)``
    otherwise: nothing is loosened, a name the line did not cut is found as
    before.

    The pieces read: ``rows`` (the earlier ones :func:`_find` reads) and the
    folder's own newest (the ones the line offers from). RAISES when the
    record cannot be read."""
    from . import block as _block

    plain = " ".join(ask_words(words).split())
    # H-34 part D: a name the line told apart by its day ("… (11 Dec)"):
    # the day chooses between the works the name is cut from.
    day = ""
    tail = _DAY_TAIL_RX.search(plain)
    if tail is not None:
        plain = plain[:tail.start()].rstrip()
        day = _day_key(tail.group(1), tail.group(2))
    # A cut name is CHOICE_CHARS - 1 characters and its mark, less one space
    # when the cut fell after one; without its mark, one shorter.
    if not (CHOICE_CHARS - 2 <= len(plain) <= CHOICE_CHARS):
        return set(), False
    said = plain.casefold()
    own = _home_key(folder)
    recent, _n = reader.wm.for_folder(folder, limit=JOB_ROWS_READ)
    works: dict[frozenset[str], set[str]] = {}
    pieces: dict[frozenset[str], list[dict[str, Any]]] = {}
    # H-34 review 2: each work's pieces in the order the line of choices
    # reads them (the folder's own newest), for the day it SHOWED.
    shown: dict[frozenset[str], list[dict[str, Any]]] = {}
    cut_seen = False
    mine = [(x, True) for x in recent if _home_key(x.get("folder")) == own]
    for r, on_line in [*((x, False) for x in rows), *mine]:
        if job is not None and job.get("id") is not None and r.get("id") == job.get("id"):
            continue
        if str(r.get("ref") or "") in skip:
            continue
        title = str(r.get("title") or "")
        clip = _block._clip(title, CHOICE_CHARS)
        # Review 10: as the line offers it (:func:`choice_name`).
        offered = choice_name(clip)
        if clip != " ".join(title.split()) and said in (_fold(offered), _fold(offered[:-1])):
            cut_seen = True
        elif _fold(choice_name(title)) != said:
            continue
        have = name_words(title)[0]
        if have:
            key = frozenset(job_words(title))
            works.setdefault(key, have)
            pieces.setdefault(key, []).append(r)
            if on_line:
                shown.setdefault(key, []).append(r)
    if not cut_seen or not works:
        return set(), False
    if len(works) > 1:
        # H-34 part D: two works cut to the same words; the day the line
        # gave one of them (or a day the owner's words name) chooses, when
        # it is the day of exactly one of them. H-34 review 2: first by the
        # day the line SHOWED for each work (:func:`_shown_day`: its newest
        # piece the line could offer, as it is now), since one work's older
        # piece may share the day shown for the other; only when that does
        # not decide, by any day either work was worked on.
        if not day:
            found = _DAY_ANY_RX.search(" ".join(str(words or "")[:4000].split()))
            day = _day_key(found.group(1), found.group(2)) if found is not None else ""
        if day:
            hits = [k for k, rs in shown.items() if _shown_day(reader, rs) == day]
            if len(hits) != 1:
                hits = [k for k, rs in pieces.items() if day in _days_of(reader, rs)]
            if len(hits) == 1:
                return works[hits[0]], False
        return set(), True
    return next(iter(works.values())), False


def _shown_day(reader: Any, rows: "list[dict[str, Any]]") -> str:
    """H-34 review 2: the day the line of choices (:func:`_choices`) showed
    for ONE work whose pieces are ``rows`` (the folder's own newest, in the
    line's order): its first piece the line could offer (gone at its source,
    not allowed or behind the wall: passed over), as it is now (``_at`` of
    the live row, :func:`_day_of`); "" for none. RAISES when the sources
    cannot be read."""
    live = reader.live(rows)
    for r in rows:
        got = live.get(r["id"])
        if got is None or not (reader.allowed(got) and reader.told(got)):
            continue
        return _day_of(_at(got))
    return ""


def _day_key(day: str, month: str) -> str:
    """"11 Dec" in the line's own spelling, from a day and a month's first
    three letters in any case. Pure."""
    m = month[:3].casefold()
    for abbr in _MONTH_ABBR:
        if abbr.casefold() == m:
            return f"{int(day)} {abbr}"
    return ""


def _days_of(reader: Any, rows: "list[dict[str, Any]]") -> set[str]:
    """The days (:func:`_day_of`) the pieces ``rows`` were last worked on, as
    the record has them and as their sources say now (the line of choices
    reads the latter). RAISES when the sources cannot be read."""
    live = reader.live(rows)
    out = {_day_of(_at(r)) for r in rows}
    out |= {_day_of(_at(got)) for got in live.values() if got is not None}
    return out - {""}


#: H-21: why :func:`find` found no piece to tell for the time asked for.
#: A piece of it was found and may not be told here.
WITHHELD = "withheld"
#: The way of saying which work was held to an exact name and a piece only
#: exactness kept out may be it, or the work's name says nothing of which
#: work: nothing found is not "nothing on record".
UNSURE = "unsure"
#: Review 5 of H-21: a piece IS found for the time asked for, but a later one
#: (for a year ago, a nearer one) on record may not be told here: the piece
#: found is not the last time, and is never told as it.
NOT_NEWEST = "not_newest"


def _hidden(cleared: "list[dict[str, Any]]", withheld: "list[dict[str, Any]]", since: datetime, *,
            distinct: bool) -> "tuple[dict[str, dict[str, Any] | None], set[str]]":
    """``(the times among cleared, the times for which a WITHHELD piece is the
    true answer while a cleared one would be told in its place)``: the last
    time is the newest of ALL that was found, and a year ago the nearest a
    year before of all of it; when that piece is withheld, the cleared one
    :func:`_pick` gives is not it (review 5 of H-21)."""
    got = _pick(cleared, since, distinct=distinct)
    if not withheld:
        return got, set()
    full = _pick([*cleared, *withheld], since, distinct=distinct)
    kept = {r["id"] for r in withheld}
    return got, {k for k, r in full.items()
                 if r is not None and r["id"] in kept and got[k] is not None}


def find(reader: Any, folder: str, *, job: "dict[str, Any] | None" = None, words: str = "",
         now: "datetime | None" = None, exclude_refs: "tuple[str, ...] | list[str]" = (),
         distinct: bool = True, need: str = LAST_TIME
         ) -> "tuple[dict[str, dict[str, Any] | None], str]":
    """:func:`same_job`'s answer and, when it holds no piece for ``need``,
    why: :data:`WITHHELD`, :data:`UNSURE` or "" (nothing of it on record);
    when it holds one that is not the newest (nearest) on record because
    that one is withheld, :data:`NOT_NEWEST` (review 5 of H-21). RAISES
    when the record or the sources cannot be read."""
    found, why, _hid = _find(reader, folder, job=job, words=words, now=now, exclude_refs=exclude_refs,
                             distinct=distinct, need=need)
    return found, why


def _find(reader: Any, folder: str, *, job: "dict[str, Any] | None" = None, words: str = "",
          now: "datetime | None" = None, exclude_refs: "tuple[str, ...] | list[str]" = (),
          distinct: bool = True, need: str = LAST_TIME
          ) -> "tuple[dict[str, dict[str, Any] | None], str, set[str]]":
    """:func:`find`, with the times (keys) whose piece is not the newest
    (nearest) on record (:func:`_hidden`). RAISES."""
    none: dict[str, "dict[str, Any] | None"] = {LAST_TIME: None, A_YEAR_AGO: None}
    title = (job or {}).get("title")
    wants = _wanted(words, title)
    if not wants:
        return none, UNSURE, set()
    # Review 2 of H-21: the work's name is the words before an ask that
    # names no work: nothing of exactly that name found is UNSURE (the ask's
    # "it" may point elsewhere), never "nothing on record". Review 3: so is
    # a name of an ask's words with no whole ask (cut short inside it): it
    # cannot say which of its words name the work.
    before = (named_before_ask(title) or unfinished_ask(title)) and not names_other_work(words, title)
    # Review 1 of H-30 (B2): a name of one or two words ("Testing", "Hola",
    # "Happy holidays") may be no work's name at all: under an ask that
    # names no work, nothing found is UNSURE (which work), never "nothing
    # on record". The owner's answer naming it is told the truth.
    short = _short_name(title) and not _said_words(words)
    since = (_at(job or {}) or _when(now)
             or datetime.now(timezone.utc).replace(tzinfo=None))
    cutoff = since - timedelta(days=MIN_DAYS)
    places = _places(reader, folder)
    if not places:
        return none, "", set()
    skip = {str(r) for r in exclude_refs or () if str(r or "").strip()}
    rows = reader.wm.between(before=cutoff, folder_keys=places, limit=CANDIDATES_READ)
    if names_other_work(words, title):
        # Review 9 of H-21: words inside the ask that are a name the line of
        # choices had to cut find THAT work, exactly; two works cut to the
        # same words: which work.
        cut, two = _copied_cut(reader, folder, words, rows, skip=skip, job=job)
        if two:
            return none, UNSURE, set()
        if cut:
            wants = [(cut, True)]
    first = none
    why = ""
    # The way of saying WHICH work (``_wanted``, one at most since review 5
    # of 04-d): words inside the ask that find nothing never fall back to
    # the work's own name.
    for wanted, exact in wants:
        cleared, withheld, near = _earlier(reader, folder, rows, wanted, job=job, skip=skip, since=since,
                                           cutoff=cutoff, exact=exact)
        got, hidden = _hidden(cleared, withheld, since, distinct=distinct)
        if got[need] is not None:
            # Review 5 of H-21: told only as what it is: when the newest
            # (nearest) time on record is withheld, it is NOT the last time.
            return got, (NOT_NEWEST if need in hidden else ""), hidden
        if first[LAST_TIME] is None:
            first = got
        # H-21: a piece that would answer the time asked for, found and
        # withheld, is said so (never "nothing on record").
        if withheld and _pick([*cleared, *withheld], since, distinct=distinct)[need] is not None:
            why = WITHHELD
        elif not why and (near or before or short) and not cleared and not withheld:
            why = UNSURE
    return first, why, set()


#: Review 1 of H-30 (B2): a work's name of at most this many words may be a
#: greeting or a word no list holds ("Testing", "Hola", "Happy holidays").
SHORT_NAME_WORDS = 2


def _short_name(title: object) -> bool:
    """Review 1 of H-30: is ``title`` a name of at most
    :data:`SHORT_NAME_WORDS` words (:func:`name_words`), not held to an
    exact match? Pure."""
    have, held = name_words(title)
    return bool(have) and not held and len(have) <= SHORT_NAME_WORDS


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
    the sources cannot be read.

    Review 5 of H-21: a time whose piece is not the newest (for a year ago,
    the nearest) on record, because that one may not be shown here, is None:
    the card says "Last time you did this" (and its Compare sends "... the
    last time we did it.") only of the true last time, never of an older one
    while a later one is withheld from it."""
    found, _why, hidden = _find(reader, folder, job=job, words=words, now=now, exclude_refs=exclude_refs,
                                distinct=distinct, need=need)
    return {k: (None if k in hidden else v) for k, v in found.items()}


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


def _saved_name(reader: Any, ref: str) -> "str | None":
    """Review 4 of H-21: the name the turn's own chat is SAVED under (its
    first message as the chat lane names it, or the owner's rename), read as
    the record will read it (``collect.thread_candidates``: one line, at most
    ``collect.TITLE_CHARS``; a coding session's "New session" is no name).
    "" when no chat of that id is saved, or it is saved with no name; None
    when it cannot be read. BLOCKING (SQLite); never raises."""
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
    except Exception:  # noqa: BLE001 — the caller falls back, said in chat_name
        log.debug("compare: the chat's saved name could not be read", exc_info=True)
        return None


def chat_name(reader: Any, ref: str, first: object = "", *, only: bool = False,
              row: "dict[str, Any] | None" = None) -> str:
    """Review 5 of H-21: what the turn's OWN chat is named NOW: the one
    answer for every state. Both chat lanes reach it only through
    :func:`compare_part` (the lanes pass facts, never a name). ``ref``: the
    chat's id (the body's thread id); ``first``: the body's first user
    message; ``only``: the body holds that one user message; ``row``: the
    record's row for the chat when the record has it. The row gives only
    the id and the time (:func:`_job_of`); its name is read here only when
    the saved chat cannot be read.

    * Saved (``ref`` given and a chat of that id saved): the name it is SAVED
      under (:func:`_saved_name`), on record or not, and however long ago
      the record last read it, so a rename counts at once (rounds 3 to 5 of
      H-21 each found one more state that read another name: the record's
      OLD name of a chat renamed inside its 20 s refresh window was the
      last).
    * Saved with an empty name (a coding session's "New session" too): the
      chat lane names a chat that has no name by its first message at its
      next save, so the name to be (:func:`title_to_be` of ``first``); the
      record's "(no title)" is never a name.
    * A thread id with no chat saved yet: the name to be.
    * No thread id: the body's only message (``only``) is the chat's first,
      so the name to be. With earlier messages before it no chat is saved
      yet (the page sends no thread id only until the chat's first save
      lands) and its earlier messages never choose the work (review 2 of
      04-d), so the name to be is the chat's name only when it is ONLY an ask
      (:func:`only_the_ask`), which names no work and so chooses none: the
      turn is then asked which work as in every other state (review 8 of
      H-21; before, "" here handed a chat named only by its ask to 04-d's
      newest piece, the guess the owner removed). Review 9 of H-21 (the
      owner's decision of 2026-12-12, "One more round"): "only an ask" is
      judged on the UNCUT first message, never on its 48-character cut: a
      first message that is only an ask but longer, cut inside its ask
      ("Compare the results of the big spring survey wit…"), names the chat
      too, and the chat's name is then that cut, read as a real name held
      exact, as its first turn and its saved second turn read it (before,
      its cut was not only an ask, so "" here handed it to 04-d's newest
      piece: an older look-alike or other work told as last time). H-30
      (B2): ANY first message is the name to be here, as it is once the chat
      is saved (the chat lane names the chat by it at that save), so one
      chat is one answer in every state. Before, any other first message
      gave "" and 04-d's newest piece in the folder stood for the work: a
      guess the validators caught telling another work's last time.
    * The saved chat cannot be read: the record's name for it (never "(no
      title)"), else the name to be.

    BLOCKING (SQLite); never raises."""
    from .collect import TITLE_CHARS, _one_line

    to_be = _one_line(title_to_be(first), TITLE_CHARS) if str(first or "").strip() else ""
    if not str(ref or "").strip():
        # H-30 (B2): the name to be, whatever the first message (review 9 of
        # H-21 kept it only for a first message that is only an ask, else
        # ""); whether it names work, and which, is read on the UNCUT first
        # message (:func:`_whole_name`).
        return to_be
    saved = _saved_name(reader, ref)
    if saved is None:
        kept = str((row or {}).get("title") or "").strip()
        return kept if kept and kept != _UNTITLED else to_be
    return saved or to_be


def _job_of(reader: Any, folder: str, exclude_ref: str, first: str = "", words: str = "",
            only: bool = False) -> "tuple[dict[str, Any] | None, list[dict[str, Any]] | None]":
    """``(the work an ask in the owner's words compares, the folder's rows when
    the turn must ASK which work instead)``.

    The work is the turn's OWN chat, by the name :func:`chat_name` gives it
    NOW (review 5 of H-21: one answer in every state; the record's row for
    the chat, when the record has it, gives only its id and its time,
    ``dict(row, title=name)``; without it, a row of no id), when that name
    says which work (:func:`name_words`).

    Review 7 of H-21, THE OWNER'S DECISION of 2026-12-12 ("Ship simple
    rule"): a chat whose name is ONLY an ask (:func:`only_the_ask`: a chat
    is named by its first message, "Compare the results with last time",
    "Compare this with last time") names no work, and its work is NEVER
    guessed: not by loose matching, not by the newest other piece in the
    folder, not by any other guess. On its first message (``only``: the
    body holds that one user message, the message that names it), and on
    any ask that names no work, the turn ASKS which work
    (:data:`COMPARE_ASK_WHICH`, with the folder's recent work by name,
    :func:`_choices`): no time is told, never "nothing on record". A later
    ask whose own words name the work (the owner's answer: "compare Results
    with last time") is the work: the chat's own id and time, its name ""
    (so :func:`_wanted` tries those words alone, one word held to a whole
    name, as words that name work are). Before (rounds 3 to 7 of H-21),
    each reading of such a name guessed one more wrong last time; the last,
    review 6's, measured the time from the newest other piece and left it
    out, so a monthly job whose last time WAS that piece was told "nothing
    on record" or an older time.

    Review 8 of H-21: so is a turn sent before the chat's first save lands
    (no thread id, earlier messages) when its first message is only an ask
    (:func:`chat_name` gives that name then); its answer, an ask that names
    the work, is measured from now (no row of the chat yet). Review 9: whether
    the first message is only an ask is judged there on it UNCUT; a long one
    cut inside its ask is then the chat's name by that cut, a real name, here
    as on its first turn and once saved. The test here reads the chat's NAME
    as :func:`chat_name` gives it, never the first message. Review 10 (the
    owner's decision of 2026-12-13, "Fix first"): such a cut that keeps no
    word naming work is an ask that names no work (:func:`only_the_ask`), so
    it is asked which work too, on its first message and on any ask that
    names no work.

    H-30 (the validators' findings of 2026-12-13, the owner's "Fix first"):
    a name that names no work (a greeting, thanks or small talk: "Hi",
    "Good morning", "Quick question"; or a first message that is only an
    ask after such words, "Thanks for yesterday, that was really helpful.
    Now compare this with last time.") is asked which work, as a name that
    is only the ask is. Both are judged on the name read WHOLE
    (:func:`_whole_name`: the uncut first message when the name is its
    cut). A name that cannot be read at all ("": a first message of no
    words, an attachment alone) is never the newest other piece in the
    folder (04-d's rule, a guess that told a greeting's chat another work's
    last time): the owner's words choose the work, or the turn is asked
    which work (:data:`UNSURE`).

    Review 1 of H-30: the whole first message is also the NAME the work is
    found by when it is an ask that names no work (:func:`asked`, nothing
    inside it says which work: "compare this / it with last time"), so the
    words before its ask are held to an exact name (review 2 of H-21)
    whatever opens it: a friendly opening off :data:`NO_WORK_WORDS` ("Hope
    you're doing fine today, my friend. Now compare this with last time.")
    finds nothing exact and is asked which work. Before, its cut was read as
    a loose name and told "no such time is on record". An ask that names
    work keeps its cut as its name, held exact (review 9 of H-21), and so
    does a first message that is no ask, as the record names it; a piece
    saved under the cut of the same words is still found
    (:func:`_kept_whole`)."""
    own = _home_key(folder)
    rows, _n = reader.wm.for_folder(folder, limit=JOB_ROWS_READ)
    exact = [r for r in rows if _home_key(r.get("folder")) == own]
    mine = next((r for r in exact if exclude_ref and str(r.get("ref") or "") == exclude_ref), None)
    name = chat_name(reader, exclude_ref, first, only=only, row=mine)
    whole = _whole_name(name, first)

    def this(title: str) -> dict[str, Any]:
        return dict(mine, title=title) if mine is not None else {"id": None, "ref": exclude_ref, "title": title}

    if only_the_ask(name) or (str(whole or "").strip() and names_no_work(whole)):
        if only or not _said_words(words):
            return None, exact
        return this(""), None
    # Review 1 of H-30: an ask that names no work ("... compare this with
    # last time") is named by the words BEFORE it, read whole; an ask that
    # names work keeps the cut as its name, held exact (review 9 of H-21).
    title = whole if asked(whole) and not _said_words(whole) else name
    if name_words(title)[0]:
        return this(title), None
    # H-30 (B2): a name that cannot be read is never the newest other piece
    # (it was a guess: a greeting's chat was told another work's last time).
    # No work: the owner's words, if any, choose; else which work is asked.
    return None, None


def _whole_name(name: str, first: object) -> str:
    """H-30 (B1): the chat's name read WHOLE: its first message, uncut (one
    line, masked), when the name is that message as the chat lane cuts it
    (a friendly opening pushes the ask past the 48 characters: "Thanks for
    yesterday, that was really helpful. N…"); else the name. Pure."""
    from .collect import TITLE_CHARS, _one_line

    if not str(name or "").strip() or not str(first or "").strip():
        return name
    if name != _one_line(title_to_be(first), TITLE_CHARS):
        return name
    return _one_line(first, _WHOLE_CHARS)


#: How much of a first message :func:`_whole_name` reads (what every reader
#: of the owner's words reads, :func:`asked`).
_WHOLE_CHARS = 4000


def _choices(reader: Any, rows: "list[dict[str, Any]]", exclude_ref: str) -> list[str]:
    """Review 7 of H-21: the names offered with :data:`COMPARE_ASK_WHICH`:
    the work among ``rows`` (exactly the folder's, newest first) this turn
    may be told, asked again at its source (gone work left out) and through
    the reader's own questions (``allowed``: archived, excluded, Local only
    for a turn that leaves this network; ``told``: THE WALL), the turn's own
    chat and names that say no work, or only an ask, left out; one name per
    work (:func:`job_words`: "March newsletter" and "April newsletter" are
    one), at most :data:`CHOICES_NAMED`, each cut to :data:`CHOICE_CHARS`,
    its ".", "?" and "!" made so it works as the answer (:func:`choice_name`,
    review 10), masked and scanned. No date, unless two names on the line are
    the same (H-34 part D): then each of those carries its day
    (:func:`_told_apart`). RAISES when the sources cannot be read."""
    from . import block as _block

    cands = [r for r in rows if str(r.get("ref") or "") != exclude_ref and name_words(r.get("title"))[0]
             and not only_the_ask(r.get("title")) and not names_no_work(r.get("title"))]
    if not cands:
        return []
    live = reader.live(cands)
    out: list[tuple[str, "dict[str, Any]"]] = []
    seen: set[frozenset[str]] = set()
    for r in cands:
        got = live.get(r["id"])
        if got is None or not (reader.allowed(got) and reader.told(got)):
            continue
        key = frozenset(job_words(got.get("title")))
        # Review 10 of H-21: its ".", "?" and "!" made so the name, copied
        # into the answer the line suggests, is read as an ask.
        name = _block._safe(choice_name(_block._clip(str(got.get("title") or ""), CHOICE_CHARS))).strip()
        if not name or key in seen:
            continue
        seen.add(key)
        out.append((name, got))
        if len(out) >= CHOICES_NAMED:
            break
    return _told_apart(out)


def _day_of(value: "datetime | None") -> str:
    """The day (this PC's own) a naive UTC stamp falls on, as the line of
    choices writes it: "11 Dec" ("" for none). Pure."""
    if value is None:
        return ""
    try:
        local = value.replace(tzinfo=timezone.utc).astimezone()
    except (OverflowError, OSError, ValueError):  # a stamp this PC's clock cannot place
        return ""
    return f"{local.day} {_MONTH_ABBR[local.month - 1]}"


def _told_apart(picked: "list[tuple[str, dict[str, Any]]]") -> list[str]:
    """H-34 part D (H-30's open item, the validator's H10): the names on the
    line, each name that ANOTHER name on the line repeats (two long names
    cut to the same words: "Plan the spring seed swap with the allotment
    so…") with the day its work was last worked on, as it is now
    (``_at``): "… (11 Dec)". Every other name as it was. Pure."""
    counts: dict[str, int] = {}
    for name, _got in picked:
        counts[_fold(name)] = counts.get(_fold(name), 0) + 1
    out: list[str] = []
    for name, got in picked:
        day = _day_of(_at(got)) if counts[_fold(name)] > 1 else ""
        out.append(f"{name} ({day})" if day else name)
    return out


def _ask_which(names: "list[str]", need: str, *, room: int) -> "tuple[list[str], int]":
    """Review 7 of H-21: ``(lines, chars used)``: :data:`COMPARE_ASK_WHICH`
    and, under it, :data:`COMPARE_CHOICES` with as many of ``names`` as fit
    in ``room`` (none: the question alone; no room for the question:
    nothing)."""
    head = len(COMPARE_ASK_WHICH) + 1
    if head > room:
        return [], 0
    when = "a year ago" if need == A_YEAR_AGO else "last time"
    for n in range(len(names), 0, -1):
        line = COMPARE_CHOICES.format(names="; ".join(names[:n]), name=names[0], when=when)
        # H-34 part D: a name told apart by its day says how to answer with it.
        dated = next((x for x in names[:n] if _DAY_TAIL_RX.search(x)), "")
        if dated:
            line += COMPARE_CHOICES_DATED.format(dated=dated, when=when)
        if head + len(line) + 1 <= room:
            return [COMPARE_ASK_WHICH, line], head + len(line) + 1
    return [COMPARE_ASK_WHICH], head


def compare_part(reader: Any, folder: str, now: datetime, *, compare_with: str = "", ask: str = "",
                 words: str = "", exclude_ref: str = "", room: int = COMPARE_CHARS, first: str = "",
                 only: bool = False) -> "tuple[list[str], int, dict[str, Any] | None, list[str]]":
    """THE COMPARE PART of a turn's block: ``(lines, chars used, the piece
    told or None, its recap lines told)``. ``compare_with``: the piece the
    card's Compare named (refused, in words, unless :func:`may_compare`);
    else ``ask`` (:func:`asked` of the owner's words) finds it with
    :func:`same_job`; ``words`` is the owner's OWN LAST MESSAGE, and only
    the words inside its ask may say which work (:func:`_wanted`); ``first``
    the body's first user message and ``only`` whether it is the body's only
    one, the facts :func:`chat_name` reads the chat's name from
    (:func:`_job_of`). Review 5 of H-21: a time told while a later (or, for
    a year ago, a nearer) one on record is withheld is told under
    :data:`COMPARE_NOT_LAST` (:data:`COMPARE_NOT_YEAR`), never alone as
    the last time. Review 7 of H-21 (the owner's decision of 2026-12-12): a
    chat named only by its ask is told :data:`COMPARE_ASK_WHICH` and the
    folder's recent work by name (:func:`_ask_which`), no time. Nothing
    asked: ``([], 0, None, [])``. Never raises: a record that cannot be read
    says the piece cannot be told."""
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
        note = ""
        if compare_with:
            got = _row_by_id(reader, str(compare_with))
            if got is not None:
                live = reader.live([got])
                row = live.get(got["id"])
            if row is None or not may_compare(reader, folder, row):
                return said(COMPARE_REFUSED)
        else:
            need = A_YEAR_AGO if ask == A_YEAR_AGO else LAST_TIME
            job, asking = _job_of(reader, folder, exclude_ref, first, words, only)
            if asking is not None:
                # Review 7 of H-21 (the owner's decision of 2026-12-12): a
                # chat named only by its ask: ask which work, guess none.
                # Review 8: work that cannot be asked again offers no names;
                # the question, which claims nothing, is still what is true.
                try:
                    names = _choices(reader, asking, exclude_ref)
                except Exception:  # noqa: BLE001 — the question alone
                    log.debug("compare: the folder's work could not be offered", exc_info=True)
                    names = []
                lines, used = _ask_which(names, need, room=room)
                return lines, used, None, []
            found, why = find(reader, folder, job=job, words=words, now=now,
                              exclude_refs=[exclude_ref] if exclude_ref else (), distinct=False, need=need)
            if why == NOT_NEWEST:
                # Review 5 of H-21: the time told is not the newest (nearest)
                # on record: said so above it, naming nothing of the other.
                note = COMPARE_NOT_YEAR if ask == A_YEAR_AGO else COMPARE_NOT_LAST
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
                # name that says nothing of which work. Review 7: in a chat
                # named only by its ask, the words of a later ask are the
                # work's only name (``job`` "" names none).
                if found.get(LAST_TIME) is None and found.get(A_YEAR_AGO) is None and (
                        why == UNSURE or names_other_work(words, (job or {}).get("title"))):
                    return said(COMPARE_WHICH)
                return said(COMPARE_NOTHING)
        same = _home_key(row.get("folder")) == _home_key(folder)
        line = _block._safe(_block.entry_line(row, now, with_folder=not same, dated=True))
        if not line:
            return said(COMPARE_REFUSED)
        head = [*([note] if note else []), COMPARE_LEAD, line]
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
    "ASK_WORDS", "A_YEAR_AGO", "NO_WORK_WORDS", "ask_held", "names_no_work", "COMPARE_ASK_WHICH", "COMPARE_CHARS", "COMPARE_CHOICES", "COMPARE_LEAD", "COMPARE_NOTHING", "COMPARE_NOT_LAST",
    "COMPARE_NOT_YEAR", "COMPARE_REFUSED",
    "COMPARE_SENTENCE", "COMPARE_WHICH", "COMPARE_WITHHELD", "UNSURE", "WITHHELD", "names_other_work",
    "LAST_TIME", "MIN_DAYS", "YEAR_DAYS", "YEAR_SLACK_DAYS", "asked", "compare_part", "describe", "find",
    "choice_name", "is_ask", "job_words", "name_words", "named_before_ask", "only_the_ask", "title_to_be",
    "unfinished_ask",
    "ask_words", "may_compare", "same_job", "same_words", "without_ask",
]
