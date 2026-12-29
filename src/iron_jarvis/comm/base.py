"""Communication channel base (§ integrations / notifications).

A :class:`Channel` is a user-choosable destination for outbound messages
(Slack, Telegram, Discord, ...). Every channel is fully dependency-injected so
the platform stays testable **offline**:

* ``http_post`` — a ``Callable[[str, dict], Any]`` (url, json -> response-ish).
  Channels never import a network library directly; they build a target URL and
  payload and hand it to this callable. Tests inject a recorder; production
  injects :func:`httpx_post`.
* ``secret_resolver`` — a ``Callable[[str], str | None]`` used to look up tokens
  by name (wired to the secrets/keychain layer). Channels never embed secrets in
  config; they store a *secret name* and resolve it at send time.
"""

from __future__ import annotations

import atexit
import inspect
import logging
import re
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

_log = logging.getLogger(__name__)

#: ``(url, json_payload[, headers])`` -> response-ish. The third argument is
#: OPTIONAL — a channel that needs request headers (Slack's
#: ``Authorization: Bearer``) passes them, everything else calls the two-arg
#: form, so legacy two-arg transports keep working. Response may be an
#: ``httpx.Response``, a ``{"status_code": int, "text"?: str}`` dict, or a
#: ``{"ok": bool}`` dict.
HttpPost = Callable[..., Any]

#: (url, query_params) -> response-ish carrying JSON (for inbound long-poll).
#: Response may be an ``httpx.Response`` (``.json()``) or a plain ``dict``.
HttpGet = Callable[[str, dict[str, Any]], Any]

#: secret name -> secret value (or ``None`` when unknown / not configured).
SecretResolver = Callable[[str], "str | None"]

#: 10-a: ``(url, headers | None, max_bytes)`` -> the body as bytes. Streams and
#: stops at ``max_bytes`` (raising :class:`FileTooLarge`), so a file from the
#: phone is never held past the cap. Tests inject a recorder; production
#: injects :func:`httpx_get_bytes`.
HttpGetBytes = Callable[[str, "dict[str, str] | None", int], bytes]

#: 10-b: ``(url, fields, file | None, headers | None)`` -> response-ish. A
#: multipart POST: ``fields`` are form fields, ``file`` is ``(field name,
#: file name, bytes, media type)`` or ``None`` (a plain form POST, which every
#: Slack Web API method takes). Tests inject a recorder; production injects
#: :func:`httpx_post_file`. Unset, an upload is refused in words.
HttpPostFile = Callable[
    [str, "dict[str, Any]", "tuple[str, str, bytes, str] | None", "dict[str, str] | None"], Any
]

#: 10-a: the kinds of file a two-way destination can bring.
FILE_KINDS = ("photo", "document", "voice", "audio", "video")


@dataclass
class Press:
    """A button pressed under one of Iron Jarvis's own messages (10-b).

    ``data`` is what the button carries (``ij:...``, ``comm/prompts``);
    ``ref`` the service's handle for the press itself (Telegram's callback
    query id, answered so the button stops spinning); ``chat`` and
    ``message`` say which message to change once it is answered (Telegram's
    chat id and message id, Slack's channel id and ``ts``); ``text`` is that
    message's own text (Slack's update needs it again)."""

    data: str
    ref: str = ""
    chat: Any = None
    message: str = ""
    text: str = ""


class FileNotTaken(Exception):
    """A file from the phone could not be taken (10-a). ``words`` is the
    reason in plain words, said to the sender after the file's name. It is
    written by Iron Jarvis, never copied from a transport error, so it can
    never carry a URL with a token in it (Telegram's file URL holds the bot
    token)."""

    def __init__(self, words: str) -> None:
        super().__init__(words)
        self.words = words


class FileTooLarge(FileNotTaken):
    """The file is larger than what is taken from the phone (10-a)."""


@dataclass
class InboundFile:
    """One file that came with an inbound message (10-a).

    ``kind`` is one of :data:`FILE_KINDS`; ``size`` is what the service said
    (``None`` when it did not say); ``ref`` is the channel's own handle for
    it (Telegram's ``file_id``, Slack's download address on its file host,
    an email part's number), never a URL with a secret in it. ``handle`` is
    the channel's private object (an email part, read only when the file is
    fetched); ``smaller`` lists ``(ref, size)`` of smaller copies of the same
    picture, largest first (Telegram sends a photo in several sizes)."""

    kind: str
    name: str
    mime: str = ""
    size: int | None = None
    ref: str = ""
    handle: Any = field(default=None, repr=False, compare=False)
    smaller: list[tuple[str, "int | None"]] = field(default_factory=list, repr=False)


@dataclass
class InboundMessage:
    """One inbound message received on a channel (the receive leg).

    ``sender_id`` is the channel-native, allowlist-checkable identity (e.g. a
    Telegram user/chat id, as a string). ``reply_to`` is whatever the channel
    needs to address a reply back (Telegram: the chat id). ``update_id`` drives
    the durable polling offset. ``is_bot`` lets the poller ignore the bot's own
    / other bots' messages (loop protection).
    """

    sender_id: str
    text: str
    update_id: int | None = None
    reply_to: Any = None
    is_bot: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    #: v1.444.0: the reply goes to a place OTHER people may read — the Slack
    #: destination's own channel (a thread under the user's message). Only the
    #: Slack Socket Mode pump sets it, and only after checking that the message
    #: came from an allowlisted person in the channel the destination posts to.
    #: The poller's private-chat guard lets such a message through; every other
    #: message keeps the old rule (reply_to must be the sender's own chat).
    own_channel: bool = False
    #: R0.3: how many files came with the message that Iron Jarvis cannot
    #: open (since 10-a: a Slack file with no download, such as a link to a
    #: Google Doc). The pipeline says so to an allowlisted sender in their own
    #: chat (``InboundPoller._take_files``); the words still run.
    files_not_read: int = 0
    #: 10-a: the files that came with the message, in order. Nothing is
    #: downloaded at poll time: ``InboundPoller._take_files`` fetches them
    #: (``Channel.fetch_file``) only after the allowlist, the sender's proof
    #: and the private-chat guard.
    files: list[InboundFile] = field(default_factory=list)
    #: 10-a: the words the sender wrote, when ``text`` carries more (an
    #: e-mail: its body, where ``text`` is the subject and then the body).
    #: ``None``: all of ``text`` is theirs. A voice memo sent as a file is
    #: heard when the message has no words of its own, and the subject of a
    #: shared recording is usually only its name ("New Recording 3"). An
    #: e-mail's is its body without what the mail app adds by itself
    #: (:func:`without_signoff`). 14-d: a folder is read from them (with the
    #: subject when it is not a reply's, :func:`typed_in_email`).
    own_words: str | None = None
    #: H-13 review: an e-mail's whole body without what the mail app adds
    #: under it, as 14-d read it (an HTML-only body as ONE line). A recording
    #: is heard only when neither this nor ``own_words`` holds words: an
    #: HTML-only body's ``<blockquote>`` is not the sender's words for its
    #: folder, but a forward sits in one too (Apple Mail), and someone else's
    #: recording is never heard as the sender's message. ``None``:
    #: ``own_words`` alone decides.
    body_words: str | None = None
    #: 14-d: the sender forwarded this message from someone else (Telegram
    #: marks a forward): its words are not theirs, so they name no folder
    #: (``inbound.folder_words``). The turn still reads them.
    forwarded: bool = False
    #: 10-b: a button press, not a message (``text`` is empty). Read only
    #: after the allowlist and the private-chat guard, like everything else:
    #: a stranger's press resolves nothing.
    press: Press | None = None


#: 10-a: the line a mail app puts under an e-mail by itself, in the app's own
#: words ("Sent from my iPhone", "Get Outlook for iOS"), compared in lower
#: case with spaces collapsed and a final full stop dropped. A small, fixed
#: list: a line the person typed (their name, a phone number) is never guessed
#: at, so it stays their words.
_SIGNOFFS = re.compile(
    r"sent from my (iphone|ipad|ipod( touch)?|apple watch|mac"
    r"|android( phone| device)?|(samsung )?galaxy( [a-z0-9+-]+){0,3}"
    r"|(google )?pixel( [a-z0-9+-]+){0,2}|blackberry( [a-z0-9+-]+){0,3}"
    r"|huawei( [a-z0-9+-]+){0,3}|mobile( device| phone)?|phone|smartphone|tablet)"
    r"|sent from (mail|outlook) for (windows( \d+)?|ios|android|mac)"
    r"|sent from outlook"
    r"|sent from yahoo mail (for|on) (iphone|ipad|android)"
    r"|sent from gmail mobile"
    r"|sent from proton ?mail( mobile| for (ios|android))?"
    r"|sent with proton ?mail secure email"
    r"|get outlook for (ios|android)"
    r"|von meinem (iphone|ipad) gesendet"
    r"|envoyé de mon (iphone|ipad)"
    r"|enviado desde mi (iphone|ipad)"
    r"|enviado do meu (iphone|ipad)"
    r"|inviato da (il mio )?(iphone|ipad)"
    r"|verstuurd vanaf mijn (iphone|ipad)"
)


def _is_signoff(line: str) -> bool:
    # Outlook's plain text carries its link: "Get Outlook for iOS<https://...>".
    s = re.sub(r"<https?://[^>\s]*>", "", str(line or ""))
    s = " ".join(s.split()).rstrip(".!").strip().lower()
    return bool(s) and _SIGNOFFS.fullmatch(s) is not None


#: 10-a: the English line a mail app puts above the earlier e-mail a reply
#: quotes ("On 22 Nov 2026, at 09:00, Iron Jarvis <...> wrote:"). Only ever
#: read directly above a quoted ``>`` block; another language's line is not
#: guessed at, so it stays the sender's words.
_ATTRIBUTION = re.compile(r"on\s.+\swrote:", re.IGNORECASE | re.DOTALL)


def without_signoff(text: str, *, quoted_reply: bool = False) -> str:
    """``text`` without what a mail app adds under it by itself (10-a): a
    signature under a ``-- `` line (``--`` once trailing spaces are trimmed),
    and a last line that is one of the known automatic sign-offs
    (:data:`_SIGNOFFS`). With ``quoted_reply`` (an e-mail's body) also the
    earlier e-mail a reply quotes at its end: the ``>`` lines and, directly
    above them, the English line that introduces them (:data:`_ATTRIBUTION`,
    once wrapped onto two lines). Everything the person typed stays, a line
    between two quotes too. It decides only whether a message carries words of
    its own; the words a turn gets are never changed by it."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.rstrip() == "--":
            lines = lines[:i]
            break
    quote = False
    while lines:
        last = lines[-1].strip()
        if not last or _is_signoff(last):
            lines.pop()
        elif quoted_reply and last.startswith(">"):
            lines.pop()
            quote = True
        elif quote and _ATTRIBUTION.fullmatch(last):
            lines.pop()
            quote = False
        elif quote and len(lines) > 1 and _ATTRIBUTION.fullmatch(f"{lines[-2].strip()} {last}"):
            del lines[-2:]
            quote = False
        else:
            break
    return "\n".join(lines).strip()


#: NEXT LEAPS 14-d: a subject a mail app wrote for a reply or a forward
#: ("Re: Iron Jarvis", "Fwd: …", "AW: …", "Re[2]: …"): it repeats an earlier
#: e-mail's subject, so it is not the sender's words for THIS message. H-13:
#: Outlook's in the six languages the app ships in too (Italian "I:",
#: Portuguese "RES:" and "ENC:", Dutch "Doorst:"; "AW:", "WG:", "TR:", "RV:",
#: "R:" and "Antw:" were there), and (the review) Notes' German "Antwort:" and
#: Italian "Rif:". Another word is read as the sender's.
_CARRIED_SUBJECT = re.compile(
    r"\s*(?:re|fw|fwd|aw|wg|sv|vs|tr|rv|antw|antwort|r|rif|i|res|enc|doorst)\s*(?:\[\d+\])?\s*:", re.IGNORECASE,
)
#: H-13: the line Outlook (and Gmail) puts above an earlier e-mail it quotes
#: or forwards, between dashes, in English and the six languages the app
#: ships in (Spanish, French, German, Italian, Portuguese, Dutch).
_EARLIER_MAIL_DASHED = (
    "original message", "forwarded message",
    "mensaje original", "mensaje reenviado",
    "message d['’]origine", "message transféré",
    "ursprüngliche nachricht", "weitergeleitete nachricht",
    "messaggio originale", "messaggio inoltrato",
    "mensagem original", "mensagem encaminhada", "mensagem reencaminhada",
    "oorspronkelijk bericht", "doorgestuurd bericht",
)
#: H-13: the line Apple Mail puts above a forwarded e-mail, in the same
#: seven languages.
_EARLIER_MAIL_BEGINS = (
    "begin forwarded message",
    "inicio del mensaje reenviado",
    "début du message réexpédié",
    "anfang der weitergeleiteten (?:nachricht|e-mail)",
    "inizio messaggio inoltrato",
    "início da mensagem (?:reencaminhada|encaminhada)",
    "begin doorgestuurd bericht",
)
#: H-13: the earlier e-mail's first header line ("From: …"), in the same
#: seven languages: "From:", "De:" (Spanish, French, Portuguese; French
#: Outlook writes "De :"), "Von:", "Da:", "Van:".
_EARLIER_MAIL_FROM = ("from", "de", "von", "da", "van")
#: NEXT LEAPS 14-d: a line where an earlier e-mail starts inside a body: the
#: line Outlook or a phone puts above a reply or a forward, a line of
#: underscores Outlook draws above the earlier e-mail's headers, or that
#: e-mail's first header line (H-13: in the six languages too). (A quoted
#: ``>`` line is read on its own.)
_EARLIER_MAIL = re.compile(
    r"\s*(?:-{2,}\s*(?:" + "|".join(_EARLIER_MAIL_DASHED) + r")\s*-{2,}"
    r"|(?:" + "|".join(_EARLIER_MAIL_BEGINS) + r")\s*:"
    r"|_{10,}\s*$"
    r"|(?:" + "|".join(_EARLIER_MAIL_FROM) + r")\s*:\s)",
    re.IGNORECASE,
)
#: H-13: the line a mail app puts directly above the earlier e-mail a reply
#: quotes, in English and the six languages (Gmail's, Apple Mail's,
#: Thunderbird's and Yahoo's words): "On … wrote:", "El … escribió:", "Le … a
#: écrit :", "Am … schrieb …:", "Am … Folgendes geschrieben:", "Il … ha
#: scritto:", "Em … escreveu:", "Às … escreveu:", "… escreveu (…):", "Op …
#: schreef …:" and "Op … heeft … het volgende geschreven:". Another mail
#: app's words, or another language's, are not guessed at. The H-13 review:
#: it is where the earlier e-mail starts wherever it stands, a ">" under it
#: or not (:func:`_quote_intro_at`).
_QUOTE_INTRO = re.compile(
    r"(?:on\s.+\swrote|el\s.+\sescribi[óo]|le\s.+\sa\s+[ée]crit"
    r"|am\s.+\s(?:schrieb(?:\s.+)?|folgendes\s+geschrieben)"
    r"|il\s.+\sha\s+scritto|(?:em|[àa]s)\s.+\sescreveu|.+\sescreveu\s*\(.+\)"
    r"|op\s.+\s(?:schreef(?:\s.+)?|geschreven))\s*:",
    re.IGNORECASE | re.DOTALL,
)
#: The longest line read as such an introduction (they are short).
_QUOTE_INTRO_MAX = 400


def _quote_intro_at(lines: list[str], i: int) -> bool:
    """H-13: does ``lines[i]`` start the line that introduces a quote
    (:data:`_QUOTE_INTRO`), on its own or wrapped onto the next line? A line
    of the owner's own right above one, with no blank line between, can be
    read with it: less, never more."""
    for n in (1, 2):
        if i + n <= len(lines):
            said = " ".join(x.strip() for x in lines[i:i + n]).strip()
            if said and len(said) <= _QUOTE_INTRO_MAX and _QUOTE_INTRO.fullmatch(said):
                return True
    return False


def typed_in_email(subject: object, own_words: object) -> str:
    """NEXT LEAPS 14-d: the words the sender typed into THIS e-mail, for
    reading which folder it names: its subject, unless a mail app wrote it
    for a reply or a forward (:data:`_CARRIED_SUBJECT`), then its body's own
    words (``own_words``: :func:`without_signoff` of the body; an HTML-only
    body with its lines kept and its quote as ``>`` lines,
    ``channels._html_lines``) up to the first line where an earlier e-mail
    starts: a quoted ``>`` line, a line of :data:`_EARLIER_MAIL`, or (the
    H-13 review) the line that introduces a quote ("On … wrote:",
    :data:`_QUOTE_INTRO`, :func:`_quote_intro_at`) wherever it stands. H-13:
    the headers, the lines and the introductions are known in English and
    the six languages the app ships in, as the mail apps named there write
    them; an earlier e-mail marked any other way is read as the sender's
    words. Words typed below a quote are not read: less, never more. The
    words a turn gets are never changed by it."""
    subj = str(subject or "").strip()
    if _CARRIED_SUBJECT.match(subj):
        subj = ""
    lines = str(own_words or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, line in enumerate(lines):
        if line.lstrip().startswith(">") or _EARLIER_MAIL.match(line) or _quote_intro_at(lines, i):
            lines = lines[:i]
            break
    body = without_signoff("\n".join(lines), quoted_reply=True)
    return "\n".join(p for p in (subj, body) if p)


def split_message(text: str, limit: int) -> list[str]:
    """Split ``text`` into chunks of at most ``limit`` chars for a surface with
    a hard message-size cap (Telegram: 4096).

    Prefers clean boundaries in order: paragraph break (``\\n\\n``), newline,
    space — so a chunk never ends mid-word when any word boundary exists inside
    the window. A single unbroken run longer than ``limit`` is hard-cut (the
    only honest option left). The separator that was cut on is dropped (the
    chunk boundary replaces it); all other whitespace is preserved verbatim.
    Reply senders (the inbound poller + the desktop fan-out route) call this
    with the channel's :attr:`Channel.chunk_limit`.
    """
    text = str(text if text is not None else "")
    limit = max(1, int(limit))
    if len(text) <= limit:
        return [text]
    out: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = -1
        sep_len = 0
        for sep in ("\n\n", "\n", " "):
            # The separator must END within the window (idx + len(sep) <=
            # limit + 1 via rfind's end bound) and leave a non-empty chunk.
            idx = rest.rfind(sep, 1, limit + 1)
            if idx > 0:
                cut, sep_len = idx, len(sep)
                break
        if cut <= 0:  # one unbroken run — hard cut, never drop characters
            cut, sep_len = limit, 0
        out.append(rest[:cut])
        rest = rest[cut + sep_len :]
    if rest:
        out.append(rest)
    return out


def _no_transport(url: str, payload: dict[str, Any]) -> Any:  # pragma: no cover
    raise RuntimeError("no http_post transport configured for this channel")


def _no_get(url: str, params: dict[str, Any]) -> Any:  # pragma: no cover
    raise RuntimeError("no http_get transport configured for this channel")


#: DC-P0-1: shared stateless pooled HTTP client on ``core.http.ssl_context()``
#: so comm transports reuse TCP/TLS connections and never rebuild an
#: ``SSLContext`` (~12 ms) on every send/poll/upload/download.
_COMM_HTTP_LOCK = threading.Lock()
_COMM_HTTP_CLIENT: Any = None


def _comm_http_client() -> Any:
    global _COMM_HTTP_CLIENT
    client = _COMM_HTTP_CLIENT
    if client is not None and not getattr(client, "is_closed", False):
        return client
    with _COMM_HTTP_LOCK:
        client = _COMM_HTTP_CLIENT
        if client is None or getattr(client, "is_closed", False):
            import httpx

            from ..core.http import client as _http_client

            client = _http_client(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                trust_env=False,
                follow_redirects=False,
            )
            _COMM_HTTP_CLIENT = client
        return client


def _close_comm_http_client() -> None:
    global _COMM_HTTP_CLIENT
    with _COMM_HTTP_LOCK:
        client = _COMM_HTTP_CLIENT
        _COMM_HTTP_CLIENT = None
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


atexit.register(_close_comm_http_client)


_INTERNAL_WEBHOOK_HOSTS = frozenset({
    "localhost",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "ipv6-literal.net",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})
_INTERNAL_WEBHOOK_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
    ".ts.net",
    ".lan",
    ".localdomain",
    ".metadata.goog",
    ".metadata.google.internal",
    ".metadata.azure.internal",
    ".ipv6-literal.net",
)


def _parse_numeric_ipv4(host: str) -> Any:
    """Parse 1-to-4-part BSD ``inet_aton`` IPv4 spellings (decimal, ``0x`` hex,
    and ``0`` octal) such as ``127.1``, ``0177.0.0.1``, ``0x7f.0.0.1``,
    ``169.254.43518``, ``10.1``, ``192.168.1``, ``2130706433``, or
    ``0x7f000001`` into an ``IPv4Address``, or return ``None``."""
    import ipaddress

    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return None
    vals: list[int] = []
    for part in parts:
        if not part or not re.fullmatch(r"0x[0-9a-f]+|[0-9]+", part):
            return None
        try:
            if part.startswith("0x"):
                v = int(part, 16)
            elif len(part) > 1 and part.startswith("0"):
                if any(ch not in "01234567" for ch in part):
                    return None
                v = int(part, 8)
            else:
                v = int(part, 10)
        except ValueError:
            return None
        vals.append(v)
    try:
        if len(vals) == 1:
            num = vals[0]
            if not (0 <= num <= 0xFFFFFFFF):
                return None
        elif len(vals) == 2:
            a, b = vals
            if not (0 <= a <= 0xFF and 0 <= b <= 0xFFFFFF):
                return None
            num = (a << 24) | b
        elif len(vals) == 3:
            a, b, c = vals
            if not (0 <= a <= 0xFF and 0 <= b <= 0xFF and 0 <= c <= 0xFFFF):
                return None
            num = (a << 24) | (b << 16) | c
        else:
            a, b, c, d = vals
            if any(not (0 <= x <= 0xFF) for x in (a, b, c, d)):
                return None
            num = (a << 24) | (b << 16) | (c << 8) | d
        return ipaddress.IPv4Address(num)
    except (ValueError, ipaddress.AddressValueError):
        return None


def _dns_is_custom_stub() -> bool:
    """True when a test explicitly monkeypatched ``socket.getaddrinfo``
    (excluding pytest's global ``no_network`` guard)."""
    import socket

    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod not in ("socket", "_socket") and not mod.endswith(".no_network") and mod != "no_network"


def _dns_guard_active() -> bool:
    """True when pytest's global ``no_network`` DNS guard is installed."""
    import socket

    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod.endswith(".no_network") or mod == "no_network"


def validate_channel_webhook_url(
    ctype: str, url: str, *, resolve_dns: bool = False
) -> str | None:
    """Validate a Slack/Discord incoming webhook URL against SSRF, plaintext
    HTTP downgrade, userinfo injection, and internal/metadata targets (C11-B5).

    Returns a plain human error message when invalid, or ``None`` when valid.
    When *resolve_dns* is True (or ``socket.getaddrinfo`` is custom-stubbed in
    tests), also runs :func:`assert_safe_webhook_url` fail-closed against DNS
    rebinding.
    """
    import ipaddress

    from ..webhooks.validate import (
        _is_always_blocked_hostname,
        _is_blocked_ip,
        assert_safe_webhook_url,
    )

    label = "Slack" if ctype == "slack" else "Discord" if ctype == "discord" else "Channel"
    raw_in = str(url or "")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_in):
        return f"A {label} webhook URL cannot contain control characters."
    raw = raw_in.strip()
    if not raw or not raw.lower().startswith("https://"):
        return f"A {label} webhook URL must start with https://."
    if "\\" in raw or any(ch.isspace() for ch in raw):
        return f"A {label} webhook URL contains invalid characters."
    try:
        parts = urlsplit(raw)
    except ValueError:
        return f"A {label} webhook URL must be a valid https:// address."
    if (parts.scheme or "").lower() != "https":
        return f"A {label} webhook URL must start with https://."
    if parts.username or parts.password:
        return f"A {label} webhook URL cannot contain a username or password."
    try:
        host = (parts.hostname or "").strip().lower().rstrip(".")
        _ = parts.port
    except ValueError:
        return f"A {label} webhook URL must have a valid host and port."
    if not host:
        return f"A {label} webhook URL must include a host."

    # Reject blocked IP literals (IPv4, IPv6, IPv4-mapped IPv6, integer/hex/octal).
    ip_obj = None
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ip_obj = ipaddress.ip_address(bare)
    except ValueError:
        ip_obj = _parse_numeric_ipv4(host)
    if ip_obj is not None:
        if _is_blocked_ip(ip_obj):
            return (
                f"A {label} webhook URL cannot point to a private, loopback, or "
                "link-local address."
            )
    elif (
        _is_always_blocked_hostname(host)
        or host in _INTERNAL_WEBHOOK_HOSTS
        or host.endswith(_INTERNAL_WEBHOOK_SUFFIXES)
    ):
        return (
            f"A {label} webhook URL cannot point to a local or internal address."
        )

    if _dns_is_custom_stub() or (resolve_dns and not _dns_guard_active()):
        try:
            assert_safe_webhook_url(raw, allow_internal=False)
        except ValueError as exc:
            return str(exc)
    return None


def _validate_comm_post_url(url: str, *, resolve_dns: bool) -> None:
    """Defense-in-depth URL guard inside :func:`httpx_post` (C11-B5)."""
    err = validate_channel_webhook_url("channel", url, resolve_dns=resolve_dns)
    if err:
        raise ValueError(err)


def httpx_post(
    url: str, payload: dict[str, Any], headers: dict[str, str] | None = None
) -> Any:
    """Default production transport — POST ``payload`` as JSON via pooled httpx.

    ``headers`` is optional and carries per-request headers a channel needs on
    the wire (Slack's ``Authorization: Bearer <bot token>``; the Slack Web API
    REFUSES a token passed as a JSON body field and answers ``200`` with
    ``{"ok": false, "error": "not_authed"}``).

    Imported lazily so the comm package imports cleanly even where httpx is
    unavailable; tests never reach this path (they inject their own callable).
    """
    import httpx

    post_patched = getattr(httpx.post, "__module__", "") not in ("httpx", "httpx._api")
    _validate_comm_post_url(url, resolve_dns=(not post_patched) or _dns_is_custom_stub())

    # Short connect timeout so an unreachable/offline destination fails fast
    # (~2s) instead of stalling its worker thread for the full window.
    post_fn = (
        httpx.post
        if post_patched
        else _comm_http_client().post
    )
    return post_fn(
        url,
        json=payload,
        headers=dict(headers) if headers else None,
        timeout=httpx.Timeout(15.0, connect=2.0),
    )


def httpx_get(url: str, params: dict[str, Any]) -> Any:
    """Default production transport for the inbound long-poll (GET + JSON).

    The connect timeout fails fast offline; the read timeout is generous so a
    Telegram ``getUpdates`` long-poll (``timeout`` seconds server-side) can park
    without tripping the client. Imported lazily; tests inject their own.
    """
    import httpx

    get_patched = getattr(httpx.get, "__module__", "") not in ("httpx", "httpx._api")
    _validate_comm_post_url(url, resolve_dns=(not get_patched) or _dns_is_custom_stub())

    server_timeout = float(params.get("timeout", 0) or 0)
    get_fn = (
        httpx.get
        if get_patched
        else _comm_http_client().get
    )
    return get_fn(
        url,
        params=params,
        timeout=httpx.Timeout(server_timeout + 15.0, connect=2.0),
    )


def _no_get_bytes(url: str, headers: Any, max_bytes: int) -> bytes:
    raise FileNotTaken("this destination cannot download files")


def _mb(n: float) -> str:
    """``3 MB`` / ``0.5 MB``: a size in the words the phone hears."""
    mb = float(n) / (1024 * 1024)
    return f"{mb:.0f} MB" if mb >= 1 else f"{max(mb, 0.1):.1f} MB"


def too_large_words(size: "int | None", max_bytes: int) -> str:
    """Why a file over the cap was not taken, in the phone's words."""
    if size:
        return f"it is {_mb(size)}, and the most taken from your phone is {_mb(max_bytes)}"
    return f"it is over the {_mb(max_bytes)} taken from your phone"


_MAX_FILE_REDIRECTS = 5
_FILE_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


_COMM_METADATA_HOSTS = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})


def _comm_is_noncanonical_ipv4(host: str) -> bool:
    """True for hex, octal, short-form dotted, or integer IPv4 spellings
    (e.g. ``0xa9fea9fe``, ``0177.0.0.1``, ``2130706433``) (C21-B15)."""
    import re as _re

    if not host or ":" in host:
        return False
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for p in parts:
        if not p:
            return False
        if _re.fullmatch(r"0[xX][0-9a-fA-F]+", p) or p.isdigit():
            continue
        return False
    if len(parts) != 4:
        return True
    return any(
        p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0"))
        for p in parts
    )


def _validate_comm_download_url(
    target: str,
    *,
    initial_scheme: str,
    initial_host: str,
    is_redirect: bool,
    resolve_dns: bool,
) -> tuple[str, str, int | None]:
    """Validate a comm file-download URL (and any redirect hop) against SSRF,
    scheme downgrade, non-canonical IPv4 literals, and host/path-allowlist
    bypasses (C8-B9, C21-B15). Never includes *target* in the raised
    :class:`FileNotTaken` message."""
    import ipaddress
    from urllib.parse import unquote, urlsplit

    from ..providers.egress import private_host
    from ..webhooks.validate import _is_blocked_ip, assert_safe_webhook_url

    parts = urlsplit(target)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise FileNotTaken("the service sent an unsupported download address")
    if initial_scheme == "https" and scheme != "https":
        raise FileNotTaken("the service tried to redirect the download off HTTPS")
    try:
        host = (parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port
    except ValueError:
        raise FileNotTaken("the service sent an invalid download address") from None
    if not host:
        raise FileNotTaken("the service sent a download address with no host")

    # C21-B15: unconditionally reject non-canonical IPv4 spellings and cloud
    # metadata hostnames even when resolve_dns=False.
    if (
        host in _COMM_METADATA_HOSTS
        or host == "ipv6-literal.net"
        or host.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
        or _comm_is_noncanonical_ipv4(host)
    ):
        raise FileNotTaken("the service sent an unsafe download address")

    # Telegram file downloads must stay on Telegram's API host AND stay within
    # /file/bot<token>/... without traversal segments, backslashes, or query/fragment
    # (C8-B9, C21-B15).
    if initial_host == "api.telegram.org":
        if is_redirect and host != "api.telegram.org":
            raise FileNotTaken("Telegram tried to redirect the download to another host")
        raw_path = parts.path or ""
        decoded_path = unquote(raw_path)
        segs = [s for s in decoded_path.split("/") if s]
        if (
            "\\" in target
            or "\\" in decoded_path
            or "?" in target
            or "#" in target
            or "?" in decoded_path
            or "#" in decoded_path
            or parts.query
            or parts.fragment
            or not raw_path.startswith("/file/bot")
            or not decoded_path.startswith("/file/bot")
            or any(s in (".", "..") for s in segs)
            or len(segs) < 3
        ):
            raise FileNotTaken("Telegram sent an unsafe file download address")

    if resolve_dns:
        try:
            assert_safe_webhook_url(target, allow_internal=False)
        except ValueError:
            raise FileNotTaken("the service sent an unsafe download address") from None
    else:
        try:
            ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            ip = None
        if ip is not None:
            if _is_blocked_ip(ip):
                raise FileNotTaken("the service sent a private download address")
        elif private_host(target):
            raise FileNotTaken("the service sent a private download address")
    return scheme, host, port


def httpx_get_bytes(url: str, headers: "dict[str, str] | None", max_bytes: int) -> bytes:
    """Default production transport for a file from the phone (10-a): GET
    ``url`` STREAMING, and stop the moment the body passes ``max_bytes``.

    Validates initial URL and every redirect hop against private/loopback/
    metadata IPs, prevents HTTPS downgrade, strips ``Authorization`` on
    cross-origin redirects, and uses ``trust_env=False`` (C8-B9).

    Raises :class:`FileTooLarge` (the declared length or the bytes read
    passed the cap) or :class:`FileNotTaken` (a refusing status, an unsafe
    redirect, a dropped connection). The words are Iron Jarvis's own: the URL
    may hold a token (Telegram's file address holds the bot token), so neither
    it nor the transport's own message is ever put in them, and ``from None``
    keeps the original exception out of any traceback that is logged. BLOCKING:
    run it through ``asyncio.to_thread``. Imported lazily, like :func:`httpx_post`.
    """
    import socket
    from urllib.parse import urljoin, urlsplit

    import httpx

    try:
        stream_patched = getattr(httpx.stream, "__module__", "") != "httpx"
        dns_patched = getattr(socket.getaddrinfo, "__module__", "") != "socket"
        resolve_dns = (not stream_patched) or dns_patched
        stream_fn = httpx.stream if stream_patched else _comm_http_client().stream

        current = str(url or "").strip()
        init_parts = urlsplit(current)
        init_scheme = (init_parts.scheme or "").lower()
        init_host = (init_parts.hostname or "").strip().lower().rstrip(".")
        init_port = init_parts.port
        req_headers = dict(headers) if headers else None

        for hop in range(_MAX_FILE_REDIRECTS + 1):
            cur_scheme, cur_host, cur_port = _validate_comm_download_url(
                current,
                initial_scheme=init_scheme,
                initial_host=init_host,
                is_redirect=(hop > 0),
                resolve_dns=resolve_dns,
            )
            hop_headers = req_headers
            if hop > 0 and hop_headers and (cur_scheme, cur_host, cur_port) != (
                init_scheme,
                init_host,
                init_port,
            ):
                hop_headers = {
                    k: v for k, v in hop_headers.items() if k.lower() != "authorization"
                } or None
            with stream_fn(
                "GET",
                current,
                headers=hop_headers,
                timeout=httpx.Timeout(60.0, connect=5.0),
                follow_redirects=False,
            ) as resp:
                if resp.status_code in _FILE_REDIRECT_STATUSES:
                    loc = str(resp.headers.get("location") or "").strip()
                    if not loc:
                        raise FileNotTaken(f"the service answered {resp.status_code}")
                    if hop >= _MAX_FILE_REDIRECTS:
                        raise FileNotTaken("the service redirected too many times")
                    current = urljoin(current, loc)
                    continue
                if resp.status_code >= 400:
                    raise FileNotTaken(f"the service answered {resp.status_code}")
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FileTooLarge(too_large_words(int(declared), max_bytes))
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf += chunk
                    if len(buf) > max_bytes:
                        raise FileTooLarge(too_large_words(None, max_bytes))
                return bytes(buf)
        raise FileNotTaken("the service redirected too many times")
    except FileNotTaken:
        raise
    except Exception as exc:  # noqa: BLE001 — never the message: it may name the URL
        raise FileNotTaken(download_failed_words(exc)) from None


def _no_post_file(url: str, fields: Any, file: Any, headers: Any) -> Any:
    raise FileNotTaken("this destination cannot send files")


def httpx_post_file(
    url: str,
    fields: "dict[str, Any]",
    file: "tuple[str, str, bytes, str] | None",
    headers: "dict[str, str] | None" = None,
) -> Any:
    """Default production transport for a file sent to the phone (10-b): a
    multipart POST of ``fields`` and ``file`` (``(field, name, bytes,
    type)``), or a plain form POST when ``file`` is ``None``. BLOCKING: run it
    through ``asyncio.to_thread``. The URL may hold a token (Telegram's
    address holds the bot token): the caller rewords every failure, and this
    raises only the transport's own exception. Imported lazily."""
    import httpx

    post_patched = getattr(httpx.post, "__module__", "") not in ("httpx", "httpx._api")
    _validate_comm_post_url(url, resolve_dns=(not post_patched) or _dns_is_custom_stub())

    data = {str(k): str(v) for k, v in (fields or {}).items() if v is not None}
    files = None
    if file is not None:
        field, name, blob, mime = file
        files = {str(field): (str(name), bytes(blob), str(mime or "application/octet-stream"))}
    post_fn = (
        httpx.post
        if post_patched
        else _comm_http_client().post
    )
    return post_fn(
        url,
        data=data,
        files=files,
        headers=dict(headers) if headers else None,
        timeout=httpx.Timeout(120.0, connect=5.0),
    )


#: 10-c review: a file that did not cross, said in plain words: never the
#: transport's message (an address may hold a token) and never its exception
#: class (an engine word on screen); the class is logged instead.
UPLOAD_FAILED = "the upload did not go through"
DOWNLOAD_FAILED = "the download did not go through"


def upload_failed_words(exc: BaseException) -> str:
    """Why an upload did not go, in Iron Jarvis's own words (10-b): never the
    transport's message, which may name an address that holds a token, nor
    its exception class (10-c review: logged instead)."""
    if isinstance(exc, FileNotTaken):
        return exc.words
    _log.info("a file upload failed (%s)", type(exc).__name__)
    return UPLOAD_FAILED


def download_failed_words(exc: BaseException) -> str:
    """The same for a file taken from the phone (10-a): plain words, the
    exception class logged (10-c review)."""
    _log.info("a file download failed (%s)", type(exc).__name__)
    return DOWNLOAD_FAILED


def _accepts_headers(transport: Any) -> bool:
    """Whether ``transport`` can be called as ``(url, payload, headers)``.

    The ``http_post`` contract grew an optional third argument, and channels are
    handed transports built elsewhere (tests inject two-arg recorders). A
    signature that cannot be inspected at all (a C builtin) is given the benefit
    of the doubt — the production transport is :func:`httpx_post`, which takes
    them.
    """
    try:
        inspect.signature(transport).bind("", {}, {})
    except TypeError:  # inspectable, and three arguments don't fit
        return False
    except Exception:  # noqa: BLE001 — uninspectable (C builtin) => try it
        return True
    return True


class ChannelAuthError(Exception):
    """The service REFUSED the channel's credential (v1.231.0, audit AE8).

    A revoked/rotated Telegram bot token answers ``getUpdates`` with 401/403
    and an IMAP server refuses ``LOGIN``; both used to be flattened into
    ``([], offset)`` — indistinguishable from "no new messages" — so the
    inbound loop reported a healthy poll every 15 s forever while the phone
    was dead. A poll raises this instead; the poller records it per channel
    and the loop ticks ``ok=False`` with the words.
    """


def auth_refusal(resp: Any) -> str | None:
    """``"HTTP 401: Unauthorized"``-style detail when ``resp`` is a credential
    refusal (status 401/403 on an httpx-style response, or a Telegram body
    ``{"ok": false, "error_code": 401|403}``), else ``None``."""
    if resp is None:
        return None
    code: Any = None
    desc = ""
    if isinstance(resp, dict):
        if resp.get("ok") is False:
            code = resp.get("error_code", resp.get("status_code", resp.get("status")))
            desc = str(resp.get("description") or resp.get("error") or resp.get("detail") or "")
    else:
        code = getattr(resp, "status_code", None)
        if code is not None:
            getter = getattr(resp, "json", None)
            body: Any = None
            if callable(getter):
                try:
                    body = getter()
                except Exception:  # noqa: BLE001 — a non-JSON body still has a status
                    body = None
            if isinstance(body, dict):
                desc = str(body.get("description") or body.get("error") or "")
            if not desc:
                desc = str(getattr(resp, "text", "") or "")[:120]
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        return None
    if code not in (401, 403):
        return None
    return f"HTTP {code}: {desc or ('Forbidden' if code == 403 else 'Unauthorized')}"


def interpret_json(resp: Any) -> dict[str, Any] | None:
    """Normalise an ``http_get`` return value into a JSON dict (or ``None``).

    Supports httpx-style responses (``.json()``, only on a 2xx status) and a
    plain dict (returned as-is). Anything else / any failure yields ``None`` so
    a polling caller fails safe (no messages) rather than raising.
    """
    if resp is None:
        return None
    if isinstance(resp, dict):
        return resp
    status = getattr(resp, "status_code", None)
    if status is not None and not (200 <= int(status) < 300):
        return None
    getter = getattr(resp, "json", None)
    if callable(getter):
        try:
            data = getter()
        except Exception:
            return None
        return data if isinstance(data, dict) else None
    return None


def envelope_error(resp: Any) -> str | None:
    """The error inside a **2xx** body that says the call FAILED, or ``None``.

    Slack (and Telegram) answer HTTP 200 for application-level failures and put
    the verdict in the body: ``{"ok": false, "error": "not_authed"}``. Judging
    such a response by status code alone reports a dropped message as delivered.

    Deliberately conservative — only an EXPLICIT falsey ``ok`` key counts as a
    failure. A body that is absent, empty, non-JSON (a Slack incoming webhook
    replies with the literal text ``ok``), not a dict, or simply carries no
    ``ok`` key leaves a 2xx a success.
    """
    getter = getattr(resp, "json", None)
    if not callable(getter):
        return None
    try:
        data = getter()
    except Exception:  # noqa: BLE001 — a non-JSON 2xx body is not a failure
        return None
    if not isinstance(data, dict) or "ok" not in data or bool(data.get("ok")):
        return None
    err = data.get("error") or data.get("description") or data.get("detail")
    return str(err) if err else "ok=false"


def interpret_response(resp: Any) -> tuple[bool, str]:
    """Normalise a ``http_post`` return value into ``(ok, detail)``.

    Supports httpx-style responses (``.status_code`` / ``.text``, plus the
    :func:`envelope_error` check on a 2xx body) and the two plain-dict contracts
    above. Unknown shapes are treated as success.
    """
    if resp is None:
        return True, "sent"
    if isinstance(resp, dict):
        if "ok" in resp:
            ok = bool(resp["ok"])
            return ok, str(resp.get("detail", resp.get("text", "ok" if ok else "failed")))
        status = resp.get("status_code", resp.get("status"))
        if status is not None:
            ok = 200 <= int(status) < 300
            return ok, f"HTTP {status}"
        return True, "sent"
    status = getattr(resp, "status_code", None)
    if status is not None:
        ok = 200 <= int(status) < 300
        if ok:
            failed = envelope_error(resp)
            if failed is not None:
                return False, f"HTTP {status}: {failed}"
            return True, f"HTTP {status}"
        text = getattr(resp, "text", "") or ""
        return False, f"HTTP {status}: {text[:200]}".rstrip(": ")
    return True, "sent"


_URL_SECRET_PATTERNS = (
    re.compile(r"(/bot)\d+:[^/\s\"'<>?&#]+", re.IGNORECASE),
    re.compile(r"(/webhooks/)[^\s\"'<>?&#]+", re.IGNORECASE),
    re.compile(r"(/services/)[^\s\"'<>?&#]+", re.IGNORECASE),
)
_CREDENTIAL_HEADER_NAMES = frozenset({
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "api-key",
})


def _scrub_post_detail(
    detail: str, url: str = "", headers: dict[str, str] | None = None
) -> str:
    """Scrub secret-bearing request URLs/tokens (Telegram ``/bot<token>``,
    Discord ``/webhooks/<id>/<token>``, Slack ``/services/<t>/<b>/<token>``,
    query/userinfo credentials, and auth headers) from outbound ``detail`` so
    proxy/WAF error pages or transport exceptions never leak secrets."""
    text = str(detail or "")
    if not text:
        return text

    for pattern in _URL_SECRET_PATTERNS:
        text = pattern.sub(r"\1***", text)

    secrets: set[str] = set()
    raw_url = str(url or "").strip()
    if raw_url:
        try:
            parts = urlsplit(raw_url)
            path = parts.path or ""
            host_low = (parts.hostname or "").lower()
            bot_match = re.search(r"/bot(\d+:[^/?#]+)", path, re.IGNORECASE)
            if bot_match is None and (host_low == "telegram.org" or host_low.endswith(".telegram.org")):
                bot_match = re.search(r"/bot([^/?#]+)", path, re.IGNORECASE)
            wh_match = re.search(r"/webhooks/([^?#]+)", path, re.IGNORECASE)
            svc_match = re.search(r"/services/([^?#]+)", path, re.IGNORECASE)
            has_secret_path = bool(bot_match or wh_match or svc_match)
            if has_secret_path or parts.query or parts.password or parts.username:
                secrets.add(raw_url)
            if has_secret_path and path:
                secrets.add(path)
            if bot_match:
                tail = bot_match.group(1).strip("/")
                if tail:
                    # Scrub the request URL's own /bot<token> path segment even
                    # for non-numeric test tokens, without mangling unrelated
                    # /bottom/... paths on non-Telegram channels.
                    text = text.replace(f"/bot{tail}", "/bot***")
                    secrets.add(tail)
                    if ":" in tail:
                        post_colon = tail.split(":", 1)[1].strip()
                        if post_colon:
                            secrets.add(post_colon)
            if wh_match:
                tail = wh_match.group(1).strip("/")
                if tail:
                    secrets.add(tail)
                    segs = [s for s in tail.split("/") if s]
                    if len(segs) >= 2:
                        # Discord webhooks carry the token at segs[1] even when
                        # trailing paths like /messages/<id> are appended.
                        secrets.add(segs[1])
                        secrets.add(segs[-1])
            if svc_match:
                tail = svc_match.group(1).strip("/")
                if tail:
                    secrets.add(tail)
                    segs = [s for s in tail.split("/") if s]
                    if len(segs) >= 3:
                        secrets.add(segs[2])
                    if len(segs) >= 2:
                        secrets.add(segs[-1])
            if parts.query:
                secrets.add(parts.query)
            if parts.username:
                secrets.add(parts.username)
            if parts.password:
                secrets.add(parts.password)
        except Exception:  # noqa: BLE001 — malformed URL still scrubbed literally
            if any(k in raw_url.lower() for k in ("/bot", "/webhooks/", "/services/")):
                secrets.add(raw_url)

    if headers:
        for k, v in headers.items():
            if str(k or "").strip().lower() not in _CREDENTIAL_HEADER_NAMES:
                continue
            val = str(v or "").strip()
            if not val:
                continue
            secrets.add(val)
            scheme, _, tok = val.partition(" ")
            if tok.strip() and scheme.isalpha():
                secrets.add(tok.strip())

    for secret in sorted(secrets, key=len, reverse=True):
        if len(secret) < 4:
            continue
        text = text.replace(secret, "***")
        for k in range(len(secret) - 1, 3, -1):
            if text.endswith(secret[:k]):
                text = text[:-k] + "***"
                break
    return text


class Channel(ABC):
    """Abstract outbound message channel.

    Subclasses set :attr:`name` and implement :meth:`send`, building their own
    target URL + payload and delegating the actual POST to ``self._http_post``.
    """

    #: stable channel-type identity (e.g. ``"slack"``).
    name: str = ""

    #: whether this channel type implements a receive/poll leg (overridden by
    #: subclasses that do, e.g. Telegram). Outbound-only channels stay ``False``
    #: so they are never polled.
    supports_inbound: bool = False

    #: Hard per-message size cap for chunked replies (:func:`split_message`).
    #: Conservative generic default; channels with a known platform limit
    #: override it (Telegram: 4096).
    chunk_limit: int = 3500

    #: which Reflex ``source`` an inbound message on this channel fires (CX-05).
    #: The generic chat channels stay ``"comm"``; channels that map to a distinct
    #: trigger source override it (EmailChannel -> ``"email"``, SlackChannel ->
    #: ``"slack"``) so a rule can scope to "an email arrived" vs "any comm
    #: message". Falls back to ``"comm"`` for any channel that doesn't set it.
    reflex_source: str = "comm"

    #: 10-b: whether this destination can carry a finished file back to the
    #: phone (:meth:`send_files`), and buttons under a question
    #: (``send(..., buttons=...)`` and :meth:`answer_press`).
    supports_files: bool = False
    supports_buttons: bool = False
    #: 10-b: how this destination is named in a sentence ("to Telegram").
    display_name: str = ""

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        http_post: HttpPost | None = None,
        http_get: HttpGet | None = None,
        secret_resolver: SecretResolver | None = None,
        http_get_bytes: HttpGetBytes | None = None,
        http_post_file: HttpPostFile | None = None,
    ) -> None:
        self.config: dict[str, Any] = dict(config or {})
        self._http_post: HttpPost = http_post or _no_transport
        self._http_get: HttpGet = http_get or _no_get
        self._secret_resolver: SecretResolver = secret_resolver or (lambda _k: None)
        #: 10-a: the file download (streams, stops at the cap). Unset, a
        #: fetch is refused in words; nothing falls back to a network call.
        self._http_get_bytes: HttpGetBytes = http_get_bytes or _no_get_bytes
        #: 10-b: the upload (a multipart POST). Unset, a send is refused in
        #: words; nothing falls back to a network call.
        self._http_post_file: HttpPostFile = http_post_file or _no_post_file

    # -- helpers ---------------------------------------------------------
    def _resolve_secret(self, secret_name: str | None) -> str | None:
        if not secret_name:
            return None
        return self._secret_resolver(secret_name)

    def _get_raw(self, url: str, params: dict[str, Any]) -> Any:
        """GET via the injected transport; the RAW response (or ``None`` when
        the transport itself failed). A poll that must tell a refused
        credential from an empty batch reads the status off this — see
        :func:`auth_refusal` — before :func:`interpret_json` flattens a 401
        into ``None`` (v1.231.0, audit AE8)."""
        try:
            return self._http_get(url, params)
        except Exception:  # a transport failure must never raise to the poller
            return None

    def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """GET via the injected transport and normalise to a JSON dict (or None)."""
        return interpret_json(self._get_raw(url, params))

    def _post(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """POST via the injected transport and normalise the result.

        ``headers`` (Slack's ``Authorization: Bearer``) are only passed on when
        the caller supplies them, so a two-arg transport keeps working for every
        other channel. A transport that CANNOT take them fails closed: sending
        an auth header the channel asked for is not optional, and posting the
        request without it would be a request we already know is unauthorised.
        """
        try:
            if headers:
                if not _accepts_headers(self._http_post):
                    return {
                        "ok": False,
                        "detail": (
                            "http transport does not accept headers; "
                            f"{self.name or 'this channel'} needs them to authenticate"
                        ),
                    }
                resp = self._http_post(url, payload, headers)
            else:
                resp = self._http_post(url, payload)
        except Exception as exc:  # transport failure must not raise to caller
            return {
                "ok": False,
                "detail": _scrub_post_detail(
                    f"{type(exc).__name__}: {exc}", url, headers
                ),
            }
        ok, detail = interpret_response(resp)
        return {"ok": ok, "detail": _scrub_post_detail(detail, url, headers)}

    def _validate_webhook_target(self, ctype: str, webhook: Any) -> str | None:
        """C11-B5: Validate an incoming Slack/Discord webhook URL before POST."""
        is_prod = (
            self._http_post is httpx_post
            and getattr(self._post, "__func__", None) is Channel._post
        )
        w_str = str(webhook)
        if is_prod or "://" in w_str or ":" in w_str or "/" in w_str:
            return validate_channel_webhook_url(ctype, w_str, resolve_dns=is_prod)
        return None

    @staticmethod
    def _fail(detail: str) -> dict[str, Any]:
        return {"ok": False, "detail": detail}

    def _get_bytes(self, url: str, headers: "dict[str, str] | None", max_bytes: int) -> bytes:
        """Download through the injected transport (10-a). Any failure is a
        :class:`FileNotTaken` in Iron Jarvis's own words, raised ``from None``:
        the URL may hold a token, so no transport message or traceback of
        one ever leaves here."""
        try:
            data = self._http_get_bytes(url, headers, int(max_bytes))
        except FileTooLarge as exc:
            raise FileTooLarge(exc.words) from None
        except FileNotTaken as exc:
            raise FileNotTaken(exc.words) from None
        except Exception as exc:  # noqa: BLE001 — never its message
            raise FileNotTaken(download_failed_words(exc)) from None
        if not isinstance(data, (bytes, bytearray)):
            raise FileNotTaken("the download did not return a file")
        if len(data) > max_bytes:
            raise FileTooLarge(too_large_words(len(data), max_bytes))
        return bytes(data)

    # -- files from the phone (10-a) ------------------------------------
    def fetch_file(self, f: InboundFile, max_bytes: int) -> bytes:
        """The bytes of ``f``, at most ``max_bytes``. BLOCKING (a download):
        the pipeline calls it through ``asyncio.to_thread``, and only after
        the allowlist, the sender's proof and the private-chat guard. Raises
        :class:`FileNotTaken` with the reason in words; a destination with no
        receive leg for files refuses."""
        raise FileNotTaken("files can't be taken from this destination")

    # -- files back to the phone (10-b) ----------------------------------
    def _post_file(
        self, url: str, fields: dict[str, Any], file: "tuple[str, str, bytes, str] | None",
        headers: "dict[str, str] | None" = None,
    ) -> Any:
        """Upload through the injected transport (10-b). Any failure is a
        :class:`FileNotTaken` in Iron Jarvis's own words, raised ``from None``
        (the address may hold a token); returns the response-ish answer."""
        try:
            return self._http_post_file(url, fields, file, headers)
        except FileNotTaken as exc:
            raise FileNotTaken(exc.words) from None
        except Exception as exc:  # noqa: BLE001 — never its message
            raise FileNotTaken(upload_failed_words(exc)) from None

    def send_file(self, path: str, *, chat_id: Any = None, caption: str = "") -> dict[str, Any]:
        """Send the file at ``path`` to ``chat_id`` (10-b): ``{"ok", "detail"}``,
        the detail in words. BLOCKING (a read and an upload): the pipeline
        calls it through ``asyncio.to_thread``, and only for a file inside
        the chat's or the run's folders (``agents/reply_files``). A
        destination that cannot carry files refuses."""
        return self._fail("this destination can't take files")

    def send_files(
        self, paths: list[str], *, chat_id: Any = None, caption: str = ""
    ) -> list[dict[str, Any]]:
        """Send each of ``paths`` (10-b), one answer per path, in order. The
        caption rides the first. Email overrides this to send them in one
        message. BLOCKING."""
        out: list[dict[str, Any]] = []
        for i, p in enumerate(paths):
            try:
                out.append(self.send_file(p, chat_id=chat_id, caption=caption if i == 0 else ""))
            except Exception as exc:  # noqa: BLE001 — one file never sinks the rest
                out.append(self._fail(upload_failed_words(exc)))
        return out

    def answer_press(self, press: Press, label: str, *, edit: bool = True) -> bool:
        """Answer a button press (10-b): the buttons under the message become
        ``label`` ("Approved by you"). ``edit=False`` only answers the press
        (Telegram's toast) and leaves the message as it is. True when the
        message changed. BLOCKING. A destination with no buttons has nothing
        to answer."""
        return False

    # -- contract --------------------------------------------------------
    @abstractmethod
    def send(self, message: str, **kw: Any) -> dict[str, Any]:
        """Send ``message``; return ``{"ok": bool, "detail": str}``."""
        ...

    # -- inbound (receive) leg ------------------------------------------
    def poll(
        self, offset: int = 0, *, timeout: int = 0
    ) -> tuple[list[InboundMessage], int]:
        """Fetch new inbound messages since ``offset``.

        Returns ``(messages, next_offset)``. The base implementation has no
        receive leg, so it returns ``([], offset)``; channels that support
        inbound (e.g. Telegram) override this. Never raises — a transport
        failure yields no messages and an unchanged offset.
        """
        return [], offset

    # -- inbound config + authorization (off by default, fail-closed) ---
    def inbound_enabled(self) -> bool:
        """True only when this channel TYPE supports inbound AND the user has
        explicitly opted in via ``inbound_enabled = true`` in its config."""
        return self.supports_inbound and bool(self.config.get("inbound_enabled", False))

    def chat_enabled(self) -> bool:
        """True only when this destination is a FULL CHAT surface.

        Chat IMPLIES inbound: the flag is meaningless without a receive leg, so
        this requires the type to support inbound AND the user's explicit
        ``chat_enabled = true`` AND :meth:`inbound_enabled` (which itself
        requires ``supports_inbound`` + the ``inbound_enabled`` opt-in) — a
        ``chat_enabled`` toggle on its own, with two-way off, changes NOTHING
        (fail-closed, like every other inbound gate)."""
        return (
            self.supports_inbound
            and bool(self.config.get("chat_enabled", False))
            and self.inbound_enabled()
        )

    def allowed_senders(self) -> set[str]:
        """The configured sender allowlist (ids as strings); empty by default."""
        return {str(s) for s in (self.config.get("allowed_senders") or [])}

    def is_authorized(self, sender_id: Any) -> bool:
        """FAIL-CLOSED allowlist check: an empty/missing allowlist authorizes
        NOBODY. Only an explicitly listed ``sender_id`` is accepted."""
        allow = self.allowed_senders()
        return bool(allow) and str(sender_id) in allow

    def has_credentials(self) -> bool:
        """Whether the secret(s) this channel needs to receive resolve. Used by
        the poller so a channel toggled on but missing its token is skipped."""
        secret_name = self.config.get("token_secret")
        if secret_name is None:
            # An inbound-capable channel cannot poll without a token, so it is NOT
            # credentialed-to-receive even though pushing out may need no secret.
            return not self.supports_inbound
        return bool(self._resolve_secret(secret_name))
