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
  It reads HEADERS ONLY: :data:`HEADER_FETCH` asks the server for the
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
thread. Each answers ``(ok, rows)``: ``ok`` False when a source could not be
read (the pass then leaves what waits from it as it is, never withdrawing by
guess). Neither calls a model. The words are DATA: ``motivation/notices``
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
#: Messages one folder read looks at, at most (the newest).
SENT_MAX = 200
INBOX_MAX = 500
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
def mailboxes(platform: Any) -> list[tuple[str, Any]]:
    """The email destinations whose mailbox can be read: an IMAP server, a
    user name and a password that resolves in the vault. ``[(name,
    channel)]``. Never raises."""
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
            if not (cfg.get("imap_host") or cfg.get("host")) or not cfg.get("username"):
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


def sent_folder(conn: Any) -> "str | None":
    """The mailbox's Sent folder: the ``\\Sent`` special-use flag first, then
    the common names. None when neither exists."""
    from ..comm.compose import _imap_folders

    folders = _imap_folders(conn)
    for name, flags in folders:
        if "\\sent" in flags:
            return name
    names = {n.lower(): n for n, _ in folders}
    for candidate in SENT_FOLDER_FALLBACKS:
        if candidate.lower() in names:
            return names[candidate.lower()]
    return None


def _headers(conn: Any, folder: str, since: datetime, cap: int) -> list[Any]:
    """The newest ``cap`` messages of ``folder`` since ``since``, HEADERS
    ONLY (:data:`HEADER_FETCH`), the folder opened read only. RAISES when the
    server refuses."""
    from email.parser import BytesHeaderParser

    from ..comm.compose import _imap_quote

    typ, _ = conn.select(_imap_quote(folder), readonly=True)
    if typ != "OK":
        raise OSError(f"the folder {folder!r} could not be opened")
    typ, data = conn.uid("SEARCH", None, f"SINCE {_since_words(since)}")
    if typ != "OK":
        raise OSError("the mail server refused the search")
    raw = (data[0] or b"").split() if data else []
    uids = sorted({int(x) for x in raw if x.isdigit()})[-cap:]
    parser = BytesHeaderParser()
    out: list[Any] = []
    for i in range(0, len(uids), FETCH_CHUNK):
        chunk = ",".join(str(u) for u in uids[i:i + FETCH_CHUNK])
        typ, got = conn.uid("FETCH", chunk, HEADER_FETCH)
        if typ != "OK":
            raise OSError("the mail server refused to list the messages")
        for part in got or []:
            if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                # Headers only: whatever follows the blank line is never read.
                head = bytes(part[1]).split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
                out.append(parser.parsebytes(head + b"\r\n\r\n"))
    return out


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
    cfg = getattr(ch, "config", None) or {}
    username = str(cfg.get("username") or "")
    password = ch._resolve_secret(cfg.get("password_secret"))
    host = str(cfg.get("imap_host") or cfg.get("host") or "")
    if not username or not password or not host:
        raise OSError("the mailbox is not set up to be read")
    own = {a.strip().lower() for a in (username, cfg.get("from_addr"), cfg.get("to_addr")) if a and "@" in str(a)}
    since = now - timedelta(days=NO_REPLY_MAX_DAYS + 1)
    conn = open_(host, int(cfg.get("imap_port") or 993))
    try:
        conn.login(username, password)
        folder = sent_folder(conn)
        if not folder:
            raise OSError("this mailbox has no Sent folder")
        sent = _headers(conn, folder, since, SENT_MAX)
        inbox = _headers(conn, str(cfg.get("mailbox") or "INBOX"), since, INBOX_MAX)
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001 — best-effort close
            pass
    rows: list[Happened] = []
    for s in waiting_threads(sent, inbox, own=own, now=now):
        rows.append(Happened(
            kind="mail", subject=s.subject, when=s.when, key="mail:" + _hash(f"{name}\n{s.msgid}"),
            facts={"to": _who(s, own), "mailbox": name},
        ))
    return rows


def unanswered(platform: Any, now: "datetime | None" = None, *,
               open_: "Callable[[str, int], Any] | None" = None) -> "tuple[bool, list[Happened]]":
    """Mail you sent that has had no reply (module docstring), from every
    readable mailbox. ``(False, rows)`` when one of them could not be read
    (the rows of the others are still given). BLOCKING; never raises."""
    when = _naive_utc(now) or datetime.now(timezone.utc).replace(tzinfo=None)
    opener = open_ or _imap_open
    ok = True
    rows: list[Happened] = []
    for name, ch in mailboxes(platform):
        try:
            rows += _mailbox_rows(name, ch, when, opener)
        except Exception as exc:  # noqa: BLE001 — one mailbox never stops the rest
            ok = False
            log.info("work notices: the mailbox %s could not be read (%s)", name, type(exc).__name__)
    return ok, rows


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
              http_get: "Callable[[str], str] | None" = None) -> "tuple[bool, list[Happened]]":
    """Events in the next :data:`COMING_DAYS` days (from :data:`COMING_LEAD`
    on), a title and a time each. ``(True, [])`` with no calendar link;
    ``(False, [])`` when the link could not be read. BLOCKING; never
    raises."""
    from ..triggers.calendar import ICS_SECRET_KEY, CalendarPoller, _due_occurrences, _parse_vevents

    when = _naive_utc(now) or datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        url = platform.secrets.get(ICS_SECRET_KEY)
    except Exception:  # noqa: BLE001
        return False, []
    if not url:
        return True, []
    try:
        poller = CalendarPoller(platform, None, getattr(platform, "engine", None),
                                http_get=http_get or _calendar_fetch)
        text = poller._fetch(url)
        if not text:
            return False, []
        events = _parse_vevents(text)
        start = when.replace(tzinfo=timezone.utc) + COMING_LEAD
        end = when.replace(tzinfo=timezone.utc) + timedelta(days=COMING_DAYS)
        due = _due_occurrences(events, start, end)
    except Exception as exc:  # noqa: BLE001 — a failed read is a row's health, never a crash
        log.info("work notices: the calendar could not be read (%s)", type(exc).__name__)
        return False, []
    rows: list[Happened] = []
    for key, ev, at in sorted(due, key=lambda d: d[2])[:EVENTS_MAX]:
        title = " ".join(str(ev.get("summary") or "").split())
        at_utc = _naive_utc(at)
        if not title or at_utc is None:
            continue
        # The TITLE and the time only: an event's notes, place and people
        # are never put on a row.
        rows.append(Happened(kind="event", subject=title, when=at_utc, key="coming:" + _hash(str(key))))
    return True, rows


__all__ = [
    "COMING_DAYS", "COMING_LEAD", "HEADER_FETCH", "Happened", "IMAP_TIMEOUT_S", "NO_REPLY_DAYS",
    "NO_REPLY_MAX_DAYS", "coming_up", "has_calendar", "has_mailbox", "mailboxes", "normal_subject",
    "sent_folder", "unanswered", "waiting_threads",
]
