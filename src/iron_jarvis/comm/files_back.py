"""Finished files go back to the phone (10-b, build-out plan R2.4).

The answer to "turn this into a spreadsheet", sent from Telegram, Slack or
email, arrives with the spreadsheet. What may go, and when:

* WHICH files: what the work made, read off its own record, inside the
  folders it was done in, at most five of 20 MB each
  (``agents/reply_files``: the ONE reading a paired computer's answer uses
  too). Anything left out is named with why.
* WHEN: a file leaves the PC through a messaging service, so it goes only
  after a yes (G10, offered once): the FIRST time on each destination the
  phone is asked ("Send 1 spreadsheet (48 KB) to Telegram?", Send / Keep it
  on the PC), and the answer is kept FOR THAT DESTINATION: a Send in
  ``phone_send_files_to``, a Keep in ``phone_send_files_kept`` (records
  beside the setting). Another destination is asked its own first time.
  The setting ``phone_send_files`` (ask, yes, no; Settings › Phone, with
  Undo) follows the phone's answers ("yes" once one said Send) through the
  settings writer, so the phone's first Send has an Undo, and the value it
  gave is kept beside them (``phone_send_files_answered``). The answers
  decide only while the row still reads that value: a choice of the row
  made in Settings or chat since (the writer clears the mark), or an Undo
  that put another value back, asks every destination again, so no Keep
  outlives a choice there and no Send is read wider than the destination
  that said it. "Keep them on this PC" keeps every destination's files. A
  yes chosen in Settings before any phone answer is every destination.
  :func:`consent` reads them; NO reading ever sends where nobody said Send.
* A LOCAL ONLY chat (decision D-10.3): nothing is sent until the user says
  Send, every time, and the question names only how many files, their kind
  and size, never a file's name (the title-only rule of Local only alerts,
  ``notifier.LOCAL_ONLY_DROPPED_KEYS``). Its answer changes no setting.

Words and small readers only; the pipeline (``comm/inbound``) sends.
Everything that touches the disk or a row is BLOCKING: call it through
``asyncio.to_thread``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Callable

from ..core.ids import utcnow
from ..core.logging import get_logger

log = get_logger("comm.files_back")

#: Where the setting lives, as the phone hears it.
SETTING_WHERE = "Settings, Phone, Send finished files to your phone"
#: How long the question waits for an answer.
ASK_TTL_S = 24 * 3600.0
#: The most files one question waits on (a later answer's files join it).
MAX_WAITING = 10
#: 10-c review 6: the most left-out files a question keeps a key for, so a
#: later run's left-out files join it each counted once. Past it the count
#: is said as "more than" (:func:`count_words`), never a smaller number.
MAX_LEFT_KEPT = 1000

SEND_WORDS = frozenset({"1", "send", "send it", "send them", "yes", "y", "ok"})
KEEP_WORDS = frozenset({"2", "keep", "keep it", "keep them", "keep it on the pc",
                        "keep them on the pc", "no", "n"})

#: The kind of file a sentence names, by extension: (one, many).
_KINDS: dict[str, tuple[str, str]] = {}
for _ext in (".xlsx", ".xlsm", ".xls", ".ods", ".csv", ".tsv"):
    _KINDS[_ext] = ("spreadsheet", "spreadsheets")
for _ext in (".docx", ".doc", ".odt", ".rtf", ".md", ".txt"):
    _KINDS[_ext] = ("document", "documents")
for _ext in (".pptx", ".ppt", ".odp"):
    _KINDS[_ext] = ("presentation", "presentations")
for _ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"):
    _KINDS[_ext] = ("picture", "pictures")
_KINDS[".pdf"] = ("PDF", "PDFs")


def kind_word(name: str) -> str:
    """"spreadsheet", "document", "PDF", "picture", "presentation" or
    "file", for the event and the sentences."""
    return _KINDS.get(PurePath(str(name or "")).suffix.lower(), ("file", "files"))[0]


def size_words(n: int) -> str:
    """"48 KB" / "1.2 MB" (never "0 KB")."""
    n = max(0, int(n or 0))
    if n >= 1024 * 1024:
        mb = n / (1024 * 1024)
        return f"{mb:.1f} MB" if mb < 10 else f"{mb:.0f} MB"
    return f"{max(1, round(n / 1024))} KB"


def what_words(paths: list[str]) -> str:
    """"1 spreadsheet (48 KB)", "2 PDFs (1.2 MB)", "3 files (2.0 MB)": how
    many, their kind when they share one, and their size in all. Never a
    name. BLOCKING (it reads the sizes)."""
    total = 0
    kinds: set[tuple[str, str]] = set()
    for p in paths:
        kinds.add(_KINDS.get(PurePath(str(p)).suffix.lower(), ("file", "files")))
        try:
            total += Path(p).stat().st_size
        except OSError:
            pass
    n = len(paths)
    one, many = kinds.pop() if len(kinds) == 1 else ("file", "files")
    return f"{n} {one if n == 1 else many} ({size_words(total)})"


def destination_words(ch: Any, name: str) -> str:
    """The destination as a sentence names it: "Telegram", "Slack",
    "email", else its own name."""
    return str(getattr(ch, "display_name", "") or "") or str(name)


def _answers(config: Any) -> tuple[list[str], list[str]]:
    """The destinations whose phone answer was Send, and those whose answer
    was Keep it on the PC (each destination in one list at most)."""
    sent = [str(x) for x in (getattr(config, "phone_send_files_to", None) or [])]
    kept = [str(x) for x in (getattr(config, "phone_send_files_kept", None) or []) if str(x) not in sent]
    return sent, kept


def _follows(sent: list[str], kept: list[str]) -> str | None:
    """What ``phone_send_files`` reads while the phone's answers stand:
    "yes" once one destination said Send, "ask" while only Keeps are on
    record (each other destination is still asked), ``None`` for no answer."""
    if sent:
        return "yes"
    return "ask" if kept else None


def _setting(config: Any) -> str:
    return str(getattr(config, "phone_send_files", "ask") or "ask").strip().lower()


def _answers_stand(config: Any) -> bool:
    """Do the phone's answers decide? Only while the row reads the value the
    phone's answers last gave it (``phone_send_files_answered``). Not after
    a choice of the row in Settings or chat (the writer clears the mark),
    not after an Undo put another value back, and never under a Keep chosen
    there (every destination keeps)."""
    raw = _setting(config)
    said = str(getattr(config, "phone_send_files_answered", "") or "").strip().lower()
    return raw != "no" and bool(said) and raw == said


def consent(config: Any, destination: str) -> str:
    """"send", "keep" or "ask" for files back to ``destination`` (its
    registration name). With no phone answer on record, the setting
    ``phone_send_files`` decides for every destination (ask, yes = send,
    no = keep). Once the phone has answered, "no" keeps every destination;
    while the answers stand (:func:`_answers_stand`) each destination's own
    answer holds and one that never answered is asked; otherwise every
    destination is asked again. "send" only where the phone said Send, or
    under a yes chosen before any phone answer. Never raises (a doubt
    asks)."""
    try:
        raw = _setting(config)
        sent, kept = _answers(config)
        if raw == "no":
            return "keep"
        if _follows(sent, kept) is None:
            return "send" if raw == "yes" else "ask"
        if not _answers_stand(config):
            return "ask"
        where = str(destination)
        if where in kept:
            return "keep"
        return "send" if where in sent else "ask"
    except Exception:  # noqa: BLE001 — a doubt asks
        return "ask"


def one_or_them(paths: list[str]) -> str:
    return "it" if len(paths) == 1 else "them"


def first_time_question(what: str, where: str, n: int) -> str:
    """The first time on a destination: the card that names what goes back."""
    pronoun = "it" if n == 1 else "them"
    return (f"Send {what} to {where}? I made {pronoun} for your message. Your answer is kept "
            f"for {where} ({SETTING_WHERE} changes it).")


def count_words(n: int, *, over: bool = False, other: bool = False) -> str:
    """"1 file", "12 files", "1 other file"; with ``over`` (10-c review 6:
    more distinct files stayed than a question keeps a key for,
    :data:`MAX_LEFT_KEPT`) "more than 1000 files": a count is never said
    smaller than what really stayed. Pure."""
    word = "other file" if other else "file"
    if over:
        return f"more than {n} {word}s"
    return f"1 {word}" if n == 1 else f"{n} {word}s"


def _where_they_are(n: int, over: bool) -> str:
    return "it is" if n == 1 and not over else "they are"


def others_line(n: int, where: str, *, over: bool = False, made: bool = True) -> str:
    """10-c review 5: the files a Local only run made that cannot go at all
    (past the caps, outside its folder), BY COUNT, never a name, said beside
    the files that may. 10-c review 6: ``n`` counts DISTINCT files (each
    once, however many runs left it out). H-18: ``made`` False (a question
    whose parts differ: no one "it" made them all) leaves "it made" out.
    "" for none."""
    if n <= 0:
        return ""
    count = count_words(n, over=over, other=True)
    return (f"{count[:1].upper()}{count[1:]}{' it made' if made else ''} could not be sent to {where}; "
            f"{_where_they_are(n, over)} on this PC.")


@dataclass(frozen=True)
class Stayed:
    """10-c review 6: how many DISTINCT files a question's Send will not
    send (its left-out files, and its files past the phone's count cap),
    and whether that is a lower bound (``over``)."""

    n: int = 0
    over: bool = False


#: H-18: what a question's Local only part can be ("" or "work": not known,
#: a question kept before H-18, or a run of another kind).
LOCAL_ONLY_KINDS = ("chat", "schedule", "rule")


@dataclass(frozen=True)
class LocalOnlyOf:
    """H-18: what in a (merged) question is Local only, read off the
    question's own record, never assumed. ``kinds``: the Local only parts'
    kinds, each once (``chat``, ``schedule``, ``rule``; ``""`` when a part's
    kind is not known); ``plain``: a part that is NOT Local only joined it
    (an ordinary phone chat's file asked while a Local only schedule's
    question waited)."""

    kinds: tuple[str, ...] = ()
    plain: bool = False


def _kind_of(of: Any) -> str:
    kind = str(of or "").strip().lower()
    return kind if kind in LOCAL_ONLY_KINDS else ""


def local_only_of(of: "str | LocalOnlyOf") -> LocalOnlyOf:
    """A kind (``"chat"``) or a :class:`LocalOnlyOf` as one :class:`LocalOnlyOf`."""
    if isinstance(of, LocalOnlyOf):
        return of
    return LocalOnlyOf((_kind_of(of),))


def _sources_words(kinds: tuple[str, ...]) -> str:
    """"a Local only schedule", "a Local only schedule and a Local only chat",
    or "Local only work" when any part's kind is not known."""
    if not kinds or "" in kinds:
        return "Local only work"
    named = [f"a Local only {k}" for k in kinds]
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + f" and {named[-1]}"


def local_only_question(what: str, where: str, n: int, *, of: "str | LocalOnlyOf", others: int = 0,
                        over: bool = False) -> str:
    """D-10.3: a Local only chat's files are not sent until the user says so;
    the question names how many, their kind and size, never a name. ``of``
    (10-c): what is Local only, "chat", "schedule" or "rule"; H-18: no
    default, and a merged question passes the :class:`LocalOnlyOf` read off
    its own record (:func:`ask_merged`), so its words are true of every part:
    one Local only kind alone says "This schedule is Local only, so the ...
    it made"; parts that differ (an ordinary chat's file beside a Local only
    schedule's, or two kinds) or a part whose kind is not known say where the
    files come from ("Some files here come from a Local only schedule, ..."),
    never "it made". ``others`` (10-c review 5): how many other files it made
    cannot go at all, said by count (:func:`others_line`) before the
    question; 10-c review 6: distinct files, a merged question's included."""
    whose = local_only_of(of)
    order = (*LOCAL_ONLY_KINDS, "")
    kinds = tuple(sorted({_kind_of(k) for k in whose.kinds}, key=order.index)) or ("",)
    pronoun = "it" if n == 1 else "them"
    one = len(kinds) == 1 and bool(kinds[0]) and not whose.plain
    also = others_line(others, where, over=over, made=one)
    if one:
        verb = "it made was" if n == 1 else "it made were"
        head = f"This {kinds[0]} is Local only, so the {what} {verb} not sent."
    else:
        sources = _sources_words(kinds)
        lead = (("A file here comes from" if n == 1 else "Some files here come from") if whose.plain
                else "This file comes from" if n == 1 else "These files come from")
        head = f"{lead} {sources}, so the {what} {'was' if n == 1 else 'were'} not sent."
    return f"{head} {also + ' ' if also else ''}Send {pronoun} through {where}?"


def once_question(what: str, where: str) -> str:
    """10-c: a file asked for ONCE (``phone_send`` in the phone's own chat):
    the card names the file and its size, or how many and their size when
    an older question's files joined it. Its answer is kept for nothing."""
    return f"Send {what} to {where}?"


def local_only_files_note(result: Any, *, finished: bool) -> str:
    """The run summary's files line in Local only work (D-10.3): how many
    files it wrote, never a name (``agents/outcome`` names them elsewhere),
    read off the same ledger card. ``""`` when it wrote nothing or the card
    is not one. Leading space: it is appended to a summary. Never raises."""
    try:
        if not isinstance(result, dict):
            return ""
        names: set[str] = set()
        for key in ("files_created", "files_changed"):
            for p in result.get(key) or []:
                name = PurePath(str(p)).name.strip()
                if name:
                    names.add(name)
        if not names:
            return ""
        total = max(int(result.get("files_created_total") or 0)
                    + int(result.get("files_changed_total") or 0), len(names))
        if finished:
            return f" It wrote {'1 file' if total == 1 else f'{total} files'}."
        return (" The file it wrote is kept on this PC." if total == 1
                else f" The {total} files it wrote are kept on this PC.")
    except Exception:  # noqa: BLE001 — wording never breaks a delivery
        return ""


def answer_hint(n: int) -> str:
    """How to answer without buttons."""
    return f"Reply 1 to send or 2 to keep {'it' if n == 1 else 'them'} on the PC."


def ref_for(paths: list[str], *, local_only: bool, left: list[tuple[str, str]] | None = None,
            once: bool = False, over: bool = False, of: "LocalOnlyOf | None" = None) -> str:
    """The prompt's ``ref_id`` (kept on this PC only): the files' absolute
    paths, whether the chat is Local only, and what was left out and why.
    10-c review 5: Local only too, so the reply to its Send says the files
    left out (by count: :func:`not_sent_line`); the paths it waits on name
    the files already. ``once`` (10-c): a question asked for these files
    only (``phone_send`` in the phone's chat, a Local only run's files): its
    answer keeps no choice for the destination. Written only when set.
    10-c review 6: ``left`` is :func:`merge_refs`' (each file once, never
    one the question waits on); each is kept with its key (a digest, never
    said), up to :data:`MAX_LEFT_KEPT` of them; past that, or when an older
    question was past it (``over``), ``left_over`` (the count is then said
    "more than"). H-18: ``of`` (:class:`LocalOnlyOf`), what in it is Local
    only, kept as ``of`` (its kinds) and ``plain`` (a part that is not), so a
    later question that joins it says each part truly."""
    from ..agents.reply_files import left_key

    waits = [str(p) for p in paths][:MAX_WAITING]
    gone = list(left or [])
    data: dict[str, Any] = {
        "paths": waits,
        "local_only": bool(local_only),
        "left": [[str(item[0]), str(item[1]), left_key(item)] for item in gone[:MAX_LEFT_KEPT]],
    }
    if once:
        data["once"] = True
    if over or len(gone) > MAX_LEFT_KEPT:
        data["left_over"] = True
    if of is not None:
        if local_only:
            data["of"] = [_kind_of(k) for k in of.kinds]
        if of.plain:
            data["plain"] = True
    return json.dumps(data)


def ref_of(ref: Any) -> LocalOnlyOf:
    """H-18: what in a kept question is Local only (:class:`LocalOnlyOf`),
    off its own record. A Local only question kept before H-18 (no ``of``)
    or one that cannot be read has a kind not known (``""``: its words then
    say "Local only work"); a question that is not Local only is ``plain``.
    Never raises."""
    try:
        data = json.loads(str(ref or ""))
        if not isinstance(data, dict):
            return LocalOnlyOf(("",))
        if data.get("local_only") is False:
            return LocalOnlyOf((), True)
        kinds = data.get("of")
        kinds = tuple(_kind_of(k) for k in kinds) if isinstance(kinds, list) and kinds else ("",)
        return LocalOnlyOf(kinds, data.get("plain") is True)
    except Exception:  # noqa: BLE001 — a doubt names no kind
        return LocalOnlyOf(("",))


def ref_left_over(ref: Any) -> bool:
    """10-c review 6: did the question keep fewer left-out files than
    stayed (:data:`MAX_LEFT_KEPT`)? Then its count is said "more than".
    Never raises (a ref that cannot be read: no)."""
    try:
        data = json.loads(str(ref or ""))
        return isinstance(data, dict) and data.get("left_over") is True
    except Exception:  # noqa: BLE001
        return False


def ref_once(ref: Any) -> bool:
    """Was the question asked for its files only (10-c)? A ref that cannot
    be read is (its answer then keeps nothing). Never raises."""
    try:
        data = json.loads(str(ref or ""))
        return not isinstance(data, dict) or data.get("once") is True
    except Exception:  # noqa: BLE001
        return True


#: Why a file an older question waited on is not on the new one (10-c review 6).
WAITED_TOO_LONG = f"at most {MAX_WAITING} files wait on one question"


def merge_refs(older: list[str], files: list[str], left: list[tuple[str, str]],
               *, local_only: bool, once: bool, of: str = "",
               ) -> tuple[list[str], list[tuple[str, str]], bool, bool, bool, LocalOnlyOf]:
    """10-c: what the older unanswered questions (their ``ref_id``s, oldest
    first) waited on, carried into the new one, at most :data:`MAX_WAITING`:
    the new one is Local only when any was (it then names no file) and asked
    once when any was (its answer keeps no choice).

    10-c review 6, every file ONCE (``reply_files.file_key``, the path as
    the OS compares it): a file two questions wait on is waited on once
    (where the newest put it); a file left out by two runs is left out once
    (its first why); a file left out once and waited on later is waited on,
    never also counted as left out; a file waited on and then left out by
    the NEWEST run is left out, no longer waited on (review 7: the newest
    verdict wins); and a file past the :data:`MAX_WAITING`
    newest is left out (:data:`WAITED_TOO_LONG`), never dropped unsaid.
    Returns ``(files, left, local_only, once, over, whose)``; ``over``: a count
    past :data:`MAX_LEFT_KEPT` (said "more than"); ``whose`` (H-18): what in
    the merged question is Local only (:class:`LocalOnlyOf`), each older
    question's own record (:func:`ref_of`) and the new part (``of`` when
    ``local_only``, else plain), so the words say each part truly. Pure."""
    from ..agents.reply_files import LeftOut, distinct_left, file_key, left_key

    chain: list[str] = []
    gone: list[tuple[str, str]] = []
    over = False
    kinds: list[str] = [_kind_of(of)] if local_only else []
    plain = not local_only
    for ref in older:
        part = ref_of(ref)
        kinds.extend(part.kinds)
        plain = plain or part.plain
        was, was_local, was_left = read_ref(ref)
        chain.extend(was)
        gone.extend(was_left)
        local_only = local_only or was_local
        once = once or ref_once(ref)
        over = over or ref_left_over(ref)
    # 10-c review 7, the newest verdict wins: a file the NEW run left out
    # leaves the older questions' chain (it is counted once, as left out);
    # a file an older run left out that the new run picks is still waited on.
    now_left = {left_key(item) for item in left} - {file_key(p) for p in files}
    chain = [p for p in chain if file_key(p) not in now_left]
    chain.extend(str(p) for p in files)
    gone.extend(left)
    # Each file once, where it was waited on last (the newest question's order).
    last: dict[str, int] = {file_key(p): i for i, p in enumerate(chain)}
    waiting = [p for i, p in enumerate(chain) if last[file_key(p)] == i]
    kept, dropped = waiting[-MAX_WAITING:], waiting[:-MAX_WAITING]
    gone.extend(LeftOut(PurePath(p).name or p, WAITED_TOO_LONG, file_key(p)) for p in dropped)
    stayed = distinct_left(gone, {file_key(p) for p in kept})
    whose = LocalOnlyOf(tuple(dict.fromkeys(kinds)), plain)
    return kept, stayed, local_only, once, over, whose


@dataclass
class Asked:
    """What :func:`ask_merged` registered: the prompt, the files it waits on
    (an older question's joined) and how it was asked."""

    rec: Any
    files: list[str]
    left: list[tuple[str, str]]
    local_only: bool
    once: bool
    question: str
    #: 10-c review 6: the distinct files its Send will not send.
    stayed: "Stayed | None" = None
    #: H-18: what in it is Local only.
    whose: "LocalOnlyOf | None" = None


def ask_merged(store: Any, channel: str, sender: str, thread_id: str, files: list[str],
               left: list[tuple[str, str]], *, local_only: bool, once: bool, of: str,
               words: Callable[[list[str], bool, bool, "Stayed", LocalOnlyOf], str]) -> "Asked | None":
    """10-c: ONE question to answer per sender. This sender's older
    unanswered ``file_send`` question on ``channel`` is closed, its files
    join the new one (:func:`merge_refs`) and the new one is registered in
    ONE step under one lock (``PendingPromptStore.replace_kind``, 10-c
    review), so a phone reply, a Local only run's files and ``phone_send``
    asking at once never leave two open questions. ``words(files,
    local_only, once, stayed)`` is the question; ``stayed`` (10-c review 6)
    counts the DISTINCT files its Send will not send, read off the MERGED
    question (its left-out files, an older question's included, and its
    files past the phone's count cap), the count the reply to Send says.
    H-18: ``of`` is what the asker's own part is when ``local_only``
    ("chat", "schedule", "rule"), and ``words`` gets a fifth argument, the
    merged question's :class:`LocalOnlyOf` (every part's, off its record),
    to pass to :func:`local_only_question` as ``of``.
    BLOCKING. None when nothing was asked. Never raises."""
    from ..agents.reply_files import PHONE_CAPS
    from .prompts import FILE_SEND_KIND, FILE_SEND_OPTIONS

    got: dict[str, Any] = {}

    def make(older: list[str]) -> tuple[str, str]:
        fs, lf, lo, on, over, whose = merge_refs(older, files, left, local_only=local_only, once=once, of=of)
        kept = lf[:MAX_LEFT_KEPT]
        over = over or len(lf) > MAX_LEFT_KEPT
        stayed = Stayed(len(kept) + max(0, len(fs) - PHONE_CAPS.count), over)
        question = words(fs, lo, on, stayed, whose)
        got.update(files=fs, left=kept, local_only=lo, once=on, question=question, stayed=stayed, whose=whose)
        return ref_for(fs, local_only=lo, left=kept, once=on, over=over, of=whose), question

    try:
        rec = store.replace_kind(FILE_SEND_KIND, channel, sender, thread_id, make, FILE_SEND_OPTIONS)
    except Exception:  # noqa: BLE001 — nothing asked
        log.warning("files back: the question could not be kept on %r", channel, exc_info=True)
        return None
    if rec is None or not got:
        return None
    return Asked(rec=rec, **got)


def read_ref(ref: Any) -> tuple[list[str], bool, list[tuple[str, str]]]:
    """``(paths, local_only, left)`` out of a prompt's ``ref_id``. A ref
    that cannot be read is Local only with no files (nothing is sent)."""
    try:
        from ..agents.reply_files import LeftOut

        data = json.loads(str(ref or ""))
        paths = [str(p) for p in (data.get("paths") or []) if str(p or "").strip()]
        # 10-c review 6: ``[name, why, key]`` (a ref kept before it: ``[name, why]``).
        left = [LeftOut(item[0], item[1], item[2] if len(item) > 2 else "")
                for item in (data.get("left") or [])]
        return paths, data.get("local_only") is not False, left
    except Exception:  # noqa: BLE001
        return [], True, []


def prompt_fresh(prompt: Any) -> bool:
    """The question still waits: under a day old and one of its files still
    on this PC. BLOCKING (it stats the files, which may sit on a network
    share): the poller reaches it only through ``asyncio.to_thread``. Never
    raises (a doubt reads as stale)."""
    try:
        paths, _local, _left = read_ref(getattr(prompt, "ref_id", ""))
        if not any(Path(p).is_file() for p in paths):
            return False
        created = getattr(prompt, "created_at", None)
        if created is None:
            return True
        now = utcnow()
        if created.tzinfo is None:
            created = created.replace(tzinfo=now.tzinfo)
        return (now - created).total_seconds() <= ASK_TTL_S
    except Exception:  # noqa: BLE001
        return False


def decision_of(answer: Any) -> str:
    """"send", "keep" or "" for what the user answered."""
    said = " ".join(str(answer or "").split()).strip().lower().rstrip(".!")
    if said in SEND_WORDS or said.startswith("send"):
        return "send"
    if said in KEEP_WORDS or said.startswith("keep"):
        return "keep"
    return ""


def not_sent_line(left: list[tuple[str, str]], failed: list[tuple[str, str]], where: str,
                  *, local_only: bool = False, over: bool = False) -> str:
    """What did not go, in words: failures by name and why, then files left
    out. In a Local only chat by count only (no names cross the service).
    10-c review 6: each left-out file ONCE (``reply_files.distinct_left``);
    by name at most :data:`MAX_WAITING`, then "and N more" (a count is never
    cut short in silence); ``over``: more stayed than were kept, said
    "more than"."""
    from ..agents.reply_files import distinct_left

    left = distinct_left(left)
    if local_only:
        n = len(left) + len(failed)
        if not n:
            return ""
        count = count_words(n, over=over)
        return f"{count[:1].upper()}{count[1:]} could not be sent to {where}; {_where_they_are(n, over)} on this PC."
    lines = [f"I couldn't send {name} to {where}: {why}." for name, why in failed]
    if left:
        named = "; ".join(f"{name} ({why})" for name, why in left[:MAX_WAITING])
        extra = len(left) - MAX_WAITING
        if extra > 0 or over:
            named += f"; and {'more than ' if over else ''}{max(extra, 0)} more"
        lines.append(f"Also made, kept on this PC and not sent: {named}.")
    return "\n".join(lines)


#: The row's choices as Settings shows them (``settings/schema``).
_ASK_LABEL = "Ask each destination first"
_SEND_LABEL = "Send them"


def kept_reply(local_only: bool, n: int, where: str = "", config: Any = None) -> str:
    """The reply to Keep it on the PC. On the first-time question it says
    how to be asked again, read off the row as it shows now (after
    :func:`keep_choice`): "Send them" only while it reads "Ask each
    destination first" (a new choice there asks every destination again,
    :func:`_answers_stand`); otherwise "Ask each destination first", the one
    choice that always asks. Under "Keep them on this PC" with no phone
    answer on record, "Send them" would send without a question."""
    if local_only:
        return f"OK: {'it stays' if n == 1 else 'they stay'} on this PC."
    asked = f" when you ask from {where}" if where else ""
    pick = _SEND_LABEL if _setting(config) == "ask" else _ASK_LABEL
    return (f"OK: finished files stay on this PC from now on{asked}. To be asked again, "
            f"choose {pick} in {SETTING_WHERE}.")


def keep_choice(platform: Any, decision: str, destination: str) -> None:
    """Keep the phone's answer to the first-time question FOR ITS
    DESTINATION (BLOCKING): Send in ``phone_send_files_to``, Keep in
    ``phone_send_files_kept``, written first (a Keep on Slack never stops a
    Telegram that said Send; a Send never covers a destination it did not
    name). Under a Keep chosen in Settings nothing is kept (the answer was
    to a question asked before it). Answers no longer in force (a choice in
    Settings or chat since, or an Undo: :func:`_answers_stand`) are not
    built on: this answer starts the record again. Then
    ``phone_send_files`` follows the answers (:func:`_follows`) through the
    settings writer (a ledger row with Undo when it changes) when the daemon
    has one, else on the config, and the value is kept beside the records
    (``phone_send_files_answered``, written with them, first). Never
    raises."""
    try:
        cfg = getattr(platform, "config", None)
        if cfg is None:
            return
        raw = _setting(cfg)
        if raw == "no":
            # A Keep chosen in Settings since this question was asked: the
            # answer covers its own files only and changes no setting.
            return
        sent, kept = _answers(cfg)
        if not _answers_stand(cfg):
            sent, kept = [], []
        where = str(destination or "")
        sent = [x for x in sent if x != where]
        kept = [x for x in kept if x != where]
        if where:
            (sent if decision == "send" else kept).append(where)
        value = _follows(sent, kept) or raw
        cfg.phone_send_files_to = sent
        cfg.phone_send_files_kept = kept
        cfg.phone_send_files_answered = value if (sent or kept) else ""
        home = getattr(cfg, "home", None)
        if home is not None:
            from ..core.config import persist_config_values

            persist_config_values(home, {"phone_send_files_to": sent, "phone_send_files_kept": kept,
                                         "phone_send_files_answered": cfg.phone_send_files_answered})
        writer = getattr(platform, "config_writer", None)
        if writer is not None:
            writer.apply({"phone_send_files": value}, actor="phone")
            return
        cfg.phone_send_files = value
    except Exception:  # noqa: BLE001 — the answer still stands for these files
        log.warning("files back: the phone's answer could not be kept", exc_info=True)


def turn_folder(platform: Any, workspace_dir: str, project_id: str) -> list[Path]:
    """The folder a phone chat turn's tools worked in (BLOCKING), read the
    way the turn picks it (``chat_turn._resolve_tool_workspace``): the
    chat's own folder when it has one it may use, else its project's, else
    the chat's scratch folder (``<home>/uploads``). Only a file made inside
    it goes back. Never raises (a doubt: the scratch folder)."""
    uploads = Path(platform.config.home) / "uploads"
    try:
        ws = str(workspace_dir or "").strip()
        if ws:
            from ..core.fs_policy import usable_workspace_root

            return [Path(ws)] if usable_workspace_root(ws) else [uploads]
        pid = str(project_id or "").strip()
        if pid:
            from ..core.db import session_scope
            from ..core.models import Project

            with session_scope(platform.engine) as db:
                row = db.get(Project, pid)
                root = str(getattr(row, "root", "") or "").strip() if row is not None else ""
            if root and Path(root).is_dir():
                return [Path(root)]
    except Exception:  # noqa: BLE001
        log.warning("files back: the chat's folder could not be read", exc_info=True)
    return [uploads]


def work_is_local_only(engine: Any, thread_id: str, session_id: str = "") -> bool:
    """Is this work Local only (BLOCKING)? The saved chat's switch
    (``egress.setup_says_local_only_strict``, an app's hold included) or the run
    created Local only (``options.local_only``): the readings Local only
    alerts use (``core/events.event_is_local_only``), read STRICTLY here: a
    read that fails is Local only, so nothing leaves on a doubt (the alert's
    reading says False then, which is right for a title line and wrong for a
    file). Never raises."""
    tid = str(thread_id or "").strip()[:80]
    sid = str(session_id or "").strip()
    if engine is None:
        return bool(tid or sid)
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord, Session
        from ..providers.egress import setup_says_local_only_strict

        with session_scope(engine) as db:
            if tid:
                setup = db.exec(select(ChatThreadRecord.setup_json).where(ChatThreadRecord.id == tid)).first()
                # H-14 review: a setup that cannot be parsed raises (a read
                # that failed), never "not Local only".
                if setup_says_local_only_strict(setup):
                    return True
            if sid:
                raw = db.exec(select(Session.options_json).where(Session.id == sid)).first()
                opts = json.loads(raw) if isinstance(raw, str) and raw else {}
                if isinstance(opts, dict) and opts.get("local_only") is True:
                    return True
        return False
    except Exception:  # noqa: BLE001 — a doubt keeps the files here
        log.warning("files back: whether the work is Local only could not be read", exc_info=True)
        return True
