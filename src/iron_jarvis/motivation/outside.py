"""What happened in the owner's mail and calendar, read only (next leaps
03-c; build-out plan R5.1, idea 03 "Jarvis notices things about your real
work"; ``docs/next-leaps/01-comes-to-you-and-scroll-back.md``, phase 03-c,
and the read-only call it asks idea 05's start hub for).

ONE read-only call per source, each answering :class:`Happened` rows
``{kind, subject, when, facts, folder, local_only, key}`` and STARTING
NOTHING (no rule fires, nothing is marked read, nothing is sent):

* :func:`unanswered`: mail YOU sent, through the mailbox of an email
  destination (``comm/channels.EmailChannel``, its IMAP server and the
  password in the vault), whose thread has had no reply for
  :data:`NO_REPLY_DAYS` days or more (at most :data:`NO_REPLY_MAX_DAYS`).
  A reply is looked for in EVERY folder of the mailbox but Sent and Drafts
  (:func:`reply_folders`), by the server's own search for each waiting
  mail's message id and subject (:func:`_replies_to`), never only in the
  newest few hundred inbox messages: a reply that is older than a busy
  inbox's newest messages, or that a rule filed elsewhere, is still found.
  When a search's answer had to be cut short, a mail older than what was
  read is LEFT OUT (unsure is never "no reply"). It reads HEADERS ONLY: :data:`HEADER_FETCH` asks the server for the
  message id, the reply ids, the subject, the date and the names, never the
  message text (``BODY.PEEK``: nothing is marked read), and the folders are
  opened read only (``EXAMINE``). A message's text never reaches this
  module, so it can never be stored.
* :func:`coming_up`: events in the next :data:`COMING_DAYS` days from the
  calendar link (the vault's ``calendar_ics_url``, fetched exactly as the
  calendar start does, ``triggers/calendar.CalendarPoller._fetch``: http(s)
  only, bounded in time and size). Only an event's TITLE and its time are
  kept; its notes, place and people are never read into a row.

Both are BLOCKING (network, bounded by :data:`IMAP_TIMEOUT_S` and the
calendar fetch's own limits): the suggestions pass calls them on its worker
thread. Each answers ``(ok, rows, why)``: ``ok`` False when a source could
not be read (the pass then leaves what waits from it as it is, never
withdrawing by guess), with ``why`` the reason in plain words (the pass puts
it on its own health row, so a source that is on but cannot be read is never
silent). Neither calls a model. The words are DATA: ``motivation/notices``
masks and scans every line before it is shown.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

#: A message you sent is "waiting for a reply" after this many days...
NO_REPLY_DAYS = 3
#: ...and is looked at for at most this many.
NO_REPLY_MAX_DAYS = 30
#: Sent messages one read looks at, at most (the newest).
SENT_MAX = 200
#: Replies one folder's search may name, at most (the newest); past it, a
#: waiting mail older than the oldest reply read is left out (unsure).
REPLY_MAX = 300
#: Folders a reply is looked for in, at most: past it the mailbox is a failed
#: read (said on the health row), never a guess.
REPLY_FOLDERS_MAX = 100
#: Waiting mails one search asks about at once (a bounded command line).
REPLY_CHUNK = 8
#: Searches one read may send, at most (a failed read past it).
SEARCH_MAX = 600
#: Headers one FETCH asks for at once.
FETCH_CHUNK = 100
#: A mail server that does not answer in this long is a failed read.
IMAP_TIMEOUT_S = 20.0
#: How far ahead the calendar is read.
COMING_DAYS = 3
#: An event sooner than this is not suggested about (too late to prepare).
COMING_LEAD = timedelta(hours=1)
#: Events one read keeps, at most.
EVENTS_MAX = 200

#: THE ONLY THING ASKED OF A MAIL SERVER for a message: these header lines
#: (``BODY.PEEK``: the message is not marked read). Never ``RFC822``,
#: ``BODY[]`` or ``BODY[TEXT]``: the message text is never fetched.
HEADER_FETCH = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES SUBJECT DATE FROM TO CC)])"

#: Folder names tried, in order, when the server names no ``\\Sent`` folder.
SENT_FOLDER_FALLBACKS = (
    "Sent",
    "Sent Items",
    "Sent Messages",
    "Sent Mail",
    "[Gmail]/Sent Mail",
    "INBOX.Sent",
    "INBOX/Sent",
)

#: Folders a reply never lands in (special-use flags): never searched.
_NOT_REPLY_FLAGS = frozenset({"\\sent", "\\drafts", "\\noselect", "\\nonexistent"})
#: Special-use folders that hold mail an ``\\All`` folder leaves out (Gmail's
#: All Mail has no Spam and no Trash): searched beside it.
_OUTSIDE_ALL_FLAGS = frozenset({"\\junk", "\\trash"})
#: A subject that can go in a search as a quoted string as it is (printable
#: ASCII, no quote, no backslash); any other is sent as a UTF-8 literal.
_PLAIN_SUBJECT = re.compile(r'^[ !#-\[\]-~]{1,200}$')

#: A subject Iron Jarvis's own notices are sent with (never "your" mail).
_OWN_SUBJECTS = ("iron jarvis", "[iron-jarvis]")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_REPLY_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv|antw|wg|tr)\s*(?:\[\d+\])?\s*[:：]\s*)+", re.I)
_MSGID = re.compile(r"<[^<>\s]{1,400}>")


@dataclass
class Happened:
    """One thing a source says happened (read only). ``key`` is stable for
    the same thing on the next read (a hash, never the raw id)."""

    kind: str
    subject: str
    when: datetime
    key: str
    facts: dict[str, Any] = field(default_factory=dict)
    folder: str = ""
    #: Words read from outside the PC's own record stay on this PC.
    local_only: bool = True


def _naive_utc(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:24]


def normal_subject(subject: str) -> str:
    """A subject without its Re:/Fwd: prefixes, case and spacing folded."""
    return " ".join(_REPLY_PREFIX.sub("", str(subject or "")).split()).lower()


# --------------------------------------------------------------------------- #
# mail
# --------------------------------------------------------------------------- #
def can_read(cfg: dict[str, Any], channel: Any = None) -> bool:
    """Does this email destination name a server to READ mail from: its own
    ``imap_host``, or listening for mail turned on (which reads through
    ``host``)? A destination that only SENDS (``host`` is its sending server)
    is never read: an IMAP sign-in to a sending server fails every time."""
    if str(cfg.get("imap_host") or "").strip():
        return True
    try:
        listening = bool(channel.inbound_enabled()) if channel is not None else bool(cfg.get("inbound_enabled"))
    except Exception:  # noqa: BLE001
        listening = False
    return listening and bool(str(cfg.get("host") or "").strip())


def mailboxes(platform: Any) -> list[tuple[str, Any]]:
    """The email destinations whose mailbox can be read: a server to read
    from (:func:`can_read`), a user name and a password that resolves in the
    vault. ``[(name, channel)]``. Never raises."""
    from ..comm.channels import EmailChannel

    notifier = getattr(platform, "notifier", None)
    out: list[tuple[str, Any]] = []
    if notifier is None:
        return out
    try:
        for name in notifier.channels():
            ch = notifier.get(name)
            if not isinstance(ch, EmailChannel):
                continue
            cfg = getattr(ch, "config", None) or {}
            if not can_read(cfg, ch) or not cfg.get("username"):
                continue
            if not ch.has_credentials():
                continue
            out.append((str(name), ch))
    except Exception:  # noqa: BLE001 — unreadable: no mailbox
        log.debug("work notices: the email destinations could not be read", exc_info=True)
        return []
    return out


def _imap_open(host: str, port: int) -> Any:
    """An ``IMAP4_SSL`` connection with a time limit (the seam a test
    replaces)."""
    import imaplib
    import ssl

    return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT_S)


def _since_words(day: datetime) -> str:
    return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"


def sent_folder(conn: Any, folders: "list[tuple[str, set[str]]] | None" = None) -> "str | None":
    """The mailbox's Sent folder: the ``\\Sent`` special-use flag first, then
    the common names. None when neither exists."""
    from ..comm.compose import _imap_folders

    folders = _imap_folders(conn) if folders is None else folders
    for name, flags in folders:
        if "\\sent" in flags:
            return name
    names = {n.lower(): n for n, _ in folders}
    for candidate in SENT_FOLDER_FALLBACKS:
        if candidate.lower() in names:
            return names[candidate.lower()]
    return None


class _Unread(OSError):
    """A mailbox that could not be read, with the reason in plain words."""


def _open_folder(conn: Any, folder: str) -> None:
    """``folder`` opened READ ONLY (``EXAMINE``). RAISES when refused."""
    from ..comm.compose import _imap_quote

    typ, _ = conn.select(_imap_quote(folder), readonly=True)
    if typ != "OK":
        raise _Unread(f"the folder “{folder}” could not be opened")


def _uids(data: Any) -> list[int]:
    raw = (data[0] or b"").split() if data else []
    return sorted({int(x) for x in raw if x.isdigit()})


def _fetch_headers(conn: Any, uids: list[int]) -> list[Any]:
    """The messages ``uids`` of the open folder, HEADERS ONLY
    (:data:`HEADER_FETCH`). RAISES when the server refuses."""
    from email.parser import BytesHeaderParser

    parser = BytesHeaderParser()
    out: list[Any] = []
    for i in range(0, len(uids), FETCH_CHUNK):
        chunk = ",".join(str(u) for u in uids[i:i + FETCH_CHUNK])
        typ, got = conn.uid("FETCH", chunk, HEADER_FETCH)
        if typ != "OK":
            raise _Unread("the mail server refused to list the messages")
        for part in got or []:
            if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                # Headers only: whatever follows the blank line is never read.
                head = bytes(part[1]).split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
                out.append(parser.parsebytes(head + b"\r\n\r\n"))
    return out


def _headers(conn: Any, folder: str, since: datetime, cap: int) -> list[Any]:
    """The newest ``cap`` messages of ``folder`` since ``since``, HEADERS
    ONLY (:data:`HEADER_FETCH`), the folder opened read only. RAISES when the
    server refuses."""
    _open_folder(conn, folder)
    typ, data = conn.uid("SEARCH", None, f"SINCE {_since_words(since)}")
    if typ != "OK":
        raise _Unread("the mail server refused the search")
    return _fetch_headers(conn, _uids(data)[-cap:])


def reply_folders(folders: "list[tuple[str, set[str]]]", mailbox: str = "INBOX", sent: str = "") -> list[str]:
    """Every folder a reply to your mail may be in: all of them but Sent and
    Drafts (a rule, a label or archiving files replies anywhere, Junk and
    Trash included: a reply you deleted is still a reply). A server with an
    ``\\All`` folder (Gmail's All Mail) is asked there, plus its Junk and
    Trash, which All Mail leaves out. ``mailbox`` (the inbox) is always
    asked. Pure."""
    usable = [(n, f) for n, f in folders if n and not (f & _NOT_REPLY_FLAGS) and n != sent]
    every = [n for n, f in usable if "\\all" in f]
    if every:
        names = every[:1] + [n for n, f in usable if f & _OUTSIDE_ALL_FLAGS]
    else:
        names = [mailbox or "INBOX"] + [n for n, _f in usable]
    out: list[str] = []
    seen: set[str] = set()
    for n in names:
        key = n.upper() if n.upper() == "INBOX" else n
        if key not in seen:
            seen.add(key)
            out.append(n)
    return out


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _any_of(keys: list[str]) -> str:
    """IMAP's OR is a pair: ``OR a OR b c`` asks for any of three."""
    return keys[0] if len(keys) == 1 else f"OR {keys[0]} {_any_of(keys[1:])}"


def _subject_core(subject: str) -> str:
    """A subject as a reply's would contain it: no Re:/Fwd: prefix, its own
    case, spaces folded."""
    return " ".join(_REPLY_PREFIX.sub("", str(subject or "")).split())


def _replies_to(conn: Any, folders: list[str], waiting: "list[_Mail]") -> "tuple[list[Any], datetime | None, set[str]]":
    """Ask the server, in each of ``folders``, for every message since the
    oldest waiting mail that names one of them (its message id in
    In-Reply-To or References) or carries its subject. No count limit cuts a
    reply out the way a list of the newest inbox messages did: the server
    searches the whole folder. HEADERS ONLY.

    Answers ``(replies, unsure_before, unsure)``: the headers found; when a
    folder named more than :data:`REPLY_MAX` messages, the date of the
    oldest one read (a waiting mail sent before it is unsure); and the
    message ids whose subject search the server refused (unsure too).
    RAISES when a folder cannot be opened, a search is refused, or there
    are more than :data:`REPLY_FOLDERS_MAX` folders or :data:`SEARCH_MAX`
    searches: unsure is never "no reply"."""
    if len(folders) > REPLY_FOLDERS_MAX:
        raise _Unread(f"this mailbox has more than {REPLY_FOLDERS_MAX} folders to look for replies in")
    plain: list[tuple[_Mail, list[str]]] = []
    literal: list[tuple[_Mail, bytes]] = []
    for s in waiting:
        keys: list[str] = []
        if s.msgid and s.msgid.isascii() and s.msgid.isprintable():
            keys += [f"HEADER In-Reply-To {_quoted(s.msgid)}", f"HEADER References {_quoted(s.msgid)}"]
        core = _subject_core(s.subject)
        if core and _PLAIN_SUBJECT.match(core):
            keys.append(f"SUBJECT {_quoted(core)}")
        elif core:
            literal.append((s, core.encode("utf-8")))
        if keys:
            plain.append((s, keys))
    searches = 0
    replies: list[Any] = []
    unsure_before: "datetime | None" = None
    unsure: set[str] = set()

    def search(*args: Any, text: "bytes | None" = None) -> "list[int] | None":
        nonlocal searches
        searches += 1
        if searches > SEARCH_MAX:
            raise _Unread("there was too much mail to look for replies in")
        if text is not None:
            conn.literal = text
        try:
            typ, data = conn.uid("SEARCH", *args)
        finally:
            if text is not None:
                conn.literal = None
        return _uids(data) if typ == "OK" else None

    for folder in folders:
        _open_folder(conn, folder)
        found: set[int] = set()
        for i in range(0, len(plain), REPLY_CHUNK):
            chunk = plain[i:i + REPLY_CHUNK]
            since = min(s.when for s, _k in chunk) - timedelta(days=1)
            got = search(None, f"SINCE {_since_words(since)} {_any_of([k for _s, ks in chunk for k in ks])}")
            if got is None:
                raise _Unread("the mail server refused the search for replies")
            found.update(got)
        for s, text in literal:
            since = s.when - timedelta(days=1)
            got = search("CHARSET", "UTF-8", f"SINCE {_since_words(since)} SUBJECT", text=text)
            if got is None:
                unsure.add(s.msgid)  # this server cannot search that subject: unsure
                continue
            found.update(got)
        if not found:
            continue
        uids = sorted(found)
        cut = len(uids) > REPLY_MAX
        got_headers = _fetch_headers(conn, uids[-REPLY_MAX:])
        replies += got_headers
        if cut:
            dates = [m.when for m in (_mail_of(x) for x in got_headers) if m is not None]
            oldest = min(dates) if dates else datetime.max
            unsure_before = oldest if unsure_before is None else max(unsure_before, oldest)
    return replies, unsure_before, unsure


def _ids(value: Any) -> set[str]:
    return {m.lower() for m in _MSGID.findall(str(value or ""))}


@dataclass
class _Mail:
    msgid: str
    refs: set[str]
    subject: str
    norm: str
    when: datetime
    sender: str
    to: list[tuple[str, str]]


def _mail_of(msg: Any) -> "_Mail | None":
    from email.utils import getaddresses, parseaddr, parsedate_to_datetime

    from ..comm.channels import _decode_mime_header

    try:
        when = _naive_utc(parsedate_to_datetime(str(msg.get("Date") or "")))
    except (TypeError, ValueError, IndexError):
        when = None
    if when is None:
        return None
    ids = _ids(msg.get("Message-ID"))
    subject = " ".join(_decode_mime_header(str(msg.get("Subject") or "")).split())
    to = [(_decode_mime_header(n).strip(), a.strip().lower())
          for n, a in getaddresses([str(msg.get("To") or ""), str(msg.get("Cc") or "")]) if a and "@" in a]
    return _Mail(
        msgid=next(iter(ids), ""),
        refs=_ids(msg.get("In-Reply-To")) | _ids(msg.get("References")),
        subject=subject, norm=normal_subject(subject), when=when,
        sender=parseaddr(str(msg.get("From") or ""))[1].strip().lower(), to=to,
    )


def waiting_threads(sent: list[Any], inbox: list[Any], *, own: set[str], now: datetime,
                    min_days: int = NO_REPLY_DAYS, max_days: int = NO_REPLY_MAX_DAYS) -> list[_Mail]:
    """Of the messages ``sent``, the ones that are YOUR LAST WORD in their
    thread and have had no reply in ``inbox`` for ``min_days`` days or more
    (at most ``max_days``). A thread is the message ids a reply names, or the
    same subject without Re:/Fwd:. A message sent only to your own addresses
    (Iron Jarvis's own notices) or with an Iron Jarvis subject is not yours
    to chase. Pure."""
    mine = [m for m in (_mail_of(x) for x in sent) if m is not None]
    others = [m for m in (_mail_of(x) for x in inbox) if m is not None and m.sender not in own]
    out: list[_Mail] = []
    for s in mine:
        if not s.msgid or not s.norm or s.norm.startswith(_OWN_SUBJECTS):
            continue
        if not [a for _n, a in s.to if a not in own]:
            continue
        age = now - s.when
        if age < timedelta(days=min_days) or age > timedelta(days=max_days):
            continue
        if any(t.when > s.when and (s.msgid in t.refs or (t.norm and t.norm == s.norm)) for t in mine):
            continue  # you wrote again in that thread: the later one is your last word
        if any(m.when > s.when and (s.msgid in m.refs or (m.norm and m.norm == s.norm)) for m in others):
            continue  # answered
        out.append(s)
    return out


def _who(s: _Mail, own: set[str]) -> str:
    for name, addr in s.to:
        if addr not in own:
            return name or addr
    return ""


def _mailbox_rows(name: str, ch: Any, now: datetime, open_: Callable[[str, int], Any]) -> list[Happened]:
    """One mailbox's waiting threads. RAISES when it cannot be read."""
    from ..comm.compose import _imap_folders

    cfg = getattr(ch, "config", None) or {}
    username = str(cfg.get("username") or "")
    password = ch._resolve_secret(cfg.get("password_secret"))
    host = str(cfg.get("imap_host") or cfg.get("host") or "") if can_read(cfg, ch) else ""
    if not host:
        raise _Unread("no server to read mail from is set for it")
    if not username or not password:
        raise _Unread("its user name or password is not set")
    own = {a.strip().lower() for a in (username, cfg.get("from_addr"), cfg.get("to_addr")) if a and "@" in str(a)}
    since = now - timedelta(days=NO_REPLY_MAX_DAYS + 1)
    conn = open_(host, int(cfg.get("imap_port") or 993))
    try:
        try:
            conn.login(username, password)
        except Exception as exc:  # noqa: BLE001 — imaplib.IMAP4.error and kin
            raise _Unread("the mail server refused the sign-in") from exc
        folders = _imap_folders(conn)
        folder = sent_folder(conn, folders)
        if not folder:
            raise _Unread("this mailbox has no Sent folder")
        sent = _headers(conn, folder, since, SENT_MAX)
        waiting = waiting_threads(sent, [], own=own, now=now)
        replies: list[Any] = []
        unsure_before: "datetime | None" = None
        unsure: set[str] = set()
        if waiting:
            where = reply_folders(folders, str(cfg.get("mailbox") or "INBOX"), folder)
            replies, unsure_before, unsure = _replies_to(conn, where, waiting)
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001 — best-effort close
            pass
    rows: list[Happened] = []
    for s in waiting_threads(sent, replies, own=own, now=now):
        if s.msgid in unsure or (unsure_before is not None and s.when < unsure_before):
            continue  # its reply may be in what could not be read: unsure is never "no reply"
        rows.append(Happened(
            kind="mail", subject=s.subject, when=s.when, key="mail:" + _hash(f"{name}\n{s.msgid}"),
            facts={"to": _who(s, own), "mailbox": name},
        ))
    return rows


def _why_mail(exc: BaseException) -> str:
    """A mailbox read's failure in plain words (never the server's own)."""
    import ssl

    if isinstance(exc, _Unread):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "the mail server did not answer in time"
    if isinstance(exc, ssl.SSLError):
        return "a safe connection to the mail server could not be made"
    if isinstance(exc, OSError):
        return "the mail server could not be reached"
    return "the mail server gave an answer Iron Jarvis could not read"


def unanswered(platform: Any, now: "datetime | None" = None, *,
               open_: "Callable[[str, int], Any] | None" = None) -> "tuple[bool, list[Happened], str]":
    """Mail you sent that has had no reply (module docstring), from every
    readable mailbox. ``(False, rows, why)`` when one of them could not be
    read (the rows of the others are still given; ``why`` names the mailbox
    and the reason in plain words). BLOCKING; never raises."""
    when = _naive_utc(now) or datetime.now(timezone.utc).replace(tzinfo=None)
    opener = open_ or _imap_open
    ok = True
    why: list[str] = []
    rows: list[Happened] = []
    for name, ch in mailboxes(platform):
        try:
            rows += _mailbox_rows(name, ch, when, opener)
        except Exception as exc:  # noqa: BLE001 — one mailbox never stops the rest
            ok = False
            why.append(f"The mailbox “{name}” could not be read: {_why_mail(exc)}.")
            log.info("work notices: the mailbox %s could not be read (%s)", name, type(exc).__name__)
    return ok, rows, " ".join(why)


def has_mailbox(platform: Any) -> bool:
    return bool(mailboxes(platform))


# --------------------------------------------------------------------------- #
# calendar
# --------------------------------------------------------------------------- #
def has_calendar(platform: Any) -> bool:
    """A calendar link is kept in the vault (its address is never read out)."""
    from ..triggers.calendar import ICS_SECRET_KEY

    try:
        return bool(platform.secrets.get(ICS_SECRET_KEY))
    except Exception:  # noqa: BLE001
        return False


#: The calendar fetcher a test replaces (None = the calendar start's own
#: bounded http(s) fetch).
_calendar_fetch: "Callable[[str], str] | None" = None


def coming_up(platform: Any, now: "datetime | None" = None, *,
              http_get: "Callable[[str], str] | None" = None) -> "tuple[bool, list[Happened], str]":
    """Events in the next :data:`COMING_DAYS` days (from :data:`COMING_LEAD`
    on), a title and a time each. ``(True, [])`` with no calendar link;
    ``(False, [], why)`` when the link could not be read (``why`` in plain
    words). BLOCKING; never raises."""
    from ..triggers.calendar import ICS_SECRET_KEY, CalendarPoller, _due_occurrences, _parse_vevents

    when = _naive_utc(now) or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        url = platform.secrets.get(ICS_SECRET_KEY)
    except Exception:  # noqa: BLE001
        return False, [], "The calendar link could not be read from the vault."
    if not url:
        return True, [], ""
    try:
        poller = CalendarPoller(platform, None, getattr(platform, "engine", None),
                                http_get=http_get or _calendar_fetch)
        text = poller._fetch(url)
        if not text:
            return False, [], "The calendar link gave nothing back."
        events = _parse_vevents(text)
        start = when.replace(tzinfo=timezone.utc) + COMING_LEAD
        end = when.replace(tzinfo=timezone.utc) + timedelta(days=COMING_DAYS)
        due = _due_occurrences(events, start, end)
    except Exception as exc:  # noqa: BLE001 — a failed read is a row's health, never a crash
        log.info("work notices: the calendar could not be read (%s)", type(exc).__name__)
        return False, [], "The calendar could not be read."
    rows: list[Happened] = []
    for key, ev, at in sorted(due, key=lambda d: d[2])[:EVENTS_MAX]:
        title = " ".join(str(ev.get("summary") or "").split())
        at_utc = _naive_utc(at)
        if not title or at_utc is None:
            continue
        # The TITLE and the time only: an event's notes, place and people
        # are never put on a row.
        rows.append(Happened(kind="event", subject=title, when=at_utc, key="coming:" + _hash(str(key))))
    return True, rows, ""


__all__ = [
    "COMING_DAYS", "COMING_LEAD", "HEADER_FETCH", "Happened", "IMAP_TIMEOUT_S", "NO_REPLY_DAYS",
    "NO_REPLY_MAX_DAYS", "can_read", "coming_up", "has_calendar", "has_mailbox", "mailboxes",
    "normal_subject", "reply_folders", "sent_folder", "unanswered", "waiting_threads",
]
